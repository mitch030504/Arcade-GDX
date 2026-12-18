// mkdxhook - loader para Mario Kart Arcade GP DX (MK_AGP3_FINAL.exe) sem TeknoParrot.
// Funciona como substituto do bngrw.dll: o jogo carrega esta DLL, que instala hooks na IAT
// do executável e emula a placa de I/O JVS (COM3), o leitor Banapass e o objeto COM do ShareK.
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <objbase.h>
#include <oleauto.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include "hook.h"
#include "divlen.h"
#include "ffb_logic.h"

FILE *g_log;
char g_dir[MAX_PATH];
char g_ini[MAX_PATH];

void hlog(const char *fmt, ...) {
    if (!g_log) return;
    va_list ap; va_start(ap, fmt);
    SYSTEMTIME st; GetLocalTime(&st);
    fprintf(g_log, "[%02d:%02d:%02d.%03d] ", st.wHour, st.wMinute, st.wSecond, st.wMilliseconds);
    vfprintf(g_log, fmt, ap); fputc('\n', g_log); fflush(g_log);
    va_end(ap);
}

// ---------------------------------------------------------------- IAT hooking
static int iat_quiet;
int iat_hook_quiet(HMODULE mod, const char *dll, const char *func, void *repl, void **orig) {
    iat_quiet = 1; int n = iat_hook(mod, dll, func, repl, orig); iat_quiet = 0; return n;
}
int iat_hook(HMODULE mod, const char *dll, const char *func, void *repl, void **orig) {
    BYTE *base = (BYTE*)mod;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS*)(base + ((IMAGE_DOS_HEADER*)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY *dd = &nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dd->VirtualAddress) return 0;
    int n = 0;
    for (IMAGE_IMPORT_DESCRIPTOR *d = (void*)(base + dd->VirtualAddress); d->Name; d++) {
        if (_stricmp((char*)base + d->Name, dll)) continue;
        IMAGE_THUNK_DATA *ot = (void*)(base + (d->OriginalFirstThunk ? d->OriginalFirstThunk : d->FirstThunk));
        IMAGE_THUNK_DATA *ft = (void*)(base + d->FirstThunk);
        for (; ot->u1.AddressOfData; ot++, ft++) {
            if (IMAGE_SNAP_BY_ORDINAL(ot->u1.Ordinal)) continue;
            IMAGE_IMPORT_BY_NAME *ibn = (void*)(base + ot->u1.AddressOfData);
            if (strcmp((char*)ibn->Name, func)) continue;
            DWORD old;
            VirtualProtect(&ft->u1.Function, 4, PAGE_READWRITE, &old);
            if (orig && !*orig) *orig = (void*)ft->u1.Function;
            ft->u1.Function = (DWORD_PTR)repl;
            VirtualProtect(&ft->u1.Function, 4, old, &old);
            n++;
        }
    }
    if (!n && !iat_quiet) hlog("IAT: %s!%s nao encontrado", dll, func);
    return n;
}

// ---------------------------------------------------------------- serial (JVS em COM3)
static HANDLE g_jvs_handle;   // handle falso devolvido para COM3
static HANDLE g_str_handle;   // handle falso para a STR PCB (motor do volante)
static LONG str_sent;        // bytes ja entregues: C01 uma vez, depois E00 repetido
static int g_str_port = 1;
#define IS_FAKE(h) ((h) && ((h) == g_jvs_handle || (h) == g_str_handle))

static HANDLE (WINAPI *o_CreateFileA)(LPCSTR, DWORD, DWORD, LPSECURITY_ATTRIBUTES, DWORD, DWORD, HANDLE);
static BOOL (WINAPI *o_ReadFile)(HANDLE, LPVOID, DWORD, LPDWORD, LPOVERLAPPED);
static BOOL (WINAPI *o_WriteFile)(HANDLE, LPCVOID, DWORD, LPDWORD, LPOVERLAPPED);
static BOOL (WINAPI *o_CloseHandle)(HANDLE);
static BOOL (WINAPI *o_PurgeComm)(HANDLE, DWORD);
static BOOL (WINAPI *o_GetCommState)(HANDLE, LPDCB);
static BOOL (WINAPI *o_SetCommState)(HANDLE, LPDCB);
static BOOL (WINAPI *o_GetCommTimeouts)(HANDLE, LPCOMMTIMEOUTS);
static BOOL (WINAPI *o_SetCommTimeouts)(HANDLE, LPCOMMTIMEOUTS);
static BOOL (WINAPI *o_SetupComm)(HANDLE, DWORD, DWORD);
static BOOL (WINAPI *o_GetCommModemStatus)(HANDLE, LPDWORD);

