# SPDX-License-Identifier: GPL-2.0-only
"""AE-7 ALSA controls, PCM assignments and ACP routes."""
from dataclasses import replace

import rate_preferences as rates
from i18n import gettext_text as tr
from audio_types import CardState, Session, volume_percent
import kit_boards as boards
from sbae9kit import mixer
from . import common

# Control names and wpctl volume convention from SbAe9-SBC 0.25.0.
OUTPUT = "Head Unit Output"
DIRECT = "Direct Mode Switch"
AE7_INPUT_SELECT = "Multipurpose Input Select"
AE7_DSP_OLD = (48000,)

SPEAKERS_51 = "ae7-mint-speakers-51"
SPEAKERS_STEREO = "ae7-mint-speakers-stereo"
# ACP paths that select Head Unit Output and merge the ALSA Master.
AE7_OUTPUTS = {
    "ae7-mint-headphones": "Casque",
    SPEAKERS_STEREO: "Enceintes",
    SPEAKERS_51: "Enceintes",
}

# Firmware paths and ALSA item mapping from SbAe9-SBC 0.25.0, sbcommand/card.py.
HP_DIRS = ("/etc/firmware", "/lib/firmware/updates", "/usr/lib/firmware/updates",
           "/lib/firmware", "/usr/lib/firmware")


# Headphone Profile items -> the file each loads (driver's hp_profiles[]):
# Creative's models by name; the last four are custom slots, named by the
# driver's hp_custom parameter (0.12.2), "Custom N" (custom<N>.bin) when empty.
HP_KEYS = {
    "AKG M220": "AKGM220", "Apple Earphone": "IP3EP", "Apple Earpod": "IP5EP",
    "audio-technica ATH-M50": "ATHM50", "CORSAIR HS50": "HS50",
    "Creative Aurvana Air": "CTAVNA", "Creative Aurvana Gold": "CTAVNG",
    "Creative Aurvana Live!": "CTAVNL", "Creative Aurvana Live!2": "CTAVNL2",
    "Creative EP-3NC": "CTEP3NC", "Creative Fatal1ty Gaming Headset": "CTFATGHS",
    "Creative Flex": "CTFlex", "Creative Outlier": "OUTLIER",
    "Creative Outlier Black": "OUTLIERB", "Creative SB Inferno Headset": "CTSBINF",
    "Creative SXFI AIR": "SXFIAIR", "Creative SXFI AIR C": "SXFIAIRC",
    "E-MU Teak": "EMUTEAK", "E-MU Walnut": "WALNUT", "HYPERX HX-HSCF": "HXHSCF",
    "Mr Speakers ETHER C": "ETHERC", "Philips Fidelio X2HR": "PFX2HR",
    "Samsung Galaxy Headset": "GS3EP", "SENNHEISER HD 201": "HD201",
    "SENNHEISER HD 280 Pro": "HD280Pro", "SENNHEISER HD 457": "HD457",
    "SONY MDR-1R": "MDR1R", "Sound Blaster Blaze": "SBBLAZE",
    "Sound BlasterX H3": "H3", "Sound BlasterX H5 TE": "H5",
    "Sound BlasterX H7 TE": "H7", "Sound BlasterX P5": "P5",
}

SBX_CONTROLS = common.sbx_controls("Scout Mode Switch")
DSP_CONTROLS = SBX_CONTROLS | common.EQ_CONTROLS

PLAYBACK_CONTROLS = {
    "output": (OUTPUT, mixer.TYPE_ENUMERATED),
    "gain": ("Headphone Gain", mixer.TYPE_ENUMERATED),
    "jack_headphones": ("Card Headphone Headset-out Plugged", mixer.TYPE_BOOLEAN),
    "jack_front": ("Card Front Plugged", mixer.TYPE_BOOLEAN),
    "jack_rear": ("Card Rear Plugged", mixer.TYPE_BOOLEAN),
    "filter": ("DAC Filter", mixer.TYPE_ENUMERATED),
    "direct": (DIRECT, mixer.TYPE_BOOLEAN),
    "speakers": ("Speaker Config", mixer.TYPE_ENUMERATED),
    "virtual": ("Headphone Virtualization Switch", mixer.TYPE_BOOLEAN),
    "headphone_profile": ("Headphone Profile", mixer.TYPE_ENUMERATED),
    "optical": ("Optical Out Playback Switch", mixer.TYPE_BOOLEAN),
    "mirror": ("Optical Out Mirror Switch", mixer.TYPE_BOOLEAN),
    **DSP_CONTROLS,
}


