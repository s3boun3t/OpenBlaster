# SPDX-License-Identifier: GPL-2.0-only
"""Parametric EQ for custom headphone profiles: bands (peak, low shelf,
high shelf), their combined curve, and the files people share them in
(AutoEQ's and Equalizer APO's ParametricEQ.txt).

The card plays a curve through the headphone profile's filter: the curve is
written as a frequency/gain CSV and the driver's ae9-hp-profile makes the
filter from it (512 taps at 48 kHz, so narrow bands below ~150 Hz come out
broader, and it never boosts: the whole curve moves down instead)."""

from array import array
import ctypes as ct
from hashlib import sha256
from pathlib import Path
import math
import re

FS = 48000
TYPES = {"PK": "Peak", "LSC": "Low shelf", "HSC": "High shelf"}
ALIASES = {"PK": "PK", "PEQ": "PK", "LSC": "LSC", "LS": "LSC", "HSC": "HSC", "HS": "HSC"}
FREQ_RANGE = (20.0, 20000.0)
GAIN_RANGE = (-20.0, 20.0)
Q_RANGE = (0.1, 20.0)
MAX_BANDS = 20
MAX_NOTES = 8           # notes shown for one file
DEFAULT_Q = 0.707


def clamp(v, lo_hi):
    return max(lo_hi[0], min(lo_hi[1], v))


class Band:
    def __init__(self, kind="PK", freq=1000.0, gain=0.0, q=DEFAULT_Q, on=True):
        self.kind = kind if kind in TYPES else "PK"
        self.freq = clamp(float(freq), FREQ_RANGE)
        self.gain = clamp(float(gain), GAIN_RANGE)
        self.q = clamp(float(q), Q_RANGE)
        self.on = bool(on)

    def __eq__(self, other):
        return isinstance(other, Band) and self.to_dict() == other.to_dict()

    def __repr__(self):
        return f"Band({self.kind}, {self.freq:g} Hz, {self.gain:+g} dB, Q {self.q:g}{'' if self.on else ', off'})"

    def to_dict(self):
        return {"type": self.kind, "freq": self.freq, "gain": self.gain, "q": self.q, "on": self.on}

    @classmethod
    def from_dict(cls, d):
        return cls(d.get("type", "PK"), d.get("freq", 1000), d.get("gain", 0), d.get("q", DEFAULT_Q),
                   d.get("on", True))

    def coeffs(self, fs=FS):
        """(b0, b1, b2, a0, a1, a2): the RBJ Audio EQ Cookbook biquad."""
        a = 10 ** (self.gain / 40)
        w0 = 2 * math.pi * min(self.freq, fs * 0.499) / fs
        cw, alpha = math.cos(w0), math.sin(w0) / (2 * self.q)
        if self.kind == "PK":
            return (1 + alpha * a, -2 * cw, 1 - alpha * a, 1 + alpha / a, -2 * cw, 1 - alpha / a)
        sa = 2 * math.sqrt(a) * alpha
        if self.kind == "LSC":
            return (a * ((a + 1) - (a - 1) * cw + sa), 2 * a * ((a - 1) - (a + 1) * cw),
                    a * ((a + 1) - (a - 1) * cw - sa), (a + 1) + (a - 1) * cw + sa,
                    -2 * ((a - 1) + (a + 1) * cw), (a + 1) + (a - 1) * cw - sa)
        return (a * ((a + 1) + (a - 1) * cw + sa), -2 * a * ((a - 1) + (a + 1) * cw),
                a * ((a + 1) + (a - 1) * cw - sa), (a + 1) - (a - 1) * cw + sa,
                2 * ((a - 1) - (a + 1) * cw), (a + 1) - (a - 1) * cw - sa)

    def db_at(self, f, fs=FS):
        return curve([self], [f], fs)[0]


def _load_native(path, digest):
    try:
        if path.is_symlink() or not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            raise OSError("missing library or SHA-256 mismatch")
        native = ct.CDLL(str(path)).ob_peq_curve_v1
        pointer = ct.POINTER(ct.c_double)
        native.argtypes = (pointer, ct.c_size_t, pointer, ct.c_size_t,
                           ct.c_double, pointer, ct.c_size_t)
        native.restype = ct.c_int
        # Probe a known, non-zero response before accepting the module.
        coeff = (ct.c_double * 6)(2, 0, 0, 1, 0, 0)
        freq = ct.c_double(1000)
        result = ct.c_double()
        if native(coeff, 6, freq, 1, FS, result, 1) or not math.isclose(
                result.value, 20 * math.log10(2), rel_tol=0, abs_tol=1e-12):
            raise OSError("failed PEQ ABI self-test")
        return native
    except (OSError, AttributeError) as error:
        raise RuntimeError(f"Required PEQ engine {path} (ob_peq_curve_v1): {error}. "
                           "Rebuild the Meson stage or reinstall Open Blaster.") from error


