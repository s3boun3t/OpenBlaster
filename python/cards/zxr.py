# SPDX-License-Identifier: GPL-2.0-only
"""ZxR ALSA controls, PCM assignments and ACP routes."""
import math
import re

import rate_preferences as rates
from i18n import gettext_text as tr
from audio_types import CardState, OpticalLevels, Session, volume_percent
from sbae9kit import mixer
from . import common
from .common import EQ_CONTROLS, EQ_GAINS

# Control names based on SbAe9-SBC 0.25.0, adapted for the ZxR.
DRIVER_ALIAS = "sb_zxr"
OUTPUT_SELECT = "Output Select"
DIRECT_OUTPUT = "Direct Output"
LINE_MUTE = ("Rear RCA In Mute Switch", mixer.TYPE_BOOLEAN)
MASTER_MAX = 90
MIC_MAX = 99
RCA_DIRECT = "RCA Direct"
ZXR_OUTPUTS = {
    "creative-zxr-direct;direct-stereo;zxr-direct-rca": RCA_DIRECT,
    "creative-zxr-direct;zxr-direct-rca": RCA_DIRECT,
    "creative-zxr-direct": RCA_DIRECT,
    "creative-zxr-output;output-headphones": "Casque",
    "creative-zxr-output;output-speaker": "Enceintes",
}
ZXR_PORTS = {"Casque": "Headphones", "Enceintes": "Speakers"}
ZXR_MIC_LEVEL = "Capture Volume"
ZXR_MIC_SWITCH = "Capture Switch"

ZXR_SCOUT_SETTINGS = ("sbx_smart_switch", "sbx_smart_level", "sbx_smart_mode", "eq_switch", *EQ_GAINS)
ZXR_CAPTURE_PCMS = {**common.CAPTURE_PCMS, "optical": 3, "line": 6}
# What U Hear can feed a meter without providing a mixer target.
BOUND_CAPTURE_SOURCES = frozenset({"mic"})
# creative-zxr.conf also maps PCM 2 to what_u_hear_51 in surround mode.
ZXR_STEREO_MIX_PROFILES = (
    "output:stereo-fallback+input:stereo-fallback",
    "output:direct-stereo+input:stereo-fallback",
    "output:stereo-fallback+output:optical_out+input:stereo-fallback",
)
ZXR_PLAYBACK_CONTROLS = {
    "output": (OUTPUT_SELECT, mixer.TYPE_ENUMERATED),
    "direct_output": (DIRECT_OUTPUT, mixer.TYPE_ENUMERATED),
    "jack_headphones": ("Headphone Jack", mixer.TYPE_BOOLEAN),
    "acm_gain": ("ACM 600 Ohm Gain", mixer.TYPE_BOOLEAN),
    "speakers": ("Speaker Config", mixer.TYPE_ENUMERATED),
    **common.sbx_controls("Scout Mode"),
    **EQ_CONTROLS,
    "sbx_bass_crossover": ("FX Bass Crossover (10 Hz)", mixer.TYPE_INTEGER),
}
ZXR_SPEAKER_CHANNELS = ("Front L", "Front R", "Center", "Sub", "Rear L", "Rear R")
ZXR_SPEAKER_CONTROLS = {
    "speaker_redirect": ("Bass Redirect Switch", mixer.TYPE_BOOLEAN),
    "speaker_crossover": ("Bass Redirect Crossover", mixer.TYPE_INTEGER),
    "speaker_full_front": ("Full-Range Front Speakers", mixer.TYPE_BOOLEAN),
    "speaker_full_rear": ("Full-Range Rear Speakers", mixer.TYPE_BOOLEAN),
    "speaker_eq": ("Speaker EQ Switch", mixer.TYPE_BOOLEAN),
    "speaker_sub_boost": ("Bass Redirect Sub Boost Switch", mixer.TYPE_BOOLEAN),
}
for index, channel in enumerate(ZXR_SPEAKER_CHANNELS):
    ZXR_SPEAKER_CONTROLS[f"speaker_level_{index}"] = (f"Speaker Level {channel} Volume", mixer.TYPE_INTEGER)
    ZXR_SPEAKER_CONTROLS[f"speaker_distance_{index}"] = (f"Speaker Distance {channel}", mixer.TYPE_INTEGER)
    ZXR_SPEAKER_CONTROLS[f"speaker_polarity_{index}"] = (f"Speaker Polarity Invert {channel} Switch", mixer.TYPE_BOOLEAN)
