# SPDX-License-Identifier: GPL-2.0-only
"""Bind a write to the same PipeWire connection as its observation."""
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes as C
import errno
from enum import IntEnum
from itertools import count
import logging
from pathlib import Path
import socket
import stat
from threading import Event, Lock

from rate_preferences import RatePlan

from i18n import gettext_text as tr
from cards import ae9 as ae9_card
from audio_observer import AudioObserver
LOG = logging.getLogger("open_blaster.writer")
CURRENT = ContextVar("audio_writer", default=None)
GENERATIONS = count(1)


class Operation(IntEnum):
    ROUTE = 0
    PROFILE = 1
    VOLUME = 2
    MUTE = 3
    SOFT_MUTE = 4
    OPTICAL_GAIN = 5
    SET_DEFAULT = 6
    OPTICAL_MUTE = 7
    AE9_ROUTE = 8
    AE9_PROFILE = 9
    AE9_SOURCE = 10


class WriteRefused(OSError):
    pass


def load_transport():
    lib = C.CDLL(str(Path(__file__).with_name("pipewire_writer.so")))
    ptr, integer, u32, u64 = C.c_void_p, C.c_int, C.c_uint32, C.c_uint64
    signatures = {
        "open": (ptr, integer),
        "close": (None, ptr),
        "check": (integer, ptr),
        "bind": (integer, ptr, u32, u64, u32, u64),
        "unbind": (None, ptr),
        "lock": (None, ptr),
        "unlock": (None, ptr),
        "watch_route": (integer, ptr, integer, C.POINTER(u64)),
        "enqueue_optical": (integer, ptr, u64, integer, C.c_char_p, C.c_char_p, C.c_float, C.c_float),
        "enqueue_route": (integer, ptr, u64, integer, C.c_int32, C.c_int32, C.c_float, C.c_float),
        "watch_mixer": (integer, ptr, integer, integer, C.POINTER(u64)),
        "prepare_mixer": (integer, ptr),
        "check_alsa": (integer, ptr, u64, integer),
        "read_clock": (integer, ptr, C.POINTER(u64), C.POINTER(integer), C.POINTER(integer)),
        "prepare_clock": (integer, ptr),
        "watch_clock_route": (integer, ptr, C.POINTER(u64)),
        "enqueue_clock": (integer, ptr, u64, u64, integer, integer),
        "enqueue_mixer": (integer, ptr, u64, C.c_int32, C.c_int32,
                          C.POINTER(C.c_float), u32, integer),
        "finish": (integer, ptr, C.POINTER(integer)),
    }
    if hasattr(lib, "ob_pw_check_alsa_clock"):
        signatures["check_alsa_clock"] = (integer, ptr, u64, integer, integer)
    if hasattr(lib, "ob_pw_wait_route"):
        signatures["wait_route"] = (integer, ptr, C.POINTER(u64), integer)
    for name, (restype, *args) in signatures.items():
        function = getattr(lib, f"ob_pw_{name}")
        function.restype = restype
        function.argtypes = args
    return lib


def socket_identity(path):
    details = path.stat()
    if not stat.S_ISSOCK(details.st_mode):
        raise OSError("Socket PipeWire indisponible")
    return details.st_dev, details.st_ino


