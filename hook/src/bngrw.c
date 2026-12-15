// Leitor Banapass emulado (exports do bngrw.dll, convenção stdcall 32-bit).
// Semântica (engenharia reversa do MK_AGP3_FINAL.exe 1.18.16):
//   IsCmdExec(u) = 1 enquanto um comando (espera de cartão) está em andamento, 0 se ocioso.
//   ReqWaitTouch  = 1 se aceitou; quando um cartão é lido chama cb(0, 0, dados[168], ctx).
//   ReqCancel     = 1, encerra a espera.
#include "hook.h"
#include <string.h>

extern int call_cb3(void *fn, int a, int b, void *c);
extern int call_cb4(void *fn, int a, int b, void *c, void *d);

typedef struct { void *fn; void *arg; int delay; } cbjob;
static DWORD WINAPI cb_thread(LPVOID p) {
    cbjob *j = p; Sleep(j->delay);
    call_cb3(j->fn, 0, 0, j->arg);
    free(j); return 0;
}
static void async_cb(void *fn, void *arg) {
    if (!fn) return;
    cbjob *j = malloc(sizeof *j); j->fn = fn; j->arg = arg; j->delay = 50;
    CloseHandle(CreateThread(NULL, 0, cb_thread, j, 0, NULL));
}

static volatile LONG waiting[8];
static volatile LONG card_armed;
static void *wait_cb[8], *wait_ctx[8];
static volatile LONG gen[8];

static void card_data(uint8_t *d) {
    static const uint8_t base[168] = {
        0x01,0x01,0x00,0x00,0x04,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x92,0x2E,0x58,0x32,0x00,0x00,0x00,0x00,
        0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x7F,0x5C,0x97,0x44,0xF0,0x88,0x04,0x00,0x43,0x26,0x2C,0x33,
        0x00,0x04,0x06,0x10 };
    memcpy(d, base, sizeof base);
    char access[24], chip[40];
    GetPrivateProfileStringA("Card", "AccessCode", "30764352518498791337", access, sizeof access, g_ini);
    GetPrivateProfileStringA("Card", "ChipId", "7F5C9744F111111143262C3300040610", chip, sizeof chip, g_ini);
    size_t cl = strlen(chip) + 1; if (cl > 0x50 - 0x2C) cl = 0x50 - 0x2C;
    memcpy(d + 0x2C, chip, cl);
    memcpy(d + 0x50, access, strlen(access) + 1);
    memcpy(d + 0x78, "NBGIC6\0\0\xFA\xE9\x69\x00\xF6\x03", 14);
}

typedef struct { int unit; LONG g; } waitjob;
// O configurador pode "encostar" o cartão: ele incrementa [Card] InsertRequest no .ini.
static int insert_seen = -1;
static int insert_requested(void) {
    int v = GetPrivateProfileIntA("Card", "InsertRequest", 0, g_ini);
    if (insert_seen < 0) insert_seen = v;
    if (v != insert_seen) { insert_seen = v; return 1; }
    return 0;
}
static DWORD WINAPI wait_thread(LPVOID p) {
    waitjob j = *(waitjob*)p; free(p);
    int tick = 0; DWORD last = GetTickCount();
    while (waiting[j.unit] && gen[j.unit] == j.g) {
        input_state in; input_poll(&in);
        // Um cartão lido logo que a tela começa, ou logo depois que o jogo volta de uma pausa (a
        // janela de escolha pausa o processo), é ignorado e a tela trava. Só entrega depois de
        // ~3 s seguidos com o jogo rodando: um salto no relógio (pausa) zera a contagem.
        DWORD now = GetTickCount();
        if (now - last > 400) tick = 0;
        last = now;
        int ready = ++tick > 100;
        int gui = (ready && tick % 10 == 0) ? insert_requested() : 0;
        if (!ready) in.card = 0;
        if ((in.card || gui) && j.unit == 0) {
            uint8_t d[168]; card_data(d);
            char nm[64]; GetPrivateProfileStringA("Card", "Name", "", nm, sizeof nm, g_ini);
            hlog("Banapass: cartao inserido (%s)%s", nm, gui ? " pelo configurador" : "");
            InterlockedExchange(&waiting[j.unit], 0);
            card_armed = 0;
            server_notify("/mkdx/cardinserted");
            call_cb4(wait_cb[j.unit], 0, 0, d, wait_ctx[j.unit]);
            break;
        }
        Sleep(30);
    }
    return 0;
}