ZXR_PLAYBACK_CONTROLS.update(ZXR_SPEAKER_CONTROLS)
ZXR_MIC_BANDS = tuple(f"mic_eq_{index}" for index in range(8))
ZXR_CAPTURE_CONTROLS = {
    "mic_gain": common.MIC_GAIN,
    **common.VOICE_EFFECTS,
    "voice": ("Enable InFX Capture Switch", mixer.TYPE_BOOLEAN),
    "monitor": ("Mic Monitor Playback Switch", mixer.TYPE_BOOLEAN),
    "monitor_level": ("Mic Monitor Playback Volume", mixer.TYPE_INTEGER),
    "morph_enabled": ("Voice Morphing Capture Switch", mixer.TYPE_BOOLEAN),
    "morph": ("Voice Morphing Preset Capture Enum", mixer.TYPE_ENUMERATED),
    "focus": ("Voice Focus Capture Switch", mixer.TYPE_BOOLEAN),
    "focus_angle": ("Voice Focus Capture Volume", mixer.TYPE_INTEGER),
    "noise_level": ("Noise Reduction Capture Volume", mixer.TYPE_INTEGER),
    "smart_level": ("Mic Smart Volume Capture Volume", mixer.TYPE_INTEGER),
    "mic_eq_switch": ("Mic EQ Capture Switch", mixer.TYPE_BOOLEAN),
    **{key: (f"Mic EQ Band {index} Capture Volume", mixer.TYPE_INTEGER)
       for index, key in enumerate(ZXR_MIC_BANDS)},
}
ZXR_INTEGER_RANGES = {
    **{key: (-120, 120) for key in (*EQ_GAINS, *ZXR_MIC_BANDS)},
    **{f"speaker_level_{index}": (-12, 12) for index in range(6)},
    **{f"speaker_distance_{index}": (0, 500) for index in range(6)},
    "speaker_crossover": (10, 1000),
    "sbx_bass_crossover": (1, 100),
    "focus_angle": (20, 180),
    "noise_level": (0, 100),
    "smart_level": (0, 100),
    "monitor_level": (0, 100),
}


def integer_readback(key, control, value, *, stored):
    """Reject unexpected ranges, retaining unknown values for stored controls."""
    minimum, maximum = ZXR_INTEGER_RANGES[key]
    if (control.min, control.max) != (minimum, maximum):
        return None
    if value is not None and not minimum <= value <= maximum:
        if not stored:
            return None
        value = None
    return value, tuple(range(minimum, maximum + 1))


def zxr_rate_driver(card):
    return (card and card.key == "zxr" and card.module == "snd_hda_codec_creative_ae9"
            and card.driver == "0.14.1-zxr" and card.module_srcversion
            and card.pci_id == "1102:0012" and card.subsystem_id in ("1102:0033", "1102:0010"))


def zxr_processed_output(card):
    output = card.settings.get("output")
    return bool(output and output.value in ZXR_PORTS.values())


def zxr_gains(channels, maximum):
    return tuple(10 ** ((value - maximum) / 20) if value else 0. for value in channels) if len(channels) == 2 else None


def uses_pcm1(snapshot):
    return bool(snapshot.card and snapshot.card.key == "zxr" and (
        snapshot.card.pcm_endpoint == "pcm1p" or snapshot.session and snapshot.session.analog_pcm == "1"))


def zxr_stereo_peak(channels, peak):
    previous_peak = max(channels)
    if not previous_peak:
        return (peak, peak)
    return tuple(max(0, v + peak - previous_peak) if v else 0 for v in channels)


def zxr_stereo_levels(channels, maximum, *, percent=None, balance=None):
    peak = max(channels)
    if percent is not None:
        raw = round(maximum + 60 * math.log10(percent / 100)) if percent else 0
        peak = max(0, min(maximum, raw))
        return zxr_stereo_peak(channels, peak)
    trims = 100 - max(0, balance), 100 + min(0, balance)
    return tuple(max(0, round(peak + 60 * math.log10(trim / 100))) if trim else 0 for trim in trims)


def zxr_capture_prerequisite(key):
    if key in ZXR_MIC_BANDS:
        return "mic_eq_switch"
    return {"focus_angle": "focus", "noise_level": "noise", "smart_level": "smart",
            "morph": "morph_enabled"}.get(key)


