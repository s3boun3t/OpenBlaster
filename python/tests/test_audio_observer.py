# SPDX-License-Identifier: GPL-2.0-only
"""Read-only observations must never replace command admission/readback."""
import errno
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import audio
from audio_observer import AudioObserver, GraphMonitor, MixerReadback, OBSERVATION, ALSA_RECONCILE
from audio_writer import AudioWriter
from sbae9kit import mixer


class MixerObservationTest(unittest.TestCase):
    def setUp(self):
        self.card = SimpleNamespace(index=2, id="AE9")
        self.fd, self.signal = os.pipe()
        self.addCleanup(os.close, self.signal)
        self.addCleanup(os.close, self.fd)
        self.controls = {name: mixer.Control(n, name, mixer.TYPE_INTEGER, 1, 0, 100)
                         for n, name in enumerate(("Volume", "Gain"), 1)}
        self.native = Mock(controls=self.controls, by_numid={c.numid: c for c in self.controls.values()})
        self.native.subscribe.return_value = self.fd
        self.native.get.side_effect = lambda ctl, channels: (ctl.numid * 10,)
        self.native.refresh_info.side_effect = self.native.by_numid.get
        self.native.read_events.return_value = []
        self.factory = patch.object(mixer, "Mixer", return_value=self.native)
        self.factory.start()
        self.addCleanup(self.factory.stop)

    def events(self, *batch):
        self.native.read_events.return_value = list(batch)
        os.write(self.signal, b"1")

    def test_cache_targeted_value_info_and_reconciliation(self):
        observer = MixerReadback(self.card)
        self.addCleanup(observer.close)
        observer.update(self.card, 10)
        self.assertEqual(observer.get("Volume"), 10)
        self.assertEqual(observer.get("Gain"), 20)
        self.assertEqual(observer.get("Volume", channels=True), (10,))
        self.assertEqual(self.native.get.call_count, 2)
        self.events((1, mixer.EVENT_MASK_VALUE), (1, mixer.EVENT_MASK_VALUE), (1, mixer.EVENT_MASK_INFO))
        observer.update(self.card, 10.1)
        self.assertEqual(observer.get("Volume"), 10)
        self.assertEqual(observer.get("Gain"), 20)
        self.native.refresh_info.assert_called_once_with(1)
        self.assertEqual(self.native.get.call_count, 3)
        os.read(self.fd, 1)
        observer.update(self.card, 10 + ALSA_RECONCILE)
        self.assertEqual(self.native.rescan.call_count, 2)
        self.assertEqual(observer.get("Gain"), 20)
        self.assertEqual(self.native.get.call_count, 4)

    def test_remove_unknown_and_info_failure(self):
        observer = MixerReadback(self.card)
        self.addCleanup(observer.close)
        observer.update(self.card, 10)
        for event in ((1, mixer.EVENT_MASK_REMOVE), (98, mixer.EVENT_MASK_VALUE), (2, mixer.EVENT_MASK_ADD)):
            self.events(event)
            observer.update(self.card, 10.2)
            os.read(self.fd, 1)
        self.assertEqual(self.native.rescan.call_count, 4)
        self.native.refresh_info.side_effect = None
        self.native.refresh_info.return_value = None
        self.events((1, mixer.EVENT_MASK_INFO))
        with self.assertRaises(OSError):
            observer.update(self.card, 10.3)

    def test_replacement_loss_failure_and_card_not_answering(self):
        observer = AudioObserver()
        self.addCleanup(observer.close)
        first = observer.mixer_for(self.card, "A", 10)
        self.assertIs(first, observer.mixer_for(self.card, "A", 10.2))
        second = observer.mixer_for(self.card, "B", 10.4)
        self.assertIsNot(first, second)
        self.native.close.assert_called_once()
        observer.finish_mixer(False)
        self.assertIsNone(observer.mixer)
        with self.assertRaises(OSError):
            observer.mixer_for(self.card, "B", 11)
        self.assertEqual(self.native.close.call_count, 2)
        observer.mixer_for(self.card, "C", 12)
        self.native.verify_card.side_effect = OSError(errno.ENODEV, "lost")
        with self.assertRaises(OSError):
            observer.mixer_for(self.card, "C", 12.2)
        self.assertIsNone(observer.mixer)
        self.assertEqual(self.native.close.call_count, 3)

    def test_subscription_failure_closes_and_read_failure_invalidates(self):
        self.native.subscribe.side_effect = OSError(errno.EIO, "subscribe")
        with self.assertRaises(OSError):
            MixerReadback(self.card)
        self.native.close.assert_called_once()
        self.native.subscribe.side_effect = None
        observer = AudioObserver()
        self.addCleanup(observer.close)
        readback = observer.mixer_for(self.card, "A", 10)
        self.native.get.side_effect = OSError(errno.EIO, "read")
        with self.assertRaises(OSError):
            readback.get("Volume")
        observer.finish_mixer(None)
        self.assertIsNone(observer.mixer)
        self.assertEqual(self.native.close.call_count, 2)


