/* A6: high-resolution guest patches for [Video] CustomResolution.
 *
 * The A5 work (video.c) only makes the D3D boundary follow the configured
 * size.  The game itself still builds its video config, 2D UI ortho and the
 * water G-buffer targets from a hardcoded 1360x768 design, which is what A6
 * fixes here.  Every site is byte-guarded against MK_AGP3_FINAL.exe 1.18.16,
 * and every patch is a no-op at the cabinet size.
 *
 * Ported from the main project's proven F01/C10 fixes
 * (docs/validation/F01/evidence.md, 1440p-2026-11-12.md,
 * water-probe-2026-11-17/README.md):
 *   1. video config object [0xEC29C8]+0x28/+0x2C and screen-mode object
 *      [0xEC29C0]+4/+8 follow the render size (main linux_hooks.c
 *      mk_trace_setter after 0x0076FA00);
 *   2. the five 1360x768 fmt=28 water G-buffer targets scale (main
 *      mk_scale_water_rt on 0x00836FC0);
 *   3. the QR preview rectangle scales from design space (main D4
 *      linux_qr_preview on 0x0042A4F0);
 *   4. the 2D UI ortho is forced to the 1360x768 design matrix (main C10 in
 *      d3dx10.c fx_var_write_host).
 *
 * Ultrawide ([Video] UIAspect): the 3D scene already follows the frame aspect
 * (the guest camera aspect is screen width/height and the projection keeps the
 * vertical FOV), so 21:9/32:9 widen the view.  The 2D UI keeps the cabinet's
 * 16:9 presentation centred by default (pillarbox on wider frames) instead of
 * stretching the design canvas; UIAspect=stretch keeps the A6 behaviour.
 */
#include "hook.h"
#include "highres_logic.h"
#include "video_res.h"

#include <string.h>

static uint8_t *g_exe;
static VideoRes g_render = { VIDEO_RES_CABINET_W, VIDEO_RES_CABINET_H };
static int g_enabled;
static int g_ui_mode = HIGHRES_UI_SAFE;

#define EVA(x) (g_exe + ((x) - 0x400000))
#define VA(x)  ((uintptr_t)EVA(x))

/* ---------------------------------------------------------------- small patch helpers */
static int bytes_match(uintptr_t a, const char *hex)
{
    const uint8_t *p = (const uint8_t *)a;
    for (int i = 0; hex[i] && hex[i + 1]; i += 2) {
        if (hex[i] == ' ') { i--; continue; }
        unsigned v;
        sscanf(hex + i, "%2x", &v);
        if (*p++ != v) return 0;
    }
    return 1;
}

static void put_bytes(uintptr_t a, const void *d, size_t n)
{
    DWORD old;
    VirtualProtect((void *)a, n, PAGE_EXECUTE_READWRITE, &old);
    memcpy((void *)a, d, n);
    VirtualProtect((void *)a, n, old, &old);
    FlushInstructionCache(GetCurrentProcess(), (void *)a, n);
}

static void put_ptr(void **slot, void *v)
{
    DWORD old;
    VirtualProtect(slot, sizeof v, PAGE_EXECUTE_READWRITE, &old);
    *slot = v;
    VirtualProtect(slot, sizeof v, old, &old);
}

static void jmp_to(uintptr_t from, void *to)
{
    uint8_t j[5] = { 0xE9 };
    int32_t rel = (int32_t)((uintptr_t)to - (from + 5));
    memcpy(j + 1, &rel, 4);
    put_bytes(from, j, 5);
}

static void *make_tramp(uintptr_t orig, int n)
{
    uint8_t *t = VirtualAlloc(NULL, 32, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!t) return NULL;
    memcpy(t, (void *)orig, n);
    t[n] = 0xE9;
    int32_t rel = (int32_t)((orig + n) - ((uintptr_t)t + n + 5));
    memcpy(t + n + 1, &rel, 4);
    return t;
}

/* ---------------------------------------------------------------- (1) video config + screen mode */
typedef int (__stdcall *cfg_cb_t)(void *, void *, void *);
static cfg_cb_t o_cfg;

