// Pure force-feedback decisions shared by the Windows hook and the host tests.
// This header and ffb_logic.c must stay free of windows.h so hook/test can
// build them with the native gcc.
#pragma once

enum { FFB_SIGN_HELD = 0, FFB_SIGN_TARGET = 1, FFB_SIGN_OPPOSE = 2 };
enum { FFB_DEV_OTHER = 0, FFB_DEV_PAD = 1, FFB_DEV_WHEEL = 2 };
enum { FFB_ACQ_OK = 0, FFB_ACQ_TRANSIENT, FFB_ACQ_LOST, FFB_ACQ_DENIED };
enum { FFB_ACK_NONE = 0, FFB_ACK_WRITE, FFB_ACK_REMOVE };

typedef struct {
    int pos_raw;                 // 14-bit wire field, before the 10-bit clamp
    int vib, force, aux;
} FfbFrame;

typedef struct {
    int has_ff;
    int index;
    int score;
} FfbCandidate;

// HRESULT values from dinput.h, repeated so this header is Windows-free.
#define FFB_HR_ACQUIRED    0x800700AAul   // DIERR_ACQUIRED
#define FFB_HR_NOTACQUIRED 0x8007000Cul   // DIERR_NOTACQUIRED
#define FFB_HR_INPUTLOST   0x8007001Eul   // DIERR_INPUTLOST
#define FFB_HR_UNPLUGGED   0x80040209ul   // DIERR_UNPLUGGED

// 0 = other, 1 = gamepad, 2 = wheel.  vidpid is MAKELONG(VID, PID).
int ffb_device_tier(int dev_subtype, unsigned vidpid, const char *name);
// Higher is better; a wheel outranks a pad and a non-FF device is rejected.
int ffb_device_score(int has_ff, int dev_subtype, unsigned vidpid, const char *name);
// Index of the best candidate, or -1.
int ffb_pick_device(const FfbCandidate *c, int n);

// One 10-byte STR force frame: FF FF <pos lo> <pos hi6> <vib> 00 <force> 00 <aux> 00
int ffb_parse_frame(const unsigned char *b, unsigned n, FfbFrame *f);

// The guest position field is documented as 0..0x3FF.  max_pos narrows it for
// tests or a software lock; anything outside is saturated (never wrapped) and
// *clamped reports it.  Monotone for every max_pos in 0..1023.
int ffb_wire_pos(int raw, int max_pos, int *clamped);

// Direction applied to the force byte.  held follows the wheel side (the old
// behaviour); oppose is its opposite; target follows the signed auxiliary
// demand, because the wire does not carry the servo target (falls back to held).
int ffb_side(int pos, int aux, int sign_mode);

// Wrap-safe "now - then >= ms".
int ffb_elapsed(unsigned now, unsigned then, unsigned ms);
int ffb_watchdog_expired(unsigned now, unsigned last_frame, int running, unsigned timeout_ms);
// Exponential backoff: current==0 -> base, else min(current*2, max).
unsigned ffb_backoff_next(unsigned current, unsigned base, unsigned max);
int ffb_acquire_class(int succeeded, unsigned long hr);

// Host pause handshake: ack_state is -1 unknown, 0 absent, 1 written by us.
// WRITE once the stop file exists and the ack is missing; REMOVE when the stop
// file is gone (also cleans a stale ack from a previous run).
int ffb_host_ack_action(int host_stop, int ack_state);
