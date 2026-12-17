"""Window-level overlay path for the chat/voice helper (Qt window stacking).

The helper window must stay visible over the game, but it must never take the
game's input: no keyboard grab, no pointer grab, no full-screen surface.  The
two desktop stacks need different mechanisms, because a plain
``Qt.WindowStaysOnTopHint`` window is not above a fullscreen game on either:

* **Wayland** -- ``zwlr_layer_shell_v1`` is the protocol made for this.  Qt has
  no public API for it, but QtWayland's layer-shell integration (KDE's
  LayerShellQt, shipped as ``liblayer-shell.so`` + ``libLayerShellQtInterface``)
  turns a ``QWindow`` into a layer surface.  We reach it through ``ctypes``
  because it is C++ only.  A surface on the ``overlay`` layer, anchored to a
  corner, with ``keyboard_interactivity = on_demand`` sits above a fullscreen
  game and only receives the keyboard while it is clicked.  Exclusive zone 0
  means the game is never resized or pushed aside.  ``activateOnShow`` is off,
  so a new chat line never steals focus from the game.
* **X11** -- ``_NET_WM_STATE_ABOVE`` is honoured by the window manager but
  KWin's fullscreen layer is above it (measured 2026-12-16).  An
  override-redirect window (``Qt.X11BypassWindowManagerHint``) is unmanaged
  and stacks above fullscreen.  The WM then never assigns it focus, so a
  click sets X input focus explicitly (``XSetInputFocus``).  This is still not
  a grab: the game keeps the keyboard until the user clicks the helper.

Everything here degrades to a normal always-on-top window when the mechanism
is unavailable; the helper must always start.  ``prepare_environment`` runs
before ``QApplication`` (Qt reads the platform/shell-integration environment at
construction), ``configure_window`` after the widget exists.

Environment controls (all optional):

===============================  =============================================
``AGDX_CHAT_OVERLAY_SHELL``     ``auto`` (default), ``layer``, ``bypass``,
                                ``normal``/``off``
``AGDX_CHAT_OVERLAY_MARGIN``    pixel margin from the anchored corner (24)
===============================  =============================================
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional

SHELL_ENV = "AGDX_CHAT_OVERLAY_SHELL"
MARGIN_ENV = "AGDX_CHAT_OVERLAY_MARGIN"
DEFAULT_MARGIN = 24

# LayerShellQt::Window enums (window.h in layer-shell-qt).
ANCHOR_TOP = 1
ANCHOR_BOTTOM = 2
ANCHOR_LEFT = 4
ANCHOR_RIGHT = 8
LAYER_OVERLAY = 3
KEYBOARD_ON_DEMAND = 2

#: One entry per C++ method we call; values are the Itanium-ABI symbol names
#: known for released LayerShellQt versions.  A missing symbol disables just
#: that setting, never the helper.
_LAYER_SYMBOLS: dict[str, list[str]] = {
    "get": ["_ZN12LayerShellQt6Window3getEP7QWindow"],
    "set_layer": ["_ZN12LayerShellQt6Window8setLayerENS0_5LayerE"],
    "set_anchors": [
        "_ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE"],
    "set_keyboard_interactivity": [
        "_ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE",
        "_ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_23KeyboardInteractivityE"],
    "set_exclusive_zone": [
        "_ZN12LayerShellQt6Window16setExclusiveZoneEi"],
    "set_margins": [
        "_ZN12LayerShellQt6Window10setMarginsERK8QMargins"],
    "set_activate_on_show": [
        "_ZN12LayerShellQt6Window17setActivateOnShowEb"],
    # Optional (LayerShellQt >= 6.6): put the overlay on the output that has
    # the active window (the game on a multi-monitor setup), not the primary.
    "set_wants_to_be_on_active_screen": [
        "_ZN12LayerShellQt6Window26setWantsToBeOnActiveScreenEb"],
}

_LAYER_LIBRARY_NAMES = ("libLayerShellQtInterface.so.6",
                       "libLayerShellQtInterface.so")


class QMargins(ctypes.Structure):
    """``QMargins`` memory layout (four qint32, left/top/right/bottom)."""

    _fields_ = [("left", ctypes.c_int), ("top", ctypes.c_int),
                ("right", ctypes.c_int), ("bottom", ctypes.c_int)]


# ---------------------------------------------------------------------------
# Wayland capability probe (plain wl_display registry roundtrip)
# ---------------------------------------------------------------------------

_WL_GLOBAL_FN = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
    ctypes.c_char_p, ctypes.c_uint32)
_WL_REMOVE_FN = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)


class _WlRegistryListener(ctypes.Structure):
    _fields_ = [("global_", _WL_GLOBAL_FN),
                ("global_remove", _WL_REMOVE_FN)]


class _WlInterface(ctypes.Structure):
    """``struct wl_interface`` (exported as ``wl_registry_interface``)."""

    _fields_ = [("name", ctypes.c_char_p), ("version", ctypes.c_int),
                ("method_count", ctypes.c_int), ("methods", ctypes.c_void_p),
                ("event_count", ctypes.c_int), ("events", ctypes.c_void_p)]


_WL_DISPLAY_GET_REGISTRY = 1


def wayland_globals(display_name: str | None = None) -> Optional[set[str]]:
    """Interfaces advertised by the compositor, or ``None`` if unreachable.

    A private connection is opened and closed again; ``WAYLAND_DISPLAY`` (or
    ``display_name``) selects the compositor exactly like Qt would.  No
    protocol object is created beyond the registry, so this cannot disturb a
    running session.

    ``wl_display_get_registry`` is a static inline in the public header, so
    the call is marshalled the way that inline does: ``wl_proxy_marshal_flags``
    with the exported ``wl_registry_interface``.  Everything used is a stable
    libwayland-client entry point.
    """
    try:
        lib = ctypes.CDLL("libwayland-client.so.0")
    except OSError:
        return None
    try:
        lib.wl_display_connect.restype = ctypes.c_void_p
        lib.wl_display_connect.argtypes = [ctypes.c_char_p]
        lib.wl_display_disconnect.restype = None
        lib.wl_display_disconnect.argtypes = [ctypes.c_void_p]
        lib.wl_display_roundtrip.restype = ctypes.c_int
        lib.wl_display_roundtrip.argtypes = [ctypes.c_void_p]
        lib.wl_proxy_marshal_flags.restype = ctypes.c_void_p
        lib.wl_proxy_marshal_flags.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_WlInterface),
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        lib.wl_proxy_get_version.restype = ctypes.c_uint32
        lib.wl_proxy_get_version.argtypes = [ctypes.c_void_p]
        lib.wl_proxy_add_listener.restype = ctypes.c_int
        lib.wl_proxy_add_listener.argtypes = [ctypes.c_void_p,
                                             ctypes.c_void_p,
                                             ctypes.c_void_p]
        registry_interface = _WlInterface.in_dll(lib, "wl_registry_interface")
    except (AttributeError, ValueError):
        return None
    display = lib.wl_display_connect(
        display_name.encode() if display_name else None)
    if not display:
        return None
    names: set[str] = set()

    def on_global(_data, _registry, _name, interface, _version):
        if interface:
            names.add(interface.decode("utf-8", "replace"))

    def on_remove(_data, _registry, _name):
        pass

    listener = _WlRegistryListener(_WL_GLOBAL_FN(on_global),
                                   _WL_REMOVE_FN(on_remove))
    try:
        version = lib.wl_proxy_get_version(display)
        registry = lib.wl_proxy_marshal_flags(
            display, _WL_DISPLAY_GET_REGISTRY,
            ctypes.byref(registry_interface), version, 0, None)
        if not registry:
            return None
        if lib.wl_proxy_add_listener(
                registry, ctypes.cast(ctypes.byref(listener),
                                      ctypes.c_void_p), None) < 0:
            return None
        if lib.wl_display_roundtrip(display) < 0:
            return None
    finally:
        lib.wl_display_disconnect(display)
    return names


# ---------------------------------------------------------------------------
# capability detection and the overlay plan
# ---------------------------------------------------------------------------

def _qt_plugin_path(relative: str) -> Optional[str]:
    """Absolute path of a Qt plugin shipped with this PySide6/Qt, if any."""
    try:
        from PySide6.QtCore import QLibraryInfo
        base = QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath)
    except Exception:  # noqa: BLE001 - Qt is optional for this module
        return None
    path = os.path.join(base, relative)
    return path if os.path.exists(path) else None


def layer_shell_plugin_available() -> bool:
    """QtWayland's wlr-layer-shell shell integration is installed."""
    return _qt_plugin_path(
        os.path.join("wayland-shell-integration", "liblayer-shell.so")) \
        is not None