_native = _load_native(Path(__file__).resolve().with_name("pipewire_writer.so"), "@NATIVE_SHA256@")


def curve(bands, freqs, fs=FS):
    """Combined dB response, one native call for the complete frequency grid."""
    frequencies = array("d", iter(freqs) if isinstance(freqs, (bytes, bytearray)) else freqs)
    if not frequencies:
        return []
    if not math.isfinite(fs) or fs <= 0:
        raise ValueError("Invalid PEQ sample rate")
    coeffs = []
    for band in bands:
        if not band.on or band.gain == 0:
            continue
        if not all(map(math.isfinite, (band.freq, band.gain, band.q))) or band.q <= 0:
            raise ValueError("Invalid PEQ band")
        coeffs.extend(band.coeffs(fs))
    nc, n = len(coeffs), len(frequencies)
    inputs = (ct.c_double * nc).from_buffer(array("d", coeffs))
    grid = (ct.c_double * n).from_buffer(frequencies)
    output = (ct.c_double * n)()
    status = _native(inputs, nc, grid, n, fs, output, n)
    if status == 1:
        raise RuntimeError("Invalid PEQ ABI arguments")
    if status == 2:
        raise ValueError("Non-finite PEQ input")
    if status == 3:
        raise ZeroDivisionError("Singular PEQ filter")
    if status:
        raise ArithmeticError(f"PEQ numerical failure ({status})")
    return output[:]


def log_freqs(n=400, lo=10.0, hi=24000.0):
    return [lo * (hi / lo) ** (i / (n - 1)) for i in range(n)]


def to_csv(bands):
    """The curve as the CSV ae9-hp-profile make reads (frequency, gain)."""
    fs = log_freqs()
    return "frequency,gain\n" + "".join(f"{f:.2f},{g:.4f}\n" for f, g in zip(fs, curve(bands, fs)))


def peak_gain(bands):
    """The curve's highest point (dB): the profile plays this much quieter."""
    return max(0.0, max(curve(bands, log_freqs(200, 20.0, 20000.0)), default=0.0))


# --- ParametricEQ.txt (AutoEQ, Equalizer APO) ---------------------------------------
_FILTER = re.compile(r"^\s*Filter(?:\s*\d+)?\s*:\s*(ON|OFF)\s+([A-Z]+)(?:\s+\d+\s*dB)?\s+(.*)$", re.I)
_NUM = r"([-+]?\d+(?:[.,]\d+)?)"


def _field(rest, name, unit=""):
    m = re.search(rf"\b{name}\s+{_NUM}\s*{unit}", rest, re.I)
    return float(m.group(1).replace(",", ".")) if m else None


def parse_apo(text):
    """(bands, notes): the filters of a ParametricEQ.txt, and a note for each
    line that was skipped (a filter type the card's profile can't take, a
    missing value, more than MAX_BANDS). The Preamp line is left out: the
    profile sets its own level."""
    bands, notes = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith(("#", "Preamp", "preamp")):
            continue
        m = _FILTER.match(line)
        if not m:
            continue
        on, kind, rest = m.group(1).upper() == "ON", m.group(2).upper(), m.group(3)
        if kind not in ALIASES:
            notes.append(f"Line {n}: {kind} filters aren't supported (peak and shelves only); skipped.")
            continue
        freq, gain, q = _field(rest, "Fc", "Hz"), _field(rest, "Gain", "dB"), _field(rest, "Q")
        if freq is None or gain is None:
            notes.append(f"Line {n}: no frequency or gain; skipped.")
            continue
        if len(bands) == MAX_BANDS:
            notes.append(f"More than {MAX_BANDS} filters: the rest were skipped.")
            break
        b = Band(ALIASES[kind], freq, gain, q if q else DEFAULT_Q, on)
        if (b.freq, b.gain, b.q) != (freq, gain, q if q else DEFAULT_Q):
            notes.append(f"Line {n}: a value was outside the range and was limited.")
        bands.append(b)
    if len(notes) > MAX_NOTES:      # a junk file: a few, and how many more
        notes = notes[:MAX_NOTES] + [f"…and {len(notes) - MAX_NOTES} more lines skipped or limited."]
    return bands, notes


def to_apo(bands):
    """ParametricEQ.txt text (Equalizer APO's format, as AutoEQ writes it)."""
    lines = [f"Preamp: {-peak_gain(bands):.1f} dB"]
    for i, b in enumerate(bands, 1):
        lines.append(f"Filter {i}: {'ON' if b.on else 'OFF'} {b.kind} Fc {b.freq:g} Hz "
                     f"Gain {b.gain:.1f} dB Q {b.q:.2f}")
    return "\n".join(lines) + "\n"
