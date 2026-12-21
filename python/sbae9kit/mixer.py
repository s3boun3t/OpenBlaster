# SPDX-License-Identifier: GPL-2.0-only
"""ALSA mixer controls (snd_ctl_*) via ctypes: read AND write.

Talks to the card's mixer controls directly, the same way alsamixer does,
including controls the kernel marks inactive (which `amixer contents` hides).
Also exposes the control device's poll fd so the UI can react to changes
made elsewhere (head-unit knob, alsamixer, the desktop volume slider).

This is the only kit module that can change the card. Listen-only apps
(SbAe9-AudioMon) never import it; read-only facts about the card are in
sbae9kit.ae9.
"""

from contextlib import contextmanager
import ctypes
import ctypes.util
from dataclasses import dataclass, field, replace
import errno
from functools import wraps
from threading import RLock

_lib = ctypes.CDLL(ctypes.util.find_library("asound") or "libasound.so.2")
_libc = ctypes.CDLL(None)
free_card_name = _libc.free
free_card_name.argtypes = [ctypes.c_void_p]
free_card_name.restype = None

_vp = ctypes.c_void_p
_P = ctypes.POINTER(ctypes.c_void_p)


def _sig(name, restype, *args):
    fn = getattr(_lib, name)
    fn.restype = restype
    fn.argtypes = list(args)
    return fn


snd_card_get_index = _sig("snd_card_get_index", ctypes.c_int, ctypes.c_char_p)
snd_card_next = _sig("snd_card_next", ctypes.c_int, ctypes.POINTER(ctypes.c_int))
snd_card_get_name = _sig("snd_card_get_name", ctypes.c_int, ctypes.c_int, _P)
snd_card_get_longname = _sig("snd_card_get_longname", ctypes.c_int, ctypes.c_int, _P)
snd_ctl_open = _sig("snd_ctl_open", ctypes.c_int, _P, ctypes.c_char_p, ctypes.c_int)
snd_ctl_close = _sig("snd_ctl_close", ctypes.c_int, _vp)
snd_ctl_card_info_malloc = _sig("snd_ctl_card_info_malloc", ctypes.c_int, _P)
snd_ctl_card_info_free = _sig("snd_ctl_card_info_free", None, _vp)
snd_ctl_card_info_get_card = _sig("snd_ctl_card_info_get_card", ctypes.c_int, _vp)
snd_ctl_card_info_get_id = _sig("snd_ctl_card_info_get_id", ctypes.c_char_p, _vp)
snd_ctl_card_info = _sig("snd_ctl_card_info", ctypes.c_int, _vp, _vp)
snd_ctl_nonblock = _sig("snd_ctl_nonblock", ctypes.c_int, _vp, ctypes.c_int)
snd_ctl_subscribe_events = _sig("snd_ctl_subscribe_events", ctypes.c_int, _vp, ctypes.c_int)
snd_ctl_poll_descriptors_count = _sig("snd_ctl_poll_descriptors_count", ctypes.c_int, _vp)

snd_ctl_elem_list_malloc = _sig("snd_ctl_elem_list_malloc", ctypes.c_int, _P)
snd_ctl_elem_list_free = _sig("snd_ctl_elem_list_free", None, _vp)
snd_ctl_elem_list = _sig("snd_ctl_elem_list", ctypes.c_int, _vp, _vp)
snd_ctl_elem_list_get_count = _sig("snd_ctl_elem_list_get_count", ctypes.c_uint, _vp)
snd_ctl_elem_list_get_used = _sig("snd_ctl_elem_list_get_used", ctypes.c_uint, _vp)
snd_ctl_elem_list_alloc_space = _sig("snd_ctl_elem_list_alloc_space", ctypes.c_int, _vp, ctypes.c_uint)
snd_ctl_elem_list_free_space = _sig("snd_ctl_elem_list_free_space", None, _vp)
snd_ctl_elem_list_get_numid = _sig("snd_ctl_elem_list_get_numid", ctypes.c_uint, _vp, ctypes.c_uint)
snd_ctl_elem_list_get_name = _sig("snd_ctl_elem_list_get_name", ctypes.c_char_p, _vp, ctypes.c_uint)
_IDENTITY_FIELDS = ("interface", "device", "subdevice", "index")
_list_identity = tuple(_sig("snd_ctl_elem_list_get_" + field, ctypes.c_uint, _vp, ctypes.c_uint)
                       for field in _IDENTITY_FIELDS)
