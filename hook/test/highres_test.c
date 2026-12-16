#include <stdio.h>
#include <string.h>
#include "highres_logic.h"

static int fails;

#define CHECK(cond) do { if (!(cond)) { \
    fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); fails++; } } while (0)
#define CHECK_EQ(a, b) do { long long _a = (long long)(a), _b = (long long)(b); \
    if (_a != _b) { fprintf(stderr, "FAIL %s:%d: %s=%lld != %s=%lld\n", \
    __FILE__, __LINE__, #a, _a, #b, _b); fails++; } } while (0)
#define CHECK_NEAR(a, b) do { double _a = (a), _b = (b); \
    if (!(_a - _b < 1e-6 && _b - _a < 1e-6)) { fprintf(stderr, \
    "FAIL %s:%d: %s=%g != %s=%g\n", __FILE__, __LINE__, #a, _a, #b, _b); fails++; } } while (0)

static void test_pref_va(void)
{
    /* Wine loads the exe at its preferred base; Windows ASLR may not. */
    CHECK_EQ(highres_pref_va(0x407C3F, 0x400000), 0x407C3Fu);
    CHECK_EQ(highres_pref_va(0x9C7C3F, 0x9C0000), 0x407C3Fu);
    CHECK_EQ(highres_pref_va(0x7C3F, 0x400000), 0u);      /* below the image */
    CHECK_EQ(highres_pref_va(0x407C3F, 0), 0u);
    CHECK_EQ(highres_pref_va(0x407C3F + 0x02000000u, 0x400000), 0u);
}

static void test_fit(void)
{
    HighresFit f;

    /* 16:9 and the cabinet design keep the full frame. */
    f = highres_ui_fit(2560, 1440);
    CHECK_NEAR(f.kx, 1.0); CHECK_NEAR(f.ky, 1.0);
    f = highres_ui_fit(1920, 1080);
    CHECK_NEAR(f.kx, 1.0); CHECK_NEAR(f.ky, 1.0);
    f = highres_ui_fit(1360, 768);
    CHECK_NEAR(f.kx, 1.0); CHECK_NEAR(f.ky, (1360.0 / 768.0) / (16.0 / 9.0));

    /* 21:9: 2560x1080 keeps 75% of the width, 3440x1440 keeps 43/... */
    f = highres_ui_fit(2560, 1080);
    CHECK_NEAR(f.kx, 0.75); CHECK_NEAR(f.ky, 1.0);
    f = highres_ui_fit(3440, 1440);
    CHECK_NEAR(f.kx, 288.0 / 387.0); CHECK_NEAR(f.ky, 1.0);

    /* 32:9: exactly half of the width. */
    f = highres_ui_fit(3840, 1080);
    CHECK_NEAR(f.kx, 0.5); CHECK_NEAR(f.ky, 1.0);
    f = highres_ui_fit(5120, 1440);
    CHECK_NEAR(f.kx, 0.5); CHECK_NEAR(f.ky, 1.0);

    /* Taller than 16:9: keep the width and letterbox instead. */
    f = highres_ui_fit(1024, 768);
    CHECK_NEAR(f.kx, 1.0); CHECK_NEAR(f.ky, 0.75);

    /* Unusable sizes fall back to the full frame. */
    f = highres_ui_fit(0, 1440);
    CHECK_NEAR(f.kx, 1.0); CHECK_NEAR(f.ky, 1.0);
    f = highres_ui_fit(2560, -1);
    CHECK_NEAR(f.kx, 1.0); CHECK_NEAR(f.ky, 1.0);
}

static void test_qr(void)
{
    int32_t r[4];

    /* The cabinet canvas is a no-op. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1360, 768, HIGHRES_UI_SAFE, r), 0);
    CHECK_EQ(r[0], 536); CHECK_EQ(r[1], 52); CHECK_EQ(r[2], 288); CHECK_EQ(r[3], 384);

    /* 1440p: the frame is drawn at 1.882x, so the preview must be too. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(2560, 1440, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], 1009); CHECK_EQ(r[1], 98); CHECK_EQ(r[2], 542); CHECK_EQ(r[3], 720);

    /* 2160p is exactly 2.8235x; the result stays inside the frame. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(3840, 2160, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], 1513); CHECK_EQ(r[1], 146); CHECK_EQ(r[2], 813); CHECK_EQ(r[3], 1080);

    /* 720p: the preview shrinks, never leaves the surface. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1280, 720, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], 504); CHECK_EQ(r[1], 49); CHECK_EQ(r[2], 271); CHECK_EQ(r[3], 360);

    /* 21:9 3440x1440 safe: the 16:9 area is centred, so the preview keeps its
     * 1440p size and moves right by (3440-2560)/2 = 440 px. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(3440, 1440, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], 1449); CHECK_EQ(r[1], 98); CHECK_EQ(r[2], 542); CHECK_EQ(r[3], 720);

    /* 32:9 3840x1080 safe: centred 1920x1080 area, 540-line height. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(3840, 1080, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], 1717); CHECK_EQ(r[1], 73); CHECK_EQ(r[2], 407); CHECK_EQ(r[3], 540);

    /* Stretch keeps the A6 full-frame mapping at 21:9. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(3440, 1440, HIGHRES_UI_STRETCH, r), 1);
    CHECK_EQ(r[0], 1356); CHECK_EQ(r[1], 98); CHECK_EQ(r[2], 728); CHECK_EQ(r[3], 720);

    /* A 4:3 surface: safe letterboxes, stretch fills each axis. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1360 * 2, 768 * 3, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], 1072); CHECK_EQ(r[1], 491); CHECK_EQ(r[2], 576); CHECK_EQ(r[3], 765);
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1360 * 2, 768 * 3, HIGHRES_UI_STRETCH, r), 1);
    CHECK_EQ(r[0], 1072); CHECK_EQ(r[1], 156); CHECK_EQ(r[2], 576); CHECK_EQ(r[3], 1152);

    /* Unusable sizes are left alone. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(0, 1440, HIGHRES_UI_SAFE, r), 0);
    CHECK_EQ(r[0], 536);
    CHECK_EQ(highres_scale_rect(2560, -1, HIGHRES_UI_SAFE, r), 0);
    CHECK_EQ(r[3], 384);
    CHECK_EQ(highres_scale_rect(2560, 1440, HIGHRES_UI_SAFE, NULL), 0);

    /* Rounding is symmetric around zero: 52 * 1.875 = 97.5 -> 98 and a
     * negative design coordinate rounds away from zero too. */
    r[0] = -536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(2560, 1440, HIGHRES_UI_SAFE, r), 1);
    CHECK_EQ(r[0], -1009); CHECK_EQ(r[1], 98);
}

static void test_water(void)
{
    /* The five 1360x768 fmt=28 allocations in 0x407C30..0x407CC0. */
    CHECK(highres_water_match(0x407C3F, 1360, 768, 28));
    CHECK(highres_water_match(0x407C5C, 1360, 768, 28));
    CHECK(highres_water_match(0x407C79, 1360, 768, 28));
    CHECK(highres_water_match(0x407C96, 1360, 768, 28));
    CHECK(highres_water_match(0x407CB3, 1360, 768, 28));
    CHECK(highres_water_match(0x407C30, 1360, 768, 28));
    CHECK(highres_water_match(0x407CC0, 1360, 768, 28));
    /* 1280x640 reflection at 0x407C05 and neighbours stay fixed. */
    CHECK(!highres_water_match(0x407C05, 1280, 640, 44));
    CHECK(!highres_water_match(0x407CD0, 480, 480, 28));
    CHECK(!highres_water_match(0x407CED, 480, 480, 28));
    /* A 1360x768 fmt=28 target outside the block is not ours. */
    CHECK(!highres_water_match(0x407D57, 1360, 768, 28));
    /* Wrong size or format at a matching return address. */
    CHECK(!highres_water_match(0x407C3F, 1360, 768, 29));
    CHECK(!highres_water_match(0x407C3F, 1361, 768, 28));
    CHECK(!highres_water_match(0x407C3F, 1360, 767, 28));
}

static void test_frames(void)
{
    uint32_t f[5];

    /* Water frame at a matching call: rewritten to the render size. */
    f[0] = 0x407C3F; f[1] = 1360; f[2] = 768; f[3] = 28; f[4] = 0;
    CHECK_EQ(highres_water_frame(f, 0x400000, 2560, 1440), 1);
    CHECK_EQ(f[1], 2560); CHECK_EQ(f[2], 1440);
    /* ASLR: the same call at a shifted base still matches. */
    f[0] = 0x407C3F + 0x100000; f[1] = 1360; f[2] = 768; f[3] = 28;
    CHECK_EQ(highres_water_frame(f, 0x500000, 2560, 1440), 1);
    CHECK_EQ(f[1], 2560);
    /* Already at the render size: no change reported. */
    f[0] = 0x407C3F; f[1] = 2560; f[2] = 1440; f[3] = 28;
    CHECK_EQ(highres_water_frame(f, 0x400000, 2560, 1440), 0);
    /* Fixed targets and foreign callers are left alone. */
    f[0] = 0x407C05; f[1] = 1280; f[2] = 640; f[3] = 44;
    CHECK_EQ(highres_water_frame(f, 0x400000, 2560, 1440), 0);
    CHECK_EQ(f[1], 1280);
    f[0] = 0x407CD0; f[1] = 480; f[2] = 480; f[3] = 28;
    CHECK_EQ(highres_water_frame(f, 0x400000, 2560, 1440), 0);
    CHECK_EQ(f[2], 480);
    CHECK_EQ(highres_water_frame(NULL, 0x400000, 2560, 1440), 0);
    /* No render size: never rewrite (the caller keeps the design size). */
    f[0] = 0x407C3F; f[1] = 1360; f[2] = 768; f[3] = 28;
    CHECK_EQ(highres_water_frame(f, 0x400000, 0, 1440), 0);
    CHECK_EQ(f[1], 1360);

    /* QR frame at the preview call: design rect scaled to the screen. */
    f[0] = 0x7F26AC; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x400000, 2560, 1440, HIGHRES_UI_SAFE), 1);
    CHECK_EQ(f[1], 1009); CHECK_EQ(f[2], 98); CHECK_EQ(f[3], 542); CHECK_EQ(f[4], 720);
    /* ASLR: the same call site at a shifted base still matches. */
    f[0] = 0x7F26AC + 0x200000; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x600000, 2560, 1440, HIGHRES_UI_SAFE), 1);
    CHECK_EQ(f[1], 1009);
    /* 21:9 follows the pillarboxed UI layer. */
    f[0] = 0x7F26AC; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x400000, 3440, 1440, HIGHRES_UI_SAFE), 1);
    CHECK_EQ(f[1], 1449); CHECK_EQ(f[3], 542);
    /* Another caller of 0x42A4F0 keeps its rectangle. */
    f[0] = 0x7EC700; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x400000, 2560, 1440, HIGHRES_UI_SAFE), 0);
    CHECK_EQ(f[1], 536);
    /* Cabinet size: no-op. */
    f[0] = 0x7F26AC; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x400000, 1360, 768, HIGHRES_UI_SAFE), 0);
    CHECK_EQ(highres_qr_frame(NULL, 0x400000, 2560, 1440, HIGHRES_UI_SAFE), 0);
}

