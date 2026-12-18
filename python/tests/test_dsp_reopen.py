# SPDX-License-Identifier: GPL-2.0-only
"""Regression tests for the temporary rate limit used when leaving Direct."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import audio
import reopen_fixture as reopen_bank


ROUTE = audio.PlaybackRoute(61, 608, "ae7-mint-speakers-stereo", 1, "Enceintes", True, True)
DSP_RATES = (48000,)


def snapshot(rate, *, node_rate=None):
    card = audio.CardState(
        "ae7", "AE-7", "AE7", "0000:07:00.0", "0.13.1", "Enceintes",
        "Direct" if rate != 48000 else "DSP", (rate, 2),
        mixer_readable=True, master_writable=True, switch_writable=True,
        settings={"direct": audio.Setting(False, (False, True), True)},
    )
    session = audio.Session("AE-7", "AE-7", (65, False), None, (), ROUTE, 2,
                            node_rate=node_rate or rate, playback_active=True)
    return audio.Snapshot(card, "", session)


BEFORE = snapshot(192000)
READY = snapshot(48000)
IDLE = replace(BEFORE, card=replace(BEFORE.card, pcm=None),
               session=replace(BEFORE.session, playback_active=False, node_rate=None))


class ReopenTest(unittest.TestCase):
    def reopen(self, rate_reads, observations, write_results=None):
        trace = []

        def observe():
            value = next(observations)
            trace.append(("PCM", value.session.node_rate))
            return value

        def read_rates(_route):
            value = next(rate_reads)
            trace.append(("rates", value))
            return value

        rate_reads = iter(rate_reads)
        observations = iter(observations)
        with (patch.object(reopen_bank, "pulse_socket") as socket,
              patch.object(reopen_bank, "observe", side_effect=observe),
              patch.object(reopen_bank, "alsa_sink_rates", side_effect=read_rates),
              patch.object(reopen_bank, "set_alsa_sink_rates", side_effect=write_results) as write,
              patch.object(reopen_bank, "command", return_value="") as pulse,
              patch.object(reopen_bank.time, "sleep")):
            socket.return_value.is_socket.return_value = True
            _, error = reopen_bank.reopen_ae7_dsp(BEFORE.playback_target(), BEFORE)
        writes = [call.args[1] for call in write.call_args_list]
        pauses = [call.args[-1] for call in pulse.call_args_list]
        return error, writes, pauses, trace

    def test_temporary_cleanup_read_error(self):
        error, writes, _, _ = self.reopen(
            [(), DSP_RATES, None, DSP_RATES, ()], [BEFORE, READY, READY])
        self.assertIsNone(error)
        self.assertEqual(writes, [DSP_RATES, ()])

    def test_unavailable_cleanup_is_reported(self):
        error, writes, _, _ = self.reopen(
            [(), DSP_RATES, None, None], [BEFORE, READY, READY])
        self.assertIn("rétablissement des fréquences", error or "")
        self.assertEqual(writes, [DSP_RATES])

    def test_restore_command_timeout_but_rates_restored(self):
        error, writes, _, trace = self.reopen(
            [(), DSP_RATES, DSP_RATES, ()], [BEFORE, READY, READY], [True, False])
        self.assertIsNone(error)
        self.assertEqual(writes, [DSP_RATES, ()])
        self.assertEqual(trace.count(("rates", ())), 2)

    def test_external_change_is_preserved(self):
        error, writes, _, _ = self.reopen(
            [(), DSP_RATES, (96000, 192000)], [BEFORE, READY, READY])
        self.assertIsNone(error)
        self.assertEqual(writes, [DSP_RATES])

    def test_rate_list_already_limited(self):
        error, writes, pauses, _ = self.reopen(
            [DSP_RATES, DSP_RATES], [BEFORE, READY, READY])
        self.assertIsNone(error)
        self.assertEqual(writes, [])
        self.assertEqual(pauses, ["1", "0"])

    def test_wait_for_pipewire_to_confirm_reopened_pcm(self):
        old_node_rate = snapshot(48000, node_rate=192000)
        error, _, _, trace = self.reopen(
            [(), DSP_RATES, DSP_RATES, ()], [BEFORE, old_node_rate, READY, READY])
        self.assertIsNone(error)
        last_limited_read = max(index for index, event in enumerate(trace)
                                if event == ("rates", DSP_RATES))
        self.assertLess(trace.index(("PCM", 48000)), last_limited_read)

    def test_stream_disappears_during_preparation(self):
        with patch.object(reopen_bank.time, "monotonic", side_effect=range(100)):
            error, writes, pauses, _ = self.reopen(
                [(), DSP_RATES, DSP_RATES, ()], [IDLE] * 10)
        self.assertIsNone(error)
        self.assertEqual(writes, [DSP_RATES, ()])
        self.assertEqual(pauses, [])

    def test_stream_returns_during_preparation(self):
        error, writes, pauses, _ = self.reopen(
            [(), DSP_RATES, DSP_RATES, ()], [IDLE, BEFORE, READY, READY])
        self.assertIsNone(error)
        self.assertEqual(writes, [DSP_RATES, ()])
        self.assertEqual(pauses, ["1", "0"])

    def test_recycled_node_is_not_modified(self):
        reused_node = {
            "id": ROUTE.node_id,
            "type": "PipeWire:Interface:Node",
            "info": {
                "props": {"object.serial": ROUTE.serial + 1,
                          "media.class": "Audio/Sink", "device.api": "alsa"},
                "params": {"Props": [{"params": ["audio.allowed-rates", "[ 48000 ]"]}]},
            },
        }
        with patch.object(reopen_bank, "command", return_value=json.dumps([reused_node])) as command:
            self.assertFalse(reopen_bank.restore_alsa_sink_rates(ROUTE, (), DSP_RATES))
        self.assertEqual([call.args for call in command.call_args_list],
                         [("pw-dump", str(ROUTE.node_id))] * 2)
