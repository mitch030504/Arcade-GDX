// Host test for the pure FFB lifecycle/selection/status decisions (no Windows).
//   gcc -O2 -Wall -o /tmp/ffb_logic_test hook/src/ffb_logic.c hook/test/ffb_logic_test.c
#include <assert.h>
#include <stdio.h>

#include "../src/ffb_logic.h"

static void test_tier(void)
{
    assert(ffb_device_tier(0x16, 0, NULL) == FFB_DEV_WHEEL);       // driving
    assert(ffb_device_tier(0x17, 0, NULL) == FFB_DEV_WHEEL);       // flight
    assert(ffb_device_tier(0x14, 0xB677044Fu, NULL) == FFB_DEV_WHEEL); // T150 VID
    assert(ffb_device_tier(0x14, 0x130428DEu, "Steam Controller") == FFB_DEV_PAD);
    assert(ffb_device_tier(0x14, 0, "Generic USB Joystick") == FFB_DEV_PAD);
    assert(ffb_device_tier(0x14, 0, "USB Racing Wheel") == FFB_DEV_WHEEL);
    assert(ffb_device_tier(0x01, 0, "Keyboard") == FFB_DEV_OTHER);
}

static void test_score_pick(void)
{
    FfbCandidate c[3] = {
        { 1, 0, ffb_device_score(1, 0x14, 0x130428DEu, "Steam Controller") },
        { 1, 1, ffb_device_score(1, 0x16, 0xB677044Fu, "Thrustmaster T150RS") },
        { 0, 2, ffb_device_score(0, 0x16, 0xB677044Fu, "No FF wheel") },
    };
    assert(c[1].score > c[0].score);              // wheel beats pad
    assert(c[2].score < 0);                       // no FF is rejected
    assert(ffb_pick_device(c, 3) == 1);
    assert(ffb_pick_device(c, 1) == 0);           // first when only the pad exists
    assert(ffb_pick_device(c, 0) == -1);
}

static void test_parse(void)
{
    FfbFrame f;
    const unsigned char idle[10] = { 0xFF, 0xFF, 0xFF, 0x01, 0, 0, 0, 0, 0, 0 };
    const unsigned char max[10] = { 0xFF, 0xFF, 0xFF, 0x03, 0x7F, 0, 0x7F, 0, 0x81, 0 };
    const unsigned char high[10] = { 0xFF, 0xFF, 0x00, 0x04, 0, 0, 0, 0, 0, 0 };
    const unsigned char other[10] = { 0x00, 0xFF, 0xFF, 0x03, 0, 0, 0, 0, 0, 0 };

    assert(ffb_parse_frame(idle, sizeof idle, &f) && f.pos_raw == 511);
    assert(ffb_parse_frame(max, sizeof max, &f));
    assert(f.pos_raw == 1023 && f.vib == 127 && f.force == 127 && f.aux == -127);
    assert(ffb_parse_frame(high, sizeof high, &f) && f.pos_raw == 1024);
    assert(!ffb_parse_frame(idle, 9, &f));        // short write
    assert(!ffb_parse_frame(other, sizeof other, &f));
    assert(!ffb_parse_frame(NULL, 10, &f));
}

static void test_wire_pos(void)
{
    int clamped, prev = -1;

    assert(ffb_wire_pos(-1, 1023, &clamped) == 0 && clamped);
    assert(ffb_wire_pos(0, 1023, &clamped) == 0 && !clamped);
    assert(ffb_wire_pos(511, 1023, &clamped) == 511 && !clamped);   // idle stays centre
    assert(ffb_wire_pos(1023, 1023, &clamped) == 1023 && !clamped);
    assert(ffb_wire_pos(1024, 1023, &clamped) == 1023 && clamped);
    assert(ffb_wire_pos(16383, 1023, &clamped) == 1023 && clamped);
    assert(ffb_wire_pos(900, 800, &clamped) == 800 && clamped);
    assert(ffb_wire_pos(500, -5, &clamped) == 0 && clamped);

    // Monotone and bounded for every raw wire value.
    for (int raw = 0; raw <= 16383; raw++) {
        int v = ffb_wire_pos(raw, 1023, &clamped);
        assert(v >= 0 && v <= 1023 && v >= prev);
        prev = v;
    }
}

static void test_side(void)
{
    assert(ffb_side(800, 0, FFB_SIGN_HELD) == 1);
    assert(ffb_side(200, 0, FFB_SIGN_HELD) == -1);
    assert(ffb_side(800, 0, FFB_SIGN_OPPOSE) == -1);
    assert(ffb_side(200, 0, FFB_SIGN_OPPOSE) == 1);
    assert(ffb_side(800, 0, FFB_SIGN_TARGET) == 1);      // no aux: falls back to held
    assert(ffb_side(800, -5, FFB_SIGN_TARGET) == -1);
    assert(ffb_side(200, 5, FFB_SIGN_TARGET) == 1);
    assert(ffb_side(512, 5, FFB_SIGN_TARGET) == 1);
    assert(ffb_side(511, 0, FFB_SIGN_HELD) == 0);        // idle dead band
}

static void test_time(void)
{
    assert(ffb_elapsed(1000, 500, 500));
    assert(!ffb_elapsed(1000, 501, 500));
    assert(ffb_elapsed(0x10, 0xFFFFFFF0u, 0x20));        // wrap-safe

    assert(ffb_watchdog_expired(1000, 500, 1, 500));
    assert(!ffb_watchdog_expired(999, 500, 1, 500));
    assert(!ffb_watchdog_expired(1000, 500, 0, 500));
    assert(!ffb_watchdog_expired(1000, 0, 1, 500));

    assert(ffb_backoff_next(0, 1000, 5000) == 1000);
    assert(ffb_backoff_next(1000, 1000, 5000) == 2000);
    assert(ffb_backoff_next(4000, 1000, 5000) == 5000);
    assert(ffb_backoff_next(5000, 1000, 5000) == 5000);
}

static void test_acquire(void)
{
    assert(ffb_acquire_class(1, 0) == FFB_ACQ_OK);
    assert(ffb_acquire_class(0, FFB_HR_ACQUIRED) == FFB_ACQ_OK);
    assert(ffb_acquire_class(0, FFB_HR_NOTACQUIRED) == FFB_ACQ_TRANSIENT);
    assert(ffb_acquire_class(0, FFB_HR_INPUTLOST) == FFB_ACQ_LOST);
    assert(ffb_acquire_class(0, FFB_HR_UNPLUGGED) == FFB_ACQ_LOST);
    assert(ffb_acquire_class(0, 0x80070005ul) == FFB_ACQ_DENIED);
}

static void test_host_ack(void)
{
    assert(ffb_host_ack_action(1, -1) == FFB_ACK_WRITE);   // first pause
    assert(ffb_host_ack_action(1, 0) == FFB_ACK_WRITE);    // stop file reappeared
    assert(ffb_host_ack_action(1, 1) == FFB_ACK_NONE);     // ack already written once
    assert(ffb_host_ack_action(0, 1) == FFB_ACK_REMOVE);   // resume
    assert(ffb_host_ack_action(0, -1) == FFB_ACK_REMOVE);  // stale ack at startup
    assert(ffb_host_ack_action(0, 0) == FFB_ACK_NONE);
}

int main(void)
{
    test_tier();
    test_score_pick();
    test_parse();
    test_wire_pos();
    test_side();
    test_time();
    test_acquire();
    test_host_ack();
    puts("ffb_logic: all cases OK");
    return 0;
}
