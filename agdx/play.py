"""Starts the game: local Banapass server, F:/G: data drives, Wine (+ gamescope) on Linux."""
import configparser
import os
import re
import shutil
import subprocess
import sys

from . import paths, plat, prepare, profiles, resolution, upscaler
from . import native
from .chatvoice import (ChatVoiceConfig, ChatVoiceError, ChatVoiceHub,
                        DirectVoiceTransport, allocate_udp_socket)
from .chatvoice import read_config as read_chatvoice_config
from .world_gn import GnClient


def option(key, default):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(paths.INI, encoding="utf-8")
        return c.getint("Options", key, fallback=default)
    except (configparser.Error, ValueError):
        return default


def _card_sync(action):
    """Opt-in account card sync around a session; never blocks or fails play.

    ``pull`` runs before the game starts (so the seat also sees the restored
    OnlineName), ``push`` after it exits.  Both are no-ops unless
    ``[Account] CardSync = 1`` and a service URL plus a stored token exist
    (agdx/identity.py)."""
    try:
        from . import identity
        result = (identity.auto_sync_pull() if action == "pull"
                  else identity.auto_sync_push())
        if result.get("pulled") or result.get("pushed"):
            print(f"[account] card {result.get('access_code', '')} {action} "
                  f"revision {result.get('revision')}", flush=True)
        elif result.get("enabled") and result.get("reason"):
            print(f"[account] card sync {action} skipped: {result['reason']}",
                  flush=True)
    except Exception as exc:  # noqa: BLE001 - sync is auxiliary
        print(f"[account] card sync {action} skipped: {exc}", flush=True)


def server_port():
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(paths.INI, encoding="utf-8")
        return c.getint("Banapass", "ServerPort", fallback=9201)
    except (configparser.Error, ValueError):
        return 9201


