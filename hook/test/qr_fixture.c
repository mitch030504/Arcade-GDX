/*
 * qr_fixture.c - host-test copy of mkdx-x64-wt linux_camera_qrgen.c
 * (deterministic version-2/ECC-M QR fixture generator).
 *
 * Scope is deliberately the game's payload shape: 25x25 modules, ECC level M,
 * byte mode, exactly 24 printable non-space ASCII characters. The matrix is
 * placed inside a 4-module quiet border (33x33 modules) and rendered at
 * 5 px/module because that is the scale the shipped DLL and the native
 * linux_qr.c reader accepted (330x330 and 495x495 returned "no code" in the
 * D07 probe).
 *
 * The encoder is written from ISO/IEC 18004. GF(256) tables are built per
 * call on the stack, so the module has no mutable global state and can be
 * used from more than one camera worker at once.
 */
#include "qr_fixture.h"

#include <string.h>

#define CQ_N             25
#define CQ_DATA_CW       28
#define CQ_ECC_CW        16
#define CQ_DATA_BITS     (CQ_DATA_CW * 8)

#define CQ_QUIET         CAM_QR_QUIET_MODULES
#define CQ_TOTAL         CAM_QR_MODULES

typedef struct CqGf {
    uint8_t exp[512];
    uint8_t log[256];
} CqGf;

static const char *const cq_tokens[CAM_QR_KNOWN_TOKENS] = {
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

static const char cq_unregistered_token[] = "UNREGISTERED-QR-TEST-001";

static const char *cq_resolve_token(int token)
{
    if (token >= 0 && token < CAM_QR_KNOWN_TOKENS)
        return cq_tokens[token];
    if (token == CAM_QR_TOKEN_UNREGISTERED)
        return cq_unregistered_token;
    return NULL;
}

void cam_qr_config_default(CamQrConfig *config)
{
    if (!config) return;
    config->sequence = CAM_QR_SEQ_HOLD;
    config->token = 0;
}

int cam_qr_token_text(int token, char out[CAM_QR_TOKEN_LEN + 1])
{
    const char *src;
    if (!out) return 0;
    src = cq_resolve_token(token);
    if (!src) return 0;
    memcpy(out, src, CAM_QR_TOKEN_LEN + 1);
    return 1;
}

/* --------------------------------------------------------------- GF(256) */

static void cq_gf_init(CqGf *gf)
{
    unsigned x = 1, i;
    memset(gf, 0, sizeof *gf);
    for (i = 0; i < 255; i++) {
        gf->exp[i] = (uint8_t)x;
        gf->log[x] = (uint8_t)i;
        x <<= 1;
        if (x & 0x100u) x ^= 0x11Du;   /* x^8 + x^4 + x^3 + x^2 + 1 */
    }
    for (i = 255; i < sizeof gf->exp; i++) gf->exp[i] = gf->exp[i - 255];
}

static uint8_t cq_mul(const CqGf *gf, uint8_t a, uint8_t b)
{
    if (!a || !b) return 0;
    return gf->exp[gf->log[a] + gf->log[b]];
}

/* Reed-Solomon remainder for the version-2-M block (28 data, 16 ECC). */
static void cq_rs_encode(const CqGf *gf, const uint8_t *data, int dlen,
                         uint8_t *ecc, int elen)
{
    uint8_t gen[64];
    uint8_t rem[64];
    int i, j, glen = 1;

    memset(gen, 0, sizeof gen);
    memset(rem, 0, sizeof rem);
    gen[0] = 1;
    for (i = 0; i < elen; i++) {
        uint8_t root = gf->exp[i];
        gen[glen] = 0;
        for (j = glen; j >= 1; j--)
            gen[j] ^= cq_mul(gf, gen[j - 1], root);
        glen++;
    }
    for (i = 0; i < dlen; i++) {
        uint8_t factor = data[i] ^ rem[0];
        memmove(rem, rem + 1, (size_t)(elen - 1));
        rem[elen - 1] = 0;
        for (j = 0; j < elen; j++)
            rem[j] ^= cq_mul(gf, gen[j + 1], factor);
    }
    memcpy(ecc, rem, (size_t)elen);
}

/* Format information: 2 ECC bits (M = 00) and 3 mask bits, BCH(15,5). */
static uint16_t cq_format_code(int mask)
{
    int data = mask & 7;
    int rem = data, i;
    for (i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >> 9) * 0x537);
    return (uint16_t)(((data << 10) | (rem & 0x3FF)) ^ 0x5412);
}

