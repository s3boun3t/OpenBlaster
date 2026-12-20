# SPDX-License-Identifier: GPL-2.0-only
"""Sound Blaster ZxR observations from fictitious sysfs, ALSA and PipeWire."""
from contextlib import nullcontext
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import replace
import json
import math
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from expected_text import localized
from mixer_values import MixerValues
import audio
import overview
from overview import Gdk, Gio, GLib, Gtk, Overview
import kit_boards as boards
from sbae9kit import mixer
from test_widget_lifetime import descendants, settle


VOICE_PRESETS = ("Neutral", "Male", "Female", "Kid", "Elderly", "Deep Voice", "From Up North", "Unstable",
                 "Emo", "Elf", "Dwarf", "Demon", "Infiltrator", "Brute", "Orc", "Marine", "Chipmunk", "Robot")
VOICE_PRESET_CONTROL = "Voice Morphing Preset Capture Enum"
VOICE_SWITCH = "Voice Morphing Capture Switch"
VOICE_MASTER = "Enable InFX Capture Switch"


def feed_meter(meter, process):
    stream = process.get_stdout_pipe()
    stream.read_bytes_finish.return_value = GLib.Bytes.new(b"\x00\x10\x00\x08")
    meter.sample_time -= meter.sample_interval
    meter.received(stream, None, process)


