"""Native Linux backend: run the main project's static-recomp runtime instead of Wine.

Arcade GDX normally runs the original Windows executable under Wine + DXVK.
The native backend runs the Linux runtime built by the main project instead
(``mariokartdx-linux``): the same lifted guest code compiled as a Linux ELF,
with its own Win32/Direct3D shims and DXVK Native on Vulkan.  Nothing of the
Wine lane is prepared or started in that mode: no Wine prefix, no winetricks,
no ``bngrw.dll``/``mkdxinput.exe`` and no Wine drive mapping.

Settings live in ``mkdxhook.ini`` next to the other launcher settings:

    [General]
    Backend = wine          ; wine (default) | native

    [Native]
    Binary =                ; empty = auto-detect

``ARCADEGDX_BACKEND`` and ``ARCADEGDX_NATIVE_BINARY`` override the two values
for one launch (the tests use them; the UI writes the INI).

Auto-detect order for the runtime binary (first valid ELF executable wins):

  1. ``$ARCADEGDX_NATIVE_BINARY``
  2. ``[Native] Binary``
  3. the release's bundled copy: ``<install>/native/mariokartdx-linux``
     (``<install>/bin`` is accepted too), with its DXVK Native libraries in
     ``<install>/third_party/dxvk-native/lib32|lib64``
  4. a sibling checkout: ``../mkdx-x64-wt/build-check32/mariokartdx-linux``

A configured path is authoritative: if it is missing or not an executable
ELF, the launcher reports why instead of silently starting another build.

Mapped settings (native equivalents are the runtime's ``ES3_*`` variables):

  [Video] CustomResolution     -> ES3_WIDTH/HEIGHT + ES3_OUTPUT_WIDTH/HEIGHT
  [Video] UIAspect             -> ES3_UI_ASPECT (safe -> pillarbox)
  [Video] Borderless 0/1       -> ES3_FULLSCREEN=1 (auto stays windowed)
  [Force] Enabled/Gain         -> ES3_FFB_ENABLE / ES3_FFB_GAIN (0..10000)
  [General] Camera             -> ES3_CAMERA_DEV
  [Camera] Rotation/Mirror     -> ES3_CAM_ROTATION / ES3_CAM_MIRROR
  [Analog] DeadzonePercent     -> ES3_DINPUT_DEADZONE
  [General] PreferWheel        -> ES3_DINPUT_PREFER=wheel
  [Network] IP                 -> ES3_CABINET_NET
  [Options] SkipNotice         -> ES3_SKIP_NOTICE
  [TestMode] record tree       -> ES3_TESTMODE_DIR / ES3_FFB_TESTMODE_DIR

Everything else in ``mkdxhook.ini`` belongs to the Windows loader (bindings,
card reader HTTP server, pause window, promo QR items, narrator, fast boot,
frame limit/vsync, high-res guest patches) and has no native equivalent; the
native runtime has its own input profile, card image and renderer settings.
See docs/native-backend.md.
"""
import configparser
import os
import shutil

from . import paths, resolution

WINE = "wine"
NATIVE = "native"
BACKENDS = (WINE, NATIVE)

BINARY_NAME = "mariokartdx-linux"
# Where a release may carry the runtime, in search order.  The DXVK Native
# libraries that go with it live in <install>/third_party/dxvk-native/<lane>
# (the binary's own RUNPATH is $ORIGIN/../third_party/dxvk-native/<lane>).
BUNDLED_DIRS = ("native", "bin")
DXVK_LANES = {32: "lib32", 64: "lib64"}
ENV_BACKEND = "ARCADEGDX_BACKEND"
ENV_BINARY = "ARCADEGDX_NATIVE_BINARY"

# Inherited variables that describe a Wine process, not a native one.  DXVK_*
# and VK_* are deliberately kept: they are renderer/driver settings and the
# user's Vulkan ICD selection must survive.
WINE_ONLY_ENV = (
    "WINEPREFIX", "WINE", "WINESERVER", "WINELOADER", "WINEDEBUG",
    "WINEDLLOVERRIDES", "WINEDLLPATH", "WINEARCH", "WINEESYNC", "WINEFSYNC",
    "WINE_MONO_CACHE_DIR", "WINE_GECKO_CACHE_DIR", "WINEDATA",
    "PROTON_NO_ESYNC", "PROTON_NO_FSYNC", "PROTON_USE_WINED3D",
    "PROTON_USE_SECCOMP", "PROTON_DUMP_DEBUG_COMMANDS",
)

UI_ASPECT = {"safe": "pillarbox", "pillarbox": "pillarbox",
             "stretch": "stretch", "design": "design"}


class NativeError(Exception):
    """The native runtime cannot be resolved or started."""


# ------------------------------------------------------------------ settings
def _ini(ini_path=None):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(ini_path or paths.INI, encoding="utf-8")
    except configparser.Error:
        pass
    return c