/* --------------------------------------------------------------- matrix */

static int cq_is_function(int x, int y)
{
    if (x < 0 || x >= CQ_N || y < 0 || y >= CQ_N) return 1;
    if ((x <= 7 && y <= 7) || (x >= 17 && y <= 7) || (x <= 7 && y >= 17))
        return 1;
    if (x == 6 || y == 6) return 1;
    if (x >= 16 && x <= 20 && y >= 16 && y <= 20) return 1;
    if (y == 8 && (x <= 8 || x >= 17)) return 1;
    if (x == 8 && (y <= 8 || y >= 17)) return 1;
    return 0;
}

static int cq_mask_bit(int mask, int y, int x)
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

static void cq_draw_finder(uint8_t m[CQ_N][CQ_N], int x0, int y0)
{
    int x, y;
    for (y = 0; y < 7; y++) {
        for (x = 0; x < 7; x++) {
            int dark = (x == 0 || x == 6 || y == 0 || y == 6) ||
                       (x >= 2 && x <= 4 && y >= 2 && y <= 4);
            m[y0 + y][x0 + x] = dark ? 1 : 0;
        }
    }
}

static void cq_append(uint8_t *buf, int *bitpos, int value, int n)
{
    int i;
    for (i = n - 1; i >= 0; i--) {
        int p = *bitpos;
        if (value & (1 << i)) buf[p >> 3] |= (uint8_t)(1u << (7 - (p & 7)));
        (*bitpos)++;
    }
}

static int cq_payload_ok(const char *payload)
{
    size_t i;
    if (strlen(payload) != CAM_QR_TOKEN_LEN) return 0;
    for (i = 0; i < CAM_QR_TOKEN_LEN; i++) {
        unsigned char c = (unsigned char)payload[i];
        if (c < 0x21 || c > 0x7E) return 0;
    }
    return 1;
}

/* Fixed mask 2. Any of the eight masks decodes; the value is documented so
 * a fixture comparison is stable across builds. */
#define CQ_MASK 2

static int cq_build_code(const char *payload, uint8_t m[CQ_N][CQ_N])
{
    CqGf gf;
    uint8_t data[CQ_DATA_CW];
    uint8_t ecc[CQ_ECC_CW];
    uint8_t cw[CQ_DATA_CW + CQ_ECC_CW];
    int bitpos = 0, i, right, vert, j, bit = 0;
    uint16_t fmt;

    memset(m, 0, (size_t)CQ_N * CQ_N);
    if (!cq_payload_ok(payload)) return 0;

    cq_gf_init(&gf);
    memset(data, 0, sizeof data);
    memset(ecc, 0, sizeof ecc);

    cq_draw_finder(m, 0, 0);
    cq_draw_finder(m, 18, 0);
    cq_draw_finder(m, 0, 18);
    for (i = 8; i < 17; i++) {
        m[6][i] = (i % 2 == 0) ? 1 : 0;
        m[i][6] = (i % 2 == 0) ? 1 : 0;
    }
    /* Alignment pattern: 5x5 dark ring with a dark centre. */
    for (i = -2; i <= 2; i++) {
        for (j = -2; j <= 2; j++) {
            int ai = i < 0 ? -i : i;
            int aj = j < 0 ? -j : j;
            int dark = (ai == 2 || aj == 2 || (i == 0 && j == 0));
            m[18 + i][18 + j] = dark ? 1 : 0;
        }
    }

    /* Byte mode, 8-bit character count, 24 characters. */
    cq_append(data, &bitpos, 4, 4);
    cq_append(data, &bitpos, CAM_QR_TOKEN_LEN, 8);
    for (i = 0; i < CAM_QR_TOKEN_LEN; i++)
        cq_append(data, &bitpos, (unsigned char)payload[i], 8);
    while (bitpos < CQ_DATA_BITS && bitpos % 8 != 0)
        cq_append(data, &bitpos, 0, 1);
    for (i = 0; bitpos < CQ_DATA_BITS; i++)
        cq_append(data, &bitpos, (i & 1) ? 0x11 : 0xEC, 8);

    cq_rs_encode(&gf, data, CQ_DATA_CW, ecc, CQ_ECC_CW);
    memcpy(cw, data, CQ_DATA_CW);
    memcpy(cw + CQ_DATA_CW, ecc, CQ_ECC_CW);

    /* Zig-zag placement, skipping the vertical timing column. */
    for (right = CQ_N - 1; right >= 1; right -= 2) {
        int upward;
        if (right == 6) right = 5;
        upward = ((right + 1) & 2) == 0;
        for (vert = 0; vert < CQ_N; vert++) {
            int y = upward ? CQ_N - 1 - vert : vert;
            for (j = 0; j < 2; j++) {
                int x = right - j;
                if (cq_is_function(x, y)) continue;
                if (bit < (CQ_DATA_CW + CQ_ECC_CW) * 8) {
                    int v = (cw[bit >> 3] >> (7 - (bit & 7))) & 1;
                    m[y][x] = (uint8_t)(v ^ cq_mask_bit(CQ_MASK, y, x));
                    bit++;
                }
            }
        }
    }

    fmt = cq_format_code(CQ_MASK);
    for (i = 0; i <= 5; i++) m[i][8] = (fmt >> i) & 1;
    m[7][8] = (fmt >> 6) & 1;
    m[8][8] = (fmt >> 7) & 1;
    m[8][7] = (fmt >> 8) & 1;
    for (i = 9; i < 15; i++) m[8][14 - i] = (fmt >> i) & 1;
    for (i = 0; i < 8; i++) m[8][CQ_N - 1 - i] = (fmt >> i) & 1;
    for (i = 8; i < 15; i++) m[CQ_N - 15 + i][8] = (fmt >> i) & 1;
    m[17][8] = 1;   /* dark module */
    return 1;
}

