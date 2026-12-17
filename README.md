<div align="center">

<img src="packaging/arcadegdx.png" width="128" alt="Arcade GDX">

# Arcade GDX

**Mario Kart Arcade GP DX on Linux and Windows — no TeknoParrot, no cabinet, no online servers.**

Your own copy of the game, a small loader that stands in for the arcade hardware, offline Banapass
cards that keep your progress, controller setup in a window, and the English fan translation.

<a href="https://recomplauncher.com"><picture><source media="(prefers-color-scheme: dark)" srcset="https://recomplauncher.com/assets/press/launcher/badge-light.svg"><img alt="Get it on RecompLauncher" src="https://recomplauncher.com/assets/press/launcher/badge-dark.svg" height="48"></picture></a>

[![Release](https://img.shields.io/github/v/release/MrPinguimBr/arcade-gdx?include_prereleases&label=release)](https://github.com/MrPinguimBr/arcade-gdx/releases)
[![License: GPL v3](https://img.shields.io/badge/license-GPLv3-blue.svg)](LICENSE)
![Linux](https://img.shields.io/badge/Linux-tested-success)
![Windows](https://img.shields.io/badge/Windows-experimental-orange)

[Português (Brasil)](README.pt-BR.md)

</div>

> [!IMPORTANT]
> **No game files are included, and none are downloaded.** You need your own dump of
> *Mario Kart Arcade GP DX* **1.18.16 (JPN, 2018-12-18)**. Arcade GDX never changes it: it builds
> its own game folder from it.

## Features

- 🕹️ **Plays without the cabinet.** The loader (`bngrw.dll`) emulates the JVS I/O board, the steering
  wheel motor board, the Banapass card reader, the USB dongle and the store network, and skips
  the camera and card-vendor checks.
- 📷 **PC camera as NamCam (Linux/Wine).** Turn on the camera in the settings window to use a webcam
  as the cabinet camera, with rotation and mirror options (uses `ffmpeg` when available).
  Where they apply, the defaults follow TeknoParrot's NamCam profile: `Rotation = 0`,
  `Mirror = 1` (a webcam facing you reads like a mirror; QR scanning still works) and
  `Device = /dev/video0` (TeknoParrot's empty Device means the first webcam). `Port` is Arcade
  GDX's own feeder port, not a TeknoParrot setting. The camera is off by default, unlike
  TeknoParrot: Arcade GDX plays without the cabinet and boots on a PC without a camera.
  With the camera on, the loader also reads the game's 28 promo QR codes from the frames and unlocks
  the matching reward through the game's own award routine (`[Camera] QRScan`, `QRInterval`; the
  settings window has the same controls). By default all QR promo items are already unlocked; set
  `[Options] PromoItems = 0` to unlock only the codes you actually show to the camera.
- 💳 **Offline Banapass.** A local server (127.0.0.1 only) answers the game the way the Banapassport
  servers did. Each card is a file with its own player name, unlocks and progress; nothing goes
  to the internet and no real card is copied or faked. A physical PN532/PN53x reader is optional
  (`[Card] Reader = pn53x`), with a simulated reader for tests: [docs/banapass-reader.md](docs/banapass-reader.md).
- 🪪 **Pick your card when the game asks.** A window opens (the game pauses) to use, create or
  delete a card, or play as a guest — with the keyboard, the mouse or a controller.
- 👥 **Clone battles (experimental).** Each Banapass card can record one clone
  (`mkdx-clone/1`, in `recompdata/clones/`); with `CloneBattles` on, the local server
  hands the clones to the game's own `/avatar/getData` clone flow. Record, import,
  export and challenge clones from **Controls & Banapass → Clone battles** or
  `run.py clone …`. See [docs/clone-battle.md](docs/clone-battle.md) for what is
  proven vs. still live-unverified (the `sel=34` challenge race).
- ⏸️ **Start + Select pauses** and asks whether to keep playing or save and quit.
  Quitting backs up your cards first.
- 🎮 **Controls in a window.** Keyboard, Xbox/PlayStation controllers and wheels, several inputs per
  action, live meters. Changes apply while the game runs. Every Arcade GDX window can be used with a
  controller too (D-pad moves, A presses, B goes back, LB / RB switch tabs).
- 🇺🇸 **English.** The [MKDX-English-Mod](https://github.com/Harmmmm/MKDX-English-Mod) fan translation,
  downloaded and applied on your PC, with American spelling. Switch back to Japanese at any time.
- 🎁 **QR promo characters and karts** unlocked; **race narrator** off. Both are options.
- ⚡ **Fast boot**: the cabinet loading goes from about 80 s to about 35 s to the attract demo. The NOTICE screen is shown by default (like the cabinet and TeknoParrot's `SkipNoticeScreen = 0`); `SkipNotice = 1` (or `MKDX_SKIP_NOTICE=1`) skips it. Both are options.
- 🖥️ **Steady full screen on Linux.** With gamescope installed, Alt+Tab never leaves the picture
  stuck in a corner.
- 🖥️ **Custom render size and ultrawide (experimental).** `[Video] CustomResolution` (default
  `1360x768`, also in **Controls & Banapass → Video**) sets the back-buffer/swap-chain size, e.g.
  `1920x1080`, with 21:9 and 32:9 presets, and `HighResPatches` scales the game's video config,
  2D UI, water targets and QR preview with it; see
  [Video and custom resolution](#video-and-custom-resolution) for limits and the rendering caveat.
- 🧑‍🤝‍🧑 **Profiles.** Named sets of settings, saves and (optionally) a Wine prefix:
  `--profile NAME` or the profile box in the settings window. The default profile is the data
  folder, so nothing changes if you don't use them.
- 📦 **Portable.** Everything lives in one data folder (`recompdata`), so moving or backing up the
  game is copying a folder.

## Getting it

### With RecompLauncher (easiest)

Install **Arcade GDX** from [RecompLauncher](https://recomplauncher.com), point it at your game
folder, and press Play. The setup screen builds the game for you, with two ticks:

- **English translation** (on): downloads the fan translation during the build. Untick it for the
  original Japanese; change it later with *Set Up Again*.
- **Microsoft DirectX 9 and Visual C++ 2010 for Wine** (Linux only, required): ticking it accepts
  Microsoft's license, and winetricks installs them in the game's own Wine prefix.

The game's page has the other options: narrator, QR promo items, Banapass picker, Start + Select
pause and steady full screen. Your cards and settings are backed up with the launcher's saves,
and once built the game keeps playing even if you move or delete your own copy.

### By hand

1. Download the release for your system from
   [Releases](https://github.com/MrPinguimBr/arcade-gdx/releases):
   - Linux: `ArcadeGDX-vX.Y.Z-Linux-x64.tar.gz` (or the `.AppImage`)
   - Windows: `ArcadeGDX-vX.Y.Z-Windows-x64.zip`
2. Unpack it anywhere you can write to, and start **ArcadeGDX** (`ArcadeGDX.sh` on Linux,
   `ArcadeGDX.exe` on Windows).
3. In the window, pick your game folder (the one with `MK_AGP3_FINAL.exe`), choose the language
   and press **Build**. The first build takes a few minutes: it downloads the translation and, on
   Linux, sets up Wine with Microsoft's DirectX 9 and Visual C++ 2010 runtimes (pressing Build
   accepts their license).
4. Press **Play**. Later you can start the game directly with `ArcadeGDX --play`, or add a menu
   shortcut with the ⭐ button.

### Launcher flags (scripts and front-ends)

Two switches mirror TeknoParrot's launcher:

| Flag | What it does |
| --- | --- |
| `--startMinimized` | Opens the Arcade GDX window minimized (taskbar) instead of in front. Building and playing from it are unchanged, and the window is also minimized when `--play` falls back to it because nothing is built yet. |
| `--emuonly` | No window at all: runs the game that is already built, with the same flow as `--play`. If it is not built, it prints a message and exits with code `2` instead of opening the builder. Combine it with `--profile NAME` and `--lang=en\|ja` for a front-end or a script. |

Both are off by default and `--startMinimized` has no effect with `--emuonly`
(there is no window). To make one the default for every start, add it to
`arcadegdx.ini`; a switch on the command line still turns it on:

```ini
[Arcade GDX]
StartMinimized = 1
EmuOnly = 1
```

`EmuOnly` only affects a normal launcher start: an explicit command
(`--prepare`, `--config`, `profiles ...`) still runs.

## Requirements

| | Linux | Windows |
| --- | --- | --- |
| System | Any recent 64-bit distribution (glibc 2.35+) | Windows 10 or 11 |
| Needed | **Wine** (a recent release), **winetricks**, **cabextract** | DirectX End-User Runtime (June 2010), Visual C++ 2010 (x86) |
| Optional | **gamescope** (steady full screen), gamemode | — |
| GPU | Vulkan 1.1 (the game runs through DXVK) | Direct3D 9 |

With the native Linux backend (`[General] Backend = native`, see
[Native Linux backend](#native-linux-backend-no-wine)) Wine, winetricks and
cabextract are not needed: the release's native runtime plus 32-bit Vulkan
drivers and SDL3 are.

Linux packages, for example: `sudo pacman -S wine winetricks cabextract gamescope` (Arch/CachyOS) or
`sudo apt install wine winetricks cabextract` (Ubuntu/Debian). A copy of winetricks ships in the
release in case your system has none.

> [!NOTE]
> **Windows support is experimental.** The loader is the same on both systems, but the Windows
> build has not been tested on real Windows yet. The game keeps its data on drives `F:` and `G:`;
> Arcade GDX maps them to its data folder with `subst`. If a letter is already taken on your PC,
> the loader sends the game's files for that letter to the data folder instead (your drive is not touched).
> Reports are welcome in [Issues](https://github.com/MrPinguimBr/arcade-gdx/issues).

## Default controls

| Action | Keyboard | Controller |
| --- | --- | --- |
| Steer | ← → | Left stick |
| Accelerate / Brake | ↑ / ↓ | RT / LT |
| Item / Confirm (wheel item buttons) | Space / R | A / Y |
| Mario button (moves down in name entry and character select) | E | X |
| Insert coin | 5 | Back / Select |
| Start | Enter | Start |
| Touch Banapass card | F2 | LB |
| Pause (keep playing / save and quit) | Enter + 5 | Start + Select |
| Test / Service (operator menu) | F1 / F3 | — |
| Learn analog range (wheel/pedals) | F10 | — |

Keyboard and button pedals ramp towards full press instead of switching instantly:
`[Analog] KeyboardPedalSpeed` is the TeknoParrot 1–255 sensitivity scale (255, the default, is
instant and keeps the old feel; 10 is TeknoParrot's default; 1 is the slowest, 255 polls to full).
It only applies to digital pedal bindings (`KEY:`, pad buttons, joystick buttons/POV); wheel pedal
axes, triggers and the combined pedal axis are read directly. Keyboard/button steering has its own
ramp, `[Analog] KeyboardSteerSpeed`, on TeknoParrot's 1–127 wheel-sensitivity scale (10 is
TeknoParrot's default, higher is faster); it only drives when no wheel axis is present.

To open the Test Mode operator menu, hold **Test (F1)** for about 6 seconds; navigate with **W / S**
(or the D-pad) and confirm with **Button1 (Q or controller B)**. **Service** is F3. Change them in
**Controls & Banapass** (`ArcadeGDX --config`). F2 is the Banapass card key, the same shortcut
TeknoParrot uses.

Keep **Test** held while navigating the operator pages; releasing it closes the menu and writes the
record (the guest triggers its exit path on Test release, after the 8-poll debounce). The menu
consumes the select/enter edges while Test is still down.

The operator pages can be walked automatically: `[Test] KeysAtMs` in `mkdxhook.ini` (or the
`MKDX_TEST_KEYS_AT_MS` environment variable, which wins) takes `time:key[:duration]` steps in
milliseconds after the game starts. Hold Test for the whole walk and let it end to exit/save, and
use short 150-300 ms key pulses (the menu auto-repeats a direction held for about 20 frames), for
example:
`140000:test:30000,150000:down:250,153000:enter:250,158000:down:250,160000:enter:250,162000:up:250,164000:enter:250`.
Keys are `up down left right enter test service item start coin card mario b1 b2 b3`; each is held
150 ms unless a duration is given (`0` holds it to the end). On the Game page the cursor starts on
`戻る` (row 5): one `down` wraps to row 0 (cabinet ID), `enter` starts editing, `up`/`down` changes
the value, and `enter` confirms, saves and returns to the list.

### Test Mode record (operator settings)

The operator settings are one 168-byte file per data drive:
`recompdata/saves/F/TestMode/testmode_<time64>.bin` (and the `G` copy). The game opens the file
with the largest numeric suffix and reads it once at boot, so edit it only while the game is
stopped. Arcade GDX can inspect and edit it:

```sh
python3 run.py testmode list                  # what the game will read, newest first
python3 run.py testmode verify --fields       # size, version, CRC, ranges + every field
python3 run.py testmode backup                # copy it outside the game's testmode_* glob
python3 run.py testmode edit --set card_charge=3 --write
```

`edit` is a dry run without `--write`; `--new` writes a higher-suffix file instead. Writes keep
every unedited byte, recompute both CRC words and are atomic; a backup is made first.

Two settings need care:

- **language** (+0x17): only `0` (Japanese) boots. `1` (English) makes the game load the shipped
  `data_en` layer, which is a reduced dataset (2 of 7 fonts, 1.14% translated), and it exits
  before the front end. Use the English fan translation instead. `edit` refuses `language=1`
  unless you pass `--force-language`.
- **IC card vendor** (+0x1A): the loader turns the card vendor off at runtime (at `0x601EC0`,
  when `[General] DisableCardVender=1`) and does not rewrite this record byte, so the value you
  set on the Game page is kept and applies on the next boot.

### Analog calibration (wheel and pedals)

The loader publishes the JVS analog values through the same six spans the guest's
**Test Mode → I/O test → Analog** page calibrates (record `+0x28..+0x3C`: steering
centre/full end, accelerator rest/full press, brake rest/full press). The cabinet record
values are the defaults, so nothing changes until you calibrate. Three ways to set them:

- **F10 in game** (or `[Analog] LearnKey`): turn the wheel lock to lock and press both
  pedals fully, then press F10. The loader learns the observed travel and writes the six
  `[Analog]` values to `mkdxhook.ini`; `MKDX_CALIBRATE_AT_MS` does the same at a scheduled
  time for scripted runs.
- **The in-game Analog page**: it saves the values into the Test Mode record;
  `python3 run.py analog from-record --write` imports them.
- **By hand or in the settings window** (**Controls & Banapass → Ajustes**):

```sh
python3 run.py analog show                 # INI, factory and Test Mode record values
python3 run.py analog from-record --write  # what the in-game page saved
python3 run.py analog set wheel_max=0xE800 --write
python3 run.py analog clear --write        # back to the cabinet defaults
```

PlayStation controllers (DualSense, DualShock 4) work like an Xbox pad without DS4Windows or Steam Input:
Cross = A, Circle = B, Square = X, Triangle = Y, Options = Start, Create = Back.

Steam Controllers (2026, through the USB puck) work on the Linux windows through **SDL3** when it is
installed: the paddles, touchpad click and misc buttons are mapped too (left/right paddle = LB/RB,
touchpad click = A, misc buttons = Start/Back/LB/RB), and a controller plugged in or removed while a
window is open is picked up without restarting it. Without SDL3 the windows fall back to evdev, where
Steam Input's virtual Xbox pad is the only view of the controller. In-game under Wine the standard
controls work through Wine's own SDL backend; Steam Input's paddle/touchpad remaps only reach the game
on native Windows. If SDL3 does not see the controller, check that your user can read the puck's
`/dev/hidraw*` node (`ls -l /dev/hidraw*`; Steam's udev rules normally grant it).

## Video and custom resolution

The cabinet runs at 1360x768 and that stays the default. Arcade GDX can size the back
buffer/swap chain from `mkdxhook.ini`:

```ini
[Video]
CustomResolution = 1360x768
```

Use `WIDTHxHEIGHT` (x or X), e.g. `1920x1080` or `2560x1440`. Valid bounds are 320x240 to
7680x4320 (and at most 7680×4320 pixels); empty, `auto`, `default` and `cabinet` mean 1360x768.
Invalid text is logged in `mkdxhook.log` and falls back to 1360x768. The same field is in
**Controls & Banapass → Video**.

The loader adds both the cabinet 1360x768 mode DXUT asks for and the configured mode to the
Direct3D 9/DXGI lists, pins Direct3D 9 `BackBufferWidth/Height` and DXGI swap-chain/`ResizeBuffers`
to the configured size, keeps the borderless window stretched over the screen (DXGI/window scaling
stretches the back buffer), and falls back to borderless if exclusive full screen fails. On Linux,
gamescope's virtual screen (`-w/-h`) follows the same value; with `Borderless = auto` under Wine the
loader only hooks when the value differs from 1360x768.

With a non-default resolution the loader also applies the guest-side high-resolution
patches ported from the main project (`[Video] HighResPatches = 1`, the default):

- the game's video-config object and screen-mode object follow the configured size, so
  the 3D scene targets and viewports are built at that size;
- the 2D UI ortho matrix is forced to the 1360x768 design matrix, so the interface scales
  to the frame instead of sitting in the top-left quadrant;
- the five 1360x768 water G-buffer render targets are scaled with the scene (the
  2026 water/lighting fix), while the fixed 1280x640 reflection and 480x480/256x256
  targets stay as designed;
- the QR camera preview rectangle is scaled from the design canvas to the frame.

The window/display metrics (`GetSystemMetrics`, `GetMonitorInfoW`,
`EnumDisplaySettingsW`) are deliberately left at the real desktop values: the A5
work already pins the D3D9/DXGI mode list and swap-chain to `CustomResolution`,
the guest only asks for non-size metrics (Media Center, edge sizes, remote
session) plus the monitor extent it uses to keep the window on screen, and
reporting a larger fake monitor would push the window off a smaller desktop.
Under gamescope the virtual screen is already the configured size.

#### Ultrawide (21:9 and 32:9)

The same resolution field takes the usual ultrawide sizes (`2560x1080` and
`3440x1440` for 21:9, `3840x1080` and `5120x1440` for 32:9; they are in the
preset list). Two things are handled differently from a plain stretch:

- **The 3D scene uses the whole frame.** The game builds its camera aspect from
  the screen width/height it is given, and its projection keeps the vertical
  field of view (`m00 = (1/tan(fov/2))/aspect`, `m11 = 1/tan(fov/2)`). A wider
  frame therefore shows more of the track at the sides - the usual ultrawide
  "Hor+" behaviour - with no stretching and no vertical crop. Nothing is
  patched for this: it follows from the size the high-res patches already
  publish.
- **The 2D interface stays in a centred 16:9 area by default.** `[Video]
  UIAspect = safe` keeps the cabinet's 16:9 presentation: on 21:9/32:9 the HUD,
  menus, text and the QR camera preview keep their shape and are pillarboxed
  instead of stretched horizontally. `UIAspect = stretch` keeps the older A6
  behaviour (design canvas mapped to the whole frame). At exactly 16:9 both
  are identical. The 3D scene is never affected by this option.

gamescope is started with aspect-preserving `fit` scaling (`-S fit`), so if the
chosen render size differs from the monitor the picture is letterboxed rather
than distorted; the upscaler filter still applies to that scale. Known limits:
the 2D layer is authored at 1360x768, so at 32:9 the safe interface only uses
half of that layer's width (it can look slightly softer than at 16:9, while
`stretch` uses the full width but distorts); full-screen 2D backgrounds are
pillarboxed like everything else. The ultrawide policy is host-tested, not yet
captured live at 21:9/32:9.

> [!WARNING]
> **Non-default resolutions are still experimental.** The guest patches are
> byte-guarded against `MK_AGP3_FINAL.exe` 1.18.16 and are host-tested, but the fork's
> 1440p path has not been validated live yet: a race/menu capture at 2560x1440 plus a
> 1360x768 control is still required before claiming full high-resolution rendering.
> The 21:9/32:9 UI policy is host-tested only. Keep 1360x768 unless you are testing.

### Upscaling (Linux, gamescope)

On Linux the game already runs inside gamescope when it is installed, and gamescope
scales the configured render size to your monitor. That scale is linear by default
(blurry). `[Video] Upscaler` picks a sharper spatial filter instead:

```ini
[Video]
Upscaler = fsr1          ; off (default) · fsr1 · nis · sgsr
UpscalerSharpness = 2    ; 0 = maximum sharpening, 20 = minimum (fsr1/nis)
```

The launcher passes the matching gamescope arguments (`-F fsr` / `-F nis` /
`-F sgsr`, plus `--sharpness` for FSR 1 and NIS). The game still renders at
`CustomResolution` and the high-res patches above still apply to it: only the final
scale from that picture to your monitor changes. It needs gamescope (the same one used
for steady full screen); if gamescope is disabled or older than the `-F/--filter`
option, the launcher prints a warning and keeps linear scaling. The same option is in
**Controls & Banapass → Vídeo**.

FSR 3, FSR 4 and frame generation are **not** available in Arcade GDX. They are
temporal upscalers that need depth, motion vectors and a jittered projection from the
renderer; Arcade GDX runs the original Windows executable under Wine and cannot feed
them. They belong to the main project's native recompilation lane
(`docs/plans/upscalers.md` there). The spatial filters above are the subset that only
needs gamescope's final picture.

## Banapass cards

- Cards are JSON files in `recompdata/cards/`. Create, rename, delete, import and export them in
  **Controls & Banapass → Banapass**, or in the window that opens when the game asks for a card.
- The game saves your progress **at the end of each credit** (after the results). Quitting in the middle
  of a credit loses what was done in it.
- A new Arcade GDX version in another folder copies the cards and saves of the one used last, if it has none yet.
- Deleted cards go to `cards/lixeira/` (trash); quitting from the pause window keeps the last
  20 backups in `cards/backup/`.

### Local account identity, OnlineName and rank plate

Each card can carry a **local account identity** (in the card file itself, key `identity`), with:

- **OnlineName** — the name shown for online matches (used as the world seat display name when
  `[Network] WorldName` is empty). It is separate from the card label (only for telling cards
  apart) and from the in-game player name (chosen in the game's name entry). Shown name resolution:
  explicit OnlineName → in-game player name → card label → `PLAYER`. Set it in
  **Controls & Banapass → Banapass** (the *Nome online* field) or with
  `run.py identity set-online-name --access <code> --name <name>` (empty clears it).
- **Rank plate** — an independent six-step ladder (Rookie → Legend) shown in the Banapass tab and
  by `run.py identity show --access <code>`. Points are `coins + 25·races + 50·wins + bonus`
  from counters this store owns (see `run.py identity result --position 1..8`); the plate is a
  launcher surface — the game itself does not show it.
- **Card-save revision** — the local server stamps a revision + hash of the saved progress view
  whenever the game saves (`/player/saveData`); replaying the identical payload does not advance
  it. Because the identity lives on the card file, **Export/Import carries account + progress to
  another machine** together, with no server involved.

Optional and off by default: point `[Account] ServiceUrl` in `mkdxhook.ini` (or `--service`) at an
independent `/mkdx/v1` identity service you run yourself and use
`run.py identity login|create|remote-show|remote-card` to bind the card to a server account. The
token is kept in `<data>/identity.token.json` (mode 0600), never in a card file, so exported cards
carry no credential. This is **not** a TeknoParrot account or Card Saving Online, and there is no
TeknoParrot interop; with `ServiceUrl` empty nothing leaves the machine. Details and limits:
`agdx/identity.py`.

#### Account-backed card saving across machines

The fork ships its own small account service (`agdx/account_service.py`) for this; the main
project's `services/mkdx_auth` answers the same identity contract but its card-save route stores
MKBP card images, not the fork's JSON cards.

```sh
# On one machine (or a small VPS): serve the account + card-save service.
python3 run.py identity serve --bind 127.0.0.1 --port 8080
# On each machine, point mkdxhook.ini at it: [Account] ServiceUrl = http://host:8080
python3 run.py identity create --service http://host:8080 --name MARIO --pin 1234 --active
# Then, per machine: log in once (the token stays in identity.token.json, 0600).
python3 run.py identity login --service http://host:8080 --name MARIO --pin 1234
python3 run.py identity sync-push --active     # upload this card + progress
python3 run.py identity sync-pull              # restore it on another machine
python3 run.py identity sync-status
```

With `[Account] CardSync = 1` (default `0`) and a stored token, a game session downloads the
active card before it starts and uploads it after it exits. The service stores the whole card
JSON per account with a monotonic revision, a document SHA-256 and the saved-progress SHA-256;
a stale revision is a conflict (`409`), an identical replay is idempotent, and the previous
revisions stay as server-side backups. `sync-pull` refuses to discard local progress that was
not synced unless `--force` is given (the replaced file is backed up under
`cards/backup/cardsync-*` first). A sync failure never blocks play. The same settings, login,
status and push/pull are in the settings window under **☁ Conta e sincronização**. With a
private/self-signed TLS certificate, point `[Account] CACert` at its `ca.crt` (or install the CA
in the system store); certificate verification is never disabled. See
`docs/account-card-save.md`.

```sh
python3 run.py identity show --active
python3 run.py identity set-online-name --access 30764352518498791337 --name MARIO-ON
python3 run.py identity result --access 30764352518498791337 --position 1
python3 run.py identity card-save --access 30764352518498791337
python3 run.py identity plates
```

## Online matching (world, 2 or 4 players)

The fork has an optional independent online plane for 4-player (or 2-player)
matching. It is **experimental** on Linux/Wine: the authority, relay, seat
agent and rootless network-namespace mesh are implemented and host-tested,
while a live 4-cabinet Wine route still needs operator validation. It is our
own service (`GnService` control UDP 20200 + `GnRelay` UDP 20201); it is not
Namco All.Net and not TeknoParrot's service, and there is no interop claim.

Turn it on with **Controls & Banapass → Options → Partidas online** or in
`mkdxhook.ini`:

```ini
[Options]
OnlineMatching = 1

[Network]
WorldService = auto        ; auto = start embedded unless ports already serve · 1 = embedded only · 0 = connect to WorldHost
WorldHost = 127.0.0.1      ; authority/relay address this seat connects to
WorldBind = 127.0.0.1      ; embedded listener (0.0.0.0 for a public server)
WorldRelayHost =           ; advertised relay host (default: WorldHost)
WorldControlPort = 20200
WorldRelayPort = 20201
WorldCapacity = 4          ; 2 or 4
WorldMode = world
WorldCC = 150
WorldCourse = random
WorldRegion =
WorldNearby = 1
WorldName =                ; default: card name / hostname
WorldPeerSeed =            ; default: hostname + data folder (stable rejoin identity)
WorldQueueTimeout = 120
WorldHeartbeatSeconds = 2
WorldNetns = 1             ; private rootless seat network namespace + TAP
```

When `OnlineMatching = 1`, Play first joins/forms a room in the authority (the
first seat starts the embedded authority/relay threads, the others reuse them
through a host lock). It then writes the room's LAN group/slot into this
seat's `testmode_*.bin` records and `NetConfig.csv`, writes the slot IP
(`192.168.112.11`–`.14`) into `[Network] IP` (and `MKDX_NETWORK_IP`), and
starts the game in its own private rootless network namespace. Its `eth0` is a
TAP whose frames the launcher tunnels verbatim to the relay; the game's own
discovery broadcast (20199) and unicast session frames (20100) are unchanged.
The game never talks to the service directly — its matching scene still does
the match, with the room's members visible on one L2 segment.

To play 2 or 4 seats on one PC, give each seat its own data folder and start
them together (each waits for the room before launching the game):

```sh
python3 run.py --data /path/seat1 --play & python3 run.py --data /path/seat2 --play &
# four players: add seat3 and seat4 (set WorldCapacity = 4, the default)
```

The seat helper needs Linux `unshare` with unprivileged user namespaces and
`/dev/net/tun`. Check with `python3 run.py online doctor`. If user namespaces
are disabled, run with `CAP_NET_ADMIN`/as root (the helper then uses
`unshare -n`) or pre-create the namespace. Windows seat networking is not
implemented yet.

For a WAN/VPS authority, run the standalone service on the server (open UDP
20200 and 20201) and point each seat at it:

```sh
python3 run.py online serve --bind 0.0.0.0 --relay-host your.server.example
# on each cabinet: [Network] WorldService = 0, WorldHost = your.server.example
python3 run.py online status                  # printed JSON status/rooms
```

Each cabinet only needs outbound UDP to the authority/relay; the guest's own
ports stay inside its seat segment. Configuration, wire protocol and boundary
details are in `agdx/world.py` and `agdx/world_gn.py` (the latter is our
independent protocol implementation, vendored for the fork).

## Clone battles (experimental)

Each card can record **one clone**: its identity, kart/item loadout,
driving style and a bounded driving trace, in our own `mkdx-clone/1`
format (records live in `recompdata/clones/`, one JSON file per card).
With `[Options] CloneBattles = 1` the local Banapass server answers the
guest's `/avatar/getData` from that store — the 24-field clone element the
guest's own parser (`0x705870`) and materialiser (`0x7602F0`) consume —
excluding the current card's own clone and capped at the guest's three
runtime slots. It is our local format, not TeknoParrot's clone schema and
not a retail service body; the dedicated clone challenge race (`sel=34`)
and result screens are **not live-verified in the fork yet**. Full
proven-vs-gap table, record schema and CLI in
[docs/clone-battle.md](docs/clone-battle.md).

```sh
python3 run.py clone record --owner <access_code> --trace trace.json
python3 run.py clone list --exclude <access_code>
python3 run.py clone export --owner <access_code> --out mario.clone.json
python3 run.py clone import mario.clone.json
python3 run.py clone to-guest mario.clone.json   # the /avatar/getData body
```

### LAN cabinets (2 or 4, unique Cabinet IDs)

On one shared LAN segment the guests can also find each other directly — no
authority or relay is involved at launch. What they need is a distinct
identity per cabinet: Cabinet ID 0..3 (Test Mode Game page), one shared LAN
group, and `NET_PCB_ID` = Cabinet ID + 1. Prepare a set of already-built
installs in one command (seat order = Cabinet ID order, 2 or 4 seats, each
with its own `--data` folder):

```sh
python3 run.py online lan-prepare --group 7 \
    --seat-data /path/seat1-data --seat-data /path/seat2-data
# four cabinets: add seat3 and seat4 the same way
python3 run.py online lan-verify --group 7 \
    --seat-data /path/seat1-data --seat-data /path/seat2-data   # read-only check
```

`lan-prepare` writes each seat's Test Mode records (Cabinet ID + LAN group,
other operator settings preserved), `NetConfig.csv`
(`NET_GROUP`/`NET_PCB_ID`/`NET_USE_LAN`), the INI seat IP
(`192.168.112.11`–`.14`), a stable per-slot `WorldPeerSeed`, `WorldMode = lan`
and `WorldCapacity`, then reads everything back and fails loudly on a
duplicate Cabinet ID, a wrong group or a seat folder used twice. For direct
play keep `OnlineMatching = 0` (the tool leaves it as-is) and launch each
cabinet normally:

* every cabinet PC needs its seat IP on its LAN interface
  (`192.168.112.11/24`, `.12/24`, … on the same segment), because the loader
  reports that address as the cabinet's adapter address;
* allow UDP 20199 (discovery) and 20100 (session) between the cabinets;
* use the game's own LAN/VS matching as on real cabinets — the guests'
  discovery broadcast does the pairing.

The rendezvous shape above (`OnlineMatching = 1`, `WorldMode = lan`) works
too and reassigns group/slot from the authority at every launch; use
`lan-prepare` for the no-server direct shape, or to pre-seed distinct data
folders. With **four cabinets prefer the authority shape**: one LAN machine
runs the fork's own authority/relay (no internet needed),

```sh
python3 run.py online serve --bind 0.0.0.0 --relay-host <that-machine-ip>
```

and the seats are prepared to queue into it -

```sh
python3 run.py online lan-prepare --authority <that-machine-ip> \
    --seat-data /path/seat1-data --seat-data /path/seat2-data \
    --seat-data /path/seat3-data --seat-data /path/seat4-data
```

- which sets `OnlineMatching = 1`, `WorldService = 0`,
  `WorldHost = <that-machine-ip>` on every seat. Each launcher then waits for
  the full 4-cabinet room **before** booting the guest, so the room is already
  held while the cabinets boot and the game cannot split them into two
  2-cabinet rooms. Direct LAN (no authority) still works for 2 cabinets and
  can pair 4, but the game's own matching window decides and a slow boot can
  split the set.

### If a cabinet drops mid-race

The race does not end for the survivors. The authority marks the dropped
member disconnected and removes it from the expected result set:

* **4 cabinets:** three keep racing and their results commit the round
  (exactly once). A member that reported before dropping keeps its finish;
  one that never reported is `dnf` in the commit.
* **2 cabinets:** with no peer left the round commits as `abandoned` (not
  silently lost) and the room survives.
* **Rejoin:** the dropped seat resumes its bridge and rejoins the *same*
  room and slot (`SeatAgent.rejoin` / `OnlineSession.rejoin`); its heartbeat
  does this automatically after an external drop. The reply carries the
  committed result for the round it missed, a late result is stored but
  never rewrites the commit, and replaying a result returns the same
  `commit_id`. `OnlineSession.disconnect()` additionally pauses the relay
  bridge and suppresses heartbeat auto-rejoin until `rejoin()` is called.

Boundary, stated plainly: results are reported by the host agent over the
control socket (host-tested, with a rootless netns relay mesh). The Wine
lane has no guest-finish signal yet, so Play does not submit results
automatically, and a live multi-cabinet Wine/WAN race — including a real
cable-pull — still needs operator validation.
### Text chat and voice in online rooms

Online rooms also get host-side text chat and voice. The game itself has no
chat or voice protocol, so both live in the launcher next to the game (never
in the guest binary, never a TeknoParrot account): chat rides the room
authority's bounded log, voice rides the room relay or direct UDP. Nothing
is recorded to disk — the microphone is only opened while transmitting.

Turn them on in **Controls & Banapass** (Chat e voz online) or in
`mkdxhook.ini` (both need `OnlineMatching = 1`):

```ini
[Chat]
Enabled = 1
OpenKey = T
QuickPhrase1 = Good luck!
QuickPhrase2 = Good game!
QuickPhrase3 = Nice race!
QuickPhrase4 = One more?

[Voice]
Mode = ptt            ; off | listen | ptt | open (TeknoParrot's default is push-to-talk)
Transport = relay     ; relay | direct
Port = 0              ; direct only; 0 = automatic
DirectHost = 127.0.0.1
PttKey = V
CycleKey = F3
MuteKey = F4
```

The overlay is a small always-on-top window started by Play when a room is
joined. It stays above a fullscreen game: on Wayland it is a
`zwlr_layer_shell_v1` surface on the **overlay** layer (anchored to the
top-left corner, no exclusive zone, so the game is not resized), and on X11 it
is an override-redirect window. **It never grabs input**: the game keeps the
keyboard until you click the overlay, and the overlay's keys (`T`, `V`, `F3`,
`F4`, …) only work while it has focus. Releasing a held push-to-talk when
focus leaves is automatic, and open-mic capture is released too whenever the
helper loses focus, is minimised or hidden (it resumes on focus), so the
microphone cannot stay open in the background
([docs/voice-background-mic.md](docs/voice-background-mic.md)). If it cannot
start (no display, Qt audio missing), the game still launches — a line in the
log says chat/voice is unavailable.

The overlay falls back to a normal always-on-top window when the desktop does
not support the mechanism (for example a Wayland compositor without
layer-shell). Two environment variables tune it when needed:

```sh
AGDX_CHAT_OVERLAY_SHELL=auto    # auto | layer | bypass | normal
AGDX_CHAT_OVERLAY_MARGIN=24     # pixels from the top-left corner
```

| Key | Chat | Voice |
|---|---|---|
| `T` (configurable) | open the composer; type it again to write a literal `t` | |
| `Enter` | send (empty composer just closes) | |
| `Esc` | cancel and close | |
| `F5`–`F8` | send the quick phrases above | |
| `↑` / `↓` | scroll history | |
| `V` (hold, configurable) | | push-to-talk while held (`ptt` mode) |
| `F3` (configurable) | | cycle `ptt → open → listen → off` |
| `F4` (configurable) | | mute/unmute the microphone |

Chat lines go to the room's bounded log (200 lines, 512 characters, sender
name = your card name), so everyone in the room sees the same history; the
overlay shows the last lines and auto-hides when idle. Voice is 20 ms Opus
frames in `MKXV` datagrams: with `Transport = relay` they travel inside the
seat's existing relay tunnel (works on one PC and over WAN/NAT); with
`direct` they go by UDP to each peer's advertised voice port at
`DirectHost` (default `127.0.0.1` — correct for same-PC seats; on a LAN set
the peer's host here, and the port must be reachable). Relay voice needs the
seat bridge (`WorldNetns = 1`); without it, relay voice frames are dropped
with a log line and direct voice still works. Voice needs a system Opus
library (`libopus`); without one, voice reports unavailable and chat keeps
working. Check your setup headlessly any time:

```sh
python3 run.py chatvoice --check      # config + codec status, as JSON
python3 run.py chatvoice --loopback   # synthetic-tone voice loopback (no mic)
```

Known boundaries: no global hotkeys (the overlay window must be focused;
click it);
no peer-host field in the direct participant table (hence `DirectHost`);
microphone/speaker devices are only proven by a real operator session —
the automated tests use a synthetic tone, never a microphone; Windows
online is still experimental (the seat networking path is Linux-first).

## Wheel setup

Wheel/pedal bindings, rest polarity and the Thrustmaster T150 axis order are in
[docs/wheel-t150.md](docs/wheel-t150.md) (the shipped `Gas`/`Brake` axes are
swapped for the T150 under Wine/SDL).

Force feedback is off by default, like TeknoParrot's opt-in FFB Blaster: enable
it in **Controls & Banapass** (Force feedback) or set `[Force] Enabled = 1` to
drive a PC wheel from the cabinet's drive-board force frames. With no wheel
attached it does nothing either way.

## Public online server

To play over the internet, host the authority/relay once and point every
cabinet at it (players need outbound UDP only). Deployment, systemd unit,
firewall ports and player INI are in
[docs/online-hosting.md](docs/online-hosting.md).

## Where things go

```
recompdata/                ← next to the program, or the folder RecompLauncher gives
├── game/                  the built game: a copy of yours (shared on disk where possible) + loader
│   ├── mkdxhook.ini       controls and options (default profile)
│   └── mkdxhook.log       loader log
├── profiles/<name>/       named profiles (see Profiles below)
│   ├── mkdxhook.ini       that profile's controls and options
│   ├── saves/F, saves/G   that profile's game data drives
│   └── pfx/               only when the profile has its own Wine prefix
├── cards/                 Banapass cards (your progress)
├── clones/                clone-battle records, one per card (mkdx-clone/1)
├── saves/F, saves/G       the game's own data drives (default profile)
├── pfx/                   Wine prefix (Linux; default profile)
├── cache/                 the downloaded translation
├── english-backup/        original bytes, to switch back to Japanese
├── server.log             local Banapass server log
└── arcadegdx.ini          the folder of your copy, the language and launcher defaults
                           (`StartMinimized`, `EmuOnly`; see Launcher flags)
```

## Profiles (settings, saves and Wine prefix)

A **profile** is a named set of the three things that usually differ between
players or cabinets: the loader settings (`mkdxhook.ini`: controls, options,
video, force feedback, network, chat/voice and the card in use), the game's own
`F:`/`G:` data drives and, when you want one, a separate Wine prefix.

The **default profile is the data folder itself**, so nothing changes if you
never use this: `--data` keeps meaning the same single folder and the offline
Banapass cards keep working exactly as before.

```sh
python3 run.py --profile player-2 --config       # settings window for that profile
python3 run.py --profile player-2 --play         # play with its settings, saves and prefix
python3 run.py --profile player-2 testmode list  # any command accepts --profile

python3 run.py profiles list                    # * marks the active one
python3 run.py profiles create player-2         # settings copied from the default profile
python3 run.py profiles create guest --from player-2 --copy-saves
python3 run.py profiles duplicate player-2 player-2b
python3 run.py profiles rename player-2 player-3
python3 run.py profiles prefix player-2 --own   # separate Wine prefix (set up on the next build)
python3 run.py profiles delete player-3 --force
```

**Controls & Banapass → Game profile** lists the profiles: pick one and press
**Open** to reopen the window on it, or use **New / Rename / Duplicate /
Delete**. The *own Wine prefix* tick applies to the selected profile.

A profile owns `profiles/<name>/mkdxhook.ini`, `saves/F`, `saves/G` and,
optionally, `pfx/`. Shared by all profiles: the built game (`game/`), Banapass
cards (`cards/`), clones, the identity token, caches and logs. A profile without
a `pfx` folder uses the data folder's prefix, so a new profile can play right
away; `profiles prefix NAME --own` gives it its own (the next build installs the
Microsoft runtimes there).

Profiles are for switching people or settings on one seat. Two games running at
the same time still need one `--data` folder per seat (see [Online
matching](#online-matching-world-2-or-4-players)), because the Banapass server
port and the loader log belong to the data folder.

## How it works

The game's own `bngrw.dll` (the card reader library) is replaced by the Arcade GDX loader. The game
loads it at start, and the loader then:

- answers the serial ports the cabinet boards use (JVS I/O on COM3, wheel board on COM1) with
  keyboard and controller input read through XInput and winmm;
- hands the game a valid dongle and the ShareK IPC object, fakes the store network for the game
  only, and points ALL.Net and Banapassport requests (WinHTTP) at the local server;
- patches a few checks in memory (camera, card vendor, first network authentication), each one
  only after checking the original bytes, so another build of the game is left alone; with
  **Camera** enabled on Wine it instead supplies a Media Foundation camera device over the local
  v4l2 feeder;
- adds the options: promo items, narrator, fast boot, skip NOTICE, the card window hook and the pause combo.

On Linux the game runs through Wine with DXVK in a prefix of its own by default
(the native backend below runs it without Wine). The build step copies your
game into `recompdata/game` the cheapest way the disk allows: a reflink on btrfs/XFS (no extra
space, independent files), a hard link on the same disk, or a full copy (about 6.5 GB) on another
one. The ~110 files the translation patches are always real copies, so your own copy never changes.
On top of that, expect about 2.5 GB with English (the patched files, the original bytes kept to go
back to Japanese, the downloaded translation and, on Linux, the Wine prefix).

## Native Linux backend (no Wine)

On Linux the launcher can run the native runtime of the main project
(`mariokartdx-linux`, the static recompilation compiled as a Linux ELF) instead
of the Windows executable under Wine. It is the same game code, but with native
Win32/Direct3D shims and DXVK Native on Vulkan: no Wine prefix, no winetricks,
no `bngrw.dll` and no Wine drive mapping.

```ini
[General]
Backend = native        ; wine (default) | native
[Native]
Binary = /path/to/mariokartdx-linux   ; empty = auto-detect
```

The same fields are in the Arcade GDX window and in **Controls & Banapass →
Backend do jogo (Linux)**. With `Binary` empty the launcher checks
`$ARCADEGDX_NATIVE_BINARY`, the release's `native/` (or `bin/`) folder and a
sibling `../mkdx-x64-wt/build-check32/mariokartdx-linux`, in that order. A
configured path that is missing or not an executable ELF stops Play with the
reason instead of falling back silently.

A release can carry the runtime: `packaging/build-linux.sh --with-native`
(or `--with-native=/path/to/mariokartdx-linux`) puts it in
`native/mariokartdx-linux` and its pinned DXVK Native libraries in
`third_party/dxvk-native/lib32` (`lib64` for an x86-64 runtime), with the
license notices and a `native/manifest.txt`. The runtime is 274 MB, about
65 MB after the default debug-info strip, so this is opt-in; without it,
install the runtime yourself or keep the sibling checkout.

The settings that have a native equivalent are translated to the runtime's
`ES3_*` variables: `CustomResolution` (render and window size), `UIAspect`
(ultrawide 2D interface), `Borderless`, force feedback enable/gain, camera
device/rotation/mirror, deadzone, wheel preference, cabinet IP for online
matching, skip NOTICE and the Test Mode record directory. The user's Vulkan ICD
and any `ES3_*` already in the environment are kept.

The loader-side features do not map: controller bindings and the input helper,
the Banapass card server/picker (the native runtime uses a card image file),
camera QR scanning, promo items, narrator, fast boot, pause combo, frame limit
and the high-res guest patches. Full table, requirements and troubleshooting:
[docs/native-backend.md](docs/native-backend.md).

## Building from source

```sh
git clone https://github.com/MrPinguimBr/arcade-gdx && cd arcade-gdx
hook/build.sh                       # needs MinGW: mingw-w64-gcc / gcc-mingw-w64-i686
pip install PySide6-Essentials
python3 run.py                      # the Arcade GDX window, straight from the source
packaging/build-linux.sh            # Linux release (tar.gz + AppImage) in dist/
packaging/build-linux.sh --with-native  # the same, bundling mariokartdx-linux (sibling checkout)
```

On Windows, `packaging\build-windows.ps1` makes the zip (it needs `hook\out\` from a MinGW build).
Releases are built by GitHub Actions (`.github/workflows/release.yml`): push a `v*` tag, or run the **Release** workflow from the Actions tab. It publishes `v<version>` from `agdx/paths.py` with the downloads.

| Path | What |
| --- | --- |
| `hook/src` | the loader (C, MinGW): JVS, wheel board, card reader, dongle, network, patches, options |
| `agdx/` | the program (Python + Qt): build step, launcher, local server, settings and card windows |
| `packaging/` | release scripts, AppImage files, icon |
| `recomplauncher.json` | how RecompLauncher sets up and starts the game |

## Troubleshooting

- **The build says the exe isn't 1.18.16.** Only that build is supported; the loader's patches
  check the original bytes and would do nothing on another version.
- **winetricks fails.** It downloads DirectX and DXVK from their official sources: check your
  connection and press Build again. Its output is in the build log.
- **"Could not find any compatible Direct3D devices" (Windows).** Fixed in 1.0.5: the game wants
  the cabinet's 1360x768 mode, and the loader now adds it. The game runs in a borderless window
  that covers the screen (`[Video] Borderless`). If you still see it, open an issue with
  `recompdata/game/mkdxhook.log`.
- **The picture sits in the top-left corner after Alt+Tab (Linux).** Install gamescope and keep
  *Steady full screen* on.
- **The game sits on NOW LOADING.** Set `[Debug] BootProbe = 1` in `mkdxhook.ini` (or
  `ES3_TRACE_BOOT=1`) and watch `recompdata/game/mkdxhook.log`: `[boot]` lines name the boot
  row, the All.Net auth state, the selector and the camera gate as they change, so the
  pending page is visible instead of guessed.
- **Logs:** `recompdata/game/mkdxhook.log` (loader) and `recompdata/server.log` (cards).

## Credits

- [MKDX-English-Mod](https://github.com/Harmmmm/MKDX-English-Mod) by Harmmmm, TattooHanz, Deidos,
  Genjuro and Seam — the English translation Arcade GDX downloads and applies.
- [Wine](https://www.winehq.org), [DXVK](https://github.com/doitsujin/dxvk),
  [winetricks](https://github.com/Winetricks/winetricks), [gamescope](https://github.com/ValveSoftware/gamescope)
  and [Qt for Python](https://www.qt.io/qt-for-python).
- README layout inspired by the recomp projects on [RecompLauncher](https://recomplauncher.com),
  like Hookshot.

## Legal

Arcade GDX is a fan project, not affiliated with or endorsed by Bandai Namco or Nintendo.
*Mario Kart* is a trademark of Nintendo. No game code, data or assets are in this repository or
its releases, and Arcade GDX does not connect to any Bandai Namco service: the Banapass server
it runs is local and only for your own copy. Code is licensed under the [GPL-3.0](LICENSE).
