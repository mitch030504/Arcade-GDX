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
