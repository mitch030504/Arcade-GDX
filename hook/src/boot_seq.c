#include "boot_seq.h"

int boot_seq_remap(int id, int skip_notice)
{
    return (id == 2 && skip_notice) ? 4 : id;
}
