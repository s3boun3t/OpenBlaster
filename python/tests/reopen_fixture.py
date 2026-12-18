# SPDX-License-Identifier: GPL-2.0-only
"""Historical forced reopen bank. All effects require injection by its tests."""
import json
import logging
import re
import time

from audio import pulse_socket

LOG = logging.getLogger(__name__)
AE7_DSP_RATE = 48000


def command(*args):
    raise AssertionError("This historical fixture requires a simulated command")


def observe():
    raise AssertionError("This historical fixture requires an injected observation")


def alsa_sink_rates(route):
    """Read the specific ALSA sink's runtime rate list, including its identity."""
    raw = command("pw-dump", str(route.node_id))
    if raw is None:
        return None
    try:
        objects = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(objects, list):
        return None
    for obj in objects:
        info = obj.get("info") or {}
        props = info.get("props") or {}
        if (obj.get("id") != route.node_id or obj.get("type") != "PipeWire:Interface:Node"
                or props.get("object.serial") != route.serial
                or props.get("media.class") != "Audio/Sink" or props.get("device.api") != "alsa"):
            continue
        for param in (info.get("params") or {}).get("Props", ()):
            pairs = param.get("params") or []
            for name, value in zip(pairs[::2], pairs[1::2]):
                if (name == "audio.allowed-rates" and isinstance(value, str)
                        and re.fullmatch(r"\[[0-9, ]*\]", value)):
                    return tuple(map(int, re.findall(r"\d+", value)))


def set_alsa_sink_rates(route, rates):
    value = "[ " + " ".join(map(str, rates)) + " ]"
    command("pw-cli", "set-param", str(route.node_id), "Props",
            '{ params = [ "audio.allowed-rates" "' + value + '" ] }')


def restore_alsa_sink_rates(route, original, limited):
    def read_rates():
        rates = alsa_sink_rates(route)
        return alsa_sink_rates(route) if rates is None else rates

    current = read_rates()
    if current is None:
        return False
    if current != limited:
        # Keep external changes. Each read checks the sink identity.
        return True
    set_alsa_sink_rates(route, original)
    return read_rates() == original


def active_playback_rate(snapshot):
    pcm, session = snapshot.card.pcm, snapshot.session
    if pcm and session.playback_active and pcm[0] == session.node_rate:
        return pcm[0]


def reopen_ae7_dsp(target, snapshot, *, report=None):
    """Reuse SBC's targeted sink reopen, with a temporary per-sink rate list."""
    route = target.route
    direct = snapshot.card.settings.get("direct")
    socket = pulse_socket()
    unconfirmed = "Le flux Direct n’est pas confirmé sur la sortie PipeWire de l’AE-7."
    # A PCM reader outside PipeWire must keep control of its device.
    if not active_playback_rate(snapshot) or not 0 < route.serial < 2**32 - 1 or not socket.is_socket():
        return snapshot, unconfirmed
    rates = alsa_sink_rates(route)
    if rates is None:
        return snapshot, "Les fréquences de la sortie analogique AE-7 ne sont pas lisibles."

    limited = (AE7_DSP_RATE,)
    resume_failed = restore_failed = False
    error = None
    try:
        if rates != limited:
            set_alsa_sink_rates(route, limited)
        fresh = None
        if alsa_sink_rates(route) == limited:
            fresh = observe()
            if fresh.playback_target() == target and active_playback_rate(fresh) is None:
                time.sleep(.15)
                fresh = observe()
        if fresh is None:
            error = "La fréquence DSP à 48 kHz n’a pas été confirmée sur la sortie AE-7."
        elif fresh.playback_target() != target:
            error = "La sortie a changé pendant le passage en DSP."
        elif fresh.card.settings.get("direct") != direct:
            error = "La consigne Direct a changé pendant la préparation de la sortie."
        elif not fresh.card.pcm and not fresh.session.playback_active:
            LOG.debug("La lecture s’est arrêtée pendant la préparation. Réouverture inutile.")
        elif (rate := active_playback_rate(fresh)) is None:
            error = unconfirmed
        elif rate != AE7_DSP_RATE:
            pause = ("pactl", "--server", f"unix:{socket}", "suspend-sink", str(route.serial))
            LOG.debug("Réouverture de la sortie AE-7 de %s à %s Hz · nœud=%s · série=%s.",
                      rate, AE7_DSP_RATE, route.node_id, route.serial)
            try:
                if command(*pause, "1") is None:
                    error = "PipeWire n’a pas pu réouvrir la sortie analogique AE-7."
            finally:
                resume_failed = command(*pause, "0") is None
            if error is None and not resume_failed:
                deadline = time.monotonic() + 3
                while True:
                    snapshot = observe()
                    if report:
                        report(snapshot)
                    if snapshot.playback_target() != target:
                        error = "La sortie a changé pendant le passage en DSP."
                        break
                    if active_playback_rate(snapshot) == AE7_DSP_RATE:
                        LOG.debug("Reprise confirmée à %s Hz dans ALSA et PipeWire.", AE7_DSP_RATE)
                        break
                    if time.monotonic() >= deadline:
                        if snapshot.card.pcm or snapshot.session.playback_active:
                            error = "La réouverture de la sortie AE-7 à 48 kHz n’a pas été confirmée."
                        break
                    time.sleep(.15)
    finally:
        if rates != limited:
            restore_failed = not restore_alsa_sink_rates(route, rates, limited)
    if resume_failed:
        error = "PipeWire n’a pas confirmé la reprise de la sortie analogique AE-7."
    if restore_failed:
        restore_error = "Le rétablissement des fréquences de la sortie analogique AE-7 n’a pas été confirmé."
        error = f"{error} {restore_error}" if error else restore_error
    return observe(), error
