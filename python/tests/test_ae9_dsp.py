# SPDX-License-Identifier: GPL-2.0-only
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import audio
import sbx_profiles
import test_ae9_outputs as outputs
from cards import ae9


def sample(master=True, scout=False):
    case = outputs.Ae9OutputsTest()
    case.setUp()
    try:
        snap = case.format_sample()
    finally:
        case.doCleanups()
    settings = dict(snap.card.settings)
    for key in (*audio.SBX_CONTROLS, *audio.EQ_CONTROLS):
        name, kind = ae9.PLAYBACK_CONTROLS[key]
        options = list(sbx_profiles.HW_EQ_PRESETS) if key == "eq_preset" else ["Normal", "Loud", "Night"]
        control = audio.mixer.Control(301, name, kind, items=options, min=0, max=24 if key in audio.EQ_GAINS else 100)
        control.inactive = not master and key.startswith("sbx_") and key != "sbx_master"
        value = {"sbx_master": master, "sbx_scout": scout, "eq_switch": True,
                 "eq_preset": "Flat", "sbx_smart_mode": "Normal"}.get(key)
        if value is None:
            value = 12 if key in audio.EQ_GAINS else 50 if key.endswith("_level") else False
        settings[key] = ae9.mixer_readback(key, control, value)
    return replace(snap, card=replace(snap.card, processing=None, settings=settings))


def changed(snap, **changes):
    settings = dict(snap.card.settings)
    for key, value in changes.items():
        settings[key] = replace(settings[key], value=value)
    return replace(snap, card=replace(snap.card, settings=settings))


