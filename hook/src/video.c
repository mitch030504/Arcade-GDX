// Full screen on a PC monitor (Windows).
//
// The game is made for the cabinet's 1360x768 screen: its DXUT start-up looks for that display mode
// and asks Direct3D for exclusive full screen in it. Most PC monitors don't list 1360x768, so on
// Windows the game stops with "Could not find any compatible Direct3D devices".
//
// The game draws with Direct3D 10 (DXGI swap chain); DXUT can also look at Direct3D 9. With
// On Windows the loader always adds 1360x768 to the display modes Direct3D 9 and DXGI report, so DXUT
// finds its mode (#1). Then, by [Video] Borderless:
//   * auto (default) / 1: the device is created windowed, in a borderless window that covers the
//     monitor. Direct3D stretches the 1360x768 picture to it, Alt+Tab is instant, and the card and
//     pause windows can show on top of the game.
//   * 0: exclusive full screen, as the game asks; the graphics card scales the picture. The card and
//     pause windows can't show over it (black screen until the window is answered, #18), so it is
//     only for players who don't use them. If exclusive full screen fails, the borderless window is used.
// 1.0.14 made exclusive full screen the default after a report of a pixelated picture with 1.0.10.
// That picture came from 1.0.10 not being DPI aware (Windows scaled the window a second time), fixed
// in 1.0.12; exclusive full screen hid the card window (#18), so 1.0.16 went back to borderless.
// Under Wine (auto) nothing is changed: Wine and gamescope handle the mode by themselves.
#define COBJMACROS
#include "hook.h"
#include "video_res.h"
#include <d3d9.h>
#include <dxgi.h>
#include <d3d10.h>

int iat_hook_quiet(HMODULE mod, const char *dll, const char *func, void *repl, void **orig);  // hook.c

#define GAME_W VIDEO_RES_CABINET_W
#define GAME_H VIDEO_RES_CABINET_H

/* Configured back-buffer/swap-chain size; defaults to the cabinet 1360x768. */
static VideoRes g_render = { GAME_W, GAME_H };
static int g_custom_res;   // 1 when g_render differs from the cabinet size

static HRESULT (WINAPI *o_Direct3DCreate9Ex)(UINT, IDirect3D9Ex **);

typedef UINT (WINAPI *ModeCount_t)(IDirect3D9Ex *, UINT, D3DFORMAT);
typedef HRESULT (WINAPI *EnumModes_t)(IDirect3D9Ex *, UINT, D3DFORMAT, UINT, D3DDISPLAYMODE *);
typedef UINT (WINAPI *ModeCountEx_t)(IDirect3D9Ex *, UINT, const D3DDISPLAYMODEFILTER *);
typedef HRESULT (WINAPI *EnumModesEx_t)(IDirect3D9Ex *, UINT, const D3DDISPLAYMODEFILTER *, UINT, D3DDISPLAYMODEEX *);
typedef HRESULT (WINAPI *CreateDev_t)(IDirect3D9Ex *, UINT, D3DDEVTYPE, HWND, DWORD, D3DPRESENT_PARAMETERS *,
                                      IDirect3DDevice9 **);
typedef HRESULT (WINAPI *CreateDevEx_t)(IDirect3D9Ex *, UINT, D3DDEVTYPE, HWND, DWORD, D3DPRESENT_PARAMETERS *,
                                        D3DDISPLAYMODEEX *, IDirect3DDevice9Ex **);
typedef HRESULT (WINAPI *Reset_t)(IDirect3DDevice9 *, D3DPRESENT_PARAMETERS *);
typedef HRESULT (WINAPI *ResetEx_t)(IDirect3DDevice9Ex *, D3DPRESENT_PARAMETERS *, D3DDISPLAYMODEEX *);

static ModeCount_t o_ModeCount;
static EnumModes_t o_EnumModes;
static ModeCountEx_t o_ModeCountEx;
static EnumModesEx_t o_EnumModesEx;
static CreateDev_t o_CreateDevice;
static CreateDevEx_t o_CreateDeviceEx;
static Reset_t o_Reset;
static ResetEx_t o_ResetEx;
static HWND game_wnd;
static int g_borderless;          // 1 = windowed device in a borderless window (see the top)

static void put_ptr(void **slot, void *v) {
    DWORD old;
    VirtualProtect(slot, sizeof v, PAGE_EXECUTE_READWRITE, &old);
    *slot = v;
    VirtualProtect(slot, sizeof v, old, &old);
}

// ---------------------------------------------------------------- 1360x768 / custom resolution in the mode list
static int has_mode_size(IDirect3D9Ex *d, UINT ad, D3DFORMAT f, UINT n, UINT w, UINT h, UINT *refresh) {
    int found = 0; *refresh = 60;
    for (UINT i = 0; i < n; i++) {
        D3DDISPLAYMODE m;
        if (o_EnumModes(d, ad, f, i, &m) != D3D_OK) continue;
        if (m.Width == w && m.Height == h) found = 1;
        if (m.RefreshRate == 60) *refresh = 60;
    }
    return found;
}

// DXUT still asks for the cabinet's 1360x768 mode; add it when the monitor
// lacks it, and also add the configured render size when it is different.
static int d9_extra_modes(IDirect3D9Ex *d, UINT ad, D3DFORMAT f, UINT n, VideoRes out[2], UINT *refresh) {
    if (!n) return 0;
    VideoRes want[2];
    int nw = video_res_extra_modes(&g_render, want);
    int k = 0;
    *refresh = 60;
    for (int i = 0; i < nw; i++) {
        UINT r = 60;
        if (!has_mode_size(d, ad, f, n, want[i].width, want[i].height, &r)) out[k++] = want[i];
        if (i == 0) *refresh = r;
    }
    return k;
}

