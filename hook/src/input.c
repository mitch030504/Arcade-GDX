// Entrada: teclado, controles XInput e joysticks/volantes genéricos (winmm).
// Cada ação lógica tem uma lista de "bindings" no mkdxhook.ini, seção [Bindings]:
//   KEY:<tecla>            ex.: KEY:SPACE, KEY:F1, KEY:A
//   PAD[n]:<botão>         A B X Y BACK START LB RB LS RS DPAD_UP DPAD_DOWN DPAD_LEFT DPAD_RIGHT
//   PAD[n]:<eixo>          meio-eixo: LX+ LX- LY+ LY- RX+ RX- RY+ RY- LT RT ; eixo inteiro (volante): LX RX LY RY, '!' inverte
//   JOY<id>:B<k>           botão k (1..32) do joystick winmm <id>
//   JOY<id>:A<k>+ / A<k>-  meio-eixo k (1..6 = X Y Z R U V)
//   JOY<id>:A<k>~ / A<k>~- eixo de pedal de curso completo (repouso numa ponta), '-' inverte
//   JOY<id>:A<k> / A<k>!   eixo inteiro (volante), '!' inverte
//   JOY<id>:POV_UP/DOWN/LEFT/RIGHT
// O arquivo é relido automaticamente quando muda (o configurador aplica na hora).
#include "hook.h"
#include "analog_cal.h"
#include "input_map.h"
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <math.h>
#include <mmsystem.h>

typedef struct { WORD wButtons; BYTE bLeftTrigger, bRightTrigger; SHORT sThumbLX, sThumbLY, sThumbRX, sThumbRY; } XGP;
typedef struct { DWORD dwPacketNumber; XGP Gamepad; } XST;
static DWORD (WINAPI *pXInputGetState)(DWORD, XST*);

enum { A_STEER, A_STEER_L, A_STEER_R, A_GAS, A_BRAKE, A_ITEM, A_START, A_COIN, A_TEST, A_SERVICE, A_CARD,
       A_UP, A_DOWN, A_LEFT, A_RIGHT, A_B1, A_B2, A_B3, A_MARIO, A_COUNT };
static const char *anames[A_COUNT] = { "Steer", "SteerLeft", "SteerRight", "Gas", "Brake", "Item", "Start", "Coin",
    "Test", "Service", "Card", "Up", "Down", "Left", "Right", "Button1", "Button2", "Button3", "Mario" };
static const char *adef[A_COUNT] = {
    "PAD:LX, JOY0:A1", "KEY:LEFT", "KEY:RIGHT", "KEY:UP, PAD:RT, JOY0:A2~", "KEY:DOWN, PAD:LT, JOY0:A3~",
    "KEY:SPACE, PAD:A", "KEY:ENTER, PAD:START",
    "KEY:5, PAD:BACK", "KEY:F1", "KEY:F3", "KEY:F2, PAD:LB", "KEY:W, PAD:DPAD_UP", "KEY:S, PAD:DPAD_DOWN",
    "KEY:A, PAD:DPAD_LEFT", "KEY:D, PAD:DPAD_RIGHT", "KEY:Q, PAD:B", "", "KEY:R, PAD:Y", "KEY:E, PAD:X" };

enum { BT_KEY, BT_PADBTN, BT_PADAXIS, BT_JOYBTN, BT_JOYAXIS, BT_JOYPOV };
// modo de eixo: 0 = meio-eixo (+/-), 1 = curso completo (pedal), 2 = eixo inteiro (volante)
typedef struct { int type, dev, idx, dir, mode, is_default; } binding;
#define MAXB 8
static binding binds[A_COUNT][MAXB];
static int nbinds[A_COUNT];

enum { PEDALS_SEPARATE, PEDALS_COMBINED };
static int ch_steer, ch_gas, ch_brake, deadzone_pct, steer_sens, pedal_sens, only_focus, inv_gas, inv_brake;
static int pedal_mode, combined_joy, combined_axis, combined_invert, combined_rest_set;
static float combined_rest;
static int prefer_wheel, input_log, has_wheel;
static int map_byte[A_COUNT], map_bit[A_COUNT];
static FILETIME ini_time;
static CRITICAL_SECTION cfg_cs; static int sony_pads = -1;
static int cfg_cs_init;
// [Analog] JVS calibration (the guest's Test Mode Analog page fields) and
// the key that learns it from the wheel's observed travel.
static analog_cal g_cal;
static int learn_key;
static int learn_pending;

int cfg_int(const char *sec, const char *key, int def) { return GetPrivateProfileIntA(sec, key, def, g_ini); }

static void trim(char *s);
static void cfg_str(const char *sec, const char *key, const char *def, char *out, int n) {
    GetPrivateProfileStringA(sec, key, def, out, n, g_ini);
    trim(out);
}

