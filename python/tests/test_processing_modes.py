# SPDX-License-Identifier: GPL-2.0-only
"""AE-7 path transitions with injected ALSA readbacks and a stable PipeWire route."""
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import audio
from expected_text import localized
from test_write_safety import state


MODES = ("DSP", "SBX", "Direct")


class AE7ObservationTest(unittest.TestCase):
    def test_only_absent_input_marker_uses_legacy_dsp_rates(self):
        card = audio.boards.MODELS["ae7"]
        name = audio.AE7_INPUT_SELECT
        marker = audio.mixer.Control(1, name, type=audio.mixer.TYPE_ENUMERATED, count=1,
                                     items=["Microphone", "Line-In"])
        handle = Mock(controls={}, by_numid={})
        self.assertEqual(audio.ae7_dsp_rates(card, handle), (48000,))
        handle.controls[name] = marker
        handle.by_numid = {1: marker, 2: replace(marker, numid=2, index=1)}
        self.assertEqual(audio.ae7_dsp_rates(card, handle), ())
        handle.by_numid.pop(2)
        handle.controls[name] = replace(marker, items=["Microphone"])
        self.assertEqual(audio.ae7_dsp_rates(card, handle), ())
        handle.controls[name] = marker
        self.assertEqual(audio.ae7_dsp_rates(card, handle), (44100, 48000, 88200, 96000))
        handle.get.assert_not_called()

    def test_scout_presence_and_band_metadata_survive_a_failed_read(self):
        mixer = audio.mixer
        scout = "Scout Mode Switch"
        band = audio.EQ_GAINS["eq_31Hz"][0]
        controls = {}
        handle = Mock(controls=controls)
        handle.get.side_effect = lambda name: {scout: True, band: 12}[name]
        self.assertNotIn("sbx_scout", audio.read_settings(handle))
        controls[scout] = mixer.Control(1, scout, type=mixer.TYPE_BOOLEAN, count=1, inactive=True)
        controls[band] = mixer.Control(2, band, type=mixer.TYPE_INTEGER, count=1, min=0, max=24)
        self.assertEqual(audio.read_settings(handle)["sbx_scout"], audio.Setting(True, (False, True), False, True))
        with patch.object(handle, "get", side_effect=OSError):
            settings = audio.read_settings(handle)
        self.assertEqual(settings["sbx_scout"], audio.Setting(None, (False, True), False, True))
        self.assertEqual(settings["eq_31Hz"], audio.Setting(None, tuple(range(-12, 13)), False, False))
        sample = state()
        card = replace(sample.card, settings=sample.card.settings | settings | {
            "eq_switch": audio.Setting(False, (False, True), True),
            "filter": audio.Setting("Slow", ("Slow", "Fast"), True),
        })
        sample = replace(sample, card=card)
        self.assertFalse(audio.choices_for(sample, "sbx_scout"))
        self.assertFalse(audio.choices_for(sample, "sbx_master"))
        self.assertFalse(audio.choices_for(sample, "eq_switch"))
        self.assertEqual(audio.choices_for(sample, "filter"), ("Slow", "Fast"))
        controls[scout].inactive = False
        self.assertEqual(audio.read_settings(handle)["sbx_scout"], audio.Setting(True, (False, True), True, False))

    def test_invalid_or_ambiguous_scout_disarms_only_dependent_settings(self):
        sample = state()
        for model, controls in (("ae7", audio.PLAYBACK_CONTROLS),
                                ("zxr", audio.ZXR_PLAYBACK_CONTROLS)):
            name, _ = controls["sbx_scout"]
            control = audio.mixer.Control(1, name, type=audio.mixer.TYPE_BOOLEAN, count=1)
            handle = Mock(controls={}, by_numid={}, **{"get.return_value": False})
            with self.subTest(model=model):
                self.assertNotIn("sbx_scout", audio.read_settings(handle, controls))
                handle.by_numid = {1: control, 2: replace(control, numid=2, index=1)}
                for ambiguous in (True, False):
                    if not ambiguous:
                        handle.controls[name] = replace(control, count=2)
                        handle.by_numid = {1: handle.controls[name]}
                    settings = audio.read_settings(handle, controls, zxr=model == "zxr")
                    self.assertEqual(settings["sbx_scout"], audio.Setting(None, (), False))
                    checked = replace(sample, card=replace(sample.card, settings=sample.card.settings | settings | {
                        "eq_switch": audio.Setting(True, (False, True), True, False),
                        "filter": audio.Setting("Slow", ("Slow", "Fast"), True),
                    }))
                    self.assertFalse(audio.choices_for(checked, "eq_switch"))
                    self.assertEqual(audio.choices_for(checked, "filter"), ("Slow", "Fast"))
                handle.controls[name] = control
                handle.by_numid = {1: control}
                self.assertIs(audio.read_settings(handle, controls)["sbx_scout"].value, False)

    def test_ae7_eq_preset_keeps_every_driver_choice(self):
        sample = state()
        settings = sample.card.settings | {
            "eq_switch": audio.Setting(False, (False, True), True),
            "eq_preset": audio.Setting("Flat", ("Flat", "Custom"), True),
        }
        sample = replace(sample, card=replace(sample.card, settings=settings))
        self.assertEqual(audio.choices_for(sample, "eq_preset"), ("Flat", "Custom"))

    def observe_card(self, rate, *, direct=False, sbx=False, inactive=False,
                     expanded=True, channels=2, marker_items=("Microphone", "Line-In"),
                     driver_version="0.13.1", complete=True, direct_present=True):
        controls = {
            "Direct Mode Switch": audio.mixer.Control(
                1, "Direct Mode Switch", type=audio.mixer.TYPE_BOOLEAN, count=1, writable=True),
            "SBX Switch": audio.mixer.Control(
                2, "SBX Switch", type=audio.mixer.TYPE_BOOLEAN, count=1,
                writable=True, inactive=inactive),
        }
        if not direct_present:
            controls.pop("Direct Mode Switch")
        if expanded:
            controls["Multipurpose Input Select"] = audio.mixer.Control(
                3, "Multipurpose Input Select", type=audio.mixer.TYPE_ENUMERATED, count=1,
                items=list(marker_items), writable=True)
        handle = Mock(controls=controls)
        def read(name):
            if name == "Direct Mode Switch" and direct is None:
                raise OSError("Unconfirmed Direct switch")
            return {"Direct Mode Switch": direct, "SBX Switch": sbx,
                    "Multipurpose Input Select": 0}[name]

        handle.get.side_effect = read
        with TemporaryDirectory() as root:
            pcm_path = Path(root) / "proc/asound/AE7/pcm0p/sub0/hw_params"
            pcm_path.parent.mkdir(parents=True)
            pcm_path.write_text(f"format: S32_LE\nrate: {rate}\n"
                                + (f"channels: {channels}\n" if complete else ""))
            module = Path(root) / "sys/class/sound/card2/device/driver/module"
            module.mkdir(parents=True)
            (module / "version").write_text(driver_version)
            card = audio.boards.Card(index=2, id="AE7", model=audio.boards.MODELS["ae7"], root=root)
            with (patch.object(audio.mixer, "Mixer", return_value=handle),
                  patch.object(audio.boards, "proc_path",
                               side_effect=lambda *parts: str(Path(root, "proc", "asound", *parts)))):
                return audio.observe_card(card, "0000:01:00.0")

    def test_expanded_dsp_rates_are_not_reported_as_direct(self):
        for rate in (44100, 48000, 88200, 96000):
            for sbx in (False, True):
                with self.subTest(rate=rate, sbx=sbx):
                    card = self.observe_card(rate, sbx=sbx)
                    self.assertEqual(audio.processing_mode(card), "SBX" if sbx else "DSP")
                    self.assertIsNone(audio.processing_path_block(card, "DSP"))

    def test_legacy_and_expanded_drivers_use_their_own_dsp_limits(self):
        legacy = self.observe_card(96000, expanded=False, inactive=True)
        expanded = self.observe_card(192000, inactive=True)
        self.assertIn("48 kHz.", audio.processing_path_block(legacy, "DSP"))
        self.assertIn("44,1", audio.processing_path_block(expanded, "DSP"))
        self.assertIn("96 kHz", audio.processing_path_block(expanded, "DSP"))
        self.assertEqual(audio.processing_mode(expanded), "Direct")

    def test_readback_uses_inactive_flag_on_new_driver(self):
        card = self.observe_card(88200, driver_version="0.14.0", sbx=True, inactive=True)
        self.assertEqual(audio.processing_mode(card), "Direct")

    def test_conflicting_or_partial_reads_do_not_confirm_a_mode(self):
        cards = (
            self.observe_card(192000, sbx=True),
            self.observe_card(48000, direct=True, inactive=True, channels=6),
            self.observe_card(96000, complete=False),
            self.observe_card(96000, marker_items=("Microphone",)),
            self.observe_card(48000, direct=None),
        )
        for case, card in zip(("DSP à 192 kHz", "Direct sur six canaux",
                               "canaux inconnus", "indicateur incomplet",
                               "commutateur Direct illisible"), cards, strict=True):
            with self.subTest(case=case):
                self.assertIsNone(audio.processing_mode(card))

    def test_legacy_card_without_direct_control_reports_dsp(self):
        card = self.observe_card(48000, expanded=False, direct_present=False)
        self.assertEqual(audio.processing_mode(card), "DSP")


