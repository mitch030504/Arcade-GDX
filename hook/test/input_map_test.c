// Host test for the pure input mapping helpers (no Windows, no hardware).
#include <assert.h>
#include <math.h>
#include <stdio.h>

#include "../src/input_map.h"

static int nearf(float a, float b, float eps)
{
    return fabsf(a - b) <= eps;
}

int main(void)
{
    // Full-axis deadzone removes the threshold jump and rescales.
    assert(nearf(input_full_axis(0.0f, 0.12f), 0.0f, 1e-6f));
    assert(nearf(input_full_axis(0.12f, 0.12f), 0.0f, 1e-6f));
    assert(nearf(input_full_axis(0.121f, 0.12f), (0.001f) / 0.88f, 1e-5f));
    assert(nearf(input_full_axis(1.0f, 0.12f), 1.0f, 1e-6f));
    assert(nearf(input_full_axis(-1.0f, 0.12f), -1.0f, 1e-6f));
    float prev = 0.f;
    for (int i = 13; i <= 100; i++) {
        float v = input_full_axis(i / 100.f, 0.12f);
        assert(v >= prev && v <= 1.0f);
        prev = v;
    }

    // Half-axis deadzone unchanged.
    assert(nearf(input_dz(0.12f, 0.12f), 0.0f, 1e-6f));
    assert(nearf(input_dz(0.56f, 0.12f), 0.5f, 1e-5f));

    // Pedal rest calibration: rest at -1 with an offset, +1, and mid-range.
    assert(nearf(input_pedal_travel(-1.0f, -1.0f), 0.0f, 1e-6f));
    assert(nearf(input_pedal_travel(1.0f, -1.0f), 1.0f, 1e-6f));
    assert(nearf(input_pedal_travel(-0.5f, -1.0f), 0.25f, 1e-6f));
    assert(nearf(input_pedal_travel(1.0f, 1.0f), 0.0f, 1e-6f));
    assert(nearf(input_pedal_travel(-1.0f, 1.0f), 1.0f, 1e-6f));
    // A pedal resting at +0.033 (observed T150/Steam pads) reads zero at rest.
    assert(nearf(input_pedal_travel(0.033f, 0.033f), 0.0f, 1e-6f));
    assert(input_pedal_travel(1.0f, 0.033f) > 0.99f);
    assert(nearf(input_pedal_travel(0.0f, 0.0f), 0.0f, 1e-6f));
    assert(nearf(input_pedal_travel(0.5f, 0.0f), 0.5f, 1e-6f));

    // Directional pedal travel: mid-rest combined axis gives gas on +, brake on -.
    assert(nearf(input_pedal_travel_dir(0.5f, 0.0f, 1), 0.5f, 1e-6f));
    assert(nearf(input_pedal_travel_dir(-0.5f, 0.0f, 1), 0.0f, 1e-6f));
    assert(nearf(input_pedal_travel_dir(-0.5f, 0.0f, -1), 0.5f, 1e-6f));
    assert(nearf(input_pedal_travel_dir(0.5f, 0.0f, -1), 0.0f, 1e-6f));
    assert(nearf(input_pedal_travel_dir(-0.5f, 1.0f, -1), 0.75f, 1e-6f));

    // Rest snapping: endpoints stay endpoints, mid-range offsets stay.
    assert(nearf(input_pedal_rest(-0.9f), -1.0f, 1e-6f));
    assert(nearf(input_pedal_rest(0.8f), 1.0f, 1e-6f));
    assert(nearf(input_pedal_rest(0.033f), 0.033f, 1e-6f));

    // Combined pedal: rest gives both zero; one side gas, other brake.
    float g, b;
    input_combined_pedals(0.0f, 0.0f, 0, &g, &b);
    assert(nearf(g, 0.f, 1e-6f) && nearf(b, 0.f, 1e-6f));
    input_combined_pedals(1.0f, 0.0f, 0, &g, &b);
    assert(nearf(g, 1.f, 1e-6f) && nearf(b, 0.f, 1e-6f));
    input_combined_pedals(-1.0f, 0.0f, 0, &g, &b);
    assert(nearf(g, 0.f, 1e-6f) && nearf(b, 1.f, 1e-6f));
    input_combined_pedals(0.5f, 0.0f, 0, &g, &b);
    assert(nearf(g, 0.5f, 1e-6f));
    input_combined_pedals(0.5f, 0.0f, 1, &g, &b);
    assert(nearf(b, 0.5f, 1e-6f));
    // Rest at -1: whole axis is gas.
    input_combined_pedals(-0.5f, -1.0f, 0, &g, &b);
    assert(nearf(g, 0.25f, 1e-6f) && nearf(b, 0.f, 1e-6f));

    // Centre calibration with asymmetric centre.
    assert(nearf(input_centre_axis(0.1f, 0.1f), 0.0f, 1e-6f));
    assert(nearf(input_centre_axis(1.0f, 0.1f), 1.0f, 1e-6f));
    assert(nearf(input_centre_axis(-1.0f, 0.1f), -1.0f, 1e-6f));
    assert(nearf(input_centre_axis(0.55f, 0.1f), 0.5f, 1e-5f));

    // Keyboard/button pedal sensitivity: TP 1..255 scale, out-of-range clamps.
    assert(input_pedal_sensitivity(-5) == 1);
    assert(input_pedal_sensitivity(0) == 1);
    assert(input_pedal_sensitivity(1) == 1);
    assert(input_pedal_sensitivity(10) == 10);
    assert(input_pedal_sensitivity(255) == 255);
    assert(input_pedal_sensitivity(256) == 255);
    assert(input_pedal_sensitivity(9999) == 255);

    // Keyboard/button wheel sensitivity: TP 1..127 scale (10 = TP default).
    assert(input_steer_sensitivity(-5) == 1);
    assert(input_steer_sensitivity(0) == 1);
    assert(input_steer_sensitivity(1) == 1);
    assert(input_steer_sensitivity(10) == 10);
    assert(input_steer_sensitivity(127) == 127);
    assert(input_steer_sensitivity(128) == 127);
    assert(input_steer_sensitivity(9999) == 127);

    // 255 is instant: one tick to full press and one tick back to rest.
    assert(nearf(input_pedal_step(0.0f, 1, 255), 1.0f, 1e-6f));
    assert(nearf(input_pedal_step(1.0f, 0, 255), 0.0f, 1e-6f));

    // 1 is the slowest: 255 ticks to full, 255 ticks back down.
    float ramp = 0.0f;
    for (int i = 0; i < 254; i++) {
        ramp = input_pedal_step(ramp, 1, 1);
        assert(ramp < 1.0f);
    }
    ramp = input_pedal_step(ramp, 1, 1);
    assert(nearf(ramp, 1.0f, 1e-6f));
    for (int i = 0; i < 254; i++) {
        ramp = input_pedal_step(ramp, 0, 1);
        assert(ramp > 0.0f);
    }
    ramp = input_pedal_step(ramp, 0, 1);
    assert(nearf(ramp, 0.0f, 1e-6f));

    // TP's default 10 reaches full on the 26th tick (25 * 10 / 255 is short).
    ramp = 0.0f;
    for (int i = 0; i < 25; i++) ramp = input_pedal_step(ramp, 1, 10);
    assert(nearf(ramp, 250.0f / 255.0f, 1e-5f));
    ramp = input_pedal_step(ramp, 1, 10);
    assert(nearf(ramp, 1.0f, 1e-6f));

    // Out-of-range sensitivity clamps inside the ramp too, and a bad current
    // value cannot leave the 0..1 range.
    assert(nearf(input_pedal_step(0.0f, 1, 0), 1.0f / 255.0f, 1e-6f));
    assert(nearf(input_pedal_step(0.0f, 1, 999), 1.0f, 1e-6f));
    assert(nearf(input_pedal_step(-1.0f, 0, 255), 0.0f, 1e-6f));
    assert(nearf(input_pedal_step(2.0f, 1, 255), 1.0f, 1e-6f));

    printf("input_map_test: all checks passed\n");
    return 0;
}
