#include "hook.h"
#include "input_map.h"
#include <string.h>

static uint8_t *g_exe;
// ---------------------------------------------------------------- AMAuthd (IAuth) emulado, 100% local
// Interface COM IAuth (IID 045A5150-...): IUnknown + 28 métodos stdcall. Só os que o jogo usa fazem algo:
//   9  GetStatus(st*)      -> daemon_state 0x0F (AUTH_OK), auth_state 2 (aprovado), sem erros
//   14 GetAuthInfo(buf)    -> uri/host/nome da loja etc. (0x8A2 bytes)
//   19 GetX(buf 0x38)      -> primeiro dword 1
// Todos os outros devolvem S_OK (0) sem efeito.
typedef struct { void **vt; LONG ref; } fauth;
static HRESULT WINAPI fa_qi(fauth *t, REFIID r, void **o) { *o = t; t->ref++; return 0; }
static ULONG WINAPI fa_addref(fauth *t) { return ++t->ref; }
static ULONG WINAPI fa_release(fauth *t) { return --t->ref; }
static HRESULT WINAPI fa_nop1(fauth *t) { return 0; }
static HRESULT WINAPI fa_nop2(fauth *t, void *a) { return 0; }
static HRESULT WINAPI fa_status(fauth *t, uint32_t *st) {
    memset(st, 0, 0xC8);
    st[0] = 0x0F;      // daemon_state: AUTH_OK
    st[1] = 0;         // daemon_error
    st[2] = 2;         // auth_state: aprovado
    st[3] = 0;         // last_auth_error
    st[4] = 0;         // last_lib_error
    st[6] = 1;         // +0x18: verificação de atualização do MUCHA feita (sem nada a baixar)
    st[8] = 2;         // +0x20: verificação de atualização (MUCHA) concluída
    st[9] = 1;         // +0x24
    static int n; if (n++ == 0) hlog("AMAuth emulado: GetStatus -> AUTH_OK");
    if (cfg_int("Debug", "StateLog", 0)) {
        static void *seen[256]; static int ns; void *ra = __builtin_return_address(0); int f = 0;
        for (int i = 0; i < ns; i++) if (seen[i] == ra) f = 1;
        if (!f && ns < 256) { seen[ns++] = ra; hlog("GetStatus chamado de %p (exe %x)", ra, (unsigned)((uintptr_t)ra - (uintptr_t)g_exe + 0x400000)); }
    }
    return 0;
}
static void put(char *buf, int off, int max, const char *s) { strncpy(buf + off, s, max - 1); }
static HRESULT WINAPI fa_authinfo(fauth *t, char *b) {
    memset(b, 0, 0x8A2);
    char uri[256]; GetPrivateProfileStringA("Banapass", "GameServerUri", "https://amk3-cn01.nbgi-amnet.jp/jp/", uri, sizeof uri, g_ini);
    put(b, 0x000, 0x101, uri);
    put(b, 0x101, 0x101, "amk3-cn01.nbgi-amnet.jp");
    put(b, 0x202, 0x100, "MKDX LINUX");
    put(b, 0x302, 0xFF,  "MKDX");
    put(b, 0x402, 0x10,  "1");
    put(b, 0x412, 0xFF,  "TOKYO");
    put(b, 0x512, 0xFF,  "SHINJUKU");
    put(b, 0x612, 0xFF,  "");
    put(b, 0x712, 0xFF,  "");
    put(b, 0x812, 0x10,  "1");
    put(b, 0x832, 0x10,  "JPN");
    put(b, 0x842, 0x10,  "+0900");
    static int n; if (n++ == 0) hlog("AMAuth emulado: GetAuthInfo uri=%s", uri);
    return 0;
}
static HRESULT WINAPI fa_info38(fauth *t, uint32_t *b) { memset(b, 0, 0x38); b[0] = 1; return 0; }
static void *fa_vt[32];
void *amauth_create(const GUID *iid) {
    if (!cfg_int("Banapass", "Enabled", 1)) return NULL;
    if (!fa_vt[0]) {
        // número de argumentos (além de this) de cada slot, tirado do "ret N" do AMAuthd.exe real
        static const int nargs[32] = {2,0,0,1,0,1,0,0,0,1,1,1,0,0,1,0,0,0,1,1,0,0,0,1,0,0,0,0,0,0,0,0};
        for (int i = 3; i < 32; i++) fa_vt[i] = nargs[i] ? (void*)fa_nop2 : (void*)fa_nop1;
        fa_vt[0] = (void*)fa_qi; fa_vt[1] = (void*)fa_addref; fa_vt[2] = (void*)fa_release;
        fa_vt[9] = (void*)fa_status; fa_vt[14] = (void*)fa_authinfo; fa_vt[19] = (void*)fa_info38;
    }
    fauth *a = calloc(1, sizeof *a); a->vt = fa_vt; a->ref = 1;
    hlog("AMAuth emulado criado");
    return a;
}

