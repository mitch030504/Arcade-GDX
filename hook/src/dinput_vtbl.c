#include "dinput_vtbl.h"
#include <stdlib.h>
#include <string.h>

void **dinput_vtbl_clone(void *const *vt, unsigned n, unsigned idx, void *fn) {
    void **copy;
    if (!vt || idx >= n) return NULL;
    if (!(copy = malloc(n * sizeof *copy))) return NULL;
    memcpy(copy, vt, n * sizeof *copy);
    copy[idx] = fn;
    return copy;
}
