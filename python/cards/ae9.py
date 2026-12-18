# SPDX-License-Identifier: GPL-2.0-only
"""Sound Blaster AE-9 observations, without I/O or write admission."""
from audio_types import Setting
from sbae9kit import mixer
from . import common

# SbAe9-SBC 0.27.0 (sbcommand/card.py), Kit 0.7.2, and the installed
# DKMS 0.14.1-zxr source: creative_board_id.c and creative_ae9_{core,dsp,fx,pcm}.c.
PCI_IDS = ("1102:0010", "1102:0012")
SUBSYSTEM_ID = "1102:0071"
MODEL_NAME = "Sound Blaster AE-9"
CAPTURE_PCMS = {**common.CAPTURE_PCMS, "optical": 1, "line": 3}
OPTICAL_PCM = 4
MASTER_MAX = 254
PORTS = {"Speakers": "Enceintes", "Headphones": "Casque"}
MIXER_INTERFACE = 2
BOOLEAN, ENUM, INTEGER = mixer.TYPE_BOOLEAN, mixer.TYPE_ENUMERATED, mixer.TYPE_INTEGER

PLAYBACK_CONTROLS = {
    "output": ("Head Unit Output", ENUM),
    "master_volume": (common.MASTER, INTEGER),
    "master_switch": (common.MASTER_SWITCH, BOOLEAN),
    "direct": ("Direct Mode Switch", BOOLEAN),
    "speakers": ("Speaker Config", ENUM),
    "filter": ("DAC Filter", ENUM),
    "virtual": ("Headphone Virtualization Switch", BOOLEAN),
    "line_virtual": ("Line Out Virtualization Switch", BOOLEAN),
    "headphone_profile": ("Headphone Profile", ENUM),
    "playback_bits": ("PCM Bit Depth", ENUM),
    "optical": ("Optical Out Playback Switch", BOOLEAN),
    "mirror": ("Optical Out Mirror Switch", BOOLEAN),
    "acm_headphones": ("Head Unit 3.5mm Phones Plugged", BOOLEAN),
    "acm_display": ("Head Unit Display", BOOLEAN),
    "acm_auto": ("Head Unit Auto Switch", BOOLEAN),
    "card_answering": ("Card Answering", BOOLEAN),
    "speaker_redirect": ("Bass Redirect Switch", BOOLEAN),
    "speaker_crossover": ("Bass Redirect Crossover", INTEGER),
    "speaker_sub_boost": ("Bass Redirect Sub Boost Switch", BOOLEAN),
    **common.sbx_controls("Scout Mode Switch"), **common.EQ_CONTROLS,
}
SPEAKER_CHANNELS = ("Front L", "Front R", "Center", "Sub", "Rear L", "Rear R")
PLAYBACK_CONTROLS.update({
    f"speaker_{key}_{index}": (template.format(channel), INTEGER)
    for index, channel in enumerate(SPEAKER_CHANNELS)
    for key, template in (("level", "Speaker Level {} Volume"), ("distance", "Speaker Distance {}"))
})
CAPTURE_CONTROLS = {
    "mic_volume": ("Capture Volume", INTEGER),
    "mic_gain": common.MIC_GAIN,
    "mic_jack": ("Head Unit 3.5mm Mic Plugged", BOOLEAN),
    "capture_bits": ("Capture Bit Depth", ENUM),
    "phantom": ("Head Unit Phantom Power", BOOLEAN),
    "voice": ("Voice Clarity Capture Switch", BOOLEAN),
    **common.VOICE_EFFECTS,
    "mic_eq": ("Mic EQ Capture Enum", ENUM),
    "morph": ("Voice Morphing Capture Enum", ENUM),
    "monitor": ("Mic Monitor Playback Switch", BOOLEAN),
    "monitor_used": ("Mic Monitor Used Since Power-up", BOOLEAN),
}
READ_ONLY_CONTROLS = frozenset(("acm_headphones", "mic_jack", "card_answering", "monitor_used"))


def matches_hardware(pci, pci_id, subsystem_id):
    return bool(pci and pci_id in PCI_IDS and subsystem_id == SUBSYSTEM_ID)


def mixer_readback(key, control, value):
    if control.type == BOOLEAN:
        choices = (False, True)
        if type(value) is not bool:
            value = None
    elif control.type == ENUM:
        choices = tuple(control.items)
        if value not in choices:
            value = None
        if key == "output" and (len(choices) != len(PORTS) or set(choices) != PORTS.keys()):
            value, choices = None, ()
    else:
        minimum, maximum = control.min, control.max
        choices = tuple(range(minimum, maximum + 1)) if -12 <= minimum <= maximum <= 500 else ()
        if type(value) is not int or value not in choices:
            value = None
        if key in common.EQ_GAINS:
            value = value - 12 if value is not None and (minimum, maximum) == (0, 24) else None
            choices = tuple(range(-12, 13)) if (minimum, maximum) == (0, 24) else ()
        elif key == "master_volume" and (minimum, maximum) != (0, MASTER_MAX):
            value, choices = None, ()
    return Setting(value, choices, False, control.inactive)


def jack_presence(setting):
    # hu_plug_get also returns false before a valid ACM status arrives.
    return True if setting and not setting.inactive and setting.value is True else None


def master_level(card):
    # SBC 0.27.0, card.master_raw_to_pct: 0.5 dB per step, cubic volume scale.
    raw = active_value(card.settings, "master_volume")
    enabled = active_value(card.settings, "master_switch")
    percent = None
    if type(raw) is int and 0 <= raw <= MASTER_MAX:
        percent = round(100 * 10 ** ((raw - MASTER_MAX) / 120)) if raw else 0
    return (percent, not enabled if type(enabled) is bool else None) if (
        percent is not None or type(enabled) is bool) else None


def active_value(settings, name):
    setting = settings.get(name)
    return setting.value if setting and not setting.inactive else None


def stereo_pcm(pcm, encoding, negotiated, *, optical=False):
    rate, channels, format_name = negotiated
    encodings = ("S16_LE", "S32_LE") if optical else ("S32_LE",)
    return (type(rate) is int and rate > 0 and channels == 2 and pcm == (rate, 2)
            and encoding in encodings and format_name in (encoding, encoding.replace("_", "")))