static int is_com_name(LPCSTR n, int *num) {
    if (!n) return 0;
    if (!strncmp(n, "\\\\.\\", 4)) n += 4;
    if (_strnicmp(n, "COM", 3)) return 0;
    *num = atoi(n + 3);
    return 1;
}

static HANDLE WINAPI h_CreateFileA(LPCSTR name, DWORD acc, DWORD share, LPSECURITY_ATTRIBUTES sa, DWORD disp, DWORD flags, HANDLE tmpl) {
    int num;
    if (is_com_name(name, &num)) {
        if (num == 3) {
            if (!g_jvs_handle) g_jvs_handle = CreateEventA(NULL, FALSE, FALSE, NULL);
            jvs_reset();
            hlog("CreateFileA(%s) -> JVS emulado (%p)", name, g_jvs_handle);
            return g_jvs_handle;
        }
        if (num == g_str_port) {
            if (!g_str_handle) g_str_handle = CreateEventA(NULL, FALSE, FALSE, NULL);
            InterlockedExchange(&str_sent, 0);
            hlog("CreateFileA(%s) -> STR PCB emulada (%p)", name, g_str_handle);
            return g_str_handle;
        }
        hlog("CreateFileA(%s) -> porta inexistente", name);
        SetLastError(ERROR_FILE_NOT_FOUND);
        return INVALID_HANDLE_VALUE;
    }
    { extern int g_prof_files; if (g_prof_files) hlog("prof open %s", name); }
    char buf[MAX_PATH * 2];
    return o_CreateFileA(drive_path_a(name, buf, sizeof buf), acc, share, sa, disp, flags, tmpl);
}

static BOOL WINAPI h_ReadFile(HANDLE h, LPVOID buf, DWORD n, LPDWORD rd, LPOVERLAPPED ov) {
    if (h && h == g_jvs_handle) {
        DWORD got = jvs_read(buf, n);
        if (rd) *rd = got;
        return TRUE;
    }
    if (h && h == g_str_handle) { static int said; if (said++ < 3) hlog("STR: ReadFile (sem Ex) de %d bytes", (int)n); }
    return o_ReadFile(h, buf, n, rd, ov);
}

static void str_force(const void *buf, DWORD n) {
    FfbFrame f;
    if (ffb_parse_frame(buf, n, &f)) ffb_update(f.pos_raw, f.vib, f.force, f.aux);
}

static BOOL WINAPI h_WriteFile(HANDLE h, LPCVOID buf, DWORD n, LPDWORD wr, LPOVERLAPPED ov) {
    if (h && h == g_jvs_handle) {
        jvs_write(buf, n);
        if (wr) *wr = n;
        return TRUE;
    }
    if (h && h == g_str_handle) {
        static int said;
        if (said++ < 3) hlog("STR: WriteFile (sem Ex) de %d bytes", (int)n);
        str_force(buf, n);                       // some guests write the STR synchronously
    } else return o_WriteFile(h, buf, n, wr, ov);
    if (wr) *wr = n;
    return TRUE;
}

static BOOL WINAPI h_CloseHandle(HANDLE h) {
    if (IS_FAKE(h)) { if (h == g_str_handle) ffb_stop(); return TRUE; }
    return o_CloseHandle(h);
}
#define FAKE_OK(name, ...) static BOOL WINAPI h_##name(HANDLE h, __VA_ARGS__)
FAKE_OK(PurgeComm, DWORD f) { if (h == g_jvs_handle) { jvs_purge(f); return TRUE; } if (IS_FAKE(h)) return TRUE; return o_PurgeComm(h, f); }
FAKE_OK(GetCommState, LPDCB d) {
    if (IS_FAKE(h)) { memset(d, 0, sizeof *d); d->DCBlength = sizeof *d; d->BaudRate = 115200; d->ByteSize = 8; return TRUE; }
    return o_GetCommState(h, d);
}
FAKE_OK(SetCommState, LPDCB d) { if (IS_FAKE(h)) return TRUE; return o_SetCommState(h, d); }
FAKE_OK(GetCommTimeouts, LPCOMMTIMEOUTS t) { if (IS_FAKE(h)) { memset(t, 0, sizeof *t); return TRUE; } return o_GetCommTimeouts(h, t); }
FAKE_OK(SetCommTimeouts, LPCOMMTIMEOUTS t) { if (IS_FAKE(h)) return TRUE; return o_SetCommTimeouts(h, t); }
FAKE_OK(SetupComm, DWORD a, DWORD b) { if (IS_FAKE(h)) return TRUE; return o_SetupComm(h, a, b); }
FAKE_OK(GetCommModemStatus, LPDWORD s) {
    if (IS_FAKE(h)) { *s = MS_CTS_ON | MS_DSR_ON; return TRUE; }
    return o_GetCommModemStatus(h, s);
}

