#!/usr/bin/env python3
"""Janelas que aparecem por cima do jogo (chamadas pelo servidor local com o jogo pausado).

  agdx popup card   -> escolher / criar / apagar Banapass. Saída (stdout): código de acesso escolhido,
                          ou nada (jogar sem cartão)
  agdx popup pause  -> pausa: "continuar" ou "sair". Saída: continue | quit
"""
import json, os, sys, time

if os.name != "nt":
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")  # no X (XWayland) o "sempre no topo" funciona por cima do jogo
from . import config as cfgmod
from . import identity as idmod
from .i18n import tx                        # reaproveita os cartões e o tema do configurador
from .gamepad import Gamepads
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)


class Popup(QDialog):
    def __init__(self, title):
        super().__init__()
        self.setWindowTitle(title)
        self.setObjectName("gamePopup")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.result_text = ""
        self.pads = Gamepads()
        self.pad_timer = QTimer(self); self.pad_timer.timeout.connect(self.on_pad); self.pad_timer.start(30)

    # ---- controle: direcional/analógico move, A confirma, B volta, Start = ação principal
    def key(self, k, w=None):
        w = w or QApplication.focusWidget() or QApplication.activeWindow() or self
        for t in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(w, QKeyEvent(t, k, Qt.NoModifier))

    def on_pad(self):
        for ev in self.pads.poll():
            w = QApplication.focusWidget()
            modal = QApplication.activeModalWidget()
            mine = modal is None or modal is self      # nenhuma outra caixa (nome, confirmação) aberta
            if ev in ("up", "down"):
                if isinstance(w, QPushButton) and mine and hasattr(self, "list"):
                    self.list.setFocus(); w = self.list
                if isinstance(w, QPushButton):
                    self.key(Qt.Key_Backtab if ev == "up" else Qt.Key_Tab, w)
                else:
                    self.key(Qt.Key_Up if ev == "up" else Qt.Key_Down, w)
            elif ev in ("left", "right"):
                if isinstance(w, QListWidget) and mine:
                    (self.buttons[0] if ev == "right" else self.buttons[-1]).setFocus()
                else:
                    self.key(Qt.Key_Backtab if ev == "left" else Qt.Key_Tab, w)
            elif ev == "ok":
                if isinstance(w, QPushButton):
                    if mine and self.pad_click(w):
                        continue
                    w.click()
                else:
                    self.key(Qt.Key_Return, w)
            elif ev == "back":
                self.key(Qt.Key_Escape, modal or self)
            elif ev == "start" and mine:
                self.pad_start()

    def pad_click(self, button):
        return False

    def pad_start(self):
        pass

    def done(self, r):
        self.pad_timer.stop(); self.pads.close()
        super().done(r)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(50, self.grab_focus)
        QTimer.singleShot(400, self.grab_focus)

    def grab_focus(self):
        self.raise_(); self.activateWindow()


