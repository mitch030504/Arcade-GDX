// heapdbg.c - registro de blocos do heap do hook com canarias e checagem de dono.
// Ver heapdbg.h. So age quando [Debug] HeapCheck = 1.
#define HD_INTERNAL
#include "heapdbg.h"
#include "hook.h"
#include <stdarg.h>
#include <string.h>

#define HD_MAGIC_LIVE  0x4844424Cu   // "HDBL"
#define HD_MAGIC_FREED 0x48444246u   // "HDBF"
#define HD_MAGIC_DEAD  0x48444244u   // "HDBD"
#define HD_MAGIC_CORRUPT 0x48444243u // "HDBC": bloco ja corrompido, fora da quarentena
#define HD_TAIL_SZ     8
#define HD_MAX_REPORTS 8            // relatos completos por tipo, depois so contagem
#define HD_QUAR_MAX    128          // blocos liberados mantidos (detecta double free/UAF)
#define HD_QUAR_BYTES  (8u << 20)    // teto de bytes na quarentena

typedef struct hd_block {
    uint32_t magic;
    uint32_t size;
    const char *file;
    int line;
    DWORD tid;
    uint32_t seq;
    struct hd_block *prev, *next;   // lista viva ou quarentena
    // dados do usuario em seguida; canaria de HD_TAIL_SZ bytes no fim
} hd_block;

static int g_enabled;
static volatile LONG g_lock;
static hd_block *g_live;
static hd_block *g_quar;           // fila FIFO pela lista next
static hd_block *g_quar_tail;
static unsigned g_quar_n, g_quar_bytes;
static uint32_t g_seq;
static uint32_t g_ops;
static DWORD g_last_report;

enum { R_INVALID_FREE, R_DOUBLE_FREE, R_OVERFLOW, R_UNDERFLOW, R_HEADER, R_UAF, R_REALLOC, R_KINDS };
static const char *g_kind_name[R_KINDS] = {
    "free invalido", "double free", "estouro (canaria final)", "estouro (cabecalho antes do bloco)",
    "cabecalho corrompido", "escrita apos free", "realloc invalido",
};
static unsigned g_reports[R_KINDS];
static unsigned g_events[R_KINDS];

static void lock(void) { while (InterlockedCompareExchange(&g_lock, 1, 0)) Sleep(0); }
static void unlock(void) { InterlockedExchange(&g_lock, 0); }

static void hd_log(const char *fmt, ...) {
    char buf[768];
    va_list ap; va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (g_log) hlog("%s", buf);
    else OutputDebugStringA(buf);
}

static uint32_t tail0(uint32_t size) { return 0xDEADBEEFu ^ (size * 2654435761u); }
static uint32_t tail1(const void *user) { return 0xA5A5A5A5u ^ (uint32_t)(uintptr_t)user; }
static uint32_t *tail_of(hd_block *b) { return (uint32_t *)((char *)(b + 1) + b->size); }
static void *user_of(hd_block *b) { return b + 1; }

static void report(int kind, const char *caller, int line, const char *fmt, ...) {
    char extra[384];
    va_list ap; va_start(ap, fmt);
    vsnprintf(extra, sizeof extra, fmt, ap);
    va_end(ap);
    g_events[kind]++;
    if (g_reports[kind] >= HD_MAX_REPORTS) return;
    g_reports[kind]++;
    hd_log("HEAPDBG %s: %s [chamador %s:%d]%s", g_kind_name[kind], extra,
           caller ? caller : "?", line, g_reports[kind] == HD_MAX_REPORTS && g_events[kind] >= HD_MAX_REPORTS ? " (mais casos so contados)" : "");
}

// Confere cabecalho e canaria de um bloco; devolve 0 se intacto.
static int check_block(hd_block *b, const char *caller, int line, const char *when) {
    if (IsBadReadPtr(b, sizeof *b)) return -1;
    if (b->magic != HD_MAGIC_LIVE) {
        if (b->magic == HD_MAGIC_FREED) return -2;
        report(R_HEADER, caller, line, "bloco %p (%s) cabecalho %08lx, dono %s:%d",
               (void *)b, when, (unsigned long)b->magic, b->file ? b->file : "?", b->line);
        return -1;
    }
    uint32_t *t = tail_of(b);
    if (IsBadReadPtr(t, HD_TAIL_SZ)) {
        report(R_OVERFLOW, caller, line, "bloco %p (%s) fim ilegivel (tam %u, dono %s:%d)",
               (void *)b, when, b->size, b->file ? b->file : "?", b->line);
        return -1;
    }
    if (t[0] != tail0(b->size) || t[1] != tail1(user_of(b))) {
        report(R_OVERFLOW, caller, line, "bloco %p (%s) canaria final %08lx %08lx != %08lx %08lx (tam %u, dono %s:%d)",
               (void *)b, when, (unsigned long)t[0], (unsigned long)t[1],
               (unsigned long)tail0(b->size), (unsigned long)tail1(user_of(b)),
               b->size, b->file ? b->file : "?", b->line);
        return -1;
    }
    return 0;
}

