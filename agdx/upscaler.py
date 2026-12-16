"""[Video] Upscaler: the filter gamescope uses when it scales the game to the monitor.

The game keeps rendering at [Video] CustomResolution; gamescope (started by
play.py on Linux) scales that picture to the screen. This setting only picks
the filter for that scale:

    off  - gamescope's plain fit (bilinear, the default)
    fsr1 - AMD FidelityFX Super Resolution 1.0 (EASU + RCAS)
    nis  - NVIDIA Image Scaling
    sgsr - Snapdragon Game Super Resolution 1 with RCAS

FSR 3 / FSR 4 / frame generation are deliberately not choices here: they are
temporal upscalers that need depth, motion vectors and a jittered projection
from the renderer. The original Windows executable run under Wine does not
expose those to the launcher; they belong to the main project's native lane.
"""
DEFAULT = "off"
SHARPNESS_DEFAULT = 2
SHARPNESS_MIN = 0
SHARPNESS_MAX = 20

CHOICES = ("off", "fsr1", "nis", "sgsr")
# setting -> gamescope -F filter
FILTERS = {"fsr1": "fsr", "nis": "nis", "sgsr": "sgsr"}
# gamescope filters that take --sharpness
SHARPENED = ("fsr", "nis")


def parse_upscaler(text):
    """Return canonical "off"/"fsr1"/"nis"/"sgsr", or None when invalid.

    Empty/auto/default/none mean off, like the other [Video] fields."""
    if text is None:
        return DEFAULT
    s = str(text).strip().lower()
    if s in ("", "auto", "default", "none"):
        return DEFAULT
    if s in ("fsr", "fsr1", "fsr-1", "fsr_1", "fsr 1"):
        return "fsr1"
    if s in CHOICES:
        return s
    return None


def upscaler_filter(text):
    """gamescope -F filter name for the setting, or None for off/invalid."""
    return FILTERS.get(parse_upscaler(text) or DEFAULT)


def parse_sharpness(text):
    """Return an int in [0, 20]; invalid or absent text uses the default (2)."""
    if text is None:
        return SHARPNESS_DEFAULT
    try:
        value = int(str(text).strip(), 10)
    except (TypeError, ValueError):
        return SHARPNESS_DEFAULT
    return max(SHARPNESS_MIN, min(SHARPNESS_MAX, value))


def gamescope_filter_args(text, sharpness=None):
    """gamescope arguments for the setting: [] when off, else -F plus --sharpness."""
    name = upscaler_filter(text)
    if not name:
        return []
    args = ["-F", name]
    if name in SHARPENED:
        args += ["--sharpness", str(parse_sharpness(sharpness))]
    return args