static int vk_from_name(const char *s) {
    static const struct { const char *n; int vk; } t[] = {
        {"UP",VK_UP},{"DOWN",VK_DOWN},{"LEFT",VK_LEFT},{"RIGHT",VK_RIGHT},{"SPACE",VK_SPACE},{"ENTER",VK_RETURN},
        {"ESC",VK_ESCAPE},{"TAB",VK_TAB},{"SHIFT",VK_SHIFT},{"LSHIFT",VK_LSHIFT},{"RSHIFT",VK_RSHIFT},{"CTRL",VK_CONTROL},
        {"LCTRL",VK_LCONTROL},{"RCTRL",VK_RCONTROL},{"ALT",VK_MENU},{"LALT",VK_LMENU},{"RALT",VK_RMENU},
        {"BACKSPACE",VK_BACK},{"INSERT",VK_INSERT},{"DELETE",VK_DELETE},{"HOME",VK_HOME},{"END",VK_END},
        {"PGUP",VK_PRIOR},{"PGDN",VK_NEXT},{"CAPSLOCK",VK_CAPITAL},{"COMMA",VK_OEM_COMMA},{"PERIOD",VK_OEM_PERIOD},
        {"MINUS",VK_OEM_MINUS},{"PLUS",VK_OEM_PLUS},{"SEMICOLON",VK_OEM_1},{"SLASH",VK_OEM_2},{"BACKSLASH",VK_OEM_5},
        {"QUOTE",VK_OEM_7},{"LBRACKET",VK_OEM_4},{"RBRACKET",VK_OEM_6},{"GRAVE",VK_OEM_3},
        {"NUMADD",VK_ADD},{"NUMSUB",VK_SUBTRACT},{"NUMMUL",VK_MULTIPLY},{"NUMDIV",VK_DIVIDE},{"NUMDOT",VK_DECIMAL},
        {NULL,0}};
    if (!s || !*s) return 0;
    for (int i = 0; t[i].n; i++) if (!_stricmp(s, t[i].n)) return t[i].vk;
    if (!_strnicmp(s, "NUM", 3) && isdigit((unsigned char)s[3]) && !s[4]) return VK_NUMPAD0 + s[3] - '0';
    if ((s[0] == 'F' || s[0] == 'f') && isdigit((unsigned char)s[1])) return VK_F1 + atoi(s + 1) - 1;
    if (!s[1] && isalnum((unsigned char)s[0])) return toupper((unsigned char)s[0]);
    if (!_strnicmp(s, "0x", 2)) return strtol(s, NULL, 16);
    return 0;
}
static WORD pad_from_name(const char *s) {
    static const struct { const char *n; WORD b; } t[] = {
        {"A",0x1000},{"B",0x2000},{"X",0x4000},{"Y",0x8000},{"BACK",0x20},{"START",0x10},{"LB",0x100},{"RB",0x200},
        {"LS",0x40},{"RS",0x80},{"DPAD_UP",1},{"DPAD_DOWN",2},{"DPAD_LEFT",4},{"DPAD_RIGHT",8},{NULL,0}};
    for (int i = 0; t[i].n; i++) if (!_stricmp(s, t[i].n)) return t[i].b;
    return 0;
}

static void trim(char *s) {
    char *a = s; while (*a == ' ' || *a == '\t') a++;
    memmove(s, a, strlen(a) + 1);
    int n = strlen(s); while (n && (s[n - 1] == ' ' || s[n - 1] == '\t' || s[n - 1] == '\r')) s[--n] = 0;
}

static int parse_binding(const char *in, binding *b) {
    char s[64]; strncpy(s, in, 63); s[63] = 0; trim(s);
    memset(b, 0, sizeof *b); b->dir = 1;
    char *c = strchr(s, ':'); if (!c) return 0;
    *c = 0; char *v = c + 1;
    if (!_stricmp(s, "KEY")) { b->type = BT_KEY; b->idx = vk_from_name(v); return b->idx != 0; }
    if (!_strnicmp(s, "PAD", 3)) {
        b->dev = s[3] ? atoi(s + 3) : 0; // 0 = qualquer controle
        WORD m = pad_from_name(v);
        if (m) { b->type = BT_PADBTN; b->idx = m; return 1; }
        static const char *ax[] = { "LX", "LY", "RX", "RY", "LT", "RT" };
        for (int i = 0; i < 6; i++) if (!_strnicmp(v, ax[i], 2)) {
            b->type = BT_PADAXIS; b->idx = i;
            char d = v[2];
            if (i >= 4) b->mode = 0;
            else if (d == '+') b->mode = 0;
            else if (d == '-') { b->mode = 0; b->dir = -1; }
            else { b->mode = 2; if (d == '!') b->dir = -1; }
            // eixos Y do XInput são positivos para cima; mantemos a convenção "+" = cima/direita
            return 1;
        }
        return 0;
    }
    if (!_strnicmp(s, "JOY", 3)) {
        b->dev = atoi(s + 3);
        if (toupper((unsigned char)v[0]) == 'B') { b->type = BT_JOYBTN; b->idx = atoi(v + 1) - 1; return b->idx >= 0 && b->idx < 32; }
        if (!_strnicmp(v, "POV_", 4)) {
            b->type = BT_JOYPOV;
            const char *d = v + 4;
            b->idx = !_stricmp(d, "UP") ? 0 : !_stricmp(d, "RIGHT") ? 1 : !_stricmp(d, "DOWN") ? 2 : 3;
            return 1;
        }
        if (toupper((unsigned char)v[0]) == 'A') {
            b->type = BT_JOYAXIS; b->idx = atoi(v + 1) - 1;
            char *p = v + 1; while (isdigit((unsigned char)*p)) p++;
            if (*p == '+') b->mode = 0;
            else if (*p == '-') { b->mode = 0; b->dir = -1; }
            else if (*p == '~') {
                b->mode = 1;
                if (p[1] == '-') b->dir = -1;
                else if (p[1] == '+') b->dir = 2;
            }
            else { b->mode = 2; if (*p == '!') b->dir = -1; }
            return b->idx >= 0 && b->idx < 6;
        }
    }
    return 0;
}

static void load_bindings(void) {
    for (int a = 0; a < A_COUNT; a++) {
        char v[512]; GetPrivateProfileStringA("Bindings", anames[a], "", v, sizeof v, g_ini);
        int is_default = 0;
        if (!v[0]) { strncpy(v, adef[a], sizeof v - 1); v[sizeof v - 1] = 0; is_default = 1; }
        nbinds[a] = 0;
        for (char *t = strtok(v, ","); t && nbinds[a] < MAXB; t = strtok(NULL, ","))
            if (parse_binding(t, &binds[a][nbinds[a]])) {
                binds[a][nbinds[a]].is_default = is_default;
                nbinds[a]++;
            }
    }
}

// Six values mirroring the guest record's Analog page fields (+0x28..+0x3C).
// An absent key keeps the cabinet default, so an old mkdxhook.ini behaves
// exactly as before.
static void load_analog_cal(void) {
    analog_cal c;
    char txt[32], key[16];
    unsigned v;
    const struct { const char *key; unsigned *field; } keys[] = {
        {"WheelCenter", &c.wheel_center}, {"WheelMax", &c.wheel_max},
        {"AccelCenter", &c.accel_center}, {"AccelMax", &c.accel_max},
        {"BrakeCenter", &c.brake_center}, {"BrakeMax", &c.brake_max},
    };
    analog_cal_factory(&c);
    for (int i = 0; i < (int)(sizeof keys / sizeof keys[0]); i++) {
        cfg_str("Analog", keys[i].key, "", txt, sizeof txt);
        if (!txt[0]) continue;
        if (analog_cal_parse(txt, &v)) *keys[i].field = v;
        else hlog("config: [Analog] %s=%s invalido (0..65535); mantendo %u",
                  keys[i].key, txt, *keys[i].field);
    }
    if (!analog_cal_valid(&c)) {
        hlog("config: calibracao analogica invalida (volante %u/%u acelerador %u/%u freio %u/%u); usando a de fabrica",
             c.wheel_center, c.wheel_max, c.accel_center, c.accel_max, c.brake_center, c.brake_max);
        analog_cal_factory(&c);
    }
    g_cal = c;
    cfg_str("Analog", "LearnKey", "F10", key, sizeof key);
    learn_key = vk_from_name(key);
    if (!learn_key) learn_key = VK_F10;
}