// ---------------------------------------------------------------- STR PCB (E/S assíncrona com rotina de conclusão)
static BOOL (WINAPI *o_ReadFileEx)(HANDLE, LPVOID, DWORD, LPOVERLAPPED, LPOVERLAPPED_COMPLETION_ROUTINE);
static BOOL (WINAPI *o_WriteFileEx)(HANDLE, LPCVOID, DWORD, LPOVERLAPPED, LPOVERLAPPED_COMPLETION_ROUTINE);
static BOOL (WINAPI *o_CancelIoEx)(HANDLE, LPOVERLAPPED);
typedef struct apcjob { struct apcjob *next; LPOVERLAPPED_COMPLETION_ROUTINE fn; LPOVERLAPPED ov; DWORD n; int cancelled; } apcjob;
static apcjob *g_pending;
static CRITICAL_SECTION g_pend_cs;
static INIT_ONCE g_pend_once = INIT_ONCE_STATIC_INIT;
static BOOL CALLBACK pend_cs_init(PINIT_ONCE o, PVOID p, PVOID *c) { InitializeCriticalSection(&g_pend_cs); return TRUE; }
static void pend_lock(void) { InitOnceExecuteOnce(&g_pend_once, pend_cs_init, NULL, NULL); EnterCriticalSection(&g_pend_cs); }
static void pend_unlock(void) { LeaveCriticalSection(&g_pend_cs); }
static BOOL pend_remove(apcjob *j) {
    apcjob **pp = &g_pending;
    while (*pp && *pp != j) pp = &(*pp)->next;
    if (*pp) { *pp = j->next; return TRUE; }
    return FALSE;
}
static void CALLBACK apc_complete(ULONG_PTR p) {
    apcjob *j = (apcjob*)p; int cancelled;
    pend_lock();
    pend_remove(j);
    cancelled = j->cancelled;
    pend_unlock();
    // OVERLAPPED is only marked done here, in the APC, not on the posting thread.
    if (j->ov) {
        j->ov->Internal = 0;
        j->ov->InternalHigh = cancelled ? 0 : j->n;
        if (j->ov->hEvent) SetEvent(j->ov->hEvent);
    }
    if (j->fn) j->fn(cancelled ? ERROR_OPERATION_ABORTED : 0, cancelled ? 0 : j->n, j->ov);
    free(j);
}
static void complete_later(LPOVERLAPPED_COMPLETION_ROUTINE fn, LPOVERLAPPED ov, DWORD n) {
    if (!fn) {
        if (ov) { ov->Internal = 0; ov->InternalHigh = n; if (ov->hEvent) SetEvent(ov->hEvent); }
        return;
    }
    apcjob *j = malloc(sizeof *j);
    HANDLE th = NULL; BOOL ok = FALSE;
    if (j) {
        j->fn = fn; j->ov = ov; j->n = n; j->cancelled = 0;
        pend_lock(); j->next = g_pending; g_pending = j; pend_unlock();
        th = OpenThread(THREAD_SET_CONTEXT, FALSE, GetCurrentThreadId());
        ok = th && QueueUserAPC(apc_complete, th, (ULONG_PTR)j);
        if (th) CloseHandle(th);
    }
    if (!ok) {
        // No APC will run: deliver it now rather than dropping the completion.
        if (j) { pend_lock(); pend_remove(j); pend_unlock(); }
        if (ov) { ov->Internal = 0; ov->InternalHigh = n; if (ov->hEvent) SetEvent(ov->hEvent); }
        fn(0, n, ov);
        free(j);
    }
}
static int str_logged;
static BOOL WINAPI h_WriteFileEx(HANDLE h, LPCVOID buf, DWORD n, LPOVERLAPPED ov, LPOVERLAPPED_COMPLETION_ROUTINE fn) {
    if (h && h == g_str_handle) {
        const uint8_t *b = buf;
        if (str_logged < 40) {
            char t[128]; int o = 0;
            for (DWORD i = 0; i < n && o < 120; i++) o += sprintf(t + o, "%02X ", b[i]);
            hlog("STR <- %s", t); str_logged++;
        }
        // Modo 1: FF FF <pos lo> <pos hi6> <vib> 00 <force> 00 <aux> 00
        str_force(b, n);
        complete_later(fn, ov, n);
        return TRUE;
    }
    return o_WriteFileEx(h, buf, n, ov, fn);
}
static BOOL WINAPI h_ReadFileEx(HANDLE h, LPVOID buf, DWORD n, LPOVERLAPPED ov, LPOVERLAPPED_COMPLETION_ROUTINE fn) {
    if (h && h == g_str_handle) {
        // A placa STR fala primeiro e nunca recebe comando na fase de saude:
        // C01 uma vez (steering ready, +0x49), depois E00 (healthy, +0x4A).
        // E00 sozinho nunca satisfaz a checagem, que le +0x49. The stream is
        // kept byte-wise so a short read cannot skip past C01.
        DWORD k = n < 3 ? n : 3;
        for (DWORD b = 0; b < k; b++) {
            LONG i = InterlockedIncrement(&str_sent) - 1;
            ((char*)buf)[b] = i < 3 ? "C01"[i] : "E00"[(i - 3) % 3];
        }
        static int said; if (said++ < 5) hlog("STR -> %d byte(s) at %ld", (int)n, (long)str_sent);
        Sleep(4);
        complete_later(fn, ov, k);
        return TRUE;
    }
    return o_ReadFileEx(h, buf, n, ov, fn);
}
static BOOL WINAPI h_CancelIoEx(HANDLE h, LPOVERLAPPED ov) {
    if (IS_FAKE(h)) {
        if (ov) {
            pend_lock();
            for (apcjob *j = g_pending; j; j = j->next)
                if (j->ov == ov) j->cancelled = 1;
            pend_unlock();
        }
        return TRUE;
    }
    return o_CancelIoEx(h, ov);
}