def rca_stereo(card: CardState, session: Session):
    return (session.channels == 2 and card.pcm_confirmed
            and (not card.pcm or (card.pcm_endpoint == "pcm1p" and card.pcm[1] == 2))
            and card.requested_output == "Enceintes")


def playback_controls(card: CardState, session: Session):
    """Level capabilities only. The engine validates the RCA target and route binding."""
    route = session.playback_route
    if not route:
        return None
    if route.output == RCA_DIRECT:
        volume = bool(session.volume and session.stereo_gains)
        return volume, volume and session.rca_mute_available and not route.hw_mute
    if (not route.profile_confirmed or session.channels != 2 or not card.pcm_confirmed
            or (card.pcm and (card.pcm_endpoint != "pcm0p" or card.pcm[1] != 2))):
        return None
    processed = zxr_processed_output(card)
    if route.profile_name and processed and card.requested_output != route.output:
        return None
    return processed and card.master_writable, processed and card.switch_writable


def analog_sink(analog, default_sink):
    running = [n for n in analog if n.info.get("state") == "running"]
    return (running[0] if len(running) == 1 else default_sink if not running and default_sink in analog
            else analog[0] if len(analog) == 1 else None)


def software_level(props, gains, mute, route_mute):
    soft = props.get("softVolumes")
    if (mute is None or not isinstance(soft, list) or soft != list(gains)
            or any(type(value) not in (int, float) for value in soft)):
        return None, None, False
    # Never clear a separate mute imposed on the node or on the ACP route.
    soft_mute = props.get("softMute")
    effective = mute or route_mute is True or soft_mute is True
    writable = mute is False and route_mute is False and type(soft_mute) is bool
    return gains, (volume_percent(gains), effective), writable


def master_level(card: CardState):
    if card.master_channels or card.master_enabled is not None:
        return (volume_percent(zxr_gains(card.master_channels, MASTER_MAX)) if card.master_channels else None,
                not card.master_enabled if card.master_enabled is not None else None)


def microphone_level(card: CardState):
    if card.mic_channels or card.mic_enabled is not None:
        return (round(max(card.mic_channels) * 100 / MIC_MAX) if card.mic_channels else None,
                not card.mic_enabled if card.mic_enabled is not None else None)


def paired_profiles(profile_name, props, direct):
    current, other = ("direct-stereo", "stereo-fallback") if direct else ("stereo-fallback", "direct-stereo")
    if (props.get("device.profile.name", current) != current
            or not re.fullmatch(rf"(basic:)?output:{current}(\+output:optical_out)?(\+input:stereo-fallback)?",
                                profile_name)):
        return ()
    paired = profile_name.replace("output:" + current, "output:" + other)
    if not direct and "+output:optical_out" in paired:
        # A confirmed RCA selection can drop the optical output mapping.
        # Keep the capture mappings and prefer a real combined peer if one exists.
        return paired, paired.replace("+output:optical_out", "")
    return (paired,)


def direct_format(props, flags, formats):
    return (flags.get("route.hw-volume") != "true" and props.get("audio.channels", 2) == 2
            and bool(formats) and len(formats[0]) <= 1
            and all(fmt.get("position", ["FL", "FR"]) == ["FL", "FR"]
                    and fmt.get("channels", 2) == 2 for fmt in formats[0]))


def stereo_mix_meter(card: CardState, source):
    pcm, _ = card.capture_formats.get("what_u_hear", (None, None))
    if source.state in ("idle", "suspended") and card.mix_pcm_closed and pcm is None:
        return True
    return pcm == (48000, 2) and source.node_format[:2] == pcm


def stereo_mix_profile(profile, node):
    props = node.props
    return (profile.get("name") in ZXR_STEREO_MIX_PROFILES
            and props.get("device.profile.name", "what_u_hear") == "what_u_hear"
            and props.get("api.alsa.pcm.stream") == "capture"
            and props.get("audio.channels") == 2
            and node.info.get("state") in ("running", "idle", "suspended"))


def stereo_mix_format(props, formats, controls, observed):
    if formats and observed[:2] != (48000, 2):
        return False
    positions = [props.get("audio.position")]
    positions.extend(row.get("position") for row in formats)
    positions.extend(row.get("channelMap") for row in controls)
    return all(value in (None, "FL,FR", "[ FL, FR ]", ["FL", "FR"]) for value in positions)


