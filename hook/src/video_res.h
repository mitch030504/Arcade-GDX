#pragma once
#include <stddef.h>

/* Cabinet default and bounds for [Video] CustomResolution (WIDTHxHEIGHT). */
#define VIDEO_RES_CABINET_W 1360u
#define VIDEO_RES_CABINET_H 768u
#define VIDEO_RES_MIN_W 320u
#define VIDEO_RES_MIN_H 240u
#define VIDEO_RES_MAX_W 7680u
#define VIDEO_RES_MAX_H 4320u
#define VIDEO_RES_MAX_PIXELS (VIDEO_RES_MAX_W * VIDEO_RES_MAX_H)

typedef struct {
    unsigned width;
    unsigned height;
} VideoRes;

/* Parses "WxH" (x or X) with ASCII whitespace around it.
 * Empty, "auto", "default" and "cabinet" select the 1360x768 cabinet default.
 * Bounds are 320x240..7680x4320 and at most 7680x4320 pixels.
 * Returns:
 *   1  explicit valid size written to *out
 *   0  default/empty alias, cabinet 1360x768 written to *out
 *  -1  invalid text, cabinet 1360x768 written to *out
 * *out is always safe to use when out is non-NULL. */
int video_res_parse(const char *text, VideoRes *out);

int video_res_is_cabinet(const VideoRes *r);
int video_res_equal(const VideoRes *a, const VideoRes *b);

/* Synthetic display modes the loader must report in addition to the monitor's
 * own modes: the cabinet 1360x768 mode DXUT looks for, followed by the
 * configured render size when it is distinct. Returns 1 or 2. */
int video_res_extra_modes(const VideoRes *render, VideoRes modes[2]);

/* Formats "WxH" into buf (never overflows; always NUL-terminates when n > 0). */
void video_res_format(const VideoRes *r, char *buf, size_t n);