def layer_shell_library_available() -> bool:
    """LayerShellQt's C++ interface library can be loaded and exposes the
    ``Window::get`` entry point this module binds."""
    return LayerShellBackend().available()


def layer_shell_available(
        environ: Mapping[str, str] | None = None,
        globals_provider: Callable[[], Optional[set[str]]] | None = None
        ) -> bool:
    """All three legs present: compositor protocol, Qt plugin, Qt library."""
    env = os.environ if environ is None else environ
    if not layer_shell_plugin_available() or not layer_shell_library_available():
        return False
    provider = globals_provider or (
        lambda: wayland_globals(env.get("WAYLAND_DISPLAY") or None))
    globals_ = provider()
    return bool(globals_) and "zwlr_layer_shell_v1" in globals_


def _platform_name(environ: Mapping[str, str]) -> str:
    """Which Qt platform plugin this process will use: wayland/xcb/other.

    An explicit ``QT_QPA_PLATFORM`` wins (it is what Qt itself honours); with
    none set, a reachable Wayland socket is preferred over X11 for the helper,
    because only Wayland can put it above a fullscreen game.
    """
    explicit = str(environ.get("QT_QPA_PLATFORM") or "").strip()
    if explicit:
        name = explicit.split(":")[0].split(",")[0].strip().lower()
        if name.startswith("wayland"):
            return "wayland"
        if name in ("xcb", "x11"):
            return "x11"
        return name or "other"
    if environ.get("WAYLAND_DISPLAY") or environ.get("WAYLAND_SOCKET"):
        return "wayland"
    if environ.get("DISPLAY"):
        return "x11"
    return "other"


