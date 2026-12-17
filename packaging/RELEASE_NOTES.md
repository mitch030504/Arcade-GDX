**Mario Kart Arcade GP DX 1.18.16 on Linux and Windows, without TeknoParrot.** No game files included: you need your own dump.

| Download | For |
| --- | --- |
| `ArcadeGDX-v*-Linux-x64.tar.gz` | Linux (unpack, run `ArcadeGDX.sh`) |
| `ArcadeGDX-v*-Linux-x64.AppImage` | Linux, single file |
| `ArcadeGDX-v*-Windows-x64.zip` | Windows 10/11 (experimental, untested on real Windows) |

Open **ArcadeGDX**, pick your game folder, press **Build**, then **Play**. Or install it from RecompLauncher.
Linux needs `wine`, `winetricks` and `cabextract` (`gamescope` optional). Windows needs the
[Visual C++ 2010 Redistributable **x86**](https://www.microsoft.com/download/details.aspx?id=26999) and the
[DirectX End-User Runtime (June 2010)](https://www.microsoft.com/download/details.aspx?id=8109). See the README for everything else.

### Native Linux backend (next release, fork)
- **Run without Wine on Linux:** `[General] Backend = native` (default `wine`)
  launches the main project's native Linux runtime (`mariokartdx-linux`,
  Vulkan through DXVK Native) instead of `MK_AGP3_FINAL.exe` under Wine +
  DXVK. `[Native] Binary` picks the runtime (empty = auto-detect from
  `$ARCADEGDX_NATIVE_BINARY`, the release's `native/`/`bin/`, or a sibling
  `../mkdx-x64-wt/build-check32` checkout); a bad path is reported, never
  silently replaced. Also in the Arcade GDX window and **Controls & Banapass
  → Backend do jogo (Linux)**.
- In native mode the build skips the Wine prefix, winetricks, the Microsoft
  runtime license and the `bngrw.dll`/`mkdxinput.exe` loader (it still keeps
  `mkdxhook.ini` current), and Play starts the runtime with the game folder as
  its working directory. Resolution (render and window), ultrawide 2D UI
  aspect, fullscreen, force feedback, camera device/rotation/mirror, deadzone,
  wheel preference, cabinet IP (online matching), skip NOTICE and the TestMode
  record tree are mapped to the runtime's `ES3_*` variables; inherited Wine
  variables are dropped and the user's Vulkan ICD/`ES3_*` overrides are kept.
  Loader-only settings (bindings, Banapass HTTP server/card picker, camera QR,
  promo items, narrator, fast boot, pause combo, fps limit, high-res patches)
  do not map. Full table: `docs/native-backend.md`. Tests:
  `tests/test_native.py`.
- **Bundled native runtime (Linux, opt-in):** `packaging/build-linux.sh
  --with-native[=PATH]` puts the main project's `mariokartdx-linux` (274 MB,
  about 65 MB after the default debug-info strip; default: `$NATIVE_RUNTIME`
  or a sibling checkout) and its pinned
  DXVK Native libraries in the release (`native/`,
  `third_party/dxvk-native/lib32|lib64/`), with the DXVK and main project
  license texts and `native/manifest.txt` (ELF lane, size, SHA-256, DXVK
  sonames). The launcher prefers that copy over a sibling checkout and adds
  its DXVK directory to `LD_LIBRARY_PATH`; discovery stays
  `$ARCADEGDX_NATIVE_BINARY` → `[Native] Binary` → bundled → sibling.
  `--dry-run` stages just this part. Tests: `tests/test_native.py`,
  `tests/test_native_packaging.py`.


### Analog calibration and the NOTICE default (next release, fork)
- **Analog calibration** (`[Analog]` in `mkdxhook.ini`, **Controls & Banapass → Ajustes**):
  the loader now publishes the JVS wheel/pedal values through the same six spans as the guest's
  Test Mode **I/O test → Analog** page (record `+0x28..+0x3C`). **F10** in game learns the span
  from the wheel's observed travel and writes it; `python3 run.py analog show|set|from-record|clear`
  reads and writes the same values, and `from-record` imports what the in-game page saved.
  The cabinet values stay the defaults. Host tests: `hook/test/analog_cal_test.c`,
  `tests/test_analog.py`.
