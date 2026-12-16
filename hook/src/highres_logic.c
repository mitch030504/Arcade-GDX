#include "highres_logic.h"

#include <math.h>
#include <string.h>

uint32_t highres_pref_va(uint32_t live, uint32_t exe_base)
{
    /* The exe image is ~11 MiB (0xB37000); 16 MiB is a generous bound. */
    if (!exe_base || live < exe_base || live - exe_base >= 0x01000000u)
        return 0;
    return live - exe_base + 0x400000u;
}

HighresFit highres_ui_fit(int32_t screen_w, int32_t screen_h)
{
    HighresFit f = { 1.0f, 1.0f };
    double aspect, ref = 16.0 / 9.0;

    if (screen_w <= 0 || screen_h <= 0) return f;
    aspect = (double)screen_w / (double)screen_h;
    if (aspect > ref) f.kx = (float)(ref / aspect);
    else f.ky = (float)(aspect / ref);
    return f;
}

/* Rounds half away from zero, matching highres_scale_dim. */
static int32_t round_dim(double v)
{
    return (int32_t)(v >= 0.0 ? v + 0.5 : v - 0.5);
}

int highres_scale_rect(int32_t screen_w, int32_t screen_h, int ui_mode, int32_t rect[4])
{
    int32_t x, y, w, h;
    double sx, sy, ox, oy;
    HighresFit fit;

    if (!rect || screen_w <= 0 || screen_h <= 0) return 0;
    if (screen_w == HIGHRES_DESIGN_W && screen_h == HIGHRES_DESIGN_H) return 0;

    fit = highres_ui_fit(screen_w, screen_h);
    if (ui_mode == HIGHRES_UI_STRETCH) { fit.kx = 1.0f; fit.ky = 1.0f; }

    /* Design space is top-left based here (the caller normalizes by the screen
     * object), so a centred fit adds an offset: the UI layer is centred in the
     * frame with the same fractions the ortho rewrite uses. */
    sx = ((double)screen_w / HIGHRES_DESIGN_W) * fit.kx;
    sy = ((double)screen_h / HIGHRES_DESIGN_H) * fit.ky;
    ox = (double)screen_w / 2.0 * (1.0 - fit.kx);
    oy = (double)screen_h / 2.0 * (1.0 - fit.ky);

    x = rect[0];
    y = rect[1];
    w = rect[2];
    h = rect[3];

    rect[0] = round_dim(ox + x * sx);
    rect[1] = round_dim(oy + y * sy);
    rect[2] = round_dim(w * sx);
    rect[3] = round_dim(h * sy);

    return rect[0] != x || rect[1] != y || rect[2] != w || rect[3] != h;
}

int highres_water_match(uint32_t ret_va, uint32_t w, uint32_t h, uint32_t fmt)
{
    return ret_va >= HIGHRES_WATER_RET_LO && ret_va <= HIGHRES_WATER_RET_HI &&
           w == HIGHRES_WATER_W && h == HIGHRES_WATER_H &&
           fmt == HIGHRES_WATER_FMT;
}

int highres_qr_match(uint32_t ret_va)
{
    return ret_va == HIGHRES_QR_RET_VA;
}

int highres_water_frame(uint32_t frame[4], uint32_t exe_base,
                        uint32_t rw, uint32_t rh)
{
    uint32_t ret;

    if (!frame || !rw || !rh) return 0;
    ret = highres_pref_va(frame[0], exe_base);
    if (!highres_water_match(ret, frame[1], frame[2], frame[3])) return 0;
    if (frame[1] == rw && frame[2] == rh) return 0;
    frame[1] = rw;
    frame[2] = rh;
    return 1;
}

int highres_qr_frame(uint32_t frame[5], uint32_t exe_base,
                     int32_t screen_w, int32_t screen_h, int ui_mode)
{
    int32_t rect[4];

    if (!frame) return 0;
    if (!highres_qr_match(highres_pref_va(frame[0], exe_base))) return 0;
    rect[0] = (int32_t)frame[1];
    rect[1] = (int32_t)frame[2];
    rect[2] = (int32_t)frame[3];
    rect[3] = (int32_t)frame[4];
    if (!highres_scale_rect(screen_w, screen_h, ui_mode, rect)) return 0;
    frame[1] = (uint32_t)rect[0];
    frame[2] = (uint32_t)rect[1];
    frame[3] = (uint32_t)rect[2];
    frame[4] = (uint32_t)rect[3];
    return 1;
}

int highres_ortho_fix(float m[16], int32_t screen_w, int32_t screen_h, int ui_mode)
{
    const float d0 = 2.0f / (float)HIGHRES_DESIGN_W;
    const float d5 = -2.0f / (float)HIGHRES_DESIGN_H;
    float m0, m3, m5, m7, m12, m13;
    int top_left_origin, rewrite;
    HighresFit fit = { 1.0f, 1.0f };

    if (!m) return 0;
    if (ui_mode != HIGHRES_UI_STRETCH) fit = highres_ui_fit(screen_w, screen_h);
    m0 = m[0];
    m3 = m[3];
    m5 = m[5];
    m7 = m[7];
    m12 = m[12];
    m13 = m[13];

    /* The D3DX10 matrix setter transposes column-major shader matrices, so the
     * (-1, +1) top-left origin translation may sit at [3],[7] (column-major)
     * or [12],[13] (row-major). */
    top_left_origin =
        (fabsf(m3 + 1.0f) < 0.05f && fabsf(m7 - 1.0f) < 0.05f) ||
        (fabsf(m12 + 1.0f) < 0.05f && fabsf(m13 - 1.0f) < 0.05f);

    /* Scale whenever the game built a full-screen UI ortho whose extent
     * differs from 1360x768: either smaller scales (target larger than the
     * design canvas) or downscaled split render extents (e.g. 1280x720). */
    rewrite =
        (fabsf(m0) > 1e-6f && fabsf(m5) > 1e-6f &&
         fabsf(m0) < fabsf(d0) - 1e-6f && fabsf(m5) < fabsf(d5) - 1e-6f) ||
        (m0 > 0.0f && m5 < 0.0f &&
         m0 <= 2.0f / 640.0f + 1e-6f &&
         fabsf(m5) <= 2.0f / 360.0f + 1e-6f &&
         top_left_origin &&
         (fabsf(m0 - d0) > 1e-6f || fabsf(m5 - d5) > 1e-6f));

    if (!rewrite) return 0;
    /* At 16:9 the fit is (1,1) and this is exactly the A6 design ortho.  On a
     * wider frame the design layer keeps its height and is scaled around the
     * viewport centre (pillarbox); on a taller one it keeps its width
     * (letterbox).  The translation pair, whichever storage layout carries it,
     * follows the same scale so the layer stays centred; a zero stays zero. */
    m[0] = d0 * fit.kx;
    m[5] = d5 * fit.ky;
    m[3] *= fit.kx;
    m[7] *= fit.ky;
    m[12] *= fit.kx;
    m[13] *= fit.ky;
    return 1;
}