class Driver:
    def __init__(self, mode, rate, channels=2, *, want_direct=None, expanded=False):
        self.actual_direct = mode == "Direct"
        self.sbx = mode == "SBX"
        self.want_direct = self.actual_direct if want_direct is None else want_direct
        self.sample = state(rate=rate or 48000)
        card, session = self.sample.card, self.sample.session
        plex = audio.PlaybackApplication("Plex", session.analog_sink, rate, None,
                                         sink_nodes=(session.playback_route.node_id,))
        self.sample = replace(self.sample, card=replace(card, pcm=(rate, channels) if rate else None,
                                                       pcm_format="S32_LE" if rate else None,
                                                       dsp_rates=(44100, 48000, 88200, 96000)
                                                       if expanded else (48000,)),
                              session=replace(session, node_rate=rate, playback_active=bool(rate),
                                              applications=(plex,) if rate else ()))
        self.commands = []
        self.readbacks = []
        self.delay = 0

    def observe(self):
        if self.delay:
            self.delay -= 1
            if not self.delay:
                self.actual_direct = self.want_direct
        card = self.sample.card
        controls = dict(card.settings, direct=audio.Setting(self.want_direct, (False, True), True, False),
                        sbx_master=audio.Setting(self.sbx, (False, True), not self.actual_direct, self.actual_direct))
        card = replace(card, settings=controls)
        path = audio.ae7_reported_path(card)
        self.readbacks.append((self.want_direct, path, card.pcm))
        return replace(self.sample, card=replace(card, processing=path))

    def set(self, _target, key, value, _before):
        self.commands.append((key, value))
        if key == "direct":
            self.want_direct = value
            if self.sample.card.pcm in ((r, 2) for r in self.sample.card.dsp_rates):
                self.delay = 2
        elif key == "sbx_master":
            if self.actual_direct or self.want_direct:
                raise AssertionError("Premature SBX write")
            self.sbx = value
        return True

    def change(self, mode, *, wait=None):
        target = self.observe().playback_target()
        progress = Mock()
        with (patch.object(audio, "observe", side_effect=self.observe),
              patch.object(audio, "set_alsa_setting", side_effect=self.set),
              patch.object(audio.time, "sleep", side_effect=wait),
              patch.object(audio, "command") as command):
            result = audio.change_processing(target, mode, report=progress)
        command.assert_not_called()
        return (*result, progress)