static void sweep(const char *caller, int line) {
    unsigned live = 0;
    for (hd_block *b = g_live; b; b = b->next) {
        if (IsBadReadPtr(b, sizeof *b)) { report(R_HEADER, caller, line, "registro vivo ilegivel em %p", (void *)b); break; }
        live++;
        if (b->magic != HD_MAGIC_LIVE) {
            report(R_HEADER, caller, line, "bloco %p da lista viva com cabecalho %08lx (dono %s:%d)",
                   (void *)b, (unsigned long)b->magic, b->file ? b->file : "?", b->line);
            continue;
        }
        check_block(b, caller, line, "varredura");
    }
    for (hd_block *b = g_quar; b; b = b->next) {
        if (IsBadReadPtr(b, sizeof *b)) { report(R_HEADER, caller, line, "quarentena ilegivel em %p", (void *)b); break; }
        if (b->magic == HD_MAGIC_CORRUPT) continue;
        if (b->magic != HD_MAGIC_FREED) {
            report(R_HEADER, caller, line, "bloco %p da quarentena com cabecalho %08lx (dono %s:%d)",
                   (void *)b, (unsigned long)b->magic, b->file ? b->file : "?", b->line);
            continue;
        }
        uint32_t *t = tail_of(b);
        if (IsBadReadPtr(t, HD_TAIL_SZ)) { report(R_UAF, caller, line, "bloco liberado %p com fim ilegivel (dono %s:%d)", (void *)b, b->file, b->line); continue; }
        if (t[0] != tail0(b->size) || t[1] != tail1(user_of(b)))
            report(R_UAF, caller, line, "bloco liberado %p (tam %u, dono %s:%d) foi escrito depois do free",
                   (void *)b, b->size, b->file ? b->file : "?", b->line);
    }
    (void)live;
}

static void unlink_live(hd_block *b) {
    if (b->prev) b->prev->next = b->next; else g_live = b->next;
    if (b->next) b->next->prev = b->prev;
    b->prev = b->next = NULL;
}

static void quarantine_push(hd_block *b) {
    b->next = NULL;
    if (g_quar_tail) g_quar_tail->next = b; else g_quar = b;
    b->prev = g_quar_tail;
    g_quar_tail = b;
    g_quar_n++; g_quar_bytes += b->size;
    while (g_quar && (g_quar_n > HD_QUAR_MAX || g_quar_bytes > HD_QUAR_BYTES)) {
        hd_block *old = g_quar;
        g_quar = old->next;
        if (g_quar) g_quar->prev = NULL; else g_quar_tail = NULL;
        g_quar_n--; g_quar_bytes -= old->size;
        old->magic = HD_MAGIC_DEAD;
        free(old);
    }
}

static hd_block *find_live(void *p) {
    for (hd_block *b = g_live; b; b = b->next) {
        if (IsBadReadPtr(b, sizeof *b)) return NULL;
        if (user_of(b) == p) return b;
    }
    return NULL;
}
static hd_block *find_quar(void *p) {
    for (hd_block *b = g_quar; b; b = b->next) {
        if (IsBadReadPtr(b, sizeof *b)) return NULL;
        if (user_of(b) == p) return b;
    }
    return NULL;
}

static void maybe_report(DWORD now) {
    if (now - g_last_report < 15000) return;
    g_last_report = now;
    unsigned n = 0;
    for (hd_block *b = g_live; b; b = b->next) n++;
    hd_log("HEAPDBG resumo: %u blocos vivos, %u na quarentena (%u bytes), %u operacoes",
           n, g_quar_n, g_quar_bytes, g_ops);
}

static void note_op(const char *caller, int line) {
    g_ops++;
    if ((g_ops & 7) == 0) sweep(caller, line);
    maybe_report(GetTickCount());
}

void *hd_malloc(size_t n, const char *file, int line) {
    if (!g_enabled) return malloc(n);
    lock();
    note_op(file, line);
    hd_block *b = malloc(sizeof *b + n + HD_TAIL_SZ);
    if (b) {
        b->magic = HD_MAGIC_LIVE; b->size = (uint32_t)n; b->file = file; b->line = line;
        b->tid = GetCurrentThreadId(); b->seq = ++g_seq;
        b->prev = NULL; b->next = g_live; if (g_live) g_live->prev = b; g_live = b;
        uint32_t *t = tail_of(b); t[0] = tail0(b->size); t[1] = tail1(user_of(b));
    }
    unlock();
    return b ? user_of(b) : NULL;
}

void *hd_calloc(size_t count, size_t size, const char *file, int line) {
    if (!g_enabled) return calloc(count, size);
    size_t n = count * size;
    if (size && n / size != count) return NULL;
    void *p = hd_malloc(n, file, line);
    if (p) memset(p, 0, n);
    return p;
}

