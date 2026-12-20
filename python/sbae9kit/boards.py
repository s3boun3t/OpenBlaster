# SPDX-License-Identifier: GPL-2.0-only
"""Which Creative cards are here: the AE-9 and AE-7 on our driver (the AE-5
reserved), and, on request, the cards the kernel's own ca0132 driver runs. Read-only, no Qt: it reads sysfs and /proc/asound files, and
(read_card_model() only) asks `amixer cget` for the driver's "Card Model".
(Its names are also in sbae9kit.ae9, which is where apps use them from.)

Only cards bound to the AE driver count: snd-hda-codec-creative-ae9 drives the
PCI device itself, so /sys/class/sound/cardN/device/driver names it. The same
boards under the in-tree snd_hda_intel are never ours. Each of our cards is
identified, first match wins, by:

    0. the driver's "Card Model" control (driver 0.13.0+): detect_cards(),
       or pass find_cards() your own `card_model`
    1. its ALSA card id: AE9, AE7 (AE5 reserved)
    2. its card longname / shortname: "Sound Blaster AE-9" / "... AE-7" / "... AE-5"
    3. its PCI subsystem device: 0x0071 AE-9, 0x0081 AE-7, 0x0051 / 0x0191 AE-5

Capability first: whether a card has a feature is decided by the driver's
controls and PCMs (mixer.has(), card.has_pcm()). A model's features only
cover what controls can't say (wording, pictures, which pages to offer), and
are never derived from which PipeWire nodes exist.

Naming, in both apps:
    model.short    "AE-9" / "AE-7": title bar, labels ("AE-7 Optical Out")
    model.name     "Sound Blaster AE-9": full sentences, About, notices
    model.key      "ae9" / "ae7": settings keys, file and asset names, logs
    model.node_prefix  "ae9" / "ae7": PipeWire drop-in node names
                   (alsa_input.<prefix>_optical)
    card.id        the ALSA card id ("AE9"): card.hw(4) = "hw:AE9,4",
                   card.proc = "/proc/asound/AE9"
    card.index     the ALSA card number: changes between boots, never store it
The driver module (snd-hda-codec-creative-ae9) and its debugfs folder
(creative_ae9) keep the AE-9's name on every board.

Driver families (kit 0.7.0): model.driver / card.driver is "ae" (ours) or
"ca0132" (the kernel's in-tree driver, under snd_hda_intel). find_cards()
looks for "ae" cards only unless asked: find_cards(drivers=("ae", "ca0132"))
also returns the Sound Blaster Z, ZxR, Recon3D, Recon3Di, AE-5 and AE-7 on
ca0132 (CA0132_MODELS), told apart as the kernel does (CA0132_QUIRKS): by
the PCI subsystem, then the codec's Subsystem Id for the ZxR, from
/proc/asound/<id>/codec#N (Vendor Id 0x11020011). ca0132's card id is
generic ("Creative", "PCH"), so card.id never names the model there. The
ca0132 models come from the kernel source (sound/hda/codecs/ca0132.c), not
from a card: provisional until an owner's dump confirms them.
"""

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

DRIVER = "snd_hda_codec_creative_ae9"
HDA_INTEL = "snd_hda_intel"   # the kernel's HDA bus driver: ca0132 cards bind to it
AE, CA0132 = "ae", "ca0132"   # driver families: ours, the kernel's ca0132 codec driver
DRIVERS = (AE, CA0132)
CA0132_CODEC = 0x11020011     # the CA0132 codec's Vendor Id (/proc/asound/<id>/codec#N)
CREATIVE = 0x1102
DEFAULT_ID = "AE9"     # what card_id() says when no card is found (as before detection)
ROOT = "/"             # tests point this at a fake tree (testing.fake_sound_tree)


