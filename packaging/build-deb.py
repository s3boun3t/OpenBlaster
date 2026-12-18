#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build a native Debian package without installing it."""

import argparse
from datetime import datetime, timezone
from email.utils import format_datetime
import gzip
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from runtime import DEBIAN_VERSION, DESKTOP, ICON, ROOT, build_runtime, desktop_entry, icon_bytes


def build_package(stage, output, architecture, epoch, maintainer):
    root = stage / "root"
    usr = root / "usr"
    app = usr / "lib/open-blaster"
    build_runtime(app)
    launcher = usr / "bin/open-blaster"
    write(launcher, b"""#!/bin/sh
set -eu
prefix=$(CDPATH= cd -- "$(dirname -- "$(readlink -f -- "$0")")/.." && pwd)
exec "$prefix/lib/open-blaster/open-blaster" "$@"
""", 0o755)
    write(usr / "share" / DESKTOP, desktop_entry("open-blaster"))
    write(usr / "share" / ICON, icon_bytes())
    docs = usr / "share/doc/open-blaster"
    write(docs / "copyright", b"""Open Blaster contributors

Open Blaster's GPL-2.0-only code is licensed under the GNU GPL version 2.
See /usr/share/common-licenses/GPL-2 and the copy in the application directory.
See THIRD_PARTY_NOTICES.md for the integrated Kit, adaptations and artwork.
""")
    write(docs / "THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes())
    timestamp = format_datetime(datetime.fromtimestamp(epoch, timezone.utc))
    changelog = (f"open-blaster ({DEBIAN_VERSION}) unstable; urgency=medium\n\n"
                 f"  * Source alpha candidate.\n\n -- {maintainer}  {timestamp}\n")
    write(docs / "changelog.Debian.gz", gzip.compress(changelog.encode(), mtime=0))

    version_info = subprocess.check_output(
        ["readelf", "--version-info", str(app / "python/pipewire_writer.so")], text=True)
    versions = re.findall(r"Name: GLIBC_(\d+(?:\.\d+)+)", version_info)
    if not versions:
        raise ValueError("The Debian build requires a native glibc toolchain")
    libc = max(versions, key=lambda version: tuple(map(int, version.split("."))))
    size_kib = (sum(path.stat().st_size for path in root.rglob("*") if path.is_file()) + 1023) // 1024
    fields = f"""Package: open-blaster
Version: {DEBIAN_VERSION}
Section: sound
Priority: optional
Architecture: {architecture}
Maintainer: {maintainer}
Installed-Size: {size_kib}
Depends: python3 (>= 3.12), python3-gi, gir1.2-gtk-4.0 (>= 4.22), python3-pil, python3-gi-cairo, libasound2t64 | libasound2, libpipewire-0.3-0t64 (>= 1.6.2) | libpipewire-0.3-0 (>= 1.6.2), libc6 (>= {libc}), pipewire-bin, wireplumber
Description: GTK4 controller and diagnostics for supported Creative sound cards
 Open Blaster observes and controls qualified ALSA and PipeWire paths.
 It includes a demonstration mode. The sound-card driver is installed separately.
"""
    write(root / "DEBIAN/control", fields.encode())
    for path in (root, *root.rglob("*")):
        if path.is_dir():
            path.chmod(0o755)
        os.utime(path, (epoch, epoch))
    subprocess.run(["dpkg-deb", "--root-owner-group", "--threads-max=1", "-Zxz", "--build",
                    str(root), str(output)], env=dict(os.environ, SOURCE_DATE_EPOCH=str(epoch),
                                                     TMPDIR=str(stage)), check=True)


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="directory outside the source snapshot")
    args = parser.parse_args()
    try:
        output = args.output_dir.resolve()
        if output.is_relative_to(ROOT):
            raise ValueError("Put the package output outside the source snapshot")
        architecture = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", architecture):
            raise ValueError("Unexpected Debian architecture")
        maintainer = os.environ.get("OPENBLASTER_MAINTAINER", "s3boun3t <s3boun3t@users.noreply.github.com>")
        if not re.fullmatch(r"[^<>\x00-\x1f]+ <[^ <>\x00-\x1f]+@[^ <>\x00-\x1f]+>", maintainer):
            raise ValueError("Expected a single Debian maintainer name and email")
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "1767225600"))
        output.mkdir(parents=True, exist_ok=True)
        filename = f"open-blaster_{DEBIAN_VERSION}_{architecture}.deb"
        target = output / filename
        with TemporaryDirectory(prefix=".open-blaster-deb-", dir=output) as temp:
            stage = Path(temp)
            archive = stage / filename
            build_package(stage, archive, architecture, epoch, maintainer)
            try:
                os.link(archive, target)
            except FileExistsError:
                if target.is_symlink() or not target.is_file() or target.read_bytes() != archive.read_bytes():
                    raise ValueError(f"Refusing to overwrite an existing package: {target}") from None
        print(target)
    except (OSError, ValueError, OverflowError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
