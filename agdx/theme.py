"""Arcade GDX's visual language: the look of the game applied to its own windows.

The colours are cues taken from the game's own screens and measured from
retained captures (title, attract, character select and race frames):

  * azure sky        #18a8f8 / #2898f8  (race scene, character select)
  * Mario red        #e80818 / #c80808  (logo, attract bumper)
  * item yellow      #f8e808 / #f8d808  (attract bumper, HUD accents)
  * cloud white      #f8f8f8 / #d8f8f8  (title paper, highlights)
  * cabinet navy     #242454 / #24246c  (attract background)

None of the game's art or fonts are shipped in this repository.  The palette
above is a set of colour cues; the only game-derived asset ever loaded is a
TrueType/OpenType font found in the player's own game folder at runtime, and
a plain sans fallback is used when there is none.

Everything here is plain Qt (stylesheets + a little QPainter): no new
dependency, no image file.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QIcon, QLinearGradient,
                          QPainter, QPainterPath, QPalette, QPen, QPolygonF)
from PySide6.QtWidgets import QFrame

# --------------------------------------------------------------------- tokens
class C:
    """Colour tokens (hex strings so they are easy to test and to reuse in QSS)."""

    # backdrop: the attract screen's navy, darkened for a desktop window
    BG = "#0e1226"
    BG_ALT = "#11172e"
    SURFACE = "#161c38"
    SURFACE_ALT = "#1d2547"
    SURFACE_HOVER = "#25305a"
    INK = "#121731"
    BORDER = "#2c3866"
    BORDER_STRONG = "#3d4c85"
    # text
    TEXT = "#f2f5ff"
    MUTED = "#aab4d8"
    FAINT = "#7d88b0"
    # the game's accents
    RED = "#e8102a"
    RED_HOVER = "#ff2d43"
    RED_PRESSED = "#bd0a20"
    BLUE = "#1e9df8"
    BLUE_HOVER = "#4ab4ff"
    YELLOW = "#ffd21e"
    GREEN = "#3ddc84"
    ORANGE = "#ff9f1a"
    CYAN = "#7be8ff"
    WHITE = "#ffffff"
    BLACK = "#05060d"


class T:
    """Type scale in pixels."""

    DISPLAY = 26
    H1 = 21
    H2 = 16
    BODY = 13
    SMALL = 11
    TINY = 10
    MONO = 11


class M:
    """Spacing, radii and borders."""

    GAP = 8
    PAD = 12
    PAD_LG = 18
    RADIUS = 8
    RADIUS_LG = 12
    BORDER = 1
    FOCUS = 2


# The game's UI is a chunky rounded sans; these are the fallbacks, in order,
# and the first one installed wins.  A font from the player's game folder, when
# one can be loaded, comes before all of them.
DISPLAY_STACK = ("Baloo 2", "Fredoka", "Fredoka One", "Nunito", "Cantarell",
                 "Fira Sans", "Adwaita Sans", "DejaVu Sans")
MONO_STACK = ("JetBrains Mono", "FantasqueSansM Nerd Font Mono", "DejaVu Sans Mono",
              "Liberation Mono", "Noto Sans Mono", "monospace")
FONT_EXTS = (".ttf", ".otf", ".ttc")


def _available_family(stack):
    try:
        families = set(QFontDatabase.families())
    except Exception:            # no QApplication yet
        return stack[-1]
    for name in stack:
        if name in families:
            return name
    return stack[-1]


def display_family():
    return _available_family(DISPLAY_STACK)


def mono_family():
    return _available_family(MONO_STACK)


# ------------------------------------------------------------------ runtime assets
def font_files(folder, limit=40):
    """TrueType/OpenType files in the player's game folder, bounded walk.

    The game ships its own bitmap fonts (.bfnt + .dds), which Qt cannot use;
    this only picks up real TTF/OTF files the player's copy happens to have,
    and never writes anything."""
    found = []
    if not folder or not os.path.isdir(folder):
        return found
    base_depth = folder.rstrip(os.sep).count(os.sep)
    for root, dirs, names in os.walk(folder):
        if root.count(os.sep) - base_depth >= 4:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d not in ("pfx", "cache", ".git")]
        for name in sorted(names):
            if name.lower().endswith(FONT_EXTS):
                found.append(os.path.join(root, name))
                if len(found) >= limit:
                    return found
    return found


def load_game_fonts(folders):
    """Register TTF/OTF files found under ``folders``; returns the family names.

    A malformed or unreadable file is skipped: the caller keeps the fallback
    stack.  Nothing is copied out of the game folder."""
    families = []
    seen = set()
    if isinstance(folders, str):
        folders = [folders]
    for folder in folders or ():
        for path in font_files(folder):
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            try:
                font_id = QFontDatabase.addApplicationFont(path)
                if font_id < 0:
                    continue
                for family in QFontDatabase.applicationFontFamilies(font_id):
                    if family and family not in families:
                        families.append(family)
            except Exception:
                continue
    return families


def app_icon():
    """The project's own icon (packaging/arcadegdx.png), when installed."""
    from . import paths
    path = os.path.join(paths.INSTALL, "arcadegdx.png")
    return QIcon(path) if os.path.exists(path) else QIcon()


