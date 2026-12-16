// boot_probe_test.c - host test of the pure boot-probe map/format/change logic.
// No Windows, no game: the guest memory is a small fake address->value table.
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "boot_probe_logic.h"

static int failures;

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "[boot-probe-test] FAIL %s:%d: %s\n", \
                __FILE__, __LINE__, #cond); \
        failures++; \
    } \
} while (0)

typedef struct {
    uint32_t addr;
    uint32_t value;
} cell;

typedef struct {
    const cell *map;
    size_t n;
    uint32_t max_addr;   // highest address the probe asked for
    unsigned reads;
} fake_mem;

static uint32_t fake_read32(uint32_t va, int *ok, void *ctx)
{
    fake_mem *m = (fake_mem *)ctx;
    size_t i;

    m->reads++;
    if (va > m->max_addr) m->max_addr = va;
    for (i = 0; i < m->n; i++) {
        if (m->map[i].addr == va) {
            *ok = 1;
            return m->map[i].value;
        }
    }
    *ok = 0;
    return 0;
}

// The full object graph: every root maps to a heap object with known fields.
static const cell full_map[] = {
    { BOOT_PROBE_BOOT_OBJ,   0x20001000u },
    { BOOT_PROBE_AUTH_OBJ,   0x20002000u },
    { BOOT_PROBE_NET_OBJ,    0x20003000u },
    { BOOT_PROBE_MGR_OBJ,    0x20005000u },
    { BOOT_PROBE_ERRMGR_OBJ, 0x20006000u },
    { BOOT_PROBE_SEQ_OBJ,    0x20007000u },
    { BOOT_PROBE_CAM_OBJ,    0x20008000u },
    // boot object
    { 0x20001008u, 5u }, { 0x20001070u, 9u },
    { 0x20001038u, 0xFFFFFFFDu }, { 0x20001BB4u, 77u },
    // auth object
    { 0x20002000u, 2u }, { 0x20002004u, 0xFFFFFF9Du },
    { 0x20002008u, 0u }, { 0x20002010u, 42u },
    // net -> iface
    { 0x20003004u, 0x20004000u },
    // manager
    { 0x20005000u, 1u }, { 0x20005010u, 3u }, { 0x20005008u, 1u },
    // error manager
    { 0x20006038u, 7u }, { 0x2000603Cu, 10u }, { 0x20006040u, 11u },
    { 0x20006044u, 12u }, { 0x20006048u, 13u }, { 0x2000604Cu, 14u },
    // sequence object
    { 0x20007008u, 40u },
    // camera gate
    { 0x20008004u, 1u },
};

static void test_collect_full(void)
{
    fake_mem m = { full_map, sizeof full_map / sizeof full_map[0], 0, 0 };
    boot_probe_sample s;

    CHECK(boot_probe_collect(fake_read32, &m, &s) == 7);
    CHECK(s.boot == 0x20001000u);
    CHECK(s.row == 5u && s.count == 9u && s.link == 0xFFFFFFFDu && s.upd == 77u);
    CHECK(s.auth == 0x20002000u && s.astate == 2u && s.aerr == 0xFFFFFF9Du);
    CHECK(s.abusy == 0u && s.acount == 42u);
    CHECK(s.net == 0x20003000u && s.iface == 0x20004000u);
    CHECK(s.mgr == 0x20005000u && s.mstate == 1u && s.mcount == 3u && s.mflag == 1u);
    CHECK(s.errmgr == 0x20006000u && s.ecursor == 7u);
    CHECK(s.r[0] == 10u && s.r[1] == 11u && s.r[2] == 12u &&
          s.r[3] == 13u && s.r[4] == 14u);
    CHECK(s.seqobj == 0x20007000u && s.sel == 40u);
    CHECK(s.cam == 0x20008000u && s.cam4 == 1u);
}

