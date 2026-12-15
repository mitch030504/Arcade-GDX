// Force feedback for a PC wheel, driven by the cabinet STR board frame.
//
// The game creates no DirectInput force effects: the force goes out as the
// 10-byte COM1 frame FF FF <pos lo> <pos hi6> <vib> 00 <force> 00 <aux> 00
// (hook.c parses it and calls ffb_update). This file turns that frame into
// DirectInput effects on the first force-feedback wheel it finds.
//
// The mapping lives in ffb_map.c and is a documented choice, not a decoded
// cabinet unit: the real torque units, gain and update rate are unknown.
// Every value is clipped, never wrapped; the idle 511 dead band keeps the spring
// stopped; effects stop on focus loss or a >500 ms frame gap and re-acquire on
// the next foreground frame; nothing is cached unless the driver accepted it.
// "vibration" uses GUID_Sine at 20 Hz: DirectInput has no FF_RUMBLE effect.
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include "hook.h"
#include "ffb_map.h"
#include <dinput.h>

static CRITICAL_SECTION g_cs;
static INIT_ONCE g_once = INIT_ONCE_STATIC_INIT;
static IDirectInput8A *g_di;
static IDirectInputDevice8A *g_dev;
static IDirectInputEffect *g_eff_const, *g_eff_spring, *g_eff_rumble;
static DWORD g_axis = DIJOFS_X;
static int g_state;                 // 0 = not tried, 1 = ready, -1 = retry later
static DWORD g_retry_at;
static int g_enabled = -1, g_gain, g_trace;
static DWORD g_last_frame_ms;
static int g_watch_started;
static int g_borrowed;      /* the device belongs to the game, do not manage it */
static int g_range_max = 32767;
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
    HRESULT chr = IDirectInput8_CreateDevice(g_di, &inst->guidInstance, &d, NULL);
    if (FAILED(chr)) { hlog("FFB: CreateDevice(%s) falhou %08lx", inst->tszProductName, (unsigned long)chr); return DIENUM_CONTINUE; }
    {
        /* The DIEDFL_FORCEFEEDBACK filter finds nothing inside the game even
         * when the wheel is there, so ask the device itself. */
        DIDEVCAPS caps;
        caps.dwSize = sizeof caps;
        if (FAILED(IDirectInputDevice8_GetCapabilities(d, &caps)) ||
            !(caps.dwFlags & DIDC_FORCEFEEDBACK)) {
            IDirectInputDevice8_Release(d);
            return DIENUM_CONTINUE;
        }
        hlog("FFB: %s tem force feedback (caps %08lx)", inst->tszProductName,
             (unsigned long)caps.dwFlags);
    }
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

static HRESULT eff_params(IDirectInputEffect *eff, void *params, DWORD psize) {
    DIEFFECT e;
    memset(&e, 0, sizeof e);
    e.dwSize = sizeof e;
    e.cbTypeSpecificParams = psize;
    e.lpvTypeSpecificParams = params;
    return IDirectInputEffect_SetParameters(eff, &e, DIEP_TYPESPECIFICPARAMS);
}

static void ffb_teardown(void) {
    if (g_eff_const) { IDirectInputEffect_Stop(g_eff_const); IDirectInputEffect_Release(g_eff_const); g_eff_const = NULL; }
    if (g_eff_spring) { IDirectInputEffect_Stop(g_eff_spring); IDirectInputEffect_Release(g_eff_spring); g_eff_spring = NULL; }
    if (g_eff_rumble) { IDirectInputEffect_Stop(g_eff_rumble); IDirectInputEffect_Release(g_eff_rumble); g_eff_rumble = NULL; }
    if (g_dev) {
        if (!g_borrowed) { IDirectInputDevice8_Unacquire(g_dev); IDirectInputDevice8_Release(g_dev); }
        else IDirectInputDevice8_Release(g_dev);   /* our AddRef from dinput_game_device() */
    }
    g_dev = NULL;
    g_borrowed = 0;
    if (g_di) { IDirectInput8_Release(g_di); g_di = NULL; }
    g_const_run = g_spring_run = g_rumble_run = 0;
    g_const_val = g_rumble_val = g_spring_coef = g_spring_offset = -100000;
}

