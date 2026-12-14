// Force feedback for a PC wheel, driven by the cabinet STR board frame.
//
// The game creates no DirectInput force effects: the force goes out as the
// 10-byte COM1 frame FF FF <pos lo> <pos hi6> <vib> 00 <force> 00 <aux> 00
// (hook.c parses it and calls ffb_update). This file turns that frame into
// DirectInput effects on the first force-feedback wheel it finds.
//
// The mapping below is a documented choice, not a decoded cabinet unit: the
// real torque units, gain and update rate are unknown. Every value is
// clipped, never wrapped; effects stop on focus loss and re-acquire on the
// next foreground frame; nothing is cached unless the driver accepted it.
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include "hook.h"
#include <dinput.h>

static CRITICAL_SECTION g_cs;
static INIT_ONCE g_once = INIT_ONCE_STATIC_INIT;
static IDirectInput8A *g_di;
static IDirectInputDevice8A *g_dev;
static IDirectInputEffect *g_eff_const, *g_eff_spring, *g_eff_rumble;
static DWORD g_axis = DIJOFS_X;
static int g_state;                 // 0 = not tried, 1 = ready, -1 = retry later
static DWORD g_retry_at;
static int g_enabled = -1, g_gain;
static DWORD g_last_ms;
static int g_const_val = -100000, g_rumble_val = -100000, g_spring_coef = -100000, g_spring_offset = -100000;
static int g_const_run, g_rumble_run, g_spring_run;
static int g_logged_frames;