// ---------------------------------------------------------------- COM (CoCreateInstance)
static HRESULT (WINAPI *o_CoCreateInstance)(REFCLSID, LPUNKNOWN, DWORD, REFIID, LPVOID*);
static const GUID CLSID_IpcClient = {0xccc44b2a, 0x709a, 0x33a8, {0xa1, 0xb0, 0x5d, 0xbe, 0x25, 0xb1, 0x9c, 0x2c}};
static const GUID CLSID_AMAuth    = {0x4603bb03, 0x058d, 0x43d9, {0xb9, 0x6f, 0x63, 0x9b, 0xe9, 0x08, 0xc1, 0xed}};

static HRESULT WINAPI h_CoCreateInstance(REFCLSID clsid, LPUNKNOWN outer, DWORD ctx, REFIID iid, LPVOID *out) {
    WCHAR s1[64], s2[64];
    StringFromGUID2(clsid, s1, 64); StringFromGUID2(iid, s2, 64);
    if (IsEqualGUID(clsid, &CLSID_IpcClient)) {
        *out = ipc_create();
        hlog("CoCreateInstance(IpcClient %ls, iid %ls) -> objeto falso", s1, s2);
        return S_OK;
    }
    if (IsEqualGUID(clsid, &CLSID_AMAuth)) {
        void *o = amauth_create(iid);
        hlog("CoCreateInstance(AMAuth %ls, iid %ls) -> %s", s1, s2, o ? "objeto falso" : "nao suportado");
        if (o) { *out = o; return S_OK; }
        *out = NULL; return REGDB_E_CLASSNOTREG;
    }
    HRESULT hr = o_CoCreateInstance(clsid, outer, ctx, iid, out);
    hlog("CoCreateInstance(%ls, ctx %lx, iid %ls) = %08lx", s1, ctx, s2, hr);
    return hr;
}

