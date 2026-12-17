#pragma once

/* Pure axis mapping helpers shared by the loader input code and host tests. */

/* Half-axis deadzone: remove `deadzone` from the low end and rescale 0..1. */
float input_dz(float v, float deadzone);

/* Full-axis deadzone: remove `deadzone` around zero and rescale the rest so
 * the output is continuous at the edge (-1..1). */
float input_full_axis(float v, float deadzone);

/* Re-centre a full axis on a learned mechanical centre (-1..1). */
float input_centre_axis(float v, float centre);

/* Turn a full-course pedal axis value (-1..1) into 0..1 of travel from its
 * rest value. The rest may sit at either end (or at an arbitrary offset);
 * moving away from rest in either direction increases the result. */
float input_pedal_travel(float v, float rest);

/* Directional variant: dir 0 = either direction from rest, +1 = increasing
 * from rest only, -1 = decreasing from rest only. */
float input_pedal_travel_dir(float v, float rest, int dir);

/* Combined gas/brake pedal axis: one side of rest is gas, the other brake. */
void input_combined_pedals(float v, float rest, int invert,
                           float *gas, float *brake);

/* Calibration of one full-course pedal from its first sample: snap a rest
 * near either endpoint to that endpoint, keep a mid-range offset. */
float input_pedal_rest(float sample);

/* TeknoParrot "Keyboard/Button Axis Pedal Sensitivity": the 1..255 scale,
 * 255 = full travel in one poll tick. Out-of-range values clamp into it. */
int input_pedal_sensitivity(int value);

/* TeknoParrot "Keyboard/Button Axis Wheel Sensitivity": the 1..127 scale,
 * 10 = TeknoParrot's default and higher = faster steering ramp.
 * Out-of-range values clamp into it. */
int input_steer_sensitivity(int value);

/* One poll tick of the digital (keyboard/button) pedal ramp: `current` 0..1
 * rises while `pressed` and falls back otherwise, by sensitivity/255 per tick.
 * Analog pedal sources (wheel axes, triggers, combined axis) bypass this. */
float input_pedal_step(float current, int pressed, int sensitivity);

/* Decode the live JVS player snapshot ([[0xEC3728]] + 0x300, 0x2EC bytes) into
 * the drive-board switch bytes board+0x15C..0x162, in that order.  This is the
 * guest's own conversion from 0x5F63C0 (0x5F69EA): every field is a setne
 * boolean (non-zero byte -> 1), and +0x15C is the OR of snapshot +0x195/+0x196.
 * Index: 0=+15C(item), 1=+15D, 2=+15E(Test), 3=+15F(Service), 4=+160(up),
 * 5=+161(down), 6=+162(enter). */
void input_switch_snapshot_decode(const unsigned char *snap, unsigned char out[7]);

/* Timed key pulses ("time:key[:duration],..."), used to walk the Test Mode
 * menu.  Test is held through navigation (the menu consumes select/enter edge
 * bytes while Test is held); releasing Test triggers the guest exit path and
 * saves the record, so the presses must be scripted by time. */
typedef struct {
    unsigned long at_ms;   /* start, ms after the schedule origin */
    unsigned long len_ms;  /* held length; 0 = until the end */
    int action;            /* index in the caller's name table */
} input_pulse;

/* Parse `spec` against `names` (case-insensitive). Unknown names, negative
 * times and malformed fields are skipped. A missing duration is 150 ms (the
 * 8-poll pulse the cabinet word is debounced with); an explicit 0 holds the
 * key until the end. Returns the number of pulses stored (at most max). */
int input_schedule_parse(const char *spec, const char *const *names, int n_names,
                         input_pulse *out, int max);

/* 1 if any pulse for `action` covers `t` ms. Overflow-safe for len 0. */
int input_schedule_active(const input_pulse *p, int n, int action, unsigned long t);
