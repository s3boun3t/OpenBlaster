# SPDX-License-Identifier: GPL-2.0-only
"""Observe Creative audio and control the confirmed AE-7 analog output."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial, wraps
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import time
from threading import Event, Thread

from i18n import gettext_text as tr
import kit_boards as boards
from sbae9kit import ae9, mixer
from cards import ae9 as ae9_card
import sbx_profiles
import rate_preferences as rates
from audio_types import (
    CaptureBinding, CaptureSource, CaptureTarget, CardState, Node, OpticalLevels, OpticalPath, OutputRoute,
    PlaybackApplication, PlaybackMonitor, PlaybackRoute, PlaybackTarget, RateConsent,
    Session, Setting, SnapshotData, StreamTarget, volume_percent,
)
from audio_writer import CURRENT, Operation, WriteRefused
from audio_observer import OBSERVATION
from cards import ae7, zxr as zxr_card

# Keep the existing audio.* names for GTK, simulations and other callers.
from cards.common import (
    EQ_BANDS, EQ_BAND_KEYS, EQ_CONTROLS, EQ_GAINS, MASTER, MASTER_SWITCH, SBX, SBX_EFFECTS,
)
from cards.ae7 import (
    ae7_reported_path, processing_path_block, processing_sbx_remaining, sbx_master_on_dsp,
    AE7_DSP_OLD, AE7_INPUT_SELECT, AE7_OUTPUTS, CAPTURE_CONTROLS, CAPTURE_PCMS,
    DIRECT, DSP_CONTROLS, HP_DIRS, HP_KEYS, OUTPUT, PLAYBACK_CONTROLS, SBX_CONTROLS,
)
from cards.zxr import (
    uses_pcm1, zxr_capture_prerequisite, zxr_gains, zxr_processed_output, zxr_rate_driver,
    zxr_playing_streams, zxr_processed_controls, zxr_running_stereo_192, zxr_sbx_master_choices,
    zxr_speaker_direct, zxr_stereo_levels, zxr_stereo_peak,
    RCA_DIRECT, ZXR_CAPTURE_CONTROLS, ZXR_CAPTURE_PCMS, ZXR_INTEGER_RANGES, ZXR_MIC_BANDS,
    ZXR_MIC_LEVEL, ZXR_MIC_SWITCH, ZXR_OUTPUTS, ZXR_PLAYBACK_CONTROLS, ZXR_PORTS,
    ZXR_SCOUT_SETTINGS, ZXR_SPEAKER_CHANNELS, ZXR_SPEAKER_CONTROLS, ZXR_STEREO_MIX_PROFILES,
)

LOG = logging.getLogger("open_blaster.audio")
TEST_TOKEN = ContextVar("ae9_test_token", default=None)
LISTEN_PERMISSION = ContextVar("ae9_listen_permission", default=None)
LISTEN_EMITTED = ContextVar("ae9_listen_emitted", default=None)
READ_ENV = ContextVar("audio_read_environment", default=None)
MINT_PROFILE_DEVICE = ContextVar("audio_mint_profile_device", default=None)
RATE_AWAITING_PCM = "Horloge réglée · fréquence matérielle à confirmer à la prochaine lecture."
RATE_PCM_INCOMPLETE = "Transition incomplète : horloge réglée, PCM ALSA"
RATE_PREVIEW_CHANGED = "La proposition a changé. Vérifie le nouvel aperçu avant d’autoriser le réglage."
CARD_LOST = "Carte audio perdue. Nouveau relevé requis."


@dataclass(frozen=True)
class Snapshot(SnapshotData):
    def playback_target(self):
        card, session = self.card, self.session
        if self.simulated or not card or not card.pci or not session:
            return None
        if card.key == "ae9":
            route = session.ae9_analog_route
            if (not session.wireplumber_seen or not route or not route_identity(route)
                    or self.ae9_command_blocker(self, "identity")
                    or card.requested_output not in ae9_card.PORTS.values()
                    or not (route.routes or session.ae9_route_levels)):
                return None
            if card.requested_output != route.output and not (card.ae9_port_writable and route.routes):
                return None
            master = bool(session.ae9_route_levels and card.master_writable and card.switch_writable
                          and self.ae9_command_blocker(self, "playback") is None
                          and ae9_levels_agree(self))
            return PlaybackTarget(card.alsa, card.pci, route, master, master, self.generation, "ae9")
        if card.key not in ("ae7", "zxr"):
            return None
        route = session.playback_route
        if not route:
            return None
        if card.key == "zxr":
            if route.output == RCA_DIRECT:
                if not rca_direct(self):
                    return None
            elif self.generation is None:
                return None
            levels = zxr_card.playback_controls(card, session)
        else:
            levels = ae7.playback_controls(card, session)
        if levels is None:
            return None
        target = PlaybackTarget(card.alsa, card.pci, route, *levels, self.generation, card.key)
        if card.key == "zxr" and not route_binding(target):
            return None
        return target

    def capture_source(self, key):
        return self.session.inputs.get(key) if self.card and self.session else None

    def identified_capture(self, key):
        source = self.capture_source(key)
        if not source or self.simulated or not self.card:
            return None
        target = source.target
        if (target.model, target.alsa, target.pci, target.source) != (
                self.card.key, self.card.alsa, self.card.pci, key):
            return None
        return target

    def capture_meter_target(self, key):
        """A read-only observation never grants mixer or ALSA write access."""
        if self.card and self.card.key == "ae9":
            if not self.simulated and self.ae9_capture_reason(key) is None:
                return self.capture_source(key).target
            return None
        if key != "what_u_hear" or not self.card or self.card.key != "zxr":
            return self.capture_target(key)
        target = self.identified_capture(key)
        source = self.capture_source(key)
        if (not target or not source or not source.stereo_mix
                or type(self.generation) is not int or self.generation <= 0
                or type(target.generation) is not int or target.generation != self.generation):
            return None
        return target if zxr_card.stereo_mix_meter(self.card, source) else None

    def ae9_observation_ready(self):
        return bool(self.card and self.card.key == "ae9" and self.session
                    and (self.simulated or self.card.ae9_model_confirmed)
                    and ae9_card.matches_hardware(self.card.pci, self.card.pci_id, self.card.subsystem_id)
                    and type(self.generation) is int and self.generation > 0
                    and ae9_card.active_value(self.card.settings, "card_answering") is True)

    def ae9_command_blocker(self, previous, family):
        """Check family preconditions on two observations of the same card."""
        if (not previous or any(sample.simulated or not sample.ae9_observation_ready()
                               or not sample.card.mixer_readable or not sample.card.alsa
                               for sample in (self, previous))):
            return "identity"
        card, old_card = self.card, previous.card
        if not (card.module == old_card.module == ae9.DRIVER):
            return "module"
        identity_fields = ("alsa", "pci", "pci_id", "subsystem_id", "driver",
                           "module_srcversion", "module_build_id")
        if self.generation != previous.generation or any(
                getattr(card, field) != getattr(old_card, field) for field in identity_fields):
            return "changed"
        if family == "identity":
            return None

        if family in ("playback", "route", "processing"):
            route, old_route = self.session.ae9_analog_route, previous.session.ae9_analog_route
            if (route != old_route or card.requested_output != old_card.requested_output
                    or self.session.default_output != previous.session.default_output):
                return "changed"
            if route is None:
                return "port"
            if card.requested_output != route.output:
                return "transition"
            if family == "playback":
                keys = ("master_volume", "master_switch")
                if any(card.settings.get(key) != old_card.settings.get(key) for key in keys):
                    return "changed"
                level = ae9_card.master_level(card)
                if level is None or None in level:
                    return "master-readback"
            if family == "processing":
                direct = ae9_card.active_value(card.settings, "direct")
                if direct != ae9_card.active_value(old_card.settings, "direct"):
                    return "changed"
                if direct is not False:
                    return "dsp"
            return None

        if family == "capture":
            source, old_source = self.ae9_acm_target(), previous.ae9_acm_target()
            if source != old_source:
                return "changed"
            return None if source else "input"
        if family == "mixer":
            return "stream-binding"
        if family == "stream":
            route = self.session.ae9_analog_route
            if not self.session.wireplumber_seen or not route:
                return "port"
            return None if route.output == card.requested_output else "transition"
        if family in ("clock", "profile"):
            return "session-policy"
        if family == "phantom":
            return "phantom-consent"
        if family == "iec958":
            return "iec958-guard"
        return "unsupported"

    def ae9_acm_target(self, key="mic"):
        source = self.capture_source(key)
        if key not in ae9_card.CAPTURE_METER_RATES:
            return None
        if not source or not self.ae9_observation_ready() or not self.card.mixer_readable:
            return None
        card, target = self.card, source.target
        if ((target.model, target.alsa, target.pci, target.source, target.generation) ==
                (card.key, card.alsa, card.pci, key, self.generation)
                and graph_index(target.node_id) and object_serial(target.serial)
                and target.observation and target.observation[0] is not None):
            return target

    def ae9_capture_reason(self, key):
        source = self.capture_source(key)
        if key not in ae9_card.CAPTURE_METER_RATES or not source:
            return tr("Input unavailable")
        if not self.ae9_acm_target(key):
            return tr("Not confirmed")
        if source.muted or key == "mic" and ae9_card.active_value(self.card.capture_settings, "mic_volume") == 0:
            return tr("Input muted")
        if source.state == "error":
            return tr("Error reported by PipeWire")
        if source.node_format[1] == 1:
            return tr("Mono source")
        pcm, fmt = self.card.capture_formats.get(key, (None, None))
        if (not source.target.channels or pcm and
                (pcm[1] != len(source.target.channels) or fmt != "S32_LE"
                 or pcm[0] not in ae9_card.CAPTURE_METER_RATES[key])):
            return tr("Not confirmed")
        return None

    def ae9_capture_reader_state(self, target, token):
        """Check the dedicated reader and PCM after opening; None means still waiting."""
        key = target.source
        if target != self.capture_meter_target(key):
            return False
        linked = dict(self.session.ae9_capture_readers).get(token)
        if linked is False or linked and linked != (target.node_id, target.serial):
            return False
        if linked is None:
            return None
        source = self.capture_source(key)
        pcm, encoding = self.card.capture_formats.get(key, (None, None))
        endpoint = f"pcm{ae9_card.CAPTURE_PCMS[key]}c"
        if source.state != "running" or endpoint not in self.card.ae9_running_pcms or not pcm:
            return None
        rate, count, fmt = source.node_format
        return (pcm[0] in ae9_card.CAPTURE_METER_RATES[key] and pcm[1] == len(target.channels)
                and encoding == "S32_LE" and count in (None, pcm[1])
                and rate in (None, pcm[0]) and fmt in (None, "S32_LE", "S32LE"))

    def ae9_passive_capture_pcm(self, key):
        """Recognize external PCM use for Connectique, independently of our meter."""
        source = self.capture_source(key)
        if not source or not self.ae9_observation_ready() or key not in ae9_card.CAPTURE_PCMS:
            return None
        target = source.target
        expected = self.identified_capture(key) if not self.simulated else target
        if (target != expected or target.generation != self.generation
                or not self.simulated and (not target.observation or target.observation[0] is None)
                or source.muted or source.state != "running"
                or target.node_id not in self.session.capture_stereo_nodes):
            return None
        pcm, encoding = self.card.capture_formats.get(key, (None, None))
        if (f"pcm{ae9_card.CAPTURE_PCMS[key]}c" in self.card.ae9_running_pcms
                and ae9_card.stereo_pcm(pcm, encoding, source.node_format)):
            return target

    def ae9_playback_monitor(self, *, optical=False):
        return self.ae9_playback_pcm(optical=optical) if not self.simulated else None

    def ae9_playback_pcm(self, *, optical=False):
        """Qualified output PCM and channel map, independent of the source layout."""
        if not self.ae9_observation_ready():
            return None
        card, session = self.card, self.session
        if optical:
            monitor = session.ae9_optical_monitor
            pcm, encoding = card.optical_pcm or (None, None)
            observed = session.optical_rate, 2, session.optical_format
            if (not card.ae9_optical_pcm_audio or "pcm4p" not in card.ae9_running_pcms
                    or ae9_card.active_value(card.settings, "optical") is False):
                return None
        else:
            monitor = session.monitor
            pcm, encoding = card.pcm, card.pcm_format
            observed = session.node_rate, session.channels, session.node_format
            if "pcm0p" not in card.ae9_running_pcms:
                return None
        if not monitor or monitor.pci != card.pci:
            return None
        rate, count, format_name = observed
        if monitor.channels == ae9_card.STEREO_CHANNELS:
            valid = ae9_card.stereo_pcm(pcm, encoding, observed, optical=optical)
        else:
            valid = (not optical and monitor.channels == ae9_card.SURROUND_CHANNELS
                     and type(rate) is int and rate > 0 and count == 6 and pcm == (rate, 6)
                     and encoding == "S32_LE" and format_name in ("S32LE", "S32_LE"))
        if valid:
            return replace(monitor, generation=self.generation, rate=rate)

    def capture_target(self, key):
        target = self.identified_capture(key)
        if not target:
            return None
        if self.card.key == "ae9":
            binding = target.binding
            if (binding and self.ae9_acm_target(key) == target and self.generation is not None
                    and not self.ae9_command_blocker(self, "identity") and self.session.ae9_device
                    and self.session.ae9_device[:3] == (binding.device_id, binding.serial, binding.profile)):
                return target
            return None
        if self.card.key == "ae7" and key in ae7.BOUND_CAPTURE_SOURCES:
            return target
        if (self.card.key == "zxr" and key in zxr_card.BOUND_CAPTURE_SOURCES and target.binding
                and self.generation is not None and self.generation == target.generation):
            return target
        return None


def session_environment():
    env = dict(os.environ, LC_ALL="C")
    env["PIPEWIRE_REMOTE"] = env.get("PIPEWIRE_REMOTE") or "pipewire-0"
    if not env.get("XDG_RUNTIME_DIR") and not env.get("PIPEWIRE_RUNTIME_DIR"):
        runtime = Path(f"/run/user/{os.getuid()}")
        try:
            if runtime.stat().st_uid == os.getuid() and (runtime / "pipewire-0").is_socket():
                env["XDG_RUNTIME_DIR"] = str(runtime)
        except OSError:
            pass
    return env


def command(*args):
    try:
        return subprocess.run(
            args, capture_output=True, text=True, check=True, timeout=3,
            env=READ_ENV.get() or session_environment(),
        ).stdout
    except subprocess.CalledProcessError as error:
        LOG.debug("%s a échoué avec le code %d.", args[0], error.returncode)
    except subprocess.TimeoutExpired as error:
        LOG.debug("%s n’a pas répondu en %s s.", args[0], error.timeout)
    except OSError as error:
        LOG.debug("%s indisponible : %s.", args[0], error.strerror)
    except (UnicodeError, subprocess.SubprocessError) as error:
        LOG.debug("%s : résultat illisible (%s).", args[0], type(error).__name__)
    return None


def mixer_control(handle, name):
    control = handle.controls.get(name)
    if not control or not control.readable:
        return None
    if name not in (boards.CARD_MODEL, "IEC958 Playback Default") and (
            control.iface, control.device, control.subdevice, control.index) != (mixer.IFACE_MIXER, 0, 0, 0):
        return None
    if getattr(type(handle), "named", None) is None:
        by_numid = getattr(handle, "by_numid", None)
        if isinstance(by_numid, dict) and sum(c.name == name for c in by_numid.values()) > 1:
            return None
    return control


def mixer_lists_name(handle, name):
    by_numid = getattr(handle, "by_numid", None)
    return name in handle.controls or (
        isinstance(by_numid, dict) and any(control.name == name for control in by_numid.values())
    )


def read_control(handle, name, include_inactive=False):
    control = mixer_control(handle, name)
    if control is None or (control.inactive and not include_inactive):
        return None
    try:
        value = handle.get(name)
    except mixer.CardLost:
        raise
    except OSError:
        return None
    if control.type == mixer.TYPE_ENUMERATED:
        return control.items[value] if type(value) is int and 0 <= value < len(control.items) else None
    return value


def pci_address(card):
    device = Path(card.root) / f"sys/class/sound/card{card.index}/device"
    try:
        address = device.resolve(strict=True).name
    except OSError:
        return None
    return address if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", address) else None


def alsa_target_card(target, model, *, acm=False):
    if not (model in ("ae7", "zxr") or model == "ae9" and acm) or getattr(target, "model", model) != model:
        return None
    cards = boards.find_cards()
    if ae9.reload_notice_active() or len(cards) != 1:
        return None
    card = cards[0]
    if boards.confirmed(card) and (card.key, card.id, pci_address(card)) == (model, target.alsa, target.pci):
        return card
    return None


def pci_identifier(device, vendor_file, product_file):
    try:
        parts = [(device / name).read_text().strip().removeprefix("0x")
                 for name in (vendor_file, product_file)]
    except OSError:
        return None
    if all(re.fullmatch(r"[0-9a-f]{4}", part) for part in parts):
        return ":".join(parts)


def master_control(handle, name, control_type):
    control = mixer_control(handle, name)
    if not control or control.type != control_type or control.count != 1:
        return None, False
    value = read_control(handle, name)
    return value, value is not None and control.writable


def stereo_control(handle, name, maximum):
    control = mixer_control(handle, name)
    if not control or control.type != mixer.TYPE_INTEGER or control.count != 2 or control.inactive:
        return (), False
    try:
        values = handle.get(name, channels=True)
    except mixer.CardLost:
        raise
    except OSError:
        return (), False
    if type(values) is not tuple or len(values) != 2 or any(type(value) is not int or not control.min <= value <= control.max for value in values):
        return (), False
    return values, control.writable and control.min == 0 and control.max == maximum


def read_settings(handle, controls=PLAYBACK_CONTROLS, *, zxr=False, ae9_observation=False):
    settings = {}
    for key, (name, kind) in controls.items():
        control = mixer_control(handle, name)
        if ae9_observation:
            if (not control or control.type != kind or control.count != 1
                    or (control.iface, control.device, control.subdevice, control.index) !=
                    (ae9_card.MIXER_INTERFACE, 0, 0, 0)
                    or key in ae9_card.READ_ONLY_CONTROLS and control.writable):
                continue
            settings[key] = ae9_card.mixer_readback(key, control, read_control(handle, name, include_inactive=True))
            continue
        if not control or control.type != kind or control.count != 1:
            if key == "sbx_scout" and mixer_lists_name(handle, name):
                settings[key] = Setting(None, (), False)
            continue
        sbx = key in SBX_CONTROLS
        zxr_preset = zxr and key == "morph"
        zxr_mic_band = zxr and key in ZXR_MIC_BANDS
        stored = key in DSP_CONTROLS or zxr_preset or zxr_mic_band or (zxr and key == "sbx_bass_crossover")
        value = read_control(handle, name, include_inactive=stored)
        if key == "sbx_scout" and type(value) is not bool:
            value = None
        if value is not None or stored:
            if kind == mixer.TYPE_ENUMERATED:
                choices = tuple(control.items)
                if zxr_preset and value not in choices:
                    value = None
            elif kind == mixer.TYPE_BOOLEAN:
                choices = (False, True)
            elif zxr and key in ZXR_INTEGER_RANGES:
                decoded = zxr_card.integer_readback(key, control, value, stored=stored)
                if decoded is None:
                    continue
                value, choices = decoded
            elif key in EQ_GAINS:
                if (control.min, control.max) != (0, 24):
                    continue
                value = value - 12 if type(value) is int and 0 <= value <= 24 else None
                choices = tuple(range(-12, 13))
            else:
                upper = 100 if sbx else 99
                choices = tuple(range(control.min, control.max + 1)) if 0 <= control.min <= control.max <= upper else ()
                if sbx and value not in choices:
                    value = None
            settings[key] = Setting(value, choices, value is not None and control.writable and not control.inactive,
                                    control.inactive)
    return settings


def pcm_directory(card, pcm):
    return Path(card.root) / "proc/asound" / card.id / pcm


def pcm_format_at(card, pcm):
    path = pcm_directory(card, pcm) / "sub0/hw_params"
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeError):
        return None, None, False
    if text.strip() == "closed":
        return None, None, True
    # The Kit defaults to stereo. Require unique fields before using its parser.
    fields = {}
    for field, pattern in (("format", r"\w+"), ("channels", r"[0-9]{1,3}"),
                           ("rate", r"[0-9]{1,9}(?: +\([0-9]+/[1-9][0-9]*\))?")):
        values = re.findall(rf"^{field}:(.*)$", text, re.M)
        if len(values) != 1 or not re.fullmatch(pattern, values[0].strip()):
            return None, None, False
        fields[field] = values[0].strip()
    params = ae9.parse_hw_params(text)
    if not params or min(params) <= 0:
        return None, None, False
    return params, fields["format"], True


def pcm_status_at(card, pcm):
    try:
        return (pcm_directory(card, pcm) / "sub0/status").read_text()
    except OSError:
        return ""


def zxr_direct_pcm(card):
    """Observe PCM 1 when the driver exposes this optional endpoint."""
    try:
        pcm_directory(card, "pcm1p").stat()
    except FileNotFoundError:
        return None, None, True
    except OSError:
        return None, None, False
    return pcm_format_at(card, "pcm1p")


def ae7_dsp_rates(card, handle):
    marker = mixer_control(handle, AE7_INPUT_SELECT)
    ambiguous = marker is None and mixer_lists_name(handle, AE7_INPUT_SELECT)
    return ae7.observed_dsp_rates(card, marker, ambiguous=ambiguous)


def observe_card(card, pci):
    if not boards.confirmed(card):
        return None
    output = processing = master_raw = master_enabled = None
    master_writable = switch_writable = False
    settings = capture_settings = {}
    dsp_rates = ()
    direct_supported = None
    requested_output, master_channels = None, ()
    mic_channels, mic_enabled, mic_writable, mic_switch_writable = (), None, False, False
    pcm_started = None
    pcm_endpoint = None
    pcm_released = False
    ae9_optical_pcm_audio = False
    ae9_model_confirmed = False
    ae9_port_writable, ae9_acm_writes = False, ()
    diagnostics = []
    ae9_running_pcms = set()
    device = Path(card.root) / f"sys/class/sound/card{card.index}/device"
    pci_id = pci_identifier(device, "vendor", "device") if pci else None
    subsystem_id = pci_identifier(device, "subsystem_vendor", "subsystem_device") if pci else None
    if card.key == "ae9" and not ae9_card.matches_hardware(pci, pci_id, subsystem_id):
        return None
    observer = OBSERVATION.get()
    try:
        if observer:
            # The sysfs directory and bound module distinguish a new device even
            # when ALSA recycles its card number and textual model name.
            device_stat = device.stat()
            module_stat = (device / "driver/module").stat()
            identity = (card, pci, pci_id, subsystem_id, device_stat.st_dev,
                        device_stat.st_ino, module_stat.st_dev, module_stat.st_ino)
            handle = observer.mixer_for(card, identity, time.monotonic())
        else:
            handle = mixer.Mixer(card.id)
    except mixer.CardLost:
        raise
    except OSError as error:
        LOG.debug("Mixeur ALSA %s indisponible : %s.", card.id, error)
        readable = False
    else:
        try:
            if mixer_lists_name(handle, boards.CARD_MODEL):
                control = mixer_control(handle, boards.CARD_MODEL)
                if not control or control.type != mixer.TYPE_ENUMERATED or control.count != 1:
                    return None
                name = read_control(handle, boards.CARD_MODEL)
                if (boards.model_by_name(name) != card.model or card.key == "ae9" and
                        (name != ae9_card.MODEL_NAME or control.writable
                         or control.identity[2:] != (0, 0, 0, 0))):
                    return None
                ae9_model_confirmed = card.key == "ae9"
            readable = True
            raw_output = read_control(handle, OUTPUT) if card.key not in ("zxr", "ae9") else None
            if isinstance(raw_output, str):
                output = {"Headphones": "Casque", "Speakers": "Enceintes"}.get(raw_output)
            if card.key == "ae7":
                settings = read_settings(handle)
                capture_settings = read_settings(handle, CAPTURE_CONTROLS)
                dsp_rates = ae7_dsp_rates(card, handle)
                direct_supported = mixer_lists_name(handle, DIRECT)
                master_raw, master_writable = master_control(handle, MASTER, mixer.TYPE_INTEGER)
                master_enabled, switch_writable = master_control(handle, MASTER_SWITCH, mixer.TYPE_BOOLEAN)
            elif card.key == "zxr":
                settings = read_settings(handle, ZXR_PLAYBACK_CONTROLS, zxr=True)
                capture_controls = dict(ZXR_CAPTURE_CONTROLS)
                if pcm_directory(card, "pcm6c").is_dir():
                    capture_controls["line_mute"] = zxr_card.LINE_MUTE
                capture_settings = read_settings(handle, capture_controls, zxr=True)
                master_channels, master_writable = stereo_control(handle, MASTER, zxr_card.MASTER_MAX)
                master_enabled, switch_writable = master_control(handle, MASTER_SWITCH, mixer.TYPE_BOOLEAN)
                mic_channels, mic_writable = stereo_control(handle, ZXR_MIC_LEVEL, zxr_card.MIC_MAX)
                mic_enabled, mic_switch_writable = master_control(handle, ZXR_MIC_SWITCH, mixer.TYPE_BOOLEAN)
            elif card.key == "ae9":
                settings = read_settings(handle, ae9_card.PLAYBACK_CONTROLS, ae9_observation=True)
                capture_settings = read_settings(handle, ae9_card.CAPTURE_CONTROLS, ae9_observation=True)
                master_writable = ae9_card.master_descriptor(mixer_control(handle, MASTER), mixer.TYPE_INTEGER)
                switch_writable = ae9_card.master_descriptor(mixer_control(handle, MASTER_SWITCH), mixer.TYPE_BOOLEAN)
                port_control = mixer_control(handle, "Head Unit Output")
                ae9_port_writable = (ae9_card.writable_scalar(port_control, mixer.TYPE_ENUMERATED)
                                     and tuple(port_control.items) == tuple(ae9_card.PORTS))
                ae9_acm_writes = tuple(key for key, name in ae9_card.ACM_SWITCHES.items()
                                       if ae9_card.writable_scalar(mixer_control(handle, name), mixer.TYPE_BOOLEAN))
                requested_output = ae9_card.PORTS.get(ae9_card.active_value(settings, "output"))
                # Preserve the readback field used by diagnostics. The ACP port
                # does not distinguish an applied headset or speaker route.
                output = requested_output
                ae9_optical_pcm_audio = ae9_iec958_pcm_audio(handle)
                if ae9_model_confirmed and isinstance(getattr(handle, "by_numid", None), dict):
                    for key, ctl in ae9_card.diagnostic_controls(handle.by_numid.values()):
                        try:
                            diagnostics.append((key, handle.get(ctl, channels=True)))
                        except mixer.CardLost:
                            raise
                        except OSError:
                            continue
            else:
                settings = read_settings(handle, {"direct": PLAYBACK_CONTROLS["direct"],
                                                  "sbx_master": PLAYBACK_CONTROLS["sbx_master"]})
        finally:
            if observer:
                # AE-9's readback already includes the live health indicator.
                reading = settings.get("card_answering")
                answering = reading.value if reading else read_control(handle, "Card Answering", include_inactive=True)
                observer.finish_mixer(answering)
            else:
                handle.close()
    pcm, pcm_format, pcm_confirmed = pcm_format_at(card, "pcm0p")
    capture = {}
    mix_pcm_closed = False
    optical_pcm = None
    capture_pcms = {"ae7": CAPTURE_PCMS, "zxr": ZXR_CAPTURE_PCMS, "ae9": ae9_card.CAPTURE_PCMS}
    if card.key == "ae9" and pcm_directory(card, f"pcm{ae9_card.OPTICAL_PCM}p").is_dir():
        params, fmt, _ = pcm_format_at(card, f"pcm{ae9_card.OPTICAL_PCM}p")
        optical_pcm = params, fmt
    if card.key == "ae9":
        if pcm and ae9_pcm_running(card, "pcm0p"):
            ae9_running_pcms.add("pcm0p")
        if pcm and pcm_confirmed:
            pcm_endpoint = "pcm0p"
        if optical_pcm and optical_pcm[0] and ae9_pcm_running(card, "pcm4p"):
            ae9_running_pcms.add("pcm4p")
    for key, number in capture_pcms.get(card.key, {}).items():
        if pcm_directory(card, f"pcm{number}c").is_dir():
            params, fmt, confirmed = pcm_format_at(card, f"pcm{number}c")
            capture[key] = params, fmt
            if card.key == "ae9" and params and ae9_pcm_running(card, f"pcm{number}c"):
                ae9_running_pcms.add(f"pcm{number}c")
            if card.key == "zxr" and key == "what_u_hear":
                mix_pcm_closed = confirmed and params is None
    if card.key == "zxr":
        selected = settings.get("output")
        requested_direct = bool(selected and selected.value == "Direct Stereo")
        raw_pcm, raw_format, raw_confirmed = zxr_direct_pcm(card)
        endpoint = "pcm0p"
        # PCM 0 can feed either path. PCM 1 is the dedicated Direct PCM.
        if raw_pcm and pcm_confirmed and pcm is None:
            pcm, pcm_format = raw_pcm, raw_format
            endpoint = "pcm1p"
        elif raw_pcm or not raw_confirmed:
            pcm, pcm_format, pcm_confirmed = None, None, False
        port = settings.get("direct_output") if requested_direct else selected
        if port:
            requested_output = {"Headphones": "Casque", "Speakers": "Enceintes"}.get(port.value)
        status = pcm_status_at(card, endpoint) if pcm_confirmed else ""
        pcm_released = bool(pcm is None and status.strip() == "closed")
        if pcm and pcm_confirmed:
            pcm_endpoint = endpoint
        if re.search(r"^state:\s*RUNNING\s*$", status, re.M):
            trigger = re.search(r"^trigger_time\s*:\s*(\d+\.\d+)\s*$", status, re.M)
            pcm_started = trigger[1] if trigger and float(trigger[1]) > 0 else None
            if endpoint == "pcm1p" and requested_direct:
                processing = "Direct"
    bound_module = driver = None
    try:
        bound_module = (device / "driver/module").resolve(strict=True)
        driver = (bound_module / "version").read_text(encoding="utf-8", errors="replace").strip() or None
    except OSError:
        pass
    ae9_rates = ()
    surround = False
    if card.key == "ae9" and ae9_model_confirmed and driver == "0.14.1-zxr":
        ae9_rates = ae9_card.pcm_rates(module_attribute(bound_module, "parameters/pcm_rates"))
        surround = module_attribute(bound_module, "parameters/surround") == "1"
    if card.key == "ae9" and (not ae9_model_confirmed or driver != "0.14.1-zxr"):
        for key in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS):
            if key in settings:
                settings[key] = replace(settings[key], writable=False)
    if card.key == "ae9" and driver != "0.14.1-zxr":
        for key in ae9_card.CAPTURE_WRITES:
            if key in capture_settings:
                capture_settings[key] = replace(capture_settings[key], writable=False)
    if card.key == "ae9" and not ae9_rates:
        for key in ae9_card.FORMAT_CHOICES:
            if key in settings:
                settings[key] = replace(settings[key], writable=False)
    state = CardState(
        card.key, card.name, card.id, pci, driver, output, processing,
        pcm, pcm_format_at(card, "pcm0c")[0], readable,
        master_raw, master_enabled, master_writable, switch_writable, settings, pcm_format,
        capture_settings, capture,
        pci_id, subsystem_id,
        bound_module.name if bound_module else None,
        dsp_rates=dsp_rates, pcm_confirmed=pcm_confirmed, direct_supported=direct_supported,
        requested_output=requested_output, master_channels=master_channels,
        mic_channels=mic_channels, mic_enabled=mic_enabled, mic_writable=mic_writable,
        mic_switch_writable=mic_switch_writable,
        mix_pcm_closed=mix_pcm_closed,
        pcm_started=pcm_started,
        pcm_endpoint=pcm_endpoint,
        pcm_released=pcm_released,
        module_srcversion=module_attribute(bound_module, "srcversion"),
        ae9_rates=ae9_rates, ae9_surround=surround,
        ae9_firs=ae9_fir_inventory(settings.get("headphone_profile")) if card.key == "ae9" else (),
        ae9_port_writable=ae9_port_writable, ae9_acm_writes=ae9_acm_writes,
        module_build_id=module_build_id(bound_module),
        kernel_release=os.uname().release if Path(card.root) == Path("/") else None,
        driver_observed_date=time.strftime("%Y-%m-%d") if bound_module else None,
        optical_pcm=optical_pcm,
        ae9_optical_pcm_audio=ae9_optical_pcm_audio,
        ae9_model_confirmed=ae9_model_confirmed, ae9_diagnostics=tuple(diagnostics),
        ae9_running_pcms=frozenset(ae9_running_pcms),
    )
    return replace(state, processing=ae7_reported_path(state)) if card.key == "ae7" else state


def ae9_pcm_running(card, endpoint):
    return bool(re.search(r"^state:[ \t]*RUNNING[ \t]*$", pcm_status_at(card, endpoint), re.M))


def ae9_iec958_pcm_audio(handle):
    control = mixer_control(handle, "IEC958 Playback Default")
    if (control is None or control.inactive or control.type != mixer.TYPE_IEC958 or control.count != 1
            or (control.iface, control.device, control.subdevice, control.index) != (3, ae9_card.OPTICAL_PCM, 0, 0)):
        return False
    try:
        status = handle.get_iec958(control)
    except mixer.CardLost:
        raise
    except OSError:
        return False
    return isinstance(status, bytes) and len(status) == 24 and not bool(status[0] & 0x02)


def module_attribute(module, name):
    if module:
        try:
            return (module / name).read_text().strip() or None
        except OSError:
            pass


def module_build_id(module):
    if not module:
        return None
    try:
        note = (module / "notes/.note.gnu.build-id").read_bytes()
        name_size, value_size, kind = struct.unpack_from("=III", note)
    except (OSError, struct.error):
        return None
    start = 12 + ((name_size + 3) & ~3)
    if kind == 3 and name_size == 4 and note[12:16] == b"GNU\0" and 0 < value_size <= len(note) - start:
        return note[start:start + value_size].hex()


def device_params(info, *keys):
    params = info.get("params") or {}
    rows = tuple(params.get(key, []) for key in keys)
    if not all(isinstance(group, list) and all(isinstance(row, dict) for row in group) for group in rows):
        return None
    return rows


def playback_route(sink, device_info, model):
    if model == "zxr":
        outputs = ZXR_OUTPUTS
    elif model == "ae7":
        outputs = AE7_OUTPUTS
    else:
        return None
    profile_device = sink.props.get("card.profile.device")
    params = device_params(device_info, "Route", "EnumRoute", "EnumProfile", "Profile")
    if profile_device is None or params is None:
        return None
    current_routes, candidates, profiles, active_profiles = params
    if any(not isinstance(row.get(key, []), list) for row in candidates for key in ("profiles", "devices")):
        return None
    routes = [
        route for route in current_routes
        if route.get("direction") == "Output"
        and str(route.get("device")) == str(profile_device)
        and route.get("available") != "no"
    ]
    if len(routes) != 1:
        return None
    route = routes[0]
    name = route.get("name")
    profile = route.get("profile")
    if model == "zxr" and profile is None and len(active_profiles) == 1:
        # ACP's live Route can omit profile on this profile set.
        profile = active_profiles[0].get("index")
    serial = sink.props.get("object.serial")
    if not isinstance(name, str) or name not in outputs or type(profile) is not int or type(serial) is not int:
        return None
    info = route.get("info") or []
    props = route.get("props") or {}
    if (not isinstance(info, list) or not all(isinstance(value, str) for value in info[1::2])
            or not isinstance(props, dict)):
        return None
    flags = dict(zip(info[1::2], info[2::2]))
    device_id = sink.props.get("device.id")
    device_serial = (device_info.get("props") or {}).get("object.serial")
    choices = tuple(
        OutputRoute(entry["index"], entry["name"], outputs[entry["name"]])
        for entry in candidates
        if entry.get("direction") == "Output" and entry.get("available") != "no"
        and isinstance(entry.get("name"), str) and entry["name"] in outputs
        and type(entry.get("index")) is int
        and profile in (entry.get("profiles") or [])
        and profile_device in (entry.get("devices") or [])
    )
    alternate = None
    alternate_outputs = ()
    alternate_profile_name = None
    profile_name = next((p.get("name") or "" for p in profiles if p.get("index") == profile), "")
    if not isinstance(profile_name, str):
        return None
    if model == "ae7":
        alternate = ae7.alternate_profile(profile_name, profiles, candidates)
    profile_confirmed = len(active_profiles) == 1 and active_profiles[0].get("index") == profile
    if model == "zxr":
        direct = outputs[name] == RCA_DIRECT
        if direct != (alsa_pcm_number(sink) == "1"):
            return None
        if profiles or direct:
            if (not profile_confirmed or not graph_index(profile) or not graph_index(profile_device)
                    or not graph_index(route.get("index"))
                    or any(not graph_index(r.index) for r in choices)
                    or sum(p.get("index") == profile for p in profiles) != 1
                    or active_profiles[0].get("name", profile_name) != profile_name
                    or len([r for r in choices if r.name == name and r.index == route.get("index")]) != 1
                    or len({r.index for r in choices}) != len(choices)
                    or len({r.output for r in choices}) != len(choices)):
                return None
            pairs = zxr_card.paired_profiles(profile_name, sink.props, direct)
            if not pairs:
                return None
            for paired in pairs:
                peers = [p for p in profiles if p.get("name") == paired]
                if not peers or (len(peers) == 1 and peers[0].get("available") == "no"):
                    continue
                if len(peers) == 1:
                    candidate = peers[0].get("index")
                    if (graph_index(candidate) and candidate != profile
                            and sum(p.get("index") == candidate for p in profiles) == 1):
                        alternate, alternate_profile_name = candidate, paired
                break
            if alternate is not None:
                ports = [r for r in candidates if r.get("direction") == "Output"
                         and alternate in r.get("profiles", []) and r.get("available") != "no"
                         and graph_index(r.get("index")) and isinstance(r.get("name"), str)
                         and r["name"] in outputs and (outputs[r["name"]] == RCA_DIRECT) != direct]
                alternate_outputs = tuple(outputs[r["name"]] for r in ports)
                if (len(set(alternate_outputs)) != len(ports)
                        or len({r["index"] for r in ports}) != len(ports)):
                    alternate_outputs = ()
            formats = device_params(sink.info, "Format")
            if direct and not zxr_card.direct_format(sink.props, flags, formats):
                return None
    values = props.get("channelVolumes")
    gains = None
    if (props.get("channelMap") == ["FL", "FR"] and isinstance(values, list) and len(values) == 2
            and all(type(value) in (float, int) and 0 <= value <= 10 for value in values)):
        gains = tuple(values)
    return PlaybackRoute(
        sink.id, serial, name, profile, outputs[name],
        flags.get("route.hw-volume") == "true", flags.get("route.hw-mute") == "true",
        device_id, device_serial, profile_device, choices, alternate, route.get("index"), profile_confirmed,
        profile_name if model == "zxr" else "", alternate_outputs, alternate_profile_name,
    ), gains, props.get("mute")


def creative_audio_node(props):
    # The unmodified Kit has no Creative ZxR in its name fallback.
    if props.get("alsa.driver_name") or ae9.is_app_node(props) or ae9._true(props.get("node.virtual")):
        return ae9.is_our_card(props)
    return boards.model_for_props(props) is not None


def creative_node_props(node, card):
    props = node.props
    driver = str(props.get("alsa.driver_name", "")).replace("-", "_").casefold()
    if card.key == "zxr" and driver == zxr_card.DRIVER_ALIAS:
        # Accept the ZxR's ALSA driver name while retaining the kit's virtual
        # node exclusions and the actual PCI/ALSA association below.
        props = {**props, "alsa.driver_name": ae9.DRIVER}
    return props


def alsa_hardware_path(props):
    """Extract explicit card and PCM from a hardware path or known ALSA alias."""
    path = str(props.get("api.alsa.path", ""))
    return re.fullmatch(r"(?:plug)?hw:(?:CARD=)?([^,]+)(?:,(?:DEV=)?([0-9]+))?"
                        r"(?:,(?:SUBDEV=)?[0-9]+)?", path, re.I) or re.fullmatch(
                            r"front:(?:CARD=)?([^,]+)(?:,(?:DEV=)?([0-9]+))?", path, re.I)


def alsa_identity_matches(node, device, card, pci):
    props = node.props
    card_id = card.id.casefold()
    if any(source.get(key) not in (None, "") and str(source[key]).casefold() != card_id
           for source, key in ((props, "api.alsa.card.id"), (device, "api.alsa.card.id"),
                               (device, "alsa.id"))):
        return False
    for source in (props, device):
        driver = str(source.get("alsa.driver_name", "")).replace("-", "_").casefold()
        if (source.get("device.api") not in (None, "", "alsa")
                or ae9._true(source.get("node.virtual")) or ae9._true(source.get("device.virtual"))
                or driver and driver != ae9.DRIVER and not (card.key == "zxr" and driver == zxr_card.DRIVER_ALIAS)):
            return False
        if source.get("device.bus-path") not in (None, "", f"pci-{pci}"):
            return False
        if any(source.get(key) not in (None, "") and str(source[key]) != str(card.index)
               for key in ("api.alsa.card", "alsa.card", "api.alsa.pcm.card")):
            return False
        path = alsa_hardware_path(source)
        if path and path[1].casefold() not in (card_id, str(card.index)):
            return False
        if not path and source.get("api.alsa.path") not in (None, ""):
            return False

    number = alsa_pcm_number(node)
    if number is None:
        return False
    parent_number = alsa_pcm_from_props(device)
    if parent_number is None or (number and parent_number and number != parent_number):
        return False
    direction = {"Audio/Sink": "p", "Audio/Source": "c"}.get(props.get("media.class"))
    stream = {"p": "playback", "c": "capture"}.get(direction)
    if stream and (not number or any(
            source.get("api.alsa.pcm.stream") not in (None, "", stream) for source in (props, device))):
        return False
    if props.get("alsa.id") not in (None, "") and str(props["alsa.id"]).casefold() != card_id:
        # Some nodes publish a PCM id, distinct from the card id.
        if not number or not direction:
            return False
        info = boards._read(pcm_directory(card, f"pcm{number}{direction}") / "info")
        for field, expected in (("card", str(card.index)), ("device", number), ("id", props["alsa.id"]),
                                ("stream", stream.upper())):
            values = re.findall(rf"^{field}:(.*)$", info or "", re.M)
            if field == "stream" and not values:
                continue
            if len(values) != 1 or values[0].strip() != expected:
                return False
    return True


def hardware_audio_node(node):
    props = node.props
    return (props.get("media.class") in ("Audio/Sink", "Audio/Source")
            and not ae9.is_app_node(props) and not ae9._true(props.get("node.virtual"))
            and (props.get("device.api") == "alsa" or props.get("api.alsa.path")
                 or props.get("alsa.driver_name") or creative_audio_node(props)
                 or any(key in props for key in ("alsa.card", "api.alsa.card", "api.alsa.pcm.card"))))


def matches_card(node, devices, card, pci):
    if (not boards.confirmed(card) or not pci or not hardware_audio_node(node)
            or not creative_audio_node(creative_node_props(node, card))):
        return False
    device = devices.get(str(node.props.get("device.id")), {}).get("props") or {}
    # Require the ALSA index and the PCI address to come from the same
    # device in the graph. The name alone can be shared by unrelated nodes.
    return (str(device.get("api.alsa.card")) == str(card.index)
            and device.get("device.bus-path") == f"pci-{pci}"
            and alsa_identity_matches(node, device, card, pci))


def destination_ids(start, links, sinks):
    visited = {start}
    pending = [start]
    found = set()
    while pending:
        for target in links.get(pending.pop(), ()):
            if target in sinks:
                found.add(target)
            elif target not in visited:
                pending.append(target)
                visited.add(target)
    return tuple(sorted(found))


def object_serial(value):
    return type(value) is int and 0 < value < 2**64


def graph_index(value):
    return type(value) is int and 0 <= value < 2**31


def mixer_levels(props):
    gains = props.get("channelVolumes")
    channels = props.get("channelMap")
    valid = (isinstance(gains, list) and isinstance(channels, list)
             and 0 < len(gains) == len(channels) <= 64
             and all(type(value) in (float, int) and 0 <= value <= 10 for value in gains)
             and all(isinstance(channel, str) for channel in channels))
    mute = props.get("mute")
    return (tuple(gains) if valid else (), mute if type(mute) is bool else None,
            tuple(channels) if valid else ())


def node_mixer_props(node):
    props = (node.info.get("params") or {}).get("Props")
    if not isinstance(props, list):
        return {}
    entries = [entry for entry in props if isinstance(entry, dict)
               and ("mute" in entry or "channelVolumes" in entry)]
    return entries[0] if len(entries) == 1 else {}


def sink_volume(sink, route_gains, route_mute):
    """Skip wpctl only when Node and active ACP Route give the same stereo reading."""
    gains, muted, channels = mixer_levels(node_mixer_props(sink))
    if (channels == ("FL", "FR") and muted is not None and gains[0] == gains[1]
            and gains == route_gains and muted is route_mute):
        return volume_percent(gains), muted
    # Preserve WirePlumber's scalar semantics for asymmetric/other layouts.
    value = command("wpctl", "get-volume", str(sink.id)) or ""
    match = re.fullmatch(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)(\s+\[MUTED\])?\s*", value)
    if match:
        return round(float(match[1]) * 100), bool(match[2])
    return None


def negotiated_format(node):
    formats = (node.info.get("params") or {}).get("Format") if node else None
    if not isinstance(formats, list) or len(formats) != 1 or not isinstance(formats[0], dict):
        return None, None, None
    data = formats[0]
    rate, channels, encoding = data.get("rate"), data.get("channels"), data.get("format")
    return (rate if type(rate) is int and rate > 0 else None,
            channels if type(channels) is int and channels > 0 else None,
            encoding if isinstance(encoding, str) and encoding else None)


def playback_applications(nodes, links, sinks, analog, route, topology=None, *, model="ae7", digital=None):
    playing = [node for node in nodes
               if node.props.get("media.class") == "Stream/Output/Audio"
               and (node.info.get("state") == "running" or node.id in links)]
    topology = links if topology is None else topology
    applications = []
    for node in playing:
        ids = destination_ids(node.id, links, sinks)
        destination = " / ".join(sorted(sinks[key].title for key in ids)) or "Destination non confirmée"
        serial = node.props.get("object.serial")
        volumes, muted, channels = mixer_levels(node_mixer_props(node))
        target = None
        if (analog and route and route.profile_confirmed and object_serial(serial)
                and graph_index(node.id) and object_serial(route.serial)
                and ids == (analog.id,) and topology.get(node.id) == {analog.id}
                and (volumes or muted is not None)):
            target = StreamTarget(node.id, serial, route.serial, model=model,
                                  ae9_route=route if model == "ae9" else None)
        if (digital and digital.pcm and ids == (digital.optical[0],) and topology.get(node.id) == set(ids)
                and object_serial(serial) and graph_index(node.id) and volumes and muted is not None
                and negotiated_format(node)[2] in ("F32LE", "F32P", "S32LE", "S16LE", "S24LE")
                and node.info["params"]["Format"][0].get("mediaSubtype", "raw") == "raw"):
            target = StreamTarget(node.id, serial, digital.optical[1], model=model)
        rate, _, _ = negotiated_format(node)
        title = node.props.get("application.name") or node.title or "Flux audio"
        icon = node.props.get("application.icon-name")
        desktop = node.props.get("application.id")
        media = node.props.get("media.name")
        role = node.props.get("media.role")
        state = node.info.get("state")
        applications.append(PlaybackApplication(
            title, destination, rate, target, volumes, muted,
            icon if isinstance(icon, str) else None,
            desktop if isinstance(desktop, str) else None, ids, channels,
            media if isinstance(media, str) else None, serial if object_serial(serial) else None,
            state == "running" if isinstance(state, str) else None,
            media_role=role if isinstance(role, str) else None,
        ))
    return tuple(applications)


def default_names(entries, key):
    values = [entry.get("value") for entry in entries if isinstance(entry, dict)
              and type(entry.get("subject")) is int and entry["subject"] == 0
              and entry.get("key") == key]
    names = (value.get("name") if isinstance(value, dict) else None for value in values)
    return tuple(name if isinstance(name, str) and name and "\x00" not in name else None for name in names)


def default_node(entries, key, nodes):
    names = default_names(entries, key)
    if len(names) != 1 or names[0] is None:
        return None
    matches = [node for node in nodes if node.name == names[0]]
    return matches[0] if len(matches) == 1 else None


def stereo_links(stream, sink, links, ports):
    pair = [(ports.get(left), ports.get(right)) for source, dest, left, right in links
            if source == stream and dest == sink and graph_index(left) and graph_index(right)]
    return len(pair) == 2 and ("FL", "FL") in pair and ("FR", "FR") in pair


def ae9_mint_analog_route(sink, parent, device_info):
    """Read the active ACP port of PCM 0 independently of the default sink."""
    device, profile, device_serial, profile_name, _ = parent
    serial, profile_device = sink.props.get("object.serial"), sink.props.get("card.profile.device")
    if (sink.props.get("device.id") != device or alsa_pcm_number(sink) != "0"
            or not graph_index(profile_device) or not object_serial(serial)
            or not isinstance(profile_name, str) or not profile_name):
        return None
    params = device_params(device_info, "Route", "EnumRoute", "EnumProfile")
    if params is None:
        return None
    routes, candidates, profiles = params
    active = [route for route in routes
              if route.get("direction") == "Output" and route.get("device") == profile_device]
    if len(active) != 1:
        return None
    route, = active
    index, name = route.get("index"), route.get("name")
    if (not graph_index(index) or not isinstance(name, str) or name not in ae9_card.ACP_PORTS
            or route.get("available") == "no" or route.get("profile", profile) != profile):
        return None
    choices, alternate, alternate_name = (), None, None
    profile_names = ae9_card.ACP_STEREO + ae9_card.ACP_SURROUND
    if profile_name in profile_names:
        choices = ae9_acp_ports(candidates, profile, profile_name, profile_device)
        if not any((choice.index, choice.name) == (index, name) for choice in choices):
            choices = ()
        current_profiles = [row for row in profiles if row.get("index") == profile or row.get("name") == profile_name]
        if (len(current_profiles) != 1 or current_profiles[0].get("index") != profile
                or current_profiles[0].get("name") != profile_name
                or current_profiles[0].get("available") not in ("yes", "unknown")):
            choices = ()
        if choices and name == "creative-ae9-speakers":
            alternate_name = profile_names[(profile_names.index(profile_name) + len(ae9_card.ACP_STEREO)) % len(profile_names)]
            paired = [row for row in profiles if row.get("name") == alternate_name]
            if len(paired) == 1 and paired[0].get("available") in ("unknown", "yes"):
                candidate_index = paired[0].get("index")
                if (graph_index(candidate_index) and candidate_index != profile
                        and sum(row.get("index") == candidate_index for row in profiles) == 1
                        and any(choice.name == name for choice in ae9_acp_ports(
                            candidates, candidate_index, alternate_name))):
                    alternate = candidate_index
    return PlaybackRoute(sink.id, serial, name, profile, ae9_card.ACP_PORTS[name], False, False,
                         device, device_serial, profile_device, choices, alternate, active_index=index,
                         profile_confirmed=True, profile_name=profile_name,
                         alternate_profile_name=alternate_name if alternate is not None else None)


def ae9_acp_ports(candidates, profile, name, slot=None):
    ports = []
    for row in candidates:
        port, membership, devices = row.get("name"), row.get("profiles"), row.get("devices")
        if (row.get("direction") != "Output" or not isinstance(port, str) or port not in ae9_card.ACP_PORTS):
            continue
        if not (isinstance(membership, list) and all(map(graph_index, membership))
                and isinstance(devices, list) and devices and all(map(graph_index, devices))):
            return ()
        if (profile in membership and (slot is None or slot in devices)
                and row.get("available") in ("yes", "unknown")):
            if not graph_index(row.get("index")) or (name in ae9_card.ACP_SURROUND and
                                                        port != "creative-ae9-speakers"):
                return ()
            ports.append(OutputRoute(row["index"], port, ae9_card.ACP_PORTS[port]))
    if len({port.index for port in ports}) == len(ports) == len({port.name for port in ports}):
        return tuple(sorted(ports, key=lambda port: port.index))
    return ()


def ae9_mint_route_levels(route, device_info):
    rows = device_params(device_info, "Route")[0]
    contents = [row.get("props") for row in rows
                if (row.get("index"), row.get("device"), row.get("direction")) ==
                (route.active_index, route.profile_device, "Output")]
    if len(contents) != 1 or not isinstance(contents[0], dict):
        return None
    gains, muted, channels = mixer_levels(contents[0])
    layout = (ae9_card.SURROUND_CHANNELS if route.profile_name in ae9_card.ACP_SURROUND
              else ae9_card.STEREO_CHANNELS if route.profile_name in ae9_card.ACP_STEREO else ())
    if layout and channels == layout and muted is not None:
        return gains, muted, channels


def ae9_playback_layout(node):
    """Recognize the raw PCM layout; channel names identify the monitor ports."""
    rate, count, encoding = negotiated_format(node)
    if (not node or not rate or count not in (2, 6)
            or encoding not in ("S32LE", "S32_LE", "S16LE", "S16_LE")):
        return None
    fmt = node.info["params"]["Format"][0]
    if fmt.get("mediaSubtype") != "raw" or fmt.get("mediaType", "audio") != "audio":
        return None
    layout = ae9_card.STEREO_CHANNELS if count == 2 else ae9_card.SURROUND_CHANNELS
    positions = fmt.get("position")
    # Stereo can also be proved by the two matching FL/FR links. Surround
    # requires the negotiated identities, including the LFE and rear channels.
    if positions is None and count == 2:
        return layout, ()
    if (isinstance(positions, list) and len(positions) == count
            and all(channel in layout for channel in positions)
            and len(set(positions)) == count):
        return layout, tuple(positions)
    return None


def ae9_graph_channels(sink, nodes, channel_links, ports, owners):
    if not sink:
        return None
    inputs = [(source, out_port, in_port) for source, dest, out_port, in_port in channel_links if dest == sink.id]
    if not inputs and sink.info.get("state") in ("idle", "suspended"):
        return ()
    qualified = ae9_playback_layout(sink)
    if sink.info.get("state") != "running" or not qualified:
        return None
    layout, _ = qualified
    streams = {n.id for n in nodes if n.props.get("media.class") == "Stream/Output/Audio"
               and n.info.get("state") == "running"}
    if not inputs or any(source not in streams or not graph_index(out_port) or not graph_index(in_port)
                         or owners.get(out_port) != source
                         or owners.get(in_port) != sink.id or ports.get(in_port) not in layout
                         for source, out_port, in_port in inputs):
        return None
    linked = {ports[in_port] for _, _, in_port in inputs}
    return tuple(channel for channel in layout if channel in linked)


def ae9_capture_readers(sources, nodes, topology, channel_links, ports, port_nodes):
    """Match each channel of our pw-record instance to its source port."""
    readers = {}
    targets = {source.target.node_id: source.target for key, source in sources.items()
               if key in ae9_card.CAPTURE_METER_RATES}
    for node in nodes:
        token = node.props.get("openblaster.capture.token")
        if (not isinstance(token, str) or not token or not
                (ae9._true(node.props.get("openblaster.meter")) or
                 ae9._true(node.props.get("openblaster.listen")))):
            continue
        upstream = {origin for origin, destinations in topology.items() if node.id in destinations}
        target = targets.get(next(iter(upstream))) if len(upstream) == 1 else None
        if (token in readers or node.props.get("media.class") != "Stream/Input/Audio"
                or not targets or upstream and not target
                or ae9._true(node.props.get("openblaster.listen")) and not all(
                    node.props.get(key) is True for key in
                    ("node.dont-fallback", "node.dont-move", "node.dont-reconnect"))):
            readers[token] = False
        elif target and target.channels and sorted(
                (ports.get(left) or "", ports.get(right) or "")
                for origin, dest, left, right in channel_links if dest == node.id
                and port_nodes.get(left) == origin == target.node_id and port_nodes.get(right) == dest
                ) == sorted((name, name) for name in target.channels) and sum(
                    dest == node.id for _, dest, _, _ in channel_links) == len(target.channels):
            readers[token] = target.node_id, target.serial
        else:
            readers[token] = None
    return tuple(sorted(readers.items()))


def mic_feedback(inputs, nodes, topology, sinks, owned_token):
    """Reject observable direct paths and clients returning mic to an output."""
    source = inputs.get("mic")
    if not source:
        return True
    origin = source.target.node_id
    if destination_ids(origin, topology, sinks):
        return True
    peers = {node.id: node for node in nodes}
    consumers = [peers[n] for n in topology.get(origin, ()) if n in peers]
    for consumer in consumers:
        if owned_token and consumer.props.get("openblaster.capture.token") == owned_token:
            continue
        client = consumer.props.get("client.id")
        pid = consumer.props.get("application.process.id")
        for node in nodes:
            if node.props.get("media.class") != "Stream/Output/Audio":
                continue
            if ((client is not None and client == node.props.get("client.id"))
                    or (pid is not None and pid == node.props.get("application.process.id"))):
                if destination_ids(node.id, topology, sinks):
                    return True
    return False


def ae9_playback_graph_monitor(node, pci, parent, nodes, channel_links, ports, owners):
    if (not node or not parent or node.props.get("device.id") != parent[0]
            or node.props.get("api.alsa.pcm.stream") != "playback"
            or node.info.get("state") != "running"):
        return None
    qualified = ae9_playback_layout(node)
    if not qualified:
        return None
    layout, positions = qualified
    rate, count, encoding = negotiated_format(node)
    serial = node.props.get("object.serial")
    if not object_serial(serial) or sum(n.props.get("object.serial") == serial for n in nodes) != 1:
        return None
    # Qualify the actual sink, including when a stereo client feeds a 5.1 mixer.
    streams = {n.id for n in nodes if n.props.get("media.class") == "Stream/Output/Audio"
               and n.info.get("state") == "running" and not ae9._true(n.props.get("openblaster.meter"))}
    incoming = [(source, out_port, in_port) for source, dest, out_port, in_port in channel_links
                if dest == node.id and source in streams]
    if not incoming or any(not graph_index(out_port) or not graph_index(in_port)
                           or owners.get(out_port) != source or owners.get(in_port) != node.id
                           or ports.get(in_port) not in layout or not ports.get(out_port)
                           for source, out_port, in_port in incoming):
        return None
    if count == 2 and not any(stereo_links(stream, node.id, channel_links, ports) for stream in streams):
        return None
    return PlaybackMonitor(pci, serial, node.name, parent[1],
                           observation=(parent, (rate, count, encoding), node.id, positions),
                           channels=layout, rate=rate)


def observe_optical(card, pci, analog, optical, devices, default, sinks):
    if not pci or len(analog) != 1 or len(optical) > 1:
        return None, None
    source = analog[0]
    parent = source.props.get("device.id")
    info = devices.get(str(parent), {})
    serial = (info.get("props") or {}).get("object.serial")
    params = device_params(info, "Profile", "EnumProfile")
    if not graph_index(parent) or not object_serial(serial) or not params or len(params[0]) != 1:
        return None, None
    current, profiles = params[0][0], params[1]
    index = current.get("index")
    active = [p for p in profiles if p.get("index") == index]
    if not graph_index(index) or len(active) != 1:
        return None, None
    name = active[0].get("name")
    combined = zxr_card.optical_profile(name)
    matches = [p for p in profiles if p.get("name") == combined and p.get("available") != "no"]
    if (not combined or current.get("name", name) != name or len(matches) != 1
            or not graph_index(matches[0].get("index"))
            or sum(p.get("index") == matches[0]["index"] for p in profiles) != 1
            or alsa_pcm_number(source) != ("1" if "direct-stereo" in name else "0")
            or bool(optical) != (name == combined)):
        return None, None

    def identity(node):
        return node.id, node.props.get("object.serial"), node.name

    for node in [source, *optical]:
        if (node.props.get("device.id") != parent or not object_serial(identity(node)[1])
                or not isinstance(node.name, str) or not node.name or "\x00" in node.name
                or sum(n.name == node.name for n in sinks.values()) != 1
                or sum(n.props.get("object.serial") == identity(node)[1] for n in sinks.values()) != 1
                or node.props.get("api.alsa.pcm.stream") != "playback"):
            return None, None
    routed = playback_route(source, info, "zxr")
    route = routed[0] if routed else None
    digital = optical[0] if optical else None
    pcm = False
    pcm_format = levels = None
    if digital:
        if digital.props.get("device.profile.name", "optical_out") != "optical_out":
            return None, None
        hardware = pcm_format_at(card, "pcm4p")
        pcm = zxr_card.optical_pcm(digital, negotiated_format(digital), hardware,
                                   pcm_format_at(card, "pcm5p") == (None, None, True))
        if pcm and digital.info.get("state") == "running":
            pcm = bool(re.search(r"^state:\s*RUNNING\s*$", pcm_status_at(card, "pcm4p"), re.M))
        if pcm:
            pcm_format = hardware[1]
            props = node_mixer_props(digital)
            levels = zxr_card.optical_levels(digital, props, *mixer_levels(props))
    return OpticalPath(pci, card.id, (parent, serial), index, matches[0]["index"], identity(source), route,
                       identity(digital) if digital else None, default.name if default else "", pcm, pcm_format), levels


def optical_target(snapshot):
    if (not snapshot or snapshot.simulated or not snapshot.session or not snapshot.card
            or snapshot.card.key != "zxr" or not snapshot.card.mixer_readable or snapshot.generation is None):
        return None
    path = snapshot.session.optical_path
    if path and (snapshot.card.pci, snapshot.card.alsa) == (path.pci, path.alsa):
        return replace(path, generation=snapshot.generation)


def optical_level(snapshot):
    if snapshot and snapshot.session and snapshot.session.optical_levels:
        level = snapshot.session.optical_levels
        return volume_percent(level.software), level.mute or level.soft_mute


def optical_destination(snapshot):
    path = optical_target(snapshot)
    if not path or not path.analog_route or not snapshot.session.wireplumber_seen:
        return None
    if path.optical and path.default == path.optical[2]:
        return "analogique"
    if path.default == path.analog[2] and snapshot.playback_target():
        return "optique"


def optical_return_ports(snapshot):
    """Offer a destination, never an analog write target, while PCM 4 is default."""
    if optical_destination(snapshot) != "analogique":
        return ()
    route = snapshot.session.optical_path.analog_route
    card = snapshot.card
    if not route_identity(route) or not zxr_processed_output(card) or card.requested_output != route.output:
        return ()
    setting = card.settings["output"]
    return tuple(r.output for r in route.routes if r.output in ZXR_PORTS and
                 (r.output == route.output or setting.writable and ZXR_PORTS[r.output] in setting.choices))


def optical_rca_target(snapshot):
    path = optical_target(snapshot)
    if (path and optical_destination(snapshot) == "analogique" and route_identity(path.analog_route)
            and snapshot.session.zxr_device == (*path.device, path.profile)
            and zxr_processed_output(snapshot.card)
            and snapshot.card.requested_output == path.analog_route.output
            and RCA_DIRECT in path.analog_route.alternate_outputs
            and "Direct Stereo" in snapshot.card.settings["output"].choices):
        return path


def optical_active(session):
    return bool(session and session.optical_path and session.optical_path.pcm and session.optical_running
                and any(app.running and session.optical_node in app.sink_nodes for app in session.applications))


def observe_session(card=None, pci=None):
    observer = OBSERVATION.get()
    if observer:
        return observer.observe_session(card, pci, READ_ENV.get() or session_environment(),
                                        decode_session, lambda: fresh_session(card, pci))
    return fresh_session(card, pci)


def fresh_session(card=None, pci=None):
    raw = command("pw-dump")
    if raw is None:
        return None
    try:
        objects = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(objects, list):
        return None
    return decode_session(objects, card, pci)


def decode_session(objects, card=None, pci=None):
    nodes, devices, links, topology = [], {}, {}, {}
    ports, channel_links, port_nodes = {}, [], {}
    defaults = []
    clock = {}
    settings_objects = 0
    clock_ambiguous = False
    wireplumber_seen = False
    ids = set()
    for obj in objects:
        if not isinstance(obj, dict) or not graph_index(obj.get("id")) or not isinstance(obj.get("type"), str):
            return None
        ident = obj["id"]
        if ident in ids:
            return None
        ids.add(ident)
        info = obj.get("info")
        if info is None:
            info = {}
        if not isinstance(info, dict):
            return None
        props, params = info.get("props"), info.get("params")
        if ((props is not None and not isinstance(props, dict))
                or (params is not None and not isinstance(params, dict))):
            return None
        props = props or {}
        kind = obj["type"].rsplit(":", 1)[-1]
        if kind == "Device":
            devices[str(obj["id"])] = info
        elif kind == "Node":
            nodes.append(Node(obj["id"], props, info))
        elif kind == "Link":
            output, input_ = info.get("output-node-id"), info.get("input-node-id")
            if not graph_index(output) or not graph_index(input_):
                return None
            topology.setdefault(output, set()).add(input_)
            if info.get("state") == "active":
                links.setdefault(output, set()).add(input_)
                if card:
                    channel_links.append((output, input_, info.get("output-port-id"), info.get("input-port-id")))
        elif kind == "Port" and card:
            ports[ident] = props.get("audio.channel")
            port_nodes[ident] = props.get("node.id")
        elif kind == "Client" and props.get("application.process.binary") == "wireplumber":
            wireplumber_seen = True
        elif kind == "Metadata":
            metadata_props = obj.get("props")
            if metadata_props is not None and not isinstance(metadata_props, dict):
                return None
            name = (metadata_props or {}).get("metadata.name")
            entries = obj.get("metadata")
            entries = entries if isinstance(entries, list) else ()
            if name == "default":
                defaults.append(entries)
            elif name == "settings":
                settings_objects += 1
                for entry in entries:
                    if not isinstance(entry, dict) or type(entry.get("subject")) is not int or entry["subject"] != 0:
                        continue
                    key = entry.get("key")
                    if key in (
                        "clock.rate", "clock.force-rate", "clock.force-quantum", "clock.allowed-rates",
                        "clock.min-quantum", "clock.max-quantum", "clock.quantum"):
                        clock_ambiguous |= key in clock
                        clock[key] = entry.get("value")

    # Do not traverse an absent intermediate node to infer a destination.
    node_ids = {node.id for node in nodes}
    links = {source: targets & node_ids for source, targets in links.items() if source in node_ids}
    sinks = {n.id: n for n in nodes if n.props.get("media.class") == "Audio/Sink"}
    entries = defaults[0] if len(defaults) == 1 else ()
    default_sink = default_node(entries, "default.audio.sink", sinks.values())
    default_input = default_node(entries, "default.audio.source",
                                 (n for n in nodes if n.props.get("media.class") == "Audio/Source"))
    default = default_sink.title if default_sink else None
    if card is None:
        return Session(default, None, None, None, ())
    parents = [(int(ident), info) for ident, info in devices.items()
               if pci and (info.get("props") or {}).get("device.bus-path") == f"pci-{pci}"]
    if len(parents) > 1:
        return Session(default, None, None, None, ())
    serials = set()
    for node in nodes:
        serial = node.props.get("object.serial")
        if object_serial(serial):
            if serial in serials:
                return Session(default, None, None, None, ())
            serials.add(serial)
    # A sibling PCM with conflicting identity cannot leave the other
    # controls armed. Unrelated or virtual nodes do not vote on this card.
    owned = []
    for node in nodes:
        if matches_card(node, devices, card, pci):
            owned.append(node)
            continue
        parent = devices.get(str(node.props.get("device.id")), {}).get("props") or {}
        if (pci and parent.get("device.bus-path") == f"pci-{pci}"
                and hardware_audio_node(node)):
            return Session(default, None, None, None, ())
    zxr_device = None
    if card.key == "zxr" and pci and wireplumber_seen:
        if len(parents) == 1:
            ident, info = parents[0]
            props = info.get("props") or {}
            serial = props.get("object.serial")
            if (str(props.get("api.alsa.card")) == str(card.index) and object_serial(serial)
                    and alsa_identity_matches(Node(ident, {}, {}), props, card, pci)):
                params = device_params(info, "Profile")
                profile = params[0][0].get("index") if params and len(params[0]) == 1 else None
                zxr_device = ident, serial, profile if graph_index(profile) else None
    analog = [n for n in owned if n.id in sinks
              and (alsa_pcm_number(n) in ("0", "1") if card.key == "zxr"
                   else alsa_pcm_number(n) == "0" and ae9.output_kind(n.props) == "main")]
    primary_input = [
        n for n in owned if n.props.get("media.class") == "Audio/Source"
        and ae9.input_kind(n.props) == "mic"
        and alsa_pcm_number(n) == "0"
    ]
    if card.key == "zxr":
        sink = zxr_card.analog_sink(analog, default_sink)
    else:
        sink = analog[0] if len(analog) == 1 else None
    route = gains = route_mute = None
    rca_mute_available = False
    if (sink and sink is default_sink and (card.key == "ae7"
            or card.key == "zxr" and len(analog) == 1
            and sink.props.get("api.alsa.pcm.stream", "playback") == "playback")):
        routed = playback_route(sink, devices[str(sink.props["device.id"])], card.key)
        if routed:
            route, gains, route_mute = routed
    if card.key == "zxr" and sink and alsa_pcm_number(sink) == "1":
        props = node_mixer_props(sink)
        gains, mute, positions = mixer_levels(props)
        if not route or positions != ("FL", "FR") or not route_identity(route):
            route = gains = volume = None
        else:
            gains, volume, rca_mute_available = zxr_card.software_level(props, gains, mute, route_mute)
    elif card.key == "ae9":
        # A confirmed ACP route supplies the authoritative levels below.
        volume = None
    else:
        volume = sink_volume(sink, gains, route_mute) if sink else None
    if card.key == "ae7":
        volume = ae7.playback_volume(volume, gains)
    node_rate, channels, node_format = negotiated_format(sink)
    optical_pcm = {"ae9": ae9_card.OPTICAL_PCM, "zxr": 4}.get(card.key)
    if optical_pcm is None:
        optical_nodes = [n for n in owned if n.id in sinks and ae9.output_kind(n.props) == "optical_out"]
    elif pcm_directory(card, f"pcm{optical_pcm}p").is_dir():
        optical_nodes = [n for n in owned if n.id in sinks and alsa_pcm_number(n) == str(optical_pcm)]
    else:
        optical_nodes = []
    optical = optical_nodes[0] if len(optical_nodes) == 1 else None
    path, soft = (observe_optical(card, pci, analog, optical_nodes, devices, default_sink, sinks)
                  if card.key == "zxr" else (None, None))
    optical_rate, _, optical_format = negotiated_format(optical)
    optical_gains, optical_muted, _ = mixer_levels(node_mixer_props(optical)) if optical else ((), None, ())
    default_output = ("analogique" if sink and sink is default_sink else
                      "optique" if optical and optical is default_sink
                      else None)
    monitor = None
    ae9_optical_monitor = None
    if route and pci and shutil.which("pw-record"):
        monitor = PlaybackMonitor(pci, route.serial, route.name, route.profile)
    activity = bool(sink and sink.info.get("state") == "running"
                    and any(sink.id in targets for targets in links.values()))
    inputs = capture_sources(card, pci, owned, devices, nodes)
    capture_clients = {n.id for n in nodes if n.props.get("media.class") == "Stream/Input/Audio"
                       and not ae9._true(n.props.get("openblaster.meter"))
                       and (card.key != "ae9" or n.info.get("state") == "running")}
    if card.key == "ae9":
        parent = None
        if len(parents) == 1:
            ident, info = parents[0]
            params = device_params(info, "Profile")
            profile = params[0][0].get("index") if params and len(params[0]) == 1 else None
            serial = (info.get("props") or {}).get("object.serial")
            if graph_index(profile) and object_serial(serial):
                routes = device_params(info, "Route")
                if routes:
                    # Exclude mutable gains from the identity of the active routes.
                    paths = tuple((r.get("index"), r.get("device"), r.get("name"), r.get("direction"))
                                  for r in routes[0])
                    parent = ident, profile, serial, params[0][0].get("name"), paths
        for output, input_, left, right in channel_links:
            for port, owner in ((left, output), (right, input_)):
                if graph_index(port) and port_nodes.get(port) not in (None, owner):
                    ports[port] = None
        if not parent:
            capture_clients.clear()
        if parent:
            monitor = ae9_playback_graph_monitor(sink, pci, parent, nodes, channel_links, ports, port_nodes)
            ae9_optical_monitor = ae9_playback_graph_monitor(optical, pci, parent, nodes, channel_links, ports, port_nodes)
    ae9_analog_route = (ae9_mint_analog_route(sink, parent, devices[str(parent[0])])
                        if card.key == "ae9" and parent and sink else None)
    ae9_levels = None
    if ae9_analog_route:
        ae9_levels = ae9_mint_route_levels(ae9_analog_route, devices[str(parent[0])])
        if ae9_levels:
            volume = volume_percent(ae9_levels[0]), ae9_levels[1]
    if card.key == "ae9" and ae9_levels is None and sink:
        volume = sink_volume(sink, gains, route_mute)
    # A pinned analog application can remain active after the default moved.
    app_route = route or ae9_analog_route or (path.analog_route if path and path.optical else None)
    applications = playback_applications(nodes, links, sinks, sink, app_route, topology,
                                         model=card.key, digital=path)
    default_capture = next((key for key, source in inputs.items()
                            if default_input and source.target.node_id == default_input.id), None)
    if card.key == "ae9":
        default_id = (default_input.id, default_input.props.get("object.serial")) if default_input else None
        for key, source in inputs.items():
            observation = parent, default_id
            inputs[key] = replace(source, target=replace(source.target, observation=observation))
    if clock_ambiguous or settings_objects != 1:
        clock.clear()
    linked_streams = ()
    if card.key == "zxr" and sink:
        linked_streams = tuple(
            app.serial for app in applications if app.serial is not None and app.sink_nodes == (sink.id,)
            and any(topology.get(node.id) == {sink.id}
                    and node.props.get("object.serial") == app.serial
                    and stereo_links(node.id, sink.id, channel_links, ports) for node in nodes)
        )
    return Session(
        default, sink.title if sink else None, volume,
        primary_input[0].title if len(primary_input) == 1 else None,
        tuple((app.title, app.destination) for app in applications), route,
        (channels or sink.props.get("audio.channels")) if sink else None,
        node_format, node_rate, optical.title if optical else None, gains,
        inputs, applications, monitor, activity, default_capture,
        next((clock[key] for key in ("clock.force-rate", "clock.rate")
              if type(clock.get(key)) is int and clock[key] > 0), None),
        default_output, wireplumber_seen, sink.id if sink else None,
        optical.id if optical else None, optical_rate, optical_format, rates.graph_clock(clock), linked_streams,
        optical_path=path, optical_levels=soft,
        ae9_capture_readers=(ae9_capture_readers(inputs, nodes, topology, channel_links, ports, port_nodes)
                             if card.key == "ae9" else ()),
        ae9_optical_monitor=ae9_optical_monitor,
        ae9_analog_route=ae9_analog_route,
        ae9_route_levels=ae9_levels,
        ae9_device=((parent[0], parent[2], parent[1], parent[3]) if card.key == "ae9" and parent else None),
        ae9_test_links=test_links(TEST_TOKEN.get(), sink, nodes, channel_links, topology, ports, port_nodes),
        ae9_mic_feedback=mic_feedback(inputs, nodes, topology, sinks, TEST_TOKEN.get()) if card.key == "ae9" else False,
        ae9_analog_channels=(ae9_graph_channels(sink, nodes, channel_links, ports, port_nodes)
                             if card.key == "ae9" else None),
        ae9_defaults=(tuple(default_names(entries, key) for key in (
            "default.audio.sink", "default.audio.source", "default.configured.audio.source"))
            if card.key == "ae9" and len(defaults) == 1 else ()),
        zxr_device=zxr_device,
        configured_sinks=(default_names(entries, "default.configured.audio.sink") if len(defaults) <= 1 else (None,)),
        rca_mute_available=rca_mute_available,
        analog_pcm=alsa_pcm_number(sink) if sink and card.key == "zxr" else None,
        optical_running=bool(optical and optical.info.get("state") == "running"),
        optical_silent=(soft.mute or soft.soft_mute or not any(soft.software + soft.advertised) if soft else
                        optical_muted is True or bool(optical_gains and not any(optical_gains))),
        capture_apps=(tuple(ae9_capture_apps(inputs, nodes, capture_clients, links, topology))
                      if card.key == "ae9" else ()),
        capture_client_nodes=tuple(sorted(source.target.node_id for source in inputs.values()
                                          if links.get(source.target.node_id, set()) & capture_clients)),
        capture_stereo_nodes=tuple(sorted(source.target.node_id for source in inputs.values() if any(
            stereo_links(source.target.node_id, client, channel_links, ports)
            for client in links.get(source.target.node_id, set()) & capture_clients))),
    )


def ae9_capture_apps(inputs, nodes, clients, links, topology):
    """Client levels belong to the stream. Never retarget it on a default change."""
    for node in nodes:
        if node.id not in clients:
            continue
        origins = {src for src, destinations in topology.items() if node.id in destinations}
        sources = [s for s in inputs.values() if node.id in links.get(s.target.node_id, ())]
        if not sources:
            continue
        gains, mute, channels = mixer_levels(node_mixer_props(node))
        serial = node.props.get("object.serial")
        source = sources[0].target
        target = None
        if (origins == {source.node_id} and source.binding and object_serial(serial)
                and sum(n.props.get("object.serial") == serial for n in nodes) == 1
                and graph_index(node.id) and (gains or mute is not None)):
            target = StreamTarget(node.id, serial, source.serial, model="ae9", capture=source)
        yield PlaybackApplication(node.props.get("application.name") or node.title,
                                  " / ".join(s.title for s in sources), negotiated_format(node)[0],
                                  target, gains, mute, channels=channels, serial=serial)


def application_stream(snapshot, target):
    if (target is None or snapshot.simulated or not snapshot.session or not snapshot.card
            or snapshot.card.key not in ("ae7", "zxr", "ae9") or snapshot.card.key != target.model or snapshot.generation is None
            or target.generation != snapshot.generation):
        return None
    if target.capture:
        source = snapshot.capture_target(target.capture.source)
        if target.model != "ae9" or not source or replace(source, generation=None) != target.capture:
            return None
        matches = [app for app in snapshot.session.capture_apps if app.target == target]
        return matches[0] if len(matches) == 1 else None
    if target.model == "ae9" and (snapshot.ae9_command_blocker(snapshot, "stream")
            or target.ae9_route != snapshot.session.ae9_analog_route or not route_identity(target.ae9_route)):
        return None
    entries = [entry for entry in snapshot.session.applications if entry.target == target]
    if len(entries) == 1 and not entries[0].system_sound:
        return entries[0]


def application_level(snapshot, target):
    entry = application_stream(snapshot, target)
    if entry:
        return entry.volumes, entry.muted, entry.channels


def ae9_level_request(snapshot, target, change):
    if isinstance(target, PlaybackTarget) and target.model == "ae9" and snapshot.playback_target() == target:
        return ((target.volume and change.keys() == {"percent"}
                 and type(change["percent"]) is int and 0 <= change["percent"] <= 100)
                or (target.mute and change.keys() == {"muted"} and type(change["muted"]) is bool)
                or (change.keys() == {"balance"} and type(change["balance"]) is int
                    and -100 <= change["balance"] <= 100 and can_balance(snapshot, target))
                or (change.keys() == {"channel_volume"} and can_ae9_channels(snapshot, target)
                    and isinstance(change["channel_volume"], tuple) and len(change["channel_volume"]) == 2
                    and change["channel_volume"][0] in ae9_channel_names(snapshot)
                    and type(change["channel_volume"][1]) is int and 0 <= change["channel_volume"][1] <= 100)
                or (change.keys() == {"trims"} and can_ae9_channels(snapshot, target)
                    and isinstance(change["trims"], tuple) and len(change["trims"]) == len(ae9_channel_names(snapshot))
                    and all(type(value) is int and 0 <= value <= 100 for value in change["trims"])
                    and max(change["trims"]) == 100))
    if isinstance(target, CaptureTarget) and target.model == "ae9" and change.keys() in ({"capture_key", "value"}, {"capture_key", "value", "voice_expected"}):
        return (ae9_capture_allowed(snapshot, target, change["capture_key"], change["value"])
                and ("voice_expected" not in change or change["voice_expected"] == ae9_voice_basis(snapshot)))
    if isinstance(target, StreamTarget) and target.model == "ae9" and change.keys() == {"application", "value"}:
        entry = application_stream(snapshot, target)
        if entry and (entry.muted is not None or target.capture):
            value = change["value"]
            return ((change["application"] == "volume" and bool(entry.volumes)
                     and type(value) is int and 0 <= value <= 100)
                    or (change["application"] == "mute" and entry.muted is not None and type(value) is bool))
    return False


def change_application(target, *, application, value, expected_level=None):
    return change_mixer(target, application, value, lambda snapshot: application_level(snapshot, target),
                        expected_level=expected_level)


def capture_binding(node, devices, key, *, ae9_input=False):
    device_id = node.props.get("device.id")
    slot = node.props.get("card.profile.device")
    device = devices.get(str(device_id), {})
    serial = (device.get("props") or {}).get("object.serial")
    params = device_params(device, "Profile", "Route")
    if params is None:
        return None, {}
    profiles, input_routes = params
    profile = profiles[0].get("index") if len(profiles) == 1 else None
    if not object_serial(serial) or not all(map(graph_index, (device_id, profile, slot))):
        return None, {}
    routes = [route for route in input_routes
              if route.get("direction") == "Input" and route.get("device") == slot]
    if not routes and (key == "what_u_hear" or ae9_input and key != "mic"):
        return CaptureBinding(device_id, serial, profile, slot, None, None), node_mixer_props(node)
    if len(routes) == 1:
        route = routes[0]
        index, name = route.get("index"), route.get("name")
        props = route.get("props") or {}
        # The ACP microphone and the independent mix capture must never share a write.
        if (graph_index(index) and isinstance(name, str) and isinstance(props, dict)
                and (name == "analog-input") == (key == "mic")
                and (route.get("profile") is None or route["profile"] == profile)):
            return CaptureBinding(device_id, serial, profile, slot, index, name), props
    return None, {}

def alsa_pcm_number(node):
    return alsa_pcm_from_props(node.props)


def alsa_pcm_from_props(props):
    """Return the PCM number, an empty string if absent, or None on conflict."""
    path = alsa_hardware_path(props)
    numbers = {str(value) for value in (props.get("api.alsa.pcm.device"),
                                       props.get("alsa.device"), path[2] if path else None)
               if value not in (None, "")}
    if not numbers:
        return ""
    if len(numbers) == 1 and (number := next(iter(numbers))).isascii() and number.isdecimal():
        return number
    return None


def zxr_stereo_mix(node, devices, all_nodes):
    props = node.props
    device = devices.get(str(props.get("device.id")), {})
    profiles = device_params(device, "Profile")
    if not profiles or len(profiles[0]) != 1:
        return False
    profile = profiles[0][0]
    if (not graph_index(profile.get("index"))
            or not zxr_card.stereo_mix_profile(profile, node)
            or sum(n.props.get("object.serial") == props["object.serial"] for n in all_nodes) != 1):
        return False
    params = device_params(node.info, "Format", "Props")
    if not params:
        return False
    formats, controls = params
    observed = negotiated_format(node) if formats else None
    return zxr_card.stereo_mix_format(props, formats, controls, observed)


def capture_sources(card, pci, nodes, devices, all_nodes):
    if card.key not in ("ae7", "zxr", "ae9") or not pci:
        return {}
    sources = {}
    pcms = {"zxr": ZXR_CAPTURE_PCMS, "ae7": CAPTURE_PCMS, "ae9": ae9_card.CAPTURE_PCMS}[card.key]
    bound_sources = {"zxr": zxr_card.BOUND_CAPTURE_SOURCES, "ae7": ae7.BOUND_CAPTURE_SOURCES}.get(card.key, ())
    for key, device in pcms.items():
        if card.key != "ae7" and not pcm_directory(card, f"pcm{device}c").is_dir():
            continue
        matches = [
            node for node in nodes if node.props.get("media.class") == "Audio/Source"
            and node.props.get("api.alsa.pcm.stream", "capture" if card.key != "ae7" else None) == "capture"
            and alsa_pcm_number(node) == str(device)
            and (card.key != "ae7" or ae9.input_kind(node.props) == key)
        ]
        if len(matches) != 1:
            continue
        node = matches[0]
        serial = node.props.get("object.serial")
        if not graph_index(node.id) or not object_serial(serial):
            continue
        if card.key == "ae9" and sum(other.props.get("object.serial") == serial for other in all_nodes) != 1:
            continue
        if card.key == "ae9":
            binding, props = capture_binding(node, devices, key, ae9_input=True)
        else:
            binding, props = capture_binding(node, devices, key) if key in bound_sources else (None, {})
        node_props = node_mixer_props(node)
        gains, muted, channels = mixer_levels(props if binding else node_props)
        target = CaptureTarget(card.id, pci, key, node.id, serial, binding=binding, model=card.key)
        if card.key == "ae9":
            # ACP can expose a six-position map with only two gain values.
            # The PCM map and gain capabilities are independent.
            raw_map = node_props.get("channelMap")
            positions = tuple(raw_map) if isinstance(raw_map, list) else ()
            layout = ae9_playback_layout(node)
            formats = (node.info.get("params") or {}).get("Format")
            if formats:
                positions = (layout[1] or layout[0]) if layout else ()
                if (not layout and isinstance(formats, list) and len(formats) == 1
                        and isinstance(formats[0], dict) and "position" not in formats[0]
                        and formats[0].get("mediaSubtype", "raw") == "raw"
                        and negotiated_format(node)[1:] in ((2, "S32LE"), (2, "S32_LE"))):
                    positions = ae9_card.STEREO_CHANNELS
            elif not positions and node.props.get("audio.channels", 2) == 2:
                positions = ae9_card.STEREO_CHANNELS
            if positions != ae9_card.STEREO_CHANNELS and not (
                    key == "what_u_hear" and len(positions) == 6 and
                    all(isinstance(name, str) for name in positions)
                    and set(positions) == set(ae9_card.SURROUND_CHANNELS)):
                positions = ()
            unique = sum(other.name == node.name for other in all_nodes) == 1
            target = replace(target, channels=positions, name=node.name if unique else "")
        sources[key] = CaptureSource(
            target, node.title,
            node.info.get("state", ""), gains or None, muted, channels,
            negotiated_format(node) if card.key != "ae7" else (None, None, None),
            stereo_mix=card.key == "zxr" and key == "what_u_hear" and zxr_stereo_mix(node, devices, all_nodes),
        )
    return sources


def ae9_voice_basis(snapshot):
    if snapshot.card:
        return tuple(snapshot.card.capture_settings.get(key)
                     for key in (*ae9_card.VOICE_CHOICES, "monitor"))


def ae9_voice_unchanged(reader, before):
    controls = {key: ae9_card.CAPTURE_CONTROLS[key]
                for key in (*ae9_card.VOICE_CHOICES, "monitor")}
    current = read_settings(reader, controls, ae9_observation=True)
    return tuple(current.get(key) for key in controls) == ae9_voice_basis(before)


def ae9_monitor_start_unchanged(reader, before):
    if not ae9_voice_unchanged(reader, before):
        return False
    playback = {k: ae9_card.PLAYBACK_CONTROLS[k] for k in
                ("output", "master_volume", "master_switch", "direct", "line_virtual", "acm_headphones")}
    capture = {k: ae9_card.CAPTURE_CONTROLS[k] for k in ("mic_gain", "mic_volume", "phantom", "mic_jack")}
    return (read_settings(reader, playback, ae9_observation=True) ==
            {k: before.card.settings[k] for k in playback if k in before.card.settings}
            and read_settings(reader, capture, ae9_observation=True) ==
            {k: before.card.capture_settings[k] for k in capture if k in before.card.capture_settings})


def ae9_voice_choices(snapshot, key):
    settings = snapshot.card.capture_settings
    if any(not settings.get(k) or settings[k].inactive or settings[k].value not in values
           for k, values in ae9_card.VOICE_CHOICES.items()):
        return ()
    if ae9_card.active_value(settings, "monitor") is not False:
        return ()
    if key != "voice" and ae9_card.active_value(settings, "voice") is not True:
        return ()
    pcm, _ = snapshot.card.capture_formats.get("mic", (None, None))
    allowed = []
    for value in ae9_card.VOICE_CHOICES[key]:
        updated = dict(settings, **{key: replace(settings[key], value=value)})
        # cv_apply cannot route a running 96 kHz ADC into the voice processor.
        if (pcm and pcm[0] != 48000 and ae9_card.voice_wanted(updated)
                and value not in (False, "Off", "Neutral") and value != settings[key].value):
            continue
        allowed.append(value)
    return tuple(allowed)


def capture_choices(snapshot, key):
    target = snapshot.capture_target("mic")
    if snapshot.generation is None or not target:
        return ()
    if target.model == "ae7" and (not target.binding or target.binding.route is None):
        return ()
    settings = snapshot.card.capture_settings
    setting = settings.get(key)
    if not setting or not setting.writable or key == "mic_jack":
        return ()
    if snapshot.card.key == "ae9":
        if (key in ae9_card.CAPTURE_WRITES and not setting.inactive and snapshot.card.driver == "0.14.1-zxr"
                and setting.choices == ae9_card.CAPTURE_WRITES[key]):
            if key in ae9_card.VOICE_CHOICES:
                return ae9_voice_choices(snapshot, key)
            if key == "monitor":
                if setting.value is True:
                    return (False,)
                permission = LISTEN_PERMISSION.get()
                return (True,) if permission and permission == ae9_listen_basis(snapshot) else ()
            return setting.choices
        return ()
    if snapshot.card.key == "zxr":
        return zxr_card.capture_choices(settings, key, setting)
    return ae7.capture_choices(settings, key, setting)


def capture_level(snapshot, key):
    if snapshot.card and snapshot.card.key == "zxr" and key == "mic":
        return zxr_card.microphone_level(snapshot.card)
    source = snapshot.capture_source(key)
    if source and (source.gains or source.muted is not None):
        return volume_percent(source.gains), source.muted


def capture_balance(snapshot, key):
    if snapshot.card and snapshot.card.key == "zxr" and key == "mic":
        return stereo_balance(zxr_gains(snapshot.card.mic_channels, zxr_card.MIC_MAX))
    source = snapshot.capture_source(key)
    if source and source.channels == ("FL", "FR"):
        return stereo_balance(source.gains)


def capture_session_controls(snapshot, key, operation="volume"):
    target = snapshot.capture_target(key)
    if not target or target.generation is None or target.generation != snapshot.generation or not target.binding:
        return False
    if target.model == "zxr":
        return (snapshot.card.mic_switch_writable if operation == "mute" else
                snapshot.card.mic_writable and bool(snapshot.card.mic_channels))
    source = snapshot.capture_source(key)
    if operation == "mute":
        return source.muted is not None
    if operation == "balance":
        return capture_balance(snapshot, key) is not None
    return bool(source.gains) and (target.model == "ae9" or source.muted is not None)


def capture_mixer_level(snapshot, target):
    if (not target or not target.binding or target.generation is None
            or target.generation != snapshot.generation or snapshot.capture_target(target.source) != target):
        return None
    source = snapshot.capture_source(target.source)
    return source.gains or (), source.muted, source.channels


def scaled_gains(gains, percent):
    peak = max(gains)
    # PipeWire's linear gains are the cube of the PulseAudio/WirePlumber scale.
    requested = (round(percent * 65536 / 100) / 65536) ** 3
    return tuple(requested * (gain / peak if peak else 1.) for gain in gains)


def remember_mixer_balances(writer, snapshot):
    current = {}
    session = snapshot.session
    levels = [(source.target, source.gains, source.channels) for source in session.inputs.values()
              if source.target.binding]
    levels.extend((entry.target, entry.volumes, entry.channels)
                  for entry in (*session.applications, *session.capture_apps) if entry.target)
    digital = optical_target(snapshot)
    if digital and session.optical_levels:
        levels.append((digital, session.optical_levels.software, ("FL", "FR")))
    playback = snapshot.playback_target()
    if playback and playback.volume and route_binding(playback):
        if playback.model == "ae9":
            gains, _, channels = session.ae9_route_levels
            levels.append((playback, gains, channels))
        else:
            levels.append((playback, session.stereo_gains, ("FL", "FR")))
    for target, gains, channels in levels:
        if gains and max(gains):
            current[target] = channels, gains
        elif gains:
            previous = writer.mixer_balances.get(target)
            if previous and previous[0] == channels:
                current[target] = previous
    writer.mixer_balances = current


def balance_reference(target, gains, channels):
    writer = CURRENT.get()
    remembered = writer.mixer_balances.get(target) if writer else None
    return remembered[1] if gains and not max(gains) and remembered and remembered[0] == channels else gains


def confirmed_gains(actual, expected):
    return len(actual) == len(expected) and all(
        abs(math.cbrt(left) - math.cbrt(right)) <= .01 for left, right in zip(actual, expected)
    )


def level_readback(snapshot, target, key):
    if not snapshot or not snapshot.card:
        return None
    if isinstance(target, OpticalPath):
        if key in ("volume", "mute") and target == optical_target(snapshot) and target.pcm:
            if key == "mute" and snapshot.session.zxr_device != (*target.device, target.profile):
                return None
            return snapshot.session.optical_levels
        return None
    if isinstance(target, StreamTarget):
        stream = application_stream(snapshot, target)
        if stream:
            return (stream.muted,) if key == "mute" else (stream.volumes,)
    elif isinstance(target, CaptureTarget):
        if snapshot.capture_target(target.source) != target:
            return None
        if key == "mute":
            level = capture_level(snapshot, target.source)
            return (level[1],) if level else None
        if key in ("volume", "balance"):
            if target.model == "zxr" and target.source == "mic":
                return (snapshot.card.mic_channels,)
            current = capture_mixer_level(snapshot, target)
            return (current[0],) if current else None
        return snapshot.card.capture_settings.get(key)
    elif isinstance(target, PlaybackTarget) and snapshot.playback_target() == target:
        if target.model == "ae9":
            if key in ae9_card.DSP_CONTROLS or key in ae9_card.SETUP_RANGES:
                return snapshot.card.settings.get(key)
            return ae9_master_basis(snapshot) if key in ("volume", "mute", "balance") and target.volume else None
        if key == "mute":
            level = playback_level(snapshot)
            if rca_direct(snapshot):
                return (level[1], snapshot.session.stereo_gains) if level and target.mute else None
            return (level[1],) if level else None
        if key in ("volume", "balance"):
            return (playback_gains(snapshot),)
        return snapshot.card.settings.get(key)


def change_mixer(target, key, value, read, *, expected_level=None):
    before = observe()
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    initial = read(before)
    writer = CURRENT.get()
    if initial is None or not writer:
        return before, tr("Request canceled: the input or stream is no longer confirmed.")
    old_gains, old_mute, channels = initial
    gains = muted = None
    # Channel volumes and mute are independent SPA Props on capture endpoints.
    capture_stream = isinstance(target, StreamTarget) and target.capture is not None
    gain_capable = old_mute is not None or (target.model == "ae9" and
                                          (isinstance(target, CaptureTarget) or capture_stream))
    if key == "mute" and type(value) is bool and old_mute is not None:
        if value == old_mute:
            return before, None
        muted = value
    elif key == "volume" and type(value) is int and 0 <= value <= 100 and old_gains and gain_capable:
        if value == volume_percent(old_gains):
            return before, None
        gains = scaled_gains(balance_reference(target, old_gains, channels), value)
    elif (key == "balance" and isinstance(target, CaptureTarget) and type(value) is int
          and -100 <= value <= 100 and channels == ("FL", "FR") and old_gains
          and max(old_gains) > 0 and gain_capable):
        if value == stereo_balance(old_gains):
            return before, None
        gains = route_gains(math.cbrt(max(old_gains)), value)
    else:
        return before, tr("Setting unavailable on this mixer strip.")

    binding = target.binding if isinstance(target, CaptureTarget) else None
    on_route = binding is not None and binding.route is not None
    ae9_route = target.ae9_route if isinstance(target, StreamTarget) and target.model == "ae9" else None
    parent = ((ae9_route.device_id, ae9_route.device_serial) if ae9_route else
              (binding.device_id, binding.serial) if binding else (0, 0))
    scope = {"ae9_scope": "stream"} if ae9_route else {}
    if target.model == "ae9" and binding:
        scope = {"ae9_scope": "capture_route" if on_route else "capture_node"}
    if capture_stream:
        parent = target.capture.binding.device_id, target.capture.binding.serial
        scope = {"ae9_scope": "capture_stream"}
    try:
        with writer.bound(target.generation, target.node_id, target.serial, *parent, **scope) as connection:
            revision = writer.watch_mixer(connection, on_route=on_route, watch_links=2 if capture_stream else binding is None)
            fresh = observe()
            if read(fresh) != initial:
                return fresh, tr("The level, mute state, or target changed in the meantime.")
            writer.enqueue_mixer(connection, revision, binding.route if on_route else 0,
                                 binding.slot if binding else 0, gains=gains, muted=muted)
            writer.finish(connection)
    except WriteRefused as error:
        return observe(), str(error)

    after = observe()
    level = read(after)
    if level is None:
        return after, tr("The target changed after the command was sent. Result unknown.")
    actual, is_muted, actual_channels = level
    if (actual_channels != channels or not confirmed_gains(actual, old_gains if gains is None else gains)
            or is_muted != (old_mute if muted is None else muted)):
        return after, tr("The observed level or mute state differs from the expected values.")
    return after, None

def commit_alsa(writer, target, handle, card, ctl, element):
    # Already inside the PipeWire and emission locks. No round trip here.
    def admit():
        # Consume the single-use prepared element even on refusal. No fallback
        # through Mixer.set's default writer or the unguarded IEC958 setter.
        if target.model not in ("ae7", "zxr") or card.key != target.model or card.id != target.alsa:
            raise WriteRefused(tr("ALSA write refused."))
        if writer.closing.is_set() or writer.generation != target.generation:
            raise WriteRefused(tr("Audio connection renewed. Request canceled."))

    return handle.write_prepared(ctl, element, card=(card.index, card.id), admit=admit)


def alsa_set(handle, name, value, target, *, validate):
    handle.set(name, value, write=lambda ctl, element: write_ae7_bound(handle, target, validate, ctl, element))


def write_ae7_bound(handle, target, validate, ctl, element, *, expected_clock=None):
    """Check the target and ALSA prerequisites after preparing the element."""
    writer = CURRENT.get()
    playback = isinstance(target, PlaybackTarget)
    if not writer or target.generation is None:
        raise WriteRefused(tr("Audio connection unconfirmed."))
    if playback and route_binding(target):
        route = target.route
        identity = route.node_id, route.serial, route.device_id, route.device_serial
    elif not playback and target.binding and target.binding.route is not None:
        identity = target.node_id, target.serial, target.binding.device_id, target.binding.serial
    else:
        raise WriteRefused(tr("AE-7 route unconfirmed."))
    with writer.bound(target.generation, *identity) as connection:
        revision = writer.watch_mixer(connection, on_route=True, watch_links=False)
        fresh = observe()
        selected = fresh.playback_target() if playback else fresh.capture_target(target.source)
        if (target.model != "ae7" or selected != target or not validate(fresh)
                or not (card := alsa_target_card(target, "ae7"))):
            raise WriteRefused(tr("The card, route or setting changed before the ALSA command."))
        return writer.write_alsa_bound(connection, revision, target.generation, playback,
                                       partial(commit_alsa, writer, target, handle, card), ctl, element,
                                       expected_clock=expected_clock)


def zxr_output_guard(handle):
    setting = read_settings(handle, {"output": ZXR_PLAYBACK_CONTROLS["output"]}).get("output")
    return setting.value if setting else None


def zxr_binding(target):
    if isinstance(target, PlaybackTarget):
        route = target.route
        return route.node_id, route.serial, route.device_id, route.device_serial, route.profile, route.profile_device
    binding = target.binding
    return target.node_id, target.serial, binding.device_id, binding.serial, binding.profile, binding.slot


def write_zxr_control(before, target, name, value, expected, read=None, *, qualify=None, watch_links=False,
                      expected_clock=None):
    """Write one ALSA control while the corresponding PipeWire identity is bound."""
    writer = CURRENT.get()
    playback = isinstance(target, PlaybackTarget)
    if not writer or not target or target.model != "zxr" or target.generation is None or expected is None:
        return before, tr("ALSA control unavailable.")
    if read is None:
        read = zxr_setting_reader("output")

    def selected(snapshot):
        return snapshot.playback_target() if playback else snapshot.capture_target("mic")

    def setting_for(card):
        controls = ZXR_PLAYBACK_CONTROLS if playback else ZXR_CAPTURE_CONTROLS
        values = card.settings if playback else card.capture_settings
        return next((values.get(key) for key, (control, _) in controls.items() if control == name), None)

    def available(card):
        if name == MASTER:
            return card.master_writable
        if name == MASTER_SWITCH:
            return card.switch_writable
        if name == ZXR_MIC_LEVEL:
            return card.mic_writable
        if name == ZXR_MIC_SWITCH:
            return card.mic_switch_writable
        setting = setting_for(card)
        return setting and setting.writable and not setting.inactive

    def current_value(snapshot):
        card = snapshot.card
        if name == MASTER:
            return card.master_channels
        if name == MASTER_SWITCH:
            return card.master_enabled
        if name == ZXR_MIC_LEVEL:
            return card.mic_channels
        if name == ZXR_MIC_SWITCH:
            return card.mic_enabled
        setting = setting_for(card)
        return setting.value if setting else None

    try:
        with writer.bound(target.generation, *zxr_binding(target)[:4]) as connection:
            revision = writer.watch_mixer(connection, on_route=True, watch_links=watch_links)
            if qualify:
                fresh = observe()
                if selected(fresh) != target or not qualify(fresh):
                    return fresh, tr("The target or ALSA setting changed in the meantime.")
            if not alsa_target_card(target, "zxr"):
                return observe(), tr("Request canceled: the card changed.")
            handle = mixer.Mixer(target.alsa)
            try:
                if read(handle) != expected:
                    return observe(), tr("The ALSA control changed or is unavailable.")
                if playback and zxr_output_guard(handle) != before.card.settings["output"].value:
                    return observe(), tr("The ALSA port changed before the command was sent.")
                if value != expected or name == "EQ Preset":
                    def send(ctl, element):
                        fresh = observe()
                        if (selected(fresh) != target or current_value(fresh) != expected
                                or not available(fresh.card) or qualify and not qualify(fresh)
                                or not (card := alsa_target_card(target, "zxr"))):
                            raise WriteRefused(tr("The target or ALSA setting changed in the meantime."))
                        if playback and fresh.card.settings.get("output") != before.card.settings.get("output"):
                            raise WriteRefused(tr("The ALSA output changed in the meantime."))
                        if expected_clock is not None:
                            check_clock(target, fresh, expected_clock)
                        return writer.write_alsa_bound(connection, revision, target.generation, playback,
                                                       partial(commit_alsa, writer, target, handle, card), ctl, element,
                                                       expected_clock=expected_clock)
                    handle.set(name, value, write=send)
            finally:
                handle.close()
    except WriteRefused as error:
        return observe(), str(error)
    except mixer.CardLost:
        raise
    except (OSError, ValueError) as error:
        LOG.debug("Écriture ZxR %s refusée · %s", name, error)
        return observe(), tr("ALSA write refused.")
    after = observe()
    current = selected(after)
    same = current == target if name not in (zxr_card.OUTPUT_SELECT, zxr_card.DIRECT_OUTPUT) else zxr_same_playback_route(after, target)
    if not same:
        return after, tr("The target changed after the command was sent. Command unconfirmed.")
    if current_value(after) != value:
        return after, tr("The observed ALSA value differs from the request.")
    return after, None


def zxr_same_playback_route(snapshot, target):
    card, session = snapshot.card, snapshot.session
    route = session.playback_route if session else None
    if (not card or not card.pcm_confirmed or not route or not route.profile_confirmed
            or snapshot.generation != target.generation
            or (card.key, card.alsa, card.pci) != (target.model, target.alsa, target.pci)):
        return False
    return zxr_binding(replace(target, route=route)) == zxr_binding(target)


def rca_direct(snapshot):
    card, session = snapshot.card, snapshot.session
    route = session.playback_route if session else None
    return bool(card and card.key == "zxr" and route and route.output == RCA_DIRECT
                and session.default_output == "analogique" and session.analog_node == route.node_id
                and zxr_card.rca_stereo(card, session) and requested_processing(card) == "Direct")


def playback_gains(snapshot):
    if uses_pcm1(snapshot):
        return snapshot.session.stereo_gains if rca_direct(snapshot) else None
    if snapshot.card and snapshot.card.key == "zxr" and not snapshot.simulated:
        return zxr_gains(snapshot.card.master_channels, zxr_card.MASTER_MAX)
    if snapshot.card and snapshot.card.key == "ae9":
        levels = snapshot.session.ae9_route_levels if snapshot.session else None
        if levels and ae9_session_level(snapshot):
            return levels[0]
        return None
    return snapshot.session.stereo_gains if snapshot.session else None


def playback_level(snapshot):
    if uses_pcm1(snapshot):
        return snapshot.session.volume if rca_direct(snapshot) else None
    if snapshot.card and snapshot.card.key == "zxr" and not snapshot.simulated:
        return zxr_card.master_level(snapshot.card)
    if snapshot.card and snapshot.card.key == "ae9":
        if ae9_session_level(snapshot):
            return snapshot.session.volume
        return ae9_card.master_level(snapshot.card)
    return snapshot.session.volume if snapshot.session else None


def ae9_session_level(snapshot):
    session = snapshot.session
    return bool(session and session.ae9_route_levels and session.ae9_analog_route
                and session.ae9_analog_route.output == snapshot.card.requested_output
                and ae9_levels_agree(snapshot))


def ae9_levels_agree(snapshot):
    levels, raw, enabled = ae9_master_basis(snapshot)
    if not levels or type(raw) is not int or not 0 <= raw <= ae9_card.MASTER_MAX or type(enabled) is not bool:
        return False
    gains, muted, channels = levels
    if (not gains or channels != ae9_channel_names(snapshot) or len(gains) != len(channels)
            or muted is not (not enabled)):
        return False
    peak = math.cbrt(max(gains))
    if peak == 0:
        return ae9_card.master_raw_to_pct(raw) < .005
    return abs(raw - ae9_card.master_pct_to_raw(peak)) <= 1


def writable_zxr_stereo(handle, name, maximum):
    values, writable = stereo_control(handle, name, maximum)
    return values if writable else None


def writable_zxr_switch(handle, name):
    value, writable = master_control(handle, name, mixer.TYPE_BOOLEAN)
    return value if writable else None


def change_zxr_stereo(before, target, name, channels, maximum, *, percent=None, balance=None):
    cache = CURRENT.get().zxr_levels
    cache_key = target.model, isinstance(target, PlaybackTarget)
    previous_target, previous_readback, reference = cache.get(cache_key, (None, (), ()))
    if previous_target != target or previous_readback != channels:
        reference = channels
        cache.pop(cache_key, None)
    if percent is not None and name == ZXR_MIC_LEVEL:
        peak = round(percent * maximum / 100)
        values = zxr_stereo_peak(reference, peak)
    else:
        values = zxr_stereo_levels(reference if percent is not None else channels, maximum,
                                   percent=percent, balance=balance)
    after, error = write_zxr_control(before, target, name, values, channels,
                                    lambda handle: writable_zxr_stereo(handle, name, maximum))
    if error is None:
        cache[cache_key] = target, values, reference if percent is not None else values
    return after, error


def change_zxr_playback(before, target, *, percent, muted, balance, trims):
    if before.playback_target() != target:
        return before, tr("Request canceled: the output changed or is no longer confirmed.")
    if sum(value is not None for value in (percent, muted, balance, trims)) != 1:
        return before, tr("Level control unavailable.")
    card = before.card
    if type(muted) is bool and target.mute:
        return write_zxr_control(before, target, MASTER_SWITCH, not muted, card.master_enabled,
                                 lambda handle: writable_zxr_switch(handle, MASTER_SWITCH))
    if (isinstance(trims, tuple) and len(trims) == 2
            and all(type(value) is int and 0 <= value <= 100 for value in trims) and max(trims) == 100):
        balance = trims[1] - trims[0]
    if target.volume and (type(percent) is int and 0 <= percent <= 100
                          or type(balance) is int and -100 <= balance <= 100):
        channels = card.master_channels
        if percent is not None and playback_level(before)[0] == percent:
            return before, None
        writer = CURRENT.get()
        if writer and (percent is not None or can_balance(before, target)):
            return change_zxr_stereo(before, target, MASTER, channels, zxr_card.MASTER_MAX, percent=percent, balance=balance)
    return before, tr("Level control unavailable.")


def change_zxr_capture(target, key, value, *, expected_level=None):
    before = observe()
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    card = before.card
    if before.capture_target("mic") != target:
        return before, tr("Request canceled: the ACM microphone is no longer confirmed.")
    if key == "mute" and type(value) is bool and card.mic_switch_writable:
        return write_zxr_control(before, target, ZXR_MIC_SWITCH, not value, card.mic_enabled,
                                 lambda handle: writable_zxr_switch(handle, ZXR_MIC_SWITCH))
    if card.mic_writable and CURRENT.get() and type(value) is int:
        if key == "volume" and 0 <= value <= 100:
            return change_zxr_stereo(before, target, ZXR_MIC_LEVEL, card.mic_channels, zxr_card.MIC_MAX, percent=value)
        if key == "balance" and -100 <= value <= 100 and capture_balance(before, "mic") is not None:
            return change_zxr_stereo(before, target, ZXR_MIC_LEVEL, card.mic_channels, zxr_card.MIC_MAX, balance=value)
    if key == "mic_gain" and type(value) is int and value in capture_choices(before, key):
        name, kind = ZXR_CAPTURE_CONTROLS[key]

        def read_gain(handle):
            setting = read_settings(handle, {key: (name, kind)}).get(key)
            if setting and setting.writable and setting.choices == (0, 1, 2, 3):
                return setting.value

        return write_zxr_control(before, target, name, value, card.capture_settings[key].value, read_gain)
    if any(type(value) is type(choice) and value == choice for choice in capture_choices(before, key)):
        guards = tuple((guard, card.capture_settings.get(guard))
                       for guard in ("voice", zxr_capture_prerequisite(key)) if guard and guard != key)
        return write_zxr_control(before, target, ZXR_CAPTURE_CONTROLS[key][0], value,
                                 card.capture_settings[key].value,
                                 zxr_setting_reader(key, capture=True, guards=guards,
                                                    choice=value if key == "morph" else None),
                                 qualify=lambda fresh: value in capture_choices(fresh, key))
    return before, tr("Microphone setting unavailable.")


def card_lost_snapshot():
    if writer := CURRENT.get():
        writer.invalidate_card()
    return Snapshot(None, CARD_LOST)


def refuse_on_card_loss(operation):
    @wraps(operation)
    def apply(*args, **kwargs):
        try:
            snapshot, message = operation(*args, **kwargs)
        except mixer.CardLost:
            snapshot = card_lost_snapshot()
            message = None
        if snapshot.status == CARD_LOST:
            return snapshot, tr("Sound card lost during the command. Result unconfirmed.")
        return snapshot, message
    return apply


def ae9_capture_allowed(snapshot, target, key, value):
    if not target or target != snapshot.capture_target(target.source):
        return False
    if key == "default":
        defaults = snapshot.session.ae9_defaults
        return (snapshot.session.wireplumber_seen and isinstance(target.name, str) and target.name
                and "\x00" not in target.name and len(defaults) == 3
                and len(defaults[1]) == 1 and bool(defaults[1][0]) and len(defaults[2]) <= 1
                and None not in defaults[2] and defaults[1] != (target.name,) and value == defaults)
    if key in ("volume", "mute", "balance"):
        return (capture_session_controls(snapshot, target.source, key)
                and (type(value) is bool if key == "mute" else
                     type(value) is int and (-100 if key == "balance" else 0) <= value <= 100))
    return target.source == "mic" and any(type(value) is type(v) and value == v
                                          for v in capture_choices(snapshot, key))


def change_ae9_default(before, target, expected):
    writer = CURRENT.get()
    binding = target.binding
    try:
        with writer.bound(target.generation, target.node_id, target.serial, binding.device_id,
                          binding.serial, ae9_scope="source") as connection:
            revision = writer.watch_route(connection, Operation.AE9_SOURCE)
            fresh = observe()
            if (not ae9_capture_allowed(fresh, target, "default", expected)
                    or fresh.ae9_command_blocker(before, "identity")):
                return fresh, tr("Request canceled: the input is no longer confirmed.")
            writer.enqueue(connection, revision, Operation.AE9_SOURCE, expected[1][0], target.name)
            writer.finish(connection)
            deadline = time.monotonic() + 3
            while True:
                after = observe()
                current = after.capture_target(target.source)
                if (not current or replace(current, observation=target.observation) != target
                        or after.ae9_command_blocker(before, "identity")):
                    break
                if (after.session.default_capture == target.source and
                        after.session.ae9_defaults[1:] == ((target.name,), (target.name,))):
                    return after, None
                if time.monotonic() >= deadline:
                    break
                revision = writer.wait_route_event(connection, revision)
            return after, tr("The readable value differs from the requested value.")
    except WriteRefused as error:
        return observe(), str(error)


@refuse_on_card_loss
def change_capture(target, *, key, value, expected_level=None, voice_expected=None):
    if target and target.model == "ae9":
        before = observe()
        if (not CURRENT.get() or not ae9_capture_allowed(before, target, key, value)
                or expected_level is not None and level_readback(before, target, key) != expected_level):
            return before, tr("Request canceled: the input is no longer confirmed.")
        if key == "default":
            return change_ae9_default(before, target, value)
        if key in ae9_card.CAPTURE_WRITES:
            group = key in ae9_card.VOICE_CHOICES or key == "monitor"
            if group and voice_expected is not None and voice_expected != ae9_voice_basis(before):
                return before, tr("The microphone setting changed in the meantime.")
            expected = ae9_voice_basis(before) if group else before.card.capture_settings[key]
            return change_ae9_scalar(before, target, key, value, expected)
    if target and target.model == "zxr":
        return change_zxr_capture(target, key, value, expected_level=expected_level)
    if key in ("mute", "volume", "balance"):
        return change_mixer(target, key, value, lambda snapshot: capture_mixer_level(snapshot, target),
                            expected_level=expected_level)
    before = observe()
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    card = before.card
    if not target or card is None or target.generation is None or before.capture_target(target.source) != target:
        return before, tr("Request canceled: the input is no longer confirmed.")
    if target.source == "mic":
        if not any(type(value) is type(choice) and value == choice for choice in capture_choices(before, key)):
            return before, tr("Microphone setting unavailable.")
        old = card.capture_settings[key]
        if old.value == value:
            return before, None
        if not alsa_target_card(target, "ae7"):
            return before, tr("Request canceled: the card changed.")
        try:
            handle = mixer.Mixer(target.alsa)
            try:
                current = read_settings(handle, CAPTURE_CONTROLS)
                if current.get(key) != old or current.get("voice") != card.capture_settings.get("voice"):
                    return observe(), tr("The microphone setting changed in the meantime.")
                alsa_set(handle, CAPTURE_CONTROLS[key][0], value, target, validate=lambda fresh: (
                    fresh.card.capture_settings.get(key) == old
                    and fresh.card.capture_settings.get("voice") == card.capture_settings.get("voice")
                    and value in capture_choices(fresh, key)))
            finally:
                handle.close()
        except WriteRefused as error:
            return observe(), str(error)
        except mixer.CardLost:
            raise
        except (OSError, ValueError):
            return observe(), tr("Microphone control write refused.")
    else:
        return before, tr("Setting unavailable for this input.")

    after = observe()
    card = after.card
    if card is None or after.capture_target(target.source) != target:
        return after, tr("The input changed during adjustment.")
    setting = card.capture_settings.get(key)
    confirmed = setting is not None and setting.value == value
    raw = card.capture_settings.get("mic_volume") if target.source == "mic" else None
    LOG.debug("Entrée %s · demande %s=%r · volume PipeWire relu=%r · Capture Volume ALSA=%r · confirmé=%s.",
              target.source, key, value, capture_level(after, target.source), raw.value if raw else None,
              confirmed)
    return after, None if confirmed else tr("The requested value could not be confirmed.")


def observe():
    writer = CURRENT.get()
    environment = session_environment()
    generation = writer.begin_observation(environment) if writer else None
    token = READ_ENV.set(environment)
    try:
        snapshot = observe_audio()
    finally:
        READ_ENV.reset(token)
    if writer and snapshot.card and snapshot.card.key == "zxr" and (key := rate_card_key(snapshot.card)):
        try:
            policy = rates.policy_for(key)
        except (OSError, ValueError):
            policy = None
        snapshot = replace(snapshot, rate_policy=policy, core_generation=writer.core_generation)
    if writer:
        card, session = snapshot.card, snapshot.session
        no_route = (card and card.key in ("ae7", "zxr") and session and session.analog_node is None
                    and not session.inputs and session.playback_route is None)
        if not card or not card.mixer_readable or not session or no_route:
            if (no_route and card.mixer_readable and session.zxr_device
                    and session.zxr_device[:2] == MINT_PROFILE_DEVICE.get()):
                # Only a confirmed profile command may wait through a node gap.
                writer.clear_card_readbacks()
            else:
                if snapshot.status != CARD_LOST:
                    writer.invalidate_card()
                return snapshot
    if writer and not writer.closing.is_set() and generation is not None and writer.matches(generation):
        session = snapshot.session
        if session:
            inputs = {key: replace(source, target=replace(source.target, generation=generation))
                      for key, source in session.inputs.items()}
            applications = tuple(
                replace(entry, target=replace(entry.target, generation=generation)) if entry.target else entry
                for entry in session.applications
            )
            monitor = session.monitor
            if monitor:
                monitor = replace(monitor, generation=generation)
            capture_apps = tuple(replace(app, target=replace(app.target, generation=generation))
                                 if app.target else app for app in session.capture_apps)
            session = replace(session, inputs=inputs, applications=applications, monitor=monitor,
                              capture_apps=capture_apps)
            snapshot = replace(snapshot, session=session, generation=generation)
            target = snapshot.playback_target()
            for key, current, channels in (
                (("zxr", True), target, snapshot.card.master_channels if snapshot.card else ()),
                (("zxr", False), snapshot.capture_target("mic"), snapshot.card.mic_channels if snapshot.card else ()),
            ):
                previous = writer.zxr_levels.get(key)
                if previous and (current is None or previous[:2] != (current, channels)):
                    writer.zxr_levels.pop(key, None)
            if writer.zxr_scout_readback and writer.zxr_scout_readback[0] != target:
                writer.zxr_scout_readback = None
            if target and session.graph_clock and route_binding(target) and (
                    target.model in ("ae7", "ae9") or zxr_rate_ready(snapshot)):
                try:
                    observation = writer.read_clock(target)
                except WriteRefused:
                    pass
                else:
                    clock = session.graph_clock
                    if observation[1] == rates.RatePlan(clock.forced_rate, clock.forced_quantum):
                        owner = rates.confirmed_owner(writer.clock_owner, target, observation, clock)
                        snapshot = replace(snapshot, clock_observation=observation, clock_owner=owner)
            if target and target.model == "ae9" and ae9_format_ready(snapshot) and snapshot.card.pcm:
                mode = requested_processing(snapshot.card)
                if snapshot.card.pcm[0] in playable_now(snapshot.card, session.channels, mode):
                    snapshot = replace(snapshot, card=replace(snapshot.card, processing=mode))
            remember_mixer_balances(writer, snapshot)
            return snapshot
        else:
            writer.mixer_balances.clear()
            writer.zxr_levels.clear()
            writer.zxr_scout_readback = None
        return replace(snapshot, session=session, generation=generation)
    if writer:
        writer.zxr_levels.clear()
    return snapshot


def observe_audio():
    observer = OBSERVATION.get()
    if ae9.reload_notice_active():
        if observer:
            observer.close()
            observer.unresponsive = None
        return Snapshot(None, "Le pilote est en cours de rechargement.")
    cards = boards.find_cards()
    if len(cards) != 1:
        if observer:
            observer.drop_mixer()
            if not cards:
                observer.unresponsive = None
        status = ("Plusieurs cartes Creative compatibles détectées."
                  if cards else "Aucune AE-7, AE-9 ou ZxR active avec le pilote Creative.")
        return Snapshot(None, status, observe_session())
    card = cards[0]
    if not boards.confirmed(card):
        if observer:
            observer.drop_mixer()
        return Snapshot(None, "Identité de la carte Creative non confirmée.", observe_session())
    pci = pci_address(card)
    session = observe_session(card, pci)
    try:
        state = observe_card(card, pci)
    except mixer.CardLost:
        if observer:
            observer.drop_mixer()
        return card_lost_snapshot()
    if state is None:
        if observer:
            observer.drop_mixer()
        return Snapshot(None, "Identité de la carte Creative non confirmée.", observe_session())
    if ae9.reload_notice_active() or cards != boards.find_cards() or pci != pci_address(card):
        if observer:
            observer.drop_mixer()
        return Snapshot(None, "La carte audio a changé. Nouvelle détection au prochain relevé.")
    if writer := CURRENT.get():
        identity = (card.key, card.id, card.index, pci, state.module_build_id, state.driver, state.module_srcversion)
        if card.key == "ae9":
            identity += state.pci_id, state.subsystem_id
        writer.check_card_identity(identity)
    return Snapshot(state, "Carte détectée", session)


def stereo_balance(gains):
    if gains is None or max(gains) == 0:
        return None
    left, right = map(math.cbrt, gains)
    return round(100 * (right - left) / max(left, right))


def pulse_socket():
    runtime = os.environ.get("PIPEWIRE_RUNTIME_DIR") or os.environ.get("XDG_RUNTIME_DIR")
    return Path(runtime or f"/run/user/{os.getuid()}") / "pulse/native"


def route_binding(target):
    return target.generation is not None and route_identity(target.route)


def route_identity(route):
    return (route.profile_confirmed and
            all(type(value) is int and 0 <= value < 2**31 for value in
                (route.node_id, route.device_id, route.profile_device, route.active_index)) and
            all(type(value) is int and 0 < value < 2**64 for value in
                (route.serial, route.device_serial)))


def ae9_channel_names(snapshot):
    route = snapshot.session.ae9_analog_route if snapshot.session else None
    if route and route.profile_confirmed:
        if route.profile_name in ae9_card.ACP_SURROUND:
            return ae9_card.SURROUND_CHANNELS
        if route.profile_name in ae9_card.ACP_STEREO:
            return ae9_card.STEREO_CHANNELS
    return ()


def can_ae9_channels(snapshot, target):
    if not (snapshot and target and target.model == "ae9" and target.volume
            and route_binding(target) and snapshot.playback_target() == target):
        return False
    gains, _, channels = snapshot.session.ae9_route_levels
    return (channels == ae9_channel_names(snapshot) and len(gains) == len(channels)
            and bool(channels) and all(0 <= gain <= 1 for gain in gains))


def playback_balance(snapshot):
    gains = playback_gains(snapshot)
    # The front pair is present in both qualified Mint layouts. In surround,
    # balance acts on this pair without changing the four remaining channels.
    return stereo_balance(gains[:2]) if gains and len(gains) >= 2 else None


def can_balance(snapshot: Snapshot | None, target: PlaybackTarget | None):
    session = snapshot.session if snapshot else None
    if target and target.model == "ae9" and not can_ae9_channels(snapshot, target):
        return False
    return bool(target and target.volume and route_binding(target) and session
                and playback_balance(snapshot) is not None)


def route_gains(peak, balance):
    # Preserve the PulseAudio PA_VOLUME_NORM rounding and cubic curve used by
    # SBC's per-channel path. The destination remains the ACP Route, as in wpctl.
    volumes = (peak * (100 - max(0, balance)) / 100, peak * (100 + min(0, balance)) / 100)
    return tuple((round(gain * 65536) / 65536) ** 3 for gain in volumes)


def write_route(target, operation, index, precondition, gains=(0., 0.)):
    writer = CURRENT.get()
    optical = isinstance(target, OpticalPath)
    if optical:
        route = target.analog_route
        if (operation != Operation.PROFILE or not target.optical or not route
                or not route_identity(route) or target.default != target.optical[2]):
            return tr("Write unavailable: PipeWire connection or identity unconfirmed.")
        node = target.optical[:2]
    elif route_binding(target):
        route = target.route
        node = route.node_id, route.serial
    else:
        return tr("Write unavailable: PipeWire connection or identity unconfirmed.")
    if not writer:
        return tr("Write unavailable: PipeWire connection or identity unconfirmed.")
    try:
        with writer.bound(target.generation, *node, route.device_id, route.device_serial) as connection:
            revision = writer.watch_route(connection, operation)
            fresh = observe()
            current = optical_rca_target(fresh) if optical else fresh.playback_target()
            if current != target or not precondition(fresh):
                return tr("Request canceled: the route, profile or setting changed.")
            writer.enqueue(connection, revision, operation, index, route.profile_device, *gains)
            writer.finish(connection)
    except WriteRefused as error:
        return str(error)
    return None


def ae9_master_basis(snapshot):
    settings = snapshot.card.settings
    return (snapshot.session.ae9_route_levels, ae9_card.active_value(settings, "master_volume"),
            ae9_card.active_value(settings, "master_switch"))


def change_ae9_master(before, target, *, percent, muted, balance, trims, channel_volume=None):
    writer = CURRENT.get()
    change = {key: value for key, value in (("percent", percent), ("muted", muted),
              ("balance", balance), ("trims", trims), ("channel_volume", channel_volume)) if value is not None}
    if not writer or not ae9_level_request(before, target, change):
        return before, tr("Control unavailable for this output.")
    basis = ae9_master_basis(before)
    (old_gains, old_mute, channels), _, _ = basis
    gains = None
    if percent is not None:
        if percent == volume_percent(old_gains):
            return before, None
        reference = balance_reference(target, old_gains, channels)
        gains = scaled_gains(reference, percent)
    elif balance is not None:
        if balance == playback_balance(before):
            return before, None
        peak = max(old_gains[:2])
        gains = (peak * ((100 - max(0, balance)) / 100) ** 3,
                 peak * ((100 + min(0, balance)) / 100) ** 3, *old_gains[2:])
    elif channel_volume is not None:
        channel, value = channel_volume
        index = channels.index(channel)
        # SBC's desktop percentages are absolute cubic volumes. Preserve the
        # other channels exactly; ACP drives the mono hardware Master from
        # the peak and applies the remaining attenuation itself.
        gains = (*old_gains[:index], (value / 100) ** 3, *old_gains[index + 1:])
    elif trims is not None:
        peak = max(old_gains)
        gains = tuple(peak * (value / 100) ** 3 for value in trims)
    elif muted == old_mute:
        return before, None
    if gains == old_gains:
        return before, None

    route = target.route
    error = None
    try:
        with writer.bound(target.generation, route.node_id, route.serial,
                          route.device_id, route.device_serial, ae9_scope="master") as connection:
            revision = writer.watch_mixer(connection, on_route=True, watch_links=False)
            fresh = observe()
            if (fresh.playback_target() != target or fresh.ae9_command_blocker(before, "playback")
                    or ae9_master_basis(fresh) != basis):
                return fresh, tr("The level, mute state, or target changed in the meantime.")
            writer.enqueue_mixer(connection, revision, route.active_index, route.profile_device,
                                 gains=gains, muted=muted)
            writer.finish(connection)
    except WriteRefused as refusal:
        error = str(refusal)
    after = observe()
    if error:
        return after, error
    if after.playback_target() != target:
        return after, tr("The output changed during adjustment. Check the displayed value.")
    (actual, actual_mute, actual_channels), raw, enabled = ae9_master_basis(after)
    expected_mute = old_mute if muted is None else muted
    # ACP merge quantizes the hardware part to the driver's half-dB steps.
    requested_gains = old_gains if gains is None else gains
    peak = math.cbrt(max(requested_gains))
    expected_raw = ae9_card.master_pct_to_raw(peak)
    if gains is None or max(requested_gains) == max(old_gains):
        hardware_matches = raw == basis[1]
    else:
        hardware_matches = abs(raw - expected_raw) <= (1 if expected_raw else 0)
    if (actual_channels != channels or not confirmed_gains(actual, requested_gains)
            or actual_mute != expected_mute or enabled is expected_mute or not hardware_matches):
        return after, tr("The observed level or mute state differs from the expected values.")
    return after, None


@refuse_on_card_loss
def change_playback(target, *, percent=None, muted=None, balance=None, trims=None, channel_volume=None, expected_level=None):
    """Apply one setting through ACP, then read back the identified route and ALSA."""
    before = observe()
    key = "mute" if muted is not None else "volume" if percent is not None else "balance"
    if expected_level is not None and level_readback(before, target, key) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    if target and target.model == "ae9":
        return change_ae9_master(before, target, percent=percent, muted=muted, balance=balance, trims=trims,
                                 channel_volume=channel_volume)
    if channel_volume is not None:
        return before, tr("Control unavailable for this output.")
    if target and target.model == "zxr" and target.route.output != RCA_DIRECT:
        return change_zxr_playback(before, target, percent=percent, muted=muted, balance=balance, trims=trims)
    session = before.session
    if (target is None or session is None or session.volume is None
            or before.playback_target() != target or not route_binding(target)):
        return before, tr("Request canceled: the output changed or is no longer confirmed.")

    volume, is_muted = session.volume
    gains = session.stereo_gains
    old_balance = stereo_balance(gains)
    expected_balance = None
    if (percent is None and muted is None and balance is None and isinstance(trims, tuple)
            and len(trims) == 2 and all(type(v) is int and 0 <= v <= 100 for v in trims)
            and max(trims) == 100 and gains is not None and can_balance(before, target)):
        expected_balance = trims[1] - trims[0]
        new_gains = route_gains(math.cbrt(max(gains)), expected_balance)
    elif (trims is None and percent is None and muted is None and type(balance) is int
            and -100 <= balance <= 100 and gains is not None and can_balance(before, target)):
        if old_balance == balance:
            return before, None
        expected_balance = balance
        new_gains = route_gains(math.cbrt(max(gains)), balance)
    elif trims is None and balance is None and muted is None and type(percent) is int and 0 <= percent <= 100 and target.volume:
        if volume == percent:
            return before, None
        old_balance = stereo_balance(balance_reference(target, gains, ("FL", "FR")))
        if old_balance:
            expected_balance = old_balance if percent else None
            new_gains = route_gains(percent / 100, old_balance)
        else:
            expected_balance = 0 if percent else None
            new_gains = ((percent / 100) ** 3,) * 2
    elif trims is None and balance is None and percent is None and type(muted) is bool and target.mute:
        if is_muted == muted:
            return before, None
        new_gains = (float(muted), 0.)
    else:
        return before, tr("Control unavailable for this output.")

    operation = Operation.VOLUME
    if muted is not None:
        operation = Operation.SOFT_MUTE if rca_direct(before) else Operation.MUTE
    error = write_route(target, operation, target.route.active_index,
                        lambda snap: snap.session is not None and snap.session.volume == session.volume
                        and snap.session.stereo_gains == gains, new_gains)
    after = observe()
    if error:
        return after, error
    session, card = after.session, after.card
    if session is None or session.volume is None or card is None or after.playback_target() != target:
        return after, tr("The output changed during adjustment. Check the displayed value.")
    actual_volume, actual_mute = session.volume
    if percent is not None and (abs(actual_volume - percent) > 1 or actual_mute != is_muted):
        return after, tr("The observed volume differs from the request.")
    if expected_balance is not None:
        readback = stereo_balance(session.stereo_gains)
        if readback is None or abs(readback - expected_balance) > 1:
            return after, tr("PipeWire did not confirm the requested balance.")
        if (balance is not None or trims is not None) and (abs(actual_volume - volume) > 1 or actual_mute != is_muted):
            return after, tr("Volume or mute changed while adjusting balance.")
    if operation == Operation.SOFT_MUTE:
        if actual_mute is not muted or session.stereo_gains != gains:
            return after, tr("The RCA software mute or observed gains differ from the expected values.")
    elif muted is not None and (actual_mute != muted or card.master_enabled == muted):
        return after, tr("The requested mute state could not be confirmed.")
    return after, None


def ae9_fir_inventory(setting):
    """Match the driver's advertised names to the first firmware image in kernel search order."""
    if not setting or not setting.writable or len(set(setting.choices)) != len(setting.choices):
        return ()
    release = os.uname().release
    roots = [Path("/lib/firmware") / suffix for suffix in
             (f"updates/{release}", "updates", release, "")]
    try:
        extra = Path("/sys/module/firmware_class/parameters/path").read_text().strip()
        if extra:
            roots.insert(0, Path(extra))
    except OSError:
        pass
    roots = [root for root in roots if (root / "creative-ae9/hp").is_dir()]
    if not roots:
        return ()
    custom = ae9.module_param("hp_custom")
    slots = (custom or "").split(";")
    images = []
    for index, name in enumerate(setting.choices):
        if name == "Off":
            continue
        key = HP_KEYS.get(name)
        slot = index - (len(setting.choices) - 4)
        if custom is not None and slot >= 0 and len(setting.choices) == len(HP_KEYS) + 5:
            entry = slots[slot] if slot < len(slots) else ""
            key, _, title = entry.partition("=")
            if name != (title if entry else f"Custom {slot + 1}"):
                continue
            key = key if entry else f"custom{slot + 1}"
        if not key or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,24}", key):
            continue
        for root in roots:
            path = root / "creative-ae9" / "hp" / (key + ".bin")
            try:
                if not path.is_file():
                    continue
                with path.open("rb") as stream:
                    data = stream.read(4121)
            except OSError:
                break
            if (len(data) == 4120 and struct.unpack_from("<III", data) == (0x4c46584d, 0x40000, 1024)
                    and struct.unpack_from("<III", data, 4108)[::2] == (0x4c46584d, 0)):
                images.append((name, key, hashlib.sha256(data).hexdigest()))
            break
    return tuple(images)