void config_load(void) {
    if (!cfg_cs_init) { InitializeCriticalSection(&cfg_cs); cfg_cs_init = 1; }
    EnterCriticalSection(&cfg_cs);
    load_bindings();
    sony_pads = -1;
    int sc = cfg_int("Analog", "SteerChannel", 0);
    int gc = cfg_int("Analog", "GasChannel", 1);
    int bc = cfg_int("Analog", "BrakeChannel", 2);
    if (sc < 0 || sc > 7 || gc < 0 || gc > 7 || bc < 0 || bc > 7 ||
        sc == gc || sc == bc || gc == bc) {
        hlog("config: canais analogicos invalidos (volante=%d acelerador=%d freio=%d); usando 0,1,2", sc, gc, bc);
        sc = 0; gc = 1; bc = 2;
    }
    ch_steer = sc; ch_gas = gc; ch_brake = bc;
    {
        char pm[32]; cfg_str("Analog", "PedalMode", "separate", pm, sizeof pm);
        pedal_mode = !_stricmp(pm, "combined") ? PEDALS_COMBINED : PEDALS_SEPARATE;
        combined_joy = cfg_int("Analog", "CombinedJoystick", 0);
        if (combined_joy < 0 || combined_joy > 15) combined_joy = 0;
        combined_axis = cfg_int("Analog", "CombinedAxis", 2) - 1;
        if (combined_axis < 0 || combined_axis > 5) combined_axis = 1;
        combined_invert = cfg_int("Analog", "CombinedInvert", 0) ? 1 : 0;
        char cr[32]; cfg_str("Analog", "CombinedRest", "auto", cr, sizeof cr);
        combined_rest_set = 0;
        if (_stricmp(cr, "auto") && *cr) {
            char *end = NULL; float v = strtof(cr, &end);
            if (end && end != cr && *end == 0 && v >= -1.f && v <= 1.f) {
                combined_rest = v; combined_rest_set = 1;
            }
        }
    }
    prefer_wheel = cfg_int("General", "PreferWheel", 1) ? 1 : 0;
    input_log = cfg_int("Debug", "InputLog", 0) ? 1 : 0;
    deadzone_pct = cfg_int("Analog", "DeadzonePercent", 12);
    steer_sens = input_steer_sensitivity(cfg_int("Analog", "KeyboardSteerSpeed", 10));
    {
        int raw = cfg_int("Analog", "KeyboardPedalSpeed", 255);
        pedal_sens = input_pedal_sensitivity(raw);
        if (pedal_sens != raw)
            hlog("config: [Analog] KeyboardPedalSpeed=%d fora de 1..255; usando %d", raw, pedal_sens);
    }
    only_focus = cfg_int("General", "InputOnlyWhenFocused", 1);
    inv_gas = cfg_int("Analog", "InvertGas", 0);
    inv_brake = cfg_int("Analog", "InvertBrake", 0);
    load_analog_cal();
    // bits JVS (byte0: b7 Start b6 Service b5 Up b4 Down b3 Left b2 Right b1 Push1 b0 Push2; byte1: b7 Push3 ...)
    // No teste de I/O do jogo: 1.5 e 1.4 = botoes de item (esquerdo e direito do volante), 1.1 = botao
    // Mario, 0.1 = Enter do menu de teste (issue #4).
    static const struct { int f; const char *k; int by, bit; } m[] = {
        {A_START,"Start",0,7},{A_UP,"Up",0,5},{A_DOWN,"Down",0,4},{A_LEFT,"Left",0,3},{A_RIGHT,"Right",0,2},
        {A_ITEM,"Item",1,5},{A_B1,"Button1",0,1},{A_B2,"Button2",1,7},{A_B3,"Button3",1,4},{A_MARIO,"Mario",1,1},
        {-1,0,0,0}};
    for (int i = 0; i < A_COUNT; i++) map_byte[i] = -1;
    for (int i = 0; m[i].f >= 0; i++) {
        char v[16]; GetPrivateProfileStringA("JvsBits", m[i].k, "", v, sizeof v, g_ini);
        int by = m[i].by, bit = m[i].bit;
        if (*v) sscanf(v, "%d.%d", &by, &bit);
        map_byte[m[i].f] = by; map_bit[m[i].f] = bit;
    }
    WIN32_FILE_ATTRIBUTE_DATA fa;
    if (GetFileAttributesExA(g_ini, GetFileExInfoStandard, &fa)) ini_time = fa.ftLastWriteTime;
    LeaveCriticalSection(&cfg_cs);
    int n = 0; for (int a = 0; a < A_COUNT; a++) n += nbinds[a];
    hlog("config: %d bindings carregados (volante=ch%d acelerador=ch%d freio=ch%d pedal=%s)",
         n, ch_steer, ch_gas, ch_brake,
         pedal_mode == PEDALS_COMBINED ? "combined" : "separate");
}

static void maybe_reload(void) {
    static DWORD last;
    DWORD now = GetTickCount();
    if (now - last < 1000) return;
    last = now;
    WIN32_FILE_ATTRIBUTE_DATA fa;
    if (GetFileAttributesExA(g_ini, GetFileExInfoStandard, &fa) && CompareFileTime(&fa.ftLastWriteTime, &ini_time)) {
        hlog("mkdxhook.ini alterado: recarregando controles");
        config_load();
    }
}

// ---------------------------------------------------------------- joysticks winmm
typedef struct { int ok; JOYCAPSA caps; JOYINFOEX st; DWORD polled; } joy_t;
static joy_t joys[16];
static DWORD joys_caps_time;
static int joy_have_caps[16];
static int joy_rest_ok[16], joy_cal_ok[16];
static float joy_rest[16][6], joy_centre[16][6], joy_min[16][6], joy_max[16][6];