# --------------------------------------------------------------------- styles
def _palette():
    pal = QPalette()
    for role, colour in (
            (QPalette.Window, C.BG), (QPalette.WindowText, C.TEXT),
            (QPalette.Base, C.INK), (QPalette.AlternateBase, C.SURFACE_ALT),
            (QPalette.Text, C.TEXT), (QPalette.Button, C.SURFACE_HOVER),
            (QPalette.ButtonText, C.TEXT), (QPalette.Highlight, C.RED),
            (QPalette.HighlightedText, C.WHITE),
            (QPalette.ToolTipBase, C.SURFACE_ALT), (QPalette.ToolTipText, C.TEXT),
            (QPalette.Link, C.BLUE), (QPalette.BrightText, C.YELLOW)):
        pal.setColor(role, QColor(colour))
    pal.setColor(QPalette.PlaceholderText, QColor(C.FAINT))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(C.FAINT))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(C.FAINT))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(C.FAINT))
    return pal


def qss(display=None, body=None, mono=None):
    """The global stylesheet built from the tokens above.

    ``display`` is used for headings, tabs and buttons (a font from the
    player's game folder leads there); ``body`` for everything else, so a
    decorative game face never makes long text unreadable."""
    d = display or display_family()
    f = body or display_family()
    m = mono or mono_family()
    return f"""
/* ---------------------------------------------------------------- base */
QWidget {{ color: {C.TEXT}; font-family: "{f}"; font-size: {T.BODY}px; }}
QMainWindow, QDialog {{ background: {C.BG}; }}
QMessageBox {{ background: {C.SURFACE}; }}
QWidget#page {{ background: transparent; }}
QWidget:disabled {{ color: {C.FAINT}; }}
QLabel {{ background: transparent; }}
QLabel[role="h1"] {{ font-family: "{d}"; font-size: {T.H1}px; font-weight: 800; color: {C.WHITE}; }}
QLabel[role="h2"] {{ font-family: "{d}"; font-size: {T.H2}px; font-weight: 700; color: {C.WHITE}; }}
QLabel[role="display"] {{ font-family: "{d}"; font-size: {T.DISPLAY}px; font-weight: 800; color: {C.WHITE}; }}
QLabel[role="subtitle"] {{ font-size: {T.BODY}px; color: {C.MUTED}; }}
QLabel[role="muted"] {{ color: {C.MUTED}; }}
QLabel[role="faint"] {{ color: {C.FAINT}; font-size: {T.SMALL}px; }}
QLabel[role="accent"] {{ color: {C.YELLOW}; font-weight: 700; }}
QLabel[role="ok"] {{ color: {C.GREEN}; font-weight: 700; }}
QLabel[role="warn"] {{ color: {C.ORANGE}; font-weight: 700; }}
QLabel[role="popupTitle"] {{ font-family: "{d}"; font-size: {T.H1}px; font-weight: 800; color: {C.WHITE}; }}
QLabel[role="badge"] {{ background: {C.SURFACE_HOVER}; color: {C.CYAN}; border: 1px solid {C.BORDER_STRONG};
    border-radius: {M.RADIUS}px; padding: 2px 8px; font-size: {T.SMALL}px; font-weight: 700; }}

/* ---------------------------------------------------------------- frames */
QFrame[role="card"] {{ background: {C.SURFACE}; border: {M.BORDER}px solid {C.BORDER};
    border-radius: {M.RADIUS_LG}px; }}
QFrame[role="strip"] {{ background: {C.SURFACE_ALT}; border: none; border-radius: {M.RADIUS}px; }}
QFrame[role="rule"] {{ background: {C.BORDER}; border: none; max-height: 1px; min-height: 1px; }}
QGroupBox {{ border: {M.BORDER}px solid {C.BORDER}; border-radius: 10px; margin-top: 14px;
    padding: 10px 10px 8px 10px; background: {C.SURFACE}; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px;
    color: {C.YELLOW}; font-family: "{d}"; font-weight: 800; }}

/* ---------------------------------------------------------------- tabs */
QTabWidget::pane {{ border: {M.BORDER}px solid {C.BORDER}; border-radius: 10px;
    background: {C.BG_ALT}; top: -1px; }}
QTabBar::tab {{ background: {C.SURFACE}; color: {C.MUTED}; padding: 8px 16px; margin-right: 3px;
    border: {M.BORDER}px solid {C.BORDER}; border-bottom: none; font-family: "{d}";
    border-top-left-radius: {M.RADIUS}px; border-top-right-radius: {M.RADIUS}px; font-weight: 700; }}
QTabBar::tab:selected {{ background: {C.SURFACE_ALT}; color: {C.WHITE}; border-top: 3px solid {C.RED}; }}
QTabBar::tab:hover:!selected {{ background: {C.SURFACE_HOVER}; color: {C.WHITE}; }}

/* ---------------------------------------------------------------- buttons */
QPushButton {{ background: {C.SURFACE_HOVER}; border: {M.BORDER}px solid {C.BORDER_STRONG};
    border-radius: {M.RADIUS}px; padding: 6px 14px; color: {C.TEXT}; font-family: "{d}"; font-weight: 600; }}
QPushButton:hover {{ background: #2b3768; border-color: {C.BLUE_HOVER}; }}
QPushButton:pressed {{ background: {C.SURFACE}; }}
QPushButton:focus {{ border: {M.FOCUS}px solid {C.YELLOW}; }}
QPushButton:disabled {{ background: #171d36; border-color: #252e52; color: {C.FAINT}; }}
QPushButton[primary="true"] {{ background: {C.RED}; border-color: {C.RED_HOVER}; color: {C.WHITE};
    font-weight: 800; }}
QPushButton[primary="true"]:hover {{ background: {C.RED_HOVER}; }}
QPushButton[primary="true"]:pressed {{ background: {C.RED_PRESSED}; }}
QPushButton[primary="true"]:disabled {{ background: #3a1620; border-color: #55202c; color: {C.FAINT}; }}
QPushButton[danger="true"] {{ background: #6e1222; border-color: {C.RED}; }}
QPushButton[danger="true"]:hover {{ background: {C.RED}; }}
QPushButton[ghost="true"] {{ background: transparent; border: {M.BORDER}px solid {C.BORDER}; }}
QPushButton[ghost="true"]:hover {{ border-color: {C.BLUE}; background: {C.SURFACE}; }}
QPushButton[big="true"] {{ font-size: 16px; padding: 10px 18px; border-radius: 10px; }}
QToolButton {{ background: {C.SURFACE_ALT}; border: {M.BORDER}px solid {C.BORDER_STRONG};
    border-radius: 10px; padding: 3px 8px; }}
QToolButton:hover {{ border-color: {C.RED}; background: {C.SURFACE_HOVER}; }}

/* ---------------------------------------------------------------- inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit, QListWidget {{
    background: {C.INK}; border: {M.BORDER}px solid {C.BORDER}; border-radius: 7px;
    padding: 4px 8px; selection-background-color: {C.RED}; selection-color: {C.WHITE}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus, QListWidget:focus {{ border: {M.FOCUS}px solid {C.YELLOW}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {C.FAINT}; background: #141a30; }}
QPlainTextEdit[mono="true"], QTextEdit[mono="true"] {{ font-family: "{m}"; font-size: {T.MONO}px; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView {{ background: {C.SURFACE_ALT}; border: 1px solid {C.BORDER_STRONG};
    selection-background-color: {C.RED}; selection-color: {C.WHITE}; outline: 0; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; background: {C.SURFACE_HOVER};
    border: none; border-radius: 3px; margin: 1px; }}

/* ---------------------------------------------------------------- choices */
QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: {M.BORDER}px solid {C.BORDER_STRONG};
    border-radius: 4px; background: {C.INK}; }}
QCheckBox::indicator:checked {{ background: {C.RED}; border-color: {C.RED_HOVER}; }}
QCheckBox::indicator:hover {{ border-color: {C.YELLOW}; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: {M.BORDER}px solid {C.BORDER_STRONG};
    border-radius: 8px; background: {C.INK}; }}
QRadioButton::indicator:checked {{ background: {C.YELLOW}; border-color: {C.YELLOW}; }}

/* ---------------------------------------------------------------- sliders */
QSlider::groove:horizontal {{ height: 6px; background: {C.SURFACE_HOVER}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {C.RED}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
    background: {C.YELLOW}; border: 2px solid {C.BG}; }}
QSlider::handle:horizontal:hover {{ background: {C.WHITE}; }}

/* ---------------------------------------------------------------- progress */
QProgressBar {{ background: {C.INK}; border: {M.BORDER}px solid {C.BORDER}; border-radius: 7px;
    text-align: center; color: {C.TEXT}; min-height: 14px; }}
QProgressBar::chunk {{ background: {C.RED}; border-radius: 6px; }}

/* ---------------------------------------------------------------- lists */
QListWidget {{ padding: 4px; }}
QListWidget[big="true"] {{ font-size: 16px; }}
QListWidget[big="true"]::item {{ padding: 8px; }}
QListWidget::item {{ padding: 6px; border-radius: 6px; }}
QListWidget::item:hover {{ background: {C.SURFACE_HOVER}; }}
QListWidget::item:selected {{ background: {C.RED}; color: {C.WHITE}; }}
QListView {{ background: {C.INK}; border: 1px solid {C.BORDER}; }}

/* ---------------------------------------------------------------- scroll */
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {C.BORDER_STRONG}; min-height: 24px; border-radius: 5px; }}
QScrollBar::handle:vertical:hover {{ background: {C.BLUE}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {C.BORDER_STRONG}; min-width: 24px; border-radius: 5px; }}
QScrollBar::handle:horizontal:hover {{ background: {C.BLUE}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------------------------------------------------------------- popups */
QToolTip {{ background: {C.SURFACE_ALT}; color: {C.TEXT}; border: 1px solid {C.BORDER_STRONG};
    padding: 4px 6px; border-radius: 6px; }}
QMenu {{ background: {C.SURFACE_ALT}; border: 1px solid {C.BORDER_STRONG}; padding: 4px; }}
QMenu::item {{ padding: 5px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: {C.RED}; color: {C.WHITE}; }}
QStatusBar {{ background: {C.INK}; color: {C.MUTED}; }}
QDialog#gamePopup {{ background: {C.SURFACE}; border: 2px solid {C.RED};
    border-radius: {M.RADIUS_LG}px; }}
QProgressDialog {{ background: {C.SURFACE}; }}
"""