_info_identity = tuple(_sig("snd_ctl_elem_info_get_" + field, ctypes.c_uint, _vp)
                       for field in _IDENTITY_FIELDS)
snd_ctl_elem_info_get_name = _sig("snd_ctl_elem_info_get_name", ctypes.c_char_p, _vp)
snd_ctl_elem_info_get_numid = _sig("snd_ctl_elem_info_get_numid", ctypes.c_uint, _vp)

snd_ctl_elem_id_malloc = _sig("snd_ctl_elem_id_malloc", ctypes.c_int, _P)
snd_ctl_elem_id_free = _sig("snd_ctl_elem_id_free", None, _vp)
snd_ctl_elem_id_set_numid = _sig("snd_ctl_elem_id_set_numid", None, _vp, ctypes.c_uint)

snd_ctl_elem_info_malloc = _sig("snd_ctl_elem_info_malloc", ctypes.c_int, _P)
snd_ctl_elem_info_free = _sig("snd_ctl_elem_info_free", None, _vp)
snd_ctl_elem_info_clear = _sig("snd_ctl_elem_info_clear", None, _vp)
snd_ctl_elem_info_set_id = _sig("snd_ctl_elem_info_set_id", None, _vp, _vp)
snd_ctl_elem_info = _sig("snd_ctl_elem_info", ctypes.c_int, _vp, _vp)
snd_ctl_elem_info_get_type = _sig("snd_ctl_elem_info_get_type", ctypes.c_int, _vp)
snd_ctl_elem_info_get_count = _sig("snd_ctl_elem_info_get_count", ctypes.c_uint, _vp)
snd_ctl_elem_info_get_id = _sig("snd_ctl_elem_info_get_id", None, _vp, _vp)
snd_ctl_elem_info_is_readable = _sig("snd_ctl_elem_info_is_readable", ctypes.c_int, _vp)
snd_ctl_elem_info_get_step = _sig("snd_ctl_elem_info_get_step", ctypes.c_long, _vp)
snd_ctl_elem_info_get_min = _sig("snd_ctl_elem_info_get_min", ctypes.c_long, _vp)
snd_ctl_elem_info_get_max = _sig("snd_ctl_elem_info_get_max", ctypes.c_long, _vp)
snd_ctl_elem_info_get_items = _sig("snd_ctl_elem_info_get_items", ctypes.c_uint, _vp)
snd_ctl_elem_info_set_item = _sig("snd_ctl_elem_info_set_item", None, _vp, ctypes.c_uint)
snd_ctl_elem_info_get_item_name = _sig("snd_ctl_elem_info_get_item_name", ctypes.c_char_p, _vp)
snd_ctl_elem_info_is_inactive = _sig("snd_ctl_elem_info_is_inactive", ctypes.c_int, _vp)
snd_ctl_elem_info_is_writable = _sig("snd_ctl_elem_info_is_writable", ctypes.c_int, _vp)

snd_ctl_elem_value_malloc = _sig("snd_ctl_elem_value_malloc", ctypes.c_int, _P)
snd_ctl_elem_value_free = _sig("snd_ctl_elem_value_free", None, _vp)
snd_ctl_elem_value_set_id = _sig("snd_ctl_elem_value_set_id", None, _vp, _vp)
snd_ctl_elem_read = _sig("snd_ctl_elem_read", ctypes.c_int, _vp, _vp)
snd_ctl_elem_write = _sig("snd_ctl_elem_write", ctypes.c_int, _vp, _vp)
snd_ctl_elem_value_get_boolean = _sig("snd_ctl_elem_value_get_boolean", ctypes.c_int, _vp, ctypes.c_uint)
snd_ctl_elem_value_get_integer = _sig("snd_ctl_elem_value_get_integer", ctypes.c_long, _vp, ctypes.c_uint)
snd_ctl_elem_value_get_enumerated = _sig("snd_ctl_elem_value_get_enumerated", ctypes.c_uint, _vp, ctypes.c_uint)
snd_ctl_elem_value_set_boolean = _sig("snd_ctl_elem_value_set_boolean", None, _vp, ctypes.c_uint, ctypes.c_long)
snd_ctl_elem_value_set_integer = _sig("snd_ctl_elem_value_set_integer", None, _vp, ctypes.c_uint, ctypes.c_long)
snd_ctl_elem_value_set_enumerated = _sig("snd_ctl_elem_value_set_enumerated", None, _vp, ctypes.c_uint, ctypes.c_uint)

