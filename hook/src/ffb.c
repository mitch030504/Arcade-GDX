// Force feedback for a PC wheel, driven by the cabinet STR board frame.
//
// The game creates no DirectInput force effects: the force goes out as the
// 10-byte COM1 frame FF FF <pos lo> <pos hi6> <vib> 00 <force> 00 <aux> 00
// (hook.c parses it and calls ffb_update). This file turns that frame into
// DirectInput effects on a force-feedback wheel.
//
// Threading: the STR thread only posts the newest frame into a one-slot
// mailbox.  One worker thread owns every DirectInput call (init, Acquire,
// SetParameters, Start, Stop, teardown), so the hook lock is never held across
// a driver call.  ffb_stop() asks the worker to stop and waits (bounded) for it,
// which keeps pause/exit/watchdog deterministic.
//
// The mapping lives in ffb_map.c and is a documented choice, not a decoded
// cabinet unit: the real torque units, gain and update rate are unknown.
// Every value is clipped, never wrapped; the idle 511 dead band keeps the spring
// stopped; effects stop on focus loss, on a >500 ms frame gap or while the host
// pause file exists; nothing is cached unless the driver accepted it.
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include "hook.h"
#include "ffb_map.h"
#include "ffb_logic.h"
#include <dinput.h>
#include <string.h>

#define FFB_WATCHDOG_MS    500
#define FFB_STOP_TIMEOUT   1000
#define FFB_RETRY_MIN      1000
#define FFB_RETRY_MAX      5000

static CRITICAL_SECTION g_cs;
static INIT_ONCE g_once = INIT_ONCE_STATIC_INIT;

// ---------------------------------------------------------------- shared state
// Mailbox and stop protocol, protected by g_cs.  Nothing below is ever held
// across a DirectInput call: the worker copies what it needs and unlocks.
static HANDLE g_evt, g_ack;
static int g_worker;
static unsigned g_seq, g_mail_seq, g_stop_seq, g_ack_seq;
static FfbFrame g_mail;
static int g_mail_valid, g_stop_req, g_shutdown_req, g_shutdown_done;
static DWORD g_stop_hold_until;
static DWORD g_last_frame_ms;
static int g_host_stop;
static DWORD g_host_checked;
static int g_ack_state = -1;          // -1 unknown, 0 absent, 1 written by us

static int g_enabled = -1, g_gain = 70, g_trace, g_sign = FFB_SIGN_HELD, g_max_pos = 1023;

// ---------------------------------------------------------------- worker state
// Only the FFB worker touches the DirectInput objects below.
static IDirectInput8W *g_di;
static IDirectInputDevice8W *g_dev;
static IDirectInputEffect *g_eff_const, *g_eff_spring, *g_eff_rumble;
static int g_borrowed, g_borrowed_ours, g_acquired, g_ready;
static DWORD g_axis = DIJOFS_X;
static DWORD g_ac_saved, g_ac_changed;
static DWORD g_retry_at, g_acquire_at, g_switch_at, g_ignore_game_until;
static DWORD g_backoff = FFB_RETRY_MIN;
static int g_acquire_fails, g_borrow_fails;
static int g_const_val = -100000, g_rumble_val = -100000, g_spring_coef = -100000, g_spring_offset = -100000;
static int g_const_run, g_rumble_run, g_spring_run;
static int g_logged_frames;
static int g_logged_clamp;

