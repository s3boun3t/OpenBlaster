# SPDX-License-Identifier: GPL-2.0-only
"""Load, edit, save and reopen settings on a private GTK display."""
import json
import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from overview import Gdk, Gio, GLib, Gtk, Overview, stat
from appearance import scheme_for
import audio
import i18n
import rate_preferences as rates
import sbx_profiles
from test_widget_lifetime import descendants, settle
from test_write_safety import state


class SchemeTest(unittest.TestCase):
    def test_system_prefers_explicit_gtk_scheme_then_named_dark_variant(self):
        scheme = Gtk.InterfaceColorScheme
        props = SimpleNamespace(gtk_interface_color_scheme=scheme.UNSUPPORTED,
                                gtk_theme_name="Mint-Y-Dark-Aqua", gtk_application_prefer_dark_theme=False)
        settings = SimpleNamespace(props=props)
        self.assertEqual(scheme_for("system", settings), scheme.DARK)
        self.assertEqual(scheme_for("light", settings), scheme.LIGHT)
        props.gtk_interface_color_scheme = scheme.LIGHT
        self.assertEqual(scheme_for("system", settings), scheme.LIGHT)
        self.assertEqual(scheme_for("dark", settings), scheme.DARK)
        props.gtk_interface_color_scheme = scheme.DEFAULT
        props.gtk_theme_name = "Default"
        self.assertEqual(scheme_for("system", settings), scheme.LIGHT)


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class OverviewPreferencesTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.configure)
        self.enterContext(patch.dict(os.environ, {"LANGUAGE": "fr"}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = directory / "open-blaster" / "preferences.json"
        self.path.parent.mkdir()
        self.enterContext(patch.object(GLib, "get_user_config_dir", return_value=str(directory)))
        self.refresh = self.enterContext(patch.object(Overview, "refresh"))
        self.clock = self.enterContext(patch("audio.change_playback_rate"))
        self.app = Gtk.Application(application_id=f"org.openblaster.TestCorruptPreferences.{self._testMethodName}",
                                   flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register())
        settings = Gtk.Settings.get_default()
        animations = settings.get_property("gtk-enable-animations")
        self.addCleanup(settings.set_property, "gtk-enable-animations", animations)

    def test_explicit_capture_selection_is_restored_per_card_without_audio_write(self):
        from test_ae9_capture import sample
        from recording_meter import RecordingMeter
        self.enterContext(patch.object(RecordingMeter, "start"))
        writer = self.enterContext(patch.object(audio, "change_capture"))
        snap = sample()
        other = replace(snap, card=replace(snap.card, pci="0000:08:00.0", alsa="AE9-2"))
        window = Overview(self.app, False, (960, 1040))
        self.addCleanup(window.close)
        window.render(snap)
        self.assertEqual(window.capture_key, "line")
        window.show_page("recording")
        window.select_capture(None, "optical")
        window.render(other)
        self.assertEqual(window.capture_key, "line")
        window.select_capture(None, "mic")
        window.close()

        reopened = Overview(self.app, False, (960, 1040))
        self.addCleanup(reopened.close)
        reopened.render(snap)
        self.assertEqual(reopened.capture_key, "optical")
        self.assertEqual(reopened.snapshot.session.default_capture, "line")
        reopened.render(other)
        self.assertEqual(reopened.capture_key, "mic")
        missing = replace(snap, card=replace(snap.card, capture_formats={
            k: v for k, v in snap.card.capture_formats.items() if k != "optical"}),
            session=replace(snap.session, inputs={
                k: v for k, v in snap.session.inputs.items() if k != "optical"}))
        reopened.render(missing)
        self.assertEqual(reopened.capture_key, "line")
        self.assertIsNone(reopened.listen_cancel)
        writer.assert_not_called()

    def test_select_and_remove_sbx_profiles_with_equal_values_after_relaunch(self):
        self.path.write_text(json.dumps({"language": "fr", "future": 42}))
        base = state(processing="DSP · SBX actif")
        values = sbx_profiles.settings_for(sbx_profiles.BUILTIN[0], audio.SBX_EFFECTS, audio.EQ_BAND_KEYS)
        settings = base.card.settings | {key: audio.Setting(value, (value,), True) for key, value in values.items()}
        settings["sbx_master"] = audio.Setting(True, (False, True), True)
        level = "sbx_surround_level"
        settings[level] = audio.Setting(values[level], tuple(range(101)), True)

        def observed(delta=0):
            current = settings | {level: replace(settings[level], value=values[level] - delta)}
            return replace(base, card=replace(base.card, settings=current))

        def open_sbx():
            window = Overview(self.app, False, (960, 850))
            self.addCleanup(window.close)
            window.render(observed())
            window.render(observed())
            window.show_page("sbx")
            window.present()
            return window

        def menu():
            return next(widget for widget, _ in window.capture_widgets
                        if widget.get_name() == "audio-control-sbx-profile")

        def selected():
            return menu().get_child().get_first_child().get_label()

        def choose(name):
            selector = menu()
            selector.popup()
            button = next(widget for widget in descendants(selector.get_popover())
                          if isinstance(widget, Gtk.Button) and isinstance(widget.get_child(), Gtk.Label)
                          and widget.get_child().get_label() == name)
            self.assertTrue(button.is_sensitive())
            button.emit("clicked")
            settle()

        def personal_button(name):
            expander = next(widget for widget in descendants(window.grid)
                            if isinstance(widget, Gtk.Expander) and "profils personnels" in widget.get_label())
            expander.set_expanded(True)
            return next(widget for widget in descendants(expander)
                        if isinstance(widget, Gtk.Button) and widget.get_label() == name)

        def save(name):
            button = personal_button("Enregistrer le profil SBX")
            entry = next(widget for widget in descendants(window.grid) if isinstance(widget, Gtk.Entry))
            entry.set_text(name)
            self.assertTrue(button.is_sensitive())
            button.emit("clicked")

        def remove():
            return personal_button("Retirer le profil personnel")

        def stored():
            return json.loads(self.path.read_text())

        window = open_sbx()
        with patch.object(window, "queue_request") as queue:
            for name in ("Copie", "Copie bis"):
                save(name)
                self.assertIn(name, stored()["sbx_profiles"])
                self.assertEqual(selected(), name)
                self.assertTrue(remove().is_sensitive())
            window.render(observed(1))
            save("Unique")
            self.assertEqual(selected(), "Unique")
            window.render(observed(2))
            self.assertEqual(selected(), "Réglage manuel")
            self.assertFalse(remove().is_sensitive())
            queue.assert_not_called()
        window.close()

        window = open_sbx()
        with patch.object(window, "queue_request") as queue:
            self.assertEqual(selected(), "Par défaut")
            self.assertFalse(remove().is_sensitive())
            choose("Copie bis")
            self.assertEqual(selected(), "Copie bis")
            choose("Copie")
            self.assertEqual(selected(), "Copie")
            self.assertTrue(remove().is_sensitive())
            before = self.path.read_bytes()
            with patch.object(Path, "replace", side_effect=OSError("fixture: écriture refusée")):
                save("Échec")
                remove().emit("clicked")
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(window.preferences, stored())
            self.assertEqual(selected(), "Copie")
            remove().emit("clicked")
            self.assertEqual(set(stored()["sbx_profiles"]), {"Copie bis", "Unique"})
            choose("Copie bis")
            remove().emit("clicked")
            self.assertEqual(set(stored()["sbx_profiles"]), {"Unique"})
            self.assertEqual(stored()["future"], 42)
            self.assertFalse(remove().is_sensitive())
            queue.assert_not_called()
            choose("Unique")
            queue.assert_called_once_with(window.ready_target, profile=stored()["sbx_profiles"]["Unique"])
            window.render(observed(1))
            self.assertEqual(selected(), "Unique")
            self.assertTrue(remove().is_sensitive())

    def test_language_is_saved_and_applied_on_relaunch(self):
        self.path.write_text(json.dumps({"theme": "dark", "future": 42}))
        window = Overview(self.app, False, (960, 850))
        self.addCleanup(window.close)
        window.show_page("settings")
        window.present()
        selector = next(widget for widget in descendants(window.grid)
                        if isinstance(widget, Gtk.MenuButton)
                        and widget.get_child().get_first_child().get_label() == "Système"
                        and any(isinstance(option, Gtk.Button) and option.get_child()
                                and isinstance(option.get_child(), Gtk.Label)
                                and option.get_child().get_label() == "English"
                                for option in descendants(widget.get_popover())))
        selector.popup()
        option = next(widget for widget in descendants(selector.get_popover())
                      if isinstance(widget, Gtk.Button) and isinstance(widget.get_child(), Gtk.Label)
                      and widget.get_child().get_label() == "English")
        option.emit("clicked")
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
        self.assertEqual(json.loads(self.path.read_text())["language"], "en")
        self.assertEqual(window.nav_buttons["playback"].get_child().get_last_child().get_label(), "Lecture")
        window.close()
        reopened = Overview(self.app, False, (960, 850))
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.nav_buttons["playback"].get_child().get_last_child().get_label(), "Playback")
        self.assertEqual(reopened.preferences["theme"], "dark")
        self.assertEqual(reopened.preferences["future"], 42)
        self.assertIn("Casque", reopened.output_buttons)
        self.assertEqual(reopened.output_buttons["Casque"].get_child().get_last_child().get_label(), "Headphones")
        self.assertIn("Enceintes", reopened.output_buttons)
        observed = stat("Lecture", "Enceintes", translate_title=False)
        self.assertEqual(observed.get_first_child().get_label(), "Lecture")
        self.assertEqual(observed.get_last_child().get_label(), "Enceintes")

        sample = state(rate=44100)
        sample = replace(sample, session=replace(sample.session, applications=(
            audio.PlaybackApplication("Lecture", "AE-7", rate=44100, target=None),
        )))
        with patch.object(reopened.playback_meter, "start"), patch.object(reopened.meter, "start"):
            reopened.render(sample, force=True)
            for page, expected in (
                ("overview", {"Output level", "44.1 kHz · 2 channels · PipeWire 44.1 kHz"}),
                ("playback", {"Analog output", "Left/right balance", "Front left"}),
                ("recording", {"Recording source", "Input level"}),
                ("mixer", {"Analog", "Stream destination", "Lecture"}),
                ("equalizer", {"Equalizer"}),
                ("sbx", {"SBX effects"}),
                ("scout", {"Playback processing", "Analog output", "Speakers"}),
            ):
                with self.subTest(page=page):
                    reopened.show_page(page)
                    labels = {widget.get_label() for widget in descendants(reopened.grid)
                              if isinstance(widget, Gtk.Label)}
                    self.assertLessEqual(expected, labels)
            self.assertEqual(reopened.snapshot.session.playback_route.output, "Enceintes")
        self.clock.assert_not_called()

    def test_theme_selection_persists_without_rebuilding_or_changing_the_desktop(self):
        self.path.write_text(json.dumps({"future": [1], "meter_rate": "eco", "theme": []}))
        settings = Gtk.Settings.get_default()
        scheme = settings.props.gtk_interface_color_scheme
        window = Overview(self.app, False, (960, 850))
        self.addCleanup(window.close)
        window.show_page("settings")
        window.present()
        selector = next(widget for widget in descendants(window.grid)
                        if isinstance(widget, Gtk.MenuButton)
                        and widget.get_child().get_first_child().get_label() == "Système")
        face = selector.get_child().get_first_child()
        footer = window.footer

        def pick(name):
            selector.popup()
            option = next(widget for widget in descendants(selector.get_popover())
                          if widget.has_css_class("audio-option") and widget.get_child().get_label() == name)
            option.emit("clicked")
            context = GLib.MainContext.default()
            while context.pending():
                context.iteration(False)

        with patch.object(Path, "replace", side_effect=PermissionError("fixture")):
            pick("Sombre")
        self.assertEqual(face.get_label(), "Système")
        self.assertNotIn("theme", window.preferences)
        with patch.object(window, "render") as render:
            for title, choice in (("Sombre", "dark"), ("Clair", "light"), ("Sombre", "dark")):
                pick(title)
                self.assertEqual(face.get_label(), title)
                self.assertTrue(selector.is_ancestor(window.grid))
                self.assertIs(window.footer, footer)
                self.assertEqual(json.loads(self.path.read_text()),
                                 {"theme": choice, "future": [1], "meter_rate": "eco"})
                self.assertEqual(window.colors["panel"][0] < .1, choice == "dark")
                self.assertEqual(settings.props.gtk_interface_color_scheme, scheme)
            render.assert_not_called()
        window.close()
        self.assertFalse(window.appearance.handlers)
        reopened = Overview(self.app, False, (960, 850))
        self.addCleanup(reopened.close)
        reopened.present()
        self.assertEqual(reopened.appearance.choice, "dark")
        self.assertEqual(reopened.playback_meter.sample_interval, 500_000)
        self.assertEqual(tuple(round(x * 255) for x in reopened.colors["blue"]), (114, 173, 255))
        self.clock.assert_not_called()

    def test_system_scheme_recolors_mapped_icons_and_respects_explicit_choice(self):
        settings = Gtk.Settings.get_default()
        scheme = Gtk.InterfaceColorScheme
        self.addCleanup(settings.set_property, "gtk-interface-color-scheme",
                        settings.props.gtk_interface_color_scheme)
        settings.props.gtk_interface_color_scheme = scheme.LIGHT
        window = Overview(self.app, True, (1360, 900))
        self.addCleanup(window.close)
        window.present()
        icon = next(widget for widget in descendants(window.grid)
                    if isinstance(widget, Gtk.Image) and getattr(widget, "ob_svg", None))
        original = icon.get_paintable()
        self.assertIsInstance(original, Gtk.Svg)
        settings.props.gtk_interface_color_scheme = scheme.DARK
        self.assertIsNot(icon.get_paintable(), original)
        self.assertEqual(tuple(round(x * 255) for x in window.colors["green"]), (84, 223, 57))
        window.appearance.apply(window, "dark")
        settings.props.gtk_interface_color_scheme = scheme.LIGHT
        self.assertIsNot(icon.get_paintable(), original)
        window.appearance.apply(window, "system")
        self.assertIs(icon.get_paintable(), original)
        self.assertFalse(self.path.exists())

    def test_invalid_values_recover_and_the_setting_is_saved_and_reapplied(self):
        for invalid in ([], {}, None):
            with self.subTest(invalid=invalid):
                self.path.write_text(json.dumps({
                    "meter_rate": invalid, "last_page": invalid, "startup": "last",
                    "scout_key": "J", "future": {"data": [1]}, "motion": "system",
                    "rate_preferences": {"ae7": {"rate": None}, "zxr": {"rate": 0, "quantum": 1024}},
                }))
                window = Overview(self.app, False, (960, 850))
                try:
                    self.assertEqual(window.page, "overview")
                    self.assertEqual(window.meter.sample_interval, 125_000)
                    window.show_page("settings")
                    motion = next(widget for widget in descendants(window.grid)
                                  if isinstance(widget, Gtk.MenuButton)
                                  and widget.get_child().get_first_child().get_label() == "Suivre le système")
                    window.present()
                    motion.popup()
                    entry = next(widget for widget in descendants(motion.get_popover())
                                 if widget.has_css_class("audio-option")
                                 and widget.get_child().get_label() == "Réduire les animations")
                    entry.emit("clicked")
                    context = GLib.MainContext.default()
                    while context.pending():
                        context.iteration(False)
                    self.assertEqual(window.preferences["motion"], "reduce")
                    self.assertFalse(Gtk.Settings.get_default().get_property("gtk-enable-animations"))
                    self.assertEqual(window.meter.sample_interval, 125_000)
                    self.assertIsNone(rates.for_card(window.preferences, "ae7").rate)
                    self.assertEqual(rates.for_card(window.preferences, "zxr").rate, 0)
                    self.assertEqual(window.preferences["future"], {"data": [1]})
                    self.assertEqual(window.preferences["scout_key"], "J")
                    before = self.path.read_bytes()
                    with patch.object(Path, "replace", side_effect=PermissionError("fixture")):
                        self.assertFalse(window.save_preference("motion", "system"))
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertEqual(window.preferences["motion"], "reduce")
                    self.assertEqual(list(self.path.parent.iterdir()), [self.path])
                finally:
                    window.close()
                reopened = Overview(self.app, False, (960, 850))
                try:
                    self.assertEqual(reopened.preferences["motion"], "reduce")
                    self.assertEqual(reopened.playback_meter.sample_interval, 125_000)
                finally:
                    reopened.close()
        self.clock.assert_not_called()

    def test_invalid_json_syntax_starts_without_restoring_a_page(self):
        self.path.write_text("{", encoding="utf-8")
        window = Overview(self.app, False, (960, 850))
        try:
            self.assertEqual(window.page, "overview")
            self.assertEqual(window.preferences, {})
            self.assertEqual(window.meter.sample_interval, 125_000)
        finally:
            window.close()
        self.clock.assert_not_called()
