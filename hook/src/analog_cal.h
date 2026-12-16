#pragma once

/* The six JVS analog calibration values the guest's Test Mode I/O -> Analog
 * page captures into the operator record (+0x28..+0x3C): steering
 * centre/full end, accelerator rest/full press and brake rest/full press.
 * The loader publishes raw JVS values through the same spans, so the factory
 * values reproduce the cabinet record exactly and an operator calibration
 * (in game or learned with F10) can narrow or shift them. */

typedef struct {
    unsigned wheel_center, wheel_max;
    unsigned accel_center, accel_max;
    unsigned brake_center, brake_max;
} analog_cal;

enum { ANALOG_AXIS_WHEEL, ANALOG_AXIS_ACCEL, ANALOG_AXIS_BRAKE, ANALOG_AXIS_COUNT };

/* Smallest observed travel (16-bit axis counts) a learn accepts: a wheel that
 * was never turned must not narrow the published span. */
#define ANALOG_CAL_MIN_TRAVEL 2000

/* The cabinet's own record defaults (testmode_schema.py): 0x0FFE..0xF000 about
 * 0x7FFF for the wheel, 0xA000..0xD000 for both pedals. */
void analog_cal_factory(analog_cal *c);

/* 1 when every pair is inside 0..0xFFFF and has a non-zero span. */
int analog_cal_valid(const analog_cal *c);

/* Steering: t is -1..1 with 0 at the centre. The short side is reflected
 * around the centre (min = 2*centre - max, floored at 0), so the factory
 * record gives exactly 0x0FFE at t = -1. */
unsigned analog_cal_steer(const analog_cal *c, float t);

/* Pedal: t is 0..1 from rest. A max below the centre pulls the other way. */
unsigned analog_cal_pedal(unsigned center, unsigned max, float t);

/* Learn one axis from its observed raw range (-32768..32767): keep the
 * configured centre and project the travel onto the cabinet span (wheel
 * 0x7001, pedals 0x3000 at full 16-bit travel). Returns 1 and fills `out`,
 * or 0 with a reason in `err`. `base` and `out` may be the same object. */
int analog_cal_learn_axis(const analog_cal *base, int axis,
                          int raw_min, int raw_max,
                          analog_cal *out, char *err, int errlen);

/* 0..0xFFFF from decimal or 0x-prefixed text; 0 on junk or out of range. */
int analog_cal_parse(const char *text, unsigned *out);
