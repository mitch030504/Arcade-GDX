// DirectInput: the game doesn't see the controllers the loader already reads (issue #4).
#include "hook.h"
#include "dinput_vtbl.h"
#include "ffb_logic.h"
#define COBJMACROS
#include <dinput.h>
#include <string.h>
#include <stdlib.h>
#include <ctype.h>

// ---------------------------------------------------------------- DirectInput: no game controllers
// The game also reads controllers through DirectInput, with leftover PC bindings (X confirms...),
// which collide with the controls the loader sends over JVS (issue #4). [General]
// HideControllersFromDirectInput:
//   1 (default): only the controllers the loader reads itself are hidden: XInput pads (Xbox and
//      compatible) and PlayStation controllers. Other pads, wheels and joysticks stay visible to the
//      game, as before 1.0.10: 1.0.10 to 1.0.13 hid them all, and controllers that only worked through
//      the game's own DirectInput stopped answering.
//   2: every controller is hidden (1.0.10 to 1.0.13).   0: nothing is hidden.
// Under Wine, 1 behaves like 2 (Wine's device names don't tell XInput pads apart).
static int hide_mode;
static DWORD xin_ids[16]; static int n_xin;     // MAKELONG(VID, PID) of the XInput devices
// FFB: while enabled, wheels are never hidden from the game - it must create its
// own (exclusive) wheel device, which ffb.c then borrows for effects.
static int ffb_keep_wheel;
static IDirectInputDevice8W * volatile g_game_dev;
static int g_game_dev_score;

static void find_xinput_devices(void) {
    UINT n = 0;
    if (GetRawInputDeviceList(NULL, &n, sizeof(RAWINPUTDEVICELIST)) != 0 || !n) return;
    RAWINPUTDEVICELIST *l = calloc(n, sizeof *l);
    if (!l) return;
    n = GetRawInputDeviceList(l, &n, sizeof *l);
    for (UINT i = 0; i < n && i < 256 && n_xin < 16; i++) {
        if (l[i].dwType != RIM_TYPEHID) continue;
        char name[512]; UINT sz = sizeof name;
        if (GetRawInputDeviceInfoA(l[i].hDevice, RIDI_DEVICENAME, name, &sz) == (UINT)-1) continue;
        for (char *c = name; *c; c++) *c = (char)toupper((unsigned char)*c);
        if (!strstr(name, "IG_")) continue;              // XInput devices carry "IG_" in their path
        char *v = strstr(name, "VID_"), *p = strstr(name, "PID_");
        if (!v || !p) continue;
        DWORD id = MAKELONG(strtoul(v + 4, NULL, 16), strtoul(p + 4, NULL, 16));
        int dup = 0;
        for (int k = 0; k < n_xin; k++) if (xin_ids[k] == id) dup = 1;
        if (!dup) xin_ids[n_xin++] = id;
    }
    free(l);
}

static int loader_reads(const void *inst) {
    if (hide_mode == 2) return 1;
    DWORD prod = *(const DWORD *)((const uint8_t *)inst + 20);   // guidProduct.Data1 = MAKELONG(VID, PID)
    if (LOWORD(prod) == 0x054C || LOWORD(prod) == 0x045E) return 1;   // Sony, Microsoft
    for (int k = 0; k < n_xin; k++) if (xin_ids[k] == prod) return 1;
    return 0;
}
typedef BOOL (CALLBACK *DIEnumCb)(const void *inst, void *ref);
typedef HRESULT (WINAPI *EnumDev_t)(void *self, DWORD type, DIEnumCb cb, void *ref, DWORD flags);
static EnumDev_t o_EnumDevA, o_EnumDevW;
static HRESULT (WINAPI *o_DirectInput8Create)(HINSTANCE, DWORD, REFIID, void **, IUnknown *);
typedef struct { DIEnumCb cb; void *ref; } enum_ctx;