// ---------------------------------------------------------------- debug strings do jogo -> log
static void (WINAPI *o_OutputDebugStringA)(LPCSTR);
static void WINAPI h_OutputDebugStringA(LPCSTR s) {
    if (s) card_game_said(s);
    if (s && g_log) { fputs("  game: ", g_log); fputs(s, g_log); if (!strchr(s, '\n')) fputc('\n', g_log); fflush(g_log); }
    o_OutputDebugStringA(s);
}

// ---------------------------------------------------------------- instancia unica (mutex "MKAGP3")
// O main do jogo (0x76EEE0) cria CreateMutexW(NULL, TRUE, L"MKAGP3") em 0x76EFFA e, se
// GetLastError()==ERROR_ALREADY_EXISTS (0xB7), loga "Game End" e sai com 1 por 0x8C6D1B.
// Duas instancias no MESMO prefixo Wine (mesmo wineserver) colidem, mesmo com pastas de
// dados diferentes: a segunda sai na hora. Isto so registra o caso; a decisao e do operador.
static HANDLE (WINAPI *o_CreateMutexW)(LPSECURITY_ATTRIBUTES, BOOL, LPCWSTR);
static HANDLE WINAPI h_CreateMutexW(LPSECURITY_ATTRIBUTES sa, BOOL owner, LPCWSTR name) {
    HANDLE h = o_CreateMutexW(sa, owner, name);
    DWORD err = GetLastError();
    if (err == ERROR_ALREADY_EXISTS || (name && wcsstr(name, L"MKAGP3")))
        hlog("CreateMutexW(%ls) -> %p erro %lu%s", name ? name : L"?", h, (unsigned long)err,
             err == ERROR_ALREADY_EXISTS ? " (JA EXISTIA: outra instancia viva neste prefixo; o jogo vai sair com 1)" : "");
    SetLastError(err);
    return h;
}

// ---------------------------------------------------------------- init
static void install_hooks(void) {
    HMODULE exe = GetModuleHandleA(NULL);
#define H(dll, fn) iat_hook(exe, dll, #fn, (void*)h_##fn, (void**)&o_##fn)
    H("KERNEL32.dll", CreateMutexW);
    H("KERNEL32.dll", CreateFileA);
    H("KERNEL32.dll", ReadFile);
    H("KERNEL32.dll", WriteFile);
    H("KERNEL32.dll", CloseHandle);
    H("KERNEL32.dll", PurgeComm);
    H("KERNEL32.dll", GetCommState);
    H("KERNEL32.dll", SetCommState);
    H("KERNEL32.dll", GetCommTimeouts);
    H("KERNEL32.dll", SetCommTimeouts);
    H("KERNEL32.dll", SetupComm);
    H("KERNEL32.dll", GetCommModemStatus);
    H("KERNEL32.dll", OutputDebugStringA);
    H("KERNEL32.dll", ReadFileEx);
    H("KERNEL32.dll", WriteFileEx);
    H("KERNEL32.dll", CancelIoEx);
    H("ole32.dll", CoCreateInstance);
#undef H
    // funções que o jogo não importa diretamente mas que usamos como "original"
    if (!o_CreateFileA) o_CreateFileA = CreateFileA;
    patches_apply(exe);
    camera_hooks(exe);
    net_hooks(exe);
    video_hooks(exe);
    highres_apply(exe);
    exit_hooks(exe);
    drive_hooks(exe);
    dinput_hooks(exe);
}

// Who closes the game: logged with the caller's address.
static void (WINAPI *o_ExitProcess)(UINT);
static BOOL (WINAPI *o_TerminateProcess)(HANDLE, UINT);
static void (__cdecl *o_exit)(int);
static void (__cdecl *o_abort)(void);
static void WINAPI h_ExitProcess(UINT c) { hlog("ExitProcess(%u) chamado de %p", c, __builtin_return_address(0)); heapdbg_summary(); ffb_shutdown(); o_ExitProcess(c); }
static BOOL WINAPI h_TerminateProcess(HANDLE h, UINT c) {
    if (h == GetCurrentProcess() || GetProcessId(h) == GetCurrentProcessId()) {
        hlog("TerminateProcess(%u) chamado de %p", c, __builtin_return_address(0));
        ffb_shutdown();
    }
    return o_TerminateProcess(h, c);
}
static void __cdecl h_exit(int c) { hlog("exit(%d) chamado de %p", c, __builtin_return_address(0)); heapdbg_summary(); ffb_shutdown(); o_exit(c); }
static void __cdecl h_abort(void) { hlog("abort() chamado de %p", __builtin_return_address(0)); heapdbg_summary(); ffb_shutdown(); o_abort(); }

