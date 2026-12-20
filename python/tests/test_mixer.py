# SPDX-License-Identifier: GPL-2.0-only
"""Mélangeur AE-7: ciblage et relecture par flux et par entrée."""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch
import unittest

from expected_text import localized
import audio
from audio_writer import AudioWriter, WriteRefused
from overview import Gdk, Gio, GLib, Gtk, Overview, application_image, installed_application_icon
from test_widget_lifetime import descendants, settle
from test_write_safety import state


CHANNELS = ("FL", "FR")


def mixer_snapshot():
    base = state()
    targets = [audio.StreamTarget(i, 100 + i, 100, base.generation) for i in (40, 41, 42)]
    apps = tuple(audio.PlaybackApplication(
        title, "AE-7", 48000, target, (.125, .0625), False, channels=CHANNELS, media_name=media,
    ) for target, title, media in zip(targets, ("Plex", "MPV", "Plex"), ("A", "B", "C"), strict=True))
    inputs = {}
    for key, slot, route in (("mic", 1, 2), ("what_u_hear", 2, None)):
        binding = audio.CaptureBinding(22, 101, 1, slot, route, "analog-input" if route else None)
        target = audio.CaptureTarget("AE7", base.card.pci, key, 29 + slot, 130 + slot, base.generation, binding)
        inputs[key] = audio.CaptureSource(target, key, "running", (.125, .0625), True, CHANNELS)
    return replace(base, session=replace(base.session, applications=apps, inputs=inputs))


def change_stream(snapshot, slot, **changes):
    entries = list(snapshot.session.applications)
    entries[slot] = replace(entries[slot], **changes)
    return replace(snapshot, session=replace(snapshot.session, applications=tuple(entries)))


