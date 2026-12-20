# SPDX-License-Identifier: GPL-2.0-only
"""Retired GTK panels must release their controls after a refresh (use Xvfb)."""
import gc
import unittest
import weakref
from collections import Counter
from dataclasses import replace

from expected_text import localized
import audio
from overview import Gdk, Gio, GLib, Gtk, Overview


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def settle():
    context = GLib.MainContext.default()
    for _ in range(2):
        gc.collect()
        while context.pending():
            context.iteration(False)


class WidgetLifetimeTest(unittest.TestCase):
    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_eq_and_sbx_observations_keep_panels_and_images(self):
        from test_ae9_dsp import sample, changed
        from unittest.mock import patch
        app = Gtk.Application(application_id="org.openblaster.TestEffectRefresh",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        snap = sample()
        window.render(snap)
        window.present()
        for page in ("overview", "playback", "recording", "mixer", "equalizer", "sbx", "scout"):
            with self.subTest(page=page):
                window.show_page(page)
                window.render(snap)
                panes, art = window.panels, window.card_art
                connector = window.connector_art
                chart = window.eq_chart
                path = window.path_diagram
                for other in (changed(snap, eq_switch=False), sample(False), snap):
                    window.render(other)
                    self.assertIs(window.panels, panes)
                    self.assertIs(window.card_art, art)
                    self.assertIs(window.connector_art, connector)
                    self.assertIs(window.eq_chart, chart)
                    self.assertIs(window.path_diagram, path)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_repeated_observation_confirms_without_layout_or_stale_volume_snapshot(self):
        from test_write_safety import state
        from unittest.mock import patch
        app = Gtk.Application(application_id="org.openblaster.TestRepeatedObservation",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 900))
        self.addCleanup(window.close)
        with patch.object(window.playback_meter, "start"):
            window.render(state())
            self.assertIsNone(window.ready_target)
            panels = window.panels
            with patch.object(window, "view_snapshot", wraps=window.view_snapshot) as layout:
                window.render(state())
                self.assertEqual(window.ready_target, state().playback_target())
                layout.assert_not_called()
            old = weakref.ref(window.snapshot)
            window.scale.set_value(73)
            self.assertIsNotNone(window.volume_observation)
            window.discard_volume()
            window.render(state(volume=42))
            self.assertIs(window.panels, panels)
            self.assertIsNone(old())
            self.assertEqual(window.scale.get_value(), 42)
            # A normal refresh can beat the idle callback queued by drag-end.
            window.dragging = True
            window.render(state(volume=45))
            window.dragging = False
            window.render(state(volume=70))
            self.assertIsNone(window.deferred_snapshot)
            window.finish_drag_volume(False)
            self.assertEqual(window.scale.get_value(), 70)

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_leaving_help_releases_search_and_topics_without_collecting(self):
        app = Gtk.Application(application_id="org.openblaster.TestHelpLifetime",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()
        window.open_help()
        window.help_search.set_text("direct")
        self.assertTrue(any(topic.get_visible() for topic in window.help_entries.values()))
        self.assertTrue(any(not topic.get_visible() for topic in window.help_entries.values()))
        search = window.help_search.weak_ref()
        topic = next(iter(window.help_entries.values())).weak_ref()
        window.show_page("overview")
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
        self.assertIsNone(search())
        self.assertIsNone(topic())
        window.open_help()
        self.assertEqual(window.help_search.get_text(), "")
        self.assertTrue(all(topic.get_visible() for topic in window.help_entries.values()))

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_sbx_page_does_not_show_memorized_switch_as_active_without_path(self):
        app = Gtk.Application(application_id="org.openblaster.TestSbxPath",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        snapshot = audio.demo()

        for path, inactive, status in (
                (None, True, localized("Traitement non confirmé", "Processing unconfirmed")),
                (None, False, localized("Traitement non confirmé", "Processing unconfirmed")),
                ("Direct", True, "Direct"),
                ("DSP · SBX actif", False, localized("Actif", "Active"))):
            with self.subTest(path=path, inactive=inactive):
                settings = dict(snapshot.card.settings, sbx_master=audio.Setting(
                    True, (False, True), not inactive, inactive))
                card = replace(snapshot.card, key="ae7", processing=path, settings=settings)
                controls, *_ = window.render_sbx(replace(snapshot, card=card))
                widgets = list(descendants(controls))
                self.assertIn(status, [w.get_label() for w in widgets if isinstance(w, Gtk.Label)])
                toggle = next(w for w in widgets if w.has_css_class("sbx-master"))
                self.assertEqual(toggle.has_css_class("selected"), path == "DSP · SBX actif")

    @unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
    def test_refreshed_controls_are_finalized(self):
        app = Gtk.Application(application_id="org.openblaster.TestWidgetLifetime",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()

        for page in ("overview", "playback", "recording", "mixer", "equalizer", "sbx", "scout"):
            with self.subTest(page=page):
                window.show_page(page)
                settle()
                retained = {"overview": window.connector_panel, "playback": window.path_panel,
                            "recording": window.path_panel}.get(page)
                retired = [(type(widget).__name__, widget.weak_ref())
                           for widget in descendants(window.grid)
                           if widget != retained and not (retained and widget.is_ancestor(retained))]
                self.assertTrue(retired)
                window.render(window.snapshot, force=True)
                settle()
                survivors = Counter(name for name, reference in retired if reference() is not None)
                self.assertEqual(survivors, Counter())
                if retained:
                    self.assertIs(window.connector_panel if page == "overview" else window.path_panel, retained)
                    self.assertEqual(retained.get_parent(), window.grid if page == "overview" else window.identity)
