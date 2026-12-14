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
    "PAD:LX", "KEY:LEFT", "KEY:RIGHT", "KEY:UP, PAD:RT", "KEY:DOWN, PAD:LT", "KEY:SPACE, PAD:A", "KEY:ENTER, PAD:START",
    "KEY:5, PAD:BACK", "KEY:F1", "KEY:F2", "KEY:F3, PAD:LB", "KEY:W, PAD:DPAD_UP", "KEY:S, PAD:DPAD_DOWN",
    "KEY:A, PAD:DPAD_LEFT", "KEY:D, PAD:DPAD_RIGHT", "KEY:Q, PAD:B", "", "KEY:R, PAD:Y", "KEY:E, PAD:X" };

enum { BT_KEY, BT_PADBTN, BT_PADAXIS, BT_JOYBTN, BT_JOYAXIS, BT_JOYPOV };
// modo de eixo: 0 = meio-eixo (+/-), 1 = curso completo (pedal), 2 = eixo inteiro (volante)
typedef struct { int type, dev, idx, dir, mode; } binding;
#define MAXB 8
static binding binds[A_COUNT][MAXB];
static int nbinds[A_COUNT];

static int ch_steer, ch_gas, ch_brake, deadzone_pct, steer_sens, only_focus, inv_gas, inv_brake;
static int map_byte[A_COUNT], map_bit[A_COUNT];
static FILETIME ini_time;
static CRITICAL_SECTION cfg_cs; static int sony_pads = -1;
static int cfg_cs_init;

int cfg_int(const char *sec, const char *key, int def) { return GetPrivateProfileIntA(sec, key, def, g_ini); }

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
            else if (*p == '~') { b->mode = 1; if (p[1] == '-') b->dir = -1; }
            else { b->mode = 2; if (*p == '!') b->dir = -1; }
            return b->idx >= 0 && b->idx < 6;
        }
    }
    return 0;
}

static void load_bindings(void) {
    for (int a = 0; a < A_COUNT; a++) {
        char v[512]; GetPrivateProfileStringA("Bindings", anames[a], adef[a], v, sizeof v, g_ini);
        nbinds[a] = 0;
        for (char *t = strtok(v, ","); t && nbinds[a] < MAXB; t = strtok(NULL, ","))
            if (parse_binding(t, &binds[a][nbinds[a]])) nbinds[a]++;
    }
}

void config_load(void) {
    if (!cfg_cs_init) { InitializeCriticalSection(&cfg_cs); cfg_cs_init = 1; }
    EnterCriticalSection(&cfg_cs);
    load_bindings();
    sony_pads = -1;
    ch_steer = cfg_int("Analog", "SteerChannel", 0);
    ch_gas = cfg_int("Analog", "GasChannel", 1);
    ch_brake = cfg_int("Analog", "BrakeChannel", 2);
    deadzone_pct = cfg_int("Analog", "DeadzonePercent", 12);
    steer_sens = cfg_int("Analog", "KeyboardSteerSpeed", 6);
    only_focus = cfg_int("General", "InputOnlyWhenFocused", 1);
    inv_gas = cfg_int("Analog", "InvertGas", 0);
    inv_brake = cfg_int("Analog", "InvertBrake", 0);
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
    hlog("config: %d bindings carregados (volante=ch%d acelerador=ch%d freio=ch%d)", n, ch_steer, ch_gas, ch_brake);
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
        j->ok = joyGetDevCapsA(id, &j->caps, sizeof j->caps) == JOYERR_NOERROR;
    }
    if (!j->ok) return;
    j->st.dwSize = sizeof j->st; j->st.dwFlags = JOY_RETURNALL;
    if (joyGetPosEx(id, &j->st) != JOYERR_NOERROR) j->ok = 0;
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

// Curso do pedal na calibração do proprio jogo: repouso 0xA000, fundo 0xD000.
static int pedal_u16(float v, int invert) {
    if (v < 0) v = 0; else if (v > 1) v = 1;
    if (invert) v = 1.f - v;
    int u = 0xA000 + (int)(v * 12288.0f + .5f);   // 0x3000 = 12288
    return u > 0xD000 ? 0xD000 : u;
}

