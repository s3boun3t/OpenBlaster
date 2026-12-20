# SPDX-License-Identifier: GPL-2.0-only
"""Shared runtime paths and execution dependencies."""

from pathlib import Path
import shutil
import subprocess
import sys


if sys.version_info < (3, 14):
    raise SystemExit("Open Blaster requires system Python 3.14 or newer.")

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "org.openblaster.OpenBlaster"
DEBIAN_VERSION = (ROOT / "VERSION").read_text(encoding="ascii").strip().replace("-", "~", 1)
ICON = Path(f"icons/hicolor/128x128/apps/{APP_ID}.png")
DESKTOP = Path(f"applications/{APP_ID}.desktop")
ARTWORK = "work/sb-ui-kit-v19.5/kit/assets"


def runtime_dependencies():
    missing = [command for command in ("pw-dump", "pw-config", "pw-record", "wpctl") if not shutil.which(command)]
    if missing:
        raise ValueError(f"Missing PipeWire/WirePlumber tools: {', '.join(missing)}")
    subprocess.run([sys.executable, "-B", "-c", """
import ctypes
import cairo
import gi
import PIL
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk
if (Gtk.get_major_version(), Gtk.get_minor_version()) < (4, 22):
    raise SystemExit("GTK 4.22 or newer is required for this alpha installer")
ctypes.CDLL("libasound.so.2")
ctypes.CDLL("libpipewire-0.3.so.0")
"""], check=True)


def runtime_paths():
    return tuple(Path(line) for line in (ROOT / "packaging/runtime-files.txt").read_text().splitlines()
                 if line and not line.startswith("#"))