static UINT WINAPI h_ModeCount(IDirect3D9Ex *d, UINT ad, D3DFORMAT f) {
    UINT n = o_ModeCount(d, ad, f);
    if (!n) return n;
    VideoRes extra[2]; UINT r = 60;
    int k = d9_extra_modes(d, ad, f, n, extra, &r);
    if (k) {
        static int said;
        if (!said++) {
            if (g_custom_res) hlog("video: modos D3D9: garantindo 1360x768 e %ux%u", g_render.width, g_render.height);
            else hlog("video: o monitor nao tem %ux%u; o modo foi acrescentado", GAME_W, GAME_H);
        }
    }
    return n + (UINT)k;
}

static HRESULT WINAPI h_EnumModes(IDirect3D9Ex *d, UINT ad, D3DFORMAT f, UINT i, D3DDISPLAYMODE *m) {
    UINT n = o_ModeCount(d, ad, f);
    VideoRes extra[2]; UINT r = 60;
    int k = d9_extra_modes(d, ad, f, n, extra, &r);
    if (k && i >= n && i < n + (UINT)k) {
        const VideoRes *v = &extra[i - n];
        m->Width = v->width; m->Height = v->height; m->RefreshRate = r; m->Format = f;
        return D3D_OK;
    }
    return o_EnumModes(d, ad, f, i, m);
}

static int has_mode_ex_size(IDirect3D9Ex *d, UINT ad, const D3DDISPLAYMODEFILTER *flt, UINT n,
                            UINT w, UINT h) {
    for (UINT i = 0; i < n; i++) {
        D3DDISPLAYMODEEX m = { sizeof m };
        if (o_EnumModesEx(d, ad, flt, i, &m) == D3D_OK && m.Width == w && m.Height == h) return 1;
    }
    return 0;
}

static int d9_extra_modes_ex(IDirect3D9Ex *d, UINT ad, const D3DDISPLAYMODEFILTER *flt, UINT n, VideoRes out[2]) {
    if (!n) return 0;
    VideoRes want[2];
    int nw = video_res_extra_modes(&g_render, want);
    int k = 0;
    for (int i = 0; i < nw; i++)
        if (!has_mode_ex_size(d, ad, flt, n, want[i].width, want[i].height)) out[k++] = want[i];
    return k;
}

static UINT WINAPI h_ModeCountEx(IDirect3D9Ex *d, UINT ad, const D3DDISPLAYMODEFILTER *flt) {
    UINT n = o_ModeCountEx(d, ad, flt);
    if (!n) return n;
    VideoRes extra[2];
    return n + (UINT)d9_extra_modes_ex(d, ad, flt, n, extra);
}

static HRESULT WINAPI h_EnumModesEx(IDirect3D9Ex *d, UINT ad, const D3DDISPLAYMODEFILTER *flt, UINT i,
                                    D3DDISPLAYMODEEX *m) {
    UINT n = o_ModeCountEx(d, ad, flt);
    VideoRes extra[2];
    int k = d9_extra_modes_ex(d, ad, flt, n, extra);
    if (k && i >= n && i < n + (UINT)k) {
        const VideoRes *v = &extra[i - n];
        m->Width = v->width; m->Height = v->height; m->RefreshRate = 60;
        m->Format = flt ? flt->Format : D3DFMT_X8R8G8B8;
        m->ScanLineOrdering = D3DSCANLINEORDERING_PROGRESSIVE;
        return D3D_OK;
    }
    return o_EnumModesEx(d, ad, flt, i, m);
}

// ---------------------------------------------------------------- windowed device, borderless window
static void apply_present_res(D3DPRESENT_PARAMETERS *pp) {
    if (!pp) return;
    if (pp->BackBufferWidth != g_render.width || pp->BackBufferHeight != g_render.height) {
        static int said;
        if (said++ < 8)
            hlog("video: D3D9 back buffer %ux%u -> %ux%u", pp->BackBufferWidth, pp->BackBufferHeight,
                 g_render.width, g_render.height);
        pp->BackBufferWidth = g_render.width;
        pp->BackBufferHeight = g_render.height;
    }
}
static void apply_display_mode(D3DDISPLAYMODEEX *fm) {
    if (!fm) return;
    if (fm->Width != g_render.width || fm->Height != g_render.height) {
        fm->Width = g_render.width;
        fm->Height = g_render.height;
    }
}
static void to_windowed(D3DPRESENT_PARAMETERS *pp, HWND focus) {
    if (!pp) return;
    if (g_custom_res) apply_present_res(pp);
    if (!g_borderless) return;
    hlog("video: dispositivo %ux%u %s %uHz swap=%d", pp->BackBufferWidth, pp->BackBufferHeight,
         pp->Windowed ? "janela" : "tela cheia", pp->FullScreen_RefreshRateInHz, (int)pp->SwapEffect);
    if (!pp->Windowed) {
        static int said;
        if (!said++) hlog("video: tela cheia sem trocar a resolucao do monitor (%ux%u esticado)",
                          pp->BackBufferWidth, pp->BackBufferHeight);
    }
    pp->Windowed = TRUE;
    pp->FullScreen_RefreshRateInHz = 0;
    if (pp->SwapEffect == D3DSWAPEFFECT_FLIPEX || pp->SwapEffect == D3DSWAPEFFECT_OVERLAY)
        pp->SwapEffect = D3DSWAPEFFECT_DISCARD;   // DISCARD stretches the picture to the window
    if (pp->hDeviceWindow) game_wnd = pp->hDeviceWindow;
    else if (focus) game_wnd = focus;
}