- **NOTICE screen**: now shown by default, matching the cabinet and TeknoParrot's
  `SkipNoticeScreen = 0`; set `[Options] SkipNotice = 1` (or `MKDX_SKIP_NOTICE=1`) to skip it.
### Boot diagnostics (next release, fork)
- **`[Debug] BootProbe`** (`ES3_TRACE_BOOT=1` also works): every 2 s the loader samples the boot/auth
  objects (boot row, All.Net auth state, selector, camera gate) and writes a `[boot]` line when one
  changes, plus a keep-alive every 30 s. Read-only; a run stuck on NOW LOADING then says which row is
  pending. Ported from the main project's Windows host probe. Host test: `hook/test/boot_probe_test.c`.

### Public online server docs (next release, fork)
- Added `docs/online-hosting.md` with the authority/relay deployment (systemd,
  UDP 20200/20201), player `[Network]` configuration and boundaries.

### Game profiles (next release, fork)
- **Named profiles** for the settings that usually differ between players or cabinets:
  `--profile NAME` (any command) moves `mkdxhook.ini`, the game's `F:`/`G:` saves and, optionally,
  the Wine prefix into `profiles/NAME/`. The default profile is the data folder itself, so
  `--data` and the offline Banapass cards behave exactly as before. Manage them with
  `run.py profiles list|create|duplicate|rename|delete|prefix` or the **Game profile** box in
  **Controls & Banapass** (selector plus new/rename/duplicate/delete). A profile without its own
  `pfx/` reuses the data folder's prefix. Tests: `tests/test_profiles.py`.

