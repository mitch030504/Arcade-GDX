// boot_probe.c - opt-in boot/auth row sampler for the Wine lane (Win32 half).
//
// The game's boot check is not a screen: it is an object with row counters and
// a per-frame All.Net state machine. When a run sits on NOW LOADING there is no
// log line that says which row is pending, so this samples the published
// objects every 2 s and logs only when something changes.
//
// Ported from the recomp's windows-native/src/win_boot_probe.c. The addresses
// are guest globals of MK_AGP3_FINAL.exe 1.18.16 - the same image this loader
// runs inside - so the map applies unchanged; only the guest-memory access is
// different (no arena: the loader is a Win32 DLL in the game's own process).
//
// Enabled with [Debug] BootProbe = 1 or ES3_TRACE_BOOT=1. Read-only: no guest
// value is written.
#include "hook.h"
#include "boot_probe_logic.h"

#include <windows.h>
#include <psapi.h>
#include <iphlpapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uintptr_t g_image;
static DWORD g_image_size;

// The image may be relocated (ASLR), so an address inside the original
// 0x400000.. image range is translated to this run's base. Pointers the guest
// published (heap objects) are already real process addresses and are used as
// they are - the same split the loader's VA() macro uses.
static uint32_t win_read32(uint32_t va, int *ok, void *ctx)
{
    uintptr_t host = va;

    (void)ctx;
    *ok = 0;
    if (!g_image || va < 0x10000u) return 0;
    if (va >= 0x400000u && va - 0x400000u < g_image_size)
        host = g_image + (va - 0x400000u);
    if (IsBadReadPtr((const void *)host, sizeof(uint32_t))) return 0;
    *ok = 1;
    return *(const uint32_t *)host;
}

static void probe_host_ip(char *buf, size_t cap)
{
    IP_ADAPTER_INFO ai[8];
    ULONG n = sizeof ai;

    if (GetAdaptersInfo(ai, &n) == NO_ERROR && n >= sizeof ai[0])
        snprintf(buf, cap, "%s", ai[0].IpAddressList.IpAddress.String);
    else
        snprintf(buf, cap, "none");
}

static DWORD WINAPI boot_probe_thread(LPVOID unused)
{
    boot_probe_sample last, s;
    char hostip[64] = {0};
    unsigned tick = 0;

    (void)unused;
    Sleep(8000);
    memset(&last, 0, sizeof last);
    last.row = last.astate = 0xFFFFFFFFu;   // first sample always prints
    for (;;) {
        if (boot_probe_collect(win_read32, NULL, &s) > 0) {
            if (!hostip[0]) probe_host_ip(hostip, sizeof hostip);
            snprintf(s.hostip, sizeof s.hostip, "%s", hostip);
            if (boot_probe_should_log(&s, &last, tick, 15u)) {
                char line[512];
                boot_probe_format(line, sizeof line, &s);
                hlog("%s", line);
                boot_probe_remember(&s, &last);
            }
        }
        tick++;
        Sleep(2000);
    }
    return 0;
}

void boot_probe_start(HMODULE exe)
{
    MODULEINFO mi;

    if (!boot_probe_flag_enabled(getenv("ES3_TRACE_BOOT")) &&
        !cfg_int("Debug", "BootProbe", 0))
        return;
    g_image = (uintptr_t)exe;
    memset(&mi, 0, sizeof mi);
    if (GetModuleInformation(GetCurrentProcess(), exe, &mi, sizeof mi))
        g_image_size = mi.SizeOfImage;
    if (!g_image_size) return;
    hlog("boot probe: on (image %p, %lu bytes)", (void *)g_image,
         (unsigned long)g_image_size);
    CloseHandle(CreateThread(NULL, 0, boot_probe_thread, NULL, 0, NULL));
}
