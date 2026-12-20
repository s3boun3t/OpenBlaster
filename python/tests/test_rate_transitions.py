# SPDX-License-Identifier: GPL-2.0-only
"""Rate changes through the processing entry point with ALSA readback."""
from dataclasses import replace
import time
import unittest
from unittest.mock import patch

from expected_text import localized
import audio
import rate_preferences as rates
from audio_writer import CURRENT, AudioWriter, WriteRefused
from overview import Gdk, Gio, GLib, Gtk, Overview
from test_processing_modes import Driver
from test_rate_preferences import ae7
from test_widget_lifetime import descendants


class ClockWriter(AudioWriter):
    def __init__(self, driver):
        super().__init__()
        self.driver = driver
        self.revision = 8
        self.negotiate = True
        self.writes = []
        self.after_write = None

    def read_clock(self, target):
        if self.closing.is_set() or target.generation != self.driver.sample.generation:
            raise WriteRefused("Connexion audio renouvelée ou fermée.")
        clock = self.driver.sample.session.graph_clock
        return self.revision, rates.RatePlan(clock.forced_rate, clock.forced_quantum)

    def write_clock(self, target, expected, key, value, *, validate):
        validate()
        assert self.read_clock(target) == expected
        self.writes.append((key, value))
        self.set_clock(key, value)
        if self.after_write:
            self.after_write(key, value)
        return self.read_clock(target)

    def set_clock(self, key, value):
        clock = self.driver.sample.session.graph_clock
        clock = replace(clock, **{f"forced_{key}": value})
        card, session = self.driver.sample.card, self.driver.sample.session
        if key == "rate":
            rate = value or self.driver.source_rate
            session = replace(session, node_rate=rate)
            if self.negotiate:
                card = replace(card, pcm=(rate, 2))
                if card.key == "zxr":
                    card = replace(card, pcm_started="1.2")
                    session = replace(session, playback_active=True, zxr_linked_streams=(44,))
                self.driver.actual_direct = self.driver.want_direct
        self.driver.sample = replace(self.driver.sample, card=card,
                                     session=replace(session, graph_clock=clock))
        self.revision += 1


