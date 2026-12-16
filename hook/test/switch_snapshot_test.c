// Host test for the Test Mode switch snapshot decoder (no Windows, no game).
// The offsets and non-zero rules are the guest's own copy at 0x5F63C0 (0x5F69EA).
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "../src/input_map.h"

int main(void)
{
    unsigned char snap[0x2EC];
    unsigned char out[7];

    memset(snap, 0, sizeof snap);
    input_switch_snapshot_decode(snap, out);
    for (int i = 0; i < 7; i++) assert(out[i] == 0);

    // Non-zero bytes that are not bit 0 must still decode to 1 (setne, not &1).
    snap[0x187] = 0x80;  // Test
    snap[0x18C] = 0x02;  // Service
    snap[0x18D] = 0x40;  // up
    snap[0x18E] = 0x10;  // down
    snap[0x191] = 0x01;  // enter
    snap[0x199] = 0x04;  // +0x15D
    snap[0x196] = 0x80;  // +0x15C item OR
    input_switch_snapshot_decode(snap, out);
    for (int i = 0; i < 7; i++) assert(out[i] == 1);

    // Mapping to board+0x15C..0x162: 0=+15C, 1=+15D, 2=+15E Test,
    // 3=+15F Service, 4=+160 up, 5=+161 down, 6=+162 enter.
    memset(snap, 0, sizeof snap);
    snap[0x191] = 0x80;  // only enter
    input_switch_snapshot_decode(snap, out);
    assert(out[6] == 1);
    for (int i = 0; i < 6; i++) assert(out[i] == 0);

    memset(snap, 0, sizeof snap);
    snap[0x195] = 0x01;  // first item byte alone
    input_switch_snapshot_decode(snap, out);
    assert(out[0] == 1);
    for (int i = 1; i < 7; i++) assert(out[i] == 0);

    // Out-of-range bytes must not leak into the decode.
    memset(snap, 0xFF, sizeof snap);
    // Clear the switches, keep every unrelated byte non-zero.
    snap[0x187] = snap[0x18C] = snap[0x18D] = snap[0x18E] = 0;
    snap[0x191] = snap[0x195] = snap[0x196] = snap[0x199] = 0;
    input_switch_snapshot_decode(snap, out);
    for (int i = 0; i < 7; i++) assert(out[i] == 0);

    puts("switch_snapshot: all cases OK");
    return 0;
}
