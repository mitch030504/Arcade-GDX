#include "boot_probe_logic.h"

#include <stdio.h>
#include <string.h>

#define PROBE_MISSING 0xFFFFFFFFu

// A pointer below the first page, or the missing sentinel, is never followed.
static int probe_ptr_usable(uint32_t p)
{
    return p >= 0x10000u && p != PROBE_MISSING;
}

// One dword at base + off, or the missing sentinel. `base` is a pointer the
// guest published, so it is validated before the read.
static uint32_t probe_field(boot_probe_read32 rd, void *ctx,
                            uint32_t base, uint32_t off)
{
    int ok = 0;
    uint32_t v;

    if (!probe_ptr_usable(base)) return PROBE_MISSING;
    v = rd(base + off, &ok, ctx);
    return ok ? v : PROBE_MISSING;
}

// One object root: the fixed image slot `slot` holds the pointer.
static uint32_t probe_root(boot_probe_read32 rd, void *ctx, uint32_t slot,
                           int *readable)
{
    int ok = 0;
    uint32_t p = rd(slot, &ok, ctx);

    if (!ok) return PROBE_MISSING;
    (*readable)++;
    return p;
}

int boot_probe_collect(boot_probe_read32 rd, void *ctx, boot_probe_sample *out)
{
    int readable = 0;
    int i;

    memset(out, 0, sizeof *out);

    out->boot = probe_root(rd, ctx, BOOT_PROBE_BOOT_OBJ, &readable);
    out->row   = probe_field(rd, ctx, out->boot, 0x08);
    out->count = probe_field(rd, ctx, out->boot, 0x70);
    out->link  = probe_field(rd, ctx, out->boot, 0x38);
    out->upd   = probe_field(rd, ctx, out->boot, 0xBB4);

    out->auth   = probe_root(rd, ctx, BOOT_PROBE_AUTH_OBJ, &readable);
    out->astate = probe_field(rd, ctx, out->auth, 0x00);
    out->aerr   = probe_field(rd, ctx, out->auth, 0x04);
    out->abusy  = probe_field(rd, ctx, out->auth, 0x08);
    out->acount = probe_field(rd, ctx, out->auth, 0x10);

    out->net   = probe_root(rd, ctx, BOOT_PROBE_NET_OBJ, &readable);
    out->iface = probe_field(rd, ctx, out->net, 0x04);

    out->mgr    = probe_root(rd, ctx, BOOT_PROBE_MGR_OBJ, &readable);
    out->mstate = probe_field(rd, ctx, out->mgr, 0x00);
    out->mcount = probe_field(rd, ctx, out->mgr, 0x10);
    out->mflag  = probe_field(rd, ctx, out->mgr, 0x08);

    out->errmgr = probe_root(rd, ctx, BOOT_PROBE_ERRMGR_OBJ, &readable);
    out->ecursor = probe_field(rd, ctx, out->errmgr, 0x38);
    for (i = 0; i < 5; i++)
        out->r[i] = probe_field(rd, ctx, out->errmgr, 0x3C + (uint32_t)i * 4u);

    out->seqobj = probe_root(rd, ctx, BOOT_PROBE_SEQ_OBJ, &readable);
    out->sel    = probe_field(rd, ctx, out->seqobj, 0x08);

    out->cam  = probe_root(rd, ctx, BOOT_PROBE_CAM_OBJ, &readable);
    out->cam4 = probe_field(rd, ctx, out->cam, 0x04);

    return readable;
}

int boot_probe_should_log(const boot_probe_sample *s,
                          const boot_probe_sample *last,
                          unsigned tick, unsigned keep)
{
    if (s->row != last->row || s->astate != last->astate) return 1;
    return keep != 0u && (tick % keep) == 0u;
}

void boot_probe_remember(const boot_probe_sample *s, boot_probe_sample *last)
{
    last->row = s->row;
    last->astate = s->astate;
}

void boot_probe_format(char *buf, size_t cap, const boot_probe_sample *s)
{
    if (!buf || cap == 0u) return;
    snprintf(buf, cap,
             "[boot] row=%u count=%u link=%d upd=%u | auth=%08X "
             "state=%u err=%d busy=%u frames=%u | net=%08X "
             "| mgr=%08X mstate=%u mcount=%u mflag=%u | if=%08X "
             "| sel=%u cam4=%u hostip=%s",
             s->row, s->count, (int32_t)s->link, s->upd,
             s->auth, s->astate, (int32_t)s->aerr, s->abusy, s->acount,
             s->net,
             s->mgr, s->mstate, s->mcount, s->mflag, s->iface,
             s->sel, s->cam4, s->hostip[0] ? s->hostip : "?");
}

// Case-insensitive a == b for ASCII (MinGW and glibc disagree on the POSIX
// name, so the two lines are local).
static int probe_ieq(const char *a, const char *b)
{
    size_t i;

    for (i = 0;; i++) {
        char ca = a[i], cb = b[i];
        if (ca >= 'A' && ca <= 'Z') ca = (char)(ca - 'A' + 'a');
        if (cb >= 'A' && cb <= 'Z') cb = (char)(cb - 'A' + 'a');
        if (ca != cb) return 0;
        if (!ca) return 1;
    }
}

int boot_probe_flag_enabled(const char *value)
{
    static const char *on[] = { "1", "on", "true", "yes" };
    size_t i;

    if (!value || !value[0]) return 0;
    for (i = 0; i < sizeof on / sizeof on[0]; i++)
        if (probe_ieq(value, on[i])) return 1;
    return 0;
}
