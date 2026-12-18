# SPDX-License-Identifier: GPL-2.0-only
"""Use Xvfb to check an extracted Debian runtime as an ordinary user."""

import os
from pathlib import Path
import stat
import sys


def main(app_root):
    if os.geteuid() == 0:
        raise SystemExit("Run this regression as an ordinary user")
    catalog = app_root / "locale/fr/LC_MESSAGES/openblaster.mo"
    mode = stat.S_IMODE(catalog.stat().st_mode)
    if mode != 0o644:
        raise SystemExit(f"French catalog mode: {mode:04o}, expected 0644")

    os.environ["LANGUAGE"] = "fr"
    sys.path.insert(0, str(app_root / "python"))
    from overview import Gio, GLib, Gtk, Overview
    import i18n

    if i18n.LOCALE_DIR != app_root / "locale":
        raise SystemExit("The application loaded code outside the extracted runtime")
    app = Gtk.Application(application_id="org.openblaster.TestInstalledCatalog",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    if not app.register():
        raise SystemExit("Could not register the simulated application")
    window = Overview(app, True, (1100, 900))
    loop = GLib.MainLoop()
    GLib.timeout_add(200, loop.quit)
    window.present()
    try:
        loop.run()
        window.card_info.set_active(True)
        if window.card_info.get_child().get_first_child().get_text() != "Informations":
            raise SystemExit("The information disclosure was not translated")
        first = window.card_info.get_next_sibling().get_child().get_first_child()
        label = first.get_first_child().get_text()
        version = first.get_last_child().get_first_child().get_text()
        if label != "Version d’Open Blaster" or version != (app_root / "VERSION").read_text().strip():
            raise SystemExit(f"Unexpected translated version row: {label!r}, {version!r}")
        print(f"UID {os.geteuid()} · catalog {mode:04o} · {label} {version}")
    finally:
        window.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
