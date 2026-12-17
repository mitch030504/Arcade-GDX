"""Arcade GDX command line.

  ArcadeGDX                               the Arcade GDX window (pick your copy, Build, Play)
  ArcadeGDX --prepare --game=DIR          build without a window (prints `progress` lines)
           [--lang=en|ja] [--force]       without --game: build again from the game it keeps
           [--accept-microsoft-runtimes]  Linux: lets winetricks install DirectX 9 / VC++ 2010 in Wine
  ArcadeGDX --play [--lang=en|ja]         play (builds first if needed)
  ArcadeGDX --emuonly                    play without the window: runs the game that is
                                           already built (exit code 2 if it is not)
  ArcadeGDX --config                      controls, Banapass cards and options
  --startMinimized                        open the window minimized (no effect with --emuonly)
  --data DIR                              where everything goes (default: recompdata beside the program;
                                          RecompLauncher passes its own)
  --profile NAME                          use a named game profile (settings, saves and Wine prefix)
                                          under DIR/profiles; "default" is DIR itself
Launcher defaults: [Arcade GDX] StartMinimized/EmuOnly in arcadegdx.ini (a switch wins).
Profiles: profiles list|show|create|duplicate|rename|delete|prefix (see agdx/profiles.py).
Internal: server, popup card|pause, english apply|revert|status.
Test Mode record: testmode list|verify|backup|edit (operator settings, see agdx/testmode.py).
Analog calibration: analog show|set|from-record|clear (see agdx/analog.py).
Online matching: online serve|status|doctor|lan-prepare|lan-verify (world authority/relay + direct LAN seats, see agdx/world.py).
Local account identity (OnlineName, rank plate, card-save revision):
identity show|bind|set-online-name|result|card-save|plates|login|create|
remote-show|remote-card|sync-pull|sync-push|sync-status|sync-config (see agdx/identity.py).
Clone battles: clone record|list|show|challenge|history|delete|import|export|
  to-guest|decode-reply|decode-hex|layout|stats (see agdx/clone.py).
Host chat/voice overlay: chatvoice [--loopback|--check] (started by --play when
online; see agdx/chatvoice.py).
"""
import os
import sys

if getattr(sys, "frozen", False) and os.name != "nt":
    # This process already has its libraries loaded. Programs it starts (wine, gamescope, xdg-open...)
    # must not get PyInstaller's bundled libraries (an old libstdc++) first in LD_LIBRARY_PATH.
    _orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if _orig:
        os.environ["LD_LIBRARY_PATH"] = _orig
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)


def _fix_stdio():
    # A windowed Windows build has no console: use the handles we were given (RecompLauncher's pipe)
    for name, num in (("stdout", -11), ("stderr", -12)):
        if getattr(sys, name) is None:
            stream = None
            if os.name == "nt":
                try:
                    import ctypes, msvcrt
                    h = ctypes.windll.kernel32.GetStdHandle(num)
                    if h not in (0, -1, None):
                        stream = open(msvcrt.open_osfhandle(h, os.O_WRONLY), "w", encoding="utf-8",
                                      buffering=1, errors="replace")
                except Exception:
                    stream = None
            setattr(sys, name, stream or open(os.devnull, "w"))
        else:
            try:
                getattr(sys, name).reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _pop(argv, flag, has_value=False):
    """Removes --flag / --flag=value / --flag value from argv; returns its value (True for a switch)."""
    for i, a in enumerate(argv):
        if a == flag:
            if has_value:
                v = argv[i + 1] if i + 1 < len(argv) else ""
                del argv[i:i + 2]
                return v
            del argv[i]
            return True
        if has_value and a.startswith(flag + "="):
            del argv[i]
            return a.split("=", 1)[1]
    return None


def _pop_all(argv, flag):
    """--flag=value given several times (RecompLauncher adds an option's args after the step's own):
    the last one wins."""
    last = None
    while True:
        v = _pop(argv, flag, True)
        if v is None:
            return last
        last = v


def _int_setting(text, default=0):
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