static int clamp(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

static BOOL CALLBACK cs_init(PINIT_ONCE once, PVOID param, PVOID *ctx) {
    (void)once; (void)param; (void)ctx;
    InitializeCriticalSection(&g_cs);
    return TRUE;
}
static void lock(void) { InitOnceExecuteOnce(&g_once, cs_init, NULL, NULL); EnterCriticalSection(&g_cs); }
static void unlock(void) { LeaveCriticalSection(&g_cs); }

static BOOL CALLBACK enum_dev(LPCDIDEVICEINSTANCEA inst, LPVOID ref) {
    (void)ref;
    if (g_dev) return DIENUM_STOP;
    IDirectInputDevice8A *d = NULL;
    if (FAILED(IDirectInput8_CreateDevice(g_di, &inst->guidInstance, &d, NULL))) return DIENUM_CONTINUE;
    g_dev = d;
    hlog("FFB: dispositivo %s", inst->tszProductName);
    return DIENUM_STOP;
}

typedef struct { DWORD ofs; int found; } axisfind;
static BOOL CALLBACK enum_axis(LPCDIDEVICEOBJECTINSTANCEA obj, LPVOID ref) {
    axisfind *f = ref;
    if (IsEqualGUID(&obj->guidType, &GUID_XAxis)) { f->ofs = obj->dwOfs; f->found = 1; return DIENUM_STOP; }
    return DIENUM_CONTINUE;
}

static IDirectInputEffect *make_effect(const GUID *type, void *params, DWORD psize) {
    DWORD axes[1] = { g_axis };
    LONG dir[1] = { 0 };
    DIEFFECT e;
    memset(&e, 0, sizeof e);
    e.dwSize = sizeof e;
    e.dwFlags = DIEFF_CARTESIAN | DIEFF_OBJECTOFFSETS;
    e.dwDuration = INFINITE;
    e.dwGain = DI_FFNOMINALMAX;
    e.dwTriggerButton = DIEB_NOTRIGGER;
    e.cAxes = 1; e.rgdwAxes = axes; e.rglDirection = dir;
    e.cbTypeSpecificParams = psize; e.lpvTypeSpecificParams = params;
    IDirectInputEffect *eff = NULL;
    if (FAILED(IDirectInputDevice8_CreateEffect(g_dev, type, &e, &eff, NULL))) return NULL;
    return eff;
}

static void eff_params(IDirectInputEffect *eff, void *params, DWORD psize) {
    DIEFFECT e;
    memset(&e, 0, sizeof e);
    e.dwSize = sizeof e;
    e.cbTypeSpecificParams = psize;
    e.lpvTypeSpecificParams = params;
    IDirectInputEffect_SetParameters(eff, &e, DIEP_TYPESPECIFICPARAMS);
}

static void ffb_teardown(void) {
    if (g_eff_const) { IDirectInputEffect_Stop(g_eff_const); IDirectInputEffect_Release(g_eff_const); g_eff_const = NULL; }
    if (g_eff_spring) { IDirectInputEffect_Stop(g_eff_spring); IDirectInputEffect_Release(g_eff_spring); g_eff_spring = NULL; }
    if (g_eff_rumble) { IDirectInputEffect_Stop(g_eff_rumble); IDirectInputEffect_Release(g_eff_rumble); g_eff_rumble = NULL; }
    if (g_dev) { IDirectInputDevice8_Unacquire(g_dev); IDirectInputDevice8_Release(g_dev); g_dev = NULL; }
    if (g_di) { IDirectInput8_Release(g_di); g_di = NULL; }
    g_const_run = g_spring_run = g_rumble_run = 0;
    g_const_val = g_rumble_val = g_spring_coef = g_spring_offset = -100000;
}

static int ffb_init(void) {
    if (FAILED(DirectInput8Create(GetModuleHandleA(NULL), DIRECTINPUT_VERSION, &IID_IDirectInput8A, (void **)&g_di, NULL))) {
        hlog("FFB: DirectInput8Create falhou");
        return 0;
    }
    IDirectInput8_EnumDevices(g_di, DI8DEVCLASS_GAMECTRL, enum_dev, NULL, DIEDFL_ATTACHEDONLY | DIEDFL_FORCEFEEDBACK);
    if (!g_dev) { hlog("FFB: nenhum volante com force feedback encontrado"); ffb_teardown(); return 0; }
    if (FAILED(IDirectInputDevice8_SetDataFormat(g_dev, &c_dfDIJoystick2))) {
        hlog("FFB: SetDataFormat falhou"); ffb_teardown(); return 0;
    }
    HWND w = GetActiveWindow();
    if (!w) w = GetForegroundWindow();
    HRESULT hr = IDirectInputDevice8_SetCooperativeLevel(g_dev, w, DISCL_FOREGROUND | DISCL_EXCLUSIVE);
    if (FAILED(hr)) {
        hlog("FFB: SetCooperativeLevel exclusivo falhou (%08lx); volante ocupado por outro app?", (unsigned long)hr);
        ffb_teardown(); return 0;
    }
    axisfind f = { DIJOFS_X, 0 };
    IDirectInputDevice8_EnumObjects(g_dev, enum_axis, &f, DIDFT_ABSAXIS);
    if (f.found) g_axis = f.ofs;
    DIPROPRANGE pr;
    memset(&pr, 0, sizeof pr);
    pr.diph.dwSize = sizeof pr; pr.diph.dwHeaderSize = sizeof(DIPROPHEADER);
    pr.diph.dwObj = g_axis; pr.diph.dwHow = DIPH_BYOFFSET;
    pr.lMin = -32767; pr.lMax = 32767;
    if (FAILED(IDirectInputDevice8_SetProperty(g_dev, DIPROP_RANGE, &pr.diph))) {
        hlog("FFB: SetProperty(DIPROP_RANGE) falhou"); ffb_teardown(); return 0;
    }
    DIPROPDWORD ac;
    memset(&ac, 0, sizeof ac);
    ac.diph.dwSize = sizeof ac; ac.diph.dwHeaderSize = sizeof(DIPROPHEADER);
    ac.diph.dwObj = 0; ac.diph.dwHow = DIPH_DEVICE; ac.dwData = 0;
    IDirectInputDevice8_SetProperty(g_dev, DIPROP_AUTOCENTER, &ac.diph);   // a mola e nossa
    hr = IDirectInputDevice8_Acquire(g_dev);
    if (FAILED(hr) && hr != S_FALSE) {
        hlog("FFB: Acquire falhou (%08lx)", (unsigned long)hr);
        ffb_teardown(); return 0;
    }
    DICONSTANTFORCE cf = { 0 };
    DICONDITION cd = { 0 };
    DIPERIODIC pe = { 0, 0, 0, 50000 };
    g_eff_const = make_effect(&GUID_ConstantForce, &cf, sizeof cf);
    g_eff_spring = make_effect(&GUID_Spring, &cd, sizeof cd);
    g_eff_rumble = make_effect(&GUID_Sine, &pe, sizeof pe);
    if (!g_eff_const && !g_eff_spring) { hlog("FFB: CreateEffect falhou"); ffb_teardown(); return 0; }
    hlog("FFB: pronto (constante %d, mola %d, rumble %d), ganho %d%%",
         g_eff_const != NULL, g_eff_spring != NULL, g_eff_rumble != NULL, g_gain);
    return 1;
}

void ffb_stop(void) {
    lock();
    if (g_eff_const) { IDirectInputEffect_Stop(g_eff_const); }
    if (g_eff_spring) { IDirectInputEffect_Stop(g_eff_spring); }
    if (g_eff_rumble) { IDirectInputEffect_Stop(g_eff_rumble); }
    g_const_run = g_spring_run = g_rumble_run = 0;
    g_const_val = g_rumble_val = g_spring_coef = g_spring_offset = -100000;
    if (g_dev) IDirectInputDevice8_Unacquire(g_dev);
    unlock();
}

// pos 0..1023 (512 = centre), vib/force 0..127, aux signed.
void ffb_update(int pos, int vib, int force, int aux) {
    lock();
    if (g_enabled < 0) {
        g_enabled = cfg_int("Force", "Enabled", 1);
        g_gain = clamp(cfg_int("Force", "Gain", 70), 0, 100);
    }
    if (!g_enabled) { unlock(); return; }
    DWORD now = GetTickCount();
    if (now - g_last_ms < 8) { unlock(); return; }     // ~125 Hz max
    g_last_ms = now;
    if (g_state != 1) {
        if (g_state < 0 && (int)(now - g_retry_at) < 0) { unlock(); return; }
        g_state = ffb_init() ? 1 : -1;
        g_retry_at = now + 3000;
        if (g_state != 1) { unlock(); return; }
    }
    HWND fg = GetForegroundWindow();
    DWORD pid = 0;
    if (fg) GetWindowThreadProcessId(fg, &pid);
    if (!fg || pid != GetCurrentProcessId()) {
        if (g_const_run || g_spring_run || g_rumble_run) {
            if (g_eff_const) IDirectInputEffect_Stop(g_eff_const);
            if (g_eff_spring) IDirectInputEffect_Stop(g_eff_spring);
            if (g_eff_rumble) IDirectInputEffect_Stop(g_eff_rumble);
            g_const_run = g_spring_run = g_rumble_run = 0;
            IDirectInputDevice8_Unacquire(g_dev);
        }
        unlock();
        return;
    }
    HRESULT hr = IDirectInputDevice8_Acquire(g_dev);
    if (FAILED(hr) && hr != S_FALSE) { unlock(); return; }

    pos = clamp(pos, 0, 1023);
    int side = pos >= 512 ? 1 : -1;
    long long constant = (long long)side * clamp(force, 0, 127) * 7000 / 127 + (long long)aux * 1500 / 127;
    long long spring = (long long)(pos > 512 ? pos - 512 : 512 - pos) * 5000 / 512;
    long long rumble = (long long)clamp(vib, 0, 127) * 7000 / 127;
    constant = clamp((int)(constant * g_gain / 100), -10000, 10000);
    spring = clamp((int)(spring * g_gain / 100), 0, 10000);
    rumble = clamp((int)(rumble * g_gain / 100), 0, 10000);
    int cval = (int)constant;
    int sval = (int)spring;
    int rval = (int)rumble;
    int soff = clamp((pos - 512) * 32767 / 512, -32767, 32767);

    if (g_logged_frames < 10) { g_logged_frames++; hlog("FFB: pos %d vib %d force %d aux %d -> const %d spring %d rumble %d", pos, vib, force, aux, cval, sval, rval); }

    if (g_eff_const && cval != g_const_val) {
        DICONSTANTFORCE cf = { cval };
        eff_params(g_eff_const, &cf, sizeof cf);
        g_const_val = cval;
    }
    if (g_eff_const) {
        if (cval && !g_const_run) { if (SUCCEEDED(IDirectInputEffect_Start(g_eff_const, 1, 0))) g_const_run = 1; }
        else if (!cval && g_const_run) { IDirectInputEffect_Stop(g_eff_const); g_const_run = 0; }
    }
    if (g_eff_spring && (sval != g_spring_coef || soff != g_spring_offset)) {
        DICONDITION cd = { soff, sval, sval, 10000, 10000, 0 };
        eff_params(g_eff_spring, &cd, sizeof cd);
        g_spring_coef = sval;
        g_spring_offset = soff;
    }
    if (g_eff_spring && !g_spring_run) { if (SUCCEEDED(IDirectInputEffect_Start(g_eff_spring, 1, 0))) g_spring_run = 1; }
    if (g_eff_rumble && rval != g_rumble_val) {
        DIPERIODIC pe = { rval, 0, 0, 50000 };
        eff_params(g_eff_rumble, &pe, sizeof pe);
        g_rumble_val = rval;
    }
    if (g_eff_rumble) {
        if (rval && !g_rumble_run) { if (SUCCEEDED(IDirectInputEffect_Start(g_eff_rumble, 1, 0))) g_rumble_run = 1; }
        else if (!rval && g_rumble_run) { IDirectInputEffect_Stop(g_eff_rumble); g_rumble_run = 0; }
    }
    unlock();
}