static void test_missing_and_null_roots_are_not_followed(void)
{
    fake_mem m = { full_map, sizeof full_map / sizeof full_map[0], 0, 0 };
    boot_probe_sample s;

    // No mapping for the boot slot at all.
    m.n = 0;   // nothing readable
    CHECK(boot_probe_collect(fake_read32, &m, &s) == 0);
    CHECK(s.boot == 0xFFFFFFFFu && s.row == 0xFFFFFFFFu);
    CHECK(m.max_addr < 0xFFFFFFF0u);   // never asked for the sentinel + offset

    // The slot exists but holds NULL: no read below the first page.
    {
        static const cell null_boot[] = { { BOOT_PROBE_BOOT_OBJ, 0u } };
        m.map = null_boot;
        m.n = 1;
        m.max_addr = 0;
        m.reads = 0;
        CHECK(boot_probe_collect(fake_read32, &m, &s) == 1);
        CHECK(s.boot == 0u && s.row == 0xFFFFFFFFu);
        CHECK(m.reads == 7);   // one read per root, none for boot+offset
        CHECK(m.max_addr == BOOT_PROBE_SEQ_OBJ);
    }
}

static void test_should_log_and_remember(void)
{
    boot_probe_sample a, last;

    memset(&a, 0, sizeof a);
    memset(&last, 0, sizeof last);
    a.row = 5; a.astate = 2;

    last = a;
    CHECK(boot_probe_should_log(&a, &last, 1, 15) == 0);
    CHECK(boot_probe_should_log(&a, &last, 15, 15) == 1);   // keep-alive

    a.row = 6;
    CHECK(boot_probe_should_log(&a, &last, 1, 15) == 1);    // row change
    boot_probe_remember(&a, &last);
    CHECK(last.row == 6 && last.astate == 2);
    CHECK(boot_probe_should_log(&a, &last, 1, 15) == 0);

    a.astate = 3;
    CHECK(boot_probe_should_log(&a, &last, 2, 15) == 1);    // auth change
}

static void test_format(void)
{
    boot_probe_sample s;
    char line[512];

    memset(&s, 0, sizeof s);
    s.row = 5; s.count = 9; s.link = 0xFFFFFFFDu; s.upd = 77;
    s.auth = 0x20002000u; s.astate = 2; s.aerr = 0xFFFFFF9Du;
    s.abusy = 0; s.acount = 42;
    s.net = 0x20003000u; s.iface = 0x20004000u;
    s.mgr = 0x20005000u; s.mstate = 1; s.mcount = 3; s.mflag = 1;
    s.sel = 40; s.cam4 = 1;
    strcpy(s.hostip, "192.168.8.116");
    boot_probe_format(line, sizeof line, &s);
    CHECK(strcmp(line,
        "[boot] row=5 count=9 link=-3 upd=77 | auth=20002000 state=2 err=-99 "
        "busy=0 frames=42 | net=20003000 | mgr=20005000 mstate=1 mcount=3 "
        "mflag=1 | if=20004000 | sel=40 cam4=1 hostip=192.168.8.116") == 0);
}

static void test_flag(void)
{
    CHECK(boot_probe_flag_enabled("1") == 1);
    CHECK(boot_probe_flag_enabled("on") == 1);
    CHECK(boot_probe_flag_enabled("TRUE") == 1);
    CHECK(boot_probe_flag_enabled("yes") == 1);
    CHECK(boot_probe_flag_enabled(NULL) == 0);
    CHECK(boot_probe_flag_enabled("") == 0);
    CHECK(boot_probe_flag_enabled("0") == 0);
    CHECK(boot_probe_flag_enabled("off") == 0);
    CHECK(boot_probe_flag_enabled("false") == 0);
    CHECK(boot_probe_flag_enabled("2") == 0);
}

int main(void)
{
    test_collect_full();
    test_missing_and_null_roots_are_not_followed();
    test_should_log_and_remember();
    test_format();
    test_flag();

    if (failures) {
        fprintf(stderr, "[boot-probe-test] %d failure(s)\n", failures);
        return 1;
    }
    printf("[boot-probe-test] PASS: object map, null/missing guards, "
           "change detection, format and flag\n");
    return 0;
}
