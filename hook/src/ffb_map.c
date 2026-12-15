// Pure STR force-frame -> DirectInput effect parameters mapping.
// No Windows dependency so the host test can compile it natively.
#include "ffb_map.h"

static int clamp_i(int v, int lo, int hi)
{
    return v < lo ? lo : v > hi ? hi : v;
}

void ffb_map_with_side(int pos, int vib, int force, int aux, int gain, int side,
                       FfbMapped *out)
{
    long long c, s, r;
    int d;

    gain = clamp_i(gain, 0, 100);
    pos = clamp_i(pos, 0, 1023);
    vib = clamp_i(vib, 0, 127);
    force = clamp_i(force, 0, 127);
    aux = clamp_i(aux, -127, 127);
    side = clamp_i(side, -1, 1);

    /* The wire idles at 511, one count off centre; treat a small dead band as
     * centre so the spring is not left running forever at idle. */
    d = pos - 512;
    if (d >= -2 && d <= 2)
        d = 0;

    c = (long long)side * force * 7000 / 127 + (long long)aux * 1500 / 127;
    s = (long long)(d < 0 ? -d : d) * 5000 / 512;
    r = (long long)vib * 7000 / 127;

    out->constant = clamp_i((int)(c * gain / 100), -10000, 10000);
    out->spring = clamp_i((int)(s * gain / 100), 0, 10000);
    out->vibration = clamp_i((int)(r * gain / 100), 0, 10000);
    out->spring_offset = 0;
}

void ffb_map(int pos, int vib, int force, int aux, int gain, FfbMapped *out)
{
    int d = clamp_i(pos, 0, 1023) - 512;

    if (d >= -2 && d <= 2)
        d = 0;
    ffb_map_with_side(pos, vib, force, aux, gain, d > 0 ? 1 : d < 0 ? -1 : 0, out);
}