def launch_options(argv, setting):
    """Pops --startMinimized/--emuonly; returns (start_minimized, emuonly).

    A switch on the command line always turns its option on. Without it,
    [Arcade GDX] StartMinimized/EmuOnly in arcadegdx.ini is the default
    (0 when absent or not 1).
    """
    minimized = bool(_pop(argv, "--startMinimized"))
    emuonly = bool(_pop(argv, "--emuonly"))
    return (_int_setting(setting("StartMinimized", "0")) == 1 or minimized,
            _int_setting(setting("EmuOnly", "0")) == 1 or emuonly)


def _not_prepared():
    print("--emuonly: the game is not built yet; run ArcadeGDX --prepare or open "
          "ArcadeGDX and press Build first.", file=sys.stderr)
    return 2


def main(argv=None):
    _fix_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    data = _pop(argv, "--data", True)
    if data:
        os.environ["ARCADEGDX_DATA"] = os.path.abspath(os.path.expanduser(data))
    from . import paths
    if _pop(argv, "--version"):
        print(f"{paths.APP} {paths.VERSION}")
        return 0
    profile = _pop(argv, "--profile", True)
    if profile is not None:
        if not profile.strip():
            print("--profile needs a name (use --profile default for the data folder)", file=sys.stderr)
            return 2
        from . import profiles
        try:
            name = profiles.validate(profile)
        except profiles.ProfileError as e:
            print(f"--profile: {e}", file=sys.stderr)
            return 2
        if name:
            found = profiles.find(name)          # names are case-insensitive: use the folder's
            if not found:
                print(f"--profile: '{name}' does not exist. Create it with: "
                      f"run.py profiles create {name}", file=sys.stderr)
                return 2
            name = found
        paths.use_profile(name)

    from . import prepare
    start_minimized, emuonly = launch_options(argv, prepare.setting)

    sub = argv[0] if argv and not argv[0].startswith("-") else None
    if sub == "server":
        from . import server
        return server.main(argv[1:]) or 0
    if sub == "popup":
        from . import popup
        return popup.main(argv[1:]) or 0
    if sub == "english":
        from . import english
        return english.main(argv[1:]) or 0
    if sub == "testmode":
        from . import testmode
        return testmode.main(argv[1:]) or 0
    if sub == "analog":
        from . import analog
        return analog.main(argv[1:]) or 0
    if sub == "online":
        from . import world
        return world.main(argv[1:]) or 0
    if sub == "identity":
        from . import identity
        return identity.main(argv[1:]) or 0
    if sub == "clone":
        from . import clone
        return clone.main(argv[1:]) or 0
    if sub == "chatvoice":
        from . import chatvoice
        return chatvoice.main(argv[1:]) or 0
    if sub == "profiles":
        from . import profiles
        return profiles.main(argv[1:]) or 0
    if sub == "_world_seat":
        from . import world
        return world.seat_child_main(argv[1:]) or 0

    from . import paths
    os.makedirs(paths.DATA, exist_ok=True)
    if not os.environ.get("MKDX_GAME"):
        moved = paths.carry_over()
        if moved:
            print(f"Cards and saves copied from the previous Arcade GDX folder: {moved}")
    lang = _pop_all(argv, "--lang")
    if _pop(argv, "--prepare"):
        game = _pop(argv, "--game", True)
        force = bool(_pop(argv, "--force"))
        accept = bool(_pop(argv, "--accept-microsoft-runtimes"))
        if not game and not os.path.exists(os.path.join(paths.GAME, paths.GAME_EXE)):
            game = prepare.setting("source")     # nothing kept yet: the copy picked last time
        return prepare.run(game or None, lang or prepare.setting("lang", "en"), force, accept)
    if _pop(argv, "--config"):
        from . import config
        return config.main() or 0
    if _pop(argv, "--play") or emuonly:
        from . import play
        if emuonly and not prepare.is_built():
            return _not_prepared()
        rc = play.play(lang, argv)
        if rc is not None:
            return rc
        if emuonly:
            return _not_prepared()          # play() only returns None when nothing is built
        # nothing built yet and no copy known: open the window to pick it
    from . import gui
    return gui.main(start_minimized=start_minimized) or 0


if __name__ == "__main__":
    sys.exit(main())