def _get(c, section, key, default=""):
    try:
        if c.has_section(section) and c.has_option(section, key):
            return c.get(section, key).strip()
    except configparser.Error:
        pass
    return default


def _int(c, section, key, default):
    try:
        return int(_get(c, section, key, str(default)), 10)
    except (TypeError, ValueError):
        return default


def _flag(c, section, key, default):
    raw = _get(c, section, key, "")
    if not raw:
        return int(default) == 1
    low = raw.lower()
    if low in ("1", "on", "true", "yes"):
        return True
    if low in ("0", "off", "false", "no"):
        return False
    return int(default) == 1


def read_settings(ini_path=None):
    """{"backend": text, "binary": text} exactly as stored in mkdxhook.ini."""
    c = _ini(ini_path)
    return {"backend": _get(c, "General", "Backend", WINE),
            "binary": _get(c, "Native", "Binary", "")}


def parse_backend(text):
    """(backend, error): unknown values fall back to wine and say why."""
    value = (text or "").strip().lower()
    if value in ("", WINE):
        return WINE, None
    if value == NATIVE:
        return NATIVE, None
    return WINE, f"[General] Backend = {text!r} is not 'wine' or 'native'; using wine"


def backend(ini_path=None):
    env = os.environ.get(ENV_BACKEND)
    text = env if env else read_settings(ini_path)["backend"]
    return parse_backend(text)[0]


def backend_warning(ini_path=None):
    env = os.environ.get(ENV_BACKEND)
    text = env if env else read_settings(ini_path)["backend"]
    return parse_backend(text)[1]


def enabled(ini_path=None):
    """True when this launch should use the native runtime (Linux only)."""
    return not paths.WINDOWS and backend(ini_path) == NATIVE


# ------------------------------------------------------------------ binary
def validate_binary(path):
    """None when path is an executable ELF file, else a short reason."""
    if not path:
        return "no path given"
    p = os.path.expanduser(str(path))
    if not os.path.exists(p):
        return "does not exist"
    if not os.path.isfile(p):
        return "is not a file"
    if not os.access(p, os.X_OK):
        return "is not executable"
    try:
        with open(p, "rb") as f:
            magic = f.read(4)
    except OSError as exc:
        return f"cannot be read ({exc})"
    if magic != b"\x7fELF":
        return "is not an ELF executable"
    return None


def elf_class(path):
    """32 or 64 from the ELF header, or None when it is not an ELF."""
    try:
        with open(path, "rb") as f:
            head = f.read(5)
    except OSError:
        return None
    if len(head) < 5 or head[:4] != b"\x7fELF":
        return None
    return {1: 32, 2: 64}.get(head[4])


def elf_summary(path):
    """"ELF 32-bit LSB executable" style description for the UI, or ""."""
    try:
        with open(path, "rb") as f:
            head = f.read(20)
    except OSError:
        return ""
    if len(head) < 20 or head[:4] != b"\x7fELF":
        return ""
    bits = {1: "32-bit", 2: "64-bit"}.get(head[4], "?")
    endian = {1: "LSB", 2: "MSB"}.get(head[5], "?")
    return f"ELF {bits} {endian} executable"


def bundled_dirs(install=None):
    """The release directories that may carry the runtime, in search order."""
    install = install or paths.INSTALL
    return [os.path.join(install, sub) for sub in BUNDLED_DIRS]


def dxvk_lane(binary):
    """The DXVK Native lane matching the runtime's ELF class ("lib32"/"lib64")."""
    return DXVK_LANES.get(elf_class(binary), "lib32")


def bundled_dxvk_dir(binary, install=None):
    """The release's DXVK Native directory for this runtime, or None."""
    candidate = os.path.join(install or paths.INSTALL, "third_party",
                             "dxvk-native", dxvk_lane(binary))
    return candidate if os.path.isdir(candidate) else None


def binary_candidates(install=None, ini_path=None, env=None):
    """[(origin, path)] in auto-detect order."""
    install = install or paths.INSTALL
    env = os.environ if env is None else env
    out = []
    explicit_env = env.get(ENV_BINARY)
    if explicit_env:
        out.append(("environment", os.path.expanduser(explicit_env.strip())))
    explicit_ini = read_settings(ini_path)["binary"]
    if explicit_ini:
        out.append(("[Native] Binary", os.path.expanduser(explicit_ini)))
    for directory in bundled_dirs(install):
        out.append(("bundled", os.path.join(directory, BINARY_NAME)))
    parent = os.path.dirname(os.path.abspath(install))
    out.append(("sibling checkout",
                os.path.join(parent, "mkdx-x64-wt", "build-check32", BINARY_NAME)))
    return out