int cam_qr_build(int token, uint8_t modules[CAM_QR_MODULES][CAM_QR_MODULES])
{
    const char *payload;
    uint8_t code[CQ_N][CQ_N];
    int x, y;

    if (!modules) return 0;
    payload = cq_resolve_token(token);
    if (!payload) {
        memset(modules, 0, (size_t)CQ_TOTAL * CQ_TOTAL);
        return 0;
    }
    if (!cq_build_code(payload, code)) return 0;
    memset(modules, 0, (size_t)CQ_TOTAL * CQ_TOTAL);
    for (y = 0; y < CQ_N; y++)
        for (x = 0; x < CQ_N; x++)
            modules[y + CQ_QUIET][x + CQ_QUIET] = code[y][x];
    return 1;
}

void cam_qr_apply_transform(uint8_t modules[CAM_QR_MODULES][CAM_QR_MODULES],
                            int transform)
{
    uint8_t tmp[CQ_TOTAL][CQ_TOTAL];
    uint8_t out[CQ_TOTAL][CQ_TOTAL];
    int x, y, mode = transform & 3, mirror = (transform & 4) != 0;

    if (!modules) return;
    for (y = 0; y < CQ_TOTAL; y++) {
        for (x = 0; x < CQ_TOTAL; x++) {
            switch (mode) {
            case 1: tmp[y][x] = modules[CQ_TOTAL - 1 - x][y]; break;
            case 2: tmp[y][x] = modules[CQ_TOTAL - 1 - y][CQ_TOTAL - 1 - x]; break;
            case 3: tmp[y][x] = modules[x][CQ_TOTAL - 1 - y]; break;
            default: tmp[y][x] = modules[y][x]; break;
            }
        }
    }
    for (y = 0; y < CQ_TOTAL; y++)
        for (x = 0; x < CQ_TOTAL; x++)
            out[y][x] = mirror ? tmp[y][CQ_TOTAL - 1 - x] : tmp[y][x];
    memcpy(modules, out, sizeof out);
}

/* ---------------------------------------------------------------- plan */

void cam_qr_plan_for_frame(uint32_t frame, const CamQrConfig *config,
                           CamQrPlan *plan)
{
    if (!plan) return;
    plan->token = -1;
    plan->transform = 0;
    if (!config) return;
    if (!cq_resolve_token(config->token)) return;

    switch (config->sequence) {
    case CAM_QR_SEQ_BLINK:
        if ((frame % 90u) >= 60u) return;   /* 2 s on, 1 s blank */
        break;
    case CAM_QR_SEQ_ROTATE:
        plan->transform = (int)((frame / 30u) & 3u);
        break;
    case CAM_QR_SEQ_HOLD:
    default:
        break;
    }
    plan->token = config->token;
}

int cam_qr_plan_modules(const CamQrPlan *plan,
                        uint8_t modules[CAM_QR_MODULES][CAM_QR_MODULES])
{
    if (!modules) return 0;
    memset(modules, 0, (size_t)CQ_TOTAL * CQ_TOTAL);
    if (!plan || !cq_resolve_token(plan->token))
        return 0;
    if (!cam_qr_build(plan->token, modules)) return 0;
    cam_qr_apply_transform(modules, plan->transform);
    return 1;
}

