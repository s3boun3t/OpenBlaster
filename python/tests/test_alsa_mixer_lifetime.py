# SPDX-License-Identifier: GPL-2.0-only
"""ALSA ownership with injected failures and a simulated device."""
import ctypes
from dataclasses import replace
import errno
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from contextlib import ExitStack, nullcontext
from unittest.mock import Mock, call, patch

from mixer_values import MixerValues
from sbae9kit import ae9, boards, mixer


LOAD_INFO = mixer.Mixer._load_info


class MixerLifetimeTest(unittest.TestCase):
    def stereo(self):
        handle = mixer.Mixer("fixture")
        self.addCleanup(handle.close)
        control = handle.controls["Synthetic"]
        control.count, control.max = 2, 90
        self.identity = [Mock(return_value=0) for _ in range(4)]
        self.enterContext(patch.object(mixer, "_info_identity", self.identity))
        self.info = {}
        for field, value in (("get_numid", 3), ("get_name", b"Synthetic"),
                             ("get_type", mixer.TYPE_INTEGER), ("get_count", 2),
                             ("get_min", 0), ("get_max", 90),
                             ("is_inactive", 0), ("is_writable", 1), ("is_readable", 1), ("get_step", 0)):
            self.info[field] = self.enterContext(patch.object(mixer, "snd_ctl_elem_info_" + field,
                                                              return_value=value))
        for name in ("id_set_numid", "info_set_id", "info", "info_get_id", "info_set_item", "value_set_id"):
            self.enterContext(patch.object(mixer, "snd_ctl_elem_" + name, return_value=0))
        self.clear_info = self.enterContext(patch.object(mixer, "snd_ctl_elem_info_clear", create=True))
        self.read = self.enterContext(patch.object(mixer, "snd_ctl_elem_read", return_value=0))
        self.store = self.enterContext(patch.object(mixer, "snd_ctl_elem_value_set_integer"))
        self.send = Mock(return_value=0)
        return handle

    def test_integer_info_reinitializes_union_before_read(self):
        handle = self.stereo()
        control = handle.controls["Synthetic"]
        # A previous ENUMERATED response can leave the INTEGER step field
        # populated if the kernel driver's info callback omits that field.
        self.info["get_step"].return_value = 29541
        self.clear_info.side_effect = lambda _: setattr(self.info["get_step"], "return_value", 0)
        with patch.object(mixer, "snd_ctl_elem_value_get_integer", return_value=64):
            self.assertEqual(handle.get(control, channels=True), (64, 64))
        self.clear_info.assert_called_once_with(handle._info)

    def test_application_double_matches_abi_on_readback_and_admission(self):
        native = self.stereo()
        name = "Synthetic"
        c = native.controls[name]
        c.step = self.info["get_step"].return_value = 2
        values = {name: (70, 64)}
        double = MixerValues(native.controls, values)
        read = self.enterContext(patch.object(mixer, "snd_ctl_elem_value_get_integer"))
        read.side_effect = lambda _, channel: values[name][channel]

        def refused(key, value, error, code=None):
            for handle in (native, double):
                with self.subTest(handle=type(handle).__name__, key=key, value=value, code=code):
                    send = Mock(return_value=0)
                    with self.assertRaises(error) as caught:
                        handle.set(key, value, write=send)
                    send.assert_not_called()
                    if code is not None:
                        self.assertEqual(caught.exception.errno, code)

        refused(c.numid, 10, mixer.AlsaError, errno.EINVAL)
        for field in ("numid", "iface", "device", "subdevice", "index", "name"):
            other = "Other" if field == "name" else getattr(c, field) + 1
            refused(replace(c, **{field: other}), 10, mixer.AlsaError, errno.ESTALE)
        for field in ("inactive", "readable", "writable"):
            old = getattr(c, field)
            setattr(c, field, not old)
            refused(name, 10, mixer.AlsaError, errno.EACCES)
            setattr(c, field, old)
        for bad in ((0, 89), (0, 92), (0,), False):
            refused(name, bad, ValueError)
        values[name] = (70, 63)
        refused(name, 10, mixer.AlsaError, errno.EINVAL)
        del values[name]
        self.read.return_value = -errno.EIO
        refused(name, 10, mixer.AlsaError, errno.EIO)
        self.read.return_value = 0
        for count in (1, 2, 6):
            c.count = self.info["get_count"].return_value = count
            initial = (64,) * count
            values[name] = initial
            expected = (0, 90, 2, 4, 6, 8)[:count]
            for handle in (native, double):
                self.assertEqual(handle.get(c, channels=True), initial)
                send = Mock(return_value=0)
                handle.set(c, expected, write=send)
                send.assert_called_once()
            self.assertEqual(double.get(name, channels=True), expected)
            self.assertEqual(self.store.call_args_list, [call(native._val, i, v) for i, v in enumerate(expected)])
            self.store.reset_mock()

    def test_strict_scalar_and_multichannel_contract(self):
        handle = self.stereo()
        for value in (True, 1.0, -1, 91, "2", None, [1, 2]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                handle.set("Synthetic", value, write=self.send)
        self.send.assert_not_called()
        self.store.assert_not_called()
        self.read.assert_not_called()
        for count, value in ((1, 0), (2, 90), (6, (0, 40, 90, 72, 10, 4))):
            handle.controls["Synthetic"].count = self.info["get_count"].return_value = count
            handle.set("Synthetic", value, write=self.send)
            values = value if isinstance(value, tuple) else (value,) * count
            self.assertEqual(self.store.call_args_list, [call(handle._val, i, v) for i, v in enumerate(values)])
            self.read.assert_called_once()
            self.send.assert_called_once_with(handle._h, handle._val)
            for op in (self.read, self.store, self.send):
                op.reset_mock()
            with patch.object(mixer, "snd_ctl_elem_value_get_integer", side_effect=values):
                self.assertEqual(handle.get("Synthetic", channels=True), values)
            self.read.assert_called_once()
            self.read.reset_mock()

    def test_readable_and_channel_bounds(self):
        handle = self.stereo()
        with patch.object(mixer, "snd_ctl_elem_value_get_integer", return_value=0):
            for count, readable in ((0, 1), (129, 1), (2, 0)):
                self.info["is_readable"].return_value = readable
                handle.controls["Synthetic"].count = self.info["get_count"].return_value = count
                for operation in (lambda: handle.get("Synthetic"), lambda: handle.set("Synthetic", 0, write=self.send)):
                    with self.subTest(count=count, op=operation), self.assertRaises(mixer.AlsaError):
                        operation()
        self.read.assert_not_called()
        self.send.assert_not_called()

    def test_changed_metadata_during_preparation_prevents_callback(self):
        handle = self.stereo()
        for field, value in dict(get_max=89, get_step=2, is_readable=0, is_writable=0, is_inactive=1,
                                 get_name=b"Other", get_numid=8, get_type=1, get_count=1).items():
            with self.subTest(field=field), patch.object(self.info[field], "return_value", self.info[field].return_value):
                self.read.side_effect = lambda *_: setattr(self.info[field], "return_value", value) or 0
                with self.assertRaises(mixer.AlsaError):
                    handle.set("Synthetic", (1, 0), write=self.send)
                self.send.assert_not_called()

    def test_current_reference_only_and_stable_inventory(self):
        handle = self.stereo()
        old = handle.controls["Synthetic"]
        names, ids = handle.controls, handle.by_numid
        handle.rescan()
        current = handle.controls["Synthetic"]
        current.count, current.max = 2, 90
        for key in (old, 3, True, "Missing", mixer.Control(**vars(current))):
            with self.subTest(key=key):
                with self.assertRaises(mixer.AlsaError):
                    handle.set(key, 0, write=self.send)
                self.assertFalse(handle.has(key))
                self.send.assert_not_called()
        self.assertIs(handle.controls, names)
        self.assertIs(handle.by_numid, ids)
        self.assertTrue(handle.has(current))
        handle.set(current, 0, write=self.send)
        self.send.assert_called_once()

    def test_boolean_and_enum_no_coercion_or_changed_labels(self):
        handle = self.stereo()
        c = handle.controls["Synthetic"]
        for kind, good, invalid, suffix in (
                (mixer.TYPE_BOOLEAN, False, (2, -1, 1.0, "0"), "boolean"),
                (mixer.TYPE_ENUMERATED, "Left", (True, -1, 2, "Other", 0.0), "enumerated")):
            c.type = self.info["get_type"].return_value = kind
            c.max = 1
            c.items = ["Left", "Right"] if kind == mixer.TYPE_ENUMERATED else []
            with (patch.object(mixer, "snd_ctl_elem_value_set_" + suffix) as put,
                  patch.object(mixer, "snd_ctl_elem_info_get_items", return_value=2),
                  patch.object(mixer, "snd_ctl_elem_info_set_item") as item,
                  patch.object(mixer, "snd_ctl_elem_info_get_item_name",
                               side_effect=lambda _: c.items[item.call_args.args[1]].encode()) as label):
                for value in invalid:
                    with self.subTest(value=value), self.assertRaises(ValueError):
                        handle.set(c, value, write=self.send)
                self.send.assert_not_called()
                handle.set(c, good, write=self.send)
                self.assertEqual(put.call_args_list, [call(handle._val, i, 0) for i in range(2)])
                self.send.assert_called_once()
                self.send.reset_mock()
                if c.items:
                    label.side_effect = lambda _: b"Changed"
                    with self.assertRaises(mixer.AlsaError):
                        handle.set(c, good, write=self.send)
                    self.send.assert_not_called()

    def test_ae7_actual_set_to_guarded_native_boundary(self):
        import audio
        from audio_writer import AudioWriter
        from test_write_safety import state
        handle = self.stereo()
        sample = state()
        target = sample.playback_target()
        writer = AudioWriter()
        writer.lib = Mock()
        writer.bound = Mock(return_value=nullcontext(42))
        writer.watch_mixer = Mock(return_value=6)
        writer.connection, writer.identity = 42, (1, 2)
        writer.lib.ob_pw_check.return_value = 0
        with (patch("audio_writer.socket_identity", return_value=writer.identity),
              patch.object(audio, "observe") as observe,
              patch.object(audio, "alsa_target_card", return_value=Mock(index=2, id=target.alsa, key="ae7")),
              patch.object(mixer, "snd_ctl_card_info_get_id", return_value=b"AE7") as card_id,
              patch.object(mixer, "snd_ctl_card_info_get_card", return_value=2) as index,
              patch.object(mixer, "snd_ctl_elem_write", return_value=0) as native):
            for event in ("route", "permission", "generation", "card_id", "index", "close", "valid"):
                def barrier(*_):
                    card_id.return_value = b"AE9" if event == "card_id" else b"AE7"
                    index.return_value = 5 if event == "index" else 2
                    if event == "close":
                        writer.stop_admission()
                    if event == "permission":
                        self.info["is_writable"].return_value = 0
                    if event == "generation":
                        writer.generation += 1
                    return 0
                writer.lib.ob_pw_check_alsa.side_effect = barrier
                writer.closing.clear()
                writer.generation = target.generation
                self.info["is_writable"].return_value = 1
                observe.return_value = audio.Snapshot(None, "Lost") if event == "route" else sample
                with self.subTest(event=event):
                    with self.assertRaises(OSError) if event != "valid" else nullcontext():
                        writer.run(audio.alsa_set, handle, "Synthetic", (90, 0), target, validate=lambda _: True)
                    self.assertEqual(native.call_count, int(event == "valid"))
                    self.read.assert_called_once()
                native.reset_mock()
                self.read.reset_mock()

    def test_ae9_terminal_refusal_consumes_prepared_element(self):
        import audio
        from audio_writer import AudioWriter, WriteRefused
        from test_write_safety import state
        from types import SimpleNamespace
        handle = self.stereo()
        target = replace(state().playback_target(), model="ae9", alsa="AE9")
        card = SimpleNamespace(key="ae9", index=2, id="AE9")
        writer = AudioWriter()
        writer.generation = target.generation

        def callback(ctl, element):
            with self.assertRaises(WriteRefused):
                audio.commit_alsa(writer, target, handle, card, ctl, element)
            with self.assertRaises(mixer.AlsaError):
                handle.write_prepared(ctl, element, card=(2, "AE9"), admit=lambda: None)
            return -errno.EACCES

        with (patch.object(mixer, "snd_ctl_card_info_get_id", return_value=b"AE9"),
              patch.object(mixer, "snd_ctl_card_info_get_card", return_value=2),
              patch.object(mixer, "snd_ctl_elem_write", return_value=0) as native):
            with self.assertRaises(mixer.AlsaError):
                handle.set("Synthetic", (1, 2), write=callback)
            native.assert_not_called()

    def test_invalid_scan_disarms_even_the_old_valid_inventory(self):
        handle = self.stereo()
        for n, used in ((1, 0), (2, 2)):
            with (self.subTest(used=used),
                  patch.object(mixer, "snd_ctl_elem_list_get_count", return_value=n),
                  patch.object(mixer, "snd_ctl_elem_list_get_used", return_value=used)):
                with self.assertRaises(mixer.AlsaError):
                    handle.rescan()
                with self.assertRaises(mixer.AlsaError):
                    handle.set("Synthetic", 0, write=self.send)
                self.send.assert_not_called()

    def test_invalid_channel_readback_is_not_a_balance(self):
        handle = self.stereo()
        with (patch.object(mixer, "snd_ctl_elem_value_get_integer", side_effect=[0, 91]),
              self.assertRaises(mixer.AlsaError)):
            handle.get("Synthetic", channels=True)
        with (patch.object(mixer, "snd_ctl_elem_value_get_integer", side_effect=[0, 91]),
              self.assertRaises(mixer.AlsaError)):
            handle.set("Synthetic", 1, write=self.send)
        self.store.assert_not_called()
        self.send.assert_not_called()

    def test_iec958_keeps_unmodified_bytes_and_denies_invalid_writes(self):
        handle = self.stereo()
        c = handle.controls["Synthetic"]
        c.type = self.info["get_type"].return_value = mixer.TYPE_IEC958
        c.count = self.info["get_count"].return_value = 1
        payload = bytes(range(mixer.IEC958_SIZE))
        with (patch.object(mixer, "snd_ctl_elem_value_get_iec958",
                           side_effect=lambda _, buf: setattr(buf, "raw", payload)),
              patch.object(mixer, "snd_ctl_elem_value_set_iec958") as put,
              patch.object(mixer, "snd_ctl_elem_write", return_value=0) as native):
            for bad in (b"", 1, bytes(25)):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    handle.set_iec958(c, bad)
            native.assert_not_called()
            self.assertEqual(handle.get_iec958(c), payload[:24])
            self.read.reset_mock()
            handle.set_iec958(c, b"\x02")
            self.read.assert_called_once()
            self.assertEqual(put.call_args.args[1].raw, b"\x02" + payload[1:])
            native.assert_called_once()
            native.reset_mock()
            self.read.side_effect = lambda *_: setattr(self.info["is_writable"], "return_value", 0) or 0
            with self.assertRaises(mixer.AlsaError):
                handle.set_iec958(c, b"\x03")
            native.assert_not_called()

    def test_kit_exceptions_and_failed_metadata_are_fail_closed(self):
        handle = self.stereo()
        self.assertIsInstance(mixer.AlsaNoMemory("fixture"), mixer.AlsaMemoryError)
        for code in (errno.ENOMEM, errno.EIO, errno.ENOENT):
            with (self.subTest(code=code), patch.object(mixer, "snd_ctl_elem_info", return_value=-code),
                  patch.object(mixer, "snd_ctl_card_info", return_value=-errno.EIO)):
                with self.assertRaises(mixer.AlsaError) as caught:
                    handle.set("Synthetic", 5, write=self.send)
                self.assertEqual(caught.exception.errno, code)
                self.assertEqual(isinstance(caught.exception, MemoryError), code == errno.ENOMEM)
                self.assertFalse(handle.lost)
                self.send.assert_not_called()
        self.read.assert_not_called()

    def test_native_scan_and_refresh_with_qualified_homonyms(self):
        handle = self.stereo()
        names = handle.controls
        with (patch.object(mixer.Mixer, "_load_info", LOAD_INFO),
              patch.object(mixer, "snd_ctl_elem_list_get_count", return_value=2),
              patch.object(mixer, "snd_ctl_elem_list_get_used", return_value=2),
              patch.object(mixer, "snd_ctl_elem_list_get_numid", side_effect=[3, 4]),
              patch.object(mixer, "_list_identity", (Mock(return_value=0), Mock(side_effect=[0, 4]),
                                                     Mock(return_value=0), Mock(return_value=0))),
              patch.object(mixer, "snd_ctl_elem_id_set_numid") as address,
              patch.object(mixer, "snd_ctl_elem_info_get_numid", side_effect=lambda _: address.call_args.args[1]),
              patch.object(self.identity[1], "side_effect", lambda _: 4 if address.call_args.args[1] == 4 else 0)):
            handle.rescan()
            self.assertNotIn("Synthetic", names)
            with self.assertRaises(mixer.AlsaError):
                handle.set("Synthetic", 0, write=self.send)
            old, = handle.named("Synthetic", device=4)
            current = handle.refresh_info(4)
            with self.assertRaises(mixer.AlsaError):
                handle.set(old, 0, write=self.send)
            self.send.assert_not_called()
            handle.set(current, (0, 90), write=self.send)
            self.send.assert_called_once()
            self.assertEqual(address.call_args.args[1], 0)
            self.assertEqual(current.identity, (4, "Synthetic", 0, 4, 0, 0))
            with patch.object(mixer, "snd_ctl_elem_info", return_value=-errno.EIO):
                self.assertIsNone(handle.refresh_info(4))
            self.send.reset_mock()
            with self.assertRaises(mixer.AlsaError):
                handle.set(current, 0, write=self.send)
            self.send.assert_not_called()

    def test_prepared_write_is_single_use_and_borrowed_only(self):
        handle = self.stereo()
        args = dict(card=(2, "AE7"), admit=Mock())

        def emit(ctl, element):
            status = handle.write_prepared(ctl, element, **args)
            with self.assertRaises(mixer.AlsaError):
                handle.write_prepared(ctl, element, **args)
            return status

        with (patch.object(mixer, "snd_ctl_card_info_get_id", return_value=b"AE7"),
              patch.object(mixer, "snd_ctl_card_info_get_card", return_value=2),
              patch.object(mixer, "snd_ctl_card_info_free") as free,
              patch.object(mixer, "snd_ctl_elem_write", return_value=0) as native):
            handle.set("Synthetic", (0, 90), write=emit)
            with self.assertRaises(mixer.AlsaError):
                handle.write_prepared(handle._h, handle._val, **args)
            native.assert_called_once_with(handle._h, handle._val)
            args["admit"].assert_called_once()
            free.assert_called_once()

    def test_integer_step_and_default_native_emission(self):
        handle = self.stereo()
        handle.controls["Synthetic"].step = self.info["get_step"].return_value = 2
        with patch.object(mixer, "snd_ctl_elem_write", return_value=0) as native:
            with self.assertRaises(ValueError):
                handle.set("Synthetic", (90, 1))
            self.read.assert_not_called()
            native.assert_not_called()
            handle.set("Synthetic", (90, 2))
            self.read.assert_called_once()
            native.assert_called_once_with(handle._h, handle._val)

    def test_failed_value_read_never_emits(self):
        handle = self.stereo()
        for value in (50, (70, 65)):
            with self.subTest(value=value):
                self.read.return_value = -errno.EIO
                with self.assertRaises(OSError) as caught:
                    handle.set("Synthetic", value, write=self.send)
                self.assertEqual(caught.exception.errno, errno.EIO)
                self.read.assert_called_once()
                self.read.reset_mock()
                self.store.assert_not_called()
                self.send.assert_not_called()

    def test_scalar_and_stereo_each_take_one_snapshot(self):
        handle = self.stereo()
        with patch.object(mixer, "snd_ctl_elem_value_get_integer",
                          side_effect=lambda _, index: (70, 65)[index]):
            self.assertEqual(handle.get("Synthetic"), 70)
            self.read.assert_called_once()
            self.read.reset_mock()
            self.assertEqual(handle.get("Synthetic", channels=True), (70, 65))
            self.read.assert_called_once()

    def test_distinct_channel_limits_committed_once_through_callback(self):
        handle = self.stereo()
        trace = Mock()
        trace.attach_mock(self.read, "read")
        trace.attach_mock(self.store, "store")
        trace.attach_mock(self.send, "send")
        handle.set("Synthetic", (90, 0), write=self.send)
        self.assertEqual(trace.mock_calls, [
            call.read(handle._h, handle._val),
            call.store(handle._val, 0, 90), call.store(handle._val, 1, 0),
            call.send(handle._h, handle._val),
        ])

    def test_invalid_channel_tuple_never_emits(self):
        handle = self.stereo()
        for value in ((), (1,), (1, 2, 3), (True, 1), (1, 2.0), ("1", 2), (-1, 1), (1, 91)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                handle.set("Synthetic", value, write=self.send)
        handle.controls["Synthetic"].type = mixer.TYPE_BOOLEAN
        self.info["get_type"].return_value = mixer.TYPE_BOOLEAN
        with self.assertRaises(ValueError):
            handle.set("Synthetic", (1, 0), write=self.send)
        self.store.assert_not_called()
        self.send.assert_not_called()

    def test_live_metadata_must_still_authorize_write(self):
        handle = self.stereo()
        control = handle.controls["Synthetic"]
        changes = dict(get_numid=4, get_name=b"Other", get_type=mixer.TYPE_BOOLEAN,
                       get_count=1, get_min=1, get_max=89, is_inactive=1, is_writable=0)
        for field, value in changes.items():
            with self.subTest(field=field), patch.object(mixer, "snd_ctl_elem_info_" + field, return_value=value):
                with self.assertRaises(OSError) as caught:
                    handle.set(control, (70, 65), write=self.send)
                self.assertEqual(caught.exception.errno, errno.EACCES if field.startswith("is_") else errno.ESTALE)
        for index, field in enumerate(("iface", "device", "subdevice", "index")):
            changed = self.identity.copy()
            changed[index] = Mock(return_value=1)
            with self.subTest(field=field), patch.object(mixer, "_info_identity", changed):
                with self.assertRaises(OSError) as caught:
                    handle.set(control, (70, 65), write=self.send)
                self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.read.assert_not_called()
        self.send.assert_not_called()

    def test_rescan_rejects_bare_homonym_and_recycled_reference(self):
        handle = self.stereo()
        old = handle.controls["Synthetic"]
        with (patch.object(mixer, "snd_ctl_elem_list_get_count", return_value=2),
              patch.object(mixer, "snd_ctl_elem_list_get_used", return_value=2),
              patch.object(mixer, "snd_ctl_elem_list_get_numid", side_effect=[3, 4]),
              patch.object(mixer, "_list_identity", (Mock(return_value=0), Mock(side_effect=[1, 4]),
                                                     Mock(return_value=0), Mock(return_value=0)))):
            handle.rescan()
        self.assertEqual([c.device for c in handle.named("Synthetic")], [1, 4])
        first, second = handle.named("Synthetic")
        double = MixerValues(handle.by_numid, {first.identity: 0, second.identity: 1})
        self.assertEqual((double.get(first), double.get(second)), (0, 1))
        for key, code in (("Synthetic", errno.EINVAL), (old, errno.ESTALE)):
            with self.subTest(double=key), self.assertRaises(OSError) as simulated:
                double.set(key, 1, write=self.send)
            self.assertEqual(simulated.exception.errno, code)
            with self.subTest(key=key), self.assertRaises(OSError) as caught:
                handle.set(key, 1, write=self.send)
            self.assertEqual(caught.exception.errno, code)
        self.info["get_numid"].assert_not_called()
        self.read.assert_not_called()
        self.send.assert_not_called()

    def test_iec958_write_requires_iec958_type_and_successful_read(self):
        handle = mixer.Mixer("fixture")
        self.addCleanup(handle.close)
        with (patch.object(handle, "_prep", return_value=handle.controls["Synthetic"]) as prepare,
              patch.object(mixer, "snd_ctl_elem_read", return_value=-errno.EIO) as read,
              patch.object(mixer, "snd_ctl_elem_value_get_iec958") as status,
              patch.object(mixer, "snd_ctl_elem_write") as send):
            with self.assertRaises(OSError):
                handle.set_iec958("Synthetic", b"\x00")
            read.assert_not_called()
            prepare.return_value = mixer.Control(3, "Synthetic", mixer.TYPE_IEC958)
            with self.assertRaises(OSError):
                handle.set_iec958("Synthetic", b"\x00")
            read.assert_called_once()
            status.assert_not_called()
            send.assert_not_called()

    def test_driver_versions_and_invalid_bytes(self):
        for version in ("v0.14.1", "0.14.1-zxr", "0.14.1+git", "0.14.1~rc"):
            self.assertEqual(ae9.version_tuple(version), (0, 14, 1))
        self.assertEqual(ae9.version_tuple("0.14"), (0, 14))
        self.assertEqual(ae9.version_tuple("unavailable"), ())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "version"
            path.write_bytes(b"0.14.1-zxr\xff\n")
            for read in (ae9._read, boards._read):
                self.assertEqual(read(path), "0.14.1-zxr\ufffd")

    def test_card_name_is_copied_and_freed_once(self):
        native_name = ctypes.create_string_buffer(b"Card\xff")

        def supply(_index, result):
            ctypes.cast(result, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(native_name)
            return 0

        with (patch.object(mixer, "snd_card_get_longname", side_effect=supply),
              patch.object(mixer, "free_card_name") as release):
            self.assertEqual(mixer.card_longname(2), "Card\ufffd")
        self.assertEqual(release.call_count, 1)
        self.assertEqual(release.call_args.args[0].value, ctypes.addressof(native_name))

    def test_close_waits_for_in_flight_emit(self):
        handle = mixer.Mixer("fixture")
        writing, release, closing = Event(), Event(), Event()

        def emit(*_):
            writing.set()
            if not release.wait(2):
                raise TimeoutError("test failed to release the write")
            self.calls.append(("done", "write"))
            return 0

        def close():
            closing.set()
            handle.close()

        with (patch.object(handle, "_prep", return_value=handle.controls["Synthetic"]),
              patch.object(mixer, "snd_ctl_elem_read", return_value=0),
              patch.object(mixer, "snd_ctl_elem_value_set_integer"),
              ThreadPoolExecutor(max_workers=2) as pool):
            write = pool.submit(handle.set, "Synthetic", 1, write=emit)
            try:
                self.assertTrue(writing.wait(2))
                closed = pool.submit(close)
                self.assertTrue(closing.wait(2))
                self.assertFalse(closed.done())
            finally:
                release.set()
            write.result(2)
            closed.result(2)
        self.assertLess(self.calls.index(("done", "write")), self.calls.index(("release", "handle")))

    def test_events_already_read_survive_device_loss(self):
        handle = mixer.Mixer("fixture")
        with (patch.object(mixer, "snd_ctl_read", side_effect=[1, -errno.ENODEV]) as read,
              patch.object(mixer, "snd_ctl_event_get_type", return_value=0),
              patch.object(mixer, "snd_ctl_event_elem_get_numid", return_value=3),
              patch.object(mixer, "snd_ctl_event_elem_get_mask", return_value=mixer.EVENT_MASK_VALUE),
              patch.object(mixer, "snd_ctl_card_info", return_value=-errno.ENODEV)):
            self.assertEqual(handle.read_events(), [(3, mixer.EVENT_MASK_VALUE)])
            with self.assertRaises(mixer.CardLost):
                handle.read_events()
            self.assertEqual(read.call_count, 2)

    def test_disconnect_probe_does_not_confuse_a_control_failure_with_card_loss(self):
        handle = mixer.Mixer("fixture")
        self.addCleanup(handle.close)
        with (patch.object(handle, "_prep", return_value=handle.controls["Synthetic"]),
              patch.object(mixer, "snd_ctl_elem_read", return_value=-errno.EIO),
              patch.object(mixer, "snd_ctl_card_info_free") as free,
              patch.object(mixer, "snd_ctl_card_info", side_effect=[0, -errno.ENODEV]) as probe):
            with self.assertRaises(OSError):
                handle.get("Synthetic")
            self.assertTrue(handle._h)
            self.assertEqual(probe.call_count, 1)
            with self.assertRaises(mixer.CardLost):
                handle.get("Synthetic")
            self.assertFalse(handle._h)
            with self.assertRaises(mixer.CardLost):
                handle.get("Synthetic")
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(free.call_count, 2)

    def test_homonyms_require_qualified_identity_even_with_reused_numid(self):
        handle = mixer.Mixer("fixture")
        self.addCleanup(handle.close)
        name = "Playback Channel Map"
        pcm0 = mixer.Control(3, name, iface=3, device=0)
        pcm4 = mixer.Control(4, name, iface=3, device=4)
        for controls in ((pcm0, pcm4), (pcm4, pcm0)):
            handle.by_numid = {item.numid: item for item in controls}
            self.assertEqual(handle.named(name), (pcm0, pcm4))
            self.assertEqual(handle.named(name, iface=3, device=4), (pcm4,))
            with self.assertRaises(OSError):
                handle.get(name)
        handle.by_numid[3] = mixer.Control(3, name, iface=3, device=1)
        with self.assertRaises(OSError):
            handle.get(pcm0)

    def test_out_of_memory_keeps_alsa_errno(self):
        with self.assertRaises((MemoryError, OSError)) as caught:
            mixer._alloc(lambda _: -errno.ENOMEM)
        self.assertIsInstance(caught.exception, OSError)
        self.assertIsInstance(caught.exception, MemoryError)
        self.assertEqual(caught.exception.errno, errno.ENOMEM)

    def test_closed_mixer_keeps_metadata_but_makes_no_native_call(self):
        handle = mixer.Mixer("fixture")
        handle.close()
        with (patch.object(mixer, "snd_ctl_elem_id_set_numid") as native,
              patch.object(mixer, "snd_ctl_elem_value_set_id"),
              patch.object(mixer, "snd_ctl_elem_read", return_value=-errno.EBADF)):
            self.assertTrue(handle.has("Synthetic"))
            with self.assertRaises(OSError):
                handle.get("Synthetic")
            native.assert_not_called()

    def test_unsupported_scalar_write_is_refused_before_read_and_send(self):
        handle = mixer.Mixer("fixture")
        self.addCleanup(handle.close)
        with (patch.object(handle, "_prep", return_value=mixer.Control(3, "Synthetic", mixer.TYPE_BYTES)),
              patch.object(mixer, "snd_ctl_elem_read", return_value=0) as read,
              patch.object(mixer, "snd_ctl_elem_value_set_integer")):
            send = Mock(return_value=0)
            with self.assertRaises(OSError):
                handle.set("Synthetic", 1, write=send)
            read.assert_not_called()
            send.assert_not_called()

    def test_failed_open_does_not_transfer_stray_pointer(self):
        def fail(out, *_):
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = 123
            return -errno.EIO

        handle = mixer.Mixer.__new__(mixer.Mixer)
        with patch.object(mixer, "snd_ctl_open", fail), self.assertRaises(mixer.AlsaError) as caught:
            handle.__init__("fixture")
        self.assertEqual(caught.exception.errno, errno.EIO)
        handle.close()
        self.assertEqual(self.calls, [])

    def test_null_success_is_never_used_or_freed(self):
        for op in ("snd_ctl_open", "snd_ctl_elem_id_malloc"):
            with self.subTest(op=op), patch.object(mixer, op, return_value=0):
                self.calls.clear()
                with self.assertRaises(mixer.AlsaError) as caught:
                    mixer.Mixer("fixture")
                self.assertEqual(caught.exception.errno, errno.ENOMEM)
                self.assertEqual(self.calls, [] if op == "snd_ctl_open" else
                                 [("acquire", "handle"), ("release", "handle")])

    def test_cleanup_failures_preserve_first_error_and_continue(self):
        self.failure = "read-2"
        with (patch.object(mixer, "snd_ctl_elem_list_free_space", side_effect=RuntimeError) as space,
              patch.object(mixer, "snd_ctl_event_free", side_effect=RuntimeError) as event,
              self.assertRaises(mixer.AlsaError) as caught):
            mixer.Mixer("fixture")
        self.assertEqual(caught.exception.errno, errno.EIO)
        space.assert_called_once()
        event.assert_called_once()
        self.assertEqual(self.calls[-5:], [("release", key) for key in
                                          ("list", "value", "info", "id", "handle")])

    def test_callback_close_defers_release_and_rejects_reentry(self):
        for failure in (False, True):
            handle = self.stereo()
            def emit(ctl, val):
                handle.close()
                handle.close()
                self.assertIs(handle._h, ctl)
                self.assertIs(handle._val, val)
                with self.assertRaises(mixer.AlsaError) as closed:
                    handle.rescan()
                self.assertEqual(closed.exception.errno, errno.EBADF)
                if failure:
                    raise RuntimeError("callback")
                return -errno.EIO

            with self.assertRaises(RuntimeError if failure else mixer.AlsaError) as caught:
                handle.set("Synthetic", 1, write=emit)
            if not failure:
                self.assertEqual(caught.exception.errno, errno.EIO)
            self.assertFalse(handle._h)
            handle.close()
        self.assertEqual(self.calls.count(("release", "handle")), 2)

    def test_callback_cannot_overwrite_borrowed_value(self):
        handle = self.stereo()
        def emit(*_):
            with self.assertRaises(mixer.AlsaError) as caught:
                handle.set("Synthetic", 2, write=self.send)
            self.assertEqual(caught.exception.errno, errno.EBUSY)
            return 0
        handle.set("Synthetic", 1, write=emit)
        self.send.assert_not_called()

    def test_event_interrupt_yields_without_spinning(self):
        handle = self.stereo()
        with (patch.object(mixer, "snd_ctl_read", side_effect=[-errno.EINTR, -errno.EAGAIN]) as read,
              self.assertRaises(mixer.AlsaError) as caught):
            handle.read_events()
        self.assertEqual(caught.exception.errno, errno.EINTR)
        read.assert_called_once()
        with (patch.object(mixer, "snd_ctl_read", side_effect=[1, -errno.EINTR, 0]) as read,
              patch.object(mixer, "snd_ctl_event_get_type", return_value=0),
              patch.object(mixer, "snd_ctl_event_elem_get_numid", return_value=3),
              patch.object(mixer, "snd_ctl_event_elem_get_mask", return_value=1)):
            self.assertEqual(handle.read_events(), [(3, 1)])
            self.assertEqual(read.call_count, 2)

    def test_event_batch_bound_includes_non_element_events(self):
        handle = self.stereo()
        with (patch.object(mixer, "snd_ctl_read", return_value=1) as read,
              patch.object(mixer, "snd_ctl_event_get_type", return_value=1)):
            self.assertEqual(handle.read_events(limit=8), [])
            self.assertEqual(read.call_count, 8)

    def test_subscription_checks_each_step_and_borrowed_fd(self):
        handle = self.stereo()
        for op in ("nonblock", "subscribe_events", "poll_descriptors_count", "poll_descriptors"):
            with self.subTest(op=op), patch.object(mixer, "snd_ctl_" + op, return_value=-errno.EINTR):
                with self.assertRaises(mixer.AlsaError) as caught:
                    handle.subscribe()
                self.assertEqual(caught.exception.errno, errno.EINTR)
        for fd, count in ((-1, 1), (0, 2), (0, 0)):
            def fill(_, array, size):
                array[0].fd = fd
                return count
            with self.subTest(fd=fd, count=count), patch.object(mixer, "snd_ctl_poll_descriptors", fill):
                with self.assertRaises(mixer.AlsaError):
                    handle.subscribe()
        self.assertEqual(handle.subscribe(), 0)
        self.assertFalse(handle.lost)

    def test_close_serializes_with_reads_rescan_and_events(self):
        for operation, native, result in (
                ("get", "snd_ctl_elem_read", -errno.EIO),
                ("rescan", "snd_ctl_elem_list", 0),
                ("read_events", "snd_ctl_read", -errno.EAGAIN)):
            handle = self.stereo()
            entered, closing, resume = Event(), Event(), Event()

            def block(*_):
                entered.set()
                self.assertTrue(resume.wait(3))
                self.assertTrue(handle._h)
                return result

            def close():
                closing.set()
                handle.close()

            with (self.subTest(operation=operation), patch.object(mixer, native, block),
                  ThreadPoolExecutor(max_workers=2) as pool):
                future = pool.submit(handle.get, "Synthetic") if operation == "get" else pool.submit(
                    getattr(handle, operation))
                try:
                    self.assertTrue(entered.wait(3))
                    closed = pool.submit(close)
                    self.assertTrue(closing.wait(3))
                    self.assertFalse(closed.done())
                finally:
                    resume.set()
                if operation == "get":
                    with self.assertRaises(mixer.AlsaError):
                        future.result(3)
                else:
                    future.result(3)
                closed.result(3)
                self.assertFalse(handle._h)

    def test_all_native_entry_points_reject_normal_close(self):
        handle = self.stereo()
        handle.close()
        self.assertEqual(len(handle.named("Synthetic")), 1)
        for method, args in ((handle.get, ("Synthetic",)), (handle.set, ("Synthetic", 1)),
                             (handle.get_iec958, ("Synthetic",)), (handle.set_iec958, ("Synthetic", b"")),
                             (handle.refresh_info, (3,)), (handle.rescan, ()),
                             (handle.subscribe, ()), (handle.read_events, ())):
            with self.subTest(method=method), self.assertRaises(mixer.AlsaError) as caught:
                method(*args)
            self.assertEqual(caught.exception.errno, errno.EBADF)
        self.read.assert_not_called()

    def test_failed_probe_allocation_preserves_io_error(self):
        handle = self.stereo()
        self.read.return_value = -errno.EIO
        with (patch.object(mixer, "snd_ctl_card_info_malloc", return_value=-errno.ENOMEM),
              patch.object(mixer, "snd_ctl_card_info_free") as free,
              self.assertRaises(mixer.AlsaError) as caught):
            handle.set("Synthetic", 1, write=self.send)
        self.assertEqual(caught.exception.errno, errno.EIO)
        free.assert_not_called()
        self.send.assert_not_called()
        self.assertFalse(handle.lost)

    def test_unfilled_descriptor_is_not_stdin(self):
        handle = self.stereo()
        with patch.object(mixer, "snd_ctl_poll_descriptors", return_value=1):
            with self.assertRaises(mixer.AlsaError) as caught:
                handle.subscribe()
        self.assertEqual(caught.exception.errno, errno.EINVAL)

    def test_event_read_requires_nonblocking_even_without_subscription(self):
        handle = self.stereo()
        with (patch.object(mixer, "snd_ctl_nonblock", return_value=-errno.ENOMEM),
              patch.object(mixer, "snd_ctl_read", return_value=0) as read,
              self.assertRaises(mixer.AlsaMemoryError) as caught):
            handle.read_events()
        self.assertEqual(caught.exception.errno, errno.ENOMEM)
        read.assert_not_called()

    def test_loss_during_scan_unwinds_list_before_device(self):
        handle = self.stereo()
        self.calls.clear()
        def lost(*_):
            handle._confirm_loss(mixer.AlsaError(errno.EIO, "metadata"))

        with (patch.object(handle, "_load_info", lost),
              patch.object(mixer, "snd_ctl_card_info", return_value=-errno.ENODEV),
              patch.object(mixer, "snd_ctl_card_info_free",
                           side_effect=lambda p: self.calls.append(("release", p.value))),
              self.assertRaises(mixer.CardLost) as caught):
            handle.rescan()
        self.assertEqual(caught.exception.__cause__.errno, errno.EIO)
        handle.close()
        self.assertEqual(self.calls[2:], [("release", key) for key in
                                         (100, "space", "list", "event", "value", "info", "id", "handle")])
        with self.assertRaises(mixer.CardLost):
            handle.set("Synthetic", 1, write=self.send)
        self.send.assert_not_called()

    def test_name_copy_failure_releases_only_owned_string(self):
        native = ctypes.create_string_buffer(b"card")
        def supply(_, out):
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(native)
            return result

        with (patch.object(mixer, "snd_card_get_longname", supply),
              patch.object(mixer, "free_card_name") as free,
              patch.object(ctypes, "string_at", side_effect=MemoryError)):
            result = -errno.ENOMEM
            with self.assertRaises(mixer.AlsaMemoryError):
                mixer.card_longname(1)
            free.assert_not_called()
            result = 0
            with self.assertRaises(MemoryError):
                mixer.card_longname(1)
            free.assert_called_once()
            self.assertEqual(free.call_args.args[0].value, ctypes.addressof(native))

    def test_negative_close_never_replaces_constructor_error_or_retries(self):
        self.failure = "space"
        handle = mixer.Mixer.__new__(mixer.Mixer)
        with patch.object(mixer, "snd_ctl_close", return_value=-errno.EIO) as close:
            with self.assertRaises(mixer.AlsaMemoryError) as caught:
                handle.__init__("fixture")
            self.assertEqual(caught.exception.errno, errno.ENOMEM)
            handle.close()
            close.assert_called_once()

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.calls = []
        self.failure = None
        self.list_reads = 0

        def allocate(name):
            def call(pointer, *_):
                self.calls.append(("acquire", name))
                if self.failure == name:
                    return -errno.ENOMEM
                ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0] = len(self.calls)
                return 0
            return call

        def allocate_space(*_):
            self.calls.append(("acquire", "space"))
            return -errno.ENOMEM if self.failure == "space" else 0

        def read_list(*_):
            self.list_reads += 1
            if self.failure == f"read-{self.list_reads}":
                return -errno.EIO
            return 0

        def load_info(_mixer, control):
            if self.failure == "load":
                raise OSError("chargement simulé")
            control.type = mixer.TYPE_INTEGER
            control.count = 1
            return True

        for name, acquire, release in (
            ("handle", "snd_ctl_open", "snd_ctl_close"),
            ("id", "snd_ctl_elem_id_malloc", "snd_ctl_elem_id_free"),
            ("info", "snd_ctl_elem_info_malloc", "snd_ctl_elem_info_free"),
            ("value", "snd_ctl_elem_value_malloc", "snd_ctl_elem_value_free"),
            ("event", "snd_ctl_event_malloc", "snd_ctl_event_free"),
            ("list", "snd_ctl_elem_list_malloc", "snd_ctl_elem_list_free"),
            ("space", "snd_ctl_elem_list_alloc_space", "snd_ctl_elem_list_free_space"),
        ):
            stack.enter_context(patch.object(mixer, acquire, allocate_space if name == "space" else allocate(name)))
            stack.enter_context(patch.object(mixer, release, create=True,
                                             side_effect=lambda _, resource=name: self.calls.append(("release", resource))))
        for suffix in ("boolean", "integer", "enumerated"):
            stack.enter_context(patch.object(mixer, "snd_ctl_elem_value_get_" + suffix, return_value=0))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list", read_list))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_count", return_value=1))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_used", return_value=1))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_numid", return_value=3))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_name", return_value=b"Synthetic"))
        stack.enter_context(patch.object(mixer, "_list_identity", (Mock(return_value=0),) * 4))
        stack.enter_context(patch.object(mixer.Mixer, "_load_info", load_info))

        def descriptor(_, array, size):
            array[0].fd = 0
            return 1

        stack.enter_context(patch.object(mixer, "snd_ctl_poll_descriptors", descriptor))

        def card_info(pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0] = 100
            return 0

        stack.enter_context(patch.object(mixer, "snd_ctl_card_info_malloc", card_info))
        for name, result in (("nonblock", 0), ("subscribe_events", 0),
                             ("poll_descriptors_count", 1)):
            stack.enter_context(patch.object(mixer, "snd_ctl_" + name, return_value=result))
        stack.enter_context(patch.object(mixer, "snd_ctl_card_info_free"))
        stack.enter_context(patch.object(mixer, "snd_ctl_card_info", return_value=0))

    def test_partial_constructor_frees_only_acquired_resources(self):
        resources = ("handle", "id", "info", "value", "event", "list")
        for index, name in enumerate(resources):
            with self.subTest(resource=name):
                self.calls.clear()
                self.failure = name
                with self.assertRaises((OSError, MemoryError)):
                    mixer.Mixer("fixture")
                self.assertEqual(self.calls, [("acquire", item) for item in resources[:index + 1]]
                                 + [("release", item) for item in reversed(resources[:index])])

    def test_rescan_releases_space_before_list_on_each_exit_and_close_is_idempotent(self):
        handle = mixer.Mixer("fixture")
        self.addCleanup(handle.close)
        self.assertIn("Synthetic", handle.controls)
        for failure, expected, error in (
            (None, ("list", "space", "-space", "-list"), None),
            ("read-1", ("list", "-list"), OSError),
            ("space", ("list", "space", "-list"), OSError),
            ("read-2", ("list", "space", "-space", "-list"), OSError),
            ("load", ("list", "space", "-space", "-list"), OSError),
        ):
            with self.subTest(failure=failure):
                self.calls.clear()
                self.list_reads = 0
                self.failure = failure
                if error:
                    with self.assertRaises(error):
                        handle.rescan()
                else:
                    handle.rescan()
                self.assertEqual(self.calls, [("release", item[1:]) if item.startswith("-")
                                              else ("acquire", item) for item in expected])
                self.assertIn("Synthetic", handle.controls)
        self.calls.clear()
        handle.close()
        handle.close()
        self.assertEqual(self.calls, [("release", item) for item in ("event", "value", "info", "id", "handle")])

    def test_empty_list_and_repeated_lifetimes_balance_native_resources(self):
        with (patch.object(mixer, "snd_ctl_elem_list_get_count", return_value=0),
              patch.object(mixer, "snd_ctl_elem_list_get_used", return_value=0)):
            empty = mixer.Mixer("fixture")
            self.assertFalse(empty.by_numid)
            empty.close()
            self.assertNotIn(("acquire", "space"), self.calls)
        self.calls.clear()
        for _ in range(250):
            handle = mixer.Mixer("fixture")
            handle.rescan()
            handle.close()
        for name in ("handle", "id", "info", "value", "event", "list", "space"):
            self.assertEqual(self.calls.count(("acquire", name)), self.calls.count(("release", name)), name)


if __name__ == "__main__":
    unittest.main()
