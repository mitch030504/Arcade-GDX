/*
 * qr_fixture.h - host-test copy of mkdx-x64-wt linux_camera_qrgen.h
 * (deterministic QR fixture generator for the camera seam).
 *
 * The synthetic camera needs a QR code that the production decoder in
 * linux_qr.c can read from a full frame. This module encodes the game's token
 * shape (QR version 2, ECC level M, byte mode, exactly 24 printable ASCII
 * characters) and renders it at the geometry the shipped decoder accepted:
 * 33 modules including the 4-module quiet border, 5 px/module, origin (48,72)
 * of a 640x480 frame, luma 16/235 and neutral chroma.
 *
 * It is a fixture generator, not a reward path: linux_qr.c and the game's own
 * validator remain the authority for what a token unlocks. Slots 0..27 carry
 * the 28 public retail game tokens embedded in the binary at 0x00A77C38, plus
 * CAM_QR_TOKEN_UNREGISTERED (-2) for deterministic negative-control testing.
 * Unknown slots are rejected instead of being filled with invented payloads.
 *
 * The encoder is written from ISO/IEC 18004 (byte mode, version 2-M) and is
 * independent of the test-only encoder in tests/qr_test_fixture.h.
 */
#ifndef LINUX_CAMERA_QRGEN_H
#define LINUX_CAMERA_QRGEN_H

#include <stdint.h>

#define CAM_QR_VERSION        2
#define CAM_QR_CODE_MODULES   25   /* 25x25 code symbol */
#define CAM_QR_QUIET_MODULES  4    /* quiet border on each side */
#define CAM_QR_MODULES        (CAM_QR_CODE_MODULES + 2 * CAM_QR_QUIET_MODULES)
#define CAM_QR_SCALE          5    /* px per module, the decoder's accepted scale */
#define CAM_QR_PIXELS         (CAM_QR_MODULES * CAM_QR_SCALE)
#define CAM_QR_ORIGIN_X       48
#define CAM_QR_ORIGIN_Y       72
#define CAM_QR_DARK_LUMA      16
#define CAM_QR_LIGHT_LUMA     235
#define CAM_QR_NEUTRAL_CHROMA 128

#define CAM_QR_TOKEN_LEN         24
#define CAM_QR_KNOWN_TOKENS      28
#define CAM_QR_TOKEN_UNREGISTERED (-2)

/* How the QR zone behaves over the stream. */
typedef enum {
    CAM_QR_SEQ_HOLD = 0,   /* token always present */
    CAM_QR_SEQ_BLINK = 1,  /* 60 frames present, 30 blank at 30 fps */
    CAM_QR_SEQ_ROTATE = 2  /* 90 degrees per 30 frames, proving orientation */
} CamQrSequence;

typedef struct CamQrConfig {
    CamQrSequence sequence;
    int token;              /* slot in the known-token table, or -1 for blank */
} CamQrConfig;

typedef struct CamQrPlan {
    int token;              /* -1 when this frame shows no token */
    int transform;          /* 0..3 rotations, 4..7 the mirrored variants */
} CamQrPlan;

/* Default: CAM_QR_SEQ_HOLD with the known token. */
void cam_qr_config_default(CamQrConfig *config);

/* Copies the token text (NUL-terminated) for a known slot. Returns 1 on
 * success, 0 for an unknown slot. */
int cam_qr_token_text(int token, char out[CAM_QR_TOKEN_LEN + 1]);

/* Builds the 33x33 module matrix (1 = dark, 0 = light) including the quiet
 * border. Returns 1 on success, 0 for an unknown token slot. */
int cam_qr_build(int token, uint8_t modules[CAM_QR_MODULES][CAM_QR_MODULES]);

/* Rotates 0..3 quarter turns clockwise and mirrors for transform 4..7. */
void cam_qr_apply_transform(uint8_t modules[CAM_QR_MODULES][CAM_QR_MODULES],
                            int transform);

/* Selects what a frame shows. sequence/token selection lives here so the
 * camera source and the tests agree on the same frame timeline. */
void cam_qr_plan_for_frame(uint32_t frame, const CamQrConfig *config,
                           CamQrPlan *plan);

/* Builds and transforms the plan's matrix. Returns 1 when a token is shown,
 * 0 when the frame is intentionally blank (modules are filled light). */
int cam_qr_plan_modules(const CamQrPlan *plan,
                        uint8_t modules[CAM_QR_MODULES][CAM_QR_MODULES]);

/* Fixture renderers: fill the frame with light luma and neutral chroma, then
 * blit the plan at (CAM_QR_ORIGIN_X, CAM_QR_ORIGIN_Y) at CAM_QR_SCALE.
 * They return 1 on success and 0 on a null/short buffer. */
int cam_qr_render_rgb24(uint8_t *rgb, uint32_t width, uint32_t height,
                        const CamQrPlan *plan);
int cam_qr_render_yuy2(uint8_t *yuy2, uint32_t width, uint32_t height,
                       const CamQrPlan *plan);

#endif /* LINUX_CAMERA_QRGEN_H */
