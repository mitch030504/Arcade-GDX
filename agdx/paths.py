"""Where Arcade GDX keeps everything.

Arcade GDX only writes in two places, like a portable emulator:
  * INSTALL — the release folder (read-only for us: the program, the loader, the defaults);
  * DATA    — one data folder with everything made on the player's PC: the game folder we build
              from the player's copy, the Wine prefix, the Banapass cards, logs and caches.

DATA is, in order: --data on the command line, RECOMPLAUNCHER_DATA (set by RecompLauncher),
ARCADEGDX_DATA, or "recompdata" inside the release folder (next to the .AppImage file for the
AppImage; ~/.local/share/ArcadeGDX if the release folder is read-only).

A named profile (--profile NAME, ARCADEGDX_PROFILE) moves only the loader settings
(mkdxhook.ini), the game's F:/G: saves and (optionally) the Wine prefix into
DATA/profiles/NAME; everything else above stays shared. The default profile is DATA itself,
so without --profile every path is exactly what it was before profiles existed.
"""
import os
import sys

APP = "Arcade GDX"
VERSION = "1.0.18"
GAME_EXE = "MK_AGP3_FINAL.exe"
# MK_AGP3_FINAL.exe of Mario Kart Arcade GP DX 1.18.16 (JPN, 2018-12-18): the only build the loader knows
GAME_MD5 = "d37248b8711df6a92e04acef8f59a874"

FROZEN = getattr(sys, "frozen", False)
WINDOWS = os.name == "nt"


def _find_install():
    env = os.environ.get("ARCADEGDX_INSTALL")
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
    d = here
    for _ in range(4):                          # bin/agdx/agdx -> install, or agdx/paths.py -> repo
        if os.path.isdir(os.path.join(d, "hook")):
            return d
        d = os.path.dirname(d)
    return os.path.dirname(here)


INSTALL = _find_install()


def _data():
    for k in ("ARCADEGDX_DATA", "RECOMPLAUNCHER_DATA"):
        v = os.environ.get(k)
        if v:
            return os.path.abspath(os.path.expanduser(v))
    if os.access(INSTALL, os.W_OK):
        return os.path.join(INSTALL, "recompdata")
    # read-only release folder (a mounted AppImage, a system install): use the user's data folder
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "ArcadeGDX")


DATA = _data()
GAME = os.environ.get("MKDX_GAME") or os.path.join(DATA, "game")
INI = os.path.join(GAME, "mkdxhook.ini")
CARDS = os.path.join(DATA, "cards")
# Opt-in account-service bearer token (agdx/identity.py). Machine-local
# credential: never copied into a card file, never carried over by
# carry_over() (re-login after switching data folders).
IDENTITY_TOKEN = os.path.join(DATA, "identity.token.json")
CLONES = os.path.join(DATA, "clones")
SERVER_LOG = os.path.join(DATA, "server.log")
SETTINGS = os.path.join(DATA, "arcadegdx.ini")
PFX = os.path.join(DATA, "pfx")
CACHE = os.path.join(DATA, "cache")
MOD = os.path.join(CACHE, "english-mod", "files-1.18")
BACKUP = os.path.join(DATA, "english-backup")
SAVES_F = os.path.join(DATA, "saves", "F")
SAVES_G = os.path.join(DATA, "saves", "G")
BUILD_MARK = os.path.join(GAME, ".arcadegdx-build")

# ------------------------------------------------------------------ profiles
# Everything above is shared by every profile except INI, PFX and the two SAVES
# folders, which use_profile() points at the selected profile (agdx/profiles.py).
PROFILE = ""            # "" = the default profile: DATA itself


def profile_root(name=None):
    """Folder owned by a profile; the default profile is the data folder itself."""
    name = PROFILE if name is None else name
    return os.path.join(DATA, "profiles", name) if name else DATA


def use_profile(name):
    """Selects a profile before the rest of the program is imported.

    It moves the loader settings (mkdxhook.ini), the game's F:/G: saves and the
    Wine prefix. A profile without a pfx folder of its own uses DATA/pfx, so a
    new profile can reuse the prefix that is already set up; `profiles prefix
    NAME --own` gives it a separate one.
    """
    global PROFILE, INI, PFX, SAVES_F, SAVES_G
    name = (name or "").strip()
    if name.lower() == "default":                # the CLI spelling of the data folder
        name = ""
    if name and (name in (".", "..") or name.startswith(".")
                 or "/" in name or "\\" in name):
        raise ValueError(f"invalid profile name: {name!r}")
    if name:
        os.environ["ARCADEGDX_PROFILE"] = name
    else:
        os.environ.pop("ARCADEGDX_PROFILE", None)
    PROFILE = name
    if not name:
        INI = os.path.join(GAME, "mkdxhook.ini")
        PFX = os.path.join(DATA, "pfx")
        SAVES_F = os.path.join(DATA, "saves", "F")
        SAVES_G = os.path.join(DATA, "saves", "G")
        return
    root = profile_root(name)
    own_pfx = os.path.join(root, "pfx")
    INI = os.path.join(root, "mkdxhook.ini")
    PFX = own_pfx if os.path.isdir(own_pfx) else os.path.join(DATA, "pfx")
    SAVES_F = os.path.join(root, "saves", "F")
    SAVES_G = os.path.join(root, "saves", "G")


def hook_ini():
    """mkdxhook.ini as the loader must open it (MKDX_HOOK_INI), or None for the default profile.

    The loader runs in the game's Windows/Wine process, so the path uses that
    process's syntax: the native path on Windows, the Z: drive (Wine's mapping
    of the filesystem root) on Linux.
    """
    if not PROFILE:
        return None
    p = os.path.abspath(INI)
    return p if WINDOWS else "Z:" + p.replace("/", "\\")