def find_binary(install=None, ini_path=None, env=None):
    """(path, origin) of the runtime to run; raises NativeError with the search list."""
    env = os.environ if env is None else env
    candidates = binary_candidates(install, ini_path, env)
    explicit_env = env.get(ENV_BINARY)
    explicit_ini = read_settings(ini_path)["binary"]
    explicit = None
    if explicit_env:
        explicit = ("environment", os.path.expanduser(explicit_env.strip()))
    elif explicit_ini:
        explicit = ("[Native] Binary", os.path.expanduser(explicit_ini))
    if explicit:
        origin, path = explicit
        reason = validate_binary(path)
        if reason:
            raise NativeError(f"native runtime at {path} ({origin}) {reason}. "
                              "Fix [Native] Binary or ARCADEGDX_NATIVE_BINARY.")
        return path, origin
    for origin, path in candidates:
        if validate_binary(path) is None:
            return path, origin
    searched = "\n  ".join(f"{origin}: {path}" for origin, path in candidates)
    raise NativeError(
        "no native Linux runtime found (mariokartdx-linux). Set [Native] Binary "
        "in mkdxhook.ini (or ARCADEGDX_NATIVE_BINARY) to the native build, e.g. "
        "the main project's build-check32/mariokartdx-linux. Searched:\n  " + searched)


# ------------------------------------------------------------------ settings writer
def _set_ini_values(path, values):
    """Set section/key values in place, keeping comments and key order."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    for section, kv in values.items():
        start = None
        for i, line in enumerate(lines):
            if line.strip().lower() == f"[{section.lower()}]":
                start = i
                break
        if start is None:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(f"[{section}]")
            start = len(lines) - 1
        end = len(lines)
        for j in range(start + 1, len(lines)):
            s = lines[j].strip()
            if s.startswith("[") and s.endswith("]"):
                end = j
                break
        for key, val in kv.items():
            found = None
            for j in range(start + 1, end):
                s = lines[j].strip()
                if not s or s[0] in ";#":
                    continue
                if "=" in s and s.split("=", 1)[0].strip().lower() == key.lower():
                    found = j
                    break
            newline = f"{key} = {val}"
            if found is not None:
                lines[found] = newline
            else:
                insert = start + 1
                for j in range(start + 1, end):
                    s = lines[j].strip()
                    if s and s[0] not in ";#":
                        insert = j + 1
                lines.insert(insert, newline)
                end += 1
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


def save_settings(backend=None, binary=None, ini_path=None):
    """Write Backend/Binary to mkdxhook.ini, creating it from the shipped default."""
    ini_path = ini_path or paths.INI
    if not os.path.exists(ini_path):
        os.makedirs(os.path.dirname(ini_path), exist_ok=True)
        src = paths.hook_file("mkdxhook.ini")
        if os.path.exists(src):
            shutil.copy2(src, ini_path)
        else:
            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("; Arcade GDX - loader settings\n")
    values = {}
    if backend is not None:
        values.setdefault("General", {})["Backend"] = str(backend)
    if binary is not None:
        values.setdefault("Native", {})["Binary"] = str(binary)
    if values:
        _set_ini_values(ini_path, values)


# ------------------------------------------------------------------ launch plan
class NativePlan:
    """The native argv/env/cwd plus what the UI should say about it."""

    def __init__(self, argv, env, cwd, binary, origin, warnings):
        self.argv = argv
        self.env = env
        self.cwd = cwd
        self.binary = binary
        self.origin = origin
        self.warnings = warnings

    def __repr__(self):
        return (f"NativePlan(argv={self.argv!r}, cwd={self.cwd!r}, "
                f"binary={self.binary!r}, origin={self.origin!r})")


def _valid_ipv4(text):
    parts = (text or "").strip().split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(p, 10) for p in parts]
    except ValueError:
        return False
    return all(0 <= n <= 255 for n in nums) and all(str(n) == p for n, p in zip(nums, parts))


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def env_overrides(ini=None, testmode_dir=None):
    """The ES3_* variables the fork's settings translate to (no Wine/DXVK keys)."""
    c = ini if ini is not None else _ini()
    out = {}

    width, height = resolution.resolution_size(
        _get(c, "Video", "CustomResolution", resolution.DEFAULT))
    out["ES3_WIDTH"] = str(width)
    out["ES3_HEIGHT"] = str(height)
    # The present extent O must follow R for ultrawide UI aspect and for a
    # window that is actually the configured size (ES3_WIDTH alone only
    # overrides the scene render extent).
    out["ES3_OUTPUT_WIDTH"] = str(width)
    out["ES3_OUTPUT_HEIGHT"] = str(height)
    ui = _get(c, "Video", "UIAspect", "safe").lower()
    out["ES3_UI_ASPECT"] = UI_ASPECT.get(ui, "pillarbox")

    borderless = _get(c, "Video", "Borderless", "auto").lower()
    if borderless in ("0", "1"):
        out["ES3_FULLSCREEN"] = "1"

    if _flag(c, "Force", "Enabled", 1):
        out["ES3_FFB_ENABLE"] = "1"
        gain = _clamp(_int(c, "Force", "Gain", 70), 0, 100)
        out["ES3_FFB_GAIN"] = str(gain * 100)      # percent -> 0..10000 nominal
    else:
        out["ES3_FFB_ENABLE"] = "0"

    if _flag(c, "General", "Camera", 0):
        device = _get(c, "Camera", "Device", "/dev/video0")
        if device:
            out["ES3_CAMERA_DEV"] = device
        rotation = _get(c, "Camera", "Rotation", "0")
        out["ES3_CAM_ROTATION"] = rotation if rotation in ("0", "90", "180", "270") else "0"
        out["ES3_CAM_MIRROR"] = "1" if _flag(c, "Camera", "Mirror", 1) else "0"

    out["ES3_DINPUT_DEADZONE"] = str(
        _clamp(_int(c, "Analog", "DeadzonePercent", 12), 0, 50))
    if _flag(c, "General", "PreferWheel", 1):
        out["ES3_DINPUT_PREFER"] = "wheel"

    ip = _get(c, "Network", "IP", "")
    if _valid_ipv4(ip):
        out["ES3_CABINET_NET"] = ip

    if _flag(c, "Options", "SkipNotice", 0):
        out["ES3_SKIP_NOTICE"] = "1"

    if testmode_dir:
        out["ES3_TESTMODE_DIR"] = testmode_dir
        out["ES3_FFB_TESTMODE_DIR"] = testmode_dir
    return out