def ae9_setup_choices(snapshot, key):
    card = snapshot.card
    settings = card.settings
    current = settings.get(key)
    if (not current or not current.writable or current.inactive or current.value is None
            or snapshot.ae9_command_blocker(snapshot, "processing") or not snapshot.session.wireplumber_seen
            or card.pcm and card.processing != "DSP"):
        return ()
    if key in ("line_virtual", "virtual"):
        return current.choices
    if key == "headphone_profile":
        if card.requested_output != "Casque":
            return ()
        return ("Off", *(name for name, _, _ in card.ae9_firs if name in current.choices))
    if card.requested_output != "Enceintes":
        return ()
    layout = ae9_card.active_value(settings, "speakers")
    if layout not in ae9_card.LAYOUTS:
        return ()
    if key in ("speaker_sub_boost", "speaker_crossover") and not ae9_card.active_value(settings, "speaker_redirect"):
        return ()
    if key.startswith(("speaker_level_", "speaker_distance_")):
        code = ae9_card.SURROUND_CHANNELS[int(key[-1])]
        if code not in ae9_card.LAYOUTS[layout]:
            return ()
    return current.choices


def ae9_setup_basis(snapshot):
    if snapshot.card:
        return (ae9_switch_basis(snapshot), snapshot.card.ae9_firs,
                tuple(snapshot.card.settings.get(k) for k in ("direct", *ae9_card.SETUP_CONTROLS)
                      if k not in ae9_card.SETUP_RANGES))


