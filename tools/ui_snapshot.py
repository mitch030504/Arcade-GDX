#!/usr/bin/env python3
"""Offscreen screenshots of Arcade GDX's windows (before/after comparison).

usage: QT_QPA_PLATFORM=offscreen python3 tools/ui_snapshot.py OUTDIR [--repo DIR]

Runs against a checkout (default: this script's parent): starts a temporary
data/home/game tree so nothing is written to the real one, then renders the
launcher, every settings tab, the card picker and the pause box at
1280x720 and 1360x768.
"""
import argparse
import os
import sys
import tempfile


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir")
    ap.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    args = ap.parse_args(argv)

    repo = os.path.abspath(args.repo)
    sys.path.insert(0, repo)
    scratch = tempfile.mkdtemp(prefix="agdx-shot-")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["ARCADEGDX_DATA"] = os.path.join(scratch, "data")
    os.environ["MKDX_GAME"] = os.path.join(scratch, "data", "game")
    os.environ["HOME"] = os.path.join(scratch, "home")
    os.environ["ARCADEGDX_LANG"] = "pt"
    for d in (os.environ["ARCADEGDX_DATA"], os.environ["MKDX_GAME"], os.environ["HOME"]):
        os.makedirs(d, exist_ok=True)
    os.makedirs(args.outdir, exist_ok=True)

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    try:
        from agdx import theme
        info = theme.apply_theme(app, [])
    except ImportError:               # the pre-overhaul tree has no theme module
        theme = None
        from agdx import config as legacy_cfg
        legacy_cfg.apply_theme(app)
        info = {"legacy": True}
    print("theme:", info)

    def shot(widget, name, width, height, resize=True):
        if resize:
            widget.resize(width, height)
        widget.show()
        app.processEvents()
        app.processEvents()
        pix = widget.grab()
        path = os.path.join(args.outdir, f"{name}-{width}x{height}.png")
        ok = pix.save(path)
        widget.hide()
        print(("saved " if ok else "FAILED ") + path, pix.size())
        return pix

    def shot_on_canvas(widget, name, width, height):
        """A dialog at its own size, centred on a full-screen backdrop."""
        from PySide6.QtGui import QPixmap
        widget.show()
        app.processEvents()
        canvas = QPixmap(width, height)
        canvas.fill(Qt.black)
        dialog = widget.grab()
        from PySide6.QtGui import QPainter
        painter = QPainter(canvas)
        painter.drawPixmap((width - dialog.width()) // 2, (height - dialog.height()) // 2, dialog)
        painter.end()
        widget.hide()
        path = os.path.join(args.outdir, f"{name}-{width}x{height}.png")
        print(("saved " if canvas.save(path) else "FAILED ") + path, dialog.size())

    sizes = [(1280, 720), (1360, 768)]

    # ---------------------------------------------------------- launcher
    from agdx import gui
    builder = gui.Builder()
    for width, height in sizes:
        shot(builder, "launcher", width, height)
    builder.close()

    # ---------------------------------------------------------- settings
    from agdx import config as cfg
    win = cfg.MainWindow()
    win.nav.stop()
    win.proc.kill()
    for index, slug in enumerate(("controls", "banapass", "account", "clone")):
        win.tabs.setCurrentIndex(index)
        app.processEvents()
        for width, height in sizes:
            shot(win, f"settings-{slug}", width, height)
    win.close()

    # ---------------------------------------------------------- popups
    from agdx import popup
    picker = popup.CardPicker()
    for width, height in sizes:
        shot_on_canvas(picker, "card-picker", width, height)
    picker.close()
    pause = popup.PauseBox()
    for width, height in sizes:
        shot_on_canvas(pause, "pause", width, height)
    pause.close()

    # ---------------------------------------------------------- chat overlay
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
    overlay = QWidget()
    overlay.setObjectName("chatOverlay")
    overlay.setStyleSheet(
        theme.chat_overlay_qss() if theme is not None else
        "background:rgba(12,12,16,230);color:#eee;border:1px solid #555;border-radius:8px;")
    lay = QVBoxLayout(overlay)
    head = QLabel("MARIO  |  voice ptt  chat open"); head.setObjectName("chatHeader")
    body = QLabel("LUIGI: On your left!\nMARIO (you): Nice!\n> ready to race_")
    stat = QLabel("chat open lines=3 unread=0 plate=GOLD")
    stat.setObjectName("chatStatus")
    for w in (head, body, stat):
        lay.addWidget(w)
    overlay.resize(560, 150)
    for width in (560, 640):
        shot(overlay, "chat-overlay", width, 150)
    overlay.close()
    print("scratch:", scratch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