def testmode_tree(base, f_dir=None, g_dir=None):
    """A tree the runtime can read the fork's TestMode records from.

    The fork keeps operator records in ``saves/F/TestMode`` and
    ``saves/G/TestMode`` (the Wine F:/G: drives); the native runtime looks in
    ``<tree>/FTestMode`` and ``<tree>/GTestMode``.  Symlink each existing
    directory under ``base`` and return ``base``, or None when neither exists.
    """
    f_dir = f_dir or paths.SAVES_F
    g_dir = g_dir or paths.SAVES_G
    pairs = (("FTestMode", os.path.join(f_dir, "TestMode")),
             ("GTestMode", os.path.join(g_dir, "TestMode")))
    made = None
    for name, target in pairs:
        if not os.path.isdir(target):
            continue
        os.makedirs(base, exist_ok=True)
        link = os.path.join(base, name)
        if os.path.islink(link) and os.readlink(link) == target:
            made = base
            continue
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(target, link)
        made = base
    return made


def launch_plan(ini_path=None, game_dir=None, binary=None, base_env=None,
                testmode_dir=None):
    """Build (argv, env, cwd) for a native launch; raises NativeError."""
    env = dict(paths.child_env() if base_env is None else base_env)
    for key in WINE_ONLY_ENV:
        env.pop(key, None)
    # DXVK Native in this build presents through SDL3, the same SDL the
    # runtime's window uses; without it CreateDXGIFactory fails with
    # 0x80004005.  This is the WSI selection, not a Wine setting, and an
    # explicit value from the operator still wins.
    env.setdefault("DXVK_WSI_DRIVER", "SDL3")
    if binary:
        reason = validate_binary(binary)
        if reason:
            raise NativeError(f"native runtime at {binary} {reason}")
        origin = "argument"
        path = binary
    else:
        path, origin = find_binary(ini_path=ini_path, env=env)
    if origin == "bundled":
        # The bundled runtime's RUNPATH already points at
        # $ORIGIN/../third_party/dxvk-native/<lane>; LD_LIBRARY_PATH keeps the
        # matching libraries reachable if the release is moved or unpacked.
        dxvk = bundled_dxvk_dir(path)
        if dxvk:
            old = env.get("LD_LIBRARY_PATH")
            env["LD_LIBRARY_PATH"] = dxvk + (os.pathsep + old if old else "")
    game_dir = game_dir or paths.GAME
    exe = os.path.join(game_dir, paths.GAME_EXE)
    if not os.path.isfile(exe):
        raise NativeError(f"{exe} is missing: build the game folder first "
                          "(Arcade GDX -> Build).")

    warnings = []
    warning = backend_warning(ini_path)
    if warning:
        warnings.append(warning)
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY") and \
            not env.get("SDL_VIDEODRIVER"):
        warnings.append("no DISPLAY/WAYLAND_DISPLAY: the game window needs a "
                        "desktop session (or SDL_VIDEODRIVER=dummy for a headless run)")
    for key, value in env_overrides(_ini(ini_path), testmode_dir).items():
        # The environment is the operator's explicit override: never replace it.
        env.setdefault(key, value)

    return NativePlan([path, exe], env, game_dir, path, origin, warnings)
