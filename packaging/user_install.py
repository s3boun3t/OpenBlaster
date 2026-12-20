# SPDX-License-Identifier: GPL-2.0-only
"""Install the built application without claiming files outside its manifest."""

import argparse
import errno
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile

from meson_stage import APP, distribution_files
from runtime import APP_ID, DESKTOP, ICON, runtime_dependencies


MANIFEST = ".installed-files.json"


def directory(path, create=False):
    for parent in (*reversed(path.parents), path):
        try:
            mode = parent.lstat().st_mode
        except FileNotFoundError:
            if not create:
                return
            parent.mkdir(exist_ok=True)
            mode = parent.lstat().st_mode
        if not stat.S_ISDIR(mode):
            raise ValueError(f"Expected a directory, without symlinks: {parent}")


def contents(path):
    directory(path.parent)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f"Expected a regular file, without symlinks: {path}")
        return stream.read(), stat.S_IMODE(mode)


def write(path, previous, next_file):
    if contents(path) != previous:
        raise ValueError(f"File changed during the operation: {path}")
    if next_file is None:
        path.unlink()
        return
    directory(path.parent, create=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            data, mode = next_file
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            if previous is None:
                os.link(temporary, path)
            else:
                temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def apply_changes(changes):
    applied = []
    try:
        for path, previous, next_file in changes:
            if previous != next_file:
                write(path, previous, next_file)
                applied.append((path, next_file, previous))
    except (OSError, ValueError):
        for path, previous, next_file in reversed(applied):
            try:
                write(path, previous, next_file)
            except (OSError, ValueError) as error:
                print(f"Rollback incomplete: {error}", file=sys.stderr)
        raise


def destinations(data, launcher, keys):
    result = {"launcher": launcher, "desktop": data / DESKTOP, "icon": data / ICON}
    for key in keys:
        if key in result:
            continue
        path = Path(key)
        if (len(path.parts) < 2 or path.parts[0] != "app" or path.is_absolute()
                or ".." in path.parts or path.as_posix() != key or MANIFEST in path.parts):
            raise ValueError("Invalid path in the Open Blaster manifest")
        result[key] = data / "open-blaster" / Path(*path.parts[1:])
    return result


def read_installation(manifest, data, launcher):
    manifest_file = contents(manifest)
    if manifest_file is None:
        return None, {}
    record = json.loads(manifest_file[0])
    if (not isinstance(record, dict) or record.get("application") != APP_ID
            or record.get("launcher") != str(launcher) or record.get("data") != str(data)
            or not isinstance(record.get("files"), dict)
            or not all(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
                       for digest in record["files"].values())):
        raise ValueError("Invalid Open Blaster manifest or different installation paths")
    return manifest_file, record["files"]


def previous_files(paths, owned, pending):
    found = {}
    for name in sorted(owned.keys() | pending.keys()):
        file = contents(paths[name])
        if file is not None and sha256(file[0]).hexdigest() != owned.get(name):
            raise ValueError(f"Refusing an unowned or modified file: {paths[name]}")
        found[name] = file
    return found


def planned_files(payload, launcher, app):
    files = {f"app/{path.relative_to(APP)}": entry
             for path, entry in payload.items() if path.is_relative_to(APP)}
    script = f'#!/bin/sh\nexec {shlex.quote(str(app / "open-blaster"))} "$@"\n'
    files["launcher"] = script.encode(), 0o755
    desktop, mode = payload[Path("usr/share") / DESKTOP]
    if desktop.count(b"Exec=open-blaster\n") != 1:
        raise ValueError("Unexpected desktop launcher")
    files["desktop"] = desktop.replace(b"Exec=open-blaster\n", f'Exec="{launcher}"\n'.encode()), mode
    files["icon"] = payload[Path("usr/share") / ICON]
    return files


def operate(action, data, launcher, build=None):
    app = data / "open-blaster"
    directory(app)
    manifest = app / MANIFEST
    if action == "uninstall" and not manifest.exists() and not manifest.is_symlink():
        return
    directory(data, create=action == "install")
    lock = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old_manifest, owned = read_installation(manifest, data, launcher)
        if action == "install":
            runtime_dependencies()
            pending = planned_files(distribution_files(build), launcher, app)
        else:
            pending = {}
        paths = destinations(data, launcher, owned.keys() | pending.keys())
        before = previous_files(paths, owned, pending)
        changes = [(paths[key], value, pending.get(key)) for key, value in before.items()]
        new_manifest = None
        if action == "install":
            record = {"application": APP_ID, "data": str(data), "launcher": str(launcher),
                      "files": {key: sha256(value[0]).hexdigest() for key, value in pending.items()}}
            new_manifest = (json.dumps(record, sort_keys=True, indent=2) + "\n").encode(), 0o644
        if old_manifest or new_manifest:
            changes.append((manifest, old_manifest, new_manifest))
        apply_changes(changes)
        if action == "uninstall":
            parents = {parent for key in owned for parent in paths[key].parents if parent.is_relative_to(app)}
            for path in sorted(parents, key=lambda item: (-len(item.parts), item)):
                try:
                    path.rmdir()
                except OSError as error:
                    if error.errno not in (errno.ENOENT, errno.ENOTEMPTY):
                        raise
    finally:
        os.close(lock)


def absolute(value):
    path = Path(value)
    if (not path.is_absolute() or path == Path("/") or ".." in path.parts
            or re.search(r'["\\$%\x00-\x1f`]', str(path))):
        raise ValueError("Use an absolute installation path without shell or desktop field codes")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("--prefix", help="use bin and share under an absolute prefix")
    parser.add_argument("--build-dir", type=Path, help="reuse a verified Meson release build for installation")
    args = parser.parse_args()
    if args.action == "uninstall" and args.build_dir is not None:
        parser.error("--build-dir is for installation only")
    try:
        if args.prefix:
            prefix = absolute(args.prefix)
            data, launcher = prefix / "share", prefix / "bin/open-blaster"
        else:
            home = absolute(Path.home())
            data = absolute(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
            launcher = home / ".local/bin/open-blaster"
        operate(args.action, data, launcher, args.build_dir)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Dependency check or build failed (exit {error.returncode}).\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Open Blaster: {args.action} complete")


if __name__ == "__main__":
    main()