static void joy_reset_cal(int id) {
    if (id < 0 || id >= 16) return;
    joy_have_caps[id] = 0;
    joy_rest_ok[id] = 0;
    joy_cal_ok[id] = 0;
}

static float joy_axis(int id, int k);

static void joy_update_cal(int id) {
    if (joy_rest_ok[id]) {
        for (int k = 0; k < 6; k++) {
            float v = joy_axis(id, k);
            if (v < joy_min[id][k]) joy_min[id][k] = v;
            if (v > joy_max[id][k]) joy_max[id][k] = v;
            /* Keep the initial rest sample as the centre until both sides of
             * the wheel have been seen near full lock; a partial one-sided
             * excursion must not drag the midpoint (and make rest read off
             * centre). Only then is the observed midpoint trustworthy. */
            if (joy_min[id][k] < -0.5f && joy_max[id][k] > 0.5f) {
                joy_centre[id][k] = (joy_max[id][k] + joy_min[id][k]) * 0.5f;
                joy_cal_ok[id] = 1;
            }
        }
        return;
    }
    for (int k = 0; k < 6; k++) {
        float v = joy_axis(id, k);
        joy_rest[id][k] = input_pedal_rest(v);
        joy_centre[id][k] = v;
        joy_min[id][k] = v;
        joy_max[id][k] = v;
    }
    joy_rest_ok[id] = 1;
}

static void joy_poll(int id) {
    if (id < 0 || id >= 16) return;
    joy_t *j = &joys[id];
    DWORD now = GetTickCount();
    if (now - joys_caps_time > 3000) { // hotplug: relê as capacidades periodicamente
        joys_caps_time = now;
        for (int i = 0; i < 16; i++) joys[i].caps.wNumAxes = 0, joys[i].ok = -1;
    }
    if (j->polled == now) return;
    j->polled = now;
    if (j->ok == -1 || !j->caps.wNumAxes) {
        int was = joy_have_caps[id];
        j->ok = joyGetDevCapsA(id, &j->caps, sizeof j->caps) == JOYERR_NOERROR;
        if (!j->ok) { joy_reset_cal(id); return; }
        if (!was) joy_reset_cal(id);
        joy_have_caps[id] = 1;
    }
    if (!j->ok) return;
    j->st.dwSize = sizeof j->st; j->st.dwFlags = JOY_RETURNALL;
    if (joyGetPosEx(id, &j->st) != JOYERR_NOERROR) {
        j->ok = 0;
        joy_reset_cal(id);
        return;
    }
    joy_update_cal(id);
}

static float joy_axis(int id, int k) { // -1..1
    joy_t *j = &joys[id];
    if (!j->ok) return 0;
    DWORD v, lo, hi;
    switch (k) {
    case 0: v = j->st.dwXpos; lo = j->caps.wXmin; hi = j->caps.wXmax; break;
    case 1: v = j->st.dwYpos; lo = j->caps.wYmin; hi = j->caps.wYmax; break;
    case 2: v = j->st.dwZpos; lo = j->caps.wZmin; hi = j->caps.wZmax; break;
    case 3: v = j->st.dwRpos; lo = j->caps.wRmin; hi = j->caps.wRmax; break;
    case 4: v = j->st.dwUpos; lo = j->caps.wUmin; hi = j->caps.wUmax; break;
    default: v = j->st.dwVpos; lo = j->caps.wVmin; hi = j->caps.wVmax; break;
    }
    if (hi <= lo) { lo = 0; hi = 65535; }
    float f = ((float)v - lo) / (float)(hi - lo) * 2.f - 1.f;
    return f < -1 ? -1 : f > 1 ? 1 : f;
}

// ---------------------------------------------------------------- avaliação
static XST pads_st[4]; static int pads_ok[4];

// PlayStation controllers (DualSense, DualSense Edge, DualShock 4) aren't XInput pads: Windows only
// sees them as plain joysticks. Without DS4Windows or Steam Input nothing answered on PAD:... bindings.
// Here a Sony joystick fills a free pad slot with its buttons laid out the Xbox way (Cross = A,
// Circle = B, Square = X, Triangle = Y, Create = BACK, Options = START), so the default bindings work.
// Only used when no XInput pad is connected (with Steam Input or DS4Windows the same controller
// already shows up as an XInput pad), and [General] PlayStationPads=0 turns it off.
static int is_sony(const joy_t *j) {
    if (j->caps.wMid != 0x054C) return 0;
    switch (j->caps.wPid) {
    case 0x05C4: case 0x09CC: case 0x0BA0:     // DualShock 4 (two models, USB adapter)
    case 0x0CE6: case 0x0DF2:                   // DualSense, DualSense Edge
        return 1;
    }
    return 0;
}
static short sony_stick(int id, int k, int flip) {
    float v = joy_axis(id, k) * (flip ? -1.f : 1.f);
    return (short)(v * 32767.f);
}
static BYTE sony_trigger(int id, int k) {
    float v = (joy_axis(id, k) + 1.f) / 2.f;
    return (BYTE)(v * 255.f + .5f);
}
static void sony_fill(void) {
    if (sony_pads < 0) sony_pads = cfg_int("General", "PlayStationPads", 1);
    if (!sony_pads) return;
    for (int u = 0; u < 4; u++) if (pads_ok[u]) return;
    int slot = 0;
    for (int id = 0; id < 16 && slot < 4; id++) {
        joy_poll(id);
        joy_t *j = &joys[id];
        if (j->ok != 1 || !is_sony(j)) continue;
        static const WORD btn[14] = { 0x4000, 0x1000, 0x2000, 0x8000, 0x100, 0x200, 0, 0, 0x20, 0x10, 0x40, 0x80, 0, 0 };
        XST *x = &pads_st[slot];
        memset(x, 0, sizeof *x);
        WORD w = 0;
        for (int k = 0; k < 14; k++) if ((j->st.dwButtons >> k) & 1) w |= btn[k];
        DWORD p = j->st.dwPOV;
        if (p != JOY_POVCENTERED && p <= 36000) {
            if (p >= 31500 || p <= 4500) w |= 1;
            if (p >= 13500 && p <= 22500) w |= 2;
            if (p >= 22500 && p <= 31500) w |= 4;
            if (p >= 4500 && p <= 13500) w |= 8;
        }
        x->Gamepad.wButtons = w;
        x->Gamepad.sThumbLX = sony_stick(id, 0, 0);
        x->Gamepad.sThumbLY = sony_stick(id, 1, 1);
        x->Gamepad.sThumbRX = sony_stick(id, 2, 0);
        x->Gamepad.sThumbRY = sony_stick(id, 3, 1);
        x->Gamepad.bLeftTrigger = sony_trigger(id, 4);
        x->Gamepad.bRightTrigger = sony_trigger(id, 5);
        pads_ok[slot] = 1;
        static int said;
        if (!said++) hlog("entrada: controle PlayStation (%04x:%04x, joystick %d) usado como PAD%d",
                          j->caps.wMid, j->caps.wPid, id, slot + 1);
        slot++;
    }
}