@dataclass(frozen=True)
class Model:
    key: str                   # "ae9"
    short: str                 # "AE-9"
    name: str                  # "Sound Blaster AE-9"
    card_id: str               # the driver's ALSA card id, "AE9"
    node_prefix: str           # "ae9": alsa_input.ae9_optical
    subsys: tuple              # PCI subsystem device ids
    supported: bool            # the driver drives it (the AE-5 is reserved: no)
    provisional: bool = False  # features not yet confirmed on the card
    features: dict = field(default_factory=dict, compare=False)
    pci_devices: tuple = (0x0010, 0x0012)   # Creative PCI device ids its INF lists
                                            # (0x0010 on every AE-9 / AE-7 seen; facts
                                            # only: the driver binding decides)
    driver: str = AE           # driver family: AE (ours) or CA0132 (the kernel's)

    def __str__(self):
        return self.short

    def has(self, feature):
        """A wording-level feature (False when unknown)."""
        return bool(self.features.get(feature, False))


# Wording-level features (controls and PCMs decide; these only word it):
#   head_unit        the AE-9's external head unit (XLR / 3.5 mm, knob)
#   optical_in       an optical input
#   direct_51        Direct Mode in 5.1 (the AE-7's is stereo only: Windows
#                    switches 5.1 speakers to Direct Stereo)
#   dsd              DSD64
#   hp_gain          "switch" (on the head unit) or "software" (a Headphone Gain control)
#   hp_gain_names    the software Headphone Gain's levels, as Windows words them
#   dsp_51_analog    analog 5.1 in DSP mode
#   optical_out_max  the optical output's top rate, Hz (None: not known yet)
#   dac_filters      DAC filter choices (ES9038Q2M: 7; ES9018K2M: 3)
#   dac_filter_names the DAC filters as Windows words them, for a card whose
#                    driver has no DAC Filter control yet (the control's own
#                    item names always win: the AE-9's order differs)
#   lighting         a Lighting page (only the AE-5 / AE-5 Plus: RGB + LED header)
#   encoder          an Encoder page (Dolby Digital Live / DTS Connect); the
#                    plain AE-5 has none, the AE-5 Plus has one
#   aux_in           an Aux (line) input (the AE-9's)
#   line_in          a Line-In input
#   input_select     a Microphone / Line-In combo jack ("Multipurpose Input Select")
#   front_mic        a Front Microphone (front-panel audio header)
#   speaker_setup    Speaker Setup: Bass Redirect, speaker levels and distances
# Rates and formats (None: the app keeps its own driver-version logic, as on
# the AE-9; a version check can't tell the cards apart, both report the same):
#   dsp_rates        playback rates in DSP mode
#   direct_rates     playback rates in Direct Mode
#   direct_channels  Direct Mode's channel count
#   mic_rates        mic capture rates
#   whu_rates        What U Hear capture rates
#   formats          playback sample formats
# Sources: the driver for the AE-9; Creative's Sound Blaster Command support
# notes (AE-9 200213, AE-7 200221, AE-5 / AE-5 Plus 200282) for the others.
_SW_GAIN = ("Low (16 - 31 ohm)", "Normal (32 - 149 ohm)", "High (150 - 600 ohm)")
MODELS = {
    "ae9": Model("ae9", "AE-9", "Sound Blaster AE-9", "AE9", "ae9", (0x0071,), True, features={
        "head_unit": True, "optical_in": True, "direct_51": True, "dsd": True,
        "hp_gain": "switch", "dsp_51_analog": True, "optical_out_max": 192000,
        "dac_filters": 7, "lighting": False, "encoder": True,
        "aux_in": True, "line_in": False, "input_select": False, "front_mic": False,
        "speaker_setup": True, "dsp_rates": None, "direct_rates": None,
        "direct_channels": None, "mic_rates": None, "whu_rates": None, "formats": None}),
    "ae7": Model("ae7", "AE-7", "Sound Blaster AE-7", "AE7", "ae7", (0x0081,), True,
                 # driver 0.14.1. Provisional: the driver still calls the AE-7
                 # experimental (ae7=1); untested there: 6-channel What U Hear,
                 # Line-In mode, Line-In Capture Volume, passthrough on a receiver
                 provisional=True, features={
        "head_unit": False, "optical_in": False, "direct_51": False,
        "dsd": False,                     # none released (opt-in ae7_dsd is in development)
        "hp_gain": "software", "hp_gain_names": _SW_GAIN, "dsp_51_analog": True,
        "optical_out_max": 96000,         # PCM 4, "AE-7 Optical Out", 44.1-96 kHz (its
                                          # converter tops out at 96), 16/24-bit; silent
                                          # while Direct Mode plays 44.1 / 88.2 kHz (AE-7 only);
                                          # Optical Out Mirror Switch from 0.14.1 (card-tested in
                                          # DSP mode): read the control, it's absent on 0.14.0
        "dac_filters": 3,
        "dac_filter_names": ("Fast Roll Off", "Slow Roll Off", "Minimum Phase"),
        "lighting": False,
        "encoder": False,                 # no real-time Dolby / DTS encoder control (0.14.1 has
                                          # passthrough through ae9-optical-passthrough only):
                                          # gate on this, not on PCM 4 existing
        "aux_in": False, "line_in": True,
        "input_select": True,             # Line-In through it is experimental (0.14.1)
        "front_mic": False,
        "speaker_setup": True,            # levels cut only (max 0 dB), distances to 200 cm
                                          # (the AE-9: 500): read the controls' ranges
        "dsp_rates": (44100, 48000, 88200, 96000),   # 48 kHz only at the driver's test levels
        "direct_rates": (44100, 48000, 88200, 96000, 192000, 384000),   # no 176.4
        "direct_channels": 2,             # driver 0.14.1: a 6-channel open is refused while
                                          # Direct Mode is on, and a 6-channel stream it's
                                          # switched on under stays in the DSP until it stops
                                          # (from the driver code, via SBAE9): wider than
                                          # this counts as in the DSP
        "mic_rates": (44100, 48000, 96000),   # checked; the driver also offers 16 and 88.2
                                              # kHz (test rates), 48 only with CrystalVoice on
        "whu_rates": (44100, 48000),     # 6 channels at 48 kHz from 0.14.1 (untested)
        "formats": ("S32_LE",)}),
    "ae5": Model("ae5", "AE-5", "Sound Blaster AE-5", "AE5", "ae5", (0x0051, 0x0191), False,
                 provisional=True, pci_devices=(0x0012,), features={
        "head_unit": False, "optical_in": False, "direct_51": False, "dsd": False,
        "hp_gain": "software", "hp_gain_names": _SW_GAIN, "dsp_51_analog": True,
        "optical_out_max": 96000, "dac_filters": 3, "lighting": True,
        "encoder": False,     # the AE-5 Plus has one: told apart once the AE-5 is supported
        "aux_in": False, "line_in": True, "input_select": True, "front_mic": True}),
}


