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

static void test_qr(void)
{
    int32_t r[4];

    /* The cabinet canvas is a no-op. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1360, 768, r), 0);
    CHECK_EQ(r[0], 536); CHECK_EQ(r[1], 52); CHECK_EQ(r[2], 288); CHECK_EQ(r[3], 384);

    /* 1440p: the frame is drawn at 1.882x, so the preview must be too. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(2560, 1440, r), 1);
    CHECK_EQ(r[0], 1009); CHECK_EQ(r[1], 98); CHECK_EQ(r[2], 542); CHECK_EQ(r[3], 720);

    /* 2160p is exactly 2.8235x; the result stays inside the frame. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(3840, 2160, r), 1);
    CHECK_EQ(r[0], 1513); CHECK_EQ(r[1], 146); CHECK_EQ(r[2], 813); CHECK_EQ(r[3], 1080);

    /* 720p: the preview shrinks, never leaves the surface. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1280, 720, r), 1);
    CHECK_EQ(r[0], 504); CHECK_EQ(r[1], 49); CHECK_EQ(r[2], 271); CHECK_EQ(r[3], 360);

    /* A 4:3 surface stretches each axis independently, like the scene. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(1360 * 2, 768 * 3, r), 1);
    CHECK_EQ(r[0], 1072); CHECK_EQ(r[1], 156); CHECK_EQ(r[2], 576); CHECK_EQ(r[3], 1152);

    /* Unusable sizes are left alone. */
    r[0] = 536; r[1] = 52; r[2] = 288; r[3] = 384;
    CHECK_EQ(highres_scale_rect(0, 1440, r), 0);
    CHECK_EQ(r[0], 536);
    CHECK_EQ(highres_scale_rect(2560, -1, r), 0);
    CHECK_EQ(r[3], 384);
    CHECK_EQ(highres_scale_rect(2560, 1440, NULL), 0);

    /* Rounding is symmetric around zero (round half away from zero). */
    CHECK_EQ(highres_scale_dim(288, 2560, 1360), 542);
    CHECK_EQ(highres_scale_dim(-288, 2560, 1360), -542);
    CHECK_EQ(highres_scale_dim(3, 1360, 1360), 3);
    CHECK_EQ(highres_scale_dim(7, 10, 4), 18);   /* 17.5 rounds away from zero */
    CHECK_EQ(highres_scale_dim(-7, 10, 4), -18);
    CHECK_EQ(highres_scale_dim(7, 0, 4), 7);     /* invalid screen: unchanged */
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
    CHECK_EQ(highres_qr_frame(f, 0x400000, 2560, 1440), 1);
    CHECK_EQ(f[1], 1009); CHECK_EQ(f[2], 98); CHECK_EQ(f[3], 542); CHECK_EQ(f[4], 720);
    /* ASLR: the same call site at a shifted base still matches. */
    f[0] = 0x7F26AC + 0x200000; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x600000, 2560, 1440), 1);
    CHECK_EQ(f[1], 1009);
    /* Another caller of 0x42A4F0 keeps its rectangle. */
    f[0] = 0x7EC700; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x400000, 2560, 1440), 0);
    CHECK_EQ(f[1], 536);
    /* Cabinet size: no-op. */
    f[0] = 0x7F26AC; f[1] = 536; f[2] = 52; f[3] = 288; f[4] = 384;
    CHECK_EQ(highres_qr_frame(f, 0x400000, 1360, 768), 0);
    CHECK_EQ(highres_qr_frame(NULL, 0x400000, 2560, 1440), 0);
}

static void test_ortho(void)
{
    float m[16];

    /* Full-screen ortho built from a 2560x1440 target: rewritten. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 2560; m[5] = -2.0f / 1440;
    CHECK_EQ(highres_ortho_fix(m), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], -2.0f / 768);

    /* Already the design ortho: untouched. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1360; m[5] = -2.0f / 768;
    CHECK_EQ(highres_ortho_fix(m), 0);
    CHECK_NEAR(m[0], 2.0f / 1360);

    /* Downscaled split extent with a top-left origin at [12],[13]. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 640; m[5] = -2.0f / 360; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m), 1);
    CHECK_NEAR(m[0], 2.0f / 1360); CHECK_NEAR(m[5], -2.0f / 768);

    /* Same but column-major origin at [3],[7]. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 640; m[5] = -2.0f / 360; m[3] = -1.0f; m[7] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m), 1);

    /* Already the design ortho still wins over the origin clause. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1360; m[5] = -2.0f / 768; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m), 0);

    /* A centered 1280x720 ortho is a different UI layer, not the full-screen
     * sprite ortho: only the top-left-origin form is rewritten. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1280; m[5] = -2.0f / 720;
    CHECK_EQ(highres_ortho_fix(m), 0);
    m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m), 1);

    /* Positive m5 is not a top-left sprite ortho. */
    memset(m, 0, sizeof m);
    m[0] = 2.0f / 1280; m[5] = 2.0f / 720; m[12] = -1.0f; m[13] = 1.0f;
    CHECK_EQ(highres_ortho_fix(m), 0);

    /* A projection-like or world matrix is never touched. */
    memset(m, 0, sizeof m);
    m[0] = 1.3f; m[5] = 1.7f; m[10] = 1.001f; m[11] = 1.0f; m[14] = -0.3f;
    CHECK_EQ(highres_ortho_fix(m), 0);
    CHECK_NEAR(m[0], 1.3f);

    /* NULL is not a matrix. */
    CHECK_EQ(highres_ortho_fix(NULL), 0);
}

int main(void)
{
    test_pref_va();
    test_qr();
    test_water();
    test_frames();
    test_ortho();
    if (!fails) puts("highres_logic: all cases OK");
    return fails ? 1 : 0;
}
