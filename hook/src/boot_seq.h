#pragma once

/* Boot sequence remap: the guest's sequence ids are 0 boot, 1 "Now Loading",
 * 2 legal notice, 3 logos, 4 demonstration. Skipping the notice means asking
 * for 4 instead of 2; every other step is unchanged. Pure so the operator
 * option's effect is host-testable without the game. */
int boot_seq_remap(int id, int skip_notice);
