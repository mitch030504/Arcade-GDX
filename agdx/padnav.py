"""Controller navigation for Arcade GDX's own windows (settings, build window).

D-pad / stick moves between controls, A presses or ticks the one in focus (opens a list), B closes a
list or a dialog, LB / RB switch tabs, and left / right move sliders. The focused control gets a yellow
frame, and a scroll area follows the focus. While a window that reads the controller itself is open
(the one that binds a control), navigation waits.
"""
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox, QApplication,
                               QComboBox, QDialog, QPlainTextEdit, QScrollArea, QTabWidget, QTextEdit,
                               QWidget)

from .gamepad import Gamepads

from . import theme as arcade_theme

FOCUS_STYLE = ("QPushButton:focus, QToolButton:focus, QCheckBox:focus, QRadioButton:focus, QComboBox:focus, "
               "QSlider:focus, QSpinBox:focus, QListWidget:focus, QLineEdit:focus, QTabBar:focus "
               "{ border: 2px solid " + arcade_theme.C.YELLOW + "; }")


class PadNavigator(QObject):
    def __init__(self, window, tabs=None, busy=lambda: False):
        super().__init__(window)
        self.window, self.tabs, self.busy = window, tabs, busy
        self.pads = Gamepads()
        self.was_busy = False
        self.last_focus = None
        self.timer = QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(30)
        window.setStyleSheet(window.styleSheet() + FOCUS_STYLE)
        QApplication.instance().focusChanged.connect(self.follow)
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, ev):
        # Some windows keep their buttons out of keyboard focus on purpose (the settings window tests
        # the game's keys, Space and Enter included). A button the controller focused must not catch a
        # real key press: drop its focus and hand the key to the window.
        if ev.type() in (QEvent.KeyPress, QEvent.KeyRelease) and ev.spontaneous() \
                and isinstance(obj, QAbstractButton) and obj.focusPolicy() == Qt.NoFocus and obj.hasFocus():
            obj.clearFocus()
            win = obj.window()
            QApplication.sendEvent(win, QKeyEvent(ev.type(), ev.key(), ev.modifiers(), ev.text(),
                                                  ev.isAutoRepeat(), ev.count()))
            return True
        return False

    @staticmethod
    def can_scroll(w, ev):
        """A list keeps up/down until its first/last row, then the focus moves on."""
        if isinstance(w, QAbstractItemView):
            m, r = w.model(), w.currentIndex().row()
            n = m.rowCount() if m is not None else 0
            return n > 0 and ((ev == "up" and r > 0) or (ev == "down" and r < n - 1))
        return True

    def stop(self):
        self.timer.stop(); self.pads.close()
        QApplication.instance().removeEventFilter(self)

    @staticmethod
    def follow(old, new):
        if new is None:
            return
        w = new.parentWidget()
        while w is not None:
            if isinstance(w, QScrollArea):
                w.ensureWidgetVisible(new, 30, 30)
                return
            w = w.parentWidget()

    @staticmethod
    def move(root, cur, direction):
        """Focus the nearest control in that direction (by position on screen, like a TV menu)."""
        def centre(x):
            return x.mapTo(root, x.rect().center())
        cands = [x for x in root.findChildren(QWidget)
                 if x.isVisible() and x.isEnabled()
                 and ((x.focusPolicy() & Qt.TabFocus) or isinstance(x, QAbstractButton))
                 and not isinstance(x, (QScrollArea, QTabWidget)) and x.window() is root.window()
                 and not (isinstance(x, (QPlainTextEdit, QTextEdit)) and x.isReadOnly())
                 and x is not cur]
        if not cands:
            return
        if cur is None or cur.window() is not root.window():
            best = min(cands, key=lambda x: (centre(x).y(), centre(x).x()))
            best.setFocus(Qt.TabFocusReason)
            return best
        c = centre(cur)
        best, score = None, None
        for x in cands:
            p = centre(x)
            dx, dy = p.x() - c.x(), p.y() - c.y()
            if direction == "down" and dy > 4:
                sc = dy + 2.5 * abs(dx)
            elif direction == "up" and dy < -4:
                sc = -dy + 2.5 * abs(dx)
            elif direction == "right" and dx > 4:
                sc = dx + 4 * abs(dy)
            elif direction == "left" and dx < -4:
                sc = -dx + 4 * abs(dy)
            else:
                continue
            if score is None or sc < score:
                best, score = x, sc
        if best is not None:
            best.setFocus(Qt.TabFocusReason)
        return best

    def key(self, k, w):
        for t in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(w, QKeyEvent(t, k, Qt.NoModifier))

    def tick(self):
        if self.busy():
            if not self.was_busy:
                self.was_busy = True
                self.before = self.last_focus
            return
        if self.was_busy:                       # the button that was just bound is still held
            self.was_busy = False
            self.pads.hold_off()
            if getattr(self, "before", None) is not None:
                try:
                    self.before.setFocus(Qt.TabFocusReason)
                except RuntimeError:
                    pass
            return
        app = QApplication.instance()
        if app.focusWidget() is not None:
            self.last_focus = app.focusWidget()
        for ev in self.pads.poll():
            modal = app.activeModalWidget()
            popup = app.activePopupWidget()
            if not app.activeWindow() and not modal and not popup:
                continue                         # another program is in front
            w = app.focusWidget() or modal or self.window
            root = modal or self.window
            cur = app.focusWidget()
            if ev in ("lb", "rb") and self.tabs is not None and not modal and not popup:
                n = self.tabs.count()
                self.tabs.setCurrentIndex((self.tabs.currentIndex() + (1 if ev == "rb" else -1)) % n)
                self.move(self.tabs.currentWidget(), None, "down")
            elif ev in ("up", "down"):
                if popup is not None or (isinstance(w, (QAbstractItemView, QAbstractSpinBox)) and
                                         self.can_scroll(w, ev)):
                    self.key(Qt.Key_Up if ev == "up" else Qt.Key_Down, w)
                else:
                    self.move(root, cur, ev)
            elif ev in ("left", "right"):
                if isinstance(w, (QAbstractSlider, QAbstractSpinBox)):
                    self.key(Qt.Key_Left if ev == "left" else Qt.Key_Right, w)
                elif popup is not None:
                    continue
                else:
                    self.move(root, cur, ev)
            elif ev in ("ok", "start"):
                if isinstance(w, QComboBox):
                    w.showPopup()
                elif isinstance(w, QAbstractButton):
                    w.click()
                else:
                    self.key(Qt.Key_Return, w)
            elif ev == "back":
                dlg = w.window() if isinstance(w.window(), QDialog) else None
                if popup is not None or modal is not None or dlg is not None:
                    self.key(Qt.Key_Escape, popup or dlg or w)