def ae9_setup_unchanged(reader, before):
    controls = dict(ae9_card.SETUP_CONTROLS, direct=ae9_card.PLAYBACK_CONTROLS["direct"])
    return read_settings(reader, controls, ae9_observation=True) == {
        key: before.card.settings[key] for key in controls if key in before.card.settings
    }


def headphone_profiles(choices):
    # The driver appends four custom slots when its custom profile API exists.
    custom = ae9.module_param("hp_custom")
    slots = (custom or "").split(";")
    installed = []
    for index, name in enumerate(choices):
        if name == "Off":
            installed.append(name)
            continue
        key = HP_KEYS.get(name)
        slot = index - len(HP_KEYS) - 1
        if custom is not None and len(choices) == len(HP_KEYS) + 5 and 0 <= slot < 4:
            entry = slots[slot] if slot < len(slots) else ""
            key = entry.partition("=")[0].strip() or f"custom{slot + 1}"
        if key and re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            relative = Path("creative-ae9/hp") / f"{key}.bin"
            if any((Path(directory) / relative).is_file() for directory in HP_DIRS):
                installed.append(name)
    return tuple(installed)


def bass_supported(snapshot):
    card, session = snapshot.card, snapshot.session
    if not card:
        return False
    if card.key == "ae9":
        return True
    speakers = card.settings.get("speakers")
    return card.output == "Casque" or bool(
        card.output == "Enceintes" and session and session.channels == 2
        and speakers and speakers.value == "2.0"
    )


