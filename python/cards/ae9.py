# SPDX-License-Identifier: GPL-2.0-only
"""Sound Blaster AE-9 controls and value conversions."""
import math
import sbx_profiles
from audio_types import Setting
from sbae9kit import mixer
from . import common

# SbAe9-SBC 0.27.0 (sbcommand/card.py), Kit 0.7.2, and the installed
# DKMS 0.14.1-zxr source: creative_board_id.c and creative_ae9_{core,dsp,fx,pcm}.c.
PCI_IDS = ("1102:0010", "1102:0012")
SUBSYSTEM_ID = "1102:0071"
MODEL_NAME = "Sound Blaster AE-9"
CAPTURE_PCMS = {**common.CAPTURE_PCMS, "optical": 1, "line": 3}
# creative_ae9_pcm.c: analog ACM mic and independent rear RCA ADC.
ADC_RATES = (44100, 48000, 88200, 96000, 192000)
CAPTURE_METER_RATES = {"mic": (48000, 96000), "what_u_hear": (48000, 96000),
                       "line": ADC_RATES, "optical": ADC_RATES}
VOICE_CHOICES = {
    **dict.fromkeys(("voice", *common.VOICE_EFFECTS), (False, True)),
    "mic_eq": (
        'Off',
        'Preset 1 - Reduce Bass, harshness, improve clarity',
        'Preset 2 - Reduce Bass, improve vocal and clarity',
        'Preset 3 - Reduce harshness, improve vocal',
        'Preset 4 - Reduce Bass, improve vocal',
        'Preset 5 - Improve vocal, reduce harshness',
        'Preset 6 - Reduce Bass, improve clarity',
        'Preset 7 - Reduce vocal, improve bass/clarity',
        'Preset 8 - Reduce harshness, improve vocal/clarity',
        'Preset 9 - Reduce harshness, improve clarity',
        'Preset 10 - Improve clarity',
        'Preset DM-1 - Improve vocal and clarity',
    ),
    "morph": ('Neutral', 'Male', 'Female', 'Kid', 'Elderly', 'Deep Voice', 'From Up North', 'Unstable', 'Emo', 'Elf', 'Dwarf', 'Demon', 'Infiltrator', 'Brute', 'Orc', 'Marine', 'Chipmunk', 'Robot'),
}
CAPTURE_WRITES = {"mic_gain": tuple(range(3)), "mic_volume": tuple(range(100)),
                  "capture_bits": ("24-bit", "32-bit"), **VOICE_CHOICES,
                  "monitor": (False, True)}
OPTICAL_PCM = 4
MASTER_MAX = 254
PORTS = {"Speakers": "Enceintes", "Headphones": "Casque"}
ACP_PORTS = {"creative-ae9-speakers": PORTS["Speakers"],
             "creative-ae9-headphones": PORTS["Headphones"]}
ACP_STEREO = ("output:analog-stereo+input:analog-stereo", "output:analog-stereo",
              "basic:output:analog-stereo+input:analog-stereo")
ACP_SURROUND = tuple(name.replace("output:analog-stereo", "output:analog-surround-51") for name in ACP_STEREO)
STEREO_CHANNELS = ("FL", "FR")
SURROUND_CHANNELS = ("FL", "FR", "FC", "LFE", "RL", "RR")
ACM_SWITCHES = {"acm_display": "Head Unit Display", "acm_auto": "Head Unit Auto Switch"}
MIXER_INTERFACE = 2
BOOLEAN, ENUM, INTEGER = mixer.TYPE_BOOLEAN, mixer.TYPE_ENUMERATED, mixer.TYPE_INTEGER