# IEC958 (S/PDIF channel status) values: snd_aes_iec958_t is status[24],
# subcode[147], pad, dig_subframe[4] = 176 bytes; passed by pointer.
IEC958_SIZE = 176
snd_ctl_elem_value_get_iec958 = _sig("snd_ctl_elem_value_get_iec958", None, _vp, ctypes.c_char_p)
snd_ctl_elem_value_set_iec958 = _sig("snd_ctl_elem_value_set_iec958", None, _vp, ctypes.c_char_p)

snd_ctl_event_malloc = _sig("snd_ctl_event_malloc", ctypes.c_int, _P)
snd_ctl_event_free = _sig("snd_ctl_event_free", None, _vp)
snd_ctl_read = _sig("snd_ctl_read", ctypes.c_int, _vp, _vp)
snd_ctl_event_get_type = _sig("snd_ctl_event_get_type", ctypes.c_int, _vp)
snd_ctl_event_elem_get_numid = _sig("snd_ctl_event_elem_get_numid", ctypes.c_uint, _vp)
snd_ctl_event_elem_get_mask = _sig("snd_ctl_event_elem_get_mask", ctypes.c_uint, _vp)


class _PollFd(ctypes.Structure):
    _fields_ = [("fd", ctypes.c_int), ("events", ctypes.c_short), ("revents", ctypes.c_short)]


snd_ctl_poll_descriptors = _sig("snd_ctl_poll_descriptors", ctypes.c_int, _vp, ctypes.POINTER(_PollFd), ctypes.c_uint)

TYPE_BOOLEAN, TYPE_INTEGER, TYPE_ENUMERATED, TYPE_BYTES, TYPE_IEC958 = 1, 2, 3, 4, 5
EVENT_MASK_VALUE, EVENT_MASK_INFO, EVENT_MASK_ADD = 1, 2, 4
EVENT_MASK_REMOVE = 0xFFFFFFFF


class AlsaError(OSError):
    pass


class AlsaMemoryError(AlsaError, MemoryError):
    pass


class AlsaNoMemory(AlsaMemoryError):
    def __init__(self, what):
        super().__init__(errno.ENOMEM, f"out of memory: {what}")


class CardLost(AlsaError):
    """The control handle no longer resolves to a registered ALSA card."""

    def __init__(self, card_index, message=None):
        if message is None:  # Kit constructor, also accept local (errno, message).
            super().__init__(errno.ENODEV, f"hw:{card_index}: the card is gone")
        else:
            super().__init__(card_index, message)


def _error(code, operation):
    return AlsaNoMemory(operation) if code == -errno.ENOMEM else AlsaError(-code, operation)


def _alloc(fn):
    p = ctypes.c_void_p()
    result = fn(ctypes.byref(p))
    if result < 0:
        raise _error(result, "allocate ALSA object")
    if not p:
        raise _error(-errno.ENOMEM, "null ALSA allocation")
    return p


@contextmanager
def _releases(primary=None):
    """Run every registered release in reverse order, keeping the first error."""
    actions = []
    try:
        yield actions
    except BaseException as error:
        primary = error
        raise
    finally:
        failure = None
        for free, pointer in reversed(actions):
            try:
                free(pointer)
            except BaseException as error:
                if primary is None and failure is None:
                    failure = error
                else:
                    original = primary if primary is not None else failure
                    original.add_note(f"ALSA cleanup failed: {type(error).__name__}")
        if failure is not None:
            raise failure