static float joy_axis_centred(int id, int k) {
    float v = joy_axis(id, k);
    if (id >= 0 && id < 16 && joy_rest_ok[id])
        return input_centre_axis(v, joy_centre[id][k]);
    return v;
}

static int joy_is_wheel(const joy_t *j) {
    if (!j || j->ok != 1) return 0;
    if (j->caps.wNumAxes < 2) return 0;
    char n[40]; strncpy(n, j->caps.szPname, sizeof n - 1); n[sizeof n - 1] = 0;
    for (char *c = n; *c; c++) *c = (char)tolower((unsigned char)*c);
    if (strstr(n, "wheel") || strstr(n, "steer") || strstr(n, "racing") ||
        strstr(n, "t150") || strstr(n, "g29") || strstr(n, "g920") ||
        strstr(n, "g923") || strstr(n, "fanatec"))
        return 1;
    if (j->caps.wMid == 0x054C) return 0;               // PlayStation pads
    if (strstr(n, "gamepad") || strstr(n, "controller") || strstr(n, "xbox") ||
        strstr(n, "dualshock") || strstr(n, "dualsense"))
        return 0;
    /* Known wheel vendors, but generic "Wine joystick driver" names are shared
     * with their gamepads: a wheel's winmm caps expose <= 4 axes. */
    if (j->caps.wMid == 0x044F || j->caps.wMid == 0x046D ||
        j->caps.wMid == 0x0EB7 || j->caps.wMid == 0x0F0D ||
        j->caps.wMid == 0x0B65)
        return j->caps.wNumAxes <= 4;
    return 0;
}

static int detect_wheel(void) {
    for (int id = 0; id < 16; id++) {
        joy_poll(id);
        if (joy_is_wheel(&joys[id])) return 1;
    }
    return 0;
}

static float pad_axis(const XST *x, int k) {
    switch (k) {
    case 0: return x->Gamepad.sThumbLX / 32767.f;
    case 1: return x->Gamepad.sThumbLY / 32767.f;
    case 2: return x->Gamepad.sThumbRX / 32767.f;
    case 3: return x->Gamepad.sThumbRY / 32767.f;
    case 4: return x->Gamepad.bLeftTrigger / 255.f;
    default: return x->Gamepad.bRightTrigger / 255.f;
    }
}

static float dz(float v) { // zona morta em meio-eixo 0..1
    float d = deadzone_pct / 100.f;
    if (v <= d) return 0;
    return (v - d) / (1 - d);
}

// valor da binding: meio-eixo/curso/botão -> 0..1 ; eixo inteiro -> -1..1 (em *full)
static float eval(const binding *b, int focused, float *full, int *has_full, int ignore_pad_full) {
    switch (b->type) {
    case BT_KEY: return (focused && (GetAsyncKeyState(b->idx) & 0x8000)) ? 1.f : 0.f;
    case BT_PADBTN:
    case BT_PADAXIS: {
        float best = 0;
        for (int u = 0; u < 4; u++) {
            if (!pads_ok[u] || (b->dev && b->dev - 1 != u)) continue;
            if (b->type == BT_PADBTN) { if (pads_st[u].Gamepad.wButtons & b->idx) best = 1; continue; }
            float v = pad_axis(&pads_st[u], b->idx);
            if (b->mode == 2) {
                if (ignore_pad_full) continue;
                float a = input_full_axis(v * b->dir, deadzone_pct / 100.f);
                if (fabsf(a) > fabsf(*full)) { *full = a; *has_full = 1; }
            } else {
                float h = b->idx >= 4 ? dz(v) : dz(v * b->dir);
                if (h > best) best = h;
            }
        }
        return best;
    }
    case BT_JOYBTN: joy_poll(b->dev); return (joys[b->dev & 15].ok == 1 && (joys[b->dev & 15].st.dwButtons >> b->idx) & 1) ? 1.f : 0.f;
    case BT_JOYPOV: {
        joy_poll(b->dev); joy_t *j = &joys[b->dev & 15];
        if (j->ok != 1) return 0;
        DWORD p = j->st.dwPOV; if (p == JOY_POVCENTERED || p > 36000) return 0;
        int dirs[4] = { p >= 31500 || p <= 4500, p >= 4500 && p <= 13500, p >= 13500 && p <= 22500, p >= 22500 && p <= 31500 };
        return dirs[b->idx] ? 1.f : 0.f;
    }
    case BT_JOYAXIS: {
        joy_poll(b->dev);
        int id = b->dev & 15;
        if (joys[id].ok != 1) return 0;
        float v = joy_axis(id, b->idx);
        if (b->mode == 2) {
            if (b->is_default && !joy_is_wheel(&joys[id]) && prefer_wheel) return 0;
            if (ignore_pad_full && !joy_is_wheel(&joys[id]) && prefer_wheel && has_wheel) return 0;
            float a = input_full_axis(joy_axis_centred(id, b->idx) * b->dir, deadzone_pct / 100.f);
            if (fabsf(a) > fabsf(*full)) { *full = a; *has_full = 1; }
            return 0;
        }
        if (b->mode == 1) {
            /* Full-course pedals are rest-calibrated wheel axes. With
             * PreferWheel on, do not let a gamepad/joystick duplicate drive
             * the pedals from its stick; PreferWheel=0 allows any joystick. */
            if (prefer_wheel && !joy_is_wheel(&joys[id])) return 0;
            float rest = joy_rest_ok[id] ? joy_rest[id][b->idx] : input_pedal_rest(v);
            int dir = b->dir == -1 ? -1 : b->dir == 2 ? 1 : 0;
            return input_dz(input_pedal_travel_dir(v, rest, dir), deadzone_pct / 100.f);
        }
        return dz(v * b->dir);
    }
    }
    return 0;
}