def equalizer_path(card):
    switch = card.settings.get("eq_switch") if card else None
    return bool(switch and switch.value is not None
                and (switch.inactive is False or switch.inactive is None and switch.writable)
                and (card.processing or "").startswith("DSP"))


def zxr_speaker_indices(layout):
    return {"2.0": (0, 1), "2.1": (0, 1, 3), "4.0": (0, 1, 4, 5),
            "4.1": (0, 1, 3, 4, 5), "5.1": tuple(range(6))}.get(layout, ())


def zxr_speaker_layout_clock_blocked(snapshot):
    card, session = snapshot.card, snapshot.session
    return bool(card and session and card.key == "zxr" and card.requested_output == "Enceintes"
                and zxr_processed_output(card) and card.pcm_confirmed and card.pcm
                and zxr_card.speaker_layout_rate(card, session) > max(rates.ZXR_DSP))


def zxr_effect_choices(snapshot, key):
    card, session = snapshot.card, snapshot.session
    if key == "sbx_master":
        return zxr_sbx_master_choices(snapshot)
    settings = card.settings
    item = settings.get(key)
    if not item or item.value is None or not item.writable:
        return ()
    playback_effect = key in DSP_CONTROLS or key == "sbx_bass_crossover"
    if not (zxr_processed_controls(card) or playback_effect and zxr_running_stereo_192(snapshot)):
        return ()
    scout = settings.get("sbx_scout")
    master = settings.get("sbx_master")
    if key in EQ_CONTROLS:
        if scout and scout.value is not False:
            return ()
        if key == "eq_preset":
            # The ZxR driver reports Custom for unmatched bands. That index does not load a curve.
            return tuple(choice for choice in item.choices if choice != "Custom")
        return item.choices
    if key == "speakers" or key in ZXR_SPEAKER_CONTROLS:
        if card.requested_output != "Enceintes":
            return ()
        layout = settings.get("speakers")
        indices = zxr_speaker_indices(layout.value) if layout else ()
        if key == "speakers":
            # A live layout write reconfigures the speaker pins and DSP, even to 2.0.
            if zxr_speaker_layout_clock_blocked(snapshot):
                return ()
            valid = ("2.0", "2.1") if session.channels == 2 else ("4.0", "4.1", "5.1") if session.channels == 6 else ()
            if zxr_card.speaker_layout_rate(card, session) > max(rates.ZXR_DSP):
                valid = tuple(value for value in valid if value == "2.0")
            return tuple(value for value in item.choices if value in valid)
        if key.rsplit("_", 1)[-1].isdigit():
            return item.choices if int(key.rsplit("_", 1)[-1]) in indices else ()
        if key == "speaker_full_rear" and 4 not in indices:
            return ()
        if key == "speaker_sub_boost":
            return ()
        if key == "speaker_crossover":
            redirect = settings.get("speaker_redirect")
            return item.choices if redirect and redirect.value else ()
        return item.choices if indices else ()
    if key in SBX_CONTROLS or key == "sbx_bass_crossover":
        if key == "sbx_scout":
            return item.choices if master and master.value is True else (False,) if item.value else ()
        if not master or master.value is not True:
            return ()
        if scout and scout.value is not False:
            return ()
        effect = key.removeprefix("sbx_").rsplit("_", 1)[0]
        if key == "sbx_smart_mode":
            effect = "smart"
        switch = settings.get(f"sbx_{effect}_switch")
        return item.choices if key.endswith("_switch") or switch and switch.value else ()
    return ()


