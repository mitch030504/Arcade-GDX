"""Controller input for the Arcade GDX windows that open over the game (card picker, pause).

No extra libraries: SDL3 through ctypes when it is installed (the Steam Controller's
paddles, touchpad and misc buttons only exist there, over hidraw), evdev devices on
Linux otherwise (the same /dev/input files SDL reads), XInput and plain joysticks
(winmm: PlayStation controllers, wheels) on Windows. Wheels and joysticks that aren't
gamepads navigate with their D-pad (hat) and face buttons; their axes are left alone, a
wheel's pedals rest at one end.
poll() returns edges: "up", "down", "left", "right", "ok" (A / Cross, on release), "back" (B / Circle,
on release), "start", "lb" and "rb" (on release). Acting on release keeps the press from reaching the game when
it resumes.
"""
import errno
import os
import struct
import time

from .gamepad_sdl3 import SDL3Pads

WINDOWS = os.name == "nt"
RESCAN = 1.0                    # seconds between /dev/input rescans (hotplug)


class _Edges:
    def __init__(self):
        self.prev = set()
        self.ignore = set()      # held when the window opened: their release doesn't count

    def update(self, held):
        out = [n for n in ("up", "down", "left", "right") if n in held and n not in self.prev]
        out += [n for n in ("ok", "back", "start", "lb", "rb") if n in self.prev and n not in held and n not in self.ignore]
        self.ignore &= held
        self.prev = set(held)
        return out


# ---------------------------------------------------------------- Linux (evdev)
EV_KEY, EV_ABS = 1, 3
BTN_SOUTH, BTN_EAST, BTN_NORTH, BTN_WEST = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_SELECT, BTN_START = 0x136, 0x137, 0x13A, 0x13B
BTN_MODE, BTN_THUMBL, BTN_THUMBR = 0x13C, 0x13D, 0x13E
BTN_TRIGGER = 0x120              # first button of joysticks and wheels (BTN_JOYSTICK range)
BTN_THUMB, BTN_THUMB2, BTN_TOP, BTN_TOP2, BTN_PINKIE = 0x121, 0x122, 0x123, 0x124, 0x125
BTN_BASE, BTN_BASE2, BTN_BASE3, BTN_BASE4 = 0x126, 0x127, 0x128, 0x129
BTN_GEAR_DOWN, BTN_GEAR_UP = 0x150, 0x151
SONY, LOGITECH = 0x054C, 0x046D


def joystick_buttons(vendor):
    """Button numbers (0-based, in the joystick's own order) for ok / back / start / lb / rb on a joystick
    or wheel that isn't an Xbox-style pad. PlayStation: Cross, Circle, Options, L1, R1. Logitech wheels
    (G29/G923: Cross, Circle, Options, left and right paddles; G920: A, X, Menu)."""
    if vendor == SONY:
        return {1: "ok", 2: "back", 9: "start", 4: "lb", 5: "rb"}
    if vendor == LOGITECH:
        return {0: "ok", 2: "back", 9: "start", 5: "lb", 4: "rb"}
    return {0: "ok", 1: "back", 9: "start", 4: "lb", 5: "rb"}


def evdev_joystick_buttons(vendor):
    """Menu actions for a Linux joystick/wheel, keyed by evdev BTN_* code, not by index.

    evdev does not number a wheel's buttons in winmm order: the first block is
    BTN_TRIGGER.., paddle shifters are BTN_GEAR_DOWN/UP, and many wheels also report
    BTN_START/BTN_SELECT. The winmm intent is kept where the layout is known:
    PlayStation (Cross, Circle, Options, L1, R1) and Logitech wheels (Cross, Circle,
    Options, left and right paddles)."""
    buttons = {BTN_TRIGGER: "ok", BTN_THUMB: "back", BTN_BASE4: "start",
               BTN_TOP2: "lb", BTN_PINKIE: "rb",
               BTN_START: "start", BTN_SELECT: "back", BTN_MODE: "start",
               BTN_GEAR_DOWN: "lb", BTN_GEAR_UP: "rb"}
    if vendor == SONY:
        buttons.update({BTN_SOUTH: "ok", BTN_EAST: "back", BTN_START: "start",
                        BTN_TL: "lb", BTN_TR: "rb"})
    elif vendor == LOGITECH:
        buttons.update({BTN_THUMB2: "back", BTN_TOP2: "rb", BTN_PINKIE: "lb"})
    return buttons


