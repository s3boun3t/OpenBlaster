# SPDX-License-Identifier: GPL-2.0-only
"""Materialize and verify private build trees. Never invoke an installer."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime  # noqa: E402
import build_proof  # noqa: E402

ROOT = runtime.ROOT
APP = Path("usr/lib/open-blaster")
LIB = Path("python/pipewire_writer.so")
MO = Path("locale/fr/LC_MESSAGES/openblaster.mo")
TESTS = Path("python/tests")
LAUNCH = b'''#!/bin/sh
set -eu
prefix=$(CDPATH= cd -- "$(dirname -- "$(readlink -f -- "$0")")/.." && pwd)
exec "$prefix/lib/open-blaster/open-blaster" "$@"
'''


def read(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing or symlinked input: {path}")
    return path.read_bytes()


def products(build, *, installed=False):
    read(ROOT / "packaging/runtime-files.txt")
    if not installed:
        for kind in build_proof.PRODUCERS:
            build_proof.verify(build, kind)
    files = {}
    for path in runtime.runtime_paths():
        if path.is_absolute() or ".." in path.parts or path in files or path in (LIB, MO):
            raise ValueError(f"Invalid runtime entry: {path}")
        source = ROOT / ("packaging/app-launcher.sh" if path == Path("open-blaster") else path)
        if path.parts[:2] == ("assets", "runtime") and not source.exists():
            if source.resolve() != source:
                raise ValueError(f"Symlinked artwork: {source}")
            source = ROOT / runtime.ARTWORK / path.name
        data = read(source)
        if path == Path("python/overview.py"):
            data = data.replace(runtime.ARTWORK.encode(), b"assets/runtime")
            if b"assets/runtime" not in data:
                raise ValueError("Unexpected artwork layout")
        files[path] = data, 0o755 if path == Path("open-blaster") else 0o644
    files[LIB] = read(build / LIB), 0o755
    peq = Path("python/peq.py")
    template, mode = files[peq]
    marker = b"@NATIVE_SHA256@"
    if template.count(marker) != 1:
        raise ValueError("Missing or ambiguous PEQ library fingerprint")
    files[peq] = template.replace(marker, sha256(files[LIB][0]).hexdigest().encode()), mode
    files[MO] = read(build / (MO if installed else Path("po/openblaster.mo"))), 0o644
    return files


def desktop(files):
    result = {APP / path: entry for path, entry in files.items()}
    result[Path("usr/bin/open-blaster")] = LAUNCH, 0o755
    result[Path("usr/share") / runtime.ICON] = files[Path("assets/icons/open-blaster-128.png")]
    result[Path("usr/share") / runtime.DESKTOP] = read(ROOT / "data" / (runtime.DESKTOP.name + ".in")), 0o644
    return result


def fixtures():
    for pattern in ("*.py", "ae9_controls.json", "run-isolated.sh", "fixtures/pipewire/*"):
        for path in (ROOT / TESTS).glob(pattern):
            if path.name not in ("test_distribution.py", "check_build_proof.py"):
                yield path.relative_to(ROOT)
    for name in ("SbAe9-Kit-main.zip", "SbAe9-SBC-main.zip"):
        if (ROOT / name).exists():
            yield Path(name)


def fingerprint(data, mode):
    return [sha256(data).hexdigest(), mode]


def replace(path, data, mode):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        os.fchmod(tmp.fileno(), mode)
    os.replace(tmp.name, path)


def sync(directory, files, *, verify):
    # The receipt is generated from the single runtime list. Never trust it for paths.
    receipt = directory.with_suffix(".json")
    if directory.is_symlink() or receipt.is_symlink():
        raise ValueError(f"Symlinked build destination: {directory}")
    previous = {}
    if receipt.exists():
        previous = json.loads(read(receipt))
        if not isinstance(previous, dict) or not previous:
            raise ValueError(f"Invalid build receipt: {receipt}")
    expected = {str(p): fingerprint(*entry) for p, entry in files.items()}
    parents = {parent for p in files for parent in p.parents}
    actual = {}
    payload = {}
    for path in directory.rglob("*"):
        rel = path.relative_to(directory)
        if path.is_symlink():
            raise ValueError(f"Symlink in build tree: {path}")
        if path.is_dir() and rel in parents:
            continue
        if rel not in files or not path.is_file():
            raise ValueError(f"Foreign or obsolete file, use a fresh build directory: {path}")
        payload[rel] = read(path), stat.S_IMODE(path.stat().st_mode)
        actual[str(rel)] = fingerprint(*payload[rel])
        if actual[str(rel)] != previous.get(str(rel)):
            raise ValueError(f"Unowned or modified file: {path}")
    if verify:
        if actual != expected or previous != expected:
            raise ValueError(f"Stale or incomplete tree: {directory}")
        return payload
    for rel, entry in files.items():
        if actual.get(str(rel)) != expected[str(rel)]:
            path = directory / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            replace(path, *entry)
    if previous != expected:
        replace(receipt, json.dumps(expected, sort_keys=True, indent=2).encode(), 0o644)


def distribution_files(build=None):
    """Read the exact verified bytes. Only implicit builds may run Meson."""
    if build is None:
        with TemporaryDirectory(prefix="open-blaster-build-") as temp:
            subprocess.run(["meson", "setup", temp, str(ROOT), "--wrap-mode=nodownload"],
                           stdout=sys.stderr, check=True)
            subprocess.run(["meson", "compile", "-C", temp, "stage"], stdout=sys.stderr, check=True)
            return distribution_files(Path(temp))

    build = build.absolute()
    if build.resolve(strict=True) != build:
        raise ValueError(f"Expected a build directory without symlinks: {build}")
    info = build / "meson-info"
    try:
        directories = json.loads(read(info / "meson-info.json"))["directories"]
        options = {item["name"]: item["value"] for item in json.loads(read(info / "intro-buildoptions.json"))}
        machines = json.loads(read(info / "intro-machines.json"))
        if (directories["source"] != str(ROOT) or directories["build"] != str(build)
                or machines["host"] != machines["build"] or machines["host"]["cpu"] != os.uname().machine
                or options["buildtype"] != "release" or options["debug"] or options["b_sanitize"]):
            raise ValueError("Expected this checkout's native Meson release build")

    except (KeyError, TypeError) as error:
        raise ValueError(f"Invalid Meson metadata in {info}") from error
    return sync(build / "stage", desktop(products(build)), verify=True)


def main(build, action, *args):
    # Normalize directory modes even when invoked with a restrictive umask.
    os.umask(0o022)
    build = Path(build).absolute()
    if not build.is_dir() or build.resolve(strict=True) != build:
        raise ValueError(f"Expected a Meson build directory without symlinks: {build}")
    files = products(build)
    sync(build / "stage", desktop(files), verify=action != "stage")
    if action == "stage":
        return
    if action == "launch":
        launcher = build / "stage" / "usr/bin/open-blaster"
        os.execv(launcher, [str(launcher), *args])
    # Use the verified private installation as the input to the test tree.
    files = {path: (read(build / "stage" / APP / path), mode)
             for path, (_, mode) in files.items()}
    tests = build / "test-root"
    for path in fixtures():
        files[path] = read(ROOT / path), 0o755 if path.suffix == ".sh" else 0o644
    sync(tests, files, verify=action != "test-root")
    if action == "check-products":
        os.execv(sys.executable, [sys.executable, "-IB", str(tests / TESTS / "check_build.py"),
                                  str(build / LIB), str(build / "po/openblaster.mo")])
    if action == "run":
        for path in (LIB, MO):
            print(tests / path, sha256(files[path][0]).hexdigest(), flush=True)
        os.execv("/usr/bin/bash", ["bash", str(tests / TESTS / "run-isolated.sh"), "meson", *args])


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError) as error:
        raise SystemExit(f"{error} (configure and compile the Meson build first)") from None
