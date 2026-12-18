# SPDX-License-Identifier: GPL-2.0-only
"""Préréglages de SbAe9-SBC 0.25.0, sbcommand/profiles.py (faf42c39)."""

FLAT = [0] * 11


def _p(name, art, author, fx, sv_mode="Normal", eq_on=False, eq_preset="Flat", eq=None):
    return {"name": name, "art": art, "author": author, "builtin": True,
            "fx": {k: list(v) for k, v in fx.items()}, "sv_mode": sv_mode,
            "eq_on": eq_on, "eq_preset": eq_preset, "eq": list(eq or FLAT)}


# Driver's preset tables (0.1 dB -> dB), used to label/draw presets exactly.
# Same order as the driver's "EQ Preset" control (newer drivers): music A-Z,
# then the game presets A-Z. The app lists whatever order the driver reports
# and keeps presets by name, so older drivers' order works too.
HW_EQ_PRESETS = {
    "Acoustic": [0, 0, 0, 2, 0, 0, 2.5, 2, 2, 2, 3],
    "Cinema": [0, 0, 0, 0, 0, 2, 3, 0, 0, 1, 1],
    "Classical": [0, 0, 0, 1.5, 2, 1, 3, 1, 0, 3, 3],
    "Concert": [0, 0, 0, 0, 0, 0, 0, 0, -1, 3, -5],
    "Country": [0, 0, 0, 0, 0, 2, 2.5, 2.5, 2, 3, 3],
    "Dance": [0, 0, 0, 1, 1.5, 0.5, 1.5, 2, 1, 2.5, 2.5],
    "Flat": FLAT,
    "Gaming": [0, 0, 0, 3, -2, 0, 3, 0, 0, 3, 2],
    "Hip Hop": [0, 0, 0, 2, 2.5, 1.5, 2.5, 0, -2.5, -1, -1.5],
    "Jazz": [0, 0, 0, 0, 2.5, 2.5, 3, 1, 1, 3, 3],
    "Night": [0, 0, 0, 0, 0, 0, 0, 0, -1, 3, -5],
    "Pop": [-1, 1.7, 2.6, 2.1, 2.7, 0.7, 3.4, 1.2, 5.6, 6, 5.2],
    "R&B": [0, 0, 0, 0, -1.5, 2.5, 1.5, 2, 0, 2, 1],
    "Rock": [0, 0, 0, 2, 1, 0, 3, 1, -1, 3, 3],
    "Stadium": [0, 3.9, 5.7, 4.3, 3, 3.6, 3.5, 3.3, 4, 6, 6.8],
    "Vocal": [0, 0, 0, -1.5, -0.5, 3, 3, 3, 0, 0, 1],
    "Project CARS": FLAT, "Racing": FLAT, "Rocket League": FLAT, "RPG": FLAT,
}
# Presets made for particular games: shown under a "Games" heading.
GAME_EQ_PRESETS = ("Project CARS", "Racing", "Rocket League", "RPG")

BUILTIN = [
    _p("Default", "default", "Built-in",
       {"Surround": (True, 67), "Crystalizer": (True, 65), "Bass": (False, 50),
        "Smart Volume": (True, 74), "Dialog Plus": (False, 50)}),
    _p("Gaming", "gaming", "Built-in",
       {"Surround": (True, 60), "Crystalizer": (True, 50), "Bass": (True, 30),
        "Smart Volume": (True, 50), "Dialog Plus": (False, 50)},
       eq_on=True, eq_preset="Gaming", eq=HW_EQ_PRESETS["Gaming"]),
    _p("Movie", "movie", "Built-in",
       {"Surround": (True, 70), "Crystalizer": (True, 40), "Bass": (True, 55),
        "Smart Volume": (True, 40), "Dialog Plus": (True, 60)},
       eq_on=True, eq_preset="Cinema", eq=HW_EQ_PRESETS["Cinema"]),
    _p("Music", "music", "Built-in",
       {"Surround": (True, 30), "Crystalizer": (True, 55), "Bass": (True, 45),
        "Smart Volume": (False, 50), "Dialog Plus": (False, 50)}),
    _p("Night", "night", "Built-in",
       {"Surround": (True, 40), "Crystalizer": (False, 50), "Bass": (False, 50),
        "Smart Volume": (True, 80), "Dialog Plus": (True, 50)}, sv_mode="Night"),
]


def settings_for(profile, effects, bands):
    """Translate a validated SBC profile into Open Blaster's control keys."""
    changes = {}
    for key, name in effects.items():
        enabled, level = profile["fx"][name]
        changes[f"sbx_{key}_level"] = level
        changes[f"sbx_{key}_switch"] = enabled
    changes["sbx_smart_mode"] = profile["sv_mode"]
    if profile.get("eq_preset"):
        changes["eq_preset"] = profile["eq_preset"]
    for key, gain in zip(("eq_pregain", *bands), profile["eq"], strict=True):
        changes[key] = int(gain + .5) if gain >= 0 else int(gain - .5)
    changes["eq_switch"] = profile["eq_on"]
    return changes