class DspTest(TestCase):
    def test_incompatible_open_pcm_reports_waiting_without_clock_plan(self):
        for master in (False, True):
            with self.subTest(master=master):
                snap = sample(master)
                pending = replace(snap, card=replace(
                    snap.card, pcm=(44100, 2), pcm_endpoint="pcm0p"))
                self.assertIsNone(audio.processing_mode(pending.card))
                self.assertEqual(audio.dsp_waiting_rate(pending.card), 44100)
                self.assertIsNone(audio.pending_dsp_rate_plan(
                    pending, audio.rates.Preference(48000)))
                for card in (
                    replace(pending.card, pcm=(48000, 2)),
                    replace(pending.card, pcm=(96000, 2)),
                    replace(pending.card, pcm=None),
                    replace(pending.card, pcm_confirmed=False),
                    replace(pending.card, pcm_endpoint="pcm4p"),
                    changed(pending, direct=True).card,
                ):
                    self.assertIsNone(audio.dsp_waiting_rate(card))

    def test_equalizer_alone_idle_and_direct(self):
        snap = sample(False)
        self.assertEqual(audio.choices_for(snap, "eq_31Hz"), tuple(range(-12, 13)))
        self.assertEqual(audio.choices_for(snap, "sbx_master"), (False, True))
        self.assertFalse(audio.choices_for(snap, "sbx_scout"))
        self.assertFalse(audio.choices_for(changed(snap, direct=True), "eq_switch"))

    def test_footer_modes_preserve_equalizer_and_check_master_after_direct(self):
        before = sample(False)
        target = before.playback_target()
        self.assertEqual(audio.processing_choices(before), ("DSP", "SBX", "Direct"))
        ambiguous = replace(before, session=replace(before.session, ae9_defaults=(("analog", "other"), ("mic",), ("mic",))))
        self.assertEqual(audio.processing_choices(ambiguous), ())
        enabled = changed(before, sbx_master=True)
        for initial, mode, result in ((before, "SBX", enabled), (enabled, "DSP", before)):
            with self.subTest(mode=mode), patch.object(audio, "observe", return_value=initial), \
                    patch.object(audio, "change_ae9_scalar", return_value=(result, None)) as write:
                basis = audio.ae9_processing_basis(initial, mode)
                self.assertEqual(audio.change_processing(target, mode, mint_expected=basis), (result, None))
                write.assert_called_once_with(initial, target, "sbx_master", mode == "SBX",
                                              audio.ae9_switch_basis(initial))
                self.assertTrue(result.card.settings["eq_switch"].value)
        direct = changed(before, direct=True)
        with patch.object(audio, "observe", return_value=direct), \
                patch.object(audio, "change_ae9_scalar", side_effect=[(before, None), (enabled, None)]) as write:
            result = audio.change_processing(target, "SBX", mint_expected=audio.ae9_processing_basis(direct, "SBX"))
            self.assertEqual(result, (enabled, None))
            self.assertEqual([call.args[2:4] for call in write.call_args_list],
                             [("direct", False), ("sbx_master", True)])
        with patch.object(audio, "observe", return_value=enabled), patch.object(audio, "change_ae9_scalar") as write:
            _, error = audio.change_processing(target, "SBX", mint_expected=audio.ae9_processing_basis(before, "SBX"))
            self.assertTrue(error)
            write.assert_not_called()
        for snapshot, mode in ((before, "DSP"), (enabled, "SBX")):
            card = replace(snapshot.card, processing="DSP")
            self.assertEqual(audio.processing_mode(card), mode)

    def test_scout_and_profile_exclusion(self):
        snap = sample()
        self.assertEqual(len(ae9.DSP_CONTROLS), 26)
        self.assertTrue(all(audio.choices_for(snap, k) for k in ae9.DSP_CONTROLS))
        self.assertTrue(audio.profile_changes(snap, sbx_profiles.BUILTIN[1]))
        scouting = sample(scout=True)
        for key in ae9.DSP_CONTROLS:
            self.assertEqual(bool(audio.choices_for(scouting, key)),
                             not key.startswith(("eq_", "sbx_smart_")), key)
        suspended = sample(master=False, scout=True)
        self.assertIn(True, audio.choices_for(suspended, "sbx_master"))
        self.assertFalse(audio.choices_for(suspended, "eq_switch"))
        self.assertFalse(audio.choices_for(suspended, "sbx_scout"))
        self.assertIsNone(audio.profile_changes(sample(scout=True), sbx_profiles.BUILTIN[1]))

    def test_profile_stops_on_external_change(self):
        snap = sample()
        target = snap.playback_target()
        other = changed(snap, sbx_bass_level=35, sbx_dialog_level=42)
        with patch.object(audio, "change_ae9_scalar", return_value=(other, None)) as write:
            result, reason = audio.apply_ae9_group(snap, target, {"sbx_bass_level": 35, "sbx_dialog_level": 40},
                                                   audio.ae9_dsp_basis(snap))
            self.assertTrue(reason)
            self.assertEqual(result, other)
            write.assert_called_once()

    def test_preset_and_scout_readback(self):
        snap = sample()
        for name in sbx_profiles.HW_EQ_PRESETS:
            values = audio.ae9_dsp_delta("eq_preset", name)
            self.assertEqual(len(values), 12)
        self.assertEqual(audio.ae9_dsp_delta("eq_preset", "Acoustic")["eq_1kHz"], 3)
        forced = audio.ae9_dsp_delta("sbx_scout", True)
        self.assertEqual(forced["sbx_smart_level"], 90)
        self.assertEqual(audio.ae9_dsp_delta("sbx_scout", False), {"sbx_scout": False})
        self.assertFalse(audio.ae9_setting_request(snap, snap.playback_target(), "eq_pregain", True))

    def test_descriptor_bounds_and_enumerations(self):
        for key in ("sbx_smart_mode", "eq_preset"):
            name, kind = ae9.DSP_CONTROLS[key]
            control = audio.mixer.Control(777, name, kind, items=list(ae9.DSP_ENUMS[key]))
            self.assertTrue(ae9.scalar_descriptor(key, control))
            self.assertFalse(ae9.scalar_descriptor(key, replace(control, items=control.items[::-1])))
        for key, limit in (("eq_pregain", 24), ("sbx_bass_level", 100)):
            name, kind = ae9.DSP_CONTROLS[key]
            control = audio.mixer.Control(778, name, kind, min=0, max=limit)
            self.assertTrue(ae9.scalar_descriptor(key, control))
            for invalid in (replace(control, max=limit+1), replace(control, inactive=True),
                            replace(control, name="Head Unit Phantom Power")):
                self.assertFalse(ae9.scalar_descriptor(key, invalid))

    def test_external_change_before_profile_and_during_final_check(self):
        snap = sample()
        other = changed(snap, eq_1kHz=-1)
        with patch.object(audio, "change_ae9_scalar") as write:
            result, reason = audio.apply_ae9_group(other, snap.playback_target(), {"eq_1kHz": 2},
                                                   audio.ae9_dsp_basis(snap))
            self.assertTrue(reason)
            self.assertIs(result, other)
            write.assert_not_called()
        with patch.object(audio, "read_settings", return_value=other.card.settings):
            self.assertFalse(audio.ae9_dsp_unchanged(None, snap))

    def test_same_preset_reloads_manual_values_and_flat_keeps_pregain(self):
        snap = changed(sample(), eq_pregain=-1, eq_1kHz=-3)
        target = snap.playback_target()
        with patch.object(audio, "change_ae9_scalar", return_value=(sample(), None)) as write:
            _, error = audio.apply_ae9_group(snap, target, {"eq_preset": "Flat"}, audio.ae9_dsp_basis(snap))
            self.assertIsNone(error)
            write.assert_called_once()
        with (patch.object(audio, "observe", return_value=snap),
              patch.object(audio, "change_ae9_scalar", return_value=(changed(snap, eq_1kHz=0), None))):
            result, error = audio.change_setting(target, setting="eq_flat", value=True,
                                                 mint_expected=audio.ae9_dsp_basis(snap))
            self.assertIsNone(error)
            self.assertEqual(result.card.settings["eq_pregain"].value, -1)

    def test_gtk_live_curve_switches_and_shortcut(self):
        app = outputs.Gtk.Application(application_id="org.openblaster.TestAe9Dsp",
                                      flags=outputs.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = outputs.Overview(app, True, (1920, 1080))
        self.addCleanup(win.close)
        for meter in (win.meter, win.playback_meter, win.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        snap = sample()
        win.render(snap)
        win.render(replace(snap))
        win.show_page("equalizer")
        chart = win.eq_chart
        with patch.object(chart, "queue_draw") as draw:
            win.render(replace(snap))
            draw.assert_not_called()
            win.render(changed(snap, eq_1kHz=-4))
            self.assertIs(win.eq_chart, chart)
            draw.assert_called_once()
        win.show_page("sbx")
        panels = win.panels
        win.render(changed(snap, sbx_bass_switch=True, sbx_bass_level=0))
        self.assertEqual(win.panels, panels)
        control = next(widget for widget, key in win.setting_widgets if key == "sbx_bass_switch")
        self.assertTrue(control.get_sensitive())
        with patch.object(win, "request_setting") as request:
            control.emit("clicked")
            request.assert_called_once_with("sbx_bass_switch", False)
        win.show_page("scout")
        win.preferences.update(scout_shortcut=True, scout_key="S", scout_modifiers="Ctrl + Alt")
        with patch.object(win, "toggle_scout") as toggle:
            for _ in range(2):
                win.scout_key_pressed(None, outputs.Gdk.KEY_s, 39, outputs.Gdk.ModifierType.CONTROL_MASK |
                                      outputs.Gdk.ModifierType.ALT_MASK)
            toggle.assert_called_once()

    def test_speakers_and_acm_dsp_allow_bass_and_profile(self):
        fixture = outputs.Ae9OutputsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for route in (fixture.phones, fixture.stereo, fixture.surround):
            positions = ae9.SURROUND_CHANNELS if route is fixture.surround else ae9.STEREO_CHANNELS
            snap = outputs.with_playback(outputs.with_route(sample(), route, route.output), len(positions), positions)
            snap = replace(snap, card=replace(snap.card, processing="DSP", output=route.output))
            with self.subTest(port=route.output, channels=len(positions)):
                self.assertEqual(audio.choices_for(snap, "sbx_bass_level"), tuple(range(101)))
                for profile in sbx_profiles.BUILTIN:
                    self.assertTrue(audio.profile_changes(snap, profile))
                self.assertFalse(audio.profile_changes(changed(snap, direct=True), sbx_profiles.BUILTIN[0]))

    def test_coupled_change_and_ack_without_gain_readback(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        snap = sample()
        target = snap.playback_target()
        scope = audio.CURRENT.set(MagicMock())
        self.addCleanup(audio.CURRENT.reset, scope)
        name, kind = ae9.DSP_CONTROLS["eq_preset"]
        control = audio.mixer.Control(777, name, kind, items=list(ae9.DSP_ENUMS["eq_preset"]))
        handle = MagicMock()
        handle.controls = {name: control}
        handle.get.return_value = control.items.index("Flat")
        handle.set.side_effect = lambda ctl, value, *, write: write("handle", "element")
        basis = audio.ae9_setting_basis("eq_preset")(snap)
        with (patch.object(audio, "alsa_target_card", return_value=SimpleNamespace(id="AE9")),
              patch.object(audio.mixer, "Mixer", side_effect=[handle, MagicMock()]),
              patch.object(audio, "observe", side_effect=[snap, snap, changed(snap, eq_preset="Concert")])):
            _, err = audio.change_setting(target, setting="eq_preset", value="Concert", mint_expected=basis)
            handle.set.assert_called_once()
            self.assertTrue(err)
        with patch.object(audio, "observe", return_value=changed(snap, eq_1kHz=-2)):
            _, err = audio.change_setting(target, setting="eq_preset", value="Concert", mint_expected=basis)
            self.assertTrue(err)