// ---------------------------------------------------------------- utilidades de patch
static int bytes_match(uintptr_t a, const char *hex) {
    const uint8_t *p = (const uint8_t*)a;
    for (int i = 0; hex[i] && hex[i + 1]; i += 2) {
        if (hex[i] == ' ') { i--; continue; }
        unsigned v; sscanf(hex + i, "%2x", &v);
        if (*p++ != v) return 0;
    }
    return 1;
}
static void write_mem(uintptr_t a, const void *d, size_t n) {
    DWORD old; VirtualProtect((void*)a, n, PAGE_EXECUTE_READWRITE, &old);
    memcpy((void*)a, d, n);
    VirtualProtect((void*)a, n, old, &old);
    FlushInstructionCache(GetCurrentProcess(), (void*)a, n);
}
static void jmp_to(uintptr_t from, void *to) {
    uint8_t j[5] = { 0xE9 }; int32_t rel = (int32_t)((uintptr_t)to - (from + 5));
    memcpy(j + 1, &rel, 4); write_mem(from, j, 5);
}

// ---------------------------------------------------------------- dongle USB (VID 0B9A / PID 0C10)
// Original 0x8B17B0: int __cdecl DongleEnum(uint8_t *out /*0x628 bytes*/) - percorre os hubs USB e,
// ao achar o dongle, grava o número de série (UTF-16, 12 dígitos) em out+0x428. Retorna a quantidade.
static wchar_t g_serial[16] = L"271001020001";
static int __cdecl fake_dongle_enum(uint8_t *out) {
    static int logged;
    memset(out, 0, 0x628);
    wcscpy((wchar_t*)(out + 0x428), g_serial);
    if (!logged++) hlog("Dongle emulado: serie %ls", g_serial);
    return 1;
}