static int clamp(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

static BOOL CALLBACK cs_init(PINIT_ONCE once, PVOID param, PVOID *ctx) {
    (void)once; (void)param; (void)ctx;
    InitializeCriticalSection(&g_cs);
    return TRUE;
}
static void lock(void) { InitOnceExecuteOnce(&g_once, cs_init, NULL, NULL); EnterCriticalSection(&g_cs); }
static void unlock(void) { LeaveCriticalSection(&g_cs); }

static void ffb_config(void) {
    lock();
    if (g_enabled < 0) {
        char sign[32];
        g_enabled = cfg_int("Force", "Enabled", 0);
        g_gain = clamp(cfg_int("Force", "Gain", 70), 0, 100);
        g_trace = cfg_int("Force", "Trace", 0);
        g_max_pos = clamp(cfg_int("Force", "MaxPosition", 1023), 0, 1023);
        GetPrivateProfileStringA("Force", "Sign", "held", sign, sizeof sign, g_ini);
        if (!_stricmp(sign, "target")) g_sign = FFB_SIGN_TARGET;
        else if (!_stricmp(sign, "oppose")) g_sign = FFB_SIGN_OPPOSE;
        else g_sign = FFB_SIGN_HELD;
    }
    unlock();
}

// The launcher writes <game dir>\mkdx_ffb.stop while a pause/card window is
// open and waits for <game dir>\mkdx_ffb.stopped before suspending the game
// (SIGSTOP freezes the watchdog too).  We stop the effects first, then write
// the ack; when the stop file disappears the ack is removed and the next frame
// resumes force.
static int host_path(char *path, size_t n, const char *name) {
    int k = snprintf(path, n, "%s%s", g_dir, name);
    return k > 0 && (size_t)k < n;
}
static int host_stop_file(void) {
    char path[MAX_PATH + 16];
    if (!host_path(path, sizeof path, "mkdx_ffb.stop")) return 0;
    return GetFileAttributesA(path) != INVALID_FILE_ATTRIBUTES;
}
static int host_ack_present(void) {
    char path[MAX_PATH + 16];
    if (!host_path(path, sizeof path, "mkdx_ffb.stopped")) return 0;
    return GetFileAttributesA(path) != INVALID_FILE_ATTRIBUTES;
}
static int host_ack_write(void) {
    char path[MAX_PATH + 16];
    DWORD wr = 0;
    HANDLE h;
    if (!host_path(path, sizeof path, "mkdx_ffb.stopped")) return 0;
    h = CreateFileA(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                    NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE) return 0;
    WriteFile(h, "1", 1, &wr, NULL);
    CloseHandle(h);
    return wr == 1;
}
static void host_ack_remove(void) {
    char path[MAX_PATH + 16];
    if (host_path(path, sizeof path, "mkdx_ffb.stopped")) DeleteFileA(path);
}
// Worker only: writes the ack once after the stop was applied and removes it
// (including a stale one from a previous run) when the stop file is gone.
static void host_ack_update(int host) {
    int act = ffb_host_ack_action(host, g_ack_state);
    if (act == FFB_ACK_WRITE) {
        if (host_ack_write()) {
            g_ack_state = 1;
            hlog("FFB: pausa do host (mkdx_ffb.stop): efeitos parados, ack escrito");
        } else {
            hlog("FFB: nao consegui escrever mkdx_ffb.stopped");
        }
    } else if (act == FFB_ACK_REMOVE) {
        int had = g_ack_state == 1 || host_ack_present();
        host_ack_remove();
        if (had && g_ack_state == 1) hlog("FFB: pausa do host terminou");
        else if (had) hlog("FFB: ack de pausa antigo removido");
        g_ack_state = 0;
    }
}
static int host_stop_poll(void) {
    DWORD now = GetTickCount();
    int fresh, present;
    lock();
    fresh = !g_host_checked || now - g_host_checked >= 50;
    if (fresh) g_host_checked = now ? now : 1;
    present = g_host_stop;
    unlock();
    if (fresh) {
        present = host_stop_file();
        lock(); g_host_stop = present; unlock();
    }
    return present;
}

// ---------------------------------------------------------------- stop protocol
static void ack_stop(unsigned target) {
    lock();
    if ((int)(target - g_ack_seq) > 0) g_ack_seq = target;
    SetEvent(g_ack);
    unlock();
}

static void async_stop(void) {
    lock();
    g_stop_req = 1;
    g_stop_seq = g_seq;
    g_stop_hold_until = GetTickCount() + 300;
    g_mail_valid = 0;
    if (g_evt) SetEvent(g_evt);
    unlock();
}

static void wait_stop(int shutdown) {
    unsigned target;
    DWORD deadline;

    ffb_config();
    host_stop_poll();
    lock();
    if (!g_worker || g_shutdown_done || (!shutdown && g_shutdown_req)) { unlock(); return; }
    target = g_seq;
    g_stop_req = 1;
    g_stop_seq = target;
    g_stop_hold_until = GetTickCount() + 300;
    g_mail_valid = 0;
    if (shutdown) g_shutdown_req = 1;
    SetEvent(g_evt);
    unlock();

    deadline = GetTickCount() + FFB_STOP_TIMEOUT;
    for (;;) {
        int done, shut;
        DWORD now;
        lock();
        done = (int)(g_ack_seq - target) >= 0;
        shut = !shutdown || g_shutdown_done;
        unlock();
        if (done && shut) return;
        now = GetTickCount();
        if ((int)(now - deadline) >= 0) {
            hlog("FFB: parada nao confirmada em %d ms (fio ocupado)", FFB_STOP_TIMEOUT);
            return;
        }
        {
            DWORD slice = deadline - now;
            if (slice > 50) slice = 50;      // recheck ack_seq even if another waiter took the event
            WaitForSingleObject(g_ack, slice);
        }
    }
}

void ffb_stop(void) { wait_stop(0); }
void ffb_shutdown(void) { wait_stop(1); }

static int foreground(void) {
    DWORD pid = 0;
    HWND w = GetForegroundWindow();
    if (!w) return 0;
    GetWindowThreadProcessId(w, &pid);
    return pid == GetCurrentProcessId();
}

// ---------------------------------------------------------------- device setup
static void stop_effect_objects(void);

static void teardown(void) {
    stop_effect_objects();
    if (g_eff_const) { IDirectInputEffect_Release(g_eff_const); g_eff_const = NULL; }
    if (g_eff_spring) { IDirectInputEffect_Release(g_eff_spring); g_eff_spring = NULL; }
    if (g_eff_rumble) { IDirectInputEffect_Release(g_eff_rumble); g_eff_rumble = NULL; }
    if (g_dev) {
        if (g_ac_changed) {
            DIPROPDWORD ac;
            memset(&ac, 0, sizeof ac);
            ac.diph.dwSize = sizeof ac; ac.diph.dwHeaderSize = sizeof(DIPROPHEADER);
            ac.diph.dwObj = 0; ac.diph.dwHow = DIPH_DEVICE; ac.dwData = g_ac_saved;
            HRESULT hr = IDirectInputDevice8_SetProperty(g_dev, DIPROP_AUTOCENTER, &ac.diph);
            hlog("FFB: autocenter restaurado para %lu (%08lx)", (unsigned long)g_ac_saved, (unsigned long)hr);
        }
        if (g_borrowed && g_borrowed_ours) IDirectInputDevice8_Unacquire(g_dev);
        else if (!g_borrowed && g_acquired) IDirectInputDevice8_Unacquire(g_dev);
        IDirectInputDevice8_Release(g_dev);
    }
    g_dev = NULL;
    if (g_di) { IDirectInput8_Release(g_di); g_di = NULL; }
    g_borrowed = g_borrowed_ours = g_acquired = g_ready = 0;
    g_ac_changed = 0;
    g_acquire_fails = 0;
    g_acquire_at = 0;
    g_const_run = g_spring_run = g_rumble_run = 0;
    g_const_val = g_rumble_val = g_spring_coef = g_spring_offset = -100000;
}

static HWND game_window(void) {
    DWORD pid = 0;
    HWND w = GetForegroundWindow();
    if (w) {
        GetWindowThreadProcessId(w, &pid);
        if (pid == GetCurrentProcessId()) return w;
    }
    for (w = GetTopWindow(NULL); w; w = GetWindow(w, GW_HWNDNEXT)) {
        GetWindowThreadProcessId(w, &pid);
        if (pid == GetCurrentProcessId()) return w;
    }
    return NULL;
}

static void autocenter_off(void) {
    DIPROPDWORD ac;
    HRESULT ghr, shr;

    memset(&ac, 0, sizeof ac);
    ac.diph.dwSize = sizeof ac; ac.diph.dwHeaderSize = sizeof(DIPROPHEADER);
    ac.diph.dwObj = 0; ac.diph.dwHow = DIPH_DEVICE;
    ghr = IDirectInputDevice8_GetProperty(g_dev, DIPROP_AUTOCENTER, &ac.diph);
    if (SUCCEEDED(ghr)) g_ac_saved = ac.dwData;
    ac.dwData = 0;
    shr = IDirectInputDevice8_SetProperty(g_dev, DIPROP_AUTOCENTER, &ac.diph);
    if (FAILED(shr)) {
        hlog("FFB: DIPROP_AUTOCENTER=0 falhou (%08lx)", (unsigned long)shr);
    } else if (SUCCEEDED(ghr)) {
        g_ac_changed = 1;
        hlog("FFB: autocenter desligado (era %lu)", (unsigned long)g_ac_saved);
    } else {
        hlog("FFB: autocenter desligado (valor anterior desconhecido)");
    }
}

static IDirectInputEffect *make_effect(const GUID *type, void *params, DWORD psize) {
    DWORD axes[1] = { g_axis };
    LONG dir[1] = { 0 };
    DIEFFECT e;
    IDirectInputEffect *eff = NULL;

    memset(&e, 0, sizeof e);
    e.dwSize = sizeof e;
    e.dwFlags = DIEFF_CARTESIAN | DIEFF_OBJECTOFFSETS;
    e.dwDuration = INFINITE;
    e.dwGain = DI_FFNOMINALMAX;
    e.dwTriggerButton = DIEB_NOTRIGGER;
    e.cAxes = 1; e.rgdwAxes = axes; e.rglDirection = dir;
    e.cbTypeSpecificParams = psize; e.lpvTypeSpecificParams = params;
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

typedef struct { DWORD ofs; int found; } axisfind;
static BOOL CALLBACK enum_axis_w(LPCDIDEVICEOBJECTINSTANCEW obj, LPVOID ref) {
    axisfind *f = ref;
    if (IsEqualGUID(&obj->guidType, &GUID_XAxis)) { f->ofs = obj->dwOfs; f->found = 1; return DIENUM_STOP; }
    return DIENUM_CONTINUE;
}

// Acquire only when it is actually needed.  Returns 1 when the device is usable.
static int acquire_now(DWORD now) {
    HRESULT hr;
    int cls;

    if (!g_dev || g_acquired) return g_acquired != 0;
    if (g_acquire_at && (int)(now - g_acquire_at) < 0) return 0;
    hr = IDirectInputDevice8_Acquire(g_dev);
    cls = ffb_acquire_class(SUCCEEDED(hr), (unsigned long)hr);
    if (cls == FFB_ACQ_OK) {
        g_acquired = 1;
        if (g_borrowed && hr == S_OK) g_borrowed_ours = 1;
        g_acquire_at = 0; g_acquire_fails = 0;
        hlog("FFB: dispositivo adquirido%s", g_borrowed ? " (do jogo)" : "");
        return 1;
    }

    g_acquire_fails++;
    if (g_acquire_fails <= 3 || g_acquire_fails % 30 == 0) {
        const char *hint = cls == FFB_ACQ_DENIED ? " (sem permissao: veja a regra udev do hidraw)" : "";
        hlog("FFB: Acquire falhou (%08lx)%s", (unsigned long)hr, hint);
    }
    g_acquire_at = now + (cls == FFB_ACQ_DENIED ? 5000 : 1000);
    if (g_ready) stop_effect_objects();     // never leave a stale effect marked as running
    if (g_ready && cls == FFB_ACQ_LOST && g_acquire_fails >= 3) {
        hlog("FFB: dispositivo perdido; reiniciando");
        teardown();
        g_backoff = ffb_backoff_next(g_backoff, FFB_RETRY_MIN, FFB_RETRY_MAX);
        g_retry_at = now + g_backoff;
    }
    return 0;
}

static void log_ready(void) {
    if (!g_acquired)
        hlog("FFB: efeitos criados (%s) mas o dispositivo NAO foi adquirido: sem forca",
             g_borrowed ? "volante do jogo" : "volante proprio");
    else
        hlog("FFB: pronto (%s; constante %d, mola %d, vibracao %d; ganho %d%%; sinal %s)",
             g_borrowed ? "volante do jogo" : "volante proprio",
             g_eff_const != NULL, g_eff_spring != NULL, g_eff_rumble != NULL, g_gain,
             g_sign == FFB_SIGN_TARGET ? "target" : g_sign == FFB_SIGN_OPPOSE ? "oppose" : "held");
}

static int setup_common(int borrowed, DWORD now) {
    HRESULT hr;
    axisfind f = { DIJOFS_X, 0 };
    DICONSTANTFORCE cf = { 0 };
    DICONDITION cd = { 0 };
    DIPERIODIC pe = { 0, 0, 0, 50000 };

    g_axis = DIJOFS_X;
    if (!borrowed) {
        hr = IDirectInputDevice8_SetDataFormat(g_dev, &c_dfDIJoystick2);
        if (FAILED(hr)) { hlog("FFB: SetDataFormat falhou (%08lx)", (unsigned long)hr); return 0; }
        HWND w = game_window();
        if (!w) { hlog("FFB: janela do jogo nao encontrada para SetCooperativeLevel"); return 0; }
        hr = IDirectInputDevice8_SetCooperativeLevel(g_dev, w, DISCL_FOREGROUND | DISCL_EXCLUSIVE);
        if (FAILED(hr)) {
            hlog("FFB: SetCooperativeLevel exclusivo falhou (%08lx); tentando nao-exclusivo", (unsigned long)hr);
            hr = IDirectInputDevice8_SetCooperativeLevel(g_dev, w, DISCL_FOREGROUND | DISCL_NONEXCLUSIVE);
            if (FAILED(hr)) { hlog("FFB: SetCooperativeLevel falhou (%08lx)", (unsigned long)hr); return 0; }
        }
    }

    hr = IDirectInputDevice8_EnumObjects(g_dev, enum_axis_w, &f, DIDFT_ABSAXIS);
    if (FAILED(hr)) hlog("FFB: EnumObjects falhou (%08lx)", (unsigned long)hr);
    if (f.found) g_axis = f.ofs;

    {
        DIPROPRANGE pr;
        memset(&pr, 0, sizeof pr);
        pr.diph.dwSize = sizeof pr; pr.diph.dwHeaderSize = sizeof(DIPROPHEADER);
        pr.diph.dwObj = g_axis; pr.diph.dwHow = DIPH_BYOFFSET;
        if (borrowed) {
            /* A faixa e do jogo; so registramos (o mapeamento usa 0..1023). */
            if (SUCCEEDED(IDirectInputDevice8_GetProperty(g_dev, DIPROP_RANGE, &pr.diph)))
                hlog("FFB: faixa do volante do jogo %ld..%ld", (long)pr.lMin, (long)pr.lMax);
        } else {
            pr.lMin = -32767; pr.lMax = 32767;
            hr = IDirectInputDevice8_SetProperty(g_dev, DIPROP_RANGE, &pr.diph);
            if (FAILED(hr)) { hlog("FFB: SetProperty(DIPROP_RANGE) falhou (%08lx)", (unsigned long)hr); return 0; }
        }
    }

    autocenter_off();
    acquire_now(now);                    // a failure is logged; effects can still be created
    g_eff_const = make_effect(&GUID_ConstantForce, &cf, sizeof cf);
    g_eff_spring = make_effect(&GUID_Spring, &cd, sizeof cd);
    g_eff_rumble = make_effect(&GUID_Sine, &pe, sizeof pe);
    if (!g_eff_const && !g_eff_spring) { hlog("FFB: CreateEffect falhou"); return 0; }
    return 1;
}

static int setup_borrowed(IDirectInputDevice8W *game, DWORD now) {
    // The game created this device on its own thread.  DirectInput does not
    // document cross-thread use, but the alternative (calling it from the STR
    // thread) is worse: every call we make is serialized on this worker and we
    // never call the game's object concurrently.
    g_dev = game;                        // takes over the AddRef'd reference
    g_borrowed = 1;
    hlog("FFB: usando o volante do proprio jogo");
    return setup_common(1, now);
}

typedef struct { IDirectInputDevice8W *best; int best_score; } enum_ctx;

static BOOL CALLBACK enum_dev_w(LPCDIDEVICEINSTANCEW inst, LPVOID ref) {
    enum_ctx *c = ref;
    IDirectInputDevice8W *d = NULL;
    DIDEVCAPS caps;
    char name[128] = "";
    HRESULT hr;
    int ff, score;

    WideCharToMultiByte(CP_ACP, 0, inst->tszProductName, -1, name, sizeof name, NULL, NULL);
    hr = IDirectInput8_CreateDevice(g_di, &inst->guidInstance, &d, NULL);
    if (FAILED(hr)) {
        hlog("FFB: CreateDevice(%s) falhou %08lx", name, (unsigned long)hr);
        return DIENUM_CONTINUE;
    }
    caps.dwSize = sizeof caps;
    ff = SUCCEEDED(IDirectInputDevice8_GetCapabilities(d, &caps)) && (caps.dwFlags & DIDC_FORCEFEEDBACK);
    score = ffb_device_score(ff, (int)(inst->dwDevType & 0xFF), (unsigned)inst->guidProduct.Data1, name);
    hlog("FFB: candidato \"%s\" tipo %02lx vid %04x ff %d score %d",
         name, (unsigned long)(inst->dwDevType & 0xFF),
         (unsigned)(inst->guidProduct.Data1 & 0xFFFF), ff, score);
    if (ff && score > c->best_score) {
        if (c->best) IDirectInputDevice8_Release(c->best);
        c->best = d;
        c->best_score = score;
    } else {
        IDirectInputDevice8_Release(d);
    }
    return DIENUM_CONTINUE;
}

static int setup_own(DWORD now) {
    enum_ctx c = { NULL, -100000 };
    HRESULT hr;

    hr = DirectInput8Create(GetModuleHandleA(NULL), DIRECTINPUT_VERSION, &IID_IDirectInput8W, (void **)&g_di, NULL);
    if (FAILED(hr)) { hlog("FFB: DirectInput8Create falhou (%08lx)", (unsigned long)hr); return 0; }
    IDirectInput8_EnumDevices(g_di, DI8DEVCLASS_GAMECTRL, enum_dev_w, &c, DIEDFL_ATTACHEDONLY);
    g_dev = c.best;
    if (!g_dev) { hlog("FFB: nenhum volante com force feedback encontrado"); return 0; }
    hlog("FFB: dispositivo escolhido (score %d)", c.best_score);
    return setup_common(0, now);
}

static int try_init(DWORD now) {
    IDirectInputDevice8W *game = NULL;
    int ok;

    if (g_ready) return 1;
    if (g_retry_at && (int)(now - g_retry_at) < 0) return 0;

    if ((int)(now - g_ignore_game_until) >= 0) game = dinput_game_device();
    ok = game ? setup_borrowed(game, now) : setup_own(now);
    if (!ok) {
        if (game) {
            g_borrow_fails++;
            if (g_borrow_fails >= 3) {
                g_ignore_game_until = now + 30000;
                hlog("FFB: volante do jogo nao aceitou force feedback; ignorando por 30 s");
            }
        }
        teardown();
        g_backoff = ffb_backoff_next(g_backoff, FFB_RETRY_MIN, FFB_RETRY_MAX);
        g_retry_at = now + g_backoff;
        hlog("FFB: sem dispositivo; nova tentativa em %lu ms", (unsigned long)g_backoff);
        return 0;
    }
    g_ready = 1;
    g_retry_at = 0;
    g_backoff = FFB_RETRY_MIN;
    g_borrow_fails = 0;
    log_ready();
    return 1;
}

static void maybe_switch(DWORD now) {
    IDirectInputDevice8W *game;

    if ((int)(now - g_switch_at) < 0) return;
    g_switch_at = now + 1000;
    if ((int)(now - g_ignore_game_until) < 0) return;
    game = dinput_game_device();

    if (g_borrowed) {
        if (!game) return;                    // keep our reference to the last one
        if (game == g_dev) { IDirectInputDevice8_Release(game); return; }
        hlog("FFB: o jogo trocou o volante; usando o novo");
    } else {
        if (!game) return;
        hlog("FFB: volante do proprio jogo apareceu; trocando para ele");
    }
    teardown();
    if (setup_borrowed(game, now)) {
        g_ready = 1;
        g_borrow_fails = 0;
        log_ready();
    } else {
        teardown();
        g_borrow_fails++;
        if (g_borrow_fails >= 3) {
            g_ignore_game_until = now + 30000;
            hlog("FFB: volante do jogo nao aceitou force feedback; ignorando por 30 s");
        }
        g_backoff = ffb_backoff_next(g_backoff, FFB_RETRY_MIN, FFB_RETRY_MAX);
        g_retry_at = now + g_backoff;
    }
}

static void service_device(DWORD now) {
    if (!g_ready) return;
    maybe_switch(now);
    if (g_dev && !g_acquired) acquire_now(now);
}

// ---------------------------------------------------------------- effect output
static void stop_effect_objects(void) {
    if (g_eff_const) IDirectInputEffect_Stop(g_eff_const);
    if (g_eff_spring) IDirectInputEffect_Stop(g_eff_spring);
    if (g_eff_rumble) IDirectInputEffect_Stop(g_eff_rumble);
    g_const_run = g_spring_run = g_rumble_run = 0;
    g_const_val = g_rumble_val = g_spring_coef = g_spring_offset = -100000;
}

static void stop_effects(void) {
    stop_effect_objects();
    if (g_dev && !g_borrowed && g_acquired) { IDirectInputDevice8_Unacquire(g_dev); g_acquired = 0; }
    else if (g_dev && g_borrowed && g_borrowed_ours) { IDirectInputDevice8_Unacquire(g_dev); g_borrowed_ours = 0; g_acquired = 0; }
}

static void apply_effects(const FfbMapped *m) {
    int cval = m->constant, sval = m->spring, rval = m->vibration, soff = m->spring_offset;
    HRESULT hr;

    if (g_eff_const && cval != g_const_val) {
        DICONSTANTFORCE cf = { cval };
        hr = eff_params(g_eff_const, &cf, sizeof cf);
        if (SUCCEEDED(hr)) g_const_val = cval;
        else if (hr == DIERR_NOTACQUIRED || hr == DIERR_INPUTLOST) g_acquired = 0;
    }
    if (g_eff_const) {
        if (cval && !g_const_run) {
            hr = IDirectInputEffect_Start(g_eff_const, 1, 0);
            if (SUCCEEDED(hr)) g_const_run = 1;
            else if (hr == DIERR_NOTACQUIRED || hr == DIERR_INPUTLOST) g_acquired = 0;
        } else if (!cval && g_const_run) { IDirectInputEffect_Stop(g_eff_const); g_const_run = 0; }
    }
    if (g_eff_spring && (sval != g_spring_coef || soff != g_spring_offset)) {
        DICONDITION cd = { soff, sval, sval, 10000, 10000, 0 };
        hr = eff_params(g_eff_spring, &cd, sizeof cd);
        if (SUCCEEDED(hr)) {
            g_spring_coef = sval;
            g_spring_offset = soff;
        } else if (hr == DIERR_NOTACQUIRED || hr == DIERR_INPUTLOST) g_acquired = 0;
    }
    if (g_eff_spring) {
        if (sval || soff) {
            if (!g_spring_run) {
                hr = IDirectInputEffect_Start(g_eff_spring, 1, 0);
                if (SUCCEEDED(hr)) g_spring_run = 1;
                else if (hr == DIERR_NOTACQUIRED || hr == DIERR_INPUTLOST) g_acquired = 0;
            }
        } else if (g_spring_run) { IDirectInputEffect_Stop(g_eff_spring); g_spring_run = 0; }
    }
    if (g_eff_rumble && rval != g_rumble_val) {
        DIPERIODIC pe = { rval, 0, 0, 50000 };
        hr = eff_params(g_eff_rumble, &pe, sizeof pe);
        if (SUCCEEDED(hr)) g_rumble_val = rval;
        else if (hr == DIERR_NOTACQUIRED || hr == DIERR_INPUTLOST) g_acquired = 0;
    }
    if (g_eff_rumble) {
        if (rval && !g_rumble_run) {
            hr = IDirectInputEffect_Start(g_eff_rumble, 1, 0);
            if (SUCCEEDED(hr)) g_rumble_run = 1;
            else if (hr == DIERR_NOTACQUIRED || hr == DIERR_INPUTLOST) g_acquired = 0;
        } else if (!rval && g_rumble_run) { IDirectInputEffect_Stop(g_eff_rumble); g_rumble_run = 0; }
    }
}

static void process_frame(const FfbFrame *f, DWORD now) {
    int clamped, pos, side;
    FfbMapped m;

    if (host_stop_poll()) { stop_effects(); return; }
    if (!g_ready && !try_init(now)) return;
    if (!foreground()) { stop_effects(); return; }
    if (!g_acquired && !acquire_now(now)) return;

    pos = ffb_wire_pos(f->pos_raw, g_max_pos, &clamped);
    if (clamped && !g_logged_clamp) {
        g_logged_clamp = 1;
        hlog("FFB: posicao %d fora de 0..%d; saturada (o campo do guest e 0..0x3FF)",
             f->pos_raw, g_max_pos);
    }
    int vib = clamp(f->vib, 0, 127), force = clamp(f->force, 0, 127), aux = clamp(f->aux, -127, 127);
    side = ffb_side(pos, aux, g_sign);
    ffb_map_with_side(pos, vib, force, aux, g_gain, side, &m);

    g_logged_frames++;
    if (g_trace || g_logged_frames <= 10 || g_logged_frames % 300 == 0)
        hlog("FFB: pos %d vib %d force %d aux %d lado %d -> const %d mola %d vibracao %d",
             pos, vib, force, aux, side, m.constant, m.spring, m.vibration);
    apply_effects(&m);
}

static void watchdog_tick(DWORD now) {
    DWORD last;
    int running = g_const_run || g_spring_run || g_rumble_run;

    lock();
    last = g_last_frame_ms;
    unlock();
    if (!g_ready || !ffb_watchdog_expired(now, last, running, FFB_WATCHDOG_MS)) return;
    if (g_trace) hlog("FFB: watchdog parando efeitos (sem quadros ha >%d ms)", FFB_WATCHDOG_MS);
    stop_effects();
}

// ---------------------------------------------------------------- worker
static DWORD WINAPI ffb_worker(LPVOID p) {
    (void)p;
    for (;;) {
        FfbFrame f;
        unsigned seq, stop_seq, ack_target = 0;
        int have, stop_req, shutdown_req;
        DWORD now, hold_until;
        int host;

        WaitForSingleObject(g_evt, 50);     // 50 ms: the host pause ack must appear quickly
        now = GetTickCount();
        host = host_stop_poll();

        lock();
        have = g_mail_valid; f = g_mail; seq = g_mail_seq; g_mail_valid = 0;
        stop_req = g_stop_req; stop_seq = g_stop_seq; hold_until = g_stop_hold_until;
        shutdown_req = g_shutdown_req;
        if (stop_req) ack_target = stop_seq;
        unlock();

        if (host) {
            stop_effects();
            if (shutdown_req) {
                teardown();
                host_ack_update(1);
                if (ack_target) ack_stop(ack_target);
                lock(); g_shutdown_done = 1; SetEvent(g_ack); unlock();
                return 0;
            }
            host_ack_update(1);             // only after the effects are really stopped
            if (ack_target) ack_stop(ack_target);
            continue;                       // stay stopped until the file disappears
        }
        host_ack_update(0);                 // removes the ack (and a stale one) on resume

        if (shutdown_req) {
            stop_effects();
            teardown();
            if (ack_target) ack_stop(ack_target);
            lock(); g_shutdown_done = 1; SetEvent(g_ack); unlock();
            return 0;                       // the worker has no more work after shutdown
        }

        if (have && (!stop_req || (int)(seq - stop_seq) > 0)) {
            if (stop_req && (int)(now - hold_until) < 0) {
                // A stop is sticky for a moment: a frame that raced the pause
                // must not restart force.  Keep the newest frame for later.
                lock();
                if (!g_mail_valid) { g_mail = f; g_mail_seq = seq; g_mail_valid = 1; }
                unlock();
            } else {
                if (stop_req) { lock(); g_stop_req = 0; unlock(); stop_req = 0; }
                process_frame(&f, now);
            }
        }

        if (stop_req) {
            stop_effects();
            ack_stop(ack_target);
        }
        watchdog_tick(now);
        service_device(now);
    }
    return 0;
}

static void ensure_worker(void) {
    static int said;
    int failed = 0;

    lock();
    if (!g_worker) {
        g_evt = CreateEventA(NULL, FALSE, FALSE, NULL);
        g_ack = CreateEventA(NULL, FALSE, FALSE, NULL);
        if (g_evt && g_ack) {
            HANDLE h = CreateThread(NULL, 0, ffb_worker, NULL, 0, NULL);
            if (h) { CloseHandle(h); g_worker = 1; }
        }
        if (!g_worker) failed = 1;
    }
    unlock();
    if (failed && !said) { said = 1; hlog("FFB: nao consegui criar o fio de force feedback"); }
}

void ffb_update(int pos, int vib, int force, int aux) {
    ffb_config();
    if (!g_enabled) return;
    lock();
    if (g_shutdown_req) { unlock(); return; }
    unlock();
    ensure_worker();
    if (host_stop_poll()) { async_stop(); return; }

    lock();
    g_seq++;
    g_mail.pos_raw = pos;
    g_mail.vib = vib;
    g_mail.force = force;
    g_mail.aux = aux;
    g_mail_seq = g_seq;
    g_mail_valid = 1;
    g_last_frame_ms = GetTickCount();
    if (g_evt) SetEvent(g_evt);
    unlock();
}
