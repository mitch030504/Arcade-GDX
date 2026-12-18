// heapdbg - rastreador de corrupcao do heap do proprio hook.
//
// Todo malloc/calloc/realloc/free do codigo do hook passa por aqui quando
// [Debug] HeapCheck = 1: cada bloco ganha um cabecalho com dono (arquivo:linha)
// e thread, uma canaria no fim dos dados, e fica num registro de blocos vivos.
// A primeira liberacao invalida (ponteiro que nao e nosso, double free, bloco
// ja liberado) e o primeiro estouro de canaria/cabecalho sao gravados no
// mkdxhook.log com o chamador e o dono original.
//
// heapdbg.c define HD_INTERNAL para falar com o malloc/free de verdade.
#pragma once
#include <stdlib.h>
#include <stddef.h>

#ifndef HD_INTERNAL
void *hd_malloc(size_t n, const char *file, int line);
void *hd_calloc(size_t count, size_t size, const char *file, int line);
void *hd_realloc(void *p, size_t n, const char *file, int line);
void hd_free(void *p, const char *file, int line);
#define malloc(n)     hd_malloc((n), __FILE__, __LINE__)
#define calloc(c, s)  hd_calloc((c), (s), __FILE__, __LINE__)
#define realloc(p, n) hd_realloc((p), (n), __FILE__, __LINE__)
#define free(p)       hd_free((p), __FILE__, __LINE__)
#endif

void heapdbg_init(int enabled);
void heapdbg_summary(void);