// Janela de escolha do cartão. O leitor espera um toque em dois momentos: na atração (um cartão ali
// só manda o link para o celular, "アトラクトURLフェイズ") e logo depois que a partida começa
// ("プレイ開始します"), na tela "toque o seu Banapassport" com o cronômetro — esse é o login.
// A janela abre nesse segundo momento; o jogo fica pausado enquanto ela está aberta e o cartão
// escolhido é "encostado" assim que ele volta.
static volatile DWORD armed_at;
void card_game_said(const char *s) {
    static const char play_start[] = "\x83\x76\x83\x8c\x83\x43\x8a\x4a\x8e\x6e\x82\xb5\x82\xdc\x82\xb7";  // プレイ開始します
    if (strstr(s, play_start)) { armed_at = GetTickCount() | 1; card_armed = 1; }
}
static DWORD WINAPI prompt_thread(LPVOID p) {
    for (;;) {
        Sleep(100);
        if (!card_armed) continue;
        DWORD now = GetTickCount();
        if (now - armed_at > 60000) { card_armed = 0; continue; }       // a tela do cartão não veio
        if (waiting[0] && now - armed_at > 400) {                       // o leitor está esperando o login
            card_armed = 0;
            if (GetPrivateProfileIntA("Options", "CardPicker", 1, g_ini)) {
                hlog("Banapass: o jogo pediu o cartao, abrindo a janela de escolha");
                ffb_stop();                         // the host suspends the game while the window is open
                server_notify("/mkdx/cardprompt");
            } else hlog("Banapass: o jogo pediu o cartao");
        }
    }
    return 0;
}

int __stdcall BngRwInit(void) {
    hlog("BngRwInit"); insert_requested();
    CloseHandle(CreateThread(NULL, 0, prompt_thread, NULL, 0, NULL));
    return 0;
}
void __stdcall BngRwFin(void) { hlog("BngRwFin"); }
int __stdcall BngRwAttach(int a, char *b, int c, int d, void *cb, void *arg) {
    hlog("BngRwAttach(%d, %s, %d, %d)", a, b ? b : "", c, d);
    async_cb(cb, arg); return 1;
}
int __stdcall BngRwDevReset(int a, void *cb, void *arg) { hlog("BngRwDevReset(%d)", a); async_cb(cb, arg); return 1; }
int __stdcall BngRwSetLedPower(int a, int b, int c) { return 0; }
int __stdcall BngRwReqLed(int a, int b, int c, int d) { return 1; }
int __stdcall BngRwReqBeep(int a, int b, int c, int d) { return 1; }
int __stdcall BngRwReqCancel(int a) {
    if (a < 0 || a > 7) return -100;
    if (waiting[a]) hlog("BngRwReqCancel(%d)", a);
    InterlockedIncrement(&gen[a]);              // invalida o job pendente (URL inclusive)
    InterlockedExchange(&waiting[a], 0);
    return 1;
}
int __stdcall BngRwIsCmdExec(int a) { return (a >= 0 && a < 8 && waiting[a]) ? 1 : 0; }
typedef struct { void *fn; void *arg; int unit; LONG gen; } urljob;
static DWORD WINAPI url_thread(LPVOID p) {
    urljob *j = p; Sleep(50);
    // So entrega se ninguem cancelou nem comecou outro comando na mesma unidade.
    if (gen[j->unit] == j->gen) {
        InterlockedExchange(&waiting[j->unit], 0);
        // O jogo so avanca do estado 4 para o 5 quando este callback grava o
        // resultado em [param] e 1 em [param+4].
        call_cb3(j->fn, j->unit, 0, j->arg);
    }
    free(j); return 0;
}
int __stdcall BngRwReqSendUrlTo(int a, int b, int c, int *d, char *e, char *f, int g, int h) {
    hlog("BngRwReqSendUrlTo(%d, %d, %d, hdr %p, url %s, opt %s)", a, b, c, d, e ? e : "", f ? f : "");
    if (a < 0 || a > 7) return -100;
    if (!e || !*e || strlen(e) > 0xB8) return -100;
    if (d && d[0] != 0x101 && d[0] != 0x210) return -400;   // 0x210 e o real; 0x101 vem do leitor emulado
    if (f && strlen(f) > 0x20) return -100;
    urljob *j = malloc(sizeof *j);
    if (!j) return -1;
    j->fn = (void*)(uintptr_t)g; j->arg = (void*)(uintptr_t)h; j->unit = a;
    j->gen = InterlockedIncrement(&gen[a]);
    InterlockedExchange(&waiting[a], 1);                    // IsCmdExec fica ocupado ate o callback
    HANDLE th = CreateThread(NULL, 0, url_thread, j, 0, NULL);
    if (!th) { free(j); InterlockedExchange(&waiting[a], 0); return -1; }
    CloseHandle(th);
    return 1;
}
int __stdcall BngRwReqWaitTouch(int a, int b, int c, void *cb, void *arg) {
    hlog("BngRwReqWaitTouch(%d, %d, %d)", a, b, c);
    if (a < 0 || a > 7) return -1;
    wait_cb[a] = cb; wait_ctx[a] = arg;
    LONG g = InterlockedIncrement(&gen[a]);
    InterlockedExchange(&waiting[a], 1);
    waitjob *j = malloc(sizeof *j); j->unit = a; j->g = g;
    CloseHandle(CreateThread(NULL, 0, wait_thread, j, 0, NULL));
    return 1;
}