static float action(int a, int focused, float *full, int *has_full, float *digital) {
    float best = 0, f = 0, dig = 0; int hf = 0;
    int ignore_pad_full = prefer_wheel && has_wheel &&
        (a == A_STEER || a == A_STEER_L || a == A_STEER_R);
    for (int i = 0; i < nbinds[a]; i++) {
        const binding *b = &binds[a][i];
        float v = eval(b, focused, &f, &hf, ignore_pad_full);
        // digital sources (keys, pad/joystick buttons, POV) feed the pedal ramp
        if (b->type == BT_KEY || b->type == BT_PADBTN || b->type == BT_JOYBTN || b->type == BT_JOYPOV) {
            if (v > dig) dig = v;
        } else if (v > best) best = v;
    }
    if (full) { *full = f; *has_full = hf; }
    if (digital) *digital = dig;
    return best;
}

// -------------------------------------------------- learn analog calibration
// F10 snapshots the wheel's observed min/max and projects the travel onto the
// cabinet spans, then writes the six [Analog] values. The guest's Test Mode
// Analog page writes the same fields into its record; `run.py analog
// from-record` imports them here, and both feed analog_cal_steer/pedal above.
static int learn_wheel_id(void) {
    for (int id = 0; id < 16; id++) {
        joy_poll(id);
        if (joys[id].ok == 1 && joy_is_wheel(&joys[id])) return id;
    }
    return -1;
}

static int learn_axis_for(int a, int dev, int mode, int fallback) {
    for (int i = 0; i < nbinds[a]; i++) {
        binding *b = &binds[a][i];
        if (b->type == BT_JOYAXIS && (b->dev & 15) == dev && (mode < 0 || b->mode == mode))
            return b->idx;
    }
    return fallback;
}

static void analog_save_ini(const analog_cal *c) {
    struct { const char *key; unsigned value; } kv[] = {
        {"WheelCenter", c->wheel_center}, {"WheelMax", c->wheel_max},
        {"AccelCenter", c->accel_center}, {"AccelMax", c->accel_max},
        {"BrakeCenter", c->brake_center}, {"BrakeMax", c->brake_max},
    };
    for (int i = 0; i < (int)(sizeof kv / sizeof kv[0]); i++) {
        char v[16];
        snprintf(v, sizeof v, "%u", kv[i].value);
        WritePrivateProfileStringA("Analog", kv[i].key, v, g_ini);
    }
    WritePrivateProfileStringA(NULL, NULL, NULL, g_ini);   // flush the cache
}

static void analog_learn_axis(int id, int action, int mode, int fallback,
                              int axis, analog_cal *c, int *learned) {
    char err[128];
    analog_cal next = *c;
    int ax = learn_axis_for(action, id, mode, fallback);
    int mn = (int)(joy_min[id][ax] * 32767.f);
    int mx = (int)(joy_max[id][ax] * 32767.f);

    if (!analog_cal_learn_axis(c, axis, mn, mx, &next, err, sizeof err)) {
        hlog("calibracao: %s: %s", axis == ANALOG_AXIS_WHEEL ? "volante"
             : axis == ANALOG_AXIS_ACCEL ? "acelerador" : "freio", err);
        return;
    }
    *c = next;
    (*learned)++;
    hlog("calibracao: %s eixo %d faixa %d..%d -> %u/%u",
         axis == ANALOG_AXIS_WHEEL ? "volante"
         : axis == ANALOG_AXIS_ACCEL ? "acelerador" : "freio",
         ax, mn, mx,
         axis == ANALOG_AXIS_WHEEL ? c->wheel_center
         : axis == ANALOG_AXIS_ACCEL ? c->accel_center : c->brake_center,
         axis == ANALOG_AXIS_WHEEL ? c->wheel_max
         : axis == ANALOG_AXIS_ACCEL ? c->accel_max : c->brake_max);
}

static void analog_learn(void) {
    analog_cal c = g_cal;
    int learned = 0;
    int id = learn_wheel_id();

    if (id < 0) {
        hlog("calibracao: nenhum volante winmm encontrado; nada aprendido");
        return;
    }
    analog_learn_axis(id, A_STEER, 2, 0, ANALOG_AXIS_WHEEL, &c, &learned);
    if (pedal_mode == PEDALS_COMBINED) {
        hlog("calibracao: pedais combinados; so o volante foi aprendido");
    } else {
        analog_learn_axis(id, A_GAS, 1, 1, ANALOG_AXIS_ACCEL, &c, &learned);
        analog_learn_axis(id, A_BRAKE, 1, 2, ANALOG_AXIS_BRAKE, &c, &learned);
    }
    if (!learned) {
        hlog("calibracao: nada aprendido; mova o volante e os pedais por todo o curso antes do F10");
        return;
    }
    analog_save_ini(&c);
    g_cal = c;
    config_load();
    hlog("calibracao analogica salva: volante %u/%u acelerador %u/%u freio %u/%u",
         c.wheel_center, c.wheel_max, c.accel_center, c.accel_max,
         c.brake_center, c.brake_max);
}

void input_init(void) {
    const char *dlls[] = { "xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll" };
    for (int i = 0; i < 3 && !pXInputGetState; i++) {
        HMODULE m = LoadLibraryA(dlls[i]);
        if (m) pXInputGetState = (void*)GetProcAddress(m, "XInputGetState");
    }
    for (int i = 0; i < 16; i++) joys[i].ok = -1;
    hlog("XInput: %s, joysticks winmm: %u", pXInputGetState ? "ok" : "indisponivel", joyGetNumDevs());
}

static int foreground(void) {
    DWORD pid = 0; HWND w = GetForegroundWindow();
    if (!w) return 1;
    GetWindowThreadProcessId(w, &pid);
    return pid == GetCurrentProcessId();
}