void exit_hooks(HMODULE exe) {
    iat_hook(exe, "KERNEL32.dll", "ExitProcess", (void*)h_ExitProcess, (void**)&o_ExitProcess);
    iat_hook(exe, "KERNEL32.dll", "TerminateProcess", (void*)h_TerminateProcess, (void**)&o_TerminateProcess);
    iat_hook(exe, "MSVCR100.dll", "exit", (void*)h_exit, (void**)&o_exit);
    iat_hook(exe, "MSVCR100.dll", "abort", (void*)h_abort, (void**)&o_abort);
}

// A crash leaves its address and the stack in mkdxhook.log (access violations and other fatal
// faults; C++ exceptions the game handles itself are not logged).
//
// The game's exe has ASLR: Windows usually loads it somewhere else than its preferred base 0x400000
// (0xA20000, for example), Wine at 0x400000. Every address of the exe in the log is converted to the
// preferred base ("exe 008552ff"), so it is the same on every PC and matches a disassembly of the exe.
static uintptr_t g_exe_lo, g_exe_hi;      // where the exe is loaded in this run
static void exe_range(void) {
    BYTE *b = (BYTE*)GetModuleHandleA(NULL);
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS*)(b + ((IMAGE_DOS_HEADER*)b)->e_lfanew);
    g_exe_lo = (uintptr_t)b;
    g_exe_hi = (uintptr_t)b + nt->OptionalHeader.SizeOfImage;
}
static int in_exe_code(uintptr_t a) { return a >= g_exe_lo + 0x1000 && a < g_exe_hi; }
static unsigned exe_va(uintptr_t a) { return (unsigned)(a - g_exe_lo + 0x400000); }
// "exe 008552ff", "d3d10.dll+1a2b3" or "?"
static void where(uintptr_t a, char *out, size_t n) {
    if (in_exe_code(a)) { snprintf(out, n, "exe %08x", exe_va(a)); return; }
    HMODULE m = NULL; char full[MAX_PATH];
    if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           (LPCSTR)a, &m) && m && GetModuleFileNameA(m, full, sizeof full)) {
        char *s = strrchr(full, '\\');
        snprintf(out, n, "%s+%lx", s ? s + 1 : full, (unsigned long)(a - (uintptr_t)m));
        return;
    }
    snprintf(out, n, "%08lx?", (unsigned long)a);
}
static const char *fault_name(DWORD code) {
    switch (code) {
    case EXCEPTION_ACCESS_VIOLATION: return "acesso invalido a memoria";
    case EXCEPTION_ILLEGAL_INSTRUCTION: return "instrucao invalida";
    case EXCEPTION_INT_DIVIDE_BY_ZERO: return "divisao inteira por zero";
    case EXCEPTION_STACK_OVERFLOW: return "estouro de pilha";
    case 0xC0000409: return "verificacao de pilha do jogo";
    }
    return "?";
}
// Return addresses through the frame pointers (the game keeps them), each as "exe xxxxxxxx" or module+offset.
static int ebp_chain(DWORD ebp, char *line, int size, int max) {
    int k = 0;
    DWORD *bp = (DWORD*)ebp;
    for (int i = 0; i < max && bp && !IsBadReadPtr(bp, 8) && k < size - 48; i++) {
        char w[80]; where(bp[1], w, sizeof w);
        k += snprintf(line + k, size - k, " %s", w);
        DWORD *nb = (DWORD*)bp[0];
        if (nb <= bp) break;
        bp = nb;
    }
    return k;
}
static void hex_at(const char *label, const BYTE *p, int n, const BYTE *mark) {
    char line[200]; int k = 0;
    for (int i = 0; i < n && k < (int)sizeof line - 6; i++) {
        if (IsBadReadPtr(p + i, 1)) { k += snprintf(line + k, sizeof line - k, " ??"); continue; }
        k += snprintf(line + k, sizeof line - k, p + i == mark ? " [%02X" : (p + i == mark + 1 ? "] %02X" : " %02X"), p[i]);
    }
    hlog("  %s:%s", label, line);
}

