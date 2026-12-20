# SPDX-License-Identifier: GPL-2.0-only
"""Build the runtime payload used by both local distribution paths."""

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


def build_dependencies():
    missing = [command for command in ("cc", "pkg-config", "msgfmt") if not shutil.which(command)]
    if missing:
        raise ValueError(f"Missing build tools: {', '.join(missing)}")
    try:
        subprocess.run(["pkg-config", "--exists", "libpipewire-0.3"], check=True)
    except subprocess.CalledProcessError:
        raise ValueError("Missing PipeWire development headers (libpipewire-0.3 pkg-config)") from None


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


def build_runtime(directory):
    build_dependencies()
    for path in runtime_paths():
        source = ROOT / path
        if path.parts[:2] == ("assets", "runtime") and not source.exists():
            source = ROOT / ARTWORK / path.name
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"Runtime source missing or symlinked: {path}")
        data = source.read_bytes()
        if path == Path("python/overview.py"):
            data = data.replace(ARTWORK.encode(), b"assets/runtime")
        dest = directory / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if path == Path("open-blaster") else 0o644)
    subprocess.run([str(ROOT / "tools/construire-ecritures-audio"),
                    str(directory / "python/pipewire_writer.so")], check=True)
    locale = directory / "locale/fr/LC_MESSAGES"
    locale.mkdir(parents=True)
    catalog = locale / "openblaster.mo"
    subprocess.run(["msgfmt", "--check", "-o", str(catalog),
                    str(ROOT / "po/openblaster-python-fr.po")], check=True)
    catalog.chmod(0o644)


def desktop_entry(exec_line):
    template = (ROOT / "data/org.openblaster.OpenBlaster.desktop.in").read_bytes()
    return template.replace(b"Exec=open-blaster\n", f"Exec={exec_line}\n".encode())


def icon_bytes():
    return (ROOT / "assets/icons/open-blaster-128.png").read_bytes()
