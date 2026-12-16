/*
 * qr.c - bounded QR reader and promo-token map for the fork camera pipeline.
 *
 * The decoder is the main project's ISO/IEC 18004 version-2/ECC-M reader
 * (mkdx-x64-wt/linux-native/linux_qr.c), adapted here to take YUY2 luma
 * directly and to expose the 28-token allowlist and reward rows.
 *
 * Reward tables are transcribed from MK_AGP3_FINAL.exe v1.18.16 as actually
 * addressed by the award routine 0x007F3C30:
 *   Table A base 0x0098C150, stride 0x24:
 *     +0x00 char id, +0x04 outfit, +0x10 token index, +0x14 prize id.
 *   Table B base 0x0098C3D0, stride 0x20:
 *     +0x00 S1 list, +0x04 S2 list, +0x08 S3 list, +0x0C value,
 *     +0x10 token index, +0x14 prize id, +0x18 extra char, +0x1C extra outfit.
 * (docs/plans/re/qr-rewards.md tabulates the fields as if the record base
 * were the token field at +0x10; that shifts the character/outfit and list
 * columns by one record. The offsets above match the instructions at
 * 0x007F3920 / 0x007F3C30 and the observed token-0 Fire Mario unlock.)
 */
#include "qr.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define QR_N            25
#define QR_TOTAL_CW     44
#define QR_DATA_CW      28
#define QR_ECC_CW       16
#define QR_DATA_MODULES 359

/* Kept as local aliases so the ported decoder body stays identical. */
#define LINUX_QR_OK        QR_DECODE_OK
#define LINUX_QR_NO_CODE   QR_DECODE_NO_CODE
#define LINUX_QR_TOO_SMALL QR_DECODE_TOO_SMALL
#define LINUX_QR_INVALID   QR_DECODE_INVALID
#define LINUX_QR_BAD_ARG   QR_DECODE_BAD_ARG

static const char *const qr_tokens[QR_TOKEN_COUNT] = {
    "Jd9-k$cfetQ.2ZTDx$RvLdcm", /*  0 */
    "a3.B@Ent*JGEWM9_keU@10nJ", /*  1 */
    "M6)gWV/4&X+OiK$bnXWkce2U", /*  2 */
    "Zq.2Yeg~T~F-8#8Vvk3ibS_/", /*  3 */
    "E3(xkMgw&CqQ~5w0TN$oG--V", /*  4 */
    "@Sm68@p2v,5k7jrwDRP-)S#8", /*  5 */
    "S,7fr68k(b!qQUi+,n!G~2G#", /*  6 */
    "e4%Y,P$U-)kV)x2ui$jZ#7EA", /*  7 */
    "x4#NY7u5-6ijk5bzix6NUdC2", /*  8 */
    "Kd3&rKFNBPDaY!dxu64LQw6#", /*  9 */
    "-sL3E65BT!V3#SyST5TS(pu,", /* 10 */
    "q9U#*w$a&BY*ycNy7+X*tWRQ", /* 11 */
    "zTaetwDp(P7V*TZs_h%aXSah", /* 12 */
    "T27nBk9n!Se2PFWqMdqSjmkS", /* 13 */
    "+h&jjF$L_mLz*VKuTvVgFmu_", /* 14 */
    "HAy(aDhA93fzrr&uh7ziafx$", /* 15 */
    "$YHb%Jwv,NCNbrXuiQbYynpD", /* 16 */
    "8k8EAUakw9ZYd.xYVt!9GYtU", /* 17 */
    "XbQnsUnNnt_tr-_i.LAQXd!9", /* 18 */
    "4RWb958k&Qu5GF*3+B9YbjFB", /* 19 */
    "AH_t!XhmsMXkE&+fGE3$Ms3W", /* 20 */
    "uivBRPPPCHfBXPbXrGVACtU#", /* 21 */
    "kdLEzBwMM)W(G5F&ERp5gi!2", /* 22 */
    "WsFW$CpeX9uTD8R-gcUV.h,U", /* 23 */
    "KrKQ$fKBfpXSGKECE77Wvrfb", /* 24 */
    "Qf53x+Sd$93zrT_.7X*THzER", /* 25 */
    "fwbUYN*-J)QhdCRJm-w5rSTY", /* 26 */
    "Uks&FS$ybTEt#RkcA2q*Pzmq"  /* 27 */
};

const char *qr_token_text(int index)
{
    if (index < 0 || index >= QR_TOKEN_COUNT) return NULL;
    return qr_tokens[index];
}

