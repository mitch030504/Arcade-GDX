#!/usr/bin/env python3
"""Design-system tests: tokens, contrast, stylesheet, runtime font fallback.

No game art or font is shipped: the palette is colour cues only and the only
game-derived asset is a TTF/OTF loaded from the player's own game folder.
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    from agdx import theme
except Exception as exc:  # PySide6 is optional for the release CI unit step
    theme = None
    _IMPORT_ERROR = exc


def _rgb(hex_colour):
    h = hex_colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(hex_colour):
    def channel(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in _rgb(hex_colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@unittest.skipIf(theme is None, "PySide6 not installed")
class TokenTests(unittest.TestCase):
    def test_tokens_are_valid_hex_colours(self):
        for name in dir(theme.C):
            if name.isupper():
                value = getattr(theme.C, name)
                self.assertRegex(value, r"^#[0-9a-f]{6}$", name)

    def test_text_contrast_meets_wcag_aa(self):
        # normal text on every surface it is drawn on
        pairs = [(theme.C.TEXT, theme.C.BG), (theme.C.TEXT, theme.C.SURFACE),
                 (theme.C.TEXT, theme.C.SURFACE_ALT), (theme.C.TEXT, theme.C.INK),
                 (theme.C.MUTED, theme.C.BG), (theme.C.MUTED, theme.C.SURFACE),
                 (theme.C.WHITE, theme.C.RED), (theme.C.YELLOW, theme.C.SURFACE),
                 (theme.C.CYAN, theme.C.SURFACE_HOVER)]
        for fg, bg in pairs:
            ratio = contrast(fg, bg)
            self.assertGreaterEqual(ratio, 4.5, f"{fg} on {bg}: {ratio:.2f}")
        # big/bold accents only need 3:1
        self.assertGreaterEqual(contrast(theme.C.RED, theme.C.BG), 3.0)

    def test_focus_ring_is_the_yellow_accent(self):
        self.assertIn(f"border: {theme.M.FOCUS}px solid {theme.C.YELLOW};", theme.qss())

    def test_type_scale_is_ordered(self):
        self.assertLess(theme.T.TINY, theme.T.SMALL)
        self.assertLess(theme.T.SMALL, theme.T.BODY)
        self.assertLess(theme.T.BODY, theme.T.H2)
        self.assertLess(theme.T.H2, theme.T.H1)
        self.assertLess(theme.T.H1, theme.T.DISPLAY)


@unittest.skipIf(theme is None, "PySide6 not installed")
class StylesheetTests(unittest.TestCase):
    def test_qss_covers_every_surface(self):
        text = theme.qss()
        for selector in ("QTabBar::tab:selected", "QPushButton[primary=\"true\"]",
                         "QPushButton:focus", "QLineEdit:focus",
                         "QProgressBar::chunk", "QListWidget::item:selected",
                         "QToolTip", "QDialog#gamePopup", "QPlainTextEdit[mono=\"true\"]"):
            self.assertIn(selector, text)

    def test_chat_overlay_qss_is_the_shared_panel(self):
        text = theme.chat_overlay_qss()
        self.assertIn("QWidget#chatOverlay", text)
        self.assertIn(theme.C.RED, text)
        self.assertIn(theme.C.YELLOW, text)

    def test_fallback_families_exist(self):
        # without a QApplication the last entry of each stack is returned
        self.assertTrue(theme.display_family())
        self.assertTrue(theme.mono_family())


@unittest.skipIf(theme is None, "PySide6 not installed")
class RuntimeAssetTests(unittest.TestCase):
    def test_no_game_font_or_art_is_bundled(self):
        for root, _dirs, names in os.walk(os.path.join(ROOT, "agdx")):
            for name in names:
                self.assertFalse(name.lower().endswith(theme.FONT_EXTS),
                                 f"bundled font: {name}")
                self.assertNotIn(os.path.splitext(name)[1].lower(),
                                 (".png", ".jpg", ".dds", ".pac", ".txbn"), f"bundled art: {name}")

    def test_font_discovery_is_bounded_and_only_finds_font_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Data", "TxtMessage", "font"))
            open(os.path.join(tmp, "Data", "TxtMessage", "font", "font_01.bfnt"), "w").close()
            os.makedirs(os.path.join(tmp, "Data", "ui"))
            open(os.path.join(tmp, "Data", "ui", "menu.otf"), "w").close()
            deep = os.path.join(tmp, "a", "b", "c", "d", "e")
            os.makedirs(deep)
            open(os.path.join(deep, "too-deep.ttf"), "w").close()
            found = theme.font_files(tmp)
            self.assertEqual([os.path.basename(p) for p in found], ["menu.otf"])
            self.assertEqual(theme.font_files(os.path.join(tmp, "missing")), [])

    def test_a_malformed_font_is_skipped_without_crashing(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "broken.ttf"), "wb") as handle:
                handle.write(b"not a font")
            self.assertEqual(theme.load_game_fonts([tmp]), [])


@unittest.skipIf(theme is None, "PySide6 not installed")
class ApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_apply_theme_installs_palette_and_stylesheet(self):
        info = theme.apply_theme(self.app, [])
        self.assertTrue(self.app.styleSheet())
        self.assertEqual(info["game_fonts"], [])
        self.assertTrue(info["body_family"])

    def test_banner_paints_a_real_gradient(self):
        from PySide6.QtCore import Qt
        banner = theme.Banner()
        banner.resize(640, 120)
        banner.show()
        self.app.processEvents()
        image = banner.grab().toImage()
        banner.hide()
        colours = {image.pixel(x, y) for x in range(0, image.width(), 11)
                   for y in range(0, image.height(), 11)}
        self.assertGreater(len(colours), 10)
        # the painted background is not the plain stylesheet background
        self.assertNotEqual(image.pixelColor(5, 5), Qt.transparent)


if __name__ == "__main__":
    unittest.main()