static void publish_size(void)
{
    static unsigned last_w, last_h;
    uint32_t cfg = *(uint32_t *)EVA(0xEC29C8);
    uint32_t screen = *(uint32_t *)EVA(0xEC29C0);

    if (cfg && !IsBadWritePtr((void *)(uintptr_t)cfg, 0x30)) {
        *(uint32_t *)(uintptr_t)(cfg + 0x28) = g_render.width;
        *(uint32_t *)(uintptr_t)(cfg + 0x2C) = g_render.height;
    }
    if (screen && !IsBadWritePtr((void *)(uintptr_t)screen, 0x0C)) {
        *(uint32_t *)(uintptr_t)(screen + 4) = g_render.width;
        *(uint32_t *)(uintptr_t)(screen + 8) = g_render.height;
    }
    if (cfg && screen && (last_w != g_render.width || last_h != g_render.height)) {
        last_w = g_render.width;
        last_h = g_render.height;
        hlog("highres: config %08x screen %08x -> %ux%u",
             cfg, screen, g_render.width, g_render.height);
    }
}

static int __stdcall h_cfg(void *a, void *b, void *c)
{
    int r = o_cfg(a, b, c);
    publish_size();
    return r;
}

static void install_cfg_callback(void)
{
    /* DXUT callback table: 0x83B7E0 stores 0x76FA00 at [renderer+0x39c].
     * The stored address is a PE base relocation: Wine (and Windows with
     * ASLR) can load the exe away from 0x400000, so the immediate is
     * 0x76FA00 + (base - 0x400000), not the raw preferred-base value. */
    uint32_t delta = (uint32_t)((uintptr_t)g_exe - 0x400000u);
    uint32_t want = 0x76FA00u + delta, got = 0;
    if (bytes_match(VA(0x83B7E0), "c7869c030000"))
        memcpy(&got, (void *)VA(0x83B7E6), sizeof got);
    if (got != want) {
        hlog("highres: video config callback NAO encontrado (base %08x, imediato %08x != %08x)",
             delta, got, want);
        return;
    }
    o_cfg = (cfg_cb_t)VA(0x76FA00);
    uint32_t p = (uint32_t)(uintptr_t)h_cfg;
    put_bytes(VA(0x83B7E6), &p, 4);
    hlog("highres: video config callback -> %08x", p);
}

/* ---------------------------------------------------------------- (2) water G-buffer targets */
extern void water_hook(void);
void *water_tramp;

void highres_water(uint32_t *frame)
{
    static int said;
    if (!g_enabled || !frame) return;
    if (highres_water_frame(frame, (uint32_t)(uintptr_t)g_exe,
                            g_render.width, g_render.height) && !said) {
        hlog("highres: water G-buffer -> %ux%u",
             g_render.width, g_render.height);
        said = 1;
    }
}

static void install_water_hook(void)
{
    if (!bytes_match(VA(0x836FC0), "558bec83ec4c")) {
        hlog("highres: water RT helper NAO encontrado");
        return;
    }
    water_tramp = make_tramp(VA(0x836FC0), 6);
    if (!water_tramp) { hlog("highres: trampolim da agua sem memoria"); return; }
    jmp_to(VA(0x836FC0), (void *)water_hook);
    hlog("highres: water RT hook em 0x836FC0");
}

/* ---------------------------------------------------------------- (3) QR preview rectangle */
extern void qr_hook(void);
void *qr_tramp;

void highres_qr(uint32_t *frame)
{
    static int said;
    uint32_t screen;
    uint32_t before[4];

    if (!g_enabled || !frame) return;
    screen = *(uint32_t *)EVA(0xEC29C0);
    if (!screen || IsBadReadPtr((void *)(uintptr_t)screen, 0x0C)) return;
    memcpy(before, frame + 1, sizeof before);
    if (highres_qr_frame(frame, (uint32_t)(uintptr_t)g_exe,
                         (int32_t)*(uint32_t *)(uintptr_t)(screen + 4),
                         (int32_t)*(uint32_t *)(uintptr_t)(screen + 8),
                         g_ui_mode) && !said) {
        hlog("highres: QR preview %d,%d %dx%d -> %d,%d %dx%d (%s %ux%u)",
             (int)(int32_t)before[0], (int)(int32_t)before[1],
             (int)(int32_t)before[2], (int)(int32_t)before[3],
             (int)(int32_t)frame[1], (int)(int32_t)frame[2],
             (int)(int32_t)frame[3], (int)(int32_t)frame[4],
             g_ui_mode == HIGHRES_UI_STRETCH ? "stretch" : "safe",
             *(uint32_t *)(uintptr_t)(screen + 4),
             *(uint32_t *)(uintptr_t)(screen + 8));
        said = 1;
    }
}

