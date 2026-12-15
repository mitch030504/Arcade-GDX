"""Host tests for agdx.gamepad and agdx.gamepad_sdl3.

No controller, /dev/input node or SDL3 library is touched: evdev devices are
regular files in a temp directory with a fake probe, event streams are pipes,
and the SDL3 backend gets a fake Python-level library object.
Run from the repository root: python3 tests/test_gamepad.py
(or: python3 -m unittest discover -s tests -t .)
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agdx import gamepad                                    # noqa: E402
from agdx.gamepad_sdl3 import (AXIS_INDEX, BUTTON_INDEX, SDL3Pads,  # noqa: E402
                               STEAM_CONTROLLER, STEAM_VENDOR, STEAM_VIRTUAL)


class FakeLinuxPads(gamepad._LinuxPads):
    """_LinuxPads with the ioctl layer replaced: probes maps path -> probe info or None."""

    def __init__(self, probes, **kw):
        self.probes = probes
        super().__init__(**kw)

    def _probe(self, fd, path):
        return self.probes.get(path)


class TestEdges(unittest.TestCase):
    def test_directions_fire_on_press_and_repeat_not(self):
        e = gamepad._Edges()
        self.assertEqual(set(e.update({"up"})), {"up"})
        self.assertEqual(set(e.update({"up"})), set())
        self.assertEqual(set(e.update(set())), set())

    def test_actions_fire_on_release(self):
        e = gamepad._Edges()
        self.assertEqual(set(e.update({"ok"})), set())
        self.assertEqual(set(e.update(set())), {"ok"})
        self.assertEqual(set(e.update(set())), set())

    def test_held_at_open_is_ignored_until_released(self):
        e = gamepad._Edges()
        e.prev = {"ok", "start"}
        e.ignore = set(e.prev)
        self.assertEqual(set(e.update({"ok", "start"})), set())
        self.assertEqual(set(e.update({"ok"})), set())      # start released: ignored
        self.assertEqual(set(e.update(set())), set())       # ok released: ignored
        self.assertEqual(set(e.update({"ok"})), set())      # a fresh press counts again
        self.assertEqual(set(e.update(set())), {"ok"})


class TestLinuxPads(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="agdx-pads-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.opened = []

    # -- helpers --------------------------------------------------------------
    def touch(self, name):
        path = os.path.join(self.dir, name)
        with open(path, "w"):
            pass
        return path

    def opener(self, path):
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        self.opened.append(fd)
        return fd

    @staticmethod
    def pad_info(uniq, ranges=None, joy=None):
        return {"ranges": ranges or {}, "joy": joy, "identity": ("test", uniq)}

    def make(self, probes, **kw):
        kw.setdefault("input_dir", self.dir)
        kw.setdefault("opener", self.opener)
        kw.setdefault("rescan_interval", 1.0)
        clock = kw.pop("clock", None)
        return FakeLinuxPads(probes, clock=clock or (lambda: 0.0), **kw)

    def assert_fd_closed(self, fd):
        with self.assertRaises(OSError):
            os.fstat(fd)

    # -- tests ----------------------------------------------------------------
    def test_keyboard_only_puck_is_ignored_and_closed(self):
        p0 = self.touch("event0")
        pads = self.make({p0: None})
        self.assertEqual(pads.devs, [])
        self.assertEqual(len(self.opened), 1)
        self.assert_fd_closed(self.opened[0])
        pads.close()

    def test_hotplug_add_remove_and_recreated_node(self):
        p0 = self.touch("event0")
        now = [0.0]
        pads = self.make({p0: self.pad_info("uniq-a")}, clock=lambda: now[0])
        self.assertEqual(len(pads.devs), 1)
        first = pads.devs[0][0]

        # same physical id on a second node: deduplicated, new fd closed
        p1 = self.touch("event1")
        pads.probes[p1] = self.pad_info("uniq-a")
        now[0] = 2.0
        pads.held()
        self.assertEqual(len(pads.devs), 1)
        self.assert_fd_closed(self.opened[1])

        # the original node disappears: its fd is dropped and the survivor is opened
        os.unlink(p0)
        now[0] = 4.0
        pads.held()
        self.assertEqual(len(pads.devs), 1)
        self.assertEqual(pads.paths[pads.devs[0][0]][0], p1)

        # and removing everything leaves no device behind
        os.unlink(p1)
        now[0] = 6.0
        pads.held()
        self.assertEqual(pads.devs, [])
        self.assertEqual(pads.state, {})
        pads.close()

    def test_two_distinct_pads_are_both_kept(self):
        p0, p1 = self.touch("event0"), self.touch("event1")
        pads = self.make({p0: self.pad_info("a"), p1: self.pad_info("b")})
        self.assertEqual(len(pads.devs), 2)
        pads.close()

    def test_close_releases_every_fd(self):
        p0, p1 = self.touch("event0"), self.touch("event1")
        before = len(os.listdir("/proc/self/fd"))
        pads = self.make({p0: self.pad_info("a"), p1: self.pad_info("b")})
        self.assertEqual(len(pads.devs), 2)
        pads.close()
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        self.assertEqual(pads.devs, [])

    def test_rescan_is_throttled(self):
        p0 = self.touch("event0")
        now = [0.0]
        pads = self.make({p0: self.pad_info("a")}, clock=lambda: now[0])
        p1 = self.touch("event1")
        pads.probes[p1] = self.pad_info("b")
        pads.held()                     # still inside the 1 s window
        self.assertEqual(len(pads.devs), 1)
        now[0] = 2.0
        pads.held()
        self.assertEqual(len(pads.devs), 2)
        pads.close()


class TestEvdevEvents(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="agdx-events-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "event0")
        with open(self.path, "w"):
            pass
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        self.addCleanup(os.close, self.w)

    def make(self, ranges=None, joy=None):
        probes = {self.path: {"ranges": ranges or {}, "joy": joy, "identity": ("test", self.path)}}
        pads = FakeLinuxPads(probes, input_dir=self.dir, rescan_interval=10 ** 9,
                             opener=lambda path: self.r)
        self.addCleanup(pads.close)
        return pads

    def send(self, typ, code, val):
        os.write(self.w, gamepad.EVENT.pack(0, 0, typ, code, val))

    def test_pad_buttons_and_hat(self):
        pads = self.make()
        self.send(gamepad.EV_KEY, gamepad.BTN_SOUTH, 1)
        self.assertEqual(pads.held(), {"ok"})
        self.send(gamepad.EV_KEY, gamepad.BTN_SOUTH, 0)
        self.assertEqual(pads.held(), set())
        self.send(gamepad.EV_ABS, gamepad.ABS_HAT0Y, -1)
        self.assertEqual(pads.held(), {"up"})
        self.send(gamepad.EV_ABS, gamepad.ABS_HAT0Y, 0)
        self.send(gamepad.EV_ABS, gamepad.ABS_HAT0X, 1)
        self.assertEqual(pads.held(), {"right"})

    def test_left_stick_uses_abs_range(self):
        pads = self.make(ranges={gamepad.ABS_X: (0, 255), gamepad.ABS_Y: (0, 255)})
        self.send(gamepad.EV_ABS, gamepad.ABS_X, 255)
        self.assertEqual(pads.held(), {"right"})
        self.send(gamepad.EV_ABS, gamepad.ABS_X, 127)
        self.send(gamepad.EV_ABS, gamepad.ABS_Y, 255)
        self.assertEqual(pads.held(), {"down"})

    def test_joy_buttons_are_evdev_codes(self):
        pads = self.make(joy=gamepad.evdev_joystick_buttons(0))
        self.send(gamepad.EV_KEY, gamepad.BTN_TRIGGER, 1)
        self.assertEqual(pads.held(), {"ok"})
        self.send(gamepad.EV_KEY, gamepad.BTN_TRIGGER, 0)
        self.send(gamepad.EV_KEY, gamepad.BTN_GEAR_DOWN, 1)
        self.assertEqual(pads.held(), {"lb"})


class TestJoystickButtonMaps(unittest.TestCase):
    def test_generic_wheel_uses_evdev_codes(self):
        m = gamepad.evdev_joystick_buttons(0)
        self.assertEqual(m[gamepad.BTN_TRIGGER], "ok")
        self.assertEqual(m[gamepad.BTN_THUMB], "back")
        self.assertEqual(m[gamepad.BTN_TOP2], "lb")
        self.assertEqual(m[gamepad.BTN_PINKIE], "rb")
        self.assertEqual(m[gamepad.BTN_GEAR_DOWN], "lb")
        self.assertEqual(m[gamepad.BTN_GEAR_UP], "rb")

    def test_sony_keeps_cross_circle_options_l1_r1(self):
        m = gamepad.evdev_joystick_buttons(gamepad.SONY)
        self.assertEqual(m[gamepad.BTN_SOUTH], "ok")
        self.assertEqual(m[gamepad.BTN_EAST], "back")
        self.assertEqual(m[gamepad.BTN_START], "start")
        self.assertEqual(m[gamepad.BTN_TL], "lb")
        self.assertEqual(m[gamepad.BTN_TR], "rb")

    def test_logitech_keeps_winmm_intent(self):
        m = gamepad.evdev_joystick_buttons(gamepad.LOGITECH)
        self.assertEqual(m[gamepad.BTN_TRIGGER], "ok")
        self.assertEqual(m[gamepad.BTN_THUMB2], "back")
        self.assertEqual(m[gamepad.BTN_BASE4], "start")
        self.assertEqual(m[gamepad.BTN_TOP2], "rb")
        self.assertEqual(m[gamepad.BTN_PINKIE], "lb")

    def test_winmm_map_is_unchanged(self):
        self.assertEqual(gamepad.joystick_buttons(gamepad.SONY),
                         {1: "ok", 2: "back", 9: "start", 4: "lb", 5: "rb"})


class FakeSDL:
    """The Python-level SDL3 API SDL3Pads uses, without ctypes or a real library."""

    def __init__(self):
        self.devices = {}          # instance id -> dict(vendor, product, name, buttons, axes)
        self.opened = {}           # instance id -> handle
        self.open_calls = []
        self.closed = []
        self.quit_calls = 0
        self.fail = None

    def add(self, i, vendor=0x1234, product=0x0001, name="pad", buttons=(), axes=None):
        self.devices[i] = {"vendor": vendor, "product": product, "name": name,
                           "buttons": set(buttons), "axes": dict(axes or {})}

    def _dev(self, handle):
        return self.devices[handle[1]]

    def get_gamepads(self):
        if self.fail == "get":
            raise RuntimeError("SDL_GetGamepads failed")
        return sorted(self.devices)

    def open_gamepad(self, i):
        self.open_calls.append(i)
        if self.fail == "open":
            raise RuntimeError("SDL_OpenGamepad failed")
        if i not in self.devices:
            return None
        handle = ("handle", i)
        self.opened[i] = handle
        return handle

    def close_gamepad(self, handle):
        self.closed.append(handle)
        self.opened = {k: v for k, v in self.opened.items() if v != handle}

    def gamepad_name(self, handle):
        return self._dev(handle)["name"]

    def gamepad_vendor(self, handle):
        if self.fail == "vendor":
            raise RuntimeError("SDL_GetGamepadVendor failed")
        return self._dev(handle)["vendor"]

    def gamepad_product(self, handle):
        return self._dev(handle)["product"]

    def gamepad_button(self, handle, index):
        if self.fail == "button":
            raise RuntimeError("SDL_GetGamepadButton failed")
        return index in self._dev(handle)["buttons"]

    def gamepad_axis(self, handle, index):
        return self._dev(handle)["axes"].get(index, 0.0)

    def pump(self):
        if self.fail == "pump":
            raise RuntimeError("SDL_UpdateGamepads failed")

    def quit(self):
        self.quit_calls += 1


def make_sdl3(fake):
    return SDL3Pads(lib=fake, button_map=gamepad.SDL3_BUTTON_ACTIONS,
                    axis_map=gamepad.SDL3_AXIS_ACTIONS, rescan_interval=0)


class TestSDL3Pads(unittest.TestCase):
    def test_every_sdl_button_has_a_menu_action(self):
        self.assertEqual(set(BUTTON_INDEX) - set(gamepad.SDL3_BUTTON_ACTIONS), set())
        self.assertEqual(len(BUTTON_INDEX), 26)

    def test_each_button_maps_to_its_action(self):
        for name, action in gamepad.SDL3_BUTTON_ACTIONS.items():
            fake = FakeSDL()
            fake.add(1, buttons={BUTTON_INDEX[name]})
            pads = make_sdl3(fake)
            self.assertEqual(pads.held(), {action}, name)
            pads.close()

    def test_steam_controller_extras(self):
        cases = {"left_paddle1": "lb", "right_paddle1": "rb",
                 "left_paddle2": "back", "right_paddle2": "start",
                 "touchpad": "ok", "misc1": "start", "misc2": "back",
                 "misc3": "lb", "misc4": "rb", "misc5": "ok", "misc6": "back"}
        for name, action in cases.items():
            fake = FakeSDL()
            fake.add(1, vendor=STEAM_VENDOR, product=STEAM_CONTROLLER, buttons={BUTTON_INDEX[name]})
            pads = make_sdl3(fake)
            self.assertEqual(pads.held(), {action}, name)
            pads.close()

    def test_sticks_navigate(self):
        fake = FakeSDL()
        fake.add(1, axes={AXIS_INDEX["leftx"]: 0.9})
        pads = make_sdl3(fake)
        self.assertEqual(pads.held(), {"right"})
        fake.devices[1]["axes"] = {AXIS_INDEX["lefty"]: -0.9}
        self.assertEqual(pads.held(), {"up"})

    def test_physical_steam_controller_wins_over_steam_input_virtual(self):
        fake = FakeSDL()
        fake.add(1, vendor=STEAM_VENDOR, product=STEAM_CONTROLLER, name="Steam Controller",
                 buttons={BUTTON_INDEX["south"]})
        fake.add(2, vendor=STEAM_VENDOR, product=STEAM_VIRTUAL, name="Microsoft X-Box 360 pad 0",
                 buttons={BUTTON_INDEX["south"]})
        pads = make_sdl3(fake)
        self.assertEqual(pads.held(), {"ok"})
        self.assertEqual(set(pads.pads), {1})
        self.assertIn(("handle", 2), fake.closed)
        pads.close()

    def test_duplicate_steam_virtual_views_are_collapsed(self):
        fake = FakeSDL()
        fake.add(1, vendor=STEAM_VENDOR, product=STEAM_VIRTUAL, name="X-Box 360 pad 0")
        fake.add(2, vendor=STEAM_VENDOR, product=STEAM_VIRTUAL, name="X-Box 360 pad 0")
        pads = make_sdl3(fake)
        self.assertEqual(set(pads.pads), {1})
        pads.close()

    def test_hotplug_add_and_remove(self):
        fake = FakeSDL()
        pads = make_sdl3(fake)
        self.assertEqual(pads.held(), set())
        fake.add(1, buttons={BUTTON_INDEX["south"]})
        self.assertEqual(pads.held(), {"ok"})
        del fake.devices[1]
        self.assertEqual(pads.held(), set())
        self.assertEqual(pads.pads, {})
        pads.close()
        self.assertEqual(fake.quit_calls, 1)

    def test_open_then_probe_failure_closes_the_handle(self):
        fake = FakeSDL()
        fake.add(1)
        fake.fail = "vendor"
        pads = make_sdl3(fake)
        self.assertEqual(pads.pads, {})
        self.assertEqual(fake.opened, {})
        self.assertEqual(fake.closed, [("handle", 1)])
        pads.close()

    def test_sdl3_runtime_errors_are_graceful(self):
        fake = FakeSDL()
        fake.add(1, buttons={BUTTON_INDEX["south"]})
        pads = make_sdl3(fake)
        fake.fail = "get"
        self.assertEqual(pads.held(), {"ok"})      # the open pad keeps working, the list retries
        fake.fail = "pump"
        self.assertEqual(pads.held(), set())
        fake.fail = None
        self.assertEqual(pads.held(), {"ok"})
        fake.fail = "button"
        self.assertEqual(pads.held(), set())        # the bad pad is dropped, no exception
        pads.close()


class TestGamepads(unittest.TestCase):
    class Backend:
        def __init__(self, held=()):
            self.current = set(held)
            self.closed = False

        def held(self):
            return set(self.current)

        def close(self):
            self.closed = True

    class PresentBackend(Backend):
        def __init__(self, held=(), present=True):
            super().__init__(held)
            self.is_present = present
            self.polls = 0

        def present(self):
            return self.is_present

        def held(self):
            self.polls += 1
            return super().held()

    def test_edges_through_gamepads(self):
        b = self.Backend({"ok"})
        g = gamepad.Gamepads(backend=b)
        self.assertEqual(g.poll(), [])            # held at open: ignored
        b.current = set()
        self.assertEqual(g.poll(), [])            # its release is ignored too
        b.current = {"up"}
        self.assertEqual(g.poll(), ["up"])
        b.current = {"up", "ok"}
        self.assertEqual(g.poll(), [])
        b.current = {"up"}
        self.assertEqual(g.poll(), ["ok"])
        g.close()
        self.assertTrue(b.closed)

    def test_fallback_to_evdev_when_sdl3_is_absent(self):
        backend = self.Backend()
        with mock.patch.object(gamepad, "SDL3Pads", side_effect=OSError("no SDL3")), \
                mock.patch.object(gamepad, "_LinuxPads", return_value=backend), \
                mock.patch.dict(os.environ, {"ARCADEGDX_GAMEPAD_BACKEND": "auto"}):
            g = gamepad.Gamepads()
            self.assertIs(g.backend, backend)
            backend.current = {"up"}
            self.assertEqual(g.poll(), ["up"])

    def test_explicit_sdl3_falls_back_to_nothing(self):
        with mock.patch.object(gamepad, "SDL3Pads", side_effect=OSError("no SDL3")), \
                mock.patch.dict(os.environ, {"ARCADEGDX_GAMEPAD_BACKEND": "sdl3"}):
            self.assertIsNone(gamepad.make_backend())

    def test_map_overrides_from_environment(self):
        m = gamepad.sdl3_button_map({"ARCADEGDX_GAMEPAD_MAP": "touchpad=back,misc1=ok"})
        self.assertEqual(m["touchpad"], "back")
        self.assertEqual(m["misc1"], "ok")
        self.assertEqual(m["south"], "ok")

    def test_sdl3_without_devices_defers_to_evdev(self):
        primary = self.PresentBackend({"ok"}, present=False)
        fallback = self.PresentBackend({"up"})
        backend = gamepad._PreferredPads(primary, fallback)
        self.assertEqual(backend.held(), {"up"})
        self.assertEqual(primary.polls, 1)          # polled anyway, so its hotplug scan runs
        primary.is_present = True
        primary.current = {"ok"}
        self.assertEqual(backend.held(), {"ok"})
        self.assertEqual(fallback.polls, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