static void cover_monitor(void) {
    if (!game_wnd || !g_borderless) return;
    MONITORINFO mi = { sizeof mi };
    if (!GetMonitorInfoA(MonitorFromWindow(game_wnd, MONITOR_DEFAULTTOPRIMARY), &mi)) return;
    SetWindowLongA(game_wnd, GWL_STYLE, WS_POPUP | WS_VISIBLE);
    SetWindowLongA(game_wnd, GWL_EXSTYLE, 0);
    SetWindowPos(game_wnd, HWND_TOP, mi.rcMonitor.left, mi.rcMonitor.top,
                 mi.rcMonitor.right - mi.rcMonitor.left, mi.rcMonitor.bottom - mi.rcMonitor.top,
                 SWP_FRAMECHANGED | SWP_SHOWWINDOW);
}

static HRESULT WINAPI h_Reset(IDirect3DDevice9 *dev, D3DPRESENT_PARAMETERS *pp) {
    to_windowed(pp, NULL);
    HRESULT r = o_Reset(dev, pp);
    if (FAILED(r) && !g_borderless && pp && !pp->Windowed) {
        hlog("video: Reset em tela cheia exclusiva falhou (0x%08lx); passando para janela sem borda",
             (unsigned long)r);
        g_borderless = 1;
        to_windowed(pp, NULL);
        r = o_Reset(dev, pp);
    }
    if (SUCCEEDED(r)) cover_monitor();
    return r;
}

static HRESULT WINAPI h_ResetEx(IDirect3DDevice9Ex *dev, D3DPRESENT_PARAMETERS *pp, D3DDISPLAYMODEEX *fm) {
    to_windowed(pp, NULL);
    if (g_custom_res && !g_borderless) apply_display_mode(fm);
    HRESULT r = o_ResetEx(dev, pp, g_borderless ? NULL : fm);
    if (FAILED(r) && !g_borderless && pp && !pp->Windowed) {
        hlog("video: ResetEx em tela cheia exclusiva falhou (0x%08lx); passando para janela sem borda",
             (unsigned long)r);
        g_borderless = 1;
        to_windowed(pp, NULL);
        r = o_ResetEx(dev, pp, NULL);
    }
    if (SUCCEEDED(r)) cover_monitor();
    return r;
}

static void hook_device(IDirect3DDevice9 *dev, int ex) {
    void **vt = *(void ***)dev;
    if (!o_Reset) { o_Reset = (Reset_t)vt[16]; }
    if (vt[16] != (void *)h_Reset) put_ptr(&vt[16], (void *)h_Reset);
    if (ex) {
        if (!o_ResetEx) o_ResetEx = (ResetEx_t)vt[132];
        if (vt[132] != (void *)h_ResetEx) put_ptr(&vt[132], (void *)h_ResetEx);
    }
}

static HRESULT WINAPI h_CreateDevice(IDirect3D9Ex *d, UINT ad, D3DDEVTYPE t, HWND focus, DWORD fl,
                                     D3DPRESENT_PARAMETERS *pp, IDirect3DDevice9 **out) {
    to_windowed(pp, focus);
    HRESULT r = o_CreateDevice(d, ad, t, focus, fl, pp, out);
    if (FAILED(r) && !g_borderless && pp && !pp->Windowed) {
        hlog("video: CreateDevice em tela cheia exclusiva falhou (0x%08lx); passando para janela sem borda",
             (unsigned long)r);
        g_borderless = 1;
        to_windowed(pp, focus);
        r = o_CreateDevice(d, ad, t, focus, fl, pp, out);
    }
    if (SUCCEEDED(r) && out && *out) { hook_device(*out, 0); cover_monitor(); }
    else hlog("video: CreateDevice falhou (0x%08lx)", (unsigned long)r);
    return r;
}

static HRESULT WINAPI h_CreateDeviceEx(IDirect3D9Ex *d, UINT ad, D3DDEVTYPE t, HWND focus, DWORD fl,
                                       D3DPRESENT_PARAMETERS *pp, D3DDISPLAYMODEEX *fm, IDirect3DDevice9Ex **out) {
    to_windowed(pp, focus);
    if (g_custom_res && !g_borderless) apply_display_mode(fm);
    HRESULT r = o_CreateDeviceEx(d, ad, t, focus, fl, pp, g_borderless ? NULL : fm, out);   // windowed: no full-screen mode
    if (FAILED(r) && !g_borderless && pp && !pp->Windowed) {
        hlog("video: CreateDeviceEx em tela cheia exclusiva falhou (0x%08lx); passando para janela sem borda",
             (unsigned long)r);
        g_borderless = 1;
        to_windowed(pp, focus);
        r = o_CreateDeviceEx(d, ad, t, focus, fl, pp, NULL, out);
    }
    if (SUCCEEDED(r) && out && *out) { hook_device((IDirect3DDevice9 *)*out, 1); cover_monitor(); }
    else hlog("video: CreateDeviceEx falhou (0x%08lx)", (unsigned long)r);
    return r;
}