### Upscaler (next release, fork)
- **[Video] Upscaler for gamescope** (`off` default, `fsr1`, `nis`, `sgsr`; also in
  **Controls & Banapass → Vídeo**): gamescope already scales the configured render size to the
  monitor; this picks FSR 1 / NIS / SGSR instead of the linear filter (`-F`, plus
  `UpscalerSharpness` for FSR 1 and NIS). The game, `CustomResolution` and the high-res guest
  patches are unchanged - only the final scale differs. Needs a gamescope with `-F/--filter`;
  without gamescope the launcher warns and keeps linear scaling. FSR 3/4 and frame generation are
  not available on this lane (they need the main project's native renderer). Tests:
  `tests/test_upscaler.py`.


### Camera QR scanning (next release, fork)
- **Game QR codes through the camera** (`[Camera] QRScan = 1`, `QRInterval = 6`, also in
  **Controls & Banapass → Ajustes**): the fork's camera pipeline decodes the game's 28 fixed
  24-character QR tokens (ported version-2/ECC-M reader from the main project) from the YUY2 frames
  the loader already receives. A match is queued to the game thread, where the game's own
  `0x007F3920`/`0x007F3C30` ownership check and award routine apply the exact token reward (A
  outfits, B S1/S2/S3 lists, the 200-point rows and the token-27 one-shot flags). With
  `[Options] PromoItems = 0` only codes actually shown to the camera unlock; the default remains
  all promo items unlocked. Host tests: `hook/test/qr_test.c` (723 checks).

### Local account identity, OnlineName and rank plate (next release, fork)
- **OnlineName per card**: set it in **Controls & Banapass → Banapass** or with
  `run.py identity set-online-name`; it is distinct from the card label and the in-game player
  name (resolution: explicit OnlineName → in-game name → card label → `PLAYER`) and is used as
  the world seat display name when `[Network] WorldName` is empty.
- **Rank plate surface**: an independent Rookie→Legend ladder derived from local
  races/wins/bonus counters (`run.py identity result/show/plates`), shown in the Banapass tab.
  The beat is a launcher surface only; the guest HUD is unchanged.
- **Account-backed card saving (local store)**: the identity (`acct_…` id, OnlineName, counters,
  card-save revision/hash of the last guest save) lives on the card JSON file, so the existing
  Export/Import moves account + progress across machines together. An optional
  `[Account] ServiceUrl` (default empty = local only, no network) can bind the card to an
  independent `/mkdx/v1` identity service you run yourself; the token is stored separately
  (`<data>/identity.token.json`, 0600), never in a card. Not TeknoParrot accounts/Card Saving
  Online and no TP interop. Host tests: `tests/test_identity.py`.
- **Account-backed card saving across machines (server path)**: the fork now ships its own small
  `/mkdx/v1` account service (`run.py identity serve`, SQLite) with a fork-card save endpoint: the
  whole card JSON is stored per account with a monotonic revision, document SHA-256 and
  saved-progress SHA-256, written in one transaction with bounded previous-revision backups.
  Upload/download is opt-in (`[Account] CardSync = 1`, default `0`) around a game session
  (`identity sync-push|sync-pull|sync-status` do it by hand); a stale revision is a `409`
  conflict, an identical replay is idempotent, and a pull refuses to discard unsynced local
  progress without `--force` (a replaced card is backed up first). Two-host integration test:
  `tests/test_account_sync.py` (save on A, fetch on B, guest-visible `/player/getData` progress
  restored). Not TeknoParrot Card Saving Online and no TP interop.
- **Account sync in the settings window**: **Controls & Banapass → ☁ Conta e sincronização** edits
  `[Account] ServiceUrl` / `CardSync` / `CACert`, logs in or creates the account, shows the sync
  state (local/last/remote revision, conflict) and runs push/pull with confirmation, a progress
  dialog and an error dialog. The token is only reported as stored/not stored; it stays in
  `<data>/identity.token.json` (0600). `CACert` is the public CA bundle for a self-signed TLS
  service (empty = system trust); verification is never disabled. Offscreen Qt tests:
  `tests/test_account_gui.py`.

### Online matching (next release, fork, experimental)
- **Independent world matchmaking (2 or 4 players)**: enable **Controls & Banapass → Options →
  Partidas online** (`[Options] OnlineMatching = 1`) or `[Network] WorldService = 0` with a
  `run.py online serve` host. The first seat starts the embedded authority (UDP 20200) and L2 relay
  (UDP 20201), each seat joins a room, applies its LAN group/slot/IP to `testmode_*.bin`,
  `NetConfig.csv` and `mkdxhook.ini`, and runs the game in a private rootless network namespace
  whose TAP is bridged to the relay. Not Namco All.Net / not TeknoParrot; no interop. Needs Linux
  `unshare` user namespaces and `/dev/net/tun` (`python3 run.py online doctor`). Host/seat mesh
  tests pass; live 4-cabinet Wine validation is still pending.
- **Text chat + voice in online rooms (E5/E6)**: with online matching on, Play
  starts a small host overlay window beside the game. Chat (`[Chat]`, key `T`,
  `Enter`/`Esc`, `F5`–`F8` quick phrases) uses the room authority's bounded log
  (200 lines, card-profile names); voice (`[Voice]` mode `off`/`listen`/`ptt`/`open`,
  `V` push-to-talk, `F3` cycle, `F4` mute) sends 20 ms Opus frames as `MKXV` UDP,
  either inside the seat's relay tunnel or directly to peers' voice ports. The
  guest has no chat/voice protocol and nothing is recorded; the overlay window
  needs keyboard focus for its keys. Settings live in **Controls & Banapass →
  Chat e voz online**; `run.py chatvoice --check|--loopback` verifies the setup
  headlessly. Tests: `tests/test_chatvoice.py` (overlay model, voice gating,
  real authority chat, relay + direct voice transports, hub/helper IPC).
- **Tests**: `tests/test_world.py` covers options, seat file preparation, embedded service
  reuse/locking, 4-seat room + relay replication and a 4-netns TAP discovery/session mesh.
- **Disconnect tolerance (E4)**: a cabinet that drops mid-race is marked disconnected and
  the survivors keep racing — 4 cabinets commit with three results (a dropped member that
  already reported keeps its finish, otherwise it is `dnf`), 2 cabinets commit the round as
  `abandoned`. The dropped seat rejoins the same room/slot (its heartbeat does this
  automatically) and receives the round's exactly-once commit; late results are kept but
  never rewrite it, and replays return the same commit id. `OnlineSession.disconnect()` /
  `rejoin()` pause and resume the relay bridge. Results are agent-reported (no
  guest-finish signal in the Wine lane yet); live multi-cabinet validation is still pending.
- **Direct LAN seat preparation (E3)**: `python3 run.py online lan-prepare --group N
  --seat-data DIR ...` (2 or 4 seats) assigns unique Cabinet IDs 0..N-1 with one shared LAN
  group across Test Mode records, `NetConfig.csv` and the INI (seat IPs/MACs, per-slot peer
  seed), then verifies by reading back; `lan-verify` re-checks read-only and fails on
  duplicate Cabinet IDs. Direct LAN needs each seat IP on its NIC and UDP 20199/20100 open
  between cabinets; `OnlineMatching` stays off for this shape.

### Voice quality: jitter buffer and packet-loss concealment (next release, fork)
- **Adaptive jitter buffer on the voice receive path**: incoming `MKXV` Opus frames are
  held per sender and played in sequence order instead of arrival order. The target delay
  follows the measured arrival jitter (`margin + 2 x jitter`, clamped to 40-200 ms), grows
  when the network gets jittery, shrinks again after a hole-free stretch, and is bounded in
  memory (16 frames per sender, 8 senders, oldest dropped on overflow). Late, duplicate,
  overflow, skip, FEC and concealment frames are counted and shown in the helper's voice
  status line (`jbuf=late:... fec:... plc:... delay:... target:...`).
- **Opus FEC and PLC decoding**: a lost frame is reconstructed from the next packet's
  in-band FEC when that packet is already buffered, and otherwise from the decoder's
  packet-loss concealment (`opus_decode` with a NULL packet); the FEC packet itself is
  still decoded normally afterwards. The `MKXV` wire format is unchanged.
- **Measured effect** (offline equivalent of the 2026-12-16 audio-quality harness over
  synthesized 48 kHz speech, same 200 ms windowed correlation): 10 % loss 0.21 -> 0.91,
  60 ms jitter 0.49 -> 0.93, adjacent-pair reorder 0.42 -> 0.93, clean audio unchanged
  (0.93). Tradeoff: +40 ms playout delay in the clean case, adapting to ~61 ms under
  60 ms jitter (the previous path added none). Design and tuning:
  `docs/voice-jitter-buffer.md`; tests: `tests/test_chatvoice.py`
  (`JitterBufferTests`, real-libopus receive tests).

### Video: configurable render/back-buffer resolution (next release, fork)
- **`[Video] CustomResolution`** (default `1360x768`, editable in **Controls & Banapass → Video**)
  chooses the back-buffer/swap-chain size as `WIDTHxHEIGHT`, e.g. `1920x1080` or `2560x1440`.
  The loader validates the value (`320x240`..`7680x4320`, max 7680×4320 pixels; empty/auto/default
  use the cabinet default, invalid text logs a warning and falls back to `1360x768`), reports the
  cabinet and configured modes in the Direct3D 9/DXGI mode lists, pins D3D9 back buffers and DXGI
  swap-chain/ResizeBuffers to the configured size (stretched to the borderless window), and keeps
  the borderless fallback when exclusive full screen fails. On Linux gamescope's internal size
  (`-w/-h`) follows the option too.
- **Guest-side high-resolution patches (A6 subset, experimental):** with a non-default
  `CustomResolution`, `[Video] HighResPatches = 1` (default) ports the main project's proven fixes:
  the game's video-config and screen-mode objects follow the configured size (3D scene targets and
  viewports), the 2D UI ortho is forced to the 1360x768 design matrix (so it scales to the frame),
  the five 1360x768 water G-buffer targets scale with the scene while the fixed 1280x640 reflection
  and 480x480/256x256 targets stay as designed, and the QR camera preview rectangle is scaled.
  Every site is byte-guarded against `MK_AGP3_FINAL.exe` 1.18.16 and does nothing at 1360x768.