DSP_CONTROLS = common.sbx_controls("Scout Mode Switch") | common.EQ_CONTROLS
DSP_ENUMS = {"sbx_smart_mode": ("Normal", "Loud", "Night"),
             "eq_preset": tuple(sbx_profiles.HW_EQ_PRESETS)}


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
    **DSP_CONTROLS,
}
SPEAKER_CHANNELS = ("Front L", "Front R", "Center", "Sub", "Rear L", "Rear R")
PLAYBACK_CONTROLS.update({
    f"speaker_{key}_{index}": (template.format(channel), INTEGER)
    for index, channel in enumerate(SPEAKER_CHANNELS)
    for key, template in (("level", "Speaker Level {} Volume"), ("distance", "Speaker Distance {}"))
})
LAYOUTS = {
    "2.0": STEREO_CHANNELS, "2.1": (*STEREO_CHANNELS, "LFE"),
    "4.0": (*STEREO_CHANNELS, "RL", "RR"),
    "4.1": (*STEREO_CHANNELS, "LFE", "RL", "RR"), "5.1": SURROUND_CHANNELS,
}
SETUP_CONTROLS = {k: v for k, v in PLAYBACK_CONTROLS.items()
                  if k.startswith("speaker_") or k in ("speakers", "virtual", "line_virtual", "headphone_profile")}
SETUP_RANGES = {"speaker_crossover": (50, 200, 10),
                **{f"speaker_level_{i}": (-12, 12, 1) for i in range(6)},
                **{f"speaker_distance_{i}": (0, 500, 1) for i in range(6)}}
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


FORMAT_CHOICES = {
    "direct": (False, True),
    "playback_bits": ("24-bit", "32-bit"),
    "filter": ("Apodizing Fast Roll Off", "Fast Roll Off", "Slow Roll Off",
               "Fast Roll Off - Minimum Phase", "Slow Roll Off - Minimum Phase",
               "Hybrid Fast Roll Off", "Brick Wall"),
}


def pcm_rates(parameter):
    if not parameter or not parameter.isdecimal():
        return ()
    if int(parameter) == 0:
        return (48000,)
    if int(parameter) == 2:
        return (44100, 48000, 88200, 96000, 176400, 192000, 384000)
    return (48000, 96000, 192000, 384000)


def playable_now(card, channels, mode):
    if channels not in (2, 6) or mode not in ("DSP", "Direct"):
        return ()
    available = card.ae9_rates
    if channels == 6:
        # ae9_surround_rates excludes the entire 44.1 kHz family.
        if not card.ae9_surround or card.requested_output != "Enceintes":
            return ()
        available = tuple(rate for rate in available if rate in (48000, 96000, 192000))
    if mode == "DSP":
        return tuple(rate for rate in available if rate in (48000, 96000))
    return available


def voice_wanted(settings):
    """The driver's AE9_CV_WANT predicate, independent of playback mode."""
    if active_value(settings, "voice") is not True:
        return False
    return (any(active_value(settings, effect) is True for effect in common.VOICE_EFFECTS)
            or active_value(settings, "mic_eq") not in (None, "Off")
            or active_value(settings, "morph") not in (None, "Neutral"))


def capture_rates(key, settings):
    """Rates at open; a running PCM retains its negotiated format."""
    if key == "mic" and voice_wanted(settings):
        return (48000,)
    return CAPTURE_METER_RATES.get(key, ())


def scalar_descriptor(key, control):
    if key in ACM_SWITCHES:
        return writable_scalar(control, BOOLEAN) and control.name == ACM_SWITCHES[key]
    if key in CAPTURE_WRITES:
        name, kind = CAPTURE_CONTROLS[key]
        options = CAPTURE_WRITES[key]
        return (writable_scalar(control, kind) and control.name == name
                and (tuple(control.items) == options if kind == ENUM else
                     kind == BOOLEAN or (control.min, control.max) == (0, options[-1]) and control.step in (0, 1)))
    if key in SETUP_CONTROLS:
        name, kind = SETUP_CONTROLS[key]
        if not writable_scalar(control, kind) or control.name != name:
            return False
        if key in SETUP_RANGES:
            return (control.min, control.max, control.step) == SETUP_RANGES[key]
        if key == "speakers":
            return tuple(control.items) in (tuple(LAYOUTS)[:2], tuple(LAYOUTS))
        if key == "headphone_profile":
            return bool(control.items and control.items[0] == "Off" and all(control.items)
                        and len(control.items) == len(set(control.items)))
        return kind == BOOLEAN
    if key in DSP_CONTROLS:
        name, kind = DSP_CONTROLS[key]
        if not writable_scalar(control, kind) or control.name != name:
            return False
        if kind == ENUM:
            return tuple(control.items) == DSP_ENUMS[key]
        if kind == INTEGER:
            return (control.min == 0 and control.max == (24 if key in common.EQ_GAINS else 100)
                    and control.step in (0, 1))
        return kind == BOOLEAN
    if key not in FORMAT_CHOICES:
        return False
    name, kind = PLAYBACK_CONTROLS[key]
    return (writable_scalar(control, kind) and control.name == name
            and (kind == BOOLEAN or tuple(control.items) == FORMAT_CHOICES[key]))