def _with_handle(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            if self.lost:
                raise CardLost(errno.ENODEV, "ALSA card was disconnected")
            if self._closing or not self._h:
                raise AlsaError(errno.EBADF, "ALSA control device is closed")
            if self._busy:
                raise AlsaError(errno.EBUSY, "ALSA buffers are in use")
            self._busy = True
            primary = None
            try:
                return method(self, *args, **kwargs)
            except BaseException as error:
                primary = error
                if isinstance(error, AlsaError) and not isinstance(error, CardLost) and not self._closing:
                    self._confirm_loss(error)
                raise
            finally:
                self._busy = False
                if self._closing or self.lost:
                    self._close(primary)
    return call


IFACE_CARD, IFACE_HWDEP, IFACE_MIXER, IFACE_PCM = 0, 1, 2, 3
_SETTABLE = (TYPE_BOOLEAN, TYPE_INTEGER, TYPE_ENUMERATED)
_DEFAULT_WRITE = object()


@dataclass
class Control:
    numid: int
    name: str
    type: int = 0
    count: int = 1
    min: int = 0
    max: int = 1
    items: list = field(default_factory=list)
    inactive: bool = False
    writable: bool = True
    iface: int = IFACE_MIXER
    device: int = 0
    subdevice: int = 0
    index: int = 0
    readable: bool = True
    step: int = 0

    @property
    def identity(self):
        return self.numid, self.name, self.iface, self.device, self.subdevice, self.index


def by_name(controls):
    """Only unambiguous names, in numid order."""
    unique = {}
    for c in sorted(controls, key=lambda c: c.numid):
        unique[c.name] = None if c.name in unique else c
    return {name: c for name, c in unique.items() if c is not None}


def resolve(controls, by_numid, key):
    """A number alone cannot identify a control across scans or handles."""
    if isinstance(key, Control):
        if by_numid.get(key.numid) is not key:
            raise AlsaError(errno.ESTALE, f"ALSA control reference expired: {key.name}")
        return key
    c = controls.get(key) if isinstance(key, str) else None
    if c is None or by_numid.get(c.numid) is not c:
        raise AlsaError(errno.EINVAL, f"Missing or ambiguous ALSA control: {key}")
    return c


def read_channel(c, value):
    """Reject incoherent readbacks before any conversion or modification."""
    if c.type == TYPE_BOOLEAN and type(value) in (bool, int) and value in (0, 1):
        return bool(value)
    if type(value) is int:
        if c.type == TYPE_ENUMERATED and 0 <= value < len(c.items):
            return value
        if (c.type == TYPE_INTEGER and c.min <= value <= c.max
                and c.step >= 0 and not (value - c.min) % (c.step or 1)):
            return value
    raise AlsaError(errno.EINVAL, f"Invalid ALSA channel value: {c.name}")


def channel_values(c, value):
    """Validate the entire command before touching any channel."""
    if c.type not in _SETTABLE or not 1 <= c.count <= 128:
        raise AlsaError(errno.EINVAL, "Expected a scalar ALSA control")
    if c.inactive or not c.readable or not c.writable:
        raise AlsaError(errno.EACCES, f"ALSA control unavailable: {c.name}")
    if c.type == TYPE_INTEGER:
        values = value if type(value) is tuple else (value,) * c.count
        if (len(values) != c.count or c.step < 0 or any(
                type(v) is not int or not c.min <= v <= c.max or (v - c.min) % (c.step or 1)
                for v in values)):
            raise ValueError(f"{c.name}: invalid channel values")
        return values
    if c.type == TYPE_ENUMERATED:
        if isinstance(value, str) and c.items.count(value) == 1:
            value = c.items.index(value)
        if type(value) is not int or not 0 <= value < len(c.items):
            raise ValueError(f"{c.name}: invalid enumerated item")
    elif type(value) not in (int, bool) or value not in (0, 1):
        raise ValueError(f"{c.name}: invalid boolean")
    return (value,) * c.count


def find_card(*hints):
    """Return the card index whose id/name matches one of the hints."""
    for h in hints:
        idx = snd_card_get_index(h.encode())
        if idx >= 0:
            return idx
        if idx == -errno.ENOMEM:
            raise _error(idx, "find ALSA card index")
    card = ctypes.c_int(-1)
    while True:
        result = snd_card_next(ctypes.byref(card))
        if result == -errno.ENOMEM:
            raise _error(result, "enumerate ALSA cards")
        if result != 0 or card.value < 0:
            break
        text = card_longname(card.value)
        if text and any(h.lower() in text.lower() for h in hints):
            return card.value
    return -1


def card_longname(index):
    name = ctypes.c_void_p()
    result = snd_card_get_longname(index, ctypes.byref(name))
    if result < 0:
        if result == -errno.ENOMEM:
            raise _error(result, "read ALSA card name")
        return ""
    if not name:
        return ""
    with _releases() as releases:
        releases.append((free_card_name, name))
        return ctypes.string_at(name).decode(errors="replace")


class Mixer:
    """One serialized control device. Call close() even on exceptions.

    close waits for other threads. Inside a synchronous write callback it
    defers disposal until return. Borrowed pointers must not escape, and
    callbacks must not wait on another user of this mixer. Nested native
    calls fail with EBUSY except the single write_prepared handoff.
    After close only cached metadata (has, named,
    controls, by_numid) remains usable. Native operations raise EBADF or
    CardLost after confirmed removal. No implicit reopen.
    """

    def __init__(self, card_index):
        self.card_index = card_index
        self._lock = RLock()
        self.lost = self._busy = self._closing = self._nonblocking = False
        self._h = ctypes.c_void_p()
        self._id = self._info = self._val = self._ev = None
        self._pending = None
        self.controls = {}   # name -> Control
        self.by_numid = {}   # numid -> Control
        handle = ctypes.c_void_p()
        err = snd_ctl_open(ctypes.byref(handle), f"hw:{card_index}".encode(), 0)
        if err < 0:
            raise _error(err, f"cannot open hw:{card_index}")
        if not handle:
            raise _error(-errno.ENOMEM, "null ALSA handle")
        self._h = handle
        try:
            self._id = _alloc(snd_ctl_elem_id_malloc)
            self._info = _alloc(snd_ctl_elem_info_malloc)
            self._val = _alloc(snd_ctl_elem_value_malloc)
            self._ev = _alloc(snd_ctl_event_malloc)
            self.rescan()
        except BaseException as error:
            self._close(error)
            raise

    def close(self):
        with self._lock:
            self._closing = True
            if not self._busy:
                self._close()

    def _close(self, primary=None):
        with _releases(primary) as releases:
            for attr, free in (("_h", snd_ctl_close), ("_id", snd_ctl_elem_id_free),
                               ("_info", snd_ctl_elem_info_free), ("_val", snd_ctl_elem_value_free),
                               ("_ev", snd_ctl_event_free)):
                if pointer := getattr(self, attr):
                    releases.append((free, pointer))
                    setattr(self, attr, None)

    def _confirm_loss(self, error):
        removal = (errno.ENODEV, errno.ENXIO, errno.ENOENT, errno.EBADF, errno.EBADFD)
        if error.errno not in (*removal, errno.EIO, errno.EPIPE):
            return
        try:
            info = _alloc(snd_ctl_card_info_malloc)
        except AlsaError:
            return  # The underlying error still applies, with loss unconfirmed.
        with _releases(error) as releases:
            releases.append((snd_ctl_card_info_free, info))
            status = snd_ctl_card_info(self._h, info)
        if -status in removal:
            self.lost = True
            raise CardLost(-status, "ALSA card was disconnected") from error

    # --- enumeration -----------------------------------------------------
    @_with_handle
    def rescan(self):
        self._scanned = False
        with _releases() as releases:
            lst = _alloc(snd_ctl_elem_list_malloc)
            releases.append((snd_ctl_elem_list_free, lst))
            if (err := snd_ctl_elem_list(self._h, lst)) < 0:
                raise _error(err, "cannot count ALSA controls")
            n = snd_ctl_elem_list_get_count(lst)
            if n:
                if (err := snd_ctl_elem_list_alloc_space(lst, n)) < 0:
                    raise _error(err, "cannot allocate ALSA control list")
                releases.append((snd_ctl_elem_list_free_space, lst))
                if (err := snd_ctl_elem_list(self._h, lst)) < 0:
                    raise _error(err, "cannot list ALSA controls")
            used = snd_ctl_elem_list_get_used(lst)
            if used != n or snd_ctl_elem_list_get_count(lst) != n:
                raise AlsaError(errno.ESTALE, "ALSA control list changed during scan")
            found = {}
            for i in range(used):
                numid = snd_ctl_elem_list_get_numid(lst, i)
                if not numid or numid in found:
                    raise AlsaError(errno.ESTALE, "Invalid ALSA control number")
                name = snd_ctl_elem_list_get_name(lst, i).decode(errors="surrogateescape")
                iface, device, subdevice, index = (get(lst, i) for get in _list_identity)
                c = Control(numid, name, iface=iface, device=device, subdevice=subdevice, index=index)
                self._load_info(c)
                found[numid] = c
            controls = by_name(found.values())
            # As in the Kit, preserve held dictionaries, never old Control references.
            self.by_numid.clear()
            self.by_numid.update(found)
            self.controls.clear()
            self.controls.update(controls)
        self._scanned = True

    def _read_info(self, c, item=0):
        # A driver may leave unused members of the type union untouched.
        # Start each request with a clean info buffer, including the integer step.
        snd_ctl_elem_info_clear(self._info)
        snd_ctl_elem_id_set_numid(self._id, c.numid)
        snd_ctl_elem_info_set_id(self._info, self._id)
        snd_ctl_elem_info_set_item(self._info, item)
        if (error := snd_ctl_elem_info(self._h, self._info)) < 0:
            raise _error(error, f"read ALSA metadata for {c.name}")
        identity = (snd_ctl_elem_info_get_numid(self._info),
                    snd_ctl_elem_info_get_name(self._info).decode(errors="surrogateescape"),
                    *(get(self._info) for get in _info_identity))
        if identity != c.identity:
            raise AlsaError(errno.ESTALE, f"ALSA control identity changed: {c.name}")

    def _items(self, c):
        count = snd_ctl_elem_info_get_items(self._info)
        items = []
        for k in range(count):
            if k:
                self._read_info(c, k)
                if (snd_ctl_elem_info_get_type(self._info) != TYPE_ENUMERATED
                        or snd_ctl_elem_info_get_items(self._info) != count
                        or snd_ctl_elem_info_get_count(self._info) != c.count
                        or bool(snd_ctl_elem_info_is_inactive(self._info)) != c.inactive
                        or bool(snd_ctl_elem_info_is_readable(self._info)) != c.readable
                        or bool(snd_ctl_elem_info_is_writable(self._info)) != c.writable):
                    raise AlsaError(errno.ESTALE, f"ALSA enumeration changed: {c.name}")
            items.append(snd_ctl_elem_info_get_item_name(self._info).decode(errors="surrogateescape"))
        return items

    def _load_info(self, c):
        try:
            self._read_info(c)
            c.type = snd_ctl_elem_info_get_type(self._info)
            c.count = snd_ctl_elem_info_get_count(self._info)
            c.inactive = bool(snd_ctl_elem_info_is_inactive(self._info))
            c.readable = bool(snd_ctl_elem_info_is_readable(self._info))
            c.writable = bool(snd_ctl_elem_info_is_writable(self._info))
            if c.type == TYPE_INTEGER:
                c.min = snd_ctl_elem_info_get_min(self._info)
                c.max = snd_ctl_elem_info_get_max(self._info)
                c.step = snd_ctl_elem_info_get_step(self._info)
            elif c.type == TYPE_BOOLEAN:
                c.min, c.max = 0, 1
            elif c.type == TYPE_ENUMERATED:
                c.items = self._items(c)
                c.min, c.max = 0, max(0, len(c.items) - 1)
        except AlsaError as error:
            if error.errno in (errno.ESTALE, errno.ENOMEM):
                raise
            self._confirm_loss(error)
            c.readable = c.writable = False
            return False
        return True

    @_with_handle
    def refresh_info(self, numid):
        c = self.by_numid.get(numid)
        if c:
            previous = c
            c = replace(c, items=[])
            try:
                loaded = self._load_info(c)
            finally:
                previous.readable = previous.writable = False
            if not loaded:
                return None
            self.by_numid[numid] = c
            if c.name in self.controls:
                self.controls[c.name] = c
        return c

    def has(self, name, **identity):
        if identity:
            return len(self.named(name, **identity)) == 1
        try:
            resolve(self.controls, self.by_numid, name)
            return True
        except AlsaError:
            return False

    def named(self, name, *, iface=None, device=None, subdevice=None, index=None):
        """Return all matching controls in ALSA numid order. No native calls."""
        expected = (iface, device, subdevice, index)
        return tuple(sorted((c for c in self.by_numid.values() if c.name == name and all(
            want is None or want == have for want, have in zip(expected, c.identity[2:])
        )), key=lambda c: c.numid))

    # --- values ------------------------------------------------------------
    def _prep(self, name, *, writing=False):
        if self._closing:
            raise AlsaError(errno.EBADF, "ALSA control device is closed")
        if not self._scanned:
            raise AlsaError(errno.ESTALE, "ALSA control scan incomplete")
        c = resolve(self.controls, self.by_numid, name)
        self._read_info(c)
        if (snd_ctl_elem_info_get_type(self._info), snd_ctl_elem_info_get_count(self._info)) != (c.type, c.count):
            raise AlsaError(errno.ESTALE, f"ALSA control format changed: {c.name}")
        if not c.readable or not snd_ctl_elem_info_is_readable(self._info):
            raise AlsaError(errno.EACCES, f"Unreadable ALSA control: {c.name}")
        if not 1 <= c.count <= 128 or c.type == TYPE_IEC958 and c.count != 1:
            raise AlsaError(errno.EINVAL, f"Invalid ALSA channel count: {c.name}")
        if writing and (c.inactive or not c.writable or snd_ctl_elem_info_is_inactive(self._info)
                        or not snd_ctl_elem_info_is_writable(self._info)):
            raise AlsaError(errno.EACCES, f"ALSA control unavailable for writing: {c.name}")
        if c.type == TYPE_INTEGER and (snd_ctl_elem_info_get_min(self._info),
                                      snd_ctl_elem_info_get_max(self._info),
                                      snd_ctl_elem_info_get_step(self._info)) != (c.min, c.max, c.step):
            raise AlsaError(errno.ESTALE, f"ALSA integer range changed: {c.name}")
        if c.type == TYPE_ENUMERATED and (not c.items or self._items(c) != c.items):
            raise AlsaError(errno.ESTALE, f"ALSA enumeration changed: {c.name}")
        # Address the ioctl by the verified tuple, never a recycled numid.
        snd_ctl_elem_info_get_id(self._info, self._id)
        snd_ctl_elem_id_set_numid(self._id, 0)
        snd_ctl_elem_value_set_id(self._val, self._id)
        return c

    @_with_handle
    def get(self, name, *, channels=False):
        """Value of channel 0, or all channels from the same ALSA read."""
        c = self._prep(name)
        return self._read_channels(c, channels)

    def _read_channels(self, c, channels):
        if c.type == TYPE_BOOLEAN:
            getter = snd_ctl_elem_value_get_boolean
        elif c.type == TYPE_ENUMERATED:
            getter = snd_ctl_elem_value_get_enumerated
        elif c.type == TYPE_INTEGER:
            getter = snd_ctl_elem_value_get_integer
        else:
            raise AlsaError(errno.EINVAL, "Unsupported ALSA scalar type")
        self._read_value(c.name)
        if channels:
            return tuple(read_channel(c, getter(self._val, i)) for i in range(c.count))
        return read_channel(c, getter(self._val, 0))

    def _read_value(self, name):
        if (error := snd_ctl_elem_read(self._h, self._val)) < 0:
            raise _error(error, f"read {name}")

    @_with_handle
    def get_iec958(self, name):
        """The 24 channel-status bytes (AES0..AES23) of an IEC958 control."""
        if self._prep(name).type != TYPE_IEC958:
            raise AlsaError(errno.EINVAL, "Expected an IEC958 control")
        self._read_value(name)
        buf = ctypes.create_string_buffer(IEC958_SIZE)
        snd_ctl_elem_value_get_iec958(self._val, buf)
        return buf.raw[:24]

    @_with_handle
    def set_iec958(self, name, status):
        """Write an IEC958 control's channel-status bytes (the rest is kept)."""
        control = self._prep(name, writing=True)
        if control.type != TYPE_IEC958 or control.inactive or not control.writable:
            raise AlsaError(errno.EINVAL, "Expected a writable IEC958 control")
        if not isinstance(status, (bytes, bytearray)) or not 1 <= len(status) <= 24:
            raise ValueError("Invalid IEC958 status")
        status = bytes(status)
        self._read_value(name)
        buf = ctypes.create_string_buffer(IEC958_SIZE)
        snd_ctl_elem_value_get_iec958(self._val, buf)
        ctypes.memmove(buf, status, len(status))
        snd_ctl_elem_value_set_iec958(self._val, buf)
        self._prep(control, writing=True)
        err = snd_ctl_elem_write(self._h, self._val)
        if err < 0:
            raise _error(err, f"write {name}")

    def _check_card(self, index, card_id):
        with _releases() as releases:
            info = _alloc(snd_ctl_card_info_malloc)
            releases.append((snd_ctl_card_info_free, info))
            if (err := snd_ctl_card_info(self._h, info)) < 0:
                raise _error(err, "verify open ALSA card")
            if snd_ctl_card_info_get_card(info) != index or snd_ctl_card_info_get_id(info) != card_id.encode():
                raise AlsaError(errno.ESTALE, "Open ALSA card changed")

    @_with_handle
    def verify_card(self, index, card_id):
        """Reconfirm the identity of a persistent read-only observer."""
        self._check_card(index, card_id)

    def write_prepared(self, ctl, element, *, card, admit):
        """One synchronous send inside set's callback, after external guards."""
        with self._lock:
            if self._closing or not self._pending or ctl is not self._h or element is not self._val:
                raise AlsaError(errno.ESTALE, "No matching prepared ALSA write")
            (control, prepared), self._pending = self._pending, None
            if control != prepared:
                raise AlsaError(errno.ESTALE, "Prepared ALSA control changed")
            self._check_card(*card)
            self._prep(control, writing=True)
            admit()
            if self._closing:
                raise AlsaError(errno.EBADF, "ALSA control device is closed")
            return snd_ctl_elem_write(ctl, element)

    @_with_handle
    def set(self, name, value, *, write=_DEFAULT_WRITE):
        """Set a scalar on all channels or an integer value per channel."""
        c = self._prep(name, writing=True)
        if write is _DEFAULT_WRITE:
            write = snd_ctl_elem_write
        if not callable(write):
            raise ValueError("Expected a synchronous ALSA writer")
        values = channel_values(c, value)
        self._read_channels(c, True)
        for ch, value in enumerate(values):
            if c.type == TYPE_BOOLEAN:
                snd_ctl_elem_value_set_boolean(self._val, ch, 1 if value else 0)
            elif c.type == TYPE_ENUMERATED:
                snd_ctl_elem_value_set_enumerated(self._val, ch, value)
            else:
                snd_ctl_elem_value_set_integer(self._val, ch, value)
        self._prep(c, writing=True)
        self._pending = c, replace(c, items=c.items.copy())
        try:
            err = write(self._h, self._val)
        finally:
            self._pending = None
        if err < 0:
            raise _error(err, f"write {c.name}")

    # --- events --------------------------------------------------------------
    @_with_handle
    def subscribe(self):
        """Enable change events; returns the fd to watch for reads."""
        for operation in (snd_ctl_nonblock, snd_ctl_subscribe_events):
            if (error := operation(self._h, 1)) < 0:
                raise _error(error, "subscribe to ALSA events")
        n = snd_ctl_poll_descriptors_count(self._h)
        if n <= 0:
            raise _error(n or -errno.ENODEV, "find ALSA event descriptors")
        pfds = (_PollFd * n)()
        pfds[0].fd = -1  # distinguish an untouched slot from a real fd 0
        if (count := snd_ctl_poll_descriptors(self._h, pfds, n)) <= 0:
            raise _error(count or -errno.ENODEV, "read ALSA event descriptors")
        if count > n or pfds[0].fd < 0:
            raise AlsaError(errno.EINVAL, "invalid ALSA event descriptor")
        self._nonblocking = True
        return pfds[0].fd  # borrowed until close, including valid fd 0

    @_with_handle
    def read_events(self, *, limit=None):
        """Return (numid, mask) pairs. On interruption return the batch
        already read, or raise EINTR so the caller can yield before retrying.
        """
        if not self._nonblocking:
            if (error := snd_ctl_nonblock(self._h, 1)) < 0:
                raise _error(error, "enable nonblocking ALSA reads")
            self._nonblocking = True
        out = []
        received = 0
        while limit is None or received < limit:
            r = snd_ctl_read(self._h, self._ev)
            if r in (0, -errno.EAGAIN):
                break
            if r < 0:
                error = _error(r, "read ALSA events")
                if out:
                    try:
                        self._confirm_loss(error)
                    except CardLost:
                        pass  # The next operation reports the already recorded loss.
                    return out
                raise error
            received += 1
            if snd_ctl_event_get_type(self._ev) == 0:  # SND_CTL_EVENT_ELEM
                out.append((snd_ctl_event_elem_get_numid(self._ev),
                            snd_ctl_event_elem_get_mask(self._ev)))
        return out
