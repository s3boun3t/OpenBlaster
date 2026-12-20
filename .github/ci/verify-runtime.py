# SPDX-License-Identifier: GPL-2.0-only
"""Verify transported stage and test root against receipts and the source tree."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packaging"))
from meson_stage import APP, ROOT, desktop, fixtures, products, read, sync  # noqa: E402


def main(bundle):
    bundle = bundle.resolve(strict=True)
    stage = bundle / "stage"
    files = products(stage / APP, installed=True)
    sync(stage, desktop(files), verify=True)
    for path in fixtures():
        if path.suffix == ".zip":
            raise ValueError("Private archives are restricted to local Kit tests")
        files[path] = read(ROOT / path), 0o755 if path.suffix == ".sh" else 0o644
    sync(bundle / "test-root", files, verify=True)
    print("Stage and test root verified:", len(desktop(products(stage / APP, installed=True))), len(files))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
