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