use_profile(os.environ.get("ARCADEGDX_PROFILE", ""))


def _user_dir():
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "ArcadeGDX")


def carry_over():
    """Each release unpacks into its own folder with its own recompdata, so a new version started
    with no cards and no game progress (#12). The data folder in use is noted in the user's folder;
    when this one has no cards yet, the cards and saves of the last one are copied in (the old folder
    is left untouched). Returns the folder copied from, or None."""
    import shutil
    note = os.path.join(_user_dir(), "last-data.txt")
    try:
        last = open(note, encoding="utf-8").read().strip()
    except OSError:
        last = ""
    moved = None
    try:
        empty = not (os.path.isdir(CARDS) and any(n.endswith(".json") for n in os.listdir(CARDS)))
        if (empty and last and os.path.normcase(os.path.abspath(last)) != os.path.normcase(DATA)
                and os.path.isdir(os.path.join(last, "cards"))
                and any(n.endswith(".json") for n in os.listdir(os.path.join(last, "cards")))):
            shutil.copytree(os.path.join(last, "cards"), CARDS, dirs_exist_ok=True)
            if not os.path.isdir(os.path.join(DATA, "saves")) and os.path.isdir(os.path.join(last, "saves")):
                shutil.copytree(os.path.join(last, "saves"), os.path.join(DATA, "saves"))
            if not os.path.isdir(CLONES) and os.path.isdir(os.path.join(last, "clones")):
                shutil.copytree(os.path.join(last, "clones"), CLONES)
            moved = last
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(note), exist_ok=True)
        with open(note, "w", encoding="utf-8") as f:
            f.write(DATA)
    except OSError:
        pass
    return moved


def hook_file(name):
    """The loader's files: release/hook/<name>, or hook/out/<name> in a source checkout."""
    for d in (os.path.join(INSTALL, "hook"), os.path.join(INSTALL, "hook", "out")):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return os.path.join(INSTALL, "hook", name)


HELPER = os.path.join(GAME, "mkdxinput.exe")


def self_cmd(*args):
    """Command line that runs this program again (frozen build or source checkout)."""
    if FROZEN:
        return [sys.executable, *args]
    return [sys.executable, os.path.join(INSTALL, "run.py"), *args]


def child_env(extra=None):
    """Environment for our own sub-processes: they must find the same DATA folder."""
    env = dict(os.environ)
    if FROZEN and not WINDOWS:
        # PyInstaller puts its own libraries (an old libstdc++...) first in LD_LIBRARY_PATH; system
        # programs started from here (wine, gamescope, winetricks) must get the original value back
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)
    env["ARCADEGDX_DATA"] = DATA
    env["ARCADEGDX_INSTALL"] = INSTALL
    if extra:
        env.update(extra)
    return env


def _proton_wine():
    """Folder with a 'wine' to use when none is installed: ARCADEGDX_WINE, or a Proton from Steam
    (GE-Proton in compatibilitytools.d first, then Valve's Proton). The Steam Deck has no system Wine (#11)."""
    import glob
    import shutil
    v = os.environ.get("ARCADEGDX_WINE")
    if v:
        v = os.path.expanduser(v)
        return os.path.dirname(v) if os.path.isfile(v) else v
    if WINDOWS or shutil.which("wine"):
        return None
    home = os.path.expanduser("~")
    roots = [os.path.join(home, p) for p in (".steam/root", ".steam/steam", ".local/share/Steam",
                                             ".var/app/com.valvesoftware.Steam/data/Steam")]
    found = []
    for r in roots:
        found += sorted(glob.glob(os.path.join(r, "compatibilitytools.d", "*", "files", "bin", "wine")), reverse=True)
    for r in roots:
        found += sorted(glob.glob(os.path.join(r, "steamapps", "common", "Proton*", "files", "bin", "wine")), reverse=True)
        found += sorted(glob.glob(os.path.join(r, "steamapps", "common", "Proton*", "dist", "bin", "wine")), reverse=True)
    for w in found:
        if os.access(w, os.X_OK):
            return os.path.dirname(w)
    return None


WINE_BIN = _proton_wine()
if WINE_BIN:
    # every 'wine' / 'wineserver' / 'wineboot' Arcade GDX and winetricks run comes from there
    os.environ["PATH"] = WINE_BIN + os.pathsep + os.environ.get("PATH", "")
    os.environ.setdefault("WINE", os.path.join(WINE_BIN, "wine"))
    os.environ.setdefault("WINESERVER", os.path.join(WINE_BIN, "wineserver"))


def wine_env(extra=None):
    env = child_env()
    env.update({
        "WINEPREFIX": PFX,
        "WINEDEBUG": env.get("WINEDEBUG", "-all"),
        "DXVK_LOG_LEVEL": env.get("DXVK_LOG_LEVEL", "none"),
        # shader caches stay in the data folder, not in ~/.cache
        "DXVK_STATE_CACHE_PATH": os.path.join(CACHE, "dxvk"),
        "MESA_SHADER_CACHE_DIR": os.path.join(CACHE, "mesa"),
        "__GL_SHADER_DISK_CACHE_PATH": os.path.join(CACHE, "nvidia"),
        "XDG_CACHE_HOME": os.path.join(CACHE, "xdg"),
        # no menu entries / file associations in the player's desktop, no Mono/Gecko prompts
        "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=d;mshtml=d",
        # keeps Wine from mapping the player's disks onto F:/G:, which the game uses for its data
        "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
    })
    if extra:
        env.update(extra)
    return env
