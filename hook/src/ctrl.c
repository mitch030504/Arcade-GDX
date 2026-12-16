// Comunicação do loader com o servidor local (mkdx_server.py) e opções extras do jogo:
//  - avisos ao servidor: pedido de Banapass (abre a janela de escolha) e pausa (Start+Select)
//  - itens de código promocional (QR) liberados
//  - narrador desligado
#include <winsock2.h>
#include "hook.h"
#include <string.h>
#include "boot_seq.h"
#include "qr.h"

typedef struct { char path[128]; } note;
static DWORD WINAPI notify_thread(LPVOID p) {
    note *n = p;
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s != INVALID_SOCKET) {
        struct sockaddr_in a = {0};
        a.sin_family = AF_INET; a.sin_port = htons((u_short)cfg_int("Banapass", "ServerPort", 9201));
        a.sin_addr.s_addr = htonl(0x7F000001);
        if (connect(s, (struct sockaddr*)&a, sizeof a) == 0) {
            char req[256];
            int l = snprintf(req, sizeof req, "POST %s HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n\r\n[]", n->path);
            send(s, req, l, 0);
            char buf[256]; recv(s, buf, sizeof buf, 0);
        } else hlog("aviso ao servidor falhou (%s): servidor local fora do ar?", n->path);
        closesocket(s);
    }
    free(n); return 0;
}
void server_notify(const char *path) {
    static int wsa; if (!wsa) { WSADATA w; WSAStartup(MAKEWORD(2, 2), &w); wsa = 1; }
    note *n = calloc(1, sizeof *n); strncpy(n->path, path, sizeof n->path - 1);
    hlog("aviso ao servidor: %s", path);
    CloseHandle(CreateThread(NULL, 0, notify_thread, n, 0, NULL));
}

