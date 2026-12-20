# SPDX-License-Identifier: GPL-2.0-only
"""Rate proposals and per-card persistence with isolated PipeWire configuration."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from expected_text import localized
import audio
import rate_preferences as rates
from overview import Gdk, Gio, Gtk, Overview
from test_widget_lifetime import descendants, settle
from test_write_safety import state


def ae7(*, mode="Direct", expanded=True, channels=2, forced_rate=0, forced_quantum=0):
    snapshot = state(processing=mode)
    card, session = snapshot.card, snapshot.session
    card = replace(card, pci_id="1102:0010", subsystem_id="1102:0081",
                   dsp_rates=(44100, 48000, 88200, 96000) if expanded else (48000,),
                   settings=dict(card.settings, direct=audio.Setting(mode == "Direct", (False, True), True)))
    clock = rates.GraphClock(forced_rate, forced_quantum, (44100, 48000, 88200, 96000, 192000, 384000))
    return replace(snapshot, card=card, session=replace(session, channels=channels, graph_clock=clock))


class RatePolicyTest(unittest.TestCase):
    def test_fixed_target_returns_to_preference_after_dsp(self):
        for preferred, treated, quantum in ((44100, 44100, 0), (48000, 48000, 0),
                                             (88200, 88200, 0), (96000, 96000, 0),
                                             (192000, 96000, 1024), (384000, 96000, 2048)):
            with self.subTest(preferred=preferred):
                pref = rates.Preference(preferred)
                self.assertEqual(audio.playback_rate_plan(ae7(), pref), rates.RatePlan(preferred, quantum))
                for mode in ("DSP", "SBX"):
                    self.assertEqual(audio.playback_rate_plan(ae7(mode=mode), pref),
                                     rates.RatePlan(treated, 0))
                self.assertEqual(pref.rate, preferred)
                self.assertEqual(audio.playback_rate_plan(ae7(), pref), rates.RatePlan(preferred, quantum))

    def test_profile_and_legacy_limits(self):
        pref = rates.Preference(192000, 256)
        self.assertEqual(audio.playback_rate_plan(ae7(mode="DSP", expanded=False), pref),
                         rates.RatePlan(48000, 256))
        self.assertEqual(audio.playback_rate_plan(ae7(channels=6), pref), rates.RatePlan(96000, 256))
        self.assertEqual(rates.effective_rate(44100, (48000, 96000)), 48000)
        self.assertEqual(rates.quantum_for(192000, 2048), 2048)
        self.assertEqual(rates.quantum_for(176400), 1024)

    def test_auto_and_absence_are_distinct_and_never_request_a_rate_on_switch(self):
        self.assertIsNone(audio.playback_rate_plan(ae7(), rates.Preference()))
        self.assertEqual(audio.playback_rate_plan(ae7(), rates.Preference(0)), rates.RatePlan(0, 0))
        pending = ae7(forced_rate=192000)
        pending = replace(pending, card=replace(pending.card, pcm=(192000, 2),
                          settings=dict(pending.card.settings, direct=audio.Setting(False, (False, True), True))))
        with patch.object(audio, "command") as command:
            self.assertEqual(audio.playback_rate_plan(pending, rates.Preference(0)), rates.RatePlan(0, 0))
            self.assertEqual(audio.pending_dsp_rate_plan(pending, rates.Preference(0)), rates.RatePlan(96000, 0))
        command.assert_not_called()

    def test_pending_dsp_suggests_a_frequency_already_allowed_by_pipewire(self):
        snapshot = ae7(forced_rate=192000)
        card = replace(snapshot.card, pcm=(192000, 2), settings=dict(
            snapshot.card.settings, direct=audio.Setting(False, (False, True), True)))
        session = replace(snapshot.session, graph_clock=rates.GraphClock(192000, 1024, (44100, 48000, 192000)))
        snapshot = replace(snapshot, card=card, session=session)
        for preference in (rates.Preference(), rates.Preference(0), rates.Preference(192000)):
            with self.subTest(preference=preference):
                self.assertEqual(audio.pending_dsp_rate_plan(snapshot, preference), rates.RatePlan(48000, 0))

    def test_startup_is_opt_in_and_respects_the_external_clock(self):
        self.assertIsNone(audio.startup_rate_plan(ae7(), rates.Preference(192000)))
        pref = rates.Preference(192000, restore_at_start=True)
        self.assertEqual(audio.startup_rate_plan(ae7(), pref), rates.RatePlan(192000, 1024))
        self.assertIsNone(audio.startup_rate_plan(ae7(forced_rate=96000), pref))
        self.assertIsNone(audio.startup_rate_plan(ae7(forced_quantum=512), pref))
        self.assertIsNone(audio.startup_rate_plan(ae7(), rates.Preference(0, restore_at_start=True)))

    def test_no_proposal_for_unconfirmed_target_or_unsupported_graph_rate(self):
        snapshot = ae7()
        pref = rates.Preference(192000)
        self.assertIsNone(audio.playback_rate_plan(replace(snapshot, generation=None), pref))
        self.assertIsNone(audio.playback_rate_plan(replace(snapshot, session=None), pref))
        session = replace(snapshot.session, graph_clock=rates.GraphClock(0, 0, (44100, 48000)))
        self.assertIsNone(audio.playback_rate_plan(replace(snapshot, session=session), pref))

    def test_preferences_are_independent_of_alsa_index_and_preserve_other_settings(self):
        card = ae7().card
        key = audio.rate_card_key(card)
        self.assertEqual(key, audio.rate_card_key(replace(card, alsa="AE7_1")))
        second = audio.rate_card_key(replace(card, pci="0000:03:00.0"))
        data = {"startup": "last", "sbx_profiles": {"custom": {}}}
        data = rates.update_card(data, key, "rate", 192000)
        data = rates.update_card(data, second, "rate", 0)
        data = rates.update_card(data, key, "quantum", 256)
        self.assertEqual(rates.for_card(data, key), rates.Preference(192000, 256))
        self.assertEqual(rates.for_card(data, second), rates.Preference(0))
        self.assertEqual(data["startup"], "last")
        self.assertEqual(data["sbx_profiles"], {"custom": {}})

    def test_graph_clock_requires_explicit_force_values(self):
        readings = {"clock.force-rate": 0, "clock.force-quantum": 1024,
                    "clock.allowed-rates": "[ 44100, 48000, 192000 ]",
                    "clock.max-quantum": 2048}
        self.assertEqual(rates.graph_clock(readings),
                         rates.GraphClock(0, 1024, (44100, 48000, 192000), maximum_quantum=2048))
        del readings["clock.force-rate"]
        self.assertIsNone(rates.graph_clock(readings))


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class RatePreferenceGtkTest(unittest.TestCase):
    def test_playback_stores_auto_and_previews_only_the_current_target(self):
        app = Gtk.Application(application_id="org.openblaster.TestRatePreferences",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with TemporaryDirectory() as directory:
            window.preferences_file = Path(directory) / "preferences.json"
            window.preferences_writable = True
            snapshot = ae7(forced_rate=192000, forced_quantum=1024)
            window.present()
            window.show_page("playback")
            window.render(snapshot, force=True)
            window.ready_target = snapshot.playback_target()
            key = audio.rate_card_key(snapshot.card)
            window.remember_rate_preference(key, "rate", 192000)
            auto = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-rate-auto")
            self.assertFalse(auto.has_css_class("selected"))
            with (patch.object(audio, "command") as command, patch.object(audio, "write_route") as writer,
                  patch.object(window, "show_rate_plan") as show):
                auto.emit("clicked")
                settle()
                self.assertEqual(window.rate_preference(snapshot).rate, 0)
                self.assertIn('"rate": 0', window.preferences_file.read_text())
                # The graph changed between the preference gesture and preview.
                new_snapshot = ae7(forced_rate=96000, forced_quantum=256)
                window.render(new_snapshot, force=True)
                window.preview_rate_plan(None)
                self.assertEqual(show.call_args.args[:2], (new_snapshot, rates.RatePlan(0, 0)))
                show.reset_mock()
                # A Core reconnection invalidates the previously ready target.
                window.render(replace(new_snapshot, generation=8), force=True)
                window.preview_rate_plan(None)
                show.assert_not_called()
                fixed = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-rate-fixe")
                fixed.emit("clicked")
                self.assertEqual(window.rate_preference(snapshot).rate, 192000)
                command.assert_not_called()
                writer.assert_not_called()

    def test_settings_is_opt_in_and_graph_changes_close_the_preview(self):
        app = Gtk.Application(application_id="org.openblaster.TestRateStartup",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        with TemporaryDirectory() as directory:
            window.preferences_file = Path(directory) / "preferences.json"
            window.preferences_writable = True
            snapshot = ae7()
            window.present()
            window.show_page("settings")
            window.render(snapshot, force=True)
            startup = next(w for w in descendants(window.grid)
                           if w.get_name() == "audio-control-rate-restore_at_start")
            self.assertFalse(startup.get_active())
            with patch.object(window, "save_preference", return_value=False):
                startup.set_active(True)
                startup = next(w for w in descendants(window.grid)
                               if w.get_name() == "audio-control-rate-restore_at_start")
                self.assertFalse(startup.get_active())
            startup.set_active(True)
            preference = window.rate_preference(snapshot)
            self.assertTrue(preference.restore_at_start)
            self.assertIsNone(window.write_message)
            self.assertIsNone(preference.rate)
            key = audio.rate_card_key(snapshot.card)
            window.remember_rate_preference(key, "rate", 192000)
            plan = audio.startup_rate_plan(snapshot, window.rate_preference(snapshot))
            self.assertEqual(plan, rates.RatePlan(192000, 1024))
            window.show_rate_plan(snapshot, plan, "Aperçu de test")
            token = window.rate_preview[1]
            self.assertFalse(token.is_cancelled())
            # The forced rate and quantum did not change; the permitted list did.
            clock = replace(snapshot.session.graph_clock, allowed_rates=(44100, 48000))
            window.render(replace(snapshot, session=replace(snapshot.session, graph_clock=clock)), force=True)
            settle()
            self.assertTrue(token.is_cancelled())
            self.assertIsNone(window.rate_preview)

    def test_dsp_pending_remains_visible_when_only_auto_can_be_prepared(self):
        app = Gtk.Application(application_id="org.openblaster.TestPendingDsp",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        sample = ae7(forced_rate=192000, forced_quantum=1024)
        card = replace(sample.card, pcm=(192000, 2), settings=dict(
            sample.card.settings, direct=audio.Setting(False, (False, True), True)))
        clock = replace(sample.session.graph_clock, allowed_rates=(192000,))
        snapshot = replace(sample, card=card, session=replace(sample.session, graph_clock=clock))
        window.preferences = rates.update_card({}, audio.rate_card_key(card), "rate", 0)
        self.assertEqual(window.rate_plan_for_preview(snapshot), rates.RatePlan(0, 0))
        self.assertIn(localized("DSP en attente", "DSP waiting"), window.rate_summary(snapshot))
        context = window.rate_preview_context(snapshot)
        self.assertNotEqual(context, window.rate_preview_context(
            replace(snapshot, card=replace(card, pcm_confirmed=False))))




def zxr(mode="DSP", generation=7, clock=None):
    base = ae7()
    route = replace(base.session.playback_route, name="creative-zxr-output;output-speaker")
    settings = {
        "output": audio.Setting("Direct Stereo" if mode == "Direct" else "Speakers",
                                ("Headphones", "Speakers", "Direct Stereo"), True),
        "direct_output": audio.Setting("Speakers", ("Headphones", "Speakers"), True),
        "sbx_master": audio.Setting(mode == "SBX", (False, True), True),
    }
    card = replace(base.card, key="zxr", name="ZxR", alsa="ZxR", pci_id="1102:0012", subsystem_id="1102:0010",
                   module="snd_hda_codec_creative_ae9", driver="0.14.1-zxr", module_srcversion="ABC",
                   requested_output="Enceintes", settings=settings, pcm=None, processing=None)
    session = replace(base.session, default_sink="ZxR", analog_sink="ZxR", default_output="analogique",
                      analog_node=route.node_id, playback_route=route, playback_active=False, node_rate=None,
                      graph_clock=clock or rates.GraphClock(0, 0, (44100, 48000, 88200, 96000, 192000), 32, 2048))
    return replace(base, card=card, session=session, generation=generation,
                   clock_observation=(8, rates.RatePlan(0, 0)))


class ZxrPolicyTest(unittest.TestCase):
    def test_explicit_quantum_at_192_khz_is_exact_in_automatic_and_fixed_modes(self):
        sample = zxr("Direct")
        sample = replace(sample, card=replace(sample.card, pcm=(192000, 2), pcm_endpoint="pcm0p",
                                              pcm_started="1.2", pcm_format="S32_LE"),
                         session=replace(sample.session, node_rate=192000, playback_active=True,
                                         zxr_linked_streams=(44,)))
        for rate in (0, 192000):
            for quantum in (128, 256, 512):
                with self.subTest(rate=rate, quantum=quantum):
                    self.assertEqual(audio.playback_rate_plan(sample, rates.Preference(rate, quantum)),
                                     rates.RatePlan(rate, quantum))
        limited = replace(sample, session=replace(sample.session, graph_clock=replace(
            sample.session.graph_clock, minimum_quantum=256, maximum_quantum=512)))
        self.assertIsNone(audio.playback_rate_plan(limited, rates.Preference(0, 128)))
        self.assertIsNone(audio.playback_rate_plan(limited, rates.Preference(192000, 1024)))

    def test_speakers_192_depends_on_the_read_back_layout_in_dsp_and_sbx(self):
        for mode in ("DSP", "SBX"):
            for layout, expected in (("2.0", rates.RatePlan(192000, 64)),
                                     ("2.1", rates.RatePlan(96000, 64)),
                                     ("5.1", rates.RatePlan(96000, 64))):
                with self.subTest(mode=mode, layout=layout):
                    s = zxr(mode)
                    speaker = audio.Setting(layout, ("2.0", "2.1", "5.1"), True)
                    s = replace(s, card=replace(s.card, settings=s.card.settings | {"speakers": speaker}))
                    self.assertEqual(s.session.channels, 2)
                    self.assertEqual(audio.playback_rate_plan(s, rates.Preference(192000, 64)), expected)
                    self.assertEqual(audio.playback_rate_plan(s, rates.Preference(48000, 64)),
                                     rates.RatePlan(48000, 64))

    def test_mode_and_graph_limits(self):
        for mode in ("DSP", "SBX", "Direct"):
            s = zxr(mode)
            self.assertEqual(audio.rate_choices(s.card), (44100, 48000, 88200, 96000, 192000))
            for rate in audio.rate_choices(s.card):
                for quantum in rates.QUANTA:
                    actual = min(rate, 96000) if mode != "Direct" else rate
                    expected = rates.RatePlan(actual, quantum or (1024 if actual == 192000 else 0))
                    self.assertEqual(audio.playback_rate_plan(s, rates.Preference(rate, quantum)), expected)
        for rate, quantum in ((384000, 0), (96000, 17), (True, 128)):
            self.assertIsNone(audio.playback_rate_plan(s, rates.Preference(rate, quantum)))
        for limit in (dict(maximum_quantum=512), dict(allowed_rates=(48000,))):
            self.assertIsNone(audio.playback_rate_plan(zxr("Direct", clock=replace(s.session.graph_clock, **limit)),
                                                       rates.Preference(192000)))
        self.assertIsNone(audio.playback_rate_plan(replace(s, card=replace(s.card, module="snd_hda_codec_ca0132")),
                                                   rates.Preference(48000)))
        self.assertIsNone(audio.playback_rate_plan(replace(s, card=replace(s.card, requested_output="Casque")),
                                                   rates.Preference(48000)))
        self.assertIsNone(audio.startup_rate_plan(s, rates.Preference(192000, 64, True)))


class PersistentRatesTest(unittest.TestCase):
    def setUp(self):
        import os
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=root))
        self.directory = Path(root) / "pipewire/pipewire.conf.d"
        self.fragment = self.directory / "90-openblaster-rates.conf"
        self.key = audio.rate_card_key(zxr().card)

    def test_fragment_survives_reload_and_external_replacement_is_never_removed(self):
        pref = rates.Preference(96000, 256, True)
        policy = rates.policy_for(self.key)
        rates.commit_policy(policy, pref, "scope")
        saved = rates.policy_for(self.key)
        self.assertEqual(saved.preference, pref)
        self.assertEqual(saved.allowed, rates.ZXR_DIRECT)
        self.assertTrue(saved.owned)
        self.assertNotIn("force-", self.fragment.read_text())
        self.assertIsNone(rates.policy_for(self.key + "-other").preference.rate)
        self.fragment.write_text(self.fragment.read_text())
        changed = rates.policy_for(self.key)
        self.assertFalse(changed.owned)
        with self.assertRaises(OSError):
            rates.commit_policy(saved, rates.Preference(), "")
        rates.commit_policy(changed, rates.Preference(), "")
        self.assertTrue(self.fragment.exists())
        self.assertIsNone(rates.policy_for(self.key).preference.rate)

    def test_sbc_precedence_no_duplicate_and_no_takeover(self):
        self.directory.mkdir(parents=True)
        sbc = self.directory / "90-sbae9-sbc-rates.conf"
        body = "context.properties = { default.clock.allowed-rates = [ 48000 96000 192000 384000 ] }\n"
        sbc.write_text(body)
        policy = rates.policy_for(self.key)
        self.assertEqual(policy.allowed, (48000, 96000, 192000, 384000))
        rates.commit_policy(policy, rates.Preference(96000, 512, True), "scope")
        saved = rates.policy_for(self.key)
        self.assertFalse(self.fragment.exists())
        later = self.directory / "95-other.conf"
        later.write_text("context.properties = { default.clock.allowed-rates = [ 48000 ] }\n")
        self.assertEqual(rates.policy_for(self.key).allowed, (48000,))
        with self.assertRaises(OSError):
            rates.commit_policy(saved, rates.Preference(48000, 0, True), "other")
        self.assertEqual(sbc.read_text(), body)

    def test_failed_grant_does_not_leave_a_fragment(self):
        with patch.object(Path, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                rates.commit_policy(rates.policy_for(self.key), rates.Preference(48000, 256, True), "scope")
        self.assertFalse(self.fragment.exists())

    def test_foreign_edit_to_saved_quantum_invalidates_authorization(self):
        import json
        rates.commit_policy(rates.policy_for(self.key), rates.Preference(96000, 128, True), "scope")
        path, _ = rates.config_paths()
        saved = json.loads(path.read_text())
        saved["rate_preferences"][self.key]["quantum"] = 512
        path.write_text(json.dumps(saved))
        self.assertFalse(rates.policy_for(self.key).scope)

    def test_unowned_fragment_is_preserved(self):
        self.directory.mkdir(parents=True)
        self.fragment.write_text("context.properties = { default.clock.allowed-rates = [ 48000 ] }")
        policy = rates.policy_for(self.key)
        self.assertTrue(policy.conflict)
        with self.assertRaises(OSError):
            rates.commit_policy(policy, rates.Preference(48000, 0, True), "scope")
        self.assertTrue(self.fragment.exists())

    def test_unknown_preferences_are_preserved_across_failures(self):
        import json
        grant, _ = rates.config_paths()
        grant.parent.mkdir(parents=True)
        grant.write_text(json.dumps({"rate_preferences": "invalid"}))
        with self.assertRaises(ValueError):
            rates.policy_for(self.key)
        self.assertFalse(self.fragment.exists())
        self.assertIn("invalid", grant.read_text())

    def test_unchanged_observations_do_not_relaunch_pw_config(self):
        import subprocess
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            first = rates.policy_for(self.key)
            self.assertEqual(first, rates.policy_for(self.key))
            self.assertEqual(run.call_count, 1)
            self.directory.mkdir(parents=True)
            file = self.directory / "90-sbae9-sbc-rates.conf"
            file.write_text("context.properties = { default.clock.allowed-rates = [ 48000 ] }")
            self.assertEqual(rates.policy_for(self.key).allowed, (48000,))
            file.write_text("context.properties = { default.clock.allowed-rates = [ 96000 ] }")
            self.assertEqual(rates.policy_for(self.key).allowed, (96000,))


    def test_failed_fragment_removal_can_be_retried_without_rearming_startup(self):
        rates.commit_policy(rates.policy_for(self.key), rates.Preference(96000, 256, True), "scope")
        original = Path.unlink

        def fail(path, **kw):
            if path == self.fragment:
                raise PermissionError("suppression refusée")
            return original(path, **kw)

        with patch.object(Path, "unlink", fail), self.assertRaises(PermissionError):
            rates.commit_policy(rates.policy_for(self.key), rates.Preference(), "")
        pending = rates.policy_for(self.key)
        self.assertIsNone(pending.preference.rate)
        self.assertTrue(pending.owned)
        rates.commit_policy(pending, rates.Preference(), "")
        self.assertFalse(self.fragment.exists())


if __name__ == "__main__":
    unittest.main()