// ---------------------------------------------------------------- Direct3D 10 / DXGI
// DXUT loads dxgi.dll and d3d10.dll itself and asks for CreateDXGIFactory / D3D10CreateDevice* with
// GetProcAddress, so the loader wraps what GetProcAddress hands the exe. Vtable slots:
//   IDXGIFactory: 7 EnumAdapters, 10 CreateSwapChain, 12 EnumAdapters1 (IDXGIFactory1)
//   IDXGIAdapter: 7 EnumOutputs      IDXGIOutput: 8 GetDisplayModeList
//   IDXGISwapChain: 10 SetFullscreenState
typedef HRESULT (WINAPI *CreateFactory_t)(REFIID, void **);
typedef HRESULT (WINAPI *EnumAdapters_t)(void *, UINT, void **);
typedef HRESULT (WINAPI *EnumOutputs_t)(void *, UINT, void **);
typedef HRESULT (WINAPI *ModeList_t)(void *, DXGI_FORMAT, UINT, UINT *, DXGI_MODE_DESC *);
typedef HRESULT (WINAPI *CreateSwapChain_t)(void *, IUnknown *, DXGI_SWAP_CHAIN_DESC *, void **);
typedef HRESULT (WINAPI *SetFullscreen_t)(void *, BOOL, void *);
typedef HRESULT (WINAPI *D3D10DevSwap_t)(void *, UINT, HMODULE, UINT, UINT, DXGI_SWAP_CHAIN_DESC *, void **, void **);
typedef HRESULT (WINAPI *D3D10DevSwap1_t)(void *, UINT, HMODULE, UINT, UINT, UINT, DXGI_SWAP_CHAIN_DESC *, void **, void **);

static CreateFactory_t o_CreateDXGIFactory, o_CreateDXGIFactory1;
static EnumAdapters_t o_EnumAdapters, o_EnumAdapters1;
static EnumOutputs_t o_EnumOutputs;
static ModeList_t o_GetDisplayModeList;
static CreateSwapChain_t o_CreateSwapChain;
static SetFullscreen_t o_SetFullscreenState;
static D3D10DevSwap_t o_D3D10CreateDeviceAndSwapChain;
static D3D10DevSwap1_t o_D3D10CreateDeviceAndSwapChain1;

// Builds the list the game sees: what the monitor lists for that format; when it lists none (some
// Windows 11 drivers give no modes for R8G8B8A8_UNORM_SRGB, the format the game asks for first),
// the modes of a plain 8-bit format with the format rewritten, or else the desktop size; plus
// 1360x768 and the configured render size when missing. DXUT finds "no compatible devices" when
// every list is empty (#1).
static int mode_list(void *out, DXGI_FORMAT f, UINT flags, DXGI_MODE_DESC **res) {
    static const DXGI_FORMAT alt[] = { DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_FORMAT_B8G8R8A8_UNORM,
                                       DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, DXGI_FORMAT_B8G8R8A8_UNORM_SRGB };
    int eight = f == DXGI_FORMAT_R8G8B8A8_UNORM || f == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB ||
                f == DXGI_FORMAT_B8G8R8A8_UNORM || f == DXGI_FORMAT_B8G8R8A8_UNORM_SRGB;
    UINT n = 0; DXGI_MODE_DESC *all = NULL; const char *from = "monitor";
    for (int k = -1; k < 4 && !n; k++) {
        DXGI_FORMAT q = k < 0 ? f : alt[k];
        if (k >= 0 && (!eight || q == f)) continue;
        UINT c = 0;
        if (FAILED(o_GetDisplayModeList(out, q, flags, &c, NULL)) || !c) continue;
        all = calloc(c + 2, sizeof *all);
        if (!all) return -1;
        if (FAILED(o_GetDisplayModeList(out, q, flags, &c, all)) || !c) { free(all); all = NULL; continue; }
        for (UINT i = 0; i < c; i++) all[i].Format = f;
        n = c; if (k >= 0) from = "outro formato";
    }
    if (!n && eight) {                              // nothing at all: the desktop size, at 60 Hz
        DXGI_OUTPUT_DESC od; memset(&od, 0, sizeof od);
        typedef HRESULT (WINAPI *GetDesc_t)(void *, DXGI_OUTPUT_DESC *);
        if (SUCCEEDED(((GetDesc_t)(*(void ***)out)[7])(out, &od))) {
            all = calloc(3, sizeof *all);           // desktop + cabinet + custom
            if (!all) return -1;
            all[0].Width = od.DesktopCoordinates.right - od.DesktopCoordinates.left;
            all[0].Height = od.DesktopCoordinates.bottom - od.DesktopCoordinates.top;
            all[0].RefreshRate.Numerator = 60; all[0].RefreshRate.Denominator = 1; all[0].Format = f;
            n = 1; from = "area de trabalho";
        }
    }
    if (!n) return -1;
    VideoRes want[2];
    int nw = video_res_extra_modes(&g_render, want);
    int missing[2] = { 0, 0 }, pick = n - 1;
    for (UINT i = 0; i < n; i++) {
        for (int k = 0; k < nw; k++)
            if (all[i].Width == want[k].width && all[i].Height == want[k].height) missing[k] = 1;
        if (all[i].RefreshRate.Denominator && all[i].RefreshRate.Numerator / all[i].RefreshRate.Denominator == 60) pick = i;
    }
    for (int k = 0; k < nw; k++) {
        if (missing[k]) continue;
        all[n] = all[pick]; all[n].Width = want[k].width; all[n].Height = want[k].height;
        if (!all[n].RefreshRate.Denominator) { all[n].RefreshRate.Numerator = 60; all[n].RefreshRate.Denominator = 1; }
        n++;
    }
    static int said[128];
    if ((unsigned)f < 128 && !said[f]++) {
        int add_cab = !missing[0];
        int add_custom = nw == 2 && !missing[1];
        char extra[96] = "";
        if (add_cab && add_custom)
            snprintf(extra, sizeof extra, ", 1360x768 e %ux%u acrescentados", g_render.width, g_render.height);
        else if (add_cab) snprintf(extra, sizeof extra, ", 1360x768 acrescentado");
        else if (add_custom) snprintf(extra, sizeof extra, ", %ux%u acrescentado", g_render.width, g_render.height);
        hlog("video: modos DXGI do formato %d: %u (%s%s)", (int)f, n, from, extra);
    }
    *res = all;
    return (int)n;
}

