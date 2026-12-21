# SPDX-License-Identifier: GPL-2.0-only
"""Exercise only the specified build products, without opening any audio device."""
import gettext
from hashlib import sha256
import json
import stat
from pathlib import Path
import struct
import sys
import unittest

import gi

gi.require_version("Gtk", "4.0")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from recording_meter import block_peaks, load_reducer, load_surround_reducer  # noqa: E402


class BuildTest(unittest.TestCase):
    def test_native(self):
        self.assertFalse(Path(sys.argv[1]).is_symlink())
        library = Path(sys.argv[1]).resolve(strict=True)
        print("Native:", library)
        for channels, loader in ((2, load_reducer), (6, load_surround_reducer)):
            with self.subTest(channels=channels):
                reduce = loader(library)
                self.assertIsNotNone(reduce)
                prior = tuple(range(100, 100 + channels))
                samples = (-32768, 0, -4, 800, -234, 17, 0, -20, 32767, 1, 21, -400)
                block = struct.pack("<12h", *samples)
                for size in range(0, len(block) + 1, channels * 2):
                    self.assertEqual(reduce(block, size, *prior), block_peaks(block, size, *prior))
                with self.assertRaises(ValueError):
                    reduce(block, len(block) - 1, *prior)
        import ctypes
        self.assertIsNotNone(ctypes.CDLL(str(library)).ob_peq_curve_v1)
        # A previous build might have the same bytes. Check the mapped path.
        with open("/proc/self/maps", encoding="utf-8") as maps:
            paths = {Path(row.split(maxsplit=5)[5].rstrip()) for row in maps
                     if row.rstrip().endswith("/pipewire_writer.so")}
        self.assertEqual(paths, {library})

    def test_catalog(self):
        self.assertFalse(Path(sys.argv[2]).is_symlink())
        catalog = Path(sys.argv[2]).resolve(strict=True)
        print("Catalog:", catalog)
        with catalog.open("rb") as stream:
            translations = gettext.GNUTranslations(stream)
        self.assertEqual(translations.gettext("Card information"), "Informations de la carte")


if __name__ == "__main__":
    if len(sys.argv) == 4:
        root = Path(__file__).resolve().parents[2]
        expected = json.loads(Path(sys.argv[3]).read_bytes())
        actual = {}
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Symlink in test root: {path}")
            if path.is_file():
                actual[str(path.relative_to(root))] = [
                    sha256(path.read_bytes()).hexdigest(), stat.S_IMODE(path.stat().st_mode)]
        if actual != expected:
            raise ValueError("Incomplete or modified Meson test root")
    unittest.main(argv=sys.argv[:1])