def chat_overlay_qss():
    """Stylesheet for the always-on-top chat helper window (a translucent panel)."""
    return (
        f"QWidget#chatOverlay {{ background: rgba(14,18,38,235); border: 2px solid {C.RED};"
        f" border-radius: 12px; }}"
        f"QLabel {{ background: transparent; border: none; color: {C.TEXT}; }}"
        f"QLabel#chatHeader {{ color: {C.YELLOW}; font-weight: 800; font-size: 13px; }}"
        f"QLabel#chatStatus {{ color: {C.MUTED}; font-size: 11px; }}")


def apply_theme(app, game_dirs=None):
    """Install the theme on ``app`` (Fusion + palette + stylesheet + fonts).

    ``game_dirs`` are folders of the player's own game copy (never this repo):
    a TTF/OTF found there is loaded at runtime.  Returns a small info dict
    (also useful in tests): the resolved families and the loaded game fonts."""
    app.setStyle("Fusion")
    families = load_game_fonts(game_dirs or ())
    # A font from the player's own game folder leads the heading/tab/button
    # face; body text keeps the readable fallback.
    display = families[0] if families else display_family()
    body = display_family()
    app.setPalette(_palette())
    font = QFont(body, 10)
    font.setStyleStrategy(QFont.PreferAntialias)
    app.setFont(font)
    app.setStyleSheet(qss(display, body, mono_family()))
    icon = app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    return {"display_family": display, "body_family": body,
            "mono_family": mono_family(), "game_fonts": families}


