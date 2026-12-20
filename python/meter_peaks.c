/* SPDX-License-Identifier: GPL-2.0-only */
#include <stddef.h>
#include <stdint.h>

/* Read unaligned little-endian samples. The magnitude of -32768 is 32768. */
static inline unsigned magnitude(const unsigned char *p)
{
    unsigned v = p[0] | (p[1] << 8);
    return v < 32768 ? v : 65536 - v;
}

/* Keep the accumulated peaks across reads, left in the low word. */
uint64_t ob_peaks_s16le_v1(const unsigned char *data, size_t size, uint64_t prior)
{
    uint32_t left = prior, right = prior >> 32;
    while (size >= 4) {
        unsigned a = magnitude(data), b = magnitude(data + 2);
        if (a > left)
            left = a;
        if (b > right)
            right = b;
        data += 4;
        size -= 4;
    }
    return ((uint64_t)right << 32) | left;
}

/* Same contract as stereo, with six independent unsigned peaks in PCM order. */
void ob_peaks_s16le_51_v1(const unsigned char *data, size_t size, uint32_t peaks[6])
{
    while (size >= 12) {
        for (unsigned i = 0; i < 6; i++) {
            unsigned sample = magnitude(data + 2 * i);
            if (sample > peaks[i])
                peaks[i] = sample;
        }
        data += 12;
        size -= 12;
    }
}
