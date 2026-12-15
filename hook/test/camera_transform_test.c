// Host test for the pure YUY2 transform (no Windows, no game data).
//   gcc -o /tmp/camtest hook/src/camera_transform.c hook/test/camera_transform_test.c
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "../src/camera_transform.h"

// A 4x2 frame: Y = 1..8, U = 0xA0, V = 0xA1 per macropixel.
static void make(uint8_t *f)
{
    int i;
    for (i = 0; i < 4 * 2 / 2; i++) {
        f[i * 4 + 0] = (uint8_t)(2 * i + 1);
        f[i * 4 + 1] = 0xA0;
        f[i * 4 + 2] = (uint8_t)(2 * i + 2);
        f[i * 4 + 3] = 0xA1;
    }
}
static int Y(const uint8_t *f, int w, int x, int y) { return f[y * w * 2 + x * 2]; }

int main(void)
{
    uint8_t s[4 * 2 * 2], d[4 * 2 * 2];
    make(s);

    camera_frame_transform(d, s, 4, 2, 0, 0);
    assert(memcmp(d, s, sizeof d) == 0);

    // Mirror: pair order reverses and Y0/Y1 swap inside the pair.
    camera_frame_transform(d, s, 4, 2, 0, 1);
    assert(Y(d, 4, 0, 0) == 4 && Y(d, 4, 1, 0) == 3);
    assert(Y(d, 4, 2, 0) == 2 && Y(d, 4, 3, 0) == 1);
    assert(d[1] == 0xA0 && d[3] == 0xA1);

    // 180: full reversal.
    camera_frame_transform(d, s, 4, 2, 180, 0);
    assert(Y(d, 4, 0, 0) == 8 && Y(d, 4, 1, 0) == 7);
    assert(Y(d, 4, 3, 1) == 1);

    // 90: the rotated 2-wide x 4-tall image is centred in the 4x2 canvas:
    // rx = x-1, ry = y+1.
    camera_frame_transform(d, s, 4, 2, 90, 0);
    assert(Y(d, 4, 1, 1) == 7);      // rx=0, ry=2 -> u=2, v=1
    assert(Y(d, 4, 2, 1) == 3);      // rx=1, ry=2 -> u=2, v=0
    assert(Y(d, 4, 0, 1) == 16);     // padding: Y=16, U=V=128
    assert(d[1 * 4 * 2 + 1] == 128 && d[1 * 4 * 2 + 3] == 128);

    // 270: opposite mapping.
    camera_frame_transform(d, s, 4, 2, 270, 0);
    assert(Y(d, 4, 1, 1) == 2);      // rx=0, ry=2 -> u=1, v=0
    assert(Y(d, 4, 2, 1) == 6);      // rx=1, ry=2 -> u=1, v=1

    // Mirroring after a 90 turn flips the sampled column.
    camera_frame_transform(d, s, 4, 2, 90, 1);
    assert(Y(d, 4, 1, 1) == 6 && Y(d, 4, 2, 1) == 2);

    puts("camera_transform: all cases OK");
    return 0;
}