def diagnostic_controls(inventory):
    # The channel maps are homonyms. A numid is only valid on this handle.
    for key, name, iface, device, count in (
            ("pcm0p", "Playback Channel Map", 3, 0, 6),
            ("pcm4p", "Playback Channel Map", 3, 4, 2),
            ("health", "Driver Health", MIXER_INTERFACE, 0, 9)):
        matches = [c for c in inventory if c.identity[1:] == (name, iface, device, 0, 0)]
        if len(matches) == 1:
            control = matches[0]
            if (control.type == INTEGER and control.count == count and control.readable
                    and not control.inactive and not control.writable):
                yield key, control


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
        if key in SETUP_RANGES and (minimum, maximum, control.step) == SETUP_RANGES[key]:
            choices = tuple(range(minimum, maximum + 1, control.step))
        if type(value) is not int or value not in choices:
            value = None
        if key in common.EQ_GAINS:
            value = value - 12 if value is not None and (minimum, maximum) == (0, 24) else None
            choices = tuple(range(-12, 13)) if (minimum, maximum) == (0, 24) else ()
        elif key == "master_volume" and (minimum, maximum) != (0, MASTER_MAX):
            value, choices = None, ()
    writable = (key in (*FORMAT_CHOICES, *CAPTURE_WRITES, *DSP_CONTROLS, *SETUP_CONTROLS)
                and value is not None and scalar_descriptor(key, control))
    return Setting(value, choices, writable, control.inactive)


def jack_presence(setting):
    # hu_plug_get also returns false before a valid ACM status arrives.
    return True if setting and not setting.inactive and setting.value is True else None


def master_level(card):
    raw = active_value(card.settings, "master_volume")
    enabled = active_value(card.settings, "master_switch")
    percent = None
    if type(raw) is int and 0 <= raw <= MASTER_MAX:
        percent = round(100 * master_raw_to_pct(raw))
    return (percent, not enabled if type(enabled) is bool else None) if (
        percent is not None or type(enabled) is bool) else None


def master_raw_to_pct(raw):
    # SBC 0.27.0, card.py: 0.5 dB per step, cubic desktop volume scale.
    return min(1., 10 ** ((raw - MASTER_MAX) / 120)) if raw > 0 else 0.


def master_pct_to_raw(pct):
    if pct <= .0005:
        return 0
    return max(0, min(MASTER_MAX, round(MASTER_MAX + 120 * math.log10(pct))))


def writable_scalar(control, kind):
    return (control is not None and control.type == kind and control.count == 1
            and control.identity[2:] == (MIXER_INTERFACE, 0, 0, 0)
            and control.readable and control.writable and not control.inactive)


def master_descriptor(control, kind):
    return writable_scalar(control, kind) and (
        kind == BOOLEAN or (control.min, control.max, control.step) == (0, MASTER_MAX, 0))


def active_value(settings, name):
    setting = settings.get(name)
    return setting.value if setting and not setting.inactive else None


def stereo_pcm(pcm, encoding, negotiated, *, optical=False):
    rate, channels, format_name = negotiated
    encodings = ("S16_LE", "S32_LE") if optical else ("S32_LE",)
    return (type(rate) is int and rate > 0 and channels == 2 and pcm == (rate, 2)
            and encoding in encodings and format_name in (encoding, encoding.replace("_", "")))