static HRESULT WINAPI h_GetDisplayModeList(void *out, DXGI_FORMAT f, UINT flags, UINT *num, DXGI_MODE_DESC *d) {
    if (!num) return o_GetDisplayModeList(out, f, flags, num, d);
    DXGI_MODE_DESC *all = NULL;
    int n = mode_list(out, f, flags, &all);
    if (n < 0) return o_GetDisplayModeList(out, f, flags, num, d);
    HRESULT r = S_OK;
    if (d) {
        UINT k = *num < (UINT)n ? *num : (UINT)n;
        memcpy(d, all, k * sizeof *d);
        if (k < (UINT)n) r = DXGI_ERROR_MORE_DATA;
        *num = k;
    } else *num = (UINT)n;
    free(all);
    return r;
}

static void hook_output(void *o) {
    void **vt = *(void ***)o;
    if (vt[8] == (void *)h_GetDisplayModeList) return;
    o_GetDisplayModeList = (ModeList_t)vt[8]; put_ptr(&vt[8], (void *)h_GetDisplayModeList);
}
static void adapter_name(void *ad, char *buf, int n) {
    DXGI_ADAPTER_DESC d; memset(&d, 0, sizeof d);
    typedef HRESULT (WINAPI *GetDesc_t)(void *, DXGI_ADAPTER_DESC *);
    buf[0] = 0;
    if (SUCCEEDED(((GetDesc_t)(*(void ***)ad)[8])(ad, &d)))
        snprintf(buf, n, "%ls (%04x:%04x)", d.Description, d.VendorId, d.DeviceId);
}
// An adapter with no monitor of its own (the fast graphics card of a laptop with two cards, a card
// whose monitor is plugged into the motherboard): DXUT finds no display modes there and, when no
// adapter has a monitor, says "Could not find any compatible Direct3D devices" (#1). Such an adapter
// is handed the first monitor of another adapter: Windows shows the picture across cards.
static int borrowed;
static HRESULT borrow_output(void *ad, void **out) {
    void *fac = NULL;
    typedef HRESULT (WINAPI *GetParent_t)(void *, REFIID, void **);
    if (FAILED(((GetParent_t)(*(void ***)ad)[6])(ad, &IID_IDXGIFactory, &fac)) || !fac) return DXGI_ERROR_NOT_FOUND;
    HRESULT r = DXGI_ERROR_NOT_FOUND;
    for (UINT j = 0; j < 8 && FAILED(r); j++) {
        void *other = NULL;
        if (FAILED(o_EnumAdapters(fac, j, &other)) || !other) break;
        if (other != ad) {
            r = o_EnumOutputs(other, 0, out);
            if (SUCCEEDED(r) && !borrowed++) {
                char a[200], b[200]; adapter_name(ad, a, sizeof a); adapter_name(other, b, sizeof b);
                hlog("video: %s nao tem monitor; usando o monitor de %s", a, b);
            }
        }
        IUnknown_Release((IUnknown *)other);
    }
    IUnknown_Release((IUnknown *)fac);
    return r;
}
static HRESULT WINAPI h_EnumOutputs(void *ad, UINT i, void **out) {
    HRESULT r = o_EnumOutputs(ad, i, out);
    if (r == DXGI_ERROR_NOT_FOUND && i == 0 && out && o_EnumAdapters && cfg_int("Video", "BorrowMonitor", 1))
        r = borrow_output(ad, out);
    static int said;
    if (said < 16 && i == 0) {
        char a[200]; adapter_name(ad, a, sizeof a);
        hlog("video: placa %s, monitor 0: %s", a, SUCCEEDED(r) ? "sim" : "nenhum"); said++;
    }
    if (SUCCEEDED(r) && out && *out) hook_output(*out);
    return r;
}
static void hook_adapter(void *a) {
    void **vt = *(void ***)a;
    if (vt[7] == (void *)h_EnumOutputs) return;
    o_EnumOutputs = (EnumOutputs_t)vt[7]; put_ptr(&vt[7], (void *)h_EnumOutputs);
}
static HRESULT WINAPI h_EnumAdapters(void *fac, UINT i, void **out) {
    HRESULT r = o_EnumAdapters(fac, i, out);
    if (SUCCEEDED(r) && out && *out) hook_adapter(*out);
    return r;
}
static HRESULT WINAPI h_EnumAdapters1(void *fac, UINT i, void **out) {
    HRESULT r = o_EnumAdapters1(fac, i, out);
    if (SUCCEEDED(r) && out && *out) hook_adapter(*out);
    return r;
}