# The cards the kernel's ca0132 driver runs (driver family CA0132), from its
# source (sound/hda/codecs/ca0132.c, torvalds/linux master, 2026-12-16). Same
# feature words as above, plus:
#   hp_gain          "software" (an "AE-5: Headphone Gain" enum) or "zxr_600"
#                    (the ZxR's "ZxR: 600 Ohm Gain" switch)
#   speaker_setup    "basic": Bass Redirection, its crossover and full-range
#                    speakers; no levels or distances
# Nothing has a head unit, Direct Mode, DSD, an encoder or our rates. The
# AE-5 / AE-7 share their keys with the "ae" models (same card, other driver).
def _ca0132(**over):
    f = {"head_unit": False, "optical_in": False, "direct_51": False, "dsd": False,
         "hp_gain": None, "dsp_51_analog": True, "optical_out_max": None,
         "dac_filters": 0, "lighting": False, "encoder": False, "aux_in": False,
         "line_in": True, "input_select": True, "front_mic": True,
         "speaker_setup": "basic", "dsp_rates": None, "direct_rates": None,
         "direct_channels": None, "mic_rates": None, "whu_rates": None, "formats": None}
    f.update(over)
    return f


CA0132_MODELS = {
    "sbz": Model("sbz", "SB Z", "Sound Blaster Z", "", "sbz", (), True, provisional=True,
                 driver=CA0132, features=_ca0132(optical_in=True)),
    "zxr": Model("zxr", "SB ZxR", "Sound Blaster ZxR", "", "zxr", (), True, provisional=True,
                 driver=CA0132, features=_ca0132(
                     hp_gain="zxr_600",
                     line_in=False,         # on the DBPro daughterboard: no Input Source
                     input_select=False, front_mic=False)),
    "r3d": Model("r3d", "Recon3D", "Sound Blaster Recon3D", "", "r3d", (), True,
                 provisional=True, driver=CA0132, features=_ca0132(optical_in=True)),
    "r3di": Model("r3di", "Recon3Di", "Sound Blaster Recon3Di", "", "r3di", (), True,
                  provisional=True, driver=CA0132, features=_ca0132()),   # on the motherboard
    "ae5": Model("ae5", "AE-5", "Sound Blaster AE-5", "", "ae5", (), True, provisional=True,
                 pci_devices=(0x0012,), driver=CA0132, features=_ca0132(
                     hp_gain="software", dac_filters=3,
                     lighting=True)),       # "AE-5 LED Strip": newer kernels only
    "ae7": Model("ae7", "AE-7", "Sound Blaster AE-7", "", "ae7", (), True, provisional=True,
                 driver=CA0132, features=_ca0132(
                     hp_gain="software", dac_filters=3,
                     front_mic=False)),     # its controls are named "AE-5: ..."
}