/* ------------------------------------------------------------ rendering */

static void cq_blit_rgb24(uint8_t *rgb, uint32_t width, uint32_t height,
                          const uint8_t *modules)
{
    int mx, my, sx, sy;

    for (my = 0; my < CQ_TOTAL; my++) {
        for (mx = 0; mx < CQ_TOTAL; mx++) {
            uint8_t v = modules[my * CQ_TOTAL + mx] ? CAM_QR_DARK_LUMA
                                        : CAM_QR_LIGHT_LUMA;
            for (sy = 0; sy < CAM_QR_SCALE; sy++) {
                uint32_t py = (uint32_t)CAM_QR_ORIGIN_Y +
                              (uint32_t)my * CAM_QR_SCALE + (uint32_t)sy;
                uint8_t *row;
                if (py >= height) continue;
                row = rgb + (size_t)py * width * 3u;
                for (sx = 0; sx < CAM_QR_SCALE; sx++) {
                    uint32_t px = (uint32_t)CAM_QR_ORIGIN_X +
                                  (uint32_t)mx * CAM_QR_SCALE + (uint32_t)sx;
                    uint8_t *p;
                    if (px >= width) continue;
                    p = row + (size_t)px * 3u;
                    p[0] = v;
                    p[1] = v;
                    p[2] = v;
                }
            }
        }
    }
}

static void cq_blit_yuy2(uint8_t *yuy2, uint32_t width, uint32_t height,
                         const uint8_t *modules)
{
    int mx, my, sx, sy;

    for (my = 0; my < CQ_TOTAL; my++) {
        for (mx = 0; mx < CQ_TOTAL; mx++) {
            uint8_t v = modules[my * CQ_TOTAL + mx] ? CAM_QR_DARK_LUMA
                                        : CAM_QR_LIGHT_LUMA;
            for (sy = 0; sy < CAM_QR_SCALE; sy++) {
                uint32_t py = (uint32_t)CAM_QR_ORIGIN_Y +
                              (uint32_t)my * CAM_QR_SCALE + (uint32_t)sy;
                uint8_t *row;
                if (py >= height) continue;
                row = yuy2 + (size_t)py * width * 2u;
                for (sx = 0; sx < CAM_QR_SCALE; sx++) {
                    uint32_t px = (uint32_t)CAM_QR_ORIGIN_X +
                                  (uint32_t)mx * CAM_QR_SCALE + (uint32_t)sx;
                    if (px >= width) continue;
                    row[(size_t)px * 2u] = v;
                }
            }
        }
    }
}

int cam_qr_render_rgb24(uint8_t *rgb, uint32_t width, uint32_t height,
                        const CamQrPlan *plan)
{
    uint8_t modules[CQ_TOTAL][CQ_TOTAL];

    if (!rgb) return 0;
    if (width < (uint32_t)CAM_QR_ORIGIN_X + CAM_QR_PIXELS ||
        height < (uint32_t)CAM_QR_ORIGIN_Y + CAM_QR_PIXELS)
        return 0;
    memset(rgb, CAM_QR_LIGHT_LUMA, (size_t)width * height * 3u);
    if (!cam_qr_plan_modules(plan, modules)) return 1;  /* blank frame */
    cq_blit_rgb24(rgb, width, height, modules[0]);
    return 1;
}

int cam_qr_render_yuy2(uint8_t *yuy2, uint32_t width, uint32_t height,
                       const CamQrPlan *plan)
{
    uint8_t modules[CQ_TOTAL][CQ_TOTAL];
    size_t i, pairs;

    if (!yuy2) return 0;
    if (width < (uint32_t)CAM_QR_ORIGIN_X + CAM_QR_PIXELS ||
        height < (uint32_t)CAM_QR_ORIGIN_Y + CAM_QR_PIXELS ||
        (width & 1u))
        return 0;
    for (i = 0; i < (size_t)width * height; i++) yuy2[i * 2u] = CAM_QR_LIGHT_LUMA;
    pairs = (size_t)width * height / 2u;
    for (i = 0; i < pairs; i++) {
        yuy2[i * 4u + 1u] = CAM_QR_NEUTRAL_CHROMA;
        yuy2[i * 4u + 3u] = CAM_QR_NEUTRAL_CHROMA;
    }
    if (!cam_qr_plan_modules(plan, modules)) return 1;  /* blank frame */
    cq_blit_yuy2(yuy2, width, height, modules[0]);
    return 1;
}