PROCESSING_MODES = ("DSP", "SBX", "Direct")


def processing_mode(card):
    path = card.processing if card else None
    if card and card.key == "ae9" and path == "DSP":
        master = ae9_card.active_value(card.settings, "sbx_master")
        return "SBX" if master is True else "DSP" if master is False else None
    return "SBX" if path == "DSP · SBX actif" else path


def ae9_processing_selection(card):
    """Requested processing, including the independent SBX master."""
    mode = requested_processing(card)
    if mode == "DSP":
        master = ae9_card.active_value(card.settings, "sbx_master")
        return "SBX" if master is True else "DSP" if master is False else None
    return mode


def requested_processing(card):
    if not card:
        return None
    if card.key == "ae9":
        direct = ae9_card.active_value(card.settings, "direct")
        if card.ae9_rates and type(direct) is bool:
            return "Direct" if direct else "DSP"
        return None
    if card.key == "zxr":
        output = card.settings.get("output")
        if output and output.value in (*ZXR_PORTS.values(), "Direct Stereo"):
            return zxr_card.requested_processing(output.value, card.settings.get("sbx_master"))
    # Preserve the legacy Direct switch fallback when no ZxR output is recognized.
    return ae7.requested_processing(card)


def zxr_rate_ready(snapshot):
    card, session = snapshot.card, snapshot.session
    target = snapshot.playback_target()
    if not target or not zxr_rate_driver(card) or not card.mixer_readable:
        return False
    route = target.route
    mode = requested_processing(card)
    return bool(route.output == card.requested_output == ZXR_OUTPUTS.get(route.name)
                and card.requested_output in ZXR_PORTS and graph_index(route.profile)
                and playable_now(card, session.channels, mode)
                and ((not session.playback_active and not card.pcm)
                     or (session.playback_active and card.pcm and card.pcm_started
                         and card.pcm_format == "S32_LE" and card.pcm[0] in rates.ZXR_DIRECT
                         and session.node_rate == card.pcm[0] and zxr_playing_streams(snapshot))))


def rate_card_key(card):
    if not card or not card.pci or not card.pci_id or not card.subsystem_id:
        return None
    # A numeric lower bound alone cannot qualify a different build family.
    ae7_clock = (card.key == "ae7" and card.module in (None, ae9.DRIVER)
                 and card.driver in ("0.13.1", "0.14.0", "0.14.0-zxr", "0.14.1", "0.14.1-zxr"))
    if ae7_clock or zxr_rate_driver(card) or (card.key == "ae9" and card.ae9_rates and card.ae9_model_confirmed):
        return f"{card.key}:{card.pci}:{card.pci_id}:{card.subsystem_id}"
    return None


def rate_choices(card, channels=None):
    if not rate_card_key(card):
        return ()
    if card.key == "ae9":
        return playable_now(card, channels or (card.pcm[1] if card.pcm else 2), requested_processing(card))
    return tuple(sorted(set(playable_now(card, 2, "DSP")) | set(playable_now(card, 2, "Direct"))))


def playable_now(card, channels, mode):
    """SBC tables, restricted to controls exposed by the loaded driver."""
    if card and card.key == "ae9":
        return ae9_card.playable_now(card, channels, mode)
    if card and card.key == "zxr":
        return zxr_card.playable_now(card, channels, mode)
    if card and card.key == "ae7" and mode in PROCESSING_MODES:
        return ae7.playable_now(card, channels, mode)
    return ()


def playback_rate_plan(snapshot, preference, *, use_graph_rates=False, mode=None):
    """Compute a proposal from the current, qualified target. No clock write."""
    card, session = snapshot.card, snapshot.session
    target = snapshot.playback_target()
    if (preference.rate is None or not card or not session
            or not target or not route_binding(target) or not rate_card_key(card)):
        return None
    if card.key == "zxr" and (not zxr_rate_ready(snapshot)
                              or not zxr_card.valid_preference(preference, rate_choices(card))):
        return None
    compatible = playable_now(card, session.channels, mode or requested_processing(card) or processing_mode(card))
    clock = session.graph_clock
    if not clock:
        return None
    if use_graph_rates:
        compatible = tuple(rate for rate in compatible if rate in clock.allowed_rates)
    if not compatible:
        return None
    if card.key == "ae9":
        if (not ae9_format_ready(snapshot) or not snapshot.clock_observation
                or type(preference.rate) is not int or preference.quantum
                or preference.rate and preference.rate not in compatible
                or not snapshot.clock_owner and (clock.forced_rate or clock.forced_quantum)):
            return None
    rate = rates.effective_rate(preference.rate, compatible)
    if rate and rate not in clock.allowed_rates:
        return None
    buffer_rate = rate
    if not rate and card.key == "zxr":
        buffer_rate = zxr_card.auto_buffer_rate(card, session, rate_streams(snapshot))
    elif card.key == "zxr" and rate == clock.forced_rate:
        # A forced rate can be acknowledged before the active PCM follows it.
        buffer_rate = max(rate, zxr_card.observed_rate(card, session))
    quantum = (preference.quantum if card.key == "zxr" and preference.quantum
               else rates.quantum_for(buffer_rate, preference.quantum))
    if not rates.quantum_allowed(clock, quantum):
        return None
    return rates.RatePlan(rate, quantum)


def zxr_rate_scope(snapshot, plan):
    card = snapshot.card
    route = snapshot.playback_target().route
    mode = requested_processing(card)
    scope = [rate_card_key(card), card.alsa, card.driver, card.module_srcversion,
             card.module_build_id, route.name, route.profile, route.profile_device, card.requested_output,
             mode, plan.rate, plan.quantum]
    if mode in ("DSP", "SBX") and plan.rate > max(rates.ZXR_DSP):
        scope.append(zxr_card.speaker_layout(card))
    return rates.digest(scope)


def startup_rate_plan(snapshot, preference):
    if snapshot.card and snapshot.card.key == "zxr":
        policy = snapshot.rate_policy
        if (not policy or policy.conflict or not policy.scope or policy.key != rate_card_key(snapshot.card)
                or preference != policy.preference or not snapshot.clock_observation
                or snapshot.clock_observation[1] != rates.RatePlan(0, 0)
                or not snapshot.session or not (clock := snapshot.session.graph_clock)
                or clock.forced_rate or clock.forced_quantum):
            return None
        plan = rate_consent(snapshot, preference).plan
        if (plan and plan != rates.RatePlan(0, 0) and (not plan.rate or plan.rate in clock.allowed_rates)
                and policy.scope == zxr_rate_scope(snapshot, plan)):
            return plan
        return None
    clock = snapshot.session.graph_clock if snapshot.session else None
    if preference.restore_at_start and preference.rate and clock and not (clock.forced_rate or clock.forced_quantum):
        return playback_rate_plan(snapshot, preference)
    return None


def dsp_waiting_rate(card):
    mode = requested_processing(card)
    if card and card.key == "ae9":
        if (mode == "DSP" and processing_mode(card) is None and card.pcm_confirmed
                and card.pcm and card.pcm_endpoint == "pcm0p"):
            rate, channels = card.pcm
            compatible = playable_now(card, channels, mode)
            if compatible and rate not in compatible:
                # The driver may defer the DSP path until PCM 0 reopens.
                return rate
        return None
    if (card and card.pcm and mode in ("DSP", "SBX") and processing_mode(card) == "Direct"
            and processing_path_block(card, mode)):
        return card.pcm[0]
    return None


def pending_dsp_rate_plan(snapshot, preference):
    if snapshot.card and snapshot.card.key == "ae9":
        # AE-9 clock changes use the separately confirmed Playback request.
        return None
    if waiting := dsp_waiting_rate(snapshot.card):
        # A manual suggestion in Auto uses the actual PCM. It does not turn a
        # temporary DSP adaptation into a new saved Direct preference.
        return playback_rate_plan(snapshot, replace(preference, rate=preference.rate or waiting),
                                  use_graph_rates=True)
    return None


def check_clock(target, snapshot, expected=None):
    writer = CURRENT.get()
    clock = snapshot.session.graph_clock if snapshot.session else None
    if not writer or snapshot.playback_target() != target or not clock or not route_binding(target):
        raise WriteRefused(tr("PipeWire target or clock unconfirmed."))
    observed = writer.read_clock(target)
    if (observed[1] != rates.RatePlan(clock.forced_rate, clock.forced_quantum)
            or (expected is not None and observed != expected)):
        raise WriteRefused(tr("PipeWire clock changed concurrently."))
    return observed


def admit_rate_change(target, snapshot):
    writer = CURRENT.get()
    observed = check_clock(target, snapshot)
    owner = writer.clock_owner
    if owner and not rates.confirmed_owner(owner, target, observed, snapshot.session.graph_clock):
        writer.clock_owner = None
        raise WriteRefused(tr("The PipeWire clock changed since the last Open Blaster adjustment."))
    if not owner and observed[1] != rates.RatePlan(0, 0):
        raise WriteRefused(tr("A sample rate or quantum is forced outside Open Blaster."))
    return observed


def retain_confirmed_clock(target, snapshot):
    writer = CURRENT.get()
    owner = writer.clock_owner if writer else None
    if not owner:
        return
    try:
        check_clock(target, snapshot, owner.observation)
    except WriteRefused:
        writer.clock_owner = None


def observed_clock_text(snapshot):
    clock = snapshot.session.graph_clock if snapshot.session else None
    if clock is None:
        return tr("PipeWire clock unavailable.")
    return tr("Clock read back · forced rate {rate} Hz · forced quantum {quantum}.").format(rate=clock.forced_rate, quantum=clock.forced_quantum)


def rate_mode_matches(snapshot, mode):
    if snapshot.card.key == "zxr":
        return zxr_rate_ready(snapshot) and requested_processing(snapshot.card) == mode
    switch = snapshot.card.settings.get("direct")
    return switch and switch.value == (mode == "Direct")


def zxr_rate_reconfirmed(snapshot, plan):
    rate = zxr_card.observed_rate(snapshot.card, snapshot.session)
    clock = snapshot.session.graph_clock
    return ((not plan.rate or rate <= plan.rate) and clock.forced_quantum == plan.quantum
            and rates.quantum_allowed(clock, plan.quantum))


def apply_rate_plan(target, snapshot, expected, plan, *, mode, auto_before_limit=None,
                    approved_plan=None):
    writer = CURRENT.get()
    clock = snapshot.session.graph_clock
    # Increase the buffer before an upward high-rate switch; release it after
    # the downward switch. Each property is separately checked and confirmed.
    current_quantum = expected[1].quantum or clock.quantum
    wait_before_shrink = (target.model == "zxr" and snapshot.card.pcm and plan.rate
                          and plan.rate < zxr_card.observed_rate(snapshot.card, snapshot.session)
                          and (current_quantum is None or plan.quantum < current_quantum))
    if target.model == "ae9" and snapshot.card.pcm and plan.rate:
        wait_before_shrink = (plan.rate < snapshot.card.pcm[0] and plan.quantum < expected[1].quantum)
    keys = (("quantum", "rate") if not wait_before_shrink and plan.quantum > expected[1].quantum
            else ("rate", "quantum"))
    initial = expected
    one_time = approved_plan and approved_plan.replace_forcing
    preparing = approved_plan and approved_plan.prepare_speaker_layout

    def validate():
        fresh = observe()
        check_clock(target, fresh, expected)
        if approved_plan:
            if expected == initial:
                compatible = rate_consent(fresh, approved_plan.preference,
                                          prepare_speaker_layout=preparing) == approved_plan
            elif target.model == "zxr":
                # The acknowledged rate/quantum can change the negotiated PCM.
                # Keep the binding, driver, control values and source identities
                # from the consent. Validate the new cadence separately below.
                compatible = zxr_rate_context(fresh) == zxr_rate_context(snapshot)
            else:
                # The first confirmed key changed the readback and ownership by design.
                # Check that the original decision still applies to the remaining key.
                refreshed, _ = rate_request_plan(fresh, approved_plan.preference, owner=snapshot.clock_owner)
                compatible = refreshed == plan and (
                    {app.serial for app in rate_streams(fresh)}
                    == {app.serial for app in rate_streams(snapshot)}
                )
            if target.model == "ae9" and expected != initial:
                compatible = compatible and ae9_format_context(fresh) == ae9_format_context(snapshot)
            if not compatible:
                raise WriteRefused(RATE_PREVIEW_CHANGED)
        current_clock = fresh.session.graph_clock
        if (replace(current_clock, forced_rate=clock.forced_rate, forced_quantum=clock.forced_quantum) != clock
                or not rates.quantum_allowed(current_clock, plan.quantum)
                or (plan.rate and (plan.rate not in current_clock.allowed_rates
                                   or plan.rate not in playable_now(fresh.card, fresh.session.channels, mode)))
                or not rate_mode_matches(fresh, mode)
                or (target.model == "zxr" and (fresh.rate_policy != snapshot.rate_policy
                    or zxr_card.speaker_layout(fresh.card) != zxr_card.speaker_layout(snapshot.card)
                    or zxr_rate_scope(fresh, plan) != zxr_rate_scope(snapshot, plan)))):
            raise WriteRefused(tr("Capabilities, profile or requested Direct mode changed before the write."))

    for key in keys:
        value = getattr(plan, key)
        if value == getattr(expected[1], key):
            continue
        if key == "quantum" and wait_before_shrink:
            _, pending = wait_rate(target, expected, expected[1], mode=mode, active=True, report=None,
                                   allow_release=preparing)
            if pending and pending != RATE_AWAITING_PCM:
                raise WriteRefused(pending)
        observed = writer.write_clock(target, expected, key, value, validate=validate)
        wanted = replace(expected[1], **{key: value})
        if observed != (expected[0] + 1, wanted):
            raise WriteRefused(tr("Clock write unconfirmed or changed concurrently."))
        expected = observed
        if one_time:
            # A property that we did not write may still belong to another client.
            continue
        # A confirmed first write remains identifiable if the next is refused
        # without an intervening change. It is never rolled back here.
        writer.clock_owner = rates.ClockOwnership(target, expected, auto_before_limit)
    if one_time:
        return expected
    writer.clock_owner = (rates.ClockOwnership(target, expected, auto_before_limit)
                          if plan != rates.RatePlan(0, 0) else None)
    return expected


def wait_rate(target, expected, plan, *, mode, active, report, allow_release=False):
    deadline = time.monotonic() + 4
    while True:
        snapshot = observe()
        check_clock(target, snapshot, expected)
        card, session = snapshot.card, snapshot.session
        if target.model == "zxr":
            if requested_processing(card) != mode or card.requested_output != target.route.output:
                raise WriteRefused(tr("The ZxR mode or port changed during adjustment."))
        elif not rate_mode_matches(snapshot, mode):
            raise WriteRefused(tr("The requested Direct mode changed during the sample rate adjustment."))
        if report:
            report(snapshot)
        if card.pcm_confirmed:
            if card.pcm:
                frequency, channels = card.pcm
                if target.model == "ae9":
                    path_ready = bool(snapshot.ae9_playback_pcm() and frequency == session.node_rate)
                elif target.model == "zxr":
                    # PCM 0 confirms the negotiated rate, never the converter.
                    path_ready = zxr_rate_ready(snapshot)
                else:
                    path = ae7_reported_path(card)
                    path_ready = path == "Direct" if mode == "Direct" else path in ("DSP", "DSP · SBX actif")
                if (channels == session.channels
                        and path_ready
                        and frequency in playable_now(card, channels, mode)
                        and (frequency == plan.rate if plan.rate else frequency == session.node_rate)
                        and (target.model != "zxr" or zxr_rate_reconfirmed(snapshot, plan))):
                    return snapshot, None
            elif (allow_release and card.pcm_released) or not (active or session.playback_active):
                return snapshot, RATE_AWAITING_PCM
        if time.monotonic() >= deadline:
            observed = f"{card.pcm[0] / 1000:g} kHz" if card.pcm else tr("unavailable")
            return snapshot, f"{RATE_PCM_INCOMPLETE} {observed}."
        time.sleep(.15)


def rate_streams(snapshot):
    target, session = snapshot.playback_target(), snapshot.session
    if not target or not session:
        return ()
    return tuple(app for app in session.applications if app.sink_nodes == (target.route.node_id,))


def rate_request_plan(snapshot, preference, *, owner):
    """Immediate clock settings and the settings to restore after a temporary Auto limit."""
    mode = requested_processing(snapshot.card)
    policy = preference if preference.rate is not None else rates.Preference(0)
    card, session = snapshot.card, snapshot.session
    zxr = card and card.key == "zxr"
    if zxr and preference.rate == 0 and mode in ("DSP", "SBX") and session and session.graph_clock:
        layout_limit = zxr_card.automatic_layout_limit(card, session.graph_clock)
        if layout_limit:
            return playback_rate_plan(snapshot, replace(policy, rate=layout_limit),
                                      use_graph_rates=True, mode=mode), None
    plan = playback_rate_plan(snapshot, policy, mode=mode)
    if card and card.key == "ae9":
        return plan, None
    if zxr and preference.rate is None:
        return rates.RatePlan(0, 0), None
    if not plan or preference.rate != 0 or mode not in ("DSP", "SBX"):
        return plan, None
    if owner and owner.auto_before_limit is not None:
        return replace(plan, rate=owner.observation[1].rate), plan
    source_rate = max((app.rate for app in rate_streams(snapshot) if app.rate), default=0)
    if zxr:
        source_rate = max(source_rate, zxr_card.observed_rate(card, session))
    elif snapshot.card.pcm:
        source_rate = max(source_rate, snapshot.card.pcm[0])
    if source_rate and source_rate not in playable_now(snapshot.card, snapshot.session.channels, mode):
        temporary = playback_rate_plan(snapshot, replace(policy, rate=source_rate),
                                       use_graph_rates=True, mode=mode)
        if temporary:
            return temporary, plan
    return plan, None


def zxr_rate_context(snapshot):
    card, session = snapshot.card, snapshot.session
    return (card.settings.get("output"), card.settings.get("direct_output"),
            card.settings.get("sbx_master"), card.settings.get("speakers"),
            card.module_srcversion, card.module_build_id, card.requested_output, snapshot.rate_policy,
            snapshot.generation, snapshot.core_generation, session.channels if session else None,
            frozenset((app.serial, app.rate) for app in rate_streams(snapshot)),
            frozenset(session.zxr_linked_streams) if session else frozenset())


def zxr_speaker_layout_preparation(snapshot, quantum):
    """Return a live PCM 0 proposal or the reason preparation is unavailable."""
    card, session = snapshot.card, snapshot.session
    clock = session.graph_clock if session else None
    policy = snapshot.rate_policy
    if not zxr_speaker_layout_clock_blocked(snapshot):
        return None, None
    setting = card.settings.get("speakers")
    if not setting or setting.value is None or not setting.writable:
        return None, tr("The ALSA speaker layout control is unconfirmed or read-only.")
    if not clock or not snapshot.clock_observation or not zxr_rate_ready(snapshot) or uses_pcm1(snapshot):
        return None, tr("PCM 0 route or clock revision unconfirmed.")
    if not policy or policy.conflict or policy.pending_removal:
        return None, tr("Clock consent unavailable for the current configuration.")
    forced = snapshot.clock_observation[1]
    if forced != rates.RatePlan(clock.forced_rate, clock.forced_quantum):
        return None, tr("PCM 0 route or clock revision unconfirmed.")
    allowed = (rate for rate in rates.ZXR_DSP
               if rate in clock.allowed_rates and rate in (policy.allowed or rates.ZXR_DIRECT))
    rate = max(allowed, default=0)
    if not rate:
        return None, tr("The current graph and rate policy share no supported rate up to 96 kHz.")
    if quantum not in rates.QUANTA or not rates.quantum_allowed(clock, quantum or forced.quantum):
        return None, tr("The quantum is outside the current PipeWire bounds.")
    plan = rates.RatePlan(rate, quantum or forced.quantum)
    if plan == forced:
        return None, tr("A compatible clock is already set. Waiting for PCM 0 to follow.")
    return plan, None


def rate_consent(snapshot, preference, *, prepare_speaker_layout=False):
    card, session = snapshot.card, snapshot.session
    owner = rates.confirmed_owner(snapshot.clock_owner, snapshot.playback_target(),
                                  snapshot.clock_observation, session.graph_clock if session else None)
    context = (
        rate_card_key(card), requested_processing(card),
        (card.processing, card.pcm, card.pcm_confirmed, card.dsp_rates) if card else None,
        session.channels if session else None, session.graph_clock if session else None,
        snapshot.clock_observation, owner,
        frozenset((app.serial, app.rate) for app in rate_streams(snapshot)),
    )
    if card and card.key == "ae9":
        context += (ae9_format_basis(snapshot),)
    if card and card.key == "zxr":
        context += (zxr_rate_context(snapshot), card.pcm_started, card.pcm_format, card.pcm_endpoint,
                    (session.graph_rate, session.node_rate, session.playback_active) if session else None)
        if prepare_speaker_layout:
            plan, _ = zxr_speaker_layout_preparation(snapshot, preference.quantum)
            replace_forcing = bool(plan and not owner and snapshot.clock_observation[1] != rates.RatePlan(0, 0))
            return RateConsent(preference, snapshot.playback_target(), context, plan, replace_forcing, True)
        plan = None
        if preference.rate is None and snapshot.rate_policy:
            plan = rates.RatePlan(0, 0)
        elif snapshot.clock_observation and zxr_rate_ready(snapshot) and session.graph_clock:
            forced = snapshot.clock_observation[1]
            if (not owner and forced != rates.RatePlan(0, 0) and snapshot.rate_policy
                    and not snapshot.rate_policy.conflict and not snapshot.rate_policy.pending_removal
                    and (requested_processing(card) in ("DSP", "SBX") or preference.quantum)
                    and not uses_pcm1(snapshot)
                    and forced == rates.RatePlan(session.graph_clock.forced_rate, session.graph_clock.forced_quantum)):
                proposal, _ = rate_request_plan(snapshot, preference, owner=None)
                if (proposal and preference.rate == 0 and preference.quantum and not proposal.rate
                        and forced.rate in playable_now(card, session.channels, requested_processing(card))
                        and forced.rate in session.graph_clock.allowed_rates):
                    proposal = replace(proposal, rate=forced.rate)
                if zxr_card.replacement_compatible(proposal, forced, snapshot.rate_policy.allowed):
                    return RateConsent(preference, snapshot.playback_target(), context, proposal, True)
            elif (owner or forced == rates.RatePlan(0, 0)) and snapshot.rate_policy:
                policy = snapshot.rate_policy
                plan, _ = rate_request_plan(snapshot, preference, owner=owner)
                # No live broadening of a graph. Offer a deferred application
                # only when the persistent list will permit it on restart.
                if not plan and not owner and preference.rate:
                    future = replace(session.graph_clock, allowed_rates=policy.allowed or rates.ZXR_DIRECT)
                    pending = replace(snapshot, session=replace(session, graph_clock=future))
                    plan = playback_rate_plan(pending, preference)
                if policy.conflict or (plan and plan.rate and plan.rate not in (policy.allowed or rates.ZXR_DIRECT)):
                    plan = None
        return RateConsent(preference, snapshot.playback_target(), context, plan)
    plan = pending_dsp_rate_plan(snapshot, preference)
    if plan is None and preference.rate is not None:
        plan, _ = rate_request_plan(snapshot, preference, owner=owner)
    return RateConsent(preference, snapshot.playback_target(), context, plan)