def node(ident, volume):
    return {"id": ident, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "test"},
            "params": {"Props": [{"channelVolumes": [volume, volume]}]}}}


def metadata(entries):
    return {"id": 9, "type": "PipeWire:Interface:Metadata",
            "props": {"metadata.name": "default", "object.serial": 19}, "metadata": entries}


class GraphMonitorTest(unittest.TestCase):
    def test_close_releases_pipe_before_waiting_for_monitor(self):
        monitor = GraphMonitor()
        process = Mock()
        process.poll.return_value = None
        monitor.process = process
        monitor.close()
        self.assertEqual(process.mock_calls, [call.stdout.close(), call.poll(), call.terminate(),
                                              call.wait(timeout=.3)])
        self.assertIsNone(monitor.process)

    def test_diff_replaces_complete_objects_and_ignores_irrelevant_clients(self):
        monitor = GraphMonitor()
        original = node(1, .5)
        self.assertTrue(monitor.apply([original, node(2, .8)]))
        rev = monitor.revision
        self.assertTrue(monitor.apply([{"id": 3, "type": "Client", "info": {"props": {}}}]))
        self.assertEqual(monitor.revision, rev)
        modified = node(1, .6)
        self.assertTrue(monitor.apply([modified, {"id": 2, "info": None}]))
        self.assertEqual(monitor.objects, {1: modified})
        self.assertNotEqual(monitor.revision, rev)
        monitor.apply([node(2, .2)])
        self.assertEqual(monitor.objects[2], node(2, .2))

    def test_metadata_changes_require_new_inventory(self):
        monitor = GraphMonitor()
        original = metadata([{"subject": 0, "key": "default.audio.sink", "value": {"name": "first"}}])
        self.assertTrue(monitor.apply([original]))
        self.assertTrue(monitor.apply([metadata([{"subject": 7, "key": "target.node", "value": 4}])]))
        self.assertEqual(monitor.objects[9], original)
        self.assertFalse(monitor.apply([metadata([])]))
        delta = metadata([{"subject": 0, "key": "default.audio.sink", "value": {"name": "second"}}])
        self.assertTrue(monitor.apply([delta]))
        self.assertEqual(monitor.objects[9], delta)
        monitor.close()
        self.assertIsNone(monitor.objects)

    def test_invalid_duplicates_removal_initial_and_malformed(self):
        for batch in ([node(1, .5), node(1, .7)], [{"id": 7, "info": None}], [{"id": 1}], {"id": 1}):
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                GraphMonitor().apply(batch)

    def test_burst_and_id_reuse(self):
        monitor = GraphMonitor()
        monitor.apply([node(1, .2)])
        for index in range(1000):
            monitor.apply([node(1, index / 1000)])
        self.assertEqual(monitor.objects[1], node(1, .999))
        monitor.apply([{"id": 1, "info": None}])
        monitor.apply([node(1, .1)])
        self.assertEqual(monitor.objects[1], node(1, .1))

    def test_command_observation_never_borrows_refresh_context(self):
        writer = AudioWriter()
        self.addCleanup(writer.close)
        snapshots = []
        def observe():
            snapshots.append(OBSERVATION.get())
            return audio.Snapshot(None, "test")
        with patch.object(audio, "observe", side_effect=observe):
            writer.run(audio.refresh_ae9_output, incremental=True)
            writer.run(audio.refresh_ae9_output)
        self.assertEqual(snapshots, [writer.observer, None])
        self.assertIsNone(OBSERVATION.get())

    def test_idle_tick_does_not_reobserve_or_confirm_target(self):
        writer = AudioWriter()
        self.addCleanup(writer.close)
        snapshot = audio.Snapshot(None, "test")
        writer.observer.remember(snapshot, 10)
        with (patch.object(writer.observer.graph, "pending", return_value=False) as pending,
              patch.object(audio.ae9, "reload_notice_active", return_value=False),
              patch.object(audio.time, "monotonic", return_value=10.2),
              patch.object(audio, "observe", return_value=audio.Snapshot(None, "new")) as observe):
            self.assertIs(writer.run(audio.refresh_ae9_output, incremental=True), snapshot)
            observe.assert_not_called()
            pending.return_value = True
            self.assertEqual(writer.run(audio.refresh_ae9_output, incremental=True).status, "new")
            observe.assert_called_once()
        with patch.object(writer.observer.graph, "pending", return_value=False):
            self.assertTrue(writer.observer.due(10.6))


if __name__ == "__main__":
    unittest.main()
