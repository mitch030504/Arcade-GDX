#pragma once
#include <stdint.h>

/* A6 high-resolution guest patches - pure decisions, no Windows.
 *
 * The game is authored for the cabinet's 1360x768 canvas.  The A5
 * CustomResolution option only resizes the D3D boundary (swap chain, mode
 * lists, window); the guest still builds its video config, 2D UI ortho and
 * water G-buffer targets at 1360x768.  These helpers decide when a guest
 * value has to be scaled, and are shared by hook/src/highres.c (runtime) and
 * hook/test/highres_test.c (host tests).
 *
 * Guest VAs below are the executable's preferred-base (0x400000) addresses;
 * the runtime normalizes a live address with highres_pref_va() first.
 */

#define HIGHRES_DESIGN_W 1360
#define HIGHRES_DESIGN_H 768

/* Return addresses of the five 1360x768 fmt=28 water G-buffer allocations
 * in APP::createWaterRT (calls at 0x407C3A/57/74/91/AE).  The same helper
 * also creates a 1280x640 reflection target (0x407C05) and 480x480 /
 * 256x256 targets, which must stay fixed. */
#define HIGHRES_WATER_RET_LO 0x00407C30u
#define HIGHRES_WATER_RET_HI 0x00407CC0u
#define HIGHRES_WATER_W     1360u
#define HIGHRES_WATER_H     768u
#define HIGHRES_WATER_FMT   28u

/* Return address of the QR scan screen's live camera preview call
 * (0x007F25A0 calls 0x0042A4F0 with a 1360x768 design rectangle). */
#define HIGHRES_QR_RET_VA   0x007F26ACu
#define HIGHRES_QR_DESIGN_X 536
#define HIGHRES_QR_DESIGN_Y 52
#define HIGHRES_QR_DESIGN_W 288
#define HIGHRES_QR_DESIGN_H 384

/* Normalizes a live exe address to the preferred base.  Returns 0 when the
 * address is not inside the exe image (bound is generous: image < 16 MiB). */
uint32_t highres_pref_va(uint32_t live, uint32_t exe_base);

/* Scales x,y,w,h of the QR preview rectangle from the 1360x768 design canvas
 * to a screen_w x screen_h surface in place, following ui_mode (the safe fit
 * centres the design layer).  Returns 1 when it changed, 0 for a
 * null/non-positive size or when already at the design size. */
int highres_scale_rect(int32_t screen_w, int32_t screen_h, int ui_mode, int32_t rect[4]);

/* True when a 0x00836FC0 call comes from the water RT block and requests one
 * of the five 1360x768 fmt=28 targets (ret_va in preferred-base space). */
int highres_water_match(uint32_t ret_va, uint32_t w, uint32_t h, uint32_t fmt);

/* True when the return address is the QR preview call site. */
int highres_qr_match(uint32_t ret_va);

/* Rewrites a live 0x00836FC0 argument frame [ret, w, h, fmt, ...] to rw x rh
 * when it is one of the five water targets.  exe_base normalizes the live
 * return address.  Returns 1 when the frame changed. */
int highres_water_frame(uint32_t frame[4], uint32_t exe_base,
                        uint32_t rw, uint32_t rh);

/* Aspect policy for the 2D UI at a render size that is not the cabinet 16:9.
 *
 * The 3D scene always uses the full render extent: the guest camera aspect is
 * screen width/height (integer fields loaded with fild/fidiv at 0x008316C1/CE)
 * and the symmetric projection builder keeps the vertical FOV
 * (m00 = (1/tan(fov/2))/aspect, m11 = 1/tan(fov/2)), so a wider frame widens
 * the horizontal view instead of stretching it.
 *
 * The 2D UI is authored at 1360x768.  SAFE keeps the cabinet's 16:9
 * presentation centred (pillarbox on wider frames, letterbox on taller ones),
 * so design-space sprites keep their proportion; STRETCH is the A6 behaviour
 * that maps the design canvas to the whole frame. */
#define HIGHRES_UI_SAFE 0
#define HIGHRES_UI_STRETCH 1

typedef struct {
    float kx;   /* fraction of the frame width the 16:9 area occupies */
    float ky;   /* fraction of the frame height the 16:9 area occupies */
} HighresFit;

/* Centred 16:9 fit of the frame: (1,1) at 16:9, (<1,1) on wider frames,
 * (1,<1) on taller ones.  Mirrors agdx.resolution.fit_fractions. */
HighresFit highres_ui_fit(int32_t screen_w, int32_t screen_h);

/* Rewrites a live 0x0042A4F0 argument frame [ret, x, y, w, h] from the design
 * canvas to screen_w x screen_h at the QR preview call site, following the
 * same UI aspect policy as highres_ortho_fix.  Returns 1 when the frame
 * changed. */
int highres_qr_frame(uint32_t frame[5], uint32_t exe_base,
                     int32_t screen_w, int32_t screen_h, int ui_mode);

/* Rewrites a column-major 4x4 UI ortho matrix built from the render size
 * (2/render_w, -2/render_h) to the 1360x768 design ortho, so design-space
 * sprites fill the viewport instead of the top-left quadrant.  Only matrices
 * that look like the full-screen sprite ortho are touched.
 *
 * ui_mode HIGHRES_UI_SAFE additionally keeps the cabinet 16:9 area centred
 * when the frame is not 16:9 (the matrix is scaled around the viewport
 * centre); HIGHRES_UI_STRETCH is the plain A6 design ortho.
 * Returns 1 when rewritten.  Ported from the main project's C10 fix. */
int highres_ortho_fix(float m[16], int32_t screen_w, int32_t screen_h, int ui_mode);
