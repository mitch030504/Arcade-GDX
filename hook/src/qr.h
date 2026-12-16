// QR decoder, allowlist and reward table for the NamCam camera path.
//
// Pure C (no windows.h) so the host tests can compile it with native gcc.
// The decoder is the bounded version-2 / ECC-M / byte-mode / 24-char reader
// ported from the main mkdx-x64-wt linux_qr.c. Only the game's 28 fixed
// 24-character tokens are accepted by the loader; the guest's own validator
// remains the authority for the reward semantics.
#pragma once

#include <stddef.h>
#include <stdint.h>

#define QR_TOKEN_COUNT 28
#define QR_TOKEN_LEN   24
#define QR_SCENE_SIZE  0x2D0

/* Decoder results (same numbers as the Nbam QR boundary plus INVALID). */
enum {
    QR_DECODE_OK        = 0,
    QR_DECODE_NO_CODE   = 5,
    QR_DECODE_TOO_SMALL = 6,
    QR_DECODE_INVALID   = 7,
    QR_DECODE_BAD_ARG   = 13
};

enum { QR_REWARD_A = 0, QR_REWARD_B = 1, QR_REWARD_SPECIAL = 2 };

typedef struct QrReward {
    int token;                  /* allowlist index 0..27 */
    int kind;                   /* QR_REWARD_A / B / SPECIAL (token 27) */
    int row;                    /* table A (0..9) or B (0..17) row */
    int prize;                  /* giveaway display id */
    int char_id;                /* A: outfit char; B: extra char (22 = none) */
    int outfit;                 /* A: outfit index; B: extra outfit */
    int value;                  /* B: numeric award (200 for tokens 17..21) */
    const int *s1; int n1;      /* B: S1 list (+0x760, 8-byte records) */
    const int *s2; int n2;      /* B: S2 list (+0x670, 2-byte records) */
    const int *s3; int n3;      /* B: S3 sub-ids (3*s2+sub at +0x6AC) */
} QrReward;

/* Scanner state: consecutive duplicate suppression while a code is held. */
typedef struct QrScanState {
    int have;
    char last[QR_TOKEN_LEN + 1];
} QrScanState;

const char *qr_token_text(int index);
int qr_token_index(const char *text);
const QrReward *qr_reward_for_token(int token);

/* Fills a 0x2D0-byte guest clQRReadScene-shaped buffer for 0x007F3C30 so the
 * game's own award routine applies the exact unlock/flags/vectors. Returns 1
 * for a known token, 0 otherwise. */
int qr_scene_for_token(int token, uint8_t scene[QR_SCENE_SIZE]);

/* Decode from a top-down 8-bit luma plane or a packed YUY2 frame (luma at
 * even bytes). text receives a NUL-terminated 24-byte token on success. */
int qr_decode_luma(const uint8_t *luma, int width, int height,
                   char *text, size_t capacity, int *out_len);
int qr_decode_yuy2(const uint8_t *yuy2, int width, int height,
                   char *text, size_t capacity, int *out_len);

/* Convenience scan for the camera path: returns the allowlist index (0..27)
 * only for a newly presented known code, else -1. Losing the code resets
 * duplicate state so the same code can be scanned again. */
int qr_scan_yuy2(QrScanState *state, const uint8_t *yuy2, int width, int height);