// Full screen stays a borderless window: the game asking for exclusive full screen is a no-op.
static void sc_windowed(DXGI_SWAP_CHAIN_DESC *d);
static HRESULT WINAPI h_SetFullscreenState(void *sc, BOOL fs, void *target) {
    if (fs && !g_borderless) {
        HRESULT r = o_SetFullscreenState(sc, fs, target);
        if (SUCCEEDED(r)) return r;
        hlog("video: tela cheia exclusiva falhou (0x%08lx); passando para janela sem borda", (unsigned long)r);
        g_borderless = 1;
        cover_monitor();
        return S_OK;
    }
    if (fs) { static int said; if (!said++) hlog("video: pedido de tela cheia exclusiva ignorado (janela sem borda)"); return S_OK; }
    return o_SetFullscreenState(sc, fs, target);
}
// The back buffer stays at the configured render size (1360x768 by default) and DXGI stretches it to
// the window. DXUT resizes it to the window's size on WM_SIZE, but the game keeps drawing a 1360x768
// picture in the corner of it (#10); keep ResizeBuffers pinned to the render size too.
typedef HRESULT (WINAPI *ResizeBuffers_t)(void *, UINT, UINT, UINT, DXGI_FORMAT, UINT);
static ResizeBuffers_t o_ResizeBuffers;
static HRESULT WINAPI h_ResizeBuffers(void *sc, UINT n, UINT w, UINT h, DXGI_FORMAT f, UINT fl) {
    if (!g_borderless && !g_custom_res) return o_ResizeBuffers(sc, n, w, h, f, fl);
    if (w != g_render.width || h != g_render.height) {
        static int said;
        if (said++ < 8)
            hlog("video: ResizeBuffers %ux%u -> %ux%u", w, h, g_render.width, g_render.height);
        w = g_render.width;
        h = g_render.height;
    }
    return o_ResizeBuffers(sc, n, w, h, f, fl);
}
static void hook_swapchain(void *sc) {
    void **vt = *(void ***)sc;
    if (vt[10] == (void *)h_SetFullscreenState) return;
    o_SetFullscreenState = (SetFullscreen_t)vt[10]; put_ptr(&vt[10], (void *)h_SetFullscreenState);
    o_ResizeBuffers = (ResizeBuffers_t)vt[13]; put_ptr(&vt[13], (void *)h_ResizeBuffers);
}
static void sc_apply_res(DXGI_SWAP_CHAIN_DESC *d) {
    if (!d) return;
    if (d->BufferDesc.Width != g_render.width || d->BufferDesc.Height != g_render.height) {
        static int said;
        if (said++ < 8)
            hlog("video: swap chain %ux%u -> %ux%u", d->BufferDesc.Width, d->BufferDesc.Height,
                 g_render.width, g_render.height);
        d->BufferDesc.Width = g_render.width;
        d->BufferDesc.Height = g_render.height;
    }
}
static void sc_windowed(DXGI_SWAP_CHAIN_DESC *d) {
    if (!d) return;
    if (d->OutputWindow) game_wnd = d->OutputWindow;
    sc_apply_res(d);
    if (!g_borderless) {
        hlog("video: swap chain %ux%u %s (tela cheia exclusiva; a placa de video ajusta ao monitor)",
             d->BufferDesc.Width, d->BufferDesc.Height, d->Windowed ? "janela" : "tela cheia");
        return;
    }
    hlog("video: swap chain %ux%u %s %u/%u Hz", d->BufferDesc.Width, d->BufferDesc.Height,
         d->Windowed ? "janela" : "tela cheia", d->BufferDesc.RefreshRate.Numerator, d->BufferDesc.RefreshRate.Denominator);
    if (!d->Windowed) {
        static int said;
        if (!said++) hlog("video: tela cheia sem trocar a resolucao do monitor (%ux%u esticado)",
                          d->BufferDesc.Width, d->BufferDesc.Height);
    }
    d->Windowed = TRUE;
    d->BufferDesc.RefreshRate.Numerator = 0; d->BufferDesc.RefreshRate.Denominator = 0;
    if (d->OutputWindow) game_wnd = d->OutputWindow;
}
static HRESULT WINAPI h_CreateSwapChain(void *fac, IUnknown *dev, DXGI_SWAP_CHAIN_DESC *d, void **out) {
    sc_windowed(d);
    HRESULT r = o_CreateSwapChain(fac, dev, d, out);
    if (FAILED(r) && !g_borderless && d && !d->Windowed) {
        hlog("video: swap chain em tela cheia exclusiva falhou (0x%08lx); passando para janela sem borda", (unsigned long)r);
        g_borderless = 1;
        sc_windowed(d);
        r = o_CreateSwapChain(fac, dev, d, out);
    }
    if (SUCCEEDED(r) && out && *out) { hook_swapchain(*out); cover_monitor(); }
    else hlog("video: CreateSwapChain falhou (0x%08lx)", (unsigned long)r);
    return r;
}
static void hook_factory(void *f, int v1) {
    void **vt = *(void ***)f;
    static int said; if (!said++) hlog("video: fabrica DXGI criada (%s)", v1 ? "DXGI 1.1" : "DXGI 1.0");
    if (vt[7] != (void *)h_EnumAdapters) { o_EnumAdapters = (EnumAdapters_t)vt[7]; put_ptr(&vt[7], (void *)h_EnumAdapters); }
    if (vt[10] != (void *)h_CreateSwapChain) { o_CreateSwapChain = (CreateSwapChain_t)vt[10]; put_ptr(&vt[10], (void *)h_CreateSwapChain); }
    if (v1 && vt[12] != (void *)h_EnumAdapters1) { o_EnumAdapters1 = (EnumAdapters_t)vt[12]; put_ptr(&vt[12], (void *)h_EnumAdapters1); }
}
static HRESULT WINAPI h_CreateDXGIFactory(REFIID iid, void **out) {
    HRESULT r = o_CreateDXGIFactory(iid, out);
    if (SUCCEEDED(r) && out && *out) hook_factory(*out, IsEqualGUID(iid, &IID_IDXGIFactory1));
    return r;
}
static HRESULT WINAPI h_CreateDXGIFactory1(REFIID iid, void **out) {
    HRESULT r = o_CreateDXGIFactory1(iid, out);
    if (SUCCEEDED(r) && out && *out) hook_factory(*out, 1);
    return r;
}
static HRESULT WINAPI h_D3D10CreateDeviceAndSwapChain(void *a, UINT t, HMODULE sw, UINT fl, UINT sdk,
                                                      DXGI_SWAP_CHAIN_DESC *d, void **sc, void **dev) {
    sc_windowed(d);
    HRESULT r = o_D3D10CreateDeviceAndSwapChain(a, t, sw, fl, sdk, d, sc, dev);
    if (FAILED(r) && !g_borderless && d && !d->Windowed) {
        g_borderless = 1; sc_windowed(d);
        r = o_D3D10CreateDeviceAndSwapChain(a, t, sw, fl, sdk, d, sc, dev);
    }
    if (SUCCEEDED(r) && sc && *sc) { hook_swapchain(*sc); cover_monitor(); }
    return r;
}
static HRESULT WINAPI h_D3D10CreateDeviceAndSwapChain1(void *a, UINT t, HMODULE sw, UINT fl, UINT lvl, UINT sdk,
                                                       DXGI_SWAP_CHAIN_DESC *d, void **sc, void **dev) {
    sc_windowed(d);
    HRESULT r = o_D3D10CreateDeviceAndSwapChain1(a, t, sw, fl, lvl, sdk, d, sc, dev);
    if (FAILED(r) && !g_borderless && d && !d->Windowed) {
        g_borderless = 1; sc_windowed(d);
        r = o_D3D10CreateDeviceAndSwapChain1(a, t, sw, fl, lvl, sdk, d, sc, dev);
    }
    if (SUCCEEDED(r) && sc && *sc) { hook_swapchain(*sc); cover_monitor(); }
    return r;
}

