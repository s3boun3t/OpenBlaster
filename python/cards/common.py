# SPDX-License-Identifier: GPL-2.0-only
"""ALSA definitions shared by the AE-7 and ZxR."""
from sbae9kit import mixer

# Control names and wpctl volume convention from SbAe9-SBC 0.25.0.
SBX = "SBX Switch"
MASTER = "Master Playback Volume"
MASTER_SWITCH = "Master Playback Switch"

CAPTURE_PCMS = {"mic": 0, "what_u_hear": 2}
MIC_GAIN = ("Mic Gain Capture Volume", mixer.TYPE_INTEGER)
VOICE_EFFECTS = {
    "echo": ("Acoustic Echo Cancellation Capture Switch", mixer.TYPE_BOOLEAN),
    "noise": ("Noise Reduction Capture Switch", mixer.TYPE_BOOLEAN),
    "smart": ("Mic Smart Volume Capture Switch", mixer.TYPE_BOOLEAN),
}

# SBC 0.25.0, sbcommand/card.py: FX controls use the driver's raw 0–100 scale.
SBX_EFFECTS = {
    "surround": "Surround", "crystalizer": "Crystalizer", "bass": "Bass",
    "smart": "Smart Volume", "dialog": "Dialog Plus",
}


def sbx_controls(scout_name):
    controls = {
        "sbx_master": (SBX, mixer.TYPE_BOOLEAN),
        "sbx_scout": (scout_name, mixer.TYPE_BOOLEAN),
        "sbx_smart_mode": ("FX Smart Volume Mode", mixer.TYPE_ENUMERATED),
    }
    for effect, name in SBX_EFFECTS.items():
        controls[f"sbx_{effect}_switch"] = (f"FX {name} Switch", mixer.TYPE_BOOLEAN)
        controls[f"sbx_{effect}_level"] = (f"FX {name} Volume", mixer.TYPE_INTEGER)
    return controls


# SBC 0.25.0, sbcommand/card.py. The release driver encodes 0 dB as 12.
EQ_BANDS = ("31Hz", "62Hz", "125Hz", "250Hz", "500Hz", "1kHz", "2kHz", "4kHz", "8kHz", "16kHz")
EQ_BAND_KEYS = tuple(f"eq_{band}" for band in EQ_BANDS)
EQ_GAINS = {"eq_pregain": ("EQ Pre-gain Volume", mixer.TYPE_INTEGER)}
EQ_GAINS.update({key: (f"EQ {band} Volume", mixer.TYPE_INTEGER)
                 for key, band in zip(EQ_BAND_KEYS, EQ_BANDS)})
EQ_CONTROLS = {"eq_switch": ("EQ Switch", mixer.TYPE_BOOLEAN),
               "eq_preset": ("EQ Preset", mixer.TYPE_ENUMERATED), **EQ_GAINS}
