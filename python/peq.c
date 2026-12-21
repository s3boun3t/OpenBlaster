/* SPDX-License-Identifier: GPL-2.0-only
 * Local PEQ response, derived from SbAe9-SBC 0.27.0 (sbcommand/peq.py).
 * Preserve the order of complex operations and compensated sum used by B3.
 */
#include <float.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>

#if defined(__FAST_MATH__) || __FINITE_MATH_ONLY__
#error "PEQ requires strict floating-point arithmetic"
#endif
_Static_assert(DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024, "binary64 required");

enum { OK, INVALID, NONFINITE, SINGULAR, RANGE };

static int valid_span(const double *p, size_t count)
{
    return count == 0 || (p && (uintptr_t)p % _Alignof(double) == 0 &&
           count <= PTRDIFF_MAX / sizeof(double) &&
           (uintptr_t)p <= UINTPTR_MAX - count * sizeof(double));
}

static int overlaps(const double *a, size_t na, const double *b, size_t nb)
{
    return na && nb && (uintptr_t)a < (uintptr_t)b + nb * sizeof(double) &&
           (uintptr_t)b < (uintptr_t)a + na * sizeof(double);
}

static void evaluate(const double *c, double x, double y, double *real, double *imag)
{
    /* (c2 * z) * z, not c2 * (z * z): the CSV rounding can change. */
    double p = c[2] * x, q = c[2] * y;
    *real = (c[0] + c[1] * x) + (p * x - q * y);
    *imag = c[1] * y + (p * y + q * x);
}

static int response(const double *c, double x, double y, double *db)
{
    double a, b, d, e, r, u;
    evaluate(c, x, y, &a, &b);
    evaluate(c + 3, x, y, &d, &e);
    if (!isfinite(a) || !isfinite(b) || !isfinite(d) || !isfinite(e))
        return RANGE;
    if (d == 0 && e == 0)
        return SINGULAR;

    /* Divide by the larger component first to avoid squaring the divisor. */
    if (fabs(d) >= fabs(e)) {
        double ratio = e / d, den = d + e * ratio;
        if (!isfinite(den))
            return RANGE;
        r = (a + b * ratio) / den;
        u = (b - a * ratio) / den;
    } else {
        double ratio = d / e, den = d * ratio + e;
        if (!isfinite(den))
            return RANGE;
        r = (a * ratio + b) / den;
        u = (b * ratio - a) / den;
    }
    double magnitude = hypot(r, u);
    if (!isfinite(magnitude))
        return RANGE;
    *db = 20 * log10(fmax(magnitude, 1e-12));
    return OK;
}

/* Lengths in doubles. Caller owns the buffers and discards output on error. */
int ob_peq_curve_v1(const double *coeff, size_t nc, const double *freq, size_t n,
                    double fs, double *out, size_t capacity)
{
    if (nc % 6 || capacity < n || !valid_span(coeff, nc) || !valid_span(freq, n) ||
        !valid_span(out, capacity) || overlaps(coeff, nc, out, n) ||
        overlaps(freq, n, out, n) || !isfinite(fs) || fs <= 0)
        return INVALID;
    for (size_t j = 0; j < nc; ++j)
        if (!isfinite(coeff[j]))
            return NONFINITE;

    for (size_t i = 0; i < n; ++i) {
        if (!isfinite(freq[i]))
            return NONFINITE;
        double angle = -2 * M_PI * fmin(freq[i], fs * 0.5) / fs;
        if (!isfinite(angle))
            return RANGE;
        double x = cos(angle), y = sin(angle), sum = 0, correction = 0;
        for (size_t j = 0; j < nc; j += 6) {
            double db;
            int status = response(coeff + j, x, y, &db);
            if (status != OK)
                return status;
            double next = sum + db;
            correction += fabs(sum) >= fabs(db) ? (sum - next) + db : (db - next) + sum;
            sum = next;
        }
        out[i] = sum + correction;
        if (!isfinite(out[i]))
            return RANGE;
    }
    return OK;
}
