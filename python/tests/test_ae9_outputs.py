# SPDX-License-Identifier: GPL-2.0-only
"""AE-9 ACP transitions and connector usage with real-shaped observations."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

import audio
from audio_writer import AudioWriter, Operation, WriteRefused
from overview import Gdk, Gio, Gtk, Overview, selected_output
from test_ae9_master import ae9_sample, channel_state


def with_route(snapshot, route, requested):
    settings = dict(snapshot.card.settings, output=replace(
        snapshot.card.settings["output"], value="Speakers" if requested == "Enceintes" else "Headphones"))
    return replace(snapshot, card=replace(snapshot.card, requested_output=requested, settings=settings),
                   session=replace(snapshot.session, ae9_analog_route=route,
                                   ae9_device=(route.device_id, route.device_serial, route.profile, route.profile_name)))


def with_playback(snapshot, pcm_channels, positions):
    return replace(snapshot, card=replace(snapshot.card, pcm=(48000, pcm_channels), pcm_endpoint="pcm0p",
                                          pcm_format="S32_LE", ae9_running_pcms=frozenset(("pcm0p",))),
                   session=replace(snapshot.session, node_rate=48000, node_format="S32LE",
                                   channels=pcm_channels, ae9_analog_channels=positions))


class Ae9OutputsTest(TestCase):
    def setUp(self):
        sample = ae9_sample()
        base = sample.session.ae9_analog_route
        self.speakers = audio.OutputRoute(2, "creative-ae9-speakers", "Enceintes")
        self.headphones = audio.OutputRoute(3, "creative-ae9-headphones", "Casque")
        self.stereo = replace(base, routes=(self.speakers, self.headphones),
                              alternate_profile=6, alternate_profile_name=audio.ae9_card.ACP_SURROUND[0])
        self.phones = replace(self.stereo, output="Casque", name=self.headphones.name, active_index=3,
                              alternate_profile=None, alternate_profile_name=None)
        self.surround = replace(self.stereo, profile=6, profile_name=audio.ae9_card.ACP_SURROUND[0],
                                node_id=26, serial=126, routes=(self.speakers,),
                                alternate_profile=1, alternate_profile_name=base.profile_name)
        card = replace(sample.card, ae9_port_writable=True, ae9_acm_writes=("acm_display", "acm_auto"))
        session = replace(sample.session, ae9_defaults=(("analog",), ("mic",), ("mic",)))
        self.before = with_route(replace(sample, card=card, session=session), self.stereo, "Enceintes")
        self.target = self.before.playback_target()
        self.writer = MagicMock()
        self.writer.watch_route.return_value = 41
        self.writer.closing.is_set.return_value = False
        self.connection = self.writer.bound.return_value.__enter__.return_value
        scope = audio.CURRENT.set(self.writer)
        self.addCleanup(audio.CURRENT.reset, scope)

    def apply(self, key, value, samples):
        with patch.object(audio, "observe", side_effect=samples):
            return audio.change_setting(self.target, setting=key, value=value,
                                        mint_expected=audio.ae9_switch_basis(self.before))

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_profile_and_processing_keep_unrelated_panels_and_images(self):
        app = Gtk.Application(application_id="org.openblaster.TestAe9PanelUpdates",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        base = self.format_sample()
        settings = base.card.settings | {"speakers": audio.Setting("2.0", ("2.0", "5.1"), True)}
        base = replace(base, card=replace(base.card, settings=settings),
                       session=replace(base.session, applications=(), streams=()))
        base = with_playback(base, 2, audio.ae9_card.STEREO_CHANNELS)
        surround = with_playback(with_route(base, self.surround, "Enceintes"), 6,
                                 audio.ae9_card.SURROUND_CHANNELS)
        surround = channel_state(surround, (50,) * 6)
        surround = replace(surround, card=replace(surround.card, settings=surround.card.settings |
                           {"speakers": replace(settings["speakers"], value="5.1")}))
        direct = replace(base, card=replace(base.card, settings=settings |
                         {"direct": replace(settings["direct"], value=True)}))
        window.render(base)
        art, connections = window.card_art, window.connector_panel
        panels = window.panels
        meter = window.playback_widgets[0][0]
        for sample, count in ((direct, 2), (surround, 6), (base, 2)):
            window.render(sample)
            self.assertIs(window.panels, panels)
            self.assertIs(window.card_art, art)
            self.assertIs(window.connector_panel, connections)
            self.assertIs(window.playback_widgets[0][0], meter)
            self.assertEqual(len(meter.rails), count)
        window.show_page("recording")
        panels = window.panels
        for sample in (direct, surround, base):
            window.render(sample)
            self.assertIs(window.panels, panels)
        window.show_page("playback")
        plan, path = window.channel_plan, window.path_diagram
        window.render(direct)
        self.assertIs(window.channel_plan, plan)
        window.render(surround)
        self.assertIsNot(window.channel_plan, plan)
        self.assertEqual(len(window.channel_plan.names), 6)
        self.assertIs(window.path_diagram, path)
        self.assertIs(window.card_art, art)
        window.render(base)
        window.show_page("mixer")
        apps, playback, capture, channels = window.panels
        window.render(surround)
        self.assertIs(window.panels[0], apps)
        self.assertIsNot(window.panels[1], playback)
        self.assertIs(window.panels[2], capture)
        self.assertIsNot(window.panels[3], channels)
        self.assertIs(window.panels[3].get_parent(), window.identity_column)
        self.assertIs(window.card_art, art)
        self.assertEqual(len(window.playback_widgets[0][0].rails), 6)

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_channel_controls_follow_readback_and_profile(self):
        from test_widget_lifetime import descendants
        app = Gtk.Application(application_id="org.openblaster.TestAe9Channels",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        base = channel_state(self.format_sample(), (50, 25))
        window.render(base)
        window.render(replace(base))
        window.show_page("playback")

        def widget(name):
            return next(w for w in descendants(window.workspace) if w.get_name() == name)

        active = widget("audio-control-stream-layout-2")
        alternate = widget("audio-control-stream-layout-6")
        self.assertTrue(active.has_css_class("capture-selected"))
        self.assertFalse(active.is_sensitive())
        with patch.object(window, "request_setting") as request:
            alternate.emit("clicked")
            request.assert_called_once_with("stream_layout", 6)
        self.assertEqual(widget("audio-control-playback-balance").get_value(), -50)
        self.assertIs(widget("audio-control-test-channels"), window.channel_plan.start)
        window.show_page("mixer")
        self.assertEqual(widget("audio-control-sortie-canal-0").get_value(), 50)
        surround = channel_state(with_route(base, self.surround, "Enceintes"), (50, 25, 30, 20, 35, 40))
        window.render(surround)
        window.render(replace(surround))
        controls = tuple(widget(f"audio-control-sortie-canal-{i}") for i in range(6))
        self.assertEqual(tuple(w.get_value() for w in controls), (50, 25, 30, 20, 35, 40))
        updated = channel_state(surround, (40, 20, 24, 16, 28, 32))
        window.render(updated)
        self.assertEqual(tuple(widget(f"audio-control-sortie-canal-{i}") for i in range(6)), controls)
        self.assertEqual(tuple(w.get_value() for w in controls), (40, 20, 24, 16, 28, 32))
        # A channel write is admitted against the same full route readback.
        from overview import GLib
        with patch.object(window, "worker", MagicMock()), patch.object(window, "queue_request") as queue:
            with patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
                controls[3].set_value(12)
                GLib.source_remove(window.level_timers[controls[3]])
                timer.call_args.args[1]()
            queue.assert_called_once_with(updated.playback_target(), channel_volume=("LFE", 12))

    def test_ae9_rates_are_exact_and_depend_on_mode_and_channels(self):
        card = replace(self.before.card, ae9_rates=audio.ae9_card.pcm_rates("2"), ae9_surround=True)
        self.assertEqual(audio.playable_now(card, 2, "DSP"), (48000, 96000))
        self.assertEqual(audio.playable_now(card, 6, "Direct"), (48000, 96000, 192000))
        self.assertIn(384000, audio.playable_now(card, 2, "Direct"))
        self.assertFalse(audio.playable_now(replace(card, ae9_surround=False), 6, "DSP"))
        self.assertEqual(audio.ae9_card.pcm_rates("0"), (48000,))
        self.assertNotIn(44100, audio.ae9_card.pcm_rates("1"))
        self.assertFalse(audio.ae9_card.pcm_rates(None))

    def format_sample(self, direct=False):
        settings = dict(self.before.card.settings)
        for key, choices in audio.ae9_card.FORMAT_CHOICES.items():
            settings[key] = audio.Setting(direct if key == "direct" else choices[0], choices, True, False)
        card = replace(self.before.card, settings=settings, ae9_rates=audio.ae9_card.pcm_rates("2"),
                       ae9_surround=True, pcm_confirmed=True)
        session = replace(self.before.session, graph_clock=audio.rates.GraphClock(
            0, 0, card.ae9_rates, 32, 2048, 128))
        return replace(self.before, card=card, session=session,
                       clock_observation=(4, audio.rates.RatePlan(0, 0)))

    def test_format_guards_and_exact_clock_consent(self):
        sample = self.format_sample()
        self.assertEqual(audio.processing_choices(sample), ("DSP", "Direct"))
        self.assertEqual(audio.requested_processing(sample.card), "DSP")
        self.assertIsNone(audio.processing_mode(sample.card))
        self.assertEqual(len(audio.choices_for(sample, "filter")), 7)
        self.assertFalse(audio.choices_for(sample, "sbx_master"))
        self.assertFalse(audio.choices_for(sample, "phantom"))
        self.assertFalse(audio.choices_for(sample, "iec958"))
        pref = audio.rates.Preference(192000)
        self.assertIsNone(audio.rate_consent(sample, pref).plan)
        direct = self.format_sample(True)
        self.assertEqual(audio.requested_processing(direct.card), "Direct")
        self.assertEqual(audio.rate_consent(direct, pref).plan, audio.rates.RatePlan(192000, 1024))
        external = replace(direct, session=replace(direct.session, graph_clock=replace(
            direct.session.graph_clock, forced_rate=192000)))
        self.assertIsNone(audio.rate_consent(external, pref).plan)
        self.assertNotIn("DSP", audio.processing_choices(external))
        with patch.object(audio, "observe", return_value=direct):
            self.assertTrue(audio.change_playback_rate(direct.playback_target(), pref)[1])
            self.assertTrue(audio.change_processing(direct.playback_target(), "DSP")[1])
        self.writer.write_clock.assert_not_called()
        self.writer.write_alsa_bound.assert_not_called()

    def test_external_clock_profile_and_pending_dsp(self):
        sample = self.format_sample(True)
        phones = with_route(sample, self.phones, "Casque")
        self.assertIn("DSP", audio.processing_choices(phones))
        self.assertFalse(audio.playable_now(phones.card, 6, "Direct"))
        clock = replace(sample.session.graph_clock, forced_rate=384000)
        external = replace(sample, session=replace(sample.session, graph_clock=clock))
        self.assertFalse(audio.choices_for(external, "stream_layout"))
        pending = replace(self.format_sample().card, pcm=(192000, 2))
        self.assertIsNone(audio.processing_mode(pending))
        self.assertNotEqual(audio.treatment_display(pending), "DSP")
        pref = audio.rates.Preference(96000)
        approved = audio.rate_consent(sample, pref)
        with patch.object(audio, "observe", return_value=external):
            self.assertTrue(audio.change_playback_rate(sample.playback_target(), pref, approved_plan=approved)[1])
        self.writer.write_clock.assert_not_called()

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_format_consent_and_external_readbacks(self):
        app = Gtk.Application(application_id="org.openblaster.TestAe9Format", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        sample = self.format_sample()
        window.show_page("playback")
        window.render(sample)
        window.render(replace(sample))
        target = sample.playback_target()
        window.ready_target = target
        queue = self.enterContext(patch.object(window, "queue_request"))
        dialog = self.enterContext(patch.object(Gtk, "AlertDialog")).return_value
        dialog.choose_finish.return_value = 1
        window.request_processing("Direct")
        queue.assert_not_called()
        dialog.choose.call_args.args[-1](dialog, None)
        queue.assert_called_once_with(target, processing="Direct", mint_expected=audio.ae9_format_basis(sample))
        queue.reset_mock()
        window.request_processing("Direct")
        panels = window.panels
        settings = dict(sample.card.settings, filter=replace(sample.card.settings["filter"], value="Brick Wall"))
        changed = replace(sample, card=replace(sample.card, settings=settings))
        window.render(changed)
        dialog.choose.call_args.args[-1](dialog, None)
        queue.assert_not_called()
        self.assertEqual(panels, window.panels)
        clock = replace(sample.session.graph_clock, allowed_rates=(48000,))
        limited = replace(sample, session=replace(sample.session, graph_clock=clock))
        self.assertNotEqual(window.view_snapshot(sample), window.view_snapshot(limited))

    def test_format_kit_enums_and_direct_use_bound_writer(self):
        for key, value in (("filter", "Brick Wall"), ("playback_bits", "32-bit"), ("direct", True),
                           ("direct", False)):
            before = self.format_sample(key == "direct" and not value)
            settings = dict(before.card.settings)
            settings[key] = replace(settings[key], value=value)
            after = replace(before, card=replace(before.card, settings=settings))
            device = SimpleNamespace(key="ae9", id="AE9", index=1)
            handle, reader = MagicMock(), MagicMock()
            name, kind = audio.ae9_card.PLAYBACK_CONTROLS[key]
            control = audio.mixer.Control(301, name, kind, items=list(settings[key].choices))
            handle.controls = {name: control}
            handle.get.return_value = not value if key == "direct" else 0
            handle.set.side_effect = lambda _ctl, _value, *, write: write("handle", "element")
            with (patch.object(audio, "alsa_target_card", return_value=device),
                  patch.object(audio.mixer, "Mixer", side_effect=[handle, reader]),
                  patch.object(audio, "observe", side_effect=[before, before, after])):
                basis = audio.ae9_format_basis(before)
                if key == "direct":
                    result = audio.change_processing(before.playback_target(), "Direct" if value else "DSP",
                                                     mint_expected=basis)
                else:
                    result = audio.change_setting(before.playback_target(), setting=key, value=value,
                                                  mint_expected=basis)
                self.assertEqual(result, (after, None))
                handle.set.assert_called_once()
                self.assertEqual(handle.set.call_args.args, (control, value))
            if kind == audio.mixer.TYPE_ENUMERATED:
                control.items.reverse()
                self.assertFalse(audio.ae9_card.scalar_descriptor(key, control))
        self.assertEqual(self.writer.write_alsa_bound.call_count, 4)

    def test_acp_candidates_respect_profile_scope_and_availability(self):
        device, profile, serial = 20, 1, 120
        stereo, surround = audio.ae9_card.ACP_STEREO[2], audio.ae9_card.ACP_SURROUND[2]
        sink = audio.Node(21, {"device.id": device, "object.serial": 121, "card.profile.device": 0,
                               "api.alsa.pcm.device": 0, "api.alsa.path": "hw:AE9,0"}, {})
        base = {"direction": "Output", "available": "unknown"}
        params = {
            "Route": [dict(base, device=0, index=2, name=self.speakers.name)],
            "EnumRoute": [dict(base, devices=[0, 3], index=2, name=self.speakers.name, profiles=[1, 6, 8]),
                          dict(base, devices=[0], index=3, name=self.headphones.name, profiles=[1])],
            "EnumProfile": [{"index": 1, "name": stereo, "available": "yes"},
                            {"index": 6, "name": surround, "available": "unknown"},
                            {"index": 8, "name": audio.ae9_card.ACP_SURROUND[0], "available": "yes"}],
        }

        def read():
            return audio.ae9_mint_analog_route(sink, (device, profile, serial, stereo, ()), {"params": params})

        current = read()
        self.assertEqual(current.routes, (self.speakers, self.headphones))
        self.assertEqual((current.alternate_profile, current.alternate_profile_name), (6, surround))
        params["EnumProfile"][1]["available"] = "no"
        self.assertIsNone(read().alternate_profile)
        params["EnumRoute"][1]["available"] = "no"
        self.assertEqual(read().routes, (self.speakers,))
        params["EnumRoute"].append(dict(params["EnumRoute"][0]))
        self.assertEqual(read().routes, ())
        params["Route"][0]["device"] = 3
        self.assertIsNone(read())

    def test_output_same_idempotent_and_convergence_after_event(self):
        self.assertEqual(self.apply("output", "Enceintes", [self.before]), (self.before, None))
        self.writer.bound.assert_not_called()
        transition = with_route(self.before, self.phones, "Enceintes")
        self.assertEqual(selected_output(transition), "Bascule en cours")
        self.assertFalse(transition.playback_target().volume)
        self.assertFalse(transition.playback_target().mute)
        after = with_route(self.before, self.phones, "Casque")
        self.assertEqual(self.apply("output", "Casque", [self.before, self.before, transition, after]), (after, None))
        self.writer.enqueue.assert_called_once_with(self.connection, 41, Operation.AE9_ROUTE, 3, 0)
        self.writer.wait_route_event.assert_called_once_with(self.connection, 41)
        self.writer.finish.assert_called_once()

    def test_profile_requires_replacement_on_same_parent_and_preserves_scope(self):
        after = with_route(self.before, self.surround, "Enceintes")
        self.assertEqual(self.apply("stream_layout", 6, [self.before, self.before, after]), (after, None))
        self.writer.enqueue.assert_called_once_with(self.connection, 41, Operation.AE9_PROFILE, 6, 0)
        self.assertNotIn("Casque", audio.choices_for(after, "output"))
        for route in (replace(self.surround, device_serial=999), replace(self.surround, serial=self.stereo.serial)):
            sample = with_route(self.before, route, "Enceintes")
            self.assertTrue(self.apply("stream_layout", 6, [self.before, self.before, sample])[1])

    def test_refusals_do_not_send_or_retry(self):
        for changed in (replace(self.before, generation=8), with_route(self.before, self.stereo, "Casque"),
                        replace(self.before, card=replace(self.before.card, settings=dict(
                            self.before.card.settings, acm_headphones=audio.Setting(False, (), False)))),
                        with_route(self.before, replace(self.stereo, routes=(self.speakers,)), "Enceintes")):
            self.assertTrue(self.apply("output", "Casque", [self.before, changed])[1])
        self.writer.enqueue.assert_not_called()
        with patch.object(audio.time, "monotonic", side_effect=[100., 105.]):
            self.assertTrue(self.apply("output", "Casque", [self.before, self.before, self.before])[1])
        self.writer.enqueue.assert_called_once()

    def test_external_acm_request_follows_same_mapping_once(self):
        pending = with_route(self.before, self.stereo, "Casque")
        # A long ACM knob press changes the ALSA request independently of ACP.
        self.writer.ae9_output_sample = None
        self.writer.ae9_follow_pending = False
        with patch.object(audio, "observe", side_effect=[self.before, pending, pending, pending,
                                                       with_route(self.before, self.phones, "Casque")]):
            self.assertEqual(audio.refresh_ae9_output(), self.before)
            self.assertEqual(audio.refresh_ae9_output(), pending)
            self.writer.enqueue.assert_not_called()
            result = audio.refresh_ae9_output()
        self.assertEqual(selected_output(result), "Casque")
        self.writer.enqueue.assert_called_once_with(self.connection, 41, Operation.AE9_ROUTE, 3, 0)
        self.assertFalse(self.writer.ae9_follow_pending)

    def test_incremental_acm_follow_retains_mint_convergence_window(self):
        pending = with_route(self.before, self.stereo, "Casque")
        after = with_route(self.before, self.phones, "Casque")
        self.writer.ae9_output_sample = self.before
        self.writer.ae9_follow_pending = False
        self.writer.observer.due.return_value = True
        with (patch.object(audio, "observe", return_value=pending),
              patch.object(audio.ae9, "reload_notice_active", return_value=False),
              patch.object(audio.time, "monotonic", side_effect=[100., 100.2, 100.41]),
              patch.object(audio, "change_ae9_output", return_value=(after, None)) as change):
            self.assertEqual(audio.refresh_ae9_output(incremental=True), pending)
            self.assertEqual(audio.refresh_ae9_output(incremental=True), pending)
            change.assert_not_called()
            self.assertEqual(audio.refresh_ae9_output(incremental=True), after)
            change.assert_called_once()
        self.assertFalse(self.writer.ae9_follow_pending)

    def test_external_route_first_and_initial_mismatch_do_not_trigger_auto_write(self):
        divergent = with_route(self.before, self.phones, "Enceintes")
        self.writer.ae9_output_sample = None
        self.writer.ae9_follow_pending = False
        with patch.object(audio, "observe", side_effect=[divergent, divergent, self.before, divergent, divergent]):
            for _ in range(5):
                audio.refresh_ae9_output()
        self.writer.enqueue.assert_not_called()

    def test_hardware_switch_timeout_does_not_repeat_and_can_be_recovered(self):
        pending = with_route(self.before, self.stereo, "Casque")
        self.writer.ae9_output_sample = self.before
        self.writer.ae9_follow_pending = False
        with (patch.object(audio, "observe", return_value=pending),
              patch.object(audio.time, "monotonic", side_effect=[100., 105.])):
            for _ in range(4):
                audio.refresh_ae9_output()
        self.writer.enqueue.assert_called_once()
        self.writer.reset_mock()
        after = with_route(self.before, self.phones, "Casque")
        with patch.object(audio, "observe", side_effect=[pending, pending, after]):
            self.assertEqual(audio.change_setting(pending.playback_target(), setting="output", value="Casque",
                                                  mint_expected=audio.ae9_switch_basis(pending)), (after, None))
        self.writer.enqueue.assert_called_once()

    def test_surround_external_headphone_request_offers_stereo_recovery(self):
        pending = with_route(self.before, self.surround, "Casque")
        self.assertFalse(pending.playback_target().volume)
        self.assertEqual(audio.choices_for(pending, "stream_layout"), (2,))
        self.assertNotIn("Casque", audio.choices_for(pending, "output"))
        with patch.object(audio, "observe", side_effect=[pending, pending, self.before]):
            self.assertEqual(audio.change_setting(pending.playback_target(), setting="stream_layout", value=2,
                                                  mint_expected=audio.ae9_switch_basis(pending)), (self.before, None))
        self.writer.enqueue.assert_called_once_with(self.connection, 41, Operation.AE9_PROFILE, 1, 0)

    def test_foreign_default_and_insertion_change_cancel_acp_write(self):
        for session in (replace(self.before.session, ae9_defaults=(("other",), ("mic",), ("mic",))),
                        replace(self.before.session, ae9_defaults=(("analog",), ("other",), ("mic",)))):
            changed = replace(self.before, session=session)
            self.assertTrue(self.apply("output", "Casque", [self.before, changed])[1])
        self.writer.enqueue.assert_not_called()

    def test_acm_uses_only_prepared_kit_write_and_checks_insertion(self):
        device = SimpleNamespace(key="ae9", id="AE9", index=1)
        handle, reader = MagicMock(), MagicMock()
        control = audio.mixer.Control(13, "Head Unit Display", audio.mixer.TYPE_BOOLEAN)
        handle.controls = {control.name: control}
        handle.get.return_value = True
        handle.set.side_effect = lambda _ctl, _value, *, write: write("handle", "element")
        after = replace(self.before, card=replace(self.before.card, settings=dict(
            self.before.card.settings, acm_display=audio.Setting(False, (), False))))
        with (patch.object(audio, "alsa_target_card", return_value=device),
              patch.object(audio.mixer, "Mixer", side_effect=[handle, reader])):
            self.assertEqual(self.apply("acm_display", False, [self.before, self.before, after]), (after, None))
        self.writer.write_alsa_bound.assert_called_once()
        self.writer.enqueue.assert_not_called()
        handle.set.assert_called_once()
        self.assertEqual(handle.set.call_args.args, (control, False))
        self.assertFalse(audio.ae9_setting_request(self.before, self.target, "phantom", True))
        self.assertFalse(audio.ae9_setting_request(self.before, self.target, "iec958", True))

    def test_auto_switch_can_be_enabled_before_inserting_headphones(self):
        card = replace(self.before.card, settings=dict(self.before.card.settings,
            acm_headphones=audio.Setting(False, (), False),
            acm_auto=audio.Setting(False, (False, True), False)))
        before = replace(self.before, card=card)
        after = replace(before, card=replace(card, settings=dict(card.settings,
            acm_auto=audio.Setting(True, (False, True), False))))
        device = SimpleNamespace(key="ae9", id="AE9", index=1)
        handle, reader = MagicMock(), MagicMock()
        control = audio.mixer.Control(16, "Head Unit Auto Switch", audio.mixer.TYPE_BOOLEAN)
        handle.controls = {control.name: control}
        handle.get.return_value = False
        handle.set.side_effect = lambda _ctl, _value, *, write: write("handle", "element")
        with (patch.object(audio, "alsa_target_card", return_value=device),
              patch.object(audio.mixer, "Mixer", side_effect=[handle, reader]),
              patch.object(audio, "observe", side_effect=[before, before, after])):
            self.assertEqual(audio.change_setting(before.playback_target(), setting="acm_auto", value=True,
                                                  mint_expected=audio.ae9_switch_basis(before)), (after, None))
        handle.set.assert_called_once()
        self.assertEqual(handle.set.call_args.args, (control, True))
        self.writer.write_alsa_bound.assert_called_once()

    def test_acm_terminal_admission_checks_descriptor_scope_and_generation(self):
        writer = AudioWriter()
        writer.card_identity = writer.ae9_card = ("ae9", "AE9", 1, self.before.card.pci,
                                                 None, None, None, "1102:0010", "1102:0071")
        writer.generation = writer.bound_generation = 7
        writer.ae9_scope = "acm_auto"
        card = SimpleNamespace(key="ae9", id="AE9", index=1)
        handle, reader = MagicMock(), MagicMock()
        reader.get.return_value = False
        control = audio.mixer.Control(16, "Head Unit Auto Switch", audio.mixer.TYPE_BOOLEAN)
        sent = []

        def write(ctl, element, *, card, admit):
            admit()
            sent.append((ctl, element, card))
            return 0

        handle.write_prepared.side_effect = write
        args = (card, False, "ctl", "element")
        self.assertEqual(writer.commit_ae9_acm(handle, reader, control, *args), 0)
        for invalid in (replace(control, name="Head Unit Phantom Power"), replace(control, count=2),
                        replace(control, writable=False)):
            with self.assertRaises(WriteRefused):
                writer.commit_ae9_acm(handle, reader, invalid, *args)
        writer.generation = 8
        with self.assertRaises(WriteRefused):
            writer.commit_ae9_acm(handle, reader, control, *args)
        self.assertEqual(sent, [("ctl", "element", (1, "AE9"))])

    def connectors(self, snapshot):
        window = SimpleNamespace(snapshot=snapshot, capture_key="mic",
                                 meter=SimpleNamespace(target=None, levels=None, capture_verified=False),
                                 playback_meter=SimpleNamespace(target=None),
                                 optical_meter=SimpleNamespace(target=None))
        return Overview.ae9_connector_states(window)

    def test_connector_uses_qualified_pcm_without_claiming_plug_or_sound(self):
        playing = with_playback(self.before, 2, ("FL", "FR"))
        playing.card.settings["speakers"] = audio.Setting("2.0", (), False)
        result = self.connectors(playing)
        self.assertEqual(result["front_l"], (True, None, None, True))
        self.assertEqual(result["front_r"], (True, None, None, True))
        self.assertIs(result["rear"][3], False)
        self.assertEqual(result["acm_hp35"], (False, None, True, False))
        idle = replace(self.before, session=replace(self.before.session, ae9_analog_channels=()))
        self.assertIs(self.connectors(idle)["front_l"][3], False)
        third_party = replace(playing, session=replace(playing.session, default_output=None))
        self.assertIs(self.connectors(third_party)["front_l"][3], True)
        transition = with_route(playing, self.phones, "Enceintes")
        self.assertIsNone(self.connectors(transition)["front_l"][3])
        phones = with_route(playing, self.phones, "Casque")
        self.assertIs(self.connectors(phones)["front_l"][3], False)
        self.assertEqual(self.connectors(phones)["acm_hp35"], (True, None, True, True))
        self.assertEqual(self.connectors(phones)["acm_hp63"], (None, None, None, None))
        virtual = replace(phones, card=replace(phones.card, settings=dict(
            phones.card.settings, line_virtual=audio.Setting(True, (), False))))
        self.assertIs(self.connectors(virtual)["front_l"][3], True)
        self.assertIs(self.connectors(virtual)["acm_hp35"][3], False)

    def test_surround_indicates_only_mapped_channels_and_preserves_unknowns(self):
        surround = with_playback(with_route(self.before, self.surround, "Enceintes"), 6,
                                 ("FL", "FR", "FC", "LFE", "RL", "RR"))
        surround.card.settings["speakers"] = audio.Setting("5.1", (), False)
        result = self.connectors(surround)
        self.assertEqual(result["rear"], (None, None, None, True))
        self.assertEqual(result["center"], (None, None, None, True))
        partial = replace(surround, session=replace(surround.session, ae9_analog_channels=("FL", "FR")))
        self.assertIs(self.connectors(partial)["rear"][3], False)
        self.assertIs(self.connectors(partial)["center"][3], False)
        malformed = replace(surround, session=replace(surround.session, node_format="F32P"))
        self.assertIsNone(self.connectors(malformed)["front_l"][3])

    def test_graph_requires_active_stream_owned_ports_and_pcm_format(self):
        sink = audio.Node(21, {}, {"state": "running", "params": {"Format": [
            {"rate": 48000, "channels": 2, "format": "S32LE", "mediaSubtype": "raw", "position": ["FL", "FR"]}
        ]}})
        stream = audio.Node(30, {"media.class": "Stream/Output/Audio"}, {"state": "running"})
        nodes = [sink, stream]
        ports = {40: "FL", 41: "FR"}
        owners = {40: 21, 41: 21, 50: 30, 51: 30}
        links = [(30, 21, 50, 40), (30, 21, 51, 41)]
        self.assertEqual(audio.ae9_graph_channels(sink, nodes, links, ports, owners), ("FL", "FR"))
        self.assertIsNone(audio.ae9_graph_channels(sink, nodes, links, ports, owners | {40: 22}))
        self.assertIsNone(audio.ae9_graph_channels(sink, nodes, [(55, 21, 50, 40)], ports, owners))
        self.assertEqual(audio.ae9_graph_channels(replace(sink, info={"state": "suspended"}), nodes, [],
                                                 ports, owners), ())

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_connectors_follow_acm_and_port_readbacks(self):
        app = Gtk.Application(application_id="org.openblaster.TestAe9Outputs",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        window.render(self.before)
        window.render(replace(self.before))
        display, track = window.acm_connector_controls["acm_display"]
        self.assertIs(window.acm_panel.get_parent(), window.identity_column)
        self.assertTrue(display.is_ancestor(window.acm_panel))
        self.assertTrue(display.get_sensitive())
        self.assertTrue(track.has_css_class("on"))
        self.assertTrue(window.output_buttons["Casque"].get_sensitive())
        self.assertFalse(window.acm_connector_controls["line_virtual"][0].get_sensitive())
        with patch.object(window, "queue_request") as queue:
            display.emit("clicked")
            queue.assert_called_once_with(self.target, setting="acm_display", value=False)
            self.assertTrue(track.has_css_class("on"))  # keep the confirmed readback
            queue.reset_mock()
            after = with_route(self.before, self.phones, "Casque")
            after.card.settings["acm_display"] = audio.Setting(False, (False, True), False)
            window.render(after)
            window.render(replace(after))
            self.assertFalse(track.has_css_class("on"))
            self.assertTrue(window.output_buttons["Casque"].has_css_class("selected"))
            window.show_page("playback")
            window.show_page("overview")
            self.assertIs(window.acm_connector_controls["acm_display"][0], display)
            self.assertFalse(track.has_css_class("on"))
            queue.assert_not_called()

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_diagnostic_counters_do_not_recreate_audio_panels(self):
        app = Gtk.Application(application_id="org.openblaster.TestAe9StableArtwork",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        window.render(self.before)
        window.render(replace(self.before))
        panels, artwork, connectors = window.panels, window.card_art, window.connector_art
        refreshed = replace(self.before, card=replace(self.before.card,
            ae9_diagnostics=(("health", (1, 0, 0, 0, 0, 3, 0, 0, 0)),)))
        window.render(refreshed)
        self.assertEqual(window.panels, panels)
        self.assertIs(window.card_art, artwork)
        self.assertIs(window.connector_art, connectors)

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_playback_does_not_rebuild_when_capture_pcm_opens_or_closes(self):
        app = Gtk.Application(application_id="org.openblaster.TestAe9StableCaptureFormats",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        window.render(self.before)
        window.show_page("playback")
        panels = window.panels
        changed = replace(self.before, card=replace(self.before.card,
            capture_formats=dict(self.before.card.capture_formats, mic=((48000, 2), "S32_LE")),
            ae9_running_pcms=frozenset(("pcm0c",))))
        window.render(changed)
        self.assertEqual(window.panels, panels)
        window.render(self.before)
        self.assertEqual(window.panels, panels)

    @skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_gtk_connector_refresh_uses_deferred_graph_during_drag(self):
        app = Gtk.Application(application_id="org.openblaster.TestAe9DeferredPorts",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        playing = with_playback(self.before, 2, ("FL", "FR"))
        window.render(playing)
        panel = window.connector_panel
        figure = window.connector_art.get_child_at(0, 0)
        previous = figure.get_tooltip_text()
        self.assertIn(audio.tr("Stream mapped to this port"), previous)
        window.dragging = True
        self.addCleanup(setattr, window, "dragging", False)
        idle = replace(playing, session=replace(playing.session, ae9_analog_channels=()))
        window.render(idle)
        self.assertIs(window.connector_panel, panel)
        self.assertIs(window.snapshot, playing)
        self.assertIs(window.deferred_snapshot, idle)
        self.assertNotEqual(figure.get_tooltip_text(), previous)
        self.assertIn(audio.tr("Unused"), figure.get_tooltip_text())