# SbAe9-SBC 0.25.0, sbcommand/card.py (AE-7 microphone PCM 0).
CAPTURE_CONTROLS = {
    "mic_volume": ("Capture Volume", mixer.TYPE_INTEGER),
    "mic_gain": common.MIC_GAIN,
    "mic_jack": ("Card Line-in Mic-in Plugged", mixer.TYPE_BOOLEAN),
    "capture_bits": ("Capture Bit Depth", mixer.TYPE_ENUMERATED),
    "voice": ("Voice Clarity Capture Switch", mixer.TYPE_BOOLEAN),
    **common.VOICE_EFFECTS,
    "mic_eq": ("Mic EQ Capture Enum", mixer.TYPE_ENUMERATED),
    "morph": ("Voice Morphing Capture Enum", mixer.TYPE_ENUMERATED),
}
CAPTURE_PCMS = dict(common.CAPTURE_PCMS)
BOUND_CAPTURE_SOURCES = frozenset(CAPTURE_PCMS)


def observed_dsp_rates(card, marker, *, ambiguous):
    # SBC 0.25.0's board_rates(): this control appeared with the expanded DSP
    # rates. Preview builds can expose it while reporting version 0.13.1.
    if marker is None:
        return () if ambiguous else AE7_DSP_OLD
    if (marker.type == mixer.TYPE_ENUMERATED and marker.count == 1
            and {"Microphone", "Line-In"}.issubset(marker.items)):
        return card.features.get("dsp_rates") or ()
    return ()


def ae7_reported_path(card):
    # The SBX master's inactive flag follows the path signalled by ALSA.
    # Direct Mode Switch only reads the request, which the PCM may not have applied.
    master = card.settings.get("sbx_master")
    direct = card.settings.get("direct")
    if card.key != "ae7" or not card.pcm_confirmed or not card.dsp_rates or not master:
        return None
    if not direct and card.direct_supported is not False:
        return None
    if master.inactive is True:
        if direct and (not card.pcm or card.pcm[1] == 2):
            return "Direct"
    elif master.inactive is False:
        if not card.pcm or (card.pcm[0] in card.dsp_rates and card.pcm[1] in (2, 6)):
            if master.value is None:
                return "DSP · état SBX inconnu"
            return "DSP · SBX actif" if master.value else "DSP"
    return None


def playback_controls(card: CardState, session: Session):
    """An ACP route can remain usable without stereo level controls."""
    route = session.playback_route
    if (not route or route.output != card.output or session.volume is None
            or not ((route.hw_volume and card.master_writable) or (route.hw_mute and card.switch_writable))):
        return None
    stereo = session.channels == 2 and session.stereo_gains is not None
    return stereo and route.hw_volume and card.master_writable, stereo and route.hw_mute and card.switch_writable


def playback_volume(volume, gains):
    # WirePlumber's scalar getter returns channel 0 for an uneven route.
    if volume and gains is not None:
        return volume_percent(gains), volume[1]
    return volume


def alternate_profile(profile_name, profiles, candidates):
    stereo = "output:analog-stereo"
    surround = "output:analog-surround-51"
    other_name = (profile_name.replace(stereo, surround, 1)
                  if stereo in profile_name else profile_name.replace(surround, stereo, 1))
    other_port = SPEAKERS_51 if stereo in profile_name else SPEAKERS_STEREO
    matches = [
        p["index"] for p in profiles if other_name != profile_name and p.get("name") == other_name
        and type(p.get("index")) is int and p.get("available") != "no"
        and any(r.get("name") == other_port and r.get("available") != "no"
                and p["index"] in (r.get("profiles") or []) for r in candidates)
    ]
    return matches[0] if len(matches) == 1 else None