def screen_size():
    try:
        out = subprocess.run(["xrandr", "--current"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"current (\d+) x (\d+)", out)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None


def custom_resolution():
    """Render size from [Video] CustomResolution (invalid/absent -> cabinet 1360x768)."""
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(paths.INI, encoding="utf-8")
        raw = c.get("Video", "CustomResolution", fallback=resolution.DEFAULT)
    except configparser.Error:
        raw = resolution.DEFAULT
    return resolution.resolution_size(raw)


def upscaler_settings():
    """[Video] Upscaler/UpscalerSharpness -> (canonical setting, sharpness 0..20)."""
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(paths.INI, encoding="utf-8")
        raw = c.get("Video", "Upscaler", fallback=upscaler.DEFAULT)
        sharp = c.get("Video", "UpscalerSharpness", fallback=str(upscaler.SHARPNESS_DEFAULT))
    except configparser.Error:
        raw, sharp = upscaler.DEFAULT, str(upscaler.SHARPNESS_DEFAULT)
    return upscaler.parse_upscaler(raw) or upscaler.DEFAULT, upscaler.parse_sharpness(sharp)


def gamescope_command(render, screen, up="off", sharpness=2):
    """gamescope argv prefix (through "--"): the game sees `render`, the monitor gets `screen`.

    The upscaler filter only changes how gamescope scales `render` to `screen`;
    the game's own back buffer and the [Video] high-res patches are untouched."""
    rw, rh = render
    gs = ["gamescope", "-w", str(rw), "-h", str(rh)]
    if screen:
        gs += ["-W", str(screen[0]), "-H", str(screen[1])]
    gs += upscaler.gamescope_filter_args(up, sharpness)
    return gs + ["-f", "-S", "fit", "--"]


def gamescope_filter_supported():
    """True when this gamescope has -F/--filter (3.x).

    Older gamescope releases only had flags like --fsr; passing -F there would
    make gamescope fail to start and the game would not launch at all, so the
    upscaler is dropped (with a warning) instead."""
    try:
        p = subprocess.run(["gamescope", "--help"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return "--filter" in ((p.stdout or "") + (p.stderr or ""))


def link_drive(letter, target):
    dd = os.path.join(paths.PFX, "dosdevices")
    os.makedirs(dd, exist_ok=True)
    os.makedirs(target, exist_ok=True)
    p = os.path.join(dd, letter + ":")
    if os.path.islink(p) and os.readlink(p) == target:
        return
    if os.path.lexists(p):
        os.remove(p)
    os.symlink(target, p)


def display_wrap(cmd):
    """gamescope/gamemode around the game command (same for both backends)."""
    if shutil.which("gamemoderun"):
        cmd = ["gamemoderun"] + cmd
    # The game runs full screen at its configured render size (1360x768 by default). Without help,
    # Wine changes the monitor's mode and an Alt+Tab leaves the picture stuck in the top-left corner.
    # Inside gamescope the game sees a virtual screen of that render size and gamescope scales it to
    # the whole monitor; [Video] Upscaler picks the filter used for that scale (linear by default).
    up, sharp = upscaler_settings()
    if option("Gamescope", 1) == 1 and shutil.which("gamescope") and os.environ.get("ARCADEGDX_NO_GAMESCOPE") != "1":
        if up != "off" and not gamescope_filter_supported():
            print(f"[video] Upscaler={up} needs a gamescope with -F/--filter; using linear scaling",
                  flush=True)
            up = "off"
        cmd = gamescope_command(custom_resolution(), screen_size(), up, sharp) + cmd
    elif up != "off":
        print(f"[video] Upscaler={up} only works under gamescope (Linux); using linear scaling",
              flush=True)
    return cmd


def native_cmd():
    """The native Linux runtime (main project) with the fork settings mapped to ES3_*."""
    tree = native.testmode_tree(os.path.join(paths.DATA, "native"),
                                paths.SAVES_F, paths.SAVES_G)
    plan = native.launch_plan(testmode_dir=tree)
    for warning in plan.warnings:
        print(f"[native] {warning}", flush=True)
    return display_wrap(list(plan.argv)), plan.env


def linux_cmd():
    if native.enabled():
        # No Wine drives, prefix, wineserver or loader DLLs in this backend.
        return native_cmd()
    link_drive("f", paths.SAVES_F)
    link_drive("g", paths.SAVES_G)
    return display_wrap(["wine", paths.GAME_EXE]), paths.wine_env()


def windows_drives():
    """The game keeps its data on F: and G:. On Windows the loader sends the game's paths on those letters
    to folders in DATA, for the game only (MKDX_DRIVE_F / MKDX_DRIVE_G). No drive letter is ever mapped:
    up to 1.0.11 a free-looking F: was mapped with subst, which hid a sleeping external disk on that
    letter (#3). A mapping left by those versions is removed here."""
    env = {}
    try:
        out = subprocess.run(["subst"], capture_output=True, text=True, creationflags=plat.NO_WINDOW).stdout
    except OSError:
        out = ""
    for letter, target in (("F", paths.SAVES_F), ("G", paths.SAVES_G)):
        os.makedirs(target, exist_ok=True)
        target = os.path.abspath(target)
        if f"{letter}:\\: => {target}".lower() in out.lower():
            subprocess.run(["subst", f"{letter}:", "/D"], capture_output=True, creationflags=plat.NO_WINDOW)
        env[f"MKDX_DRIVE_{letter}"] = target
    return [], env


def message(text):
    print(text, flush=True)
    if paths.WINDOWS:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, paths.APP, 0x10)
        except Exception:
            pass
    elif not sys.stdout or not sys.stdout.isatty():
        for tool in (["kdialog", "--error", text], ["zenity", "--error", "--text", text]):
            if shutil.which(tool[0]):
                subprocess.run(tool, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break


def clear_boot_limit():
    """A boot_limit stamp older than the game's offline limit stops the next start with
    E05-54; they are rewritten at boot, so every runner deletes them first. Observed with
    a 37-hour-old file."""
    import glob
    n = 0
    for root in (paths.SAVES_F, paths.SAVES_G):
        for p in glob.glob(os.path.join(root, "**", "boot_limit_*"), recursive=True):
            try:
                os.remove(p)
                n += 1
            except OSError:
                pass
    if n:
        print(f"cleared {n} stale boot_limit file(s)", flush=True)


class _PlayChatVoiceTransport:
    """Play-process side of the chat/voice hub (see agdx/chatvoice.py).

    Chat uses its own GnClient socket (the SeatAgent client is driven by the
    heartbeat thread and request/response on one socket is not concurrent).
    Voice out goes through the seat relay bridge (relay transport: the
    bridge owns the seat's one relay membership) or the direct MKXV socket.
    """

    def __init__(self, online, config: ChatVoiceConfig):
        self.online = online
        self.config = config
        agent = online.agent
        self.client = GnClient(agent.config.host, agent.config.control_port,
                               timeout=1.5, attempts=3)
        self.direct: DirectVoiceTransport | None = None
        self.on_direct_voice = None
        self._relay_warned = False

    def chat_send(self, text: str, client_message_id: str) -> dict:
        agent = self.online.agent
        return self.client.request(
            "chat", peer_id=agent.peer_id, secret=agent.secret,
            room_id=agent.room_id, text=text,
            client_message_id=client_message_id)

    def chat_history(self, after: int, limit: int) -> dict:
        agent = self.online.agent
        return self.client.request(
            "chat-history", peer_id=agent.peer_id, secret=agent.secret,
            room_id=agent.room_id, after=int(after), limit=int(limit))

    def start_direct(self, port: int) -> int:
        self.direct = DirectVoiceTransport(
            "0.0.0.0", int(port),
            on_datagram=lambda slot, data, _addr: (
                self.on_direct_voice(slot, data)
                if self.on_direct_voice is not None else None))
        return self.direct.start()

    def send_voice(self, mkxv: bytes) -> bool:
        if self.config.voice_transport == "direct":
            if self.direct is None:
                return False
            peers = {}
            for row in self.online.agent.participants():
                slot = int(row.get("slot", -1))
                port = int(row.get("voice_port", 0) or 0)
                if slot == self.online.agent.slot or port <= 0:
                    continue
                peers[slot] = (self.config.voice_direct_host, port)
            self.direct.set_peers(peers)
            return self.direct.send(mkxv) > 0
        bridge = self.online.bridge
        if bridge is None:
            if not self._relay_warned:
                self._relay_warned = True
                print("[online] relay voice needs the seat relay bridge "
                      "(WorldNetns = 1); voice frames are dropped until "
                      "the guest spawn creates it", flush=True)
            return False
        return bridge.send_voice(mkxv)

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass
        if self.direct is not None:
            self.direct.stop()
            self.direct = None


def _start_chatvoice(online, config: ChatVoiceConfig):
    """Start hub + overlay helper for a joined room.

    Returns ``(hub, helper_process, transport)``; on any failure it logs and
    returns ``(None, None, None)`` so the game launch continues without
    chat/voice (auxiliary host features must never block play)."""
    if os.name != "nt" and not os.environ.get("DISPLAY") \
            and not os.environ.get("WAYLAND_DISPLAY"):
        print("[online] chat/voice overlay skipped: no DISPLAY/WAYLAND_DISPLAY",
              flush=True)
        return None, None, None
    transport = None
    hub = None
    try:
        transport = _PlayChatVoiceTransport(online, config)
        if config.voice_on and config.voice_transport == "direct":
            transport.start_direct(int(online.agent.voice_port))
        hub = ChatVoiceHub(transport, config, own_slot=int(online.agent.slot))
        if transport.direct is not None:
            transport.on_direct_voice = hub.on_voice
        online.voice_callback = hub.on_voice
        _host, port = hub.start()
        cmd = paths.self_cmd(
            "chatvoice", f"--config={paths.INI}",
            f"--ipc-port={port}",
            f"--name={online.agent.config.display_name or 'PLAYER'}",
            f"--slot={int(online.agent.slot)}",
            f"--peer-id={online.agent.peer_id}")
        env = paths.child_env({"ARCADEGDX_CHATVOICE_TOKEN": hub.token})
        helper = subprocess.Popen(cmd, env=env)
        print(f"[online] chat/voice overlay started (hub port {port})",
              flush=True)
        return hub, helper, transport
    except Exception as exc:  # noqa: BLE001 - auxiliary feature, never block play
        print(f"[online] chat/voice overlay unavailable ({exc}); "
              "the game continues without it", flush=True)
        if hub is not None:
            hub.stop()
        if transport is not None:
            transport.close()
        try:
            online.voice_callback = None
        except Exception:
            pass
        return None, None, None


def _stop_chatvoice(hub, helper, transport, online) -> None:
    if helper is not None:
        try:
            if helper.poll() is None:
                helper.terminate()
                try:
                    helper.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    helper.kill()
        except Exception:
            pass
    if hub is not None:
        hub.stop()
    if transport is not None:
        transport.close()
    try:
        online.voice_callback = None
    except Exception:
        pass


def play(lang=None, extra=()):
    if not prepare.is_built():
        src = prepare.setting("source")
        if not src:
            return None                          # not built and no copy known: the caller opens the builder
        rc = prepare.run(src, prepare.setting("lang", "en"), accept_runtimes=prepare.prefix_ready())
        if rc != 0:
            message("Arcade GDX couldn't build the game. Open Arcade GDX and press Build to see why.")
            return rc
    if lang in ("en", "ja") and lang != prepare.read_mark().get("lang"):
        got = prepare.set_language(lang)
        m = prepare.read_mark(); m["lang"] = lang
        import json
        with open(paths.BUILD_MARK, "w", encoding="utf-8") as f:
            json.dump(m, f)
        prepare.save_settings(lang=lang)
        if got != lang:
            print("The English translation isn't downloaded yet: build again to get it.", flush=True)
    if paths.PROFILE:
        profiles.ensure(paths.PROFILE)            # settings seeded from the default profile
    native_mode = native.enabled()
    prepare.install_loader(with_hook=not native_mode)
    clear_boot_limit()
    # Opt-in account card download before the session reads the card (also
    # before WorldName resolves the card's OnlineName).  Off by default.
    _card_sync("pull")
    # A previous crash/kill while a popup was open could leave the FFB stop
    # handshake behind; clear it before starting a new game.
    for name in ("mkdx_ffb.stop", "mkdx_ffb.stopped"):
        try:
            os.remove(os.path.join(paths.GAME, name))
        except OSError:
            pass
    if paths.WINDOWS:
        missing = prepare.missing_windows_runtimes()
        if missing:
            # without them Windows stops the exe with "MSVCR100.dll was not found" and Arcade GDX
            # was left waiting for a game that never started (#15)
            message(prepare.runtimes_message(missing))
            return 1
    bad = prepare.broken_data(paths.GAME)
    if bad:
        message(f"{len(bad)} game file(s) are damaged and the game would crash on its first loading screen: "
                + ", ".join(bad[:5]) + (" ..." if len(bad) > 5 else "") +
                ". Open Arcade GDX and press Build again; if it says your copy is damaged, get those files "
                "again from your dump.")
        return 1

    from . import server, camera, world
    online = None
    cv_cfg = None
    held_voice_sock = None
    try:
        wcfg = world.read_config()
        if wcfg.enabled:
            cv_cfg = read_chatvoice_config()
            if cv_cfg.voice_on and cv_cfg.voice_transport == "direct":
                # Hold the UDP port while queueing advertises it in the
                # participant table; the hub's direct transport binds the
                # same port right after enter() (see _start_chatvoice).
                try:
                    held_voice_sock, wcfg.voice_port = allocate_udp_socket(
                        "0.0.0.0", cv_cfg.voice_port)
                except OSError as e:
                    raise ChatVoiceError(
                        f"[Voice] cannot bind voice port "
                        f"{cv_cfg.voice_port}: {e}") from e
            online = world.OnlineSession(wcfg)
            online.enter()                       # waits for the 2/4-player room
    except world.WorldError as e:
        if held_voice_sock is not None:
            held_voice_sock.close()
        message(str(e))
        return 1
    except ChatVoiceError as e:
        if held_voice_sock is not None:
            held_voice_sock.close()
        message(str(e))
        return 1
    if held_voice_sock is not None:
        held_voice_sock.close()
        held_voice_sock = None
    cv_hub = cv_helper = cv_transport = None
    if online is not None and cv_cfg is not None \
            and (cv_cfg.chat_enabled or cv_cfg.voice_on):
        cv_hub, cv_helper, cv_transport = _start_chatvoice(online, cv_cfg)
    srv = None
    cam = None
    made = []
    session_started = False
    try:
        # In a seat network namespace the guest cannot reach the host's
        # loopback: the seat helper serves the Banapass API and the camera
        # feeder inside the namespace (see OnlineSession.spawn /
        # world.seat_child_main).
        seat_netns = online is not None and bool(getattr(wcfg, "netns", False))
        # The Banapass HTTP server and the camera feeder serve the Windows
        # loader (bngrw.dll).  The native runtime reads its card image and the
        # camera device itself, so they stay off in that backend.
        srv = None if (seat_netns or native_mode) else server.start(server_port())
        cam = camera.start() if not (paths.WINDOWS or seat_netns or native_mode) else None
        if paths.WINDOWS:
            made, drive_env = windows_drives()
            cmd, env = [os.path.join(paths.GAME, paths.GAME_EXE)], paths.child_env(drive_env)
        else:
            cmd, env = linux_cmd()
        ini = paths.hook_ini()
        if ini:
            env["MKDX_HOOK_INI"] = ini           # the loader reads this profile's settings
        cmd += list(extra)
        if online is not None:
            p = online.spawn(cmd, env, paths.GAME)
        else:
            p = subprocess.Popen(cmd, cwd=paths.GAME, env=env)
        session_started = True
        try:
            p.wait()
        finally:
            # Um INT/TERM no launcher nao chega ao jogo: sem isto o jogo
            # continua vivo depois que o launcher sai, e o proximo boot colide
            # com o mutex "MKAGP3" do jogo (Game End + exit 1). Fecha o jogo
            # junto com o launcher (SeatProcess e Popen tem a mesma interface).
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        if online is not None:
            snap = online.snapshot()
            commit = snap.get("commit") or {}
            print(f"[online] exit: commit={commit.get('commit_id') or '-'} "
                  f"state={commit.get('state') or '-'} "
                  f"connected={snap.get('connected_slots')} "
                  f"disconnected={snap.get('disconnected_slots')}",
                  flush=True)
        if not paths.WINDOWS and not native_mode:
            try:
                plat.run_quiet(["wineserver", "-w"], env=paths.wine_env(), timeout=20)
            except subprocess.TimeoutExpired:
                pass
        return 0                                  # the arcade build has no meaningful exit codes
    except prepare.Fail as e:
        message(str(e))
        return 1
    except native.NativeError as e:
        message(f"Couldn't start the native game: {e}")
        return 1
    except FileNotFoundError as e:
        if native_mode:
            message(f"Couldn't start the native game: {e}. Check [Native] Binary.")
        else:
            message(f"Couldn't start the game: {e}. On Linux, Wine must be installed.")
        return 1
    except world.WorldError as e:
        message(str(e))
        return 1
    finally:
        if online is not None and cv_hub is not None:
            _stop_chatvoice(cv_hub, cv_helper, cv_transport, online)
        if online is not None:
            online.close()
        if cam:
            cam.close()
        if srv:
            srv.shutdown()
        for letter in made:
            subprocess.run(["subst", f"{letter}:", "/D"], creationflags=plat.NO_WINDOW)
        if session_started:
            # The card server is stopped: upload the final card if opted in.
            _card_sync("push")