# The kernel's quirk table (ca0132_quirks[], SND_PCI_QUIRK): PCI subsystem
# (vendor, device) -> model key. Its laptop rows (Alienware) and
# "generic" boards get no alt controls, and aren't here.
CA0132_QUIRKS = {
    (0x1102, 0x0010): "sbz", (0x1102, 0x0023): "sbz", (0x1102, 0x0027): "sbz",
    (0x1102, 0x0033): "sbz",          # "Sound Blaster ZxR" in the table, sbz until its codec says
    (0x1458, 0xA016): "r3di", (0x1458, 0xA026): "r3di", (0x1458, 0xA036): "r3di",
    (0x3842, 0x1038): "r3di", (0x3842, 0x104B): "r3di", (0x3842, 0x1055): "r3di",
    (0x1102, 0x0013): "r3d", (0x1102, 0x0018): "r3d",
    (0x1102, 0x0051): "ae5", (0x1102, 0x0191): "ae5",
    (0x1102, 0x0081): "ae7",
}
# sbz_detect_quirk(): a Z whose codec Subsystem Id says otherwise
ZXR_CODEC, ZXR_DBPRO_CODEC = 0x11020033, 0x1102003F   # the DBPro daughterboard: no model


@dataclass(frozen=True)
class Card:
    """One card bound to the AE driver, or (on request) to ca0132."""
    index: int                 # ALSA card number (cardN)
    id: str                    # ALSA card id, "AE9"
    model: Model
    longname: str = ""         # "Creative Labs Sound Blaster AE-9 at 0x... irq 44"
    subsystem: int | None = None   # PCI subsystem device, 0x0071
    source: str = ""           # what identified it: card_model / card_id / longname / subsys
                               # (ca0132: subsys / codec_subsys)
    root: str = field(default="/", compare=False, repr=False)
    codec_subsystem: int | None = None   # ca0132: the codec's Subsystem Id, 0x11020033

    @property
    def short(self):
        return self.model.short

    @property
    def name(self):
        return self.model.name

    @property
    def key(self):
        return self.model.key

    @property
    def features(self):
        return self.model.features

    @property
    def driver(self):
        """The driver family: AE (ours) or CA0132 (the kernel's)."""
        return self.model.driver

    def has(self, feature):
        return self.model.has(feature)

    def hw(self, dev=0):
        """The ALSA device name: "hw:AE9,4"."""
        return f"hw:{self.id},{dev}"

    @property
    def proc(self):
        """/proc/asound/<id> (under the test root, if any)."""
        return os.path.join(self.root, "proc", "asound", self.id)

    def has_pcm(self, pcm):
        """The driver offers PCM `pcm`: "4p" (optical out), "1c" (optical in), ..."""
        return os.path.exists(os.path.join(self.proc, f"pcm{pcm}"))


def _read(path):
    try:
        with open(path, errors="replace") as f:   # a USB card's name can be cut mid-character
            return f.read().strip()
    except OSError:
        return None


def _hex(text):
    try:
        return int(text, 16)
    except (TypeError, ValueError):
        return None


def model_by_card_id(card_id):
    for m in MODELS.values():
        if card_id and card_id.upper() == m.card_id:
            return m
    return None


