# SPDX-License-Identifier: GPL-2.0-only
"""Exercise only the specified build products, without opening any audio device."""
import gettext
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
    unittest.main(argv=sys.argv[:1])
