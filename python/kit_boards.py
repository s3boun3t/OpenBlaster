# SPDX-License-Identifier: GPL-2.0-only
"""Open Blaster Creative catalogue. Derived from the adapted Kit 0.4.2 detector."""
from dataclasses import dataclass
import os
import re

from sbae9kit import boards as kit
from sbae9kit.boards import AE, CA0132, CARD_MODEL, CREATIVE, DRIVER, Model, _hex, _names, _read, read_card_model

ROOT = "/"
MODELS = {
    **kit.MODELS,
    # 0010 is shared and cannot identify the model.
    "zxr": Model(key="zxr", short="ZxR", name="Sound Blaster ZxR", card_id="ZxR",
                 node_prefix="zxr", subsys=(0x0033,), supported=True, provisional=True,
                 pci_devices=(0x0012,), driver=AE),
}


@dataclass(frozen=True, kw_only=True)
class Card(kit.Card):
    # The former positional conflict flag must never populate the Kit codec SSID.
    codec_subsystem: int | None = None
    identity_conflict: bool = False


def confirmed(card):
    """A raw Kit card lacks the local cross-checks, even for the AE family."""
    return isinstance(card, Card) and card.driver == AE and card.model.supported and not card.identity_conflict


def model_by_card_id(card_id):
    for m in MODELS.values():
        if card_id and card_id.upper() == m.card_id.upper():
            return m
    return None


def _models_by_name(text):
    t = (text or "").upper()
    return [m for m in MODELS.values()
            if re.search(r"\bZXR\b" if m.key == "zxr" else rf"\bAE-?{m.key[2:]}\b", t)]


def model_by_name(text):
    """Return a model if the text names exactly one."""
    found = _models_by_name(text)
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


def card_models(root=None):
    """{ALSA card number: "Card Model"} for each card on the AE driver that has
    the control (read_card_model()); {} on drivers before 0.13.0."""
    found = {}
    for i in kit.our_card_numbers(ROOT if root is None else root):
        model = read_card_model(i)
        if model:
            found[i] = model
    return found


def detect_cards(root=None, **kw):
    """find_cards() told what each card's "Card Model" says: the detection an
    app's card list should use. Asks amixer once per card on our driver."""
    return find_cards(root, card_model=card_models(root), **kw)


def find_cards(root=None, supported_only=True, card_model=None):
    """Every card bound to the AE driver, by ALSA card number. `card_model`:
    {index: the driver's "Card Model" value}, once the driver has that control.
    `supported_only=False` also returns reserved models (an AE-5). A card
    with conflicting evidence still counts if any evidence names a supported model."""
    root = ROOT if root is None else root
    sys_sound = os.path.join(root, "sys", "class", "sound")
    names = _names(root)
    cards = []
    for index in kit.our_card_numbers(root):
        card_dir = os.path.join(sys_sound, f"card{index}")
        card_id = _read(os.path.join(card_dir, "id")) or ""
        dev = os.path.join(card_dir, "device")
        subsys = _hex(_read(os.path.join(dev, "subsystem_device")))
        subsys_vendor = _hex(_read(os.path.join(dev, "subsystem_vendor")))
        if subsys_vendor not in (None, CREATIVE):
            subsys = None
        short, longname = names.get(index, ("", ""))
        names_text = f"{short}\n{longname}"
        driver_model = (card_model or {}).get(index)
        model, source = identify(card_id, names_text, subsys, driver_model)
        evidence = [candidate for candidate in (
            *_models_by_name(names_text), model_by_card_id(card_id), model_by_subsys(subsys),
            *_models_by_name(driver_model),
        ) if candidate is not None]
        if model is None:
            model = next(iter(evidence), None)
        if model is None or (supported_only and not any(candidate.supported for candidate in evidence)):
            continue
        vendor = _hex(_read(os.path.join(dev, "vendor")))
        pci_device = _hex(_read(os.path.join(dev, "device")))
        conflict = (not card_id or any(candidate != model for candidate in evidence)
                    or (driver_model is not None and model_by_name(driver_model) != model)
                    or vendor not in (None, CREATIVE)
                    or subsys_vendor not in (None, CREATIVE)
                    or (pci_device is not None and pci_device not in model.pci_devices))
        if model.key == "ae9":
            conflict |= (subsys != 0x0071 or subsys_vendor != CREATIVE or vendor != CREATIVE
                         or pci_device not in (0x0010, 0x0012))
        if model.key == "zxr":
            # The driver names a ZxR only after verifying its codec SSID,
            # even if the PCI subsystem is shared with another Z card.
            conflict |= subsys_vendor != CREATIVE or vendor != CREATIVE or pci_device not in model.pci_devices
        cards.append(Card(index=index, id=card_id or model.card_id, model=model, longname=longname,
                          subsystem=subsys, source=source or "", root=root, identity_conflict=conflict))
    return cards


def find_card(prefer=None, **kw):
    """A saved preference can never disambiguate multiple cards."""
    cards = find_cards(**kw)
    return cards[0] if len(cards) == 1 and confirmed(cards[0]) else None


def current():
    # An ALSA index may already have been reassigned.
    return find_card()


refresh = current


def proc_path(card_id_, *parts):
    """/proc/asound/<card id>/... under ROOT (a fake tree in tests)."""
    return os.path.join(ROOT, "proc", "asound", card_id_, *parts)


def model_for_props(props):
    """The model a PipeWire node / device belongs to, from its props, or None."""
    blob = " ".join(str(props.get(k, "")) for k in
                    ("node.name", "api.alsa.path", "object.path", "alsa.id", "alsa.card_name",
                     "api.alsa.card.name", "device.name")).lower()
    for m in MODELS.values():
        if m.supported and (m.key in blob or m.short.lower() in blob):
            return m
    return None