static void test_ortho(void)
{
    float m[16];

    /* Full-screen ortho built from a 2560x1440 target: rewritten.  At 16:9
     * safe and stretch are the same A6 design ortho. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 2560; m[5] = -2.0f / 1440;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], -2.0f / 768);
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 2560; m[5] = -2.0f / 1440;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_STRETCH), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], -2.0f / 768);

    /* Already the design ortho: untouched. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1360; m[5] = -2.0f / 768;
    CHECK_EQ(highres_ortho_fix(m, 1360, 768, HIGHRES_UI_SAFE), 0);
    CHECK_NEAR(m[0], 2.0f / 1360);

    /* Downscaled split extent with a top-left origin at [12],[13]. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 640; m[5] = -2.0f / 360; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], -2.0f / 768);

    /* Same but column-major origin at [3],[7]. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 640; m[5] = -2.0f / 360; m[3] = -1.0f; m[7] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 1);

    /* 21:9 3440x1440 safe: height untouched, width scaled to the centred
     * 16:9 area (kx = (16/9)/(3440/1440)).  A top-left origin follows. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 3440; m[5] = -2.0f / 1440; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 3440, 1440, HIGHRES_UI_SAFE), 1);
    CHECK_NEAR(m[0], (2.0f / 1360) * (288.0 / 387.0));
    CHECK_NEAR(m[5], -2.0f / 768);
    CHECK_NEAR(m[12], -288.0 / 387.0); CHECK_NEAR(m[13], 1.0f);

    /* 32:9 halves the design layer around the centre; stretch keeps it wide. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 3840; m[5] = -2.0f / 1080;
    CHECK_EQ(highres_ortho_fix(m, 3840, 1080, HIGHRES_UI_SAFE), 1);
    CHECK_NEAR(m[0], (2.0f / 1360) * 0.5f); CHECK_NEAR(m[5], -2.0f / 768);
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 3840; m[5] = -2.0f / 1080;
    CHECK_EQ(highres_ortho_fix(m, 3840, 1080, HIGHRES_UI_STRETCH), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], -2.0f / 768);

    /* Taller than 16:9 letterboxes: width untouched, height scaled.  The
     * rewrite heuristic only recognises the top-left-origin form here. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1024; m[5] = -2.0f / 768; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 1024, 768, HIGHRES_UI_SAFE), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], (-2.0f / 768) * 0.75f);
    CHECK_NEAR(m[12], -1.0f); CHECK_NEAR(m[13], 0.75f);

    /* Already the design ortho still wins over the origin clause. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1360; m[5] = -2.0f / 768; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 0);

    /* A centered 1280x720 ortho is a different UI layer, not the full-screen
     * sprite ortho: only the top-left-origin form is rewritten. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1280; m[5] = -2.0f / 720;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 0);
    m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 1);

    /* Positive m5 is not a top-left sprite ortho. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1280; m[5] = 2.0f / 720; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 0);

    /* An all-zero / not-yet-written matrix is not a UI ortho. */
    memset(m, 0, sizeof m);
    CHECK_EQ(highres_ortho_fix(m, 3440, 1440, HIGHRES_UI_SAFE), 0);
    CHECK_NEAR(m[0], 0.0f); CHECK_NEAR(m[5], 0.0f);

    /* A projection-like or world matrix is never touched. */
    memset(m, 0, sizeof m);
    m[0] = 1.3f; m[5] = 1.7f; m[10] = 1.001f; m[11] = 1.0f; m[14] = -0.3f;
    CHECK_EQ(highres_ortho_fix(m, 2560, 1440, HIGHRES_UI_SAFE), 0);
    CHECK_NEAR(m[0], 1.3f);

    /* NULL is not a matrix. */
    CHECK_EQ(highres_ortho_fix(NULL, 2560, 1440, HIGHRES_UI_SAFE), 0);
}

int main(void)
{
    test_pref_va();
    test_fit();
    test_qr();
    test_water();
    test_frames();
    test_ortho();
    if (!fails) puts("highres_logic: all cases OK");
    return fails ? 1 : 0;
}
