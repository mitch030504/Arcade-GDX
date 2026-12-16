// Host tests for the QR decoder, allowlist, reward table and scanner state.
// No Windows, no game data, no camera: frames come from qr_fixture.c.
#include <stdio.h>
#include <string.h>
#include <stdint.h>

#include "../src/qr.h"
#include "qr_fixture.h"

static int failures, checks;

#define CHECK(x) do { checks++; if (!(x)) { failures++; \
    fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #x); } } while (0)
#define CHECK_EQ(a, b) do { long _a = (long)(a), _b = (long)(b); checks++; \
    if (_a != _b) { failures++; fprintf(stderr, "FAIL %s:%d: %s == %ld, want %ld\n", \
        __FILE__, __LINE__, #a, _a, _b); } } while (0)

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void check_list(const int *got, int ngot, const int *want, int nwant,
                       const char *what)
{
    int i;
    checks++;
    if (ngot != nwant) {
        failures++;
        fprintf(stderr, "FAIL %s: count %d, want %d\n", what, ngot, nwant);
        return;
    }
    for (i = 0; i < nwant; i++) {
        if (got[i] != want[i]) {
            failures++;
            fprintf(stderr, "FAIL %s[%d]: %d, want %d\n", what, i, got[i], want[i]);
            return;
        }
    }
}

/* Expected rows from MK_AGP3_FINAL.exe v1.18.16 (see qr.c header). */
typedef struct {
    int kind, row, prize, ch, outfit, value;
} Expect;

static const Expect k_expect[QR_TOKEN_COUNT] = {
    { QR_REWARD_A, 0,  0,  0, 1,   0 }, /* token 0: Fire Mario (char 0, outfit 1) */
    { QR_REWARD_A, 1,  1,  1, 1,   0 },
    { QR_REWARD_A, 2,  2,  5, 1,   0 },
    { QR_REWARD_A, 5,  3,  7, 2,   0 },
    { QR_REWARD_A, 3,  4, 10, 1,   0 },
    { QR_REWARD_A, 6,  5,  4, 1,   0 },
    { QR_REWARD_B, 0,  6, 22, 5,   0 },
    { QR_REWARD_B, 1,  7, 22, 5,   0 },
    { QR_REWARD_B, 2,  8, 22, 5,   0 },
    { QR_REWARD_B, 3,  9, 22, 5,   0 },
    { QR_REWARD_B, 4, 10, 22, 5,   0 },
    { QR_REWARD_B, 5, 11, 22, 5,   0 },
    { QR_REWARD_A, 7, 14, 11, 1,   0 },
    { QR_REWARD_A, 8, 15,  5, 2,   0 },
    { QR_REWARD_A, 4, 12,  7, 1,   0 },
    { QR_REWARD_B, 6, 16, 22, 5,   0 },
    { QR_REWARD_B, 7, 17, 22, 5,   0 },
    { QR_REWARD_B, 8, 18, 22, 5, 200 },
    { QR_REWARD_B, 9, 18, 22, 5, 200 },
    { QR_REWARD_B,10, 18, 22, 5, 200 },
    { QR_REWARD_B,11, 18, 22, 5, 200 },
    { QR_REWARD_B,12, 18, 22, 5, 200 },
    { QR_REWARD_A, 9, 19,  0, 2,   0 },
    { QR_REWARD_B,13, 20, 22, 5,   0 },
    { QR_REWARD_B,14, 21, 13, 0,   0 },
    { QR_REWARD_B,15, 22, 22, 5,   0 },
    { QR_REWARD_B,16, 23, 22, 5,   0 },
    { QR_REWARD_SPECIAL, 17, 24, 22, 5, 0 }
};

static void test_allowlist_and_rewards(void)
{
    int i;
    char tok[CAM_QR_TOKEN_LEN + 1];
    static const int s1_6[] = { 76, 0, 54, 69, 1, 6, 87, 98, 51 };
    static const int s2_6[] = { 2 };
    static const int s1_26[] = { 99, 34, 39 };
    static const int s2_25[] = { 28 };
    static const int s3[] = { 1, 2 };

    for (i = 0; i < QR_TOKEN_COUNT; i++) {
        const QrReward *r;
        const char *s = qr_token_text(i);
        CHECK_EQ(cam_qr_token_text(i, tok), 1);
        CHECK(s != NULL && strcmp(s, tok) == 0);
        CHECK_EQ(strlen(s), QR_TOKEN_LEN);
        CHECK_EQ(qr_token_index(tok), i);
        r = qr_reward_for_token(i);
        CHECK(r != NULL);
        if (!r) continue;
        CHECK_EQ(r->token, i);
        CHECK_EQ(r->kind, k_expect[i].kind);
        CHECK_EQ(r->row, k_expect[i].row);
        CHECK_EQ(r->prize, k_expect[i].prize);
        CHECK_EQ(r->char_id, k_expect[i].ch);
        CHECK_EQ(r->outfit, k_expect[i].outfit);
        CHECK_EQ(r->value, k_expect[i].value);
    }
    CHECK_EQ(qr_token_index(NULL), -1);
    CHECK_EQ(qr_token_index(""), -1);
    CHECK_EQ(qr_token_index("UNREGISTERED-QR-TEST-001"), -1);
    CHECK_EQ(qr_token_index("Jd9-k$cfetQ.2ZTDx$RvLdcm."), -1);
    CHECK(qr_token_text(-1) == NULL && qr_token_text(QR_TOKEN_COUNT) == NULL);
    CHECK(qr_reward_for_token(-1) == NULL && qr_reward_for_token(QR_TOKEN_COUNT) == NULL);

    check_list(qr_reward_for_token(6)->s1, qr_reward_for_token(6)->n1, s1_6, 9, "token6 S1");
    check_list(qr_reward_for_token(6)->s2, qr_reward_for_token(6)->n2, s2_6, 1, "token6 S2");
    check_list(qr_reward_for_token(26)->s1, qr_reward_for_token(26)->n1, s1_26, 3, "token26 S1");
    check_list(qr_reward_for_token(25)->s2, qr_reward_for_token(25)->n2, s2_25, 1, "token25 S2");
    check_list(qr_reward_for_token(15)->s3, qr_reward_for_token(15)->n3, s3, 2, "token15 S3");
    CHECK_EQ(qr_reward_for_token(27)->n1, 0);
    CHECK_EQ(qr_reward_for_token(27)->n2, 0);
    CHECK_EQ(qr_reward_for_token(27)->n3, 0);
}

static void test_scene_fields(void)
{
    uint8_t scene[QR_SCENE_SIZE];
    int i;
    for (i = 0; i < QR_TOKEN_COUNT; i++) {
        const QrReward *r = qr_reward_for_token(i);
        memset(scene, 0xAA, sizeof scene);
        CHECK_EQ(qr_scene_for_token(i, scene), 1);
        CHECK_EQ(get32(scene + 0x2B8), i);
        CHECK_EQ(get32(scene + 0x2CC), 0);
        if (r->kind == QR_REWARD_A) {
            CHECK_EQ((int32_t)get32(scene + 0x2BC), r->row);
            CHECK_EQ((int32_t)get32(scene + 0x2C0), -1);
            CHECK_EQ(get32(scene + 0x2C8), 0);
        } else if (r->kind == QR_REWARD_B) {
            CHECK_EQ((int32_t)get32(scene + 0x2BC), -1);
            CHECK_EQ((int32_t)get32(scene + 0x2C0), r->row);
            CHECK_EQ(get32(scene + 0x2C8), (uint32_t)r->value);
        } else {
            CHECK_EQ((int32_t)get32(scene + 0x2BC), -1);
            CHECK_EQ((int32_t)get32(scene + 0x2C0), -1);
        }
    }
    CHECK_EQ(qr_scene_for_token(-1, scene), 0);
    CHECK_EQ(qr_scene_for_token(QR_TOKEN_COUNT, scene), 0);
    CHECK_EQ(qr_scene_for_token(0, NULL), 0);
}

int main(void)
{
    static uint8_t yuy2[640 * 480 * 2];
    static uint8_t gray[640 * 480];
    static uint8_t rgb[640 * 480 * 3];
    CamQrConfig cfg;
    CamQrPlan plan;
    char text[64];
    int len, r, i, t;
    QrScanState st;

    test_allowlist_and_rewards();
    test_scene_fields();

    cam_qr_config_default(&cfg);
    cam_qr_plan_for_frame(0, &cfg, &plan);

    /* All 28 allowlisted payloads decode from a 640x480 YUY2 frame. */
    for (i = 0; i < QR_TOKEN_COUNT; i++) {
        plan.token = i;
        plan.transform = 0;
        CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
        memset(text, 0, sizeof text);
        len = -1;
        r = qr_decode_yuy2(yuy2, 640, 480, text, sizeof text, &len);
        CHECK_EQ(r, QR_DECODE_OK);
        CHECK_EQ(len, 24);
        CHECK(strcmp(text, qr_token_text(i)) == 0);
        CHECK_EQ(qr_token_index(text), i);
    }
    plan.token = 0;

    /* Rotation and mirror variants all decode (the conversion is bottom-up). */
    for (t = 0; t < 8; t++) {
        plan.transform = t;
        CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
        len = -1;
        r = qr_decode_yuy2(yuy2, 640, 480, text, sizeof text, &len);
        CHECK_EQ(r, QR_DECODE_OK);
        CHECK_EQ(len, 24);
        CHECK(strcmp(text, qr_token_text(0)) == 0);
    }
    plan.transform = 0;

    /* RGB24 path / luma plane. */
    plan.token = 1;
    CHECK_EQ(cam_qr_render_rgb24(rgb, 640, 480, &plan), 1);
    for (i = 0; i < 640 * 480; i++) gray[i] = rgb[i * 3 + 1];
    len = -1;
    r = qr_decode_luma(gray, 640, 480, text, sizeof text, &len);
    CHECK_EQ(r, QR_DECODE_OK);
    CHECK_EQ(len, 24);
    CHECK(strcmp(text, qr_token_text(1)) == 0);

    /* Blank frame and unregistered 24-char payload. */
    plan.token = -1;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    r = qr_decode_yuy2(yuy2, 640, 480, text, sizeof text, &len);
    CHECK(r != QR_DECODE_OK);

    plan.token = CAM_QR_TOKEN_UNREGISTERED;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    len = -1;
    r = qr_decode_yuy2(yuy2, 640, 480, text, sizeof text, &len);
    CHECK_EQ(r, QR_DECODE_OK);
    CHECK_EQ(len, 24);
    CHECK(strcmp(text, "UNREGISTERED-QR-TEST-001") == 0);
    CHECK_EQ(qr_token_index(text), -1);

    /* Buffer/argument handling. */
    plan.token = 0;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    {
        char tiny[24];
        CHECK_EQ(qr_decode_yuy2(yuy2, 640, 480, tiny, sizeof tiny, &len), QR_DECODE_TOO_SMALL);
    }
    CHECK_EQ(qr_decode_yuy2(NULL, 640, 480, text, sizeof text, &len), QR_DECODE_BAD_ARG);
    CHECK_EQ(qr_decode_yuy2(yuy2, 639, 480, text, sizeof text, &len), QR_DECODE_BAD_ARG);
    CHECK_EQ(qr_decode_yuy2(yuy2, 24, 24, text, sizeof text, &len), QR_DECODE_BAD_ARG);
    CHECK_EQ(qr_decode_luma(NULL, 640, 480, text, sizeof text, &len), QR_DECODE_BAD_ARG);

    /* Scanner state: new vs duplicate, reset when the code leaves the frame. */
    memset(&st, 0, sizeof st);
    plan.token = 0;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), 0);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), -1);          /* duplicate */
    plan.token = 1;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), 1);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), -1);
    plan.token = -1;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), -1);
    plan.token = 0;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), 0);           /* re-presented */
    plan.token = CAM_QR_TOKEN_UNREGISTERED;
    CHECK_EQ(cam_qr_render_yuy2(yuy2, 640, 480, &plan), 1);
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), -1);          /* not allowlisted */
    CHECK_EQ(qr_scan_yuy2(&st, yuy2, 640, 480), -1);
    CHECK_EQ(qr_scan_yuy2(NULL, yuy2, 640, 480), -1);

    if (failures) {
        fprintf(stderr, "qr_test: %d/%d checks failed\n", failures, checks);
        return 1;
    }
    printf("qr_test: %d checks OK\n", checks);
    return 0;
}
