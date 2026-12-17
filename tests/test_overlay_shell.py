#!/usr/bin/env python3
"""Tests for the overlay window path (agdx.overlay_shell).

No display is needed: the platform decision is a pure function of an
environment mapping, LayerShellQt is replaced by a recording fake, and the
one Qt test runs the real helper window under the offscreen platform in a
subprocess.
"""
import ctypes
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import overlay_shell  # noqa: E402

try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except Exception:  # noqa: BLE001 - Qt is an optional dependency
    HAVE_QT = False


def _env(**kw):
    base = {"WAYLAND_DISPLAY": "wayland-test", "DISPLAY": ":2"}
    base.update(kw)
    return {k: v for k, v in base.items() if v is not None}


class PlatformPlanTests(unittest.TestCase):
    def test_wayland_with_layer_shell(self):
        plan = overlay_shell.plan_for_environment(
            _env(), globals_provider=lambda: {"wl_compositor",
                                              "zwlr_layer_shell_v1"})
        # layer_shell_available also checks the installed Qt plugin/library.
        if overlay_shell.layer_shell_plugin_available() \
                and overlay_shell.layer_shell_library_available():
            self.assertEqual(plan.mode, "layer")
            self.assertEqual(plan.env_set.get("QT_QPA_PLATFORM"), "wayland")
            self.assertEqual(
                plan.env_set.get("QT_WAYLAND_SHELL_INTEGRATION"),
                "layer-shell")
        else:
            self.assertEqual(plan.mode, "normal")

    def test_wayland_without_layer_shell_protocol(self):
        plan = overlay_shell.plan_for_environment(
            _env(), globals_provider=lambda: {"wl_compositor"})
        self.assertEqual(plan.mode, "normal")
        self.assertEqual(plan.env_set, {})
        self.assertIn("layer-shell", plan.reason)

    def test_wayland_unreachable_compositor(self):
        plan = overlay_shell.plan_for_environment(
            _env(), globals_provider=lambda: None)
        self.assertEqual(plan.mode, "normal")

    def test_x11_defaults_to_override_redirect(self):
        plan = overlay_shell.plan_for_environment(
            _env(WAYLAND_DISPLAY=None))
        self.assertEqual((plan.platform, plan.mode), ("x11", "bypass"))
        self.assertEqual(plan.env_set, {})

    def test_explicit_wayland_shell_integration_is_not_overwritten(self):
        env = _env(QT_WAYLAND_SHELL_INTEGRATION="xdg-shell")
        with mock.patch.object(overlay_shell, "layer_shell_available",
                               return_value=True):
            plan = overlay_shell.plan_for_environment(env)
        self.assertEqual(plan.mode, "layer")
        self.assertNotIn("QT_WAYLAND_SHELL_INTEGRATION", plan.env_set)

    def test_forced_layer_without_protocol_falls_back(self):
        plan = overlay_shell.plan_for_environment(
            _env() | {overlay_shell.SHELL_ENV: "layer"},
            globals_provider=lambda: {"wl_compositor"})
        self.assertEqual(plan.mode, "normal")
        self.assertEqual(plan.env_set, {})

    def test_explicit_xcb_wins_over_wayland_socket(self):
        plan = overlay_shell.plan_for_environment(
            _env(QT_QPA_PLATFORM="xcb"),
            globals_provider=lambda: {"zwlr_layer_shell_v1"})
        self.assertEqual((plan.platform, plan.mode), ("x11", "bypass"))

    def test_no_display_is_normal(self):
        plan = overlay_shell.plan_for_environment(
            _env(WAYLAND_DISPLAY=None, DISPLAY=None))
        self.assertEqual((plan.platform, plan.mode), ("other", "normal"))

    def test_forced_modes(self):
        env = _env()
        plan = overlay_shell.plan_for_environment(
            env | {overlay_shell.SHELL_ENV: "normal"},
            globals_provider=lambda: {"zwlr_layer_shell_v1"})
        self.assertEqual(plan.mode, "normal")
        plan = overlay_shell.plan_for_environment(
            _env(WAYLAND_DISPLAY=None) | {overlay_shell.SHELL_ENV: "bypass"})
        self.assertEqual(plan.mode, "bypass")
        plan = overlay_shell.plan_for_environment(
            _env(QT_QPA_PLATFORM="offscreen"))
        self.assertEqual((plan.platform, plan.mode), ("offscreen", "normal"))

    def test_margin_parsing(self):
        self.assertEqual(overlay_shell._margin_from_env({}), 24)
        self.assertEqual(
            overlay_shell._margin_from_env({overlay_shell.MARGIN_ENV: "40"}),
            40)
        self.assertEqual(
            overlay_shell._margin_from_env({overlay_shell.MARGIN_ENV: "-5"}),
            0)
        self.assertEqual(
            overlay_shell._margin_from_env({overlay_shell.MARGIN_ENV: "99999"}),
            4096)
        self.assertEqual(
            overlay_shell._margin_from_env({overlay_shell.MARGIN_ENV: "x"}),
            24)

    def test_prepare_environment_exports_plan(self):
        env = _env()
        plan = overlay_shell.prepare_environment(
            env, globals_provider=lambda: {"zwlr_layer_shell_v1"})
        for key, value in plan.env_set.items():
            self.assertEqual(env[key], value)

    def test_wayland_globals_unreachable_socket_is_none(self):
        self.assertIsNone(overlay_shell.wayland_globals("agdx-no-such-socket"))


