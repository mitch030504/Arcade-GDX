/* qr_raw.c - writes one 640x480 YUY2 frame with token N to stdout.
 * Build: gcc -O2 -o qr_raw hook/test/qr_fixture.c hook/test/qr_raw.c
 * Use for synthetic live tests, e.g. pipe into ffmpeg -> v4l2loopback. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "qr_fixture.h"

int main(int argc, char **argv)
{
    static uint8_t frame[640 * 480 * 2];
    CamQrConfig cfg;
    CamQrPlan plan;
    int token = argc > 1 ? atoi(argv[1]) : 0;
    cam_qr_config_default(&cfg);
    cfg.token = token;
    cam_qr_plan_for_frame(0, &cfg, &plan);
    if (token == CAM_QR_TOKEN_UNREGISTERED) plan.token = CAM_QR_TOKEN_UNREGISTERED;
    if (!cam_qr_render_yuy2(frame, 640, 480, &plan)) {
        fprintf(stderr, "bad frame\n");
        return 1;
    }
    if (fwrite(frame, 1, sizeof frame, stdout) != sizeof frame) return 1;
    return 0;
}
