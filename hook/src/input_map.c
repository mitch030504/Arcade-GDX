#include "input_map.h"
#include <math.h>

static float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : v > hi ? hi : v;
}

float input_dz(float v, float deadzone)
{
    deadzone = clampf(deadzone, 0.f, 0.99f);
    if (v <= deadzone) return 0.f;
    return clampf((v - deadzone) / (1.f - deadzone), 0.f, 1.f);
}

float input_full_axis(float v, float deadzone)
{
    float a;
    deadzone = clampf(deadzone, 0.f, 0.99f);
    a = fabsf(v);
    if (a <= deadzone) return 0.f;
    a = (a - deadzone) / (1.f - deadzone);
    if (a > 1.f) a = 1.f;
    return v < 0 ? -a : a;
}

float input_centre_axis(float v, float centre)
{
    float d, span;
    centre = clampf(centre, -0.95f, 0.95f);
    d = v - centre;
    span = d >= 0 ? 1.f - centre : centre + 1.f;
    if (span < 0.05f) span = 1.f;
    return clampf(d / span, -1.f, 1.f);
}

float input_pedal_travel(float v, float rest)
{
    float d, span;
    v = clampf(v, -1.f, 1.f);
    rest = clampf(rest, -1.f, 1.f);
    d = v - rest;
    span = d >= 0 ? 1.f - rest : rest + 1.f;
    if (span < 0.05f) span = 1.f;
    return clampf(fabsf(d) / span, 0.f, 1.f);
}

float input_pedal_travel_dir(float v, float rest, int dir)
{
    float d, span;
    v = clampf(v, -1.f, 1.f);
    rest = clampf(rest, -1.f, 1.f);
    d = v - rest;
    if (dir > 0 && d < 0) return 0.f;
    if (dir < 0 && d > 0) return 0.f;
    if (dir == 0) {
        span = d >= 0 ? 1.f - rest : rest + 1.f;
        if (span < 0.05f) span = 1.f;
        return clampf(fabsf(d) / span, 0.f, 1.f);
    }
    span = dir > 0 ? 1.f - rest : rest + 1.f;
    if (span < 0.05f) span = 1.f;
    return clampf(fabsf(d) / span, 0.f, 1.f);
}

void input_combined_pedals(float v, float rest, int invert,
                           float *gas, float *brake)
{
    float g = 0.f, b = 0.f;
    v = clampf(v, -1.f, 1.f);
    rest = clampf(rest, -1.f, 1.f);
    if (v >= rest) {
        float span = 1.f - rest;
        if (span < 0.05f) span = 1.f;
        g = clampf((v - rest) / span, 0.f, 1.f);
    } else {
        float span = rest + 1.f;
        if (span < 0.05f) span = 1.f;
        b = clampf((rest - v) / span, 0.f, 1.f);
    }
    if (invert) { float t = g; g = b; b = t; }
    if (gas) *gas = g;
    if (brake) *brake = b;
}

float input_pedal_rest(float sample)
{
    if (sample < -0.65f) return -1.f;
    if (sample > 0.65f) return 1.f;
    return clampf(sample, -1.f, 1.f);
}