def model_by_name(text):
    """A model from a longname, a "Card Model" value or any text naming it
    ("Sound Blaster AE-7", "AE-9", "AE9"); None if it names none or several."""
    t = (text or "").upper()
    found = [m for m in MODELS.values() if re.search(rf"\bAE-?{m.key[2:]}\b", t)]
    return found[0] if len(found) == 1 else None


def model_by_subsys(subsys):
    for m in MODELS.values():
        if subsys in m.subsys:
            return m
    return None


def identify(card_id=None, longname=None, subsys=None, card_model=None):
    """(model, source) from one card's facts, in the detection order; (None, None)."""
    for source, model in (("card_model", model_by_name(card_model) if card_model else None),
                          ("card_id", model_by_card_id(card_id)),
                          ("longname", model_by_name(longname)),
                          ("subsys", model_by_subsys(subsys))):
        if model:
            return model, source
    return None, None


def _names(root):
    """{index: (shortname, longname)} from /proc/asound/cards."""
    out = {}
    lines = (_read(os.path.join(root, "proc", "asound", "cards")) or "").splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"\s*(\d+)\s+\[[^\]]*\]:\s*(.*)", line)
        if m:
            short = m.group(2).split(" - ", 1)[-1].strip()
            out[int(m.group(1))] = (short, lines[i + 1].strip() if i + 1 < len(lines) else "")
    return out


def our_card_numbers(root=None):
    """The ALSA card numbers bound to the AE driver, recognised or not (a card
    only its "Card Model" names: a renamed id, a new subsystem id)."""
    root = ROOT if root is None else root
    sys_sound = os.path.join(root, "sys", "class", "sound")
    try:
        entries = os.listdir(sys_sound)
    except OSError:
        return []
    return sorted(int(m.group(1)) for m in (re.fullmatch(r"card(\d+)", e) for e in entries)
                  if m and _driver(os.path.join(sys_sound, m.group(0))) == DRIVER)


CARD_MODEL = "Card Model"     # driver 0.13.0+: iface CARD, read-only, one item:
                              # "Sound Blaster AE-9" / "Sound Blaster AE-7"
_ITEM = re.compile(r"; Item #(\d+) '(.*)'")
_VALUE = re.compile(r"^\s*: values=(\d+)", re.M)


def read_card_model(index):
    """The driver's "Card Model" of ALSA card `index` (its one item), or None
    (drivers before 0.13.0, no amixer, or the card can't be read). Read only:
    `amixer cget`, never the kit's mixer, so listen-only apps can use it.
    Tests answer it with testing.fake_card_models()."""
    cmd = ["amixer", "-c", str(index), "cget", f"iface=CARD,name={CARD_MODEL}"]
    if shutil.which("setpriv"):
        cmd = ["setpriv", "--pdeathsig", "TERM", "--"] + cmd   # dies with the app
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3,
                           env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None
    value = _VALUE.search(r.stdout) if r.returncode == 0 else None
    return dict(_ITEM.findall(r.stdout)).get(value.group(1)) if value else None


def card_models(root=None):
    """{ALSA card number: "Card Model"} for each card on the AE driver that has
    the control (read_card_model()); {} on drivers before 0.13.0."""
    found = {}
    for i in our_card_numbers(root):
        model = read_card_model(i)
        if model:
            found[i] = model
    return found


def detect_cards(root=None, **kw):
    """find_cards() told what each card's "Card Model" says: the detection an
    app's card list should use. Asks amixer once per card on our driver."""
    return find_cards(root, card_model=card_models(root), **kw)


def _driver(card_dir):
    return _pci_driver(os.path.join(card_dir, "device"))


def _pci_driver(dev):
    """The driver bound to a PCI device's sysfs folder, "-" as "_"; None if none."""
    try:
        return os.path.basename(os.readlink(os.path.join(dev, "driver"))).replace("-", "_")
    except OSError:
        return None


