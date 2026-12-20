# SPDX-License-Identifier: GPL-2.0-only
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import patch, MagicMock

import audio
from cards import ae9
from test_ae9_capture import sample
from test_ae9_master import master_state


def with_voice(snap, **values):
    settings = dict(snap.card.capture_settings)
    for key, value in values.items():
        settings[key] = replace(settings[key], value=value)
    return replace(snap, card=replace(snap.card, capture_settings=settings))


def headphones():
    snap = master_state(sample(), 9)
    route = replace(snap.session.ae9_analog_route, output="Casque", name="creative-ae9-headphones")
    settings = dict(snap.card.settings, line_virtual=audio.Setting(False, (False, True), True),
                    direct=audio.Setting(False, (False, True), True))
    capture = dict(snap.card.capture_settings, phantom=audio.Setting(False, (False, True), False),
                   mic_volume=replace(snap.card.capture_settings["mic_volume"], value=50))
    return replace(snap, card=replace(snap.card, output="Casque", requested_output="Casque",
                                      settings=settings, capture_settings=capture, pcm_confirmed=True),
                   session=replace(snap.session, ae9_analog_route=route))


class CrystalVoiceTest(TestCase):
    def test_exact_enumerations(self):
        for key, count in (("mic_eq", 12), ("morph", 18)):
            name, kind = ae9.CAPTURE_CONTROLS[key]
            choices = ae9.VOICE_CHOICES[key]
            ctl = audio.mixer.Control(90, name, kind, items=list(choices))
            self.assertEqual(len(choices), count)
            self.assertTrue(ae9.scalar_descriptor(key, ctl))
            self.assertFalse(ae9.scalar_descriptor(key, replace(ctl, items=list(reversed(choices)))))

    def test_master_and_rate_transition(self):
        snap = sample()
        self.assertEqual(audio.capture_choices(snap, "echo"), ())
        active = with_voice(snap, voice=True, echo=True)
        self.assertEqual(audio.capture_choices(active, "echo"), (False, True))
        self.assertEqual(ae9.capture_rates("mic", active.card.capture_settings), (48000,))
        off = with_voice(active, voice=False)
        self.assertTrue(off.card.capture_settings["echo"].value)
        self.assertEqual(ae9.capture_rates("mic", off.card.capture_settings), (48000, 96000))
        formats = dict(off.card.capture_formats, mic=((96000, 2), "S32_LE"))
        fast = replace(off, card=replace(off.card, capture_formats=formats))
        self.assertEqual(audio.capture_choices(fast, "voice"), (False,))
        self.assertFalse(audio.ae9_capture_allowed(fast, fast.capture_target("mic"), "voice", True))
        self.assertTrue(audio.ae9_capture_allowed(off, off.capture_target("mic"), "voice", True))
        self.assertNotEqual(audio.ae9_voice_basis(active), audio.ae9_voice_basis(off))

    def test_monitor_requires_explicit_session_and_headphones(self):
        snap = headphones()
        self.assertTrue(audio.ae9_listen_basis(snap))
        self.assertEqual(audio.ae9_listen_modes(snap), ("hardware", "software"))
        self.assertFalse(audio.ae9_capture_allowed(snap, snap.capture_target("mic"), "monitor", True))
        active = with_voice(snap, monitor=True)
        self.assertEqual(audio.ae9_listen_modes(active), ())
        self.assertEqual(audio.capture_choices(active, "monitor"), (False,))
        for invalid in (master_state(snap, 30), replace(snap, session=replace(snap.session, ae9_mic_feedback=True)),
                        replace(snap, card=replace(snap.card, output="Enceintes")), with_voice(snap, phantom=True)):
            self.assertFalse(audio.ae9_listen_modes(invalid))

    def test_direct_and_cancelled_session(self):
        snap = headphones()
        settings = dict(snap.card.settings, direct=audio.Setting(True, (False, True), True))
        direct = replace(snap, card=replace(snap.card, settings=settings))
        self.assertEqual(audio.ae9_listen_modes(direct), ("software",))
        cancel = Event()
        cancel.set()
        writer = MagicMock()
        token = audio.CURRENT.set(writer)
        try:
            with patch.object(audio, "observe", return_value=snap), patch.object(audio, "listen_process") as launch:
                _, error = audio.run_ae9_listen(snap.capture_target("mic"), "hardware", cancel,
                                                audio.ae9_listen_basis(snap), lambda mode: None)
                self.assertTrue(error)
                launch.assert_not_called()
        finally:
            audio.CURRENT.reset(token)

    def test_feedback_graph(self):
        snap = headphones()
        mic = snap.capture_target("mic").node_id
        from types import SimpleNamespace
        record = SimpleNamespace(id=50, props={"client.id": 12, "media.class":"Stream/Input/Audio"})
        player = SimpleNamespace(id=51, props={"client.id": 12, "media.class":"Stream/Output/Audio"})
        sink = snap.playback_target().route.node_id
        self.assertTrue(audio.mic_feedback(snap.session.inputs, [record, player], {mic:{50},51:{sink}}, {sink}, None))
        self.assertFalse(audio.mic_feedback(snap.session.inputs, [record], {mic:{50}}, {sink}, None))

    def test_gtk_voice_controls_and_cancelled_confirmation(self):
        from test_ae9_outputs import Gtk, Gio, Overview
        app = Gtk.Application(application_id="org.openblaster.TestAe9Voice",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win = Overview(app, True, (1920,1080))
        self.addCleanup(win.close)
        for meter in (win.meter, win.playback_meter, win.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        snap = with_voice(headphones(), voice=True, echo=True)
        win.render(snap)
        win.render(replace(snap))
        win.show_page("recording")
        win.select_capture(None, "mic")
        from test_widget_lifetime import descendants, settle
        from expected_text import localized
        menu = next(w for w in descendants(win.grid) if w.get_name() == "audio-control-mic-monitoring")
        self.assertIsInstance(menu, Gtk.MenuButton)
        options = {w.get_child().get_label(): w for w in descendants(menu.get_popover())
                   if w.has_css_class("audio-option")}
        self.assertEqual(tuple(options), (localized("Désactivé", "Disabled"),
                                         localized("Matériel (DSP)", "Hardware (DSP)"),
                                         localized("Logiciel (PipeWire)", "Software (PipeWire)")))
        self.assertIsNone(win.listen_cancel)
        token = win.listen_cancel = Event()
        win.listen_mode = "software"
        win.render(snap)
        self.assertEqual(menu.get_child().get_first_child().get_label(),
                         localized("Logiciel (PipeWire)", "Software (PipeWire)"))
        options[localized("Désactivé", "Disabled")].emit("clicked")
        settle()
        self.assertTrue(token.is_set())
        win.listen_cancel = win.listen_mode = None
        win.render(snap)
        win.show_page("mixer")
        self.assertFalse(any(w.get_name() == "audio-control-mic-monitoring" for w in descendants(win.grid)))
        win.show_page("recording")
        controls = {w.get_name():w for w,_ in win.capture_widgets}
        self.assertTrue(controls["audio-control-capture-echo"].get_sensitive())
        panels = win.panels
        win.render(with_voice(snap, voice=False))
        self.assertEqual(win.panels, panels)
        self.assertFalse(controls["audio-control-capture-echo"].get_sensitive())
        with (patch.object(Gtk, "AlertDialog") as dialog, patch.object(win, "queue_request") as queue):
            dialog.return_value.choose_finish.return_value = 1
            win.request_listen("hardware")
            queue.assert_not_called()
            win.select_capture(None,"line")
            dialog.return_value.choose.call_args.args[-1](dialog.return_value,None)
            queue.assert_not_called()
        cancel = win.listen_cancel = Event()
        win.show_page("overview")
        self.assertTrue(cancel.is_set())

    def test_external_voice_change_before_dispatch(self):
        before = with_voice(sample(), voice=True, echo=True)
        changed = with_voice(before, smart=True)
        writer = MagicMock()
        token = audio.CURRENT.set(writer)
        try:
            with patch.object(audio, "observe", return_value=changed), patch.object(audio, "change_ae9_scalar") as send:
                _, error = audio.change_capture(before.capture_target("mic"), key="echo", value=False,
                                                 voice_expected=audio.ae9_voice_basis(before))
                self.assertTrue(error)
                send.assert_not_called()
        finally:
            audio.CURRENT.reset(token)

    def test_hardware_session_stops_only_its_own_activation(self):
        first = headphones()
        target = first.capture_target("mic")
        active = with_voice(first, monitor=True)
        writer = MagicMock()
        writer.closing.is_set.return_value = False
        token = audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset, token)
        for emitted in (True, False):
            with self.subTest(emitted=emitted):
                cancel = Event()

                def change(*args, **kwargs):
                    if emitted:
                        audio.LISTEN_EMITTED.get().set()
                        return active, None
                    return active, "External monitor already active"

                with (patch.object(audio, "observe", side_effect=[first, first]),
                      patch.object(audio, "ae9_dsp_path_ready", return_value=True),
                      patch.object(audio, "alsa_target_card", return_value=MagicMock()),
                      patch.object(audio.mixer, "Mixer") as mixer,
                      patch.object(audio, "change_capture", side_effect=change),
                      patch.object(audio, "stop_owned_monitor") as stop,
                      patch.object(audio, "listen_process") as player):
                    _, error = audio.run_ae9_listen(target, "hardware", cancel, audio.ae9_listen_basis(first),
                                                    lambda mode: cancel.set())
                    self.assertEqual(error is None, emitted)
                    self.assertEqual(stop.call_count, int(emitted))
                    player.assert_not_called()
                    mixer.return_value.close.assert_called_once()

    def test_software_listening_releases_both_clients_on_link_loss(self):
        first = headphones()
        ready = replace(first, card=replace(first.card, pcm=(48000, 2), pcm_endpoint="pcm0p"),
                        session=replace(first.session, ae9_test_links=("FL", "FR")))
        lost = replace(ready, session=replace(ready.session, ae9_test_links=()))
        recorder, player = MagicMock(), MagicMock()
        recorder.poll.return_value = player.poll.return_value = None
        writer = MagicMock()
        writer.closing.is_set.return_value = False
        token = audio.CURRENT.set(writer)
        try:
            with (patch.object(audio, "observe", side_effect=[first, ready, lost, first]),
                  patch.object(audio, "listen_process", side_effect=[recorder, player]),
                  patch.object(audio, "Thread"), patch.object(audio.Snapshot, "ae9_capture_reader_state", return_value=True),
                  patch.object(audio, "stop_owned_monitor") as stop):
                started = MagicMock()
                _, error = audio.run_ae9_listen(first.capture_target("mic"), "software", Event(),
                                                audio.ae9_listen_basis(first), started)
                self.assertTrue(error)
                started.assert_called_once_with("software")
                stop.assert_not_called()
                for proc in (recorder, player):
                    proc.kill.assert_called_once()
                    proc.wait.assert_called_once()
                recorder.stdout.close.assert_called_once()
                player.stdin.close.assert_called_once()
        finally:
            audio.CURRENT.reset(token)