- **Wine/ASLR fix:** the DXUT video-config callback guard now accounts for the PE base relocation
  (the stored `0x76FA00` immediate becomes `0x76FA00 + base - 0x400000` when Wine or Windows loads
  the exe away from its preferred base). Before, the callback was skipped in that case and the
  game's video-config/screen-mode objects kept their 1360x768 and 1920x1080 constructor defaults,
  so the scene used the wrong aspect.
- **Still live-validation pending:** the 1440p path is host-tested, not yet proven in a real race
  with a 1360x768 control. Keep `1360x768` unless you are testing.

### Ultrawide 21:9 / 32:9 (next release, fork, experimental)
- **Ultrawide presets**: `2560x1080` and `3440x1440` (21:9), `3840x1080` and `5120x1440` (32:9) in the
  same `[Video] CustomResolution` field, with the aspect shown next to it in the settings window.
- **The 3D scene fills the frame**: the camera aspect is the frame width/height and the projection
  keeps the vertical FOV, so the sides extend (Hor+) instead of the image stretching or cropping.
  The size comes from the existing A6 config/screen-object patch, so this needs no new guest site.
- **`[Video] UIAspect`** (also in **Controls & Banapass → Vídeo**): `safe` (default) keeps the
  cabinet's 16:9 2D interface centred (pillarbox on 21:9/32:9, HUD/text/QR preview unstretched);
  `stretch` maps the design canvas to the whole frame like A6 did. Identical at 16:9.