int qr_token_index(const char *text)
{
    int i;
    if (!text || strlen(text) != QR_TOKEN_LEN) return -1;
    for (i = 0; i < QR_TOKEN_COUNT; i++)
        if (strcmp(text, qr_tokens[i]) == 0) return i;
    return -1;
}

/* Table B grant lists (token 6..27 rows from 0x0098C2B8/0x0098C2E0...). */
static const int qr_s1_6[]  = { 76, 0, 54, 69, 1, 6, 87, 98, 51 };
static const int qr_s2_6[]  = { 2 };
static const int qr_s1_7[]  = { 20, 59, 55 };
static const int qr_s2_7[]  = { 15 };
static const int qr_s1_8[]  = { 84, 79, 66 };
static const int qr_s2_8[]  = { 22 };
static const int qr_s1_9[]  = { 26, 27, 28 };
static const int qr_s1_10[] = { 82, 91, 62 };
static const int qr_s1_11[] = { 12, 81, 24 };
static const int qr_s2_15[] = { 24 };
static const int qr_s2_16[] = { 26 };
static const int qr_s3_12[] = { 1, 2 };
static const int qr_s1_17[] = { 117 };
static const int qr_s1_18[] = { 118 };
static const int qr_s1_19[] = { 119 };
static const int qr_s1_20[] = { 120 };
static const int qr_s1_21[] = { 121 };
static const int qr_s2_23[] = { 28 };
static const int qr_s1_24[] = { 85 };
static const int qr_s2_24[] = { 12 };
static const int qr_s1_25[] = { 55, 69 };
static const int qr_s2_25[] = { 28 };
static const int qr_s1_26[] = { 99, 34, 39 };

#define S1_(a) (a), (int)(sizeof(a) / sizeof((a)[0]))
#define S2_(a) (a), (int)(sizeof(a) / sizeof((a)[0]))
#define S3_(a) (a), (int)(sizeof(a) / sizeof((a)[0]))