// Diagnostico (#1): o que o Direct3D 10 responde na enumeracao do DXUT, e as placas e monitores.
typedef HRESULT (WINAPI *D3D10Dev_t)(void *, UINT, HMODULE, UINT, UINT, void **);
typedef HRESULT (WINAPI *D3D10Dev1_t)(void *, UINT, HMODULE, UINT, UINT, UINT, void **);
static D3D10Dev_t o_D3D10CreateDevice;
static D3D10Dev1_t o_D3D10CreateDevice1;
// No Direct3D 10 graphics driver (a virtual machine, Remote Desktop, Windows' basic display driver):
// the hardware device can't be made and DXUT says "Could not find any compatible Direct3D devices".
// Then the device is made with WARP, Windows' software renderer (slow, but the game starts).
#define DRV_HARDWARE 0
#define DRV_WARP 5
static int warp_used;
static void warp_note(HRESULT r) {
    if (!warp_used++) hlog("video: placa de video sem Direct3D 10 (0x%08lx); usando WARP, o renderizador de software "
                           "do Windows (lento). Instale o driver da placa de video.", (unsigned long)r);
}
static HRESULT WINAPI h_D3D10CreateDevice(void *a, UINT t, HMODULE sw, UINT fl, UINT sdk, void **dev) {
    HRESULT r = o_D3D10CreateDevice(a, t, sw, fl, sdk, dev);
    static int n; if (n++ < 12) hlog("video: D3D10CreateDevice(tipo %u, flags %x) = 0x%08lx", t, fl, (unsigned long)r);
    if (FAILED(r) && t == DRV_HARDWARE && cfg_int("Video", "WarpFallback", 1)) {
        HRESULT w = o_D3D10CreateDevice(NULL, DRV_WARP, NULL, fl, sdk, dev);
        if (SUCCEEDED(w)) { warp_note(r); return w; }
    }
    return r;
}
static HRESULT WINAPI h_D3D10CreateDevice1(void *a, UINT t, HMODULE sw, UINT fl, UINT lvl, UINT sdk, void **dev) {
    HRESULT r = o_D3D10CreateDevice1(a, t, sw, fl, lvl, sdk, dev);
    static int n; if (n++ < 12) hlog("video: D3D10CreateDevice1(tipo %u, nivel %x) = 0x%08lx", t, lvl, (unsigned long)r);
    if (FAILED(r) && t == DRV_HARDWARE && cfg_int("Video", "WarpFallback", 1)) {
        HRESULT w = o_D3D10CreateDevice1(NULL, DRV_WARP, NULL, fl, lvl, sdk, dev);
        if (SUCCEEDED(w)) { warp_note(r); return w; }
    }
    return r;
}
static int (WINAPI *o_MessageBoxW)(HWND, LPCWSTR, LPCWSTR, UINT);
static int WINAPI h_MessageBoxW(HWND w, LPCWSTR text, LPCWSTR cap, UINT fl) {
    hlog("mensagem do jogo: %ls", text ? text : L"");
    return o_MessageBoxW(w, text, cap, fl);
}

static FARPROC (WINAPI *o_GetProcAddress)(HMODULE, LPCSTR);
static FARPROC WINAPI h_GetProcAddress(HMODULE m, LPCSTR name) {
    FARPROC p = o_GetProcAddress(m, name);
    if (!p || !HIWORD(name)) return p;
#define WRAP(fn, T) if (!strcmp(name, #fn)) { if (!o_##fn) o_##fn = (T)p; if ((T)p == o_##fn) return (FARPROC)h_##fn; }
    WRAP(CreateDXGIFactory, CreateFactory_t)
    WRAP(CreateDXGIFactory1, CreateFactory_t)
    WRAP(D3D10CreateDeviceAndSwapChain, D3D10DevSwap_t)
    WRAP(D3D10CreateDeviceAndSwapChain1, D3D10DevSwap1_t)
    WRAP(D3D10CreateDevice, D3D10Dev_t)
    WRAP(D3D10CreateDevice1, D3D10Dev1_t)
#undef WRAP
    return p;
}

