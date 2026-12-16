"""Parsing/validation for [Video] CustomResolution (WIDTHxHEIGHT).

The hook (hook/src/video_res.c) applies the same limits; keep both in sync.
"""
DEFAULT_WIDTH = 1360
DEFAULT_HEIGHT = 768
MIN_WIDTH = 320
MIN_HEIGHT = 240
MAX_WIDTH = 7680
MAX_HEIGHT = 4320
MAX_PIXELS = MAX_WIDTH * MAX_HEIGHT
DEFAULT = f"{DEFAULT_WIDTH}x{DEFAULT_HEIGHT}"

# Presets offered by the settings window.  They are plain WxH text because the
# combo box is editable and the field is parsed as written; any other size in
# bounds still works.  The last four are the common 21:9 and 32:9 panels.
PRESETS = (
    DEFAULT,
    "1600x900",
    "1920x1080",
    "2560x1440",
    "3840x2160",
    "2560x1080",   # 21:9
    "3440x1440",   # 21:9
    "3840x1080",   # 32:9
    "5120x1440",   # 32:9
)

# The cabinet screen is 16:9; the 1360x768 design canvas is 0.39% narrower.
REFERENCE_WIDTH = 16
REFERENCE_HEIGHT = 9


def aspect(width, height):
    """Width/height, or 0.0 for a zero/negative height."""
    return width / height if height > 0 else 0.0


def aspect_label(width, height):
    """Nearest common aspect name ("16:9", "21:9", "32:9", "4:3", ...).

    Falls back to a decimal "W:H" for unusual panels.  Marketing names are
    approximate (3440x1440 is 2.39:1 and is sold as 21:9), so a 3% match is
    accepted.
    """
    value = aspect(width, height)
    if value <= 0:
        return "?"
    known = ((32, 9), (21, 9), (16, 9), (16, 10), (5, 4), (4, 3))
    best = min(known, key=lambda r: abs(r[0] / r[1] - value))
    if abs(best[0] / best[1] - value) <= 0.03 * value:
        return f"{best[0]}:{best[1]}"
    return f"{value:.2f}:1"


def fit_fractions(width, height):
    """Fractions (kx, ky) of the frame a centred cabinet 16:9 area occupies.

    Mirrors highres_ui_fit() in hook/src/highres_logic.c: (1, 1) at 16:9,
    (<1, 1) on wider frames (pillarbox) and (1, <1) on taller ones
    (letterbox).  The 2D UI aspect policy uses it; the 3D scene always uses
    the full frame.
    """
    if width <= 0 or height <= 0:
        return 1.0, 1.0
    value = aspect(width, height)
    ref = REFERENCE_WIDTH / REFERENCE_HEIGHT
    if value > ref:
        return ref / value, 1.0
    return 1.0, value / ref


def parse_resolution(text, default=DEFAULT):
    """Return canonical "WxH", the default for empty/auto/default/cabinet, or None if invalid."""
    if text is None:
        return default
    s = str(text).strip()
    low = s.lower()
    if low in ("", "auto", "default", "cabinet"):
        return default
    if low.count("x") != 1:
        return None
    ws, _, hs = low.partition("x")
    if not (ws.isascii() and ws.isdigit() and hs.isascii() and hs.isdigit()):
        return None
    w, h = int(ws, 10), int(hs, 10)
    if not (MIN_WIDTH <= w <= MAX_WIDTH and MIN_HEIGHT <= h <= MAX_HEIGHT and
            w * h <= MAX_PIXELS):
        return None
    return f"{w}x{h}"


def resolution_size(text, default=DEFAULT):
    """Return (width, height), falling back to the default for invalid text."""
    normalized = parse_resolution(text, default=default)
    if normalized is None:
        normalized = parse_resolution(default, default=default) or DEFAULT
    w, h = normalized.split("x", 1)
    return int(w), int(h)