class RateTransitionTest(unittest.TestCase):
    def test_only_ae7_intersects_observed_dsp_rates_with_the_kit(self):
        card = replace(ae7().card, dsp_rates=(48000, 192000))
        self.assertEqual(audio.playable_now(card, 2, "DSP"), (48000,))
        self.assertIn(384000, audio.rate_choices(card))
        self.assertEqual(audio.rate_choices(replace(card, settings={})), (48000,))
        for model in ("zxr", "ae9"):
            self.assertEqual(audio.playable_now(replace(card, key=model), 2, "Direct"), ())
            self.assertEqual(audio.rate_choices(replace(card, key=model)), ())

    def test_processing_proposals_have_no_dependency_on_an_audio_worker(self):
        self.assertIsNone(CURRENT.get())
        for rate in (192000, 384000):
            direct = ae7()
            direct = replace(direct, card=replace(direct.card, pcm=(rate, 2)))
            for mode in ("DSP", "SBX"):
                for choice in (0, rate):
                    plan, restore = audio.processing_rate_plan(
                        direct, mode, rates.Preference(choice), owner=None)
                    self.assertEqual(plan, rates.RatePlan(96000, 0))
                    self.assertEqual(restore, rates.RatePlan(0, 0) if not choice else None)
            dsp = ae7(mode="DSP", forced_rate=96000)
            plan, restore = audio.processing_rate_plan(dsp, "Direct", rates.Preference(rate), owner=None)
            self.assertEqual(plan, rates.RatePlan(rate, rates.quantum_for(rate)))
            self.assertIsNone(restore)
        for invalid in (audio.Snapshot(None, ""), replace(direct, generation=None),
                        replace(direct, card=replace(direct.card, key="ae9"))):
            self.assertEqual(audio.processing_rate_plan(invalid, "DSP", rates.Preference(0), owner=None),
                             (None, None))

    def test_auto_restoration_needs_the_same_target_revision_and_forced_values(self):
        observation = 17, rates.RatePlan(96000, 256)
        dsp = replace(ae7(mode="DSP", forced_rate=96000, forced_quantum=256),
                      clock_observation=observation)
        restore = rates.RatePlan(0, 256)
        owner = rates.ClockOwnership(dsp.playback_target(), observation, restore)
        auto = rates.Preference(0, 256)
        self.assertEqual(audio.processing_rate_plan(dsp, "Direct", auto, owner=owner), (restore, None))
        for stale in (replace(dsp, generation=8), replace(dsp, clock_observation=None),
                      replace(dsp, clock_observation=(19, observation[1])),
                      replace(dsp, session=replace(dsp.session, graph_clock=ae7().session.graph_clock))):
            self.assertEqual(audio.processing_rate_plan(stale, "Direct", auto, owner=owner), (None, None))
        self.assertEqual(audio.processing_rate_plan(dsp, "Direct", auto, owner=None), (None, None))

    def set_up_driver(self, rate):
        driver = Driver("Direct", rate, expanded=True)
        driver.source_rate = rate
        driver.sample = replace(driver.sample, card=replace(driver.sample.card,
                                pci_id="1102:0010", subsystem_id="1102:0081"),
                                session=replace(driver.sample.session, graph_clock=ae7().session.graph_clock))
        writer = ClockWriter(driver)
        self.addCleanup(CURRENT.reset, CURRENT.set(writer))
        return driver, writer

    def command(self, driver, function, *args, **kwargs):
        target = driver.observe().playback_target()
        elapsed = iter(index * .25 for index in range(1000))
        with (patch.object(audio, "observe", side_effect=driver.observe),
              patch.object(audio, "set_alsa_setting", side_effect=driver.set),
              patch.object(audio.time, "sleep"),
              patch.object(audio.time, "monotonic", side_effect=lambda: next(elapsed))):
            return function(target, *args, **kwargs)

    def test_auto_releases_only_its_temporary_limit_after_return_to_direct(self):
        driver, writer = self.set_up_driver(192000)
        auto = rates.Preference(0)
        after, error = self.command(driver, audio.change_processing, "SBX", preference=auto)
        self.assertIsNone(error)
        self.assertEqual(after.card.pcm, (96000, 2))
        self.assertEqual(audio.processing_mode(after.card), "SBX")
        # A compatible DSP/SBX toggle needs no access to the global clock.
        self.command(driver, audio.change_processing, "DSP", preference=auto)
        self.assertEqual(writer.writes, [("rate", 96000)])
        after, _ = self.command(driver, audio.change_processing, "Direct", preference=auto)
        self.assertEqual(after.card.pcm, (192000, 2))
        self.assertEqual(audio.processing_mode(after.card), "Direct")
        self.assertEqual(writer.writes, [("rate", 96000), ("rate", 0)])
        self.assertEqual(auto.rate, 0)

    def test_fixed_192_and_384_cycle_restores_preference_and_quantum(self):
        for rate, quantum in ((192000, 1024), (384000, 2048)):
            with self.subTest(rate=rate):
                driver, writer = self.set_up_driver(rate)
                pref = rates.Preference(rate)
                _, error = self.command(driver, audio.change_playback_rate, pref)
                self.assertIsNone(error)
                after, error = self.command(driver, audio.change_processing, "DSP", preference=pref)
                self.assertIsNone(error)
                self.assertEqual(after.card.pcm, (96000, 2))
                after, error = self.command(driver, audio.change_processing, "Direct", preference=pref)
                self.assertIsNone(error)
                self.assertEqual(after.card.pcm, (rate, 2))
                self.assertEqual(pref.rate, rate)
                self.assertEqual(writer.writes, [("quantum", quantum), ("rate", rate),
                                                 ("rate", 96000), ("quantum", 0),
                                                 ("quantum", quantum), ("rate", rate)])

    def test_all_compatible_pcm_rates_leave_clock_untouched(self):
        for rate in (44100, 48000, 88200, 96000):
            with self.subTest(rate=rate):
                driver, writer = self.set_up_driver(rate)
                for mode in ("SBX", "DSP"):
                    after, error = self.command(driver, audio.change_processing, mode, preference=rates.Preference(0))
                    self.assertIsNone(error)
                    self.assertEqual(after.card.pcm, (rate, 2))
                self.assertFalse(writer.writes)

    def test_auto_restores_prior_quantum_it_controls(self):
        driver, writer = self.set_up_driver(384000)
        pref = rates.Preference(0, 256)
        self.command(driver, audio.change_playback_rate, pref)
        self.command(driver, audio.change_processing, "SBX", preference=pref)
        after, error = self.command(driver, audio.change_processing, "Direct", preference=pref)
        self.assertIsNone(error)
        self.assertEqual(after.card.pcm, (384000, 2))
        self.assertEqual(writer.writes, [("quantum", 256), ("rate", 96000), ("rate", 0)])

    def test_selecting_auto_or_quantum_during_dsp_keeps_the_temporary_limit(self):
        driver, writer = self.set_up_driver(192000)
        auto = rates.Preference(0)
        self.command(driver, audio.change_processing, "SBX", preference=auto)
        after, error = self.command(driver, audio.change_playback_rate, auto)
        self.assertIsNone(error)
        self.assertEqual(after.card.pcm, (96000, 2))
        auto = replace(auto, quantum=256)
        after, error = self.command(driver, audio.change_playback_rate, auto)
        self.assertIsNone(error)
        self.assertEqual(after.card.pcm, (96000, 2))
        self.command(driver, audio.change_processing, "Direct", preference=auto)
        self.assertEqual(writer.writes, [("rate", 96000), ("quantum", 256), ("rate", 0)])

    def test_entering_auto_from_fixed_dsp_keeps_high_rate_source_on_dsp(self):
        driver, writer = self.set_up_driver(192000)
        fixed, auto = rates.Preference(192000), rates.Preference(0)
        self.command(driver, audio.change_playback_rate, fixed)
        self.command(driver, audio.change_processing, "DSP", preference=fixed)
        after, error = self.command(driver, audio.change_playback_rate, auto)
        self.assertIsNone(error)
        self.assertEqual(after.card.pcm, (96000, 2))
        after, error = self.command(driver, audio.change_processing, "Direct", preference=auto)
        self.assertIsNone(error)
        self.assertEqual(after.card.pcm, (192000, 2))
        self.assertEqual(writer.writes[-3:], [("rate", 96000), ("quantum", 0), ("rate", 0)])

    def test_external_force_even_at_identical_rate_is_never_adopted(self):
        for key, value in (("rate", 192000), ("quantum", 256)):
            with self.subTest(key=key):
                driver, writer = self.set_up_driver(192000)
                writer.set_clock(key, value)
                _, error = self.command(driver, audio.change_processing, "SBX", preference=rates.Preference(0))
                self.assertIn(localized("imposé hors", "forced outside"), error)
                self.assertFalse(writer.writes)
                self.assertFalse(driver.commands)

    def test_external_change_between_writes_leaves_partial_clock_without_retry(self):
        driver, writer = self.set_up_driver(192000)
        writer.after_write = lambda *_: writer.set_clock("quantum", 512)
        after, error = self.command(driver, audio.change_playback_rate, rates.Preference(192000))
        self.assertIn(localized("modification concurrente", "changed concurrently"), error)
        self.assertEqual(after.session.graph_clock.forced_quantum, 512)
        self.assertEqual(writer.writes, [("quantum", 1024)])
        self.assertIsNone(writer.clock_owner)

    def test_external_aba_breaks_ownership_despite_matching_final_values(self):
        driver, writer = self.set_up_driver(192000)
        pref = rates.Preference(0)
        self.command(driver, audio.change_processing, "DSP", preference=pref)
        writer.set_clock("quantum", 512)
        writer.set_clock("quantum", 0)
        _, error = self.command(driver, audio.change_processing, "Direct", preference=pref)
        self.assertIn(localized("depuis le dernier réglage", "since the last Open Blaster adjustment"), error)
        self.assertEqual(writer.writes, [("rate", 96000)])
        self.assertIsNone(writer.clock_owner)

    def test_clock_at_192_does_not_confirm_pcm_still_at_96(self):
        driver, writer = self.set_up_driver(96000)
        writer.negotiate = False
        after, error = self.command(driver, audio.change_playback_rate, rates.Preference(192000))
        self.assertIn("Transition incomplète", error)
        self.assertEqual(after.session.node_rate, 192000)
        self.assertEqual(after.card.pcm, (96000, 2))

    def test_close_after_first_write_prevents_remaining_write(self):
        driver, writer = self.set_up_driver(192000)
        writer.after_write = lambda *_: writer.stop_admission()
        _, error = self.command(driver, audio.change_playback_rate, rates.Preference(192000))
        self.assertIn("fermée", error)
        self.assertEqual(writer.writes, [("quantum", 1024)])
        self.assertIsNone(writer.clock_owner)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_footer_alone_changes_processing_and_ignores_a_rapid_second_request(self):
        driver, writer = self.set_up_driver(192000)
        app = Gtk.Application(application_id="org.openblaster.TestRateTransitions",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        context = GLib.MainContext.default()

        def wait_until(condition):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                if condition():
                    return
                time.sleep(.005)
            self.fail("État GTK attendu non atteint.")

        with (patch.object(audio, "observe", side_effect=driver.observe),
              patch.object(audio, "set_alsa_setting", side_effect=driver.set),
              patch.object(Overview, "load_preferences", return_value={})):
            window = Overview(app, False, (1360, 930))
            self.addCleanup(window.close)
            window.audio_writer = writer
            window.present()
            window.show_page("playback")
            wait_until(lambda: window.ready_target is not None)
            window.rate_control_target = window.ready_target
            window.preferences = rates.update_card({}, audio.rate_card_key(window.snapshot.card), "rate", 0)
            window.mode_buttons["SBX"].emit("clicked")
            window.mode_buttons["Direct"].emit("clicked")
            wait_until(lambda: not window.writing and window.ready_target
                       and window.mode_buttons["SBX"].has_css_class("selected"))
            self.assertFalse(any(w.get_name() == "audio-control-processing" for w in descendants(window.grid)))
            self.assertEqual(driver.commands, [("direct", False), ("sbx_master", True)])
            window.mode_buttons["Direct"].emit("clicked")
            wait_until(lambda: not window.writing and window.mode_buttons["Direct"].has_css_class("selected"))
            self.assertEqual(audio.processing_mode(window.snapshot.card), "Direct")
            self.assertEqual(writer.writes, [("rate", 96000), ("rate", 0)])


class ZxrTransitionTest(unittest.TestCase):
    def setUp(self):
        import os
        from tempfile import TemporaryDirectory
        from test_rate_preferences import zxr
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=self.enterContext(TemporaryDirectory())))
        from types import SimpleNamespace
        self.driver = SimpleNamespace(sample=zxr("Direct"), source_rate=48000, want_direct=True)
        self.driver.sample = replace(self.driver.sample, card=replace(
            self.driver.sample.card, pcm_endpoint="pcm0p", pcm_format="S32_LE"))
        self.writer = ClockWriter(self.driver)
        token = CURRENT.set(self.writer)
        self.addCleanup(CURRENT.reset, token)
        self.enterContext(patch.object(audio, "observe", side_effect=self.observe))

    def observe(self):
        sample = self.driver.sample
        clock = self.writer.read_clock(sample.playback_target())
        return replace(sample, clock_observation=clock, clock_owner=self.writer.clock_owner,
                       rate_policy=rates.policy_for(audio.rate_card_key(sample.card)))

    def active_speakers_192(self):
        from test_rate_preferences import zxr
        sample = zxr("DSP")
        speaker = audio.Setting("2.0", ("2.0", "2.1", "5.1"), True)
        self.driver.sample = replace(sample, card=replace(sample.card, pcm=(192000, 2),
                                     pcm_started="1.1", pcm_endpoint="pcm0p", pcm_format="S32_LE",
                                     settings=sample.card.settings | {"speakers": speaker}),
                                     session=replace(sample.session, node_rate=192000, graph_rate=48000,
                                                     playback_active=True, zxr_linked_streams=(44,)))
        self.driver.source_rate = 192000
        self.writer.set_clock("quantum", 1024)
        self.writer.writes.clear()
        return self.observe()

    def test_auto_at_192_lowers_only_the_explicit_quantum_of_an_unowned_clock(self):
        for quantum in (512, 256, 128):
            with self.subTest(quantum=quantum):
                sample = self.active_speakers_192()
                preference = rates.Preference(0, quantum, True)
                consent = audio.rate_consent(sample, preference)
                self.assertEqual(consent.plan, rates.RatePlan(0, quantum))
                self.assertTrue(consent.replace_forcing)
                after, status = audio.change_playback_rate(
                    sample.playback_target(), preference, approved_plan=consent, replace_forcing=True)
                self.assertEqual(self.writer.writes, [("quantum", quantum)], status)
                self.assertEqual(after.card.pcm, (192000, 2))
                self.assertEqual(after.clock_observation[1], consent.plan)
                self.assertEqual(after.rate_policy, sample.rate_policy)
                self.assertIsNone(self.writer.clock_owner)

    def test_preparation_keeps_its_consent_across_pcm_renegotiation_and_preserves_a_third_party(self):
        for second in ("confirmed", "refused", "interleaved"):
            with self.subTest(second=second):
                sample = self.active_speakers_192()
                preference = rates.Preference(quantum=256)
                consent = audio.rate_consent(sample, preference, prepare_speaker_layout=True)
                self.assertEqual(consent.plan, rates.RatePlan(96000, 256))
                self.assertTrue(consent.replace_forcing)
                write = self.writer.write_clock

                def send(target, expected, key, value, *, validate):
                    if key == "quantum" and second == "refused":
                        raise WriteRefused("quantum refusé")
                    return write(target, expected, key, value, validate=validate)

                def interleave(key, _value):
                    if second == "interleaved" and key == "rate":
                        self.writer.set_clock("quantum", 512)

                self.writer.after_write = interleave
                with patch.object(self.writer, "write_clock", side_effect=send):
                    after, status = audio.change_playback_rate(
                        sample.playback_target(), preference, approved_plan=consent, replace_forcing=True)
                self.assertEqual(after.card.pcm, (96000, 2))
                self.assertEqual(after.card.settings["speakers"].value, "2.0")
                self.assertEqual(after.rate_policy, sample.rate_policy)
                self.assertIsNone(self.writer.clock_owner)
                if second == "confirmed":
                    self.assertEqual(self.writer.writes, [("rate", 96000), ("quantum", 256)], status)
                    self.assertEqual(after.clock_observation[1], consent.plan)
                else:
                    self.assertEqual(self.writer.writes, [("rate", 96000)])
                    self.assertIn(localized("état partiel", "partially applied"), status)
                    self.assertEqual(after.clock_observation[1],
                                     rates.RatePlan(96000, 512 if second == "interleaved" else 1024))

    def test_preparation_reports_unavailable_rate_or_clock_and_accepts_released_pcm(self):
        sample = self.active_speakers_192()
        session = sample.session
        missing_rate = replace(sample, session=replace(session, graph_clock=replace(
            session.graph_clock, allowed_rates=(192000,))))
        self.assertIn("96 kHz", audio.zxr_speaker_layout_preparation(missing_rate, 0)[1])
        self.assertIn("confirm", audio.zxr_speaker_layout_preparation(replace(sample, clock_observation=None), 0)[1])
        previous = rates.Preference(quantum=0)
        consent = audio.rate_consent(sample, previous, prepare_speaker_layout=True)
        self.writer.negotiate = False

        def pcm_stops(_key, _value):
            fresh = self.driver.sample
            self.driver.sample = replace(fresh, card=replace(fresh.card, pcm=None, pcm_released=True),
                                         session=replace(fresh.session, playback_active=False, node_rate=None))

        self.writer.after_write = pcm_stops
        after, status = audio.change_playback_rate(sample.playback_target(), previous, approved_plan=consent,
                                                    replace_forcing=True)
        self.assertEqual(status, audio.RATE_AWAITING_PCM)
        self.assertEqual(self.writer.writes, [("rate", 96000)])
        self.assertTrue(after.card.pcm_released)
        self.assertEqual(after.clock_observation[1], rates.RatePlan(96000, 1024))

    def test_auto_keeps_surround_below_192_and_fixed_192_returns_with_stereo(self):
        sample = self.active_speakers_192()
        preference = rates.Preference(0, 512, True)
        graph = replace(sample.session.graph_clock, forced_rate=96000)
        for layout, expected in (("2.1", 96000), ("5.1", 96000), ("2.0", 192000)):
            with self.subTest(layout=layout):
                card = replace(sample.card, pcm=(96000, 2), settings=sample.card.settings | {
                    "speakers": replace(sample.card.settings["speakers"], value=layout),
                })
                after = replace(sample, card=card, session=replace(sample.session, node_rate=96000, graph_clock=graph),
                                clock_observation=(9, rates.RatePlan(96000, 1024)))
                if layout != "2.0":
                    self.assertEqual(audio.rate_consent(after, preference).plan, rates.RatePlan(96000, 512))
                self.assertEqual(audio.rate_consent(after, replace(preference, rate=192000)).plan,
                                 rates.RatePlan(expected, 512))

    def test_unowned_force_needs_one_time_confirmation(self):
        from test_rate_preferences import zxr
        pref = rates.Preference(48000, 512, True)
        for mode in ("DSP", "SBX"):
            sample = zxr(mode)
            self.driver.sample = replace(sample, card=replace(sample.card, pcm_endpoint="pcm0p", pcm_format="S32_LE"))
            self.writer.set_clock("rate", 48000)
            self.writer.set_clock("quantum", 256)
            self.writer.writes.clear()
            s = self.observe()
            consent = audio.rate_consent(s, pref)
            self.assertEqual(consent.plan, rates.RatePlan(48000, 512))
            self.assertIsNone(audio.startup_rate_plan(s, pref))
            self.apply(pref)
            self.assertFalse(self.writer.writes)
            after, message = audio.change_playback_rate(s.playback_target(), pref, approved_plan=consent,
                                                        replace_forcing=True)
            self.assertEqual(self.writer.writes, [("quantum", 512)], message)
            self.assertIsNone(self.writer.clock_owner)
            self.assertEqual(after.rate_policy, s.rate_policy)
            self.assertIsNone(audio.rate_consent(after, pref).plan)

    def test_unowned_force_rejects_recycled_revision_and_interleaved_change(self):
        from test_rate_preferences import zxr
        sample = zxr()
        self.driver.sample = replace(sample, card=replace(sample.card, pcm_endpoint="pcm0p", pcm_format="S32_LE"))
        self.writer.set_clock("quantum", 256)
        s = self.observe()
        pref = rates.Preference(48000, 512, True)
        target = s.playback_target()
        consent = audio.rate_consent(s, pref)
        self.assertTrue(consent.replace_forcing)
        self.assertIsNone(audio.rate_consent(s, rates.Preference(48000, 0, True)).plan)
        self.writer.set_clock("quantum", 128)
        self.writer.set_clock("quantum", 256)
        audio.change_playback_rate(target, pref, approved_plan=consent, replace_forcing=True)
        self.assertFalse(self.writer.writes)
        consent = audio.rate_consent(self.observe(), pref)
        self.writer.after_write = lambda *_: self.writer.set_clock("rate", 44100)
        after, message = audio.change_playback_rate(target, pref, approved_plan=consent, replace_forcing=True)
        self.assertEqual(self.writer.writes, [("quantum", 512)])
        self.assertIn(localized("concurrente", "concurrently"), message)
        self.assertEqual(after.session.graph_clock.forced_rate, 44100)
        self.assertIsNone(self.writer.clock_owner)
        self.assertEqual(after.rate_policy, s.rate_policy)

    def test_confirmed_zxr_direct_uses_output_select(self):
        sample = self.observe()
        pref = rates.Preference(192000, 128, True)
        consent = audio.rate_consent(sample, pref)
        _, message = audio.change_playback_rate(sample.playback_target(), pref, approved_plan=consent)
        self.assertEqual(self.writer.writes, [("quantum", 128), ("rate", 192000)], message)
        self.assertIsNone(message)

    def apply(self, pref, **kwargs):
        sample = self.observe()
        return audio.change_playback_rate(sample.playback_target(), pref,
                                          approved_plan=audio.rate_consent(sample, pref), **kwargs)

    def test_persistent_rate_restart_and_revoke(self):
        pref = rates.Preference(192000, 128, True)
        self.apply(pref)
        self.assertEqual(self.observe().rate_policy.preference, pref)
        self.assertIsNone(audio.startup_rate_plan(self.observe(), pref))
        self.writer.clock_owner = None
        self.writer.set_clock("rate", 0)
        self.writer.set_clock("quantum", 0)
        self.driver.sample = replace(self.driver.sample, generation=8)
        fresh = self.observe()
        self.assertEqual(audio.startup_rate_plan(fresh, pref), rates.RatePlan(192000, 128))
        self.assertIsNone(audio.startup_rate_plan(fresh, replace(pref, quantum=256)))
        self.assertIsNone(audio.startup_rate_plan(replace(fresh, card=replace(fresh.card, pci="0000:03:00.0")), pref))
        self.apply(pref, restoring=True)
        self.assertEqual(self.writer.writes[-2:], [("quantum", 128), ("rate", 192000)])
        self.apply(rates.Preference())
        self.assertEqual(self.writer.writes[-2:], [("rate", 0), ("quantum", 0)])
        self.assertIsNone(self.observe().rate_policy.preference.rate)

    def test_external_write_undo_then_revoke_only_removes_authorization(self):
        self.apply(rates.Preference(96000, 256, True))
        self.writer.set_clock("quantum", 512)
        self.writer.set_clock("quantum", 256)
        self.apply(rates.Preference())
        self.assertEqual(self.writer.writes, [("quantum", 256), ("rate", 96000)])
        self.assertIsNone(self.observe().rate_policy.preference.rate)

    def test_no_new_grant_on_first_or_second_write_failure(self):
        write = self.writer.write_clock
        for rejected in ("quantum", "rate"):
            def fail(target, expected, key, value, **kw):
                if key == rejected:
                    raise WriteRefused("refus injecté")
                return write(target, expected, key, value, **kw)
            with self.subTest(key=rejected), patch.object(self.writer, "write_clock", side_effect=fail):
                _, message = self.apply(rates.Preference(192000, 64, True))
                self.assertIn("refus injecté", message)
                self.assertIsNone(self.observe().rate_policy.preference.rate)
        self.assertIsNotNone(self.writer.clock_owner)
        self.apply(rates.Preference())
        self.assertEqual(self.writer.writes, [("quantum", 64), ("quantum", 0)])

    def test_route_or_serial_change_cancels_confirmation_and_second_write(self):
        pref = rates.Preference(192000, 64, True)
        original = self.observe()
        def reroute(**changes):
            route = replace(original.session.playback_route, **changes)
            session = replace(self.driver.sample.session, playback_route=route)
            self.driver.sample = replace(self.driver.sample, session=session)
        for changes in (dict(serial=111), dict(profile=6)):
            reroute(**changes)
            _, error = audio.change_playback_rate(original.playback_target(), pref,
                                                   approved_plan=audio.rate_consent(original, pref))
            self.assertTrue(error)
            self.assertFalse(self.writer.writes)
        reroute()
        self.writer.after_write = lambda *_: reroute(serial=222)
        self.apply(pref)
        self.assertEqual(self.writer.writes, [("quantum", 64)])
        self.assertIsNone(self.observe().rate_policy.preference.rate)

    def test_mode_change_requires_new_scope_and_never_uses_ae7_direct(self):
        from test_rate_preferences import zxr
        pref = rates.Preference(192000, 64, True)
        self.apply(pref)
        current = self.observe()
        self.driver.sample = zxr("DSP", generation=8)
        self.writer.clock_owner = None
        self.assertIsNone(audio.startup_rate_plan(self.observe(), pref))
        self.assertEqual(audio.rate_consent(self.observe(), pref).plan, rates.RatePlan(96000, 64))
        self.driver.sample = current
        _, reason = audio.change_processing(current.playback_target(), "DSP")
        self.assertIn("96 kHz", reason)

    def test_partial_restore_never_replaces_grant_or_retries_without_readmission(self):
        pref = rates.Preference(192000, 256, True)
        self.apply(pref)
        saved = self.observe().rate_policy
        self.writer.clock_owner = None
        self.writer.set_clock("rate", 0)
        self.writer.set_clock("quantum", 0)
        self.driver.sample = replace(self.driver.sample, generation=8)
        write = self.writer.write_clock

        def fail(target, expected, key, value, **kw):
            if key == "rate":
                raise WriteRefused("interruption")
            return write(target, expected, key, value, **kw)

        with patch.object(self.writer, "write_clock", side_effect=fail):
            _, message = self.apply(pref, restoring=True)
        self.assertIn("interruption", message)
        self.assertEqual(self.observe().rate_policy, saved)
        self.assertIsNone(audio.startup_rate_plan(self.observe(), pref))
        self.apply(rates.Preference())
        self.assertEqual(self.writer.writes[-1], ("quantum", 0))

    def test_controlled_mode_transition_keeps_clock_ownership_on_same_route(self):
        pref = rates.Preference(96000, 256, True)
        self.apply(pref)
        sample = self.observe()
        # Output Select changes the availability of the master fader only.
        new_card = replace(sample.card, master_writable=False, switch_writable=False)
        old_card = replace(sample.card, settings=dict(sample.card.settings,
                           output=replace(sample.card.settings["output"], value="Speakers")))
        processed = replace(sample, card=old_card)
        direct = replace(sample, card=new_card)
        owner = rates.ClockOwnership(processed.playback_target(), sample.clock_observation)
        self.assertIsNotNone(rates.confirmed_owner(owner, direct.playback_target(), sample.clock_observation,
                                                    sample.session.graph_clock))

    def test_auto_direct_uses_the_recommended_quantum_only_when_automatic(self):
        sample = self.observe()
        high = replace(sample, card=replace(sample.card, pcm=(192000, 2), pcm_started="1.2"),
                       session=replace(sample.session, node_rate=192000, playback_active=True, zxr_linked_streams=(44,)))
        for quantum in (0, 64, 128, 512, 2048):
            pref = rates.Preference(0, quantum, True)
            self.assertEqual(audio.rate_consent(high, pref).plan, rates.RatePlan(0, quantum or 1024))

    def test_processed_auto_recalculates_quantum_on_the_first_192_khz_readback(self):
        from test_rate_preferences import zxr
        sample = zxr("SBX")
        speaker = audio.Setting("2.0", ("2.0", "2.1", "5.1"), True)
        card = replace(sample.card, settings=sample.card.settings | {"speakers": speaker},
                       pcm_endpoint="pcm0p", pcm_format="S32_LE")
        self.driver.sample = replace(sample, card=card)
        before = self.observe()
        preference = rates.Preference(0, 0, True)
        early = audio.rate_consent(before, preference)
        self.assertEqual(early.plan, rates.RatePlan(0, 0))
        self.driver.sample = replace(before, card=replace(card, pcm=(192000, 2), pcm_started="1.2"),
                                     session=replace(before.session, node_rate=192000, playback_active=True,
                                                     zxr_linked_streams=(44,)))
        high = self.observe()
        self.assertEqual(audio.rate_consent(high, preference).plan, rates.RatePlan(0, 1024))
        self.assertEqual(audio.playback_rate_plan(high, rates.Preference(192000, 64)), rates.RatePlan(192000, 64))
        audio.change_playback_rate(high.playback_target(), preference, approved_plan=early)
        self.assertFalse(self.writer.writes)
        after, message = self.apply(preference)
        self.assertIsNone(message)
        self.assertEqual(self.writer.writes, [("quantum", 1024)])
        self.assertEqual(after.card.pcm, (192000, 2))

    def test_fixed_downshift_preserves_the_buffer_until_the_pcm_confirms_the_lower_rate(self):
        from test_rate_preferences import zxr
        sample = zxr("DSP")
        speaker = audio.Setting("2.0", ("2.0", "2.1", "5.1"), True)
        self.driver.sample = replace(sample, card=replace(
            sample.card, settings=sample.card.settings | {"speakers": speaker},
            pcm_endpoint="pcm0p", pcm_format="S32_LE"))
        self.apply(rates.Preference(192000, 0, True))
        self.assertEqual(self.writer.writes, [("quantum", 1024), ("rate", 192000)])
        self.writer.writes.clear()
        self.writer.negotiate = False
        with patch.object(audio.time, "monotonic", side_effect=[0, 5]):
            after, message = self.apply(rates.Preference(96000, 64, True))
        self.assertIsNotNone(message)
        self.assertEqual(self.writer.writes, [("rate", 96000)])
        self.assertEqual(after.card.pcm, (192000, 2))
        self.assertEqual(after.session.graph_clock.forced_quantum, 1024)
        self.assertIsNone(audio.playback_rate_plan(after, rates.Preference(96000, 64)))  # PCM and node still disagree.
        # ALSA now confirms the lower rate without another clock write.
        self.driver.sample = replace(self.driver.sample, card=replace(
            self.driver.sample.card, pcm=(96000, 2), pcm_started="1.3"))
        confirmed, message = self.apply(rates.Preference(96000, 64, True))
        self.assertIsNone(message)
        self.assertEqual(self.writer.writes, [("rate", 96000), ("quantum", 64)])
        self.assertEqual(confirmed.session.graph_clock.forced_quantum, 64)

    def test_downshift_from_auto_reads_back_the_pcm_before_forcing_a_small_quantum(self):
        from test_rate_preferences import zxr
        sample = zxr("DSP")
        speaker = audio.Setting("2.0", ("2.0", "2.1"), True)
        self.driver.sample = replace(sample, card=replace(
            sample.card, settings=sample.card.settings | {"speakers": speaker}, pcm=(192000, 2),
            pcm_endpoint="pcm0p", pcm_format="S32_LE", pcm_started="1.2"),
            session=replace(sample.session, node_rate=192000, playback_active=True, zxr_linked_streams=(44,)))
        after, message = self.apply(rates.Preference(96000, 64, True))
        self.assertIsNone(message)
        self.assertEqual(self.writer.writes, [("rate", 96000), ("quantum", 64)])
        self.assertEqual(after.card.pcm, (96000, 2))

    def test_no_authorization_on_unconfirmed_active_pcm(self):
        sample = self.driver.sample
        self.driver.sample = replace(sample, card=replace(sample.card, pcm=(48000, 2), pcm_started="1.2"),
                                     session=replace(sample.session, node_rate=48000, playback_active=True,
                                                     zxr_linked_streams=(44,)))
        self.writer.negotiate = False
        with patch.object(audio.time, "monotonic", side_effect=[1, 10]):
            _, message = self.apply(rates.Preference(96000, 0, True))
        self.assertIn(audio.RATE_PCM_INCOMPLETE, message)
        self.assertIsNone(self.observe().rate_policy.preference.rate)

    def test_external_change_during_final_readback_never_arms_startup(self):
        def replace_rate(key, value):
            if key == "rate":
                self.writer.set_clock("rate", 48000)
                self.writer.set_clock("rate", value)
        self.writer.after_write = replace_rate
        _, message = self.apply(rates.Preference(96000, 128, True))
        self.assertTrue(message)
        self.assertIsNone(self.writer.clock_owner)
        self.assertIsNone(self.observe().rate_policy.preference.rate)

    def test_dropin_or_preferences_failure_keeps_identifiable_clock_releasable(self):
        for failure in ("fragment", "preferences"):
            original = rates.publish

            def refuse(path, text, *, create=False):
                if create == (failure == "fragment"):
                    raise OSError("stockage refusé")
                original(path, text, create=create)

            with self.subTest(failure=failure), patch.object(rates, "publish", side_effect=refuse):
                _, message = self.apply(rates.Preference(96000, 128, True))
                self.assertIn("stockage refusé", message)
                self.assertFalse(rates.config_paths()[1].exists())
                self.assertIsNone(self.observe().rate_policy.preference.rate)
            self.apply(rates.Preference())
            self.assertEqual(self.observe().clock_observation[1], rates.RatePlan(0, 0))

    def test_running_pcm_requires_links_and_matching_rate(self):
        sample = self.observe()
        active = replace(sample, card=replace(sample.card, pcm=(48000, 2), pcm_started="1.2"),
                         session=replace(sample.session, node_rate=48000, playback_active=True,
                                         zxr_linked_streams=(44,)))
        pref = rates.Preference(96000, 128, True)
        self.assertEqual(audio.rate_consent(active, pref).plan, rates.RatePlan(96000, 128))
        for changes in (dict(playback_active=False), dict(node_rate=96000), dict(zxr_linked_streams=())):
            with self.subTest(changes=changes):
                lost = replace(active, session=replace(active.session, **changes))
                self.assertIsNone(audio.rate_consent(lost, pref).plan)

    def test_no_write_when_speaker_or_mode_changed_between_keys(self):
        start = self.observe()
        def change_mode(*_):
            current = self.driver.sample
            settings = dict(current.card.settings, output=replace(current.card.settings["output"], value="Speakers"))
            self.driver.sample = replace(current, card=replace(current.card, settings=settings))
        self.writer.after_write = change_mode
        self.apply(rates.Preference(192000, 256, True))
        self.assertEqual(self.writer.writes, [("quantum", 256)])
        self.assertEqual(self.observe().rate_policy, start.rate_policy)

    def test_revocation_disarms_startup_even_when_release_is_partial(self):
        pref = rates.Preference(192000, 128, True)
        self.apply(pref)
        write = self.writer.write_clock

        def fail(target, expected, key, value, **kw):
            if key == "quantum":
                raise WriteRefused("quantum non libéré")
            return write(target, expected, key, value, **kw)

        with patch.object(self.writer, "write_clock", side_effect=fail):
            _, message = self.apply(rates.Preference())
        self.assertIn("quantum non libéré", message)
        self.assertIsNone(self.observe().rate_policy.preference.rate)
        self.assertEqual(self.observe().clock_observation[1], rates.RatePlan(0, 128))
        self.apply(rates.Preference())
        self.assertEqual(self.observe().clock_observation[1], rates.RatePlan(0, 0))

    def test_restart_rejects_an_edited_graph_and_a_new_unsupported_route(self):
        pref = rates.Preference(96000, 256, True)
        self.apply(pref)
        self.writer.clock_owner = None
        self.writer.set_clock("rate", 0)
        self.writer.set_clock("quantum", 0)
        self.driver.sample = replace(self.driver.sample, generation=8)
        fresh = self.observe()
        self.assertTrue(audio.startup_rate_plan(fresh, pref))
        for route in (replace(fresh.session.playback_route, profile=10),
                      replace(fresh.session.playback_route, profile_confirmed=False)):
            self.assertIsNone(audio.startup_rate_plan(
                replace(fresh, session=replace(fresh.session, playback_route=route)), pref))
        conf = rates.config_paths()[1]
        conf.write_text(conf.read_text())
        self.assertIsNone(audio.startup_rate_plan(self.observe(), pref))
