# SPDX-License-Identifier: GPL-2.0-only
"""Compare the mandatory native engine with the frozen M6D B3 oracle."""
import ctypes as ct
from hashlib import sha256
from itertools import product
import math
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import peq
import peq_b3 as oracle


class NativePEQ(unittest.TestCase):
    def compare(self, bands, grid, rate=48000):
        expected = oracle.curve(bands, grid, rate)
        actual = peq.curve([peq.Band.from_dict(b.to_dict()) for b in bands], grid, rate)
        self.assertEqual(len(expected), len(actual))
        for a, b in zip(expected, actual):
            self.assertLessEqual(abs(a - b), 1e-6)
        return actual

    def test_sizes_and_exports(self):
        for size in (1, 5, 10, 20, 21):
            bs = [oracle.Band(("PK", "LSC", "HSC")[i % 3], 40 * 1.35**i,
                              (-1)**i * (i % 9 + 1) / 2, .7 + i / 10) for i in range(size)]
            for n in (160, 200, 400, 401):
                self.compare(bs, oracle.log_freqs(n))
            converted = [peq.Band.from_dict(b.to_dict()) for b in bs]
            self.assertEqual(peq.to_apo(converted), oracle.to_apo(bs))
            self.assertEqual(peq.to_csv(converted), oracle.to_csv(bs))
            self.assertAlmostEqual(peq.peak_gain(converted), oracle.peak_gain(bs), delta=1e-6)

    def test_boundaries(self):
        for args in product(oracle.TYPES, (20, 20000), (-20, 0, 20), (.1, 20)):
            self.compare([oracle.Band(*args)] * 20, oracle.log_freqs())
            self.compare([oracle.Band(*args)], [0, 10, args[1], 23999, 24000, 30000, -1], 44100)
        grid = oracle.log_freqs()
        for i in range(40, 390, 5):
            args = ("PK", grid[i], 1.23445, 20)
            self.assertEqual(peq.to_csv([peq.Band(*args)]), oracle.to_csv([oracle.Band(*args)]))

    def test_apo(self):
        rng = random.Random(310)
        for _ in range(60):
            bands = [oracle.Band(rng.choice(list(oracle.TYPES)), 10**rng.uniform(1, 4.4),
                                 rng.uniform(-20, 20), rng.uniform(.1, 20), rng.random() > .1)
                     for _ in range(20)]
            apo = oracle.to_apo(bands)
            old, notes = oracle.parse_apo(apo)
            new, actual = peq.parse_apo(apo)
            self.assertEqual(notes, actual)
            self.assertEqual(peq.to_csv(new), oracle.to_csv(old))
            self.compare(old, oracle.log_freqs(200))

    def test_changes(self):
        self.assertEqual(peq.curve([], [123.]), [0.])
        self.assertEqual(peq.curve([], []), [])
        self.assertEqual(peq.curve([], bytes(3)), [0.] * 3)
        b = peq.Band()
        for b.gain, b.on in ((3, True), (-4, True), (-4, False), (0, True)):
            self.assertAlmostEqual(b.db_at(1000), b.gain if b.on else 0)
        with patch.object(peq, "_native", wraps=peq._native) as native:
            peq.curve([b] * 20, iter(peq.log_freqs()))
            native.assert_called_once()

    def test_invalid(self):
        for value in (math.inf, -math.inf, math.nan):
            with self.assertRaises(ValueError):
                peq.curve([], [value])
            with self.assertRaises(ValueError):
                peq.curve([], [100], value)
            b = peq.Band(gain=1)
            b.q = value
            with self.assertRaises(ValueError):
                b.db_at(100)
        for code, error in enumerate((RuntimeError, ValueError, ZeroDivisionError, ArithmeticError), 1):
            with patch.object(peq, "_native", return_value=code), self.assertRaises(error):
                peq.curve([], [10])

    def test_abi(self):
        engine = peq._native
        c = (ct.c_double * 6)()
        out = ct.c_double()
        f = ct.c_double(20)
        for args in ((None, 6, f, 1, 48000, out, 1), (c, 5, f, 1, 48000, out, 1),
                     (c, 6, None, 1, 48000, out, 1), (c, 6, f, 1, 0, out, 1),
                     (c, 6, f, 1, 48000, None, 1), (c, 6, f, 1, 48000, out, 0),
                     (c, 6, f, 1, 48000, c, 1), (c, 6, f, -1, 48000, out, -1)):
            self.assertEqual(engine(*args), 1)
        self.assertEqual(engine(c, 6, f, 1, 48000, out, 1), 3)
        c[0] = math.nan
        self.assertEqual(engine(c, 6, f, 1, 48000, out, 1), 2)
        c[0], c[3] = 1e308, 1e-308
        self.assertEqual(engine(c, 6, f, 1, 48000, out, 1), 4)

    def test_no_fallback(self):
        with TemporaryDirectory() as tmp:
            lib = Path(tmp) / "missing.so"
            with self.assertRaisesRegex(RuntimeError, "Required PEQ"):
                peq._load_native(lib, "")
            lib.write_bytes(b"corrupt")
            for digest in ("wrong", sha256(lib.read_bytes()).hexdigest()):
                with self.assertRaisesRegex(RuntimeError, "Required PEQ"):
                    peq._load_native(lib, digest)
            with patch.object(ct, "CDLL", return_value=object()), self.assertRaisesRegex(
                    RuntimeError, "ob_peq_curve_v1"):
                peq._load_native(lib, sha256(lib.read_bytes()).hexdigest())
