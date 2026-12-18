#!/bin/sh
# Builds the loader (bngrw.dll) and the controller helper (mkdxinput.exe) with MinGW (32-bit).
#   Arch/CachyOS: sudo pacman -S mingw-w64-gcc   ·   Ubuntu/Debian: sudo apt install gcc-mingw-w64-i686
set -e
cd "$(dirname "$0")"
mkdir -p out
CC=${CC:-i686-w64-mingw32-gcc}
STRIP=${STRIP:-i686-w64-mingw32-strip}
$CC -O2 -Wall -Wno-unused-function -Wno-unused-parameter -std=gnu11 -shared -static-libgcc \
  -o out/bngrw.dll src/hook.c src/jvs.c src/input.c src/input_map.c src/analog_cal.c src/boot_seq.c src/ipc.c src/bngrw.c src/card_block.c src/card_phys.c src/misc.c src/net.c src/ctrl.c src/video.c src/video_res.c src/highres.c src/highres_logic.c src/highres_hook.S src/profile.c src/drives.c src/dinput.c src/dinput_vtbl.c src/ffb.c src/ffb_map.c src/ffb_logic.c src/camera.c src/camera_transform.c src/qr.c src/boot_probe.c src/boot_probe_logic.c src/heapdbg.c src/cb.S src/bngrw.def \
  -lole32 -loleaut32 -lws2_32 -liphlpapi -lwinmm -ldinput8 -ldxguid -luuid -lpsapi -lmfplat -lmfuuid -lm -Wl,--enable-stdcall-fixup
$STRIP out/bngrw.dll
$CC -O2 -Wall -std=gnu11 -static-libgcc -o out/mkdxinput.exe src/mkdxinput.c -lwinmm
$STRIP out/mkdxinput.exe
echo "built: hook/out/bngrw.dll hook/out/mkdxinput.exe"
