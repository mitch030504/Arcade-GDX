#pragma once
#include <stddef.h>
#include <stdint.h>

// Pure part of the boot probe: the guest object map, the sample and its
// formatting. boot_probe.c supplies the Win32 reader and the thread; this file
// has no windows.h so the host tests can drive it with a fake memory map.
//
// The addresses and field offsets are the ones the recomp's
// windows-native/src/win_boot_probe.c samples on MK_AGP3_FINAL.exe 1.18.16.
// They are guest globals of the original image, which is exactly the image the
// loader runs in, so the same map applies here.

#define BOOT_PROBE_BOOT_OBJ   0x00EC3728u
#define BOOT_PROBE_NET_OBJ    0x00EC29FCu
#define BOOT_PROBE_AUTH_OBJ   0x00EC2A14u
#define BOOT_PROBE_MGR_OBJ    0x00EC2A00u
#define BOOT_PROBE_ERRMGR_OBJ 0x00AAAC3Cu
#define BOOT_PROBE_SEQ_OBJ    0x00EC372Cu
#define BOOT_PROBE_CAM_OBJ    0x00EC29ECu

typedef struct {
    uint32_t boot, row, count, link, upd;
    uint32_t auth, astate, aerr, abusy, acount;
    uint32_t net, iface;
    uint32_t mgr, mstate, mcount, mflag;
    uint32_t errmgr, ecursor, r[5];
    uint32_t seqobj, sel;
    uint32_t cam, cam4;
    char hostip[64];
} boot_probe_sample;

// Read one guest dword. Sets *ok = 0 when the address is not readable; the
// Win32 reader checks IsBadReadPtr, the test uses a fake map.
typedef uint32_t (*boot_probe_read32)(uint32_t va, int *ok, void *ctx);

// Fill `out` from the fixed object addresses through `rd`. An object that is
// null or unreadable leaves its fields at 0xFFFFFFFF (the recomp probe prints
// the same sentinel) and is never dereferenced. Returns how many of the seven
// object roots were readable.
int boot_probe_collect(boot_probe_read32 rd, void *ctx, boot_probe_sample *out);

// 1 when the line should be printed: the boot row or the All.Net auth state
// changed, or the periodic keep-alive (`tick % keep == 0`).
int boot_probe_should_log(const boot_probe_sample *s,
                          const boot_probe_sample *last,
                          unsigned tick, unsigned keep);

// Mirror the change-detected fields into `last`.
void boot_probe_remember(const boot_probe_sample *s, boot_probe_sample *last);

// One line in the recomp probe's shape:
//   [boot] row=.. count=.. link=.. upd=.. | auth=.. state=.. ... hostip=..
void boot_probe_format(char *buf, size_t cap, const boot_probe_sample *s);

// "1"/"on"/"true"/"yes" -> 1; NULL/""/"0"/"off"/"false" -> 0.
int boot_probe_flag_enabled(const char *value);