// Divide-by-zero guard (#3): a DIV/IDIV by zero inside the exe gives 0 (quotient and remainder) and
// the game goes on, instead of closing. A player's Windows PC hit one at exe 008552ff ~5 s after the
// wheel board (STR PCB) was opened; the cause is not known yet, so every guarded division is logged
// with the same details as a crash. [Debug] DivZeroGuard = 0 turns it off.
int g_divzero_guard = 1;
static int divzero_skip(EXCEPTION_POINTERS *e, uintptr_t at) {
    if (!g_divzero_guard || !in_exe_code(at) || IsBadReadPtr((void*)at, 16)) return 0;
    int size = 0, len = div_insn_len((const unsigned char*)at, &size);
    if (!len) return 0;
    CONTEXT *c = e->ContextRecord;
    static volatile LONG seen;
    LONG k = InterlockedIncrement(&seen);
    if (k <= 6) {
        hlog("divisao por zero em exe %08x ignorada (resultado 0, %d bytes, operando de %d bits), vez %ld; "
             "eax=%08lx ebx=%08lx ecx=%08lx edx=%08lx esi=%08lx edi=%08lx",
             exe_va(at), len, size * 8, k, c->Eax, c->Ebx, c->Ecx, c->Edx, c->Esi, c->Edi);
        if (k <= 2) {
            hex_at("codigo", (const BYTE*)at - 24, 40, (const BYTE*)at);
            char line[600];
            ebp_chain(c->Ebp, line, sizeof line, 16);
            hlog("  quadros (ebp):%s", line);
        }
    } else if (k == 7) hlog("divisao por zero: mais casos ignorados sem log");
    if (size == 1) c->Eax &= 0xFFFF0000;                               // AL quotient, AH remainder
    else if (size == 2) { c->Eax &= 0xFFFF0000; c->Edx &= 0xFFFF0000; } // AX, DX
    else { c->Eax = 0; c->Edx = 0; }
    c->Eip += len;
    return 1;
}

static LONG WINAPI crash_logger(EXCEPTION_POINTERS *e) {
    static volatile LONG n;
    DWORD code = e->ExceptionRecord->ExceptionCode;
    if (code == 0xE06D7363 && e->ExceptionRecord->NumberParameters >= 3) {      // C++ throw
        static volatile LONG m;
        if (InterlockedIncrement(&m) > 8) return EXCEPTION_CONTINUE_SEARCH;
        const char *name = "?";
        DWORD *ti = (DWORD*)e->ExceptionRecord->ExceptionInformation[2];
        if (ti && !IsBadReadPtr(ti, 16)) {
            DWORD *cta = (DWORD*)ti[3];
            if (cta && !IsBadReadPtr(cta, 8)) {
                DWORD *ct = (DWORD*)cta[1];
                if (ct && !IsBadReadPtr(ct, 8) && !IsBadReadPtr((void*)(ct[1] + 8), 4)) name = (const char*)(ct[1] + 8);
            }
        }
        char line[600];
        ebp_chain(e->ContextRecord->Ebp, line, sizeof line, 14);
        hlog("excecao C++ %s;%s", name, line);
        return EXCEPTION_CONTINUE_SEARCH;
    }
    if (code != EXCEPTION_ACCESS_VIOLATION && code != EXCEPTION_ILLEGAL_INSTRUCTION &&
        code != EXCEPTION_INT_DIVIDE_BY_ZERO && code != EXCEPTION_STACK_OVERFLOW && code != 0xC0000409)
        return EXCEPTION_CONTINUE_SEARCH;
    uintptr_t at = (uintptr_t)e->ExceptionRecord->ExceptionAddress;
    if (code == EXCEPTION_INT_DIVIDE_BY_ZERO && divzero_skip(e, at)) return EXCEPTION_CONTINUE_EXECUTION;
    if (InterlockedIncrement(&n) > 4) return EXCEPTION_CONTINUE_SEARCH;
    CONTEXT *c = e->ContextRecord;
    char w[80]; where(at, w, sizeof w);
    hlog("FALHA 0x%08lx em %p (acesso %p) eax=%08lx ebx=%08lx ecx=%08lx edx=%08lx esi=%08lx edi=%08lx ebp=%08lx esp=%08lx",
         code, e->ExceptionRecord->ExceptionAddress,
         e->ExceptionRecord->NumberParameters > 1 ? (void*)e->ExceptionRecord->ExceptionInformation[1] : NULL,
         c->Eax, c->Ebx, c->Ecx, c->Edx, c->Esi, c->Edi, c->Ebp, c->Esp);
    hlog("  = %s (%s), thread %lu", w, fault_name(code), GetCurrentThreadId());
    if (exe_va(at) == 0x401ef0 || exe_va(at) == 0x401ef5) {
        // Censo do heap do exe (0x401e40): o PROCESS_HEAP_ENTRY que o HeapWalk
        // devolveu fica em ebp-0x2c; e ele que aponta para a memoria invalida.
        DWORD *e = (DWORD *)(c->Ebp - 0x2c);
        if (!IsBadReadPtr(e, 0x2c))
            hlog("  censo do heap: lpData=%p cbData=%08lx cbOverhead=%u iRegionIndex=%u wFlags=%04x committed=%lu uncommitted=%lu",
                 (void *)e[0], e[1], ((BYTE *)e)[8], ((BYTE *)e)[9], *(WORD *)((BYTE *)e + 0xa), e[3], e[4]);
    }
    hex_at("codigo", (const BYTE*)at - 24, 40, (const BYTE*)at);
    char line[600]; int k = 0;
    DWORD *sp = (DWORD*)c->Esp;
    for (int i = 0; i < 256 && !IsBadReadPtr(sp + i, 4) && k < 540; i++)
        if (in_exe_code(sp[i])) k += snprintf(line + k, sizeof line - k, " %08x", exe_va(sp[i]));
    hlog("  pilha (enderecos do exe, base 0x400000):%s", k ? line : " nenhum");
    ebp_chain(c->Ebp, line, sizeof line, 16);
    hlog("  quadros (ebp):%s", line);
    return EXCEPTION_CONTINUE_SEARCH;
}

