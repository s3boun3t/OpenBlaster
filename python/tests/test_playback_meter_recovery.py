# SPDX-License-Identifier: GPL-2.0-only
"""Playback meter lifecycle with a controlled launcher and GLib clock."""
from dataclasses import replace
import math
import os
from pathlib import Path
import random
import struct
import unittest
from unittest.mock import Mock, patch

import gi
gi.require_version("Gtk", "4.0")

from expected_text import localized
import recording_meter
from audio import PlaybackMonitor
from recording_meter import GLib, RecordingMeter


class PlaybackMeterRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.target = PlaybackMonitor("fixture", 123, "test", 4)
        self.meter = RecordingMeter(Mock())
        self.timers = {}
        self.delay = []
        self.now = 1_000_000

        def schedule(delay, callback):
            self.delay.append(delay)
            timer = len(self.delay)
            self.timers[timer] = callback
            return timer

        self.enterContext(patch.object(GLib, "timeout_add", side_effect=schedule))
        self.enterContext(patch.object(GLib, "source_remove", side_effect=self.timers.pop))
        self.enterContext(patch.object(GLib, "get_monotonic_time", side_effect=lambda: self.now))
        self.enterContext(patch.object(recording_meter, "session_environment", return_value={}))
        launch = self.enterContext(patch.object(recording_meter.Gio.SubprocessLauncher, "new"))
        self.spawn = launch.return_value.spawnv

    def retry(self):
        timer = self.meter.retry_timer
        self.assertIn(timer, self.timers)
        return self.timers.pop(timer)()

    def receive(self, process, data):
        read = Mock()
        read.read_bytes_finish.return_value.get_data.return_value = data
        self.meter.received(read, None, process)

    def test_s16le_block_matches_scalar_reference_including_current_peaks(self):
        reducers = [recording_meter.block_peaks]
        path = Path(os.environ["OPENBLASTER_TEST_PEAKS"])
        self.assertEqual(path, Path(recording_meter.__file__).with_name("pipewire_writer.so"))
        native = recording_meter.load_reducer(path)
        self.assertIsNotNone(native)
        self.assertIsNotNone(self.meter.reducer)
        reducers.append(native)
        samples = random.Random(123)
        for data in (b"", bytes(8), struct.pack("<hh", -32768, 0), struct.pack("<hh", 1, 32767),
                     struct.pack("<hh", 123, -32768), samples.randbytes(3840), samples.randbytes(16384)):
            for left, right in ((0, 0), (12, 32600), (32768, 15)):
                a, b = left, right
                for x, y in struct.iter_unpack("<hh", data):
                    a, b = max(a, abs(x)), max(b, abs(y))
                for reducer in reducers:
                    self.assertEqual(reducer(data + b"\xff", len(data), left, right), (a, b))

    def test_six_channel_frames_and_transition_clear_old_levels(self):
        layout = ("FL", "FR", "FC", "LFE", "RL", "RR")
        target = replace(self.target, channels=layout, rate=96000)
        self.meter.follow(target)
        arguments = self.spawn.call_args.args[0]
        self.assertEqual(arguments[arguments.index("--channels") + 1], "6")
        self.assertEqual(arguments[arguments.index("--channel-map") + 1], ",".join(layout))
        self.assertEqual(arguments[arguments.index("--rate") + 1], "96000")
        first = self.meter.process
        samples = (-32768, 8192, -4096, 2048, 1024, -512)
        data = struct.pack("<6h", *samples)
        for byte in data[:-1]:
            self.receive(first, bytes([byte]))
        self.assertIsNone(self.meter.levels)
        self.now += self.meter.sample_interval
        self.receive(first, data[-1:])
        self.assertEqual(self.meter.levels, tuple(20 * math.log10(abs(n) / 32768) for n in samples))
        self.meter.follow(self.target)
        self.assertIsNone(self.meter.levels)
        self.assertEqual(self.meter.window, [0, 0])
        self.receive(first, data)
        self.assertIsNone(self.meter.levels)
        self.meter.stop()
        self.assertFalse(self.timers)

    def test_missing_native_symbol_keeps_python_reduction(self):
        with patch("recording_meter.load_reducer", return_value=None) as load:
            meter = RecordingMeter(Mock())
        load.assert_called_once()
        self.assertIsNone(meter.reducer)

    def test_fragmented_data_and_failed_extension_keep_stream_and_accumulated_window(self):
        self.assertIsNone(recording_meter.load_reducer("/nonexistent/openblaster.so"))
        with patch("ctypes.CDLL", return_value=object()):
            self.assertIsNone(recording_meter.load_reducer("incompatible"))
        self.meter.follow(self.target)
        process = self.meter.process
        self.receive(process, struct.pack("<hh", 1234, 12))
        self.meter.reducer = Mock(side_effect=ValueError("incompatible"))
        data = struct.pack("<hhhh", -17, -32768, 32767, 1)
        for byte in data[:7]:
            self.receive(process, bytes([byte]))
        self.assertIsNone(self.meter.reducer)
        self.assertEqual(self.meter.window, [1234, 32768])
        self.assertEqual(self.meter.buffer, data[4:7])
        self.now += self.meter.sample_interval
        self.receive(process, data[7:])
        self.assertEqual(self.meter.levels, (20 * math.log10(32767 / 32768), 0.))
        self.assertTrue(self.meter.saturated)
        self.assertEqual(len(self.meter.trace), 1)
        self.assertIs(self.meter.process, process)
        self.spawn.assert_called_once()

    def test_long_failure_recovers_on_the_same_target_and_silence_is_a_fresh_sample(self):
        self.spawn.side_effect = [GLib.Error("fiction") for _ in range(6)] + [Mock()]
        self.meter.follow(self.target)
        for calls in range(1, 7):
            self.assertEqual(self.spawn.call_count, calls)
            self.assertIsNone(self.meter.process)
            self.meter.follow(self.target)
            self.assertFalse(self.retry())
        self.assertEqual(self.delay, [1000, 2000, 4000, 8000, 15000, 15000, 500])
        self.assertEqual(self.meter.target, self.target)
        self.now += 130_000
        self.receive(self.meter.process, b"\0" * 4)
        self.assertEqual(self.meter.last_data, self.now)
        self.assertEqual(self.meter.levels, (-math.inf, -math.inf))
        expected = localized("Silence mesuré", "Silence measured")
        self.assertEqual(self.meter.message, expected)
        self.assertFalse(self.meter.retry_timer)
        self.assertTrue(self.meter.check_samples())

    def test_eof_watchdog_target_removal_pause_and_late_result(self):
        first, second, resumed = Mock(), Mock(), Mock()
        self.spawn.side_effect = (first, second, resumed)
        self.meter.follow(self.target)
        self.receive(first, b"")
        self.assertEqual(first.force_exit.call_count, 1)
        self.retry()
        self.assertIs(self.meter.process, second)
        self.receive(first, b"")
        self.assertFalse(self.meter.retry_timer)
        self.assertIs(self.meter.process, second)
        self.now += 3_100_000
        watchdog = self.timers.pop(self.meter.watchdog)
        self.assertFalse(watchdog())
        self.assertIsNone(self.meter.process)
        abandoned = self.meter.retry_timer

        self.meter.follow(None)
        self.assertNotIn(abandoned, self.timers)
        self.meter.follow(None)
        self.assertEqual(self.spawn.call_count, 2)
        self.meter.follow(self.target)
        self.assertIs(self.meter.process, resumed)
        self.meter.stop()
        self.assertFalse(self.timers)
        self.receive(resumed, b"")
        self.assertFalse(self.timers)
        self.assertEqual(self.spawn.call_count, 3)

    def test_new_core_reopens_recycled_monitor_and_drops_old_samples(self):
        first, renewed = Mock(), Mock()
        self.spawn.side_effect = (first, renewed)
        target = replace(self.target, generation=4)
        self.meter.follow(target)
        self.now += self.meter.sample_interval
        self.receive(first, struct.pack("<hh", 8192, 4096))
        self.assertIsNotNone(self.meter.levels)

        fresh = replace(target, generation=5)
        self.meter.follow(fresh)
        self.meter.follow(fresh)
        first.force_exit.assert_called_once()
        self.assertIs(self.meter.process, renewed)
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.spawn.call_args_list[0].args, self.spawn.call_args_list[1].args)
        self.assertIsNone(self.meter.levels)
        self.now += self.meter.sample_interval
        self.receive(first, struct.pack("<hh", 32767, 32767))
        self.receive(first, b"")
        self.assertIsNone(self.meter.levels)
        self.assertFalse(self.meter.retry_timer)
        self.receive(renewed, struct.pack("<hh", 2048, 1024))
        self.assertEqual(self.meter.requested, fresh)
        self.assertEqual(self.meter.levels, tuple(20 * math.log10(value / 32768) for value in (2048, 1024)))
        self.meter.stop()
        self.assertFalse(self.timers)

    def test_history_retains_real_abscissas_and_preserves_a_gap_at_mixed_rates(self):
        now = 15_000_000
        self.meter.select_history_target(self.target)
        self.meter.trace.extend((
            (now - 12_100_000, -10., 125_000, False),
            (now - 11_900_000, -20., 125_000, False),
            (now - 6_000_000, -30., 250_000, False),
            (now - 5_750_000, -40., 250_000, False),
            (now - 5_250_000, -50., 500_000, False),
            (now, 0., 500_000, True),
        ))
        runs = self.meter.history_paths(now)
        self.assertEqual([[level for _, level in run] for run in runs], [[-20.], [-30., -40., -50.], [0.]])
        self.assertAlmostEqual(runs[0][0][0], 1 / 120)
        self.assertEqual(runs[1][0][0], .5)
        self.assertEqual(runs[2][0][0], 1.)
        self.assertEqual(len(self.meter.trace), 5)
        self.assertEqual(self.meter.history_paths(now + 12_000_001), [])
        self.meter.trace.append((now, -10., 500_000, False))
        self.meter.select_history_target(None)
        self.assertFalse(self.meter.trace)


if __name__ == "__main__":
    unittest.main()
