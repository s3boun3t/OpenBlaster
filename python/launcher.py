# SPDX-License-Identifier: GPL-2.0-only
"""Keep the standalone version query independent of GTK and ALSA."""
import sys
from pathlib import Path


if sys.version_info < (3, 14):
    raise SystemExit("Open Blaster requires system Python 3.14 or newer.")

APP_VERSION = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="ascii").strip()


if __name__ == "__main__":
    print(f"Open Blaster {APP_VERSION}")