BTN_DPAD = {0x220: "up", 0x221: "down", 0x222: "left", 0x223: "right"}
PAD_BUTTONS = {BTN_SOUTH: "ok", BTN_EAST: "back", BTN_WEST: "ok", BTN_NORTH: "back",
               BTN_START: "start", BTN_SELECT: "back", BTN_MODE: "start",
               BTN_TL: "lb", BTN_TR: "rb", BTN_THUMBL: "lb", BTN_THUMBR: "rb"}
PAD_BUTTONS.update(BTN_DPAD)
ABS_X, ABS_Y, ABS_HAT0X, ABS_HAT0Y = 0x00, 0x01, 0x10, 0x11
EVENT = struct.Struct("llHHi")


def _ioc(direction, nr, size):
    return (direction << 30) | (size << 16) | (ord("E") << 8) | nr


def apply_events(data, ranges, joy, state):
    """Fold raw evdev event bytes into state (name -> held). Pure, so tests can feed it."""
    for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
        _, _, typ, code, val = EVENT.unpack_from(data, off)
        if typ == EV_KEY:
            name = joy.get(code) if joy is not None else PAD_BUTTONS.get(code)
            if name:
                state[name] = val != 0
        elif typ == EV_ABS:
            if code == ABS_HAT0Y:
                state["up"], state["down"] = val < 0, val > 0
            elif code == ABS_HAT0X:
                state["left"], state["right"] = val < 0, val > 0
            elif code in ranges:
                lo, hi = ranges[code]
                x = (val - lo) / (hi - lo) * 2 - 1
                a, b = ("up", "down") if code == ABS_Y else ("left", "right")
                state[a + "_s"], state[b + "_s"] = x < -0.6, x > 0.6


