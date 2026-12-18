# SPDX-License-Identifier: GPL-2.0-only
"""Local rate preferences and PipeWire clock policy."""
from dataclasses import dataclass, replace
from contextlib import contextmanager
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile
import re


from i18n import gettext_text as tr
# DarkNikGr/SbAe9-SBC, sbcommand/zxr.py, PCM 0 stereo.
ZXR_DSP = (44100, 48000, 88200, 96000)
ZXR_DIRECT = (*ZXR_DSP, 192000)
QUANTA = (0, 64, 128, 256, 512, 1024, 2048)
MINIMUM_QUANTUM = {176400: 1024, 192000: 1024, 384000: 2048}


@dataclass(frozen=True)
class Preference:
    rate: int | None = None  # None leaves PipeWire alone, 0 explicitly selects Auto.
    quantum: int = 0
    restore_at_start: bool = False


@dataclass(frozen=True)
class GraphClock:
    forced_rate: int
    forced_quantum: int
    allowed_rates: tuple[int, ...]
    minimum_quantum: int | None = None
    maximum_quantum: int | None = None
    quantum: int | None = None


@dataclass(frozen=True)
class RatePlan:
    rate: int
    quantum: int


@dataclass(frozen=True)
class ClockOwnership:
    target: object
    observation: tuple[int, RatePlan]
    auto_before_limit: RatePlan | None = None


def confirmed_owner(owner, target, observation, clock):
    """A matching value alone is not proof after another client's write and undo."""
    if owner and getattr(target, "model", None) == "zxr":
        # Direct disables the master fader. This does not change clock identity.
        target = replace(target, volume=owner.target.volume, mute=owner.target.mute)
    if (owner and target and owner.target == target and observation and owner.observation == observation
            and clock and observation[1] == RatePlan(clock.forced_rate, clock.forced_quantum)):
        return owner
    return None


def effective_rate(mode, compatible):
    """SbAe9-SBC 0.25.0: exact choice, next rate up, or the maximum."""
    if not mode:
        return 0
    if mode in compatible:
        return mode
    up = [rate for rate in compatible if rate >= mode]
    return min(up) if up else max(compatible)


def quantum_for(rate, pick=0):
    """SbAe9-SBC 0.25.0's quantum floor for high rates."""
    return max(MINIMUM_QUANTUM.get(rate, 0), pick)


def quantum_allowed(clock, quantum):
    return (quantum == 0 or bool(quantum > 0 and quantum >= (clock.minimum_quantum or 0)
                                and (clock.maximum_quantum is None or quantum <= clock.maximum_quantum)))


def graph_clock(values):
    rate = values.get("clock.force-rate")
    quantum = values.get("clock.force-quantum")
    allowed = values.get("clock.allowed-rates")
    if type(rate) is not int or rate < 0 or type(quantum) is not int or quantum < 0:
        return None
    if not isinstance(allowed, str) or not re.fullmatch(r"\[\s*\d+(?:[\s,]+\d+)*\s*\]", allowed):
        return None
    frequencies = tuple(map(int, re.findall(r"\d+", allowed)))
    if all(frequencies):
        minimum, maximum = values.get("clock.min-quantum"), values.get("clock.max-quantum")
        nominal = values.get("clock.quantum")
        return GraphClock(rate, quantum, frequencies,
                          minimum if type(minimum) is int and minimum > 0 else None,
                          maximum if type(maximum) is int and maximum > 0 else None,
                          nominal if type(nominal) is int and nominal > 0 else None)
    return None


def card_slots(data):
    cards = data.get("rate_preferences")
    return cards if isinstance(cards, dict) else {}


def card_slot(cards, key):
    values = cards.get(key)
    return values if isinstance(values, dict) else {}


def for_card(data, key):
    values = card_slot(card_slots(data), key)
    rate = values.get("rate")
    quantum = values.get("quantum")
    return Preference(rate if type(rate) is int and rate >= 0 else None,
                      quantum if type(quantum) is int and quantum in QUANTA else 0,
                      values.get("restore_at_start") is True)


def last_fixed(data, key):
    value = card_slot(card_slots(data), key).get("last_fixed")
    return value if type(value) is int and value > 0 else None


def update_card(data, key, field, value):
    cards = card_slots(data)
    values = {**card_slot(cards, key), field: value}
    if field == "rate":
        if type(value) is int and value > 0:
            values["last_fixed"] = value
        elif value is None:
            values.pop("last_fixed", None)
    return {**data, "rate_preferences": {**cards, key: values}}


# Only allowed rates belong in pipewire.conf.d. Never persist force-* there.
FRAGMENT = ("# Open Blaster · ZxR\ncontext.properties = {\n"
            "    default.clock.allowed-rates = [ " + " ".join(map(str, ZXR_DIRECT)) + " ]\n}\n")


@dataclass(frozen=True)
class Policy:
    key: str
    preference: Preference
    scope: str
    allowed: tuple[int, ...]
    owned: bool
    revision: str
    conflict: bool = False
    pending_removal: bool = False


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def config_paths():
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not root.is_absolute() or any(os.environ.get(key) for key in
            ("PIPEWIRE_CONFIG_DIR", "PIPEWIRE_CONFIG_NAME", "PIPEWIRE_CONFIG_PREFIX")):
        raise OSError(tr("Custom PipeWire configuration unconfirmed."))
    return (root / "open-blaster/zxr-rates.json",
            root / "pipewire/pipewire.conf.d/90-openblaster-rates.conf")


def stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]


def configuration():
    # Observations run every 400 ms and inside audio transactions. Invalidate
    # on edits, additions, replacements and symlink target changes.
    _, fragment = config_paths()
    files = []
    for root in (Path("/usr/share/pipewire"), Path("/etc/pipewire"), fragment.parent.parent):
        for path in (root / "pipewire.conf", *sorted((root / "pipewire.conf.d").glob("*.conf"))):
            current = stamp(path.resolve())
            files.append((path, tuple(current) if current else None))
    return read_configuration(tuple(files))


@lru_cache(maxsize=1)
def read_configuration(_files):
    # PipeWire resolves the system/user search order and SPA-JSON syntax.
    try:
        result = subprocess.run(["pw-config", "-N", "-r", "-n", "pipewire.conf", "list", "context.properties"],
                                capture_output=True, text=True, timeout=2, check=True)
        sections = json.loads(result.stdout)
        values = {}
        for props in sections.values():
            if not isinstance(props, dict):
                raise ValueError
            values.update(props)
        allowed = values.get("default.clock.allowed-rates", [])
        if (not isinstance(allowed, list) or not all(type(r) is int and r > 0 for r in allowed)
                or ("default.clock.allowed-rates" in values and not allowed)):
            raise ValueError
        return tuple(allowed), digest(sections)
    except (ValueError, AttributeError, subprocess.SubprocessError) as error:
        raise OSError(tr("Could not read the PipeWire configuration.")) from error


def read_policy(key):
    path, fragment = config_paths()
    revision = stamp(path)
    if revision and (path.is_symlink() or not path.is_file()):
        raise OSError(tr("Preferences file unconfirmed."))
    data = json.loads(path.read_text(encoding="utf-8")) if revision else {}
    if not isinstance(data, dict) or not isinstance(data.get("rate_preferences", {}), dict):
        raise ValueError(tr("Unreadable preferences"))
    allowed, config = configuration()
    current = stamp(fragment)
    owned = bool(current and current == data.get("fragment") and not fragment.is_symlink()
                 and fragment.is_file() and fragment.read_text(encoding="utf-8") == FRAGMENT)
    pref = for_card(data, key)
    slot = card_slot(card_slots(data), key)
    scope = slot.get("scope", "")
    if (not isinstance(scope, str) or not pref.restore_at_start or type(slot.get("quantum")) is not int
            or slot.get("quantum") != pref.quantum or pref.rate not in (0, *ZXR_DIRECT)
            or slot.get("approval") != digest([key, pref.rate, pref.quantum, scope, config])):
        scope = ""
    if stamp(path) != revision or stamp(fragment) != current:
        raise OSError(tr("Configuration changed while reading it."))
    conflict = bool(current and not owned or owned and allowed != ZXR_DIRECT)
    return Policy(key, pref, scope, allowed, owned, digest([revision, data, current, config]),
                  conflict, owned and not card_slots(data)), data


def policy_for(key):
    return read_policy(key)[0]


def publish(path, text, *, create=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
            if create:
                os.link(temporary, path)  # Atomic, never replace an existing drop-in.
            else:
                temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def locked_policy(expected):
    path, _ = config_paths()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path.parent / ".zxr-rates.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        read_configuration.cache_clear()
        current, data = read_policy(expected.key)
        if current != expected:
            raise OSError(tr("Preferences or PipeWire configuration changed."))
        yield data


def commit_policy(expected, preference, scope):
    path, fragment = config_paths()
    key = expected.key
    with locked_policy(expected) as data:
        revision = stamp(path)
        cards = dict(card_slots(data))
        if preference.rate is None:
            cards.pop(key, None)
            remove = not cards and expected.owned
            data_stamp = data.get("fragment")
            # Keep the identity receipt even if unlink fails. A missing file
            # never matches it, and an external replacement gets a new stamp.
            publish(path, json.dumps(dict(data, rate_preferences=cards)))
            if remove and stamp(fragment) == data_stamp:
                fragment.unlink()
            return
        if expected.conflict or not preference.restore_at_start or not scope:
            raise OSError(tr("Persistent management unconfirmed."))
        created = None
        try:
            if not expected.allowed:
                publish(fragment, FRAGMENT, create=True)
                created = data["fragment"] = stamp(fragment)
            allowed, config = configuration()
            if (allowed != (expected.allowed or ZXR_DIRECT) or stamp(path) != revision
                    or (created and stamp(fragment) != created)):
                raise OSError(tr("Persistent PipeWire rate list unconfirmed."))
            cards[key] = dict(rate=preference.rate, quantum=preference.quantum, restore_at_start=True,
                              scope=scope, approval=digest([key, preference.rate, preference.quantum, scope, config]))
            publish(path, json.dumps(dict(data, rate_preferences=cards), indent=2))
        except OSError:
            if created and stamp(fragment) == created:
                fragment.unlink()
            raise