static void install_qr_hook(void)
{
    if (!bytes_match(VA(0x42A4F0), "558bec83ec08")) {
        hlog("highres: QR preview NAO encontrado");
        return;
    }
    qr_tramp = make_tramp(VA(0x42A4F0), 6);
    if (!qr_tramp) { hlog("highres: trampolim do QR sem memoria"); return; }
    jmp_to(VA(0x42A4F0), (void *)qr_hook);
    hlog("highres: QR preview hook em 0x42A4F0");
}

/* ---------------------------------------------------------------- (4) 2D UI ortho */
typedef struct {
    unsigned child_effect, constant_buffers, shared_constant_buffers;
    unsigned global_variables, shared_global_variables, techniques;
} EffectDesc;
typedef struct {
    const char *name;
    const char *semantic;
    unsigned flags, annotations, buffer_offset, explicit_bind_point;
} VarDesc;

typedef void * (WINAPI *get_var_t)(void *, unsigned);
typedef HRESULT (WINAPI *get_desc_t)(void *, EffectDesc *);
typedef HRESULT (WINAPI *var_desc_t)(void *, VarDesc *);
typedef void * (WINAPI *as_matrix_t)(void *);
typedef HRESULT (WINAPI *set_matrix_t)(void *, float *);
typedef HRESULT (WINAPI *get_matrix_t)(void *, float *);
typedef HRESULT (WINAPI *set_raw_t)(void *, void *, unsigned, unsigned);

static void *g_ortho[32];
static int g_northo;
static void *g_ortho_vars[32];
static int g_northo_vars;
static set_matrix_t o_set_matrix, o_set_matrix_t;
static set_raw_t o_set_raw;
static as_matrix_t o_as_matrix;
static HRESULT (WINAPI *o_set_matrix_array)(void *, float *, unsigned, unsigned);
static HRESULT (WINAPI *o_set_matrix_t_array)(void *, float *, unsigned, unsigned);

static int is_ortho(void *self)
{
    for (int i = 0; i < g_northo; i++)
        if (g_ortho[i] == self) return 1;
    return 0;
}

static int is_ortho_var(void *self)
{
    for (int i = 0; i < g_northo_vars; i++)
        if (g_ortho_vars[i] == self) return 1;
    return 0;
}

static void fix_matrix(float *m, const char *how)
{
    float before[16];
    HighresFit fit;
    if (!m) return;
    memcpy(before, m, sizeof before);
    if (!highres_ortho_fix(m, (int32_t)g_render.width, (int32_t)g_render.height,
                          g_ui_mode)) return;
    fit = highres_ui_fit((int32_t)g_render.width, (int32_t)g_render.height);
    static int said;
    if (!said++) {
        hlog("highres: UI ortho %.6f/%.6f -> %.6f/%.6f (%s kx=%.4f ky=%.4f %ux%u, %s)",
             before[0], before[5], m[0], m[5],
             g_ui_mode == HIGHRES_UI_STRETCH ? "stretch" : "safe",
             fit.kx, fit.ky, g_render.width, g_render.height, how);
    }
}

static HRESULT WINAPI h_set_matrix(void *self, float *m)
{
    if (is_ortho(self)) fix_matrix(m, "SetMatrix");
    return o_set_matrix(self, m);
}

static HRESULT WINAPI h_set_matrix_t(void *self, float *m)
{
    if (is_ortho(self)) fix_matrix(m, "SetMatrixTranspose");
    return o_set_matrix_t(self, m);
}

