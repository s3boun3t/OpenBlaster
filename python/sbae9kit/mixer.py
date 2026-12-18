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
snd_ctl_elem_info_set_id = _sig("snd_ctl_elem_info_set_id", None, _vp, _vp)
snd_ctl_elem_info = _sig("snd_ctl_elem_info", ctypes.c_int, _vp, _vp)
snd_ctl_elem_info_get_type = _sig("snd_ctl_elem_info_get_type", ctypes.c_int, _vp)
snd_ctl_elem_info_get_count = _sig("snd_ctl_elem_info_get_count", ctypes.c_uint, _vp)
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


class CardLost(AlsaError):
    """The control handle no longer resolves to a registered ALSA card."""


def _error(code, operation):
    error = AlsaMemoryError if code == -errno.ENOMEM else AlsaError
    return error(-code, operation)


def _alloc(fn):
    p = ctypes.c_void_p()
    result = fn(ctypes.byref(p))
    if result < 0:
        raise _error(result, "allocate ALSA object")
    return p


def _with_handle(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            if self.lost:
                raise CardLost(errno.ENODEV, "ALSA card was disconnected")
            if not self._h:
                raise AlsaError(errno.EBADF, "ALSA control device is closed")
            try:
                return method(self, *args, **kwargs)
            except CardLost:
                raise
            except AlsaError as error:
                self._confirm_loss(error)
                raise
    return call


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
    iface: int = 0
    device: int = 0
    subdevice: int = 0
    index: int = 0

    @property
    def identity(self):
        return self.numid, self.name, self.iface, self.device, self.subdevice, self.index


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
    try:
        return ctypes.string_at(name).decode(errors="replace")
    finally:
        free_card_name(name)


class Mixer:
    """An open control device for one card."""

    def __init__(self, card_index):
        self.card_index = card_index
        self._lock = RLock()
        self.lost = False
        self._h = ctypes.c_void_p()
        self._id = self._info = self._val = self._ev = None
        self.controls = {}   # name -> Control
        self.by_numid = {}   # numid -> Control
        err = snd_ctl_open(ctypes.byref(self._h), f"hw:{card_index}".encode(), 0)
        if err < 0:
            raise _error(err, f"cannot open hw:{card_index}")
        try:
            self._id = _alloc(snd_ctl_elem_id_malloc)
            self._info = _alloc(snd_ctl_elem_info_malloc)
            self._val = _alloc(snd_ctl_elem_value_malloc)
            self._ev = _alloc(snd_ctl_event_malloc)
            self.rescan()
        except BaseException:
            self.close()
            raise

    def close(self):
        with self._lock:
            self._close()

    def _close(self):
        for attr, free in (("_ev", snd_ctl_event_free), ("_val", snd_ctl_elem_value_free),
                           ("_info", snd_ctl_elem_info_free), ("_id", snd_ctl_elem_id_free)):
            if pointer := getattr(self, attr):
                setattr(self, attr, None)
                free(pointer)
        if self._h:
            handle, self._h = self._h, ctypes.c_void_p()
            snd_ctl_close(handle)

    def _confirm_loss(self, error):
        removal = (errno.ENODEV, errno.ENXIO, errno.ENOENT, errno.EBADF, errno.EBADFD)
        if error.errno not in (*removal, errno.EIO, errno.EPIPE):
            return
        try:
            info = _alloc(snd_ctl_card_info_malloc)
        except AlsaError:
            return  # The underlying error still applies, with loss unconfirmed.
        try:
            status = snd_ctl_card_info(self._h, info)
        finally:
            snd_ctl_card_info_free(info)
        if -status in removal:
            self.lost = True
            self._close()
            raise CardLost(-status, "ALSA card was disconnected") from error

    # --- enumeration -----------------------------------------------------
    @_with_handle
    def rescan(self):
        lst = _alloc(snd_ctl_elem_list_malloc)
        space = False
        try:
            if (err := snd_ctl_elem_list(self._h, lst)) < 0:
                raise _error(err, "cannot count ALSA controls")
            n = snd_ctl_elem_list_get_count(lst)
            if n:
                if (err := snd_ctl_elem_list_alloc_space(lst, n)) < 0:
                    raise _error(err, "cannot allocate ALSA control list")
                space = True
                if (err := snd_ctl_elem_list(self._h, lst)) < 0:
                    raise _error(err, "cannot list ALSA controls")
            controls = {}
            ambiguous = set()
            by_numid = {}
            for i in range(snd_ctl_elem_list_get_used(lst)):
                numid = snd_ctl_elem_list_get_numid(lst, i)
                name = snd_ctl_elem_list_get_name(lst, i).decode(errors="replace")
                iface, device, subdevice, index = (get(lst, i) for get in _list_identity)
                c = Control(numid, name, iface=iface, device=device, subdevice=subdevice, index=index)
                self._load_info(c)
                if name in controls:
                    ambiguous.add(name)
                controls[name] = c
                by_numid[numid] = c
            self.controls = {name: control for name, control in controls.items() if name not in ambiguous}
            self.by_numid = by_numid
        finally:
            if space:
                snd_ctl_elem_list_free_space(lst)
            snd_ctl_elem_list_free(lst)

    def _read_info(self, c):
        snd_ctl_elem_id_set_numid(self._id, c.numid)
        snd_ctl_elem_info_set_id(self._info, self._id)
        if (error := snd_ctl_elem_info(self._h, self._info)) < 0:
            raise _error(error, f"read ALSA metadata for {c.name}")
        identity = (snd_ctl_elem_info_get_numid(self._info),
                    snd_ctl_elem_info_get_name(self._info).decode(errors="replace"),
                    *(get(self._info) for get in _info_identity))
        if identity != c.identity:
            raise AlsaError(errno.ESTALE, f"ALSA control identity changed: {c.name}")

    def _load_info(self, c):
        try:
            self._read_info(c)
        except AlsaError as error:
            if error.errno in (errno.ESTALE, errno.ENOMEM):
                raise
            self._confirm_loss(error)
            c.writable = False
            return False
        c.type = snd_ctl_elem_info_get_type(self._info)
        c.count = snd_ctl_elem_info_get_count(self._info)
        c.inactive = bool(snd_ctl_elem_info_is_inactive(self._info))
        c.writable = bool(snd_ctl_elem_info_is_writable(self._info))
        if c.type == TYPE_INTEGER:
            c.min = snd_ctl_elem_info_get_min(self._info)
            c.max = snd_ctl_elem_info_get_max(self._info)
        elif c.type == TYPE_BOOLEAN:
            c.min, c.max = 0, 1
        elif c.type == TYPE_ENUMERATED:
            items = []
            for k in range(snd_ctl_elem_info_get_items(self._info)):
                snd_ctl_elem_info_set_item(self._info, k)
                if (error := snd_ctl_elem_info(self._h, self._info)) < 0:
                    if error == -errno.ENOMEM:
                        raise _error(error, f"read ALSA enumeration for {c.name}")
                    self._confirm_loss(_error(error, f"read ALSA enumeration for {c.name}"))
                    c.writable = False
                    return False
                items.append(snd_ctl_elem_info_get_item_name(self._info).decode(errors="replace"))
            c.items = items
            c.min, c.max = 0, max(0, len(items) - 1)
        return True

    @_with_handle
    def refresh_info(self, numid):
        c = self.by_numid.get(numid)
        if c:
            c = replace(c, items=[])
            if not self._load_info(c):
                return None
            self.by_numid[numid] = c
            if c.name in self.controls:
                self.controls[c.name] = c
        return c

    def has(self, name, **identity):
        return len(self.named(name, **identity)) == 1 if identity else name in self.controls

    def named(self, name, *, iface=None, device=None, subdevice=None, index=None):
        """Return all matching controls in ALSA numid order. No native calls."""
        expected = (iface, device, subdevice, index)
        return tuple(sorted((c for c in self.by_numid.values() if c.name == name and all(
            want is None or want == have for want, have in zip(expected, c.identity[2:])
        )), key=lambda c: c.numid))

    # --- values ------------------------------------------------------------
    def _prep(self, name, *, writing=False):
        if isinstance(name, Control):
            c = self.by_numid.get(name.numid)
            if c is None or c.identity != name.identity:
                raise AlsaError(errno.ESTALE, f"ALSA control reference expired: {name.name}")
        else:
            c = self.controls.get(name)
            if c is None:
                reason = "Ambiguous" if self.named(name) else "Missing"
                raise AlsaError(errno.EINVAL, f"{reason} ALSA control: {name}")
        self._read_info(c)
        if (snd_ctl_elem_info_get_type(self._info), snd_ctl_elem_info_get_count(self._info)) != (c.type, c.count):
            raise AlsaError(errno.ESTALE, f"ALSA control format changed: {c.name}")
        if writing and (snd_ctl_elem_info_is_inactive(self._info) or not snd_ctl_elem_info_is_writable(self._info)):
            raise AlsaError(errno.EACCES, f"ALSA control unavailable for writing: {c.name}")
        if writing and c.type == TYPE_INTEGER and (snd_ctl_elem_info_get_min(self._info),
                                                    snd_ctl_elem_info_get_max(self._info)) != (c.min, c.max):
            raise AlsaError(errno.ESTALE, f"ALSA integer range changed: {c.name}")
        snd_ctl_elem_value_set_id(self._val, self._id)
        return c

    @_with_handle
    def get(self, name, *, channels=False):
        """Value of channel 0, or all channels from the same ALSA read."""
        c = self._prep(name)
        if c.type == TYPE_BOOLEAN:
            getter, convert = snd_ctl_elem_value_get_boolean, bool
        elif c.type == TYPE_ENUMERATED:
            getter, convert = snd_ctl_elem_value_get_enumerated, int
        elif c.type == TYPE_INTEGER:
            getter, convert = snd_ctl_elem_value_get_integer, int
        else:
            raise AlsaError(errno.EINVAL, "Unsupported ALSA scalar type")
        self._read_value(name)
        if channels:
            return tuple(convert(getter(self._val, index)) for index in range(c.count))
        return convert(getter(self._val, 0))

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
        self._read_value(name)
        buf = ctypes.create_string_buffer(IEC958_SIZE)
        snd_ctl_elem_value_get_iec958(self._val, buf)
        status = bytes(status)[:24]
        ctypes.memmove(buf, status, len(status))
        snd_ctl_elem_value_set_iec958(self._val, buf)
        err = snd_ctl_elem_write(self._h, self._val)
        if err < 0:
            raise _error(err, f"write {name}")

    @_with_handle
    def set(self, name, value, *, write=snd_ctl_elem_write):
        """Set a scalar on all channels or an integer value per channel."""
        c = self._prep(name, writing=True)
        if (c.type not in (TYPE_BOOLEAN, TYPE_INTEGER, TYPE_ENUMERATED) or c.count < 1
                or c.inactive or not c.writable):
            raise AlsaError(errno.EINVAL, "Expected a writable scalar ALSA control")
        values = (value,) * max(1, c.count)
        if isinstance(value, tuple):
            if (c.type != TYPE_INTEGER or len(value) != c.count
                    or any(type(v) is not int or not c.min <= v <= c.max for v in value)):
                raise ValueError(f"{name}: invalid channel values")
            values = value
        if c.type == TYPE_ENUMERATED and isinstance(value, str):
            values = (c.items.index(value),) * len(values)
        if c.type == TYPE_ENUMERATED and any(type(v) is not int or not 0 <= v < len(c.items) for v in values):
            raise ValueError(f"{name}: invalid enumerated item")
        if c.type == TYPE_BOOLEAN and any(type(v) not in (int, bool) or v not in (0, 1) for v in values):
            raise ValueError(f"{name}: invalid boolean")
        self._read_value(name)
        for ch, value in enumerate(values):
            if c.type == TYPE_BOOLEAN:
                snd_ctl_elem_value_set_boolean(self._val, ch, 1 if value else 0)
            elif c.type == TYPE_ENUMERATED:
                snd_ctl_elem_value_set_enumerated(self._val, ch, int(value))
            else:
                v = max(c.min, min(c.max, int(round(value))))
                snd_ctl_elem_value_set_integer(self._val, ch, v)
        err = write(self._h, self._val)
        if err < 0:
            raise _error(err, f"write {name}")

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
        if (count := snd_ctl_poll_descriptors(self._h, pfds, n)) <= 0:
            raise _error(count or -errno.ENODEV, "read ALSA event descriptors")
        return pfds[0].fd

    @_with_handle
    def read_events(self):
        """Drain pending events: list of (numid, mask)."""
        out = []
        while True:
            r = snd_ctl_read(self._h, self._ev)
            if r in (0, -errno.EAGAIN):
                break
            if r == -errno.EINTR:
                continue
            if r < 0:
                error = _error(r, "read ALSA events")
                if out:
                    try:
                        self._confirm_loss(error)
                    except CardLost:
                        pass  # The next operation reports the already recorded loss.
                    return out
                raise error
            if snd_ctl_event_get_type(self._ev) == 0:  # SND_CTL_EVENT_ELEM
                out.append((snd_ctl_event_elem_get_numid(self._ev),
                            snd_ctl_event_elem_get_mask(self._ev)))
        return out
