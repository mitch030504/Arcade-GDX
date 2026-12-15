"""The few things that differ between Linux (Wine) and Windows."""
import ctypes
import os
import signal
import subprocess
import sys
import time

from . import paths

WINDOWS = paths.WINDOWS
NO_WINDOW = 0x08000000 if WINDOWS else 0          # CREATE_NO_WINDOW


def run_quiet(cmd, **kw):
    kw.setdefault("stdout", subprocess.DEVNULL)
    kw.setdefault("stderr", subprocess.DEVNULL)
    if WINDOWS:
        kw.setdefault("creationflags", NO_WINDOW)
    return subprocess.run(cmd, **kw)


def game_pids():
    """Process ids of the running game (the Wine process on Linux)."""
    try:
        if WINDOWS:
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {paths.GAME_EXE}"],
                                 capture_output=True, text=True, creationflags=NO_WINDOW).stdout
            pids = []
            for line in out.splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) > 1 and parts[0].lower() == paths.GAME_EXE.lower():
                    pids.append(int(parts[1]))
            return pids
        out = subprocess.run(["pgrep", "-f", paths.GAME_EXE], capture_output=True, text=True).stdout
        return [int(x) for x in out.split() if int(x) != os.getpid()]
    except Exception:
        return []


def game_running():
    return bool(game_pids())


def _win_suspend(pid, stop):
    k32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    h = k32.OpenProcess(0x0800, False, pid)          # PROCESS_SUSPEND_RESUME
    if not h:
        return
    try:
        (ntdll.NtSuspendProcess if stop else ntdll.NtResumeProcess)(h)
    finally:
        k32.CloseHandle(h)


def _ffb_stop_file(stop):
    """Tell the loader to drop wheel force before the game is suspended (or while a
    card/pause window is open) and re-arm it when play resumes. The file lives in
    the game folder, next to mkdxhook.ini, which the loader already knows. Wait
    briefly for the loader's ack (`mkdx_ffb.stopped`) before SIGSTOP so the hook's
    watchdog thread gets a chance to stop the motor while it is still running."""
    flag = os.path.join(paths.GAME, "mkdx_ffb.stop")
    ack = os.path.join(paths.GAME, "mkdx_ffb.stopped")
    try:
        if stop:
            os.makedirs(paths.GAME, exist_ok=True)
            try:
                os.remove(ack)
            except FileNotFoundError:
                pass
            with open(flag, "w", encoding="ascii") as f:
                f.write("1\n")
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and not os.path.exists(ack):
                time.sleep(0.01)
        else:
            for p in (flag, ack):
                try:
                    os.remove(p)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


def pause_game(stop):
    _ffb_stop_file(stop)
    for pid in game_pids():
        try:
            if WINDOWS:
                _win_suspend(pid, stop)
            else:
                os.kill(pid, signal.SIGSTOP if stop else signal.SIGCONT)
        except OSError:
            pass


def kill_game():
    if WINDOWS:
        run_quiet(["taskkill", "/F", "/IM", paths.GAME_EXE])
        return
    run_quiet(["wineserver", "-k"], env=paths.wine_env())
    for pid in game_pids():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def open_folder(p):
    os.makedirs(p, exist_ok=True)
    if WINDOWS:
        os.startfile(p)  # noqa
    elif sys.platform == "darwin":
        subprocess.Popen(["open", p])
    else:
        subprocess.Popen(["xdg-open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def helper_cmd():
    """mkdxinput.exe (reads controllers the way the game sees them)."""
    if WINDOWS:
        return [paths.HELPER], None
    return ["wine", paths.HELPER], paths.wine_env()


def popup_env():
    env = paths.child_env()
    if WINDOWS:
        return env
    xa = env.get("XAUTHORITY", "")
    if not xa or not os.path.exists(xa):
        # the desktop session may have been restarted: use the user's current xauth file
        rd = env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        try:
            cands = sorted((os.path.join(rd, n) for n in os.listdir(rd) if n.startswith("xauth_")),
                           key=os.path.getmtime)
            if cands:
                env["XAUTHORITY"] = cands[-1]
        except OSError:
            pass
    return env
