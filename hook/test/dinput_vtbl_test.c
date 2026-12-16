// Host test for the per-instance vtable clone (no Windows, no game).
#include "../src/dinput_vtbl.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

static void fn_a(void) {}
static void fn_b(void) {}
static void fn_c(void) {}
static void fn_new(void) {}

int main(void) {
    void *const vt[3] = { (void *)fn_a, (void *)fn_b, (void *)fn_c };
    void **copy = dinput_vtbl_clone(vt, 3, 1, (void *)fn_new);

    assert(copy && copy != vt);
    assert(copy[0] == (void *)fn_a);
    assert(copy[1] == (void *)fn_new);
    assert(copy[2] == (void *)fn_c);
    assert(vt[1] == (void *)fn_b);   // the shared table is untouched

    // A second clone is independent of the first.
    void **copy2 = dinput_vtbl_clone(vt, 3, 2, (void *)fn_new);
    assert(copy2 && copy2[1] == (void *)fn_b && copy2[2] == (void *)fn_new);
    assert(copy[2] == (void *)fn_c);

    // Bad arguments are refused rather than reading out of bounds.
    assert(!dinput_vtbl_clone(NULL, 3, 0, (void *)fn_new));
    assert(!dinput_vtbl_clone(vt, 3, 3, (void *)fn_new));
    assert(!dinput_vtbl_clone(vt, 0, 0, (void *)fn_new));

    free(copy);
    free(copy2);
    puts("dinput_vtbl: all cases OK");
    return 0;
}
