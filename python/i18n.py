# SPDX-License-Identifier: GPL-2.0-only
"""Application translations without changing the process or audio locale."""
import gettext
import os
from pathlib import Path


LOCALE_DIR = Path(__file__).resolve().parents[1] / "locale"
SUPPORTED = ("en", "fr")


def language_for(choice, system_language=None):
    """Resolve an application preference, falling back to English."""
    if choice in SUPPORTED:
        return choice
    if choice != "system":
        return "en"
    if system_language is None:
        system_language = (os.environ.get("LANGUAGE") or os.environ.get("LC_ALL")
                           or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "")
    for candidate in (system_language or "").split(":"):
        language = candidate.split(".", 1)[0].split("@", 1)[0]
        language = language.replace("-", "_").split("_", 1)[0].lower()
        if language in SUPPORTED:
            return language
    return "en"


def translation(choice="system", system_language=None):
    language = language_for(choice, system_language)
    return gettext.translation("openblaster", localedir=LOCALE_DIR,
                               languages=[language], fallback=True)


_current = gettext.NullTranslations()


def configure(choice="system", system_language=None):
    global _current
    try:
        _current = translation(choice, system_language)
    except OSError:
        _current = gettext.NullTranslations()


def gettext_text(message):
    return _current.gettext(message)


def ngettext_text(singular, plural, count):
    return _current.ngettext(singular, plural, count)


def pgettext_text(context, message):
    return _current.pgettext(context, message)


configure()