def _codecs(proc_dir):
    """[(Vendor Id, Subsystem Id, codec name)] of a card's codec#N files, in order."""
    out = []
    try:
        names = sorted((n for n in os.listdir(proc_dir) if re.fullmatch(r"codec#\d+", n)),
                       key=lambda n: int(n[6:]))
    except OSError:
        return out
    for n in names:
        text = _read(os.path.join(proc_dir, n)) or ""
        fields = dict(re.findall(r"^(Codec|Vendor Id|Subsystem Id):\s*(.*?)\s*$", text, re.M))
        out.append((_hex(fields.get("Vendor Id")), _hex(fields.get("Subsystem Id")),
                    fields.get("Codec", "")))
    return out


def ca0132_identify(pci_subsys, codec_subsys):
    """(model, source) of a ca0132 codec as the kernel picks its quirk, or
    (None, None): the PCI subsystem (vendor, device) in CA0132_QUIRKS, else
    the codec's own Subsystem Id; a Z whose codec says ZxR is a ZxR (the
    DBPro daughterboard's codec is no model)."""
    key, source = CA0132_QUIRKS.get(tuple(pci_subsys or ())), "subsys"
    if key is None and codec_subsys is not None:
        key, source = CA0132_QUIRKS.get((codec_subsys >> 16, codec_subsys & 0xFFFF)), "codec_subsys"
    if key == "sbz" and codec_subsys in (ZXR_CODEC, ZXR_DBPRO_CODEC):
        key, source = ("zxr" if codec_subsys == ZXR_CODEC else None), "codec_subsys"
    return (CA0132_MODELS[key], source) if key else (None, None)


def _ca0132_card(index, card_dir, root, names):
    """A card on snd_hda_intel whose codec is a CA0132 the kernel gives alt
    controls, or None."""
    card_id = _read(os.path.join(card_dir, "id")) or ""
    if not card_id:
        return None
    dev = os.path.join(card_dir, "device")
    pci = (_hex(_read(os.path.join(dev, "subsystem_vendor"))),
           _hex(_read(os.path.join(dev, "subsystem_device"))))
    pci = pci if None not in pci else None
    for vendor, codec_subsys, _name in _codecs(os.path.join(root, "proc", "asound", card_id)):
        if vendor != CA0132_CODEC:
            continue
        model, source = ca0132_identify(pci, codec_subsys)
        if model:
            return Card(index, card_id, model, names.get(index, ("", ""))[1],
                        pci[1] if pci else None, source, root, codec_subsys)
    return None


def find_cards(root=None, supported_only=True, card_model=None, drivers=(AE,)):
    """Every card bound to the AE driver, by ALSA card number. `card_model`:
    {index: the driver's "Card Model" value}, once the driver has that control.
    `supported_only=False` also returns reserved models (an AE-5).
    `drivers`: the driver families to look for; (AE, CA0132) adds the cards
    the kernel's ca0132 driver runs (opt-in: the default finds ours only)."""
    root = ROOT if root is None else root
    unknown = set(drivers) - set(DRIVERS)
    if unknown:
        raise ValueError(f"unknown driver family: {sorted(unknown)} (known: {DRIVERS})")
    sys_sound = os.path.join(root, "sys", "class", "sound")
    try:
        entries = os.listdir(sys_sound)
    except OSError:
        return []
    names = _names(root)
    cards = []
    for entry in entries:
        m = re.fullmatch(r"card(\d+)", entry)
        if not m:
            continue
        index, card_dir = int(m.group(1)), os.path.join(sys_sound, entry)
        bound = _driver(card_dir)
        if bound == HDA_INTEL and CA0132 in drivers:
            card = _ca0132_card(index, card_dir, root, names)
            if card:
                cards.append(card)
            continue
        if bound != DRIVER or AE not in drivers:
            continue
        card_id = _read(os.path.join(card_dir, "id")) or ""
        dev = os.path.join(card_dir, "device")
        subsys = _hex(_read(os.path.join(dev, "subsystem_device")))
        if _hex(_read(os.path.join(dev, "subsystem_vendor"))) not in (None, CREATIVE):
            subsys = None
        short, longname = names.get(index, ("", ""))
        model, source = identify(card_id, f"{short}\n{longname}", subsys,
                                 (card_model or {}).get(index))
        if model and (model.supported or not supported_only):
            cards.append(Card(index, card_id or model.card_id, model, longname, subsys, source, root))
    return sorted(cards, key=lambda c: c.index)