// ---------------------------------------------------------------- itens de código promocional (QR)
// Tabelas do próprio jogo (MK_AGP3_FINAL.exe 1.18.16) com o que cada QR code libera:
//   0x98C150 + 36*i (i<10): cores especiais de personagem {personagem, cor, ...}
//      posse = halfword em jogador+0x5D0 + (personagem*4 + cor)*2
//   0x98C3D0 + 32*i (i<18): primeiro campo = ponteiro para lista de karts (termina em -1)
//      posse = byte em jogador+0x760 + kart*8
// jogador = *(0xEAEE5C). Como o próprio jogo faz ao ler um QR code (0x7F3CB2): kart novo = contador
// +0x760 = 1, marca "novo" +0x764 = 1 e o número do kart entra na lista de karts do jogador
// (std::vector em jogador+0x273C, push_back em 0x47B310: edi = vetor, eax = &valor). É essa lista que
// o jogo salva no cartão e mostra na escolha de kart: até a 1.0.14 só o contador era marcado e os karts
// de QR não apareciam (#17). A lista é mexida no fio do jogo (depois do Present), nunca de outro fio.
static uint8_t *ex;
#define EVA(x) (ex + ((x) - 0x400000))
static void kart_list_push(uint8_t *P, int32_t kart) {
    void *vec = P + 0x273C, *fn = EVA(0x47B310);
    int32_t v = kart; int32_t *pv = &v;
    __asm__ volatile("call *%2" : "+a"(pv), "+D"(vec) : "b"(fn) : "ecx", "edx", "memory", "cc");
}
static int kart_in_list(uint8_t *P, int32_t kart) {
    int32_t *b = *(int32_t **)(P + 0x273C), *e = *(int32_t **)(P + 0x2740);
    if (!b && !e) return 0;                     // lista vazia (jogador novo)
    if (!b || !e || e < b || e - b > 4096 || IsBadReadPtr(b, (e - b) * 4 + 1)) return -1;
    for (int32_t *q = b; q < e; q++) if (*q == kart) return 1;
    return 0;
}
static int grant_promo(void) {
    uint8_t *P = *(uint8_t**)EVA(0xEAEE5C);
    if (!P || IsBadWritePtr(P, 0x2800)) return 0;
    int n = 0;
    for (int i = 0; i < 10; i++) {
        int32_t *e = (int32_t*)EVA(0x98C150 + 36 * i);
        int ch = e[0], col = e[1];
        if (ch < 0 || ch > 30 || col < 0 || col > 3) continue;
        uint8_t *f = P + 0x5D0 + (ch * 4 + col) * 2;
        if (!*f) { *f = 1; n++; }
    }
    for (int i = 0; i < 18; i++) {
        int32_t *list = *(int32_t**)EVA(0x98C3D0 + 32 * i);
        if (!list || IsBadReadPtr(list, 4)) continue;
        for (int k = 0; k < 16 && list[k] != -1; k++) {
            int kart = list[k];
            if (kart < 0 || kart > 160) break;
            int in = kart_in_list(P, kart);
            if (in < 0) return n;               // lista ainda não montada
            uint8_t *f = P + 0x760 + kart * 8;
            if (!*f) *f = 1;
            if (!in) { f[4] = 1; kart_list_push(P, kart); n++; }
        }
    }
    return n;
}
// chamado depois de cada Present, no fio do jogo
static volatile LONG g_qr_pending = -1;
static void qr_apply_token(int token);
void qr_token_found(int token) {
    if (token < 0 || token >= QR_TOKEN_COUNT) return;
    InterlockedExchange(&g_qr_pending, token);
    hlog("QR: codigo reconhecido na camera (indice %d)", token);
}
void promo_tick(void) {
    static int k, on = -1, allk = -1;
    int qt = InterlockedExchange(&g_qr_pending, -1);
    if (qt >= 0) qr_apply_token(qt);
    if (++k % 30) return;
    if (allk < 0) { char e[4]; allk = GetEnvironmentVariableA("MKDX_ALLKARTS", e, sizeof e) > 0 ? atoi(e) : 0; }
    if (allk) {   // teste: todos os karts marcados como possuídos
        uint8_t *P = *(uint8_t**)EVA(0xEAEE5C);
        if (P && !IsBadWritePtr(P + 0x760, 256 * 8))
        {   int n = 0;
            for (int i = 0; i < 134; i++) if (P[0x760 + i * 8] < allk) { P[0x760 + i * 8] = (uint8_t)allk; n++; }
            if (n) { static int c; if (c++ < 10) hlog("teste: %d karts marcados (P=%p)", n, P); }
        }
    }
    if (k % 300 == 0 || on < 0) on = cfg_int("Options", "PromoItems", 1);
    if (!on) return;
    int n = grant_promo();
    if (n) { static int c; if (c++ < 20) hlog("itens de codigo promocional liberados (%d karts na lista do jogador)", n); }
}
// Configuração da máquina (menu de teste): a vendedora de cartões IC é
// desligada no runtime em 0x601EC0 (misc.c), sem reescrever o byte +0x1A do
// registro do Test Mode (que é a linha Game do operador).

static int bytes_eq(uint8_t *a, const char *hex) {
    for (int i = 0; hex[i * 2]; i++) { unsigned v; sscanf(hex + i * 2, "%2x", &v); if (a[i] != v) return 0; }
    return 1;
}
static void put_bytes(uint8_t *a, const void *d, size_t n) {
    DWORD old; VirtualProtect(a, n, PAGE_EXECUTE_READWRITE, &old);
    memcpy(a, d, n); VirtualProtect(a, n, old, &old); FlushInstructionCache(GetCurrentProcess(), a, n);
}

/* QR unlock: feed a synthetic clQRReadScene to the game's own award routine
 * (0x007F3C30, stdcall, one scene argument). That routine checks ownership,
 * grants the A outfit or B lists/value, updates the "new unlock" vectors and
 * sets the token-27 one-shot flags exactly like a real scan, so the fork does
 * not reinvent the unlock semantics. Runs on the game thread after Present. */
