#include "input_map.h"
#include <ctype.h>
#include <math.h>
#include <stdlib.h>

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

int input_pedal_sensitivity(int value)
{
    if (value < 1) return 1;
    if (value > 255) return 255;
    return value;
}

int input_steer_sensitivity(int value)
{
    if (value < 1) return 1;
    if (value > 127) return 127;
    return value;
}

float input_pedal_step(float current, int pressed, int sensitivity)
{
    float step = input_pedal_sensitivity(sensitivity) / 255.f;
    current = clampf(current, 0.f, 1.f);
    return clampf(pressed ? current + step : current - step, 0.f, 1.f);
}

/* Case-insensitive compare of s[0..n) with a NUL-terminated name. */
static int name_eq(const char *s, int n, const char *name)
{
    int i;
    for (i = 0; i < n; i++) {
        unsigned char a = (unsigned char)s[i];
        unsigned char b = (unsigned char)name[i];
        if (!b || tolower(a) != tolower(b)) return 0;
    }
    return name[n] == 0;
}

int input_schedule_parse(const char *spec, const char *const *names, int n_names,
                         input_pulse *out, int max)
{
    const char *p = spec;
    int n = 0;
    if (!spec || !names || !out || max <= 0) return 0;
    while (*p && n < max) {
        const char *name;
        char *end;
        unsigned long at, len = 150;
        int name_len, action = -1, i;
        while (*p == ' ' || *p == '\t' || *p == ',') p++;
        if (!*p) break;
        if (*p == '-') {                       /* negative time: skip the entry */
            while (*p && *p != ',') p++;
            continue;
        }
        at = strtoul(p, &end, 10);
        if (end == p) {                       /* junk: skip the entry */
            while (*p && *p != ',') p++;
            continue;
        }
        p = end;
        while (*p == ' ' || *p == '\t') p++;
        if (*p != ':') {
            while (*p && *p != ',') p++;
            continue;
        }
        p++;
        while (*p == ' ' || *p == '\t') p++;
        name = p;
        while (*p && *p != ':' && *p != ',') p++;
        name_len = (int)(p - name);
        while (name_len > 0 && (name[name_len - 1] == ' ' || name[name_len - 1] == '\t')) name_len--;
        for (i = 0; i < n_names; i++)
            if (name_eq(name, name_len, names[i])) { action = i; break; }
        if (*p == ':') {
            p++;
            while (*p == ' ' || *p == '\t') p++;
            if (*p != '-' && isdigit((unsigned char)*p)) {
                len = strtoul(p, &end, 10);
                p = end;
            }
        }
        if (action >= 0) {
            out[n].at_ms = at;
            out[n].len_ms = len;
            out[n].action = action;
            n++;
        }
    }
    return n;
}

int input_schedule_active(const input_pulse *p, int n, int action, unsigned long t)
{
    int i;
    if (!p) return 0;
    for (i = 0; i < n; i++) {
        if (p[i].action != action || t < p[i].at_ms) continue;
        if (p[i].len_ms == 0 || t - p[i].at_ms < p[i].len_ms) return 1;
    }
    return 0;
}

void input_switch_snapshot_decode(const unsigned char *snap, unsigned char out[7])
{
    if (!snap || !out) return;
    out[0] = (unsigned char)((snap[0x195] != 0) || (snap[0x196] != 0));
    out[1] = (unsigned char)(snap[0x199] != 0);
    out[2] = (unsigned char)(snap[0x187] != 0);
    out[3] = (unsigned char)(snap[0x18C] != 0);
    out[4] = (unsigned char)(snap[0x18D] != 0);
    out[5] = (unsigned char)(snap[0x18E] != 0);
    out[6] = (unsigned char)(snap[0x191] != 0);
}
