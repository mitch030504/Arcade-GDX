#pragma once
#include <stdint.h>

/* Transform one YUY2 frame (w x h, two pixels per 4-byte macropixel).
 * rot is 0/90/180/270 (anything else is treated as 0) and mirror flips
 * horizontally first. Mirror and 180 are
 * exact on macropixels; 90/270 keep the w x h output by centring the rotated
 * h x w image and cropping rows, which is lossy by nature. */
void camera_frame_transform(uint8_t *dst, const uint8_t *src,
                            int w, int h, int rot, int mirror);