@dataclass
class OverlayPlan:
    """Decision taken before QApplication: platform, mode and geometry."""

    platform: str = "other"        # wayland | x11 | other
    mode: str = "normal"           # layer | bypass | normal
    margin: int = DEFAULT_MARGIN
    reason: str = ""
    env_set: dict[str, str] = field(default_factory=dict)

    def describe(self) -> str:
        return (f"platform={self.platform} mode={self.mode} "
                f"margin={self.margin} reason={self.reason}")


def _margin_from_env(environ: Mapping[str, str]) -> int:
    raw = str(environ.get(MARGIN_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_MARGIN
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MARGIN
    return max(0, min(value, 4096))


def plan_for_environment(
        environ: Mapping[str, str] | None = None,
        globals_provider: Callable[[], Optional[set[str]]] | None = None
        ) -> OverlayPlan:
    """Decide the overlay mode for ``environ`` without changing anything."""
    env = os.environ if environ is None else environ
    forced = str(env.get(SHELL_ENV, "auto") or "auto").strip().lower()
    platform = _platform_name(env)
    margin = _margin_from_env(env)
    plan = OverlayPlan(platform=platform, margin=margin)

    if forced in ("normal", "off", "window", "plain"):
        plan.reason = f"{SHELL_ENV}={forced}"
        return plan
    if platform == "wayland":
        if forced in ("auto", "layer", "wayland", ""):
            if layer_shell_available(env, globals_provider):
                plan.mode = "layer"
                plan.reason = "wayland + zwlr_layer_shell_v1 + Qt layer-shell"
                if not env.get("QT_WAYLAND_SHELL_INTEGRATION"):
                    plan.env_set["QT_WAYLAND_SHELL_INTEGRATION"] = "layer-shell"
                if not env.get("QT_QPA_PLATFORM"):
                    plan.env_set["QT_QPA_PLATFORM"] = "wayland"
                return plan
            plan.reason = "wayland without layer-shell support"
            return plan
        plan.reason = f"{SHELL_ENV}={forced} on wayland"
        return plan
    if platform == "x11":
        if forced in ("auto", "bypass", "x11", "override-redirect", ""):
            plan.mode = "bypass"
            plan.reason = "x11 override-redirect above fullscreen"
        else:
            plan.reason = f"{SHELL_ENV}={forced} on x11"
        return plan
    plan.reason = "no wayland or x11 display"
    return plan


def prepare_environment(environ: Mapping[str, str] | None = None,
                        globals_provider: Callable[[], Optional[set[str]]]
                        | None = None) -> OverlayPlan:
    """Decide the mode and export what Qt must see before QApplication.

    Mutates ``environ`` (default ``os.environ``) with the plan's ``env_set``
    entries.  Call once, before constructing ``QApplication``.
    """
    env = os.environ if environ is None else environ
    plan = plan_for_environment(env, globals_provider)
    for key, value in plan.env_set.items():
        env[key] = value
    return plan


# ---------------------------------------------------------------------------
# LayerShellQt through ctypes (C++ has no C entry point)
# ---------------------------------------------------------------------------

def _set_signature(fn: Any, restype: Any, argtypes: Iterable[Any]) -> None:
    """Set a ctypes prototype; silently skip non-ctypes (test) callables."""
    try:
        fn.restype = restype
        fn.argtypes = list(argtypes)
    except (AttributeError, TypeError):
        pass


class LayerShellBackend:
    """Thin, failure-tolerant binding to ``LayerShellQt::Window``.

    ``library`` is injectable for tests; the real one is loaded from
    ``libLayerShellQtInterface``.  Every setter is optional: a symbol missing
    in an older/newer LayerShellQt is skipped and reported.
    """

    def __init__(self, library: Any = None, symbol_scan: Any = None):
        self._lib = library
        self._symbol_scan = symbol_scan
        self._bound: dict[str, Any] = {}
        self.error = ""
        if library is None:
            self._lib = self._load_library()
        if self._lib is not None:
            self._bind()

    @staticmethod
    def _load_library() -> Any:
        for name in _LAYER_LIBRARY_NAMES:
            try:
                return ctypes.CDLL(name)
            except OSError:
                continue
        found = ctypes.util.find_library("LayerShellQtInterface")
        if found:
            try:
                return ctypes.CDLL(found)
            except OSError:
                pass
        return None

    def _bind(self) -> None:
        for key, candidates in _LAYER_SYMBOLS.items():
            fn = None
            for name in candidates:
                try:
                    fn = getattr(self._lib, name)
                    break
                except AttributeError:
                    continue
            if fn is None and self._symbol_scan is not None:
                fn = self._symbol_scan(key)
            if fn is not None:
                self._bound[key] = fn
        if "get" not in self._bound:
            self.error = "LayerShellQt::Window::get not found"

    def available(self) -> bool:
        return "get" in self._bound

    def settings_applied(self) -> list[str]:
        return sorted(k for k in self._bound if k != "get")

    def apply(self, qwindow_ptr: int, *, margin: int = DEFAULT_MARGIN,
              anchors: int = ANCHOR_TOP | ANCHOR_LEFT) -> dict[str, Any]:
        """Make the QWindow a layer surface; returns what was applied."""
        report: dict[str, Any] = {"ok": False, "applied": [], "skipped": [],
                                  "error": self.error}
        if not self.available() or not qwindow_ptr:
            return report
        get = self._bound["get"]
        _set_signature(get, ctypes.c_void_p, [ctypes.c_void_p])
        obj = get(ctypes.c_void_p(int(qwindow_ptr)))
        if not obj:
            report["error"] = "LayerShellQt::Window::get returned null"
            return report

        def call(key: str, *args: Any) -> bool:
            fn = self._bound.get(key)
            if fn is None:
                report["skipped"].append(key)
                return False
            _set_signature(fn, None, [ctypes.c_void_p] + [type(a) for a in args])
            fn(ctypes.c_void_p(obj), *args)
            report["applied"].append(key)
            return True

        call("set_layer", ctypes.c_int(LAYER_OVERLAY))
        call("set_anchors", ctypes.c_int(int(anchors)))
        call("set_keyboard_interactivity",
             ctypes.c_int(KEYBOARD_ON_DEMAND))
        call("set_exclusive_zone", ctypes.c_int(0))
        margins = QMargins(int(margin), int(margin), 0, 0)
        if "set_margins" in self._bound:
            fn = self._bound["set_margins"]
            _set_signature(fn, None, [ctypes.c_void_p,
                                      ctypes.POINTER(QMargins)])
            fn(ctypes.c_void_p(obj), ctypes.byref(margins))
            report["applied"].append("set_margins")
        else:
            report["skipped"].append("set_margins")
        call("set_activate_on_show", ctypes.c_bool(False))
        call("set_wants_to_be_on_active_screen", ctypes.c_bool(True))
        report["ok"] = "set_layer" in report["applied"] \
            and "set_anchors" in report["applied"] \
            and "set_keyboard_interactivity" in report["applied"]
        return report


def qwindow_pointer(window: Any) -> int:
    """Raw ``QWindow*`` for a QWidget/QWindow, 0 when unavailable."""
    try:
        qwindow = window.windowHandle() if hasattr(window, "windowHandle") \
            else window
        if qwindow is None and hasattr(window, "winId"):
            window.winId()          # creates the native QWindow
            qwindow = window.windowHandle()
        if qwindow is None:
            return 0
        import shiboken6
        return int(shiboken6.getCppPointer(qwindow)[0])
    except Exception:  # noqa: BLE001 - overlay tuning is best effort
        return 0


# ---------------------------------------------------------------------------
# X11: override-redirect click-to-focus
# ---------------------------------------------------------------------------

class X11FocusBackend:
    """``XSetInputFocus``/``XRaiseWindow`` for an override-redirect window."""

    REVERT_TO_POINTER_ROOT = 1
    POINTER_ROOT = 1

    def __init__(self, library: Any = None):
        if library is None:
            library = ctypes.CDLL("libX11.so.6")
        self._lib = library
        _set_signature(self._lib.XSetInputFocus, ctypes.c_int,
                       [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                        ctypes.c_ulong])
        _set_signature(self._lib.XRaiseWindow, ctypes.c_int,
                       [ctypes.c_void_p, ctypes.c_ulong])
        _set_signature(self._lib.XFlush, ctypes.c_int, [ctypes.c_void_p])

    @staticmethod
    def display_pointer() -> int:
        """The process's Xlib ``Display*`` from Qt's own connection."""
        try:
            from PySide6.QtGui import QGuiApplication, QNativeInterface
            app = QGuiApplication.instance()
            if app is None or app.platformName() != "xcb":
                return 0
            try:
                # PySide6 >= 6.9 exposes the interface selected by the
                # platform with no argument; older bindings take the class.
                iface = app.nativeInterface(QNativeInterface.QX11Application)
            except TypeError:
                iface = app.nativeInterface()
            if iface is None:
                return 0
            return int(iface.display() or 0)
        except Exception:  # noqa: BLE001
            return 0

    def focus(self, window: Any) -> bool:
        display = self.display_pointer()
        if not display:
            return False
        try:
            wid = int(window.winId())
        except Exception:  # noqa: BLE001
            return False
        if not wid:
            return False
        self._lib.XRaiseWindow(ctypes.c_void_p(display), ctypes.c_ulong(wid))
        self._lib.XSetInputFocus(ctypes.c_void_p(display), ctypes.c_ulong(wid),
                                 self.REVERT_TO_POINTER_ROOT, 0)
        self._lib.XFlush(ctypes.c_void_p(display))
        return True

    def release(self) -> bool:
        """Hand the keyboard back to whatever is under the pointer."""
        display = self.display_pointer()
        if not display:
            return False
        self._lib.XSetInputFocus(ctypes.c_void_p(display),
                                 ctypes.c_ulong(self.POINTER_ROOT),
                                 self.REVERT_TO_POINTER_ROOT, 0)
        self._lib.XFlush(ctypes.c_void_p(display))
        return True


def _effective_platform_name(platform_name: Optional[str]) -> str:
    if platform_name is not None:
        return platform_name
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.platformName()


def focus_on_click(window: Any, *, backend: Any = None,
                   platform_name: str | None = None) -> bool:
    """Give the helper keyboard focus after a click, when the WM will not.

    Only override-redirect X11 windows need this; a managed window is
    focused by its window manager and a Wayland layer surface is focused by
    the compositor (``keyboard_interactivity = on_demand``).
    """
    try:
        from PySide6.QtCore import Qt
    except Exception:  # noqa: BLE001
        return False
    if _effective_platform_name(platform_name) != "xcb":
        return False
    if not (window.windowFlags() & Qt.WindowType.X11BypassWindowManagerHint):
        return False
    try:
        ok = bool((backend or X11FocusBackend()).focus(window))
    except Exception:  # noqa: BLE001 - never break the window over focus
        return False
    if ok:
        try:
            window._agdx_overlay_x11_focused = True
        except Exception:  # noqa: BLE001
            pass
    return ok


def release_focus_if_idle(window: Any, *, backend: Any = None,
                         platform_name: str | None = None) -> bool:
    """Return X11 focus to the pointer when the helper no longer needs it.

    An override-redirect window keeps X input focus until it gives it back;
    the window manager deliberately does not steal focus from unmanaged
    windows (they may be menus).  Called while idle (no composer, no PTT) and
    with the pointer outside the helper, this restores normal play -- the
    game under the pointer receives the keyboard again.  It is a focus hand
    back, not a grab: nothing is captured while the helper is being used.
    """
    try:
        from PySide6.QtCore import Qt
    except Exception:  # noqa: BLE001
        return False
    if _effective_platform_name(platform_name) != "xcb":
        return False
    if not (window.windowFlags() & Qt.WindowType.X11BypassWindowManagerHint):
        return False
    if not getattr(window, "_agdx_overlay_x11_focused", False):
        return False
    try:
        if window.underMouse() or not window.isVisible():
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        ok = bool((backend or X11FocusBackend()).release())
    except Exception:  # noqa: BLE001
        return False
    if ok:
        try:
            window._agdx_overlay_x11_focused = False
        except Exception:  # noqa: BLE001
            pass
    return ok


# ---------------------------------------------------------------------------
# applying the plan to a real window
# ---------------------------------------------------------------------------

def _qt_flags(mode: str) -> Any:
    from PySide6.QtCore import Qt
    flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
    if mode in ("bypass", "normal"):
        flags |= Qt.WindowType.WindowStaysOnTopHint
    if mode == "bypass":
        flags |= Qt.WindowType.X11BypassWindowManagerHint
    return flags


def configure_window(window: Any, plan: OverlayPlan | None = None, *,
                     layer_backend: Any = None) -> dict[str, Any]:
    """Apply ``plan`` to an existing QWidget (call before ``show()``).

    Returns a report dict for the log line: mode, what layer settings were
    applied and whether clicks will set X11 focus.
    """
    if plan is None:
        plan = plan_for_environment()
    report: dict[str, Any] = {"platform": plan.platform, "mode": plan.mode,
                              "margin": plan.margin, "reason": plan.reason,
                              "layer": None, "click_focus": False,
                              "error": ""}
    try:
        window.setWindowFlags(_qt_flags(plan.mode))
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"setWindowFlags: {exc}"
        return report
    if plan.platform == "wayland" and plan.mode == "layer":
        backend = layer_backend or LayerShellBackend()
        pointer = qwindow_pointer(window)
        layer = backend.apply(pointer, margin=plan.margin)
        report["layer"] = layer
        if not layer.get("ok"):
            report["error"] = layer.get("error") or "layer settings incomplete"
    if plan.mode == "bypass":
        # The click handler asks focus_on_click(); record whether it can work.
        try:
            from PySide6.QtGui import QGuiApplication
            report["click_focus"] = QGuiApplication.platformName() == "xcb"
        except Exception:  # noqa: BLE001
            report["click_focus"] = False
    return report


def describe_report(report: Mapping[str, Any]) -> str:
    """One-line summary for the helper's stderr log."""
    parts = [f"platform={report.get('platform')}",
             f"mode={report.get('mode')}",
             f"margin={report.get('margin')}"]
    layer = report.get("layer")
    if layer:
        parts.append("layer=" + ("/".join(layer.get("applied") or [])
                                 or "none"))
        if layer.get("skipped"):
            parts.append("skipped=" + "/".join(layer["skipped"]))
    if report.get("click_focus"):
        parts.append("click-focus=x11")
    if report.get("reason"):
        parts.append(f"({report['reason']})")
    if report.get("error"):
        parts.append(f"error={report['error']}")
    return "overlay shell: " + " ".join(parts)
