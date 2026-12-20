# SPDX-License-Identifier: GPL-2.0-only
"""Independent expected strings for the two system-language test runs."""
import i18n


def localized(fr, en):
    return fr if i18n.language_for("system") == "fr" else en
