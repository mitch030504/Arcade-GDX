"""Build step: turns the player's own copy of the game into a ready-to-play game folder in DATA.

Nothing of the player's copy is changed. The built folder (DATA/game) holds links to the player's
files, real copies of the few files that get patched (the English translation writes into them), and
the Arcade GDX loader. On Linux it also creates a Wine prefix for the game in DATA/pfx.

Prints `progress <0..1> <text>` lines, the format RecompLauncher shows under its setup step.
"""
import configparser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

from . import paths, plat

# Change when the build makes something different (bumps make every player build again)
BUILD_VERSION = 2   # 2: the game folder is a clone of the player's copy, no longer links to it
PREFIX_VERSION = 1
WINETRICKS_VERBS = ["d3dx9_43", "d3dx10_43", "d3dcompiler_43", "vcrun2010", "dxvk"]
MOD_URL = "https://codeload.github.com/Harmmmm/MKDX-English-Mod/zip/refs/heads/master"
NEVER_LINK = {"bngrw.dll", "mkdxhook.ini", "mkdxinput.exe"}
SKIP_EXT = (".log",)


class Fail(Exception):
    pass


class WrongInput(Exception):
    pass


def progress(frac, text):
    print(f"progress {max(0.0, min(1.0, frac)):.2f} {text}", flush=True)


def say(text):
    print(text, flush=True)


# ------------------------------------------------------------------ the player's copy
def find_exe(folder):
    """MK_AGP3_FINAL.exe in the folder (any letter case), or in a single sub-folder of it."""
    def look(d):
        try:
            for n in os.listdir(d):
                if n.lower() == paths.GAME_EXE.lower() and os.path.isfile(os.path.join(d, n)):
                    return os.path.join(d, n)
        except OSError:
            pass
        return None
    hit = look(folder)
    if hit:
        return hit
    try:
        subs = [os.path.join(folder, n) for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n))]
    except OSError:
        subs = []
    for s in subs:
        hit = look(s)
        if hit:
            return hit
    return None


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def broken_data(folder):
    """The game's .pac archives whose header is damaged (a bad or unfinished copy). The game divides by
    the header's alignment while loading, so such a file crashes it on the first loading screen."""
    bad = []
    for root, dirs, names in os.walk(os.path.join(folder, "Data")):
        for n in names:
            if n.lower().endswith(".pac"):
                bad += broken_data_one(folder, os.path.relpath(os.path.join(root, n), folder))
    return sorted(bad)


def broken_data_one(folder, rel):
    """[rel] if that one .pac of folder is damaged, else []."""
    p = os.path.join(folder, rel)
    try:
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            h = f.read(20)
    except OSError:
        return [rel]
    if len(h) < 20:
        return [rel]
    count, align = int.from_bytes(h[4:8], "little"), int.from_bytes(h[12:16], "little")
    if h[:4] != b"pack" or not align or align & (align - 1) or align > 0x10000 or size < 20 + 16 * count:
        return [rel]
    return []


def check_source(source):
    if not source or not os.path.isdir(source):
        raise WrongInput("That folder doesn't exist. Pick the folder of your Mario Kart Arcade GP DX dump.")
    exe = find_exe(source)
    if not exe:
        raise WrongInput(f"No {paths.GAME_EXE} in that folder. Pick the folder of your "
                         "Mario Kart Arcade GP DX 1.18 dump (the one with Data\\ and MK_AGP3_FINAL.exe).")
    real = os.path.realpath(os.path.dirname(exe))
    if real == os.path.realpath(paths.GAME) or real.startswith(os.path.realpath(paths.DATA) + os.sep):
        raise WrongInput("That is Arcade GDX's own built folder. Pick your original copy of the game.")
    if md5(exe) != paths.GAME_MD5:
        raise WrongInput("This MK_AGP3_FINAL.exe is not version 1.18.16 (JPN, 2018-12-18), the only one "
                         "Arcade GDX supports. Use an unmodified 1.18.16 dump.")
    bad = broken_data(os.path.dirname(exe))
    if bad:
        raise WrongInput(f"{len(bad)} game file(s) in your copy are damaged (incomplete download or copy), and "
                         f"the game would crash on its first loading screen: " + ", ".join(bad[:5]) +
                         (" ..." if len(bad) > 5 else "") + ". Get those files again from your dump.")
    return os.path.dirname(exe)