static int ffb_init(void) {
    HRESULT hr = S_OK;
    void *game = dinput_game_device();
    if (game) {
        /* The game created the wheel device exclusively, so a second device
         * can never acquire it. Borrow the game's (the A/W tables share the
         * effect slots used here) and never manage its lifetime. */
        g_dev = (IDirectInputDevice8A *)game;
        g_borrowed = 1;
        hlog("FFB: usando o volante do proprio jogo");
    }
    if (!g_dev) {
        if (FAILED(DirectInput8Create(GetModuleHandleA(NULL), DIRECTINPUT_VERSION, &IID_IDirectInput8A, (void **)&g_di, NULL))) {
            hlog("FFB: DirectInput8Create falhou");
            return 0;
        }
        IDirectInput8_EnumDevices(g_di, DI8DEVCLASS_GAMECTRL, enum_dev, NULL, DIEDFL_ATTACHEDONLY);
        if (!g_dev) { hlog("FFB: nenhum volante com force feedback encontrado"); ffb_teardown(); return 0; }
        if (FAILED(IDirectInputDevice8_SetDataFormat(g_dev, &c_dfDIJoystick2))) {
            hlog("FFB: SetDataFormat falhou"); ffb_teardown(); return 0;
        }
        HWND w = GetActiveWindow();
        if (!w) w = GetForegroundWindow();
        hr = IDirectInputDevice8_SetCooperativeLevel(g_dev, w, DISCL_FOREGROUND | DISCL_EXCLUSIVE);
        if (FAILED(hr)) {
            hlog("FFB: SetCooperativeLevel exclusivo falhou (%08lx); tentando nao-exclusivo", (unsigned long)hr);
            hr = IDirectInputDevice8_SetCooperativeLevel(g_dev, w, DISCL_FOREGROUND | DISCL_NONEXCLUSIVE);
            if (FAILED(hr)) { hlog("FFB: SetCooperativeLevel falhou (%08lx)", (unsigned long)hr); ffb_teardown(); return 0; }
        }
    }
    axisfind f = { DIJOFS_X, 0 };
    IDirectInputDevice8_EnumObjects(g_dev, enum_axis, &f, DIDFT_ABSAXIS);
    if (f.found) g_axis = f.ofs;
    {
        DIPROPRANGE pr;
        memset(&pr, 0, sizeof pr);
        pr.diph.dwSize = sizeof pr; pr.diph.dwHeaderSize = sizeof(DIPROPHEADER);
        pr.diph.dwObj = g_axis; pr.diph.dwHow = DIPH_BYOFFSET;
        if (g_borrowed) {
            /* The game already chose the range (symmetric +/-1e9 for the wheel);
             * read it so the spring offset is in the device's own units. */
            if (SUCCEEDED(IDirectInputDevice8_GetProperty(g_dev, DIPROP_RANGE, &pr.diph))) {
                if ((int)pr.lMax > 0) g_range_max = (int)pr.lMax;
                if ((int)pr.lMin < -g_range_max) g_range_max = (int)-pr.lMin;
            }
        } else {
            pr.lMin = -32767; pr.lMax = 32767;
            if (FAILED(IDirectInputDevice8_SetProperty(g_dev, DIPROP_RANGE, &pr.diph))) {
                hlog("FFB: SetProperty(DIPROP_RANGE) falhou"); ffb_teardown(); return 0;
            }
        }
    }
    if (!g_borrowed) {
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
    }
    DICONSTANTFORCE cf = { 0 };
    DICONDITION cd = { 0 };
    DIPERIODIC pe = { 0, 0, 0, 50000 };
    g_eff_const = make_effect(&GUID_ConstantForce, &cf, sizeof cf);
    g_eff_spring = make_effect(&GUID_Spring, &cd, sizeof cd);
    g_eff_rumble = make_effect(&GUID_Sine, &pe, sizeof pe);
    if (!g_eff_const && !g_eff_spring) { hlog("FFB: CreateEffect falhou"); ffb_teardown(); return 0; }
    hlog("FFB: pronto (constante %d, mola %d, vibracao %d), ganho %d%%",
         g_eff_const != NULL, g_eff_spring != NULL, g_eff_rumble != NULL, g_gain);
    return 1;
}

static void stop_effects_locked(void)
{
    if (g_eff_const) IDirectInputEffect_Stop(g_eff_const);
    if (g_eff_spring) IDirectInputEffect_Stop(g_eff_spring);
    if (g_eff_rumble) IDirectInputEffect_Stop(g_eff_rumble);
    g_const_run = g_spring_run = g_rumble_run = 0;
    g_const_val = g_rumble_val = g_spring_coef = g_spring_offset = -100000;
}

static DWORD WINAPI ffb_watchdog(LPVOID p)
{
    (void)p;
    for (;;) {
        Sleep(200);
        lock();
        if (g_state == 1 && g_last_frame_ms &&
            (DWORD)(GetTickCount() - g_last_frame_ms) > 500 &&
            (g_const_run || g_spring_run || g_rumble_run)) {
            if (g_trace) hlog("FFB: watchdog parando efeitos (sem quadros ha >500 ms)");
            stop_effects_locked();
            if (g_dev && !g_borrowed) IDirectInputDevice8_Unacquire(g_dev);
        }
        unlock();
    }
    return 0;
}