def capture_choices(settings, key, setting):
    if key == "mic_gain":
        return (0, 1, 2, 3) if setting.choices == (0, 1, 2, 3) else ()
    if key in ("monitor", "monitor_level") or key not in ZXR_CAPTURE_CONTROLS:
        return ()
    if key == "voice":
        return setting.choices
    master = settings.get("voice")
    prerequisite = zxr_capture_prerequisite(key)
    if not master or master.value is not True:
        return ()
    if prerequisite and not (switch := settings.get(prerequisite)):
        return ()
    if prerequisite and switch.value is not True:
        return ()
    return setting.choices


def zxr_playing_streams(snapshot):
    return frozenset(snapshot.session.zxr_linked_streams)


def zxr_processed_controls(card):
    return bool(card and card.key == "zxr" and card.pcm_confirmed
                and zxr_processed_output(card)
                and (not card.pcm or card.pcm[0] <= 96000 and card.pcm_started))


def zxr_running_stereo_192(snapshot):
    card, session = snapshot.card, snapshot.session
    route = session.playback_route if session else None
    return bool(card.pcm_confirmed and card.pcm_endpoint == "pcm0p" and card.pcm == (192000, 2)
                and card.pcm_format == "S32_LE" and card.pcm_started and route and route.profile_confirmed
                and session.playback_active and zxr_processed_output(card)
                and card.requested_output in ZXR_PORTS and route.output == card.requested_output
                and zxr_playing_streams(snapshot))


def zxr_sbx_master_choices(snapshot):
    card = snapshot.card
    master = card.settings.get("sbx_master")
    scout = card.settings.get("sbx_scout")
    if not master or not master.writable or (scout and scout.value is not False):
        return ()
    if zxr_processed_controls(card) or zxr_running_stereo_192(snapshot):
        return master.choices
    return ()


def zxr_speaker_direct(card):
    return bool(card and card.key == "zxr" and card.requested_output == "Enceintes")


def requested_processing(output, master):
    if output == "Direct Stereo":
        return "Direct"
    if master and master.value is None:
        return None
    return "SBX" if master and master.value else "DSP"


def speaker_layout(card):
    layout = card.settings.get("speakers")
    return layout.value if layout else None


def processed_rates(card, output=None):
    output = card.requested_output if output is None else output
    if output == "Enceintes" and speaker_layout(card) == "2.0":
        return rates.ZXR_DIRECT
    return rates.ZXR_DSP


def observed_rate(card, session):
    node_rate = session.node_rate if session.playback_active or card.pcm else None
    return max(card.pcm[0] if card.pcm else 0, node_rate or 0, session.graph_rate or 0)


def speaker_layout_rate(card, session):
    clock = session.graph_clock
    return max(observed_rate(card, session), clock.forced_rate if clock else 0)


