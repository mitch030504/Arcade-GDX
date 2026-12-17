#!/usr/bin/env python3
"""Offscreen smoke tests for the themed windows: every surface still builds,
lays out and paints at 1280x720 and 1360x768.

No game, Wine, GPU or real controller: temp data/home folders and a fake
gamepad, like tests/test_account_gui.py does for the account tab.
"""
import configparser
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    from agdx import config as gui_config, gui, popup, theme  # noqa: E402
    from agdx import padnav  # noqa: E402
except Exception as exc:  # PySide6 is optional for the release CI unit step
    gui_config = gui = popup = theme = padnav = None
    _IMPORT_ERROR = exc


class FakePads:
    def poll(self):
        return []

    def close(self):
        pass

    def hold_off(self):
        pass


class FakeWin:
    def __init__(self, cfg, ini, status):
        self.cfg = cfg
        self.ini = ini
        self.status = status

    def save(self):
        with open(self.ini, "w", encoding="utf-8") as handle:
            self.cfg.write(handle)


def distinct_colours(pixmap, step=9):
    image = pixmap.toImage()
    return {image.pixel(x, y) for x in range(0, image.width(), step)
            for y in range(0, image.height(), step)}


@unittest.skipIf(theme is None, "PySide6 not installed")
class UiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        theme.apply_theme(cls.app, [])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.ini = os.path.join(self.dir, "mkdxhook.ini")
        self.cards = os.path.join(self.dir, "cards")
        os.makedirs(self.cards)
        with open(self.ini, "w", encoding="utf-8") as handle:
            handle.write("[Card]\nAccessCode = 30764352518498791337\n")
        self._old = (gui_config.INI, gui_config.CARDS, gui_config.SERVER_LOG,
                     gui_config.paths.DATA, gui_config.paths.CLONES)
        gui_config.INI = self.ini
        gui_config.CARDS = self.cards
        gui_config.SERVER_LOG = os.path.join(self.dir, "server.log")
        gui_config.paths.DATA = self.dir
        gui_config.paths.CLONES = os.path.join(self.dir, "clones")
        self.addCleanup(self._restore)
        self.cfg = configparser.ConfigParser(interpolation=None, strict=False)
        self.cfg.optionxform = str
        self.cfg.read(self.ini, encoding="utf-8")
        for section in ("Card", "Account", "Clone", "Options", "Video"):
            if not self.cfg.has_section(section):
                self.cfg.add_section(section)
        from PySide6.QtWidgets import QLabel
        self.win = FakeWin(self.cfg, self.ini, QLabel())

    def _restore(self):
        (gui_config.INI, gui_config.CARDS, gui_config.SERVER_LOG,
         gui_config.paths.DATA, gui_config.paths.CLONES) = self._old

    def render(self, widget, width=1280, height=720):
        widget.show()
        # Offscreen backing-store updates can lag one event cycle behind
        # resize(); retry until the requested extent is really painted.
        pixmap = None
        for _ in range(20):
            widget.resize(width, height)
            self.app.processEvents()
            pixmap = widget.grab()
            if (pixmap.width(), pixmap.height()) == (width, height):
                break
        colours = distinct_colours(pixmap)
        widget.hide()
        self.addCleanup(widget.deleteLater)
        self.assertEqual((pixmap.width(), pixmap.height()), (width, height))
        self.assertGreater(len(colours), 5, "surface painted a single flat colour")
        return pixmap

    # ------------------------------------------------------------ launcher
    def test_launcher_renders_at_both_sizes(self):
        with mock.patch.object(gui.prepare, "setting", lambda *a, **k: ""), \
                mock.patch.object(gui.prepare, "is_built", lambda: False), \
                mock.patch.object(gui.native, "read_settings", lambda: {"backend": "wine", "binary": ""}), \
                mock.patch.object(gui.Builder, "refresh_native", lambda self: None), \
                mock.patch.object(padnav, "PadNavigator", lambda *a, **k: mock.Mock()):
            builder = gui.Builder()
            self.addCleanup(builder.deleteLater)
            for width, height in ((1280, 720), (1360, 768)):
                self.render(builder, width, height)
            self.assertFalse(builder.b_play.isEnabled())   # not built yet
            self.assertEqual(builder.b_play.property("primary"), True)

    # ------------------------------------------------------------ settings tabs
    def test_banapass_tab_renders(self):
        tab = gui_config.BanapassTab(self.win)
        self.addCleanup(tab.t.stop)
        self.assertGreaterEqual(tab.list.count(), 1)
        page = gui_config.MainWindow._scrolled(tab)
        for width, height in ((1280, 720), (1360, 768)):
            self.render(page, width, height)

    def test_account_tab_renders(self):
        tab = gui_config.AccountSyncTab(self.win)
        for width, height in ((1280, 720), (1360, 768)):
            self.render(tab, width, height)
        self.assertTrue(tab.status_label.text())

    def test_clone_tab_renders(self):
        tab = gui_config.CloneTab(self.win)
        page = gui_config.MainWindow._scrolled(tab)
        for width, height in ((1280, 720), (1360, 768)):
            self.render(page, width, height)

    def test_capture_dialog_renders(self):
        dialog = gui_config.CaptureDialog(None, gui_config.InputState(), "Acelerar", "analog")
        self.addCleanup(dialog.timer.stop)
        self.render(dialog, 460, 180)

    # ------------------------------------------------------------ popups
    def test_card_picker_and_pause_box_render(self):
        with mock.patch.object(popup, "Gamepads", FakePads):
            picker = popup.CardPicker()
            self.addCleanup(picker.pad_timer.stop)
            pause = popup.PauseBox()
            self.addCleanup(pause.pad_timer.stop)
            for dialog, size in ((picker, (820, 560)), (pause, (620, 260))):
                self.render(dialog, *size)
                self.assertEqual(dialog.objectName(), "gamePopup")

    # ------------------------------------------------------------ navigation
    def test_controller_focus_moves_between_buttons(self):
        from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget
        window = QWidget()
        layout = QVBoxLayout(window)
        first, second = QPushButton("one"), QPushButton("two")
        layout.addWidget(first)
        layout.addWidget(second)
        window.resize(320, 200)
        window.show()
        window.layout().activate()
        self.app.processEvents()
        # move() returns the chosen control, so the selection is deterministic
        # even on the offscreen platform where window activation/focus is not.
        self.assertIs(padnav.PadNavigator.move(window, first, "down"), second)
        self.assertIsNone(padnav.PadNavigator.move(window, second, "down"))
        self.assertIs(padnav.PadNavigator.move(window, second, "up"), first)
        window.hide()
        window.deleteLater()

    def test_focus_ring_uses_the_theme_accent(self):
        self.assertIn(theme.C.YELLOW, padnav.FOCUS_STYLE)


if __name__ == "__main__":
    unittest.main()
