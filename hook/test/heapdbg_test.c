// Teste do heapdbg: cada cenario deve aparecer no log com o tipo certo.
#include <windows.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include "heapdbg.h"

FILE *g_log;
void hlog(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

int main(int argc, char **argv) {
    const char *path = argc > 1 ? argv[1] : "heapdbg_test.log";
    g_log = fopen(path, "w");
    if (!g_log) return 2;
    heapdbg_init(1);

    char *p = malloc(16);
    memset(p, 'x', 16);
    free(p);                                   // valido

    char *o = malloc(16);
    memset(o, 'A', 20);                         // estoura a canaria final
    free(o);

    char *d = malloc(8);
    free(d);
    free(d);                                   // double free

    free((void *)0x12345678);                   // free invalido

    char *r = malloc(10);
    r = realloc(r, 100);                        // valido
    free(r);

    char *z = calloc(4, 8);                     // valido
    free(z);

    heapdbg_summary();
    fclose(g_log);
    return 0;
}
