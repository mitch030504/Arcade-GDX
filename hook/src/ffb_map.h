#pragma once

typedef struct {
    int constant;
    int spring;
    int vibration;
    int spring_offset;
} FfbMapped;

/* Map pos 0..1023 (512 centre), vib 0..127, force 0..127, aux signed and
 * gain 0..100 percent into DirectInput effect values (-10000..10000 scale).
 * Gain is applied once; inputs are clipped, never wrapped. */
void ffb_map(int pos, int vib, int force, int aux, int gain, FfbMapped *out);

/* Same, but the caller chooses the direction of the force byte (-1, 0 or +1):
 * used by the [Force] Sign option without duplicating the arithmetic. */
void ffb_map_with_side(int pos, int vib, int force, int aux, int gain, int side,
                       FfbMapped *out);