class CardPicker(Popup):
    def __init__(self):
        super().__init__("Banapass")
        lay = QVBoxLayout(self); lay.setContentsMargins(18, 16, 18, 16); lay.setSpacing(10)
        t = QLabel("💳 " + tx("Qual Banapass você quer usar?"))
        t.setProperty("role", "popupTitle"); lay.addWidget(t)
        hint = QLabel(tx("O jogo fica pausado enquanto você escolhe.\n"
                         "Teclado: ↑↓ escolhe · Enter usa · Esc joga sem cartão   ·   "
                         "Controle: direcional escolhe · A confirma · Start usa · B joga sem cartão"))
        hint.setProperty("role", "muted"); hint.setWordWrap(True); lay.addWidget(hint)
        self.list = QListWidget(); self.list.itemActivated.connect(lambda *_: self.use())
        self.list.setProperty("big", True)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout(); row.setSpacing(8)
        self.b_use = QPushButton("✔ " + tx("Usar este cartão")); self.b_use.clicked.connect(self.use)
        self.b_use.setProperty("primary", True); self.b_use.setProperty("big", True)
        b_new = QPushButton("＋ " + tx("Criar cartão novo")); b_new.clicked.connect(self.create)
        b_del = QPushButton("🗑 " + tx("Apagar")); b_del.clicked.connect(self.delete)
        b_del.setProperty("danger", True)
        b_none = QPushButton(tx("Jogar sem cartão")); b_none.clicked.connect(self.reject)
        b_none.setProperty("ghost", True)
        self.b_new = b_new
        self.buttons = [self.b_use, b_new, b_del, b_none]
        for b in self.buttons: row.addWidget(b)
        lay.addLayout(row)
        self.resize(820, 560)
        self.reload()

    def reload(self, keep=None):
        self.cards = cfgmod.load_cards()
        active = ""
        try:
            import configparser
            c = configparser.ConfigParser(interpolation=None, strict=False); c.optionxform = str
            c.read(cfgmod.INI, encoding="utf-8"); active = c.get("Card", "AccessCode", fallback="")
        except Exception:
            pass
        self.list.clear(); sel = 0
        for i, c in enumerate(self.cards):
            pl = idmod.online_name_or_player(c) or tx("jogador novo")
            prog = " · " + tx("progresso salvo") if c.get("data", {}).get("player_save") else ""
            it = QListWidgetItem(f"{'★ ' if c['access_code'] == active else ''}{c.get('name', tx('Cartão'))}  —  {pl}{prog}")
            self.list.addItem(it)
            if c["access_code"] == (keep or active): sel = i
        if self.cards: self.list.setCurrentRow(sel)
        self.list.setFocus()

    def sel(self):
        r = self.list.currentRow()
        return self.cards[r] if 0 <= r < len(self.cards) else None

    def use(self):
        c = self.sel()
        if c:
            self.result_text = c["access_code"]; self.accept()

    def pad_click(self, button):
        if button is self.b_new:              # no controle não dá para digitar: usa o nome padrão
            self.create(ask=False); return True
        return False

    def pad_start(self):
        self.use()

    def create(self, ask=True):
        name, ok = tx("Cartão {n}", n=len(self.cards) + 1), True
        if ask:
            name, ok = QInputDialog.getText(self, tx("Novo cartão"), tx("Nome do cartão:"), text=name)
        if not ok: return
        c = {"name": name.strip() or tx("Cartão"), "access_code": cfgmod.new_access_code({x["access_code"] for x in self.cards}),
             "chip_id": cfgmod.new_chip_id(), "created": int(time.time())}
        cfgmod.write_card(c); self.reload(keep=c["access_code"])

    def delete(self):
        c = self.sel()
        if not c: return
        if QMessageBox.question(self, tx("Apagar cartão"), tx("Apagar o cartão “{name}” e o progresso dele?\n"
                                                              "(vai para cards/lixeira)", name=c.get("name"))) != QMessageBox.Yes:
            return
        import shutil
        trash = os.path.join(cfgmod.CARDS, "lixeira"); os.makedirs(trash, exist_ok=True)
        shutil.move(c["_file"], os.path.join(trash, f"{int(time.time())}-{os.path.basename(c['_file'])}"))
        self.reload()


class PauseBox(Popup):
    def __init__(self):
        super().__init__(tx("Pausa"))
        lay = QVBoxLayout(self); lay.setContentsMargins(24, 20, 24, 16); lay.setSpacing(12)
        t = QLabel("⏸  " + tx("Jogo pausado"))
        t.setProperty("role", "popupTitle"); t.setAlignment(Qt.AlignCenter)
        lay.addWidget(t)
        info = QLabel(tx("Sair salva o progresso do Banapass antes de fechar o jogo.\n"
                         "(o jogo grava o progresso no fim de cada crédito: o que foi feito no crédito atual se perde)"))
        info.setAlignment(Qt.AlignCenter); info.setWordWrap(True); info.setProperty("role", "muted")
        lay.addWidget(info)
        row = QHBoxLayout(); row.setSpacing(10)
        b_go = QPushButton("▶  " + tx("Continuar jogando")); b_go.clicked.connect(self.reject)
        b_go.setProperty("primary", True); b_go.setProperty("big", True)
        b_quit = QPushButton("⏏  " + tx("Salvar e sair")); b_quit.clicked.connect(self.quit)
        b_quit.setProperty("danger", True); b_quit.setProperty("big", True)
        row.addWidget(b_go); row.addWidget(b_quit); lay.addLayout(row)
        self.buttons = [b_go, b_quit]
        hint = QLabel(tx("Controle: ◀ ▶ escolhe · A confirma · B continua")); hint.setAlignment(Qt.AlignCenter)
        hint.setProperty("role", "faint"); lay.addWidget(hint)
        b_go.setDefault(True); b_go.setFocus()
        self.resize(620, 260)

    def quit(self):
        self.result_text = "quit"; self.accept()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else "pause"
    app = QApplication([])
    cfgmod.apply_theme(app)
    f = app.font(); f.setPointSize(f.pointSize() + 2); app.setFont(f)
    w = CardPicker() if mode == "card" else PauseBox()
    scr = app.primaryScreen().geometry()
    w.move(scr.center() - w.rect().center())
    w.exec()
    out = w.result_text or ("continue" if mode == "pause" else "")
    print(out, flush=True)