// valor da binding: meio-eixo/curso/botão -> 0..1 ; eixo inteiro -> -1..1 (em *full)
static float eval(const binding *b, int focused, float *full, int *has_full) {
    switch (b->type) {
    case BT_KEY: return (focused && (GetAsyncKeyState(b->idx) & 0x8000)) ? 1.f : 0.f;
    case BT_PADBTN:
    case BT_PADAXIS: {
        float best = 0;
        for (int u = 0; u < 4; u++) {
            if (!pads_ok[u] || (b->dev && b->dev - 1 != u)) continue;
            if (b->type == BT_PADBTN) { if (pads_st[u].Gamepad.wButtons & b->idx) best = 1; continue; }
            float v = pad_axis(&pads_st[u], b->idx);
            if (b->mode == 2) { v *= b->dir; float a = fabsf(v) <= deadzone_pct / 100.f ? 0 : v; if (fabsf(a) > fabsf(*full)) { *full = a; *has_full = 1; } }
            else { float h = b->idx >= 4 ? dz(v) : dz(v * b->dir); if (h > best) best = h; }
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
        if (joys[b->dev & 15].ok != 1) return 0;
        float v = joy_axis(b->dev & 15, b->idx);
        if (b->mode == 2) { v *= b->dir; float a = fabsf(v) <= deadzone_pct / 100.f ? 0 : v; if (fabsf(a) > fabsf(*full)) { *full = a; *has_full = 1; } return 0; }
        if (b->mode == 1) { float f = (v * b->dir + 1) / 2; return dz(f); }
        return dz(v * b->dir);
    }
    }
    return 0;
}

static float action(int a, int focused, float *full, int *has_full) {
    float best = 0, f = 0; int hf = 0;
    for (int i = 0; i < nbinds[a]; i++) { float v = eval(&binds[a][i], focused, &f, &hf); if (v > best) best = v; }
    if (full) { *full = f; *has_full = hf; }
    return best;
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
    int fg = only_focus ? foreground() : 1;
    float val[A_COUNT] = {0}; float steer_full = 0; int has_full = 0;
    for (int a = 0; a < A_COUNT; a++) {
        float f = 0; int hf = 0;
        val[a] = action(a, fg, &f, &hf);
        if (hf && fabsf(f) > fabsf(steer_full) && (a == A_STEER || a == A_STEER_L || a == A_STEER_R)) { steer_full = f; has_full = 1; }
    }
    int on[A_COUNT];
    for (int a = 0; a < A_COUNT; a++) on[a] = val[a] > 0.5f;

    // modo de teste automático (variável de ambiente MKDX_AUTOPLAY=1): fichas, botões e acelerador
    static int autoplay = -1, autocard, autocoin; static DWORD t0;
    if (autoplay < 0) { char e[8]; autoplay = GetEnvironmentVariableA("MKDX_AUTOPLAY", e, sizeof e) > 0;
        autocard = GetEnvironmentVariableA("MKDX_AUTOCARD", e, sizeof e) > 0;
        autocoin = GetEnvironmentVariableA("MKDX_AUTOCOIN", e, sizeof e) > 0; t0 = GetTickCount(); }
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
        if (combo && !latch) { latch = 1; server_notify("/mkdx/pause"); }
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
    // pedal at 0 reads as full throttle.
    int sv = 0x7FFF + (int)((long long)steer * 0x7001 / 32767);
    if (sv < 0x0FFE) sv = 0x0FFE; else if (sv > 0xF000) sv = 0xF000;
    int gv = pedal_u16(val[A_GAS], inv_gas), bv = pedal_u16(val[A_BRAKE], inv_brake);
    for (int k = 0; k < 8; k++) s->analog[k] = 0x7FFF;
    s->analog[ch_steer & 7] = sv;
    s->analog[ch_gas & 7] = gv;
    s->analog[ch_brake & 7] = bv;
    LeaveCriticalSection(&cfg_cs);
}
