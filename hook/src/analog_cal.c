#include "analog_cal.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>

#define U16_MAX 0xFFFFu

static unsigned clamp_u16(long v)
{
    if (v < 0) return 0;
    if (v > (long)U16_MAX) return U16_MAX;
    return (unsigned)v;
}

static int span_ok(unsigned center, unsigned max)
{
    long span = (long)max - (long)center;
    if (span < 0) span = -span;
    return span > 0;
}

void analog_cal_factory(analog_cal *c)
{
    if (!c) return;
    c->wheel_center = 0x7FFF;
    c->wheel_max = 0xF000;
    c->accel_center = 0xA000;
    c->accel_max = 0xD000;
    c->brake_center = 0xA000;
    c->brake_max = 0xD000;
}

int analog_cal_valid(const analog_cal *c)
{
    if (!c) return 0;
    if (c->wheel_center > U16_MAX || c->wheel_max > U16_MAX ||
        c->accel_center > U16_MAX || c->accel_max > U16_MAX ||
        c->brake_center > U16_MAX || c->brake_max > U16_MAX)
        return 0;
    return span_ok(c->wheel_center, c->wheel_max) &&
           span_ok(c->accel_center, c->accel_max) &&
           span_ok(c->brake_center, c->brake_max);
}

unsigned analog_cal_steer(const analog_cal *c, float t)
{
    long center, span, v;

    if (!c) return 0x7FFF;
    if (t < -1.f) t = -1.f;
    else if (t > 1.f) t = 1.f;
    center = (long)c->wheel_center;
    if (t >= 0.f) {
        span = (long)c->wheel_max - center;
        v = center + (long)(t * (float)span + 0.5f);
    } else {
        /* The guest's short side is the reflection of the long one; it can
         * never cross 0. */
        long min = center - ((long)c->wheel_max - center);
        if (min < 0) min = 0;
        span = center - min;
        v = center + (long)(t * (float)span - 0.5f);
    }
    return clamp_u16(v);
}

unsigned analog_cal_pedal(unsigned center, unsigned max, float t)
{
    long span = (long)(int)max - (long)(int)center;
    long v;

    if (t < 0.f) t = 0.f;
    else if (t > 1.f) t = 1.f;
    v = (long)center + (long)(t * (float)span + (span >= 0 ? 0.5f : -0.5f));
    return clamp_u16(v);
}

/* Project `travel` 16-bit counts onto `span` cabinet counts (rounded). */
static long project(long travel, long span)
{
    if (travel < 0) travel = -travel;
    if (travel > (long)U16_MAX) travel = (long)U16_MAX;
    return (travel * span + (long)U16_MAX / 2) / (long)U16_MAX;
}

int analog_cal_learn_axis(const analog_cal *base, int axis,
                          int raw_min, int raw_max,
                          analog_cal *out, char *err, int errlen)
{
    analog_cal b, o;
    long travel = (long)raw_max - (long)raw_min;
    const char *name;

    if (err && errlen) err[0] = 0;
    if (!base || !out || axis < 0 || axis >= ANALOG_AXIS_COUNT) {
        if (err && errlen) snprintf(err, errlen, "invalid analog axis");
        return 0;
    }
    b = *base;
    o = b;
    if (travel < 0) travel = -travel;
    name = axis == ANALOG_AXIS_WHEEL ? "wheel"
         : axis == ANALOG_AXIS_ACCEL ? "accel" : "brake";
    if (travel < ANALOG_CAL_MIN_TRAVEL) {
        if (err && errlen)
            snprintf(err, errlen,
                     "%s travel %ld counts, need at least %d: move it through its course",
                     name, travel, ANALOG_CAL_MIN_TRAVEL);
        return 0;
    }

    if (axis == ANALOG_AXIS_WHEEL) {
        o.wheel_max = clamp_u16((long)b.wheel_center + project(travel, 0x7001));
    } else if (axis == ANALOG_AXIS_ACCEL) {
        o.accel_max = clamp_u16((long)b.accel_center + project(travel, 0x3000));
    } else {
        o.brake_max = clamp_u16((long)b.brake_center + project(travel, 0x3000));
    }
    if (!analog_cal_valid(&o)) {
        if (err && errlen)
            snprintf(err, errlen,
                     "%s centre %u leaves no travel inside 0..0xFFFF",
                     name, axis == ANALOG_AXIS_WHEEL ? b.wheel_center
                           : axis == ANALOG_AXIS_ACCEL ? b.accel_center
                                                      : b.brake_center);
        return 0;
    }
    *out = o;
    return 1;
}

int analog_cal_parse(const char *text, unsigned *out)
{
    char *end = NULL;
    long v;

    if (!text || !out) return 0;
    while (*text == ' ' || *text == '\t') text++;
    if (!*text) return 0;
    errno = 0;
    v = strtol(text, &end, 0);
    if (errno || end == text) return 0;
    while (*end == ' ' || *end == '\t' || *end == '\r' || *end == '\n') end++;
    if (*end || v < 0 || v > (long)U16_MAX) return 0;
    *out = (unsigned)v;
    return 1;
}