def change_zxr_rate(snapshot, target, preference, approved, restoring, report, *, replace_forcing=False):
    """Serialize a consent, its bound clock writes and the per-card grant."""
    policy = snapshot.rate_policy
    writer = CURRENT.get()
    if (not policy or not approved or not approved.plan or approved.preference != preference
            or snapshot.simulated or not snapshot.card or snapshot.card.key != "zxr"
            or target != snapshot.playback_target()
            or approved != rate_consent(snapshot, preference, prepare_speaker_layout=approved.prepare_speaker_layout)
            or policy.key != rate_card_key(snapshot.card) or writer.closing.is_set()):
        return snapshot, RATE_PREVIEW_CHANGED
    plan = approved.plan
    preparing = approved.prepare_speaker_layout
    if approved.replace_forcing != replace_forcing or (restoring and (replace_forcing or preparing)):
        return snapshot, tr("Replacing the override once requires separate confirmation.")
    revoking = preference.rate is None and not preparing
    if restoring and startup_rate_plan(snapshot, preference) != plan:
        return snapshot, RATE_PREVIEW_CHANGED
    if not revoking and not preparing and (policy.conflict or preference.restore_at_start is not True):
        return snapshot, tr("Conflicting PipeWire configuration or missing authorization.")
    clock = snapshot.session.graph_clock if snapshot.session else None
    owner = rates.confirmed_owner(writer.clock_owner, target, snapshot.clock_observation, clock)
    message = None
    saving = False
    try:
        if revoking and not owner:
            # Even an identical inherited value is not ours to clear.
            message = tr("Authorization revoked. The clock was left as it was because ownership was unconfirmed.")
        else:
            if replace_forcing:
                if owner:
                    raise WriteRefused(RATE_PREVIEW_CHANGED)
                expected = check_clock(target, snapshot, snapshot.clock_observation)
                writer.clock_owner = None
            else:
                expected = admit_rate_change(target, snapshot)
            if expected != snapshot.clock_observation:
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            if plan.rate and plan.rate not in clock.allowed_rates:
                if restoring or owner:
                    raise WriteRefused(tr("The current graph does not allow this sample rate."))
                message = tr("Preference saved. Waiting for PipeWire to next start.")
            else:
                mode = requested_processing(snapshot.card)
                expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode, approved_plan=approved)
                fresh, message = wait_rate(target, expected, plan, mode=mode,
                                           active=bool(snapshot.card.pcm or snapshot.session.playback_active),
                                           report=report, allow_release=preparing)
                if not revoking and message and message.startswith(RATE_PCM_INCOMPLETE):
                    return fresh, message
                if (fresh.rate_policy != policy or fresh.clock_observation != expected
                        or zxr_card.speaker_layout(fresh.card) != zxr_card.speaker_layout(snapshot.card)
                        or zxr_rate_scope(fresh, plan) != zxr_rate_scope(snapshot, plan)):
                    raise WriteRefused(RATE_PREVIEW_CHANGED)
                if preparing:
                    return fresh, message or tr("Compatible rate read back. Choose the speaker layout now.")
                if replace_forcing:
                    return fresh, message or tr("One-time override confirmed. Persistent authorizations are unchanged.")
                if restoring:
                    return fresh, message
        if writer.closing.is_set():
            raise WriteRefused(tr("Closing."))
        saving = True
        rates.commit_policy(policy, preference, "" if revoking else zxr_rate_scope(snapshot, plan))
        return observe(), message
    except (OSError, ValueError) as error:
        # A failed release must not silently re-arm startup. Only retire the
        # exact local grant confirmed in the dialog, never retry a clock key.
        status = ""
        if revoking and not saving:
            try:
                rates.commit_policy(policy, preference, "")
                status = tr("Authorization revoked. ")
            except (OSError, ValueError):
                status = tr("Local revocation unconfirmed. ")
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("{status}Adjustment interrupted; settings may have been partially applied. {error} {clock}").format(status=status, error=error, clock=observed_clock_text(fresh))


def change_playback_rate(target, preference, *, approved_clock=None, approved_plan=None, report=None,
                         restoring=False, replace_forcing=False):
    """Apply a choice explicitly confirmed for the current graph by the user."""
    snapshot = observe()
    writer = CURRENT.get()
    mode = requested_processing(snapshot.card)
    if not writer:
        return snapshot, tr("Sample rate adjustment unavailable for this output.")
    if (target and target.model == "zxr") or (snapshot.card and snapshot.card.key == "zxr"):
        return change_zxr_rate(snapshot, target, preference, approved_plan, restoring, report,
                               replace_forcing=replace_forcing)
    if target and target.model == "ae9" and (
            not approved_plan or not approved_plan.plan or approved_plan.target != target
            or restoring or replace_forcing or preference.rate is None):
        return snapshot, RATE_PREVIEW_CHANGED
    if approved_plan and (approved_plan.preference != preference
                          or approved_plan != rate_consent(snapshot, preference)):
        return snapshot, RATE_PREVIEW_CHANGED
    if approved_clock and (not snapshot.session or snapshot.session.graph_clock != approved_clock):
        return snapshot, tr("The clock changed since confirmation. The session setting is preserved.")
    try:
        expected = admit_rate_change(target, snapshot)
        plan, auto_before_limit = rate_request_plan(snapshot, preference, owner=writer.clock_owner)
        if not plan:
            return snapshot, tr("Sample rate adjustment unavailable for this output.")
        if approved_plan and plan != approved_plan.plan:
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode,
                                   auto_before_limit=auto_before_limit, approved_plan=approved_plan)
        return wait_rate(target, expected, plan, mode=mode,
                         active=bool(snapshot.card.pcm or snapshot.session.playback_active), report=report)
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Adjustment interrupted; settings may have been partially applied. {error} {clock}").format(error=error, clock=observed_clock_text(fresh))


def processing_rate_plan(snapshot, mode, preference, *, owner):
    """Propose an AE-7 clock change. Admission and fresh readback belong to the writer."""
    target = snapshot.playback_target()
    if (not target or not route_binding(target) or not rate_card_key(snapshot.card)
            or mode not in PROCESSING_MODES or preference is None or preference.rate is None):
        return None, None
    clock = snapshot.session.graph_clock
    owner = rates.confirmed_owner(owner, target, snapshot.clock_observation, clock)
    return ae7.processing_rate_plan(
        mode, preference, snapshot.card.pcm, clock,
        compatible=playable_now(snapshot.card, snapshot.session.channels, mode),
        restore=owner.auto_before_limit if owner else None,
        propose=partial(playback_rate_plan, snapshot, mode=mode),
    )


def treatment_display(card):
    if card and card.key == "ae9":
        mode = ae9_processing_selection(card)
        if mode and mode == processing_mode(card):
            return mode
        if mode:
            return tr("{mode} requested").format(mode=mode) + tr(" · effective path unconfirmed")
        return tr("Processing unconfirmed")
    path = (ae7_reported_path(card) if card.key == "ae7" else card.processing) if card else None
    if path == "DSP · SBX actif":
        return "SBX"
    if path == "DSP · état SBX inconnu":
        return tr("DSP · SBX state unknown")
    if path:
        return path
    if card and card.key == "zxr" and (mode := requested_processing(card)):
        return tr("{mode} requested").format(mode=mode) + tr(" · effective path unconfirmed")
    switch = card.settings.get("direct") if card else None
    if switch and switch.value:
        return tr("Direct requested · effective path unconfirmed")
    return tr("Processing unconfirmed")


def processed_mode_block(snapshot):
    outputs = choices_for(snapshot, "output") if rca_direct(snapshot) else None
    reason = zxr_card.processed_mode_block(snapshot.card, snapshot.session, outputs)
    if reason and outputs is not None and snapshot.session.graph_clock:
        clock = snapshot.session.graph_clock
        if ((clock.forced_rate or clock.forced_quantum)
                and zxr_card.processed_clock_block(snapshot.card, snapshot.session, output="Enceintes")):
            reason += " " + tr("On PCM 1, adjust the override from the client that controls it.")
    return reason


def zxr_processing_clock_block(snapshot):
    if snapshot.card and snapshot.card.key == "zxr" and snapshot.session:
        if snapshot.card.requested_output == "Enceintes":
            return zxr_card.processed_clock_block(snapshot.card, snapshot.session)


def processing_choices(snapshot):
    card = snapshot.card
    target = snapshot.playback_target()
    if snapshot.generation is None or not card or not target or not route_binding(target):
        return ()
    if card.key == "ae9":
        direct = choices_for(snapshot, "direct")
        master = card.settings.get("sbx_master")
        modes = []
        can_write_master = bool(choices_for(snapshot, "sbx_master"))
        can_restore_master = bool(master and type(master.value) is bool
                                  and master.choices == (False, True)
                                  and ae9_card.active_value(card.settings, "direct") is True
                                  and False in direct)
        if can_write_master or can_restore_master:
            modes.extend(("DSP", "SBX"))
        elif False in direct and (master is None or master.value is False):
            modes.append("DSP")
        if True in direct:
            modes.append("Direct")
        return tuple(modes)
    if card.key == "zxr":
        rca = rca_direct(snapshot)
        outputs = choices_for(snapshot, "output") if rca or zxr_speaker_direct(card) else ()
        return zxr_card.processing_choices(snapshot, outputs, rca=rca)
    if not card.settings.get("direct"):
        return ()
    return ae7.processing_choices(card, choices_for(snapshot, "direct"), choices_for(snapshot, "sbx_master"))


def trace_processing(snapshot, mode):
    card, session = snapshot.card, snapshot.session
    controls = card.settings if card else {}
    route = session.playback_route if session else None
    LOG.debug("Bascule %s · état ALSA=%s · Direct=%s · maître SBX=%s · PCM=%s %s · "
              "PipeWire nœud=%s série=%s format=%s fréquence=%s · génération=%s.",
              mode, card.processing if card else None, controls.get("direct"), controls.get("sbx_master"),
              card.pcm if card else None, card.pcm_format if card else None,
              route.node_id if route else None, route.serial if route else None,
              session.node_format if session else None, session.node_rate if session else None, snapshot.generation)


@refuse_on_card_loss
def change_processing(target, mode, *, report=None, preference=None, mint_expected=None):
    if target and target.model == "ae9":
        before = observe()
        if (mint_expected is None or before.playback_target() != target
                or mode not in processing_choices(before)
                or mint_expected != ae9_processing_basis(before, mode)):
            return before, tr("Control unavailable for this output.")
        want_direct = mode == "Direct"
        if ae9_card.active_value(before.card.settings, "direct") != want_direct:
            after, error = change_ae9_scalar(before, target, "direct", want_direct,
                                             ae9_format_basis(before))
            if error or want_direct:
                return after, error
            if (after.playback_target() != target or ae9_switch_basis(after) != ae9_switch_basis(before)
                    or after.ae9_command_blocker(before, "identity")):
                return after, tr("The output changed during the switch.")
            before = after
            if report:
                report(before)
        if want_direct or before.card.settings.get("sbx_master") is None:
            return before, None
        want_sbx = mode == "SBX"
        if ae9_card.active_value(before.card.settings, "sbx_master") == want_sbx:
            return before, None
        if want_sbx not in choices_for(before, "sbx_master"):
            return before, tr("Control unavailable for this output.")
        return change_ae9_scalar(before, target, "sbx_master", want_sbx,
                                 ae9_switch_basis(before))
    if target and target.model == "zxr":
        return change_zxr_processing(target, mode, report)
    try:
        return _change_processing(target, mode, report, preference)
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Switch interrupted; changes may have been partially applied: {error} {clock}").format(error=error, clock=observed_clock_text(fresh))


def zxr_setting_reader(key, *, capture=False, guards=(), choice=None):
    mapping = ZXR_CAPTURE_CONTROLS if capture else ZXR_PLAYBACK_CONTROLS
    def read(handle):
        controls = {name: mapping[name] for name in (key, *(name for name, _ in guards))}
        settings = read_settings(handle, controls, zxr=True)
        if any(settings.get(name) != expected for name, expected in guards):
            return None
        setting = settings.get(key)
        if setting and setting.writable and (choice is None or choice in setting.choices):
            return setting.value
    return read


def change_zxr_processing(target, mode, report, *, before=None):
    initial = before = observe() if before is None else before
    if rca_direct(before):
        return before, tr("Return to Speakers on PCM 0 needs confirmation.")
    # A processing request has no approval for a Mint profile change.
    if mode == "Direct" and zxr_speaker_direct(before.card):
        return before, tr("Direct on speakers requires confirmation of the RCA Direct profile · PCM 1.")
    if before.playback_target() == target and mode in ("DSP", "SBX"):
        if reason := zxr_processing_clock_block(before):
            return before, reason
    if before.playback_target() != target or mode not in processing_choices(before):
        return before, tr("ZxR switching unavailable for this output.")
    card = before.card
    output = card.settings["output"].value
    desired = requested_processing(card)
    clock = before.session.graph_clock
    if (desired == "Direct" and mode != "Direct" and card.requested_output == "Casque"
            and clock and clock.forced_rate > max(rates.ZXR_DSP)):
        return before, tr("Select and confirm a sample rate of 96 kHz or less before leaving Direct.")
    if mode == desired:
        return before, tr("Requested value already observed · PCM 0 path unconfirmed.")
    crossing = output == "Direct Stereo" or mode == "Direct"
    active = bool(card.pcm or before.session.playback_active)
    streams = zxr_playing_streams(before)
    LOG.debug("ZxR %.6f · demande %s · ALSA %s · PCM %s %s · flux %s.",
              time.monotonic(), mode, output, card.pcm_endpoint, card.pcm, sorted(streams))
    if active and (card.pcm_endpoint != "pcm0p" or not streams):
        return before, tr("Switch canceled: PCM 0 and active stereo links are unconfirmed.")
    if crossing:
        port = ZXR_PORTS.get(card.requested_output)
        if not port:
            return before, tr("Switch canceled: ALSA port unconfirmed.")
        value = "Direct Stereo" if mode == "Direct" else port
        before, error = write_zxr_control(
            before, target, zxr_card.OUTPUT_SELECT, value, output,
            qualify=lambda fresh: (fresh.card.pcm == card.pcm and zxr_playing_streams(fresh) == streams
                                   and zxr_card.speaker_layout(fresh.card) == zxr_card.speaker_layout(card)
                                   and fresh.session.graph_clock == initial.session.graph_clock),
            watch_links=active, expected_clock=initial.clock_observation,
        )
        if error:
            return before, error
        if report:
            report(before)
        LOG.debug("ZxR %.6f · Output Select relu %s · PCM %s.", time.monotonic(), value, before.card.pcm)
        if mode == "Direct" and port == "Headphones":
            setting = before.card.settings.get("direct_output")
            if not setting:
                return before, tr("Direct read back · headphone selection unconfirmed.")
            before, error = write_zxr_control(before, before.playback_target(), zxr_card.DIRECT_OUTPUT, port, setting.value,
                                              zxr_setting_reader("direct_output"))
            if error:
                return before, tr("Direct read back · headphone selection unconfirmed. {error}").format(error=error)
            if report:
                report(before)

    resumed = closed = False
    if crossing and active:
        deadline = time.monotonic() + 4
        crossed = before
        while True:
            writer = CURRENT.get()
            if writer and writer.closing.is_set():
                return before, tr("Switch interrupted: closing.")
            if (not zxr_same_playback_route(before, target)
                    or any(before.card.settings.get(key) != crossed.card.settings.get(key)
                           for key in ("output", "direct_output", "sbx_scout"))):
                return before, tr("ALSA command read back · target changed while resuming.")
            closed |= before.card.pcm_released
            if (before.card.pcm_endpoint == "pcm0p" and initial.card.pcm_started and before.card.pcm_started
                    and before.card.pcm_started != initial.card.pcm_started
                    and before.session.playback_active and zxr_playing_streams(before)):
                resumed = True
                LOG.debug("ZxR %.6f · PCM 0 démarré %s · fermeture observée %s · flux %s.",
                          time.monotonic(), before.card.pcm, closed, sorted(zxr_playing_streams(before)))
                break
            if time.monotonic() >= deadline:
                return before, tr("ALSA command read back · PCM restart unconfirmed.")
            time.sleep(.15)
            before = observe()
            if report:
                report(before)
    replaced_stream = resumed and zxr_playing_streams(before) != streams
    state = tr("PCM reopened and restarted · ") if resumed and closed else tr("PCM restarted · ") if resumed else ""
    if replaced_stream:
        state += tr("stream replaced · ")
    if mode != "Direct":
        if reason := zxr_processing_clock_block(before):
            return before, reason
        master = before.card.settings.get("sbx_master")
        if not master:
            return before, tr("Output read back · SBX master became unavailable.")
        enable_sbx = mode == "SBX"
        if master.value != enable_sbx:
            if replaced_stream or enable_sbx not in zxr_sbx_master_choices(before):
                return before, tr("ALSA command read back · {state}SBX master preserved.").format(state=state)
            guards = (("sbx_scout", before.card.settings.get("sbx_scout")),)
            pcm, started = before.card.pcm, before.card.pcm_started
            before, error = write_zxr_control(
                before, before.playback_target(), SBX, enable_sbx, master.value,
                zxr_setting_reader("sbx_master", guards=guards),
                qualify=lambda fresh: enable_sbx in zxr_sbx_master_choices(fresh)
                and not zxr_processing_clock_block(fresh)
                and zxr_card.speaker_layout(fresh.card) == zxr_card.speaker_layout(card)
                and fresh.session.graph_clock == initial.session.graph_clock
                and fresh.card.pcm == pcm and fresh.card.pcm_started == started
                and zxr_playing_streams(fresh) == streams,
                watch_links=active, expected_clock=before.clock_observation,
            )
            if error:
                return before, tr("Output read back · SBX master unconfirmed. {error}").format(error=error)
            if active and not crossing:
                if (before.card.pcm != pcm or before.card.pcm_started != started
                        or zxr_playing_streams(before) != streams or not before.session.playback_active):
                    return before, tr("SBX master read back · PCM or stream continuity unconfirmed.")
                state = tr("PCM still playing · ")
    if mode != "Direct" and (reason := zxr_processing_clock_block(before)):
        return before, reason
    return before, tr("ALSA command read back · {state}effective path not measured.").format(state=state)


def _change_processing(target, mode, report, preference):
    snapshot = observe()
    trace_processing(snapshot, mode)
    if not target or target.generation is None or snapshot.playback_target() != target:
        return snapshot, tr("Switch canceled: AE-7 output or PipeWire connection unconfirmed.")
    if mode not in processing_choices(snapshot):
        return snapshot, tr("Switch unavailable: check the Direct switch, SBX master and Scout.")

    want_direct = mode == "Direct"
    card = snapshot.card
    session = snapshot.session
    if not card or not session:
        return snapshot, tr("Switch canceled: the card or session is unavailable.")
    started_with_pcm = bool(card.pcm or session.playback_active)
    writer = CURRENT.get()
    owner = writer.clock_owner if writer else None
    expected = None
    if (want_direct and preference and preference.rate == 0 and owner
            and owner.auto_before_limit is not None):
        # Refuse a stale restoration before touching even the ALSA switch.
        expected = admit_rate_change(target, snapshot)
        snapshot = replace(snapshot, clock_observation=expected)
    plan, auto_before_limit = processing_rate_plan(snapshot, mode, preference, owner=owner)
    if plan and (session.channels != 2 or not card.pcm_confirmed):
        return snapshot, tr("Rate adaptation unavailable: stereo PCM unconfirmed.")
    if plan and expected is None:
        expected = admit_rate_change(target, snapshot)

    def clock_guard(fresh):
        if expected is not None:
            return check_clock(target, fresh, expected)

    changed_switch = card.settings["direct"].value != want_direct
    if changed_switch:
        snapshot, error = change_setting(target, setting="direct", value=want_direct, report=report,
                                         admit=clock_guard)
        trace_processing(snapshot, mode)
        if error:
            return snapshot, error
    if plan and not want_direct:
        expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode,
                                   auto_before_limit=auto_before_limit)
        snapshot, error = wait_rate(target, expected, plan, mode=mode, active=started_with_pcm, report=report)
        if error:
            return snapshot, error

    deadline = time.monotonic() + 3
    while True:
        card, session = snapshot.card, snapshot.session
        if not card or not session or snapshot.playback_target() != target:
            return snapshot, tr("The output changed during the switch.")
        switch = card.settings.get("direct")
        if not switch or switch.value != want_direct:
            return snapshot, tr("The Direct switch changed during the transition.")
        if writer and writer.closing.is_set():
            return snapshot, tr("Switch interrupted: closing.")
        clock_guard(snapshot)
        if reason := processing_path_block(card, mode):
            return snapshot, reason + processing_sbx_remaining(card, mode)
        reported = ae7_reported_path(card)
        master = sbx_master_on_dsp(card)
        pcm_ready = bool(card.pcm) or not (started_with_pcm or session.playback_active)
        if pcm_ready and want_direct and reported == "Direct":
            if plan:
                expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode)
                return wait_rate(target, expected, plan, mode=mode, active=started_with_pcm, report=report)
            return snapshot, tr("Direct reported by ALSA · DAC confirmation unavailable.")
        if pcm_ready and not want_direct and master and reported:
            break
        if not started_with_pcm and not card.pcm and not session.playback_active and reported:
            return snapshot, (tr("{mode} requested · observed path: {path}. The driver is waiting for a compatible PCM to be prepared.").format(mode=mode, path=processing_mode(card))
                              + processing_sbx_remaining(card, mode))
        reopening = changed_switch and started_with_pcm and not card.pcm_confirmed
        if (reported is None and not reopening) or time.monotonic() >= deadline:
            return snapshot, (tr("{mode} requested · switch read back, effective path unconfirmed. The driver did not report the switch.").format(mode=mode))
        time.sleep(.15)
        snapshot = observe()
        trace_processing(snapshot, mode)
        if report:
            report(snapshot)

    want_sbx = mode == "SBX"
    if master.value == want_sbx:
        return snapshot, None
    snapshot, error = change_setting(target, setting="sbx_master", value=want_sbx, report=report,
                                     require_dsp=True, require_open_pcm=started_with_pcm or session.playback_active,
                                     admit=clock_guard)
    trace_processing(snapshot, mode)
    if error:
        return snapshot, error
    clock_guard(snapshot)
    card, session = snapshot.card, snapshot.session
    if not card or not session or snapshot.playback_target() != target:
        return snapshot, tr("The output changed during the SBX adjustment.")
    if reason := processing_path_block(card, mode):
        return snapshot, reason
    master = sbx_master_on_dsp(card)
    if (not master or master.value != want_sbx
            or ((started_with_pcm or session.playback_active) and not card.pcm)):
        return snapshot, tr("{mode} requested · the driver did not confirm the processed path and SBX master.").format(mode=mode)
    return snapshot, None


def ae9_dsp_choices(snapshot, key):
    # fx_update_active publishes EQ_ALONE independently of the SBX master.
    # An idle PCM has no effective mode yet, but can accept DSP settings.
    card = snapshot.card
    if (snapshot.ae9_command_blocker(snapshot, "processing") or not snapshot.session.wireplumber_seen
            or card.pcm and card.processing != "DSP"):
        return ()
    settings = card.settings
    master = ae9_card.active_value(settings, "sbx_master")
    scout = settings.get("sbx_scout")
    if type(master) is not bool or not scout or type(scout.value) is not bool:
        return ()
    if key == "eq_flat":
        return (True,) if all(ae9_dsp_choices(snapshot, band) for band in EQ_BAND_KEYS) else ()
    setting = settings.get(key)
    if not setting or setting.inactive or not setting.writable or setting.value is None:
        return ()
    if key == "sbx_master":
        return setting.choices
    if key == "sbx_scout":
        return setting.choices if master else ()
    if key == "eq_preset" and not all(
            band in settings and settings[band].value is not None for band in EQ_GAINS):
        return ()
    # fx_scout saves only these controls. They remain reserved even if
    # switching the master off temporarily suspends Scout.
    if scout.value and key.startswith(("eq_", "sbx_smart_")):
        return ()
    if key in SBX_CONTROLS and not master:
        return ()
    return setting.choices


def choices_for(snapshot, key):
    target = snapshot.playback_target()
    if not target or not route_binding(target):
        return ()
    card, session = snapshot.card, snapshot.session
    if card.key == "ae9":
        route = target.route
        if (len(session.ae9_defaults) != 3 or any(
                len(names) > 1 or None in names for names in (*session.ae9_defaults, session.configured_sinks))):
            return ()
        if key in ae9_card.SETUP_CONTROLS:
            return ae9_setup_choices(snapshot, key)
        if key in ae9_card.DSP_CONTROLS or key == "eq_flat":
            return ae9_dsp_choices(snapshot, key)
        if key in ae9_card.FORMAT_CHOICES:
            setting = card.settings.get(key)
            if (not setting or not setting.writable or setting.inactive
                    or setting.choices != ae9_card.FORMAT_CHOICES[key] or not ae9_format_ready(snapshot)):
                return ()
            if key == "direct":
                clock = session.graph_clock
                if not clock or not snapshot.clock_observation:
                    return ()
                if clock.forced_rate and clock.forced_rate not in playable_now(card, session.channels, "DSP"):
                    return (True,)
            return setting.choices
        if key == "output" and card.ae9_port_writable:
            return tuple(port.output for port in route.routes)
        if key == "stream_layout" and card.ae9_port_writable and route.alternate_profile is not None:
            if route.alternate_profile_name not in ae9_card.ACP_SURROUND:
                return (2,)
            if card.ae9_rates:
                clock = session.graph_clock
                compatible = playable_now(card, 6, requested_processing(card))
                if not compatible or clock and clock.forced_rate and clock.forced_rate not in compatible:
                    return ()
            return (6,)
        if (key in card.ae9_acm_writes and key in ae9_card.ACM_SWITCHES
                and card.requested_output == route.output
                and type(ae9_card.active_value(card.settings, key)) is bool):
            return False, True
        return ()
    if card.key == "zxr":
        setting = card.settings.get("output")
        if key == "processed_mode" and rca_direct(snapshot):
            return processing_choices(snapshot)
        if key == "output" and setting and target.route.profile_name:
            route = target.route
            profile_ready = (not session.wireplumber_seen or session.zxr_device == (
                route.device_id, route.device_serial, route.profile))
            if rca_direct(snapshot):
                if not profile_ready:
                    return ()
                return tuple(port for port in ZXR_PORTS if port in route.alternate_outputs
                             and not zxr_card.processed_clock_block(card, session, output=port))
            direct_choice = ((RCA_DIRECT,) if profile_ready and RCA_DIRECT in route.alternate_outputs
                             and "Direct Stereo" in setting.choices else ())
            if setting.value in ZXR_PORTS.values() and setting.writable:
                return tuple(r.output for r in route.routes if ZXR_PORTS.get(r.output) in setting.choices) + direct_choice
            if setting.value == "Direct Stereo":
                port = card.settings.get("direct_output")
                return tuple(k for k, item in ZXR_PORTS.items()
                             if port and port.writable and item in port.choices) + direct_choice
        if rca_direct(snapshot):
            return ()
        if key == "output" and setting and setting.value == "Direct Stereo":
            port_setting = card.settings.get("direct_output")
            if port_setting and port_setting.writable:
                return tuple(port for port, item in ZXR_PORTS.items() if item in port_setting.choices)
        if key == "eq_flat":
            return (True,) if all(zxr_effect_choices(snapshot, band) for band in EQ_BAND_KEYS) else ()
        return zxr_effect_choices(snapshot, key)
    if key == "stream_layout":
        route = target.route
        if (route_binding(target) and card.output == "Enceintes" and (card.processing or "").startswith("DSP")
                and type(route.device_id) is int and type(route.device_serial) is int
                and route.alternate_profile is not None and session.channels in (2, 6)):
            return (6 if session.channels == 2 else 2,)
        return ()
    if key in EQ_CONTROLS or key == "eq_flat":
        scout = card.settings.get("sbx_scout")
        if not equalizer_path(card) or (scout and scout.value is not False):
            return ()
        if key == "eq_flat":
            return (True,) if all(choices_for(snapshot, band) for band in EQ_BAND_KEYS) else ()
    setting = card.settings.get(key)
    if not setting or setting.value is None or not setting.writable:
        return ()
    choices = setting.choices
    if key == "output":
        route = target.route
        if not route_binding(target):
            return ()
        if not any(choice.name == route.name for choice in route.routes):
            return ()
        return tuple(
            output for output, value in (("Casque", "Headphones"), ("Enceintes", "Speakers"))
            if value in choices and sum(route_choice.output == output for route_choice in route.routes) == 1
        )
    dsp = (card.processing or "").startswith("DSP")
    if key in SBX_CONTROLS:
        scout = card.settings.get("sbx_scout")
        if not dsp:
            return ()
        if key == "sbx_scout":
            master = card.settings.get("sbx_master")
            return choices if master and master.value else ()
        if scout and scout.value is not False:
            return ()
        if key == "sbx_master":
            return choices
        master = card.settings.get("sbx_master")
        if not master or master.value is not True:
            return ()
        _, effect, control = key.split("_", 2)
        if effect == "bass" and not bass_supported(snapshot):
            return ()
        switch = card.settings.get(f"sbx_{effect}_switch")
        if control != "switch" and (not switch or switch.value is not True):
            return ()
        return choices
    if key in EQ_CONTROLS:
        return choices
    if key == "gain":
        return choices if card.output == "Casque" else ()
    if key == "headphone_profile":
        if card.output == "Casque" and dsp:
            profiles = headphone_profiles(choices)
            return profiles if any(profile != setting.value for profile in profiles) else ()
        return ()
    if key == "speakers":
        if card.output != "Enceintes" or not dsp:
            return ()
        compatible = {2: ("2.0", "2.1"), 6: ("4.0", "4.1", "5.1")}.get(session.channels, ())
        return tuple(choice for choice in choices if choice in compatible)
    if key == "direct":
        return tuple(choice for choice in choices if choice is False or session.channels == 2)
    # Virtualization stays forced on with AE-7 DSP. Optical paths are unqualified.
    return choices if key == "filter" else ()


def ae9_dsp_basis(snapshot):
    if snapshot.card:
        return (ae9_switch_basis(snapshot), tuple(snapshot.card.settings.get(key)
                                                 for key in ("direct", *ae9_card.DSP_CONTROLS)))


def ae9_setting_basis(key):
    if key in ae9_card.SETUP_CONTROLS:
        return ae9_setup_basis
    if key in ae9_card.FORMAT_CHOICES:
        return ae9_format_basis
    if key in ("eq_flat", "eq_preset", "sbx_scout"):
        return ae9_dsp_basis
    return ae9_switch_basis


def ae9_dsp_unchanged(reader, before):
    # Independent handle. The writer has a prepared element at this point.
    controls = dict(ae9_card.DSP_CONTROLS, direct=ae9_card.PLAYBACK_CONTROLS["direct"])
    return read_settings(reader, controls, ae9_observation=True) == {
        key: before.card.settings[key] for key in controls if key in before.card.settings
    }


