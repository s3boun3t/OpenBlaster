# SPDX-License-Identifier: GPL-2.0-only
"""ALSA ownership with injected failures and a simulated device."""
import ctypes
import errno
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from sbae9kit import ae9, boards, mixer


class MixerLifetimeTest(unittest.TestCase):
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
              patch.object(mixer, "snd_ctl_card_info_malloc", return_value=0),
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
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list", read_list))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_count", return_value=1))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_used", return_value=1))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_numid", return_value=3))
        stack.enter_context(patch.object(mixer, "snd_ctl_elem_list_get_name", return_value=b"Synthetic"))
        stack.enter_context(patch.object(mixer, "_list_identity", (Mock(return_value=0),) * 4))
        stack.enter_context(patch.object(mixer.Mixer, "_load_info", load_info))
        stack.enter_context(patch.object(mixer, "snd_ctl_card_info_malloc", return_value=0))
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