def find_card(prefer=None, **kw):
    """The card to use: the one whose key or id is `prefer` (a saved pick),
    else the first by ALSA card number. None when there's none."""
    cards = find_cards(**kw)
    for c in cards:
        if prefer and prefer.lower() in (c.key, c.id.lower()):
            return c
    return cards[0] if cards else None


_current = []    # [] = not looked yet, [None] = looked, none found


def current():
    """The detected card (find_card()), cached until refresh(). None if none."""
    if not _current:
        _current.append(find_card())
    return _current[0]


def refresh():
    """Look again (after a driver reload or card drop-out). Returns current()."""
    _current.clear()
    return current()


def proc_path(card_id_, *parts):
    """/proc/asound/<card id>/... under ROOT (a fake tree in tests)."""
    return os.path.join(ROOT, "proc", "asound", card_id_, *parts)


def card_id():
    """The detected card's ALSA id, or "AE9" when none is found, so an AE-9
    machine behaves as before detection."""
    c = current()
    return c.id if c else DEFAULT_ID


# An AE-7 the driver doesn't run (driver 0.13.0: the AE-7 is opt-in, `ae7=1`
# via `sudo ae9-ae7-enable`; see the driver's docs/AE7.md). The kernel's own
# driver (snd_hda_intel) hangs the PC at boot on AE-7s behind an ASMedia
# bridge, so turning the support off "parks" such a card: two park files hand
# it to this driver, which leaves it alone, so no driver runs it.
AE7_PCI = (CREATIVE, 0x0010, CREATIVE, 0x0081)   # vendor, device, subsystem vendor, device
                                                 # (as ae9-ae7-enable matches it)
AE7_PARK_FILES = ("etc/udev/rules.d/00-ae7-park.rules", "etc/modprobe.d/ae7-park.conf")
AE7_ENABLE = "sudo ae9-ae7-enable"               # then reboot
AE7_STATUS = "ae9-ae7-enable --status"
# Each state: what's going on (one sentence, for both apps), the command to
# offer, and whether a reboot follows it. The apps add their own framing
# ("Sound Blaster AE-7 found", "Copy command", ...).
AE7_WAITING = {
    "kernel": ("The AE-7 is on the kernel's own driver: the driver's experimental "
               "AE-7 support is off.", AE7_ENABLE, True),
    "parked": ("The AE-7 is parked: the driver's experimental AE-7 support is off, "
               "and no driver runs the card (the kernel's own driver can hang the PC "
               "at boot on AE-7s with an ASMedia bridge, most from 2022 on), so it "
               "plays nothing.", AE7_ENABLE, True),
    "unbound": ("Enabling the AE-7's experimental support isn't finished: no driver "
                "runs the card.", AE7_STATUS, False),
}


def ae7_waiting(root=None):
    """An AE-7 the driver doesn't run, first one by PCI address:
        "kernel"   on another driver (the kernel's snd_hda_intel): support off
        "parked"   on no driver, and a park file is there: support off, parked
        "unbound"  on no driver, no park file: enabling isn't finished
        None       no AE-7, or this driver runs it
    Words and commands: AE7_WAITING[state]."""
    root = ROOT if root is None else root
    devices = os.path.join(root, "sys", "bus", "pci", "devices")
    try:
        entries = sorted(os.listdir(devices))
    except OSError:
        return None
    for e in entries:
        d = os.path.join(devices, e)
        ids = tuple(_hex(_read(os.path.join(d, f))) for f in
                    ("vendor", "device", "subsystem_vendor", "subsystem_device"))
        if ids != AE7_PCI:
            continue
        drv = _pci_driver(d)
        if drv == DRIVER:
            continue
        if drv:
            return "kernel"
        if any(os.path.exists(os.path.join(root, f)) for f in AE7_PARK_FILES):
            return "parked"
        return "unbound"
    return None


def model_for_props(props):
    """The model a PipeWire node / device belongs to, from its props, or None."""
    blob = " ".join(str(props.get(k, "")) for k in
                    ("node.name", "api.alsa.path", "object.path", "alsa.id", "alsa.card_name",
                     "api.alsa.card.name", "device.name")).lower()
    for m in MODELS.values():
        if m.supported and (m.key in blob or m.short.lower() in blob):
            return m
    return None