class MixerTest(unittest.TestCase):
    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_application_icons_use_the_theme_desktop_and_generic_fallback(self):
        firefox = audio.PlaybackApplication("Firefox", "AE-7", None, None, desktop_id="browser")
        player = replace(firefox, title="Autre lecteur", desktop_id=None, icon_name="media-optical-symbolic")
        unknown = replace(player, title="Application sans icône", icon_name="/autre/image.png")
        app = Mock()
        app.get_id.return_value = "browser.desktop"
        app.get_display_name.return_value = firefox.title
        app.get_icon.return_value = Gio.ThemedIcon.new("media-optical-symbolic")
        installed_application_icon.cache_clear()
        self.addCleanup(installed_application_icon.cache_clear)
        with patch.object(Gio.AppInfo, "get_all", return_value=[app]):
            self.assertEqual(application_image(firefox, 28).get_gicon().get_names()[0], "media-optical-symbolic")
            self.assertEqual(application_image(player, 28).get_icon_name(), "media-optical-symbolic")
            self.assertEqual(application_image(unknown, 28).get_icon_name(), "audio-x-generic-symbolic")

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_desktop_icon_file_must_belong_to_installed_icon_directories(self):
        entry = audio.PlaybackApplication("Lecteur", "AE-7", None, None)
        app = Mock()
        app.get_display_name.return_value = entry.title
        installed_application_icon.cache_clear()
        self.addCleanup(installed_application_icon.cache_clear)
        with TemporaryDirectory() as temp:
            data = Path(temp)
            icons = data / "icons"
            icons.mkdir()
            inside, outside = icons / "player.svg", data / "other.svg"
            for path in (inside, outside):
                path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')
            linked = icons / "link.svg"
            linked.symlink_to(outside)
            with (patch.object(Gio.AppInfo, "get_all", return_value=[app]),
                  patch.object(GLib, "get_user_data_dir", return_value=temp)):
                for path in (inside, outside, linked):
                    with self.subTest(path=path.name):
                        installed_application_icon.cache_clear()
                        app.get_icon.return_value = Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
                        image = application_image(entry, 28)
                        if path == inside:
                            self.assertEqual(image.get_gicon().get_file().get_path(), str(inside))
                        else:
                            self.assertEqual(image.get_icon_name(), "audio-x-generic-symbolic")

    def test_ae7_route_keeps_separate_volume_and_mute_capabilities(self):
        sample = state()
        route = sample.session.playback_route
        for volume, mute in ((False, True), (True, False)):
            session = replace(sample.session, playback_route=replace(route, hw_volume=volume, hw_mute=mute))
            target = replace(sample, session=session).playback_target()
            self.assertEqual((target.volume, target.mute), (volume, mute))
            surround = replace(sample, session=replace(session, channels=6))
            target = surround.playback_target()
            self.assertEqual((target.volume, target.mute), (False, False))
            self.assertFalse(audio.can_balance(surround, target))

    def test_application_routed_elsewhere_is_not_targetable_even_with_same_name(self):
        analog = audio.Node(21, {"object.serial": 100}, {})
        other = audio.Node(23, {"object.serial": 110}, {})
        stream = audio.Node(40, {"object.serial": 140, "media.class": "Stream/Output/Audio",
                                 "application.name": "Plex"},
                            {"state": "running", "params": {"Props": [
                                {"channelVolumes": [0.125, 0.0625], "channelMap": ["FL", "FR"], "mute": True}
                            ]}})
        result = audio.playback_applications([stream], {40: {23}}, {21: analog, 23: other},
                                             analog, state().session.playback_route)
        self.assertIsNone(result[0].target)
        result = audio.playback_applications([stream], {40: {21}}, {21: analog, 23: other},
                                             analog, state().session.playback_route)
        self.assertEqual(result[0].target.serial, 140)
        self.assertEqual(result[0].percent, 50)
        self.assertTrue(result[0].muted)
        result = audio.playback_applications([stream], {40: {21}}, {21: analog, 23: other},
                                             analog, state().session.playback_route, {40: {21, 23}})
        self.assertIsNone(result[0].target)

    def test_old_stream_intention_is_discarded_after_reconnect(self):
        start = state()
        old = audio.StreamTarget(40, 140, 100, generation=start.generation)
        new = replace(old, generation=8)
        entry = audio.PlaybackApplication("Plex", "AE-7", 48000, new, (1., .5), False)
        fresh = replace(start, generation=8, session=replace(start.session, applications=(entry,)))
        with patch.object(audio, "observe", return_value=fresh):
            after, message = audio.change_application(old, application="mute", value=True)
        self.assertIs(after, fresh)
        self.assertIn(localized("flux", "stream"), message)

    def setUp(self):
        self.writer = AudioWriter()
        self.writer.bound = MagicMock()
        self.writer.watch_mixer = Mock(return_value=6)
        self.writer.enqueue_mixer = Mock()
        self.writer.finish = Mock()

    def measure(self, observations, change, target, **kwargs):
        # A mocked graph can move across reads while keeping the real command entry point.
        with patch.object(audio, "observe", side_effect=observations):
            return self.writer.run(change, target, **kwargs)

    def test_application_writes_exact_stream_and_leaves_other_two_alone(self):
        start = mixer_snapshot()
        selected = start.session.applications[2]
        ducked = audio.scaled_gains(selected.volumes, 60)
        end = change_stream(start, 2, volumes=ducked)
        after, error = self.measure([start, start, end], audio.change_application, selected.target,
                                    application="volume", value=60)
        self.assertIsNone(error)
        self.assertEqual(after.session.applications[:2], start.session.applications[:2])
        self.writer.bound.assert_called_once_with(7, selected.target.node_id, selected.target.serial, 0, 0)
        self.writer.watch_mixer.assert_called_once_with(self.writer.bound.return_value.__enter__.return_value,
                                                        on_route=False, watch_links=True)
        self.assertEqual(self.writer.enqueue_mixer.call_args.kwargs, {"gains": ducked, "muted": None})
        self.assertAlmostEqual(ducked[1] / ducked[0], .5)

    def test_application_mute_only_and_readback(self):
        start = mixer_snapshot()
        target = start.session.applications[0].target
        _, error = self.measure([start, start, start], audio.change_application, target,
                                application="mute", value=True)
        self.assertIn(localized("relus", "observed"), error)
        self.assertEqual(self.writer.enqueue_mixer.call_args.kwargs, {"gains": None, "muted": True})

    def test_recycled_stream_and_external_change_refuse_writes(self):
        start = mixer_snapshot()
        target = start.session.applications[0].target
        decoy = change_stream(start, 0, target=replace(target, serial=210))
        external = change_stream(start, 0, muted=True)
        notification = change_stream(start, 0, media_role="Notification")
        recycled_as_event = change_stream(decoy, 0, media_role="event")
        for changed in (decoy, external, notification, recycled_as_event):
            with self.subTest(changed=changed.session.applications[0]):
                after, error = self.measure([start, changed], audio.change_application, target,
                                            application="volume", value=60)
                self.assertIs(after, changed)
                self.assertIn(localized("changé", "changed"), error)
        self.writer.enqueue_mixer.assert_not_called()

    def test_target_loss_after_send_has_unknown_result(self):
        start = mixer_snapshot()
        target = start.session.applications[0].target
        lost = replace(start, session=replace(start.session, applications=start.session.applications[1:]))
        after, error = self.measure([start, start, lost], audio.change_application, target,
                                    application="mute", value=True)
        self.assertIs(after, lost)
        self.assertIn(localized("inconnu", "unknown"), error)

    def test_capture_volume_uses_microphone_route_and_mix_capture_node(self):
        start = mixer_snapshot()
        for key, index, slot in (("mic", 2, 1), ("what_u_hear", 0, 2)):
            with self.subTest(key=key):
                source = start.capture_source(key)
                gains = audio.scaled_gains(source.gains, 60)
                end = replace(start, session=replace(start.session, inputs=dict(start.session.inputs, **{
                    key: replace(source, gains=gains),
                })))
                after, error = self.measure([start, start, end], audio.change_capture, source.target,
                                            key="volume", value=60)
                self.assertIsNone(error)
                self.assertEqual(after.capture_source(key).muted, True)
                self.assertEqual(self.writer.enqueue_mixer.call_args.args[2:], (index, slot))
                self.assertEqual(self.writer.enqueue_mixer.call_args.kwargs, {"gains": gains, "muted": None})
                other = "mic" if key != "mic" else "what_u_hear"
                self.assertEqual(after.capture_source(other), start.capture_source(other))

    def test_capture_mute_and_profile_change(self):
        start = mixer_snapshot()
        mic = start.capture_source("mic")
        for after, message in ((replace(mic, muted=False), None), (
                replace(mic, target=replace(mic.target, binding=replace(mic.target.binding, profile=2))), localized("inconnu", "unknown"))):
            snapshot = replace(start, session=replace(start.session, inputs=dict(start.session.inputs, mic=after)))
            _, error = self.measure([start, start, snapshot], audio.change_capture, mic.target,
                                    key="mute", value=False)
            if message:
                self.assertIn(message, error)
            else:
                self.assertIsNone(error)
            self.assertEqual(self.writer.enqueue_mixer.call_args.kwargs, {"gains": None, "muted": False})

    def test_zero_round_trip_keeps_balance_until_target_or_channel_map_changes(self):
        start = mixer_snapshot()
        target = start.session.applications[0].target
        silent = change_stream(start, 0, volumes=(0., 0.))
        end = change_stream(start, 0, volumes=audio.scaled_gains((.125, .0625), 60))
        for snapshot in (start, silent):
            audio.remember_mixer_balances(self.writer, snapshot)
        _, error = self.measure([silent, silent, end], audio.change_application, target,
                                application="volume", value=60)
        self.assertIsNone(error)
        gains = self.writer.enqueue_mixer.call_args.kwargs["gains"]
        self.assertAlmostEqual(gains[1] / gains[0], .5)
        remapped = change_stream(silent, 0, channels=("FR", "FL"))
        audio.remember_mixer_balances(self.writer, remapped)
        self.assertNotIn(target, self.writer.mixer_balances)

    def test_close_after_permission_check_blocks_actual_mixer_send(self):
        writer = AudioWriter()
        writer.lib = Mock()
        writer.lib.ob_pw_prepare_mixer.side_effect = lambda _: (writer.stop_admission(), 0)[1]
        with self.assertRaisesRegex(WriteRefused, "fermeture"):
            writer.enqueue_mixer(42, 0, 0, 0, gains=None, muted=True)
        writer.lib.ob_pw_enqueue_mixer.assert_not_called()
        writer.lib.ob_pw_unlock.assert_called_once_with(42)

    def test_master_mute_confirms_pipewire_and_alsa_switch(self):
        start = mixer_snapshot()
        end = replace(start, card=replace(start.card, master_enabled=False),
                      session=replace(start.session, volume=(100, True)))
        with (patch.object(audio, "observe", side_effect=[start, end]),
              patch.object(audio, "write_route", return_value=None) as emit):
            _, error = audio.change_playback(start.playback_target(), muted=True)
        self.assertIsNone(error)
        self.assertEqual(emit.call_args.args[1], audio.Operation.MUTE)


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class MixerGtkTest(unittest.TestCase):
    def test_all_controls_and_external_readback_across_pages(self):
        app = Gtk.Application(application_id="org.openblaster.TestMixer", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        window.worker = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()
        window.queue_request = Mock()
        initial = mixer_snapshot()
        readonly = audio.PlaybackApplication("Autre sortie", "HDMI", 48000, None, (.125, .125), False, serial=300)
        initial = replace(initial, session=replace(initial.session, applications=(*initial.session.applications, readonly)))
        window.ready_target = window.sample_target = initial.playback_target()
        window.render(initial, force=True)
        window.show_page("mixer")

        def widget(name):
            return next(item for item in descendants(window.grid) if item.get_name() == f"audio-control-{name}")

        expected = {
            "sortie-mute": (initial.playback_target(), {"muted": True}),
            "capture-mic-mute": (initial.capture_target("mic"), {"capture_key": "mute", "value": False}),
            "capture-what_u_hear-mute": (initial.capture_target("what_u_hear"),
                                        {"capture_key": "mute", "value": False}),
            "flux-mute-140": (initial.session.applications[0].target, {"application": "mute", "value": True}),
            "flux-mute-141": (initial.session.applications[1].target, {"application": "mute", "value": True}),
            "flux-mute-142": (initial.session.applications[2].target, {"application": "mute", "value": True}),
        }
        for name, (target, kwargs) in expected.items():
            with self.subTest(name=name):
                button = widget(name)
                self.assertTrue(button.is_sensitive())
                button.emit("clicked")
                window.queue_request.assert_called_with(target, **kwargs)
        window.queue_request.reset_mock()

        controls = [widget(key) for key in ("sortie-volume", "capture-mic-volume", "capture-what_u_hear-volume",
                                             "flux-volume-140", "flux-volume-141", "flux-volume-142")]
        self.assertTrue(all(control.is_sensitive() for control in controls))
        disabled = widget("flux-volume-300")
        self.assertFalse(disabled.is_sensitive())
        # Two keyboard changes within the debounce interval make one command.
        with patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
            controls[3].set_value(63)
            controls[3].set_value(67)
            callback = timer.call_args.args[1]
            GLib.source_remove(window.level_timers[controls[3]])
            callback()
        window.queue_request.assert_called_once_with(initial.session.applications[0].target,
                                                     application="volume", value=67)
        window.queue_request.reset_mock()

        # A second fader must leave the first fader's timer and destination intact.
        with patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
            controls[3].set_value(60)
            controls[4].set_value(70)
            self.assertNotEqual(window.level_timers[controls[3]], window.level_timers[controls[4]])
            for control, invocation in zip(controls[3:5], timer.call_args_list, strict=True):
                GLib.source_remove(window.level_timers[control])
                invocation.args[1]()
        self.assertEqual([call.args[0] for call in window.queue_request.call_args_list],
                         [entry.target for entry in initial.session.applications[:2]])
        self.assertEqual([call.kwargs["value"] for call in window.queue_request.call_args_list], [60, 70])
        window.queue_request.reset_mock()

        fresh = change_stream(initial, 0, volumes=(.343, .1715), muted=True)
        fresh = change_stream(fresh, 3, volumes=(.216, .216), muted=True)
        mic = replace(fresh.capture_source("mic"), gains=(.216, .108), muted=False)
        fresh = replace(fresh, session=replace(fresh.session, volume=(75, True),
                                               inputs=dict(fresh.session.inputs, mic=mic)))
        window.render(fresh)
        self.assertIs(widget("flux-volume-300"), disabled)
        self.assertEqual([control.get_value() for control in controls], [75, 60, 50, 70, 50, 50])
        self.assertEqual(disabled.get_value(), 60)
        self.assertIn(localized("Rétablir", "Unmute"), widget("flux-mute-300").get_tooltip_text())
        window.show_page("overview")
        self.assertEqual(widget("flux-volume-140").get_value(), 70)
        window.show_page("recording")
        self.assertEqual(widget("capture-mic-volume").get_value(), 60)
        self.assertIn(localized("Couper", "Mute"), widget("capture-mic-mute").get_tooltip_text())
        window.queue_request.assert_not_called()