class AudioWriter:
    """Owned by one serial audio worker. A disconnected Core is never reused."""

    def __init__(self):
        self.lib = None
        self.closing = Event()
        self.emission = Lock()
        self.connection = None
        self.bound_generation = None
        self.ae9_scope = None
        self.ae9_card = None
        self.ae9_sent = False
        self.endpoint = None
        self.identity = None
        self.generation = None
        self.core_generation = None
        self.mixer_balances = {}
        self.zxr_levels = {}
        self.zxr_scout_readback = None
        self.clock_owner = None
        self.card_identity = None
        self.ae9_output_sample = None
        self.ae9_follow_pending = False
        self.observer = AudioObserver()

    def run(self, operation, *args, **kwargs):
        token = CURRENT.set(self)
        try:
            return operation(*args, **kwargs)
        finally:
            CURRENT.reset(token)

    def close(self):
        try:
            self.observer.close()
        finally:
            if self.connection:
                self.lib.ob_pw_close(self.connection)
                self.connection = None
            self.generation = None
            self.core_generation = None
            self.card_identity = None
            self.clear_card_readbacks()

    def clear_card_readbacks(self):
        self.mixer_balances.clear()
        self.zxr_levels.clear()
        self.zxr_scout_readback = None
        self.clock_owner = None
        self.ae9_output_sample = None
        self.ae9_follow_pending = False

    def invalidate_card(self):
        # A transaction may still have the PipeWire Core bound. Drop all old
        # targets without freeing the Core under its active context manager.
        if self.generation is not None:
            self.generation = next(GENERATIONS)
        self.card_identity = None
        self.observer.drop_mixer()
        self.clear_card_readbacks()

    def check_card_identity(self, identity):
        if self.card_identity is not None and self.card_identity != identity:
            self.invalidate_card()
        self.card_identity = identity

    def stop_admission(self):
        # GTK requests closure without waiting on a possible ALSA ioctl.
        self.closing.set()

    def require_writable_card(self, scope=None):
        if scope:
            if (self.card_identity and self.card_identity[0] == "ae9"
                    and self.card_identity[-2] in ("1102:0010", "1102:0012")
                    and self.card_identity[-1] == "1102:0071"
                    and scope in ("master", "stream", "output", *ae9_card.ACM_SWITCHES, *ae9_card.FORMAT_CHOICES, *ae9_card.CAPTURE_WRITES,
                                  *ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS,
                                  "source", "capture_node", "capture_route", "capture_stream", "clock")):
                return
            raise WriteRefused(tr("Audio connection renewed. Request canceled."))
        # The transport also runs on isolated, cardless PipeWire fixtures.
        if self.card_identity is not None and self.card_identity[0] not in ("ae7", "zxr"):
            raise WriteRefused(tr("AE-9 observations · hardware controls are read-only."))

    def engage(self, send, *args, connection=None):
        # The protected region is the actual local emission, never Popen or
        # a PipeWire roundtrip. A started ioctl or marshalled request drains.
        with self.emission:
            if connection is not None and not self.closing.is_set():
                # The native loop is locked here. Do not start a PipeWire roundtrip.
                try:
                    same_core = (connection == self.connection and self.generation is not None
                                 and socket_identity(self.endpoint) == self.identity)
                except OSError:
                    same_core = False
                if not same_core:
                    raise WriteRefused(tr("Audio connection renewed. Request canceled."))
            if self.ae9_scope:
                self.require_writable_card(self.ae9_scope)
                if self.ae9_scope == "output":
                    permitted = (send == self.lib.ob_pw_enqueue_route
                                 and args[2] in (Operation.AE9_ROUTE, Operation.AE9_PROFILE))
                elif self.ae9_scope == "source":
                    permitted = send == self.lib.ob_pw_enqueue_optical and args[2] == Operation.AE9_SOURCE
                elif self.ae9_scope == "clock":
                    permitted = send == self.lib.ob_pw_enqueue_clock
                elif self.ae9_scope in (*ae9_card.ACM_SWITCHES, *ae9_card.FORMAT_CHOICES, *ae9_card.CAPTURE_WRITES,
                                       *ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS):
                    permitted = send == self.commit_ae9_acm
                else:
                    permitted = send == self.lib.ob_pw_enqueue_mixer
                if (self.ae9_sent or self.card_identity != self.ae9_card
                        or connection is None or not permitted):
                    raise WriteRefused(tr("Command refused: PipeWire route, profile or permissions changed."))
            else:
                self.require_writable_card()
            if self.bound_generation is not None and self.bound_generation != self.generation:
                raise WriteRefused(tr("Audio connection renewed. Request canceled."))
            if self.closing.is_set():
                raise WriteRefused("Consigne interrompue : fermeture en cours.")
            if self.ae9_scope:
                self.ae9_sent = True
            return send(*args)

    def begin_observation(self, environment):
        if self.closing.is_set():
            return None
        directory = environment.get("PIPEWIRE_RUNTIME_DIR") or environment.get("XDG_RUNTIME_DIR")
        remote = environment.get("PIPEWIRE_REMOTE") or "pipewire-0"
        endpoint = Path(directory) / remote if directory and Path(remote).name == remote else None
        if endpoint == self.endpoint and self.matches(self.generation):
            return self.generation
        if self.bound_generation is not None:
            return None
        self.close()
        if endpoint is None:
            return None
        try:
            if self.lib is None:
                self.lib = load_transport()
            identity = socket_identity(endpoint)
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(.5)
                client.connect(str(endpoint))
                client.setblocking(True)
                self.connection = self.lib.ob_pw_open(client.detach())
            if self.connection and not self.closing.is_set() and socket_identity(endpoint) == identity:
                self.endpoint, self.identity = endpoint, identity
                self.generation = self.core_generation = next(GENERATIONS)
                return self.generation
        except (OSError, AttributeError) as error:
            LOG.debug("Transport d’écriture indisponible · %s", error)
        self.close()
        return None

    def matches(self, generation):
        if generation is None or generation != self.generation or not self.connection:
            return False
        try:
            return (socket_identity(self.endpoint) == self.identity and
                    self.lib.ob_pw_check(self.connection) == 0 and
                    socket_identity(self.endpoint) == self.identity)
        except OSError:
            return False

    @contextmanager
    def bound(self, generation, node_id, node_serial, device_id=0, device_serial=0, *, ae9_scope=None):
        self.require_writable_card(ae9_scope)
        if self.bound_generation is not None or self.closing.is_set() or not self.matches(generation):
            raise WriteRefused(tr("Audio connection renewed. Request canceled."))
        connection = self.connection
        self.bound_generation = generation
        self.ae9_scope, self.ae9_card, self.ae9_sent = ae9_scope, self.card_identity, False
        try:
            status = self.lib.ob_pw_bind(connection, node_id, node_serial, device_id, device_serial)
            if status < 0:
                raise WriteRefused(tr("PipeWire identity refused. Request canceled."))
            yield connection
        finally:
            self.lib.ob_pw_unbind(connection)
            self.bound_generation = None
            self.ae9_scope, self.ae9_card, self.ae9_sent = None, None, False

    def watch_route(self, connection, operation):
        if ((operation in (Operation.AE9_ROUTE, Operation.AE9_PROFILE)) != (self.ae9_scope == "output")
                or (operation == Operation.AE9_SOURCE) != (self.ae9_scope == "source")
                or self.ae9_scope not in (None, "output", "source")):
            raise WriteRefused(tr("Control unavailable for this output."))
        revision = C.c_uint64()
        if self.lib.ob_pw_watch_route(connection, operation, C.byref(revision)) < 0:
            raise WriteRefused("Surveillance de la route ou du profil PipeWire indisponible.")
        return revision.value

    def wait_route_event(self, connection, revision):
        """Bound each wait so closure and late ALSA reads are serviced promptly."""
        cursor = C.c_uint64(revision)
        wait = getattr(self.lib, "ob_pw_wait_route", None)
        if wait is None or wait(connection, C.byref(cursor), 150) < 0:
            raise WriteRefused(tr("The output changed during the switch."))
        return cursor.value

    def enqueue(self, connection, revision, operation, index, device=0, left=0., right=0.):
        self.lib.ob_pw_lock(connection)
        try:
            status = self.lib.ob_pw_prepare_mixer(connection)
            if status >= 0:
                send = self.lib.ob_pw_enqueue_route
                if operation in (Operation.AE9_SOURCE, Operation.SET_DEFAULT, Operation.OPTICAL_GAIN, Operation.OPTICAL_MUTE):
                    send = self.lib.ob_pw_enqueue_optical
                    index, device = index.encode(), device.encode()
                status = self.engage(send, connection, revision, operation, index, device,
                                     left, right, connection=connection)
        finally:
            self.lib.ob_pw_unlock(connection)
        if status < 0:
            raise WriteRefused(tr("Command refused: PipeWire route, profile or permissions changed."))
        return status

    def finish(self, connection):
        error = C.c_int()
        status = self.lib.ob_pw_finish(connection, C.byref(error))
        if status < 0:
            raise WriteRefused(tr("Result unknown: the server did not confirm the command."))
        if error.value < 0:
            raise WriteRefused(tr("Write refused by PipeWire ({error}).").format(error=error.value))

    def write_alsa_bound(self, connection, revision, generation, require_default, send, *args,
                         expected_clock=None):
        if not self.matches(generation):
            raise WriteRefused(tr("Audio connection renewed. Request canceled."))
        self.lib.ob_pw_lock(connection)
        try:
            if self.lib.ob_pw_check_alsa(connection, revision, require_default) < 0:
                raise WriteRefused(tr("PipeWire target, profile or level changed before the ALSA write."))
            if expected_clock is not None:
                check = getattr(self.lib, "ob_pw_check_alsa_clock", None)
                version, plan = expected_clock
                if check is None or check(connection, version, plan.rate, plan.quantum) < 0:
                    raise WriteRefused(tr("Clock unconfirmed before the ALSA switch."))
            if generation != self.generation:
                raise WriteRefused(tr("Audio connection renewed. Request canceled."))
            return self.engage(send, *args, connection=connection)
        finally:
            self.lib.ob_pw_unlock(connection)

    def commit_ae9_acm(self, handle, reader, control, card, previous, ctl, element, dsp_guard=None):
        # Called under the PipeWire and emission locks. Kit rechecks the
        # prepared descriptor and open ALSA card immediately before the ioctl.
        def admit():
            if (self.closing.is_set() or self.generation != self.bound_generation
                    or self.card_identity != self.ae9_card
                    or (card.key, card.id, card.index) != self.ae9_card[:3]
                    or not ae9_card.scalar_descriptor(self.ae9_scope, control)):
                raise WriteRefused(tr("ALSA write refused."))

            if (self.ae9_scope in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS, *ae9_card.VOICE_CHOICES, "monitor")
                    and (not dsp_guard or not dsp_guard(reader))):
                raise WriteRefused(tr("Request canceled: the route, profile or setting changed."))

        if reader.get(control.name) != previous:
            raise WriteRefused(tr("The level, mute state, or target changed in the meantime."))
        return handle.write_prepared(ctl, element, card=(card.index, card.id), admit=admit)

    def read_clock(self, target):
        if self.closing.is_set() or not self.matches(target.generation):
            raise WriteRefused(tr("Audio connection renewed or closed."))
        revision, rate, quantum = C.c_uint64(), C.c_int(), C.c_int()
        status = self.lib.ob_pw_read_clock(self.connection, C.byref(revision), C.byref(rate), C.byref(quantum))
        if status < 0:
            raise WriteRefused("Horloge PipeWire ou permissions indisponibles.")
        return revision.value, RatePlan(rate.value, quantum.value)

    def write_clock(self, target, expected, key, value, *, validate):
        if target.model not in ("ae7", "zxr", "ae9") or (target.model == "ae9" and not expected):
            raise WriteRefused(tr("AE-9 observations · hardware controls are read-only."))
        route = target.route
        with self.bound(target.generation, route.node_id, route.serial,
                        route.device_id, route.device_serial,
                        ae9_scope="clock" if target.model == "ae9" else None) as connection:
            revision = C.c_uint64()
            if self.lib.ob_pw_watch_clock_route(connection, C.byref(revision)) < 0:
                raise WriteRefused("Surveillance du profil PipeWire indisponible.")
            validate()
            self.lib.ob_pw_lock(connection)
            try:
                status = self.lib.ob_pw_prepare_clock(connection)
                if status < 0:
                    LOG.debug("Préparation d’écriture de l’horloge %s=%s refusée (%d).", key, value, status)
                    raise WriteRefused("Horloge ou permissions PipeWire indisponibles avant l’envoi.")
                status = self.engage(self.lib.ob_pw_enqueue_clock, connection, expected[0],
                                     revision.value, {"rate": 0, "quantum": 1}[key], value,
                                     connection=connection)
            finally:
                self.lib.ob_pw_unlock(connection)
            if status < 0:
                LOG.debug("Écriture de l’horloge %s=%s refusée (%d).", key, value, status)
                if status == -errno.EAGAIN:
                    raise WriteRefused(tr("Output, profile or route changed before the command was sent."))
                raise WriteRefused(tr("Clock changed before the command was sent."))
            self.finish(connection)
        observed = self.read_clock(target)
        LOG.debug("Horloge PipeWire %s=%s · état relu %s.", key, value, observed)
        return observed

    def watch_mixer(self, connection, *, on_route, watch_links):
        expected = {"stream": (False, True), "capture_stream": (False, 2),
                    "capture_node": (False, False)}.get(self.ae9_scope, (True, False))
        if self.ae9_scope and (self.ae9_scope in ("source", "output", "clock")
                               or (on_route, watch_links) != expected):
            raise WriteRefused(tr("PipeWire setting monitoring unavailable."))
        revision = C.c_uint64()
        if self.lib.ob_pw_watch_mixer(connection, on_route, watch_links, C.byref(revision)) < 0:
            raise WriteRefused(tr("PipeWire setting monitoring unavailable."))
        return revision.value

    def enqueue_mixer(self, connection, revision, index, device, *, gains, muted):
        if self.ae9_scope and (not (type(muted) is bool if gains is None else muted is None)
                               or self.ae9_scope in ("stream", "capture_stream") and (index, device) != (0, 0)
                               or gains is not None and not (
                                   0 < len(gains) <= 64 and all(0 <= gain <= 1 for gain in gains))):
            raise WriteRefused(tr("Setting unavailable on this mixer strip."))
        channels = (C.c_float * len(gains))(*gains) if gains is not None else None
        self.lib.ob_pw_lock(connection)
        try:
            status = self.lib.ob_pw_prepare_mixer(connection)
            if status >= 0:
                status = self.engage(self.lib.ob_pw_enqueue_mixer, connection, revision, index, device,
                                     channels, len(channels) if channels is not None else 0, bool(muted),
                                     connection=connection)
        finally:
            self.lib.ob_pw_unlock(connection)
        if status < 0:
            LOG.debug("Écriture mélangeur refusée par le transport PipeWire (%d).", status)
            raise WriteRefused(tr("Setting refused: stream, route, level or permissions changed."))
