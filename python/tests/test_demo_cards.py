# SPDX-License-Identifier: GPL-2.0-only
"""Demonstration cards never acquire a live audio target."""
from contextlib import ExitStack
from dataclasses import replace
import os
import unittest
from unittest.mock import patch

import audio
import i18n
from overview import (
    CONNECTOR_MAPS, DRAWING_AVAILABLE, Gdk, Gio, Gtk, NAV_PAGES, Overview,
    ae9_acm_bounds, ae9_acm_labels, display_text,
)
from recording_meter import RecordingMeter
from test_widget_lifetime import descendants, settle


class DemoSnapshotTest(unittest.TestCase):
    def test_reads_model_specific_observations_without_admitting_targets(self):
        for key in ("zxr", "ae7", "ae9"):
            with self.subTest(model=key):
                snapshot = audio.demo(key)
                self.assertEqual(snapshot.card.key, key)
                self.assertIsNone(snapshot.playback_target())
                self.assertIsNone(snapshot.capture_target("mic"))
                self.assertIsNone(audio.optical_target(snapshot))
                self.assertEqual(audio.processing_choices(snapshot), ())
                self.assertFalse(any(setting.writable for setting in (
                    *snapshot.card.settings.values(), *snapshot.card.capture_settings.values())))
                self.assertTrue(all(entry.target is None for entry in snapshot.session.applications))
                self.assertEqual("phantom" in snapshot.card.capture_settings, key == "ae9")
                self.assertEqual("line" in snapshot.card.capture_formats, key != "ae7")
                if key != "ae9":
                    self.assertEqual(snapshot.card.settings["speakers"].value, "2.1" if key == "zxr" else "2.0")
                    self.assertEqual(snapshot.session.analog_pcm, "0")
        with self.assertRaises(ValueError):
            audio.demo("ae5")


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class DemoCardTest(unittest.TestCase):
    def setUp(self):
        self.app = Gtk.Application(application_id="org.openblaster.TestDemoCards",
                                   flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register())
        self.addCleanup(i18n.configure)

    @staticmethod
    def selector(window):
        return next((widget for widget in descendants(window.grid)
                     if widget.get_name() == "demo-card-selector"), None)

    def choose(self, selector, name):
        selector.popup()
        option = next(widget for widget in descendants(selector.get_popover())
                      if isinstance(widget, Gtk.Button) and isinstance(widget.get_child(), Gtk.Label)
                      and widget.get_child().get_label() == name)
        self.assertTrue(option.get_sensitive())
        option.emit("clicked")

    def test_missing_card_keeps_overview_and_disarms_hardware(self):
        window = Overview(self.app, True, (1460, 900))
        self.addCleanup(window.close)
        window.present()
        settle()
        window.show_page("overview")
        window.render(audio.Snapshot(None, "Unsupported card", simulated=True), force=True)
        settle()
        self.assertTrue(window.panels)
        self.assertTrue(all(panel.get_mapped() for panel in window.panels))
        self.assertIsNone(window.ready_target)
        self.assertFalse(window.scale.is_sensitive())
        self.assertFalse(window.mute.is_sensitive())
        self.assertTrue(window.nav_buttons["help"].is_sensitive())
        unavailable = window.capture_display(window.snapshot)[4]
        labels = [w.get_label() for w in descendants(window.panels[2]) if isinstance(w, Gtk.Label)]
        self.assertEqual(labels.count(unavailable), 1)

    def test_selects_all_cards_in_settings_and_updates_every_page_without_io(self):
        labels = {"ae9": "Sound Blaster AE-9", "ae7": "Sound Blaster AE-7", "zxr": "Sound Blaster ZxR"}
        for language, theme, title in (("fr", "dark", "Carte simulée"), ("en", "light", "Simulated card")):
            with self.subTest(language=language), patch.dict(os.environ, {"LANGUAGE": language}), ExitStack() as stack:
                forbidden = ((audio, "observe"), (audio, "command"), (audio.mixer, "Mixer"),
                             (RecordingMeter, "start"), (Overview, "read_preferences"),
                             (Overview, "save_preference"))
                for owner, method in forbidden:
                    stack.enter_context(patch.object(owner, method, side_effect=AssertionError(method)))
                window = Overview(self.app, True, (1460, 900))
                stack.callback(window.close)
                self.assertEqual(window.snapshot.card.key, "ae9")
                window.present()
                settle()
                window.appearance.apply(window, theme)
                preferences = window.preferences.copy()
                window.show_page("settings")
                menu = self.selector(window)
                self.assertIsNotNone(menu)
                self.assertIn(title, [widget.get_label() for widget in descendants(window.grid)
                                      if isinstance(widget, Gtk.Label)])

                # Switch repeatedly in the same GTK turn, including a return to the initial card.
                self.choose(menu, labels["ae7"])
                self.assertEqual(window.snapshot.card.key, "ae7")
                self.choose(menu, labels["ae9"])
                self.choose(menu, labels["zxr"])
                settle()
                self.assertEqual(window.snapshot.card.key, "zxr")
                self.assertIs(self.selector(window), menu)
                for key in ("zxr", "ae7", "ae9"):
                    if window.snapshot.card.key != key:
                        self.choose(self.selector(window), labels[key])
                        settle()
                    self.assertEqual(window.page, "settings")
                    self.assertEqual(window.snapshot.card.key, key)
                    self.assertEqual(self.selector(window).get_child().get_first_child().get_label(), labels[key])
                    self.assertTrue(window.snapshot.simulated)
                    self.assertIsNone(window.ready_target)
                    self.assertIsNone(window.ready_optical)
                    self.assertIsNone(window.snapshot.capture_meter_target("mic"))
                    self.assertIsNone(window.worker)
                    self.assertFalse(window.scale.get_sensitive())
                    self.assertEqual(window.appearance.choice, theme)
                    self.assertEqual(window.preferences, preferences)
                    self.assertEqual(window.path_view, "analog")
                    self.assertEqual(window.capture_key, "mic")
                    self.assertTrue(window.follow_capture)
                    self.assertIsNone(window.selected_mix_card)
                    self.assertEqual(window.balance, {})
                    self.assertIsNone(window.meter.trace_target)
                    self.assertFalse(window.meter.trace)

                    for page in NAV_PAGES.values():
                        window.show_page(page)
                        self.assertEqual(window.snapshot.card.key, key)
                        self.assertIn(labels[key], [widget.get_label() for widget in descendants(window.identity)
                                                    if isinstance(widget, Gtk.Label)])
                        self.assertEqual(self.selector(window) is not None, page == "settings")
                        if page == "overview":
                            self.assertEqual(window.connector_model, key)
                        if key == "zxr" and page == "playback":
                            window.path_buttons["optical"].emit("clicked")
                        if key == "zxr" and page == "recording":
                            window.capture_source_buttons["what_u_hear"].emit("clicked")
                    window.show_page("settings")
                    if key == "zxr":
                        self.assertEqual(window.path_view, "optical")
                        self.assertEqual(window.capture_key, "what_u_hear")
                        zxr_source = window.snapshot.capture_source("mic")
                        window.meter.select_history_target(zxr_source.target)
                        window.meter.trace.append((0, -24., window.meter.sample_interval, True))

    def test_real_session_has_no_demo_selector_even_with_a_simulated_snapshot(self):
        with patch.object(Overview, "refresh"), patch.object(Overview, "load_preferences", return_value={}):
            window = Overview(self.app, False, (1460, 900))
            self.addCleanup(window.close)
            window.show_page("settings")
            self.assertIsNone(self.selector(window))
            window.render(audio.demo(), force=True)
            self.assertIsNone(self.selector(window))

    def test_ae9_demo_connectors_show_confirmed_routes_without_measuring(self):
        headset = audio.demo()
        speaker_settings = headset.card.settings | {"speakers": audio.Setting("2.0", (), False)}
        # A pending headphones request can coexist with the fixture's applied speaker output.
        speakers = replace(headset, card=replace(headset.card, output="Enceintes", settings=speaker_settings))
        optical = replace(headset, card=replace(
            headset.card, pcm=None, optical_pcm=((48000, 2), "S32_LE"),
            ae9_optical_pcm_audio=True, ae9_running_pcms=frozenset(("pcm4p",))),
            session=replace(headset.session, monitor=None, playback_active=False, default_output="analogique",
                            optical_node=22, optical_sink="AE-9 · S/PDIF", optical_rate=48000, optical_format="S32LE",
                            optical_running=True, ae9_optical_monitor=replace(
                                headset.session.monitor, serial=122, route="demo-ae9-spdif"),
                            applications=(replace(headset.session.applications[0], sink_nodes=(22,),
                                                  destination="AE-9 · S/PDIF"),)))
        for language, theme, expected in (
                ("fr", "dark", ("Casque 3,5 mm", "RCA avant", "prise non confirmée")),
                ("en", "light", ("3.5 mm headphones", "front RCA", "jack unconfirmed"))):
            with self.subTest(language=language), patch.dict(os.environ, {"LANGUAGE": language}):
                window = Overview(self.app, True, (1920, 1080))
                try:
                    window.present()
                    settle()
                    window.appearance.apply(window, theme)
                    for snapshot, rca, spdif in ((headset, False, None),
                                                 (speakers, True, None), (optical, None, True)):
                        window.render(snapshot)
                        ports = window.connector_states("ae9")
                        self.assertEqual(ports["front_l"], (False, None, None, rca))
                        self.assertEqual(ports["front_r"], (False, None, None, rca))
                        self.assertEqual(ports["optical_out"][3], spdif)
                        self.assertIsNone(ports["optical_out"][1])
                        self.assertEqual(ports["acm_hp35"], (None, None, True, None))
                        self.assertEqual(ports["acm_hp63"], (None, None, None, None))
                        self.assertIsNone(window.optical_meter.requested)
                        self.assertIsNone(window.playback_meter.requested)
                        labels = [widget.get_label() for widget in descendants(window.connector_panel)
                                  if isinstance(widget, Gtk.Label)]
                        self.assertNotIn(f"3. {expected[0]}", labels)
                        descriptions = [widget.get_tooltip_text() or ""
                                        for widget in descendants(window.connector_art)
                                        if widget.has_css_class("connector-figure")]
                        self.assertTrue(any(expected[0] in text for text in descriptions))
                        self.assertFalse(any("PCM 0" in text for text in labels))
                        if rca is True or snapshot is headset:
                            window.show_page("diagnostic")
                            detail = expected[1] if rca else expected[2]
                            self.assertTrue(any(detail in widget.get_label() for widget in descendants(window.panels[1])
                                                if isinstance(widget, Gtk.Label)))
                            window.show_page("overview")
                        if spdif:
                            self.assertIn("PCM 4 · 48 kHz · S32_LE",
                                          [w.get_label() for w in descendants(window.grid)
                                           if isinstance(w, Gtk.Label)])
                finally:
                    window.close()

    @unittest.skipUnless(DRAWING_AVAILABLE, "Cairo requis")
    def test_ae9_acm_draws_six_separate_labels_and_keeps_both_markers(self):
        import cairo

        window = Overview(self.app, True, (1920, 1080))
        self.addCleanup(window.close)
        window.present()
        settle()
        _, crop, ports = CONNECTOR_MAPS["ae9"][1]
        x, _, art_width, art_height = crop
        states = window.connector_states("ae9")
        for language in ("fr", "en"):
            i18n.configure(language)
            for width, height in ((310, 248), (320, 248), (500, 248), (562, 322)):
                with self.subTest(language=language, width=width):
                    cr = cairo.Context(cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None))
                    with patch.object(window, "draw_connector_marker", wraps=window.draw_connector_marker) as marker:
                        window.draw_connector_jacks(cr, width, height, crop, ports, states, acm=True)
                    self.assertEqual(marker.call_count, 12)
                    bounds = ae9_acm_bounds(width, height, art_width, art_height)
                    groups = (ports[:4], ports[4:])
                    for (left, _top, w, _h), group in zip(bounds, groups):
                        centers = tuple(left + (port[2] - x) * w / art_width for port in group)
                        labels = ae9_acm_labels(cr, width, centers, (display_text(port[1]) for port in group))
                        self.assertEqual(len(labels), len(group))
                        previous_end = 0
                        for port, (label_x, size, lines) in zip(group, labels):
                            self.assertGreaterEqual(label_x, previous_end + 1)
                            previous_end = label_x + size
                            self.assertLessEqual(previous_end, width - 1)
                            self.assertLessEqual(len(lines), 2)
                            self.assertEqual(" ".join(lines).replace("\u00a0", " "), display_text(port[1]))
                            self.assertTrue(all(not line.endswith(("3,5", "6,35", "3.5", "6.35"))
                                                for line in lines))
                    for port, presence, usage in zip(ports, marker.call_args_list[::2], marker.call_args_list[1::2]):
                        self.assertEqual(presence.args[3:], (states[port[0]][2], window.colors["accent"]))
                        self.assertEqual(usage.args[3:], (states[port[0]][3], window.colors["activity"]))
                        self.assertLess(presence.args[2], usage.args[2])

    @unittest.skipUnless(os.environ.get("OPENBLASTER_TEST_XVFB") == "1", "Affichage X11 privé requis")
    def test_ae9_pci_and_acm_remain_side_by_side_without_rebuilding_the_figure(self):
        from test_gtk_resize import pump_until, x11_resizer

        window = Overview(self.app, True, (1920, 1080))
        self.addCleanup(window.close)
        window.present()
        grid = window.connector_art
        with x11_resizer(window) as resize:
            pump_until(lambda: grid.get_width() > 0 and grid.get_child_at(1, 0) is not None)
            acm = grid.get_child_at(1, 0)
            self.assertTrue(acm.grab_focus())
            description = acm.get_tooltip_text()
            self.assertTrue(description)
            resize(1000, 780)
            pump_until(lambda: grid.get_child_at(1, 0) is acm)
            self.assertIs(window.get_focus(), acm)
            self.assertEqual(acm.get_tooltip_text(), description)
            resize(3440, 1440)
            pump_until(lambda: grid.get_child_at(1, 0) is acm)
            self.assertIs(window.get_focus(), acm)
