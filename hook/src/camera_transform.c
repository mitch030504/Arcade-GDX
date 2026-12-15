// camera_transform.c - pure YUY2 rotation/mirror, no Windows dependency so
// the host test can compile it natively.
#include "camera_transform.h"

#include <string.h>

void camera_frame_transform(uint8_t *dst, const uint8_t *src,
                            int w, int h, int rot, int mirror)
{
    int stride = w * 2;
    int x, y;

    rot %= 360;
    if (rot < 0) rot += 360;
    if (rot % 90) rot = 0;
    if (rot == 0 && !mirror) {
        memcpy(dst, src, (size_t)stride * (size_t)h);
        return;
    }
    {
        /* YUY2 black in limited range is Y=16, U=V=128 (not all zero). */
        size_t i;
        for (i = 0; i < (size_t)w * (size_t)h; i += 2) {
            dst[i * 2 + 0] = 16; dst[i * 2 + 1] = 128;
            dst[i * 2 + 2] = 16; dst[i * 2 + 3] = 128;
        }
    }
    if (rot == 0 || rot == 180) {
        for (y = 0; y < h; y++) {
            for (x = 0; x < w; x += 2) {
                // Mirror and a 180 turn each reverse the macropixel order and
                // swap the two Y samples inside it; applied together the two
                // swaps cancel.
                int sx = x, sy = y, swap = 0;
                if (mirror) { sx = w - 2 - sx; swap ^= 1; }
                if (rot == 180) { sx = w - 2 - sx; sy = h - 1 - y; swap ^= 1; }
                {
                    const uint8_t *sp = src + sy * stride + sx * 2;
                    uint8_t *dp = dst + y * stride + x * 2;
                    dp[0] = swap ? sp[2] : sp[0];
                    dp[1] = sp[1];
                    dp[2] = swap ? sp[0] : sp[2];
                    dp[3] = sp[3];
                }
            }
        }
        return;
    }
    // 90/270: the rotated image is h wide and w tall; centre it in the w x h
    // output and crop the overhanging rows.
    for (y = 0; y < h; y++) {
        for (x = 0; x < w; x++) {
            int rx = x - (w - h) / 2;
            int ry = y + (w - h) / 2;
            int sxp, syp;
            const uint8_t *sp;
            if (rx < 0 || rx >= h) continue;
            if (ry < 0 || ry >= w) continue;
            if (rot == 90) { sxp = ry; syp = h - 1 - rx; }
            else           { sxp = w - 1 - ry; syp = rx; }
            if (mirror) sxp = w - 1 - sxp;
            sp = src + syp * stride + (sxp & ~1) * 2;
            dst[y * stride + x * 2] = src[syp * stride + sxp * 2];
            if ((x & 1) == 0) {
                dst[y * stride + x * 2 + 1] = sp[1];
                dst[y * stride + x * 2 + 3] = sp[3];
            }
        }
    }
}
