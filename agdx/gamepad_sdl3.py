"""Optional SDL3 gamepad backend for the Arcade GDX windows (ctypes, no extra modules).

SDL3 is the only host API that exposes a Steam Controller's full button set: the
paddles, touchpad click and misc buttons live in Valve's vendor reports, which SDL3
reads over hidraw. evdev only sees the kernel hid-steam keyboard/mouse nodes (or
Steam Input's virtual Xbox pad), so the caller keeps the evdev backend as a
fallback when SDL3 is not installed.

The ctypes layer and the policy layer are separate on purpose: SDL3Pads talks to a
small Python-level object (get_gamepads/open_gamepad/gamepad_button/...), which the
tests replace with a fake. No device is opened by importing this module.
"""
import ctypes
import ctypes.util
import os
import time

SDL_INIT_GAMEPAD = 0x00002000

# SDL_GamepadButton values (SDL_gamepad.h: SOUTH=0 ... MISC6=25, COUNT=26).
BUTTON_INDEX = {
    "south": 0, "east": 1, "west": 2, "north": 3, "back": 4, "guide": 5, "start": 6,
    "left_stick": 7, "right_stick": 8, "left_shoulder": 9, "right_shoulder": 10,
    "dpad_up": 11, "dpad_down": 12, "dpad_left": 13, "dpad_right": 14,
    "misc1": 15, "right_paddle1": 16, "left_paddle1": 17, "right_paddle2": 18,
    "left_paddle2": 19, "touchpad": 20, "misc2": 21, "misc3": 22, "misc4": 23,
    "misc5": 24, "misc6": 25,
}

# SDL_GamepadAxis values (LEFTX=0 ... RIGHT_TRIGGER=5).
AXIS_INDEX = {"leftx": 0, "lefty": 1, "rightx": 2, "righty": 3,
              "left_trigger": 4, "right_trigger": 5}

STEAM_VENDOR = 0x28DE
STEAM_CONTROLLER = 0x1304        # the physical Steam Controller (2026) through its puck
STEAM_VIRTUAL = 0x11FF           # Steam Input's virtual Xbox 360 pad


class _Sdl3Ctypes:
    """The SDL3 shared library behind a small, fakeable Python API."""

    def __init__(self):
        name = os.environ.get("ARCADEGDX_SDL3_LIB") or ctypes.util.find_library("SDL3")
        if not name:
            raise OSError("SDL3 library not found")
        self.lib = ctypes.CDLL(name)
        self._initialised = False
        self._bind()
        if not self.lib.SDL_InitSubSystem(SDL_INIT_GAMEPAD):
            raise OSError(self.error("SDL_InitSubSystem(SDL_INIT_GAMEPAD)"))
        self._initialised = True

    def _bind(self):
        c = ctypes
        lib = self.lib
        lib.SDL_InitSubSystem.argtypes = [c.c_uint32]
        lib.SDL_InitSubSystem.restype = c.c_bool
        lib.SDL_QuitSubSystem.argtypes = [c.c_uint32]
        lib.SDL_QuitSubSystem.restype = None
        lib.SDL_GetGamepads.argtypes = [c.POINTER(c.c_int)]
        lib.SDL_GetGamepads.restype = c.POINTER(c.c_uint32)
        lib.SDL_OpenGamepad.argtypes = [c.c_uint32]
        lib.SDL_OpenGamepad.restype = c.c_void_p
        lib.SDL_CloseGamepad.argtypes = [c.c_void_p]
        lib.SDL_CloseGamepad.restype = None
        lib.SDL_GetGamepadName.argtypes = [c.c_void_p]
        lib.SDL_GetGamepadName.restype = c.c_char_p
        # VID/PID accessors arrived in SDL 3.2; keep the backend usable on 3.0/3.1.
        for fn in ("SDL_GetGamepadVendor", "SDL_GetGamepadProduct"):
            f = getattr(lib, fn, None)
            if f is not None:
                f.argtypes = [c.c_void_p]
                f.restype = c.c_uint16
        lib.SDL_GetGamepadButton.argtypes = [c.c_void_p, c.c_int]
        lib.SDL_GetGamepadButton.restype = c.c_bool
        lib.SDL_GetGamepadAxis.argtypes = [c.c_void_p, c.c_int]
        lib.SDL_GetGamepadAxis.restype = c.c_int16
        lib.SDL_PumpEvents.argtypes = []
        lib.SDL_PumpEvents.restype = None
        lib.SDL_UpdateGamepads.argtypes = []
        lib.SDL_UpdateGamepads.restype = None
        lib.SDL_GetError.argtypes = []
        lib.SDL_GetError.restype = c.c_char_p
        lib.SDL_free.argtypes = [c.c_void_p]
        lib.SDL_free.restype = None

    def error(self, where):
        try:
            msg = self.lib.SDL_GetError()
        except Exception:
            msg = None
        return "%s failed: %s" % (where, msg.decode(errors="replace") if msg else "unknown SDL3 error")

    # -- the API SDL3Pads uses -------------------------------------------------
    def get_gamepads(self):
        count = ctypes.c_int(0)
        arr = self.lib.SDL_GetGamepads(ctypes.byref(count))
        try:
            return [arr[i] for i in range(count.value)] if arr else []
        finally:
            if arr:
                self.lib.SDL_free(arr)

    def open_gamepad(self, instance_id):
        return self.lib.SDL_OpenGamepad(instance_id) or None

    def close_gamepad(self, handle):
        self.lib.SDL_CloseGamepad(handle)

    def gamepad_name(self, handle):
        name = self.lib.SDL_GetGamepadName(handle)
        return name.decode(errors="replace") if name else ""

    def gamepad_vendor(self, handle):
        f = getattr(self.lib, "SDL_GetGamepadVendor", None)
        return int(f(handle)) if f else 0

    def gamepad_product(self, handle):
        f = getattr(self.lib, "SDL_GetGamepadProduct", None)
        return int(f(handle)) if f else 0

    def gamepad_button(self, handle, index):
        return bool(self.lib.SDL_GetGamepadButton(handle, index))

    def gamepad_axis(self, handle, index):
        return self.lib.SDL_GetGamepadAxis(handle, index) / 32768.0

    def pump(self):
        self.lib.SDL_PumpEvents()
        self.lib.SDL_UpdateGamepads()

    def quit(self):
        if self._initialised:
            self._initialised = False
            self.lib.SDL_QuitSubSystem(SDL_INIT_GAMEPAD)


