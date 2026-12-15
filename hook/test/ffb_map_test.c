// Host test for the pure FFB mapping (no Windows, no hardware).
//   gcc -O2 -Wall -o /tmp/ffbtest hook/src/ffb_map.c hook/test/ffb_map_test.c
#include <assert.h>
#include <stdio.h>

#include "../src/ffb_map.h"

int main(void)
{
    FfbMapped m;

    // Idle/centre dead band: the wire rests at 511, one count off 512.
    for (int p = 510; p <= 514; p++) {
        ffb_map(p, 0, 0, 0, 70, &m);
        assert(m.constant == 0 && m.spring == 0 && m.vibration == 0);
    }
    ffb_map(515, 0, 0, 0, 70, &m);
    assert(m.spring == 20 && m.constant == 0);

    // Extremes at gain 70: force 127 => 4900, vib 4900; spring is 3500 at
    // pos 0 (distance 512) and 3493 at pos 1023 (distance 511 from centre).
    ffb_map(0, 0, 127, 0, 70, &m);
    assert(m.constant == -4900 && m.spring == 3500);
    ffb_map(1023, 0, 127, 0, 70, &m);
    assert(m.constant == 4900 && m.spring == 3493);
    ffb_map(512, 127, 0, 0, 70, &m);
    assert(m.vibration == 4900);

    // Aux is clamped before use; centre +/-127 => +/-1050 at gain 70.
    ffb_map(512, 0, 0, 127, 70, &m);
    assert(m.constant == 1050);
    ffb_map(512, 0, 0, -127, 70, &m);
    assert(m.constant == -1050);
    ffb_map(512, 0, 0, 999, 70, &m);
    assert(m.constant == 1050);

    // Gain is applied exactly once and gain 0 silences everything.
    ffb_map(1023, 127, 127, 0, 100, &m);
    assert(m.constant == 7000 && m.spring == 4990 && m.vibration == 7000);
    ffb_map(1023, 127, 127, 127, 0, &m);
    assert(m.constant == 0 && m.spring == 0 && m.vibration == 0);

    // Out-of-range inputs are clipped, never wrapped.
    ffb_map(5000, 999, 999, 0, 100, &m);
    assert(m.constant == 7000 && m.spring == 4990 && m.vibration == 7000);
    ffb_map(-50, -13, -13, -999, 100, &m);
    assert(m.constant == -1500 && m.spring == 5000 && m.vibration == 0);

    // [Force] Sign changes only the direction of the force byte; the spring
    // still follows the wheel position and the side is clamped.
    ffb_map_with_side(1023, 0, 127, 0, 100, -1, &m);
    assert(m.constant == -7000 && m.spring == 4990);
    ffb_map_with_side(1023, 0, 127, 0, 100, 1, &m);
    assert(m.constant == 7000);
    ffb_map_with_side(1023, 0, 127, 0, 100, 9, &m);
    assert(m.constant == 7000);
    ffb_map_with_side(1023, 0, 127, 0, 100, 0, &m);
    assert(m.constant == 0 && m.spring == 4990);

    puts("ffb_map: all cases OK");
    return 0;
}
