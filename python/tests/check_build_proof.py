# SPDX-License-Identifier: GPL-2.0-only
"""Regression for M4-R1. Run only on a disposable, writable source extraction."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys


def main(root, build):
    if (root / ".git").exists() or not (root / "SHA256SUMS").is_file():
        raise ValueError("A disposable source archive extraction is required")
    subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=root, check=True)
    sys.path.insert(0, str(root / "packaging"))
    from meson_stage import distribution_files

    def compile_stage(*, succeeds=True):
        result = subprocess.run(["meson", "compile", "-C", str(build), "-v", "stage"])
        if (result.returncode == 0) != succeeds:
            raise RuntimeError(f"Unexpected compilation result: {result.returncode}")

    def refused():
        try:
            distribution_files(build)
        except ValueError as error:
            print("Refused:", error, flush=True)
        else:
            raise AssertionError("Stale stage accepted")

    def digest(path):
        return sha256(path.read_bytes()).hexdigest()

    baseline = distribution_files(build)
    for source, output, invalid, valid in (
        ("python/pipewire_writer.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_m5_test_symbol(void) { return 45; }\n"),
        ("python/meter_peaks.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_m5_test_peaks(void) { return 46; }\n"),
        ("python/peq.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_test_peq(void) { return 47; }\n"),
        ("po/openblaster-python-fr.po", "po/openblaster.mo",
         lambda data: b"bad PO input\n" + data,
         lambda data: data + b'\nmsgid "M5 proof test"\nmsgstr "Preuve M5"\n'),
    ):
        path = root / source
        product = build / output
        original = path.read_bytes()
        stamp = path.stat()
        original_sha = digest(product)

        def change(data):
            path.write_bytes(data)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert path.stat().st_mtime_ns == stamp.st_mtime_ns

        try:
            change(invalid(original))
            refused()
            compile_stage(succeeds=False)
            refused()
            assert digest(product) == original_sha
            change(valid(original))
            refused()
            compile_stage()
            distribution_files(build)
            assert digest(product) != original_sha
        finally:
            change(original)
        refused()
        compile_stage()
        assert distribution_files(build) == baseline
        assert digest(product) == original_sha
        print("PASS preserved mtime:", source, flush=True)

    for name in ("python/native-proof.json", "po/catalog-proof.json"):
        proof = build / name
        proof.unlink()
        refused()
        compile_stage()
        assert distribution_files(build) == baseline
        print("PASS missing proof:", name, flush=True)

    for name in ("python/pipewire_writer.so", "po/openblaster.mo"):
        path = build / name
        original_sha = digest(path)
        stamp = path.stat()
        path.write_bytes(path.read_bytes() + b"alteration")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        refused()
        compile_stage()
        assert distribution_files(build) == baseline
        assert digest(path) == original_sha
        print("PASS altered product:", name, flush=True)

    recipe = root / "python/meson.build"
    original = recipe.read_bytes()
    stamp = recipe.stat()
    try:
        recipe.write_bytes(original + b"\n# Changed recipe with preserved date\n")
        os.utime(recipe, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        refused()
        compile_stage(succeeds=False)
        refused()
    finally:
        recipe.write_bytes(original)
        os.utime(recipe, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    compile_stage()
    assert distribution_files(build) == baseline
    print("PASS stale configured recipe refused", flush=True)

    proofs = [build / name for name in ("python/native-proof.json", "po/catalog-proof.json")]
    before = [p.read_bytes() for p in proofs]
    compile_stage()
    assert [p.read_bytes() for p in proofs] == before
    print("PASS unchanged inputs kept the same producer receipts", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