class FakeCallable:
    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


# Itanium-ABI names the backend resolves (same set as overlay_shell).
_FAKE_SYMBOLS = {
    "get": "_ZN12LayerShellQt6Window3getEP7QWindow",
    "set_layer": "_ZN12LayerShellQt6Window8setLayerENS0_5LayerE",
    "set_anchors": "_ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE",
    "set_keyboard_interactivity":
        "_ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE",
    "set_exclusive_zone": "_ZN12LayerShellQt6Window16setExclusiveZoneEi",
    "set_margins": "_ZN12LayerShellQt6Window10setMarginsERK8QMargins",
    "set_activate_on_show": "_ZN12LayerShellQt6Window17setActivateOnShowEb",
    "set_wants_to_be_on_active_screen":
        "_ZN12LayerShellQt6Window26setWantsToBeOnActiveScreenEb",
}


class FakeLayerLibrary:
    """Records the LayerShellQt calls the backend makes."""

    def __init__(self, keyboard=True, get_result=0x99):
        self.calls = {}
        for key, symbol in _FAKE_SYMBOLS.items():
            if key == "set_keyboard_interactivity" and not keyboard:
                continue
            fn = FakeCallable(get_result if key == "get" else None)
            self.calls[key] = fn
            setattr(self, symbol, fn)