static BOOL CALLBACK filter_cb(const void *inst, void *ref) {
    enum_ctx *c = ref;
    DWORD t = *(const DWORD *)((const uint8_t *)inst + 36) & 0xff;   // DIDEVICEINSTANCE.dwDevType
    DWORD prod = *(const DWORD *)((const uint8_t *)inst + 20);
    int subtype = t;   /* low byte of dwDevType: 0x16 driving, 0x17 flight */
    int wheel = ffb_keep_wheel && ffb_device_tier(subtype, LOWORD(prod), NULL) == FFB_DEV_WHEEL;
    if (t >= 0x14 && t <= 0x18 && !wheel && loader_reads(inst)) {     // joystick, gamepad, wheel, flight, 1st person
        static int said;
        if (said++ < 8) hlog("DirectInput: controle %08lx escondido do jogo (o loader le e envia pela JVS)",
                             (unsigned long)*(const DWORD *)((const uint8_t *)inst + 20));
        return TRUE;
    }
    return c->cb(inst, c->ref);
}
static HRESULT enum_dev(EnumDev_t o, void *self, DWORD type, DIEnumCb cb, void *ref, DWORD flags) {
    if (hide_mode == 2 && !ffb_keep_wheel && (type == 4 || (type >= 0x14 && type <= 0x18))) return S_OK;   // DI8DEVCLASS_GAMECTRL / controller types
    enum_ctx c = { cb, ref };
    return o(self, type, filter_cb, &c, flags);
}
static HRESULT WINAPI h_EnumDevA(void *s, DWORD t, DIEnumCb cb, void *r, DWORD f) { return enum_dev(o_EnumDevA, s, t, cb, r, f); }
static HRESULT WINAPI h_EnumDevW(void *s, DWORD t, DIEnumCb cb, void *r, DWORD f) { return enum_dev(o_EnumDevW, s, t, cb, r, f); }

typedef HRESULT (WINAPI *CreateDev_t)(IDirectInput8W *, REFGUID,
                                      IDirectInputDevice8W **, IUnknown *);
static CreateDev_t o_CreateDevice;
static CRITICAL_SECTION g_dev_cs;
static INIT_ONCE g_dev_once = INIT_ONCE_STATIC_INIT;
static BOOL CALLBACK dev_cs_init(PINIT_ONCE o, PVOID p, PVOID *c) { (void)o; (void)p; (void)c; InitializeCriticalSection(&g_dev_cs); return TRUE; }
static void dev_lock(void) { InitOnceExecuteOnce(&g_dev_once, dev_cs_init, NULL, NULL); EnterCriticalSection(&g_dev_cs); }
static void dev_unlock(void) { LeaveCriticalSection(&g_dev_cs); }

// The game creates its wheel device exclusively; a second device from the
// loader can never acquire it. Keep the game's own device instead, and never
// let a later gamepad/joystick replace a wheel.
static HRESULT WINAPI h_CreateDevice(IDirectInput8W *self, REFGUID guid,
                                    IDirectInputDevice8W **out, IUnknown *outer) {
    HRESULT hr = o_CreateDevice(self, guid, out, outer);
    if (SUCCEEDED(hr) && out && *out) {
        DIDEVCAPS caps;
        caps.dwSize = sizeof caps;
        if (SUCCEEDED(IDirectInputDevice8_GetCapabilities(*out, &caps)) &&
            (caps.dwFlags & DIDC_FORCEFEEDBACK)) {
            DIDEVICEINSTANCEW inst;
            IDirectInputDevice8W *old;
            int score = 0, old_score, stored = 0;

            memset(&inst, 0, sizeof inst);
            inst.dwSize = sizeof inst;
            if (SUCCEEDED(IDirectInputDevice8_GetDeviceInfo(*out, &inst))) {
                char name[128] = "";
                WideCharToMultiByte(CP_ACP, 0, inst.tszProductName, -1, name, sizeof name, NULL, NULL);
                score = ffb_device_score(1, (int)(inst.dwDevType & 0xFF),
                                         (unsigned)inst.guidProduct.Data1, name);
                hlog("dinput: candidato FFB \"%s\" tipo %02lx vid %04x score %d",
                     name, (unsigned long)(inst.dwDevType & 0xFF),
                     (unsigned)(inst.guidProduct.Data1 & 0xFFFF), score);
            }
            dev_lock();
            old = g_game_dev;
            old_score = g_game_dev_score;
            if (!old || score > old_score) {
                IDirectInputDevice8_AddRef(*out);
                g_game_dev = *out;
                g_game_dev_score = score;
                stored = 1;
            }
            dev_unlock();
            if (stored) {
                hlog("dinput: volante do jogo capturado %p (FFB, score %d)", *out, score);
                if (old) IDirectInputDevice8_Release(old);
            } else {
                hlog("dinput: dispositivo FFB ignorado (score %d <= %d do capturado)", score, old_score);
            }
        }
    }
    return hr;
}