class ProcessingModesTest(unittest.TestCase):
    def test_expanded_dsp_rates_allow_sbx_after_path_is_reported(self):
        for rate in (44100, 88200, 96000):
            with self.subTest(rate=rate):
                driver = Driver("Direct", rate, expanded=True)
                after, error, progress = driver.change("SBX")
                self.assertIsNone(error)
                self.assertEqual(audio.processing_mode(progress.call_args_list[0].args[0].card), "Direct")
                self.assertEqual(driver.commands, [("direct", False), ("sbx_master", True)])
                self.assertEqual(audio.processing_mode(after.card), "SBX")
                self.assertEqual(after.card.pcm, (rate, 2))

    def test_six_transitions_with_stereo_at_48_khz(self):
        for old, new in permutations(MODES, 2):
            with self.subTest(old=old, new=new):
                driver = Driver(old, 48000)
                after, error, progress = driver.change(new)
                if new == "Direct":
                    self.assertIn(localized("confirmation du DAC indisponible", "DAC confirmation unavailable"), error)
                else:
                    self.assertIsNone(error)
                self.assertEqual(audio.processing_mode(after.card), new)
                self.assertEqual(after.session.applications, driver.sample.session.applications)
                self.assertEqual(after.card.pcm, (48000, 2))
                self.assertEqual(after.session.node_rate, 48000)
                if "Direct" in (old, new):
                    self.assertEqual(driver.commands[0], ("direct", new == "Direct"))
                    first = progress.call_args_list[0].args[0]
                    self.assertEqual(audio.processing_mode(first.card), old)
                    self.assertEqual(first.card.settings["direct"].value, new == "Direct")
                if new == "SBX" or ("Direct" not in (old, new) and new == "DSP"):
                    self.assertEqual(driver.commands[-1], ("sbx_master", new == "SBX"))

    def test_six_transitions_with_pcm_closed(self):
        for old, new in permutations(MODES, 2):
            with self.subTest(old=old, new=new):
                driver = Driver(old, None)
                after, error, _ = driver.change(new)
                if "Direct" in (old, new):
                    self.assertIn(localized("préparation d’un PCM compatible", "waiting for a compatible PCM"), error)
                    self.assertEqual(audio.processing_mode(after.card), old)
                    self.assertEqual(driver.commands, [("direct", new == "Direct")])
                else:
                    self.assertIsNone(error)
                    self.assertEqual(audio.processing_mode(after.card), new)

    def test_192_khz_stays_direct_after_switch_is_read_back(self):
        for mode in ("SBX", "DSP"):
            with self.subTest(mode=mode):
                driver = Driver("Direct", 192000, expanded=True)
                after, error, _ = driver.change(mode)
                self.assertEqual(driver.commands, [("direct", False)])
                self.assertFalse(after.card.settings["direct"].value)
                self.assertEqual(audio.processing_mode(after.card), "Direct")
                self.assertIn("192 kHz", error)
                if mode == "SBX":
                    self.assertIn(localized("Le maître SBX reste arrêté", "The SBX master stays off"), error)
                self.assertEqual(after.session.applications, driver.sample.session.applications)
                self.assertEqual(after.session.node_rate, 192000)

    def test_auto_direct_can_be_selected_explicitly(self):
        driver = Driver("Direct", 192000, want_direct=False)
        after, error, _ = driver.change("Direct")
        self.assertIn(localized("confirmation du DAC indisponible", "DAC confirmation unavailable"), error)
        self.assertTrue(after.card.settings["direct"].value)
        self.assertEqual(driver.commands, [("direct", True)])

    def test_six_channels_stay_in_dsp(self):
        driver = Driver("SBX", 48000, channels=6)
        after, error, _ = driver.change("Direct")
        self.assertIn(localized("six canaux", "six channels"), error)
        self.assertEqual(audio.processing_mode(after.card), "SBX")
        self.assertEqual(driver.commands, [("direct", True)])

    def test_route_change_during_driver_restart_aborts_without_sbx_write(self):
        driver = Driver("Direct", 48000)

        def replace_route(_delay):
            session = driver.sample.session
            driver.sample = replace(driver.sample, session=replace(
                session, playback_route=replace(session.playback_route, serial=102)))

        _, error, _ = driver.change("SBX", wait=replace_route)
        self.assertIn(localized("sortie a changé", "output changed"), error)
        self.assertEqual(driver.commands, [("direct", False)])

    def test_pcm_can_disappear_temporarily_during_restart(self):
        for confirmed in (True, False):
            with self.subTest(pcm_closed=confirmed):
                driver = Driver("Direct", 48000)
                original = driver.observe

                def observe():
                    snapshot = original()
                    if len(driver.readbacks) == 4:
                        card = replace(snapshot.card, pcm=None, pcm_confirmed=confirmed)
                        return replace(snapshot, card=replace(card, processing=audio.ae7_reported_path(card)),
                                       session=replace(snapshot.session, playback_active=False))
                    return snapshot

                driver.observe = observe
                after, error, _ = driver.change("SBX")
                self.assertIsNone(error)
                self.assertEqual(after.card.pcm, (48000, 2))
                self.assertEqual(driver.commands, [("direct", False), ("sbx_master", True)])

    def test_sbx_follow_up_refuses_a_pcm_that_closes_before_precheck(self):
        driver = Driver("Direct", 48000)
        original = driver.observe

        def observe():
            snapshot = original()
            if len(driver.readbacks) >= 6:
                return replace(snapshot, card=replace(snapshot.card, pcm=None),
                               session=replace(snapshot.session, playback_active=False))
            return snapshot

        driver.observe = observe
        _, error, _ = driver.change("SBX")
        self.assertIn(localized("PCM de lecture est fermé", "playback PCM is closed"), error)
        self.assertEqual(driver.commands, [("direct", False)])

    def test_target_missing_even_with_confirmed_generation(self):
        self.assertEqual(audio.processing_choices(replace(state(), session=None)), ())

    def test_sbx_master_with_other_driver_and_direct_off(self):
        driver = Driver("DSP", 48000)
        driver.sample = replace(driver.sample, card=replace(driver.sample.card, driver="0.14.0"))
        after, error, _ = driver.change("SBX")
        self.assertIsNone(error)
        self.assertTrue(after.card.settings["sbx_master"].value)
        self.assertEqual(driver.commands, [("sbx_master", True)])

    def test_cancel_direct_before_playback_even_with_scout(self):
        driver = Driver("SBX", None, want_direct=True)
        card = driver.sample.card
        driver.sample = replace(driver.sample, card=replace(
            card, settings=dict(card.settings, sbx_scout=audio.Setting(True, (False, True), True))))
        after, error, _ = driver.change("SBX")
        self.assertIsNone(error)
        self.assertFalse(after.card.settings["direct"].value)
        self.assertEqual(driver.commands, [("direct", False)])

    def test_sbx_follow_up_checks_direct_again(self):
        driver = Driver("Direct", 48000)
        original = driver.observe

        def observe():
            if len(driver.readbacks) == 5:
                driver.want_direct = True
            return original()

        driver.observe = observe
        _, error, _ = driver.change("SBX")
        self.assertIn(localized("consigne Direct a changé", "requested Direct mode changed"), error)
        self.assertEqual(driver.commands, [("direct", False)])


if __name__ == "__main__":
    unittest.main()
