# SPDX-License-Identifier: GPL-2.0-only
"""Bind native Meson products to the exact source snapshots used by Ninja."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
RECIPES = ("VERSION", "meson.build", "python/meson.build", "po/meson.build",
           "packaging/build_proof.py")
PRODUCERS = {
    "native": (("python/pipewire_writer.c", "python/meter_peaks.c", "python/peq.c"),
               "python/pipewire_writer.so"),
    "catalog": (("po/openblaster-python-fr.po",), "po/openblaster.mo"),
}


def read(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing or symlinked compilation input: {path}")
    return path.read_bytes()


def digest(data):
    return sha256(data).hexdigest()


def configuration():
    return {name: digest(read(ROOT / name)) for name in RECIPES}


def inputs(build, kind):
    if json.loads(read(build / "compile-config.json")) != configuration():
        raise ValueError("Stale Meson recipes, run meson setup --reconfigure")
    sources, _ = PRODUCERS[kind]
    data = {name: read(ROOT / name) for name in sources}
    fingerprints = {name: digest(content) for name, content in data.items()}
    for name in ("compile-config.json", "build.ninja",
                 "meson-info/intro-buildoptions.json"):
        fingerprints[name] = digest(read(build / name))
    return data, fingerprints


def write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        os.fchmod(tmp.fileno(), 0o644)
    os.replace(tmp.name, path)


def snapshot_bytes(name, data, stamp):
    header = json.dumps(stamp, sort_keys=True).encode()
    if name.endswith(".c"):
        return b"/* " + header + b" */\n#line 1\n" + data
    return b"# " + header + b"\n" + data


def product_record(build, kind):
    sources, product = PRODUCERS[kind]
    data, fingerprints = inputs(build, kind)
    snapshots = {}
    generation = None
    for name in sources:
        path = build / name
        content = read(path)
        header = content.split(b"\n", 1)[0]
        stamp = json.loads(header[3:-3] if name.endswith(".c") else header[2:])
        if (stamp["inputs"] != fingerprints
                or content != snapshot_bytes(name, data[name], stamp)
                or (generation is not None and generation != stamp["generation"])):
            raise ValueError(f"Stale compilation snapshot: {path}")
        generation = stamp["generation"]
        if path.stat().st_mtime_ns > (build / product).stat().st_mtime_ns:
            raise ValueError(f"Compilation has not consumed {path}")
        snapshots[name] = digest(content)
    return {"inputs": fingerprints, "snapshots": snapshots, "generation": generation,
            "product": {product: digest(read(build / product))}}


def proof_path(build, kind):
    return build / Path(PRODUCERS[kind][1]).parent / f"{kind}-proof.json"


def verify(build, kind):
    proof = proof_path(build, kind)
    try:
        if json.loads(read(proof)) == product_record(build, kind):
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise ValueError(f"Stale or missing {kind} compilation proof; run meson compile")


def snapshot(build, kind):
    data, fingerprints = inputs(build, kind)
    try:
        verify(build, kind)
        return
    except ValueError:
        # A new generation changes the actual compiler inputs, including when
        # only a product or proof is missing/modified. Ninja must rebuild.
        stamp = {"inputs": fingerprints, "generation": uuid4().hex}
        for name, content in data.items():
            write(build / name, snapshot_bytes(name, content, stamp))


def seal(build, kind):
    # This target depends on the real compiler/linker or msgfmt target.
    # Check that the source has stayed identical since the snapshot.
    record = product_record(build, kind)
    write(proof_path(build, kind), json.dumps(record, sort_keys=True, indent=2).encode())


if __name__ == "__main__":
    if sys.argv[1:] == ["configuration"]:
        print(json.dumps(configuration(), sort_keys=True))
    else:
        action, directory, kind = sys.argv[1:]
        build = Path(directory).resolve(strict=True)
        {"snapshot": snapshot, "seal": seal}[action](build, kind)
