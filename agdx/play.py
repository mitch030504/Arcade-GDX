"""Starts the game: local Banapass server, F:/G: data drives, Wine (+ gamescope) on Linux."""
import configparser
import os
import re
import shutil
import subprocess
import sys

from . import paths, plat, prepare, resolution


def option(key, default):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(paths.INI, encoding="utf-8")
        return c.getint("Options", key, fallback=default)
    except (configparser.Error, ValueError):
        return default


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


def linux_cmd():
    link_drive("f", paths.SAVES_F)
    link_drive("g", paths.SAVES_G)
    cmd = ["wine", paths.GAME_EXE]
    if shutil.which("gamemoderun"):
        cmd = ["gamemoderun"] + cmd
    # The game runs full screen at its configured render size (1360x768 by default). Without help,
    # Wine changes the monitor's mode and an Alt+Tab leaves the picture stuck in the top-left corner.
    # Inside gamescope the game sees a virtual screen of that render size and gamescope scales it to
    # the whole monitor.
    if option("Gamescope", 1) == 1 and shutil.which("gamescope") and os.environ.get("ARCADEGDX_NO_GAMESCOPE") != "1":
        rw, rh = custom_resolution()
        gs = ["gamescope", "-w", str(rw), "-h", str(rh)]
        size = screen_size()
        if size:
            gs += ["-W", str(size[0]), "-H", str(size[1])]
        cmd = gs + ["-f", "-S", "fit", "--"] + cmd
    return cmd, paths.wine_env()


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
    prepare.install_loader()
    clear_boot_limit()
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
    try:
        wcfg = world.read_config()
        if wcfg.enabled:
            online = world.OnlineSession(wcfg)
            online.enter()                       # waits for the 2/4-player room
    except world.WorldError as e:
        message(str(e))
        return 1
    srv = None
    cam = None
    made = []
    try:
        srv = server.start(server_port())
        cam = camera.start() if not paths.WINDOWS else None
        if paths.WINDOWS:
            made, drive_env = windows_drives()
            cmd, env = [os.path.join(paths.GAME, paths.GAME_EXE)], paths.child_env(drive_env)
        else:
            cmd, env = linux_cmd()
        cmd += list(extra)
        if online is not None:
            p = online.spawn(cmd, env, paths.GAME)
        else:
            p = subprocess.Popen(cmd, cwd=paths.GAME, env=env)
        p.wait()
        if online is not None:
            snap = online.snapshot()
            commit = snap.get("commit") or {}
            print(f"[online] exit: commit={commit.get('commit_id') or '-'} "
                  f"state={commit.get('state') or '-'} "
                  f"connected={snap.get('connected_slots')} "
                  f"disconnected={snap.get('disconnected_slots')}",
                  flush=True)
        if not paths.WINDOWS:
            try:
                plat.run_quiet(["wineserver", "-w"], env=paths.wine_env(), timeout=20)
            except subprocess.TimeoutExpired:
                pass
        return 0                                  # the arcade build has no meaningful exit codes
    except prepare.Fail as e:
        message(str(e))
        return 1
    except FileNotFoundError as e:
        message(f"Couldn't start the game: {e}. On Linux, Wine must be installed.")
        return 1
    except world.WorldError as e:
        message(str(e))
        return 1
    finally:
        if online is not None:
            online.close()
        if cam:
            cam.close()
        if srv:
            srv.shutdown()
        for letter in made:
            subprocess.run(["subst", f"{letter}:", "/D"], creationflags=plat.NO_WINDOW)