def ae9_dsp_delta(key, value):
    """Expected ALSA readback, including the driver's coupled VALUE notifications."""
    delta = {key: value}
    if key == "eq_preset":
        gains = sbx_profiles.HW_EQ_PRESETS[value]
        delta.update(zip(EQ_GAINS, (int(g + .5 if g >= 0 else g - .5) for g in gains), strict=True))
    elif key == "sbx_scout" and value:
        delta.update(sbx_smart_switch=True, sbx_smart_mode="Normal", sbx_smart_level=90, eq_switch=True)
        delta.update(zip(EQ_GAINS, (0, 2, 3, 3, -2, -2, 0, 3, 4, 3, 2), strict=True))
    return delta


def apply_ae9_group(before, target, values, expected):
    # No rollback against a moving target. Check even the controls still to
    # come and the ones not written by this profile after each ioctl.
    if expected != ae9_dsp_basis(before):
        return before, tr("Request canceled: the route, profile or setting changed.")
    basis = ae9_switch_basis(before)
    count = 0
    for key, value in values.items():
        settings = before.card.settings
        delta = ae9_dsp_delta(key, value)
        if all(settings[k].value == v for k, v in delta.items()):
            continue
        after, error = change_ae9_scalar(before, target, key, value, ae9_setting_basis(key)(before))
        if not error:
            count += 1
        if (error or ae9_switch_basis(after) != basis or any(
                after.card.settings.get(k) != (replace(settings[k], value=delta[k]) if k in delta else settings[k])
                for k in ("direct", *ae9_card.DSP_CONTROLS))):
            return after, tr("Profile partially applied · {count} write(s).").format(count=count) + " " + (
                error or tr("Request canceled: the route, profile or setting changed."))
        before = after
    return before, None


def profile_changes(snapshot, profile):
    card = snapshot.card
    target = snapshot.playback_target()
    if (not target or not route_binding(target) or not card
            or card.key != "ae9" and not (card.processing or "").startswith("DSP")):
        return None
    master = card.settings.get("sbx_master")
    scout = card.settings.get("sbx_scout")
    if not master or master.value is not True or not master.writable or (scout and scout.value is not False):
        return None
    try:
        values = sbx_profiles.settings_for(profile, SBX_EFFECTS, EQ_BAND_KEYS)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if card.key == "ae9":
        if not choices_for(snapshot, "sbx_master") or not all(
                (setting := card.settings.get(k)) and setting.writable and not setting.inactive
                and setting.value is not None and type(v) is type(setting.value) and v in setting.choices
                for k, v in values.items()):
            return None
        # Disable first, set levels and modes, then enable.
        def order(item):
            value = item[1]
            return -1 if value is False else 1 if value is True else 0
        return dict(sorted(values.items(), key=order))
    if not bass_supported(snapshot):
        if values["sbx_bass_switch"]:
            return None
        values.pop("sbx_bass_level")
    for key, value in values.items():
        setting = card.settings.get(key)
        if not setting or not setting.writable or not any(
            type(value) is type(choice) and value == choice for choice in setting.choices
        ):
            return None
    return values


@refuse_on_card_loss
def change_sbx_profile(target, profile, *, mint_expected=None):
    before = observe()
    values = profile_changes(before, profile) if before.playback_target() == target else None
    if not values:
        return before, tr("Profile incompatible with the mode or output.")
    if target.model == "ae9":
        return apply_ae9_group(before, target, values, mint_expected)
    if not alsa_target_card(target, "ae7"):
        return observe(), tr("Profile canceled: the card became unavailable.")
    applied = []

    def interrupted(reason):
        progress = (tr("Profile partially applied · {count} write(s).").format(count=len(applied)) if applied
                    else tr("Profile interrupted."))
        return observe(), f"{progress} {reason}"

    try:
        handle = mixer.Mixer(target.alsa)
        try:
            settings = read_settings(handle)
            fresh = replace(before, card=replace(before.card, settings=settings))
            if profile_changes(fresh, profile) != values or any(
                settings.get(key) != before.card.settings.get(key)
                for key in (*values, "output", "direct", "sbx_master", "sbx_scout")
            ):
                return observe(), tr("Profile canceled: the settings changed.")
            guards = {key: settings.get(key) for key in ("output", "direct", "sbx_master", "sbx_scout")}
            for key, value in values.items():
                name = PLAYBACK_CONTROLS[key][0]
                raw = value + 12 if key in EQ_GAINS else value
                current = read_control(handle, name)
                if current is None:
                    return interrupted(tr("A control became unavailable."))
                if key == "eq_preset" or raw != current:
                    def validate(fresh):
                        live = fresh.card.settings
                        setting = live.get(key)
                        observed_raw = setting.value if setting else None
                        if key in EQ_GAINS and observed_raw is not None:
                            observed_raw += 12
                        return (observed_raw == current and profile_changes(fresh, profile) == values
                                and all(live.get(field) == old for field, old in guards.items()))

                    alsa_set(handle, name, raw, target, validate=validate)
                    applied.append(key)
                    if read_control(handle, name, include_inactive=True) != raw:
                        return interrupted(tr("The requested value remains unconfirmed."))
        finally:
            handle.close()
    except mixer.CardLost:
        raise
    except (OSError, ValueError) as error:
        LOG.debug("Profil SBX interrompu · %s", error)
        return interrupted(tr("Check the observed values."))
    after = observe()
    if after.playback_target() != target or not after.card:
        progress = tr("Profile partially confirmed.") if applied else tr("Profile interrupted.")
        return after, tr("{progress} The output changed while applying the profile.").format(progress=progress)
    matches = all((setting := after.card.settings.get(key)) is not None and setting.value == value
                  for key, value in values.items())
    return after, None if matches else tr("Only part of the SBX profile was confirmed.")


def ae7_setting_unchanged(fresh, before, key, value):
    live = fresh.card.settings
    previous = before.card.settings
    guards = (key, "output", "direct")
    if key in DSP_CONTROLS:
        guards += ("sbx_master", "sbx_scout")
    return (all(live.get(name) == previous.get(name) for name in guards)
            and value in choices_for(fresh, key))


def flatten_bands(handle, before, target):
    for key in EQ_BAND_KEYS:
        name = EQ_GAINS[key][0]
        previous = before.card.settings[key].value + 12
        if read_control(handle, name) != previous:
            return False
        if previous != 12:
            alsa_set(handle, name, 12, target, validate=lambda fresh: (
                ae7_setting_unchanged(fresh, before, key, 0)))
            if read_control(handle, name) != 12:
                return False
    return True


def write_ae7_switch(handle, target, key, before, ctl, element):
    def validate(fresh):
        return (fresh.card.settings.get(key) == before.card.settings.get(key)
                and fresh.card.settings.get("direct") == before.card.settings.get("direct")
                and fresh.card.settings.get("sbx_scout") == before.card.settings.get("sbx_scout")
                and fresh.card.pcm == before.card.pcm and fresh.card.pcm_confirmed == before.card.pcm_confirmed
                and fresh.card.dsp_rates == before.card.dsp_rates
                and (before.clock_observation is None or fresh.clock_observation == before.clock_observation))

    return write_ae7_bound(handle, target, validate, ctl, element, expected_clock=before.clock_observation)


def set_alsa_setting(target, key, value, before):
    card = alsa_target_card(target, "ae7")
    if card is None:
        LOG.debug(tr("ALSA write canceled: a single matching target could not be confirmed."))
        return False
    try:
        handle = mixer.Mixer(card.id)
        try:
            settings = read_settings(handle)
            fields = EQ_BAND_KEYS if key == "eq_flat" else (key,)
            for name in (*fields, "output", "direct"):
                if settings.get(name) != before.card.settings.get(name):
                    LOG.debug("Écriture ALSA %s annulée : le réglage %s a changé avant l’écriture.",
                              key, name)
                    return False
            if key == "sbx_master":
                pcm, _, confirmed = pcm_format_at(card, "pcm0p")
                fresh_card = replace(before.card, settings=settings, pcm=pcm,
                                     pcm_confirmed=confirmed, dsp_rates=ae7_dsp_rates(card, handle),
                                     direct_supported=mixer_lists_name(handle, DIRECT))
                if (before.card.pcm and not pcm) or not sbx_master_on_dsp(fresh_card):
                    LOG.debug(tr("ALSA SBX write canceled: the DSP path is no longer confirmed."))
                    return False
            if key in DSP_CONTROLS or key == "eq_flat":
                checked = replace(before, card=replace(before.card, settings=settings))
                if value not in choices_for(checked, key):
                    LOG.debug("Écriture ALSA %s annulée : contrôle, traitement ou sortie indisponible.",
                              key)
                    return False
            if key == "eq_flat":
                return flatten_bands(handle, before, target)
            name = PLAYBACK_CONTROLS[key][0]
            raw = value + 12 if key in EQ_GAINS else value
            LOG.debug("Écriture ALSA · carte %s · %s = %r.", card.id, name, raw)
            if key in ("direct", "sbx_master"):
                handle.set(name, raw, write=lambda ctl, element: write_ae7_switch(handle, target, key, before, ctl, element))
            else:
                alsa_set(handle, name, raw, target, validate=lambda fresh: (
                    ae7_setting_unchanged(fresh, before, key, value)))
        finally:
            handle.close()
    except mixer.CardLost:
        raise
    except (OSError, ValueError) as error:
        LOG.debug("Écriture ALSA %s refusée : %s.", key, error)
        return False
    return True


def change_zxr_effect(before, target, key, value):
    card = before.card
    if before.playback_target() != target or value not in zxr_effect_choices(before, key):
        return before, tr("ZxR setting became unavailable.")
    effect_switch = key.removesuffix("_level") + "_switch" if key.endswith("_level") else None
    guards = tuple((guard, card.settings.get(guard))
                   for guard in ("sbx_master", "sbx_scout", "speakers", "speaker_redirect",
                                 "sbx_bass_switch", "sbx_smart_switch", effect_switch)
                   if guard and guard != key)
    if key == "sbx_scout":
        guards += tuple((name, card.settings.get(name)) for name in ZXR_SCOUT_SETTINGS
                        if name != "sbx_smart_switch")
    watching_192 = card.pcm == (192000, 2)
    streams = zxr_playing_streams(before) if watching_192 else ()

    def qualify(fresh):
        return (value in zxr_effect_choices(fresh, key) and fresh.card.pcm == card.pcm
                and fresh.card.pcm_started == card.pcm_started
                and (not watching_192 or zxr_playing_streams(fresh) == streams))

    after, error = write_zxr_control(before, target, ZXR_PLAYBACK_CONTROLS[key][0], value, card.settings[key].value,
                                     zxr_setting_reader(key, guards=guards),
                                     qualify=qualify, watch_links=watching_192,
                                     expected_clock=before.clock_observation if key == "speakers" else None)
    if not error and key == "sbx_scout" and value != card.settings[key].value:
        return after, verify_zxr_scout(target, card, after.card, value)
    return after, error


def verify_zxr_scout(target, before, after, enabled):
    writer = CURRENT.get()
    initial = {key: setting.value for key in ZXR_SCOUT_SETTINGS
               if (setting := before.settings.get(key)) and setting.value is not None}
    result = {key: setting.value for key in ZXR_SCOUT_SETTINGS
              if (setting := after.settings.get(key)) and setting.value is not None}
    complete = len(initial) == len(result) == len(ZXR_SCOUT_SETTINGS)
    if enabled:
        writer.zxr_scout_readback = (target, initial, result) if complete else None
        if not complete:
            return tr("Scout read back as active · Smart Volume and equalizer readings incomplete.")
        expected = {"sbx_smart_switch": True, "sbx_smart_mode": "Normal", "eq_switch": True,
                    "sbx_smart_level": initial["sbx_smart_level"]}
        if any(result[key] != value for key, value in expected.items()):
            return tr("Scout read back as active · Smart Volume or the equalizer switch differs from the expected state.")
    else:
        saved = writer.zxr_scout_readback
        writer.zxr_scout_readback = None
        if not complete or not saved or saved[0] != target or saved[2] != initial:
            return tr("Scout read back as off · pre-Scout values unavailable for comparison.")
        if result != saved[1]:
            return tr("Scout read back as off · Smart Volume or equalizer values differ from their initial readings.")
        LOG.debug(tr("Scout off · Smart Volume and equalizer returned to their initial values."))
    return None


def mint_context(snapshot):
    if not snapshot or not snapshot.card or not snapshot.session:
        return None
    card, session = snapshot.card, snapshot.session
    return (snapshot.playback_target(), card.requested_output, requested_processing(card),
            card.settings.get("speakers"), card.settings.get("sbx_scout"), card.settings.get("sbx_master"),
            card.pcm_endpoint, card.pcm, card.pcm_started,
            session.default_output, session.graph_clock, session.graph_rate, session.node_rate,
            session.capture_client_nodes,
            tuple((app.serial, app.rate, app.sink_nodes) for app in session.applications), session.configured_sinks)


def optical_context(snapshot):
    manager = bool(snapshot and snapshot.session and snapshot.session.wireplumber_seen)
    return optical_target(snapshot), mint_context(snapshot), manager


def mint_default_compatible(before, after, expected=None):
    configured = after.session.configured_sinks if after.session else ()
    return (len(configured) <= 1 and None not in configured
            and (not configured or configured == before.session.configured_sinks or configured == (expected,)))


@contextmanager
def mint_profile_observation(device):
    token = MINT_PROFILE_DEVICE.set(device)
    try:
        yield
    finally:
        MINT_PROFILE_DEVICE.reset(token)


def send_optical(path, node, operation, validate, gains=(0., 0.)):
    writer = CURRENT.get()
    if not writer or not node:
        return tr("PipeWire target unavailable.")
    try:
        with writer.bound(path.generation, *node[:2], *path.device) as connection:
            revision = writer.watch_route(connection, operation)
            fresh = observe()
            if optical_target(fresh) != path or not validate(fresh):
                return tr("Target, profile or level changed before the command was sent.")
            writer.enqueue(connection, revision, operation, path.default, node[2], *gains)
            writer.finish(connection)
    except WriteRefused as error:
        return str(error)


@refuse_on_card_loss
def change_optical_volume(path, *, percent, expected_level=None):
    before = observe()
    level = level_readback(before, path, "volume") if isinstance(path, OpticalPath) else None
    if (not level or type(percent) is not int or not 0 <= percent <= 100
            or expected_level is not None and level != expected_level):
        return before, tr("S/PDIF volume unavailable or changed.")
    # Use the software pair as the fader reference. Only a gesture may reconcile the two pairs.
    if percent == volume_percent(level.software):
        return before, None
    gains = scaled_gains(balance_reference(path, level.software, ("FL", "FR")), percent)
    error = send_optical(path, path.optical, Operation.OPTICAL_GAIN,
                         lambda fresh: level_readback(fresh, path, "volume") == level, gains)
    after = observe()
    actual = level_readback(after, path, "volume")
    # pw-dump rounds the floats. Confirm both arrays independently, including small steps.
    if (error or not actual or (actual.mute, actual.soft_mute) != (level.mute, level.soft_mute)
            or any(not math.isclose(value, expected, abs_tol=1e-6)
                   for pair in (actual.software, actual.advertised) for value, expected in zip(pair, gains))):
        return after, error or tr("S/PDIF volume unconfirmed on the original target.")
    return after, None


@refuse_on_card_loss
def change_optical_mute(path, *, muted, expected_level=None):
    before = observe()
    level = level_readback(before, path, "mute") if isinstance(path, OpticalPath) else None
    if not level or type(muted) is not bool or expected_level is not None and level != expected_level:
        return before, tr("S/PDIF mute unavailable or changed.")
    wanted = replace(level, mute=muted, soft_mute=muted)
    if wanted == level:
        return before, None
    error = send_optical(path, path.optical, Operation.OPTICAL_MUTE,
                         lambda fresh: level_readback(fresh, path, "mute") == level, (float(muted), 0.))
    after = observe()
    if error or level_readback(after, path, "mute") != wanted:
        return after, error or tr("S/PDIF mute unconfirmed on the original target.")
    return after, None


@refuse_on_card_loss
def change_default(path, *, destination, context, port=None):
    before = observe()
    if (not path or path != optical_target(before) or context != optical_context(before)
            or not destination or destination != optical_destination(before)
            or port is not None and port not in optical_return_ports(before)):
        return before, tr("Output changed since confirmation.")
    partial = ""
    if not path.optical:
        initial_output = path.analog_route.output
        error = write_route(before.playback_target(), Operation.PROFILE, path.combined,
                            lambda fresh: optical_context(fresh) == context)
        if error:
            return observe(), error
        partial = tr("Profile requested. ")
        deadline = time.monotonic() + 4
        with mint_profile_observation(path.device):
            while True:
                sample = observe()
                candidate = optical_target(sample)
                if (sample.generation != path.generation or not sample.card or sample.card.pci != path.pci
                        or CURRENT.get().closing.is_set() or time.monotonic() >= deadline):
                    return sample, partial + tr("New S/PDIF node unconfirmed.")
                new_default = candidate.optical[2] if candidate and candidate.optical else None
                if not mint_default_compatible(before, sample, new_default):
                    return sample, partial + tr("Device or default output changed during the switch.")
                if candidate:
                    if (not sample.session.wireplumber_seen or candidate.device != path.device or candidate.alsa != path.alsa
                            or candidate.profile not in (path.profile, path.combined)):
                        return sample, partial + tr("Device or default output changed during the switch.")
                    if (candidate.optical and candidate.default in (candidate.analog[2], new_default)
                            and candidate.profile == path.combined and candidate.analog_route):
                        if (initial_output != RCA_DIRECT and candidate.analog_route.output != initial_output
                                or sample.session.capture_client_nodes != before.session.capture_client_nodes):
                            return sample, partial + tr("Analog port or capture changed during the switch.")
                        if candidate.default == new_default:
                            return sample, None
                        path = candidate
                        context = optical_context(sample)
                        break
                time.sleep(.05)
    node = path.optical if destination == "optique" else path.analog
    error = send_optical(path, node, Operation.SET_DEFAULT,
                         lambda fresh: optical_context(fresh) == context
                         and (port is None or port in optical_return_ports(fresh)))
    if error:
        return observe(), partial + error
    deadline = time.monotonic() + 3
    default_seen = False
    while True:
        after = observe()
        current = optical_target(after)
        # PCM negotiation can change while WirePlumber publishes the default.
        if (not current or not after.session.wireplumber_seen
                or current.default not in (path.default, node[2])
                or default_seen and current.default != node[2]
                or current != replace(path, default=current.default, pcm=current.pcm, pcm_format=current.pcm_format)):
            state = after.session.default_output if after.session else None
            output = {"analogique": tr("analog"), "optique": tr("optical")}.get(state)
            notice = tr("Target changed. Default read back: {output}. No port change requested.")
            return after, partial + notice.format(output=output or tr("unconfirmed output"))
        if current.default == node[2]:
            if destination == "optique":
                return after, None
            default_seen = True
            partial = tr("Analog default read back. ")
            fresh = after.playback_target()
            if fresh and fresh.route == current.analog_route:
                if not port:
                    return after, None
                if not zxr_processed_output(after.card):
                    return after, partial + tr("Analog mode changed. No port change requested.")
                if port == fresh.route.output:
                    return after, None
                if port not in choices_for(after, "output"):
                    names = {"Enceintes": tr("Speakers"), "Casque": tr("Headphones")}
                    notice = tr("{port} unavailable. Observed port: {observed}.").format(
                        port=names.get(port, port), observed=names.get(fresh.route.output, fresh.route.output))
                    return after, partial + notice
                result, error = switch_mint_output(after, fresh, port, return_path=current)
                if error:
                    route = result.session.playback_route if result.session else None
                    names = {"Enceintes": tr("Speakers"), "Casque": tr("Headphones")}
                    port = names.get(route.output, route.output) if route else tr("unconfirmed output")
                    return result, partial + tr("Observed port: {port}. ").format(port=port) + error
                return result, None
        if CURRENT.get().closing.is_set() or time.monotonic() >= deadline:
            reason = (tr("PCM 0 target unverified. Port unchanged.") if current.default == node[2]
                      else tr("Default output requested but unconfirmed by WirePlumber."))
            return after, partial + reason
        time.sleep(.05)


@refuse_on_card_loss
def change_optical_rca(path, *, context):
    before = observe()
    if not path or path != optical_rca_target(before) or context != optical_context(before):
        return before, tr("Output changed since confirmation.")
    return switch_mint_output(before, path, RCA_DIRECT)


def switch_mint_output(before, target, value, *, return_path=None):
    """Keep the default on this device. WirePlumber owns node replacement and stream policy."""
    optical = isinstance(target, OpticalPath)
    route = target.analog_route if optical else target.route
    if route.output == value:
        return before, None
    profile_change = RCA_DIRECT in (value, route.output)
    if profile_change:
        index = route.alternate_profile
    else:
        index = next(r.index for r in route.routes if r.output == value)
    error = write_route(target, Operation.PROFILE if profile_change else Operation.ROUTE, index,
                        lambda snap: (optical_rca_target(snap) == target if optical else value in choices_for(snap, "output"))
                        and (return_path is None or optical_target(snap) == return_path
                             and snap.session.wireplumber_seen and zxr_processed_output(snap.card))
                        and mint_default_compatible(before, snap)
                        and mint_context(snap) == mint_context(before))
    if error:
        return observe(), error
    device = (route.device_id, route.device_serial) if profile_change else None
    with mint_profile_observation(device):
        return wait_mint_output(before, target, route, value, index, profile_change=profile_change)


def wait_mint_output(before, target, route, value, index, *, profile_change):
    deadline = time.monotonic() + 4
    while True:
        after = observe()
        fresh = after.playback_target()
        if (not after.card or after.generation != target.generation or
                (after.card.alsa, after.card.pci) != (target.alsa, target.pci)):
            return after, tr("The card changed during the switch.")
        if profile_change and before.session.zxr_device:
            device = after.session.zxr_device if after.session else None
            if not device or device[:2] != before.session.zxr_device[:2]:
                return after, tr("The device was replaced during the switch.")
            if device[2] not in (None, route.profile, index):
                return after, tr("The profile changed during the switch.")
        expected = fresh.route.name if fresh and fresh.route.profile == index and profile_change else None
        other_default = bool(after.session and after.session.default_sink
                             and after.session.default_output != "analogique")
        if not mint_default_compatible(before, after, expected) or (other_default and not profile_change):
            return after, tr("The default output changed during the switch.")
        if fresh:
            current = fresh.route
            if (current.device_id, current.device_serial) != (route.device_id, route.device_serial):
                return after, tr("The device was replaced during the switch.")
            if not profile_change and (current.node_id, current.serial, current.profile) != (
                    route.node_id, route.serial, route.profile):
                return after, tr("The node or profile was replaced during the switch.")
            if profile_change and current.profile not in (index, route.profile):
                return after, tr("The profile changed during the switch.")
            if current.profile == (index if profile_change else route.profile):
                if profile_change and (current.profile_name != route.alternate_profile_name
                                       or current.serial == route.serial):
                    return after, tr("The new profile or replacement node is unconfirmed.")
                if current.output == value and (rca_direct(after) or (
                        zxr_processed_output(after.card) and after.card.requested_output == value)):
                    return after, None
                if (profile_change and value in ZXR_PORTS and current.output in ZXR_PORTS
                        and zxr_processed_output(after.card) and current.output == after.card.requested_output
                        and value in choices_for(after, "output")):
                    return switch_mint_output(after, fresh, value)
        if time.monotonic() >= deadline or CURRENT.get().closing.is_set():
            if other_default:
                return after, tr("The default output changed during the switch.")
            return after, tr("Switch unconfirmed: check the profile, port and default output in Mint.")
        time.sleep(.08)


def return_to_processed_mode(before, target, mode):
    after, error = switch_mint_output(before, target, "Enceintes")
    if error:
        return after, tr("Return to PCM 0 incomplete. {error}").format(error=error)
    new_target = after.playback_target()
    # Confirm the replacement independently before binding an ALSA command.
    fresh = observe()
    partial = tr("Speakers profile read back. Switch incomplete. ")
    was_playing = bool(before.card.pcm or before.session.playback_active)
    deadline = time.monotonic() + 4
    while (was_playing and new_target and fresh.playback_target() == new_target and not fresh.card.pcm
           and not CURRENT.get().closing.is_set() and time.monotonic() < deadline):
        time.sleep(.08)
        fresh = observe()
    if (not new_target or fresh.playback_target() != new_target or fresh.session.analog_pcm != "0"
            or new_target.route.output != "Enceintes" or not zxr_processed_output(fresh.card)
            or fresh.card.requested_output != "Enceintes"):
        return fresh, partial + tr("PCM 0 target replaced or unconfirmed.")
    if reason := processed_mode_block(fresh):
        return fresh, partial + reason
    if was_playing and not fresh.card.pcm:
        return fresh, partial + RATE_AWAITING_PCM
    if zxr_card.speaker_layout(fresh.card) != zxr_card.speaker_layout(before.card):
        return fresh, partial + tr("The speakers layout changed during the switch.")
    if (fresh.session.graph_clock != before.session.graph_clock
            or fresh.session.graph_clock != after.session.graph_clock
            or fresh.clock_observation != after.clock_observation):
        return fresh, partial + tr("The clock changed during the switch.")
    master = fresh.card.settings.get("sbx_master")
    if not master or master.value is None or master != after.card.settings.get("sbx_master"):
        return fresh, partial + tr("SBX master changed or unconfirmed.")
    if requested_processing(fresh.card) == mode:
        return fresh, None
    if mode not in processing_choices(fresh):
        return fresh, partial + tr("The SBX master control is unavailable on PCM 0.")
    result, message = change_zxr_processing(new_target, mode, None, before=fresh)
    if result.playback_target() != new_target or requested_processing(result.card) != mode:
        return result, partial + (message or tr("{mode} unconfirmed.").format(mode=mode))
    return result, message


def ae9_switch_basis(snapshot):
    card, session = snapshot.card, snapshot.session
    if card and session:
        return (snapshot.playback_target(), session.ae9_device, session.default_output,
                session.configured_sinks, session.default_capture, session.ae9_defaults, card.requested_output,
                card.settings.get("acm_auto"), card.settings.get("acm_headphones"),
                card.capture_settings.get("mic_jack"), card.settings.get("acm_display"),
                ae9_master_basis(snapshot))


def ae9_format_ready(snapshot):
    card, session = snapshot.card, snapshot.session
    if (snapshot.ae9_command_blocker(snapshot, "route") or not card.ae9_rates
            or not session.wireplumber_seen or not card.pcm_confirmed
            or not playable_now(card, session.channels, requested_processing(card))):
        return False
    route = session.ae9_analog_route
    if session.channels != (6 if route.profile_name in ae9_card.ACP_SURROUND else 2):
        return False
    return (not card.pcm and not session.playback_active) or bool(snapshot.ae9_playback_pcm())


def ae9_processing_basis(snapshot, mode):
    master = snapshot.card.settings.get("sbx_master") if snapshot.card else None
    if mode == "Direct" or mode == "DSP" and (master is None or master.value is False and not master.writable):
        return ae9_format_basis(snapshot)
    return ae9_format_basis(snapshot), ae9_dsp_basis(snapshot)


def ae9_format_basis(snapshot):
    if snapshot.card and snapshot.session:
        return (ae9_format_context(snapshot), snapshot.card.pcm, snapshot.card.pcm_format,
                snapshot.clock_observation)


def ae9_format_context(snapshot):
    """Invariants across the two acknowledged clock writes, even if PCM reopens."""
    card, session = snapshot.card, snapshot.session
    if card and session:
        return (ae9_switch_basis(snapshot), card.ae9_rates, card.ae9_surround, session.channels,
                tuple(card.settings.get(key) for key in ae9_card.FORMAT_CHOICES),
                frozenset((app.serial, app.rate, app.sink_nodes) for app in session.applications))


def ae9_setting_request(snapshot, target, key, value):
    return (isinstance(target, PlaybackTarget) and target.model == "ae9"
            and snapshot.playback_target() == target
            and snapshot.session.ae9_device == (target.route.device_id, target.route.device_serial,
                                                 target.route.profile, target.route.profile_name)
            and any(type(value) is type(choice) and value == choice for choice in choices_for(snapshot, key)))


def ae9_same_defaults(before, after, *, profile=False):
    old, new = before.session, after.session
    if (new.configured_sinks != old.configured_sinks
            or new.default_output != old.default_output or new.default_capture != old.default_capture):
        return False
    if profile and old.default_output == "analogique" and old.ae9_defaults and new.ae9_defaults:
        # The analog sink name changes with the mapping. The capture and
        # configured default source names must still be preserved.
        return old.ae9_defaults[1:] == new.ae9_defaults[1:]
    return old.ae9_defaults == new.ae9_defaults


def refresh_ae9_output(*, follow=True, incremental=False):
    """Follow a hardware-originated port change once, on the same ACP mapping."""
    writer = CURRENT.get()
    if writer and not incremental:
        writer.observer.close()
    observer = writer.observer if incremental and writer else None
    now = time.monotonic() if observer else None
    if observer:
        if ae9.reload_notice_active():
            # Release the control fd before any PipeWire roundtrip. The
            # normal driver reload helper waits for observing apps to close.
            observer.close()
            observer.unresponsive = None
        elif not writer.closing.is_set():
            if not follow:
                writer.ae9_output_sample = None
                writer.ae9_follow_pending = False
            if not writer.ae9_follow_pending and not observer.due(now):
                return observer.last_snapshot
    token = OBSERVATION.set(observer)
    try:
        snapshot = observe()
    except BaseException:
        if observer:
            observer.close()
        raise
    finally:
        OBSERVATION.reset(token)
    if observer:
        observer.remember(snapshot, now)
    if not writer:
        return snapshot
    previous, pending = writer.ae9_output_sample, writer.ae9_follow_pending
    writer.ae9_output_sample, writer.ae9_follow_pending = snapshot if follow else None, False
    if not follow or not previous or snapshot.ae9_command_blocker(previous, "identity"):
        return snapshot
    route = snapshot.session.ae9_analog_route
    target = snapshot.playback_target()
    requested = snapshot.card.requested_output
    if (not route or requested == route.output or route != previous.session.ae9_analog_route
            or snapshot.session.ae9_device != previous.session.ae9_device
            or not ae9_same_defaults(previous, snapshot)
            or not ae9_setting_request(snapshot, target, "output", requested)):
        return snapshot
    if previous.card.requested_output == route.output:
        # Wait one observation for ACP/ALSA to converge by themselves.
        writer.ae9_follow_pending = True
        if observer:
            observer.follow_after = now + .4
    elif pending and ae9_switch_basis(previous) == ae9_switch_basis(snapshot):
        if observer and now < observer.follow_after:
            # Faster event delivery must not shorten Mint's convergence window.
            writer.ae9_follow_pending = True
            return snapshot
        writer.observer.close()
        snapshot, error = change_ae9_output(snapshot, target, "output", requested, ae9_switch_basis(snapshot))
        writer.ae9_output_sample = snapshot
        if error:
            LOG.warning("AE-9 · ACM / ACP · %s", error)
    return snapshot


def wait_ae9_output(before, writer, connection, revision, target, index, output, profile):
    base = target.route
    parent = (base.device_id, base.device_serial)
    deadline = time.monotonic() + 4
    while True:
        after = observe()
        if writer.closing.is_set() or after.ae9_command_blocker(before, "identity"):
            return after, tr("The card changed during the switch.")
        session = after.session
        device, current = session.ae9_device, session.ae9_analog_route
        if device and (device[:2] != parent or device[2] not in (base.profile, index if profile else base.profile)):
            return after, tr("The device or profile changed during the switch.")
        if session.configured_sinks != before.session.configured_sinks:
            return after, tr("The default output changed during the switch.")
        wanted_profile = index if profile else base.profile
        if current:
            if ((current.device_id, current.device_serial) != parent
                    or not profile and (current.node_id, current.serial) != (base.node_id, base.serial)):
                return after, tr("The node or profile was replaced during the switch.")
            if current.profile == wanted_profile:
                if profile and (current.profile_name != base.alternate_profile_name or current.serial == base.serial):
                    return after, tr("The new profile or replacement node is unconfirmed.")
                if (session.wireplumber_seen and current.output == after.card.requested_output
                        and (current.output == output or profile
                             and before.card.requested_output != base.output
                             and current.output in (port.output for port in current.routes))
                        and (profile or current.active_index == index)):
                    if not ae9_same_defaults(before, after, profile=profile):
                        return after, tr("The session default changed during the switch.")
                    return after, None
        if time.monotonic() >= deadline:
            return after, tr("Switch unconfirmed: check the profile, port and default output in Mint.")
        revision = writer.wait_route_event(connection, revision)