# ------------------------------------------------------------------ settings and build mark
def read_settings():
    c = configparser.ConfigParser(interpolation=None)
    c.read(paths.SETTINGS, encoding="utf-8")
    return c


def save_settings(**kw):
    c = read_settings()
    if not c.has_section("Arcade GDX"):
        c.add_section("Arcade GDX")
    for k, v in kw.items():
        c.set("Arcade GDX", k, str(v))
    os.makedirs(paths.DATA, exist_ok=True)
    with open(paths.SETTINGS, "w", encoding="utf-8") as f:
        c.write(f)


def setting(key, default=""):
    return read_settings().get("Arcade GDX", key, fallback=default)


def read_mark():
    try:
        with open(paths.BUILD_MARK, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def is_built():
    from . import native
    m = read_mark()
    return m.get("build") == BUILD_VERSION and os.path.exists(os.path.join(paths.GAME, paths.GAME_EXE)) \
        and (paths.WINDOWS or native.enabled() or prefix_ready())


# ------------------------------------------------------------------ English translation (fan mod)
def english_applied():
    return os.path.exists(os.path.join(paths.BACKUP, "manifest.json"))


def fetch_mod(lo, hi):
    """Downloads the MKDX-English-Mod (Harmmmm) files once, into DATA/cache."""
    if os.path.exists(os.path.join(paths.MOD, "files.csv")):
        return True
    os.makedirs(paths.CACHE, exist_ok=True)
    part = os.path.join(paths.CACHE, "english-mod.zip.part")
    progress(lo, "Downloading the English translation (MKDX-English-Mod)")
    try:
        req = urllib.request.Request(MOD_URL, headers={"User-Agent": "ArcadeGDX/" + paths.VERSION})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                got += len(b)
                if got - last >= 25 << 20:
                    last = got
                    frac = got / total if total else min(0.95, got / (650 << 20))
                    progress(lo + (hi - lo) * 0.8 * frac, f"Downloading the English translation ({got >> 20} MB)")
        progress(lo + (hi - lo) * 0.85, "Unpacking the English translation")
        dst = os.path.dirname(paths.MOD)
        tmp = dst + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(part) as z:
            for info in z.infolist():
                name = info.filename
                i = name.find("/files-1.18/")
                if i < 0 or name.endswith("/") or ".." in name:
                    continue
                out = os.path.join(tmp, "files-1.18", *name[i + len("/files-1.18/"):].split("/"))
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with z.open(info) as s, open(out, "wb") as d:
                    shutil.copyfileobj(s, d, 1 << 20)
        if not os.path.exists(os.path.join(tmp, "files-1.18", "files.csv")):
            raise Fail("the download has no files-1.18/files.csv")
        shutil.rmtree(dst, ignore_errors=True)
        os.replace(tmp, dst)
        os.remove(part)
        return True
    except Exception as e:
        say(f"Couldn't get the English translation ({e}). The game stays in Japanese; "
            "build again later to add it.")
        try:
            os.remove(part)
        except OSError:
            pass
        return False


def set_language(lang):
    """Applies or removes the translation in the built game. Returns the language it ended up in."""
    from . import english
    args = type("A", (), {})()
    args.game, args.backup, args.mod = paths.GAME, paths.BACKUP, paths.MOD
    if lang == "en" and not english_applied():
        if not os.path.exists(os.path.join(paths.MOD, "files.csv")):
            return "ja"
        english.apply(args)
    elif lang != "en" and english_applied():
        english.revert(args)
    return "en" if english_applied() else "ja"


# ------------------------------------------------------------------ the built game folder
FICLONE = 0x40049409


def clone_file(src, dst):
    """A copy of the player's file that costs no extra space where the disk can share it.

    1. a reflink (btrfs, XFS, bcachefs on Linux): an independent copy-on-write file;
    2. a hard link (same disk): the same file under a second name;
    3. a plain copy.
    The game keeps playing if the player later deletes or moves their copy."""
    if not paths.WINDOWS:
        try:
            import fcntl
            with open(src, "rb") as fs, open(dst, "wb") as fd:
                fcntl.ioctl(fd.fileno(), FICLONE, fs.fileno())
            shutil.copystat(src, dst)
            return "reflink"
        except (OSError, ImportError):
            try:
                os.remove(dst)
            except OSError:
                pass
    try:
        os.link(src, dst)
        return "link"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def assemble(source, copy_set, lo, hi):
    """DATA/game = the player's game, cloned file by file; the files we patch are real copies."""
    files = []
    for root, dirs, names in os.walk(source):
        dirs[:] = [d for d in dirs if d != "recompdata"]
        for n in names:
            files.append(os.path.relpath(os.path.join(root, n), source))
    total = len(files) or 1
    os.makedirs(paths.GAME, exist_ok=True)
    kinds = {}
    for i, rel in enumerate(files):
        low = rel.replace("\\", "/").lower()
        base = os.path.basename(low)
        if base in NEVER_LINK or base.endswith(SKIP_EXT) or base == ".arcadegdx-build" or \
                base == "bngrw_original.dll":
            continue
        src = os.path.join(source, rel)
        dst = os.path.join(paths.GAME, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.islink(dst):                  # builds before 1.0.2 linked to the player's copy
            os.remove(dst)
        if low in copy_set:
            if not os.path.exists(dst) or os.stat(dst).st_nlink > 1:
                if os.path.lexists(dst):
                    os.remove(dst)
                shutil.copy2(src, dst)
                kinds["copy"] = kinds.get("copy", 0) + 1
        elif not os.path.exists(dst):
            k = clone_file(src, dst)
            kinds[k] = kinds.get(k, 0) + 1
        if i % 250 == 0:
            progress(lo + (hi - lo) * i / total, f"Building the game folder ({i}/{total} files)")
    if kinds.get("copy", 0) > len(copy_set) + 50:
        say("Your copy is on another disk (or one that can't share files), so the game was copied whole.")
    progress(hi, f"Built the game folder ({total} files)")


def refresh_patched(source, copy_set):
    """A build that stopped halfway through the translation: put the original files back first."""
    if english_applied() or not os.path.isdir(paths.BACKUP):
        return
    say("The last build stopped while translating: starting the translated files over.")
    if source:
        for root, dirs, names in os.walk(source):
            for n in names:
                rel = os.path.relpath(os.path.join(root, n), source)
                if rel.replace("\\", "/").lower() in copy_set:
                    dst = os.path.join(paths.GAME, rel)
                    if os.path.lexists(dst):
                        os.remove(dst)
    shutil.rmtree(paths.BACKUP, ignore_errors=True)


def same_file(a, b):
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read() == fb.read()


def install_loader(with_hook=True):
    """Install the loader files (Wine lane) and always keep mkdxhook.ini current.

    The native backend runs the Linux runtime, which does not load
    ``bngrw.dll``/``mkdxinput.exe``; it still reads the same settings file, so
    the INI merge below runs in both backends."""
    hook_files = ("bngrw.dll", "mkdxinput.exe") if with_hook else ()
    for n in hook_files:
        src = paths.hook_file(n)
        if not os.path.exists(src):
            raise Fail(f"The release is missing hook/{n}. Download Arcade GDX again.")
        dst = os.path.join(paths.GAME, n)
        if not os.path.islink(dst) and os.path.isfile(dst) and same_file(src, dst):
            continue                    # already this version: nothing to replace (#14)
        try:
            if os.path.lexists(dst):
                try:
                    os.remove(dst)
                except PermissionError:
                    # Windows keeps a running or scanned file locked, but lets it be renamed
                    old = dst + ".old"
                    if os.path.lexists(old):
                        os.remove(old)
                    os.replace(dst, old)
            shutil.copy2(src, dst)
        except PermissionError:
            raise Fail(f"Could not replace {n} in the game folder: the file is in use. Close the game (and "
                       f"mkdxinput.exe in Task Manager) and try again. If it keeps happening, your antivirus may be "
                       f"locking the file: add the Arcade GDX folder to its exclusions.")
    if with_hook:
        for n in ("bngrw.dll.old", "mkdxinput.exe.old"):
            try:
                os.remove(os.path.join(paths.GAME, n))
            except OSError:
                pass
    default = paths.hook_file("mkdxhook.ini")
    if not os.path.exists(paths.INI):
        shutil.copy2(default, paths.INI)
        return
    # keep the player's settings; add keys that a newer release brings
    d = configparser.ConfigParser(interpolation=None, strict=False); d.optionxform = str
    u = configparser.ConfigParser(interpolation=None, strict=False); u.optionxform = str
    d.read(default, encoding="utf-8")
    try:
        u.read(paths.INI, encoding="utf-8")
    except configparser.Error:
        shutil.copy2(default, paths.INI)
        return
    changed = False
    # 1.0.10: E / X became the Mario button (JVS 1.1); they used to be "Button2"
    if u.has_section("Bindings") and not u.has_option("Bindings", "Mario") and \
            u.get("Bindings", "Button2", fallback="").replace(" ", "").upper() == "KEY:E,PAD:X":
        u.set("Bindings", "Mario", "KEY:E, PAD:X"); u.set("Bindings", "Button2", ""); changed = True
    for s in d.sections():
        if not u.has_section(s):
            u.add_section(s); changed = True
        for k, v in d.items(s):
            if not u.has_option(s, k):
                u.set(s, k, v); changed = True
    if changed:
        with open(paths.INI, "w", encoding="utf-8") as f:
            f.write("; Arcade GDX — loader settings\n")
            u.write(f)


# ------------------------------------------------------------------ Wine prefix (Linux)
def prefix_ready():
    try:
        with open(os.path.join(paths.PFX, ".arcadegdx-prefix")) as f:
            return int(f.read().strip() or 0) == PREFIX_VERSION
    except (OSError, ValueError):
        return False


def stream(cmd, env, lo, hi, label):
    """Runs a long command, passing on its output and a progress line now and then."""
    say("$ " + " ".join(cmd))
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", cwd=paths.DATA)
    n, t0 = 0, time.time()
    noise = re.compile(r"^\s*\d+K[ .]|pci id for fd|MESA-EGL|failed to create dri2|^\s*$")
    for line in p.stdout:
        line = line.rstrip()
        if not noise.search(line):
            say("  " + line[:300])
        n += 1
        if n % 20 == 0:
            progress(lo + (hi - lo) * min(0.95, (time.time() - t0) / 600), label)
    return p.wait()


def winetricks_cmd():
    w = shutil.which("winetricks")
    if w:
        return [w]
    bundled = os.path.join(paths.INSTALL, "third_party", "winetricks")
    if os.path.exists(bundled):
        return ["sh", bundled]
    return None


def setup_prefix(lo, hi):
    if prefix_ready():
        progress(hi, "Wine prefix is ready")
        return
    missing = [t for t in ("wine", "wineserver") if not shutil.which(t)]
    if missing:
        raise Fail("Wine is not installed. Install it (Arch/CachyOS: sudo pacman -S wine · "
                   "Ubuntu/Debian: sudo apt install wine · Fedora: sudo dnf install wine), or install GE-Proton / Proton "
                   "from Steam (it is used when no Wine is installed), or set ARCADEGDX_WINE to a wine binary. "
                   "Then build again.")
    wt = winetricks_cmd()
    if not wt:
        raise Fail("winetricks is missing. Install it (sudo pacman -S winetricks / sudo apt install winetricks).")
    if not shutil.which("cabextract"):
        raise Fail("cabextract is missing (winetricks needs it for DirectX). Install it "
                   "(sudo pacman -S cabextract / sudo apt install cabextract / sudo dnf install cabextract).")
    env = paths.wine_env({"XDG_CACHE_HOME": os.path.join(paths.CACHE, "xdg"), "W_OPT_UNATTENDED": "1"})
    os.makedirs(paths.PFX, exist_ok=True)
    progress(lo, "Creating the Wine prefix")
    if stream(["wineboot", "-i"], env, lo, lo + (hi - lo) * 0.2, "Creating the Wine prefix") != 0:
        raise Fail("wineboot failed: Wine couldn't create the prefix.")
    plat.run_quiet(["wineserver", "-w"], env=env)
    progress(lo + (hi - lo) * 0.2, "Installing DirectX 9, VC++ 2010 and DXVK in the prefix (winetricks)")
    rc = stream(wt + ["-q", *WINETRICKS_VERBS], env, lo + (hi - lo) * 0.2, hi,
                "Installing DirectX 9, VC++ 2010 and DXVK (winetricks)")
    plat.run_quiet(["wineserver", "-w"], env=env)
    if rc != 0:
        raise Fail("winetricks failed (see the lines above). Check your internet connection and build again.")
    with open(os.path.join(paths.PFX, ".arcadegdx-prefix"), "w") as f:
        f.write(str(PREFIX_VERSION))
    progress(hi, "Wine prefix is ready")


VC2010 = "Visual C++ 2010 Redistributable x86 (vcredist_x86.exe): https://www.microsoft.com/download/details.aspx?id=26999"
DX2010 = "DirectX End-User Runtime (June 2010): https://www.microsoft.com/download/details.aspx?id=8109"
MEDIA = "Media Feature Pack (Windows N editions: Settings > Apps > Optional features > Media Feature Pack)"
# DLLs the game's exe imports that a fresh Windows doesn't have. The exe is 32-bit, so they must be the
# 32-bit ones (SysWOW64 on 64-bit Windows): the x64 Visual C++ package alone doesn't help (#15).
WINDOWS_RUNTIMES = [("msvcr100.dll", VC2010), ("d3dx9_43.dll", DX2010), ("d3dx10_43.dll", DX2010),
                    ("mfplat.dll", MEDIA), ("mfreadwrite.dll", MEDIA), ("mf.dll", MEDIA)]


def missing_windows_runtimes():
    """[(dll, package)] the game needs and Windows doesn't have."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    wow = os.path.join(root, "SysWOW64")
    sysdir = wow if os.path.isdir(wow) else os.path.join(root, "System32")
    return [(dll, what) for dll, what in WINDOWS_RUNTIMES
            if not os.path.exists(os.path.join(sysdir, dll)) and not os.path.exists(os.path.join(paths.GAME, dll))]


def runtimes_message(missing):
    packs = []
    for _, what in missing:
        if what not in packs:
            packs.append(what)
    return ("The game can't start: Windows is missing " + ", ".join(d for d, _ in missing) + ".\n\nInstall:\n- "
            + "\n- ".join(packs) + "\n\nThen press Play again.")


def check_windows_runtimes():
    missing = missing_windows_runtimes()
    if missing:
        say("Warning: " + runtimes_message(missing).replace("\n", " "))


# ------------------------------------------------------------------ the whole step
def prepare(source, lang="en", force=False, accept_runtimes=False):
    """source None: build again from the game Arcade GDX already keeps (RecompLauncher's keeps_copy)."""
    from . import native
    native_mode = native.enabled()
    in_place = not source
    if in_place:
        if not os.path.exists(os.path.join(paths.GAME, paths.GAME_EXE)):
            raise WrongInput("Arcade GDX hasn't kept a game yet. Pick your Mario Kart Arcade GP DX folder.")
        if md5(os.path.join(paths.GAME, paths.GAME_EXE)) != paths.GAME_MD5:
            raise WrongInput("The game Arcade GDX keeps isn't 1.18.16 anymore. Pick your copy again.")
    else:
        source = check_source(source)
    mark = read_mark()
    if not force and mark.get("build") == BUILD_VERSION and (in_place or mark.get("source") == source) \
            and mark.get("lang") == lang and is_built():
        install_loader(with_hook=not native_mode)  # a new release may bring a new loader
        progress(1, "Already built")
        return 0
    if not paths.WINDOWS and not native_mode and not prefix_ready() and not accept_runtimes:
        raise Fail("The build installs Microsoft's DirectX 9 and Visual C++ 2010 runtimes in the game's own "
                   "Wine prefix, under Microsoft's license. Accept it to go on "
                   "(--accept-microsoft-runtimes, or the tick on the setup screen).")
    if os.path.exists(paths.BUILD_MARK):
        os.remove(paths.BUILD_MARK)
    if not in_place:
        save_settings(source=source, lang=lang)
        progress(0.02, f"Found Mario Kart Arcade GP DX 1.18.16 in {source}")
    else:
        progress(0.02, "Building again from the game Arcade GDX keeps")

    have_mod = fetch_mod(0.03, 0.30) if lang == "en" else os.path.exists(os.path.join(paths.MOD, "files.csv"))
    copy_set = set()
    if have_mod:
        from . import english
        copy_set = {t.replace("\\", "/").lower() for t in english.targets(paths.MOD)}
    refresh_patched(None if in_place else source, copy_set)
    if not in_place:
        assemble(source, copy_set, 0.30, 0.45)
    src = source or mark.get("source") or setting("source")
    bad = broken_data(paths.GAME)
    for rel in bad:                              # a damaged file in the built folder: copy it again
        orig = os.path.join(src, rel) if src else None
        if orig and os.path.isfile(orig) and rel not in broken_data_one(src, rel):
            dst = os.path.join(paths.GAME, rel)
            if os.path.lexists(dst):
                os.remove(dst)
            shutil.copy2(orig, dst)
    bad = broken_data(paths.GAME)
    if bad:
        raise Fail(f"{len(bad)} game file(s) are damaged (incomplete download or copy), and the game would crash "
                   f"on its first loading screen: " + ", ".join(bad[:5]) + (" ..." if len(bad) > 5 else "") +
                   ". Get those files again from your dump and build again.")
    progress(0.46, "Installing the Arcade GDX settings" if native_mode
             else "Installing the Arcade GDX loader")
    install_loader(with_hook=not native_mode)

    if paths.WINDOWS:
        check_windows_runtimes()
    elif not native_mode:
        setup_prefix(0.47, 0.88)

    progress(0.89, "Applying the English translation" if lang == "en" else "Setting the game to Japanese")
    got = set_language(lang)
    if lang == "en" and got != "en":
        say("The game is in Japanese: the English translation couldn't be downloaded.")

    for d in (paths.CARDS, paths.SAVES_F, paths.SAVES_G):
        os.makedirs(d, exist_ok=True)
    with open(paths.BUILD_MARK, "w", encoding="utf-8") as f:
        json.dump({"build": BUILD_VERSION, "source": mark.get("source") if in_place else source, "lang": lang,
                   "version": paths.VERSION, "time": int(time.time())}, f)
    progress(1, "Ready to play")
    return 0


def run(source, lang="en", force=False, accept_runtimes=False):
    """Command-line entry: exit codes and messages for RecompLauncher's setup step."""
    try:
        return prepare(source, lang, force, accept_runtimes)
    except WrongInput as e:
        print(f"wrong-input game {e}", flush=True)
        print(str(e), flush=True)
        return 2
    except Fail as e:
        print(str(e), flush=True)
        return 1
    except Exception as e:
        import traceback
        traceback.print_exc(file=sys.stdout)
        print(f"The build stopped: {e}", flush=True)
        return 1
