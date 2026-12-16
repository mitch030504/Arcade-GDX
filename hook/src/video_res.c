#include "video_res.h"
#include <stdio.h>

static VideoRes cabinet_default(void) {
    VideoRes r;
    r.width = VIDEO_RES_CABINET_W;
    r.height = VIDEO_RES_CABINET_H;
    return r;
}

static int ascii_space(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\v' || c == '\f';
}

static int ascii_digit(unsigned char c) { return c >= '0' && c <= '9'; }

static unsigned char ascii_lower(unsigned char c) {
    return (c >= 'A' && c <= 'Z') ? (unsigned char)(c - 'A' + 'a') : c;
}

static int equals_ci(const char *s, size_t n, const char *lit) {
    size_t i = 0;
    for (; i < n && lit[i]; i++) {
        if (ascii_lower((unsigned char)s[i]) != (unsigned char)lit[i]) return 0;
    }
    return i == n && lit[i] == '\0';
}

/* Consumes digits, saturating above the largest allowed dimension so huge
 * input cannot wrap and cannot be accepted by the bounds check. */
static int parse_dim(const char **pp, const char *end, unsigned *out) {
    const char *p = *pp;
    unsigned v = 0;
    int digits = 0;
    while (p < end && ascii_digit((unsigned char)*p)) {
        if (v <= 1000000u) {
            v = v * 10u + (unsigned)(*p - '0');
            if (v > 1000000u) v = 1000001u;
        }
        p++;
        digits++;
    }
    if (!digits) return 0;
    *pp = p;
    *out = v;
    return 1;
}

int video_res_parse(const char *text, VideoRes *out) {
    VideoRes def = cabinet_default();
    if (out) *out = def;
    if (!text) return 0;

    const char *p = text;
    while (*p && ascii_space((unsigned char)*p)) p++;
    const char *end = p;
    while (*end) end++;
    while (end > p && ascii_space((unsigned char)end[-1])) end--;

    size_t len = (size_t)(end - p);
    if (len == 0 || equals_ci(p, len, "auto") || equals_ci(p, len, "default") ||
        equals_ci(p, len, "cabinet")) {
        return 0;
    }

    unsigned w = 0, h = 0;
    const char *q = p;
    if (!parse_dim(&q, end, &w)) return -1;
    if (q >= end || (*q != 'x' && *q != 'X')) return -1;
    q++;
    if (!parse_dim(&q, end, &h)) return -1;
    if (q != end) return -1;

    if (w < VIDEO_RES_MIN_W || w > VIDEO_RES_MAX_W || h < VIDEO_RES_MIN_H ||
        h > VIDEO_RES_MAX_H || w * h > VIDEO_RES_MAX_PIXELS) {
        return -1;
    }

    if (out) {
        out->width = w;
        out->height = h;
    }
    return 1;
}

int video_res_is_cabinet(const VideoRes *r) {
    return r && r->width == VIDEO_RES_CABINET_W && r->height == VIDEO_RES_CABINET_H;
}

int video_res_equal(const VideoRes *a, const VideoRes *b) {
    return a && b && a->width == b->width && a->height == b->height;
}

int video_res_extra_modes(const VideoRes *render, VideoRes modes[2]) {
    VideoRes r = render ? *render : cabinet_default();
    if (!r.width || !r.height) r = cabinet_default();
    int k = 0;
    modes[k].width = VIDEO_RES_CABINET_W;
    modes[k].height = VIDEO_RES_CABINET_H;
    k++;
    if (!video_res_equal(&r, &modes[0])) {
        modes[k] = r;
        k++;
    }
    return k;
}

void video_res_format(const VideoRes *r, char *buf, size_t n) {
    if (!buf || !n) return;
    VideoRes v = r ? *r : cabinet_default();
    snprintf(buf, n, "%ux%u", v.width, v.height);
}