def change_ae9_output(before, target, key, value, expected):
    writer = CURRENT.get()
    route = target.route
    profile = key == "stream_layout"
    if not writer or expected != ae9_switch_basis(before):
        return before, tr("Switch canceled: the session changed since confirmation.")
    if not profile and route.output == value == before.card.requested_output:
        return before, None
    if profile:
        operation, index, output = Operation.AE9_PROFILE, route.alternate_profile, route.output
    else:
        operation, index, output = Operation.AE9_ROUTE, next(p.index for p in route.routes if p.output == value), value
    try:
        with writer.bound(target.generation, route.node_id, route.serial,
                          route.device_id, route.device_serial, ae9_scope="output") as connection:
            revision = writer.watch_route(connection, operation)
            fresh = observe()
            if (not ae9_setting_request(fresh, target, key, value)
                    or fresh.ae9_command_blocker(before, "identity") or ae9_switch_basis(fresh) != expected):
                return fresh, tr("Request canceled: the route, profile or setting changed.")
            writer.enqueue(connection, revision, operation, index, route.profile_device)
            writer.finish(connection)
            return wait_ae9_output(before, writer, connection, revision, target, index, output, profile)
    except WriteRefused as error:
        return observe(), str(error)


def change_ae9_scalar(before, target, key, value, expected):
    writer = CURRENT.get()
    capture = isinstance(target, CaptureTarget)
    if capture:
        def basis(snapshot):
            return snapshot.card.capture_settings.get(key) if snapshot.card else None
        controls, route = ae9_card.CAPTURE_CONTROLS, target.binding
        setting = basis(before)
        if key in (*ae9_card.VOICE_CHOICES, "monitor"):
            basis = ae9_voice_basis
    else:
        basis = ae9_setting_basis(key)
        controls, route = ae9_card.PLAYBACK_CONTROLS, target.route
        setting = before.card.settings[key]
    if not writer or expected != basis(before):
        return before, tr("Request canceled: the route, profile or setting changed.")
    previous = setting.value
    dsp = key in ae9_card.DSP_CONTROLS
    guard = (ae9_monitor_start_unchanged if capture and key == "monitor" and value is True else
             ae9_voice_unchanged if capture and key in (*ae9_card.VOICE_CHOICES, "monitor") else
             ae9_dsp_unchanged if dsp else ae9_setup_unchanged if key in ae9_card.SETUP_CONTROLS else None)
    if previous == value and key != "eq_preset":
        return before, None
    card = alsa_target_card(target, "ae9", acm=True)
    if not card:
        return before, tr("ALSA write refused.")
    name = controls[key][0]
    if key in EQ_GAINS:
        previous += 12
    if type(previous) is str:
        previous = setting.choices.index(previous)
    node = target if capture else route
    parent_serial = route.serial if capture else route.device_serial
    try:
        with closing(mixer.Mixer(card.id)) as handle, closing(mixer.Mixer(card.id)) as reader:
            control = mixer_control(handle, name)
            if not ae9_card.scalar_descriptor(key, control) or handle.get(control) != previous:
                return observe(), tr("ALSA write refused.")
            with writer.bound(target.generation, node.node_id, node.serial,
                              route.device_id, parent_serial, ae9_scope=key) as connection:
                revision = writer.watch_mixer(connection, on_route=True, watch_links=False)

                def send(ctl, element):
                    fresh = observe()
                    allowed = ae9_capture_allowed if capture else ae9_setting_request
                    if (not allowed(fresh, target, key, value)
                            or fresh.ae9_command_blocker(before, "capture" if capture else "route")
                            or basis(fresh) != expected
                            or dsp and ae9_dsp_basis(fresh) != ae9_dsp_basis(before)
                            or alsa_target_card(target, "ae9", acm=True) != card):
                        raise WriteRefused(tr("Request canceled: the route, profile or setting changed."))
                    result = writer.write_alsa_bound(connection, revision, target.generation, False,
                                                   writer.commit_ae9_acm, handle, reader, control, card,
                                                   previous, ctl, element,
                                                   (lambda r: guard(r, before)) if guard else None,
                                                   expected_clock=before.clock_observation if key == "direct" else None)

                    if key == "monitor" and value is True and result >= 0 and LISTEN_EMITTED.get():
                        LISTEN_EMITTED.get().set()
                    return result

                handle.set(control, value + 12 if key in EQ_GAINS else value, write=send)
    except mixer.CardLost:
        return card_lost_snapshot(), CARD_LOST
    except OSError as error:
        return observe(), str(error)
    if key == "headphone_profile":
        # HP_SETTLE_MS is 700. Selection is observable, DSP upload completion is not.
        if writer.closing.wait(.75):
            return observe(), tr("Audio connection renewed or closed.")
    after = observe()
    if (after.ae9_command_blocker(before, "identity")
            or (after.capture_target("mic") != target if capture else after.session.ae9_analog_route != route)
            or ae9_card.active_value(after.card.capture_settings if capture else after.card.settings, key) != value):
        return after, tr("The readable value differs from the requested value.")
    if key == "headphone_profile" and (before.card.ae9_firs != after.card.ae9_firs
            or after.card.settings[key].choices != setting.choices or not choices_for(after, key)):
        return after, tr("The requested setting could not be confirmed.")
    if dsp and any(ae9_card.active_value(after.card.settings, k) != v
                   for k, v in ae9_dsp_delta(key, value).items()):
        return after, tr("The readable value differs from the requested value.")
    return after, None


@refuse_on_card_loss
def change_setting(target, *, setting, value, report=None, require_dsp=False, require_open_pcm=False,
                   admit=None, expected_level=None, mint_expected=None):
    before = observe()
    if target and target.model == "ae9":
        if (not ae9_setting_request(before, target, setting, value)
                or setting not in ("output", "stream_layout", "eq_flat", *ae9_card.DSP_CONTROLS,
                                   *ae9_card.SETUP_CONTROLS, *ae9_card.ACM_SWITCHES, *ae9_card.FORMAT_CHOICES)):
            return before, tr("Control unavailable for this output.")
        if expected_level is not None and level_readback(before, target, setting) != expected_level:
            return before, tr("Setting canceled: the audio value changed before it was sent.")
        if setting == "eq_flat":
            return apply_ae9_group(before, target, dict.fromkeys(EQ_BAND_KEYS, 0), mint_expected)
        if setting in ("output", "stream_layout"):
            return change_ae9_output(before, target, setting, value, mint_expected)
        return change_ae9_scalar(before, target, setting, value, mint_expected)
    if mint_expected is not None and mint_context(before) != mint_expected:
        return before, tr("Switch canceled: the session changed since confirmation.")
    if expected_level is not None and level_readback(before, target, setting) != expected_level:
        return before, tr("Setting canceled: the audio value changed before it was sent.")
    card = before.card
    if not target or target.generation is None or card is None or before.playback_target() != target:
        return before, tr("Request canceled: the output changed or is no longer confirmed.")
    if target.model == "zxr":
        if setting == "processed_mode" and (reason := processed_mode_block(before)):
            return before, reason
        if not any(type(value) is type(choice) and value == choice for choice in choices_for(before, setting)):
            return before, tr("Setting unavailable for this output.")
        if mint_expected is None and (setting == "processed_mode" or
                setting == "output" and (value == RCA_DIRECT or rca_direct(before))):
            return before, tr("Mint profile change needs confirmation.")
        if setting == "processed_mode":
            return return_to_processed_mode(before, target, value)
        if setting == "output":
            if target.route.profile_name and (value == RCA_DIRECT or rca_direct(before) or zxr_processed_output(card)):
                return switch_mint_output(before, target, value)
            key = "direct_output"
            return write_zxr_control(before, target, ZXR_PLAYBACK_CONTROLS[key][0], ZXR_PORTS[value],
                                     card.settings[key].value, zxr_setting_reader(key))
        if setting == "sbx_master":
            return change_zxr_processing(target, "SBX" if value else "DSP", report, before=before)
        if setting == "eq_flat":
            start = before.card.settings
            for key in EQ_BAND_KEYS:
                if key not in before.card.settings or before.card.settings[key] != start[key]:
                    return before, tr("Flattening interrupted: a band changed.")
                before, error = change_zxr_effect(before, target, key, 0)
                if error:
                    return before, tr("Partially flattened. {error}").format(error=error)
            return before, None
        return change_zxr_effect(before, target, setting, value)
    if require_dsp:
        if require_open_pcm and not card.pcm:
            return before, tr("SBX master unchanged: playback PCM is closed or unconfirmed.")
        if not sbx_master_on_dsp(card):
            return before, tr("SBX master unchanged: the DSP path or requested Direct mode changed.")
        if reason := processing_path_block(card, "SBX" if value else "DSP"):
            return before, reason
    if (value not in choices_for(before, setting) or (setting in EQ_GAINS and type(value) is not int)
            or (setting == "eq_flat" and value is not True)):
        return before, tr("Setting unavailable for this output.")
    route = target.route
    requested = None
    error = None
    if setting == "output":
        if card.output == value:
            return before, None
        requested = next(choice for choice in route.routes if choice.output == value)
        error = write_route(target, Operation.ROUTE, requested.index,
                            lambda fresh: value in choices_for(fresh, setting))
        applied = error is None
    elif setting == "stream_layout":
        error = write_route(target, Operation.PROFILE, route.alternate_profile,
                            lambda fresh: value in choices_for(fresh, setting))
        applied = error is None
    else:
        if setting not in ("eq_flat", "eq_preset") and card.settings[setting].value == value:
            return before, None
        if admit:
            before = replace(before, clock_observation=admit(before))
        applied = set_alsa_setting(target, setting, value, before)
    if not applied:
        message = (tr("Flattening interrupted. Bands show their observed values.")
                   if setting == "eq_flat" else tr("Command refused or output became unavailable."))
        return observe(), error or message

    # The driver may report the requested port before ACP has finished the switch.
    deadline = time.monotonic() + 4
    while True:
        after = observe()
        if report:
            report(after)
        card = after.card
        if (after.generation != target.generation or not card
                or (card.alsa, card.pci) != (target.alsa, target.pci)):
            return after, tr("The card changed during adjustment.")
        fresh = after.playback_target()
        if requested is not None:
            confirmed = bool(fresh and fresh.route.profile_confirmed and fresh.route.name == requested.name
                             and fresh.route.active_index == requested.index
                             and fresh.route.device_serial == target.route.device_serial
                             and fresh.route.profile == target.route.profile and card.output == value)
        elif setting == "stream_layout":
            confirmed = bool(fresh and fresh.route.profile_confirmed
                             and fresh.route.device_serial == target.route.device_serial
                             and fresh.route.profile == route.alternate_profile
                             and after.session is not None and after.session.channels == value
                             and (not card.pcm or card.pcm[1] == value))
        elif setting == "eq_flat":
            confirmed = bool(fresh and fresh.route == target.route and all(
                (band := card.settings.get(key)) is not None and band.value == 0 for key in EQ_BAND_KEYS
            ))
        else:
            readback = card.settings.get(setting)
            confirmed = bool(readback and readback.value == value and fresh and (
                fresh.route == target.route if setting in DSP_CONTROLS
                else fresh.route.output == target.route.output
            ))
        if confirmed:
            LOG.debug("Relecture confirmée · %s = %r · port %s · traitement %s.",
                      setting, value, card.output, card.processing)
            return after, None
        if time.monotonic() >= deadline:
            actual = card.settings.get(setting)
            LOG.debug("Relecture expirée · %s demandé=%r, relu=%r · port %s · traitement %s.",
                      setting, value, actual.value if actual else None, card.output, card.processing)
            return after, tr("The requested setting could not be confirmed.")
        time.sleep(.2)


def test_layout(snapshot):
    target = snapshot.playback_target()
    if (not target or target.model != "ae9" or not target.volume or not target.route.profile_confirmed
            or len(snapshot.session.ae9_defaults) != 3 or len(snapshot.session.ae9_defaults[0]) != 1
            or len(snapshot.session.configured_sinks) > 1
            or snapshot.ae9_command_blocker(snapshot, "playback")
            or snapshot.session.default_output != "analogique" or not snapshot.session.ae9_route_levels
            or snapshot.session.ae9_route_levels[1] or not snapshot.card.pcm_confirmed):
        return ()
    route = target.route
    layout = (ae9_card.SURROUND_CHANNELS if route.profile_name in ae9_card.ACP_SURROUND else
              ae9_card.STEREO_CHANNELS if route.profile_name in ae9_card.ACP_STEREO else ())
    if not layout or layout != snapshot.session.ae9_route_levels[2]:
        return ()
    if snapshot.card.pcm and snapshot.card.pcm[1] != len(layout):
        return ()
    if route.output == "Casque" and (len(layout) != 2 or
            ae9_card.active_value(snapshot.card.settings, "line_virtual") is not False):
        return ()
    return layout


def testable_channels(snapshot):
    layout = test_layout(snapshot)
    if not layout:
        return ()
    if snapshot.card.requested_output == "Casque" or ae9_card.active_value(snapshot.card.settings, "direct") is True:
        return layout
    config = ae9_card.active_value(snapshot.card.settings, "speakers")
    return tuple(ch for ch in layout if ch in ae9_card.LAYOUTS.get(config, ()))


def can_test_channels(snapshot):
    return bool(testable_channels(snapshot))


def test_links(token, sink, nodes, channel_links, topology, ports, owners):
    if not token or not sink:
        return ()
    matches = [n for n in nodes if n.props.get("openblaster.test.token") == token]
    if len(matches) != 1:
        return ()
    source = matches[0]
    if (source.info.get("state") != "running" or topology.get(source.id) != {sink.id}
            or source.props.get("media.class") != "Stream/Output/Audio"
            or not all(source.props.get(key) is True for key in
                       ("node.dont-fallback", "node.dont-move", "node.dont-reconnect"))):
        return ()
    pairs = []
    for src, dst, out_port, in_port in channel_links:
        if src != source.id:
            continue
        if (dst != sink.id or owners.get(out_port) != src or owners.get(in_port) != dst
                or not ports.get(out_port) or ports[out_port] != ports.get(in_port)):
            return ()
        pairs.append(ports[out_port])
    return tuple(sorted(pairs))


def ae9_listen_basis(snapshot):
    """The confirmed microphone and headphone connection and safe gain."""
    if not snapshot or not snapshot.card or not snapshot.session:
        return None
    target = snapshot.capture_target("mic")
    output = snapshot.playback_target()
    card, session = snapshot.card, snapshot.session
    if (not target or target.channels != ae9_card.STEREO_CHANNELS
            or card.driver != "0.14.1-zxr"
            or not output or output.model != "ae9" or output.route.output != "Casque"
            or card.requested_output != "Casque" or card.output != "Casque"
            or not output.route.profile_confirmed or test_layout(snapshot) != ae9_card.STEREO_CHANNELS
            or not session.ae9_route_levels or volume_percent(session.ae9_route_levels[0]) not in range(11)
            or ae9_card.active_value(card.settings, "master_volume") not in range(137)
            or ae9_card.active_value(card.settings, "line_virtual") is not False
            or ae9_card.active_value(card.capture_settings, "phantom") is not False
            or session.ae9_mic_feedback or not snapshot.capture_meter_target("mic")):
        return None
    direct = ae9_card.active_value(card.settings, "direct")
    if type(direct) is not bool:
        return None
    return (target, output, direct, ae9_master_basis(snapshot),
            ae9_card.active_value(card.capture_settings, "mic_gain"),
            ae9_card.active_value(card.capture_settings, "mic_volume"),
            card.settings.get("acm_headphones"), card.capture_settings.get("mic_jack"),
            capture_level(snapshot, "mic"))


def ae9_listen_modes(snapshot):
    basis = ae9_listen_basis(snapshot)
    if not basis or ae9_card.active_value(snapshot.card.capture_settings, "monitor") is not False:
        return ()
    reading = snapshot.card.capture_settings.get("monitor")
    # The driver fixed Voice Clarity after monitor-off in 0.12.7.
    return ("software",) if basis[2] or not reading or not reading.writable else ("hardware", "software")


def stop_owned_monitor(handle, card, target, initial):
    """Only turn off our own activation on the still-open, confirmed ALSA card."""
    name = ae9_card.CAPTURE_CONTROLS["monitor"][0]

    def admit():
        if alsa_target_card(target, "ae9", acm=True) != card:
            raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))
        current = observe_card(card, target.pci)
        fields = ("module_build_id", "module_srcversion", "driver", "subsystem_id")
        if not current or any(getattr(current, k) != getattr(initial, k) for k in fields):
            raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))

    admit()
    control = mixer_control(handle, name)
    if not ae9_card.scalar_descriptor("monitor", control):
        raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))
    if handle.get(control):
        handle.set(control, False, write=lambda ctl, element: handle.write_prepared(
            ctl, element, card=(card.index, card.id), admit=admit))
    if handle.get(control) is not False:
        raise WriteRefused(tr("Microphone monitor stop unconfirmed: card changed."))


def listen_process(command, serial, token, *, capture=False):
    props = ("node.dont-fallback=true node.dont-move=true node.dont-reconnect=true "
             "stream.dont-remix=true node.description=Open-Blaster-Listen ")
    props += ("openblaster.capture.token=" + token + " openblaster.listen=true" if capture
              else "openblaster.test.token=" + token)
    args = [command, "--target", str(serial), "--raw", "--format", "s16",
            "--rate", "48000", "--channels", "2", "--channel-map", "FL,FR",
            "--latency", "20ms", "-P", "{ " + props + " }", "-"]
    return subprocess.Popen(args, stdin=subprocess.DEVNULL if capture else subprocess.PIPE,
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=session_environment())


def ae9_dsp_path_ready(snapshot):
    if snapshot.card.pcm_endpoint == "pcm0p" and snapshot.card.pcm and snapshot.card.processing == "DSP":
        return True
    # SBC 0.27.0 card.py, scoped to this PCI device. An inaccessible journal
    # is inconclusive; the explicit listening session can warm the path.
    up = r"switching the running stream to DSP mode|router chip stream format (0x[0-9a-f]{2} ok|now 0x)"
    down = r"DSP firmware downloaded and running|Direct Mode on"
    try:
        log = subprocess.run(["journalctl", "-k", "-b", "-q", "--no-pager", "-o", "cat",
                              "-g", f"{up}|{down}"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return False
    lines = [line for line in log.stdout.splitlines() if snapshot.card.pci in line]
    return log.returncode == 0 and bool(lines and re.search(up, lines[-1]))


def run_ae9_listen(target, mode, cancelled, expected, report, *, progress=None):
    """An explicit, cancellable listening session. Never rearm it."""
    writer = CURRENT.get()
    first = observe()
    refused = tr("Microphone monitoring unavailable on this connection.")
    if (not writer or cancelled.is_set() or not expected or expected != ae9_listen_basis(first)
            or target != expected[0] or mode not in ae9_listen_modes(first)):
        return first, refused
    token = "oblisten" + os.urandom(12).hex()
    marker = TEST_TOKEN.set(token)
    card = handle = recorder = player = feeder = None
    owned = False
    emitted = Event()
    done = Event()
    expiry = 0.
    error = None
    try:
        # A silent playback explicitly warms the DSP path if needed. The
        # software path also starts silent until both exact links are observed.
        if mode == "hardware":
            card = alsa_target_card(target, "ae9", acm=True)
            if not card:
                raise WriteRefused(refused)
            handle = mixer.Mixer(card.id)
        else:
            recorder = listen_process("pw-record", target.serial, token, capture=True)
        snap = first
        if recorder or not ae9_dsp_path_ready(first):
            player = listen_process("pw-play", expected[1].route.serial, token)

            def feed():
                silence = bytes(960)
                try:
                    while not (done.is_set() or cancelled.is_set() or writer.closing.is_set()):
                        block = recorder.stdout.read(len(silence)) if recorder else silence
                        if len(block) != len(silence):
                            break
                        if recorder and time.monotonic() < expiry:
                            # Keep a generous digital margin, with no samples
                            # retained beyond this block and the playback pipes.
                            block = struct.pack("<480h", *(v // 8 for v in struct.unpack("<480h", block)))
                        else:
                            block = silence
                        player.stdin.write(block)
                        player.stdin.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    done.set()

            feeder = Thread(target=feed, daemon=True)
            feeder.start()
            deadline = time.monotonic() + 4
            while not cancelled.is_set() and not writer.closing.is_set():
                snap = observe()
                if (done.is_set() or ae9_listen_basis(snap) != expected
                        or ae9_card.active_value(snap.card.capture_settings, "monitor") is not False):
                    raise WriteRefused(refused)
                ready = (snap.session.ae9_test_links == ("FL", "FR") and snap.card.pcm_endpoint == "pcm0p"
                         and snap.card.pcm and snap.card.pcm[1] == 2)
                if recorder:
                    ready = ready and snap.ae9_capture_reader_state(target, token) is True
                if ready:
                    break
                if time.monotonic() > deadline:
                    raise WriteRefused(refused)
                cancelled.wait(.03)
        if cancelled.is_set() or writer.closing.is_set():
            return observe(), None
        if mode == "hardware":
            if player and snap.card.processing != "DSP":
                raise WriteRefused(refused)
            permission = LISTEN_PERMISSION.set(expected)
            emission = LISTEN_EMITTED.set(emitted)
            try:
                # The normal Kit/PipeWire guard checks the fresh route and
                # all CrystalVoice controls at the moment of this write.
                after, error = change_capture(target, key="monitor", value=True,
                                              voice_expected=ae9_voice_basis(snap))
            finally:
                LISTEN_PERMISSION.reset(permission)
                LISTEN_EMITTED.reset(emission)
                owned = emitted.is_set()
            if error or not owned or not after.card or ae9_card.active_value(after.card.capture_settings, "monitor") is not True:
                raise WriteRefused(error or refused)
            # Path is warm. Release our silent stream, leaving the driver
            # responsible for its mic binding and DSP mix.
            if player:
                done.set()
                player.kill()
                player.wait()
                feeder.join()
        report(mode)
        next_report = 0.
        while not cancelled.is_set() and not writer.closing.is_set():
            snap = observe()
            state = ae9_card.active_value(snap.card.capture_settings, "monitor") if snap.card else None
            if owned and state is False:
                owned = False
                raise WriteRefused(refused)
            if ae9_listen_basis(snap) != expected or state is not owned:
                raise WriteRefused(refused)
            if recorder:
                if (done.is_set() or snap.session.ae9_test_links != ("FL", "FR")
                        or snap.ae9_capture_reader_state(target, token) is not True):
                    raise WriteRefused(refused)
                expiry = time.monotonic() + .18
            if progress and time.monotonic() >= next_report:
                progress(snap)
                next_report = time.monotonic() + .4
            cancelled.wait(.05)
    except (OSError, ValueError) as exc:
        error = str(exc)
    finally:
        expiry = 0.
        done.set()
        for proc in (player, recorder):
            if proc and proc.poll() is None:
                proc.kill()
            if proc:
                proc.wait()
        if feeder:
            feeder.join()
        for proc, stream in ((player, "stdin"), (recorder, "stdout")):
            if proc:
                getattr(proc, stream).close()
        TEST_TOKEN.reset(marker)
        if handle:
            try:
                if owned:
                    stop_owned_monitor(handle, card, target, first.card)
            except OSError as exc:
                error = str(exc)
            finally:
                handle.close()
    return observe(), error


def channel_block(layout, channel, start):
    # 5 ms, s16le at 48 kHz. A 440 Hz tone (80 Hz for the sub), below -48 dBFS.
    frame = struct.Struct("<" + "h" * len(layout))
    data = bytearray(frame.size * 240)
    if channel is not None:
        frequency = 80 if channel == "LFE" else 440
        offset = 2 * layout.index(channel)
        for i in range(240):
            n = start + i
            envelope = max(0., min(1., n / 960, (28800 - n) / 960))
            value = round(128 * envelope * math.sin(math.tau * frequency * n / 48000))
            struct.pack_into("<h", data, frame.size * i + offset, value)
    return data


def test_channels(target, channels, cancelled, on_channel, *, expected=None):
    """Start silent. Require the exact client links and PCM before every short lease."""
    refused = tr("Channel test unavailable: the stream destination could not be guaranteed.")
    writer = CURRENT.get()
    first = observe()
    if (not writer or not cancelled or cancelled.is_set() or not channels or not expected
            or first.playback_target() != target or ae9_setup_basis(first) != expected
            or not all(ch in testable_channels(first) for ch in channels)):
        return first, refused
    layout = test_layout(first)
    token = "ob" + os.urandom(12).hex()
    args = ["pw-play", "--raw", "--format", "s16", "--rate", "48000", "--latency", "10ms",
            "--channels", str(len(layout)), "--channel-map", ",".join(layout),
            "--target", str(target.route.serial), "-P",
            "{ node.dont-fallback=true node.dont-move=true node.dont-reconnect=true "
            "stream.dont-remix=true openblaster.test.token=" + token + " }", "-"]
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, env=session_environment())
    except OSError:
        return first, refused
    lease = (None, 0)
    done = Event()

    def feed():
        previous, cursor = None, 0
        try:
            while not (done.is_set() or cancelled.is_set() or writer.closing.is_set()):
                channel, until = lease
                if channel != previous:
                    previous, cursor = channel, 0
                play = channel if cursor < 28800 and time.monotonic() < until else None
                proc.stdin.write(channel_block(layout, play, cursor))
                proc.stdin.flush()
                cursor += 240
        except (OSError, ValueError):
            pass
        finally:
            done.set()

    feeder = Thread(target=feed, daemon=True)
    marker = TEST_TOKEN.set(token)
    feeder.start()
    error = None
    try:
        for channel in channels:
            start = None
            deadline = time.monotonic() + 2
            while not cancelled.is_set() and not writer.closing.is_set():
                snap = observe()
                now = time.monotonic()
                if (done.is_set() or proc.poll() is not None or snap.playback_target() != target
                        or ae9_setup_basis(snap) != expected or test_layout(snap) != layout):
                    raise WriteRefused(refused)
                if (snap.session.ae9_test_links != tuple(sorted(layout)) or not snap.card.pcm
                        or snap.card.pcm_endpoint != "pcm0p" or not snap.card.processing):
                    if start is not None or now > deadline:
                        raise WriteRefused(refused)
                else:
                    if start is None:
                        start = now
                        on_channel(channel)
                    if now - start > .85:
                        break
                    lease = (channel, now + .18)
                cancelled.wait(.03)
            lease = (None, 0)
            if cancelled.is_set() or writer.closing.is_set():
                break
    except OSError as exc:
        error = str(exc)
    finally:
        TEST_TOKEN.reset(marker)
        done.set()
        proc.kill()
        proc.wait()
        feeder.join()
        try:
            proc.stdin.close()
        except OSError:
            pass
    return observe(), error


DEMO_CARDS = {key: boards.MODELS[key].name for key in ("zxr", "ae7", "ae9")}


def demo(model="ae9"):
    if model not in DEMO_CARDS:
        raise ValueError(f"Unknown demonstration model: {model}")
    if model != "ae9":
        return _demo_stereo_card(model)
    pci, rate, generation = "0000:07:00.0", 48000, 1
    analog, hdmi = "AE-9 · Analogique", "Écran · HDMI"
    # The fixture knows the applied output independently of Head Unit Output.
    # In a real observation that ALSA value is only the requested output.
    stream = PlaybackApplication("Plex", analog, rate, None, (.27, .27), False,
                                 sink_nodes=(21,), channels=("FL", "FR"), running=True)
    microphone = CaptureSource(CaptureTarget("AE9", pci, "mic", 23, 123, generation, model="ae9"),
                               "ACM · Microphone", "running", None, None, ("FL", "FR"), (rate, 2, "S32LE"))
    return Snapshot(
        CardState("ae9", DEMO_CARDS[model], "AE9", pci, "0.14.0",
                  "Casque", None, (rate, 2), (rate, 2), True,
                  pcm_format="S32_LE", pcm_endpoint="pcm0p", requested_output="Casque",
                  settings={"output": Setting("Headphones", (), False),
                            "card_answering": Setting(True, (), False),
                            "acm_headphones": Setting(True, (), False),
                            "acm_auto": Setting(False, (), False), "acm_display": Setting(True, (), False),
                            "line_virtual": Setting(False, (), False),
                            "direct": Setting(False, (), False), "sbx_master": Setting(False, (), False)},
                  capture_settings={"mic_jack": Setting(False, (), False), "phantom": Setting(False, (), False)},
                  capture_formats={"mic": ((rate, 2), "S32_LE"), "line": (None, None),
                                   "optical": (None, None), "what_u_hear": (None, None)},
                  pci_id="1102:0010", subsystem_id="1102:0071", module=boards.DRIVER,
                  ae9_running_pcms=frozenset(("pcm0p", "pcm0c"))),
        "Carte détectée",
        Session(hdmi, analog, (65, False), "Microphone", ((stream.title, analog), ("Firefox", hdmi)),
                channels=2, node_format="S32LE", node_rate=rate, inputs={"mic": microphone},
                applications=(stream, PlaybackApplication("Firefox", hdmi, None, None, running=True)),
                monitor=PlaybackMonitor(pci, 121, "demo-ae9-analog", 1), playback_active=True,
                default_capture="mic", graph_rate=rate, analog_node=21,
                capture_client_nodes=(23,), capture_stereo_nodes=(23,)),
        simulated=True, generation=generation,
    )


def _demo_stereo_card(model):
    """Illustrative PCM 0 snapshots, with no live route binding or write capability."""
    board = boards.MODELS[model]

    def observed(value):
        return Setting(value, (), False, False)

    zxr = model == "zxr"
    rate = 48000
    device = "0000:06:00.0" if zxr else "0000:08:00.0"
    speakers = "creative-zxr-output;output-speaker" if zxr else ae7.SPEAKERS_STEREO
    analog = f"{board.short} · Analogique"
    mic = "ACM · Microphone" if zxr else "Microphone"
    pcm = ((rate, 2), "S32_LE")
    playback = {
        "output": observed("Speakers"),
        "speakers": observed("2.1" if zxr else "2.0"),
        "sbx_master": observed(not zxr),
        "sbx_scout": observed(False),
        "sbx_crystalizer_switch": observed(not zxr),
        "sbx_crystalizer_level": observed(35),
        "eq_switch": observed(True),
        "eq_preset": observed("Custom" if zxr else "Flat"),
        "eq_pregain": observed(-20 if zxr else 0),
        **{band: observed(0) for band in EQ_BAND_KEYS},
    }
    if zxr:
        playback.update(jack_headphones=observed(True), acm_gain=observed(False))
    else:
        playback.update(direct=observed(False), jack_front=observed(True),
                        jack_headphones=observed(False), optical=observed(True), mirror=observed(False))
    card = CardState(
        model, board.name, board.card_id, device, "0.14.1-zxr" if zxr else "0.14.0",
        output="Enceintes", processing="DSP" if zxr else "DSP · SBX actif",
        pcm=pcm[0], capture=pcm[0], mixer_readable=True, pcm_format=pcm[1],
        settings=playback, pcm_endpoint="pcm0p", pcm_confirmed=True, direct_supported=True,
        requested_output="Enceintes", dsp_rates=(rate,),
        pci_id=f"1102:{board.pci_devices[0]:04x}", subsystem_id=f"1102:{board.subsys[0]:04x}",
        module=boards.DRIVER, mic_channels=(80, 78) if zxr else (), mic_enabled=True,
        capture_settings={"mic_jack": observed(True), "mic_gain": observed(1), "voice": observed(False)},
        capture_formats={key: pcm if key == "mic" else (None, None)
                         for key in (ZXR_CAPTURE_PCMS if zxr else CAPTURE_PCMS)},
    )
    route = PlaybackRoute(21, 100, speakers, 4, "Enceintes", False, False, profile_confirmed=True,
                          profile_name="output:stereo-fallback+input:stereo-fallback" if zxr else "")
    microphone = CaptureSource(CaptureTarget(board.card_id, device, "mic", 24, 103, model=model),
                               mic, "running", (.52, .48), False, ("FL", "FR"), (rate, 2, "S32LE"))
    stream = PlaybackApplication("Plex", analog, rate, None, (.64, .64), False,
                                 sink_nodes=(route.node_id,), channels=("FL", "FR"), running=True)
    session = Session(
        analog, analog, (72 if zxr else 65, False), mic, ((stream.title, analog),),
        playback_route=route, channels=2, node_format="S32LE", node_rate=rate,
        optical_sink=None if zxr else "AE-7 · S/PDIF", stereo_gains=(.38, .32),
        inputs={"mic": microphone}, applications=(stream,), playback_active=True,
        default_capture="mic", graph_rate=rate, default_output="analogique", analog_node=route.node_id,
        analog_pcm="0", capture_client_nodes=(microphone.target.node_id,),
    )
    return Snapshot(card, "Carte détectée", session, simulated=True)
