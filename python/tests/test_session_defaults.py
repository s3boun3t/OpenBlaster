# SPDX-License-Identifier: GPL-2.0-only
"""Qualify outputs and inputs from complete PipeWire observations."""
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, patch

import audio
from audio_writer import AudioWriter
from test_rate_preferences import ae7
from rate_preferences import Preference

snapshot = ae7()
card = audio.boards.Card(index=2, id="AE7", model=audio.boards.MODELS["ae7"])
device = {"id": 22, "type": "Device", "info": {
    "props": {"api.alsa.card": 2, "device.bus-path": f"pci-{snapshot.card.pci}", "object.serial": 101},
    "params": {"Profile": [{"index": 1}], "Route": [{
        "name": "ae7-mint-speakers-stereo", "device": 3, "direction": "Output", "profile": 1,
        "index": 1, "info": [2, "route.hw-volume", "true", "route.hw-mute", "true"],
        "props": {"channelMap": ["FL", "FR"], "channelVolumes": [0.5, 0.5]},
    }]},
}}
analog = {"id": 21, "type": "Node", "info": {"props": {
    "media.class": "Audio/Sink", "node.name": "creative", "alsa.driver_name": audio.ae9.DRIVER,
    "api.alsa.pcm.device": 0, "card.profile.device": 3, "device.id": 22,
    "object.serial": 100, "audio.channels": 2,
}}}
hdmi = {"id": 42, "type": "Node", "info": {"props": {
    "media.class": "Audio/Sink", "node.name": "HDMI",
}}}
settings = {"id": 2, "type": "Metadata", "props": {"metadata.name": "settings"}, "metadata": [
    {"subject": 0, "key": "clock.force-rate", "value": 0},
    {"subject": 0, "key": "clock.force-quantum", "value": 0},
    {"subject": 0, "key": "clock.allowed-rates", "value": "[ 48000 96000 ]"},
]}

mic = {"id": 29, "type": "Node", "info": {"props": {
    "media.class": "Audio/Source", "node.name": "creative-mic",
    "alsa.driver_name": audio.ae9.DRIVER, "api.alsa.pcm.device": 0,
    "api.alsa.path": "front:2", "api.alsa.pcm.stream": "capture",
    "device.id": 22, "card.profile.device": 4,
    "object.serial": 104, "audio.channels": 2,
}}}
device["info"]["params"]["Route"].append({
    "name": "analog-input", "device": 4, "direction": "Input", "profile": 1,
    "index": 2, "props": {"channelMap": ["FL", "FR"], "channelVolumes": [0.5, 0.5]},
})
other_input = {"id": 30, "type": "Node", "info": {"props": {
    "media.class": "Audio/Source", "node.name": "usb-mic",
}}}


def entry(subject, kind, name):
    return {"subject": subject, "key": "default.audio." + kind, "value": {"name": name}}


def defaults(*entries):
    return {"id": 3, "type": "Metadata", "props": {"metadata.name": "default"}, "metadata": entries}


