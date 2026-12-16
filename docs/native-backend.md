# Native Linux backend (no Wine)

Arcade GDX can run the game two ways. The default, **Wine**, runs the original
`MK_AGP3_FINAL.exe` through Wine, DXVK and the Arcade GDX loader
(`bngrw.dll`). The **native** backend runs the Linux runtime built by the main
project instead: `mariokartdx-linux`, the same lifted guest code compiled as a
Linux ELF, with its own Win32/Direct3D shims and DXVK Native on Vulkan. No Wine
prefix, winetricks, loader DLL or Wine drive mapping is prepared or started in
that mode.

The backend is a launcher setting in `mkdxhook.ini`:

```ini
[General]
Backend = wine          ; wine (default) | native

[Native]
Binary =                ; empty = auto-detect
```

`ARCADEGDX_BACKEND` and `ARCADEGDX_NATIVE_BINARY` override the two values for
one launch. The same fields are in the Arcade GDX window and in
**Controls & Banapass → Backend do jogo (Linux)**.

## Finding the runtime

With `[Native] Binary` empty, the launcher uses the first valid ELF executable
of:

1. `$ARCADEGDX_NATIVE_BINARY`
2. the release's bundled copy: `<install>/native/mariokartdx-linux`
   (`<install>/bin` is accepted too)
3. a sibling checkout:
   `../mkdx-x64-wt/build-check32/mariokartdx-linux`

A configured path (environment or INI) is authoritative: if it does not exist,
is not a file, is not executable or is not an ELF, Play stops with that reason
instead of silently starting another build. The status line in the settings
window shows the resolved path and where it came from.

### Release layout

A release built with the native runtime carries it in `native/`:

```text
ArcadeGDX/
├── native/mariokartdx-linux          # the runtime (274 MB, about 65 MB stripped)
├── native/manifest.txt              # ELF lane, size, SHA-256, DXVK sonames
├── third_party/dxvk-native/lib32/    # the pinned DXVK Native libraries (lib64 for x86-64)
└── ...
```

`packaging/build-linux.sh --with-native[=PATH]` stages it (default PATH:
`$NATIVE_RUNTIME` or a sibling `../mkdx-x64-wt/build-check32/mariokartdx-linux`;
`--native-dxvk=DIR` overrides the libraries, debug info is stripped by default
(`--no-native-strip` keeps it), `--dry-run` stages only this part for inspection). The runtime's RUNPATH is
`$ORIGIN/../third_party/dxvk-native/<lane>`, so it resolves the libraries from
the release itself; the launcher also prepends that directory to
`LD_LIBRARY_PATH`. Without the bundle nothing changes: the same discovery runs
from `[Native] Binary`, the environment or a sibling checkout.

## What the launcher maps

The native runtime reads `ES3_*` environment variables. The launcher translates
the fork settings that have an equivalent and leaves the rest alone:

| Arcade GDX setting | Native runtime |
| --- | --- |
| `[Video] CustomResolution` | `ES3_WIDTH`/`ES3_HEIGHT` (render) and `ES3_OUTPUT_WIDTH`/`ES3_OUTPUT_HEIGHT` (window/present) |
| `[Video] UIAspect = safe` / `stretch` | `ES3_UI_ASPECT = pillarbox` / `stretch` (2D interface on ultrawide; the 3D scene is always Hor+) |
| `[Video] Borderless = 0` or `1` | `ES3_FULLSCREEN = 1` (`auto` stays windowed) |
| `[Force] Enabled` / `Gain` | `ES3_FFB_ENABLE` / `ES3_FFB_GAIN` (percent → 0..10000) |
| `[General] Camera = 1` | `ES3_CAMERA_DEV` (`[Camera] Device`) |
| `[Camera] Rotation` / `Mirror` | `ES3_CAM_ROTATION` / `ES3_CAM_MIRROR` |
| `[Analog] DeadzonePercent` | `ES3_DINPUT_DEADZONE` (clamped to 0..50) |
| `[General] PreferWheel = 1` | `ES3_DINPUT_PREFER = wheel` |
| `[Network] IP` | `ES3_CABINET_NET` (the cabinet's address on the 192.168.112.0/24 content-router subnet; online seats write the seat IP) |
| `[Options] SkipNotice = 1` | `ES3_SKIP_NOTICE = 1` |
| `[TestMode]` records in `saves/F/TestMode`, `saves/G/TestMode` | `ES3_TESTMODE_DIR` / `ES3_FFB_TESTMODE_DIR` through a `native/testmode/FTestMode|GTestMode` symlink tree |

`DXVK_WSI_DRIVER = SDL3` is set when unset: this DXVK Native build presents
through SDL3, and without it DXGI cannot be created. It is the WSI choice, not a
Wine setting, and an explicit value still wins.

The environment is the operator's final override: an `ES3_*` variable that is
already exported is never replaced. Inherited Wine variables (`WINEPREFIX`,
`WINEDLLOVERRIDES`, `WINESERVER`, ...) are removed from the child. `VK_*`
(including `VK_ICD_FILENAMES`/`VK_DRIVER_FILES`), `DXVK_*` renderer settings and
`SDL_VIDEODRIVER` are kept, so the user's Vulkan driver and display choice are
untouched.

## Online matching, gamescope and profiles

- Online matching is launcher-side and works the same in both backends. The
  seat network namespace already gives the guest the seat IP; the launcher also
  exports it as `ES3_CABINET_NET` so the native runtime's cabinet interface
  agrees. The in-namespace Banapass HTTP server and camera feeder serve the
  Wine loader only; the native runtime reads its card image and camera device
  directly.
- gamescope/gamemoderun wrap either backend. `[Video] Upscaler` is a gamescope
  filter, so it only applies when gamescope is used.
- Profiles still select `mkdxhook.ini` and the F:/G: save folders. The Wine
  prefix fields are simply unused in native mode.

## What does not map

These settings belong to the Windows loader and are ignored by the native
backend (the native runtime has its own equivalents or none):

- `[Bindings]` and the controller helper: the native runtime has its own SDL
  input profile (`mkdx_input.cfg`, `ES3_DINPUT_*`).
- Banapass cards, the card picker, the local Banapass HTTP server and the
  physical reader: the native runtime emulates the card reader from an image
  file (`ES3_BANAPASS_FILE`, default `es3_banapass.bin`; the fork's JSON cards
  are not that format).
- Camera QR scanning (`[Camera] QRScan`/`QRInterval`) and the camera feeder:
  the native runtime has its own camera pipeline.
- `[Options] PromoItems`, `Narrator`, `FastBoot`, `CardPicker`, `PauseCombo`,
  `CloneBattles`, chat/voice (chat/voice are launcher-side and still run),
  `[Force] Trace`/`Sign`/`MaxPosition`, `[Video] FpsLimit`/`VSync`/
  `WarpFallback`/`HighResPatches`/`HighResUIPatch`.

## Requirements

- The native runtime (`mariokartdx-linux`) and its DXVK Native libraries, as
  built or packaged by the main project: the release's `native/` plus
  `third_party/dxvk-native/<lane>`, or a path of your own.
- 32-bit Vulkan drivers matching the runtime's ELF class (for a 32-bit build,
  e.g. `lib32-vulkan-radeon` / `lib32-vulkan-intel` / `lvp_icd.i686.json`) and
  SDL3.
- The same 1.18.16 game data folder the Wine backend uses.

## Troubleshooting

- **"no native Linux runtime found"**: set `[Native] Binary` to the runtime
  path or install it under `<release>/native/`. The complete search list is in
  the label tooltip and in the Play output.
- **DXGI / Direct3D 10 creation fails**: check the 32-bit Vulkan ICD
  (`vulkaninfo --summary` with a 32-bit build, or the runtime's own stderr) and
  that `DXVK_WSI_DRIVER` was not overridden to an unsupported value.
- **Wheel/FFB**: native force feedback reads the wheel from evdev
  (`ES3_FFB_DEV`) or SDL; the udev rules in the main project
  (`tools/linux/99-thrustmaster-t150-hidraw.rules`) may be needed for raw HID
  access.