/* Returns an AddRef'd device (or NULL); the FFB code must Release it. */
void *dinput_game_device(void) {
    void *out = NULL;
    dev_lock();
    if (g_game_dev) { IDirectInputDevice8_AddRef(g_game_dev); out = g_game_dev; }
    dev_unlock();
    return out;
}

// IDirectInput8A/W have 11 methods; the two the hook owns are CreateDevice (3)
// and EnumDevices (4).
#define DI8_VTBL_LEN 11
#define DI8_VTBL_CREATE_DEVICE 3
#define DI8_VTBL_ENUM_DEVICES 4

static HRESULT WINAPI h_DirectInput8Create(HINSTANCE h, DWORD ver, REFIID iid, void **out, IUnknown *outer) {
    HRESULT r = o_DirectInput8Create(h, ver, iid, out, outer);
    if (SUCCEEDED(r) && out && *out) {
        static const GUID W = { 0xBF798031, 0x483A, 0x4DA2, { 0xAA, 0x99, 0x5D, 0x64, 0xED, 0x36, 0x97, 0x00 } };
        int wide = iid && !memcmp(iid, &W, sizeof W);
        void **vt = *(void ***)*out;
        EnumDev_t *o = wide ? &o_EnumDevW : &o_EnumDevA;
        void *h2 = wide ? (void *)h_EnumDevW : (void *)h_EnumDevA;
        // Clone the vtable instead of patching the shared one: DirectInput's
        // vtable is static, so an in-place patch also hits winmm's internal
        // DirectInput instance (winmm's joystick layer is built on it) and the
        // game process then sees no winmm joystick at all.
        if (hide_mode || (wide && ffb_keep_wheel)) {
            void **mine = dinput_vtbl_clone((void *const *)vt, DI8_VTBL_LEN, DI8_VTBL_ENUM_DEVICES,
                                            hide_mode ? h2 : (void *)vt[DI8_VTBL_ENUM_DEVICES]);
            if (!mine) {
                hlog("DirectInput: sem memoria para a tabela por instancia");
                return r;
            }
            if (hide_mode && !*o) *o = (EnumDev_t)vt[DI8_VTBL_ENUM_DEVICES];
            if (wide && ffb_keep_wheel) {
                if (!o_CreateDevice) o_CreateDevice = (CreateDev_t)vt[DI8_VTBL_CREATE_DEVICE];
                mine[DI8_VTBL_CREATE_DEVICE] = (void *)h_CreateDevice;
            }
            *(void ***)*out = mine;
            if (hide_mode)
                hlog("DirectInput: %s", hide_mode == 2 ? "todos os controles escondidos do jogo"
                                         : "controles XInput e PlayStation escondidos do jogo; os outros ficam visiveis");
            if (wide && ffb_keep_wheel) hlog("DirectInput: CreateDevice interceptado (volante do FFB)");
        }
    }
    return r;
}

void dinput_hooks(HMODULE exe) {
    hide_mode = cfg_int("General", "HideControllersFromDirectInput", 1);
    ffb_keep_wheel = cfg_int("Force", "Enabled", 1);
    if (!hide_mode && !ffb_keep_wheel) return;
    HMODULE nt = GetModuleHandleA("ntdll.dll");
    if (hide_mode == 1 && nt && GetProcAddress(nt, "wine_get_version")) hide_mode = 2;
    if (hide_mode == 1) find_xinput_devices();
    iat_hook(exe, "DINPUT8.dll", "DirectInput8Create", (void *)h_DirectInput8Create, (void **)&o_DirectInput8Create);
}