def role(widget, name):
    """Tag a widget for the stylesheet (``QLabel[role="h1"]`` etc.)."""
    widget.setProperty("role", name)
    return widget


# ------------------------------------------------------------------ painted bits
def _rounded(rect, radius):
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


class Banner(QFrame):
    """Header panel painted like the game's attract screen.

    Azure sky fading to cabinet navy, white speed stripes and a checkered
    strip along the bottom -- all painted, no game art.  Put labels in its
    layout; the paint happens behind them."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("banner")
        self.setMinimumHeight(84)
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, event):  # noqa: N802 - Qt override name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = _rounded(rect, 14)
        painter.setClipPath(path)
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0.0, QColor("#1b4fa8"))
        gradient.setColorAt(0.55, QColor("#12305f"))
        gradient.setColorAt(1.0, QColor("#0d1530"))
        painter.fillPath(path, gradient)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(255, 255, 255, 16))
        step = max(26.0, rect.width() / 26.0)
        for i in range(18):
            x = rect.width() * 0.5 + i * step
            painter.drawPolygon(QPolygonF([
                QPointF(x, rect.top()), QPointF(x + step * 0.45, rect.top()),
                QPointF(x - step * 0.55, rect.bottom()), QPointF(x - step, rect.bottom())]))

        cell = 11.0
        painter.setBrush(QColor(255, 255, 255, 28))
        y = rect.bottom() - cell * 2
        row = 0
        while y < rect.bottom():
            x = rect.left() + (cell if row % 2 else 0)
            while x < rect.right():
                painter.drawRect(QRectF(x, y, cell, cell))
                x += cell * 2
            y += cell
            row += 1

        painter.setBrush(QColor(C.RED))
        painter.drawRoundedRect(QRectF(rect.left() + 14, rect.top() + 16, 5,
                                      rect.height() - 44), 2.5, 2.5)
        painter.setPen(QPen(QColor(C.BORDER_STRONG), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