// Windows version (or Wine), so a report says where it ran.
static void log_system(void) {
    HMODULE nt = GetModuleHandleA("ntdll.dll");
    const char *(CDECL *wine_ver)(void) = nt ? (void*)GetProcAddress(nt, "wine_get_version") : NULL;
    LONG (WINAPI *rtl_ver)(OSVERSIONINFOW *) = nt ? (void*)GetProcAddress(nt, "RtlGetVersion") : NULL;
    OSVERSIONINFOW v = { sizeof v };
    if (rtl_ver) rtl_ver(&v);
    hlog("sistema: Windows %lu.%lu build %lu%s%s; exe carregado em %p (tamanho %lx)",
         v.dwMajorVersion, v.dwMinorVersion, v.dwBuildNumber,
         wine_ver ? ", Wine " : "", wine_ver ? wine_ver() : "", (void*)g_exe_lo, (unsigned long)(g_exe_hi - g_exe_lo));
}

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID r) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(inst);
        GetModuleFileNameA(NULL, g_dir, MAX_PATH);
        char *p = strrchr(g_dir, '\\'); if (p) p[1] = 0;
        char path[MAX_PATH];
        snprintf(path, sizeof path, "%smkdxhook.log", g_dir);
        g_log = fopen(path, "w");
        // The launcher keeps one mkdxhook.ini per game profile and passes its path
        // (Windows syntax: native on Windows, Z:\... under Wine) in MKDX_HOOK_INI.
        const char *ini = getenv("MKDX_HOOK_INI");
        if (ini && ini[0]) snprintf(g_ini, sizeof g_ini, "%s", ini);
        else snprintf(g_ini, sizeof g_ini, "%smkdxhook.ini", g_dir);
        hlog("mkdxhook carregado. pasta: %s", g_dir);
        hlog("mkdxhook.ini: %s", g_ini);
        exe_range();
        log_system();
        AddVectoredExceptionHandler(1, crash_logger);
        config_load();
        heapdbg_init(cfg_int("Debug", "HeapCheck", 0));
        g_str_port = cfg_int("General", "StrComPort", 1);
        g_divzero_guard = cfg_int("Debug", "DivZeroGuard", 1);
        if (!g_divzero_guard) hlog("protecao contra divisao por zero desligada");
        install_hooks();
        input_init();
        profile_start();
    }
    return TRUE;
}
