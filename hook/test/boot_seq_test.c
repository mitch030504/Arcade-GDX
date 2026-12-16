/* Host test for the boot sequence remap (no Windows, no game).
 *   cc -o boot_seq_test hook/src/boot_seq.c hook/test/boot_seq_test.c
 */
#include <assert.h>
#include <stdio.h>

#include "../src/boot_seq.h"

int main(void)
{
    // With the option off every step is the guest's own.
    for (int id = 0; id <= 5; id++)
        assert(boot_seq_remap(id, 0) == id);

    // Only the legal notice (2) is redirected, and only when asked.
    assert(boot_seq_remap(2, 1) == 4);
    for (int id = 0; id <= 5; id++)
        if (id != 2) assert(boot_seq_remap(id, 1) == id);

    puts("boot_seq: all cases OK");
    return 0;
}