def processed_clock_block(card, session, *, output=None):
    output = card.requested_output if output is None else output
    clock = session.graph_clock
    compatible = processed_rates(card, output)
    if clock and clock.forced_rate and clock.forced_rate not in compatible:
        return tr("Forced sample rate incompatible with DSP ({rate} Hz). Confirm a compatible rate up to {limit} kHz.").format(
            rate=clock.forced_rate, limit=max(compatible) // 1000)
    if output == "Enceintes":
        active = observed_rate(card, session)
        if active and active not in compatible:
            return tr("Speakers layout: {rate} Hz read back, limit {limit} Hz. Confirm a compatible clock before switching.").format(
                rate=active, limit=max(compatible))


def processed_mode_block(card, session, outputs):
    clock = session.graph_clock if session else None
    if not clock:
        return tr("PipeWire clock unconfirmed.")
    if reason := processed_clock_block(card, session, output="Enceintes"):
        return reason
    scout = card.settings.get("sbx_scout")
    if scout and scout.value is not False:
        return tr("Turn Scout off before switching.") if scout.value else tr("Scout state unconfirmed.")
    if outputs is not None and "Enceintes" not in outputs:
        return tr("Mint profile or Speakers PCM 0 port unconfirmed.")
    return None


def processing_choices(snapshot, outputs, *, rca):
    card = snapshot.card
    if rca:
        return () if processed_mode_block(card, snapshot.session, outputs) else ("DSP", "SBX")
    output = card.settings.get("output")
    master = card.settings.get("sbx_master")
    if not output or not output.writable or output.value not in (*ZXR_PORTS.values(), "Direct Stereo"):
        return ()
    modes = []
    if (all(port in output.choices for port in ZXR_PORTS.values()) and master and master.value is not None
            and (output.value == "Direct Stereo" or zxr_processed_controls(card)
                 or zxr_sbx_master_choices(snapshot))
            and (card.requested_output != "Enceintes" or not processed_clock_block(card, snapshot.session))):
        scout = card.settings.get("sbx_scout")
        if not (scout and scout.value is not False):
            modes.extend(("DSP", "SBX") if master.writable else ("SBX" if master.value else "DSP",))
    if "Direct Stereo" in output.choices and (not card.pcm or card.pcm[1] == 2):
        direct_port = card.settings.get("direct_output")
        if zxr_speaker_direct(card):
            if RCA_DIRECT in outputs:
                modes.append("Direct")
        elif output.value != "Headphones" or (
                direct_port and direct_port.writable and "Headphones" in direct_port.choices):
            modes.append("Direct")
    return tuple(modes)


def playable_now(card, channels, mode):
    if not zxr_rate_driver(card) or channels != 2:
        return ()
    output = card.settings.get("output")
    if not output or output.value not in output.choices:
        return ()
    if mode == "Direct" and "Direct Stereo" in output.choices:
        return rates.ZXR_DIRECT
    master = card.settings.get("sbx_master")
    if mode in ("DSP", "SBX") and master and type(master.value) is bool:
        return processed_rates(card)
    return ()


def valid_preference(preference, choices):
    return (type(preference.rate) is int and preference.rate in (0, *choices)
            and type(preference.quantum) is int and preference.quantum in rates.QUANTA)


def auto_buffer_rate(card, session, streams):
    # Auto can release a fixed rate onto an already active 192 kHz source.
    high = max(rates.ZXR_DIRECT)
    if observed_rate(card, session) == high or any(stream.rate == high for stream in streams):
        return high
    return 0


def automatic_layout_limit(card, clock):
    """Keep Auto inside the DSP layout's range even if a new source arrives."""
    layout = speaker_layout(card)
    if card.requested_output == "Enceintes" and layout not in (None, "2.0"):
        maximum = max(rates.ZXR_DSP)
        if any(rate > maximum for rate in clock.allowed_rates):
            return maximum
    return 0


def replacement_compatible(proposal, forced, allowed):
    """A one-off proposal must not clear either existing forced value."""
    return bool(proposal and proposal != forced and (proposal.rate or not forced.rate)
                and (not proposal.rate or proposal.rate in (allowed or rates.ZXR_DIRECT))
                and (proposal.quantum or not forced.quantum))


def optical_profile(name):
    """Keep both the basic prefix and the exact capture mapping of the installed ACP pair."""
    if not isinstance(name, str):
        return None
    if name.removeprefix("basic:") in ZXR_STEREO_MIX_PROFILES:
        return ("basic:" if name.startswith("basic:") else "") + ZXR_STEREO_MIX_PROFILES[2]


def optical_pcm(node, negotiated, pcm, passthrough_closed):
    rate, channels, encoding = negotiated
    formats = {"S16LE": "S16_LE", "S24LE": "S24_3LE", "S24_32LE": "S24_LE", "S32LE": "S32_LE"}
    if not passthrough_closed or not pcm[2] or channels != 2 or not rate or encoding not in formats:
        return False
    fmt = node.info["params"]["Format"][0]
    return (fmt.get("mediaSubtype", "raw") == "raw" and fmt.get("position", ["FL", "FR"]) == ["FL", "FR"]
            and (pcm[0] == (rate, 2) and pcm[1] == formats[encoding]
                 or pcm[0] is None and node.info.get("state") in ("idle", "suspended")))


def optical_levels(node, props, gains, mute, channels):
    # mixer_levels already checked channelVolumes against the channel map.
    soft = props.get("softVolumes")
    if (channels != ("FL", "FR") or type(mute) is not bool or type(props.get("softMute")) is not bool
            or not isinstance(soft, list) or len(soft) != 2
            or any(type(v) not in (float, int) or not 0 <= v <= 1 for v in (*soft, *gains))
            or any(str(node.props.get(key, "")).lower() == "true"
                   for key in ("route.hw-volume", "route.hw-mute"))
            or any("HW_VOLUME_CTRL" in str(v) or "HW_MUTE_CTRL" in str(v)
                   for v in (*props.values(), *node.props.values()))):
        return None
    return OpticalLevels((soft[0], soft[1]), gains, mute, props["softMute"])