class LayerBackendTests(unittest.TestCase):
    def test_apply_sets_overlay_surface(self):
        lib = FakeLayerLibrary()
        backend = overlay_shell.LayerShellBackend(library=lib)
        self.assertTrue(backend.available())
        report = backend.apply(0x1234, margin=30)
        self.assertTrue(report["ok"], report)
        self.assertEqual(lib.calls["get"].calls[0][0].value, 0x1234)
        self.assertEqual(lib.calls["set_layer"].calls[0][1].value,
                         overlay_shell.LAYER_OVERLAY)
        self.assertEqual(lib.calls["set_anchors"].calls[0][1].value,
                         overlay_shell.ANCHOR_TOP | overlay_shell.ANCHOR_LEFT)
        self.assertEqual(
            lib.calls["set_keyboard_interactivity"].calls[0][1].value,
            overlay_shell.KEYBOARD_ON_DEMAND)
        self.assertEqual(lib.calls["set_exclusive_zone"].calls[0][1].value, 0)
        self.assertFalse(lib.calls["set_activate_on_show"].calls[0][1].value)
        margins = ctypes.cast(
            lib.calls["set_margins"].calls[0][1],
            ctypes.POINTER(overlay_shell.QMargins)).contents
        self.assertEqual((margins.left, margins.top, margins.right,
                          margins.bottom), (30, 30, 0, 0))

    def test_missing_keyboard_symbol_is_reported_not_fatal(self):
        backend = overlay_shell.LayerShellBackend(
            library=FakeLayerLibrary(keyboard=False))
        report = backend.apply(0x1234)
        self.assertFalse(report["ok"])
        self.assertIn("set_keyboard_interactivity", report["skipped"])
        self.assertIn("set_layer", report["applied"])

    def test_null_qwindow_and_null_object(self):
        backend = overlay_shell.LayerShellBackend(library=FakeLayerLibrary())
        self.assertFalse(backend.apply(0)["ok"])
        backend = overlay_shell.LayerShellBackend(
            library=FakeLayerLibrary(get_result=0))
        self.assertFalse(backend.apply(0x1234)["ok"])

    def test_unloadable_library_is_unavailable(self):
        with mock.patch.object(overlay_shell.ctypes, "CDLL",
                               side_effect=OSError("missing")), \
                mock.patch.object(overlay_shell.ctypes.util,
                                  "find_library", return_value=None):
            backend = overlay_shell.LayerShellBackend()
        self.assertFalse(backend.available())
        self.assertFalse(backend.apply(0x1234)["ok"])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ConfigureWindowTests(unittest.TestCase):
    class FakeWindow:
        def __init__(self):
            self.flags = None
            self.wid = 0

        def setWindowFlags(self, flags):
            self.flags = flags

        def windowFlags(self):
            return self.flags

        def winId(self):
            self.wid = 77
            return self.wid

    def test_x11_bypass_flags(self):
        from PySide6.QtCore import Qt
        window = self.FakeWindow()
        report = overlay_shell.configure_window(
            window, overlay_shell.OverlayPlan(platform="x11", mode="bypass"))
        self.assertTrue(window.flags & Qt.WindowType.X11BypassWindowManagerHint)
        self.assertTrue(window.flags & Qt.WindowType.WindowStaysOnTopHint)
        self.assertEqual(report["mode"], "bypass")

    def test_normal_flags_have_no_bypass(self):
        from PySide6.QtCore import Qt
        window = self.FakeWindow()
        overlay_shell.configure_window(
            window, overlay_shell.OverlayPlan(platform="x11", mode="normal"))
        self.assertFalse(
            window.flags & Qt.WindowType.X11BypassWindowManagerHint)
        self.assertTrue(window.flags & Qt.WindowType.WindowStaysOnTopHint)

    def test_layer_mode_calls_backend_with_qwindow(self):
        window = self.FakeWindow()
        backend = overlay_shell.LayerShellBackend(library=FakeLayerLibrary())
        with mock.patch.object(overlay_shell, "qwindow_pointer",
                               return_value=0x2222):
            report = overlay_shell.configure_window(
                window, overlay_shell.OverlayPlan(platform="wayland",
                                                  mode="layer"),
                layer_backend=backend)
        self.assertTrue(report["layer"]["ok"])
        self.assertEqual(backend._lib.calls["get"].calls[0][0].value, 0x2222)

    def test_focus_on_click_only_for_x11_bypass(self):
        from PySide6.QtCore import Qt
        window = self.FakeWindow()
        window.flags = Qt.WindowType.X11BypassWindowManagerHint
        seen = []

        class Backend:
            def __init__(self, result=True):
                self.result = result

            def focus(self, win):
                seen.append(win)
                return self.result

            def release(self):
                return True

        self.assertTrue(overlay_shell.focus_on_click(
            window, backend=Backend(), platform_name="xcb"))
        self.assertEqual(seen, [window])
        self.assertTrue(getattr(window, "_agdx_overlay_x11_focused"))
        self.assertFalse(overlay_shell.focus_on_click(
            window, backend=Backend(), platform_name="wayland"))
        window.flags = Qt.WindowType.WindowStaysOnTopHint
        self.assertFalse(overlay_shell.focus_on_click(
            window, backend=Backend(), platform_name="xcb"))
        window.flags = Qt.WindowType.X11BypassWindowManagerHint
        self.assertFalse(overlay_shell.focus_on_click(
            window, backend=Backend(result=False), platform_name="xcb"))

    def test_release_focus_when_idle_outside(self):
        from PySide6.QtCore import Qt

        class MouseWindow(self.FakeWindow):
            def __init__(self):
                super().__init__()
                self.flags = Qt.WindowType.X11BypassWindowManagerHint
                self._agdx_overlay_x11_focused = True
                self.mouse = False

            def underMouse(self):
                return self.mouse

            def isVisible(self):
                return True

        class Backend:
            def __init__(self):
                self.releases = 0

            def release(self):
                self.releases += 1
                return True

        window = MouseWindow()
        backend = Backend()
        self.assertFalse(overlay_shell.release_focus_if_idle(
            window, backend=backend, platform_name="wayland"))
        window.mouse = True
        self.assertFalse(overlay_shell.release_focus_if_idle(
            window, backend=backend, platform_name="xcb"))
        window.mouse = False
        self.assertTrue(overlay_shell.release_focus_if_idle(
            window, backend=backend, platform_name="xcb"))
        self.assertEqual(backend.releases, 1)
        self.assertFalse(overlay_shell.release_focus_if_idle(
            window, backend=backend, platform_name="xcb"))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class OffscreenSmokeTests(unittest.TestCase):
    def test_helper_window_starts_and_exits_offscreen(self):
        code = (
            "from agdx.chatvoice import ChatVoiceClientCore, ChatVoiceConfig,"
            " run_overlay_window\n"
            "core = ChatVoiceClientCore(ChatVoiceConfig(), name='SMOKE')\n"
            "raise SystemExit(run_overlay_window(core, exit_after_ms=300))\n")
        env = dict(os.environ)
        env.update({"QT_QPA_PLATFORM": "offscreen",
                    overlay_shell.SHELL_ENV: "auto", "PYTHONPATH": ROOT})
        res = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0,
                         f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("overlay shell:", res.stderr)


if __name__ == "__main__":
    unittest.main()
