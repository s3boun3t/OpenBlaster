# SPDX-License-Identifier: GPL-2.0-only
"""Regression checks for admission, route readback and the disabled forced reopen."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
import errno
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from expected_text import localized
import audio
import sbx_profiles
from audio_writer import GENERATIONS, AudioWriter, Operation, WriteRefused
from overview import Gdk, Gio, GLib, Gtk, Overview


ROUTE = audio.PlaybackRoute(21, 100, "ae7-mint-speakers-stereo", 1, "Enceintes", True, True,
                            22, 101, 3, active_index=1, profile_confirmed=True)


def send_prepared(ctl, element, *, card, admit):
    admit()
    return audio.mixer.snd_ctl_elem_write(ctl, element)


def state(generation=7, rate=48000, balance=(1., 1.), volume=100, processing="DSP"):
    card = audio.CardState(
        "ae7", "AE-7", "AE7", "0000:01:00.0", "0.13.1", "Enceintes", processing, (rate, 2),
        mixer_readable=True, master_writable=True, switch_writable=True, dsp_rates=(48000,), pcm_confirmed=True,
        settings={"direct": audio.Setting(False, (False, True), True),
                  "sbx_master": audio.Setting(False, (False, True), processing != "Direct", processing == "Direct")},
    )
    session = audio.Session("AE-7", "AE-7", (volume, False), None, (), ROUTE, 2,
                            node_rate=rate, playback_active=True, stereo_gains=balance)
    return audio.Snapshot(card, "", session, generation=generation)


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class Ae7FaderTest(unittest.TestCase):
    def test_eq_available_with_sbx_off_in_scout_and_equalizer_in_both_languages(self):
        from test_widget_lifetime import descendants
        import i18n
        self.addCleanup(i18n.configure)
        app = Gtk.Application(application_id="org.openblaster.TestAe7EqPath", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        first = state()
        card = replace(first.card, settings=first.card.settings | {
            "eq_switch": audio.Setting(True, (False, True), True, False),
            "sbx_scout": audio.Setting(False, (False, True), False, True),
        })
        sample = replace(first, card=card)
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with patch.object(window.playback_meter, "start"):
            window.present()
            window.render(sample)
            window.render(replace(sample))
            for language, theme, expected in (("fr", "light", "Actif"), ("en", "dark", "Active")):
                i18n.configure(language)
                window.appearance.apply(window, theme)
                window.render(replace(sample), force=True)
                self.assertIn(f"EQ {expected.lower()}", window.mode_buttons["DSP"].get_tooltip_text())
                for page in ("equalizer", "scout"):
                    window.show_page(page)
                    labels = [widget.get_label() for widget in descendants(window.grid)
                              if isinstance(widget, Gtk.Label)]
                    self.assertIn(expected, labels)
                    if page == "equalizer":
                        button = next(widget for widget, key in window.setting_widgets if key == "eq_switch")
                        self.assertTrue(button.is_sensitive())

    def test_equalizer_fader_can_write_after_the_route_is_confirmed_in_place(self):
        first = state()
        band = audio.EQ_BAND_KEYS[0]
        card = replace(first.card, settings=dict(
            first.card.settings, eq_switch=audio.Setting(True, (False, True), True),
            **{band: audio.Setting(0, tuple(range(-12, 13)), True)},
        ))
        snapshot = replace(first, card=card)
        app = Gtk.Application(application_id="org.openblaster.TestAe7Fader", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with (patch.object(window, "worker", Mock()), patch.object(window, "queue_request") as queue,
              patch.object(window.meter, "start"), patch.object(window.playback_meter, "start")):
            window.render(snapshot)
            window.show_page("equalizer")
            scale = next(widget for widget, key in window.setting_widgets
                         if key == band and isinstance(widget, Gtk.Scale))
            self.assertFalse(scale.is_sensitive())
            window.render(replace(snapshot))
            self.assertTrue(scale.is_sensitive())
            self.assertIn((scale, band), window.setting_widgets)
            scale.set_value(-3)
            loop = GLib.MainLoop()
            GLib.timeout_add(130, loop.quit)
            loop.run()
            queue.assert_called_once_with(window.ready_target, setting=band, value=-3)


class AdmissionTest(unittest.TestCase):
    def test_ae9_writer_rechecks_identity_under_lock(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.connection, writer.identity, writer.generation = 42, (1, 2), 7
        writer.lib.ob_pw_check.return_value = writer.lib.ob_pw_bind.return_value = 0
        emit = Mock()
        identity = ("ae9", "AE9", 2, ROUTE.name, None, None, None)

        def changed(*_):
            writer.check_card_identity(identity)
            return 0

        writer.lib.ob_pw_check_alsa.side_effect = changed
        with patch("audio_writer.socket_identity", return_value=writer.identity):
            with self.assertRaises(WriteRefused):
                writer.write_alsa_bound(42, 3, 7, True, emit)
            writer.lib.ob_pw_unlock.assert_called_once_with(42)
            with self.assertRaises(WriteRefused), writer.bound(7, 21, 100):
                self.fail("AE-9 bound")
            writer.lib.ob_pw_bind.assert_not_called()
            with ThreadPoolExecutor(max_workers=2) as pool:
                calls = [pool.submit(writer.engage, emit) for _ in range(2)]
                for job in calls:
                    with self.assertRaises(WriteRefused):
                        job.result(timeout=2)
            emit.assert_not_called()

    def test_ae9_generation_invalidation_during_bound_preparation(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.connection, writer.identity = 42, (1, 2)
        writer.generation = next(GENERATIONS)
        writer.lib.ob_pw_check.return_value = writer.lib.ob_pw_bind.return_value = 0
        writer.lib.ob_pw_prepare_mixer.return_value = 0
        with patch("audio_writer.socket_identity", return_value=writer.identity):
            with writer.bound(writer.generation, 21, 100):
                with self.assertRaises(WriteRefused), writer.bound(writer.generation, 21, 100):
                    self.fail("Nested bind")
                writer.check_card_identity(("ae9", "AE9", 2))
                writer.invalidate_card()
                with self.assertRaises(WriteRefused):
                    writer.enqueue_mixer(42, 3, 0, 0, gains=None, muted=True)
            writer.lib.ob_pw_enqueue_mixer.assert_not_called()
            writer.lib.ob_pw_unbind.assert_called_once_with(42)
            writer.lib.ob_pw_unlock.assert_called_once_with(42)
            with self.assertRaises(WriteRefused):
                writer.write_clock(replace(state().playback_target(), model="ae9"),
                                   None, "rate", 48000, validate=lambda: None)
            writer.lib.ob_pw_enqueue_clock.assert_not_called()

    def test_clock_revision_received_during_alsa_barrier_blocks_emission(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.matches = Mock(return_value=True)
        writer.lib.ob_pw_check_alsa.return_value = 0
        writer.lib.ob_pw_check_alsa_clock.return_value = -errno.ESTALE
        emit = Mock()
        with self.assertRaisesRegex(WriteRefused, localized("Horloge", "Clock")):
            writer.write_alsa_bound(42, 8, 7, True, emit, expected_clock=(5, audio.rates.RatePlan(0, 0)))
        writer.lib.ob_pw_check_alsa_clock.assert_called_once_with(42, 5, 0, 0)
        writer.lib.ob_pw_unlock.assert_called_once_with(42)
        emit.assert_not_called()

    def test_endpoint_replaced_after_native_preparation_refuses_mixer_and_clock(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.connection, writer.identity, writer.generation = 42, (1, 2), 7
        writer.matches = Mock(return_value=True)
        writer.lib.ob_pw_bind.return_value = writer.lib.ob_pw_watch_clock_route.return_value = 0
        writer.lib.ob_pw_prepare_clock.return_value = writer.lib.ob_pw_prepare_mixer.return_value = 0
        writer.lib.ob_pw_enqueue_clock.return_value = writer.lib.ob_pw_enqueue_mixer.return_value = 0
        with patch("audio_writer.socket_identity", return_value=(1, 3)):
            with self.assertRaises(WriteRefused):
                writer.enqueue_mixer(42, 0, 0, 0, gains=None, muted=True)
            with self.assertRaises(WriteRefused):
                writer.write_clock(state().playback_target(), (5, audio.rates.RatePlan(0, 0)),
                                   "rate", 96000, validate=lambda: None)
        writer.lib.ob_pw_enqueue_mixer.assert_not_called()
        writer.lib.ob_pw_enqueue_clock.assert_not_called()
        self.assertEqual(writer.lib.ob_pw_unlock.call_count, 2)

    def test_finish_distinguishes_unconfirmed_transport_and_server_refusal(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.lib.ob_pw_finish.return_value = -errno.ETIMEDOUT
        with self.assertRaisesRegex(WriteRefused, localized("Résultat inconnu", "Result unknown")):
            writer.finish(42)

        def finish(_connection, result):
            result._obj.value = -errno.EACCES
            return 0

        writer.lib.ob_pw_finish.side_effect = finish
        with self.assertRaisesRegex(WriteRefused, localized("Écriture refusée par PipeWire", "Write refused by PipeWire")):
            writer.finish(42)

    def test_close_rejects_before_actual_send(self):
        writer = AudioWriter()
        writer.stop_admission()
        send = Mock()
        with self.assertRaises(WriteRefused):
            writer.engage(send)
        send.assert_not_called()

    def test_close_during_committed_send_drains_it_only(self):
        writer = AudioWriter()
        started, released = Event(), Event()
        trace = []

        def send():
            trace.append("committed")
            started.set()
            self.assertTrue(released.wait(3))
            trace.append("completed")

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(writer.engage, send)
            self.assertTrue(started.wait(3))
            try:
                writer.stop_admission()
                self.assertEqual(trace, ["committed"])
            finally:
                released.set()
            future.result(timeout=3)
            with self.assertRaises(WriteRefused):
                pool.submit(writer.engage, trace.append, "late").result(timeout=3)
        self.assertEqual(trace, ["committed", "completed"])

    def test_close_while_waiting_for_pipewire_loop_rejects_emission(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.lib.ob_pw_lock.side_effect = lambda _: writer.stop_admission()
        writer.lib.ob_pw_prepare_mixer.return_value = 0
        writer.identity = (1, 2)
        with patch("audio_writer.socket_identity", return_value=writer.identity):
            with self.assertRaises(WriteRefused):
                writer.enqueue(42, 0, Operation.ROUTE, 2, 3)
        writer.lib.ob_pw_enqueue_route.assert_not_called()
        writer.lib.ob_pw_unlock.assert_called_once_with(42)

    def test_alsa_preparation_may_finish_without_sending(self):
        writer = AudioWriter()
        writer.matches = Mock(return_value=True)
        writer.bound = Mock(return_value=nullcontext(42))
        writer.watch_mixer = Mock(return_value=6)
        writer.lib = Mock()
        writer.lib.ob_pw_check_alsa.return_value = 0
        handle = Mock()

        def prepare(_name, _value, *, write):
            writer.stop_admission()
            write("ctl", "element")

        handle.set.side_effect = prepare
        with (patch.object(audio.mixer, "snd_ctl_elem_write") as emit,
              patch.object(audio, "alsa_target_card", return_value=Mock()),
              patch.object(audio, "observe", return_value=state())):
            with self.assertRaises(WriteRefused):
                writer.run(audio.alsa_set, handle, "EQ Switch", True, state().playback_target(),
                           validate=lambda _: True)
        writer.lib.ob_pw_check_alsa.assert_called_once()
        handle.write_prepared.assert_not_called()
        emit.assert_not_called()

    def test_generation_is_checked_after_alsa_preparation(self):
        writer = AudioWriter()
        writer.matches = Mock(return_value=False)
        handle = Mock()
        handle.set.side_effect = lambda _name, _value, *, write: write("ctl", "element")
        with patch.object(audio.mixer, "snd_ctl_elem_write") as emit:
            with self.assertRaises(WriteRefused):
                writer.run(audio.alsa_set, handle, "EQ Switch", True, state().playback_target(),
                           validate=lambda _: True)
        emit.assert_not_called()

    def test_close_holds_application_and_releases_after_cleanup(self):
        writer = AudioWriter()
        writer.close = Mock()
        application = Mock()
        entered, release = Event(), Event()
        dispatched = []

        def work():
            entered.set()
            self.assertTrue(release.wait(3))

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(work)
            self.assertTrue(entered.wait(3))
            win = SimpleNamespace(
                worker=pool, pending=pending, audio_writer=writer, request=object(),
                level_drag=None, deferred_snapshot=None, refresh_id=0,
                discard_volume=Mock(), discard_balance=Mock(), cancel_capture=Mock(),
                clear_help=Mock(),
                stop_listen=Mock(side_effect=lambda: self.assertFalse(writer.closing.is_set())),
                cancel_rate_preview=Mock(side_effect=lambda: self.assertTrue(writer.closing.is_set())),
                meter=Mock(), playback_meter=Mock(), optical_meter=Mock(), stop_channel_test=Mock(),
                get_application=lambda: application,
            )
            with patch("overview.GLib.idle_add", side_effect=lambda callback, *args: dispatched.append(
                (callback, args),
            )):
                try:
                    win.level_intents = {("target", "volume"): ({"percent": 45}, 75)}
                    win.active_level = win.request_level = win.level_readback = object()
                    self.assertFalse(Overview.close_overview(win))
                    win.optical_meter.stop.assert_called_once_with()
                    win.stop_listen.assert_called_once_with()
                    self.assertFalse(win.level_intents)
                    self.assertIsNone(win.request_level)
                    self.assertIsNone(win.active_level)
                    self.assertIsNone(win.level_readback)
                    self.assertTrue(writer.closing.is_set())
                    win.cancel_rate_preview.assert_called_once()
                    self.assertIsNone(win.request)
                    self.assertIsNone(win.worker)
                    application.hold.assert_called_once()
                    writer.close.assert_not_called()
                    application.release.assert_not_called()
                finally:
                    release.set()
                pool.shutdown(wait=True)
            writer.close.assert_called_once()
            self.assertEqual(len(dispatched), 1)
            callback, args = dispatched[0]
            callback(*args)
            application.release.assert_called_once()


    def check_profile_stops_after_first_applied_control(self, *, disconnect):
        writer = AudioWriter()
        writer.matches = Mock(return_value=True)
        writer.bound = Mock(return_value=nullcontext(42))
        writer.watch_mixer = Mock(return_value=6)
        writer.write_alsa_bound = lambda *args, **kw: writer.engage(args[4], *args[5:])
        desired = {"sbx_surround_level": 30, "sbx_crystalizer_level": 45}
        names = {audio.PLAYBACK_CONTROLS[key][0]: key for key in desired}
        values = {key: audio.Setting(0, (0, value), True) for key, value in desired.items()}
        sample = state()
        writer.generation = sample.generation
        handle = Mock()
        effects = []

        def observe():
            if effects and disconnect:
                return audio.Snapshot(None, "Deux cartes")
            return replace(sample, card=replace(sample.card, settings=values.copy()))

        def prepare(name, value, *, write):
            write(name, value)

        def emit(name, value):
            key = names[name]
            values[key] = replace(values[key], value=value)
            effects.append(key)
            if not disconnect:
                writer.stop_admission()
            return 0

        handle.set.side_effect = prepare
        handle.write_prepared.side_effect = send_prepared
        card = audio.boards.Card(index=2, id=sample.card.alsa, model=audio.boards.MODELS["ae7"])
        with (patch.object(audio, "observe", side_effect=observe),
              patch.object(audio, "profile_changes", return_value=desired),
              patch.object(audio.boards, "find_cards", return_value=[card]),
              patch.object(audio.ae9, "reload_notice_active", return_value=False),
              patch.object(audio, "pci_address", return_value=sample.card.pci),
              patch.object(audio, "read_settings", side_effect=lambda _: values.copy()),
              patch.object(audio, "read_control", side_effect=lambda _, name, **kw: values[names[name]].value),
              patch.object(audio.mixer, "Mixer", return_value=handle),
              patch.object(audio.mixer, "snd_ctl_elem_write", side_effect=emit)):
            after, error = writer.run(audio.change_sbx_profile, sample.playback_target(), {"name": "Banc"})
        self.assertIn(localized("partiellement appliqué", "partially applied"), error)
        self.assertEqual(effects, ["sbx_surround_level"])
        self.assertEqual(values["sbx_crystalizer_level"].value, 0)
        self.assertEqual(after.card is None, disconnect)

    def test_profile_stops_after_first_applied_control(self):
        self.check_profile_stops_after_first_applied_control(disconnect=False)

    def test_second_card_between_profile_writes_prevents_remaining_emissions(self):
        self.check_profile_stops_after_first_applied_control(disconnect=True)


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class QueuedAe7LevelsTest(unittest.TestCase):
    def setUp(self):
        app = Gtk.Application(application_id=f"org.openblaster.TestAe7Queue.{self._testMethodName}",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.window = Overview(app, True, (960, 850))
        self.addCleanup(self.window.close)
        self.enterContext(patch.object(self.window, "worker", Mock()))
        self.start = self.enterContext(patch.object(self.window, "start_worker"))

    def test_identical_background_sample_confirms_once_then_skips_render(self):
        window = self.window
        snapshot = state()
        window.rate_startup_pending = False
        window.render(snapshot)
        self.assertIsNone(window.ready_target)
        with patch.object(window, "render", wraps=window.render) as render:
            for sample in (snapshot, replace(snapshot), replace(snapshot)):
                future = Future()
                window.pending = future
                future.set_result(sample)
                window.refreshed(future)
            self.assertEqual(window.ready_target, snapshot.playback_target())
            render.assert_called_once()

    def test_unexpected_worker_error_disarms_target_until_two_new_readings(self):
        window = self.window
        snapshot = state()
        window.render(snapshot)
        window.render(replace(snapshot))
        self.assertIsNotNone(window.ready_target)
        failed = Mock()
        failed.cancelled.return_value = False
        failed.result.side_effect = RuntimeError("simulated failure")
        window.pending = failed
        window.request = (window.ready_target, {"percent": 40})
        with self.assertLogs("open_blaster", level="ERROR"):
            window.refreshed(failed)
        self.assertIsNone(window.ready_target)
        self.assertIsNone(window.request)
        self.start.assert_not_called()
        window.render(replace(snapshot))
        self.assertIsNone(window.ready_target)
        window.render(replace(snapshot))
        self.assertEqual(window.ready_target, snapshot.playback_target())

    def test_level_write_keeps_controls_and_status_stable(self):
        window = self.window
        snapshot = state()
        card = replace(snapshot.card, settings=dict(
            snapshot.card.settings, eq_switch=audio.Setting(True, (False, True), True)))
        snapshot = replace(snapshot, card=card)
        window.render(snapshot)
        window.render(replace(snapshot))
        window.show_page("equalizer")
        controls = [window.mute, *window.mode_buttons.values(),
                    *(widget for widget, _ in window.setting_widgets)]
        enabled = [widget.get_sensitive() for widget in controls]
        self.assertTrue(window.mute.is_sensitive())
        self.assertTrue(any(widget.is_sensitive() for widget in window.mode_buttons.values()))
        status = window.session_status.get_label()
        changes = []
        for widget in controls:
            widget.connect("notify::sensitive", lambda *_: changes.append(True))
        for volume in (80, 60):
            window.pending = Mock()
            window.queue_request(window.ready_target, percent=volume)
            self.assertEqual([widget.get_sensitive() for widget in controls], enabled)
            self.assertEqual(window.session_status.get_label(), status)
            sample = Future()
            sample.set_result(replace(snapshot))
            window.refreshed(sample)
            result = Future()
            result.set_result((replace(snapshot), None))
            window.refreshed(result)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(changes, [])

    def test_processing_clicked_during_level_write_starts_after_readback(self):
        window = self.window
        snapshot = state()
        window.render(snapshot)
        window.render(replace(snapshot))
        target = window.ready_target
        self.assertTrue(window.mode_buttons["Direct"].is_sensitive())
        window.queue_request(target, percent=80)
        window.mode_buttons["Direct"].emit("clicked")
        self.assertFalse(window.mode_buttons["Direct"].is_sensitive())
        self.assertEqual(self.start.call_count, 1)
        result = Future()
        result.set_result((replace(snapshot), None))
        window.refreshed(result)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.start.call_args.args, (audio.change_processing, target, "Direct"))

    def test_processing_waiting_for_a_level_write_is_cancelled_if_the_target_changes(self):
        window = self.window
        snapshot = state()
        window.render(snapshot)
        window.render(replace(snapshot))
        window.queue_request(window.ready_target, percent=80)
        window.mode_buttons["Direct"].emit("clicked")
        self.assertIsNotNone(window.request)
        result = Future()
        result.set_result((state(generation=8), None))
        window.refreshed(result)
        self.start.assert_called_once()
        self.assertIsNone(window.request)
        self.assertIsNone(window.ready_target)
        self.assertFalse(window.switching)

    def test_eq_toggle_does_not_discard_a_waiting_volume_on_the_same_target(self):
        window = self.window
        snapshot = state()

        def with_eq(enabled):
            return replace(snapshot, card=replace(snapshot.card, settings=dict(
                snapshot.card.settings, eq_switch=audio.Setting(enabled, (False, True), True))))

        window.render(with_eq(True))
        window.render(with_eq(True))
        target = window.ready_target
        window.pending = Mock()
        window.queue_request(target, percent=80)
        window.queue_request(target, balance=20)
        window.request_setting("eq_switch", False)
        self.start.assert_not_called()
        self.assertEqual(list(window.level_intents), [(target, "volume"), (target, "balance")])
        sample = Future()
        sample.set_result(with_eq(True))
        window.refreshed(sample)
        self.assertEqual(self.start.call_args.args, (audio.change_setting, target))
        self.assertEqual(self.start.call_args.kwargs, {"setting": "eq_switch", "value": False})
        result = Future()
        result.set_result((with_eq(False), None))
        window.refreshed(result)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.start.call_args.args, (audio.change_playback, target))
        self.assertEqual(self.start.call_args.kwargs["percent"], 80)

    def test_sbx_profile_label_updates_in_its_existing_menu_after_a_level_change(self):
        window = self.window
        snapshot = state(processing="DSP · SBX actif")
        values = sbx_profiles.settings_for(sbx_profiles.BUILTIN[0], audio.SBX_EFFECTS, audio.EQ_BAND_KEYS)
        settings = snapshot.card.settings | {
            key: audio.Setting(value, (value,), True) for key, value in values.items()
        }
        settings["sbx_master"] = audio.Setting(True, (False, True), True)
        level = "sbx_surround_level"
        settings[level] = audio.Setting(values[level], tuple(range(101)), True)
        snapshot = replace(snapshot, card=replace(snapshot.card, settings=settings))
        window.render(snapshot)
        window.render(replace(snapshot))
        window.show_page("sbx")

        def menu():
            return next(widget for widget, _ in window.capture_widgets
                        if widget.get_name() == "audio-control-sbx-profile")

        original = menu()
        text = original.get_child().get_first_child()
        self.assertEqual(text.get_label(), localized("Par défaut", "Default"))
        changed = settings | {level: replace(settings[level], value=values[level] - 1)}
        window.render(replace(snapshot, card=replace(snapshot.card, settings=changed)))
        self.assertIs(menu(), original)
        self.assertEqual(text.get_label(), localized("Réglage manuel", "Manual settings"))

    def test_replacing_a_pending_volume_does_not_replay_an_older_alias_or_drop_mute(self):
        window = self.window
        window.render(state())
        window.render(state())
        target = window.ready_target
        window.pending = Mock()
        window.queue_request(target, percent=60)
        window.queue_request(target, muted=True)
        window.queue_request(target, percent=70)
        window.queue_request(target, percent=80)
        future = Future()
        future.set_result(state())
        window.refreshed(future)
        self.assertEqual(self.start.call_args.kwargs["percent"], 80)
        result = Future()
        result.set_result((state(volume=80, balance=(.512, .512)), None))
        window.refreshed(result)
        self.assertTrue(self.start.call_args.kwargs["muted"])
        self.assertFalse(window.level_intents)
        self.assertEqual(self.start.call_count, 2)

    def test_orders_aliases_and_readback_at_queue_drain(self):
        window = self.window
        for first, second in (({"percent": 50}, {"balance": 100}),
                              ({"balance": 100}, {"percent": 50})):
            with self.subTest(first=first):
                current = state()
                current = replace(current, session=replace(current.session, volume=(100, True)))
                window.render(current)
                window.render(replace(current))
                target = window.ready_target
                deliveries = []

                def route(_target, operation, _index, _qualify, gains):
                    nonlocal current
                    self.assertIs(operation, Operation.VOLUME)
                    deliveries.append(gains)
                    volume = round(100 * max(gains) ** (1 / 3))
                    current = replace(current, session=replace(
                        current.session, stereo_gains=gains, volume=(volume, True)))
                    return None

                with (patch.object(audio, "observe", side_effect=lambda: current),
                      patch.object(audio, "write_route", side_effect=route)):
                    window.queue_request(target, **first)
                    window.queue_request(target, **second)
                    self.assertEqual(self.start.call_count, 1)
                    for expected in (first, second):
                        function, *args = self.start.call_args.args
                        payload = self.start.call_args.kwargs.copy()
                        self.assertIsNotNone(payload.pop("expected_level"))
                        self.assertEqual(payload, expected)
                        result = Future()
                        result.set_result(function(*args, **self.start.call_args.kwargs))
                        window.refreshed(result)
                self.assertEqual(len(deliveries), 2)
                self.assertEqual(current.session.stereo_gains, (0.0, .125))
                self.assertEqual(current.session.volume, (50, True))
                self.assertEqual(audio.stereo_balance(current.session.stereo_gains), 100)
                self.assertFalse(window.level_intents)
                self.start.reset_mock()

    def test_observed_external_volume_invalidates_the_coupled_requests(self):
        window = self.window
        original = state()
        window.render(original)
        window.render(replace(original))
        target = window.ready_target
        window.pending = Mock()
        window.queue_request(target, percent=60)
        window.queue_request(target, balance=-50)
        self.assertTrue(window.level_intents)
        result = Future()
        result.set_result(state(balance=(.125, .125), volume=50))
        window.refreshed(result)
        self.start.assert_not_called()
        self.assertFalse(window.level_intents)
        self.assertIn(localized("annulé", "canceled"), window.write_message)

    def test_second_creative_cancels_waiting_controls_even_after_a_return_to_one(self):
        window = self.window
        original = state()
        window.render(original)
        window.render(replace(original))
        target = window.ready_target
        window.pending = Mock()
        window.queue_request(target, percent=60)
        window.queue_request(target, balance=50)
        window.render(audio.Snapshot(None, "Plusieurs cartes Creative compatibles détectées."))
        result = Future()
        result.set_result(replace(original))
        window.refreshed(result)
        self.start.assert_not_called()
        self.assertFalse(window.level_intents)
        self.assertIsNone(window.ready_target)
        window.render(replace(original))
        window.queue_request(window.ready_target, percent=70)
        self.start.assert_called_once()


class WritePathTest(unittest.TestCase):
    def test_ae7_equalizer_readback_path_does_not_depend_on_master_write_permission(self):
        snapshot = state()
        settings = snapshot.card.settings | {
            "eq_switch": audio.Setting(True, (False, True), False, False),
            "eq_preset": audio.Setting("Flat", ("Flat", "Custom"), True),
        }
        snapshot = replace(snapshot, card=replace(snapshot.card, settings=settings))
        self.assertTrue(audio.equalizer_path(snapshot.card))
        self.assertEqual(audio.choices_for(snapshot, "eq_switch"), ())
        self.assertEqual(audio.choices_for(snapshot, "eq_preset"), ("Flat", "Custom"))

    def test_confirmed_alsa_loss_invalidates_a_generation_even_when_card_returns_at_same_index(self):
        sample = state(generation=next(GENERATIONS))
        card = audio.boards.Card(index=2, id="AE7", model=audio.boards.MODELS["ae7"])
        writer = AudioWriter()
        writer.generation = sample.generation
        writer.begin_observation = Mock(side_effect=lambda _: writer.generation)
        writer.matches = Mock(side_effect=lambda generation: generation == writer.generation)
        observed_cards = [card]
        with (patch.object(audio.boards, "find_cards", side_effect=lambda: observed_cards[:]),
              patch.object(audio.ae9, "reload_notice_active", return_value=False),
              patch.object(audio, "pci_address", return_value=sample.card.pci),
              patch.object(audio, "observe_session", return_value=sample.session),
              patch.object(audio, "observe_card", side_effect=[
                  sample.card, audio.mixer.CardLost(errno.ENODEV, "fixture"),
                  sample.card, sample.card, sample.card,
              ]),
              patch.object(audio, "write_route") as send):
            first = writer.run(audio.observe)
            target = first.playback_target()
            self.assertIsNotNone(target)
            self.assertEqual(writer.run(audio.observe).status, audio.CARD_LOST)
            fresh, error = writer.run(audio.change_playback, target, percent=40)
            self.assertIsNotNone(error)
            self.assertNotEqual(fresh.playback_target(), target)
            send.assert_not_called()
            observed_cards[:] = [replace(card, index=5)]
            self.assertIsNone(writer.run(audio.observe).generation)
            resumed = writer.run(audio.observe)
            self.assertIsNotNone(resumed.playback_target())
        settings = resumed.card.settings | {"filter": audio.Setting("Slow", ("Slow", "Fast"), True)}
        resumed = replace(resumed, card=replace(resumed.card, settings=settings))
        after = replace(resumed, card=replace(resumed.card, settings=settings | {
            "filter": replace(settings["filter"], value="Fast"),
        }))
        with (patch.object(audio, "observe", side_effect=[resumed, after]),
              patch.object(audio, "set_alsa_setting", return_value=True) as apply):
            confirmed, message = writer.run(audio.change_setting, resumed.playback_target(), setting="filter",
                                            value="Fast")
        self.assertIsNone(message)
        self.assertEqual(confirmed.card.settings["filter"].value, "Fast")
        apply.assert_called_once()

    def test_alsa_loss_during_write_reports_unconfirmed_and_clears_readbacks(self):
        snapshot = state(generation=next(GENERATIONS))
        writer = AudioWriter()
        writer.generation = snapshot.generation
        writer.zxr_levels["old"] = 1
        target = snapshot.playback_target()
        with (patch.object(audio, "observe", return_value=snapshot),
              patch.object(audio, "set_alsa_setting",
                           side_effect=audio.mixer.CardLost(errno.ENODEV, "fixture")) as send):
            after, error = writer.run(audio.change_setting, target, setting="direct", value=True)
        self.assertIsNone(after.card)
        self.assertIn(localized("Résultat non confirmé", "Result unconfirmed"), error)
        self.assertNotEqual(writer.generation, target.generation)
        self.assertFalse(writer.zxr_levels)
        send.assert_called_once()

    def test_loss_during_readback_leaves_an_engaged_command_unconfirmed(self):
        snapshot = state(generation=next(GENERATIONS))
        writer = AudioWriter()
        writer.generation = snapshot.generation

        def observe():
            return audio.card_lost_snapshot() if apply.called else snapshot

        with (patch.object(audio, "observe", side_effect=observe),
              patch.object(audio, "set_alsa_setting", return_value=True) as apply):
            after, error = writer.run(audio.change_setting, snapshot.playback_target(), setting="direct", value=True)
        self.assertIsNone(after.card)
        self.assertIn(localized("Résultat non confirmé", "Result unconfirmed"), error)
        self.assertFalse(writer.matches(snapshot.generation))
        apply.assert_called_once()

    def test_ae7_equalizer_rechecks_route_after_element_preparation(self):
        before = state()
        settings = before.card.settings | {"eq_switch": audio.Setting(False, (False, True), True, False)}
        before = replace(before, card=replace(before.card, settings=settings))
        card = audio.boards.Card(index=2, id=before.card.alsa, model=audio.boards.MODELS["ae7"])
        handle = Mock()
        handle.set.side_effect = lambda name, value, *, write: write("ctl", "element")
        handle.write_prepared.side_effect = send_prepared
        for changed in (False, True):
            with self.subTest(changed=changed):
                fresh = replace(before, session=replace(before.session, playback_route=replace(
                    ROUTE, serial=101))) if changed else before
                writer = AudioWriter()
                writer.matches = Mock(return_value=True)
                writer.bound = Mock(return_value=nullcontext(42))
                writer.watch_mixer = Mock(return_value=6)
                writer.generation = before.generation
                writer.write_alsa_bound = lambda *args, **kw: args[4](*args[5:])
                with (patch.object(audio, "observe", return_value=fresh),
                      patch.object(audio.boards, "find_cards", return_value=[card]),
                      patch.object(audio.ae9, "reload_notice_active", return_value=False),
                      patch.object(audio, "pci_address", return_value=before.card.pci),
                      patch.object(audio.mixer, "Mixer", return_value=handle),
                      patch.object(audio.mixer, "snd_ctl_elem_write", return_value=0) as send,
                      patch.object(audio, "read_settings", return_value=settings)):
                    self.assertEqual(writer.run(audio.set_alsa_setting, before.playback_target(),
                                                "eq_switch", True, before), not changed)
                self.assertEqual(send.call_count, int(not changed))

    def test_ae7_mic_replacement_after_preparation_refuses_alsa_write(self):
        from test_mixer import mixer_snapshot

        before = mixer_snapshot()
        mic = before.capture_source("mic")
        target = mic.target
        setting = audio.Setting(False, (False, True), True)
        before = replace(before, card=replace(before.card, capture_settings={"voice": setting}))
        card = audio.boards.Card(index=2, id=target.alsa, model=audio.boards.MODELS["ae7"])
        handle = Mock()
        handle.set.side_effect = lambda name, value, *, write: write("ctl", "element")
        for changed in (False, True):
            with self.subTest(changed=changed):
                source = replace(mic, target=replace(target, serial=target.serial + 1)) if changed else mic
                fresh = replace(before, session=replace(before.session, inputs={"mic": source}))
                after = fresh if changed else replace(before, card=replace(before.card, capture_settings={
                    "voice": replace(setting, value=True)}))
                writer = AudioWriter()
                writer.bound = Mock(return_value=nullcontext(42))
                writer.watch_mixer = Mock(return_value=6)
                writer.write_alsa_bound = Mock(return_value=0)
                with (patch.object(audio, "observe", side_effect=[before, fresh, after]),
                      patch.object(audio.boards, "find_cards", return_value=[card]),
                      patch.object(audio.ae9, "reload_notice_active", return_value=False),
                      patch.object(audio, "pci_address", return_value=target.pci),
                      patch.object(audio.mixer, "Mixer", return_value=handle),
                      patch.object(audio, "read_settings", return_value={"voice": setting})):
                    _, message = writer.run(audio.change_capture, target, key="voice", value=True)
                self.assertEqual(message is not None, changed)
                self.assertEqual(writer.write_alsa_bound.call_count, int(not changed))
                if not changed:
                    self.assertIs(writer.write_alsa_bound.call_args.args[3], False)

    def test_ae7_switch_rechecks_route_clock_and_card_after_element_preparation(self):
        proof = 5, audio.rates.RatePlan(0, 0)
        before = replace(state(), clock_observation=proof)
        target = before.playback_target()
        card = audio.boards.Card(index=2, id=target.alsa, model=audio.boards.MODELS["ae7"])
        handle = Mock()
        handle.set.side_effect = lambda name, value, *, write: write("ctl", "element")
        for sample, allowed in (
                (replace(before, session=replace(before.session, playback_route=replace(ROUTE, serial=101))), False),
                (replace(before, clock_observation=(7, proof[1])), False),
                (replace(before, clock_observation=None), False),
                (audio.Snapshot(None, "Deux cartes"), False), (before, True)):
            writer = AudioWriter()
            writer.bound = Mock(return_value=nullcontext(42))
            writer.watch_mixer = Mock(return_value=6)
            writer.write_alsa_bound = Mock(return_value=0)
            with (self.subTest(allowed=allowed), patch.object(audio, "observe", return_value=sample),
                  patch.object(audio.boards, "find_cards", return_value=[card]),
                  patch.object(audio.ae9, "reload_notice_active", return_value=False),
                  patch.object(audio, "pci_address", return_value=target.pci),
                  patch.object(audio.mixer, "Mixer", return_value=handle),
                  patch.object(audio, "read_settings", return_value=before.card.settings)):
                self.assertEqual(writer.run(audio.set_alsa_setting, target, "direct", True, before), allowed)
                self.assertEqual(writer.write_alsa_bound.call_count, int(allowed))

    def test_volume_nominal_and_balance_readback(self):
        before = state()
        nominal = state(balance=(.216, .216), volume=60)
        wrong = state(balance=(.216, .027), volume=60)
        for after, expected in ((nominal, None), (wrong, "balance")):
            with (patch.object(audio, "observe", side_effect=[before, after]),
                  patch.object(audio, "write_route", return_value=None) as write):
                _, error = audio.change_playback(before.playback_target(), percent=60)
                self.assertEqual(write.call_args.args[1:3], (Operation.VOLUME, 1))
            if expected:
                self.assertIn(expected, error)
            else:
                self.assertIsNone(error)

    def test_unavailable_session_writes_have_no_cli_fallback(self):
        sample = state()
        with patch.object(audio, "observe", return_value=sample), patch.object(audio, "command") as command:
            _, error = audio.change_application(audio.StreamTarget(21, 100, 200), application="mute", value=True)
            self.assertIn(localized("flux", "stream"), error)
        command.assert_not_called()

    def test_direct_high_rate_cannot_force_reopen(self):
        before = state(rate=192000, processing="Direct")
        with (patch.object(audio, "observe", return_value=before),
              patch.object(audio, "command") as command, patch.object(audio, "change_setting") as setter):
            _, message = audio.change_processing(before.playback_target(), "SBX")
        self.assertIn(localized("chemin observé : Direct", "observed path: Direct"), message)
        command.assert_not_called()
        setter.assert_not_called()

    def test_written_switch_is_not_a_confirmed_effective_direct_path(self):
        sample = state()
        changed = replace(sample, card=replace(sample.card, processing=None,
                         settings={"direct": audio.Setting(True, (False, True), True)}))
        with (patch.object(audio, "observe", return_value=sample),
              patch.object(audio, "change_setting", return_value=(changed, None))):
            _, message = audio.change_processing(sample.playback_target(), "Direct")
        self.assertIn(localized("chemin effectif non confirmé", "effective path unconfirmed"), message)
        self.assertIn(localized("chemin effectif non confirmé", "effective path unconfirmed"), audio.treatment_display(changed.card))

    def test_sbx_write_is_refused_when_pcm_changes_during_preparation(self):
        before = state()
        card = audio.boards.Card(index=2, id=before.card.alsa, model=audio.boards.MODELS["ae7"])
        handle = Mock(controls={})
        for pcm in ((192000, 2), None):
            with (self.subTest(fresh_pcm=pcm),
                  patch.object(audio.boards, "find_cards", return_value=[card]),
                  patch.object(audio.ae9, "reload_notice_active", return_value=False),
                  patch.object(audio, "pci_address", return_value=before.card.pci),
                  patch.object(audio.mixer, "Mixer", return_value=handle),
                  patch.object(audio, "read_settings", return_value=before.card.settings),
                  patch.object(audio, "pcm_format_at", return_value=(pcm, "S32_LE" if pcm else None, True)),
                  patch.object(audio, "alsa_set") as write):
                self.assertFalse(audio.set_alsa_setting(before.playback_target(), "sbx_master", True, before))
                write.assert_not_called()

    def test_incoherent_active_profile_disarms_writes(self):
        sample = state()
        route = replace(ROUTE, profile_confirmed=False)
        sample = replace(sample, session=replace(sample.session, playback_route=route))
        self.assertFalse(audio.route_binding(sample.playback_target()))
        self.assertEqual(audio.processing_choices(sample), ())
        self.assertEqual(audio.choices_for(sample, "direct"), ())


if __name__ == "__main__":
    unittest.main()