class SDL3Pads:
    """A Gamepads backend over SDL3, with hotplug and Steam Controller preference.

    button_map maps SDL button names (BUTTON_INDEX) to the menu actions gamepad.py
    already uses; axis_map maps an axis name to (threshold, negative action,
    positive action). A pad that errors or disappears is dropped, and an SDL3
    runtime error leaves the remaining pads working instead of raising into Qt.
    """

    def __init__(self, lib=None, button_map=None, axis_map=None,
                 rescan_interval=1.0, clock=None):
        self.lib = lib if lib is not None else _Sdl3Ctypes()
        self.button_map = dict(button_map or {})
        self.axis_map = dict(axis_map or {})
        self.rescan_interval = rescan_interval
        self.clock = clock or time.monotonic
        self.pads = {}              # instance id -> (handle, vendor, product, name)
        self.last_scan = None
        self.closed = False
        self.refresh(force=True)

    # -- device list ----------------------------------------------------------
    def refresh(self, force=False):
        if self.closed:
            return
        now = self.clock()
        if not force and self.last_scan is not None and now - self.last_scan < self.rescan_interval:
            return
        self.last_scan = now
        try:
            ids = list(self.lib.get_gamepads())
        except Exception:
            return                  # SDL3 runtime error: keep what is open, retry next poll
        current = set(ids)
        for i in list(self.pads):
            if i not in current:
                self._close(i)
        for i in ids:
            if i in self.pads:
                continue
            handle = None
            try:
                handle = self.lib.open_gamepad(i)
                if not handle:
                    continue
                self.pads[i] = (handle, int(self.lib.gamepad_vendor(handle)),
                                int(self.lib.gamepad_product(handle)),
                                str(self.lib.gamepad_name(handle) or ""))
            except Exception:
                if handle:
                    try:
                        self.lib.close_gamepad(handle)
                    except Exception:
                        pass
                self.pads.pop(i, None)
        self._prefer_steam_controller()
        self._dedupe()

    def _prefer_steam_controller(self):
        physical = any(v == STEAM_VENDOR and p == STEAM_CONTROLLER
                       for _, v, p, _ in self.pads.values())
        if not physical:
            return
        for i, (_, v, p, _) in list(self.pads.items()):
            if v == STEAM_VENDOR and p == STEAM_VIRTUAL:
                self._close(i)

    def _dedupe(self):
        # Steam Input can expose the same virtual device more than once; two real
        # controllers with the same name must both stay usable, so only the Steam
        # virtual family is collapsed by (vendor, product, name).
        seen = set()
        for i in sorted(self.pads):
            _, v, p, name = self.pads[i]
            key = (v, p, name)
            if v == STEAM_VENDOR and key in seen:
                self._close(i)
            else:
                seen.add(key)

    def _close(self, instance_id):
        pad = self.pads.pop(instance_id, None)
        if pad:
            try:
                self.lib.close_gamepad(pad[0])
            except Exception:
                pass

    # -- state ----------------------------------------------------------------
    def present(self):
        """True when SDL3 has at least one open gamepad (the caller may prefer evdev otherwise)."""
        return bool(self.pads)

    def held(self):
        self.refresh()
        try:
            self.lib.pump()
        except Exception:
            return set()
        out = set()
        for i, (handle, _, _, _) in list(self.pads.items()):
            try:
                for name, action in self.button_map.items():
                    index = BUTTON_INDEX.get(name)
                    if index is not None and self.lib.gamepad_button(handle, index):
                        out.add(action)
                for name, (threshold, negative, positive) in self.axis_map.items():
                    index = AXIS_INDEX.get(name)
                    if index is None:
                        continue
                    value = self.lib.gamepad_axis(handle, index)
                    if value <= -threshold:
                        out.add(negative)
                    elif value >= threshold:
                        out.add(positive)
            except Exception:
                self._close(i)      # a dead handle must not break the other pads
        return out

    def close(self):
        if self.closed:
            return
        for i in list(self.pads):
            self._close(i)
        self.closed = True
        try:
            self.lib.quit()
        except Exception:
            pass