static HRESULT WINAPI h_set_raw(void *self, void *data, unsigned off, unsigned count)
{
    if ((is_ortho(self) || is_ortho_var(self)) && data && off == 0 && count == 64)
        fix_matrix((float *)data, "SetRawValue");
    return o_set_raw(self, data, off, count);
}

static HRESULT WINAPI h_set_matrix_array(void *self, float *m, unsigned off, unsigned count)
{
    if (is_ortho(self) && m)
        for (unsigned i = 0; i < count; i++) fix_matrix(m + 16 * i, "SetMatrixArray");
    return o_set_matrix_array(self, m, off, count);
}

static HRESULT WINAPI h_set_matrix_t_array(void *self, float *m, unsigned off, unsigned count)
{
    if (is_ortho(self) && m)
        for (unsigned i = 0; i < count; i++) fix_matrix(m + 16 * i, "SetMatrixTransposeArray");
    return o_set_matrix_t_array(self, m, off, count);
}

static void record_matrix(void *m);

static void *WINAPI h_as_matrix(void *self)
{
    void *m = o_as_matrix(self);
    if (is_ortho_var(self)) record_matrix(m);
    return m;
}

static void record_matrix(void *m)
{
    void **vt;
    if (!m || IsBadReadPtr(m, sizeof(void *))) return;
    for (int i = 0; i < g_northo; i++)
        if (g_ortho[i] == m) return;
    if (g_northo >= (int)(sizeof g_ortho / sizeof g_ortho[0])) return;
    g_ortho[g_northo++] = m;

    vt = *(void ***)m;
    if (!vt || IsBadReadPtr(vt, 33 * sizeof(void *))) return;
    if (vt[25] != (void *)h_set_matrix) {
        o_set_matrix = (set_matrix_t)vt[25];
        o_set_matrix_t = (set_matrix_t)vt[29];
        o_set_raw = (set_raw_t)vt[23];
        o_set_matrix_array = (void *)vt[27];
        o_set_matrix_t_array = (void *)vt[31];
        put_ptr(&vt[25], (void *)h_set_matrix);
        put_ptr(&vt[29], (void *)h_set_matrix_t);
        put_ptr(&vt[23], (void *)h_set_raw);
        put_ptr(&vt[27], (void *)h_set_matrix_array);
        put_ptr(&vt[31], (void *)h_set_matrix_t_array);
        hlog("highres: ID3D10EffectMatrixVariable hooked (%p)", m);
        /* The game may write the ortho once, right after creating the effect
         * (or keep a cached matrix pointer): apply the policy to the current
         * value too, so a write that raced the vtable hook is not lost. */
        {
            get_matrix_t getm = (get_matrix_t)vt[26];
            float cur[16], fixed[16];
            if (getm && SUCCEEDED(getm(m, cur))) {
                memcpy(fixed, cur, sizeof fixed);
                if (highres_ortho_fix(fixed, (int32_t)g_render.width,
                                     (int32_t)g_render.height, g_ui_mode)) {
                    hlog("highres: UI ortho inicial %.6f/%.6f -> %.6f/%.6f (%s %ux%u)",
                         cur[0], cur[5], fixed[0], fixed[5],
                         g_ui_mode == HIGHRES_UI_STRETCH ? "stretch" : "safe",
                         g_render.width, g_render.height);
                    o_set_matrix(m, fixed);
                }
            }
        }
    }
}

static void watch_effect(void *fx)
{
    void **vt;
    EffectDesc d;

    if (!fx || IsBadReadPtr(fx, sizeof(void *))) return;
    vt = *(void ***)fx;
    if (!vt || IsBadReadPtr(vt, 16 * sizeof(void *))) return;
    memset(&d, 0, sizeof d);
    if (FAILED(((get_desc_t)vt[6])(fx, &d))) return;
    unsigned n = d.global_variables + d.shared_global_variables;
    if (n > 4096) n = 4096;
    for (unsigned i = 0; i < n; i++) {
        void *v = ((get_var_t)vt[9])(fx, i);
        VarDesc vd;
        void **vvt;
        if (!v || IsBadReadPtr(v, sizeof(void *))) continue;
        vvt = *(void ***)v;
        if (!vvt || IsBadReadPtr(vvt, 25 * sizeof(void *))) continue;
        memset(&vd, 0, sizeof vd);
        if (FAILED(((var_desc_t)vvt[2])(v, &vd)) || !vd.name) continue;
        if (strcmp(vd.name, "ortho2dMtx")) continue;
        if (g_northo_vars < (int)(sizeof g_ortho_vars / sizeof g_ortho_vars[0]))
            g_ortho_vars[g_northo_vars++] = v;
        if (vvt[12] != (void *)h_as_matrix) {
            o_as_matrix = (as_matrix_t)vvt[12];
            put_ptr(&vvt[12], (void *)h_as_matrix);
        }
        record_matrix(o_as_matrix(v));
    }
}