class DefaultMetadataTest(unittest.TestCase):
    def observe(self, *metadata, extra=()):
        dump = json.dumps([device, analog, hdmi, mic, other_input, settings, *metadata, *extra])
        with patch.object(audio, "command", side_effect=lambda *args: dump if args[0] == "pw-dump" else "Volume: 0.80"):
            session = audio.observe_session(card, snapshot.card.pci)
        return replace(snapshot, session=session)

    def test_only_unique_core_sink_qualifies_for_a_rate(self):
        ae7 = entry(0, "sink", "creative")
        global_hdmi = entry(0, "sink", "HDMI")
        local_ae7 = entry(21, "sink", "creative")
        for entries, eligible in (
            ((ae7,), True), ((global_hdmi,), False), ((), False),
            ((local_ae7,), False), ((global_hdmi, local_ae7), False),
            ((local_ae7, global_hdmi), False), ((global_hdmi, ae7), False),
            ((entry(False, "sink", "creative"),), False), ((entry(0, "sink", 21),), False),
        ):
            with self.subTest(entries=entries):
                observed = self.observe(defaults(*entries))
                self.assertEqual(observed.playback_target() is not None, eligible)
                self.assertEqual(audio.playback_rate_plan(observed, Preference(96000)) is not None, eligible)

    def test_duplicate_metadata_or_node_name_refuses_target(self):
        ae7 = entry(0, "sink", "creative")
        self.assertIsNone(self.observe(defaults(ae7), defaults()).playback_target())
        duplicate = {"id": 44, "type": "Node", "info": {"props": {
            "media.class": "Audio/Sink", "node.name": "creative", "object.serial": 155,
        }}}
        self.assertIsNone(self.observe(defaults(ae7), extra=(duplicate,)).playback_target())

    def test_only_unique_core_source_selects_the_capture_source(self):
        creative = entry(0, "source", "creative-mic")
        usb = entry(0, "source", "usb-mic")
        local = entry(29, "source", "creative-mic")
        for entries, follows in (((creative,), True), ((usb,), False), ((), False),
                                 ((local,), False), ((usb, local), False), ((local, usb), False),
                                 ((creative, usb), False)):
            with self.subTest(entries=entries):
                observed = self.observe(defaults(*entries))
                self.assertEqual(observed.session.default_capture is not None, follows)

    def test_multiple_creative_cards_refuse_hardware_observation(self):
        with (patch.object(audio.boards, "find_cards", return_value=[card, card]),
              patch.object(audio, "observe_card") as alsa,
              patch.object(audio, "observe_session", return_value=None)):
            self.assertIsNone(audio.observe_audio().playback_target())
        alsa.assert_not_called()

    def test_ineligible_fresh_target_never_sends_after_a_default_change(self):
        qualified = self.observe(defaults(entry(0, "sink", "creative")))
        unqualified = self.observe(defaults(entry(0, "sink", "HDMI"), entry(21, "sink", "creative")))
        writer = AudioWriter()
        writer.write_clock = Mock()
        with patch.object(audio, "observe", return_value=unqualified):
            _, error = writer.run(audio.change_playback_rate, qualified.playback_target(), Preference(96000))
        self.assertIsNotNone(error)
        writer.write_clock.assert_not_called()

    def test_ambiguous_parent_or_serial_never_grants_a_route(self):
        for duplicate in (dict(device, id=99), {"id": 99, "type": "Node", "info": {
                "props": {"object.serial": 100, "node.name": "other"}}}):
            observed = self.observe(defaults(entry(0, "sink", "creative")), extra=(duplicate,))
            self.assertIsNone(observed.playback_target())

    def test_rate_compatibility_requires_known_driver(self):
        for version in (None, "", "0.14.1junk", "0.14", "0.14.1~rc1", "0.14.1-other", "1.0.0", "0.12.9"):
            with self.subTest(version=version):
                sample = replace(snapshot, card=replace(snapshot.card, driver=version))
                self.assertIsNone(audio.playback_rate_plan(sample, Preference(96000)))
        for version in ("0.13.1", "0.14.0", "0.14.0-zxr", "0.14.1", "0.14.1-zxr"):
            sample = replace(snapshot, card=replace(snapshot.card, driver=version))
            self.assertIsNotNone(audio.playback_rate_plan(sample, Preference(96000)))
        with patch.object(audio.ae9, "module_version", return_value="0.14.1"):
            self.assertFalse(audio.ae9.driver_at_least(0, 14, 1, version=None))
            self.assertTrue(audio.ae9.driver_at_least(0, 14, 1))

    def test_loss_then_same_index_requires_fresh_facts_and_generation(self):
        writer = AudioWriter()
        writer.generation = 10000
        writer.zxr_levels["old"] = 1
        fresh = replace(snapshot.card, pcm=(96000, 2))
        with (patch.object(writer, "begin_observation", side_effect=lambda env: writer.generation),
              patch.object(writer, "matches", return_value=True),
              patch.object(writer, "read_clock", side_effect=audio.WriteRefused("isolated")),
              patch.object(audio.ae9, "reload_notice_active", return_value=False),
              patch.object(audio.boards, "find_cards", side_effect=[[card], [], [card], [card]]),
              patch.object(audio, "pci_address", return_value=snapshot.card.pci),
              patch.object(audio, "observe_session", return_value=snapshot.session),
              patch.object(audio, "observe_card", side_effect=[snapshot.card, fresh])):
            lost = writer.run(audio.observe)
            self.assertIsNone(lost.card)
            self.assertIsNone(lost.session)
            self.assertFalse(writer.zxr_levels)
            back = writer.run(audio.observe)
            self.assertNotEqual(back.generation, 10000)
            self.assertEqual(back.card.pcm, (96000, 2))

    def test_driver_comparison_cannot_replace_model_qualification(self):
        for value in ("0.14.1junk", "0.14.x", "14", "unknown", 14, "9" * 5000 + ".1"):
            self.assertFalse(audio.ae9.driver_at_least(0, 13, 1, version=value))
        for value in ("0.14.1-zxr", "v0.14.1", "0.14.1+git5"):
            self.assertTrue(audio.ae9.driver_at_least(0, 14, 1, version=value))
        for change in (dict(module="snd_hda_intel"), dict(key="ae9"), dict(key="zxr")):
            self.assertIsNone(audio.rate_card_key(replace(snapshot.card, **change)))
