/* Host test for the analog calibration helpers (no Windows, no game, no wheel).
 *   cc -o analog_cal_test hook/src/analog_cal.c hook/test/analog_cal_test.c
 */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "../src/analog_cal.h"

int main(void)
{
    analog_cal c, o;
    unsigned v;
    char err[128];

    // The factory record is the cabinet's own: 0x0FFE..0xF000 about 0x7FFF
    // for the wheel, 0xA000..0xD000 for both pedals.
    analog_cal_factory(&c);
    assert(c.wheel_center == 0x7FFF && c.wheel_max == 0xF000);
    assert(c.accel_center == 0xA000 && c.accel_max == 0xD000);
    assert(c.brake_center == 0xA000 && c.brake_max == 0xD000);
    assert(analog_cal_valid(&c));

    assert(analog_cal_steer(&c, 0.f) == 0x7FFF);
    assert(analog_cal_steer(&c, 1.f) == 0xF000);
    assert(analog_cal_steer(&c, -1.f) == 0x0FFE);       // reflected short side
    assert(analog_cal_steer(&c, 2.f) == 0xF000);        // clamped
    assert(analog_cal_steer(&c, -2.f) == 0x0FFE);
    assert(analog_cal_pedal(c.accel_center, c.accel_max, 0.f) == 0xA000);
    assert(analog_cal_pedal(c.accel_center, c.accel_max, 1.f) == 0xD000);
    assert(analog_cal_pedal(c.accel_center, c.accel_max, .5f) == 0xB800);
    assert(analog_cal_pedal(c.brake_center, c.brake_max, 2.f) == 0xD000);
    assert(analog_cal_pedal(c.brake_center, c.brake_max, -1.f) == 0xA000);

    // A shifted centre keeps the negative side symmetric and inside u16.
    c.wheel_center = 0x1000;
    assert(analog_cal_steer(&c, 0.f) == 0x1000);
    assert(analog_cal_steer(&c, -1.f) == 0x0000);        // floored at 0
    analog_cal_factory(&c);

    // A valid 16-bit range learns the factory spans back exactly.
    assert(analog_cal_learn_axis(&c, ANALOG_AXIS_WHEEL, -32768, 32767, &o, err, sizeof err));
    assert(o.wheel_max == 0xF000);
    assert(o.wheel_center == 0x7FFF);
    assert(analog_cal_learn_axis(&c, ANALOG_AXIS_ACCEL, -32768, 32767, &o, err, sizeof err));
    assert(o.accel_max == 0xD000);
    assert(analog_cal_learn_axis(&c, ANALOG_AXIS_BRAKE, -32768, 32767, &o, err, sizeof err));
    assert(o.brake_max == 0xD000);

    // Half travel learns half the span.
    assert(analog_cal_learn_axis(&c, ANALOG_AXIS_WHEEL, -16384, 16383, &o, err, sizeof err));
    assert(o.wheel_max > 0x7FFF && o.wheel_max < 0xF000);
    assert(o.wheel_max == 0x7FFF + 0x3800);              // 0x7001/2 rounded

    // In-place learning is safe (base and out are the same object).
    o = c;
    assert(analog_cal_learn_axis(&o, ANALOG_AXIS_ACCEL, -32768, 32767, &o, err, sizeof err));
    assert(o.accel_max == 0xD000);

    // Too little travel is refused with the axis named.
    assert(!analog_cal_learn_axis(&c, ANALOG_AXIS_WHEEL, 0, 100, &o, err, sizeof err));
    assert(strstr(err, "wheel") != NULL);
    assert(!analog_cal_learn_axis(&c, ANALOG_AXIS_BRAKE, 0, ANALOG_CAL_MIN_TRAVEL - 1, &o, err, sizeof err));
    assert(strstr(err, "brake") != NULL);

    // A centre at the top cannot grow any further.
    o.wheel_center = 0xFFFF;
    assert(!analog_cal_learn_axis(&o, ANALOG_AXIS_WHEEL, 0, 65535, &o, err, sizeof err));

    // Values are 0..0xFFFF, decimal or 0x hex, with surrounding blanks.
    assert(analog_cal_parse("0xF000", &v) && v == 0xF000);
    assert(analog_cal_parse(" 57344 ", &v) && v == 57344);
    assert(analog_cal_parse("0", &v) && v == 0);
    assert(!analog_cal_parse("65536", &v));
    assert(!analog_cal_parse("-1", &v));
    assert(!analog_cal_parse("junk", &v));
    assert(!analog_cal_parse("", &v));
    assert(!analog_cal_parse("12x", &v));

    puts("analog_cal: all cases OK");
    return 0;
}