void input_poll(input_state *s) {
    memset(s, 0, sizeof *s);
    maybe_reload();
    EnterCriticalSection(&cfg_cs);
    static int kb_steer; // posição do volante pelo teclado (-32767..32767)
    for (int u = 0; u < 4; u++) pads_ok[u] = pXInputGetState && pXInputGetState(u, &pads_st[u]) == 0;
    sony_fill();
    has_wheel = prefer_wheel && detect_wheel();
    int fg = only_focus ? foreground() : 1;
    float val[A_COUNT] = {0}; float steer_full = 0; int has_full = 0;
    float digital[A_COUNT] = {0};
    for (int a = 0; a < A_COUNT; a++) {
        float f = 0; int hf = 0;
        val[a] = action(a, fg, &f, &hf, &digital[a]);
        if (hf && fabsf(f) > fabsf(steer_full) && (a == A_STEER || a == A_STEER_L || a == A_STEER_R)) { steer_full = f; has_full = 1; }
    }
    if (pedal_mode == PEDALS_COMBINED) {
        int id = combined_joy;
        joy_poll(id);
        if (joys[id].ok == 1 && combined_axis >= 0 && combined_axis < 6) {
            float v = joy_axis(id, combined_axis);
            float rest = combined_rest_set ? combined_rest
                         : (joy_rest_ok[id] ? joy_rest[id][combined_axis] : input_pedal_rest(v));
            float cg, cb;
            input_combined_pedals(v, rest, combined_invert, &cg, &cb);
            float g = input_dz(cg, deadzone_pct / 100.f);
            float b = input_dz(cb, deadzone_pct / 100.f);
            if (g > val[A_GAS]) val[A_GAS] = g;
            if (b > val[A_BRAKE]) val[A_BRAKE] = b;
        }
    }
    // Keyboard/button pedals ramp on the TP sensitivity scale (1..255);
    // wheel pedal axes, triggers and the combined axis stay direct.
    static float pedal_ramp[2]; // 0 = gas, 1 = brake
    for (int p = 0; p < 2; p++) {
        int a = p ? A_BRAKE : A_GAS;
        pedal_ramp[p] = input_pedal_step(pedal_ramp[p], digital[a] > 0.5f, pedal_sens);
        if (pedal_ramp[p] > val[a]) val[a] = pedal_ramp[p];
    }
    int on[A_COUNT];
    for (int a = 0; a < A_COUNT; a++) on[a] = val[a] > 0.5f;

    // modo de teste automático (variável de ambiente MKDX_AUTOPLAY=1): fichas, botões e acelerador
    static int autoplay = -1, autocard, autocoin; static DWORD t0;
    if (autoplay < 0) { char e[8]; autoplay = GetEnvironmentVariableA("MKDX_AUTOPLAY", e, sizeof e) > 0;
        autocard = GetEnvironmentVariableA("MKDX_AUTOCARD", e, sizeof e) > 0;
        autocoin = GetEnvironmentVariableA("MKDX_AUTOCOIN", e, sizeof e) > 0; t0 = GetTickCount(); }
    // F10 ([Analog] LearnKey) or MKDX_CALIBRATE_AT_MS: learn the analog span.
    // The write runs after the config lock is released (config_load re-enters it).
    {
        static int latch, scripted;
        if (learn_key && fg && (GetAsyncKeyState(learn_key) & 0x8000)) {
            if (!latch) { latch = 1; learn_pending = 1; }
        } else latch = 0;
        if (!scripted) {
            char e[32] = "";
            if (GetEnvironmentVariableA("MKDX_CALIBRATE_AT_MS", e, sizeof e) > 0 &&
                GetTickCount() - t0 >= (DWORD)strtoul(e, NULL, 10)) {
                scripted = 1;
                learn_pending = 1;
            }
        }
    }
    if (autocoin) {   // teste da janela do Banapass: uma ficha aos 75 s e Start
        DWORD t = GetTickCount() - t0;
        if (t > 75000 && t < 75300) on[A_COIN] = 1;
        if (t > 80000 && t < 80300) on[A_START] = 1;
    }
    if (autocard) {   // teste do Banapass: ficha, depois cartão a cada 3 s; botões só bem depois
        DWORD t = GetTickCount() - t0;
        if (t % 8000 < 300 && t < 150000) on[A_COIN] = 1;
        if (t > 3000 && t % 3000 < 400) on[A_CARD] = 1;
        if (t > 170000) { DWORD ph = (t - 170000) % 1500; if (ph < 200) on[A_ITEM] = 1; val[A_GAS] = 1; }
    }
    // MKDX_TEST_HOLD_AT_MS="inicio:duracao": segura o Teste (F1) por uma janela.
    // O Test Mode exige a amostra bruta alta por 360 quadros (~6 s), entao um
    // toque nunca entra no menu; isto reproduz o operador segurando a chave.
    static long test_hold_at = -2, test_hold_len;
    if (test_hold_at == -2) {
        char e[32] = "";
        test_hold_at = -1;
        if (GetEnvironmentVariableA("MKDX_TEST_HOLD_AT_MS", e, sizeof e) > 0) {
            char *end = NULL;
            test_hold_at = strtol(e, &end, 10);
            test_hold_len = end && *end == ':' ? strtol(end + 1, NULL, 10) : 10000;
        }
    }
    if (test_hold_at >= 0) {
        DWORD t = GetTickCount() - t0;
        if (t >= (DWORD)test_hold_at && t < (DWORD)(test_hold_at + test_hold_len)) on[A_TEST] = 1;
        else if (!(test_hold_len > 0)) on[A_TEST] = 1;
    }
    // MKDX_TEST_KEYS_AT_MS="tempo:tecla[:duracao],..." (ou [Test] KeysAtMs no
    // mkdxhook.ini): pulsa acoes com o Test Mode aberto. Entrar exige segurar
    // Teste ~6 s; o menu le os bytes de borda das setas/enter enquanto Teste
    // continua pressionado e sai quando Teste e solto (o destrutor salva o
    // registro). Por isso os passos sao pulsos curtos por tempo (150-300 ms;
    // segurar ~20 quadros dispara auto-repeat) e o Teste fica preso ate o fim.
    static input_pulse key_pulses[32];
    static int n_key_pulses = -1;
    static const char *const key_names[] = { "up", "down", "left", "right", "enter", "test", "service",
        "item", "start", "coin", "card", "mario", "b1", "b2", "b3" };
    static const int key_actions[] = { A_UP, A_DOWN, A_LEFT, A_RIGHT, A_B1, A_TEST, A_SERVICE,
        A_ITEM, A_START, A_COIN, A_CARD, A_MARIO, A_B1, A_B2, A_B3 };
    if (n_key_pulses < 0) {
        char e[512] = "";
        n_key_pulses = 0;
        if (!GetEnvironmentVariableA("MKDX_TEST_KEYS_AT_MS", e, sizeof e) || !e[0])
            cfg_str("Test", "KeysAtMs", "", e, sizeof e);
        if (e[0]) {
            n_key_pulses = input_schedule_parse(e, key_names, (int)(sizeof key_names / sizeof key_names[0]),
                                               key_pulses, (int)(sizeof key_pulses / sizeof key_pulses[0]));
            hlog("teste: agenda do Test Mode: %d pulso(s) de \"%s\"", n_key_pulses, e);
        }
    }
    if (n_key_pulses > 0) {
        DWORD t = GetTickCount() - t0;
        for (int k = 0; k < (int)(sizeof key_names / sizeof key_names[0]); k++)
            if (input_schedule_active(key_pulses, n_key_pulses, k, t)) on[key_actions[k]] = 1;
    }
    if (autoplay) {
        DWORD t = GetTickCount() - t0;
        if (t % 8000 < 300) on[A_COIN] = 1;
        if (t > 7000) {
            DWORD ph = (t - 7000) % 1500;
            if (ph < 200) on[A_ITEM] = 1;
            else if (ph >= 700 && ph < 900) on[A_START] = 1;
            val[A_GAS] = 1;
        }
    }
    // Pausa: Start + Select(ficha) juntos -> avisa o servidor local, que pausa o jogo e pergunta
    // se quer continuar ou sair. A ficha é atrasada 150 ms para o combo não inserir crédito.
    static int pause_on = -1; static DWORD pause_chk;
    if (pause_on < 0 || GetTickCount() - pause_chk > 2000) { pause_on = cfg_int("Options", "PauseCombo", 1); pause_chk = GetTickCount(); }
    if (pause_on) {
        static int latch; static DWORD coin_since, coin_pulse_until; static int coin_sent;
        DWORD now = GetTickCount();
        int combo = on[A_START] && on[A_COIN];
        if (combo && !latch) { latch = 1; ffb_stop(); server_notify("/mkdx/pause"); }
        if (latch) {
            if (!on[A_START] && !on[A_COIN]) latch = 0;
            on[A_START] = 0; on[A_COIN] = 0; coin_since = 0; coin_sent = 1;
        } else if (on[A_COIN]) {
            if (!coin_since) { coin_since = now ? now : 1; coin_sent = 0; }
            if (now - coin_since < 150) on[A_COIN] = 0; else coin_sent = 1;
        } else {
            if (coin_since && !coin_sent) coin_pulse_until = now + 120;   // toque rápido: entrega depois
            coin_since = 0;
            if (now < coin_pulse_until) on[A_COIN] = 1;
        }
    }
    s->test = on[A_TEST]; s->service = on[A_SERVICE]; s->coin1 = on[A_COIN]; s->card = on[A_CARD];
    for (int a = 0; a < A_COUNT; a++)
        if (on[a] && map_byte[a] >= 0) s->p1[map_byte[a]] |= 1 << map_bit[a];

    // volante: eixo analógico tem prioridade; senão, botões esquerda/direita com rampa suave
    float dl = val[A_STEER_L], dr = val[A_STEER_R];
    int target = (int)((dr - dl) * 32767);
    int step = steer_sens * 1000;
    if (kb_steer < target) kb_steer = kb_steer + step > target ? target : kb_steer + step;
    else if (kb_steer > target) kb_steer = kb_steer - step < target ? target : kb_steer - step;
    int steer = has_full ? (int)(steer_full * 32767) : kb_steer;
    // The guest ships its own factory calibration (L_0084F510 at 0x0084F510,
    // normalised as (v - low) / span): steering spans 0x0FFE..0xF000 about a
    // centre of exactly 0x7FFF, and both pedals rest at 0xA000 and reach
    // 0xD000. Centring on 0x8000 trips the guest's own "centred?" test, and a
    // pedal at 0 reads as full throttle. [Analog] can narrow or shift those
    // spans (the Test Mode Analog page values, learned with F10 or imported
    // with `run.py analog from-record`); the defaults are the cabinet record.
    int sv = (int)analog_cal_steer(&g_cal, steer / 32767.f);
    int gv = (int)analog_cal_pedal(g_cal.accel_center, g_cal.accel_max,
                                  inv_gas ? 1.f - val[A_GAS] : val[A_GAS]);
    int bv = (int)analog_cal_pedal(g_cal.brake_center, g_cal.brake_max,
                                  inv_brake ? 1.f - val[A_BRAKE] : val[A_BRAKE]);
    for (int k = 0; k < 8; k++) s->analog[k] = 0x7FFF;
    s->analog[ch_steer] = sv;
    s->analog[ch_gas] = gv;
    s->analog[ch_brake] = bv;
    if (input_log) {
        static DWORD log_at;
        DWORD now = GetTickCount();
        if (now - log_at >= 1000) {
            log_at = now;
            char buf[512]; int off = 0;
            off += snprintf(buf + off, sizeof buf - off, "input: steer=%d gas=%d brake=%d wheel=%d",
                            steer, gv, bv, has_wheel);
            for (int id = 0; id < 16 && off < (int)sizeof buf - 80; id++) {
                joy_poll(id);
                if (joys[id].ok != 1) continue;
                off += snprintf(buf + off, sizeof buf - off, " joy%d[", id);
                for (int k = 0; k < 6 && off < (int)sizeof buf - 30; k++)
                    off += snprintf(buf + off, sizeof buf - off, "%s%.2f", k ? "," : "", joy_axis(id, k));
                off += snprintf(buf + off, sizeof buf - off, "]");
            }
            hlog("%s", buf);
        }
    }
    LeaveCriticalSection(&cfg_cs);
    if (learn_pending) { learn_pending = 0; analog_learn(); }
}