// The borderless window keeps covering the monitor when the game moves or resizes its window.
static BOOL (WINAPI *o_SetWindowPos)(HWND, HWND, int, int, int, int, UINT);
static BOOL WINAPI h_SetWindowPos(HWND w, HWND after, int x, int y, int cx, int cy, UINT fl) {
    if (g_borderless && w && w == game_wnd && !(fl & SWP_NOSIZE)) {
        MONITORINFO mi = { sizeof mi };
        if (GetMonitorInfoA(MonitorFromWindow(w, MONITOR_DEFAULTTOPRIMARY), &mi)) {
            x = mi.rcMonitor.left; y = mi.rcMonitor.top;
            cx = mi.rcMonitor.right - mi.rcMonitor.left; cy = mi.rcMonitor.bottom - mi.rcMonitor.top;
            fl &= ~SWP_NOMOVE;
        }
    }
    return o_SetWindowPos(w, after, x, y, cx, cy, fl);
}

static HRESULT WINAPI h_Direct3DCreate9Ex(UINT sdk, IDirect3D9Ex **out) {
    HRESULT r = o_Direct3DCreate9Ex(sdk, out);
    if (FAILED(r) || !out || !*out) return r;
    void **vt = *(void ***)*out;
    if (vt[6] != (void *)h_ModeCount) {
        o_ModeCount = (ModeCount_t)vt[6];       put_ptr(&vt[6], (void *)h_ModeCount);
        o_EnumModes = (EnumModes_t)vt[7];       put_ptr(&vt[7], (void *)h_EnumModes);
        o_CreateDevice = (CreateDev_t)vt[16];   put_ptr(&vt[16], (void *)h_CreateDevice);
        o_ModeCountEx = (ModeCountEx_t)vt[17];  put_ptr(&vt[17], (void *)h_ModeCountEx);
        o_EnumModesEx = (EnumModesEx_t)vt[18];  put_ptr(&vt[18], (void *)h_EnumModesEx);
        o_CreateDeviceEx = (CreateDevEx_t)vt[20]; put_ptr(&vt[20], (void *)h_CreateDeviceEx);
    }
    return r;
}

static int running_on_wine(void) {
    HMODULE nt = GetModuleHandleA("ntdll.dll");
    return nt && GetProcAddress(nt, "wine_get_version");
}

void video_hooks(HMODULE exe) {
    iat_hook_quiet(exe, "USER32.dll", "MessageBoxW", (void *)h_MessageBoxW, (void **)&o_MessageBoxW);
    char res_txt[64];
    GetPrivateProfileStringA("Video", "CustomResolution", "1360x768", res_txt, sizeof res_txt, g_ini);
    int pr = video_res_parse(res_txt, &g_render);
    g_custom_res = !video_res_is_cabinet(&g_render);
    if (pr < 0)
        hlog("video: CustomResolution \"%s\" invalida; usando %ux%u", res_txt, g_render.width, g_render.height);
    else if (g_custom_res)
        hlog("video: CustomResolution %ux%u (experimental; a cena/UI/agua do jogo ainda pode usar 1360x768)",
             g_render.width, g_render.height);
    char b[16];
    GetPrivateProfileStringA("Video", "Borderless", "auto", b, sizeof b, g_ini);
    int is_auto = !(b[0] >= '0' && b[0] <= '9');
    int wine = running_on_wine();
    if (is_auto && wine && !g_custom_res) return;   // Wine / gamescope handle the mode
    // Under Wine's automatic mode only hook the custom resolution; Wine/gamescope still own the window.
    g_borderless = (is_auto && wine) ? 0 : (is_auto || atoi(b) != 0);
    // DPI aware: on a scaled monitor (4K at 200%...) Windows would otherwise draw the game at a
    // fraction of the screen (#10)
    {   HMODULE u = GetModuleHandleA("user32.dll");
        BOOL (WINAPI *ctx)(HANDLE) = u ? (void *)GetProcAddress(u, "SetProcessDpiAwarenessContext") : NULL;
        BOOL (WINAPI *old)(void) = u ? (void *)GetProcAddress(u, "SetProcessDPIAware") : NULL;
        if (!(ctx && (ctx((HANDLE)-4) || ctx((HANDLE)-3))) && old) old();
    }
    int d9 = iat_hook_quiet(exe, "d3d9.dll", "Direct3DCreate9Ex", (void *)h_Direct3DCreate9Ex, (void **)&o_Direct3DCreate9Ex);
    // Direct3D 10: through GetProcAddress (DXUT) and, if the exe imports them, directly
    int gp = iat_hook_quiet(exe, "KERNEL32.dll", "GetProcAddress", (void *)h_GetProcAddress, (void **)&o_GetProcAddress);
    iat_hook_quiet(exe, "dxgi.dll", "CreateDXGIFactory", (void *)h_CreateDXGIFactory, (void **)&o_CreateDXGIFactory);
    iat_hook_quiet(exe, "dxgi.dll", "CreateDXGIFactory1", (void *)h_CreateDXGIFactory1, (void **)&o_CreateDXGIFactory1);
    iat_hook_quiet(exe, "d3d10.dll", "D3D10CreateDeviceAndSwapChain", (void *)h_D3D10CreateDeviceAndSwapChain,
                   (void **)&o_D3D10CreateDeviceAndSwapChain);
    iat_hook_quiet(exe, "d3d10_1.dll", "D3D10CreateDeviceAndSwapChain1", (void *)h_D3D10CreateDeviceAndSwapChain1,
                   (void **)&o_D3D10CreateDeviceAndSwapChain1);
    iat_hook_quiet(exe, "USER32.dll", "SetWindowPos", (void *)h_SetWindowPos, (void **)&o_SetWindowPos);
    hlog("video: modo %ux%u garantido, %s (Direct3D 9 %s, Direct3D 10 %s)",
         g_render.width, g_render.height,
         g_borderless ? "tela cheia em janela sem borda" :
             (is_auto && wine ? "Wine (resolucao personalizada)" : "tela cheia exclusiva"),
         d9 ? "sim" : "nao importado", gp ? "sim" : "GetProcAddress nao importado");
}