/* D3DX10CreateEffectFromFileW/A: 12 stack arguments in this build; argument 9
 * is ID3D10Effect **ppEffect (verified at call sites 0x42B6EA and 0x838AE1). */
typedef HRESULT (WINAPI *create_effect_t)(void *, void *, void *, void *, void *,
                                          void *, void *, void *, void *, void *,
                                          void *, void *);
static create_effect_t o_create_w, o_create_a;

static HRESULT WINAPI h_create_w(void *a0, void *a1, void *a2, void *a3, void *a4,
                                 void *a5, void *a6, void *a7, void *a8, void *a9,
                                 void *a10, void *a11)
{
    HRESULT r = o_create_w(a0, a1, a2, a3, a4, a5, a6, a7, a8, a9, a10, a11);
    if (SUCCEEDED(r) && a9) watch_effect(*(void **)a9);
    return r;
}

static HRESULT WINAPI h_create_a(void *a0, void *a1, void *a2, void *a3, void *a4,
                                 void *a5, void *a6, void *a7, void *a8, void *a9,
                                 void *a10, void *a11)
{
    HRESULT r = o_create_a(a0, a1, a2, a3, a4, a5, a6, a7, a8, a9, a10, a11);
    if (SUCCEEDED(r) && a9) watch_effect(*(void **)a9);
    return r;
}

static void install_effect_hooks(HMODULE exe)
{
    iat_hook_quiet(exe, "d3dx10_43.dll", "D3DX10CreateEffectFromFileW",
                   (void *)h_create_w, (void **)&o_create_w);
    iat_hook_quiet(exe, "d3dx10_43.dll", "D3DX10CreateEffectFromFileA",
                   (void *)h_create_a, (void **)&o_create_a);
    hlog("highres: d3dx10 effect hooks W=%s A=%s",
         o_create_w ? "sim" : "nao", o_create_a ? "sim" : "nao");
}

/* ---------------------------------------------------------------- entry */
void highres_apply(HMODULE exe)
{
    char text[64], ui[32];
    HighresFit fit;

    g_exe = (uint8_t *)exe;
    GetPrivateProfileStringA("Video", "CustomResolution", "1360x768", text,
                             sizeof text, g_ini);
    video_res_parse(text, &g_render);
    if (video_res_is_cabinet(&g_render)) {
        hlog("highres: cabinet size, guest patches idle");
        return;
    }
    if (!cfg_int("Video", "HighResPatches", 1)) {
        hlog("highres: desligado por [Video] HighResPatches=0");
        return;
    }
    GetPrivateProfileStringA("Video", "UIAspect", "safe", ui, sizeof ui, g_ini);
    g_ui_mode = (!_stricmp(ui, "stretch") || !_stricmp(ui, "fill"))
                    ? HIGHRES_UI_STRETCH : HIGHRES_UI_SAFE;
    fit = highres_ui_fit((int32_t)g_render.width, (int32_t)g_render.height);
    g_enabled = 1;
    hlog("highres: A6 guest patches em %ux%u (UI %s kx=%.4f ky=%.4f)",
         g_render.width, g_render.height,
         g_ui_mode == HIGHRES_UI_STRETCH ? "stretch" : "safe", fit.kx, fit.ky);
    install_cfg_callback();
    install_water_hook();
    install_qr_hook();
    if (cfg_int("Video", "HighResUIPatch", 1))
        install_effect_hooks(exe);
    else
        hlog("highres: UI ortho hook desligado por [Video] HighResUIPatch=0");
}
