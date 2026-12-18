# SPDX-License-Identifier: GPL-2.0-only
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import i18n
import help_text
from overview import Gdk, Gio, Gtk, Overview
from appearance import Scheme
from test_widget_lifetime import settle


class LanguageSelectionTest(unittest.TestCase):
    def test_explicit_and_system_languages(self):
        for choice, system, expected in (
            ("fr", "en_US", "fr"), ("en", "fr_FR", "en"),
            ("system", "fr_FR.UTF-8", "fr"), ("system", "en-US", "en"),
            ("system", "de_DE", "en"), ("system", "de:fr", "fr"), ("other", "fr_FR", "en"),
        ):
            with self.subTest(choice=choice, system=system):
                self.assertEqual(i18n.language_for(choice, system), expected)

    def test_no_system_locale_falls_back_to_english(self):
        with patch.dict(i18n.os.environ, {}, clear=True):
            self.assertEqual(i18n.language_for("system"), "en")

    def test_system_uses_messages_environment_before_ctype(self):
        with patch.dict(i18n.os.environ, {"LANGUAGE": "fr:en", "LC_CTYPE": "en_US",
                                         "LANG": "en_US"}, clear=True):
            self.assertEqual(i18n.language_for("system"), "fr")

    def test_missing_catalog_falls_back_to_source(self):
        with patch.object(i18n, "LOCALE_DIR", "/nonexistent"):
            self.assertEqual(i18n.translation("fr").gettext("Headphones"), "Headphones")


class HelpTranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.configure("system")

    def test_help_keeps_topics_and_destinations_across_languages(self):
        i18n.configure("fr")
        french = help_text.groups()
        i18n.configure("en")
        english = help_text.groups()
        def identities(groups):
            return [(key, page) for _, entries in groups for key, _, page, _ in entries]
        self.assertEqual(identities(french), identities(english))
        self.assertEqual(len(identities(english)), 30)
        self.assertEqual(english[0][1][0][1], "Getting started and detection")
        self.assertEqual(french[0][1][0][1], "Premiers pas et détection")
        self.assertIn("what u hear", help_text.search_key(english[2][1][0][1]))
        self.assertIn("what u hear", help_text.search_key(french[2][1][0][1]))

    def test_help_counts_follow_catalog_plural_rules(self):
        for language, expected in (("en", ("1 topic available", "2 topics available")),
                                   ("fr", ("1 rubrique disponible", "2 rubriques disponibles"))):
            i18n.configure(language)
            result = tuple(i18n.ngettext_text("{count} topic available", "{count} topics available", n)
                           .format(count=n) for n in (1, 2))
            self.assertEqual(result, expected)


@unittest.skipUnless(Gdk.Display.get_default(), "GTK display required")
class ApplicationVersionTest(unittest.TestCase):
    def test_information_shows_separate_application_and_module_versions(self):
        app = Gtk.Application(application_id="org.openblaster.TestApplicationVersion",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.addCleanup(i18n.configure)
        version = (Path(__file__).resolve().parents[2] / "VERSION").read_text(encoding="ascii").strip()
        for language, version_label, driver_label in (
            ("en", "Open Blaster version", "Loaded module version"),
            ("fr", "Version d’Open Blaster", "Version du module chargé"),
        ):
            with self.subTest(language=language), patch.dict(os.environ, {"LANGUAGE": language}):
                window = Overview(app, True, (1100, 900))
                try:
                    window.present()
                    settle()
                    window.card_info.set_active(True)
                    for theme, scheme in (("light", Scheme.LIGHT), ("dark", Scheme.DARK)):
                        with self.subTest(theme=theme):
                            window.appearance.apply(window, theme)
                            settle()
                            self.assertEqual(window.appearance.provider.props.prefers_color_scheme, scheme)
                            info = window.card_info.get_next_sibling().get_child()
                            fields = {}
                            row = info.get_first_child()
                            while row:
                                title, reading = row.get_first_child(), row.get_last_child()
                                if isinstance(title, Gtk.Label) and isinstance(reading, Gtk.Box):
                                    fields[title.get_text()] = reading.get_first_child().get_text()
                                row = row.get_next_sibling()
                            self.assertEqual(fields.get(version_label), version)
                            self.assertEqual(fields.get(driver_label), window.snapshot.card.driver)
                finally:
                    window.close()
                    settle()
