// Pure force-feedback decisions.  No Windows types: the Windows hook and the
// native host test both compile this file.
#include "ffb_logic.h"

#include <ctype.h>

static int clamp_i(int v, int lo, int hi)
{
    return v < lo ? lo : v > hi ? hi : v;
}

static int contains_ci(const char *hay, const char *needle)
{
    if (!hay)
        return 0;
    for (; *hay; hay++) {
        const char *h = hay, *n = needle;
        while (*h && *n && tolower((unsigned char)*h) == tolower((unsigned char)*n)) {
            h++;
            n++;
        }
        if (!*n)
            return 1;
    }
    return 0;
}

int ffb_device_tier(int dev_subtype, unsigned vidpid, const char *name)
{
    unsigned vid = vidpid & 0xFFFFu;

    if (dev_subtype == 0x16 || dev_subtype == 0x17)
        return FFB_DEV_WHEEL;                    // DirectInput "driving" / "flight"
    if (contains_ci(name, "wheel") || contains_ci(name, "steer") ||
        contains_ci(name, "racing") || contains_ci(name, "volante"))
        return FFB_DEV_WHEEL;
    // Known wheel vendors.  Kept even for a generic joystick subtype: Wine
    // sometimes reports a wheel as a plain joystick.
    if (vid == 0x044F || vid == 0x046D || vid == 0x0EB7 || vid == 0x0F0D)
        return FFB_DEV_WHEEL;
    if (dev_subtype == 0x14 || dev_subtype == 0x15)
        return FFB_DEV_PAD;
    return FFB_DEV_OTHER;
}

int ffb_device_score(int has_ff, int dev_subtype, unsigned vidpid, const char *name)
{
    int tier;
    int score;

    if (!has_ff)
        return -1000;
    tier = ffb_device_tier(dev_subtype, vidpid, name);
    score = tier * 1000;
    if (dev_subtype == 0x16 || dev_subtype == 0x17)
        score += 100;
    if ((vidpid & 0xFFFFu) == 0x044F)
        score += 50;                            // Thrustmaster: the T150 case
    if (contains_ci(name, "force feedback"))
        score += 20;
    return score;
}

int ffb_pick_device(const FfbCandidate *c, int n)
{
    int best = -1, best_score = -100000;

    for (int i = 0; i < n; i++) {
        if (!c[i].has_ff)
            continue;
        if (c[i].score > best_score) {
            best_score = c[i].score;
            best = c[i].index;
        }
    }
    return best;
}

int ffb_parse_frame(const unsigned char *b, unsigned n, FfbFrame *f)
{
    if (!b || !f || n < 10)
        return 0;
    if (b[0] != 0xFF || b[1] != 0xFF)
        return 0;
    f->pos_raw = b[2] | ((b[3] & 0x3F) << 8);
    f->vib = b[4];
    f->force = b[6];
    f->aux = (signed char)b[8];
    return 1;
}

int ffb_wire_pos(int raw, int max_pos, int *clamped)
{
    int max = clamp_i(max_pos, 0, 1023);
    int v = clamp_i(raw, 0, max);

    if (clamped)
        *clamped = v != raw;
    return v;
}

int ffb_side(int pos, int aux, int sign_mode)
{
    int d = pos - 512;
    int side;

    if (d >= -2 && d <= 2)
        d = 0;
    side = d > 0 ? 1 : d < 0 ? -1 : 0;
    if (sign_mode == FFB_SIGN_OPPOSE)
        return -side;
    if (sign_mode == FFB_SIGN_TARGET) {
        if (aux > 0)
            return 1;
        if (aux < 0)
            return -1;
    }
    return side;
}

int ffb_elapsed(unsigned now, unsigned then, unsigned ms)
{
    return (unsigned)(now - then) >= ms;
}

int ffb_watchdog_expired(unsigned now, unsigned last_frame, int running, unsigned timeout_ms)
{
    if (!running || !last_frame)
        return 0;
    return ffb_elapsed(now, last_frame, timeout_ms);
}

unsigned ffb_backoff_next(unsigned current, unsigned base, unsigned max)
{
    unsigned next = current ? current * 2 : base;

    if (next < base)
        next = base;
    return next > max ? max : next;
}

int ffb_acquire_class(int succeeded, unsigned long hr)
{
    if (succeeded || hr == FFB_HR_ACQUIRED)
        return FFB_ACQ_OK;
    if (hr == FFB_HR_NOTACQUIRED)
        return FFB_ACQ_TRANSIENT;
    if (hr == FFB_HR_INPUTLOST || hr == FFB_HR_UNPLUGGED)
        return FFB_ACQ_LOST;
    return FFB_ACQ_DENIED;                       // access denied, device gone, ...
}

int ffb_host_ack_action(int host_stop, int ack_state)
{
    if (host_stop)
        return ack_state != 1 ? FFB_ACK_WRITE : FFB_ACK_NONE;
    return ack_state != 0 ? FFB_ACK_REMOVE : FFB_ACK_NONE;
}