static void qr_apply_token(int token) {
    uint8_t *P = *(uint8_t**)EVA(0xEAEE5C);
    uint8_t *ctx = *(uint8_t**)EVA(0xEAEE6C);
    uint8_t scene[QR_SCENE_SIZE];
    typedef unsigned char (__stdcall *qr_check_fn)(void *);
    typedef void (__stdcall *qr_award_fn)(void *);
    static int ready = -1;
    if (!P || IsBadWritePtr(P, 0x2800)) {
        hlog("QR: jogador indisponivel; token %d ignorado", token);
        return;
    }
    if (!ctx || IsBadWritePtr(ctx + 0x78, 4)) {
        hlog("QR: estado do jogo indisponivel; token %d ignorado", token);
        return;
    }
    if (ready < 0) {
        ready = bytes_eq(EVA(0x7F3920), "558bec83ec145356578b7d08") &&
                bytes_eq(EVA(0x7F3C30), "558bec83ec14568b7508");
        if (!ready) hlog("QR: rotinas de premiacao 0x007F3920/0x007F3C30 nao encontradas nesta versao");
    }
    if (!ready) return;
    if (!qr_scene_for_token(token, scene)) return;
    /* 0x007F3920 fills the A/B row + value fields and returns AL=1 when the
     * token's reward is already fully owned; then 0x007F3C30 applies the grant.
     * This is the same two-call sequence the guest uses on the award screen. */
    if (((qr_check_fn)EVA(0x7F3920))(scene) & 0xFF) {
        hlog("QR: token %d ja estava desbloqueado", token);
        return;
    }
    ((qr_award_fn)EVA(0x7F3C30))(scene);
    hlog("QR: recompensa do token %d aplicada pela rotina do jogo", token);
}