def capture_choices(settings, key, setting):
    if key in ("echo", "noise", "smart", "mic_eq", "morph"):
        master = settings.get("voice")
        if not master or master.value is not True:
            return ()
    return setting.choices


def processing_path_block(card, mode):
    if card.key != "ae7" or not card.pcm_confirmed or not card.pcm:
        return None
    rate, channels = card.pcm
    if mode != "Direct" and channels == 2 and card.dsp_rates and rate not in card.dsp_rates:
        khz = f"{rate / 1000:g}".replace(".", ",")
        allowed = " / ".join(f"{r / 1000:g}".replace(".", ",") for r in card.dsp_rates)
        path = (tr("observed path: Direct") if ae7_reported_path(card) == "Direct"
                else tr("effective path unconfirmed"))
        return tr("{mode} requested · {path}. Stereo PCM at {rate} kHz requires Direct on this driver. "
                  "Returning to DSP requires a new PCM at {allowed} kHz.").format(
                      mode=mode, path=path, rate=khz, allowed=allowed)
    if mode == "Direct" and channels == 6:
        return tr("Direct requested · the PCM has six channels. Direct requires stereo PCM.")


def sbx_master_on_dsp(card):
    direct = card.settings.get("direct")
    direct_off = direct.value is False if direct else card.direct_supported is False
    master = card.settings.get("sbx_master")
    if (direct_off and master and master.writable
            and ae7_reported_path(card) in ("DSP", "DSP · SBX actif")):
        return master


def processing_sbx_remaining(card, mode):
    master = card.settings.get("sbx_master")
    if mode != "Direct" and master and master.value is not None and master.value != (mode == "SBX"):
        if master.value:
            return tr(" The SBX master stays set to on. Select {mode} after DSP returns.").format(mode=mode)
        return tr(" The SBX master stays off. Select {mode} after DSP returns.").format(mode=mode)
    return ""


def requested_processing(card):
    direct = card.settings.get("direct")
    master = card.settings.get("sbx_master")
    if direct:
        if direct.value is False and master and master.value is None:
            return None
        return "Direct" if direct.value else ("SBX" if master and master.value else "DSP")


def processing_choices(card, direct, sbx_choices):
    switch = card.settings.get("direct")
    master = card.settings.get("sbx_master")
    scout = card.settings.get("sbx_scout")
    modes = []
    if master and master.value is not None and (not switch.value or False in direct):
        if sbx_choices:
            modes.extend(("DSP", "SBX"))
        elif card.processing == "Direct" and not (scout and scout.value is not False):
            modes.extend(("DSP", "SBX"))
        elif card.processing == "Direct" or switch.value:
            # Returning to the memorized master state needs no SBX write.
            modes.append("SBX" if master.value else "DSP")
    if True in direct:
        modes.append("Direct")
    return tuple(modes)


def playable_now(card, channels, mode):
    if channels not in (2, 6):
        return ()
    features = boards.MODELS[card.key].features
    dsp = tuple(rate for rate in features["dsp_rates"] if rate in card.dsp_rates)
    if dsp and mode == "Direct" and channels == features["direct_channels"] and card.settings.get("direct"):
        return features["direct_rates"]
    return dsp


def processing_rate_plan(mode, preference, pcm, clock, *, compatible, restore, propose):
    """Choose the AE-7 transition using the engine's read-only proposal and verified restore plan."""
    current_rate = pcm[0] if pcm else clock.forced_rate if clock and preference.rate else 0
    if mode == "Direct":
        if preference.rate:
            plan = propose(preference)
            if plan and clock and (plan.rate, plan.quantum) != (clock.forced_rate, clock.forced_quantum):
                return plan, None
        elif restore is not None:
            return restore, None
    elif current_rate and current_rate not in compatible:
        automatic = preference.rate == 0
        if automatic and clock:
            original = rates.RatePlan(clock.forced_rate, clock.forced_quantum)
            preference = replace(preference, rate=current_rate, quantum=original.quantum)
            plan = propose(preference, use_graph_rates=True)
            return (plan, original) if plan else (None, None)
        return propose(preference, use_graph_rates=True), None
    return None, None