// ---------------------------------------------------------------- erros do jogo
void *err_tramp;
extern void err_hook(void);
static int ignored[32], n_ignored;
int __cdecl err_filter(int code) {
    for (int i = 0; i < n_ignored; i++) if (ignored[i] == code) {
        static int cnt; if (cnt++ < 20) hlog("erro 0x%02X do jogo ignorado", code);
        return 1;
    }
    static int last = -1; if (code != last) { hlog("ERRO do jogo: codigo 0x%02X", code); last = code; }
    return 0;
}
static void *make_tramp(uintptr_t orig, int n) {
    uint8_t *t = VirtualAlloc(NULL, 32, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    memcpy(t, (void*)orig, n);
    t[n] = 0xE9; int32_t rel = (int32_t)((orig + n) - ((uintptr_t)t + n + 5)); memcpy(t + n + 1, &rel, 4);
    return t;
}

#define VA(x) ((uintptr_t)exe + ((x) - 0x400000))
static DWORD WINAPI dbg_thread(LPVOID p) {
    for (;;) {
        Sleep(3000);
        uint32_t *o = *(uint32_t**)(g_exe + (0xEC2A10 - 0x400000));
        if (o && !IsBadReadPtr(o, 0x60))
            if (o && !IsBadReadPtr(o, 0x60)) hlog("dbg ec2a10: %x %x %x %x | 54=%x 5e=%x", o[0], o[1], o[2], o[3], o[0x15], ((uint8_t*)o)[0x5e]);
    }
}
void *tm_switch_tramp;
void *tm_no_vendor_tramp;
extern void tm_switch_hook(void);
extern void tm_no_vendor_hook(void);

// Censo do heap do exe (0x401E40), chamado de 0x75528A: ele faz HeapWalk e le
// cada bloco BUSY devolvido sem manter o heap travado. Com outra thread
// alocando/liberando, o HeapWalk do Wine devolve uma entrada obsoleta
// (lpData/cbData de um bloco ja liberado; cbData chega a 0xFFFFFFF8) e a
// leitura de paginas estoura em exe 00401EF0. O MSDN exige HeapLock em volta
// de toda a sequencia de HeapWalk quando o heap e compartilhado; o jogo nao faz.
static void (__cdecl *o_census)(void);
static void __cdecl census_locked(void) {
    static LONG calls;
    HANDLE hp = GetProcessHeap();
    if (InterlockedIncrement(&calls) == 1) hlog("censo do heap: HeapLock mantido durante o HeapWalk do jogo");
    HeapLock(hp);
    o_census();
    HeapUnlock(hp);
}

// 0x5F9190 rebuilds the 7-bit Test Mode switch word from board+0x15C..0x162.
// The guest copies those fields from the live JVS snapshot in 0x5F63C0, which
// only runs in COM3 worker states 1..4 (state 0 skips the copy), so the refresh
// here keeps the word current independently of the worker.  The snapshot the
// guest reads (0x5F6961) is D = *(uint32_t*)(*(uint32_t*)0xEC3728) and its
// fields are at D+0x300 (base +0x300 + 0x187/0x18C/0x18D/0x18E/0x191/0x199/
// 0x195+0x196), lifted with setne (!= 0).  Do not read [0xEC3728]+0x300 (the
// holder object, always zero) and do not mask with &1.
void tm_switch_refresh(uint32_t board)
{
    uint32_t holder, snap;
    uint8_t *d, *b;
    if (!g_exe || board < 0x10000u) return;
    holder = *(uint32_t *)(g_exe + (0xEC3728 - 0x400000));
    if (holder < 0x10000u || IsBadReadPtr((void *)(uintptr_t)holder, 4)) return;
    snap = *(uint32_t *)(uintptr_t)holder;
    if (snap < 0x10000u) return;
    d = (uint8_t *)(uintptr_t)snap;
    b = (uint8_t *)(uintptr_t)board;
    if (IsBadReadPtr(d, 0x694) || IsBadWritePtr(b + 0x15C, 7)) return;
    input_switch_snapshot_decode(d + 0x300, b + 0x15C);
}

void patches_apply(HMODULE exe) {
    g_exe = (uint8_t*)exe;
    boot_probe_start(exe);
    if (cfg_int("Debug", "StateLog", 0)) CloseHandle(CreateThread(NULL, 0, dbg_thread, NULL, 0, NULL));
    hlog("exe base = %p", exe);
    char s[32];
    GetPrivateProfileStringA("General", "DongleSerial", "", s, sizeof s, g_ini);
    if (strlen(s) == 12) MultiByteToWideChar(CP_ACP, 0, s, -1, g_serial, 16);

    char ig[256]; GetPrivateProfileStringA("General", "IgnoreErrors", "0x47,0x39", ig, sizeof ig, g_ini);
    for (char *t = strtok(ig, ", "); t && n_ignored < 32; t = strtok(NULL, ", ")) ignored[n_ignored++] = strtol(t, NULL, 0);
    if (bytes_match(VA(0x6095C0), "558BEC83E4F8A1")) {
        err_tramp = make_tramp(VA(0x6095C0), 6);
        jmp_to(VA(0x6095C0), err_hook);
        hlog("patch: filtro de erros ok (%d ignorados)", n_ignored);
    } else hlog("patch: filtro de erros NAO aplicado");

    // NamCam: Camera=1 deixa a checagem do jogo rodar (ela enumera os
    // dispositivos Media Foundation e mostra E08-01 quando nenhum serve).
    // Camera=0 mantem o comportamento antigo: a checagem e forcada a "OFF"
    // quando DisableCamera=1.
    if (cfg_int("General", "Camera", 0))
        hlog("camera: deixada para o jogo (Media Foundation)");
    else if (cfg_int("General", "DisableCamera", 1)) {
        if (bytes_match(VA(0x602B7A), "83BEE00A0000007542")) {
            write_mem(VA(0x602B81), "\x90\x90", 2);
            hlog("patch: camera desligada");
        } else hlog("patch: camera NAO aplicado");
    }

    // Vendedora de cartões IC (ICカードベンダー): trata como desligada ("OFF")
    if (cfg_int("General", "DisableCardVender", 1)) {
        if (bytes_match(VA(0x60317E), "39BBD80A00007516")) {
            write_mem(VA(0x603184), "\x90\x90", 2);
            hlog("patch: vendedora de cartoes desligada");
            if (bytes_match(VA(0x603384), "83BBD80A0000007519")) write_mem(VA(0x60338B), "\x90\x90", 2);
            else hlog("patch: leitor da vendedora NAO aplicado");
        } else hlog("patch: vendedora NAO aplicado");
    }

    if (bytes_match(VA(0x5F9190), "558BEC83EC10535657")) {
        tm_switch_tramp = make_tramp(VA(0x5F9190), 6);
        jmp_to(VA(0x5F9190), tm_switch_hook);
        hlog("patch: switches do Test Mode atualizados pelo snapshot JVS");
    } else hlog("patch: switches do Test Mode NAO aplicados");
    if (cfg_int("General", "DisableCardVender", 1)) {
        if (bytes_match(VA(0x601EC0), "558BEC6AFF68DB57")) {
            tm_no_vendor_tramp = make_tramp(VA(0x601EC0), 5);
            jmp_to(VA(0x601EC0), tm_no_vendor_hook);
            hlog("patch: vendedora IC desligada no runtime (registro preservado)");
        } else hlog("patch: vendedora IC runtime NAO aplicado");
    }
    options_apply(exe);
    // HeapWalk multithread exige o heap travado (ver census_locked acima).
    if (cfg_int("Debug", "HeapLockCensus", 1)) {
        if (bytes_match(VA(0x75528A), "E8B1CBCAFF")) {
            o_census = (void (__cdecl *)(void))VA(0x401E40);
            int32_t rel = (int32_t)((uintptr_t)census_locked - (VA(0x75528A) + 5));
            if ((uintptr_t)(VA(0x75528A) + 5 + rel) == (uintptr_t)census_locked) {
                uint8_t code[5] = { 0xE8 };
                memcpy(code + 1, &rel, 4);
                write_mem(VA(0x75528A), code, 5);
                hlog("patch: censo do heap do jogo com HeapLock/HeapUnlock");
            } else hlog("patch: censo do heap longe demais (%p) - NAO aplicado", census_locked);
        } else hlog("patch: censo do heap NAO aplicado (versao diferente?)");
    }
    if (bytes_match(VA(0x8B17B0), "558BEC81EC70060000")) {
        jmp_to(VA(0x8B17B0), fake_dongle_enum);
        hlog("patch: dongle USB ok");
    } else hlog("patch: dongle USB NAO aplicado (versao diferente?)");
}