- gamescope keeps aspect-preserving `fit` scaling, so render size ≠ monitor letterboxes rather than
  distorts; the upscaler filter still applies to that scale.
- Host tests: `hook/test/highres_test.c` (16:9 / 21:9 / 32:9 / 4:3 fit, ortho and QR mapping) and
  `tests/test_resolution.py` (presets, aspect labels, the same fit values). Live 21:9/32:9 captures
  are still pending, like the 1440p path.

### Controller fixes (next release, fork)
- **Test Mode navigation can be scripted**: `[Test] KeysAtMs` in `mkdxhook.ini` (or
  `MKDX_TEST_KEYS_AT_MS`) presses Up/Down/Enter/Test/Service/... at set times, e.g.
  `165000:down,170000:up,175000:enter`. Entry needs Test held ~6 s and the menu ignores
  input while it is held, so this makes the operator pages walkable in one run.
- **Steam Controller (2026) on the Linux windows**: the settings, card and pause windows use SDL3 when
  it is installed, so the paddles, touchpad click and misc buttons work, not only Steam Input's virtual
  Xbox pad. evdev stays as the fallback when SDL3 is absent or sees nothing. Controllers connected or
  removed while a window is open are picked up, and a dead `/dev/input` node no longer keeps a slot.
- **Wheel and joystick buttons on Linux** are read as evdev `BTN_*` codes instead of Windows joystick
  numbers, so wheel bindings land on the button you pressed (paddle shifters count as LB/RB).
- **The controller list** in Controls & Banapass shows each winmm device's USB VID:PID (and names the
  Steam Controller), and an XInput pad is no longer also listed as a generic joystick.
- **Tests**: host tests for `agdx/gamepad.py` (edge semantics, hotplug add/remove, keyboard-only
  devices ignored, button mapping, dedupe, a fake SDL3 backend) run without controllers or hardware.

- **Force feedback (wheels)**: DirectInput effects are now driven from one worker thread instead of the
  game's serial thread; the extra buttons/axes of a real wheel win over a gamepad; hardware autocenter is
  turned off while the loader supplies the spring; a device loss retries/reopens; failures to acquire the
  wheel are logged with the HRESULT; and force is stopped before the pause/card window suspends the game
  (via a small `mkdx_ffb.stop`/`mkdx_ffb.stopped` handshake in the game folder). New `[Force]` gain,
  sign and max-position options are available in the settings window.
- **Wheel pedals and steering**: pedals learn their rest position (including pedals resting at the maximum
  end), support a combined one-axis pedal, and bindings keep the pedal's travel direction; steering learns
  its centre and rescales the full-axis deadzone instead of jumping; a real wheel is preferred over a
  gamepad for driving axes; new default bindings cover `JOY0` wheels out of the box.