class ZxrObservationTest(unittest.TestCase):
    def setUp(self):
        tree = TemporaryDirectory()
        self.addCleanup(tree.cleanup)
        self.root = Path(tree.name)
        self.make_card(2, "ZxR", "Sound Blaster ZxR", "0033", "0012", "07")
        self.handle = Mock()
        self.handle.controls = {}
        self.values = {}
        self.double = MixerValues(self.handle.controls, self.values)
        self.handle.get.side_effect = self.double.get
        self.mixer = self.enterContext(patch.object(mixer, "Mixer", return_value=self.handle))
        self.enterContext(patch.object(audio.ae9, "reload_notice_active", return_value=False))
        self.enterContext(patch.object(boards, "ROOT", str(self.root)))
        self.command = self.enterContext(patch.object(audio, "command", side_effect=lambda *args: (
            json.dumps(self.graph) if args == ("pw-dump",) else "Volume: 0.60")))
        self.graph = []

    def make_card(self, index, card_id, name, subsystem, device, bus):
        card = self.root / f"sys/class/sound/card{index}"
        card.mkdir(parents=True)
        pci = self.root / f"sys/devices/0000:{bus}:00.0"
        pci.mkdir(parents=True)
        (card / "device").symlink_to(pci)
        (pci / "driver").symlink_to(self.root / "drivers" / boards.DRIVER)
        (card / "id").write_text(card_id)
        for key, value in (("subsystem_vendor", "1102"), ("subsystem_device", subsystem),
                           ("vendor", "1102"), ("device", device)):
            (pci / key).write_text(value)
        cards = self.root / "proc/asound/cards"
        cards.parent.mkdir(parents=True, exist_ok=True)
        with cards.open("a") as out:
            out.write(f"{index} [{card_id}]: SB-ZxR - {name}\n    {name} card with fixture\n")

    def ae7_route(self):
        from test_session_defaults import analog, defaults, device, entry, settings

        self.graph = deepcopy([device, analog, settings, defaults(entry(0, "sink", "creative"))])
        self.graph[0]["info"]["props"]["device.bus-path"] = "pci-0000:07:00.0"
        (self.root / "sys/class/sound/card2/id").write_text("AE7")
        self.control(audio.OUTPUT, mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control(audio.MASTER, mixer.TYPE_INTEGER, 65)
        self.control(audio.MASTER_SWITCH, mixer.TYPE_BOOLEAN, True)
        self.control(audio.DIRECT, mixer.TYPE_BOOLEAN, False)
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.pcm(0, "p", alsa="AE7")
        self.ae7_hardware("AE-7", "0081", "0010")

    def ae7_hardware(self, name, subsystem, device="0012"):
        (self.root / "proc/asound/cards").write_text(
            f"2 [AE7]: SB - Sound Blaster {name}\n    Sound Blaster {name} card\n")
        pci = self.root / "sys/class/sound/card2/device"
        (pci / "subsystem_device").write_text(subsystem)
        (pci / "device").write_text(device)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_cold_gtk_ae7_controls_require_concordant_hardware_identity(self):
        self.ae7_route()
        app = Gtk.Application(application_id="org.openblaster.TestIdentity", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        for name, subsystem, device, armed in (
            ("AE-7", "0081", "0010", True),
            ("ZxR", "0033", "0012", False),
            ("AE-5", "0051", "0012", False),
            ("ZxR", "0081", "0010", False),
            ("AE-7", "0051", "0010", False),
        ):
            with self.subTest(name=name, subsystem=subsystem):
                self.ae7_hardware(name, subsystem, device)
                window = Overview(app, True, (960, 850))
                try:
                    window.present()
                    window.render(self.observed())
                    window.render(self.observed())
                    self.assertEqual((window.scale.is_sensitive(), window.mute.is_sensitive()), (armed, armed))
                finally:
                    window.close()
        self.handle.set.assert_not_called()

    def test_ae7_driver_card_model_disagreement_invalidates_waiting_commands(self):
        self.ae7_route()
        from audio_writer import AudioWriter, GENERATIONS

        writer = AudioWriter()
        writer.generation = next(GENERATIONS)
        writer.begin_observation = Mock(side_effect=lambda _: writer.generation)
        writer.matches = Mock(side_effect=lambda generation: generation == writer.generation)
        writer.read_clock = Mock(side_effect=audio.WriteRefused("Horloge simulée"))
        initial = writer.run(audio.observe)
        self.assertIsNotNone(initial.playback_target())
        preference = audio.rates.Preference(48000, restore_at_start=True)
        self.assertIsNone(audio.startup_rate_plan(initial, preference))
        module = self.root / "drivers" / boards.DRIVER / "module"
        module.parent.mkdir(parents=True)
        bound = self.root / "module" / boards.DRIVER
        bound.mkdir(parents=True)
        module.symlink_to(bound)
        (bound / "version").write_text("0.14.0-zxr")
        changed = writer.run(audio.observe)
        self.assertNotEqual(writer.generation, initial.generation)
        self.assertIsNone(changed.generation)
        initial = writer.run(audio.observe)
        self.assertIsNotNone(audio.startup_rate_plan(initial, preference))
        # A rebuilt module can keep the same public version.
        (bound / "srcversion").write_text("REVISION2")
        self.assertIsNone(writer.run(audio.observe).generation)
        refreshed = writer.run(audio.observe)
        self.assertNotEqual(refreshed.generation, initial.generation)
        self.assertIsNotNone(refreshed.playback_target())
        self.control(boards.CARD_MODEL, mixer.TYPE_ENUMERATED, 0,
                     items=("Sound Blaster AE-7", "Sound Blaster ZxR"))
        ready = writer.run(audio.observe).playback_target()
        self.assertIsNotNone(ready)
        self.values[boards.CARD_MODEL] = 1
        denied = writer.run(audio.observe)
        self.assertIsNone(denied.playback_target())
        self.assertIsNone(audio.startup_rate_plan(denied, preference))
        self.assertIsNotNone(writer.run(audio.change_sbx_profile, ready, {"name": "Banc"})[1])
        self.assertNotEqual(writer.generation, ready.generation)
        self.values[boards.CARD_MODEL] = 0
        restored = writer.run(audio.observe).playback_target()
        self.assertIsNotNone(restored)
        self.assertNotEqual(restored, ready)
        with patch.object(audio, "write_route") as send:
            for command in ({"percent": 70}, {"muted": True}):
                self.assertIsNotNone(writer.run(audio.change_playback, ready, **command)[1])
            send.assert_not_called()
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_pending_gtk_level_is_discarded_on_ae7_identity_conflict(self):
        self.ae7_route()
        app = Gtk.Application(application_id="org.openblaster.TestIdentityQueue",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (960, 850))
        self.addCleanup(window.close)
        with patch.object(window, "worker", Mock()), patch.object(window, "start_worker") as start:
            window.render(self.observed())
            window.render(self.observed())
            target = window.ready_target
            self.assertIsNotNone(target)
            refresh = Future()
            window.pending = refresh
            window.queue_request(target, muted=True)
            self.assertIsNotNone(window.request)
            start.assert_not_called()

            self.ae7_hardware("AE-5", "0051")
            refresh.set_result(self.observed())
            window.refreshed(refresh)
            self.assertIsNone(window.request)
            self.assertFalse(window.scale.is_sensitive())
            self.assertFalse(window.mute.is_sensitive())

            self.ae7_hardware("AE-7", "0081", "0010")
            window.render(self.observed())
            window.render(self.observed())
            self.assertTrue(window.mute.is_sensitive())
            window.start_request()
            start.assert_not_called()

    def test_catalogue_families_and_demo(self):
        from sbae9kit import boards as upstream
        self.assertIs(audio.boards, boards)
        self.assertIs(audio.ae7.boards, boards)
        self.assertEqual(len(boards.MODELS["ae7"].features), 23)
        self.assertNotIn("zxr", upstream.MODELS)
        self.assertIs(audio.ae9.find_cards, upstream.find_cards)
        self.assertIs(audio.ae9.MODELS, upstream.MODELS)
        self.assertTrue(audio.creative_audio_node({"alsa.id": "ZxR"}))
        self.assertFalse(audio.creative_audio_node({"alsa.id": "ZxR", "node.virtual": True}))
        self.assertFalse(audio.creative_audio_node({"alsa.id": "ZxR", "alsa.driver_name": "snd_hda_intel"}))
        with self.assertRaises(TypeError):
            boards.Card(2, "ZxR", boards.MODELS["zxr"], "", None, "", "/", True)
        for key in ("ae7", "ae9", "zxr"):
            model = boards.MODELS[key]
            self.assertEqual(model.driver, boards.AE)
            self.assertIs(boards.model_by_card_id(model.card_id.swapcase()), model)
            self.assertIs(boards.model_by_name(model.short), model)
            self.assertIs(boards.model_by_subsys(model.subsys[0]), model)
            snap = audio.demo(key)
            self.assertTrue(snap.simulated)
            self.assertEqual(snap.card.key, key)
            self.assertIsNone(snap.playback_target())
        with self.assertRaises(ValueError):
            audio.demo("sbz")
        self.mixer.assert_not_called()

    def test_no_saved_preference_or_cached_target_after_index_reuse(self):
        target = SimpleNamespace(alsa="ZxR", pci="0000:07:00.0")
        self.assertIsNotNone(audio.alsa_target_card(target, "zxr"))
        self.assertEqual(boards.refresh().key, "zxr")
        (self.root / "sys/class/sound/card2/id").unlink()
        self.assertIsNone(audio.alsa_target_card(target, "zxr"))
        self.ae7_route()
        self.assertEqual(boards.current().key, "ae7")
        self.assertIsNone(audio.alsa_target_card(target, "zxr"))
        self.make_card(1, "AE9", "Sound Blaster AE-9", "0071", "0010", "08")
        self.assertIsNone(boards.find_card(prefer="ae7"))
        self.assertIsNone(boards.current())

    def test_ca0132_codec_never_becomes_a_creative_target(self):
        from sbae9kit import boards as upstream
        for key, codec in (("zxr", "11020033"), ("ae7", "11020081")):
            if key == "ae7":
                self.ae7_route()
            card = boards.find_cards()[0]
            driver = self.root / "sys/class/sound/card2/device/driver"
            driver.unlink()
            driver.symlink_to(self.root / "drivers/snd_hda_intel")
            path = self.root / "proc/asound" / card.id / "codec#0"
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"Vendor Id: 0x11020011\nSubsystem Id: 0x{codec}\n")
            host, = upstream.find_cards(root=str(self.root), drivers=(upstream.CA0132,))
            self.assertEqual((host.key, host.driver), (key, upstream.CA0132))
            self.assertFalse(boards.confirmed(replace(card, model=host.model)))
            self.assertEqual(boards.find_cards(), [])
            target = SimpleNamespace(alsa=card.id, pci="0000:07:00.0")
            with patch.object(boards, "find_cards", return_value=[host]):
                self.assertIsNone(audio.observe_audio().card)
                self.assertIsNone(audio.alsa_target_card(target, key))
            driver.unlink()
            driver.symlink_to(self.root / "drivers" / boards.DRIVER)
        self.mixer.assert_not_called()

    def test_shared_subsystem_requires_independent_model_and_consistent_evidence(self):
        (self.root / "sys/class/sound/card2/device/subsystem_device").write_text("0010")
        (self.root / "sys/class/sound/card2/id").write_text("SB")
        names = self.root / "proc/asound/cards"
        names.write_text("2 [SB]: SB - Sound Blaster Z\n")
        self.assertEqual(boards.find_cards(), [])
        with patch.object(boards, "read_card_model", return_value="Sound Blaster ZxR"):
            card, = boards.detect_cards()
        self.assertEqual((card.key, card.source, card.codec_subsystem, card.identity_conflict),
                         ("zxr", "card_model", None, False))
        names.write_text("2 [SB]: SB - AE7 / ZxR\n")
        conflict, = boards.find_cards()
        self.assertTrue(conflict.identity_conflict)
        self.assertIsNone(conflict.codec_subsystem)
        self.assertIsNone(boards.find_card())
        self.assertIsNone(audio.observe_audio().card)
        self.mixer.assert_not_called()

    def test_creative_zxr_requires_ae_driver_even_with_matching_pci_and_name(self):
        self.assertEqual(set(audio.DEMO_CARDS), {"zxr", "ae7", "ae9"})
        self.assertEqual(boards.model_by_subsys(0x0033).key, "zxr")
        self.assertEqual([card.key for card in boards.find_cards()], ["zxr"])
        driver = self.root / "sys/class/sound/card2/device/driver"
        driver.unlink()
        driver.symlink_to(self.root / "drivers/snd_hda_intel")
        self.assertEqual(boards.find_cards(), [])
        self.assertIsNone(audio.observe_audio().card)
        self.mixer.assert_not_called()

    def test_ambiguous_creative_card_still_counts_in_the_multiple_card_guard(self):
        (self.root / "sys/class/sound/card2/id").write_text("AE5")
        self.make_card(1, "AE7", "Sound Blaster AE-7", "0081", "0010", "08")
        snap = audio.observe_audio()
        self.assertIsNone(snap.card)
        self.assertIn("Plusieurs", snap.status)
        self.mixer.assert_not_called()

    def test_zxr_simulated_stereo_never_falls_back_to_one_channel(self):
        self.configured()
        name = audio.MASTER
        send = Mock(return_value=0)
        self.assertEqual(self.handle.get(name), 70)
        self.assertEqual(self.handle.get(name, channels=True), (70, 65))
        for value in (True, -1, 91, (12,), (0, False), (10, 91)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.handle.set(name, value, write=send)
        self.values[name] = (70,)
        with self.assertRaises(mixer.AlsaError):
            self.handle.set(name, 0, write=send)
        send.assert_not_called()
        self.values[name] = (70, 65)
        self.handle.set(name, (0, 90), write=send)
        send.assert_called_once()
        self.assertEqual(self.handle.get(name, channels=True), (0, 90))

    def test_zxr_mic_permission_lost_during_preparation_blocks_emission(self):
        self.configured()
        target = self.observed().capture_target("mic")

        def prepare(name, value, *, write):
            self.handle.controls[name].writable = False
            write(None, None)

        self.handle.set.side_effect = prepare
        _, error = audio.change_capture(target, key="volume", value=40)
        self.assertIsNotNone(error)
        self.handle.set.assert_called_once()
        audio.CURRENT.get().write_alsa_bound.assert_not_called()
        self.assertEqual(self.values[audio.ZXR_MIC_LEVEL], (80, 78))

    def test_zxr_identity_change_during_alsa_preparation_blocks_emission(self):
        self.configured()
        self.control(boards.CARD_MODEL, mixer.TYPE_ENUMERATED, 0,
                     items=("Sound Blaster ZxR", "Sound Blaster AE-7"))
        target = self.observed().playback_target()
        self.assertIsNotNone(target)

        def prepare_then_send(name, value, *, write):
            self.values[boards.CARD_MODEL] = 1
            write(None, None)
            self.values[name] = value

        self.handle.set.side_effect = prepare_then_send
        after, error = audio.change_playback(target, percent=70)
        self.assertIsNotNone(error)
        self.assertIsNone(after.playback_target())
        self.assertEqual(self.values[audio.MASTER], (70, 65))
        audio.CURRENT.get().write_alsa_bound.assert_not_called()

    def control(self, name, kind, value, *, items=(), inactive=False, count=1, minimum=0, maximum=90):
        self.handle.controls[name] = mixer.Control(
            name=name, numid=max((c.numid for c in self.handle.controls.values()), default=0) + 1,
            type=kind, count=count, min=minimum, max=maximum,
            items=list(items), inactive=inactive,
        )
        self.values[name] = value

    def pcm(self, number, direction, sample="closed", *, state=None, alsa="ZxR"):
        pcm = self.root / f"proc/asound/{alsa}/pcm{number}{direction}/sub0/hw_params"
        pcm.parent.mkdir(parents=True, exist_ok=True)
        pcm.write_text(sample)
        if state is not None:
            (pcm.parent / "status").write_text(f"state: {state}\n")

    @staticmethod
    def device():
        return {"id": 20, "type": "PipeWire:Interface:Device", "info": {
            "props": {"api.alsa.card": 2, "device.bus-path": "pci-0000:07:00.0", "object.serial": 120},
        }}

    @staticmethod
    def node(ident, number, *, capture=False, rate=None):
        stream = "capture" if capture else "playback"
        kind = "Source" if capture else "Sink"
        return {"id": ident, "type": "PipeWire:Interface:Node", "info": {
            "props": {"media.class": f"Audio/{kind}", "node.name": f"fixture-{ident}", "device.id": 20,
                      "alsa.driver_name": "SB-ZxR", "api.alsa.pcm.device": number, "object.serial": ident + 100,
                      "api.alsa.pcm.stream": stream, "audio.channels": 2},
            "params": {"Format": [{"rate": rate, "channels": 2, "format": "S32LE"}]} if rate else {},
        }}

    def ae9_pcm_graph(self):
        self.make_card(1, "AE9", "Sound Blaster AE-9", "0071", "0010", "08")
        card = next(card for card in boards.find_cards() if card.key == "ae9")
        self.enterContext(patch.object(boards, "find_cards", return_value=[card]))
        device = self.device()
        device["info"]["props"].update({"api.alsa.card": 1, "device.bus-path": "pci-0000:08:00.0"})
        device["info"]["params"] = {"Profile": [{"index": 1}]}
        self.graph = [device]
        for node, pcm, capture in ((21, 0, False), (22, 4, False), (23, 0, True),
                                   (24, 1, True), (25, 2, True), (26, 3, True)):
            self.pcm(pcm, "c" if capture else "p", "format: S32_LE\nchannels: 2\nrate: 48000\n",
                     state="RUNNING", alsa="AE9")
            endpoint = self.node(node, pcm, capture=capture, rate=48000)
            endpoint["info"]["props"].update({"alsa.driver_name": audio.ae9.DRIVER, "api.alsa.path": f"hw:AE9,{pcm}"})
            endpoint["info"]["state"] = "running"
            endpoint["info"]["params"]["Format"][0].update(
                mediaType="audio", mediaSubtype="raw", position=["FL", "FR"])
            client = {"id": node + 20, "type": "PipeWire:Interface:Node",
                      "info": {"state": "running", "props": {
                          "media.class": "Stream/Input/Audio" if capture else "Stream/Output/Audio",
                          "object.serial": node + 40}}}
            self.graph.extend((endpoint, client))
            source, sink = (node, client["id"]) if capture else (client["id"], node)
            for offset, channel in enumerate(("FL", "FR")):
                first = 1000 + node * 10 + offset * 3
                self.graph.extend((
                    {"id": first, "type": "PipeWire:Interface:Port", "info": {"props": {"audio.channel": channel, "node.id": source}}},
                    {"id": first + 1, "type": "PipeWire:Interface:Port", "info": {"props": {"audio.channel": channel, "node.id": sink}}},
                    {"id": first + 2, "type": "PipeWire:Interface:Link", "info": {
                        "output-node-id": source, "input-node-id": sink, "state": "active",
                        "output-port-id": first, "input-port-id": first + 1}},
                ))
        self.graph.append({"id": 32, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
                           "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "fixture-22"}}]})
        for name, kind, value, items in (
                ("Head Unit Output", mixer.TYPE_ENUMERATED, 0, ("Speakers", "Headphones")),
                (audio.MASTER, mixer.TYPE_INTEGER, 134, ()),
                (audio.MASTER_SWITCH, mixer.TYPE_BOOLEAN, True, ()),
                ("Card Answering", mixer.TYPE_BOOLEAN, True, ())):
            self.control(name, kind, value, items=items, maximum=254)
            self.handle.controls[name].iface = 2
        self.control(boards.CARD_MODEL, mixer.TYPE_ENUMERATED, 0, items=("Sound Blaster AE-9",))
        self.handle.controls[boards.CARD_MODEL].iface = 0
        self.handle.controls[boards.CARD_MODEL].writable = False
        self.handle.controls["Card Answering"].writable = False
        self.control("IEC958 Playback Default", mixer.TYPE_IEC958, None)
        iec958 = self.handle.controls["IEC958 Playback Default"]
        iec958.iface, iec958.device = 3, 4
        self.handle.get_iec958.return_value = bytes(24)
        self.enterContext(patch.object(audio.shutil, "which", return_value="/usr/bin/pw-record"))

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_capture_pcm_activity_keeps_playback_and_connector_widgets(self):
        self.ae9_pcm_graph()
        app = Gtk.Application(application_id="org.openblaster.TestMeterLayout",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = Overview(app, True, (1360, 900))
        self.addCleanup(win.close)
        for meter in (win.meter, win.playback_meter, win.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        snap = self.observed()
        win.render(snap)
        win.present()
        settle()
        for page in ("overview", "playback", "mixer", "recording"):
            win.show_page(page)
            win.render(snap)
            panels, art, connector = win.panels, win.card_art, win.connector_art
            card = replace(snap.card, capture_formats=dict(snap.card.capture_formats,
                           line=(None, None)), capture=None,
                           ae9_running_pcms=snap.card.ae9_running_pcms - {"pcm3c"})
            win.render(replace(snap, card=card))
            self.assertEqual(win.panels, panels)
            self.assertIs(win.card_art, art)
            self.assertIs(win.connector_art, connector)
            changed = replace(card, driver_observed_date="2026-12-20")
            win.render(replace(snap, card=changed))
            self.assertEqual(win.panels, panels)
            with patch.object(win, "place_detail_grids", wraps=win.place_detail_grids) as layout:
                win.on_frame()
                win.on_frame()
                self.assertLessEqual(layout.call_count, 1)
        win.show_page("diagnostic")
        self.assertEqual(win.observation_date_widgets[0].get_label(), "2026-12-20")
        panels = win.panels
        win.render(replace(snap, card=replace(changed, driver_observed_date="2026-12-21")))
        self.assertIs(win.panels, panels)
        self.assertEqual(win.observation_date_widgets[0].get_label(), "2026-12-21")

    def test_ae9_renew_observation_even_when_node_id_survives(self):
        self.ae9_pcm_graph()
        parent = self.graph[0]["info"]
        previous = self.observed()
        for obj, key, value in (
                (parent["props"], "object.serial", 901),
                (parent["params"]["Profile"][0], "index", 4),
                (parent["params"], "Route", [{"index": 2, "name": "analog-input"}])):
            obj[key] = value
            current = self.observed()
            self.assertIsNotNone(current.capture_meter_target("mic"))
            self.assertNotEqual(previous.capture_meter_target("mic"), current.capture_meter_target("mic"))
            self.assertNotEqual(previous.ae9_playback_monitor(), current.ae9_playback_monitor())
            previous = current
        self.graph[-1]["metadata"].append({"subject": 0, "key": "default.audio.source",
                                           "value": {"name": "fixture-26"}})
        changed = self.observed()
        self.assertEqual(changed.session.default_capture, "line")
        self.assertNotEqual(previous.capture_meter_target("mic"), changed.capture_meter_target("mic"))
        self.assertEqual(changed.capture_meter_target("mic").serial, 123)
        parent["params"].clear()
        self.assertIsNone(self.observed().capture_meter_target("mic"))

    def test_ae9_acm_meter_target_at_rest(self):
        self.ae9_pcm_graph()
        info = next(row["info"] for row in self.graph if row["id"] == 23)
        info["state"] = "suspended"
        info["params"].pop("Format")
        self.graph = [row for row in self.graph if row["id"] != 43 and
                      row.get("info", {}).get("input-node-id") != 43]
        self.pcm(0, "c", alsa="AE9")
        snapshot = self.observed()
        self.assertNotIn(23, snapshot.session.capture_client_nodes)
        self.assertNotIn("pcm0c", snapshot.card.ae9_running_pcms)
        self.assertEqual(snapshot.capture_meter_target("mic"), snapshot.capture_source("mic").target)

    def test_ae9_capture_reasons_and_graph_proof(self):
        self.ae9_pcm_graph()
        info = {r["id"]: r["info"] for r in self.graph if "info" in r}
        for obj, key, value, reason in (
                (info[23], "state", "error", "Error reported by PipeWire"),
                (info[23]["params"]["Format"][0], "channels", 1, "Mono source"),
                (info[23]["params"], "Props", [{"mute": True}], "Input muted")):
            with self.subTest(reason=reason), patch.dict(obj, {key: value}):
                snap = self.observed()
                self.assertIsNone(snap.capture_meter_target("mic"))
                self.assertEqual(snap.ae9_capture_reason("mic"), audio.tr(reason))
        target = self.observed().capture_meter_target("mic")
        self.assertIn(23, self.observed().session.capture_client_nodes)
        self.assertIsNone(self.observed().ae9_capture_reader_state(target, "ours"))
        info[43]["props"].update({"openblaster.meter": True, "openblaster.capture.token": "ours"})
        snap = self.observed()
        self.assertEqual(snap.capture_meter_target("mic"), target)
        self.assertNotIn(23, snap.session.capture_client_nodes)
        self.assertIs(snap.ae9_capture_reader_state(target, "ours"), True)
        for obj, key, value, result in (
                (info[1231]["props"], "audio.channel", "FR", None),
                (info[1231]["props"], "node.id", 42, None),
                (info[1232], "output-node-id", 26, False),
                (info[23]["props"], "object.serial", 91260, False),
                (info[23]["props"], "object.serial", 126, False)):
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}):
                self.assertIs(self.observed().ae9_capture_reader_state(target, "ours"), result)
        self.pcm(0, "c", "format: S16_LE\nchannels: 2\nrate: 48000\n", state="RUNNING", alsa="AE9")
        self.assertIs(self.observed().ae9_capture_reader_state(target, "ours"), False)
        del self.handle.controls[boards.CARD_MODEL]
        self.assertIsNone(self.observed().capture_meter_target("mic"))
        self.handle.set.assert_not_called()

    def test_ae9_line_reader_requires_its_own_stereo_pcm(self):
        self.ae9_pcm_graph()
        info = {r["id"]: r["info"] for r in self.graph if "info" in r}
        info[26]["state"] = "suspended"
        info[26]["params"].pop("Format")
        self.pcm(3, "c", alsa="AE9")
        snapshot = self.observed()
        target = snapshot.capture_meter_target("line")
        self.assertEqual(target, snapshot.capture_source("line").target)
        self.assertEqual(target.serial, 126)
        self.assertIsNone(snapshot.capture_target("line"))
        reader = info[46]["props"]
        reader.update({"openblaster.meter": True, "openblaster.capture.token": "line-reader"})
        self.assertIsNone(self.observed().ae9_capture_reader_state(target, "line-reader"))
        info[26]["state"] = "running"
        for rate in (44100, 48000, 88200, 96000, 192000):
            self.pcm(3, "c", f"format: S32_LE\nchannels: 2\nrate: {rate}\n", state="RUNNING", alsa="AE9")
            info[26]["params"]["Format"] = [{"rate": rate, "channels": 2, "format": "S32LE"}]
            self.assertIs(self.observed().ae9_capture_reader_state(target, "line-reader"), True)
        self.pcm(3, "c", "format: S32_LE\nchannels: 2\nrate: 176400\n", state="RUNNING", alsa="AE9")
        self.assertIs(self.observed().ae9_capture_reader_state(target, "line-reader"), False)
        self.pcm(3, "c", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING", alsa="AE9")
        info[46]["props"].pop("openblaster.capture.token")
        info[43]["props"].update({"openblaster.meter": True, "openblaster.capture.token": "line-reader"})
        self.assertIs(self.observed().ae9_capture_reader_state(target, "line-reader"), False)
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_capture_reader_lifetime_during_navigation_and_resize(self):
        self.ae9_pcm_graph()
        app = Gtk.Application(application_id="org.openblaster.TestCaptureReader", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = Overview(app, True, (960, 900))
        self.addCleanup(win.close)
        win.present()
        settle()
        self.assertTrue(win.get_mapped())
        self.enterContext(patch("recording_meter.session_environment", return_value={}))
        spawn = self.enterContext(patch.object(Gio.SubprocessLauncher, "new")).return_value.spawnv
        spawn.side_effect = lambda _args: Mock()
        source = next(r["info"] for r in self.graph if r["id"] == 23)
        reader = next(r["info"]["props"] for r in self.graph if r["id"] == 43)
        source["state"] = "suspended"
        self.pcm(0, "c", alsa="AE9")
        reader["media.class"] = "inactive"
        self.enterContext(patch.object(win.playback_meter, "start"))
        self.enterContext(patch.object(win.optical_meter, "start"))
        win.render(self.observed())
        meter = win.meter
        old = meter.process
        self.assertIsNotNone(old)
        spawn.assert_called_once()
        win.show_page("recording")
        win.render(self.observed())
        self.assertIs(meter.process, old)
        args, = spawn.call_args.args
        self.assertEqual(args[2], "123")
        self.assertEqual(args[-1], "-")
        self.assertNotIn("node.passive", args[-2])
        for option in ("node.dont-fallback", "node.dont-reconnect", "node.dont-move"):
            self.assertIn(option + "=true", args[-2])
        feed_meter(meter, old)
        self.assertIsNone(meter.levels)
        self.assertEqual(meter.message, audio.tr("Waiting for signal"))
        source["state"] = "running"
        self.pcm(0, "c", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING", alsa="AE9")
        reader.update({"media.class": "Stream/Input/Audio", "openblaster.meter": True,
                       "openblaster.capture.token": meter.capture_token})
        win.render(self.observed())
        self.assertTrue(meter.capture_verified)
        for page in ("overview", "mixer", "recording"):
            win.show_page(page)
            win.render(self.observed())
            self.assertIs(meter.process, old)
            self.assertTrue(meter.capture_verified)
        spawn.assert_called_once()
        stream = old.get_stdout_pipe()
        stream.read_bytes_finish.return_value = GLib.Bytes.new(bytes(4))
        meter.received(stream, None, old)
        self.assertEqual(meter.message, audio.tr("Silence measured"))
        win.observe_resize_geometry(None, 900, 850)
        feed_meter(meter, old)
        self.assertEqual(meter.message, audio.tr("Live measurement"))

        source["props"]["object.serial"] = 91260
        win.render(self.observed())
        old.force_exit.assert_called_once()
        spawn.assert_called_once()
        self.assertIsNone(meter.levels)
        self.assertFalse(meter.trace)
        self.assertNotIn("mic", win.last_capture)
        meter.received(old.get_stdout_pipe(), None, old)
        self.assertIsNone(meter.levels)
        meter.capture_reaped(old, None)
        win.render(self.observed())
        self.assertEqual(meter.target.serial, 91260)
        new = meter.process
        reader["openblaster.capture.token"] = meter.capture_token
        win.render(self.observed())
        meter.last_data -= 4_000_000
        GLib.source_remove(meter.watchdog)
        meter.check_samples()
        self.assertEqual(meter.message, audio.tr("Measurement unavailable · no samples received"))
        meter.capture_reaped(new, None)
        win.render(self.observed())
        self.assertIsNone(meter.process)
        self.assertEqual(spawn.call_count, 2)

        win.show_page("overview")
        win.render(self.observed())
        self.assertIsNone(meter.process)
        win.show_page("playback")
        win.render(self.observed())
        self.assertIsNone(meter.process)
        win.show_page("recording")
        win.render(self.observed())
        fresh = meter.process
        self.assertIsNotNone(fresh)
        win.select_capture(None, "line")
        fresh.force_exit.assert_called_once()
        meter.capture_reaped(fresh, None)
        win.render(self.observed())
        line = meter.process
        self.assertIsNotNone(line)
        self.assertEqual(meter.target.serial, 126)
        line_reader = next(r["info"]["props"] for r in self.graph if r["id"] == 46)
        line_reader.update({"openblaster.meter": True, "openblaster.capture.token": meter.capture_token})
        win.render(self.observed())
        self.assertTrue(meter.capture_verified)
        for page in ("overview", "mixer", "recording"):
            win.show_page(page)
            win.render(self.observed())
            self.assertIs(meter.process, line)
            self.assertEqual(win.capture_key, "line")
        win.select_capture(None, "mic")
        line.force_exit.assert_called_once()
        meter.capture_reaped(line, None)
        win.render(self.observed())
        fresh = meter.process
        self.assertIsNotNone(fresh)
        win.dragging = True
        source["params"]["Props"] = [{"mute": True}]
        win.render(self.observed())
        fresh.force_exit.assert_called_once()
        self.assertEqual(meter.message, audio.tr("Input muted"))
        meter.capture_reaped(fresh, None)
        win.dragging = False
        source["params"].pop("Props")
        win.show_page("overview")
        win.show_page("recording")
        win.render(self.observed())
        hidden = meter.process
        self.assertIsNotNone(hidden)
        win.set_visible(False)
        hidden.force_exit.assert_called_once()
        meter.capture_reaped(hidden, None)
        win.render(self.observed())
        self.assertIsNone(meter.process)
        win.present()
        settle()
        win.render(self.observed())
        revoked = meter.process
        self.assertIsNotNone(revoked)
        snapshot = self.observed()
        win.render(replace(snapshot, card=replace(snapshot.card, mixer_readable=False),
                           generation=None))
        revoked.force_exit.assert_called_once()
        meter.capture_reaped(revoked, None)
        win.render(self.observed())
        self.assertIsNone(meter.process)
        win.render(self.observed(generation=8))
        failed = meter.process
        self.assertIsNotNone(failed)
        failed.get_stdout_pipe().read_bytes_finish.return_value = GLib.Bytes.new(b"")
        meter.received(failed.get_stdout_pipe(), None, failed)
        failed.force_exit.assert_called_once()
        self.assertEqual(meter.message, audio.tr("Measurement interrupted or input busy"))
        meter.capture_reaped(failed, None)
        win.render(self.observed(generation=8))
        self.assertIsNone(meter.process)
        win.render(self.observed(generation=9))
        final = meter.process
        self.assertIsNotNone(final)
        win.close_overview()
        final.force_exit.assert_called_once()
        self.assertIsNone(meter.process)
        self.handle.set.assert_not_called()

    def test_ae9_observed_analog_pcm_endpoint_matches_graph(self):
        self.ae9_pcm_graph()
        parent = self.graph[0]["info"]["params"]
        parent["Profile"][0]["name"] = "output:analog-stereo+input:analog-stereo"
        parent["Route"] = [{"index": 2, "direction": "Output", "device": 0,
                            "name": "creative-ae9-speakers"}]
        sink = self.graph[1]["info"]
        sink["props"]["card.profile.device"] = 0
        sink["params"]["Format"][0].update(mediaSubtype="raw", position=["FL", "FR"])
        snapshot = self.observed()
        self.assertEqual(snapshot.card.pcm_endpoint, "pcm0p")
        self.assertEqual(snapshot.session.ae9_analog_channels, ("FL", "FR"))
        window = SimpleNamespace(snapshot=snapshot, capture_key="mic",
            meter=SimpleNamespace(target=None, levels=None, capture_verified=False),
            playback_meter=SimpleNamespace(target=None), optical_meter=SimpleNamespace(target=None))
        states = Overview.ae9_connector_states(window)
        self.assertIs(states["front_l"][3], True)
        self.assertIs(states["front_r"][3], True)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_default_line_and_explicit_microphone_selection(self):
        self.ae9_pcm_graph()
        defaults = self.graph[-1]["metadata"]
        defaults.append({"subject": 0, "key": "default.audio.source",
                         "value": {"name": "fixture-26"}})
        app = Gtk.Application(application_id="org.openblaster.TestAe9CaptureChoice",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (960, 900))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        window.render(self.observed())
        self.assertEqual(window.capture_key, "line")
        window.show_page("recording")
        window.select_capture(None, "mic")
        self.assertFalse(window.follow_capture)
        defaults[-1]["value"]["name"] = "fixture-24"
        window.render(self.observed())
        for page in ("overview", "mixer", "recording"):
            window.show_page(page)
            window.render(self.observed())
            self.assertEqual(window.capture_key, "mic")
        self.assertEqual(window.snapshot.session.default_capture, "optical")
        self.handle.set.assert_not_called()

    def test_ae9_suspended_f_n_and_passive_diagnostics(self):
        self.ae9_pcm_graph()
        # Reduced audit replay. The omitted device.id is supplied by the double.
        base = deepcopy(self.graph)
        for number, count, values in ((0, 6, (3, 4, 0, 0, 0, 0)), (4, 2, (0, 0))):
            ctl = mixer.Control(100 + number, "Playback Channel Map", mixer.TYPE_INTEGER, count,
                                max=36, iface=3, device=number, writable=False)
            self.handle.controls[ctl.identity] = ctl
            self.values[ctl.identity] = values
        self.control("Driver Health", mixer.TYPE_INTEGER, (0,) * 9, count=9, maximum=2147483646)
        self.handle.controls["Driver Health"].writable = False
        self.handle.by_numid = {c.numid: c for c in self.handle.controls.values()}
        for sink, mic, line, mix, optical, counters in (
                ((45, 3721), (74, 3723), (103, 3724), (70, 3725), (71, 3726), (832, 5)),
                ((73, 91258), (118, 91260), (45, 91261), (119, 91262), (121, 91263), (6156, 6))):
            self.graph = [deepcopy(base[0])]
            self.graph[0]["info"]["props"]["object.serial"] = 3707
            for old, (ident, serial) in ((21, sink), (23, mic), (26, line), (25, mix), (24, optical)):
                row = deepcopy(next(r for r in base if r["id"] == old))
                row["id"] = ident
                row["info"]["props"]["object.serial"] = serial
                if old != 21:
                    row["info"]["state"] = "suspended"
                    self.pcm(row["info"]["props"]["api.alsa.pcm.device"], "c", alsa="AE9")
                self.graph.append(row)
            self.values["Driver Health"] = (0,) * 5 + counters + (86, 0)
            snap = self.observed()
            self.assertIsNone(snap.session.default_capture)
            self.assertEqual(snap.session.analog_node, sink[0])
            self.assertEqual(snap.capture_source("line").target.node_id, line[0])
            self.assertEqual(snap.capture_source("mic").target.serial, mic[1])
            for key in audio.ae9_card.CAPTURE_PCMS:
                source = snap.capture_source(key)
                self.assertEqual(source.state, "suspended")
                self.assertEqual(snap.capture_meter_target(key), source.target)
            self.assertEqual(dict(snap.card.ae9_diagnostics), {
                "pcm0p": (3, 4, 0, 0, 0, 0), "pcm4p": (0, 0), "health": self.values["Driver Health"]})
        self.values["Driver Health"] = (0,) * 9
        self.assertEqual(dict(self.observed().card.ae9_diagnostics)["health"], (0,) * 9)
        self.values["Card Answering"] = False
        self.assertFalse(self.observed().ae9_observation_ready())
        self.handle.set.assert_not_called()

    def test_ae9_command_barrier_on_observed_graph(self):
        original_detector = boards.find_cards
        self.ae9_pcm_graph()
        first = self.observed()
        target = first.capture_meter_target("mic")
        self.assertIsNone(audio.alsa_target_card(target, "ae9"))
        self.assertIsNone(audio.alsa_target_card(target, "ae7"))
        parent = self.graph[0]["info"]["params"]
        parent["Profile"][0]["name"] = "output:analog-stereo+input:analog-stereo"
        parent["Route"] = [{"index": 2, "direction": "Output", "device": 0,
                            "name": "creative-ae9-speakers"}]
        self.graph[1]["info"]["props"]["card.profile.device"] = 0
        observed = self.observed()
        card = replace(observed.card, module=audio.ae9.DRIVER, ae9_running_pcms=frozenset())
        known = replace(observed, card=card)
        self.assertIsNone(card.module_build_id)
        self.assertIsNone(known.ae9_playback_monitor())
        self.assertIsNone(known.session.playback_route)
        for family in ("playback", "capture", "route"):
            self.assertIsNone(known.ae9_command_blocker(known, family))
        self.assertEqual(known.session.ae9_analog_route.output, "Enceintes")
        self.assertIsNone(known.playback_target())
        self.assertIsNone(known.capture_target("mic"))
        self.assertIsNone(audio.alsa_target_card(target, "ae9"))
        for changes in (dict(module="snd_hda_codec_ca0132"), dict(subsystem_id="1102:0073"),
                        dict(pci_id="9999:0010"), dict(ae9_model_confirmed=False), dict(mixer_readable=False)):
            sample = replace(known, card=replace(card, **changes))
            self.assertIn(sample.ae9_command_blocker(sample, "playback"), ("module", "identity"))
        for candidate in (replace(known, generation=8), replace(known, card=None),
                          replace(known, simulated=True), replace(known, card=replace(card, alsa="AE9_1")),
                          replace(known, card=replace(card, module_srcversion="changed")),
                          replace(known, session=replace(known.session, ae9_analog_route=None))):
            self.assertIn(candidate.ae9_command_blocker(known, "playback"), ("identity", "changed"))
        changed = replace(known, session=replace(known.session, graph_rate=96000, applications=()))
        self.assertIsNone(changed.ae9_command_blocker(known, "playback"))
        for family in ("mixer", "clock", "profile", "phantom", "iec958", "preset", "unknown"):
            self.assertTrue(known.ae9_command_blocker(known, family))
        self.assertEqual(known.ae9_command_blocker(known, "processing"), "dsp")
        parent["Route"][0]["name"] = "creative-ae9-headphones"
        moved = replace(self.observed(), card=card)
        self.assertEqual(moved.ae9_command_blocker(known, "playback"), "changed")
        self.assertEqual(moved.ae9_command_blocker(moved, "playback"), "transition")
        self.assertIsNone(moved.card.processing)
        self.assertEqual(moved.session.ae9_analog_route.output, "Casque")
        for prop, value in (("subsystem_device", "0073"), ("subsystem_vendor", "ffff"), ("device", "ffff")):
            path = self.root / "sys/class/sound/card1/device" / prop
            original = path.read_text()
            path.write_text(value)
            with patch.object(boards, "find_cards", original_detector):
                detected = next(c for c in boards.find_cards() if c.index == 1)
                self.assertFalse(boards.confirmed(detected))
            path.write_text(original)
        with patch.object(audio.ae9, "reload_notice_active", return_value=True):
            self.assertIsNone(audio.observe_audio().card)
        self.handle.set.assert_not_called()
        self.handle.set_iec958.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_queue_refuses_stale_and_fabricated_targets(self):
        self.ae9_pcm_graph()
        app = Gtk.Application(application_id="org.openblaster.TestRefused", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = Overview(app, True, (960, 900))
        self.addCleanup(win.close)
        with patch.object(audio.shutil, "which", return_value=None):
            win.render(self.observed())
        target = win.snapshot.capture_meter_target("mic")
        with patch.object(win, "worker", Mock()), patch.object(win, "start_request") as start:
            for setting in ("phantom", "iec958", "profile", "preset", "monitor"):
                win.queue_request(target, setting=setting, value=True)
                self.assertIsNone(win.request)
                self.assertTrue(win.write_message)
            start.assert_not_called()
        with patch.object(win, "start_worker") as send:
            win.request = replace(target, model="ae7"), {"key": "phantom", "value": True}
            win.start_request()
            send.assert_not_called()
            self.assertIsNone(win.request)
        self.handle.set.assert_not_called()
        self.handle.set_iec958.assert_not_called()

    def test_ae9_surround_meter_uses_output_layout_even_with_stereo_stream(self):
        self.ae9_pcm_graph()
        sink = self.graph[1]["info"]
        layout = audio.ae9_card.SURROUND_CHANNELS
        sink["params"]["Format"][0].update(channels=6, mediaSubtype="raw", position=list(layout))
        self.pcm(0, "p", "format: S32_LE\nchannels: 6\nrate: 48000\n", state="RUNNING", alsa="AE9")
        snapshot = self.observed()
        self.assertEqual(snapshot.session.ae9_analog_channels, ("FL", "FR"))
        monitor = snapshot.ae9_playback_monitor()
        self.assertIsNotNone(monitor)
        self.assertEqual(monitor.channels, layout)
        sink["params"]["Format"][0]["position"] = ["FL", "FR", "RL", "RR", "FC", "LFE"]
        reordered = self.observed().ae9_playback_monitor()
        self.assertEqual(reordered.channels, layout)
        self.assertNotEqual(reordered, monitor)
        sink["params"]["Format"][0]["position"] = ["FL", "FR", "RL", "RR", "FC", "FC"]
        self.assertIsNone(self.observed().ae9_playback_monitor())
        fmt = sink["params"]["Format"][0]
        fmt.update(position=list(layout), mediaSubtype="iec958")
        self.assertIsNone(self.observed().ae9_playback_monitor())
        fmt.update(mediaSubtype="raw", rate=96000)
        self.assertIsNone(self.observed().ae9_playback_monitor())
        self.pcm(0, "p", "format: S32_LE\nchannels: 6\nrate: 96000\n",
                 state="RUNNING", alsa="AE9")
        self.assertNotEqual(self.observed().ae9_playback_monitor(), monitor)
        fmt.pop("position")
        self.assertIsNone(self.observed().ae9_playback_monitor())
        self.handle.set.assert_not_called()

    def test_ae9_meters_follow_linked_pcm_not_the_default(self):
        self.ae9_pcm_graph()
        snap = self.observed()
        self.assertEqual(snap.session.default_output, "optique")
        self.assertEqual(snap.ae9_playback_monitor().serial, 121)
        self.assertEqual(snap.ae9_playback_monitor(optical=True).serial, 122)
        disabled = replace(snap, card=replace(snap.card, settings=dict(
            snap.card.settings, optical=audio.Setting(False, (False, True), False))))
        self.assertIsNone(disabled.ae9_playback_monitor(optical=True))
        for key, serial in (("mic", 123), ("optical", 124), ("what_u_hear", 125), ("line", 126)):
            self.assertEqual(snap.capture_source(key).target.serial, serial)
            self.assertEqual(snap.capture_meter_target(key), snap.capture_source(key).target)
            self.assertIsNone(snap.capture_target(key))
        with patch.object(self.handle.controls["IEC958 Playback Default"], "device", 5):
            self.assertIsNone(self.observed().ae9_playback_monitor(optical=True))
        with patch.object(self.handle, "get_iec958", Mock(side_effect=OSError("illisible"))):
            self.assertIsNone(self.observed().ae9_playback_monitor(optical=True))
        optical_node = next(row for row in self.graph if row["id"] == 22)
        optical_format = optical_node["info"]["params"]["Format"][0]
        with patch.dict(optical_format, {"mediaSubtype": "iec958"}):
            self.assertIsNone(self.observed().ae9_playback_monitor(optical=True))
        optical_format["format"] = "S16LE"
        self.pcm(4, "p", "format: S16_LE\nchannels: 2\nrate: 48000\n", state="RUNNING", alsa="AE9")
        self.assertEqual(self.observed().ae9_playback_monitor(optical=True).serial, 122)
        for row in self.graph:
            if row["id"] == 21:
                row["info"]["props"]["object.serial"] = 500
            elif row["id"] == 45:
                row["info"]["props"]["openblaster.meter"] = True
        self.handle.get_iec958.return_value = b"\x02" + bytes(23)
        moved = self.observed()
        self.assertEqual(moved.ae9_playback_monitor().serial, 500)
        self.assertIsNone(moved.ae9_playback_monitor(optical=True))
        self.assertEqual(moved.capture_meter_target("what_u_hear"), snap.capture_source("what_u_hear").target)
        self.pcm(2, "c", "format: S32_LE\nchannels: 6\nrate: 48000\n", state="RUNNING", alsa="AE9")
        next(row for row in self.graph if row["id"] == 45)["info"]["props"].pop("openblaster.meter")
        self.assertIsNone(self.observed().capture_meter_target("what_u_hear"))
        self.pcm(0, "p", "format: DSD_U32_BE\nchannels: 2\nrate: 88200\n", state="RUNNING", alsa="AE9")
        self.assertIsNone(self.observed().ae9_playback_monitor())
        self.assertIsNone(replace(snap, generation=None).capture_meter_target("mic"))
        self.graph[1]["info"]["props"]["api.alsa.path"] = "hw:2,0"
        changed = self.observed()
        self.assertIsNone(changed.ae9_playback_monitor(optical=True))
        self.assertIsNone(changed.capture_meter_target("mic"))
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_connectors_require_independent_pcm_and_physical_route_evidence(self):
        self.ae9_pcm_graph()
        app = Gtk.Application(application_id="org.openblaster.TestAe9ConnectorEvidence",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))

        with patch.object(audio.shutil, "which", return_value=None):
            snapshot = self.observed()
            window.render(snapshot)
            window.playback_meter.start.assert_not_called()
            window.optical_meter.start.assert_not_called()
        ports = window.connector_states("ae9")
        # A live stereo link to PCM 0 plus the ALSA request is not a physical readback.
        self.assertEqual(ports["front_l"], (True, None, None, None))
        self.assertEqual(ports["front_r"], (True, None, None, None))
        # The independent optical PCM and stereo links prove transport without a meter.
        self.assertEqual(ports["optical_out"], (True, None, None, True))
        self.assertEqual(ports["line_l"], (False, None, None, True))
        self.assertEqual(ports["line_r"], (False, None, None, True))
        self.assertIsNone(ports["acm_combo"][3])
        self.assertIsNone(ports["acm_mic"][3])

        self.control("Head Unit 3.5mm Phones Plugged", mixer.TYPE_BOOLEAN, True)
        self.handle.controls["Head Unit 3.5mm Phones Plugged"].iface = 2
        self.handle.controls["Head Unit 3.5mm Phones Plugged"].writable = False
        self.values["Head Unit Output"] = 1
        self.handle.get_iec958.return_value = b"\x02" + bytes(23)
        window.render(self.observed())
        ports = window.connector_states("ae9")
        self.assertEqual(ports["front_l"], (False, None, None, None))
        self.assertEqual(ports["acm_hp35"], (None, None, True, None))
        self.assertEqual(ports["acm_hp63"], (None, None, None, None))
        self.assertIsNone(ports["optical_out"][3])
        self.assertIsNone(window.ready_target)
        self.assertIsNone(window.ready_optical)
        self.handle.set.assert_not_called()

    def test_ae9_announced_output_and_mono_master_do_not_arm_writes(self):
        self.ae9_pcm_graph()
        first = self.observed()
        self.assertEqual(first.card.requested_output, "Enceintes")
        self.assertEqual(audio.playback_level(first), (10, False))
        self.values.update({"Head Unit Output": 1, audio.MASTER: 254, audio.MASTER_SWITCH: False})
        requested = self.observed()
        self.assertEqual(requested.card.requested_output, "Casque")
        self.assertEqual(audio.playback_level(requested), (100, True))
        self.assertEqual(first.ae9_playback_monitor(), requested.ae9_playback_monitor())
        self.assertIsNone(requested.playback_target())
        self.assertEqual(audio.choices_for(requested, "output"), ())
        self.assertIsNone(audio.playback_gains(requested))
        route = audio.PlaybackRoute(21, 121, "analog-output", 1, "Casque", True, True,
                                    device_id=20, device_serial=120, profile_device=0, active_index=1,
                                    profile_confirmed=True)
        old = audio.PlaybackTarget("AE9", requested.card.pci, route, True, True, 6, "ae9")
        for target in (old, replace(old, generation=7)):
            with patch.object(audio, "observe", return_value=requested):
                self.assertIsNotNone(audio.change_setting(target, setting="output", value="Enceintes")[1])
                self.assertIsNotNone(audio.change_playback(target, percent=25)[1])
                self.assertIsNotNone(audio.change_playback(target, muted=False)[1])
        for raw, expected in ((0, (0, True)), (255, (None, True)), (True, (None, True))):
            self.values[audio.MASTER] = raw
            self.assertEqual(audio.playback_level(self.observed()), expected)
        self.values.update({"Head Unit Output": 0, audio.MASTER: 134})
        restored = self.observed()
        self.assertEqual((restored.card.requested_output, audio.playback_level(restored)), ("Enceintes", (10, True)))
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_gtk_surround_meters_follow_profile_rate_and_node(self):
        self.ae9_pcm_graph()
        app = Gtk.Application(application_id="org.openblaster.TestAe9SurroundMeters",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = Overview(app, True, (1360, 900))
        self.addCleanup(win.close)
        self.enterContext(patch.object(win.meter, "start"))
        self.enterContext(patch("recording_meter.session_environment", return_value={}))
        spawn = self.enterContext(patch.object(Gio.SubprocessLauncher, "new")).return_value.spawnv
        spawn.side_effect = lambda _argv: Mock()
        win.render(self.observed())
        stereo = win.playback_meter.process
        self.assertEqual(len(win.playback_widgets[0][0].rails), 2)
        sink = self.graph[1]["info"]
        parent = self.graph[0]["info"]["params"]["Profile"][0]
        parent["index"] = 4
        layout = audio.ae9_card.SURROUND_CHANNELS
        fmt = sink["params"]["Format"][0]
        fmt.update(channels=6, position=list(layout))
        self.pcm(0, "p", "format: S32_LE\nchannels: 6\nrate: 48000\n",
                 state="RUNNING", alsa="AE9")
        win.render(self.observed())
        stereo.force_exit.assert_called_once()
        surround = win.playback_meter.process
        self.assertIsNot(surround, stereo)
        self.assertIsNone(win.playback_meter.levels)
        samples = (16000, 8000, 4000, 2000, 1000, 500)
        stream = surround.get_stdout_pipe()
        stream.read_bytes_finish.return_value = GLib.Bytes.new(struct.pack("<6h", *samples))
        win.playback_meter.sample_time -= win.playback_meter.sample_interval
        win.playback_meter.received(stream, None, surround)
        expected = tuple(20 * math.log10(value / 32768) for value in samples)
        for page in ("overview", "playback", "mixer"):
            win.show_page(page)
            win.render(self.observed())
            self.assertIs(win.playback_meter.process, surround)
            display = win.playback_widgets[0][0]
            self.assertEqual(tuple(value for value, _ in display.values), expected)
            self.assertEqual(len(display.rails), 6)
        panels = win.panels
        win.observe_resize_geometry(None, 1400, 900)
        fmt["rate"] = 96000
        self.pcm(0, "p", "format: S32_LE\nchannels: 6\nrate: 96000\n",
                 state="RUNNING", alsa="AE9")
        win.render(self.observed())
        surround.force_exit.assert_called_once()
        self.assertEqual(win.panels, panels)
        self.assertEqual(win.playback_meter.target.rate, 96000)
        self.assertIsNone(win.playback_meter.levels)
        self.assertTrue(all(value is None for value, _ in display.values))
        win.resize_animation_at -= overview.RESIZE_QUIET_US
        win.resume_resize_animations()
        win.playback_meter.received(stream, None, surround)
        self.assertIsNone(win.playback_meter.levels)
        fresh = win.playback_meter.process
        sink["props"]["object.serial"] = 501
        win.render(self.observed())
        fresh.force_exit.assert_called_once()
        self.assertEqual(win.playback_meter.target.serial, 501)
        # A stopped client cannot keep the passive monitor alive.
        next(row for row in self.graph if row["id"] == 41)["info"]["state"] = "idle"
        win.render(self.observed())
        self.assertIsNone(win.playback_meter.process)
        self.assertFalse(win.playback_meter.watchdog)
        self.assertFalse(win.playback_meter.retry_timer)
        next(row for row in self.graph if row["id"] == 41)["info"]["state"] = "running"
        fmt.update(rate=48000, channels=2, position=["FL", "FR"])
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n",
                 state="RUNNING", alsa="AE9")
        parent["index"] = 1
        self.values["Head Unit Output"] = 1
        win.render(self.observed())
        self.assertEqual(len(win.playback_widgets[0][0].rails), 2)
        self.assertIsNotNone(win.playback_meter.process)
        win.show_page("recording")
        for meter in (win.playback_meter, win.optical_meter):
            self.assertIsNone(meter.process)
            self.assertFalse(meter.watchdog)
            self.assertFalse(meter.retry_timer)
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_gtk_meters_follow_pcm_replacement_and_pause_presentation(self):
        self.ae9_pcm_graph()
        app = Gtk.Application(application_id="org.openblaster.TestAe9Meters", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        self.enterContext(patch("recording_meter.session_environment", return_value={}))
        launch = self.enterContext(patch.object(Gio.SubprocessLauncher, "new"))
        spawn = launch.return_value.spawnv
        spawn.side_effect = lambda _argv: Mock()
        window.render(self.observed())
        first, optical = window.playback_meter.process, window.optical_meter.process
        self.assertIsNotNone(first)
        self.assertIsNotNone(optical)
        widget = window.playback_widgets[0][0]
        feed_meter(window.optical_meter, optical)
        self.assertEqual(window.optical_display.readouts[0].get_label(), "−18 dBFS")
        feed_meter(window.playback_meter, first)
        self.assertEqual(widget.readouts[0].get_label(), "−18 dBFS")
        window.observe_resize_geometry(None, 1400, 900)
        first.get_stdout_pipe().read_bytes_finish.return_value = GLib.Bytes.new(b"\x00\x20\x00\x10")
        window.playback_meter.sample_time -= window.playback_meter.sample_interval
        window.playback_meter.received(first.get_stdout_pipe(), None, first)
        self.assertEqual(widget.readouts[0].get_label(), "−18 dBFS")
        window.resize_animation_at -= overview.RESIZE_QUIET_US
        window.resume_resize_animations()
        self.assertEqual(widget.readouts[0].get_label(), "−12 dBFS")
        self.assertIs(window.playback_meter.process, first)
        window.show_page("mixer")
        self.assertIs(window.optical_meter.process, optical)
        self.assertFalse(window.master_mixer_scale.is_sensitive())
        mixer_mute = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-sortie-mute")
        self.assertFalse(mixer_mute.is_sensitive())
        self.assertFalse(window.mute.is_sensitive())
        self.assertTrue(all(not button.is_sensitive() for button in window.output_buttons.values()))
        with patch.object(window, "queue_request") as queue:
            window.mute.emit("clicked")
            mixer_mute.emit("clicked")
            window.output_buttons["Casque"].emit("clicked")
            queue.assert_not_called()
        self.graph[1]["info"]["props"]["object.serial"] = 501
        window.render(self.observed())
        self.assertEqual(window.playback_meter.target.serial, 501)
        first.force_exit.assert_called_once()
        feed_meter(window.playback_meter, first)
        self.assertIsNone(window.playback_meter.levels)
        self.assertIs(window.optical_meter.process, optical)
        window.appearance.apply(window, "light")
        window.render(self.observed(), force=True)
        self.assertIs(window.optical_meter.process, optical)
        self.assertFalse(window.master_mixer_scale.is_sensitive())
        window.show_page("recording")
        window.capture_source_buttons["what_u_hear"].emit("clicked")
        self.assertIsNone(window.meter.process)
        self.assertIsNone(window.playback_meter.process)
        self.assertIsNone(window.optical_meter.process)
        disabled = self.observed()
        disabled = replace(disabled, card=replace(disabled.card, settings=dict(
            disabled.card.settings, optical=audio.Setting(False, (False, True), False))))
        window.show_page("playback")
        window.render(disabled)
        self.assertIsNone(window.optical_meter.process)
        self.assertEqual(window.optical_caption.get_label(), audio.tr("Optical output disabled"))
        self.handle.set.assert_not_called()

    def test_read_only_ae9_with_controls_exposed_and_a_playing_graph(self):
        self.configured()
        reference = self.observed()
        self.make_card(1, "AE9", "Sound Blaster AE-9", "0071", "0010", "08")
        ae9 = next(card for card in boards.find_cards() if card.key == "ae9")
        self.control(audio.DIRECT, mixer.TYPE_BOOLEAN, False)
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        for name in (audio.DIRECT, audio.SBX):
            self.handle.controls[name].iface = 2
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 48000 (48000/1)\n", alsa="AE9")
        current = replace(reference, session=replace(reference.session, playback_active=True))
        playback = replace(reference.playback_target(), model="ae9", alsa="AE9", pci="0000:08:00.0")
        capture = replace(reference.capture_target("mic"), model="ae9", alsa="AE9", pci="0000:08:00.0")
        for direct, sbx in ((False, False), (False, True), (True, True)):
            with self.subTest(direct=direct, sbx=sbx):
                self.values.update({audio.DIRECT: direct, audio.SBX: sbx})
                observed = replace(current, card=audio.observe_card(ae9, "0000:08:00.0"))
                self.assertEqual(observed.card.settings["direct"].value, direct)
                self.assertEqual(observed.card.settings["sbx_master"].value, sbx)
                self.assertEqual(audio.treatment_display(observed.card), localized("Traitement non confirmé", "Processing unconfirmed"))
                self.assertIsNone(audio.requested_processing(observed.card))
                self.assertIsNone(audio.processing_mode(observed.card))
                self.assertIsNone(observed.playback_target())
                self.assertIsNone(observed.capture_target("mic"))
                self.assertFalse(audio.processing_choices(observed))
                with patch.object(audio, "observe", return_value=observed):
                    self.assertIsNotNone(audio.change_capture(capture, key="volume", value=50)[1])
                    self.assertIsNotNone(audio.change_playback(playback, percent=50)[1])
                    self.assertIsNotNone(audio.change_setting(playback, setting="sbx_master", value=False)[1])
        self.handle.set.assert_not_called()
        audio.CURRENT.get().write_clock.assert_not_called()

    def test_ae9_observes_its_acm_and_pcms_without_granting_write_targets(self):
        self.configured()
        self.make_card(1, "AE9", "Sound Blaster AE-9", "0071", "0010", "08")
        for name, kind, value, items in (
                ("Head Unit Output", mixer.TYPE_ENUMERATED, 1, ("Speakers", "Headphones")),
                ("Head Unit 3.5mm Phones Plugged", mixer.TYPE_BOOLEAN, True, ()),
                ("Head Unit 3.5mm Mic Plugged", mixer.TYPE_BOOLEAN, False, ()),
                ("Head Unit Phantom Power", mixer.TYPE_BOOLEAN, True, ()),
                ("PCM Bit Depth", mixer.TYPE_ENUMERATED, 1, ("24-bit", "32-bit")),
                ("EQ 31Hz Volume", mixer.TYPE_INTEGER, 15, ()),
        ):
            self.control(name, kind, value, items=items, maximum=24)
            self.handle.controls[name].iface = 2
            if name.endswith("Plugged"):
                self.handle.controls[name].writable = False
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", alsa="AE9")
        self.pcm(3, "c", "format: S32_LE\nchannels: 2\nrate: 96000\n", alsa="AE9")
        self.pcm(4, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", alsa="AE9")
        device = self.device()
        device["info"]["props"].update({"api.alsa.card": 1, "device.bus-path": "pci-0000:08:00.0"})
        rca = self.node(24, 3, capture=True, rate=96000)
        rca["info"]["props"].update({"alsa.driver_name": audio.ae9.DRIVER, "api.alsa.path": "hw:AE9,3"})
        optical = self.node(25, 4, rate=48000)
        optical["info"]["props"].update({"alsa.driver_name": audio.ae9.DRIVER, "api.alsa.path": "hw:1,4"})
        self.graph = [device, rca, optical, {"id": 32, "type": "PipeWire:Interface:Metadata",
                      "props": {"metadata.name": "default"}, "metadata": [
                          {"subject": 0, "key": "default.audio.sink", "value": {"name": "fixture-25"}},
                      ]}]
        cards = boards.find_cards()
        self.assertIn("Plusieurs", audio.observe_audio().status)
        original = next(card for card in cards if card.key == "ae9")
        with patch.object(boards, "find_cards", return_value=[original]):
            snapshot = audio.observe_audio()
            card = snapshot.card
            self.assertEqual(card.output, "Casque")
            self.assertEqual(card.settings["playback_bits"].value, "32-bit")
            self.assertEqual(card.settings["eq_31Hz"].value, 3)
            self.assertEqual(card.capture_formats["line"], ((96000, 2), "S32_LE"))
            self.assertEqual(card.optical_pcm, ((48000, 2), "S32_LE"))
            self.assertEqual(snapshot.capture_source("line").target.node_id, 24)
            self.assertEqual(snapshot.session.optical_node, 25)
            self.assertEqual(snapshot.session.default_output, "optique")
            self.assertIsNone(audio.optical_target(snapshot))
            self.assertIsNone(snapshot.capture_target("line"))
            self.assertIsNone(snapshot.playback_target())
            self.assertTrue(card.capture_settings["phantom"].value)
            self.assertFalse(card.capture_settings["phantom"].writable)
            self.assertEqual(audio.capture_choices(snapshot, "phantom"), ())
            phantom = self.handle.controls["Head Unit Phantom Power"]
            self.handle.by_numid = {phantom.numid: phantom, 400: replace(phantom, numid=400)}
            self.assertNotIn("phantom", audio.observe_audio().card.capture_settings)
            self.handle.by_numid = {}
            self.handle.controls["Head Unit 3.5mm Phones Plugged"].writable = True
            self.assertNotIn("acm_headphones", audio.observe_audio().card.settings)
            rca["info"]["props"]["api.alsa.path"] = "hw:ZxR,3"
            self.assertIsNone(audio.observe_audio().capture_source("line"))
            rca["info"]["props"].update({"api.alsa.path": "hw:AE9,3", "object.serial": 500})
            fresh = audio.observe_audio()
            self.assertEqual(fresh.capture_source("line").target.serial, 500)
            stale = replace(snapshot.capture_source("line").target, generation=7)
            with patch.object(audio, "observe", return_value=replace(fresh, generation=7)):
                self.assertIsNotNone(audio.change_capture(stale, key="volume", value=50)[1])
            self.control(boards.CARD_MODEL, mixer.TYPE_ENUMERATED, 0, items=("Sound Blaster AE-7",))
            self.assertIsNone(audio.observe_audio().card)
            self.handle.controls.pop(boards.CARD_MODEL)
            (self.root / "sys/class/sound/card1/device/subsystem_device").write_text("0073")
            self.assertIsNone(audio.observe_audio().card)
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_ae9_gtk_shows_physical_jacks_and_passive_pcm_observations(self):
        from overview import AE9_CONNECTOR_ART, texture

        scenario = audio.demo()
        card = replace(scenario.card, settings={
            "acm_headphones": audio.Setting(True, (), False),
            "acm_display": audio.Setting(True, (), False),
            "direct": audio.Setting(False, (), False),
        }, capture_settings={
            "mic_jack": audio.Setting(False, (), False),
            "phantom": audio.Setting(True, (), False),
        }, capture_formats={"line": ((96000, 2), "S32_LE")}, optical_pcm=((48000, 2), "S32_LE"))
        snapshot = replace(scenario, card=card)
        app = Gtk.Application(application_id="org.openblaster.TestAe9Observation", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        self.assertEqual(texture(AE9_CONNECTOR_ART, 1964, 801).get_width(), 1964)
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                window.appearance.apply(window, theme)
                window.show_page("overview")
                window.render(snapshot, force=True)
                self.assertEqual(window.connector_states("ae9")["acm_hp35"], (None, None, True, None))
                self.assertEqual(window.connector_states("ae9")["acm_mic"], (None, None, None, None))
                self.assertFalse(window.mute.is_sensitive())
                self.assertTrue(any("ACM" in (w.get_tooltip_text() or "")
                                    for w in descendants(window.connector_panel)))
                window.show_page("playback")
                self.assertTrue(any(isinstance(w, Gtk.Label) and w.get_label() == localized("Sortie optique · PCM 4", "Optical output · PCM 4")
                                    for w in descendants(window.grid)))
                window.show_page("recording")
                self.assertTrue(any(isinstance(w, Gtk.Label) and "48 V" in w.get_label()
                                    for w in descendants(window.grid)))
                self.assertTrue(all(not w.is_sensitive() for w, _ in window.setting_widgets))

    def test_zxr_linked_module_identity_without_a_version_attribute(self):
        from struct import pack
        self.configured()
        driver = self.root / "drivers" / boards.DRIVER
        driver.mkdir(parents=True)
        module = self.root / "module" / boards.DRIVER
        (module / "notes").mkdir(parents=True)
        (driver / "module").symlink_to(module)
        (module / "srcversion").write_text("TESTSRCVERSION\n")
        (module / "notes/.note.gnu.build-id").write_bytes(pack("=III", 4, 3, 3) + b"GNU\0\x01\x10\x20")
        snap = self.observed()
        self.assertIsNone(snap.card.driver)
        self.assertEqual(snap.card.module, boards.DRIVER)
        self.assertEqual(snap.card.module_srcversion, "TESTSRCVERSION")
        self.assertEqual(snap.card.module_build_id, "011020")
        self.assertIsNotNone(snap.playback_target())

    def configured_acm_jack(self):
        self.configured()
        driver = self.root / "drivers" / boards.DRIVER
        module = self.root / "module" / boards.DRIVER
        driver.mkdir(parents=True)
        module.mkdir(parents=True)
        (driver / "module").symlink_to(module)
        (module / "version").write_text("0.14.1-zxr\n")
        (module / "srcversion").write_text("TESTSRCVERSION\n")
        name = "Headphone Jack"
        self.control(name, mixer.TYPE_BOOLEAN, True)
        control = self.handle.controls[name]
        control.writable = False
        self.handle.by_numid = {control.numid: control}
        return control

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_connector_height_is_independent_of_pcm_activity(self):
        app = Gtk.Application(application_id="org.openblaster.TestConnectorHeight",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = Overview(app, True, (960, 900))
        self.addCleanup(win.close)
        playing = audio.demo("ae9")
        idle = replace(playing, session=replace(playing.session, capture_client_nodes=(), capture_stereo_nodes=()))
        win.render(playing)
        panel = win.connector_panel
        height = panel.measure(Gtk.Orientation.VERTICAL, 640)[:2]
        win.render(idle)
        self.assertIs(win.connector_panel, panel)
        self.assertEqual(panel.measure(Gtk.Orientation.VERTICAL, 640)[:2], height)
        win.show_page("diagnostic")
        capture = audio.tr("Capture on PCM 0 · ACM microphone · shared input")
        for snap, expected in ((idle, 0), (playing, 1), (idle, 0)):
            win.render(snap)
            self.assertEqual(sum(capture in item.get_label() for item in descendants(win.panels[1])
                                 if isinstance(item, Gtk.Label)), expected)

    def test_playback_and_connectors_agree_on_acm_jack_status(self):
        control = self.configured_acm_jack()
        snap = self.observed()
        window = Mock(snapshot=snap, page="playback", connector_panel=None, switching=False, capture_key="mic",
                      playback_meter=Mock(target=None), meter=Mock(target=None), setting_widgets=[])
        window.connector_states.side_effect = lambda model: Overview.connector_states(window, model)
        playback = {}

        def stat(title, value):
            playback[title] = value
            return Mock()

        window.live_stat.side_effect = lambda title, read: stat(title, read(window.snapshot))
        with patch.multiple(overview, Gtk=Mock(), box=Mock(), panel=Mock(), artwork=Mock(), stat=stat, label=Mock()):
            Overview.render_connections(window, snap.card)
            playback_view = Overview.view_snapshot(window, snap)
            for label, controls, value, expected in (
                ("présence", (control,), True, localized("Fiche détectée", "Plug detected")),
                ("faux en cache", (control,), False, localized("Branchement inconnu", "Connection unknown")),
                ("contrôle absent", (), None, localized("Branchement inconnu", "Connection unknown")),
                ("contrôle inscriptible", (replace(control, writable=True),), True, localized("Branchement inconnu", "Connection unknown")),
                ("contrôles homonymes", (control, replace(control, numid=control.numid + 1)),
                 True, localized("Branchement inconnu", "Connection unknown")),
            ):
                with self.subTest(label):
                    self.handle.controls.pop(control.name, None)
                    if controls:
                        self.handle.controls[control.name] = controls[-1]
                    self.handle.by_numid = {item.numid: item for item in controls}
                    self.values[control.name] = value
                    window.snapshot = self.observed()
                    window.page = "overview"
                    window.update_connectors()
                    self.assertEqual(Overview.connector_diagnostics(window, window.snapshot), localized(
                        f"Casque ACM · {expected} · Utilisation inconnue", f"ACM headphones · {expected} · Unknown usage"))
                    self.assertEqual(window.connector_states("zxr")["acm"][2], True if label == "présence" else None)
                    playback.clear()
                    window.page = "playback"
                    Overview.render_analog(window, window.snapshot)
                    self.assertEqual(playback.get(localized("Détection du jack ACM", "ACM jack detection")), expected)
                    self.assertEqual(Overview.view_snapshot(window, window.snapshot), playback_view)

    def test_connectors_distinguish_silent_client_use_and_acm_jack_from_rear(self):
        control = self.configured_acm_jack()
        name = control.name
        snap = self.observed()
        self.assertEqual(snap.card.driver, "0.14.1-zxr")
        self.assertEqual(snap.card.module_srcversion, "TESTSRCVERSION")
        monitor = snap.session.monitor
        window = SimpleNamespace(
            snapshot=snap, switching=False, capture_key="mic",
            playback_meter=SimpleNamespace(target=monitor, levels=(-float("inf"),) * 2),
            meter=SimpleNamespace(target=snap.capture_target("mic"), levels=(-36., -36.)),
        )
        connector = lambda: Overview.connector_states(window, "zxr")
        state = connector()
        self.assertEqual(state["acm"], (None, None, True, None))
        self.assertEqual(state["phones"], (False, None, None, False))
        self.assertFalse(state["mic"][3])
        self.assertFalse(state["front_l"][3])
        window.snapshot = replace(window.snapshot, session=replace(
            window.snapshot.session, playback_active=True, zxr_linked_streams=(900,), capture_client_nodes=(24,)))
        state = connector()
        self.assertEqual(state["front_l"], (True, False, None, True))
        self.assertEqual(state["mic"], (True, True, None, True))
        self.assertEqual(state["acm"], (None, None, True, None))
        self.assertIsNone(state["front"][2])
        self.assertIsNone(state["rear"][2])

        for label, descriptor, value in (
            ("faux en cache", control, False),
            ("contrôle absent", None, True),
            ("contrôle inactif", replace(control, inactive=True), True),
            ("contrôle multicanal", replace(control, count=2), True),
            ("contrôle inscriptible", replace(control, writable=True), True),
        ):
            with self.subTest(label):
                if descriptor is None:
                    self.handle.controls.pop(name)
                    self.handle.by_numid.clear()
                else:
                    self.handle.controls[name] = descriptor
                    self.handle.by_numid[descriptor.numid] = descriptor
                self.values[name] = value
                window.snapshot = self.observed()
                self.assertEqual(connector()["acm"], (None, None, None, None))
                self.assertIsNone(connector()["phones"][2])

        duplicate = replace(control, numid=control.numid + 1)
        self.handle.controls[name] = duplicate
        self.handle.by_numid = {control.numid: control, duplicate.numid: duplicate}
        window.snapshot = self.observed()
        self.assertIsNone(connector()["acm"][2])

        window.snapshot = replace(snap, card=replace(snap.card, pci=None))
        self.assertIsNone(connector()["acm"][2])

        ae7 = replace(snap.card, key="ae7")
        for plugged in (True, False):
            with self.subTest(ae7_plugged=plugged):
                jack = audio.Setting(plugged, (False, True), False, False)
                window.snapshot = replace(snap, card=replace(ae7, settings={"jack_headphones": jack}))
                state = Overview.connector_states(window, "ae7")
                self.assertIs(state["phones"][2], plugged)
                self.assertIsNone(state["acm"][2])

    def test_detects_mixed_case_zxr_without_treating_shared_subsystem_as_zxr(self):
        self.assertEqual(boards.model_by_card_id("ZxR").key, "zxr")
        self.assertEqual(boards.model_by_name("Sound Blaster ZxR").key, "zxr")
        self.assertEqual(boards.model_by_subsys(0x0033).key, "zxr")
        self.assertIsNone(boards.model_by_subsys(0x0010))
        self.assertIsNone(boards.model_by_name("AE-7 / ZxR"))

    def test_direct_output_is_requested_on_pcm0_and_confirmed_on_pcm1_only(self):
        self.control("Output Select", mixer.TYPE_ENUMERATED, 2, items=("Headphones", "Speakers", "Direct Stereo"))
        self.control("Direct Output", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control("Master Playback Volume", mixer.TYPE_INTEGER, (54, 51), count=2)
        self.control("Master Playback Switch", mixer.TYPE_BOOLEAN, False)
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 192000\n")
        self.graph = [self.device(), self.node(21, 0, rate=96000)]
        snapshot = audio.observe_audio()
        self.assertEqual(snapshot.card.key, "zxr")
        self.assertIsNone(snapshot.card.output)
        self.assertEqual(snapshot.card.requested_output, "Enceintes")
        self.assertEqual(snapshot.card.master_channels, (54, 51))
        self.assertFalse(snapshot.card.master_enabled)
        self.assertTrue(snapshot.card.master_writable)
        self.assertEqual(audio.requested_processing(snapshot.card), "Direct")
        self.assertIsNone(audio.processing_mode(snapshot.card))
        self.assertEqual(snapshot.card.pcm, (192000, 2))
        self.assertEqual(snapshot.session.node_rate, 96000)
        self.assertIsNone(snapshot.playback_target())
        self.assertEqual(audio.rate_choices(snapshot.card), ())

        self.pcm(0, "p")
        self.pcm(1, "p", "format: S16_LE\nchannels: 2\nrate: 192000\n")
        self.graph = [self.device(), self.node(21, 0), self.node(22, 1, rate=192000)]
        self.graph[-1]["info"]["state"] = "running"
        prepared = audio.observe_audio()
        self.assertEqual(prepared.card.pcm, (192000, 2))
        self.assertIsNone(audio.processing_mode(prepared.card))
        self.pcm(1, "p", "format: S16_LE\nchannels: 2\nrate: 192000\n", state="RUNNING")
        snapshot = audio.observe_audio()
        self.assertEqual(audio.processing_mode(snapshot.card), "Direct")
        self.assertEqual(snapshot.card.pcm_format, "S16_LE")
        self.assertEqual(snapshot.session.analog_node, 22)

    def test_shared_pci_subsystem_does_not_identify_a_sound_blaster_z_as_zxr(self):
        self.make_card(1, "SBZ", "Sound Blaster Z", "0010", "0012", "08")
        self.make_card(3, "ZxR", "Sound Blaster ZxR", "0033", "0010", "09")
        self.assertEqual([(card.index, card.identity_conflict) for card in boards.find_cards()],
                         [(2, False), (3, True)])
        self.assertIsNone(audio.observe_audio().card)

    def test_driver_zxr_identity_can_confirm_a_shared_pci_subsystem(self):
        self.make_card(1, "ZxR_1", "Sound Blaster ZxR", "0010", "0012", "08")
        card = boards.find_cards()[0]
        self.assertEqual((card.key, card.source), ("zxr", "longname"))
        confirmed = boards.find_cards(card_model={1: "Sound Blaster ZxR"})[0]
        self.assertEqual(confirmed.source, "card_model")
        self.assertFalse(confirmed.identity_conflict)
        self.assertTrue(boards.find_cards(card_model={1: "Sound Blaster AE-7"})[0].identity_conflict)

    def test_dbpro_capture_mapping_depends_on_detected_pcm_and_never_arms_controls(self):
        self.pcm(0, "c")
        self.pcm(0, "p")
        self.pcm(2, "c")
        self.control("Rear RCA In Mute Switch", mixer.TYPE_BOOLEAN, True)
        self.graph = [self.device(), self.node(25, 4), self.node(26, 3, capture=True), self.node(27, 6, capture=True)]
        snapshot = audio.observe_audio()
        self.assertIsNone(snapshot.session.optical_sink)
        self.assertIsNone(snapshot.capture_source("optical"))
        self.assertNotIn("line", snapshot.card.capture_formats)
        self.assertNotIn("line_mute", snapshot.card.capture_settings)
        self.pcm(3, "c", "format: S32_LE\nchannels: 2\nrate: 48000\n")
        self.pcm(6, "c")
        self.pcm(4, "p")
        snapshot = audio.observe_audio()
        self.assertIsNotNone(snapshot.session.optical_sink)
        self.assertEqual(snapshot.card.capture_formats["optical"], ((48000, 2), "S32_LE"))
        self.assertEqual(snapshot.capture_source("optical").target.node_id, 26)
        self.assertEqual(snapshot.capture_source("line").target.node_id, 27)
        self.assertTrue(snapshot.card.capture_settings["line_mute"].value)
        self.assertIsNone(snapshot.capture_target("line"))
        self.assertFalse(audio.capture_session_controls(snapshot, "line"))

    def test_missing_direct_output_or_missing_alsa_does_not_invent_a_port(self):
        self.control("Output Select", mixer.TYPE_ENUMERATED, 2, items=("Headphones", "Speakers", "Direct Stereo"))
        snapshot = audio.observe_audio()
        self.assertEqual(audio.requested_processing(snapshot.card), "Direct")
        self.assertIsNone(snapshot.card.output)
        self.assertIsNone(snapshot.card.requested_output)
        self.mixer.side_effect = OSError("fixture: mixeur inaccessible")
        snapshot = audio.observe_audio()
        self.assertFalse(snapshot.card.mixer_readable)
        self.assertIsNone(audio.requested_processing(snapshot.card))

    def test_zxr_and_ae7_together_do_not_admit_hardware_controls(self):
        self.make_card(1, "AE7", "Sound Blaster AE-7", "0081", "0010", "08")
        snapshot = audio.observe_audio()
        self.assertIsNone(snapshot.card)
        self.assertIn("Plusieurs", snapshot.status)
        self.mixer.assert_not_called()

    def configured(self):
        self.control("Output Select", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers", "Direct Stereo"))
        self.control(audio.MASTER, mixer.TYPE_INTEGER, (70, 65), count=2)
        self.control(audio.MASTER_SWITCH, mixer.TYPE_BOOLEAN, True)
        self.control(audio.ZXR_MIC_LEVEL, mixer.TYPE_INTEGER, (80, 78), count=2, maximum=99)
        self.control(audio.ZXR_MIC_SWITCH, mixer.TYPE_BOOLEAN, True)
        self.control("Mic Gain Capture Volume", mixer.TYPE_INTEGER, 1, maximum=3)
        device = self.device()
        device["info"]["params"] = {
            "Profile": [{"index": 4}],
            "Route": [
                {"index": 0, "direction": "Output", "device": 0,
                 "name": "creative-zxr-output;output-speaker"},
                {"index": 2, "direction": "Input", "device": 1, "profile": 4, "name": "analog-input"},
            ],
        }
        analog, mic = self.node(21, 0, rate=48000), self.node(24, 0, capture=True, rate=48000)
        analog["info"]["props"]["card.profile.device"] = 0
        mic["info"]["props"]["card.profile.device"] = 1
        self.pcm(0, "c")
        self.pcm(0, "p")
        self.graph = [device, analog, mic, {"id": 32, "type": "PipeWire:Interface:Metadata",
                      "props": {"metadata.name": "default"}, "metadata": [
                          {"subject": 0, "key": "default.audio.sink", "value": {"name": "fixture-21"}},
                      ]}]
        writer = Mock()
        writer.bound.side_effect = lambda *args: nullcontext()
        writer.closing.is_set.return_value = False
        writer.zxr_levels = {}
        writer.zxr_scout_readback = None
        token = audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset, token)
        self.enterContext(patch.object(audio, "observe", side_effect=self.observed))

        writer.write_alsa_bound.return_value = 0
        self.handle.set.side_effect = self.double.set

    def test_ae9_complete_inventory_only_admits_observation(self):
        self.configured()
        reference = self.observed()
        self.ae9_pcm_graph()
        # soundcore3d f6b43d947e0e42f0, metadata only. Values are synthetic.
        rows = json.loads(Path(__file__).with_name("ae9_controls.json").read_text())
        controls = [mixer.Control(**{**row, "type": getattr(mixer, "TYPE_" + row["type"])})
                    for row in rows]
        self.assertEqual(len(controls), 76)
        self.assertEqual({c.numid for c in controls}, set(range(1, 77)))
        self.assertEqual(sum(c.writable for c in controls), 67)
        self.handle.by_numid = {c.numid: c for c in controls}
        self.handle.controls.clear()
        self.handle.controls.update(mixer.by_name(controls))
        self.assertNotIn("Playback Channel Map", self.handle.controls)
        self.values.clear()
        self.values.update({c.name: c.min for c in controls if c.count == 1})
        self.values["Card Answering"] = 1
        self.handle.reset_mock()
        snap = self.observed()
        profile = audio.ae9_card
        for mapping, observed in ((profile.PLAYBACK_CONTROLS, snap.card.settings),
                                  (profile.CAPTURE_CONTROLS, snap.card.capture_settings)):
            self.assertEqual(set(observed), set(mapping))
            for key, (name, kind) in mapping.items():
                with self.subTest(key=key):
                    c = self.handle.controls[name]
                    self.assertEqual((c.type, c.count), (kind, 1))
                    self.handle.get.assert_any_call(name)
                    self.assertIsNotNone(observed[key].value)
                    self.assertEqual(observed[key].inactive, c.inactive)
                    self.assertFalse(observed[key].writable)
        iec = self.handle.controls["IEC958 Playback Default"]
        self.handle.get_iec958.assert_called_once_with(iec)
        self.assertTrue(iec.writable and self.handle.controls["Head Unit Phantom Power"].writable)
        self.assertIsNone(snap.playback_target())
        self.assertIsNone(snap.capture_target("mic"))
        self.assertIsNone(audio.optical_target(snap))
        playback = replace(reference.playback_target(), model="ae9", pci=snap.card.pci, alsa="AE9")
        capture = replace(reference.capture_target("mic"), model="ae9", pci=snap.card.pci, alsa="AE9")
        for value in (True, False):
            self.assertIsNotNone(audio.change_capture(capture, key="phantom", value=value)[1])
            for key in ("iec958", iec.name, "optical", "mirror"):
                self.assertIsNotNone(audio.change_setting(playback, setting=key, value=value)[1])
            self.handle.set.assert_not_called()
            self.handle.set_iec958.assert_not_called()
            audio.CURRENT.get().write_alsa_bound.assert_not_called()

    def observed(self, *, generation=7):
        snapshot = audio.observe_audio()
        session = snapshot.session
        inputs = {key: replace(source, target=replace(source.target, generation=generation))
                  for key, source in session.inputs.items()}
        applications = tuple(replace(entry, target=replace(entry.target, generation=generation))
                             if entry.target else entry for entry in session.applications)
        return replace(snapshot, session=replace(session, inputs=inputs, applications=applications), generation=generation)

    def test_contradictory_sibling_disarms_existing_zxr_targets(self):
        self.configured()
        _, analog, mic, _ = self.graph
        for node, name in ((analog, "hw:ZxR,0"), (mic, "hw:2,0")):
            node["info"]["props"]["api.alsa.path"] = name
        before = self.observed()
        playback, capture = before.playback_target(), before.capture_target("mic")
        self.assertIsNotNone(playback)
        self.assertIsNotNone(capture)
        for key, value in (("api.alsa.path", "hw:5,0"), ("api.alsa.card", 5),
                           ("api.alsa.pcm.device", 4), ("alsa.id", "AE7")):
            props = mic["info"]["props"]
            with self.subTest(key=key, value=value), patch.dict(props, {key: value}):
                state = self.observed()
                self.assertIsNone(state.playback_target())
                self.assertIsNone(state.capture_target("mic"))
                self.assertIsNotNone(audio.change_playback(playback, percent=20)[1])
                self.assertIsNotNone(audio.change_capture(capture, key="mic_gain", value=0)[1])
                self.handle.set.assert_not_called()
        self.assertEqual(self.observed().playback_target(), playback)
        self.assertEqual(self.observed().capture_target("mic"), capture)

    def test_zxr_equalizer_requires_unambiguous_scout_when_present(self):
        self.configured()
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, True)
        self.assertTrue(audio.choices_for(self.observed(), "eq_switch"))
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False)
        control = self.handle.controls["Scout Mode"]
        self.handle.by_numid = {1: control, 2: replace(control, numid=2, index=1)}
        blocked = self.observed()
        self.assertIsNone(blocked.card.settings["sbx_scout"].value)
        self.assertFalse(audio.choices_for(blocked, "eq_switch"))
        self.assertFalse(Overview.equalizer_status(blocked.card)[1])
        self.handle.by_numid.pop(2)
        self.assertTrue(audio.choices_for(self.observed(), "eq_switch"))
        self.values["Scout Mode"] = True
        self.assertFalse(audio.choices_for(self.observed(), "eq_switch"))
        self.values["Output Select"] = 2
        self.assertFalse(audio.choices_for(self.observed(), "eq_switch"))

    def test_processed_stereo_writes_one_hardware_volume_and_switch_without_overwriting_balance(self):
        self.configured()
        target = self.observed().playback_target()
        self.assertIsNotNone(target)
        after, error = audio.change_playback(target, percent=70)
        self.assertIsNone(error)
        self.assertEqual(after.card.master_channels, (81, 76))
        after, error = audio.change_playback(target, muted=True)
        self.assertIsNone(error)
        self.assertEqual(after.card.master_channels, (81, 76))
        self.assertFalse(after.card.master_enabled)
        self.assertEqual([call.args[0] for call in self.handle.set.call_args_list], [audio.MASTER, audio.MASTER_SWITCH])
        self.assertIsNone(audio.change_playback(target, percent=0)[1])
        self.assertEqual(audio.playback_level(self.observed())[0], 0)
        self.assertIsNone(audio.change_playback(target, percent=100)[1])
        self.assertEqual(self.observed().card.master_channels, (90, 85))

    def test_extreme_balance_keeps_the_other_channel_at_zero_through_volume_changes(self):
        self.configured()
        initial = self.observed()
        playback = initial.playback_target()
        capture = initial.capture_target("mic")

        for control, maximum, target in ((audio.MASTER, 90, playback), (audio.ZXR_MIC_LEVEL, 99, capture)):
            if target == playback:
                volume = lambda value: audio.change_playback(target, percent=value)
                balance = lambda value: audio.change_playback(target, balance=value)
                mute = lambda value: audio.change_playback(target, muted=value)
                switch = audio.MASTER_SWITCH
            else:
                volume = lambda value: audio.change_capture(target, key="volume", value=value)
                balance = lambda value: audio.change_capture(target, key="balance", value=value)
                mute = lambda value: audio.change_capture(target, key="mute", value=value)
                switch = audio.ZXR_MIC_SWITCH
            for pan, expected in ((-100, (maximum, 0)), (100, (0, maximum))):
                with self.subTest(control=control, pan=pan):
                    self.values[control] = (30, 30)
                    self.assertIsNone(balance(pan)[1])
                    self.assertIsNone(volume(100)[1])
                    self.assertEqual(self.values[control], expected)
                    self.assertIsNone(mute(True)[1])
                    self.assertIsNone(volume(0)[1])
                    self.assertEqual(self.values[control], (0, 0))
                    self.assertIsNone(volume(100)[1])
                    self.assertEqual(self.values[control], expected)
                    self.assertFalse(self.values[switch])
            # An external edit invalidates the remembered pan even at the same target.
            self.values[control] = (40, 35)
            self.assertIsNone(volume(100)[1])
            self.assertEqual(self.values[control], (maximum, maximum - 5))

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_queued_zxr_volume_and_balance_compose_after_either_order(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestZxrQueuedLevels",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (960, 850))
        self.addCleanup(window.close)
        self.addCleanup(settle)
        with (patch.object(window, "worker", Mock()), patch.object(window, "start_worker") as start,
              patch.object(window.meter, "start"), patch.object(window.playback_meter, "start")):
            for first, second in (({"percent": 80}, {"balance": 100}),
                                  ({"balance": 100}, {"percent": 80})):
                with self.subTest(first=first):
                    audio.CURRENT.get().zxr_levels.clear()
                    self.values[audio.MASTER] = (70, 65)
                    self.values[audio.MASTER_SWITCH] = False
                    window.render(self.observed())
                    window.render(self.observed())
                    target = window.ready_target
                    window.queue_request(target, **first)
                    window.queue_request(target, **second)
                    self.assertTrue(window.writing)
                    self.assertEqual(len(window.level_intents), 1)
                    self.assertEqual(start.call_count, 1)
                    for expected in (first, second):
                        function, *args = start.call_args.args
                        payload = start.call_args.kwargs.copy()
                        self.assertIsNotNone(payload.pop("expected_level"))
                        self.assertEqual(payload, expected)
                        result = Future()
                        result.set_result(function(*args, **start.call_args.kwargs))
                        window.refreshed(result)
                    self.assertEqual(start.call_count, 2)
                    self.assertFalse(window.level_intents)
                    self.assertFalse(window.writing)
                    self.assertEqual(window.snapshot.card.master_channels, (0, 84))
                    self.assertEqual(audio.playback_level(window.snapshot), (79, True))
                    self.assertEqual(audio.stereo_balance(audio.playback_gains(window.snapshot)), 100)
                    start.reset_mock()

    def test_pci_route_replacement_and_nondefault_output_refuse_stale_zxr_commands(self):
        self.configured()
        target = self.observed().playback_target()
        self.graph[1]["info"]["props"]["object.serial"] += 1
        self.assertIsNotNone(audio.change_playback(target, percent=70)[1])
        self.graph[-1]["metadata"][0]["value"]["name"] = "HDMI"
        self.assertIsNone(self.observed().playback_target())
        self.handle.set.assert_not_called()

    def test_shared_zxr_master_disappears_or_switches_port_before_send(self):
        self.configured()
        (self.root / "sys/class/sound/card2/device/subsystem_device").write_text("0010")
        target = self.observed().playback_target()
        self.assertIsNotNone(target)
        send = audio.CURRENT.get().write_alsa_bound
        with patch.object(boards, "find_cards", return_value=[]):
            self.mixer.reset_mock()
            missing = self.observed()
            self.assertIsNone(missing.card)
            self.assertIsNone(missing.playback_target())
            self.assertIsNotNone(audio.change_playback(target, percent=70)[1])
            self.mixer.assert_not_called()
            send.assert_not_called()
        for change in ("missing", "direct"):
            with self.subTest(change=change):
                def prepare(name, value, *, write):
                    if change == "missing":
                        del self.handle.controls[name]
                    else:
                        self.values["Output Select"] = 2
                    return write(None, None)

                with (patch.dict(self.handle.controls), patch.dict(self.values),
                      patch.object(self.handle, "set", side_effect=prepare) as attempt):
                    self.assertIsNotNone(audio.change_playback(target, percent=70)[1])
                    attempt.assert_called_once()
                    self.assertEqual(self.values[audio.MASTER], (70, 65))
                    send.assert_not_called()
        self.assertIsNone(audio.change_playback(target, percent=70)[1])
        send.assert_called_once()
        self.assertEqual(self.values[audio.MASTER], (81, 76))

    def test_write_guard_rejects_lost_binding_during_alsa_preparation(self):
        self.configured()
        target = self.observed().playback_target()
        audio.CURRENT.get().write_alsa_bound.side_effect = audio.WriteRefused("Liaison retirée avant l’envoi")
        _, error = audio.change_playback(target, percent=70)
        self.assertIn("Liaison retirée", error)
        self.assertEqual(self.values[audio.MASTER], (70, 65))

    def test_alsa_six_channel_or_unreadable_pcm_do_not_admit_stereo_master(self):
        self.configured()
        self.pcm(0, "p", "format: S32_LE\nchannels: 6\nrate: 48000\n")
        self.assertIsNone(self.observed().playback_target())
        self.pcm(0, "p", "format: S32_LE\nrate: 48000\n")
        self.assertIsNone(self.observed().playback_target())

    def test_direct_pcm_must_be_closed_to_write_the_stereo_master(self):
        self.configured()
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING")
        self.pcm(1, "p")
        target = self.observed().playback_target()
        self.assertTrue(target.volume)
        self.assertTrue(target.mute)
        cases = {
            "actif": "format: S32_LE\nchannels: 2\nrate: 192000\n",
            "sans canaux": "format: S32_LE\nrate: 192000\n",
            "tronqué": "format: S32_LE\nchannels: 2\nrate:",
            "canaux mal formés": "format: S32_LE\nchannels: 2x\nrate: 192000\n",
            "illisible": None,
            "encodage invalide": b"\xff",
        }
        for label, params in cases.items():
            with self.subTest(label=label):
                path = self.root / "proc/asound/ZxR/pcm1p/sub0/hw_params"
                self.pcm(1, "p", state="RUNNING")
                if params is None:
                    path.unlink()
                elif isinstance(params, bytes):
                    path.write_bytes(params)
                else:
                    path.write_text(params)
                writer = audio.CURRENT.get()
                writer.write_alsa_bound.reset_mock()
                for command in ({"percent": 70}, {"balance": 25}, {"muted": True}):
                    after, error = audio.change_playback(target, **command)
                    self.assertEqual(after.card.master_channels, (70, 65))
                    self.assertTrue(after.card.master_enabled)
                    self.assertIsNotNone(error)
                    self.assertIsNone(after.playback_target())
                writer.write_alsa_bound.assert_not_called()
        self.pcm(1, "p")
        self.assertEqual(self.observed().playback_target(), target)
        self.assertIsNone(audio.change_playback(target, percent=70)[1])
        self.assertEqual(self.values[audio.MASTER], (81, 76))

    def test_direct_pcm_becoming_indeterminate_during_alsa_preparation_blocks_emission(self):
        self.configured()
        self.pcm(1, "p")
        target = self.observed().playback_target()

        def prepare_then_send(name, value, *, write):
            self.pcm(1, "p", "format: S32_LE\nrate: 192000\n", state="RUNNING")
            write(None, None)
            self.values[name] = value

        with patch.object(self.handle.set, "side_effect", prepare_then_send):
            for command in ({"percent": 70}, {"balance": 25}, {"muted": True}):
                with self.subTest(command=command):
                    self.pcm(1, "p")
                    after, error = audio.change_playback(target, **command)
                    self.assertIsNotNone(error)
                    self.assertIsNone(after.playback_target())
                    self.assertEqual(after.card.master_channels, (70, 65))
                    self.assertTrue(after.card.master_enabled)
        audio.CURRENT.get().write_alsa_bound.assert_not_called()

    def mint_route(self, direct, phones=False):
        params = self.graph[0]["info"]["params"]
        params["EnumProfile"] = [
            {"index": i, "name": f"output:{name}+input:stereo-fallback"}
            for i, name in enumerate(("stereo-fallback", "direct-stereo"), 4)]
        params["EnumRoute"] = [
            {"index": i, "name": name, "direction": "Output", "profiles": [5 if i == 2 else 4],
             "devices": [int(i == 2)]}
            for i, name in enumerate(("creative-zxr-output;output-speaker",
                                      "creative-zxr-output;output-headphones",
                                      "creative-zxr-direct;direct-stereo;zxr-direct-rca"))]
        params["Profile"] = [params["EnumProfile"][int(direct)]]
        params["Route"][0] = dict(params["EnumRoute"][2 if direct else int(phones)], device=int(direct))
        node = self.node(21, int(direct), rate=48000)
        node["info"]["props"].update({"card.profile.device": int(direct), "object.serial": 130 + direct})
        node["info"]["params"]["Props"] = [{"channelVolumes": [.729, .729], "softVolumes": [.729, .729],
                                             "channelMap": ["FL", "FR"], "mute": False}]
        self.graph[1] = node
        self.values["Output Select"] = 2 if direct else 0 if phones else 1
        self.control("Direct Output", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control("Speaker Config", mixer.TYPE_ENUMERATED, 1, items=("2.0", "2.1"))
        self.pcm(1, "p")

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_mint_footer_direct_uses_confirmed_output_not_pcm0(self):
        self.configured()
        self.mint_route(False)
        app = Gtk.Application(application_id="org.openblaster.TestFooterMint", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        writer = audio.CURRENT.get()
        writer.enqueue.side_effect = lambda *args: self.mint_route(True)
        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue, patch.object(Gtk, "AlertDialog") as dialog):
            def refresh():
                window.render(self.observed())
                window.render(self.observed())

            refresh()
            window.show_page("playback")
            direct = window.mode_buttons["Direct"]
            self.assertFalse(any(isinstance(key, tuple) and key[0] == "output" for _, key in window.setting_widgets))
            self.assertEqual(window.scale.get_value(), 46)
            for button in (direct,):
                dialog.reset_mock()
                self.assertTrue(button.is_sensitive())
                button.emit("clicked")
                dialog.return_value.choose.assert_called_once()
                self.assertIn("RCA Direct", dialog.call_args.kwargs["message"])
                dialog.return_value.choose_finish.return_value = 0
                dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
                queue.assert_not_called()
            direct.emit("clicked")
            closed = dialog.return_value.choose.call_args.args[-1]
            dialog.return_value.choose_finish.return_value = 1
            self.mint_route(False, phones=True)
            refresh()
            closed(dialog.return_value, Mock())
            queue.assert_not_called()
            dialog.reset_mock()
            direct.emit("clicked")
            dialog.assert_not_called()
            queue.assert_called_once_with(window.ready_target, processing="Direct", preference=None)
            phones, _ = audio.change_processing(window.ready_target, "Direct")
            self.assertEqual(phones.card.requested_output, "Casque")
            self.assertEqual(audio.requested_processing(phones.card), "Direct")
            self.assertEqual(phones.session.analog_pcm, "0")
            writer.enqueue.assert_not_called()
            self.assertEqual([call.args for call in self.handle.set.call_args_list],
                             [("Output Select", "Direct Stereo"), ("Direct Output", "Headphones")])
            self.handle.set.reset_mock()
            queue.reset_mock()
            self.mint_route(False)
            refresh()
            direct.emit("clicked")
            dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
            queue.assert_called_once_with(window.ready_target, setting="output", value=audio.RCA_DIRECT,
                                          mint_expected=audio.mint_context(window.snapshot))
            self.assertFalse(direct.has_css_class("selected"))
            after, error = audio.change_setting(*queue.call_args.args, **queue.call_args.kwargs)
            self.assertIsNone(error)
            window.render(after)
            refresh()
            self.assertTrue(direct.has_css_class("selected"))
            self.assertEqual(tuple(window.channel_plan.names), ("FL", "FR"))
            self.assertEqual(window.scale.get_value(), 90)
            self.assertEqual(after.card.settings["speakers"].value, "2.1")
            self.assertEqual(queue.call_count, 1)
            writer.enqueue.assert_called_once()
            self.assertEqual(writer.enqueue.call_args.args[2:4], (audio.Operation.PROFILE, 5))
            self.handle.set.assert_not_called()

    def test_mint_speakers_never_fall_back_to_alsa_direct(self):
        self.configured()
        self.mint_route(False)
        self.graph[0]["info"]["params"]["EnumProfile"].pop()
        s = self.observed()
        self.assertNotIn("Direct", audio.processing_choices(s))
        _, error = audio.change_processing(s.playback_target(), "Direct")
        self.assertIn("RCA Direct", error)
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_resize_caps_use_current_allocation(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestAllocation", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            window.render(self.observed())
            window.present()
            settle()
            for page, limit in (("overview", 420), ("recording", 1088)):
                window.show_page(page)
                settle()
                content = window.connector_art if page == "overview" else next(
                    grid for grid, *_ in window.detail_grids if grid.has_css_class("recording-mic-options"))
                parent = content.get_parent()
                # Alternate wide and narrow allocations without an intervening tick.
                for width in (limit + 240, limit - 64, limit + 100, limit + 5):
                    parent.allocate(width, 420, -1, None)
                    self.assertEqual(content.get_width(), min(width, limit), (page, width))
                    ok, bounds = content.compute_bounds(parent)
                    self.assertTrue(ok)
                    self.assertEqual(bounds.get_x(), max(0, width - limit) // 2 if page == "overview" else 0)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_level_refresh_keeps_panels_and_connector_art(self):
        self.configured()
        self.mint_route(False)
        self.active_plex_192()
        app = Gtk.Application(application_id="org.openblaster.TestLevelRefresh", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        w = Overview(app, True, (1360, 900))
        self.addCleanup(w.close)
        with patch.object(w.playback_meter, "start"), patch.object(w.meter, "start"):
            w.render(self.observed())
            w.render(self.observed())
            panels, art, figures = w.panels, w.card_art, w.connector_art
            overlays = [x for x in descendants(figures) if isinstance(x, Gtk.DrawingArea)]
            self.assertTrue(overlays)
            calls = [self.enterContext(patch.object(x, "queue_draw")) for x in overlays]
            w.playback_meter.target = w.snapshot.session.monitor
            for i in range(12):
                w.dragging = True
                self.values[audio.MASTER] = (60 + i, 70 - i)
                w.render(self.observed())
                w.playback_meter.levels = (-15., -16.) if i % 2 else (-float("inf"),) * 2
                w.playback_meter_changed()
                w.dragging = False
                w.render(self.observed())
                self.assertIs(w.panels, panels)
                self.assertIs(w.card_art, art)
                self.assertIs(w.connector_art, figures)
            self.assertEqual(sum(call.call_count for call in calls), 0)
            w.render(replace(w.snapshot, session=replace(w.snapshot.session, playback_active=False)))
            self.assertEqual(sum(call.call_count for call in calls), 1)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_mint_footer_return_confirmation(self):
        from test_session_defaults import settings
        self.configured()
        self.graph.append(deepcopy(settings))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.mint_route(True)
        app = Gtk.Application(application_id="org.openblaster.TestReturnMint", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue, patch.object(Gtk, "AlertDialog") as dialog):
            window.render(self.observed())
            window.render(self.observed())
            for mode in ("DSP", "SBX"):
                button = window.mode_buttons[mode]
                self.assertTrue(button.is_sensitive())
                for action in ("cancel", "confirm", "changed"):
                    button.emit("clicked")
                    self.assertIn(localized(f"Enceintes · PCM 0 puis {mode}", f"Speakers · PCM 0, then {mode}"), dialog.call_args.kwargs["message"])
                    if action == "changed":
                        self.graph[1]["info"]["props"]["object.serial"] += 1
                        window.render(self.observed())
                        window.render(self.observed())
                    dialog.return_value.choose_finish.return_value = int(action != "cancel")
                    dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
                    if action == "confirm":
                        queue.assert_called_once_with(window.ready_target, setting="processed_mode", value=mode,
                                                      mint_expected=audio.mint_context(window.snapshot))
                        queue.reset_mock()
                    else:
                        queue.assert_not_called()

    def test_mint_return_blocked_after_profile(self):
        from test_session_defaults import settings
        self.configured()
        self.graph.append(deepcopy(settings))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.mint_route(True)
        before = self.observed()
        self.mint_route(False)
        after = self.observed()
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, True)
        scout = self.observed()
        self.values["Scout Mode"] = False
        self.graph[1]["info"]["props"]["object.serial"] += 1
        replaced = self.observed()
        clock = replace(after.session.graph_clock, forced_rate=192000)
        incompatible = replace(after, session=replace(after.session, graph_clock=clock))
        for fresh, reason in ((scout, "Scout"), (replaced, localized("remplacée", "replaced")), (incompatible, "192000")):
            with patch.object(audio, "switch_mint_output", return_value=(after, None)), \
                    patch.object(audio, "observe", return_value=fresh):
                _, error = audio.return_to_processed_mode(before, before.playback_target(), "SBX")
                self.assertIn(localized("incomplète", "incomplete"), error)
                self.assertIn(reason, error)
        self.handle.set.assert_not_called()
        audio.CURRENT.get().write_clock.assert_not_called()

    def test_mint_return_mode(self):
        from test_session_defaults import settings
        self.configured()
        self.graph.append(deepcopy(settings))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        writer = audio.CURRENT.get()
        writer.enqueue.side_effect = lambda *args: self.mint_route(False)
        for mode in ("SBX", "DSP"):
            self.mint_route(True)
            s = self.observed()
            self.assertIn(mode, audio.processing_choices(s))
            after, error = audio.change_setting(s.playback_target(), setting="processed_mode", value=mode,
                                                mint_expected=audio.mint_context(s))
            self.assertEqual(after.session.analog_pcm, "0", error)
            self.assertEqual(audio.requested_processing(after.card), mode, error)
            self.assertEqual(after.card.settings["speakers"].value, "2.1")
        self.assertEqual([c.args for c in self.handle.set.call_args_list], [(audio.SBX, True), (audio.SBX, False)])
        self.assertEqual([c.args[2] for c in writer.enqueue.call_args_list], [audio.Operation.PROFILE] * 2)
        writer.write_clock.assert_not_called()

    def test_zxr_eq_metadata_rejects_wrong_range_and_keeps_unknown_readback(self):
        name = "EQ Pre-gain Volume"
        self.control(name, mixer.TYPE_INTEGER, 12, minimum=0, maximum=24)

        def reading():
            return audio.read_settings(self.handle, audio.ZXR_PLAYBACK_CONTROLS, zxr=True).get("eq_pregain")

        self.assertIsNone(reading())
        self.control(name, mixer.TYPE_INTEGER, 121, minimum=-120, maximum=120, inactive=True)
        choices = tuple(range(-120, 121))
        self.assertEqual(reading(), audio.Setting(None, choices, False, True))
        self.values[name] = 12
        self.assertEqual(reading(), audio.Setting(12, choices, False, True))
        self.handle.controls[name].inactive = False
        self.assertEqual(reading(), audio.Setting(12, choices, True, False))

    def test_scout_names_are_model_specific(self):
        self.control("Scout Mode Switch", mixer.TYPE_BOOLEAN, True)
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False)
        ae7 = audio.read_settings(self.handle)
        zxr = audio.read_settings(self.handle, audio.ZXR_PLAYBACK_CONTROLS, zxr=True)
        self.assertIs(ae7["sbx_scout"].value, True)
        self.assertIs(zxr["sbx_scout"].value, False)

    def test_mint_route_uses_explicit_model_and_pcm(self):
        self.configured()
        self.mint_route(True)
        device = self.graph[0]["info"]
        info = self.graph[1]["info"]
        sink = audio.Node(21, info["props"], info)
        route = audio.playback_route(sink, device, "zxr")
        self.assertIsNotNone(route)
        self.assertEqual(route[0].output, audio.RCA_DIRECT)
        self.assertIsNone(audio.playback_route(sink, device, "ae7"))
        self.assertIsNone(audio.playback_route(sink, device, "unknown"))
        with patch.dict(sink.props, {"api.alsa.pcm.device": 0}):
            self.assertIsNone(audio.playback_route(sink, device, "zxr"))

    def test_mint_direct(self):
        self.configured()
        self.mint_route(True)
        s = self.observed()
        self.assertEqual(overview.selected_output(s), "RCA Direct")
        self.assertEqual(audio.playback_level(s), (90, False))
        self.assertTrue(s.playback_target().volume)
        self.assertIsNotNone(s.session.monitor)
        self.assertFalse(audio.choices_for(s, "speakers"))
        self.assertFalse(audio.zxr_rate_ready(s))
        self.assertEqual(s.card.settings["speakers"].value, "2.1")
        self.graph[1]["info"]["props"]["object.serial"] += 1
        self.assertTrue(audio.change_playback(s.playback_target(), percent=50)[1])
        audio.CURRENT.get().enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    def test_mint_roundtrip(self):
        self.configured()
        self.mint_route(False)
        sent = []
        def send(conn, rev, op, index, *args):
            sent.append((op, index))
            self.mint_route(index == 5, index == 1)
        audio.CURRENT.get().enqueue.side_effect = send
        for port in ("RCA Direct", "Casque", "Enceintes"):
            before = self.observed()
            after, error = audio.change_setting(before.playback_target(), setting="output", value=port,
                                                mint_expected=audio.mint_context(before))
            self.assertIsNone(error)
            self.assertEqual(after.session.playback_route.output, port)
        self.assertEqual(sent, [(1, 5), (1, 4), (0, 1), (0, 0)])
        self.handle.set.assert_not_called()

    def test_mint_rca_unconfirmed_software_gain_never_uses_master(self):
        self.configured()
        self.mint_route(True)
        props = self.graph[1]["info"]["params"]["Props"][0]
        props["softVolumes"] = [.125, .125]
        sample = self.observed()
        target = sample.playback_target()
        self.assertEqual(target.route.output, audio.RCA_DIRECT)
        self.assertFalse(target.volume or target.mute)
        self.assertIsNone(audio.playback_level(sample))
        self.assertFalse(audio.can_balance(sample, target))
        self.assertTrue(audio.change_playback(target, percent=30)[1])
        audio.CURRENT.get().enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    def rca_mute_fixture(self):
        self.configured()
        self.mint_route(True)
        route = self.graph[0]["info"]["params"]["Route"][0]
        route["props"] = {"mute": False}
        props = self.graph[1]["info"]["params"]["Props"][0]
        props.update(softMute=False, channelVolumes=[.512, .125], softVolumes=[.512, .125])
        return route, props

    def test_rca_soft_mute(self):
        route, props = self.rca_mute_fixture()
        writer = audio.CURRENT.get()
        original = deepcopy(route)
        start = self.observed()
        target = start.playback_target()
        self.assertTrue(target.mute)
        writer.enqueue.assert_not_called()

        def apply(conn, rev, op, index, slot, left, right):
            self.assertEqual((op, index, slot), (audio.Operation.SOFT_MUTE, 2, 1))
            props["softMute"] = bool(left)

        writer.enqueue.side_effect = apply
        for muted in (True, False):
            after, error = audio.change_playback(target, muted=muted)
            self.assertIsNone(error)
            self.assertEqual(audio.playback_level(after), (80, muted))
            self.assertEqual(audio.playback_gains(after), (.512, .125))
            self.assertEqual(original, route)
        self.assertEqual(writer.enqueue.call_count, 2)
        writer.enqueue.reset_mock()
        for key, value in (("softMute", None), ("softMute", 0), ("mute", True),
                           ("softVolumes", [.512, .512])):
            with patch.dict(props, {key: value}):
                self.assertFalse(self.observed().playback_target().mute)
                self.assertTrue(audio.change_playback(target, muted=True)[1])
        for changes in ({"info": ["1", "route.hw-mute", "true"]}, {"props": {}}, {"props": {"mute": True}}):
            with patch.dict(route, changes):
                self.assertFalse(self.observed().playback_target().mute)
        basis = audio.level_readback(start, target, "mute")
        with patch.dict(props, channelVolumes=[.512, .25], softVolumes=[.512, .25]):
            self.assertTrue(audio.change_playback(target, muted=True, expected_level=basis)[1])
        for stale in (self.observed(generation=8), replace(start, session=None)):
            with patch.object(audio, "observe", side_effect=[start, stale, stale]):
                self.assertTrue(audio.change_playback(target, muted=True)[1])
        with patch.dict(self.graph[1]["info"]["props"], {"object.serial": 209}):
            replacement = self.observed()
            with patch.object(audio, "observe", side_effect=[start, replacement, replacement]):
                self.assertTrue(audio.change_playback(target, muted=True)[1])
        routes = self.graph[0]["info"]["params"]["Route"]
        routes.append(deepcopy(route))
        self.assertIsNone(self.observed().playback_target())
        routes.pop()
        writer.enqueue.assert_not_called()
        writer.enqueue.side_effect = None
        self.assertTrue(audio.change_playback(target, muted=True)[1])
        writer.enqueue.side_effect = lambda *args: props.update(softMute=True, softVolumes=[.5, .2],
                                                                  channelVolumes=[.5, .2])
        self.assertTrue(audio.change_playback(target, muted=True)[1])
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_rca_mute_gtk(self):
        route, props = self.rca_mute_fixture()
        app = Gtk.Application(application_id="org.openblaster.TestRcaMute", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue):
            for muted in (False, True):
                props["softMute"] = muted
                snap = self.observed()
                window.render(snap)
                window.render(self.observed())
                window.show_page("mixer")
                queue.assert_not_called()
                buttons = [w for w in descendants(window.grid) if isinstance(w, Gtk.Button)
                           and w.get_name() == "audio-control-sortie-mute"]
                self.assertEqual(len(buttons), 1)
                self.assertEqual(buttons[0].get_tooltip_text(), window.mute.get_tooltip_text())
                self.assertEqual(window.mute.has_css_class("capture-muted"), muted)
                for button in (window.mute, buttons[0]):
                    self.assertTrue(button.get_sensitive())
                    button.emit("clicked")
                    queue.assert_called_once_with(snap.playback_target(), muted=not muted)
                    queue.reset_mock()
            props.pop("softMute")
            window.render(self.observed())
            window.render(self.observed())
            self.assertFalse(window.mute.get_sensitive())
            mixer_mute = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-sortie-mute")
            self.assertFalse(mixer_mute.get_sensitive())
            self.handle.set.assert_not_called()

    def test_mint_direct_soft_volume_balance_and_stale_gesture(self):
        self.configured()
        self.mint_route(True)
        props = self.graph[1]["info"]["params"]["Props"][0]
        props["softVolumes"] = props["channelVolumes"] = [1., .125]
        writer = audio.CURRENT.get()
        writer.mixer_balances = {}

        def apply(conn, rev, op, index, slot, left, right):
            self.assertEqual((op, index, slot), (audio.Operation.VOLUME, 2, 1))
            props["softVolumes"] = props["channelVolumes"] = [left, right]

        writer.enqueue.side_effect = apply
        s = self.observed()
        target = s.playback_target()
        basis = audio.level_readback(s, target, "volume")
        for percent in (0, 90):
            audio.remember_mixer_balances(writer, s)
            s, error = audio.change_playback(target, percent=percent)
            self.assertIsNone(error)
            self.assertEqual(audio.playback_level(s), (percent, False))
        self.assertAlmostEqual(props["softVolumes"][0], .728985, places=5)
        self.assertEqual(audio.stereo_balance(audio.playback_gains(s)), -50)
        self.assertTrue(audio.change_playback(target, percent=30, expected_level=basis)[1])
        self.assertEqual(writer.enqueue.call_count, 2)
        self.handle.set.assert_not_called()

    def test_mint_stream_destination_is_not_the_default(self):
        self.configured()
        self.mint_route(True)
        self.active_plex_192()
        self.pcm(0, "p")
        self.pcm(1, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING")
        s = self.observed()
        window = SimpleNamespace(snapshot=s, switching=False, capture_key="mic",
                                 playback_meter=Mock(target=s.session.monitor, levels=(-20., -22.)),
                                 meter=Mock(target=None))
        self.assertEqual(Overview.connector_states(window, "zxr")["front_l"], (True, True, None, True))
        self.graph.append({"id": 80, "type": "Node", "info": {"props": {
            "media.class": "Audio/Sink", "node.name": "other", "object.serial": 500}}})
        for item in self.graph:
            if item["type"] == "Link":
                item["info"]["input-node-id"] = 80
        window.snapshot = self.observed()
        self.assertEqual(window.snapshot.session.applications[0].sink_nodes, (80,))
        self.assertEqual(Overview.connector_states(window, "zxr")["front_l"], (True, None, None, False))
        self.assertIsNone(window.snapshot.session.applications[0].target)
        audio.CURRENT.get().enqueue.assert_not_called()

    def test_mint_layout_never_leaves_direct(self):
        self.configured()
        self.mint_route(False)
        old = self.observed().playback_target()
        writer = audio.CURRENT.get()
        writer.enqueue.side_effect = lambda *args: self.mint_route(False)
        for rca in (True, False):
            self.mint_route(rca)
            self.values["Output Select"] = 2
            s = self.observed()
            for key, target in (("speakers", old), ("speakers", s.playback_target()),
                                ("processed_layout", s.playback_target())):
                _, error = audio.change_setting(target, setting=key, value="2.0",
                                                mint_expected=audio.mint_context(s) if key == "processed_layout" else None)
                self.assertTrue(error)
                writer.enqueue.assert_not_called()
                self.handle.set.assert_not_called()
                self.assertEqual(self.observed().card.settings["speakers"].value, "2.1")

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_mint_direct_layout_read_only_until_processed_return(self):
        from test_session_defaults import settings
        self.configured()
        self.graph.append(deepcopy(settings))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        app = Gtk.Application(application_id="org.openblaster.TestDirectLayout", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        writer = audio.CURRENT.get()
        writer.enqueue.side_effect = lambda *args: self.mint_route(False)
        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            for rca, phones in ((True, False), (False, True), (False, False)):
                with self.subTest(rca=rca, phones=phones):
                    self.mint_route(rca, phones)
                    self.values.update({"Output Select": 2, "Direct Output": int(not phones)})
                    window.render(self.observed())
                    window.render(self.observed())
                    window.show_page("playback")
                    self.assertEqual(tuple(window.channel_plan.names), ("FL", "FR"))
                    self.assertEqual(window.channel_plan.headphones, phones)
                    self.assertNotIn("speakers", [key for _, key in window.setting_widgets])
                    labels = [w.get_text() for w in descendants(window.analog_parts[0]) if isinstance(w, Gtk.Label)]
                    self.assertFalse(any("Disposition DSP mémorisée" in text or "Enceintes PCM 0 ·" in text
                                         or "2.1" in text or "Caisson" in text for text in labels))
                    if not phones:
                        self.assertIn(localized("Disposition effective", "Effective layout") if rca else localized("Disposition demandée", "Requested layout"), labels)
                        self.assertIn(localized("Stéréo 2.0 · FL / FR", "Stereo 2.0 · FL / FR"), labels)
                    self.assertTrue(window.balance_controls)
            writer.enqueue.assert_not_called()
            self.handle.set.assert_not_called()
            for mode in ("SBX", "DSP"):
                self.mint_route(True)
                s = self.observed()
                window.render(s)
                window.render(self.observed())
                after, message = audio.change_setting(s.playback_target(), setting="processed_mode", value=mode,
                                                      mint_expected=audio.mint_context(s))
                window.render(after)
                window.render(self.observed())
                self.assertEqual(audio.requested_processing(after.card), mode, message)
                self.assertEqual(tuple(window.channel_plan.names), ("FL", "FR", "LFE"))
                self.assertEqual(after.card.settings["speakers"].value, "2.1")
                self.assertTrue(next(w for w, key in window.setting_widgets if key == "speakers").is_sensitive())
            self.assertEqual([c.args for c in self.handle.set.call_args_list], [(audio.SBX, True), (audio.SBX, False)])

    def test_return_from_rca_at_192_uses_the_remembered_layout_even_with_auto_rate(self):
        from test_session_defaults import settings
        self.configured()
        self.graph.append(deepcopy(settings))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.mint_route(True)
        self.control("Speaker Config", mixer.TYPE_ENUMERATED, 0, items=("2.0", "2.1", "5.1"))
        base = self.observed()
        clock = replace(base.session.graph_clock, forced_quantum=1024)
        for layout, allowed in ((0, True), (1, False), (2, False)):
            self.values["Speaker Config"] = layout
            sample = self.observed()
            for force_rate, quantum in ((0, 128), (192000, 256), (0, 512), (0, 1024)):
                with self.subTest(layout=layout, forced=force_rate, quantum=quantum):
                    high = replace(sample, card=replace(sample.card, pcm=(192000, 2), pcm_endpoint="pcm1p"),
                                   session=replace(sample.session, node_rate=192000, graph_clock=replace(
                                       clock, forced_rate=force_rate, forced_quantum=quantum)))
                    self.assertEqual("SBX" in audio.processing_choices(high), allowed)
        audio.CURRENT.get().enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    def test_mint_profile_write_without_readback_never_confirms_or_retries(self):
        self.configured()
        self.mint_route(False)
        s = self.observed()
        with patch.object(audio.time, "monotonic", side_effect=[0, 5]):
            after, error = audio.change_setting(s.playback_target(), setting="output", value=audio.RCA_DIRECT,
                                                mint_expected=audio.mint_context(s))
        self.assertIn(localized("non confirmée", "unconfirmed"), error)
        self.assertEqual(after.session.analog_pcm, "0")
        audio.CURRENT.get().enqueue.assert_called_once()
        self.handle.set.assert_not_called()

    def test_mint_direct_acm_stays_on_pcm_zero(self):
        self.configured()
        self.mint_route(False)
        self.values.update({"Output Select": 2, "Direct Output": 0})
        s = self.observed()
        self.assertFalse(audio.rca_direct(s))
        self.assertEqual(s.card.requested_output, "Casque")
        self.assertFalse(s.playback_target().volume)
        self.assertIn(audio.RCA_DIRECT, audio.choices_for(s, "output"))

    def test_mint_rejects_ambiguous_routes_and_stale_confirmation(self):
        self.configured()
        self.mint_route(True)
        s = self.observed()
        for field in ("Route", "Profile", "EnumRoute", "EnumProfile"):
            self.mint_route(True)
            params = self.graph[0]["info"]["params"]
            params[field].append(params[field][0 if field == "Route" else -1])
            self.assertIsNone(self.observed().playback_target(), field)
        self.mint_route(True)
        self.graph[-1]["metadata"][0]["value"]["name"] = "HDMI"
        self.assertIsNone(self.observed().playback_target())
        self.graph[-1]["metadata"][0]["value"]["name"] = "fixture-21"
        self.values["Speaker Config"] = 0
        self.assertTrue(audio.change_setting(s.playback_target(), setting="output", value="Enceintes",
                                             mint_expected=audio.mint_context(s))[1])
        audio.CURRENT.get().enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_mint_external_change_refreshes_gtk_without_writes(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestMint", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue):
            for direct in (False, True, False):
                self.mint_route(direct)
                window.render(self.observed())
                window.render(self.observed())
                window.show_page("playback")
                # PCM 0 at -20 dB maps to 46 %, PCM 1 uses the node's cubic gain.
                self.assertEqual(window.scale.get_value(), 90 if direct else 46)
                self.assertEqual(window.mode_buttons["Direct"].has_css_class("selected"), direct)
                if direct:
                    self.assertEqual(tuple(window.channel_plan.names), ("FL", "FR"))
                    self.assertIn("PCM 1", window.zxr_rate_summary(window.snapshot))
                    self.assertIsNone(window.rate_plan_for_preview(window.snapshot))
                    with patch.object(Gtk, "AlertDialog") as dialog:
                        window.request_output(None, "Enceintes")
                        closed = dialog.return_value.choose.call_args.args[-1]
                        dialog.return_value.choose_finish.return_value = 1
                        window.drag_target = window.ready_target
                        window.dragging = True
                        window.scale.set_value(80)
                        self.graph[1]["info"]["props"]["object.serial"] += 1
                        window.render(self.observed())
                        closed(dialog.return_value, Mock())
                        GLib.source_remove(window.volume_timer)
                        window.finish_volume()
                        self.assertIsNone(window.volume_target)
                        window.render(self.observed())
                        self.assertEqual(window.scale.get_value(), 90)
            queue.assert_not_called()
        self.handle.set.assert_not_called()

    def test_missing_mint_ports_cannot_be_substituted_by_an_alsa_write(self):
        self.configured()
        target = self.observed().playback_target()
        after, error = audio.change_setting(target, setting="output", value="Casque")
        self.assertIsNotNone(error)
        self.assertEqual(after.card.requested_output, "Enceintes")
        self.handle.set.assert_not_called()

    def test_acm_mute_and_boost_are_independent_and_whu_is_not_writable(self):
        self.configured()
        self.control("Mic Monitor Playback Volume", mixer.TYPE_INTEGER, 50, maximum=100)
        target = self.observed().capture_target("mic")
        self.assertIsNotNone(target)
        after, error = audio.change_capture(target, key="mute", value=True)
        self.assertIsNone(error)
        self.assertFalse(after.card.mic_enabled)
        self.assertEqual(after.card.mic_channels, (80, 78))
        after, error = audio.change_capture(target, key="mic_gain", value=2)
        self.assertIsNone(error)
        self.assertEqual(after.card.capture_settings["mic_gain"].value, 2)
        self.assertEqual(after.card.capture_settings["monitor_level"].value, 50)
        self.assertEqual(audio.capture_choices(after, "monitor_level"), ())
        self.assertIsNone(after.capture_target("what_u_hear"))

    def test_voice_preset_writes_only_the_enum_and_requires_both_switches(self):
        self.configured()
        self.control(VOICE_MASTER, mixer.TYPE_BOOLEAN, False)
        self.control(VOICE_SWITCH, mixer.TYPE_BOOLEAN, False)
        self.control(VOICE_PRESET_CONTROL, mixer.TYPE_ENUMERATED, 0, items=VOICE_PRESETS)
        for master, enabled in ((False, False), (False, True), (True, False)):
            self.values.update({VOICE_MASTER: master, VOICE_SWITCH: enabled})
            observed = self.observed()
            self.assertEqual(observed.card.capture_settings["morph"].value, "Neutral")
            self.assertEqual(audio.capture_choices(observed, "morph"), ())
            _, error = audio.change_capture(observed.capture_target("mic"), key="morph", value="Robot")
            self.assertIsNotNone(error)
        self.handle.set.assert_not_called()
        self.values[VOICE_SWITCH] = True
        observed = self.observed()
        self.assertEqual(audio.capture_choices(observed, "morph"), VOICE_PRESETS)
        after, error = audio.change_capture(observed.capture_target("mic"), key="morph", value="Robot")
        self.assertIsNone(error)
        self.assertEqual(after.card.capture_settings["morph"].value, "Robot")
        self.assertTrue(after.card.capture_settings["morph_enabled"].value)
        self.assertEqual([call.args for call in self.handle.set.call_args_list], [(VOICE_PRESET_CONTROL, "Robot")])
        self.handle.controls[VOICE_PRESET_CONTROL] = replace(self.handle.controls[VOICE_PRESET_CONTROL], inactive=True)
        observed = self.observed()
        self.assertEqual(observed.card.capture_settings["morph"].value, "Robot")
        self.assertEqual(audio.capture_choices(observed, "morph"), ())

    def test_six_processing_directions_at_rest_keep_alsa_port_and_clock(self):
        self.configured()
        self.control("Direct Output", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.values["Output Select"] = 0
        writer = audio.CURRENT.get()
        for mode in ("SBX", "DSP", "Direct", "SBX", "Direct", "DSP"):
            with self.subTest(mode=mode):
                after, status = audio.change_processing(self.observed().playback_target(), mode)
                self.assertEqual(audio.requested_processing(after.card), mode, status)
                self.assertEqual(after.card.requested_output, "Casque")
                self.assertIsNone(audio.processing_mode(after.card))
        writer.write_clock.assert_not_called()

    def test_refused_direct_headphone_write_keeps_re_read_rca_and_reports_partial_result(self):
        self.configured()
        self.control("Direct Output", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.values["Output Select"] = 0
        writer = audio.CURRENT.get()
        writer.write_alsa_bound.side_effect = [0, audio.WriteRefused("Fermeture en cours")]
        after, status = audio.change_processing(self.observed().playback_target(), "Direct")
        self.assertIn(localized("sélection casque non confirmée", "headphone selection unconfirmed"), status)
        self.assertEqual(audio.requested_processing(after.card), "Direct")
        self.assertEqual(after.card.requested_output, "Enceintes")
        self.assertEqual(writer.write_alsa_bound.call_count, 2)

    def optical_fixture(self, exposed=True, default=False):
        self.configured()
        self.mint_route(False)
        params = self.graph[0]["info"]["params"]
        combined = {"name": "output:stereo-fallback+output:optical_out+input:stereo-fallback", "index": 6}
        params["EnumProfile"].append(combined)
        for route in params["EnumRoute"][:2]:
            route["profiles"].append(6)
        self.pcm(4, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING")
        self.pcm(5, "p")
        node = self.node(25, 4, rate=48000)
        props = dict(mute=False, softMute=False, channelMap=["FL", "FR"],
                     softVolumes=[.512, .125], channelVolumes=[.512, .125])
        node["info"]["params"]["Props"] = [props]
        node["info"]["state"] = "running"
        if exposed:
            params["Profile"] = [combined]
            self.graph.append(node)
        self.graph.append({"id": 80, "type": "Client", "info": {"props": {"application.process.binary": "wireplumber"}}})
        self.default = self.graph[3]["metadata"][0]["value"]
        if default:
            self.default["name"] = "fixture-25"
        return node

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_footer_and_mixer_share_the_observed_mute(self):
        optical = self.optical_fixture(default=True)
        props = optical["info"]["params"]["Props"][0]
        app = Gtk.Application(application_id="org.openblaster.TestOpticalMute", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with (patch.object(window.optical_meter, "start"), patch.object(window, "queue_request") as queue):
            window.render(self.observed())
            window.render(self.observed())
            window.show_page("mixer")
            self.assertTrue(window.mute.is_sensitive())
            strip = next(w for w in descendants(window) if w.get_name() == "audio-control-spdif-mute")
            self.assertTrue(strip.is_sensitive())
            target = window.ready_optical
            window.mute.emit("clicked")
            queue.assert_called_once_with(target, muted=True)
            queue.reset_mock()
            props.update(mute=True, softMute=True)
            window.render(self.observed())
            strip.emit("clicked")
            queue.assert_called_once_with(target, muted=False)
            self.assertEqual(window.mute.get_child().get_icon_name(), strip.get_child().get_icon_name())
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_combined_profile_offers_rca_direct_with_either_default(self):
        self.optical_fixture(default=True)
        app = Gtk.Application(application_id="org.openblaster.TestOpticalDirect", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with (patch.object(window.optical_meter, "start"), patch.object(Gtk, "AlertDialog") as dialog,
              patch.object(window, "queue_request") as queue):
            for name in ("fixture-25", "fixture-21"):
                with self.subTest(default=name):
                    self.default["name"] = name
                    window.render(self.observed())
                    window.render(self.observed())
                    self.assertTrue(window.mode_buttons["Direct"].is_sensitive())
                    window.mode_buttons["Direct"].emit("clicked")
                    self.assertIn("S/PDIF", dialog.call_args.kwargs["detail"])
                    closed = dialog.return_value.choose.call_args.args[-1]
                    dialog.return_value.choose_finish.return_value = 0
                    closed(dialog.return_value, Mock())
                    queue.assert_not_called()
                    dialog.return_value.choose_finish.return_value = 1
                    closed(dialog.return_value, Mock())
                    target = window.ready_optical if name == "fixture-25" else window.ready_target
                    self.assertIsNotNone(target)
                    queue.assert_called_once_with(
                        target, setting="output", value=audio.RCA_DIRECT,
                        mint_expected=(audio.optical_context(window.snapshot) if name == "fixture-25"
                                       else audio.mint_context(window.snapshot)))
                    queue.reset_mock()
                    dialog.reset_mock()
        self.handle.set.assert_not_called()

    def test_mint_profile_transition_can_outlive_a_temporary_default(self):
        self.configured()
        for direct, requested in ((False, audio.RCA_DIRECT), (True, "Enceintes")):
            with self.subTest(destination=requested):
                self.mint_route(direct)
                before = self.observed()
                self.mint_route(not direct)
                after = self.observed()
                transient = replace(before, session=replace(before.session, default_sink="Fallback",
                                                            default_output=None, playback_route=None))
                writer = audio.CURRENT.get()
                writer.enqueue.reset_mock()
                with patch.object(audio, "observe", side_effect=[before, before, transient, after]):
                    result, error = audio.change_setting(
                        before.playback_target(), setting="output", value=requested,
                        mint_expected=audio.mint_context(before))
                self.assertIsNone(error)
                self.assertEqual(result.playback_target().route.output, requested)
                writer.enqueue.assert_called_once()
        self.handle.set.assert_not_called()

    def test_optical_mute_preserves_divergent_gains_and_rejects_stale_requests(self):
        optical = self.optical_fixture(default=True)
        info = optical["info"]
        props = info["params"]["Props"][0]
        props["channelVolumes"] = [.8, .4]
        writer = audio.CURRENT.get()

        def mutate(_, revision, op, default, node, value, right):
            self.assertEqual((op, default, node, right),
                             (audio.Operation.OPTICAL_MUTE, "fixture-25", "fixture-25", 0.))
            props.update(mute=bool(value), softMute=bool(value))

        writer.enqueue.side_effect = mutate
        initial = self.observed()
        target = audio.optical_target(initial)
        original = initial.session.optical_levels
        for value in (True, False):
            observed = self.observed()
            after, error = audio.change_optical_mute(target, muted=value,
                                                     expected_level=observed.session.optical_levels)
            self.assertIsNone(error)
            self.assertEqual(after.session.optical_levels, replace(original, mute=value, soft_mute=value))
            self.assertEqual(after.card.master_channels, initial.card.master_channels)
            self.assertEqual(after.card.master_enabled, initial.card.master_enabled)

        for values in ({"object.serial": 126}, {"route.hw-mute": "true"}):
            with self.subTest(values=values), patch.dict(info["props"], values):
                self.assertIsNotNone(audio.change_optical_mute(target, muted=True)[1])
        self.pcm(5, "p", "format: S16_LE\nchannels: 2\nrate: 48000\n", state="RUNNING")
        self.assertIsNotNone(audio.change_optical_mute(target, muted=True)[1])
        self.pcm(5, "p")
        props["softVolumes"] = [.25, .125]
        self.assertIsNotNone(audio.change_optical_mute(target, muted=True, expected_level=original)[1])
        with patch.object(audio, "observe", side_effect=lambda: self.observed(generation=8)):
            self.assertIsNotNone(audio.change_optical_mute(target, muted=True)[1])
        self.assertEqual(writer.enqueue.call_count, 2)
        self.handle.set.assert_not_called()

    def test_optical_default_switches_to_rca_on_the_same_device_and_preserves_a_third_choice(self):
        self.optical_fixture(default=True)
        before = self.observed()
        path = audio.optical_rca_target(before)
        self.assertIsNotNone(path)
        self.assertIsNone(before.playback_target())
        self.assertEqual(path.analog_route.alternate_profile_name, "output:direct-stereo+input:stereo-fallback")
        writer = audio.CURRENT.get()

        self.graph = [row for row in self.graph if row["id"] != path.optical[0]]
        self.mint_route(True)
        self.default["name"] = "fixture-21"
        after = self.observed()
        self.assertNotEqual(path.analog[1], after.playback_target().route.serial)
        temporary = replace(after, session=replace(after.session, analog_node=None, playback_route=None,
                                                    default_sink="Fallback", default_output=None))
        for intermediate, expected in ((temporary, None), (
                replace(temporary, session=replace(temporary.session, configured_sinks=("another-card",))),
                localized("Sortie par défaut modifiée pendant la bascule.", "The default output changed during the switch."))):
            with self.subTest(expected=expected):
                writer.enqueue.reset_mock()
                with patch.object(audio, "observe", side_effect=[before, before, intermediate, after]):
                    result, error = audio.change_optical_rca(path, context=audio.optical_context(before))
                self.assertEqual(error, expected)
                writer.bound.assert_called_with(path.generation, *path.optical[:2], *path.device)
                writer.enqueue.assert_called_once_with(
                    None, writer.watch_route.return_value, audio.Operation.PROFILE, 5, 0, 0., 0.)
                if expected is None:
                    self.assertTrue(audio.rca_direct(result))
                    self.assertEqual(audio.playback_level(result), (90, False))
                    self.assertEqual(result.card.settings["speakers"].value, "2.1")
        self.handle.set.assert_not_called()

    def test_profile_node_gap_preserves_the_generation_only_during_the_confirmed_switch(self):
        observe = audio.observe
        self.optical_fixture(default=True)
        path = audio.optical_rca_target(self.observed())
        self.assertIsNotNone(path)
        writer = audio.CURRENT.get()
        writer.begin_observation.return_value = path.generation
        writer.matches.return_value = True
        self.graph = [row for row in self.graph if not row["type"].endswith(":Node")]

        with audio.mint_profile_observation(path.device):
            gap = observe()
        self.assertEqual(gap.generation, path.generation)
        self.assertIsNone(gap.playback_target())
        self.assertIsNone(audio.optical_target(gap))
        writer.clear_card_readbacks.assert_called_once()
        writer.invalidate_card.assert_not_called()
        self.assertIsNone(observe().generation)
        writer.invalidate_card.assert_called_once()

    def test_return_from_rca_accepts_optical_default_restored_with_the_combined_profile(self):
        self.optical_fixture(default=True)
        combined = self.graph[0]["info"]["params"]["Profile"][0]
        after = self.observed()
        self.graph = [row for row in self.graph if row["id"] != after.session.optical_node]
        self.mint_route(True)
        self.graph[0]["info"]["params"]["EnumProfile"].append(combined)
        self.default["name"] = "fixture-21"
        before = self.observed()

        with patch.object(audio, "observe", side_effect=[before, before, after]):
            result, error = audio.change_default(audio.optical_target(before), destination="optique",
                                                 context=audio.optical_context(before))
        self.assertIsNone(error)
        self.assertEqual(result.session.default_output, "optique")
        writer = audio.CURRENT.get()
        writer.enqueue.assert_called_once()
        self.assertEqual(writer.enqueue.call_args.args[2:4], (audio.Operation.PROFILE, combined["index"]))
        self.handle.set.assert_not_called()

    def test_optical_profile_then_default_and_return_without_gain(self):
        node = self.optical_fixture(False)
        writer = audio.CURRENT.get()

        def apply(_, revision, op, index, name, left, right):
            self.assertEqual((left, right), (0., 0.))
            if op == audio.Operation.PROFILE:
                self.assertEqual(index, 6)
                params = self.graph[0]["info"]["params"]
                params["Profile"] = [params["EnumProfile"][-1]]
                self.graph.append(node)
            else:
                self.assertEqual(op, audio.Operation.SET_DEFAULT)
                self.assertEqual(self.default["name"], index)
                self.default["name"] = name

        writer.enqueue.side_effect = apply
        before = self.observed()
        for destination in ("optique", "analogique"):
            self.assertEqual(audio.optical_destination(before), destination)
            before, error = audio.change_default(audio.optical_target(before), destination=destination,
                                                 context=audio.optical_context(before))
            self.assertIsNone(error)
            self.assertEqual(before.session.default_output, destination)
        self.assertEqual(writer.enqueue.call_count, 3)
        self.handle.set.assert_not_called()

    def test_optical_existing_profile_revalidates_without_reapplying(self):
        node = self.optical_fixture()
        before = self.observed()
        writer = audio.CURRENT.get()

        def apply(_, revision, op, old, name, left, right):
            self.assertEqual(op, audio.Operation.SET_DEFAULT)
            self.default["name"] = name

        writer.enqueue.side_effect = apply
        after, error = audio.change_default(audio.optical_target(before), destination="optique",
                                            context=audio.optical_context(before))
        self.assertIsNone(error)
        writer.enqueue.assert_called_once()
        node["info"]["props"]["object.serial"] += 1
        self.assertTrue(audio.change_default(audio.optical_target(after), destination="analogique",
                                             context=audio.optical_context(after))[1])
        writer.enqueue.assert_called_once()
        self.graph[0]["info"]["params"]["Route"] = []
        self.assertIsNone(audio.optical_destination(self.observed()))
        self.handle.set.assert_not_called()

    def test_optical_qualified_from_rca_and_basic_capture_preserved(self):
        self.optical_fixture(False)
        params = self.graph[0]["info"]["params"]
        combined = params["EnumProfile"][-1]
        self.mint_route(True)
        params["EnumProfile"].append(combined)
        before = self.observed()
        self.assertEqual(audio.optical_destination(before), "optique")
        params["Profile"][0]["name"] = "basic:" + params["Profile"][0]["name"]
        self.assertIsNone(audio.optical_destination(self.observed()))
        combined["name"] = "basic:" + combined["name"]
        self.assertEqual(audio.optical_destination(self.observed()), "optique")

    def test_optical_profile_interrupted_no_followup_write(self):
        self.optical_fixture(False)
        before = self.observed()
        writer = audio.CURRENT.get()
        writer.enqueue.side_effect = lambda *args: writer.closing.is_set.configure_mock(return_value=True)
        _, error = audio.change_default(audio.optical_target(before), destination="optique",
                                        context=audio.optical_context(before))
        self.assertIn(localized("Profil demandé", "Profile requested"), error)
        writer.enqueue.assert_called_once()
        self.handle.set.assert_not_called()

    def test_optical_divergent_gain_observes_software_and_guards_both_arrays(self):
        node = self.optical_fixture(default=True)
        props = node["info"]["params"]["Props"][0]
        props.update(channelVolumes=[1., 1.], softVolumes=[.94118, .94118])
        snap = self.observed()
        path = audio.optical_target(snap)
        self.assertEqual(audio.optical_level(snap), (98, False))
        writer = audio.CURRENT.get()
        for key in ("channelVolumes", "softVolumes"):
            with self.subTest(key=key):
                original = props[key]
                props[key] = [.4, .4]
                _, error = audio.change_optical_volume(path, percent=60, expected_level=snap.session.optical_levels)
                self.assertTrue(error)
                props[key] = original
        writer.enqueue.assert_not_called()
        with patch.object(audio, "observe", side_effect=[snap, self.observed(generation=8), snap]):
            self.assertTrue(audio.change_optical_volume(path, percent=60)[1])
        writer.enqueue.assert_not_called()
        props.update(softVolumes=[.5, .25], softMute=True)
        def apply(_, revision, op, old, name, left, right):
            self.assertEqual(op, audio.Operation.OPTICAL_GAIN)
            props.update(softVolumes=[left, right], channelVolumes=[left, right])

        writer.enqueue.side_effect = apply
        after, error = audio.change_optical_volume(path, percent=50)
        self.assertIsNone(error)
        self.assertEqual(audio.optical_level(after), (50, True))
        self.assertEqual(props["channelVolumes"], [.125, .0625])
        self.assertEqual(props["softVolumes"], [.125, .0625])
        self.handle.set.assert_not_called()

    def test_optical_partial_gain_readback_and_invalid_arrays(self):
        props = self.optical_fixture()["info"]["params"]["Props"][0]
        writer = audio.CURRENT.get()
        path = audio.optical_target(self.observed())
        for key in ("channelVolumes", "softVolumes"):
            original = deepcopy(props)
            for invalid in (None, [], [1.], [1., 1., 1.], [True, .5], [-1., .5], [1.1, .2],
                            [float("nan"), .1], [float("inf"), .1], ["1", .2]):
                with self.subTest(key=key, invalid=invalid):
                    if invalid is None:
                        props.pop(key)
                    else:
                        props[key] = invalid
                    self.assertIsNone(audio.optical_level(self.observed()))
                    self.assertTrue(audio.change_optical_volume(path, percent=45)[1])
            props.update(original)
        writer.enqueue.assert_not_called()
        for key in ("channelVolumes", "softVolumes"):
            props.update(original)
            def partial(*args):
                props[key] = list(args[-2:])
            writer.enqueue.side_effect = partial
            self.assertTrue(audio.change_optical_volume(path, percent=45)[1])
        self.assertEqual(writer.enqueue.call_count, 2)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_divergent_gain_both_faders_and_no_initial_write(self):
        window = self.suspended_analog()
        props = self.graph[4]["info"]["params"]["Props"][0]
        props.update(channelVolumes=[1., 1.], softVolumes=[.94118, .94118])
        with patch.object(window, "queue_request") as queue:
            window.render(self.observed())
            window.show_page("mixer")
            fader = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-spdif-volume")
            for scale in (window.scale, fader):
                self.assertTrue(scale.is_sensitive())
                self.assertEqual(scale.get_value(), 98)
            props.update(softVolumes=[.125, .0625])
            window.render(self.observed())
            for scale in (window.scale, fader):
                self.assertEqual(scale.get_value(), 50)
            self.default["name"] = "fixture-21"
            window.render(self.observed())
            window.render(self.observed())
            self.assertNotEqual(window.scale.get_value(), 50)
            queue.assert_not_called()
        audio.CURRENT.get().enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    def test_optical_gain_stereo_and_stale_node(self):
        node = self.optical_fixture()
        snap = self.observed()
        path = audio.optical_target(snap)
        self.assertEqual(audio.optical_level(snap), (80, False))
        writer = audio.CURRENT.get()
        props = node["info"]["params"]["Props"][0]

        def apply(_, revision, op, old, name, left, right):
            self.assertEqual(op, audio.Operation.OPTICAL_GAIN)
            self.assertEqual((old, name), ("fixture-21", "fixture-25"))
            props.update(softVolumes=[left, right], channelVolumes=[left, right])

        writer.enqueue.side_effect = apply
        after, error = audio.change_optical_volume(path, percent=40, expected_level=snap.session.optical_levels)
        self.assertIsNone(error)
        self.assertEqual(audio.optical_level(after), (40, False))
        self.assertAlmostEqual(props["softVolumes"][1] / props["softVolumes"][0], .125 / .512)
        self.assertTrue(audio.change_optical_volume(path, percent=50, expected_level=snap.session.optical_levels)[1])
        node["info"]["props"]["object.serial"] += 1
        self.assertTrue(audio.change_optical_volume(path, percent=30)[1])
        writer.enqueue.assert_called_once()
        self.handle.set.assert_not_called()

    def test_optical_passthrough_and_uncertain_profile(self):
        node = self.optical_fixture(default=True)
        self.assertIsNotNone(audio.optical_level(self.observed()))
        node["info"]["props"]["flags"] = ["HW_VOLUME_CTRL"]
        self.assertIsNone(audio.optical_level(self.observed()))
        del node["info"]["props"]["flags"]
        self.pcm(5, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING")
        self.assertIsNone(audio.optical_level(self.observed()))
        self.pcm(5, "p")
        node["info"]["params"]["Format"][0]["mediaSubtype"] = "iec958"
        self.assertIsNone(audio.optical_level(self.observed()))
        self.graph[0]["info"]["params"]["EnumProfile"].pop()
        self.assertIsNone(audio.optical_target(self.observed()))

    def optical_stream(self):
        self.optical_fixture(default=True)
        self.active_plex_192()
        for item in self.graph:
            if item["type"] == "Link":
                item["info"]["input-node-id"] = 25
            if item["id"] == 40:
                item["info"]["params"] = deepcopy(self.graph[4]["info"]["params"])
                item["info"]["props"]["application.name"] = "Firefox"

    def test_optical_firefox_volume_follows_actual_destination(self):
        self.optical_stream()
        self.default["name"] = "fixture-21"
        before = self.observed()
        stream = before.session.applications[0]
        self.assertEqual(stream.sink_nodes, (25,))
        writer = audio.CURRENT.get()
        props = next(n for n in self.graph if n["id"] == 40)["info"]["params"]["Props"][0]

        def send(*args, gains, muted):
            self.assertIsNone(muted)
            props["channelVolumes"] = list(gains)

        writer.enqueue_mixer.side_effect = send
        _, error = audio.change_application(stream.target, application="volume", value=55)
        self.assertIsNone(error)
        self.graph[-1]["info"]["input-node-id"] = 21
        self.assertIsNone(self.observed().session.applications[0].target)
        self.assertTrue(audio.change_application(stream.target, application="volume", value=65)[1])
        writer.enqueue_mixer.assert_called_once()
        writer.enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_gtk_controls_and_monitor(self):
        self.optical_stream()
        snap = self.observed()
        self.assertTrue(audio.optical_active(snap.session))
        self.assertIsNotNone(snap.session.applications[0].target)
        app = Gtk.Application(application_id="org.openblaster.TestOptical", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with (patch.object(window.optical_meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window.meter, "start"), patch.object(Gtk, "AlertDialog") as dialog,
              patch.object(window, "queue_request") as queue):
            window.render(snap)
            window.render(self.observed())
            window.show_page("mixer")
            self.assertEqual(window.optical_meter.requested.serial, 125)
            sliders = {w.get_name(): w for w in descendants(window) if isinstance(w, Gtk.Scale)}
            self.assertTrue(sliders["audio-control-flux-volume-105"].is_sensitive())
            self.assertTrue(sliders["audio-control-spdif-volume"].is_sensitive())
            self.assertEqual(sliders["audio-control-spdif-volume"].get_value(), 80)
            self.assertTrue(window.scale.get_sensitive())
            self.assertEqual(window.scale.get_value(), 80)
            self.assertTrue(window.footer_optical.get_first_child().has_css_class("active"))
            window.show_page("playback")
            window.path_buttons["optical"].emit("clicked")
            queue.assert_not_called()
            labels = [w.get_label() for w in descendants(window) if isinstance(w, Gtk.Label)]
            self.assertTrue(any("PCM 4" in text for text in labels))
            self.assertTrue(any("S32_LE" in text for text in labels))
            button = next(w for w in descendants(window)
                          if isinstance(w, Gtk.Button) and w.get_label() == localized("Revenir à l’analogique", "Return to analog"))
            self.assertTrue(button.is_sensitive())
            button.emit("clicked")
            closed = dialog.return_value.choose.call_args.args[-1]
            dialog.return_value.choose_finish.return_value = 0
            closed(dialog.return_value, Mock())
            queue.assert_not_called()
            self.default["name"] = "fixture-21"
            window.render(self.observed())
            dialog.return_value.choose_finish.return_value = 1
            closed(dialog.return_value, Mock())
            queue.assert_not_called()
            self.assertTrue(audio.optical_active(window.snapshot.session))
            self.assertNotEqual(window.scale.get_value(), 80)

    def suspended_analog(self):
        self.optical_stream()
        self.graph[1]["info"].update(state="suspended")
        self.graph[1]["info"]["params"].pop("Format")
        self.pcm(0, "p", state="closed")
        app = Gtk.Application(application_id="org.openblaster.OpticalReturn", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start", side_effect=lambda target, m=meter: setattr(m, "target", target)))
        window.render(self.observed())
        window.render(self.observed())
        return window

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_overview_live_and_pages(self):
        window = self.suspended_analog()
        window.show_page("overview")
        meter = window.optical_meter
        self.assertIsNotNone(meter.requested)
        self.assertEqual(meter.requested.serial, 125)
        self.assertIsNone(window.playback_meter.requested)
        panels = tuple(window.panels)
        for page in ("overview", "mixer", "overview"):
            if page != window.page:
                window.show_page(page)
            display = window.optical_display
            self.assertIsNotNone(display)
            for db in (-12., -26.):
                meter.levels = meter.peaks = (db, -34.)
                window.optical_meter_changed()
                self.assertEqual(display.values[0][0], db)
                self.assertIs(display, window.optical_display)
            if page == "overview":
                texts = [w.get_label() for w in descendants(window.panels[0]) if isinstance(w, Gtk.Label)]
                self.assertTrue(any("S/PDIF" in t for t in texts))
                self.assertTrue(any("S32_LE" in t for t in texts))
                self.assertNotIn("80 %", texts)
                self.assertEqual(window.percent.get_label(), "80 %")
            if meter.start.call_count == 1 and page == "overview" and panels:
                self.assertEqual(tuple(window.panels), panels)
                panels = None
        meter.start.assert_called_once()
        self.graph[4]["info"]["props"]["object.serial"] += 1
        window.render(self.observed())
        self.assertIsNone(meter.requested)
        window.render(self.observed())
        self.assertEqual(meter.requested.serial, 126)
        self.assertIsNone(window.optical_display.values[0][0])
        window.show_page("playback")
        self.assertIsNone(meter.requested)
        audio.CURRENT.get().enqueue.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_reconnect_rejects_pending_gain_even_with_recycled_identity(self):
        window = self.suspended_analog()
        window.show_page("overview")
        first = window.ready_optical
        meter = window.optical_meter
        self.assertIsNotNone(first)
        self.assertEqual(meter.requested.generation, first.generation)
        with patch.object(window, "worker", Mock()), patch.object(window, "start_worker") as start:
            refresh = Future()
            window.pending = refresh
            window.queue_request(first, percent=90)
            self.assertIsNotNone(window.request)

            refresh.set_result(self.observed(generation=None))
            window.refreshed(refresh)
            self.assertIsNone(window.ready_optical)
            self.assertIsNone(window.request)
            self.assertIsNone(meter.requested)
            self.assertFalse(window.scale.is_sensitive())
            start.assert_not_called()

            for _ in range(2):
                window.render(self.observed(generation=8))
            fresh = window.ready_optical
            self.assertEqual(fresh, replace(first, generation=8))
            self.assertEqual(meter.requested.generation, 8)
            self.assertEqual(meter.start.call_count, 2)
            self.assertTrue(window.scale.is_sensitive())
            start.assert_not_called()

            window.queue_request(fresh, percent=70)
            self.assertIs(start.call_args.args[0], audio.change_optical_volume)
            self.assertEqual(start.call_args.args[1], fresh)
        audio.CURRENT.get().enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_return_clicks(self):
        window = self.suspended_analog()
        writer = audio.CURRENT.get()
        sends = []

        def send(_, revision, op, index, name, left, right):
            sends.append(op)
            self.assertEqual((left, right), (0., 0.))
            if op == audio.Operation.SET_DEFAULT:
                self.assertEqual(name, "fixture-21")
                self.default["name"] = name
            else:
                self.assertEqual(self.default["name"], "fixture-21")
                self.assertEqual((op, index), (audio.Operation.ROUTE, 1))
                params = self.graph[0]["info"]["params"]
                params["Route"][0] = dict(params["EnumRoute"][1], device=0)
                self.values["Output Select"] = 0

        writer.enqueue.side_effect = send
        def run(operation, target, **kw):
            snap, error = operation(target, **kw)
            self.assertIsNone(error)
            self.assertEqual(snap.session.default_output, "analogique")
            self.assertEqual(snap.session.applications[0].sink_nodes, (25,))
            window.writing = window.switching = False

        with (patch.object(window, "worker", Mock()), patch.object(window, "start_worker", side_effect=run),
              patch.object(Gtk, "AlertDialog") as dialog):
            window.show_page("playback")
            back = next(w for w in descendants(window) if isinstance(w, Gtk.Button)
                        and w.get_label() == localized("Revenir à l’analogique", "Return to analog"))
            self.assertFalse(any(isinstance(key, tuple) and key[0] == "output" for _, key in window.setting_widgets))
            for button in (back, window.output_buttons["Enceintes"], window.output_buttons["Casque"]):
                self.default["name"] = "fixture-25"
                self.values["Output Select"] = 1
                params = self.graph[0]["info"]["params"]
                params["Route"][0] = dict(params["EnumRoute"][0], device=0)
                sends.clear()
                window.sync_controls()
                self.assertTrue(button.is_sensitive(), button.get_tooltip_text())
                for answer in (0, 1):
                    dialog.reset_mock()
                    button.emit("clicked")
                    dialog.return_value.choose.assert_called_once()
                    dialog.return_value.choose_finish.return_value = answer
                    dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
                    if not answer:
                        self.assertFalse(sends)
                expected = [audio.Operation.SET_DEFAULT]
                if button == window.output_buttons["Casque"]:
                    expected.append(audio.Operation.ROUTE)
                self.assertEqual(sends, expected)
        self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_optical_overview_coexistence_and_pinned_analog(self):
        window = self.suspended_analog()
        window.show_page("overview")
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n", state="RUNNING")
        self.graph[1]["info"]["state"] = "running"
        self.graph.extend([
            {"id": 83, "type": "Node", "info": {"state": "running", "props": {
                "media.class": "Stream/Output/Audio", "object.serial": 183, "application.name": "Music"}}},
            {"id": 84, "type": "Link", "info": {"state": "active", "input-node-id": 21, "output-node-id": 83}},
        ])
        window.render(self.observed())
        self.assertEqual(window.playback_meter.requested.serial, 130)
        self.assertEqual(window.optical_meter.requested.serial, 125)
        self.assertIsNone(window.ready_target)
        window.playback_meter.levels = (-10., -11.)
        window.playback_meter_changed()
        window.optical_meter.levels = (-5., -6.)
        window.optical_meter_changed()
        self.assertEqual(window.playback_widgets[0][0].values[0][0], -10.)
        self.assertEqual(window.optical_display.values[0][0], -5.)
        self.graph[4]["info"]["state"] = "suspended"
        self.pcm(4, "p", state="closed")
        window.render(self.observed())
        window.render(self.observed())
        self.assertIsNone(window.optical_meter.requested)
        self.assertEqual(len(window.playback_widgets), 1)
        self.assertIsNone(window.optical_display)
        self.default["name"] = "fixture-21"
        for _ in range(2):
            snap = self.observed()
            monitor = replace(snap.session.monitor, generation=snap.generation)
            window.render(replace(snap, session=replace(snap.session, monitor=monitor)))
        self.assertEqual(window.playback_meter.requested.serial, 130)
        self.assertIsNone(window.optical_meter.requested)
        writer = audio.CURRENT.get()
        writer.enqueue.assert_not_called()
        self.handle.set.assert_not_called()

    def test_optical_return_waits_for_fresh_target_and_stops_on_replacement(self):
        self.optical_fixture(default=True)
        writer = audio.CURRENT.get()
        before = self.observed()
        self.default["name"] = "fixture-21"
        analog = self.observed()
        pending = replace(analog, session=replace(analog.session, playback_route=None))
        self.graph[1]["info"]["props"]["object.serial"] += 1
        replaced = self.observed()
        with patch.object(audio, "observe", side_effect=[before, before, pending, analog, replaced, replaced]):
            result, error = audio.change_default(audio.optical_target(before), destination="analogique",
                                                 port="Casque", context=audio.optical_context(before))
        self.assertIs(result, replaced)
        self.assertIn(localized("Défaut analogique relu", "Analog default read back"), error)
        writer.enqueue.assert_called_once()
        self.assertEqual(writer.enqueue.call_args.args[2], audio.Operation.SET_DEFAULT)
        self.handle.set.assert_not_called()

    def test_optical_return_does_not_resume_after_default_reverted(self):
        self.optical_fixture(default=True)
        before = self.observed()
        self.default["name"] = "fixture-21"
        analog = self.observed()
        pending = replace(analog, session=replace(analog.session, playback_route=None))
        with patch.object(audio, "observe", side_effect=[before, before, pending, before, analog]):
            result, error = audio.change_default(audio.optical_target(before), destination="analogique",
                                                 port="Enceintes", context=audio.optical_context(before))
        self.assertIn(localized("optique", "optical"), error or "")
        self.assertEqual(result.session.default_output, "optique")
        audio.CURRENT.get().enqueue.assert_called_once()

    def test_optical_return_rejects_another_default_or_ambiguous_route(self):
        self.optical_fixture(default=True)
        before = self.observed()
        self.default["name"] = "another-card"
        self.assertIsNone(audio.optical_destination(self.observed()))
        self.assertTrue(audio.change_default(audio.optical_target(before), destination="analogique",
                                             context=audio.optical_context(before), port="Casque")[1])
        self.default["name"] = "fixture-25"
        routes = self.graph[0]["info"]["params"]["Route"]
        routes.append(deepcopy(routes[0]))
        self.assertFalse(audio.optical_return_ports(self.observed()))
        self.assertIsNone(audio.optical_destination(self.observed()))
        audio.CURRENT.get().enqueue.assert_not_called()

    def active_plex_192(self, *, safe_speaker_clock=False, speaker_quantum=1024):
        if safe_speaker_clock:
            from test_session_defaults import settings
            self.control("Speaker Config", mixer.TYPE_ENUMERATED, 0, items=("2.0", "2.1", "5.1"))
            clock = deepcopy(settings)
            clock["metadata"][1]["value"] = speaker_quantum
            clock["metadata"][2]["value"] = "[ 48000 96000 192000 ]"
            self.graph.append(clock)
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 192000\n",
                 state="RUNNING\ntrigger_time: 12.30")
        self.graph += [
            {"id": 40, "type": "Node", "info": {"state": "running", "props": {
                "media.class": "Stream/Output/Audio", "object.serial": 105, "application.name": "Plex",
            }}},
        ]
        for i, channel in enumerate(("FL", "FR")):
            incoming, outgoing = 50 + i, 60 + i
            for ident in (incoming, outgoing):
                self.graph.append({"id": ident, "type": "Port", "info": {"props": {"audio.channel": channel}}})
            self.graph.append({"id": 70 + i, "type": "Link", "info": {
                "state": "active", "input-node-id": 21, "output-node-id": 40,
                "input-port-id": incoming, "output-port-id": outgoing,
            }})
        self.graph[1]["info"]["state"] = "running"

    def test_active_direct_to_sbx_waits_for_new_pcm_without_changing_clock_or_pausing(self):
        self.assert_direct_to_sbx_after_pcm_restart(96000)

    def test_active_direct_to_sbx_also_waits_if_the_pcm_restarts_at_192_khz(self):
        self.assert_direct_to_sbx_after_pcm_restart(192000, quantum=128)

    def assert_direct_to_sbx_after_pcm_restart(self, rate, *, quantum=1024):
        self.configured()
        self.control("Direct Output", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.values["Output Select"] = 2
        self.active_plex_192(safe_speaker_clock=True, speaker_quantum=quantum)
        right_link = self.graph.pop()
        _, refused = audio.change_processing(self.observed().playback_target(), "SBX")
        self.assertIn(localized("liens stéréo actifs non confirmés", "active stereo links are unconfirmed"), refused)
        self.handle.set.assert_not_called()
        self.graph.append(right_link)
        store_value = self.handle.set.side_effect

        def resume(name, value, *, write):
            store_value(name, value, write=write)
            if name == "Output Select":
                self.pcm(0, "p", state="SETUP")

        self.handle.set.side_effect = resume

        def restart(_delay):
            self.pcm(0, "p", f"format: S32_LE\nchannels: 2\nrate: {rate}\n",
                     state="RUNNING\ntrigger_time: 13.00")

        with patch.object(audio.time, "sleep", side_effect=restart) as wait:
            after, status = audio.change_processing(self.observed().playback_target(), "SBX")
        wait.assert_called_once()
        self.assertIn(localized("PCM redémarré", "PCM restarted"), status)
        self.assertEqual(audio.requested_processing(after.card), "SBX")
        self.assertIsNone(audio.processing_mode(after.card))
        self.assertEqual(after.session.graph_clock.forced_quantum, quantum)
        audio.CURRENT.get().write_clock.assert_not_called()

    def test_192_khz_master_write_is_refused_when_the_stereo_route_changes_before_emission(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.active_plex_192(safe_speaker_clock=True)
        target = self.observed().playback_target()
        writer = audio.CURRENT.get()

        def watch(*_args, **_kwargs):
            self.graph.pop()  # The right link is gone at the fresh read.
            return 7

        writer.watch_mixer.side_effect = watch
        _, status = audio.change_processing(target, "SBX")
        self.assertIn(localized("non confirmé", "unconfirmed"), status)
        self.handle.set.assert_not_called()

    def test_sbx_page_command_does_not_follow_a_recreated_plex_stream(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.active_plex_192(safe_speaker_clock=True)
        original = self.observed()
        next(obj for obj in self.graph if obj["id"] == 40)["info"]["props"]["object.serial"] = 106
        replaced = self.observed()
        self.assertEqual(original.playback_target(), replaced.playback_target())
        with patch.object(audio, "observe", side_effect=[original, replaced, replaced]):
            _, status = audio.change_setting(original.playback_target(), setting="sbx_master", value=True)
        self.assertIn(localized("non confirmé", "unconfirmed"), status)
        self.handle.set.assert_not_called()

    def test_192_khz_master_switch_requires_the_qualified_rca_pcm_and_both_links(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.active_plex_192()
        self.values["Output Select"] = 0
        self.assertNotIn("SBX", audio.processing_choices(self.observed()))
        self.values["Output Select"] = 1
        self.pcm(0, "p", "format: S16_LE\nchannels: 2\nrate: 192000\n",
                 state="RUNNING\ntrigger_time: 12.30")
        self.assertNotIn("SBX", audio.processing_choices(self.observed()))
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 192000\n",
                 state="RUNNING\ntrigger_time: 12.30")
        self.graph.pop()
        self.assertNotIn("SBX", audio.processing_choices(self.observed()))

    def test_discord_headphone_route_can_switch_between_dsp_and_sbx_at_192_khz(self):
        self.configure_discord_headphones()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        before = self.observed()
        target = before.playback_target()
        self.assertIn("DSP", audio.processing_choices(before))
        after, status = audio.change_processing(target, "DSP")
        self.assertEqual(audio.requested_processing(after.card), "DSP", status)
        after, status = audio.change_setting(target, setting="sbx_master", value=True)
        self.assertIn(localized("PCM toujours en lecture", "PCM still playing"), status)
        self.assertEqual(audio.requested_processing(after.card), "SBX")
        self.assertEqual(after.card.pcm_started, before.card.pcm_started)
        audio.CURRENT.get().write_clock.assert_not_called()

    def configure_discord_headphones(self):
        self.configured()
        self.active_plex_192()
        self.values["Output Select"] = 0
        self.graph[0]["info"]["params"]["Route"][0]["name"] = "creative-zxr-output;output-headphones"
        stream = next(obj for obj in self.graph if obj["id"] == 40)
        stream["info"]["props"]["application.name"] = "WEBRTC VoiceEngine"
        props = {"channelVolumes": [1., .5], "mute": False, "channelMap": ["FL", "FR"]}
        stream["info"]["params"] = {"Props": [props], "Format": [{"rate": 48000}]}
        return props

    def test_discord_volume_writes_the_zxr_stream_and_never_alsa_master(self):
        props = self.configure_discord_headphones()
        before = self.observed()
        stream = before.session.applications[0]
        self.assertIsNotNone(stream.target)
        self.assertEqual(stream.target.model, "zxr")
        writer = audio.CURRENT.get()
        writer.enqueue_mixer.side_effect = lambda *_args, gains, muted: props.update(channelVolumes=list(gains))
        after, error = audio.change_application(stream.target, application="volume", value=50)
        self.assertIsNone(error)
        self.assertEqual(after.session.applications[0].percent, 50)
        self.assertEqual(after.card.master_channels, before.card.master_channels)
        writer.bound.assert_called_once_with(7, stream.target.node_id, stream.target.serial, 0, 0)
        writer.watch_mixer.assert_called_once_with(None, on_route=False, watch_links=True)
        self.handle.set.assert_not_called()

    def test_discord_recreated_between_reads_rejects_stale_zxr_volume(self):
        self.configure_discord_headphones()
        target = self.observed().session.applications[0].target
        self.assertIsNotNone(target)
        writer = audio.CURRENT.get()

        def watch(*_args, **_kwargs):
            next(obj for obj in self.graph if obj["id"] == 40)["info"]["props"]["object.serial"] += 1
            return 7

        writer.watch_mixer.side_effect = watch
        _, error = audio.change_application(target, application="volume", value=50)
        self.assertIn(localized("cible a changé", "target changed"), error)
        writer.enqueue_mixer.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_discord_slider_and_sbx_master_are_actionable_on_zxr_headphones(self):
        self.configure_discord_headphones()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        app = Gtk.Application(application_id="org.openblaster.TestZxrDiscord", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue):
            window.render(self.observed())
            window.render(self.observed())
            target = window.ready_target
            stream = window.snapshot.session.applications[0]
            window.show_page("mixer")
            fader = next(widget for widget in descendants(window.grid)
                         if widget.get_name() == f"audio-control-flux-volume-{stream.serial}")
            self.assertTrue(fader.is_sensitive())
            with (patch.object(window, "worker", Mock()), patch("overview.GLib.timeout_add", return_value=123) as timer):
                fader.set_value(50)
                timer.call_args.args[1]()
            queue.assert_called_once_with(stream.target, application="volume", value=50)
            queue.reset_mock()
            window.show_page("sbx")
            master = next(widget for widget, key in window.setting_widgets if key == "sbx_master")
            self.assertTrue(master.is_sensitive())
            self.assertTrue(window.mode_buttons["DSP"].is_sensitive())
            master.emit("clicked")
            queue.assert_called_once_with(target, setting="sbx_master", value=False)

    def test_master_sbx_toggles_on_192_khz_rca_without_restarting_pcm_or_writing_other_effects(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, False)
        self.active_plex_192(safe_speaker_clock=True, speaker_quantum=256)
        before = self.observed()
        self.assertIn("SBX", audio.processing_choices(before))
        self.assertEqual(audio.choices_for(before, "sbx_master"), (False, True))
        self.assertEqual(audio.choices_for(before, "eq_switch"), (False, True))
        target = before.playback_target()
        after, status = audio.change_processing(target, "SBX")
        self.assertEqual(audio.requested_processing(after.card), "SBX", status)
        self.assertEqual(after.card.pcm_started, before.card.pcm_started)
        self.assertIsNone(audio.processing_mode(after.card))
        after, _ = audio.change_setting(target, setting="sbx_master", value=False)
        self.assertEqual(audio.requested_processing(after.card), "DSP")
        self.assertEqual(after.session.graph_clock.forced_quantum, 256)
        self.assertEqual([call.args for call in self.handle.set.call_args_list],
                         [(audio.SBX, True), (audio.SBX, False)])
        audio.CURRENT.get().write_clock.assert_not_called()

    def test_a_replacement_plex_stream_during_192_khz_recovery_requires_a_new_sbx_request(self):
        self.configured()
        self.control("Direct Output", mixer.TYPE_ENUMERATED, 1, items=("Headphones", "Speakers"))
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.values["Output Select"] = 2
        self.active_plex_192(safe_speaker_clock=True)
        store_value = self.handle.set.side_effect

        def resume(name, value, *, write):
            store_value(name, value, write=write)
            self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 192000\n",
                     state="RUNNING\ntrigger_time: 13.00")
            next(obj for obj in self.graph if obj["id"] == 40)["info"]["props"]["object.serial"] = 106

        self.handle.set.side_effect = resume
        after, status = audio.change_processing(self.observed().playback_target(), "SBX")
        self.assertIn(localized("flux remplacé", "stream replaced"), status)
        self.assertEqual(audio.requested_processing(after.card), "DSP")
        self.assertEqual(self.handle.set.call_args.args, ("Output Select", "Speakers"))
        self.assertIn("SBX", audio.processing_choices(after))

    def test_eq_uses_tenths_of_db_and_flat_preserves_pregain_with_sbx_off(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, True)
        for key in audio.EQ_GAINS:
            self.control(audio.EQ_GAINS[key][0], mixer.TYPE_INTEGER, -24, minimum=-120, maximum=120)
        target = self.observed().playback_target()
        after, status = audio.change_setting(target, setting="eq_31Hz", value=-120)
        self.assertIsNone(status)
        self.assertEqual(after.card.settings["eq_31Hz"].value, -120)
        after, status = audio.change_setting(target, setting="eq_flat", value=True)
        self.assertIsNone(status)
        self.assertEqual(after.card.settings["eq_pregain"].value, -24)
        self.assertTrue(all(after.card.settings[key].value == 0 for key in audio.EQ_BAND_KEYS))

    def test_eq_custom_is_read_back_but_never_written(self):
        self.configured()
        self.control("EQ Preset", mixer.TYPE_ENUMERATED, 0, items=("Flat", "Rock", "Custom"))
        start = self.observed()
        target = start.playback_target()
        self.assertEqual(audio.choices_for(start, "eq_preset"), ("Flat", "Rock"))
        _, error = audio.change_setting(target, setting="eq_preset", value="Custom")
        self.assertIsNotNone(error)
        self.handle.set.assert_not_called()
        self.values["EQ Preset"] = 2
        manual = self.observed()
        self.assertEqual(manual.card.settings["eq_preset"].value, "Custom")
        self.assertEqual(manual.card.settings["eq_preset"].choices, ("Flat", "Rock", "Custom"))
        after, error = audio.change_setting(target, setting="eq_preset", value="Rock")
        self.assertIsNone(error)
        self.assertEqual(after.card.settings["eq_preset"].value, "Rock")
        self.handle.set.assert_called_once()
        self.handle.controls["EQ Preset"].items = ["Flat", "Rock"]
        self.assertEqual(audio.choices_for(self.observed(), "eq_preset"), ("Flat", "Rock"))

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_eq_menu_tracks_manual_readback_and_unreadable_controls_recover(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False, inactive=True)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, True)
        self.control("EQ Preset", mixer.TYPE_ENUMERATED, 0, items=("Flat", "Rock", "Custom"))
        self.control("EQ 31Hz Volume", mixer.TYPE_INTEGER, 0, minimum=-120, maximum=120)
        self.control("EQ Pre-gain Volume", mixer.TYPE_INTEGER, 0, minimum=-120, maximum=120)
        self.control("FX Surround Switch", mixer.TYPE_BOOLEAN, True)
        self.control("FX Surround Volume", mixer.TYPE_INTEGER, 42, maximum=100)
        app = Gtk.Application(application_id="org.openblaster.TestZxrEqReadback",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        unreadable = set()

        def read(name, **_):
            if name in unreadable:
                raise OSError("Unconfirmed ALSA control")
            return self.values[name]

        def labels(container):
            return [widget.get_label() for widget in descendants(container) if isinstance(widget, Gtk.Label)]

        def control(key):
            return next(widget for widget, name in window.setting_widgets if name == key)

        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(self.handle.get, "side_effect", read)):
            window.present()
            window.render(self.observed())
            window.render(self.observed())
            window.show_page("equalizer")
            preset = control("eq_preset")
            self.assertEqual(labels(preset.get_popover()), ["Flat", "Rock"])
            self.assertIn("Flat", labels(preset.get_child()))
            self.values.update({"EQ Preset": 2, "EQ 31Hz Volume": 15})
            window.render(self.observed())
            self.assertIs(control("eq_preset"), preset)
            self.assertIn(localized("Réglage manuel", "Manual setting"), labels(preset.get_child()))
            self.assertNotIn("Custom", labels(window.grid))
            self.values["EQ Preset"] = 1
            window.render(self.observed())
            self.assertIs(control("eq_preset"), preset)
            self.assertIn("Rock", labels(preset.get_child()))
            self.assertEqual([button.get_child().get_label() for button in descendants(preset.get_popover())
                              if isinstance(button, Gtk.Button) and button.has_css_class("selected")], ["Rock"])
            unreadable.update(("EQ Pre-gain Volume", "EQ 31Hz Volume"))
            window.render(self.observed())
            settle()
            self.assertFalse(control("eq_pregain").is_sensitive())
            self.assertFalse(control("eq_31Hz").is_sensitive())
            self.assertTrue(control("eq_switch").is_sensitive())
            self.assertIn(localized("Courbe indisponible", "Curve unavailable"), labels(window.grid))
            unreadable.clear()
            window.render(self.observed())
            self.assertTrue(control("eq_31Hz").is_sensitive())
            window.show_page("scout")
            self.assertIn(localized("Inactif", "Inactive"), labels(window.grid))
            unreadable.add("Scout Mode")
            window.render(self.observed())
            self.assertIn(localized("Inactif · valeur indisponible", "Inactive · value unavailable"), labels(window.grid))
            self.assertIn(localized("Contrôle ALSA relevé", "ALSA control observed"), labels(window.grid))
            self.assertFalse(control("sbx_scout").is_sensitive())
            window.show_page("equalizer")
            self.assertFalse(control("eq_switch").is_sensitive())
            window.show_page("sbx")
            self.assertFalse(control("sbx_surround_switch").is_sensitive())
            self.assertIn(localized("Inactif · valeur indisponible", "Inactive · value unavailable"), labels(window.grid))
            unreadable.clear()
            crossover = "FX Bass Crossover (10 Hz)"
            self.control(crossover, mixer.TYPE_INTEGER, 8, minimum=1, maximum=100, inactive=True)
            unreadable.update(("FX Surround Switch", crossover))
            self.handle.controls["Scout Mode"].inactive = False
            sample = self.observed()
            self.assertEqual(sample.card.settings["sbx_bass_crossover"],
                             audio.Setting(None, tuple(range(1, 101)), False, True))
            window.render(sample)
            self.assertFalse(control("sbx_surround_switch").is_sensitive())
            self.assertIn(localized("Valeur indisponible", "Value unavailable"), labels(window.grid))
            self.assertIn(localized("Inactif · valeur indisponible", "Inactive · value unavailable"), labels(window.grid))
            unreadable.clear()
            window.render(self.observed())
            self.assertTrue(control("sbx_surround_switch").is_sensitive())
            window.show_page("scout")
            self.assertTrue(control("sbx_scout").is_sensitive())

    def test_effect_permissions_follow_scout_direct_and_speaker_layout(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, True)
        self.control("Speaker Config", mixer.TYPE_ENUMERATED, 0, items=("2.0", "2.1", "4.0", "4.1", "5.1"))
        self.control("Speaker Polarity Invert Front L Switch", mixer.TYPE_BOOLEAN, False)
        self.control("Speaker Polarity Invert Rear L Switch", mixer.TYPE_BOOLEAN, False)
        snapshot = self.observed()
        self.assertEqual(audio.choices_for(snapshot, "speakers"), ("2.0", "2.1"))
        self.assertEqual(audio.choices_for(snapshot, "speaker_polarity_0"), (False, True))
        self.assertEqual(audio.choices_for(snapshot, "speaker_polarity_4"), ())
        target = snapshot.playback_target()
        snapshot, status = audio.change_setting(target, setting="sbx_scout", value=True)
        self.assertIn(localized("relevé Smart Volume et égaliseur incomplet", "Smart Volume and equalizer readings incomplete"), status)
        self.assertEqual(audio.choices_for(snapshot, "eq_switch"), ())
        self.values["Output Select"] = 2
        self.assertEqual(audio.choices_for(self.observed(), "sbx_scout"), ())

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_speaker_layout_recovers_from_192_khz_after_confirmed_rate_or_pcm_release(self):
        from test_session_defaults import settings

        self.configured_acm_jack()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        name = "Speaker Config"
        self.control(name, mixer.TYPE_ENUMERATED, 1, items=("2.0", "2.1", "5.1"))
        clock = deepcopy(settings)
        clock["metadata"][1]["value"] = 256
        clock["metadata"][2]["value"] = "[ 48000 96000 192000 ]"
        clock["metadata"].append({"subject": 0, "key": "clock.rate", "value": 48000})
        self.graph.append(clock)
        self.active_plex_192()
        node_format = self.graph[1]["info"]["params"]["Format"][0]
        node_format["rate"] = 192000
        before = self.observed()
        self.assertEqual(before.card.settings["speakers"].value, "2.1")
        self.assertEqual(before.card.pcm, (192000, 2))
        self.assertEqual(before.session.node_rate, 192000)
        self.assertEqual(before.session.graph_rate, 48000)
        self.assertEqual(audio.requested_processing(before.card), "DSP")
        self.assertEqual(audio.choices_for(before, "speakers"), ())
        target = before.playback_target()
        self.assertIsNotNone(target)
        for value in ("2.0", "2.1", "5.1"):
            self.assertIsNotNone(audio.change_setting(target, setting="speakers", value=value)[1])
        self.handle.set.assert_not_called()

        rates = audio.rates
        preference = rates.Preference(0, 256, True)
        policy = rates.Policy(audio.rate_card_key(before.card), preference, "",
                              rates.ZXR_DIRECT, True, "fixture")
        unowned = (3, rates.RatePlan(0, 256))
        before = replace(before, rate_policy=policy, clock_observation=unowned)
        self.assertEqual(audio.rate_consent(before, preference).plan, rates.RatePlan(96000, 256))

        app = Gtk.Application(application_id="org.openblaster.TestSpeakerLayoutRecovery",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        self.enterContext(patch.object(window, "worker", Mock()))
        # Render the two confirmed samples and exercise the real GTK callbacks.
        queue = self.enterContext(patch.object(window, "queue_request"))
        dialog = self.enterContext(patch.object(Gtk, "AlertDialog"))
        window.render(before)
        window.render(replace(before))
        window.show_page("playback")

        def widget(name):
            return next((child for child in descendants(window.grid) if child.get_name() == name), None)

        def answer(choice):
            instance = dialog.return_value
            instance.choose_finish.return_value = choice
            instance.choose.call_args.args[2](instance, None)

        select = widget("audio-control-speakers")
        self.assertFalse(select.is_sensitive())
        self.assertIn(localized("La disposition est verrouillée tant que la lecture dépasse 96 kHz.", "Speaker layout is locked while playback exceeds 96 kHz."),
                      next(w.get_label() for w in descendants(window.grid)
                           if isinstance(w, Gtk.Label) and w.get_visible()
                           and localized("pour libérer le PCM 0", "until PCM 0 is released") in w.get_label()))
        recovery = widget("speaker-layout-rate-recovery")
        self.assertIsNotNone(recovery)
        self.assertTrue(recovery.is_sensitive())
        recovery.emit("clicked")
        self.assertIn("96000", dialog.call_args.kwargs["detail"])
        self.assertIn(localized("tout le graphe", "entire PipeWire graph"), dialog.call_args.kwargs["detail"])
        answer(0)
        queue.assert_not_called()
        widget("speaker-layout-rate-recovery").emit("clicked")
        answer(1)
        self.assertEqual(queue.call_args.args, (target,))
        self.assertEqual(queue.call_args.kwargs["approved_plan"].plan, rates.RatePlan(96000, 256))
        self.assertTrue(queue.call_args.kwargs["replace_forcing"])
        self.handle.set.assert_not_called()

        clock["metadata"][0]["value"] = 96000
        # A metadata change alone does not reopen Speaker Config.
        window.render(replace(self.observed(), rate_policy=policy))
        self.assertFalse(widget("audio-control-speakers").is_sensitive())
        self.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 96000\n",
                 state="RUNNING\ntrigger_time: 13.00")
        window.render(replace(self.observed(), rate_policy=policy))
        select = widget("audio-control-speakers")
        self.assertFalse(select.is_sensitive())
        node_format["rate"] = 96000
        low = self.observed()
        window.render(replace(low, rate_policy=policy))
        self.assertIs(widget("audio-control-speakers"), select)
        self.assertTrue(select.is_sensitive())
        self.assertFalse(widget("speaker-layout-rate-recovery").get_visible())
        options = {w.get_child().get_label(): w for w in descendants(select.get_popover())
                   if isinstance(w, Gtk.Button) and w.has_css_class("audio-option")}
        self.assertTrue(options["2.0"].is_sensitive())
        self.assertTrue(options["2.1"].is_sensitive())
        self.assertFalse(options["5.1"].is_sensitive())
        self.assertIsNotNone(audio.change_setting(low.playback_target(), setting="speakers", value="5.1")[1])
        self.handle.set.assert_not_called()

        queue.reset_mock()
        options["2.0"].emit("clicked")
        settle()
        queue.assert_called_once_with(low.playback_target(), setting="speakers", value="2.0")
        expected = (4, rates.RatePlan(96000, 256))
        writer = audio.CURRENT.get()
        writer.read_clock.side_effect = [(5, rates.RatePlan(192000, 256)), expected]
        with patch.object(audio, "observe", side_effect=lambda: replace(self.observed(), clock_observation=expected)):
            _, stale = audio.change_setting(*queue.call_args.args, **queue.call_args.kwargs)
            self.assertIsNotNone(stale)
            self.assertEqual(self.values[name], 1)
            writer.write_alsa_bound.assert_not_called()
            after, error = audio.change_setting(*queue.call_args.args, **queue.call_args.kwargs)
        self.assertIsNone(error)
        self.assertEqual(after.card.settings["speakers"].value, "2.0")
        self.assertEqual(writer.write_alsa_bound.call_args.kwargs["expected_clock"], expected)

        node_format["rate"] = 192000
        clock["metadata"][0]["value"] = 0
        self.pcm(0, "p", state="closed")
        self.graph[1]["info"]["state"] = "idle"
        self.graph[:] = [entry for entry in self.graph if entry["id"] < 40]
        released = self.observed()
        self.assertTrue(released.card.pcm_confirmed)
        self.assertIsNone(released.card.pcm)
        self.assertEqual(audio.choices_for(released, "speakers"), ("2.0", "2.1"))
        clock["metadata"][0]["value"] = 192000
        self.assertNotIn("2.1", audio.choices_for(self.observed(), "speakers"))
        self.assertNotIn("5.1", audio.choices_for(self.observed(), "speakers"))

    def test_speaker_layout_rechecks_pcm_after_alsa_preparation(self):
        self.configured()
        self.control("Speaker Config", mixer.TYPE_ENUMERATED, 1, items=("2.0", "2.1", "5.1"))
        target = self.observed().playback_target()
        self.assertIn("2.0", audio.choices_for(self.observed(), "speakers"))

        def start_pcm_before_send(_name, _value, *, write):
            self.active_plex_192()
            write(None, None)

        self.handle.set.side_effect = start_pcm_before_send
        after, error = audio.change_setting(target, setting="speakers", value="2.0")
        self.assertIsNotNone(error)
        self.assertEqual(after.card.pcm, (192000, 2))
        self.assertEqual(after.card.settings["speakers"].value, "2.1")
        audio.CURRENT.get().write_alsa_bound.assert_not_called()

    def test_acoustic_engine_writes_on_the_proven_192_khz_route(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, False)
        self.active_plex_192()
        for effect in audio.SBX_EFFECTS:
            for suffix in ("switch", "level"):
                name, kind = audio.ZXR_PLAYBACK_CONTROLS[f"sbx_{effect}_{suffix}"]
                self.control(name, kind, False if suffix == "switch" else 45, maximum=100)
        target = self.observed().playback_target()
        for effect in audio.SBX_EFFECTS:
            with self.subTest(effect=effect):
                toggle, level = f"sbx_{effect}_switch", f"sbx_{effect}_level"
                for key, value in ((toggle, True), (level, 100), (level, 0), (toggle, False)):
                    after, error = audio.change_setting(target, setting=key, value=value)
                    self.assertIsNone(error)
                    self.assertEqual(after.card.settings[key].value, value)
                self.assertEqual(audio.choices_for(after, level), ())
        self.assertEqual(audio.choices_for(after, "sbx_scout"), (False, True))
        self.assertEqual(audio.choices_for(after, "eq_switch"), (False, True))
        self.graph.pop()
        self.assertEqual(audio.choices_for(self.observed(), "sbx_surround_switch"), ())

    def test_equalizer_and_xbass_are_scoped_to_the_current_headphone_route_at_192_khz(self):
        self.configure_discord_headphones()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, False)
        self.control("EQ 31Hz Volume", mixer.TYPE_INTEGER, 0, minimum=-120, maximum=120)
        self.control("FX Bass Switch", mixer.TYPE_BOOLEAN, True)
        self.control("FX Bass Crossover (10 Hz)", mixer.TYPE_INTEGER, 8, minimum=1, maximum=100)
        target = self.observed().playback_target()
        after, error = audio.change_setting(target, setting="eq_switch", value=True)
        self.assertIsNone(error)
        self.assertFalse(after.card.settings["sbx_master"].value)
        self.assertTrue(after.card.settings["eq_switch"].value)
        self.assertEqual(audio.choices_for(after, "sbx_bass_crossover"), ())
        self.values[audio.SBX] = True
        after, error = audio.change_setting(target, setting="sbx_bass_crossover", value=12)
        self.assertIsNone(error)
        self.assertEqual(after.card.settings["sbx_bass_crossover"].value, 12)
        self.values["Output Select"] = 1
        self.values["FX Bass Crossover (10 Hz)"] = 8
        self.graph[0]["info"]["params"]["Route"][0]["name"] = "creative-zxr-output;output-speaker"
        after = self.observed()
        self.assertEqual(after.card.settings["sbx_bass_crossover"].value, 8)
        _, error = audio.change_setting(target, setting="sbx_bass_crossover", value=13)
        self.assertIn(localized("sortie", "output"), error)
        self.assertEqual(self.values["FX Bass Crossover (10 Hz)"], 8)

    def test_scout_rechecks_driver_restoration_without_reapplying_effects(self):
        self.configure_discord_headphones()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False)
        self.control("FX Smart Volume Switch", mixer.TYPE_BOOLEAN, False)
        self.control("FX Smart Volume Volume", mixer.TYPE_INTEGER, 52, maximum=100)
        self.control("FX Smart Volume Mode", mixer.TYPE_ENUMERATED, 1, items=("Normal", "Loud", "Night"))
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, False)
        gains = [name for name, _ in audio.EQ_GAINS.values()]
        for name in gains:
            self.control(name, mixer.TYPE_INTEGER, -25, minimum=-120, maximum=120)
        original = {key: self.values[key] for key in ("FX Smart Volume Switch", "FX Smart Volume Volume",
                                                     "FX Smart Volume Mode", "EQ Switch", *gains)}
        scout_curve = dict(zip(gains, (0, 20, 30, 30, -20, -20, 0, 30, 40, 30, 20)))
        store = self.handle.set.side_effect
        restored = dict(original)

        def driver_scout(name, value, *, write):
            store(name, value, write=write)
            self.values.update({"FX Smart Volume Switch": True, "FX Smart Volume Mode": 0, "EQ Switch": True,
                                **scout_curve} if value else restored)

        self.handle.set.side_effect = driver_scout
        target = self.observed().playback_target()
        after, status = audio.change_setting(target, setting="sbx_scout", value=True)
        self.assertIsNone(status)
        self.assertEqual(after.card.settings["sbx_smart_mode"].value, "Normal")
        self.assertEqual(after.card.settings["sbx_smart_level"].value, 52)
        self.assertEqual(after.card.settings["eq_31Hz"].value, 20)
        self.assertEqual(audio.choices_for(after, "eq_switch"), ())
        self.values[audio.SBX] = False
        self.assertEqual(audio.choices_for(self.observed(), "sbx_scout"), (False,))
        after, status = audio.change_setting(target, setting="sbx_scout", value=False)
        self.assertIsNone(status)
        self.assertEqual(after.card.settings["eq_31Hz"].value, -25)
        self.assertEqual(after.card.settings["sbx_smart_mode"].value, "Loud")
        self.assertEqual(audio.choices_for(after, "sbx_scout"), ())
        self.values[audio.SBX] = True
        audio.change_setting(target, setting="sbx_scout", value=True)
        restored["EQ 31Hz Volume"] = -24
        after, status = audio.change_setting(target, setting="sbx_scout", value=False)
        self.assertIn(localized("diffèrent du relevé initial", "differ from their initial readings"), status)
        self.assertEqual(after.card.settings["eq_31Hz"].value, -24)
        self.assertEqual([call.args[0] for call in self.handle.set.call_args_list], ["Scout Mode"] * 4)

    def test_scout_reports_incomplete_dependent_readbacks(self):
        self.configure_discord_headphones()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, True)
        self.control("Scout Mode", mixer.TYPE_BOOLEAN, False)
        target = self.observed().playback_target()
        after, status = audio.change_setting(target, setting="sbx_scout", value=True)
        self.assertTrue(after.card.settings["sbx_scout"].value)
        self.assertIn(localized("relevé Smart Volume et égaliseur incomplet", "Smart Volume and equalizer readings incomplete"), status)
        after, status = audio.change_setting(target, setting="sbx_scout", value=False)
        self.assertFalse(after.card.settings["sbx_scout"].value)
        self.assertIn(localized("indisponibles pour comparaison", "unavailable for comparison"), status)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_zxr_gtk_shows_equalizer_selection_independently_of_sbx(self):
        import i18n
        self.addCleanup(i18n.configure)
        self.configure_discord_headphones()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.control("EQ Switch", mixer.TYPE_BOOLEAN, True)
        app = Gtk.Application(application_id="org.openblaster.TestZxrEq", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            window.render(self.observed())
            window.render(self.observed())
            window.show_page("equalizer")
            master = next(widget for widget, key in window.setting_widgets if key == "eq_switch")
            self.assertTrue(master.is_sensitive())
            self.assertTrue(master.has_css_class("selected"))
            window.show_page("scout")
            labels = [widget.get_label() for widget in descendants(window.grid) if isinstance(widget, Gtk.Label)]
            self.assertIn(localized("Activé dans ALSA", "Enabled in ALSA"), labels)
            self.assertNotIn("Suspendu · SBX arrêté", labels)
            i18n.configure("en")
            window.appearance.apply(window, "dark")
            window.render(self.observed(), force=True)
            labels = [widget.get_label() for widget in descendants(window.grid) if isinstance(widget, Gtk.Label)]
            self.assertIn("Enabled in ALSA", labels)

    def test_ae9_capture_capabilities_and_incomplete_pcm_remain_unconfirmed(self):
        self.make_card(1, "AE9", "Sound Blaster AE-9", "0071", "0010", "08")
        card = next(card for card in boards.find_cards() if card.key == "ae9")
        with patch.object(boards, "find_cards", return_value=[card]):
            self.pcm(0, "p", "format: S32_LE\nchannels: 6\nrate: 96000\n", alsa="AE9")
            snapshot = audio.observe_audio()
            self.assertEqual(snapshot.card.pcm, (96000, 6))
            self.assertIsNone(audio.processing_mode(snapshot.card))
            self.assertIsNone(snapshot.playback_target())
            self.assertIsNone(snapshot.capture_target("mic"))
            self.pcm(0, "p", "format: S32_LE\nrate: 96000\n", alsa="AE9")
            snapshot = audio.observe_audio()
            self.assertIsNone(snapshot.card.pcm)
            self.assertFalse(snapshot.card.pcm_confirmed)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_offers_sbx_without_claiming_an_effective_mode_at_192_khz(self):
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.control("FX Surround Switch", mixer.TYPE_BOOLEAN, True)
        self.control("FX Surround Volume", mixer.TYPE_INTEGER, 50, maximum=100)
        self.active_plex_192(safe_speaker_clock=True)
        app = Gtk.Application(application_id="org.openblaster.TestZxrModes", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue):
            window.render(self.observed())
            window.render(self.observed())
            self.assertTrue(window.mode_buttons["SBX"].is_sensitive())
            self.assertTrue(window.mode_buttons["DSP"].has_css_class("selected"))
            self.assertTrue(window.footer_requested.get_visible())
            self.assertEqual(window.footer_requested.get_label(), localized("DSP demandé", "DSP requested"))
            description = window.mode_buttons["DSP"].get_tooltip_text()
            self.assertIn(localized("DSP demandé", "DSP requested"), description)
            self.assertIn(localized("non confirmé", "unconfirmed"), description)
            window.mode_buttons["SBX"].emit("clicked")
            queue.assert_called_once_with(window.ready_target, processing="SBX", preference=None)
            for mode in ("SBX", "Direct", "DSP"):
                self.values["SBX Switch"] = mode == "SBX"
                self.values["Output Select"] = 2 if mode == "Direct" else 1
                window.render(self.observed())
                self.assertEqual([name for name, button in window.mode_buttons.items()
                                  if button.has_css_class("selected")], [] if mode == "Direct" else [mode])
                if mode == "Direct":
                    self.assertEqual(window.footer_requested.get_label(), localized("Direct demandé", "Direct requested"))
            self.values[audio.SBX] = True
            active = self.observed()
            window.render(active)
            window.show_page("sbx")
            fader = next(widget for widget in descendants(window.grid)
                         if widget.get_name() == "audio-control-sbx_surround_level")
            self.assertTrue(fader.is_sensitive())
            window.render(replace(active, session=replace(active.session, playback_active=False)))
            self.assertFalse(fader.is_sensitive())
            window.render(active)
            self.assertTrue(fader.is_sensitive())

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_footer_and_mixer_send_volume_while_the_pointer_is_still_held(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestZxrDrag", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.render(self.observed())
        window.render(self.observed())
        window.show_page("mixer")
        window.present()
        settle()
        fader = next(widget for widget in descendants(window.grid)
                     if widget.get_name() == "audio-control-sortie-volume")
        with (patch.object(window, "worker", Mock()), patch.object(window, "queue_request") as queue,
              patch("overview.GLib.timeout_add", return_value=123) as timer,
              patch("overview.GLib.source_remove")):
            for scale in (window.scale, fader):
                with self.subTest(scale=scale.get_name()):
                    controllers = scale.observe_controllers()
                    drag = next(controller for controller in controllers if isinstance(controller, Gtk.GestureDrag)
                                and controller.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)
                    drag.emit("drag-begin", 20., 20.)
                    scale.set_value(30)
                    pump = timer.call_args.args[1]
                    window.write_message = "Commande ALSA relue"
                    observation = Future()
                    observation.set_result(self.observed())
                    window.refreshed(observation)
                    self.assertTrue(window.dragging if scale is window.scale else window.level_drag is scale)
                    window.writing = True
                    scale.set_value(20)
                    pump()
                    queue.assert_called_once_with(window.ready_target, percent=20)
                    window.writing = False
                    scale.set_value(10)
                    timer.call_args.args[1]()
                    self.assertEqual(queue.call_args.kwargs, {"percent": 10})
                    window.discard_volume()
                    window.cancel_capture()
                    queue.reset_mock()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_footer_and_mixer_coalesce_the_same_volume_in_both_orders(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestZxrVolumeAlias", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.render(self.observed())
        window.render(self.observed())
        window.show_page("mixer")
        mixer_scale = window.master_mixer_scale
        for first, last in ((window.scale, mixer_scale), (mixer_scale, window.scale)):
            with self.subTest(last=last.get_name()):
                with patch.object(window, "worker", Mock()), patch.object(window, "start_worker") as start:
                    window.pending = Mock()
                    first.set_value(61)
                    last.set_value(73)
                    wait = GLib.MainLoop()
                    GLib.timeout_add(260, wait.quit)
                    wait.run()
                    start.assert_not_called()
                    self.assertEqual(window.request[1], {"percent": 73})
                    self.assertFalse(window.level_intents)
                    window.pending = None
                    window.start_request()
                    start.assert_called_once()
                    function, *args = start.call_args.args
                    result = Future()
                    result.set_result(function(*args, **start.call_args.kwargs))
                    window.refreshed(result)
                    self.assertEqual(start.call_count, 1)
                    self.assertFalse(window.level_intents)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_connector_navigation_reaches_spdif_below_format_in_both_layouts(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestZxrOpticalLayout", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)

        def wait_for_layout():
            loop = GLib.MainLoop()
            GLib.timeout_add(200, loop.quit)
            loop.run()

        def bounds(widget, parent):
            allocated, rect = widget.compute_bounds(parent)
            self.assertTrue(allocated)
            return rect

        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            window.render(self.observed())
            window.present()
            self.assertEqual(window.session_status.get_opacity(), 0)
            window.write_message = "Réglage refusé"
            window.sync_controls()
            self.assertTrue(window.session_status.get_visible())
            window.write_message = None
            for width in (1920, 960):
                with self.subTest(width=width):
                    window.set_default_size(width, 900)
                    window.show_page("overview")
                    wait_for_layout()
                    ports = window.connector_art.get_child_at(0, 0)
                    self.assertIn(localized("Branchement inconnu", "Connection unknown"), ports.get_tooltip_text())
                    self.assertTrue(ports.grab_focus())
                    self.assertFalse(any(isinstance(w, Gtk.Button) and w.get_child() and
                                         isinstance(w.get_child(), Gtk.Label) and w.get_child().get_label() ==
                                         localized("Réglages numériques", "Digital output settings")
                                         for w in descendants(window.connector_panel)))
                    if width == 1920:
                        self.assertEqual(window.panels[0].get_valign(), Gtk.Align.FILL)
                        self.assertEqual(window.connector_panel.get_valign(), Gtk.Align.FILL)
                        self.assertEqual(window.panels[0].get_height(), window.connector_panel.get_height())
                    window.show_page("playback")
                    wait_for_layout()
                    analog, formats = window.panels
                    signal = window.path_panel
                    audio_format, spdif = formats.get_first_child(), formats.get_last_child()
                    self.assertEqual(spdif.get_first_child().get_label(), localized("Sortie numérique S/PDIF", "Digital S/PDIF output"))
                    f, s = (bounds(w, window.workspace) for w in (audio_format, spdif))
                    a = bounds(analog, window.workspace)
                    self.assertEqual(f.get_x(), s.get_x())
                    self.assertEqual(f.get_width(), s.get_width())
                    self.assertAlmostEqual(s.get_y(), f.get_y() + f.get_height() + window.layout.gap, delta=1)
                    if width == 1920:
                        self.assertEqual(a.get_y(), f.get_y())
                        self.assertEqual(analog.get_valign(), Gtk.Align.FILL)
                        self.assertAlmostEqual(a.get_y() + a.get_height(), s.get_y() + s.get_height(), delta=1)
                        self.assertGreater(f.get_x(), a.get_x())
                    else:
                        self.assertEqual(a.get_x(), f.get_x())
                        self.assertGreater(f.get_y(), a.get_y())
                    self.assertIs(signal.get_parent(), window.identity)
                    self.assertLess(bounds(signal, window.workspace).get_x(), a.get_x())
                    adjustment = window.scroll.get_vadjustment()
                    self.assertAlmostEqual(adjustment.get_value(), 0, delta=1)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_mixer_keeps_output_and_input_strips_aligned_after_resizing(self):
        self.configured()
        for number in (2, 3, 6):
            self.pcm(number, "c")
        self.pcm(4, "p")
        optical = self.node(25, 4)
        optical["info"]["props"]["node.description"] = "Sortie optique ZxR · description PipeWire longue"
        self.graph.append(optical)
        app = Gtk.Application(application_id="org.openblaster.TestMixerSymmetry", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        display = Gdk.Display.get_default()
        style = Gtk.CssProvider()
        style.load_from_path("data/style.css")
        Gtk.StyleContext.add_provider_for_display(display, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display, display, style)
        window = Overview(app, True, (1701, 1192))
        self.addCleanup(settle)
        self.addCleanup(window.close)

        def bounds(widget, parent):
            allocated, rect = widget.compute_bounds(parent)
            self.assertTrue(allocated)
            return rect

        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            window.render(self.observed())
            window.show_page("mixer")
            window.present()
            for width, height, input_columns in ((1701, 1192, 2), (3440, 1440, 4), (960, 1040, 2)):
                with self.subTest(width=width, height=height):
                    window.set_default_size(width, height)
                    loop = GLib.MainLoop()
                    GLib.timeout_add(200, loop.quit)
                    loop.run()
                    playback, capture = window.panels[1:3]
                    if width >= 2560:
                        # Two output strips and four input strips share one
                        # pitch without large unused margins in Playback.
                        self.assertGreater(capture.get_width(), playback.get_width())
                        self.assertAlmostEqual(capture.get_width(), 2 * playback.get_width(), delta=70)
                    else:
                        self.assertLessEqual(abs(playback.get_width() - capture.get_width()), 1)
                    inputs = [w for w in descendants(capture) if w.has_css_class("mixer-strip")]
                    outputs = [w for w in descendants(playback) if w.has_css_class("mixer-strip")]
                    self.assertEqual(len(inputs), 4)
                    first_row = (
                        [(w, playback) for w in outputs] + [(w, capture) for w in inputs[:input_columns]]
                    )
                    cards = [bounds(widget, panel) for widget, panel in first_row]
                    self.assertEqual(len({round(rect.get_y()) for rect in cards}), 1)
                    self.assertEqual(len({round(rect.get_height()) for rect in cards}), 1)
                    widths = [round(rect.get_width()) for rect in cards]
                    self.assertLessEqual(max(widths) - min(widths), 2)
                    self.assertLessEqual(capture.get_width(), width)
                    rails, scales = [], []
                    for strip, panel in first_row:
                        instrument = next(w for w in descendants(strip) if w.has_css_class("mixer-instrument"))
                        rails.append(bounds(instrument.get_last_child().rails[0], panel))
                        scale = next(w for w in descendants(instrument) if isinstance(w, Gtk.Scale))
                        scales.append(bounds(scale, panel))
                    for controls in (rails, scales):
                        self.assertEqual(len({round(rect.get_y()) for rect in controls}), 1)
                        self.assertEqual(len({round(rect.get_height()) for rect in controls}), 1)
                    self.assertEqual([round(rect.get_y()) for rect in rails],
                                     [round(rect.get_y()) for rect in scales])
                    self.assertEqual([round(rect.get_height()) for rect in rails],
                                     [round(rect.get_height()) for rect in scales])

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_recording_keeps_gain_beside_acm_and_groups_guarded_zxr_effects(self):
        self.configured()
        self.control("Enable InFX Capture Switch", mixer.TYPE_BOOLEAN, False)
        self.control("Noise Reduction Capture Switch", mixer.TYPE_BOOLEAN, True)
        self.control("Mic Monitor Playback Switch", mixer.TYPE_BOOLEAN, False)
        app = Gtk.Application(application_id="org.openblaster.TestZxrRecording", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)

        def widget(name):
            return next(child for child in descendants(window.grid) if child.get_name() == name)

        with (patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"),
              patch.object(window, "queue_request") as queue):
            window.render(self.observed())
            window.show_page("recording")
            window.present()
            settle()
            gain = widget("audio-control-capture-mic_gain")
            field = gain.get_parent()
            fields = field.get_parent()
            cell = fields.get_layout_manager().get_layout_child(field)
            self.assertEqual((cell.get_column(), cell.get_row()), (1, 0))
            self.assertLessEqual(fields.get_width(), 1088)
            advanced = widget("recording-zxr-advanced")
            self.assertFalse(advanced.get_expanded())
            advanced.set_expanded(True)
            master = widget("audio-control-capture-voice")
            self.assertTrue(master.is_sensitive())
            self.assertFalse(widget("audio-control-capture-noise").is_sensitive())
            self.assertFalse(widget("audio-control-capture-monitor").is_sensitive())
            master.emit("clicked")
            queue.assert_called_once_with(window.snapshot.capture_target("mic"), capture_key="voice", value=True)
            self.values["Enable InFX Capture Switch"] = True
            window.render(self.observed())
            self.assertTrue(widget("recording-zxr-advanced").get_expanded())
            self.assertTrue(widget("audio-control-capture-noise").is_sensitive())
            self.assertFalse(widget("audio-control-capture-monitor").is_sensitive())

            observed = self.observed()
            basic = replace(observed, card=replace(observed.card, mic_channels=(80, 78),
                            capture_settings={"mic_gain": observed.card.capture_settings["mic_gain"]}))
            window.render(basic)
            self.assertFalse(any(child.get_name() == "recording-zxr-advanced"
                                 for child in descendants(window.grid)))

    def test_what_u_hear_measurement_requires_stereo_pcm_and_identity(self):
        info = self.configure_mix()
        key = "what_u_hear"
        profile = self.graph[0]["info"]["params"]["Profile"][0]
        before = self.observed()
        target = before.capture_meter_target(key)
        self.assertEqual(target, before.capture_source(key).target)
        for generation in (None, 0, False):
            with self.subTest(generation=generation):
                self.assertIsNone(self.observed(generation=generation).capture_meter_target(key))
        with patch.dict(profile, name="output:stereo-fallback+output:optical_out+input:stereo-fallback"):
            self.assertEqual(self.observed().capture_meter_target(key), target)
        self.pcm(2, "c", "unknown")
        self.assertIsNone(self.observed().capture_meter_target(key))
        self.pcm(2, "c")
        self.assertIsNone(replace(before, generation=8).capture_meter_target(key))
        self.assertIsNone(replace(before, simulated=True).capture_meter_target(key))
        for props in ({"object.serial": None}, {"object.serial": 124}, {"api.alsa.card": 5},
                      {"api.alsa.path": "hw:2,0"}, {"api.alsa.pcm.stream": "playback"},
                      {"api.alsa.pcm.stream": None}, {"audio.channels": 6}, {"audio.channels": None},
                      {"audio.position": "FR,FL"}, {"device.profile.name": "what_u_hear_51"}):
            with self.subTest(props=props), patch.dict(info["props"], props):
                self.assertIsNone(self.observed().capture_meter_target(key))
        for name in (None, "output:analog-surround-51+input:stereo-fallback",
                     "basic:output:stereo-fallback+input:stereo-fallback"):
            with self.subTest(name=name), patch.dict(profile, name=name):
                self.assertIsNone(self.observed().capture_meter_target(key))
        with patch.dict(self.graph[0]["info"]["props"], {"device.bus-path": "pci-0000:08:00.0"}):
            self.assertIsNone(self.observed().capture_meter_target(key))
        self.graph.append(self.node(29, 2, capture=True))
        self.assertIsNone(self.observed().capture_meter_target(key))
        self.graph.pop()
        for fmt in ([{}], [{"rate": 96000, "channels": 2}], [{"rate": 48000, "channels": 6}]):
            with self.subTest(fmt=fmt), patch.dict(info["params"], Format=fmt):
                self.assertIsNone(self.observed().capture_meter_target(key))
        info["state"] = "running"
        self.assertIsNone(self.observed().capture_meter_target(key))
        info["params"]["Format"] = [{"rate": 48000, "channels": 2, "format": "S32LE"}]
        for sample in ("closed", "rate: 48000", "format: S32_LE\nchannels: 6\nrate: 48000\n",
                       "format: S32_LE\nchannels: 2\nrate: 96000\n"):
            with self.subTest(sample=sample):
                self.pcm(2, "c", sample)
                self.assertIsNone(self.observed().capture_meter_target(key))
        self.pcm(2, "c", "format: S32_LE\nchannels: 2\nrate: 48000\n")
        self.assertEqual(self.observed().capture_meter_target(key), target)

    def test_what_u_hear_meter_cannot_write(self):
        self.configure_mix()
        snap = self.observed()
        target = snap.capture_meter_target("what_u_hear")
        self.assertIsNotNone(target)
        self.assertIsNone(snap.capture_target(target.source))
        self.assertIsNone(audio.capture_mixer_level(snap, target))
        for key, value in (("volume", 45), ("balance", 20), ("mute", True),
                           ("monitor_level", 35), ("mic_gain", 2)):
            with self.subTest(key=key):
                self.assertFalse(audio.capture_session_controls(snap, target.source, key))
                self.assertIsNotNone(audio.change_capture(target, key=key, value=value)[1])
        self.handle.set.assert_not_called()
        writer = audio.CURRENT.get()
        writer.bound.assert_not_called()
        writer.write_alsa_bound.assert_not_called()
        writer.enqueue_mixer.assert_not_called()

    def configure_mix(self):
        self.configured()
        self.pcm(2, "c")
        self.graph[0]["info"]["params"]["Profile"][0]["name"] = "output:stereo-fallback+input:stereo-fallback"
        self.graph[3]["metadata"].append(
            {"subject": 0, "key": "default.audio.source", "value": {"name": "fixture-28"}})
        node = self.node(28, 2, capture=True)
        node["info"]["state"] = "suspended"
        node["info"]["props"].update({"device.profile.name": "what_u_hear", "audio.position": "FL,FR"})
        node["info"]["params"]["Props"] = [
            {"channelMap": ["FL", "FR"], "channelVolumes": [1., 1.], "mute": False}]
        self.graph.append(node)
        return node["info"]

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_what_u_hear_explicit_meter(self):
        info = self.configure_mix()
        key = "what_u_hear"
        app = Gtk.Application(application_id="org.openblaster.TestZxrMix", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with (patch.object(window, "worker", Mock()), patch.object(window.playback_meter, "start"),
              patch("overview.shutil.which", return_value="/usr/bin/pw-record"),
              patch("recording_meter.session_environment", return_value={}),
              patch.object(Gio.SubprocessLauncher, "new") as launch):
            spawn = launch.return_value.spawnv
            first, second, third, fourth, fifth, mic = (Mock() for _ in range(6))
            spawn.side_effect = [first, second, third, fourth, fifth, mic]
            window.render(self.observed())
            window.show_page("recording")
            self.assertEqual(window.capture_key, key)
            spawn.assert_not_called()
            self.assertIn(localized("Sélectionnez", "Select"), window.meter_widgets[2].get_label())
            window.capture_source_buttons[key].emit("clicked")
            self.assertIs(window.meter.process, first)
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[:8], ["pw-record", "--target", "128", "--raw", "--rate", "48000",
                                       "--channels", "2"])
            for flag in ("dont-fallback", "dont-reconnect", "dont-move"):
                self.assertIn(f"node.{flag}=true", argv[-2])
            info["state"] = "running"
            info["params"]["Format"] = [{"rate": 48000, "channels": 2, "format": "S32LE"}]
            self.pcm(2, "c", "format: S32_LE\nchannels: 2\nrate: 48000\n")
            window.render(self.observed())
            window.render(self.observed())
            self.assertEqual(spawn.call_count, 1)
            feed_meter(window.meter, first)
            self.assertEqual([r.get_label() for r in window.meter_widgets[4].readouts],
                             ["−18 dBFS", "−24 dBFS"])
            self.assertTrue(window.path_diagram.active)
            self.assertEqual(window.path_status.get_label(), localized("Signal mesuré dans PipeWire", "Signal measured in PipeWire"))
            for control in ("volume", "balance", "mute"):
                widget = next(w for w in descendants(window.grid)
                              if w.get_name() == f"audio-control-capture-{key}-{control}")
                self.assertFalse(widget.is_sensitive())

            info["props"]["object.serial"] += 1000
            window.render(self.observed())
            first.force_exit.assert_called_once()
            self.assertIs(window.meter.process, second)
            self.assertEqual(spawn.call_args.args[0][2], "1128")
            self.assertFalse(window.meter.trace)
            self.assertIsNone(window.meter.peak)
            self.assertFalse(window.path_diagram.active)
            feed_meter(window.meter, first)
            self.assertIsNone(window.meter.levels)
            window.render(self.observed(generation=8))
            second.force_exit.assert_called_once()
            self.assertIs(window.meter.process, third)
            feed_meter(window.meter, third)
            with (patch.dict(info["props"], {"audio.channels": 6}),
                  patch.dict(info["params"]["Props"][0], mute=True)):
                window.render(self.observed(generation=8))
                third.force_exit.assert_called_once()
                self.assertIsNone(window.meter.target)
                self.assertEqual(window.meter_widgets[2].get_label(), localized("Mesure indisponible", "Measurement unavailable"))
                self.assertFalse(window.meter.trace)
            window.render(self.observed(generation=8))
            node = self.graph.pop()
            window.render(self.observed(generation=8))
            fourth.force_exit.assert_called_once()
            self.assertIsNone(window.meter.process)
            self.graph.append(node)
            window.render(self.observed(generation=8))
            window.capture_source_buttons["mic"].emit("clicked")
            fifth.force_exit.assert_called_once()
            self.assertIs(window.meter.process, mic)
            feed_meter(window.meter, fifth)
            self.assertIsNone(window.meter.levels)
            self.handle.set.assert_not_called()

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_capture_meter_tracks_acm_replacement_during_drag(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestZxrCaptureMeter",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        old, new, restored = Mock(), Mock(), Mock()
        with (patch.object(window, "worker", Mock()), patch.object(window.playback_meter, "start"),
              patch("overview.shutil.which", return_value="/usr/bin/pw-record"),
              patch("recording_meter.session_environment", return_value={}),
              patch.object(Gio.SubprocessLauncher, "new") as launch):
            spawn = launch.return_value.spawnv
            spawn.side_effect = [old, new, restored]
            before = self.observed()
            window.render(before)
            window.show_page("recording")
            self.assertIs(window.meter.process, old)
            scale = next(w for w in descendants(window.grid)
                         if w.get_name() == "audio-control-capture-mic-volume")
            window.level_drag = scale

            props = self.graph[2]["info"]["props"]
            props["object.serial"] += 1000
            fresh = self.observed()
            target = fresh.capture_target("mic")
            self.assertEqual(target, replace(before.capture_target("mic"), serial=1124))
            window.render(fresh)
            self.assertIs(window.deferred_snapshot, fresh)
            self.assertIs(window.snapshot, before)
            self.assertIs(window.level_drag, scale)
            self.assertIn(scale, descendants(window.grid))
            old.force_exit.assert_called_once_with()
            self.assertEqual(window.meter.target, target)
            self.assertEqual(spawn.call_args.args[0][:3], ["pw-record", "--target", "1124"])

            window.append_capture_summary(Gtk.Box(), "mic")
            _, summary, summary_status = window.capture_summaries[-1]
            feed_meter(window.meter, new)
            readout, peak, status, clear, display, chart, _ = window.meter_widgets
            self.assertEqual((readout.get_label(), status.get_label()), ("−18 dBFS", localized("Mesure en direct", "Live measurement")))
            self.assertEqual(peak.get_label(), localized("Crête  −18 dBFS", "Peak  −18 dBFS"))
            self.assertEqual(summary.readouts[0].get_label(), "−18 dBFS")
            self.assertEqual(summary_status.get_label(), localized("Mesure en direct", "Live measurement"))
            self.assertTrue(clear.get_sensitive())
            self.assertEqual(display.readouts[0].get_label(), "−18 dBFS")
            cr = Mock()
            window.colors = {"muted": (0, 0, 0), "activity": (0, 1, 0)}
            window.draw_history(chart, cr, 240, 80)
            cr.arc.assert_called_once()
            self.assertIs(window.level_drag, scale)
            late = Mock()
            window.meter.received(late, None, old)
            late.read_bytes_finish.assert_not_called()
            window.render(self.observed())
            self.assertIs(window.meter.process, new)
            self.assertEqual(spawn.call_count, 2)

            with patch.dict(props, {"api.alsa.card": 5}):
                unqualified = self.observed()
                self.assertIsNone(unqualified.capture_target("mic"))
                window.render(unqualified)
                new.force_exit.assert_called_once_with()
                self.assertIsNone(window.meter.process)
                self.assertEqual(readout.get_label(), "— dBFS")
                self.assertFalse(clear.get_sensitive())
                self.assertEqual(summary.readouts[0].get_label(), "—")
                self.assertFalse(window.meter.trace)
            window.render(self.observed())
            self.assertIs(window.meter.process, restored)
            feed_meter(window.meter, restored)
            self.graph.pop(2)
            window.render(self.observed())
            restored.force_exit.assert_called_once_with()
            self.assertIsNone(window.meter.target)
            self.assertEqual(readout.get_label(), "— dBFS")
            self.assertEqual(peak.get_label(), localized("Crête  —", "Peak  —"))
            self.assertFalse(window.meter.trace)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_microphone_equalizer_reaches_alsa_during_drag_without_replacing_controls(self):
        self.configured()
        self.control(VOICE_MASTER, mixer.TYPE_BOOLEAN, True)
        self.control(audio.ZXR_CAPTURE_CONTROLS["mic_eq_switch"][0], mixer.TYPE_BOOLEAN, True)
        key = audio.ZXR_MIC_BANDS[3]
        name = audio.ZXR_CAPTURE_CONTROLS[key][0]
        self.control(name, mixer.TYPE_INTEGER, 0, minimum=-120, maximum=120)
        app = Gtk.Application(application_id="org.openblaster.TestZxrLiveMicrophoneEq",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)

        def widget(name):
            return next(node for node in descendants(window.grid) if node.get_name() == name)

        def wait():
            loop = GLib.MainLoop()
            GLib.timeout_add(130, loop.quit)
            loop.run()

        with (patch.object(window, "worker", Mock()), patch.object(window, "start_worker") as start,
              patch.object(window.meter, "start"), patch.object(window.playback_meter, "start")):
            window.render(self.observed())
            window.show_page("recording")
            window.present()
            widget("recording-zxr-advanced").set_expanded(True)
            wait()
            scale = widget(f"audio-control-capture-{key}")
            gesture = next(controller for controller in scale.observe_controllers()
                           if isinstance(controller, Gtk.GestureDrag)
                           and controller.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)
            gesture.emit("drag-begin", 15., 24.)
            for position in (-30, 45):
                scale.set_value(position)
                wait()
                start.assert_called_once()
                function, *args = start.call_args.args
                self.assertEqual(start.call_args.kwargs["value"], position)
                result = Future()
                result.set_result(function(*args, **start.call_args.kwargs))
                window.refreshed(result)
                self.assertIs(window.level_drag, scale)
                self.assertEqual(self.values[name], position)
                start.reset_mock()
            gesture.emit("drag-end", 0., 0.)
            wait()
            start.assert_not_called()
            self.assertIs(widget(f"audio-control-capture-{key}"), scale)
            self.assertIs(window.get_focus(), scale)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_mixer_balance_changes_side_and_handles_zero_without_rebuilding_faders(self):
        self.configured()
        app = Gtk.Application(application_id="org.openblaster.TestZxrBothChannelFaders",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            window.render(self.observed())
            window.render(self.observed())
            window.show_page("mixer")

            def faders():
                return tuple(w for w in descendants(window.identity_column)
                             if w.get_name().startswith("audio-control-sortie-canal-"))

            left, right = faders()
            self.assertTrue(left.is_sensitive() and right.is_sensitive())
            target = window.ready_target
            with patch.object(window, "queue_request") as queue:
                window.mixer_trim(target, 0, 42)
                queue.assert_called_once_with(target, trims=(42, 100))
                window.mixer_trim(target, 1, 21)
                queue.assert_called_with(target, trims=(100, 21))
                queue.reset_mock()
                # Keyboard changes to a relocated fader still follow the
                # same lifetime guard and the same qualified route.
                with patch.object(window, "worker", Mock()), patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
                    left.set_value(55)
                    GLib.source_remove(window.level_timers[left])
                    timer.call_args.args[1]()
                queue.assert_called_once_with(target, trims=(55, 100))

            for channels, enabled in (((64, 70), True), ((70, 70), True), ((0, 0), False), ((70, 65), True)):
                self.values[audio.MASTER] = channels
                window.render(self.observed())
                self.assertEqual(faders(), (left, right))
                self.assertEqual(left.is_sensitive() and right.is_sensitive(), enabled)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_crystalvoice_menu_and_mic_eq_follow_readback_in_place(self):
        self.configured()
        self.control(VOICE_MASTER, mixer.TYPE_BOOLEAN, True)
        self.control(VOICE_SWITCH, mixer.TYPE_BOOLEAN, True)
        self.control(VOICE_PRESET_CONTROL, mixer.TYPE_ENUMERATED, 0, items=VOICE_PRESETS)
        eq_switch = audio.ZXR_CAPTURE_CONTROLS["mic_eq_switch"][0]
        self.control(eq_switch, mixer.TYPE_BOOLEAN, True)
        for index, key in enumerate(audio.ZXR_MIC_BANDS):
            name = audio.ZXR_CAPTURE_CONTROLS[key][0]
            self.control(name, mixer.TYPE_INTEGER, index * 10, minimum=-120, maximum=120)
        app = Gtk.Application(application_id="org.openblaster.TestZxrCrystalVoice",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(settle)
        self.addCleanup(window.close)

        def widget(name):
            return next(node for node in descendants(window.grid) if node.get_name() == name)

        def wait(milliseconds=200):
            loop = GLib.MainLoop()
            GLib.timeout_add(milliseconds, loop.quit)
            loop.run()

        def apply_request(key, value):
            target, request = window.request
            self.assertEqual(request, {"capture_key": key, "value": value})
            window.request = None
            window.writing = True
            result = Future()
            result.set_result(audio.change_capture(target, key=key, value=value))
            window.refreshed(result)

        with patch.object(window.meter, "start"), patch.object(window.playback_meter, "start"):
            window.render(self.observed())
            window.show_page("recording")
            expander = widget("recording-zxr-advanced")
            expander.set_expanded(True)
            window.present()
            wait()
            self.assertIn("CrystalVoice", [node.get_label() for node in descendants(expander)
                                           if isinstance(node, Gtk.Label)])
            menu = widget("audio-control-capture-morph")
            self.assertIsInstance(menu, Gtk.MenuButton)
            options = {node.get_child().get_label(): node for node in descendants(menu.get_popover())
                       if node.has_css_class("audio-option")}
            self.assertEqual(tuple(options), tuple(localized(fr, en) for fr, en in zip(
                ("Neutre", "Masculine", "Féminine", "Enfant", "Personne âgée", "Voix grave",
                 "Du Grand Nord", "Instable", "Émo", "Elfe", "Nain", "Démon", "Infiltré", "Brute",
                 "Orque", "Soldat", "Tamia", "Robot"), VOICE_PRESETS)))
            self.assertEqual(menu.get_child().get_first_child().get_label(), localized("Neutre", "Neutral"))
            with patch.object(window, "worker", Mock()), patch.object(window, "start_request"):
                menu.popup()
                options["Robot"].emit("clicked")
                wait()
                apply_request("morph", "Robot")
            self.assertEqual(menu.get_child().get_first_child().get_label(), "Robot")
            self.assertEqual([call.args for call in self.handle.set.call_args_list], [(VOICE_PRESET_CONTROL, "Robot")])

            self.values[VOICE_PRESET_CONTROL] = VOICE_PRESETS.index("Female")
            window.render(self.observed())
            self.assertEqual(menu.get_child().get_first_child().get_label(), localized("Féminine", "Female"))
            self.values[VOICE_SWITCH] = False
            window.render(self.observed())
            self.assertIs(widget("audio-control-capture-morph"), menu)
            self.assertFalse(menu.is_sensitive())
            self.assertEqual(menu.get_child().get_first_child().get_label(), localized("Féminine", "Female"))

            equalizer = widget("recording-zxr-mic-equalizer")
            scales = [widget(f"audio-control-capture-{key}") for key in audio.ZXR_MIC_BANDS]
            values = [node for node in descendants(equalizer) if node.has_css_class("mic-eq-value")]
            labels = [node for node in descendants(equalizer) if node.has_css_class("eq-band-label")]
            self.assertEqual([node.get_label() for node in labels], [localized(f"Bande {n}", f"Band {n}") for n in range(1, 9)])
            self.assertEqual([node.get_label() for node in values], [str(n) for n in range(8)])
            scale = scales[3]
            self.assertTrue(scale.grab_focus())
            with patch.object(window, "worker", Mock()), patch.object(window, "start_request"):
                scale.set_value(-115)
                wait(240)
                self.assertIs(window.get_focus(), scale)
                apply_request(audio.ZXR_MIC_BANDS[3], -115)
            self.assertIs(widget("recording-zxr-mic-equalizer"), equalizer)
            self.assertIs(window.get_focus(), scale)
            self.assertEqual(values[3].get_label(), "−11,5")
            self.assertEqual(self.handle.set.call_args.args,
                             (audio.ZXR_CAPTURE_CONTROLS[audio.ZXR_MIC_BANDS[3]][0], -115))

            key = audio.ZXR_MIC_BANDS[3]
            control = audio.ZXR_CAPTURE_CONTROLS[key][0]
            with patch.object(window, "worker", Mock()), patch.object(window, "start_request"):
                scale.set_value(25)
                wait(240)
                target, request = window.request
                self.assertEqual(request, {"capture_key": key, "value": 25})
                window.request = None
                window.writing = True
                scale.set_value(-115)
                wait(240)
                self.assertIsNone(window.request)
                self.assertIn((target, key), window.level_intents)
                self.assertIs(window.get_focus(), scale)
                result = Future()
                result.set_result(audio.change_capture(target, key=key, value=25))
                window.active_level = (target, key)
                window.refreshed(result)
                change, _basis = window.level_intents.pop((target, key))
                self.assertEqual(change, {"capture_key": key, "value": -115})
                result = Future()
                window.writing = True
                result.set_result(audio.change_capture(target, key=key, value=-115))
                window.refreshed(result)
            self.assertEqual([call.args for call in self.handle.set.call_args_list[-2:]],
                             [(control, 25), (control, -115)])

            for width, height in ((700, 1040), (3440, 1440)):
                window.set_default_size(width, height)
                wait()
                self.assertIs(window.get_focus(), scale)
                positions = [slider.compute_bounds(equalizer)[1] for slider in scales]
                self.assertEqual(len({round(rect.get_y()) for rect in positions}), 1)
                self.assertEqual(len({round(rect.get_x()) for rect in positions}), 8)
                for field in values + labels:
                    self.assertGreaterEqual(field.get_width(), field.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
            self.values[eq_switch] = False
            window.render(self.observed())
            self.assertIs(widget("recording-zxr-mic-equalizer"), equalizer)
            self.assertFalse(any(slider.is_sensitive() for slider in scales))
            self.assertEqual(values[3].get_label(), "−11,5")
            self.values[control] = -121
            window.render(self.observed())
            self.assertEqual(values[3].get_label(), "—")
            self.values[control] = -115
            self.handle.controls[control] = replace(self.handle.controls[control], inactive=True)
            window.render(self.observed())
            self.assertIs(widget("recording-zxr-mic-equalizer"), equalizer)
            self.assertEqual(values[3].get_label(), "−11,5")

            self.values[VOICE_PRESET_CONTROL] = len(VOICE_PRESETS)
            window.render(self.observed())
            self.assertEqual(menu.get_child().get_first_child().get_label(), localized("Préréglage non relu", "Preset not observed"))
            self.handle.controls[VOICE_PRESET_CONTROL] = replace(
                self.handle.controls[VOICE_PRESET_CONTROL], items=[])
            window.render(self.observed())
            self.assertIn(localized("Aucun préréglage fourni par le pilote", "No presets provided by the driver"), [
                node.get_label() for node in descendants(window.grid) if isinstance(node, Gtk.Label)
            ])

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_recording_page_names_dbpro_endpoints_without_starting_capture(self):
        self.pcm(3, "c")
        self.pcm(6, "c")
        self.graph = [self.device(), self.node(26, 3, capture=True), self.node(27, 6, capture=True)]
        snapshot = audio.observe_audio()
        app = Gtk.Application(application_id="org.openblaster.TestZxr", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with patch.object(window.meter, "start") as start:
            window.render(snapshot, force=True)
            window.show_page("recording")
            texts = [w.get_label() for w in descendants(window.grid) if isinstance(w, Gtk.Label)]
            self.assertIn("DBpro · TOSLINK · PCM 3", texts)
            self.assertIn("DBpro · RCA · PCM 6", texts)
            window.capture_source_buttons["optical"].emit("clicked")
            self.assertEqual(window.capture_key, "optical")
            texts = [w.get_label() for w in descendants(window.grid) if isinstance(w, Gtk.Label)]
            self.assertNotIn("Mixage interne · PCM de capture 2", texts)
            window.show_page("mixer")
            texts = [w.get_label() for w in descendants(window.grid) if isinstance(w, Gtk.Label)]
            self.assertNotIn("Indisponible sur l’AE-7", texts)
            self.assertIn(localized("RCA DBpro", "DBpro RCA"), texts)
            self.assertIn(localized("TOSLINK DBpro", "DBpro TOSLINK"), texts)
            self.assertEqual(set(window.capture_source_buttons), {"mic", "line", "optical", "what_u_hear"})
        start.assert_not_called()

    def test_zxr_clock_observation_requires_the_bound_driver_and_single_stereo_route(self):
        original_observe = audio.observe
        self.configured()
        self.control(audio.SBX, mixer.TYPE_BOOLEAN, False)
        self.graph.append({"id": 70, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "settings"},
                           "metadata": [{"subject": 0, "key": "clock." + key, "value": value}
                                        for key, value in (("force-rate", 0), ("force-quantum", 0),
                                                           ("quantum", 128), ("allowed-rates", "[ 48000 96000 ]"))]})
        driver = self.root / "drivers" / boards.DRIVER
        module = self.root / "sys/module/snd_hda_codec_creative_ae9"
        module.mkdir(parents=True)
        driver.mkdir(parents=True, exist_ok=True)
        (driver / "module").symlink_to(module)
        (module / "version").write_text("0.14.1-zxr")
        (module / "srcversion").write_text("ABC")
        writer = audio.CURRENT.get()
        writer.begin_observation.return_value = 7
        writer.clock_owner = None
        writer.read_clock.return_value = (4, audio.rates.RatePlan(0, 0))
        with patch.object(audio, "observe", original_observe), patch.dict(audio.os.environ, XDG_CONFIG_HOME=str(self.root)):
            snap = audio.observe()
            self.assertEqual(snap.clock_observation, writer.read_clock.return_value)
            self.assertEqual(snap.session.graph_clock.quantum, 128)
            self.assertEqual(audio.playback_rate_plan(snap, audio.rates.Preference(96000)), audio.rates.RatePlan(96000, 0))
            with patch.dict(self.graph[1]["info"]["props"], {"api.alsa.card": 6}):
                self.assertIsNone(audio.observe().clock_observation)
            self.make_card(1, "AE7", "Sound Blaster AE-7", "0081", "0010", "08")
            self.assertIsNone(audio.observe().clock_observation)
