// Host test for the Test Mode key schedule (no Windows, no game).
//   gcc -o /tmp/schedtest hook/src/input_map.c hook/test/input_schedule_test.c
#include <assert.h>
#include <stdio.h>

#include "../src/input_map.h"

static const char *const names[] = { "up", "down", "enter", "test" };
enum { K_UP, K_DOWN, K_ENTER, K_TEST, K_COUNT };

int main(void)
{
    input_pulse p[8];
    int n;

    n = input_schedule_parse("", names, K_COUNT, p, 8);
    assert(n == 0);

    // One pulse, default 150 ms: active on [1000, 1150).
    n = input_schedule_parse("1000:up", names, K_COUNT, p, 8);
    assert(n == 1 && p[0].at_ms == 1000 && p[0].len_ms == 150 && p[0].action == K_UP);
    assert(input_schedule_active(p, n, K_UP, 1000));
    assert(input_schedule_active(p, n, K_UP, 1149));
    assert(!input_schedule_active(p, n, K_UP, 999));
    assert(!input_schedule_active(p, n, K_UP, 1150));
    assert(!input_schedule_active(p, n, K_DOWN, 1000));

    // Spaces around every field, case-insensitive name, explicit duration.
    n = input_schedule_parse(" 2000 : DOWN : 500 ", names, K_COUNT, p, 8);
    assert(n == 1 && p[0].at_ms == 2000 && p[0].len_ms == 500 && p[0].action == K_DOWN);
    assert(input_schedule_active(p, n, K_DOWN, 2499));
    assert(!input_schedule_active(p, n, K_DOWN, 2500));

    // Several steps; an explicit duration of 0 holds until the end.
    n = input_schedule_parse("100:up, 200:enter:0", names, K_COUNT, p, 8);
    assert(n == 2);
    assert(input_schedule_active(p, n, K_ENTER, 200));
    assert(input_schedule_active(p, n, K_ENTER, 100000));
    assert(input_schedule_active(p, n, K_UP, 249));
    assert(!input_schedule_active(p, n, K_UP, 250));

    // Unknown names, negative times, junk and empty fields are skipped; a
    // missing duration falls back to 150 ms.
    n = input_schedule_parse("junk,-5:up,10:nope,20:down:", names, K_COUNT, p, 8);
    assert(n == 1 && p[0].action == K_DOWN && p[0].len_ms == 150);

    // The output cap is honoured.
    n = input_schedule_parse("1:up,2:up,3:up,4:up,5:up,6:up,7:up,8:up,9:up", names, K_COUNT, p, 8);
    assert(n == 8);

    // Overlapping pulses: any active one wins.
    n = input_schedule_parse("1000:up:100,1050:up:100", names, K_COUNT, p, 8);
    assert(n == 2);
    assert(input_schedule_active(p, n, K_UP, 1075));
    assert(!input_schedule_active(p, n, K_UP, 1150));

    // No unsigned wrap near the top of the range, and len 0 stays active there.
    {
        unsigned long big = ~0ul - 10;
        p[0].at_ms = big; p[0].len_ms = 100; p[0].action = K_TEST;
        assert(input_schedule_active(p, 1, K_TEST, big));
        assert(input_schedule_active(p, 1, K_TEST, big + 5));
        assert(!input_schedule_active(p, 1, K_TEST, 5));
        p[0].len_ms = 0;
        assert(input_schedule_active(p, 1, K_TEST, big + 5));
    }

    puts("input_schedule: all cases OK");
    return 0;
}