volatile int g_turbo, g_frames; void *present_ret, *seq_ret;
static int g_skip_notice;
extern void seq_stub(void);
// Sequencias do jogo (fabrica em 0x755260): 0 boot, 1 "Now Loading", 2 aviso (NOTICE), 3 logos
// (Nintendo / Bandai Namco), 4 demonstracao. Chamado na troca de sequencia, na thread principal.
int __cdecl seq_remap(int id) {
    int cur = -1; { uint8_t *m = *(uint8_t**)EVA(0xEAEE58); if (m) cur = *(int*)(m + 0x3c); }
    int to = id;
    static int dbg = -1; if (dbg < 0) dbg = cfg_int("Debug", "SeqLog", 0);
    if (dbg) hlog("seq: troca %d -> %d", cur, id);
    to = boot_seq_remap(to, g_skip_notice);   // aviso (2) -> demonstracao (4) quando a opcao esta ligada
    if (g_turbo && to > 1) { g_turbo = 0; hlog("boot: fim do carregamento, vsync normal"); }
    if (to != id) hlog("boot: aviso pulado (sequencia %d -> %d)", id, to);
    return to;
}
// sequencia atual do jogo: *(0xEAEE58)+0x44 (proxima em +0x40)
static int seq_cur(void) { uint8_t *m = *(uint8_t**)EVA(0xEAEE58); return m ? *(int*)(m + 0x44) : -1; }
static int seq_next(void) { uint8_t *m = *(uint8_t**)EVA(0xEAEE58); return m ? *(int*)(m + 0x40) : -1; }
// depuracao: registra as animacoes de flash tocadas (metodo 5 do tocador de flash)
typedef char (__thiscall *flplay_t)(void *self, uint32_t hash, int mode);
static flplay_t o_flplay;
static char __fastcall h_flplay(void *self, void *edx, uint32_t hash, int mode) {
    static struct { void *o; uint32_t h; } seen[512]; static int ns;
    int f = 0; for (int i = 0; i < ns; i++) if (seen[i].o == self && seen[i].h == hash) { f = 1; break; }
    if (!f && ns < 512) { seen[ns].o = self; seen[ns].h = hash; ns++;
        hlog("flash: tocar %08x modo %d (obj %p) de %08x", hash, mode, self, (unsigned)((uintptr_t)__builtin_return_address(0) - (uintptr_t)ex + 0x400000)); }
    return o_flplay(self, hash, mode);
}
static void flash_hook_try(void) {
    if (o_flplay) return;
    uint8_t *g = *(uint8_t**)EVA(0xEAEE6C); if (!g) return;
    uint8_t *o = *(uint8_t**)(g + 0x24); if (!o) return;
    void **vt = *(void***)(o + 0x94); if (!vt) return;
    o_flplay = (flplay_t)vt[5];
    hlog("flash: tocador em %08x (vt %08x)", (unsigned)((uintptr_t)vt[5] - (uintptr_t)ex + 0x400000), (unsigned)((uintptr_t)vt - (uintptr_t)ex + 0x400000));
    DWORD old; VirtualProtect(&vt[5], 4, PAGE_EXECUTE_READWRITE, &old); vt[5] = (void*)h_flplay; VirtualProtect(&vt[5], 4, old, &old);
}
static DWORD WINAPI seq_watch(LPVOID p) {
    int lc = -2, ln = -2, k = 0, lf = 0; void *lo = (void*)1;
    for (;;) {
        if (++k % 100 == 0) { hlog("seq: fps %d", g_frames - lf); lf = g_frames; }
        flash_hook_try();
        uint8_t *m = *(uint8_t**)EVA(0xEAEE58);
        int c = m ? *(int*)(m + 0x3c) : -1, n = m ? *(int*)(m + 0x40) : -1;
        void *o = m ? *(void**)(m + 0x38) : NULL; uintptr_t vt = o ? *(uintptr_t*)o - (uintptr_t)ex + 0x400000 : 0;
        if (c != lc || n != ln || o != lo) { hlog("seq: atual %d proxima %d obj vt %08x", c, n, (unsigned)vt); lc = c; ln = n; lo = o; }
        Sleep(10);
    }
    return 0;
}
extern void present_stub(void);
// ---------------------------------------------------------------- limite de quadros (issue #8)
volatile int g_novsync; static int g_fps;
static LARGE_INTEGER pace_freq, pace_next;
void __cdecl frame_pace(void) {
    promo_tick();
    if (g_turbo || g_fps <= 0) return;
    LARGE_INTEGER now; QueryPerformanceCounter(&now);
    LONGLONG period = pace_freq.QuadPart / g_fps;
    if (!pace_next.QuadPart || now.QuadPart - pace_next.QuadPart > period * 4) { pace_next.QuadPart = now.QuadPart + period; return; }
    for (;;) {
        QueryPerformanceCounter(&now);
        LONGLONG left = pace_next.QuadPart - now.QuadPart;
        if (left <= 0) break;
        LONGLONG ms = left * 1000 / pace_freq.QuadPart;
        if (ms > 2) Sleep((DWORD)(ms - 2)); else if (ms > 0) Sleep(0); else YieldProcessor();
    }
    pace_next.QuadPart += period;
}
static int install_present(void) {
    if (present_ret) return 1;
    uint8_t *at = EVA(0x841C27);
    if (!bytes_eq(at, "8B0B8B5120565053FFD2")) return 0;
    present_ret = EVA(0x841C31);
    uint8_t j[10] = { 0xE9, 0,0,0,0, 0x90,0x90,0x90,0x90,0x90 };
    int32_t rel = (int32_t)((uintptr_t)present_stub - ((uintptr_t)at + 5)); memcpy(j + 1, &rel, 4);
    put_bytes(at, j, 10);
    return 1;
}
void options_apply(HMODULE exe) {
    ex = (uint8_t*)exe;
    // Narrador (clLiveSound): o update por quadro pula a fila de falas quando [obj+0x1518]==0.
    // Narrator=0 -> desvio incondicional (je -> jmp) em 0x48BE96.
    if (!cfg_int("Options", "Narrator", 0)) {
        uint8_t *at = EVA(0x48BE96);
        if (bytes_eq(at, "0F84A8010000")) { put_bytes(at, "\xE9\xA9\x01\x00\x00\x90", 6); hlog("opcao: narrador desligado"); }
        else hlog("opcao: narrador NAO desligado (versao diferente?)");
    }
    // Boot rapido (FastBoot=1):
    //  - a fila de carregamento do D3DX10 (D3DX10CreateThreadPump em 0x866FFD) passa de 1 para varias
    //    threads de processamento (as texturas sao decodificadas em paralelo);
    //  - ate o fim do carregamento (sequencias 0 = boot e 1 = "Now Loading"), o jogo desenha sem esperar
    //    o vsync: ele carrega um pouco a cada quadro, entao mais quadros = carregamento mais rapido.
    //    O tempo do jogo e medido em segundos, entao nada acelera alem do carregamento.
    if (cfg_int("Options", "FastBoot", 1)) {
        SYSTEM_INFO si; GetSystemInfo(&si);
        int n = (int)si.dwNumberOfProcessors - 1; if (n < 2) n = 2; if (n > 6) n = 6;
        char e[8]; if (GetEnvironmentVariableA("MKDX_PUMP", e, sizeof e)) n = atoi(e);
        uint8_t *at = EVA(0x866FFD);
        if (n > 1 && bytes_eq(at, "566A016A01")) { uint8_t v = (uint8_t)n; put_bytes(at + 2, &v, 1); }
        else n = 1;
        if (install_present()) g_turbo = 1;
        hlog("opcao: boot rapido (%d threads de carregamento%s)", n, g_turbo ? ", sem vsync no boot" : ", vsync NAO alterado");
    }
    // Video: limite de quadros (padrao 60, como no gabinete; 0 = sem limite) e vsync
    g_fps = cfg_int("Video", "FpsLimit", 60);
    g_novsync = !cfg_int("Video", "VSync", 1);
    if ((g_fps > 0 || g_novsync) && install_present()) {
        QueryPerformanceFrequency(&pace_freq);
        timeBeginPeriod(1);
        hlog("video: limite de %d quadros por segundo, vsync %s", g_fps, g_novsync ? "desligado" : "ligado");
    }
    if (!install_present()) hlog("Present NAO encontrado: limite de quadros e karts de QR desligados");
    // Default: show the notice, as the cabinet and TeknoParrot's SkipNoticeScreen=0 do.
    // MKDX_SKIP_NOTICE=1/0 overrides the INI for scripted runs.
    g_skip_notice = cfg_int("Options", "SkipNotice", 0);
    { char e[8]; if (GetEnvironmentVariableA("MKDX_SKIP_NOTICE", e, sizeof e) > 0) g_skip_notice = atoi(e) != 0; }
    {   uint8_t *at = EVA(0x7551F7);
        if (bytes_eq(at, "8B4640508BC6E8")) {
            seq_ret = EVA(0x7551FD);
            uint8_t j[6] = { 0xE9, 0,0,0,0, 0x90 };
            int32_t rel = (int32_t)((uintptr_t)seq_stub - ((uintptr_t)at + 5)); memcpy(j + 1, &rel, 4);
            put_bytes(at, j, 6);
            hlog("opcao: aviso %s", g_skip_notice ? "pulado" : "normal");
        } else { hlog("troca de sequencia NAO encontrada: aviso normal, vsync normal"); g_turbo = 0; }
    }
    if (cfg_int("Debug", "SeqLog", 0)) CloseHandle(CreateThread(NULL, 0, seq_watch, NULL, 0, NULL));
}
