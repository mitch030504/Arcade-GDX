#pragma once
#include <windows.h>
#include <stdio.h>
#include <stdint.h>
#include "heapdbg.h"   // malloc/free do hook rastreados quando [Debug] HeapCheck = 1

extern FILE *g_log;
extern char g_dir[MAX_PATH];
extern char g_ini[MAX_PATH];
void hlog(const char *fmt, ...);
int iat_hook(HMODULE mod, const char *dll, const char *func, void *repl, void **orig);
int iat_hook_quiet(HMODULE mod, const char *dll, const char *func, void *repl, void **orig);  // no log when absent

// drives.c (F:/G: of the game sent to folders when the letters are taken on Windows)
void drive_hooks(HMODULE exe);
void dinput_hooks(HMODULE exe);   // dinput.c
const char *drive_path_a(const char *p, char *buf, size_t n);
const wchar_t *drive_path_w(const wchar_t *p, wchar_t *buf, size_t n);

// jvs.c
void jvs_reset(void);
void jvs_write(const void *buf, DWORD n);
DWORD jvs_read(void *buf, DWORD n);
void jvs_purge(DWORD flags);

// input.c
typedef struct {
    int test, service, coin1, coin2;
    uint8_t p1[2], p2[2];          // bytes de botões JVS por jogador
    uint16_t analog[8];
    int card;                      // tecla do cartão Banapass apertada
} input_state;
void input_init(void);
void input_poll(input_state *s);
void config_load(void);
int cfg_int(const char *sec, const char *key, int def);

// ipc.c / amauth.c
void *ipc_create(void);
void *amauth_create(const GUID *iid);

// patches.c
void patches_apply(HMODULE exe);
void boot_probe_start(HMODULE exe);   // boot_probe.c (opt-in, read-only)
void net_hooks(HMODULE exe);
void video_hooks(HMODULE exe);
void highres_apply(HMODULE exe);   // highres.c (A6 guest patches)
void exit_hooks(HMODULE exe);
void profile_start(void);

// ctrl.c
void server_notify(const char *path);
extern volatile LONG g_coin_events;
void card_game_said(const char *s);
void options_apply(HMODULE exe);

// ffb.c
void ffb_update(int pos, int vib, int force, int aux);
void ffb_stop(void);
void ffb_shutdown(void);

// camera.c
int camera_hooks(HMODULE exe);

// qr.c / ctrl.c: a camera QR frame matched the allowlist (game thread applies it)
void qr_token_found(int token);

// dinput.c
void *dinput_game_device(void);   // the game's own (exclusive) FFB device, or NULL