### Fixed in 1.0.18: saved progress loads again
- **"This card has been saved on an updated version of the game"** ([#16](https://github.com/MrPinguimBr/Arcade-GDX/issues/16),
  [#17](https://github.com/MrPinguimBr/Arcade-GDX/issues/17)): the game saved your progress, but the local server sent it
  back with the player's name in the field where the game expects the version the card was saved with. The game read
  the name as a newer version, refused the card and played as a guest, so no progress (cups, karts, QR items)
  ever came back. Cards now load: "Card data was successfully read!". Progress saved by earlier versions loads too.
- The game saves at the end of each **credit**, not of each race: quitting in the middle of a credit loses it.

### Fixed in 1.0.17
- **"Could not find any compatible Direct3D devices" on PCs with more than one graphics adapter**
  ([#1](https://github.com/MrPinguimBr/Arcade-GDX/issues/1)): the game only looks for display modes on the monitors
  of each adapter. A graphics card without a monitor of its own (a laptop's fast GPU, or a monitor plugged into the
  motherboard) now uses the monitor of another adapter. `mkdxhook.log` lists each adapter and whether it has a monitor.

### Fixed in 1.0.16: black screen after inserting a coin (Windows)
- **Black screen after the coin** ([#18](https://github.com/MrPinguimBr/Arcade-GDX/issues/18)): 1.0.14 put the game back
  in exclusive full screen, and the card window that opens after the coin can't show over it. The borderless window
  is the default again. Since 1.0.12 the game is DPI aware, so the picture is no longer scaled twice: the pixelated
  look reported with 1.0.10 came from that. Exclusive full screen stays in **Controls & Banapass → Video**, for
  players who don't use the card and pause windows.
- **"Could not find any compatible Direct3D devices" without a Direct3D 10 driver** ([#1](https://github.com/MrPinguimBr/Arcade-GDX/issues/1)):
  in a virtual machine, over Remote Desktop or with Windows' basic display driver, the game now starts with WARP,
  Windows' software renderer. It's slow, and `mkdxhook.log` says so: install the graphics card's driver.
  `[Video] WarpFallback = 0` turns it off.

### Fixed in 1.0.15: QR code karts
- **The QR code karts now show up** ([#17](https://github.com/MrPinguimBr/Arcade-GDX/issues/17)). The promo option only
  ticked the karts as owned, but the kart menu and the save read the player's kart list. The loader now adds them to
  that list, the way the game does when a QR code is scanned, so they appear and are saved on your card.

### Fixed in 1.0.14: pixelated picture and controllers that stopped answering (Windows)
- **Sharp picture again.** Since 1.0.10 the game ran in a borderless window by default, and the stretched 1360x768
  picture looked much more pixelated than before. Exclusive full screen is the default again (the graphics card
  scales the picture), with the 1360x768 fix for "no compatible Direct3D devices" kept. If exclusive full screen
  fails, the game falls back to the borderless window by itself. **Controls & Banapass → Video** still offers the
  borderless window (faster Alt+Tab).
- **Controllers that only worked through the game itself answer again.** 1.0.10 hid every controller from the game's
  own DirectInput, to stop Xbox pads from pressing two things at once (#4). Now only the controllers the loader reads
  itself are hidden (Xbox/XInput pads and PlayStation controllers). Other pads, wheels and joysticks reach the game
  as they did up to 1.0.9.

### Fixed in 1.0.13
- **"MSVCR100.dll was not found" and the game never loading** ([#15](https://github.com/MrPinguimBr/Arcade-GDX/issues/15)):
  before starting the game, Arcade GDX on Windows checks the Microsoft runtimes the game needs (Visual C++ 2010 x86,
  DirectX June 2010, Media Foundation) and says which one to install, instead of waiting for a game that can't start.

### Fixed in 1.0.12
- **"Could not find any compatible Direct3D devices" on Windows 11** ([#1](https://github.com/MrPinguimBr/Arcade-GDX/issues/1)):
  the game asks for screen modes in the sRGB format first, and some drivers list none there. With no modes at all,
  the game finds no usable graphics card. The loader now fills that list from the plain 8-bit format (or the desktop
  size). `mkdxhook.log` now records what Direct3D 10 answers and the game's own error text.
- **Drive F: disappeared and the game crashed while loading** ([#3](https://github.com/MrPinguimBr/Arcade-GDX/issues/3)):
  on Windows, Arcade GDX no longer maps any drive letter. The game's F: and G: go to folders in the data folder for
  the game only, so your own disks stay where they are. A mapping left by older versions is removed at start.
- **PermissionError while starting** ([#14](https://github.com/MrPinguimBr/Arcade-GDX/issues/14)): the loader files are
  only replaced when they changed, a locked file is renamed out of the way, and if that fails too you get a message
  instead of a crash (close the game or check the antivirus).
- **Cards and progress carry over to a new version** ([#12](https://github.com/MrPinguimBr/Arcade-GDX/issues/12)):
  each release unpacks into its own folder. When the new one has no cards yet, the cards and saves of the folder
  used last are copied in (the old folder stays untouched).
- **PlayStation controllers** (DualSense, DualSense Edge, DualShock 4) work in the game without DS4Windows or Steam
  Input: Cross = A, Circle = B, Square = X, Triangle = Y, Options = START, Create = BACK. They also move through the
  card picker and pause screen.
- **Wheels** (G29, G920, G923 and other joysticks) move through the card picker and pause screen with their D-pad
  and buttons on Windows and Linux ([#10](https://github.com/MrPinguimBr/Arcade-GDX/issues/10)).
- **4K and scaled screens on Windows** ([#10](https://github.com/MrPinguimBr/Arcade-GDX/issues/10)): the game is DPI
  aware and keeps drawing at 1360x768 stretched to the screen, instead of a small picture in a corner.
- **Steam Deck / no Wine installed** ([#11](https://github.com/MrPinguimBr/Arcade-GDX/issues/11)): when `wine` isn't
  installed, a GE-Proton or Proton from Steam is used. `ARCADEGDX_WINE` can point to any wine.

### Fixed in 1.0.11: game too fast on 120/144 Hz monitors
- The game moves one step per frame, like the cabinet at 60 Hz, so on a 144 Hz monitor it ran 2.4x
  too fast ([#8](https://github.com/MrPinguimBr/Arcade-GDX/issues/8)). The loader now holds it at
  60 frames per second, whatever the monitor.
- New **Video** options in the Controls window: the 60 fps limit, VSync (off = less input lag), and the
  screen mode on Windows (automatic, borderless full screen or exclusive full screen).

### Fixed in 1.0.10: Windows start-up problems (untested on real Windows yet, please report back)
- **"Could not find any compatible Direct3D devices"** ([#1](https://github.com/MrPinguimBr/arcade-gdx/issues/1)):
  the game starts with Direct3D 10, and 1.0.5 only added the cabinet's 1360x768 mode to Direct3D 9.
  The loader now adds it to Direct3D 10 too, and full screen becomes a borderless window that covers the screen.
- **"Drive F: is already in use"** ([#2](https://github.com/MrPinguimBr/arcade-gdx/issues/2)): when F: or G:
  is taken by a disk or card reader, the game's files go to a folder in the data folder instead, and the game starts.
- **Crash on the first loading screen** ([#3](https://github.com/MrPinguimBr/arcade-gdx/issues/3)): a division by
  zero inside the game no longer closes it. The game goes on and `mkdxhook.log` records where it happened, so the
  cause can be found. `[Debug] DivZeroGuard = 0` in `mkdxhook.ini` turns this off.
- The crash log now shows addresses that match the game's exe on every PC, the code around the crash and the
  Windows (or Wine) version. Before, Windows logs came out with an empty stack.
- The Controls & Banapass window, the card picker and the pause screen are in English (Portuguese on a Portuguese system).
- **Damaged game files** ([#3](https://github.com/MrPinguimBr/Arcade-GDX/issues/3)): the usual cause of that
  crash is a damaged `.pac` file (an incomplete download or copy). Build and Play now check the game's files and
  name the damaged ones.
- **Item and Mario buttons** ([#4](https://github.com/MrPinguimBr/Arcade-GDX/issues/4), thanks @medinamanuel):
  the JVS board now reports 16 switches per player (the Mario button, 1.1, was dropped). Item is the wheel's item
  button (1.5, Space / A), the second item button (1.4) is R / Y, and the new **Mario button** (1.1) is E / X.
  The game no longer sees controllers through DirectInput, where its leftover PC bindings made X confirm.
- **Linux AppImage** ([#5](https://github.com/MrPinguimBr/Arcade-GDX/issues/5), thanks @medinamanuel): its data
  goes in `recompdata` next to the `.AppImage` (the AppImage itself is read-only); `wine`, `gamescope` and
  `winetricks` no longer get the bundled libraries in `LD_LIBRARY_PATH`; the Qt platform plugins (X11 / Wayland)
  are in the Linux build again.

### New in 1.0.9: faster cabinet boot
- The game now reaches the attract demo in about 35 s instead of about 80 s:
  textures load in several threads, and only while the game is loading it draws without waiting
  for vsync (it loads a little every frame). Gameplay keeps normal vsync. Option: **Fast boot**.
- The NOTICE screen ("this game is for use exclusively in Japan") is skipped. Option: **Skip NOTICE**.
- The Nintendo and Bandai Namco logos are still shown: they are part of the attract demo itself.

### Fixed in 1.0.8: game froze after creating a new card
- The card picker pauses the game while it is open. When a card (new or old) was handed over right
  after the game resumed, the "Card Validation" screen could hang forever. The loader now waits until
  the game has been running smoothly for about 3 seconds after any pause before it reads the card.

### Fixed in 1.0.6 and 1.0.7: crash at "Checking for Banapassport data"
- After a card with saved progress logged in, the game asked the server for its "judgement" data and
  closed when the answer had no 50-digit field. The local server now answers it properly.
- Saved progress is loaded in the shape the game reads: owned karts and the per-mode records now come
  back after a restart instead of being lost on the next save. Karts are never removed from a card,
  and a save that comes back with the country code in place of the player's name, or with empty
  records, keeps the card's name and the last records.
- The loader logs where and why the game closes (crash address, C++ exceptions, exit calls) in
  `mkdxhook.log`, so a report can say what happened.

### Fixed in 1.0.5: "Could not find any compatible Direct3D devices" on Windows (#1)
- The game looks for the cabinet's 1360x768 display mode, which most PC monitors don't list. On Windows
  the loader now adds that mode to what Direct3D reports and shows the game in a borderless window that
  covers the screen. Linux is unchanged (Wine and gamescope already handle it).
- To turn it off: `Borderless = 0` under `[Video]` in `recompdata/game/mkdxhook.ini`. If the error
  still shows, please attach `recompdata/game/mkdxhook.log` to the issue.

### New in 1.0.4: controllers in the settings and build windows
- **Controls & Banapass** and the **Arcade GDX** window work with a controller: the D-pad or stick moves
  to the nearest control on screen (a yellow frame shows where you are), A presses, ticks or opens a
  list, B closes a list or a dialog, LB / RB switch tabs and left / right move the sliders.
- Binding a control with a controller: move to **＋**, press A, then press the button you want. The
  button you just bound doesn't also press anything in the window.

### New in 1.0.3: controllers in the card and pause windows
- The Banapass picker and the Start + Select pause window work with a controller: D-pad or stick to move,
  A to confirm, B to go back (play without a card / keep playing), Start to use the selected card.
  "Create new card" with a controller uses the default name. Works in RecompLauncher's Big Picture mode.

### New in 1.0.2: RecompLauncher Easy Setup
- `recomplauncher.json` with the setup step's two ticks (English translation; Microsoft DirectX 9 / VC++ 2010 for Wine on Linux, with its license), `keeps_copy`, saves, logs and the game's options.
- The built game is now a copy of yours (reflink or hard link where the disk allows, so usually no extra space) instead of links into it: it keeps playing if you move or delete your copy. The first start after updating builds once more.
- Shader caches and winetricks downloads stay in the data folder.

### Fixed in 1.0.1
- The Banapass window opens on the **Card Validation** screen and the chosen card logs in right there.

### In this release
- Loader for the cabinet hardware (JVS I/O, wheel board, Banapass reader, dongle, store network)
- Offline Banapass cards with saved progress, card picker window, Start+Select pause with save & quit
- Controls window (keyboard, controllers, wheels), English fan translation, QR promo items, narrator off
- Steady full screen on Linux through gamescope