void hd_free(void *p, const char *file, int line) {
    if (!p) return;
    if (!g_enabled) { free(p); return; }
    lock();
    note_op(file, line);
    hd_block *b = find_live(p);
    if (!b) {
        hd_block *q = find_quar(p);
        if (q) report(R_DOUBLE_FREE, file, line, "%p (alocado em %s:%d, ja liberado)", p, q->file ? q->file : "?", q->line);
        else report(R_INVALID_FREE, file, line, "%p nao pertence ao hook", p);
        unlock();
        return;   // nao entrega ao heap real: ponteiro selvagem derrubaria o processo
    }
    if (check_block(b, file, line, "free") != 0) {
        // bloco corrompido: tira do registro mas nao devolve ao heap real
        unlink_live(b);
        b->magic = HD_MAGIC_CORRUPT;
        quarantine_push(b);
        unlock();
        return;
    }
    unlink_live(b);
    b->magic = HD_MAGIC_FREED;
    b->file = file; b->line = line; b->tid = GetCurrentThreadId();
    quarantine_push(b);
    unlock();
}

void *hd_realloc(void *p, size_t n, const char *file, int line) {
    if (!g_enabled) return realloc(p, n);
    if (!p) return hd_malloc(n, file, line);
    if (!n) { hd_free(p, file, line); return NULL; }
    lock();
    note_op(file, line);
    hd_block *b = find_live(p);
    if (!b) {
        report(R_REALLOC, file, line, "%p nao pertence ao hook", p);
        unlock();
        return NULL;
    }
    if (check_block(b, file, line, "realloc") != 0) { unlock(); return NULL; }
    size_t old = b->size;
    unlock();
    void *q = hd_malloc(n, file, line);
    if (q) { memcpy(q, p, old < n ? old : n); hd_free(p, file, line); }
    return q;
}

void heapdbg_init(int enabled) {
    g_enabled = enabled ? 1 : 0;
    g_last_report = GetTickCount();
    if (g_enabled) {
        hd_log("HEAPDBG ativo: malloc/calloc/realloc/free do hook rastreados (canarias + dono + quarentena)");
        hd_log("HEAPDBG watchdog do heap do processo a cada 5 s (HeapValidate; despejo de entradas no primeiro erro)");
        extern DWORD WINAPI heapdbg_watchdog(LPVOID);
        HANDLE th = CreateThread(NULL, 0, (LPTHREAD_START_ROUTINE)heapdbg_watchdog, NULL, 0, NULL);
        if (th) CloseHandle(th);
    }
}

// HeapValidate no heap do processo; se falhar, despeja as entradas do HeapWalk.
// Chamado pelo watchdog e na saida (antes do heap-walk do CRT do jogo).
static void validate_process_heap(const char *why, int always_log) {
    HANDLE hp = GetProcessHeap();
    BOOL ok = HeapValidate(hp, 0, NULL);
    if (ok) {
        if (always_log) hd_log("HEAPDBG heap do processo (%s): HeapValidate = 1 (valido)", why);
        return;
    }
    SYSTEMTIME st; GetLocalTime(&st);
    hd_log("HEAPDBG heap do processo (%s): HeapValidate = 0 (INVALIDO) as %02d:%02d:%02d.%03d, thread %lu",
           why, st.wHour, st.wMinute, st.wSecond, st.wMilliseconds, GetCurrentThreadId());
    // Marcador no stderr: com WINEDEBUG=+heap ele fica em ordem com o rastro do
    // heap do Wine, e a ultima operacao antes deste ponto e a suspeita.
    fprintf(stderr, "HEAPDBG INVALID at tick %lu thread %lu\n", (unsigned long)GetTickCount(), (unsigned long)GetCurrentThreadId());
    fflush(stderr);
    PROCESS_HEAP_ENTRY e;
    memset(&e, 0, sizeof e);
    int n = 0, busy = 0, shown = 0;
    unsigned long long total = 0;
    while (HeapWalk(hp, &e)) {
        n++;
        if (e.wFlags & PROCESS_HEAP_ENTRY_BUSY) { busy++; total += e.cbData; }
        if (shown < 60 || e.cbData > (64u << 20)) {
            hd_log("HEAPDBG heap entrada %d: data %p tam %lu flags %04x", n, e.lpData,
                   (unsigned long)e.cbData, e.wFlags);
            shown++;
        }
    }
    hd_log("HEAPDBG heap: %d entradas, %d em uso, %llu bytes em uso; HeapWalk terminou com erro %lu",
           n, busy, total, (unsigned long)GetLastError());
}

DWORD WINAPI heapdbg_watchdog(LPVOID unused) {
    (void)unused;
    for (;;) {
        Sleep(5000);
        if (!g_enabled) continue;
        validate_process_heap("watchdog", 0);
    }
    return 0;
}

void heapdbg_summary(void) {
    if (!g_enabled) return;
    validate_process_heap("saida", 1);
    lock();
    unsigned n = 0;
    for (hd_block *b = g_live; b; b = b->next) n++;
    hd_log("HEAPDBG final: %u blocos vivos, %u na quarentena (%u bytes), %u operacoes, %u eventos",
           n, g_quar_n, g_quar_bytes, g_ops, g_events[0] + g_events[1] + g_events[2] + g_events[3] + g_events[4] + g_events[5] + g_events[6]);
    for (int k = 0; k < R_KINDS; k++)
        if (g_events[k]) hd_log("HEAPDBG   %s: %u", g_kind_name[k], g_events[k]);
    unlock();
}