void ffb_stop(void) {
    lock();
    stop_effects_locked();
    if (g_dev && !g_borrowed) IDirectInputDevice8_Unacquire(g_dev);
    unlock();
}

// pos 0..1023 (512 = centre), vib/force 0..127, aux signed.
void ffb_update(int pos, int vib, int force, int aux) {
    lock();
    if (g_enabled < 0) {
        g_enabled = cfg_int("Force", "Enabled", 1);
        g_gain = clamp(cfg_int("Force", "Gain", 70), 0, 100);
        g_trace = cfg_int("Force", "Trace", 0);
    }
    if (!g_enabled) { unlock(); return; }
    DWORD now = GetTickCount();
    g_last_frame_ms = now;
    if (now - g_last_ms < 8) { unlock(); return; }     // ~125 Hz max
    g_last_ms = now;
    if (g_state != 1) {
        if (g_state < 0 && (int)(now - g_retry_at) < 0) { unlock(); return; }
        g_state = ffb_init() ? 1 : -1;
        g_retry_at = now + 3000;
        if (g_state != 1) { unlock(); return; }
        if (!g_watch_started) {
            g_watch_started = 1;
            HANDLE w = CreateThread(NULL, 0, ffb_watchdog, NULL, 0, NULL);
            if (w) CloseHandle(w);
        }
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
            if (!g_borrowed) IDirectInputDevice8_Unacquire(g_dev);
        }
        unlock();
        return;
    }
    HRESULT hr = IDirectInputDevice8_Acquire(g_dev);
    if (FAILED(hr) && hr != S_FALSE) { unlock(); return; }

    /* The wire carries the slewed +0x134, already 0..0x3FF (input-steering.md
     * §3), so a valid frame never exceeds 10 bits. Do not rescale by
     * magnitude: that would be non-monotonic (1024 -> 64) on a corrupt frame. */
    pos = clamp(pos, 0, 1023);
    aux = clamp(aux, -127, 127);
    FfbMapped m;
    ffb_map(pos, vib, force, aux, g_gain, &m);
    int cval = m.constant;
    int sval = m.spring;
    int rval = m.vibration;
    int soff = m.spring_offset;

    g_logged_frames++;
    if (g_trace || g_logged_frames <= 10 || g_logged_frames % 300 == 0)
        hlog("FFB: pos %d vib %d force %d aux %d -> const %d spring %d vibracao %d",
             pos, vib, force, aux, cval, sval, rval);

    if (g_eff_const && cval != g_const_val) {
        DICONSTANTFORCE cf = { cval };
        if (SUCCEEDED(eff_params(g_eff_const, &cf, sizeof cf))) g_const_val = cval;
    }
    if (g_eff_const) {
        if (cval && !g_const_run) { if (SUCCEEDED(IDirectInputEffect_Start(g_eff_const, 1, 0))) g_const_run = 1; }
        else if (!cval && g_const_run) { IDirectInputEffect_Stop(g_eff_const); g_const_run = 0; }
    }
    if (g_eff_spring && (sval != g_spring_coef || soff != g_spring_offset)) {
        DICONDITION cd = { soff, sval, sval, 10000, 10000, 0 };
        if (SUCCEEDED(eff_params(g_eff_spring, &cd, sizeof cd))) {
            g_spring_coef = sval;
            g_spring_offset = soff;
        }
    }
    if (g_eff_spring) {
        if (sval || soff) { if (!g_spring_run && SUCCEEDED(IDirectInputEffect_Start(g_eff_spring, 1, 0))) g_spring_run = 1; }
        else if (g_spring_run) { IDirectInputEffect_Stop(g_eff_spring); g_spring_run = 0; }
    }
    if (g_eff_rumble && rval != g_rumble_val) {
        DIPERIODIC pe = { rval, 0, 0, 50000 };
        if (SUCCEEDED(eff_params(g_eff_rumble, &pe, sizeof pe))) g_rumble_val = rval;
    }
    if (g_eff_rumble) {
        if (rval && !g_rumble_run) { if (SUCCEEDED(IDirectInputEffect_Start(g_eff_rumble, 1, 0))) g_rumble_run = 1; }
        else if (!rval && g_rumble_run) { IDirectInputEffect_Stop(g_eff_rumble); g_rumble_run = 0; }
    }
    unlock();
}
