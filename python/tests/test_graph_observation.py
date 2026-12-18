# SPDX-License-Identifier: GPL-2.0-only
"""Incomplete graph data must not qualify stale control or rate observations."""
from contextlib import redirect_stdout
from dataclasses import replace
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio
from audio_writer import AudioWriter
from overview import main
from test_session_defaults import analog, card, defaults, device, entry, mic, settings, snapshot


def stream(serial=200, formats=None):
    return {"id": 40, "type": "Node", "info": {"state": "running", "props": {
        "object.serial": serial, "media.class": "Stream/Output/Audio", "application.name": "Plex",
    }, "params": {"Format": [{"rate": 192000}] if formats is None else formats, "Props": [
        {"channelVolumes": [.125, .0625], "channelMap": ["FL", "FR"], "mute": False},
    ]}}}


def link():
    return {"id": 50, "type": "Link", "info": {"state": "active", "input-node-id": 21, "output-node-id": 40}}


class GraphObservationTest(unittest.TestCase):
    def test_demo_report_is_json_without_internal_monitor_state(self):
        output = StringIO()
        with (patch("sys.argv", ["open-blaster", "--demo", "--releve"]),
              patch.object(audio, "observe", side_effect=AssertionError("real audio observation")),
              redirect_stdout(output)):
            self.assertEqual(main(), 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report["simulated"])
        self.assertEqual(report["card"]["key"], "ae9")
        self.assertNotIn("ae9_running_pcms", report["card"])
        self.assertNotIn("ae9_optical_monitor", report["session"])

    def test_explicit_foreign_alsa_id_cannot_inherit_a_valid_route(self):
        matching = {"alsa.id": "AE7"}
        self.assertFalse(audio.ae9.is_our_card(matching, card))
        numeric = {"alsa.driver_name": audio.ae9.DRIVER, "api.alsa.path": "hw:2,0"}
        self.assertTrue(audio.ae9.is_our_card(numeric | matching, card))
        self.assertFalse(audio.ae9.is_our_card(numeric | {"alsa.id": "ZxR"}, card))
        for value, qualified in ((None, True), ("", True), ("aE7", True), ("ZxR", False)):
            node = deepcopy(analog)
            if value is not None:
                node["info"]["props"]["alsa.id"] = value
            dump = [device, node, defaults(entry(0, "sink", "creative")), settings, stream(), link()]
            with patch.object(audio, "command", side_effect=lambda *args: (
                    json.dumps(dump) if args == ("pw-dump",) else "Volume: 0.60")):
                session = audio.observe_session(card, snapshot.card.pci)
            self.assertEqual(session.playback_route is not None, qualified)
            self.assertEqual(any(app.target is not None for app in session.applications), qualified)

    def test_contradictory_hardware_node_or_parent_disarms_the_session(self):
        for fields, target, valid in (
            ({"api.alsa.path": "hw:5,0"}, "sink", False),
            ({"api.alsa.card": 5}, "sink", False),
            ({"api.alsa.path": "hw:2,4"}, "sink", False),
            ({"alsa.device": 4}, "sink", False),
            ({"alsa.card": 5}, "parent", False),
            ({"api.alsa.path": "hw:AE7,4"}, "parent", False),
            ({"device.bus-path": "pci-0000:03:00.0"}, "sink", False),
            ({"api.alsa.path": "hw:ZxR,0"}, "mic", False),
            ({"api.alsa.path": "hw:5,0", "node.virtual": True}, "mic", True),
            ({"api.alsa.path": "hw:AE7,0"}, "sink", True),
            ({"api.alsa.path": "hw:2,0"}, "sink", True),
        ):
            with self.subTest(fields=fields, target=target):
                objects = deepcopy({"sink": analog, "parent": device, "mic": mic})
                objects[target]["info"]["props"].update(fields)
                dump = [*objects.values(), defaults(entry(0, "sink", "creative")),
                        settings, stream(), link()]
                with patch.object(audio, "command", side_effect=lambda *args: (
                        json.dumps(dump) if args == ("pw-dump",) else "Volume: 0.60")):
                    session = audio.observe_session(card, snapshot.card.pci)
                self.assertEqual(bool(session.playback_route), valid)
                self.assertEqual(any(app.target for app in session.applications), valid)
                if not valid:
                    self.assertFalse(session.inputs)

    def test_same_pci_at_new_alsa_index_requires_coherent_node_and_parent(self):
        moved = replace(card, index=5)
        parent = deepcopy(device)
        parent["info"]["props"].update({"api.alsa.card": 5, "api.alsa.path": "hw:AE7"})
        devices = {"22": parent["info"]}
        props = analog["info"]["props"] | {"alsa.card": 2, "api.alsa.path": "hw:2,0"}
        for update, valid in (({}, False), ({"alsa.card": 5}, False),
                              ({"alsa.card": 5, "api.alsa.path": "hw:AE7,0"}, True)):
            node = audio.Node(21, props | update, {})
            self.assertEqual(audio.matches_card(node, devices, moved, snapshot.card.pci), valid)

    def test_alsa_id_can_be_the_exact_pcm_id_reported_by_alsa(self):
        with TemporaryDirectory() as root:
            local = replace(card, root=root)
            directory = Path(local.proc) / "pcm0p"
            directory.mkdir(parents=True)
            path = directory / "info"
            path.write_text("card: 2\ndevice: 0\nid: Creative Analog\n", encoding="utf-8")
            node = audio.Node(21, analog["info"]["props"] | {"alsa.id": "Creative Analog"}, {})
            devices = {"22": device["info"]}
            self.assertTrue(audio.matches_card(node, devices, local, snapshot.card.pci))
            self.assertFalse(audio.matches_card(replace(node, props=node.props | {"alsa.device": 4,
                                                                                 "api.alsa.pcm.device": 4}),
                                                 devices, local, snapshot.card.pci))

    def test_capture_target_cannot_migrate_across_cards_or_sources(self):
        from test_mixer import mixer_snapshot
        sample = mixer_snapshot()
        mic = sample.capture_source("mic")
        for change in (dict(model="zxr"), dict(alsa="AE7_1"), dict(pci="other"), dict(source="what_u_hear")):
            inputs = dict(sample.session.inputs, mic=replace(mic, target=replace(mic.target, **change)))
            mixed = replace(sample, session=replace(sample.session, inputs=inputs))
            self.assertIsNone(mixed.capture_target("mic"))
            self.assertIsNotNone(mixed.capture_target("what_u_hear"))

    def test_complete_stereo_node_avoids_a_second_process_without_caching_mute(self):
        props = {"channelMap": ["FL", "FR"], "channelVolumes": [.5, .5], "mute": True}
        node = dict(analog, info=dict(analog["info"], params={"Props": [props]}))
        dump = [deepcopy(device), node, defaults(entry(0, "sink", "creative")), settings]
        route_props = dump[0]["info"]["params"]["Route"][0]["props"]
        with patch.object(audio, "command", side_effect=lambda *args: (
                json.dumps(dump) if args == ("pw-dump",) else "Volume: 0.79")) as command:
            for muted in (True, False):
                props["mute"] = route_props["mute"] = muted
                self.assertEqual(audio.observe_session(card, snapshot.card.pci).volume, (79, muted))
            self.assertEqual(command.call_count, 2)
            for entries in ([props, props], [dict(props, mute=1)], [dict(props, channelVolumes=[])],
                            [dict(props, channelMap=["FR", "FL"])], [dict(props, mute=True)],
                            [dict(props, channelVolumes=[.1, .1])]):
                node["info"]["params"]["Props"] = entries
                self.assertEqual(audio.observe_session(card, snapshot.card.pci).volume, (79, False))
                command.assert_called_with("wpctl", "get-volume", "21")

    def observe(self, *extra, clock=settings, alsa_device=device):
        dump = [alsa_device, analog, defaults(entry(0, "sink", "creative")), clock, *extra]
        with patch.object(audio, "command", side_effect=lambda *args: (
                json.dumps(dump) if args == ("pw-dump",) else "Volume: 0.60")):
            return audio.observe_session(card, snapshot.card.pci)

    def test_incomplete_or_duplicate_graph_objects_do_not_qualify(self):
        for extra in ((None,), (stream(200), stream(204), link()),
                      ({"id": 40, "type": "Node", "info": {"props": []}},)):
            with self.subTest(extra=extra):
                self.assertIsNone(self.observe(*extra))

    def test_invalid_or_multiple_negotiated_formats_do_not_invent_source_rate(self):
        for formats in ([{"rate": "192000"}], [{"rate": -1}], [None],
                        [{"rate": 48000}, {"rate": 192000}]):
            with self.subTest(formats=formats):
                observed = self.observe(stream(formats=formats), link())
                self.assertIsNone(observed.applications[0].rate)

    def test_duplicate_clock_values_are_unavailable(self):
        ambiguous = {**settings, "metadata": [*settings["metadata"], {
            "subject": 0, "key": "clock.force-rate", "value": 96000,
        }]}
        session = self.observe(stream(), link(), clock=ambiguous)
        self.assertIsNone(session.graph_clock)
        self.assertIsNone(session.graph_rate)
        self.assertEqual(session.applications[0].rate, 192000)

    def test_graph_distinguishes_a_paused_stream_with_an_active_link(self):
        source = stream()
        self.assertTrue(self.observe(source, link()).applications[0].running)
        source["info"]["state"] = "idle"
        self.assertFalse(self.observe(source, link()).applications[0].running)
        del source["info"]["state"]
        self.assertIsNone(self.observe(source, link()).applications[0].running)

    def test_incomplete_route_or_profile_disarms_the_mixer(self):
        for key in ("Route", "Profile", "EnumRoute", "EnumProfile"):
            with self.subTest(key=key):
                info = {**device["info"], "params": {**device["info"]["params"], key: [None]}}
                session = self.observe(stream(), link(), alsa_device={**device, "info": info})
                self.assertIsNone(session.playback_route)
                self.assertIsNone(session.applications[0].target)

    def test_device_without_properties_cannot_bind_an_alsa_node(self):
        incomplete = {**device, "info": {**device["info"], "props": None}}
        session = self.observe(stream(), link(), alsa_device=incomplete)
        self.assertIsNone(session.analog_node)
        self.assertIsNone(session.playback_route)
        self.assertIsNone(session.applications[0].target)

    def test_command_timeout_does_not_leave_a_write_target(self):
        with patch.object(audio.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired("pw-dump", 3)) as run:
            self.assertIsNone(audio.observe_session(card, snapshot.card.pci))
        run.assert_called_once()

    def test_same_id_and_name_of_recreated_stream_do_not_reuse_old_consigne(self):
        before = self.observe(stream(200), link())
        after = self.observe(stream(201), link())
        target = replace(before.applications[0].target, generation=snapshot.generation)
        fresh_target = replace(after.applications[0].target, generation=snapshot.generation)
        self.assertEqual(target.node_id, fresh_target.node_id)
        after = replace(after, applications=(replace(after.applications[0], target=fresh_target),))
        writer = AudioWriter()
        with (patch.object(audio, "observe", return_value=replace(snapshot, session=after)),
              patch.object(writer, "bound") as bind):
            _, message = writer.run(audio.change_application, target, application="mute", value=True)
        self.assertIn("flux n’est plus confirmé", message)
        bind.assert_not_called()
