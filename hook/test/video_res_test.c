#include <stdio.h>
#include <string.h>
#include "video_res.h"

static int fails;

#define CHECK(cond) do { if (!(cond)) { \
    fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); fails++; } } while (0)
#define CHECK_EQ(a, b) do { long long _a = (long long)(a), _b = (long long)(b); \
    if (_a != _b) { fprintf(stderr, "FAIL %s:%d: %s=%lld != %s=%lld\n", \
    __FILE__, __LINE__, #a, _a, #b, _b); fails++; } } while (0)

static void expect_default(int rc, const char *text) {
    VideoRes r = { 1u, 2u };
    int got = video_res_parse(text, &r);
    CHECK_EQ(got, rc);
    CHECK_EQ(r.width, VIDEO_RES_CABINET_W);
    CHECK_EQ(r.height, VIDEO_RES_CABINET_H);
    CHECK(video_res_is_cabinet(&r));
}

static void expect_ok(const char *text, unsigned w, unsigned h) {
    VideoRes r = { 0u, 0u };
    CHECK_EQ(video_res_parse(text, &r), 1);
    CHECK_EQ(r.width, w);
    CHECK_EQ(r.height, h);
}

int main(void) {
    /* empty / aliases / NULL -> cabinet default */
    expect_default(0, NULL);
    expect_default(0, "");
    expect_default(0, "   \t\n ");
    expect_default(0, "auto");
    expect_default(0, "AUTO");
    expect_default(0, "default");
    expect_default(0, "Cabinet");
    expect_default(0, "  auto  ");

    /* valid sizes, case-insensitive separator and surrounding whitespace */
    expect_ok("1360x768", 1360u, 768u);
    expect_ok(" 1360x768 ", 1360u, 768u);
    expect_ok("1920x1080", 1920u, 1080u);
    expect_ok("1920X1080", 1920u, 1080u);
    expect_ok("2560x1440", 2560u, 1440u);
    expect_ok("3840x2160", 3840u, 2160u);
    expect_ok("320x240", 320u, 240u);
    expect_ok("7680x4320", 7680u, 4320u);
    expect_ok("01920x01080", 1920u, 1080u);
    expect_ok("640x480", 640u, 480u);
    expect_ok("1366x768", 1366u, 768u);
    /* ultrawide presets: 21:9 and 32:9 */
    expect_ok("2560x1080", 2560u, 1080u);
    expect_ok("3440x1440", 3440u, 1440u);
    expect_ok("3840x1080", 3840u, 1080u);
    expect_ok("5120x1440", 5120u, 1440u);

    /* malformed and out-of-range values fall back to the cabinet default */
    expect_default(-1, "1920");
    expect_default(-1, "1920*1080");
    expect_default(-1, "1920x");
    expect_default(-1, "x1080");
    expect_default(-1, "x");
    expect_default(-1, "1920x1080x2");
    expect_default(-1, "1920x1080extra");
    expect_default(-1, "1920 x 1080");
    expect_default(-1, "-1920x1080");
    expect_default(-1, "+1920x1080");
    expect_default(-1, "1920x-1080");
    expect_default(-1, "abcxdef");
    expect_default(-1, "1920.0x1080");
    expect_default(-1, "0x0");
    expect_default(-1, "319x240");
    expect_default(-1, "320x239");
    expect_default(-1, "7681x4320");
    expect_default(-1, "7680x4321");
    expect_default(-1, "7000x5000"); /* within per-axis limits, too many pixels */
    expect_default(-1, "999999999999999999999x1080");
    expect_default(-1, "1920x999999999999999999999");

    /* output is still written when out was NULL */
    CHECK_EQ(video_res_parse("1920x1080", NULL), 1);
    CHECK_EQ(video_res_parse("bad", NULL), -1);

    /* comparisons and synthetic mode lists */
    {
        VideoRes a = { 1920u, 1080u }, b = { 1920u, 1080u }, c = { 2560u, 1440u };
        VideoRes cab = { VIDEO_RES_CABINET_W, VIDEO_RES_CABINET_H };
        CHECK(video_res_equal(&a, &b));
        CHECK(!video_res_equal(&a, &c));
        CHECK(video_res_is_cabinet(&cab));
        CHECK(!video_res_is_cabinet(&a));
        CHECK(!video_res_equal(&a, NULL));
        CHECK(!video_res_is_cabinet(NULL));

        VideoRes modes[2];
        CHECK_EQ(video_res_extra_modes(&cab, modes), 1);
        CHECK_EQ(modes[0].width, 1360u);
        CHECK_EQ(modes[0].height, 768u);

        CHECK_EQ(video_res_extra_modes(&a, modes), 2);
        CHECK_EQ(modes[0].width, 1360u);
        CHECK_EQ(modes[0].height, 768u);
        CHECK_EQ(modes[1].width, 1920u);
        CHECK_EQ(modes[1].height, 1080u);

        CHECK_EQ(video_res_extra_modes(NULL, modes), 1);
        CHECK_EQ(modes[0].width, 1360u);
        VideoRes zero = { 0u, 0u };
        CHECK_EQ(video_res_extra_modes(&zero, modes), 1);
        CHECK_EQ(modes[0].width, 1360u);
    }

    /* formatting */
    {
        char b[32];
        VideoRes a = { 1920u, 1080u };
        video_res_format(&a, b, sizeof b);
        CHECK(strcmp(b, "1920x1080") == 0);
        video_res_format(NULL, b, sizeof b);
        CHECK(strcmp(b, "1360x768") == 0);
        video_res_format(&a, b, 1);
        CHECK_EQ(b[0], '\0');
        video_res_format(&a, NULL, 0); /* must not crash */
    }

    if (!fails) puts("video_res: all cases OK");
    return fails ? 1 : 0;
}