class _LinuxPads:
    """evdev backend: rescans /dev/input for hotplug and drops dead descriptors.

    The rescan is throttled (RESCAN seconds, or rescan_interval) so the 30 ms UI
    timer can call held() freely. Devices are deduplicated by evdev identity
    (bus/vendor/product/version plus uniq/phys), so a uinput pad recreated by Steam
    Input does not appear twice; a vanished or recycled /dev/input node is closed on
    the next scan. input_dir/opener/probe are seams for the host tests."""

    def __init__(self, input_dir=None, rescan_interval=None, clock=None, opener=None):
        import fcntl
        self.fcntl = fcntl
        self.input_dir = input_dir or os.environ.get("ARCADEGDX_INPUT_DIR", "/dev/input")
        self.rescan_interval = RESCAN if rescan_interval is None else rescan_interval
        self.clock = clock or time.monotonic
        self.opener = opener or (lambda path: os.open(
            path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)))
        self.devs = []                   # (fd, abs ranges, joy button map or None)
        self.state = {}                  # fd -> name -> held
        self.ids = {}                    # fd -> dedupe identity
        self.paths = {}                  # fd -> (path, st_rdev, st_ino)
        self.last_scan = None
        self.scan()

    # -- device discovery ------------------------------------------------------
    def scan(self):
        self.last_scan = self.clock()
        self._drop_dead_paths()
        try:
            names = sorted(n for n in os.listdir(self.input_dir) if n.startswith("event"))
        except OSError:
            names = []
        open_paths = {p for p, _, _ in self.paths.values()}
        for n in names:
            path = os.path.join(self.input_dir, n)
            if path in open_paths:
                continue
            try:
                fd = self.opener(path)
            except OSError:
                continue
            try:
                st = os.stat(path)
                info = self._probe(fd, path)
            except OSError:
                self._close_fd(fd)
                continue
            if not info:
                self._close_fd(fd)
                continue
            key = info["identity"]
            if key in self.ids.values():
                self._close_fd(fd)        # same device seen through another node
                continue
            self.devs.append((fd, info["ranges"], info["joy"]))
            self.ids[fd] = key
            self.paths[fd] = (path, st.st_rdev, st.st_ino)
            open_paths.add(path)

    def _drop_dead_paths(self):
        for fd, (path, rdev, ino) in list(self.paths.items()):
            try:
                st = os.stat(path)
                alive = st.st_rdev == rdev and st.st_ino == ino
            except OSError:
                alive = False
            if not alive:
                self._close_fd(fd)

    def _probe(self, fd, path):
        kind = self._kind(fd)
        if kind == "pad":
            return {"kind": kind, "ranges": self._abs_ranges(fd), "joy": None,
                    "identity": self._identity(fd, path)}
        if kind == "joy":
            # wheels and joysticks: buttons from BTN_TRIGGER on, the hat for directions
            return {"kind": kind, "ranges": {}, "joy": evdev_joystick_buttons(self._vendor(fd)),
                    "identity": self._identity(fd, path)}
        return None

    def _kind(self, fd):
        buf = bytearray(96)
        try:
            self.fcntl.ioctl(fd, _ioc(2, 0x20 + EV_KEY, len(buf)), buf)
        except OSError:
            return None
        if buf[BTN_SOUTH // 8] & (1 << (BTN_SOUTH % 8)):
            return "pad"
        if buf[BTN_TRIGGER // 8] & (1 << (BTN_TRIGGER % 8)):
            return "joy"
        return None

    def _vendor(self, fd):
        info = bytearray(8)
        try:
            self.fcntl.ioctl(fd, _ioc(2, 0x02, 8), info)
            return struct.unpack_from("HHHH", info)[1]
        except OSError:
            return 0

    def _identity(self, fd, path):
        info = bytearray(8)
        try:
            self.fcntl.ioctl(fd, _ioc(2, 0x02, 8), info)
            bustype, vendor, product, version = struct.unpack("HHHH", info)
        except OSError:
            bustype = vendor = product = version = 0
        uniq = self._string(fd, 0x08)
        phys = self._string(fd, 0x07)
        name = self._string(fd, 0x06)
        if uniq or phys or name:
            # Two nodes of the same device share this. The name matters for uinput
            # pads (Steam Input), whose uniq/phys are often empty; a real pad's phys
            # differs by USB/Bluetooth port, so two identical controllers stay apart.
            return (bustype, vendor, product, version, uniq, phys, name)
        # No stable identity from the driver: the node path is the only way to tell
        # two identical pads apart. A recreated node is handled by path cleanup.
        return (bustype, vendor, product, version, path)

    def _string(self, fd, nr, size=64):
        buf = bytearray(size)
        try:
            self.fcntl.ioctl(fd, _ioc(2, nr, size), buf)
        except OSError:
            return ""
        return bytes(buf).split(b"\0", 1)[0].decode(errors="replace")

    def _abs_ranges(self, fd):
        ranges = {}
        for code in (ABS_X, ABS_Y):
            info = bytearray(24)
            try:
                self.fcntl.ioctl(fd, _ioc(2, 0x40 + code, 24), info)
                _, lo, hi = struct.unpack_from("iii", info)
                if hi > lo:
                    ranges[code] = (lo, hi)
            except OSError:
                pass
        return ranges

    # -- state -----------------------------------------------------------------
    def held(self):
        if self.last_scan is None or self.clock() - self.last_scan >= self.rescan_interval:
            self.scan()
        dead = []
        for fd, ranges, joy in list(self.devs):
            st = self.state.setdefault(fd, {})
            while True:
                try:
                    data = os.read(fd, EVENT.size * 64)
                except BlockingIOError:
                    break
                except OSError as e:
                    if e.errno in (errno.ENODEV, errno.EIO, errno.EBADF):
                        dead.append(fd)
                    break
                if not data:
                    break
                apply_events(data, ranges, joy, st)
        for fd in dead:
            self._close_fd(fd)
        out = set()
        for st in self.state.values():
            for k, v in st.items():
                if v:
                    out.add(k.replace("_s", ""))
        return out

    def _close_fd(self, fd):
        try:
            os.close(fd)
        except OSError:
            pass
        self.state.pop(fd, None)
        self.ids.pop(fd, None)
        self.paths.pop(fd, None)
        self.devs = [d for d in self.devs if d[0] != fd]

    def present(self):
        return bool(self.devs)

    def close(self):
        for fd, _, _ in list(self.devs):
            self._close_fd(fd)


# ---------------------------------------------------------------- Windows (XInput, winmm)
class _WinPads:
    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class GAMEPAD(ctypes.Structure):
            _fields_ = [("wButtons", wintypes.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                        ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                        ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]

        class STATE(ctypes.Structure):
            _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", GAMEPAD)]

        class JOYINFOEX(ctypes.Structure):
            _fields_ = [(n, wintypes.DWORD) for n in ("dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos",
                                                      "dwUpos", "dwVpos", "dwButtons", "dwButtonNumber", "dwPOV",
                                                      "dwReserved1", "dwReserved2")]

        class JOYCAPSW(ctypes.Structure):
            _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("szPname", ctypes.c_wchar * 32)] + \
                       [(n, wintypes.UINT) for n in ("wXmin", "wXmax", "wYmin", "wYmax", "wZmin", "wZmax",
                                                     "wNumButtons", "wPeriodMin", "wPeriodMax", "wRmin", "wRmax",
                                                     "wUmin", "wUmax", "wVmin", "wVmax", "wCaps", "wMaxAxes",
                                                     "wNumAxes", "wMaxButtons")] + \
                       [("szRegKey", ctypes.c_wchar * 32), ("szOEMVxD", ctypes.c_wchar * 260)]

        self.JOYINFOEX = JOYINFOEX
        self.joys = []           # (id, buttons map, is PlayStation)
        try:
            self.mm = ctypes.windll.winmm
            for i in range(min(self.mm.joyGetNumDevs(), 16)):
                caps = JOYCAPSW()
                if self.mm.joyGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                    self.joys.append((i, joystick_buttons(caps.wMid), caps.wMid == SONY,
                                      (caps.wXmin, caps.wXmax, caps.wYmin, caps.wYmax)))
        except (OSError, AttributeError):
            self.mm = None
        self.ctypes, self.STATE = ctypes, STATE
        self.x = None
        for dll in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                self.x = getattr(ctypes.windll, dll)
                break
            except OSError:
                continue

    def held(self):
        out = set()
        self._joysticks(out)
        if not self.x:
            return out
        for i in range(4):
            s = self.STATE()
            if self.x.XInputGetState(i, self.ctypes.byref(s)) != 0:
                continue
            g = s.Gamepad
            b = g.wButtons
            for bit, name in ((0x1, "up"), (0x2, "down"), (0x4, "left"), (0x8, "right"), (0x10, "start"),
                              (0x1000, "ok"), (0x2000, "back"), (0x100, "lb"), (0x200, "rb")):
                if b & bit:
                    out.add(name)
            if g.sThumbLY > 20000: out.add("up")
            if g.sThumbLY < -20000: out.add("down")
            if g.sThumbLX < -20000: out.add("left")
            if g.sThumbLX > 20000: out.add("right")
        return out

    def _joysticks(self, out):
        if not self.mm:
            return
        for i, buttons, sony, (xlo, xhi, ylo, yhi) in self.joys:
            st = self.JOYINFOEX()
            st.dwSize, st.dwFlags = self.ctypes.sizeof(st), 0xFF       # JOY_RETURNALL
            if self.mm.joyGetPosEx(i, self.ctypes.byref(st)) != 0:
                continue
            for bit, name in buttons.items():
                if st.dwButtons >> bit & 1:
                    out.add(name)
            p = st.dwPOV
            if p <= 36000:
                if p >= 31500 or p <= 4500: out.add("up")
                if 4500 <= p <= 13500: out.add("right")
                if 13500 <= p <= 22500: out.add("down")
                if 22500 <= p <= 31500: out.add("left")
            if sony:             # a PlayStation controller's left stick too
                def norm(v, lo, hi):
                    return (v - lo) / (hi - lo) * 2 - 1 if hi > lo else 0
                x, y = norm(st.dwXpos, xlo, xhi), norm(st.dwYpos, ylo, yhi)
                if x < -0.6: out.add("left")
                if x > 0.6: out.add("right")
                if y < -0.6: out.add("up")
                if y > 0.6: out.add("down")

    def close(self):
        pass


# ---------------------------------------------------------------- SDL3 policy
# SDL button name -> menu action. The full SDL_GAMEPAD_BUTTON_* set is covered,
# including the Steam Controller paddles, touchpad click and misc buttons.
SDL3_BUTTON_ACTIONS = {
    "south": "ok", "east": "back", "west": "ok", "north": "back",
    "back": "back", "guide": "start", "start": "start",
    "left_stick": "ok", "right_stick": "ok",
    "left_shoulder": "lb", "right_shoulder": "rb",
    "dpad_up": "up", "dpad_down": "down", "dpad_left": "left", "dpad_right": "right",
    "left_paddle1": "lb", "right_paddle1": "rb",
    "left_paddle2": "back", "right_paddle2": "start",
    "touchpad": "ok",
    "misc1": "start", "misc2": "back", "misc3": "lb",
    "misc4": "rb", "misc5": "ok", "misc6": "back",
}
# SDL axis name -> (threshold, negative action, positive action).
SDL3_AXIS_ACTIONS = {
    "leftx": (0.6, "left", "right"), "lefty": (0.6, "up", "down"),
    "rightx": (0.6, "left", "right"), "righty": (0.6, "up", "down"),
}


def sdl3_button_map(environ=None):
    """The default SDL3 map, with ARCADEGDX_GAMEPAD_MAP=button=action,... overrides."""
    env = os.environ if environ is None else environ
    mapping = dict(SDL3_BUTTON_ACTIONS)
    for item in env.get("ARCADEGDX_GAMEPAD_MAP", "").split(","):
        name, sep, action = item.partition("=")
        if sep and name.strip() and action.strip():
            mapping[name.strip()] = action.strip()
    return mapping


class _PreferredPads:
    """Use primary while it has devices, else fallback; primary is always polled for hotplug."""

    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback

    def held(self):
        held = self.primary.held()
        if self.primary.present():
            return held
        return self.fallback.held()

    def close(self):
        self.primary.close()
        self.fallback.close()


def make_backend():
    """Pick a controller backend. ARCADEGDX_GAMEPAD_BACKEND=auto|sdl3|evdev|winmm|none overrides."""
    choice = os.environ.get("ARCADEGDX_GAMEPAD_BACKEND", "auto").strip().lower() or "auto"
    if choice == "none":
        return None
    if WINDOWS:
        return _WinPads()
    if choice in ("auto", "sdl3"):
        sdl = None
        try:
            sdl = SDL3Pads(button_map=sdl3_button_map(), axis_map=SDL3_AXIS_ACTIONS)
        except Exception:
            pass
        if sdl is not None:
            if choice == "sdl3":
                return sdl
            # SDL3 can be installed but see nothing (no hidraw permission, controller
            # asleep): keep evdev as the floor instead of losing standard controls.
            try:
                evdev = _LinuxPads()
            except Exception:
                return sdl
            return _PreferredPads(sdl, evdev)
    if choice in ("auto", "evdev"):
        return _LinuxPads()
    return None


class Gamepads:
    def __init__(self, backend=None):
        self.backend = backend if backend is not None else make_backend()
        self.edges = _Edges()
        if self.backend:
            # buttons already held when the window opens (the Start + Select that opened it) don't count
            try:
                held = self.backend.held()
            except Exception:
                held = set()
            self.edges.prev = set(held)
            self.edges.ignore = set(held)

    def poll(self):
        if not self.backend:
            return []
        try:
            return self.edges.update(self.backend.held())
        except Exception:
            return []

    def hold_off(self):
        """Ignore what is held right now (a button just used to bind a control, for instance)."""
        if self.backend:
            try:
                held = self.backend.held()
            except Exception:
                return
            self.edges.prev = set(held)
            self.edges.ignore = set(held)

    def close(self):
        if self.backend:
            self.backend.close()