static const QrReward qr_rewards[QR_TOKEN_COUNT] = {
    {  0, QR_REWARD_A, 0,  0,  0, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    {  1, QR_REWARD_A, 1,  1,  1, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    {  2, QR_REWARD_A, 2,  2,  5, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    {  3, QR_REWARD_A, 5,  3,  7, 2,   0, NULL, 0, NULL, 0, NULL, 0 },
    {  4, QR_REWARD_A, 3,  4, 10, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    {  5, QR_REWARD_A, 6,  5,  4, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    {  6, QR_REWARD_B, 0,  6, 22, 5,   0, S1_(qr_s1_6), S2_(qr_s2_6), NULL, 0 },
    {  7, QR_REWARD_B, 1,  7, 22, 5,   0, S1_(qr_s1_7), S2_(qr_s2_7), NULL, 0 },
    {  8, QR_REWARD_B, 2,  8, 22, 5,   0, S1_(qr_s1_8), S2_(qr_s2_8), NULL, 0 },
    {  9, QR_REWARD_B, 3,  9, 22, 5,   0, S1_(qr_s1_9), NULL, 0, NULL, 0 },
    { 10, QR_REWARD_B, 4, 10, 22, 5,   0, S1_(qr_s1_10), NULL, 0, NULL, 0 },
    { 11, QR_REWARD_B, 5, 11, 22, 5,   0, S1_(qr_s1_11), NULL, 0, NULL, 0 },
    { 12, QR_REWARD_A, 7, 14, 11, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    { 13, QR_REWARD_A, 8, 15,  5, 2,   0, NULL, 0, NULL, 0, NULL, 0 },
    { 14, QR_REWARD_A, 4, 12,  7, 1,   0, NULL, 0, NULL, 0, NULL, 0 },
    { 15, QR_REWARD_B, 6, 16, 22, 5,   0, NULL, 0, S2_(qr_s2_15), S3_(qr_s3_12) },
    { 16, QR_REWARD_B, 7, 17, 22, 5,   0, NULL, 0, S2_(qr_s2_16), S3_(qr_s3_12) },
    { 17, QR_REWARD_B, 8, 18, 22, 5, 200, S1_(qr_s1_17), NULL, 0, NULL, 0 },
    { 18, QR_REWARD_B, 9, 18, 22, 5, 200, S1_(qr_s1_18), NULL, 0, NULL, 0 },
    { 19, QR_REWARD_B,10, 18, 22, 5, 200, S1_(qr_s1_19), NULL, 0, NULL, 0 },
    { 20, QR_REWARD_B,11, 18, 22, 5, 200, S1_(qr_s1_20), NULL, 0, NULL, 0 },
    { 21, QR_REWARD_B,12, 18, 22, 5, 200, S1_(qr_s1_21), NULL, 0, NULL, 0 },
    { 22, QR_REWARD_A, 9, 19,  0, 2,   0, NULL, 0, NULL, 0, NULL, 0 },
    { 23, QR_REWARD_B,13, 20, 22, 5,   0, NULL, 0, S2_(qr_s2_23), S3_(qr_s3_12) },
    { 24, QR_REWARD_B,14, 21, 13, 0,   0, S1_(qr_s1_24), S2_(qr_s2_24), NULL, 0 },
    { 25, QR_REWARD_B,15, 22, 22, 5,   0, S1_(qr_s1_25), S2_(qr_s2_25), NULL, 0 },
    { 26, QR_REWARD_B,16, 23, 22, 5,   0, S1_(qr_s1_26), NULL, 0, NULL, 0 },
    { 27, QR_REWARD_SPECIAL,17,24, 22, 5, 0, NULL, 0, NULL, 0, NULL, 0 }
};

#undef S1_
#undef S2_
#undef S3_

const QrReward *qr_reward_for_token(int token)
{
    if (token < 0 || token >= QR_TOKEN_COUNT) return NULL;
    return &qr_rewards[token];
}

static void qr_wr32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF);
    p[3] = (uint8_t)((v >> 24) & 0xFF);
}

int qr_scene_for_token(int token, uint8_t scene[QR_SCENE_SIZE])
{
    const QrReward *r = qr_reward_for_token(token);
    if (!scene || !r) return 0;
    memset(scene, 0, QR_SCENE_SIZE);
    qr_wr32(scene + 0x2B8, (uint32_t)token);
    qr_wr32(scene + 0x2BC, 0xFFFFFFFFu); /* A row = none */
    qr_wr32(scene + 0x2C0, 0xFFFFFFFFu); /* B row = none */
    qr_wr32(scene + 0x2C8, 0);           /* B numeric award */
    if (r->kind == QR_REWARD_A) {
        qr_wr32(scene + 0x2BC, (uint32_t)r->row);
    } else if (r->kind == QR_REWARD_B) {
        qr_wr32(scene + 0x2C0, (uint32_t)r->row);
        qr_wr32(scene + 0x2C8, (uint32_t)r->value);
    }
    return 1;
}

/* -------------------------------------------------------------- GF(256)/RS */

static uint8_t g_gf_exp[512];
static uint8_t g_gf_log[256];
static int g_gf_ready;

static void gf_init(void)
{
    unsigned x = 1;
    unsigned i;
    if (g_gf_ready) return;
    for (i = 0; i < 255; i++) {
        g_gf_exp[i] = (uint8_t)x;
        g_gf_log[x] = (uint8_t)i;
        x <<= 1;
        if (x & 0x100u) x ^= 0x11Du;
    }
    for (i = 255; i < sizeof g_gf_exp; i++) g_gf_exp[i] = g_gf_exp[i - 255];
    g_gf_log[0] = 0;
    g_gf_ready = 1;
}

static uint8_t gf_mul(uint8_t a, uint8_t b)
{
    if (!a || !b) return 0;
    return g_gf_exp[g_gf_log[a] + g_gf_log[b]];
}

static uint8_t gf_div(uint8_t a, uint8_t b)
{
    if (!a) return 0;
    if (!b) return 0; /* callers guarantee non-zero divisors */
    return g_gf_exp[(g_gf_log[a] + 255 - g_gf_log[b]) % 255];
}

/* Correct codewords in place. Returns 0 on success. */
static int rs_correct(uint8_t cw[QR_TOTAL_CW])
{
    uint8_t s[QR_ECC_CW];
    uint8_t c[QR_ECC_CW + 1];
    uint8_t b[QR_ECC_CW + 1];
    uint8_t t[QR_ECC_CW + 1];
    int L = 0, m = 1, i, j, k, n;
    uint8_t bb = 1;
    int pos[QR_ECC_CW];
    int npos = 0;

    gf_init();
    for (k = 0; k < QR_ECC_CW; k++) {
        uint8_t v = 0;
        uint8_t x = g_gf_exp[k];
        for (i = 0; i < QR_TOTAL_CW; i++) v = (uint8_t)(gf_mul(v, x) ^ cw[i]);
        s[k] = v;
    }
    for (k = 0; k < QR_ECC_CW; k++)
        if (s[k]) break;
    if (k == QR_ECC_CW) return 0; /* no errors */

    memset(c, 0, sizeof c);
    memset(b, 0, sizeof b);
    c[0] = 1;
    b[0] = 1;
    for (n = 0; n < QR_ECC_CW; n++) {
        uint8_t d = s[n];
        for (i = 1; i <= L; i++) d ^= gf_mul(c[i], s[n - i]);
        if (!d) {
            m++;
            continue;
        }
        memcpy(t, c, sizeof t);
        {
            uint8_t coef = gf_div(d, bb);
            for (i = 0; i + m <= QR_ECC_CW; i++)
                c[i + m] ^= gf_mul(coef, b[i]);
        }
        if (2 * L <= n) {
            L = n + 1 - L;
            memcpy(b, t, sizeof b);
            bb = d;
            m = 1;
        } else {
            m++;
        }
    }
    if (L <= 0 || 2 * L > QR_ECC_CW) return -1;

    for (i = 0; i < QR_TOTAL_CW; i++) {
        int e = QR_TOTAL_CW - 1 - i;
        uint8_t xinv = g_gf_exp[(255 - (e % 255)) % 255];
        uint8_t v = 0;
        uint8_t xp = 1;
        for (j = 0; j <= L; j++) {
            v ^= gf_mul(c[j], xp);
            xp = gf_mul(xp, xinv);
        }
        if (!v) {
            if (npos >= QR_ECC_CW) return -1;
            pos[npos++] = i;
        }
    }
    if (npos != L) return -1;

    {
        uint8_t a[QR_ECC_CW][QR_ECC_CW + 1];
        memset(a, 0, sizeof a);
        for (k = 0; k < npos; k++) {
            for (j = 0; j < npos; j++) {
                int e = QR_TOTAL_CW - 1 - pos[j];
                a[k][j] = g_gf_exp[(e * k) % 255];
            }
            a[k][npos] = s[k];
        }
        for (i = 0; i < npos; i++) {
            int piv = i;
            while (piv < npos && !a[piv][i]) piv++;
            if (piv == npos) return -1;
            if (piv != i) {
                for (j = i; j <= npos; j++) {
                    uint8_t tmp = a[i][j];
                    a[i][j] = a[piv][j];
                    a[piv][j] = tmp;
                }
            }
            {
                uint8_t inv = gf_div(1, a[i][i]);
                for (j = i; j <= npos; j++) a[i][j] = gf_mul(a[i][j], inv);
            }
            for (k = 0; k < npos; k++) {
                if (k != i && a[k][i]) {
                    uint8_t f = a[k][i];
                    for (j = i; j <= npos; j++)
                        a[k][j] ^= gf_mul(f, a[i][j]);
                }
            }
        }
        for (j = 0; j < npos; j++) cw[pos[j]] ^= a[j][npos];
    }

    for (k = 0; k < QR_ECC_CW; k++) {
        uint8_t v = 0;
        uint8_t x = g_gf_exp[k];
        for (i = 0; i < QR_TOTAL_CW; i++) v = (uint8_t)(gf_mul(v, x) ^ cw[i]);
        if (v) return -1;
    }
    return 0;
}

/* ------------------------------------------------------------- QR matrix */

static int qr_is_function(int x, int y)
{
    if (x < 0 || x >= QR_N || y < 0 || y >= QR_N) return 1;
    if ((x <= 7 && y <= 7) || (x >= 17 && y <= 7) || (x <= 7 && y >= 17))
        return 1;
    if (x == 6 || y == 6) return 1;
    if (x >= 16 && x <= 20 && y >= 16 && y <= 20) return 1;
    if (y == 8 && (x <= 8 || x >= 17)) return 1;
    if (x == 8 && (y <= 8 || y >= 17)) return 1;
    return 0;
}

static int qr_mask_bit(int mask, int y, int x)
{
    switch (mask) {
    case 0: return ((y + x) & 1) == 0;
    case 1: return (y & 1) == 0;
    case 2: return x % 3 == 0;
    case 3: return (y + x) % 3 == 0;
    case 4: return ((y / 2) + (x / 3)) % 2 == 0;
    case 5: return ((y * x) % 2) + ((y * x) % 3) == 0;
    case 6: return (((y * x) % 2) + ((y * x) % 3)) % 2 == 0;
    default: return (((y + x) % 2) + ((y * x) % 3)) % 2 == 0;
    }
}

static uint16_t qr_format_code(int data)
{
    int rem = data;
    int i;
    for (i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >> 9) * 0x537);
    return (uint16_t)(((data << 10) | (rem & 0x3FF)) ^ 0x5412);
}

static int qr_popcount15(uint16_t v)
{
    int n = 0;
    while (v) {
        n += v & 1;
        v >>= 1;
    }
    return n;
}

static int qr_format_read(uint16_t bits, int *ecc, int *mask, int *dist_out)
{
    int data, best = -1, bestd = 16;
    for (data = 0; data < 32; data++) {
        int d = qr_popcount15((uint16_t)(bits ^ qr_format_code(data)));
        if (d < bestd) {
            bestd = d;
            best = data;
        }
    }
    if (best < 0 || bestd > 3) return 0;
    *ecc = (best >> 3) & 3;
    *mask = best & 7;
    *dist_out = bestd;
    return 1;
}

static int qr_read_codewords(const uint8_t m[QR_N][QR_N], int mask,
                             uint8_t cw[QR_TOTAL_CW])
{
    int bit = 0;
    int right, vert, j;
    memset(cw, 0, QR_TOTAL_CW);
    for (right = QR_N - 1; right >= 1; right -= 2) {
        int upward;
        if (right == 6) right = 5;
        upward = ((right + 1) & 2) == 0;
        for (vert = 0; vert < QR_N; vert++) {
            int y = upward ? QR_N - 1 - vert : vert;
            for (j = 0; j < 2; j++) {
                int x = right - j;
                if (qr_is_function(x, y)) continue;
                if (bit < QR_TOTAL_CW * 8) {
                    int v = m[y][x] ^ qr_mask_bit(mask, y, x);
                    cw[bit >> 3] |= (uint8_t)(v << (7 - (bit & 7)));
                }
                bit++;
            }
        }
    }
    return bit == QR_DATA_MODULES;
}

static int qr_get_bits(const uint8_t *cw, int nbits, int *pos, int n)
{
    int v = 0;
    int i;
    if (n < 0 || n > 24 || *pos < 0 || *pos + n > nbits) return -1;
    for (i = 0; i < n; i++) {
        int p = *pos + i;
        v = (v << 1) | ((cw[p >> 3] >> (7 - (p & 7))) & 1);
    }
    *pos += n;
    return v;
}

/* Returns 1 on a valid game payload, 0 on a non-game payload, -1 if too small. */
static int qr_parse_payload(const uint8_t cw[QR_TOTAL_CW], char *text,
                            size_t capacity, int *out_len)
{
    int pos = 0;
    int mode, len, i;
    mode = qr_get_bits(cw, QR_DATA_CW * 8, &pos, 4);
    if (mode != 4) return 0; /* byte mode */
    len = qr_get_bits(cw, QR_DATA_CW * 8, &pos, 8);
    if (len != 24) return 0;
    if (capacity < (size_t)len + 1) return -1;
    for (i = 0; i < len; i++) {
        int b = qr_get_bits(cw, QR_DATA_CW * 8, &pos, 8);
        if (b < 0x21 || b > 0x7E) return 0;
        text[i] = (char)b;
    }
    text[len] = '\0';
    if (pos + 4 <= QR_DATA_CW * 8) {
        int term = qr_get_bits(cw, QR_DATA_CW * 8, &pos, 4);
        if (term != 0) return 0;
    }
    *out_len = len;
    return 1;
}

/* 1 = decoded, 0 = not this orientation, -1 = text buffer too small. */
static int qr_decode_oriented(const uint8_t m[QR_N][QR_N], char *text,
                              size_t capacity, int *out_len)
{
    uint16_t f1 = 0, f2 = 0;
    int i, e1, m1, d1, e2, m2, d2, ecc, mask;
    int ok1, ok2;
    uint8_t cw[QR_TOTAL_CW];

    for (i = 0; i <= 5; i++) f1 |= (uint16_t)(m[i][8] << i);
    f1 |= (uint16_t)(m[7][8] << 6);
    f1 |= (uint16_t)(m[8][8] << 7);
    f1 |= (uint16_t)(m[8][7] << 8);
    for (i = 9; i < 15; i++) f1 |= (uint16_t)(m[8][14 - i] << i);
    for (i = 0; i < 8; i++) f2 |= (uint16_t)(m[8][QR_N - 1 - i] << i);
    for (i = 8; i < 15; i++)
        f2 |= (uint16_t)(m[QR_N - 15 + i][8] << i);

    ok1 = qr_format_read(f1, &e1, &m1, &d1);
    ok2 = qr_format_read(f2, &e2, &m2, &d2);
    if (!ok1 && !ok2) return 0;
    if (ok1 && ok2) {
        if (e1 == e2 && m1 == m2) {
            ecc = e1;
            mask = m1;
        } else if (d1 <= d2) {
            ecc = e1;
            mask = m1;
        } else {
            ecc = e2;
            mask = m2;
        }
    } else if (ok1) {
        ecc = e1;
        mask = m1;
    } else {
        ecc = e2;
        mask = m2;
    }
    if (ecc != 0) return 0; /* ECC M only */

    if (!qr_read_codewords(m, mask, cw)) return 0;
    if (rs_correct(cw) != 0) return 0;
    return qr_parse_payload(cw, text, capacity, out_len);
}

static void qr_transform(const uint8_t in[QR_N][QR_N], int t,
                         uint8_t out[QR_N][QR_N])
{
    int x, y;
    for (y = 0; y < QR_N; y++) {
        for (x = 0; x < QR_N; x++) {
            int sx, sy;
            switch (t) {
            case 1: sx = QR_N - 1 - x; sy = y; break;
            case 2: sx = x; sy = QR_N - 1 - y; break;
            case 3: sx = QR_N - 1 - x; sy = QR_N - 1 - y; break;
            case 4: sx = y; sy = x; break;
            case 5: sx = QR_N - 1 - y; sy = x; break;
            case 6: sx = y; sy = QR_N - 1 - x; break;
            case 7: sx = QR_N - 1 - y; sy = QR_N - 1 - x; break;
            default: sx = x; sy = y; break;
            }
            out[y][x] = in[sy][sx];
        }
    }
}

/* ------------------------------------------------------------- frame scan */

typedef struct {
    int minx, miny, maxx, maxy, area;
    double cx, cy;
} QrComp;

typedef struct {
    double x, y, m;
} QrFinder;

#define QR_MAX_COMPS 384
#define QR_MAX_FINDERS 24

static int qr_otsu(const uint8_t *gray, int n)
{
    int hist[256];
    int i;
    int total = 0;
    double sum = 0.0, sum_b = 0.0, w_b = 0.0;
    double best = -1.0;
    int threshold = 128;
    memset(hist, 0, sizeof hist);
    for (i = 0; i < n; i++) hist[gray[i]]++;
    for (i = 0; i < 256; i++) {
        total += hist[i];
        sum += (double)i * hist[i];
    }
    if (!total) return threshold;
    for (i = 0; i < 256; i++) {
        double w_f, m_b, m_f, var;
        w_b += hist[i];
        if (!w_b) continue;
        w_f = (double)total - w_b;
        if (!w_f) break;
        sum_b += (double)i * hist[i];
        m_b = sum_b / w_b;
        m_f = (sum - sum_b) / w_f;
        var = w_b * w_f * (m_b - m_f) * (m_b - m_f);
        if (var > best) {
            best = var;
            threshold = i;
        }
    }
    return threshold;
}

static int qr_components(const uint8_t *bin, int w, int h, QrComp *out, int max)
{
    uint16_t *label;
    int *stack;
    int n = w * h;
    int nc = 0;
    int i;
    label = (uint16_t *)malloc((size_t)n * sizeof *label);
    stack = (int *)malloc((size_t)n * sizeof *stack);
    if (!label || !stack) {
        free(label);
        free(stack);
        return 0;
    }
    memset(label, 0xFF, (size_t)n * sizeof *label);
    for (i = 0; i < n; i++) {
        int head = 0, tail = 0;
        int minx, miny, maxx, maxy;
        long sx = 0, sy = 0;
        int area = 0;
        if (!bin[i] || label[i] != 0xFFFF) continue;
        if (nc >= max) {
            label[i] = 0xFFFE;
            continue;
        }
        label[i] = (uint16_t)nc;
        stack[tail++] = i;
        minx = maxx = i % w;
        miny = maxy = i / w;
        while (head < tail) {
            int p = stack[head++];
            int x = p % w, y = p / w;
            area++;
            sx += x;
            sy += y;
            if (x < minx) minx = x;
            if (x > maxx) maxx = x;
            if (y < miny) miny = y;
            if (y > maxy) maxy = y;
            if (x > 0 && bin[p - 1] && label[p - 1] == 0xFFFF) {
                label[p - 1] = (uint16_t)nc;
                stack[tail++] = p - 1;
            }
            if (x + 1 < w && bin[p + 1] && label[p + 1] == 0xFFFF) {
                label[p + 1] = (uint16_t)nc;
                stack[tail++] = p + 1;
            }
            if (y > 0 && bin[p - w] && label[p - w] == 0xFFFF) {
                label[p - w] = (uint16_t)nc;
                stack[tail++] = p - w;
            }
            if (y + 1 < h && bin[p + w] && label[p + w] == 0xFFFF) {
                label[p + w] = (uint16_t)nc;
                stack[tail++] = p + w;
            }
        }
        out[nc].minx = minx;
        out[nc].miny = miny;
        out[nc].maxx = maxx;
        out[nc].maxy = maxy;
        out[nc].area = area;
        out[nc].cx = (double)sx / area;
        out[nc].cy = (double)sy / area;
        nc++;
    }
    free(label);
    free(stack);
    return nc;
}

static int qr_find_finders(const QrComp *c, int nc, int w, int h, QrFinder *f,
                           int maxf)
{
    int i, j, nf = 0;
    for (i = 0; i < nc && nf < maxf; i++) {
        int bw = c[i].maxx - c[i].minx + 1;
        int bh = c[i].maxy - c[i].miny + 1;
        double aspect, fill;
        int best = -1;
        double bestd = 1e30;
        if (bw < 8 || bh < 8) continue;
        if (bw > w / 2 || bh > h / 2) continue;
        aspect = (double)bw / (double)bh;
        if (aspect < 0.55 || aspect > 1.8) continue;
        fill = (double)c[i].area / ((double)bw * (double)bh);
        if (fill < 0.24 || fill > 0.72) continue;
        for (j = 0; j < nc; j++) {
            int cw_, ch;
            double cfill, dx, dy, d;
            if (j == i) continue;
            cw_ = c[j].maxx - c[j].minx + 1;
            ch = c[j].maxy - c[j].miny + 1;
            if (cw_ < 4 || ch < 4 || cw_ > bw * 0.7 || ch > bh * 0.7) continue;
            cfill = (double)c[j].area / ((double)cw_ * (double)ch);
            if (cfill < 0.55) continue;
            if (c[j].cx < c[i].minx + bw * 0.18 ||
                c[j].cx > c[i].maxx - bw * 0.18 ||
                c[j].cy < c[i].miny + bh * 0.18 ||
                c[j].cy > c[i].maxy - bh * 0.18)
                continue;
            dx = c[j].cx - c[i].cx;
            dy = c[j].cy - c[i].cy;
            d = dx * dx + dy * dy;
            if (d < bestd) {
                bestd = d;
                best = j;
            }
        }
        if (best >= 0) {
            double m = ((double)bw + (double)bh) / 14.0;
            int duplicate = 0;
            for (j = 0; j < nf; j++) {
                double dx = f[j].x - c[best].cx;
                double dy = f[j].y - c[best].cy;
                if (dx * dx + dy * dy < 4.0) {
                    duplicate = 1;
                    break;
                }
            }
            if (!duplicate) {
                f[nf].x = c[best].cx;
                f[nf].y = c[best].cy;
                f[nf].m = m;
                nf++;
            }
        }
    }
    return nf;
}

static void qr_sample(const uint8_t *gray, int w, int h, int threshold,
                      const QrFinder *tl, const QrFinder *tr,
                      const QrFinder *bl, double m_est,
                      uint8_t out[QR_N][QR_N])
{
    double ux = (tr->x - tl->x) / 18.0;
    double uy = (tr->y - tl->y) / 18.0;
    double vx = (bl->x - tl->x) / 18.0;
    double vy = (bl->y - tl->y) / 18.0;
    int rad = (int)(m_est * 0.18 + 0.5);
    int mx, my;
    if (rad < 0) rad = 0;
    if (rad > 2) rad = 2;
    for (my = 0; my < QR_N; my++) {
        for (mx = 0; mx < QR_N; mx++) {
            double px = tl->x + (mx - 3) * ux + (my - 3) * vx;
            double py = tl->y + (mx - 3) * uy + (my - 3) * vy;
            int ix = (int)floor(px + 0.5);
            int iy = (int)floor(py + 0.5);
            int dx, dy, dark = 0, total = 0;
            for (dy = -rad; dy <= rad; dy++) {
                for (dx = -rad; dx <= rad; dx++) {
                    int x = ix + dx, y = iy + dy;
                    if (x < 0 || x >= w || y < 0 || y >= h) continue;
                    total++;
                    if (gray[y * w + x] <= threshold) dark++;
                }
            }
            out[my][mx] = (total && dark * 2 >= total) ? 1 : 0;
        }
    }
}

static double qr_dist(const QrFinder *a, const QrFinder *b)
{
    double dx = a->x - b->x, dy = a->y - b->y;
    return sqrt(dx * dx + dy * dy);
}

int qr_decode_luma(const uint8_t *gray, int width, int height, char *text,
                   size_t capacity, int *out_len)
{
    uint8_t *bin;
    QrComp *comps;
    QrFinder finders[QR_MAX_FINDERS];
    int n, nc, nf, i, threshold, saw = 0;

    if (!gray || !text || width < QR_N || height < QR_N ||
        width > 4096 || height > 4096)
        return QR_DECODE_BAD_ARG;
    if (capacity < 25) return QR_DECODE_TOO_SMALL;
    n = width * height;
    bin = (uint8_t *)malloc((size_t)n);
    comps = (QrComp *)malloc(sizeof *comps * QR_MAX_COMPS);
    if (!bin || !comps) {
        free(bin);
        free(comps);
        return QR_DECODE_BAD_ARG;
    }
    threshold = qr_otsu(gray, n);
    for (i = 0; i < n; i++) bin[i] = gray[i] <= threshold ? 1 : 0;
    nc = qr_components(bin, width, height, comps, QR_MAX_COMPS);
    free(bin);
    nf = qr_find_finders(comps, nc, width, height, finders, QR_MAX_FINDERS);
    free(comps);
    if (nf < 3) return QR_DECODE_NO_CODE;

    for (i = 0; i < nf; i++) {
        int j, k;
        for (j = i + 1; j < nf; j++) {
            for (k = j + 1; k < nf; k++) {
                double dij = qr_dist(&finders[i], &finders[j]);
                double dik = qr_dist(&finders[i], &finders[k]);
                double djk = qr_dist(&finders[j], &finders[k]);
                int p1, p2, tl;
                double leg1, leg2, hyp;
                if (dij >= dik && dij >= djk) {
                    p1 = i; p2 = j; tl = k;
                } else if (dik >= dij && dik >= djk) {
                    p1 = i; p2 = k; tl = j;
                } else {
                    p1 = j; p2 = k; tl = i;
                }
                leg1 = qr_dist(&finders[tl], &finders[p1]);
                leg2 = qr_dist(&finders[tl], &finders[p2]);
                hyp = qr_dist(&finders[p1], &finders[p2]);
                if (leg1 < 4.0 || leg2 < 4.0) continue;
                if (leg1 / leg2 < 0.7 || leg1 / leg2 > 1.4) continue;
                if (hyp / leg1 < 1.2 || hyp / leg1 > 1.75) continue;
                {
                    double mmin = finders[tl].m, mmax = finders[tl].m;
                    double mmid = (finders[tl].m + finders[p1].m +
                                   finders[p2].m) / 3.0;
                    int s;
                    if (finders[p1].m < mmin) mmin = finders[p1].m;
                    if (finders[p2].m < mmin) mmin = finders[p2].m;
                    if (finders[p1].m > mmax) mmax = finders[p1].m;
                    if (finders[p2].m > mmax) mmax = finders[p2].m;
                    if (mmin > 0.0 && mmax / mmin > 1.8) continue;
                    saw = 1;
                    for (s = 0; s < 2; s++) {
                        const QrFinder *tr = s ? &finders[p2] : &finders[p1];
                        const QrFinder *bl = s ? &finders[p1] : &finders[p2];
                        uint8_t base[QR_N][QR_N];
                        int t;
                        qr_sample(gray, width, height, threshold,
                                  &finders[tl], tr, bl, mmid, base);
                        for (t = 0; t < 8; t++) {
                            uint8_t oriented[QR_N][QR_N];
                            int len = 0;
                            int r;
                            qr_transform(base, t, oriented);
                            r = qr_decode_oriented(oriented, text, capacity,
                                                   &len);
                            if (r == 1) {
                                if (out_len) *out_len = len;
                                return QR_DECODE_OK;
                            }
                            if (r < 0) return QR_DECODE_TOO_SMALL;
                        }
                    }
                }
            }
        }
    }
    return saw ? QR_DECODE_INVALID : QR_DECODE_NO_CODE;
}

int qr_decode_yuy2(const uint8_t *yuy2, int width, int height,
                   char *text, size_t capacity, int *out_len)
{
    uint8_t *luma;
    size_t n, i;
    int r;
    if (!yuy2 || !text || width <= 0 || height <= 0 || (width & 1))
        return QR_DECODE_BAD_ARG;
    if (width < QR_N || height < QR_N || width > 4096 || height > 4096)
        return QR_DECODE_BAD_ARG;
    n = (size_t)width * (size_t)height;
    luma = (uint8_t *)malloc(n);
    if (!luma) return QR_DECODE_BAD_ARG;
    for (i = 0; i < n; i++) luma[i] = yuy2[i * 2u];
    r = qr_decode_luma(luma, width, height, text, capacity, out_len);
    free(luma);
    return r;
}

int qr_scan_yuy2(QrScanState *state, const uint8_t *yuy2, int width, int height)
{
    char text[64];
    int len = 0;
    int r;
    if (!state) return -1;
    r = qr_decode_yuy2(yuy2, width, height, text, sizeof text, &len);
    if (r != QR_DECODE_OK) {
        state->have = 0;
        return -1;
    }
    if (state->have && strcmp(state->last, text) == 0) return -1;
    memcpy(state->last, text, QR_TOKEN_LEN + 1);
    state->last[QR_TOKEN_LEN] = '\0';
    state->have = 1;
    return qr_token_index(text);
}
