#!/usr/bin/env python3
"""Configurador de controles do Mario Kart Arcade GP DX (mkdxhook).

Lê os controles exatamente como o jogo vê (XInput + joysticks winmm) através do helper
mkdxinput.exe rodando no mesmo prefixo Wine, e grava a seção [Bindings] do mkdxhook.ini.
O jogo recarrega o arquivo sozinho, então dá para trocar controles com o jogo aberto.
"""
import configparser, json, os, random, shutil, subprocess, sys, threading, time

from PySide6.QtCore import QEvent, QObject, QProcessEnvironment, Qt, QProcess, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QGroupBox,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QProgressDialog, QPushButton,
                               QRadioButton, QScrollArea, QSlider, QSpinBox, QTabWidget, QToolButton, QVBoxLayout,
                               QWidget, QButtonGroup, QSizePolicy)

from . import analog, identity as idmod, paths, plat, profiles, resolution, upscaler
from . import native
from . import clone as clone_plane
from . import theme as arcade_theme
from .i18n import tx

HOME = os.path.expanduser("~")

BASE = paths.DATA
GAME = paths.GAME
INI = paths.INI
MOD = paths.MOD
BACKUP = paths.BACKUP
CARDS = paths.CARDS
SERVER_LOG = paths.SERVER_LOG

# (chave no ini, nome na tela, tipo) — tipo: "steer" eixo inteiro, "analog" pedal/gatilho, "button"
ACTIONS = [
    ("Pilotagem", [
        ("Steer", "Volante (eixo analógico)", "steer"),
        ("SteerLeft", "Virar à esquerda", "analog"),
        ("SteerRight", "Virar à direita", "analog"),
        ("Gas", "Acelerar", "analog"),
        ("Brake", "Frear", "analog"),
        ("Item", "Item / Confirmar", "button"),
        ("Mario", "Botão Mario", "button"),
    ]),
    ("Fliperama", [
        ("Coin", "Inserir ficha", "button"),
        ("Start", "Start", "button"),
        ("Card", "Cartão Banapass", "button"),
        ("Test", "Menu de teste (operador)", "button"),
        ("Service", "Serviço (operador)", "button"),
    ]),
    ("Botões extras", [
        ("Up", "Cima", "button"), ("Down", "Baixo", "button"), ("Left", "Esquerda", "button"),
        ("Right", "Direita", "button"), ("Button1", "Botão 1 (Enter do menu de teste)", "button"),
        ("Button2", "Botão 2", "button"), ("Button3", "Item (botão direito do volante)", "button"),
    ]),
]
DEFAULTS = {
    "Steer": "PAD:LX, JOY0:A1", "SteerLeft": "KEY:LEFT", "SteerRight": "KEY:RIGHT", "Gas": "KEY:UP, PAD:RT, JOY0:A2~",
    "Brake": "KEY:DOWN, PAD:LT, JOY0:A3~", "Item": "KEY:SPACE, PAD:A", "Start": "KEY:ENTER, PAD:START",
    "Coin": "KEY:5, PAD:BACK", "Test": "KEY:F1", "Service": "KEY:F3", "Card": "KEY:F2, PAD:LB",
    "Up": "KEY:W, PAD:DPAD_UP", "Down": "KEY:S, PAD:DPAD_DOWN", "Left": "KEY:A, PAD:DPAD_LEFT",
    "Right": "KEY:D, PAD:DPAD_RIGHT", "Button1": "KEY:Q, PAD:B", "Button2": "", "Button3": "KEY:R, PAD:Y",
    "Mario": "KEY:E, PAD:X",
}

PAD_BUTTONS = [("A", 0x1000), ("B", 0x2000), ("X", 0x4000), ("Y", 0x8000), ("BACK", 0x20), ("START", 0x10),
               ("LB", 0x100), ("RB", 0x200), ("LS", 0x40), ("RS", 0x80), ("DPAD_UP", 1), ("DPAD_DOWN", 2),
               ("DPAD_LEFT", 4), ("DPAD_RIGHT", 8)]
PAD_BTN_PT = {"A": "A", "B": "B", "X": "X", "Y": "Y", "BACK": "Back/Select", "START": "Start", "LB": "LB", "RB": "RB",
              "LS": "clique analógico esq.", "RS": "clique analógico dir.", "DPAD_UP": "D-pad ↑",
              "DPAD_DOWN": "D-pad ↓", "DPAD_LEFT": "D-pad ←", "DPAD_RIGHT": "D-pad →"}
PAD_AXES = ["lx", "ly", "rx", "ry", "lt", "rt"]
PAD_AXIS_PT = {"LX": "analógico esq. ↔", "LY": "analógico esq. ↕", "RX": "analógico dir. ↔", "RY": "analógico dir. ↕",
               "LT": "gatilho LT", "RT": "gatilho RT"}
JOY_AXES = "XYZRUV"

# winmm lists a device that XInput already exposes (the same pad twice). XInput has
# no VID/PID of its own, so pair each XInput pad with at most one generic winmm entry.
XINPUT_TWIN_NAMES = ("wine joystick driver", "x-box 360 pad", "xbox 360 controller",
                     "controller (xbox 360 for windows)", "controller (xbox one for windows)")
STEAM_NAMES = {(0x28DE, 0x1304): "Steam Controller", (0x28DE, 0x11FF): "Steam Input (virtual pad)"}


def joy_label(j):
    """The winmm device name, with a Steam friendly name and its USB VID:PID when the helper sends it."""
    name = j.get("name") or "?"
    mid, pid = j.get("mid"), j.get("pid")
    if mid is None or pid is None or (mid == 0 and pid == 0):
        return name
    return f"{STEAM_NAMES.get((mid, pid), name)} ({mid:04x}:{pid:04x})"


def is_xinput_twin(j):
    n = (j.get("name") or "").strip().lower()
    return n in XINPUT_TWIN_NAMES or n.startswith("controller (xbox") or n.startswith("xbox")


def device_parts(pads, joys):
    """One label per controller: XInput first, its winmm twin hidden, then the other joysticks."""
    parts = ["🎮 " + tx("Controle {n} (XInput)", n=i + 1) for i in sorted(pads)]
    hide = len(pads)
    for i, j in sorted(joys.items()):
        if hide and is_xinput_twin(j):
            hide -= 1
            continue
        parts.append("🕹 " + tx("Joystick {i}: {name} — {na} eixos, {nb} botões",
                                i=i, name=joy_label(j), na=j["na"], nb=j["nb"]))
    return parts


KEY_NAMES = {Qt.Key_Up: "UP", Qt.Key_Down: "DOWN", Qt.Key_Left: "LEFT", Qt.Key_Right: "RIGHT", Qt.Key_Space: "SPACE",
             Qt.Key_Return: "ENTER", Qt.Key_Enter: "ENTER", Qt.Key_Tab: "TAB", Qt.Key_Shift: "SHIFT",
             Qt.Key_Control: "CTRL", Qt.Key_Alt: "ALT", Qt.Key_Backspace: "BACKSPACE", Qt.Key_Insert: "INSERT",
             Qt.Key_Delete: "DELETE", Qt.Key_Home: "HOME", Qt.Key_End: "END", Qt.Key_PageUp: "PGUP",
             Qt.Key_PageDown: "PGDN", Qt.Key_CapsLock: "CAPSLOCK", Qt.Key_Comma: "COMMA", Qt.Key_Period: "PERIOD",
             Qt.Key_Minus: "MINUS", Qt.Key_Equal: "PLUS", Qt.Key_Plus: "PLUS", Qt.Key_Semicolon: "SEMICOLON",
             Qt.Key_Slash: "SLASH", Qt.Key_Backslash: "BACKSLASH", Qt.Key_Apostrophe: "QUOTE",
             Qt.Key_BracketLeft: "LBRACKET", Qt.Key_BracketRight: "RBRACKET", Qt.Key_QuoteLeft: "GRAVE",
             Qt.Key_Asterisk: "NUMMUL"}
KEY_PT = {"UP": "↑", "DOWN": "↓", "LEFT": "←", "RIGHT": "→", "SPACE": "Espaço", "ENTER": "Enter", "CTRL": "Ctrl",
          "SHIFT": "Shift", "ALT": "Alt", "BACKSPACE": "Backspace", "PGUP": "PgUp", "PGDN": "PgDn"}


def key_name(ev):
    k = ev.key()
    kp = bool(ev.modifiers() & Qt.KeypadModifier)
    if kp and Qt.Key_0 <= k <= Qt.Key_9:
        return "NUM%d" % (k - Qt.Key_0)
    if kp and k == Qt.Key_Plus: return "NUMADD"
    if kp and k == Qt.Key_Minus: return "NUMSUB"
    if kp and k == Qt.Key_Slash: return "NUMDIV"
    if Qt.Key_A <= k <= Qt.Key_Z: return chr(k)
    if Qt.Key_0 <= k <= Qt.Key_9: return chr(k)
    if Qt.Key_F1 <= k <= Qt.Key_F24: return "F%d" % (k - Qt.Key_F1 + 1)
    return KEY_NAMES.get(k)


# ------------------------------------------------------------------ bindings
def parse_list(s):
    return [t.strip() for t in (s or "").split(",") if t.strip()]


def describe(b, joynames):
    kind, _, v = b.partition(":")
    ku = kind.upper()
    if ku == "KEY":
        return "⌨  " + tx(KEY_PT.get(v.upper(), v.upper()))
    if ku.startswith("PAD"):
        who = "🎮" + (ku[3:] if ku[3:] else "")
        vu = v.upper()
        if vu in PAD_BTN_PT: return f"{who} {tx(PAD_BTN_PT[vu])}"
        base = vu[:2]; suf = vu[2:]
        name = tx(PAD_AXIS_PT.get(base, vu))
        if suf == "+": name += " (+)"
        elif suf == "-": name += " (−)"
        elif suf == "!": name += tx(" (invertido)")
        return f"{who} {name}"
    if ku.startswith("JOY"):
        jid = ku[3:]
        who = f"🕹{jid}"
        vu = v.upper()
        if vu.startswith("B"): return tx("{who} botão {n}", who=who, n=vu[1:])
        if vu.startswith("POV_"): return tx("{who} direcional {d}", who=who, d=tx(vu[4:].lower()))
        if vu.startswith("A"):
            num = "".join(c for c in vu[1:] if c.isdigit()); suf = vu[1 + len(num):]
            ax = JOY_AXES[int(num) - 1] if num and 1 <= int(num) <= 6 else num
            if suf.startswith("~"):
                if suf.endswith("-"):
                    return tx("{who} eixo {ax} (pedal, sentido −)", who=who, ax=ax)
                if suf.endswith("+"):
                    return tx("{who} eixo {ax} (pedal, sentido +)", who=who, ax=ax)
                return tx("{who} eixo {ax} (pedal)", who=who, ax=ax)
            if suf == "+": return tx("{who} eixo {ax}", who=who, ax=ax) + " (+)"
            if suf == "-": return tx("{who} eixo {ax}", who=who, ax=ax) + " (−)"
            return tx("{who} eixo {ax}", who=who, ax=ax) + (tx(" (invertido)") if suf == "!" else "")
    return b


def snap_pedal_rest(sample):
    if sample < -0.65: return -1.0
    if sample > 0.65: return 1.0
    return max(-1.0, min(1.0, sample))


def pedal_travel(v, rest, direction=0):
    v = max(-1.0, min(1.0, v)); rest = max(-1.0, min(1.0, rest))
    d = v - rest
    if direction > 0 and d < 0: return 0.0
    if direction < 0 and d > 0: return 0.0
    if direction == 0:
        span = (1.0 - rest) if d >= 0 else (rest + 1.0)
        if span < 0.05: span = 1.0
        return max(0.0, min(1.0, abs(d) / span))
    span = (1.0 - rest) if direction > 0 else (rest + 1.0)
    if span < 0.05: span = 1.0
    return max(0.0, min(1.0, abs(d) / span))


def pedal_sensitivity(value):
    """KeyboardPedalSpeed on the TeknoParrot 1..255 scale.

    255 (the default) is instant, 10 is TeknoParrot's default, 1 is the
    slowest. Out-of-range numbers clamp; junk falls back to instant.
    """
    try:
        value = int(str(value).strip())
    except (TypeError, ValueError):
        return 255
    return max(1, min(255, value))


def steer_sensitivity(value):
    """KeyboardSteerSpeed on the TeknoParrot 1..127 scale.

    10 is TeknoParrot's default, higher is faster. Out-of-range numbers
    clamp; junk falls back to the default.
    """
    try:
        value = int(str(value).strip())
    except (TypeError, ValueError):
        return 10
    return max(1, min(127, value))


class InputState:
    """Estado atual vindo do helper + teclado da janela."""
    def __init__(self):
        self.pads, self.joys, self.keys = {}, {}, set()
        self.jrest = {}

    def update(self, d):
        self.pads = {p["i"]: p for p in d.get("pads", [])}
        self.joys = {j["i"]: j for j in d.get("joys", [])}
        for i, j in self.joys.items():
            for k, v in enumerate(j.get("axes", [])):
                self.jrest.setdefault((i, k), snap_pedal_rest(v))

    def eval(self, b, deadzone):
        """(valor 0..1, eixo inteiro -1..1 ou None) — mesma lógica do mkdxhook."""
        kind, _, v = b.partition(":"); ku, vu = kind.upper(), v.upper()
        dz = deadzone / 100.0
        def half(x): return 0.0 if x <= dz else (x - dz) / (1 - dz)
        if ku == "KEY":
            return (1.0 if vu in self.keys else 0.0), None
        if ku.startswith("PAD"):
            want = int(ku[3:]) - 1 if ku[3:] else None
            best, full = 0.0, None
            for i, p in self.pads.items():
                if want is not None and i != want: continue
                btn = dict(PAD_BUTTONS).get(vu)
                if btn is not None:
                    if p["b"] & btn: best = 1.0
                    continue
                base, suf = vu[:2], vu[2:]
                if base not in PAD_AXIS_PT: continue
                x = p[base.lower()]
                if base in ("LT", "RT"): best = max(best, half(x)); continue
                if suf in ("+", "-"): best = max(best, half(x * (1 if suf == "+" else -1)))
                else:
                    x = -x if suf == "!" else x
                    if abs(x) > dz:
                        x = (abs(x) - dz) / (1 - dz) * (-1 if x < 0 else 1)
                        if full is None or abs(x) > abs(full): full = x
            return best, full
        if ku.startswith("JOY"):
            try: j = self.joys[int(ku[3:])]
            except (KeyError, ValueError): return 0.0, None
            if vu.startswith("B"):
                n = int(vu[1:]) - 1
                return (1.0 if (j["b"] >> n) & 1 else 0.0), None
            if vu.startswith("POV_"):
                p = j["pov"]
                if p < 0: return 0.0, None
                d = {"UP": p >= 31500 or p <= 4500, "RIGHT": 4500 <= p <= 13500,
                     "DOWN": 13500 <= p <= 22500, "LEFT": 22500 <= p <= 31500}.get(vu[4:], False)
                return (1.0 if d else 0.0), None
            if vu.startswith("A"):
                num = "".join(c for c in vu[1:] if c.isdigit()); suf = vu[1 + len(num):]
                k = int(num) - 1
                x = j["axes"][k]
                if suf.startswith("~"):
                    rest = self.jrest.get((int(ku[3:]), k), snap_pedal_rest(x))
                    direction = -1 if suf.endswith("-") else (1 if suf.endswith("+") else 0)
                    return half(pedal_travel(x, rest, direction)), None
                if suf == "+": return half(x), None
                if suf == "-": return half(-x), None
                x = -x if suf == "!" else x
                if abs(x) > dz:
                    x = (abs(x) - dz) / (1 - dz) * (-1 if x < 0 else 1)
                return 0.0, (x if abs(x) > 0 else 0.0)
        return 0.0, None


def binding_for_joystick_axis(joy, axis, rest, delta, kind="analog"):
    """Binding string for a captured joystick axis.
    A pedal resting at an endpoint is a rest-aware full-course binding `~`.
    A centred/combined pedal keeps its travel direction (`~+` / `~-`), so
    capturing Gas then Brake on the same combined axis gives opposite halves
    instead of the same binding twice."""
    if kind == "steer":
        return f"JOY{joy}:A{axis + 1}" + ("!" if delta < 0 else "")
    if abs(rest) > 0.8:
        return f"JOY{joy}:A{axis + 1}~"
    # Any mid-range rest (0 or offset) keeps the rest calibration and direction.
    return f"JOY{joy}:A{axis + 1}~" + ("+" if delta > 0 else "-")


# ------------------------------------------------------------------ captura
class CaptureDialog(QDialog):
    def __init__(self, parent, state, label, kind):
        super().__init__(parent)
        self.state, self.kind, self.result_binding = state, kind, None
        self.setWindowTitle(tx("Definir controle"))
        self.setModal(True)
        lay = QVBoxLayout(self)
        t = QLabel(f"<h2>{label}</h2>")
        t.setProperty("role", "h1")
        lay.addWidget(t)
        if kind == "steer":
            msg = tx("Gire o volante ou mova o analógico para a <b>DIREITA</b> até o fim.")
        elif kind == "analog":
            msg = tx("Aperte a tecla/botão, ou pise no pedal / aperte o gatilho <b>até o fim</b>.")
        else:
            msg = tx("Aperte a tecla ou o botão desejado.")
        self.info = QLabel(msg + "<br><small>" + tx("Esc cancela.") + "</small>")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.bar = QProgressBar(); self.bar.setRange(0, 80); self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.base = None
        self.left = 80
        self.timer = QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(100)
        self.resize(460, 180)

    def snapshot(self):
        return (json.loads(json.dumps(self.state.pads)), json.loads(json.dumps(self.state.joys)))

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.reject(); return
        if self.kind == "steer":
            return  # o volante precisa de um eixo
        n = key_name(ev)
        if n:
            self.result_binding = "KEY:" + n
            self.accept()
        else:
            self.info.setText(tx("Essa tecla não é suportada pelo jogo. Escolha outra."))

    def tick(self):
        self.left -= 1; self.bar.setValue(self.left)
        if self.left <= 0:
            self.reject(); return
        if self.base is None:
            self.base = self.snapshot(); return
        b = self.detect()
        if b:
            self.result_binding = b
            self.accept()

    def detect(self):
        bpads, bjoys = self.base
        # XInput primeiro (os mesmos aparelhos também aparecem como joystick genérico)
        for i, p in self.state.pads.items():
            o = bpads.get(i) or bpads.get(str(i))
            if not o: continue
            pad = "PAD"
            if self.kind != "steer":
                new = p["b"] & ~o["b"]
                for name, m in PAD_BUTTONS:
                    if new & m: return f"{pad}:{name}"
            for ax in PAD_AXES:
                d = p[ax] - o[ax]
                if abs(d) < 0.6: continue
                AX = ax.upper()
                if self.kind == "steer":
                    if ax in ("lt", "rt"): continue
                    return f"{pad}:{AX}" + ("" if d > 0 else "!")
                if ax in ("lt", "rt"): return f"{pad}:{AX}"
                return f"{pad}:{AX}" + ("+" if d > 0 else "-")
        for i, j in self.state.joys.items():
            o = bjoys.get(i) or bjoys.get(str(i))
            if not o: continue
            if self.kind != "steer":
                new = j["b"] & ~o["b"]
                for n in range(32):
                    if new >> n & 1: return f"JOY{i}:B{n + 1}"
                if j["pov"] >= 0 and o["pov"] < 0:
                    p = j["pov"]
                    d = "UP" if p >= 31500 or p <= 4500 else "RIGHT" if p <= 13500 else "DOWN" if p <= 22500 else "LEFT"
                    return f"JOY{i}:POV_{d}"
            for k in range(6):
                d = j["axes"][k] - o["axes"][k]
                if abs(d) < 0.6: continue
                rest = o["axes"][k]
                return binding_for_joystick_axis(i, k, rest, d, self.kind)
        return None


# ------------------------------------------------------------------ widgets
class Meter(QWidget):
    def __init__(self, signed=False):
        super().__init__()
        self.signed, self.value = signed, 0.0
        self.setMinimumHeight(18)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, v):
        if abs(v - self.value) > 0.004:
            self.value = v; self.update()

    def paintEvent(self, e):
        p = QPainter(self); r = self.rect().adjusted(0, 2, -1, -2)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(arcade_theme.C.SURFACE_HOVER)); p.drawRoundedRect(r, 6, 6)
        p.setBrush(QColor(arcade_theme.C.RED))
        w = r.width()
        if self.signed:
            mid = r.left() + w // 2
            x = int(mid + self.value * w / 2)
            p.drawRoundedRect(min(mid, x), r.top(), abs(x - mid), r.height(), 6, 6)
            p.setBrush(QColor(255, 255, 255, 120)); p.drawRect(mid - 1, r.top(), 2, r.height())
        else:
            p.drawRoundedRect(r.left(), r.top(), int(w * max(0, min(1, self.value))), r.height(), 6, 6)


class Lamp(QLabel):
    def __init__(self, text):
        super().__init__(text)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumWidth(70)
        self.on = None; self.set(False)

    def set(self, on):
        if on == self.on: return
        self.on = on
        C = arcade_theme.C
        self.setStyleSheet("border-radius:8px; padding:4px; font-weight:700;" +
                           (f"background:{C.RED}; color:{C.WHITE}; border:1px solid {C.RED_HOVER};" if on
                            else f"background:{C.SURFACE_HOVER}; color:{C.FAINT}; border:1px solid {C.BORDER};"))


class BindingRow(QWidget):
    changed = Signal()

    def __init__(self, win, key, label, kind):
        super().__init__()
        self.win, self.key, self.label, self.kind = win, key, label, kind
        self.bindings = []
        lay = QHBoxLayout(self); lay.setContentsMargins(0, 2, 0, 2)
        self.lamp = QLabel("●"); self.lamp.setFixedWidth(16)
        lay.addWidget(self.lamp)
        name = QLabel(label); name.setFixedWidth(170); f = name.font(); f.setBold(True); name.setFont(f)
        lay.addWidget(name)
        add = QPushButton("＋"); add.setToolTip(tx("Adicionar controle")); add.setFixedWidth(34); add.clicked.connect(self.capture)
        clr = QPushButton("🗑"); clr.setToolTip(tx("Remover todos")); clr.setFixedWidth(34); clr.clicked.connect(self.clear)
        lay.addWidget(add); lay.addWidget(clr)
        self.chips = QHBoxLayout(); self.chips.setSpacing(6)
        cw = QWidget(); cw.setLayout(self.chips); cw.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(cw, 1)

    def set_bindings(self, lst):
        self.bindings = list(lst); self.refresh()

    def refresh(self):
        while self.chips.count():
            it = self.chips.takeAt(0)
            if it.widget(): it.widget().deleteLater()
        if not self.bindings:
            l = QLabel("<i>(" + tx("nenhum") + ")</i>"); l.setProperty("role", "faint"); self.chips.addWidget(l)
        for b in self.bindings:
            chip = QToolButton()
            chip.setText(describe(b, {}) + "  ✕")
            chip.setToolTip(b + "\n" + tx("Clique para remover"))
            C = arcade_theme.C
            chip.setStyleSheet(f"QToolButton{{background:{C.SURFACE_ALT};border:1px solid {C.BORDER_STRONG};"
                               f"border-radius:10px;padding:3px 8px;}}"
                               f"QToolButton:hover{{border-color:{C.RED};background:{C.SURFACE_HOVER};}}")
            chip.setFocusPolicy(Qt.NoFocus)
            chip.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            chip.clicked.connect(lambda _=False, b=b: self.remove(b))
            self.chips.addWidget(chip)
        self.chips.addStretch(1)

    def remove(self, b):
        self.bindings.remove(b); self.refresh(); self.changed.emit()

    def clear(self):
        self.bindings = []; self.refresh(); self.changed.emit()

    def capture(self):
        if not self.win.helper_ok and self.kind == "steer":
            QMessageBox.warning(self, tx("Controles"), tx("O leitor de controles ainda não iniciou. Aguarde alguns segundos."))
            return
        d = CaptureDialog(self, self.win.state, self.label, self.kind)
        if d.exec() == QDialog.Accepted and d.result_binding:
            b = d.result_binding
            if b not in self.bindings:
                self.bindings.append(b)
            self.refresh(); self.changed.emit()

    def set_active(self, v):
        C = arcade_theme.C
        c = C.RED if v > 0.5 else (C.ORANGE if v > 0.05 else C.BORDER_STRONG)
        self.lamp.setStyleSheet(f"color:{c}; font-size:14px;")


# ======================================================================== Banapass
def new_access_code(existing):
    while True:
        code = "3" + "".join(random.choice("0123456789") for _ in range(19))
        if code not in existing:
            return code


def new_chip_id():
    return "".join(random.choice("0123456789ABCDEF") for _ in range(32))


def load_cards():
    out = []
    if os.path.isdir(CARDS):
        for n in sorted(os.listdir(CARDS)):
            if n.endswith(".json"):
                p = os.path.join(CARDS, n)
                try:
                    with open(p, encoding="utf-8") as f:
                        c = json.load(f)
                    if c.get("access_code"):
                        c["_file"] = p
                        out.append(c)
                except (OSError, ValueError):
                    pass
    return out


def write_card(c):
    c = dict(c)
    path = c.pop("_file", None) or os.path.join(CARDS, f"{c['access_code']}.json")
    os.makedirs(CARDS, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def fmt_time(t):
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(t)) if t else "—"


class BanapassTab(QWidget):
    """Cartões Banapass virtuais: cada cartão é um arquivo .json em recompdata/cards.
    O cartão ativo vai para a seção [Card] do mkdxhook.ini; o servidor local guarda o progresso nele."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        root = QVBoxLayout(self)
        info = QLabel(tx("Cada cartão é um <b>arquivo</b> (pasta <code>recompdata/cards</code>) com o seu próprio "
                         "jogador e progresso, guardados pelo servidor local que o <b>▶ Jogar</b> liga junto com o jogo "
                         "(nada é enviado para a internet). Escolha o cartão ativo e, quando o jogo pedir o Banapass, "
                         "aperte a tecla <b>Cartão</b> (padrão F2 / LB) ou o botão <b>Encostar cartão</b> aqui."))
        info.setWordWrap(True); root.addWidget(info)

        body = QHBoxLayout(); root.addLayout(body, 1)
        left = QVBoxLayout(); body.addLayout(left, 3)
        self.list = QListWidget(); self.list.currentRowChanged.connect(self.show_card)
        self.list.itemDoubleClicked.connect(lambda *_: self.activate())
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, fn in (("＋ Novo cartão", self.create), ("Renomear", self.rename), ("Excluir", self.delete)):
            b = QPushButton(tx(text)); b.clicked.connect(fn); row.addWidget(b)
        left.addLayout(row)
        row2 = QHBoxLayout()
        for text, fn in (("Importar…", self.import_card), ("Exportar…", self.export_card), ("Abrir pasta", self.open_dir)):
            b = QPushButton(tx(text)); b.clicked.connect(fn); row2.addWidget(b)
        left.addLayout(row2)

        right = QVBoxLayout(); body.addLayout(right, 4)
        det = QGroupBox(tx("Cartão selecionado")); dl = QGridLayout(det)
        self.f = {}
        for i, (k, t) in enumerate((("name", "Nome do cartão"), ("player", "Jogador no jogo"), ("amid", "AMID"),
                                    ("access", "Código de acesso"), ("chip", "Chip ID"), ("created", "Criado em"),
                                    ("used", "Último uso"), ("save", "Progresso salvo"),
                                    ("online", "Nome online"), ("coins", "Moedas"),
                                    ("plate", "Placa de rank"),
                                    ("account", "Conta local"))):
            dl.addWidget(QLabel(tx(t) + ":"), i, 0)
            l = QLabel("—"); l.setTextInteractionFlags(Qt.TextSelectableByMouse); l.setWordWrap(True)
            dl.addWidget(l, i, 1); self.f[k] = l
        right.addWidget(det)
        onrow = QHBoxLayout()
        self.online_edit = QLineEdit()
        self.online_edit.setPlaceholderText(tx("Nome online (partidas online; vazio = nome do jogador)"))
        self.online_edit.setMaxLength(32)
        b_on = QPushButton(tx("Definir nome online")); b_on.clicked.connect(self.set_online_name)
        onrow.addWidget(self.online_edit, 1); onrow.addWidget(b_on)
        right.addLayout(onrow)
        self._online_for = None
        coinrow = QHBoxLayout()
        self.coins_edit = QLineEdit()
        self.coins_edit.setPlaceholderText(tx("Moedas (vazio = as do jogo)"))
        b_coins = QPushButton(tx("Definir moedas")); b_coins.clicked.connect(self.set_coins)
        b_coins_clear = QPushButton(tx("Usar as do jogo")); b_coins_clear.clicked.connect(self.clear_coins)
        coinrow.addWidget(self.coins_edit, 1); coinrow.addWidget(b_coins); coinrow.addWidget(b_coins_clear)
        right.addLayout(coinrow)
        self._coins_for = None
        act = QHBoxLayout()
        self.b_use = QPushButton("✔ " + tx("Usar este cartão")); self.b_use.clicked.connect(self.activate)
        self.b_use.setProperty("primary", True)
        self.b_insert = QPushButton("💳 " + tx("Encostar cartão no leitor")); self.b_insert.clicked.connect(self.insert)
        self.b_insert.setProperty("big", True)
        act.addWidget(self.b_use); act.addWidget(self.b_insert)
        right.addLayout(act)
        self.active_l = QLabel(); self.active_l.setWordWrap(True); right.addWidget(self.active_l)
        # Leitor físico (opcional): virtual = o cartão acima · pn53x = PN532/leitor simulado
        phys = QGroupBox(tx("Leitor físico (opcional)")); pl = QGridLayout(phys)
        self.reader = QComboBox()
        self.reader.addItem(tx("Virtual (o cartão escolhido aqui)"), "virtual")
        self.reader.addItem(tx("PN53x (leitor USB ou simulado)"), "pn53x")
        cur = str(self.win.cfg.get("Card", "Reader", fallback="virtual")).strip().lower()
        self.reader.setCurrentIndex(max(0, self.reader.findData(cur)))
        self.reader.currentIndexChanged.connect(self.reader_changed)
        pl.addWidget(QLabel(tx("Leitor de cartão")), 0, 0); pl.addWidget(self.reader, 0, 1)
        self.reader_port = QLineEdit(str(self.win.cfg.get("Card", "ReaderPort", fallback="")))
        self.reader_port.setPlaceholderText("COM4" if paths.WINDOWS else "/dev/ttyUSB0")
        self.reader_port.editingFinished.connect(self.reader_changed)
        pl.addWidget(QLabel(tx("Porta do leitor")), 1, 0); pl.addWidget(self.reader_port, 1, 1)
        self.reader_key = QLineEdit(str(self.win.cfg.get("Card", "KeyDll", fallback="")))
        self.reader_key.setPlaceholderText(tx("DLL original do bngrw (chaves de geração, opcional)"))
        self.reader_key.editingFinished.connect(self.reader_changed)
        pl.addWidget(QLabel(tx("Chaves")), 2, 0); pl.addWidget(self.reader_key, 2, 1)
        note = QLabel(tx("sim = leitor simulado · sim:arquivo = imagem MIFARE · COM4 = leitor USB. "
                         "Com o leitor físico, encoste o cartão quando o jogo pedir."))
        note.setWordWrap(True); note.setProperty("role", "muted")
        pl.addWidget(note, 3, 0, 1, 2)
        right.addWidget(phys)
        srv = QGroupBox(tx("Servidor local (últimas mensagens)")); sl = QVBoxLayout(srv)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(400)
        self.log.setProperty("mono", True)
        sl.addWidget(self.log)
        right.addWidget(srv, 1)

        self.cards = []
        if not self.active_code():
            # sem cartão no .ini: o jogo usa o código padrão do mkdxhook; se ele já virou cartão, marcá-lo ativo
            default = "30764352518498791337"
            c = next((x for x in load_cards() if x["access_code"] == default), None)
            if c: self.set_active(c, quiet=True)
        self.reload()
        self.t = QTimer(self); self.t.timeout.connect(self.poll); self.t.start(1500)
        self.log_pos = 0

    # ---------------------------------------------------------------- dados
    def active_code(self):
        return self.win.cfg.get("Card", "AccessCode", fallback="")

    def reload(self, keep=None):
        cur = keep or (self.cards[self.list.currentRow()]["access_code"]
                       if 0 <= self.list.currentRow() < len(self.cards) else self.active_code())
        self.cards = load_cards()
        if not self.cards:
            # primeiro uso: cria um cartão inicial já ativo
            c = {"name": tx("Meu cartão"), "access_code": new_access_code(set()), "chip_id": new_chip_id(),
                 "created": int(time.time())}
            write_card(c); self.cards = load_cards()
            self.set_active(self.cards[0], quiet=True)
        act = self.active_code()
        self.list.blockSignals(True); self.list.clear()
        sel = 0
        for i, c in enumerate(self.cards):
            star = "★ " if c["access_code"] == act else "   "
            pl = idmod.online_name_or_player(c) or tx("sem jogador ainda")
            it = QListWidgetItem(f"{star}{c.get('name', tx('Cartão'))}  —  {pl}")
            if c["access_code"] == act:
                f = it.font(); f.setBold(True); it.setFont(f)
            self.list.addItem(it)
            if c["access_code"] == cur: sel = i
        self.list.blockSignals(False)
        self.list.setCurrentRow(sel); self.show_card(sel)
        a = next((c for c in self.cards if c["access_code"] == act), None)
        self.active_l.setText(tx("Cartão ativo: <b>{name}</b> ({code})", name=a.get("name"), code=a["access_code"]) if a else
                              "<span style='color:#e6a028'>" + tx("Nenhum cartão ativo — escolha um e clique em “Usar este cartão”.") + "</span>")

    def sel(self):
        r = self.list.currentRow()
        return self.cards[r] if 0 <= r < len(self.cards) else None

    def show_card(self, r):
        c = self.cards[r] if 0 <= r < len(self.cards) else None
        if not c:
            for l in self.f.values(): l.setText("—")
            self.f["plate"].setStyleSheet("")
            return
        d = c.get("data", {})
        self.f["name"].setText(c.get("name", ""))
        self.f["player"].setText(c.get("player_name") or "— " + tx("(o jogo pede o nome na 1ª vez)"))
        self.f["amid"].setText(str(c.get("amid", "—")))
        self.f["access"].setText(" ".join(c["access_code"][i:i + 4] for i in range(0, len(c["access_code"]), 4)))
        self.f["chip"].setText(c.get("chip_id", ""))
        self.f["created"].setText(fmt_time(c.get("created")))
        self.f["used"].setText(fmt_time(c.get("last_used")))
        self.f["save"].setText(tx("sim") + " (" + fmt_time(d.get("player_save_time")) + ")" if d.get("player_save") else tx("ainda não"))
        r = idmod.resolve(c)
        hint = {"player": tx("nome no jogo"), "card": tx("nome do cartão")}.get(r["online_name_source"], "")
        self.f["online"].setText(r["online_name"] + (f" ({hint})" if hint else ""))
        self.f["coins"].setText(
            f"{r['coins']} ({tx('definido')})" if r["coins_override"] is not None
            else f"{r['coins']} ({tx('do jogo')})")
        self.f["plate"].setText(f"{r['plate_label']} · {r['rank_name']} · {r['rank_points']} pts"
                                f" · save rev {r['card_save']['revision']}")
        self.f["plate"].setStyleSheet(
            f"background:{r['plate_accent']};color:#111111;padding:4px;border-radius:4px;font-weight:700;")
        self.f["account"].setText(r["account_id"] or "—")
        if self._online_for != c["access_code"]:
            # Só troca o campo ao trocar de cartão (não apagar o que está sendo digitado).
            self._online_for = c["access_code"]
            self.online_edit.setText(r["online_name"] if r["online_name_source"] == "explicit" else "")
        if self._coins_for != c["access_code"]:
            self._coins_for = c["access_code"]
            self.coins_edit.setText(str(r["coins_override"]) if r["coins_override"] is not None else "")

    def set_online_name(self):
        c = self.sel()
        if not c: return
        fresh = next((x for x in load_cards() if x["access_code"] == c["access_code"]), c)
        try:
            r = idmod.set_online_name(fresh, self.online_edit.text())
        except idmod.IdentityError as e:
            QMessageBox.warning(self, tx("Nome online"), str(e)); return
        write_card(fresh)
        self.reload(keep=c["access_code"])
        name = r["online_name"]
        self.win.status.setText("✔ " + tx("Nome online definido: {name}", name=name))

    def set_coins(self):
        c = self.sel()
        if not c: return
        raw = self.coins_edit.text().strip()
        try:
            value = int(raw) if raw else None
        except ValueError:
            QMessageBox.warning(self, tx("Moedas"), tx("Moedas devem ser um número inteiro.")); return
        fresh = next((x for x in load_cards() if x["access_code"] == c["access_code"]), c)
        try:
            r = idmod.set_coins(fresh, value)
        except idmod.IdentityError as e:
            QMessageBox.warning(self, tx("Moedas"), str(e)); return
        write_card(fresh)
        self.reload(keep=c["access_code"])
        self.win.status.setText("✔ " + (
            tx("Moedas definidas: {n}", n=r["coins"]) if value is not None
            else tx("Moedas do jogo em uso")))

    def clear_coins(self):
        self.coins_edit.setText("")
        self.set_coins()

    def set_active(self, c, quiet=False):
        cfg = self.win.cfg
        if not cfg.has_section("Card"): cfg.add_section("Card")
        cfg.set("Card", "AccessCode", c["access_code"])
        cfg.set("Card", "ChipId", c.get("chip_id") or new_chip_id())
        cfg.set("Card", "Name", c.get("name", "")[:40])
        self.win._card_dirty = True
        self.win.save()
        if not quiet:
            self.win.status.setText("✔ " + tx("Cartão ativo: {name}", name=c.get("name")))

    # ---------------------------------------------------------------- ações
    def create(self):
        name, ok = QInputDialog.getText(self, tx("Novo cartão Banapass"), tx("Nome do cartão (só para você identificar):"),
                                        text=tx("Cartão {n}", n=len(self.cards) + 1))
        if not ok: return
        c = {"name": name.strip() or tx("Cartão"), "access_code": new_access_code({x["access_code"] for x in self.cards}),
             "chip_id": new_chip_id(), "created": int(time.time())}
        write_card(c)
        if QMessageBox.question(self, tx("Novo cartão"), tx("Usar este cartão agora?")) == QMessageBox.Yes:
            self.set_active(c)
        self.reload(keep=c["access_code"])

    def rename(self):
        c = self.sel()
        if not c: return
        name, ok = QInputDialog.getText(self, tx("Renomear"), tx("Novo nome do cartão:"), text=c.get("name", ""))
        if ok and name.strip():
            fresh = next((x for x in load_cards() if x["access_code"] == c["access_code"]), c)
            fresh["name"] = name.strip(); write_card(fresh)
            if c["access_code"] == self.active_code(): self.set_active(fresh, quiet=True)
            self.reload(keep=c["access_code"])

    def delete(self):
        c = self.sel()
        if not c: return
        if QMessageBox.question(self, tx("Excluir cartão"),
                                tx("Excluir o cartão “{name}” e o progresso do jogador {player}?\n\n"
                                   "O arquivo vai para cards/lixeira (dá para recuperar).",
                                   name=c.get("name"), player=c.get("player_name") or "")) != QMessageBox.Yes:
            return
        trash = os.path.join(CARDS, "lixeira"); os.makedirs(trash, exist_ok=True)
        shutil.move(c["_file"], os.path.join(trash, f"{int(time.time())}-{os.path.basename(c['_file'])}"))
        if c["access_code"] == self.active_code():
            self.win.cfg.remove_option("Card", "AccessCode"); self.win.save()
        self.reload()

    def activate(self):
        c = self.sel()
        if c:
            self.set_active(c); self.reload(keep=c["access_code"])

    def insert(self):
        c = self.sel()
        if c and c["access_code"] != self.active_code():
            self.set_active(c); self.reload(keep=c["access_code"])
        cfg = self.win.cfg
        if not cfg.has_section("Card"): cfg.add_section("Card")
        disk = configparser.ConfigParser(interpolation=None, strict=False); disk.optionxform = str
        disk.read(INI, encoding="utf-8")
        cur = max(cfg.getint("Card", "InsertRequest", fallback=0), disk.getint("Card", "InsertRequest", fallback=0))
        cfg.set("Card", "InsertRequest", str(cur + 1))
        self.win._card_dirty = True
        self.win.save()
        self.win.status.setText("💳 " + tx("Cartão encostado — vale na próxima vez que o jogo pedir o Banapass."))

    def reader_changed(self):
        """[Card] Reader/ReaderPort/KeyDll: virtual (padrão) ou o leitor físico PN53x."""
        cfg = self.win.cfg
        if not cfg.has_section("Card"): cfg.add_section("Card")
        cfg.set("Card", "Reader", self.reader.currentData())
        for key, edit in (("ReaderPort", self.reader_port), ("KeyDll", self.reader_key)):
            v = edit.text().strip()
            if v: cfg.set("Card", key, v)
            else: cfg.remove_option("Card", key)
        self.win._card_dirty = True
        self.win.save()
        self.win.status.setText("✔ " + tx("Leitor de cartão salvo (vale na próxima vez que o jogo abrir)."))

    def export_card(self):
        c = self.sel()
        if not c: return
        path, _ = QFileDialog.getSaveFileName(self, tx("Exportar cartão"), os.path.join(HOME, f"{c.get('name', 'cartao')}.banapass.json"),
                                              tx("Cartão Banapass") + " (*.json)")
        if path:
            src = dict(c); src.pop("_file", None)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(src, f, ensure_ascii=False, indent=1)
            self.win.status.setText("✔ " + tx("Cartão exportado para {path}", path=path))

    def import_card(self):
        path, _ = QFileDialog.getOpenFileName(self, tx("Importar cartão"), HOME, tx("Cartão Banapass") + " (*.json)")
        if not path: return
        try:
            with open(path, encoding="utf-8") as f:
                c = json.load(f)
            assert c.get("access_code", "").isdigit() and len(c["access_code"]) == 20
        except Exception:
            QMessageBox.warning(self, tx("Importar"), tx("Esse arquivo não é um cartão Banapass exportado por aqui.")); return
        if any(x["access_code"] == c["access_code"] for x in self.cards):
            if QMessageBox.question(self, tx("Importar"), tx("Já existe um cartão com esse código. Substituir pelo arquivo importado?")) != QMessageBox.Yes:
                return
        c.pop("_file", None); write_card(c); self.reload(keep=c["access_code"])

    def open_dir(self):
        plat.open_folder(CARDS)

    def poll(self):
        # o servidor pode ter trocado o cartão ativo (janela de escolha): recarrega o [Card] do disco
        try:
            mt = os.path.getmtime(INI)
            if mt != getattr(self.win, "_ini_mtime", mt):
                disk = configparser.ConfigParser(interpolation=None, strict=False); disk.optionxform = str
                disk.read(INI, encoding="utf-8")
                if disk.has_section("Card"):
                    for k, v in disk.items("Card"): self.win.cfg.set("Card", k, v)
                self.win._ini_mtime = mt
                self.reload()
        except (OSError, configparser.Error):
            pass
        # atualiza a lista quando o servidor grava algo e mostra o log do servidor
        try:
            sz = os.path.getsize(SERVER_LOG)
        except OSError:
            return
        if sz < self.log_pos: self.log_pos = 0
        if sz > self.log_pos:
            with open(SERVER_LOG, encoding="utf-8", errors="replace") as f:
                f.seek(max(self.log_pos, sz - 20000)); txt = f.read()
            self.log_pos = sz
            for ln in txt.splitlines():
                if "<-" in ln or "->" in ln: continue      # só as mensagens legíveis
                self.log.appendPlainText(ln)
            self.reload()


SYNC_PHASE_TEXT = {
    "disabled": "Sincronização automática desligada (CardSync = 0).",
    "no-service": "Sem URL do serviço.",
    "no-token": "Sem token guardado: entre na conta.",
    "token-other-service": "O token guardado é de outro serviço: entre de novo.",
    "never-synced": "Este cartão ainda não foi sincronizado.",
    "local-changes": "Há mudanças locais ainda não enviadas (push).",
    "remote-ahead": "O serviço tem uma revisão mais nova (pull).",
    "remote-behind": "O serviço está numa revisão anterior à última vista (restaurado?).",
    "remote-empty": "O serviço não tem cartão salvo para esta conta (envie com push).",
    "conflict": "Conflito: o serviço e o cartão local mudaram desde a última sincronização.",
    "in-sync": "Sem mudanças conhecidas desde a última sincronização.",
}


class AccountSyncTab(QWidget):
    """Conta e sincronização (C3): opt-in account service and fork-card sync.

    The bearer token is written only to <data>/identity.token.json (0600) by
    agdx.identity; this tab shows whether one exists, never the token itself,
    and keeps it out of mkdxhook.ini and the card files.
    """

    finished = Signal(object, object)      # (result, error) from the worker thread

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.busy = False
        self.progress = None
        self.remote = None                 # last card-save reply seen (or {"revision": None})
        self.remote_checked = False
        root = QVBoxLayout(self)
        info = QLabel(tx(
            "Conta e sincronização do cartão (C3), opcional e desligada por padrão. "
            "O token fica só em <code>identity.token.json</code> (0600) neste computador: "
            "ele nunca é mostrado aqui, nem gravado no <code>mkdxhook.ini</code> ou no cartão. "
            "Este é o serviço próprio do fork, não a conta do TeknoParrot nem a All.Net da Namco."))
        info.setWordWrap(True)
        root.addWidget(info)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget(); il = QVBoxLayout(inner)

        sg = QGroupBox(tx("Serviço")); sl = QGridLayout(sg)
        # The fields edit the INI; the status block below shows what is in
        # effect (the env overrides can still win at runtime).
        self.service = QLineEdit(idmod.read_ini_value(INI, "Account", "ServiceUrl"))
        self.service.setObjectName("account_service")
        self.service.setPlaceholderText("http://127.0.0.1:8080 · https://servidor:18443")
        self.service.setToolTip(tx("ARCADEGDX_ACCOUNT_SERVICE sobrepõe este valor em execução."))
        self.service.editingFinished.connect(self.save_settings)
        sl.addWidget(QLabel(tx("URL do serviço")), 0, 0)
        sl.addWidget(self.service, 0, 1, 1, 2)
        self.card_sync = QCheckBox(tx("Sincronizar o cartão ativo ao entrar e sair do jogo (CardSync)"))
        self.card_sync.setObjectName("account_card_sync")
        self.card_sync.setToolTip(tx(
            "Desligado por padrão: sem esta opção o jogo nunca usa a rede. "
            "Precisa da URL, de um token guardado e de um cartão ativo."))
        self.card_sync.setChecked(idmod.card_sync_enabled(INI))
        self.card_sync.toggled.connect(self.save_settings)
        sl.addWidget(self.card_sync, 1, 0, 1, 3)
        self.ca_file = QLineEdit(idmod.read_ini_value(INI, "Account", "CACert"))
        self.ca_file.setObjectName("account_ca_cert")
        self.ca_file.setPlaceholderText(tx("vazio = confiança do sistema (CA do SO ou SSL_CERT_FILE)"))
        self.ca_file.setToolTip(tx("ARCADEGDX_ACCOUNT_CA sobrepõe este valor em execução."))
        self.ca_file.editingFinished.connect(self.save_settings)
        b_ca = QPushButton(tx("Procurar…")); b_ca.clicked.connect(self.browse_ca)
        sl.addWidget(QLabel(tx("CA do serviço (PEM)")), 2, 0)
        sl.addWidget(self.ca_file, 2, 1); sl.addWidget(b_ca, 2, 2)
        ca_note = QLabel(tx(
            "Servidor com certificado autoassinado: aponte para o ca.crt dele "
            "(ou instale a CA no sistema e deixe vazio)."))
        ca_note.setWordWrap(True); ca_note.setProperty("role", "muted")
        sl.addWidget(ca_note, 3, 0, 1, 3)
        il.addWidget(sg)

        ag = QGroupBox(tx("Conta no serviço")); al = QGridLayout(ag)
        self.account = QLineEdit()
        self.account.setObjectName("account_name")
        self.account.setPlaceholderText(tx("nome da conta ou acct_…"))
        self.pin = QLineEdit()
        self.pin.setObjectName("account_pin")
        self.pin.setEchoMode(QLineEdit.Password)
        self.pin.setPlaceholderText(tx("PIN (opcional)"))
        self.pin.returnPressed.connect(self.login)
        b_login = QPushButton(tx("Entrar")); b_login.clicked.connect(self.login)
        b_create = QPushButton(tx("Criar conta")); b_create.clicked.connect(self.create_account)
        b_logout = QPushButton(tx("Apagar token guardado")); b_logout.clicked.connect(self.logout)
        al.addWidget(QLabel(tx("Conta")), 0, 0); al.addWidget(self.account, 0, 1)
        al.addWidget(QLabel(tx("PIN")), 1, 0); al.addWidget(self.pin, 1, 1)
        al.addWidget(b_login, 2, 0); al.addWidget(b_create, 2, 1); al.addWidget(b_logout, 2, 2)
        self.account_state = QLabel(); self.account_state.setWordWrap(True)
        self.account_state.setObjectName("account_token_state")
        al.addWidget(self.account_state, 3, 0, 1, 3)
        il.addWidget(ag)

        yg = QGroupBox(tx("Sincronização do cartão")); yl = QVBoxLayout(yg)
        self.status_label = QLabel(); self.status_label.setWordWrap(True)
        self.status_label.setObjectName("account_sync_status")
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        yl.addWidget(self.status_label)
        row = QHBoxLayout()
        b_refresh = QPushButton("🔄 " + tx("Verificar serviço")); b_refresh.clicked.connect(self.check_remote)
        self.b_push = QPushButton("⬆ " + tx("Enviar (push)")); self.b_push.clicked.connect(self.push)
        self.b_pull = QPushButton("⬇ " + tx("Baixar (pull)")); self.b_pull.clicked.connect(self.pull)
        row.addWidget(b_refresh); row.addWidget(self.b_push); row.addWidget(self.b_pull)
        yl.addLayout(row)
        self.force = QCheckBox(tx("Forçar o pull (substitui o cartão local; backup antes)"))
        self.force.setObjectName("account_force_pull")
        yl.addWidget(self.force)
        il.addWidget(yg)
        il.addStretch(1)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)
        self.login_btns = [b_login, b_create, b_logout]
        self.sync_btns = [b_refresh, self.b_push, self.b_pull]
        self.finished.connect(self._on_finished)
        self.refresh()

    # ------------------------------------------------------------ state
    def _store(self):
        return idmod.token_store_path(paths.DATA)

    def _active_access(self):
        return str(self.win.cfg.get("Card", "AccessCode", fallback="") or "")

    def _service(self):
        return self.service.text().strip().rstrip("/")

    def _status(self):
        return idmod.sync_status(ini_path=INI, cards_dir=CARDS, data_dir=paths.DATA,
                                 access_code=self._active_access())

    def _token(self, service):
        doc = idmod.load_token_store(self._store())
        token = str(doc.get("token") or "")
        if not token:
            self._error(tx("Conta"), tx("Sem token guardado: entre na conta primeiro."))
            return ""
        if str(doc.get("service") or "").rstrip("/") != service.rstrip("/"):
            self._error(tx("Conta"), tx("O token guardado é de outro serviço: entre de novo."))
            return ""
        return token

    def refresh(self, *_):
        st = self._status()
        phase = idmod.sync_phase(st, self.remote if self.remote_checked else None)
        remote = "?"
        if self.remote_checked:
            rev = (self.remote or {}).get("revision")
            remote = "—" if rev is None else str(rev)
        lines = [
            f"{tx('Ativação')}: {tx('ligada') if st['enabled'] else tx('desligada')}",
            f"{tx('Serviço')}: {st['service'] or '—'}",
            f"{tx('CA do serviço')}: {st['ca_file'] or tx('confiança do sistema')}",
            f"{tx('Token')}: {tx('guardado') if st['token_stored'] else tx('não guardado')}"
            + (f" ({st['token_account_id']})" if st["token_account_id"] else ""),
            f"{tx('Cartão ativo')}: {st['card_name'] or '—'} ({st['access_code'] or '—'})",
            f"{tx('Revisão local do cartão')}: {st['local_revision'] if st['local_revision'] is not None else '—'}",
            f"{tx('Última revisão sincronizada')}: "
            f"{st['last_revision'] if st['last_revision'] is not None else '—'}"
            + (f" · {fmt_time(st['last_synced_at'])}" if st["last_synced_at"] else ""),
            f"{tx('Revisão no serviço')}: {remote}",
            f"{tx('Estado')}: {tx(SYNC_PHASE_TEXT[phase])}",
        ]
        self.status_label.setText("<br>".join(lines))
        self.account_state.setText(
            tx("Token: guardado ({account})", account=st["token_account_id"] or "?")
            if st["token_stored"] else tx("Token: não guardado"))
        return st

    def save_settings(self, *_):
        cfg = self.win.cfg
        if not cfg.has_section("Account"):
            cfg.add_section("Account")
        service = self._service()
        if service: cfg.set("Account", "ServiceUrl", service)
        else: cfg.remove_option("Account", "ServiceUrl")
        cfg.set("Account", "CardSync", "1" if self.card_sync.isChecked() else "0")
        ca = self.ca_file.text().strip()
        if ca: cfg.set("Account", "CACert", os.path.expanduser(ca))
        else: cfg.remove_option("Account", "CACert")
        self.win.save()
        self.refresh()

    def browse_ca(self):
        start = os.path.dirname(self.ca_file.text().strip()) or HOME
        path, _ = QFileDialog.getOpenFileName(
            self, tx("CA do serviço"), start,
            tx("Certificados") + " (*.pem *.crt *.cer);;* (*)")
        if path:
            self.ca_file.setText(path)
            self.save_settings()

    # ------------------------------------------------------------ account
    @staticmethod
    def _remember_token(store, service, reply):
        if not isinstance(reply, dict) or not reply.get("token"):
            raise idmod.RemoteError(0, {"error": "login reply has no token"})
        ident = reply.get("identity") or {}
        expires = reply.get("expires_at")
        try:
            expires = int(expires or 0)
        except (TypeError, ValueError):
            expires = 0
        idmod.save_token_store(store, service=service,
                               account_id=str(ident.get("account_id") or ""),
                               token=str(reply["token"]), expires_at=expires)
        return {"identity": ident, "expires_at": expires}

    def _login_worker(self, service, identifier, pin, ca):
        client = idmod.RemoteClient(service, ca_file=ca)
        return self._remember_token(self._store(), client.service,
                                    client.login(identifier, pin))

    def login(self):
        service = self._service()
        identifier = self.account.text().strip()
        if not service:
            self._error(tx("Conta"), tx("Preencha a URL do serviço.")); return
        if not identifier:
            self._error(tx("Conta"), tx("Digite o nome ou o id da conta.")); return
        pin, ca = self.pin.text(), self.ca_file.text().strip()
        self._run(tx("Entrando na conta…"),
                  lambda: self._login_worker(service, identifier, pin, ca))

    def _create_worker(self, service, name, pin, ca):
        client = idmod.RemoteClient(service, ca_file=ca)
        created = client.create_account(name, pin)
        account = str(created.get("account_id") or "") if isinstance(created, dict) else ""
        out = self._remember_token(self._store(), client.service,
                                   client.login(account or name, pin))
        out["account"] = created
        return out

    def create_account(self):
        service = self._service()
        name = self.account.text().strip()
        if not service:
            self._error(tx("Conta"), tx("Preencha a URL do serviço.")); return
        if not name:
            self._error(tx("Conta"), tx("Digite o nome da nova conta.")); return
        pin, ca = self.pin.text(), self.ca_file.text().strip()
        self._run(tx("Criando a conta…"),
                  lambda: self._create_worker(service, name, pin, ca))

    def logout(self):
        if not self._confirm(tx("Apagar token"),
                             tx("Apagar o token guardado deste computador? "
                                "Você terá de entrar de novo para sincronizar.")):
            return
        try:
            removed = idmod.clear_token_store(self._store())
        except idmod.IdentityError as exc:
            self._error(tx("Conta"), str(exc)); return
        self.remote = None; self.remote_checked = False
        self._info(tx("Conta"), tx("Token apagado.") if removed else tx("Nenhum token guardado."))
        self.refresh()

    # ------------------------------------------------------------ sync
    def _remote_worker(self, service, token, account, ca):
        client = idmod.RemoteClient(service, token=token, ca_file=ca)
        try:
            return {"remote": client.card_save(account)}
        except idmod.RemoteError as exc:
            if exc.status == 404:
                return {"remote": {"revision": None}}
            raise

    def check_remote(self):
        service = self._service()
        if not service:
            self._error(tx("Sincronização"), tx("Preencha a URL do serviço.")); return
        token = self._token(service)
        if not token:
            return
        account = str(idmod.load_token_store(self._store()).get("account_id") or "")
        if not account:
            self._error(tx("Conta"), tx("O token guardado não tem id de conta: entre de novo.")); return
        ca = self.ca_file.text().strip()
        self._run(tx("Consultando o serviço…"),
                  lambda: self._remote_worker(service, token, account, ca))

    def push(self):
        service = self._service()
        if not service:
            self._error(tx("Sincronização"), tx("Preencha a URL do serviço.")); return
        access = self._active_access()
        if not access:
            self._error(tx("Sincronização"), tx("Escolha um cartão ativo na aba Banapass.")); return
        token = self._token(service)
        if not token:
            return
        st = self._status()
        expected = st["last_revision"]
        if not self._confirm(
                tx("Enviar o cartão"),
                tx("Enviar o cartão ativo “{name}” ({code}) para {service}?\n\n"
                   "Revisão esperada no serviço: {rev}. O serviço guarda as revisões anteriores.",
                   name=st["card_name"] or "?", code=access, service=service,
                   rev=("—" if expected is None else expected))):
            return
        ca, cards = self.ca_file.text().strip(), CARDS
        self._run(tx("Enviando o cartão…"),
                  lambda: idmod.sync_push(cards, access, service, token,
                                          expected_revision=expected, ca_file=ca))

    def pull(self):
        service = self._service()
        if not service:
            self._error(tx("Sincronização"), tx("Preencha a URL do serviço.")); return
        token = self._token(service)
        if not token:
            return
        st = self._status()
        extra = ""
        if st["local_changed"]:
            extra = "\n\n" + tx("Atenção: há mudanças locais não sincronizadas; "
                                "sem “Forçar” o pull é recusado.")
        if not self._confirm(
                tx("Baixar o cartão"),
                tx("Baixar a revisão mais nova do serviço e substituir o cartão local {code}?\n\n"
                   "O cartão local é copiado para cards/backup antes de ser substituído.",
                   code=st["access_code"] or "?") + extra):
            return
        ca, cards, force = self.ca_file.text().strip(), CARDS, self.force.isChecked()
        access = st["access_code"]
        self._run(tx("Baixando o cartão…"),
                  lambda: idmod.sync_pull(cards, service, token, access_code=access,
                                          force=force, ca_file=ca))

    # ------------------------------------------------------------ worker
    def _run(self, label, fn):
        if self.busy:
            return
        self.busy = True
        self._set_busy(True)
        self.progress = QProgressDialog(tx(label), "", 0, 0, self)
        self.progress.setWindowTitle(tx("Conta e sincronização"))
        self.progress.setCancelButton(None)
        self.progress.setMinimumDuration(0)
        self.progress.setWindowModality(Qt.WindowModal)
        self.progress.show()

        def work():
            try:
                result, error = fn(), None
            except Exception as exc:          # shown to the user; never raised in the thread
                result, error = None, exc
            try:
                self.finished.emit(result, error)
            except RuntimeError:
                pass                          # the window closed while the worker ran

        threading.Thread(target=work, daemon=True).start()

    def _set_busy(self, busy):
        for b in self.login_btns + self.sync_btns:
            b.setEnabled(not busy)

    def _on_finished(self, result, error):
        self.busy = False
        if self.progress is not None:
            self.progress.close()
            self.progress = None
        self._set_busy(False)
        self.pin.clear()
        if error is not None:
            self._handle_error(error)
        elif isinstance(result, dict):
            self._handle_result(result)
        self.refresh()

    def _handle_result(self, result):
        if "remote" in result:
            remote = result.get("remote")
            self.remote = remote if isinstance(remote, dict) else {}
            self.remote_checked = True
            return
        if "account" in result:
            created = result.get("account") or {}
            self._info(tx("Conta"), tx("Conta criada: {account}.",
                                       account=created.get("account_id") or "?"))
            self.remote = None; self.remote_checked = False
            return
        if "identity" in result:
            ident = result.get("identity") or {}
            self._info(tx("Conta"), tx("Conectado à conta {account}.",
                                       account=ident.get("account_id") or "?"))
            self.remote = None; self.remote_checked = False
            return
        if result.get("pushed"):
            rev = result.get("revision")
            self.remote = {"revision": rev}; self.remote_checked = True
            self._info(tx("Sincronização"),
                       tx("Nada mudou: o serviço já tinha esta revisão {rev}.", rev=rev)
                       if result.get("idempotent")
                       else tx("Cartão enviado: revisão {rev}.", rev=rev))
            return
        if "pulled" in result:
            if result.get("pulled"):
                self.remote = {"revision": result.get("revision")}
                self.remote_checked = True
                self._info(tx("Sincronização"),
                           tx("Cartão baixado: revisão {rev}.", rev=result.get("revision")))
            else:
                self._info(tx("Sincronização"),
                           tx("Nada a baixar: {reason}.", reason=result.get("reason") or "?"))

    def _handle_error(self, error):
        if isinstance(error, idmod.RemoteError):
            payload = error.payload
            message = payload
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                message = payload["error"].get("error") or payload["error"].get("code") or payload
            if error.status == 409:
                rev = None
                if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                    rev = payload["error"].get("current_revision")
                if rev is not None:
                    self.remote = {"revision": rev}; self.remote_checked = True
                self._error(tx("Conflito de sincronização"),
                            tx("O serviço está noutra revisão ({rev}) e recusou a gravação.\n\n"
                               "Use “Baixar (pull)” para trazer a revisão do serviço (com backup) "
                               "ou envie de novo depois de resolver as mudanças locais.",
                               rev=("?" if rev is None else rev)))
            elif error.status in (401, 403):
                self._error(tx("Conta"), tx("Token inválido ou de outra conta: entre de novo."))
            elif error.status == 404:
                self._error(tx("Sincronização"),
                            tx("O serviço não tem cartão salvo para esta conta."))
            else:
                hint = ""
                if "CERTIFICATE_VERIFY_FAILED" in str(message):
                    hint = "\n\n" + tx("Certificado não confiável: aponte a “CA do serviço” para o "
                                      "ca.crt do servidor ou instale a CA no sistema.")
                self._error(tx("Serviço indisponível"),
                            tx("Não foi possível falar com o serviço: {error}", error=message) + hint)
        elif isinstance(error, idmod.IdentityError):
            self._error(tx("Sincronização"), str(error))
        else:
            self._error(tx("Sincronização"), f"{type(error).__name__}: {error}")

    def _confirm(self, title, text):
        return QMessageBox.question(self, title, text) == QMessageBox.Yes

    def _error(self, title, text):
        QMessageBox.warning(self, title, text)

    def _info(self, title, text):
        QMessageBox.information(self, title, text)


class CloneTab(QWidget):
    """Clone battles (E7): local mkdx-clone/1 records, one per Banapass card.

    Storage/GUI only: with [Options] CloneBattles = 1 the local server hands
    these records to the guest's /avatar/getData (agdx/clone.py, agdx/server.py).
    Import/export move records between seats/installations. Recording here
    uses a single synthetic lap as the trace placeholder; record a real trace
    with `run.py clone record --trace ...` for that.
    """

    def __init__(self, win):
        super().__init__()
        self.win = win
        root = QVBoxLayout(self)
        info = QLabel(tx("Cada cartão pode ter <b>um clone</b> (arquivo em <code>recompdata/clones</code>, "
                         "esquema <code>mkdx-clone/1</code>). Com <b>CloneBattles</b> ligado nas Opções, o "
                         "servidor local entrega os clones ao jogo em <code>/avatar/getData</code>. Isto é o "
                         "nosso formato local — não é o esquema do TeknoParrot nem um dado da Namco. "
                         "A corrida de desafio do clone (sel=34) ainda não foi verificada ao vivo no fork; "
                         "o trace gravado aqui é só uma volta sintética de exemplo."))
        info.setWordWrap(True); root.addWidget(info)

        body = QHBoxLayout(); root.addLayout(body, 1)
        left = QVBoxLayout(); body.addLayout(left, 3)
        self.list = QListWidget(); self.list.currentRowChanged.connect(self.show_record)
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, fn in (("Atualizar", self.reload), ("Importar…", self.import_clone),
                         ("Exportar…", self.export_clone), ("Excluir", self.delete_clone),
                         ("Abrir pasta", self.open_dir)):
            b = QPushButton(tx(text)); b.clicked.connect(fn); row.addWidget(b)
        left.addLayout(row)
        self.active_l = QLabel(); self.active_l.setWordWrap(True); left.addWidget(self.active_l)

        right = QVBoxLayout(); body.addLayout(right, 4)
        det = QGroupBox(tx("Clone selecionado")); dl = QGridLayout(det)
        self.f = {}
        for i, (k, t) in enumerate((("name", "Nome"), ("owner", "Dono (cartão)"),
                                    ("revision", "Revisão"), ("record", "Desafios (V/D)"),
                                    ("items", "Itens"), ("style", "Estilo"),
                                    ("laps", "Voltas (ms)"), ("hash", "Trace (hash)"),
                                    ("updated", "Atualizado em"))):
            dl.addWidget(QLabel(tx(t) + ":"), i, 0)
            l = QLabel("—"); l.setTextInteractionFlags(Qt.TextSelectableByMouse); l.setWordWrap(True)
            dl.addWidget(l, i, 1); self.f[k] = l
        right.addWidget(det)

        form = QGroupBox(tx("Gravar clone do cartão ativo")); fl = QGridLayout(form)
        self.sp = {}
        def spin(key, label, lo, hi, value, row):
            fl.addWidget(QLabel(tx(label) + ":"), row, 0)
            s = QSpinBox(); s.setRange(lo, hi); s.setValue(value)
            fl.addWidget(s, row, 1); self.sp[key] = s; return s
        spin("chara", "Personagem", 0, 255, 0, 0)
        spin("kart", "Kart", 0, 255, 0, 1)
        spin("kart_color", "Cor do kart", 0, 255, 0, 2)
        spin("speed_milli", "Velocidade (milésimos)", 0, 2000, 1000, 3)
        spin("drift_milli", "Deriva (milésimos)", 0, 2000, 1000, 4)
        spin("dash_milli", "Largada (milésimos)", 0, 1000, 0, 5)
        spin("intelligence", "Inteligência", 0, 100, 0, 6)
        spin("lap", "Volta (ms)", 1000, 3600000, 45000, 7)
        self.item_spins = []
        fl.addWidget(QLabel(tx("Itens (id/nível)") + ":"), 8, 0)
        for n in range(3):
            ident = QSpinBox(); ident.setRange(0, 999)
            level = QSpinBox(); level.setRange(0, 99); level.setValue(1)
            holder = QWidget(); hl = QHBoxLayout(holder); hl.setContentsMargins(0, 0, 0, 0)
            hl.addWidget(ident); hl.addWidget(level); hl.addStretch(1)
            fl.addWidget(holder, 8, 1 + n)
            self.item_spins.append((ident, level))
        self.b_record = QPushButton(tx("Gravar clone do cartão ativo"))
        self.b_record.clicked.connect(self.record_clone)
        fl.addWidget(self.b_record, 9, 0, 1, 4)
        right.addWidget(form)
        right.addStretch(1)

        self.records = []
        self.reload()

    # ---------------------------------------------------------------- dados
    def _store(self):
        try:
            cfg = clone_plane.read_clone_config(INI)
            clones_dir = cfg.clones_dir
        except clone_plane.CloneError:
            clones_dir = paths.CLONES
        return clone_plane.CloneStore(
            clones_dir, card_resolver=lambda owner: clone_plane.load_card_by_access(owner))

    def _active_card(self):
        code = str(self.win.cfg.get("Card", "AccessCode", fallback="") or "")
        return clone_plane.load_card_by_access(code) if code else None

    def reload(self, keep=None):
        try:
            self.records = self._store().list()
        except Exception:
            self.records = []
        self.list.blockSignals(True); self.list.clear()
        sel = 0
        for i, r in enumerate(self.records):
            self.list.addItem(QListWidgetItem(
                f"{r.get('display_name', '?')} — {tx('Revisão')} {r.get('revision', 1)} "
                f"({r.get('wins', 0)}W/{r.get('losses', 0)}L)"))
            if keep and r.get("clone_id") == keep:
                sel = i
        self.list.blockSignals(False)
        if self.records:
            self.list.setCurrentRow(sel); self.show_record(sel)
        else:
            for l in self.f.values(): l.setText("—")
        card = self._active_card()
        if card:
            self.active_l.setText(tx("Cartão ativo: <b>{name}</b> ({code})",
                                     name=card.get("name", ""), code=card.get("access_code", "")))
        else:
            self.active_l.setText("<span style='color:#e6a028'>"
                                  + tx("Nenhum cartão ativo — escolha um e clique em “Usar este cartão”.") + "</span>")

    def sel(self):
        r = self.list.currentRow()
        return self.records[r] if 0 <= r < len(self.records) else None

    def show_record(self, r):
        rec = self.records[r] if 0 <= r < len(self.records) else None
        if not rec:
            for l in self.f.values(): l.setText("—")
            return
        ident = rec.get("identity", {}) if isinstance(rec.get("identity"), dict) else {}
        items = (rec.get("loadout") or {}).get("items", []) if isinstance(rec.get("loadout"), dict) else []
        style = rec.get("style", {}) if isinstance(rec.get("style"), dict) else {}
        trace = rec.get("trace", {}) if isinstance(rec.get("trace"), dict) else {}
        self.f["name"].setText(str(ident.get("name") or rec.get("display_name", "")))
        self.f["owner"].setText(str(rec.get("owner_id") or rec.get("account_id", "")))
        self.f["revision"].setText(str(rec.get("revision", "")))
        self.f["record"].setText(f"{rec.get('wins', 0)}W / {rec.get('losses', 0)}L / "
                                 f"{rec.get('challenges', 0)} {tx('desafios')}")
        self.f["items"].setText(", ".join(f"{it.get('id')}/{it.get('level')}" for it in items) or "—")
        self.f["style"].setText("speed %s · drift %s · dash %s · int %s" % (
            style.get("speed_rate", ""), style.get("drift_rate", ""),
            style.get("start_dash", ""), style.get("intelligence", "")))
        self.f["laps"].setText(", ".join(str(x) for x in trace.get("lap_times_ms", [])) or "—")
        self.f["hash"].setText(str(rec.get("trace_hash", ""))[:16] + "…")
        self.f["updated"].setText(str(rec.get("updated_at", "")))

    # ---------------------------------------------------------------- ações
    def record_clone(self):
        card = self._active_card()
        if not card:
            QMessageBox.warning(self, tx("Gravar clone"), tx("Nenhum cartão ativo — escolha um e clique em “Usar este cartão”."))
            return
        owner = clone_plane.card_owner(card)
        if not owner:
            QMessageBox.warning(self, tx("Gravar clone"), tx("Nenhum cartão ativo — escolha um e clique em “Usar este cartão”."))
            return
        payload = {
            "identity": {
                "name": clone_plane.resolved_identity_for_card(card)["name"],
                "chara": self.sp["chara"].value(), "chara_type": 0,
                "kart": self.sp["kart"].value(), "kart_color": self.sp["kart_color"].value(),
                "avatar_id": 0, "place_id": "JPN",
            },
            "loadout": {"items": [{"id": i.value(), "level": lv.value()}
                                  for i, lv in self.item_spins]},
            "style": {
                "speed_rate": self.sp["speed_milli"].value() / 1000.0,
                "drift_rate": self.sp["drift_milli"].value() / 1000.0,
                "start_dash": self.sp["dash_milli"].value() / 1000.0,
                "intelligence": self.sp["intelligence"].value(),
            },
            "trace": {"course_id": "", "mode": 1, "inputs": [], "lines": [],
                      "lap_times_ms": [self.sp["lap"].value()], "items_used": []},
        }
        try:
            rec = self._store().record(owner, payload,
                                       resolved=clone_plane.resolved_identity_for_card(card))
        except (clone_plane.CloneError, clone_plane.AvatarCloneError) as e:
            QMessageBox.warning(self, tx("Gravar clone"), str(e)); return
        self.win.status.setText("✔ " + tx("Clone gravado: {name}", name=rec.get("display_name", "")))
        self.reload(keep=rec["clone_id"])

    def import_clone(self):
        path, _ = QFileDialog.getOpenFileName(self, tx("Importar clone"), HOME,
                                              tx("Clone") + " (*.json)")
        if not path: return
        card = self._active_card()
        default_owner = clone_plane.card_owner(card) if card else ""
        owner, ok = QInputDialog.getText(self, tx("Importar clone"),
                                         tx("Dono do clone importado (código do cartão):"),
                                         text=default_owner)
        if not ok or not owner.strip():
            return
        try:
            imported = self._store().import_file(path, owner_id=owner.strip())
        except (clone_plane.CloneError, clone_plane.AvatarCloneError, OSError, ValueError):
            QMessageBox.warning(self, tx("Importar clone"),
                                tx("Esse arquivo não é um clone mkdx-clone/1 válido.")); return
        self.win.status.setText("✔ " + tx("Clone importado: {name}",
                                          name=imported[0].get("display_name", "") if imported else ""))
        self.reload(keep=imported[0]["clone_id"] if imported else None)

    def export_clone(self):
        rec = self.sel()
        if not rec: return
        path, _ = QFileDialog.getSaveFileName(
            self, tx("Exportar clone"),
            os.path.join(HOME, f"{rec.get('display_name', 'clone')}.clone.json"),
            tx("Clone") + " (*.json)")
        if path:
            self._store().export_file(rec, path)
            self.win.status.setText("✔ " + tx("Clone exportado para {path}", path=path))

    def delete_clone(self):
        rec = self.sel()
        if not rec: return
        if QMessageBox.question(self, tx("Excluir clone"),
                                tx("Excluir o clone de “{name}”?", name=rec.get("display_name", ""))) != QMessageBox.Yes:
            return
        self._store().delete(str(rec.get("owner_id", "")), str(rec.get("clone_id", "")))
        self.reload()

    def open_dir(self):
        store = self._store()
        os.makedirs(store.dir, exist_ok=True)
        plat.open_folder(store.dir)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Mario Kart Arcade GP DX — " + tx("Controles, idioma e Banapass")
                            + (f" [{paths.PROFILE}]" if paths.PROFILE else ""))
        self.state = InputState()
        self.helper_ok = False
        self.dirty = False
        self.cfg = configparser.ConfigParser(interpolation=None, strict=False)
        self.cfg.optionxform = str
        self.load_ini()

        central = QWidget(); outer = QVBoxLayout(central)
        self.tabs = QTabWidget(); outer.addWidget(self.tabs, 1)
        page = QWidget(); root = QVBoxLayout(page)
        root.setContentsMargins(12, 12, 12, 12)
        self.tabs.addTab(page, "🎮 " + tx("Controles e idioma"))
        header = QFrame(); header.setProperty("role", "strip")
        hl = QVBoxLayout(header); hl.setContentsMargins(14, 10, 14, 10); hl.setSpacing(2)
        h_title = QLabel("🏁 Mario Kart Arcade GP DX"); h_title.setProperty("role", "h1")
        h_main = QLabel(tx("Clique em <b>＋</b> e aperte o botão / mova o eixo. Cada ação aceita vários controles "
                           "(⌨ teclado · 🎮 controle Xbox/PlayStation · 🕹 volante/joystick). "
                           "As mudanças valem na hora, até com o jogo aberto."))
        h_main.setWordWrap(True)
        h_hint = QLabel(tx("No controle: direcional navega · A aperta / marca · B fecha listas · "
                           "LB / RB trocam de aba · ◀ ▶ mexem nos controles deslizantes."))
        h_hint.setWordWrap(True); h_hint.setProperty("role", "faint")
        hl.addWidget(h_title); hl.addWidget(h_main); hl.addWidget(h_hint)
        root.addWidget(header)

        body = QHBoxLayout(); root.addLayout(body, 1)
        # coluna esquerda: ações
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget(); il = QVBoxLayout(inner)
        self.rows = {}
        for group, acts in ACTIONS:
            gb = QGroupBox(tx(group)); gl = QVBoxLayout(gb)
            for key, label, kind in acts:
                r = BindingRow(self, key, tx(label), kind)
                r.set_bindings(parse_list(self.cfg.get("Bindings", key, fallback=DEFAULTS[key])))
                r.changed.connect(self.on_changed)
                gl.addWidget(r); self.rows[key] = r
            il.addWidget(gb)
        pg = QGroupBox(tx("Perfil do jogo")); pl = QVBoxLayout(pg)
        row = QHBoxLayout()
        self.profile_combo = QComboBox()
        row.addWidget(self.profile_combo, 1)
        b_open = QPushButton(tx("Abrir")); b_open.clicked.connect(self.apply_profile)
        row.addWidget(b_open)
        pl.addLayout(row)
        row = QHBoxLayout()
        self.profile_btns = {}
        for key, label, fn in (("new", "Novo…", self.profile_new), ("rename", "Renomear…", self.profile_rename),
                               ("duplicate", "Duplicar…", self.profile_duplicate),
                               ("delete", "Excluir…", self.profile_delete)):
            b = QPushButton(tx(label)); b.clicked.connect(fn); row.addWidget(b)
            self.profile_btns[key] = b
        pl.addLayout(row)
        self.profile_prefix = QCheckBox(tx("Prefixo Wine próprio deste perfil"))
        self.profile_prefix.toggled.connect(self.profile_prefix_changed)
        pl.addWidget(self.profile_prefix)
        self.profile_note = QLabel(); self.profile_note.setWordWrap(True)
        self.profile_note.setProperty("role", "muted")
        pl.addWidget(self.profile_note)
        self.profile_combo.currentIndexChanged.connect(self.refresh_profile_row)
        self.reload_profiles()
        il.addWidget(pg)

        if not paths.WINDOWS:
            nbg = QGroupBox(tx("Backend do jogo (Linux)")); nl = QGridLayout(nbg)
            self.backend = QComboBox()
            self.backend.addItem(tx("Wine + DXVK (compatível)"), native.WINE)
            self.backend.addItem(tx("Nativo Linux (Vulkan, sem Wine)"), native.NATIVE)
            stored = native.read_settings()
            parsed = native.parse_backend(stored["backend"])[0]
            self.backend.setCurrentIndex(max(0, self.backend.findData(parsed)))
            self.backend.setToolTip(tx("Wine roda o MK_AGP3_FINAL.exe original; o nativo roda o runtime Linux "
                                       "mariokartdx-linux do projeto principal, direto no Vulkan."))
            self.native_binary = QLineEdit(stored["binary"])
            self.native_binary.setPlaceholderText(tx("mariokartdx-linux (vazio = detectar)"))
            self.native_binary.setToolTip(tx("Runtime Linux nativo. Vazio = detecta em ARCADEGDX_NATIVE_BINARY, "
                                             "na pasta do release (native/ ou bin/) ou em ../mkdx-x64-wt/build-check32."))
            b_nb = QPushButton(tx("Procurar…")); b_nb.clicked.connect(self.browse_native)
            nb_row = QHBoxLayout(); nb_row.addWidget(self.native_binary, 1); nb_row.addWidget(b_nb)
            self.native_status = QLabel(); self.native_status.setWordWrap(True)
            self.native_status.setProperty("role", "muted")
            nl.addWidget(QLabel(tx("Backend")), 0, 0); nl.addWidget(self.backend, 0, 1)
            nl.addWidget(QLabel(tx("Runtime nativo")), 1, 0); nl.addLayout(nb_row, 1, 1)
            nl.addWidget(self.native_status, 2, 0, 1, 2)
            self.backend.currentIndexChanged.connect(self.on_backend)
            self.native_binary.editingFinished.connect(self.on_backend)
            il.addWidget(nbg)
            self.refresh_native()
        il.addStretch(1)
        scroll.setWidget(inner)
        body.addWidget(scroll, 5)

        # coluna direita: teste ao vivo, opções, idioma
        side_scroll = QScrollArea(); side_scroll.setWidgetResizable(True)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side_host = QWidget(); side = QVBoxLayout(side_host)
        side.setContentsMargins(0, 0, 0, 0)
        side_scroll.setWidget(side_host)
        body.addWidget(side_scroll, 3)
        live = QGroupBox(tx("Teste ao vivo (como o jogo vai ler)")); lv = QVBoxLayout(live); ll = QGridLayout(); lv.addLayout(ll)
        self.m_steer = Meter(True); self.m_gas = Meter(); self.m_brake = Meter()
        ll.addWidget(QLabel(tx("Volante")), 0, 0); ll.addWidget(self.m_steer, 0, 1)
        ll.addWidget(QLabel(tx("Acelerar")), 1, 0); ll.addWidget(self.m_gas, 1, 1)
        ll.addWidget(QLabel(tx("Frear")), 2, 0); ll.addWidget(self.m_brake, 2, 1)
        lamps = QHBoxLayout()
        self.lamps = {k: Lamp(tx(t)) for k, t in [("Item", "Item"), ("Coin", "Ficha"), ("Start", "Start"), ("Card", "Cartão")]}
        for l in self.lamps.values(): lamps.addWidget(l)
        ll.addLayout(lamps, 3, 0, 1, 2)
        self.devices = QLabel(tx("Procurando controles…")); self.devices.setWordWrap(True)
        self.devices.setProperty("role", "muted")
        lv.addWidget(self.devices)
        side.addWidget(live)

        opt = QGroupBox(tx("Ajustes")); ol = QGridLayout(opt)
        self.dead = QSlider(Qt.Horizontal); self.dead.setRange(0, 40)
        self.dead.setValue(self.cfg.getint("Analog", "DeadzonePercent", fallback=12))
        self.dead_l = QLabel(); self.dead.valueChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Zona morta dos eixos")), 0, 0); ol.addWidget(self.dead, 0, 1); ol.addWidget(self.dead_l, 0, 2)
        self.speed = QSlider(Qt.Horizontal); self.speed.setRange(1, 127)
        self.speed.setValue(steer_sensitivity(self.cfg.get("Analog", "KeyboardSteerSpeed", fallback=10)))
        self.speed_l = QLabel(); self.speed.valueChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Velocidade do volante\nno teclado/botões")), 1, 0); ol.addWidget(self.speed, 1, 1); ol.addWidget(self.speed_l, 1, 2)
        self.focus = QCheckBox(tx("Ler o teclado só com a janela do jogo em foco"))
        self.focus.setChecked(self.cfg.getint("General", "InputOnlyWhenFocused", fallback=1) == 1)
        self.focus.toggled.connect(self.on_opt)
        ol.addWidget(self.focus, 2, 0, 1, 3)
        self.cam = QCheckBox(tx("Usar a câmera do PC (NamCam)"))
        self.cam.setToolTip(tx("No Linux/Wine usa a câmera do seu PC como a NamCam do gabinete (precisa do ffmpeg)"))
        self.cam.setChecked(self.cfg.getint("General", "Camera", fallback=0) == 1)
        self.cam.toggled.connect(self.on_opt)
        ol.addWidget(self.cam, 3, 0, 1, 3)
        self.cam_rot = QComboBox()
        for val in (0, 90, 180, 270):
            self.cam_rot.addItem(f"{val}°", val)
        cur = self.cfg.getint("Camera", "Rotation", fallback=0)
        self.cam_rot.setCurrentIndex(max(0, self.cam_rot.findData(cur)))
        self.cam_rot.currentIndexChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Girar câmera")), 4, 0); ol.addWidget(self.cam_rot, 4, 1)
        self.cam_mirror = QCheckBox(tx("Espelhar câmera"))
        self.cam_mirror.setChecked(self.cfg.getint("Camera", "Mirror", fallback=1) == 1)
        self.cam_mirror.toggled.connect(self.on_opt)
        ol.addWidget(self.cam_mirror, 5, 0, 1, 3)
        self.cam_qr = QCheckBox(tx("Ler códigos QR pela câmera"))
        self.cam_qr.setToolTip(tx("Reconhece os códigos especiais do jogo e libera a recompensa do código lido. "
                                  "Com os itens promocionais gerais desligados, só os códigos escaneados desbloqueiam."))
        self.cam_qr.setChecked(self.cfg.getint("Camera", "QRScan", fallback=1) == 1)
        self.cam_qr.toggled.connect(self.on_opt)
        ol.addWidget(self.cam_qr, 6, 0, 1, 3)
        self.cam_qr_interval = QSpinBox(); self.cam_qr_interval.setRange(1, 60)
        self.cam_qr_interval.setValue(max(1, min(60, self.cfg.getint("Camera", "QRInterval", fallback=6))))
        self.cam_qr_interval.valueChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Escanear QR a cada N quadros")), 7, 0); ol.addWidget(self.cam_qr_interval, 7, 1)
        self.pedal_mode = QComboBox()
        self.pedal_mode.addItem(tx("Pedais separados"), "separate")
        self.pedal_mode.addItem(tx("Pedal combinado (um eixo)"), "combined")
        pm = self.cfg.get("Analog", "PedalMode", fallback="separate").strip().lower()
        self.pedal_mode.setCurrentIndex(max(0, self.pedal_mode.findData(pm)))
        self.pedal_mode.currentIndexChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Modo dos pedais")), 8, 0); ol.addWidget(self.pedal_mode, 8, 1)
        self.combined_axis = QSpinBox(); self.combined_axis.setRange(1, 6)
        self.combined_axis.setValue(self.cfg.getint("Analog", "CombinedAxis", fallback=2))
        self.combined_axis.valueChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Eixo do pedal combinado")), 9, 0); ol.addWidget(self.combined_axis, 9, 1)
        self.prefer_wheel = QCheckBox(tx("Preferir volante a controle nos eixos"))
        self.prefer_wheel.setChecked(self.cfg.getint("General", "PreferWheel", fallback=1) == 1)
        self.prefer_wheel.toggled.connect(self.on_opt)
        ol.addWidget(self.prefer_wheel, 10, 0, 1, 3)
        self.pedal_speed = QSlider(Qt.Horizontal); self.pedal_speed.setRange(1, 255)
        self.pedal_speed.setValue(pedal_sensitivity(self.cfg.get("Analog", "KeyboardPedalSpeed", fallback=255)))
        self.pedal_speed_l = QLabel(); self.pedal_speed.valueChanged.connect(self.on_opt)
        ol.addWidget(QLabel(tx("Velocidade dos pedais\nno teclado/botões")), 11, 0); ol.addWidget(self.pedal_speed, 11, 1); ol.addWidget(self.pedal_speed_l, 11, 2)
        self.on_opt(init=True)
        side.addWidget(opt)

        cal = QGroupBox(tx("Calibração analógica (Test Mode)")); cg = QGridLayout(cal)
        self.analog = {}
        cal_labels = {"WheelCenter": "Centro do volante", "WheelMax": "Fim do volante",
                      "AccelCenter": "Repouso do acelerador", "AccelMax": "Fundo do acelerador",
                      "BrakeCenter": "Repouso do freio", "BrakeMax": "Fundo do freio"}
        for row, (_rec, key, default, _label) in enumerate(analog.FIELDS):
            box = QSpinBox(); box.setRange(0, 0xFFFF)
            box.setValue(self.cfg.getint("Analog", key, fallback=default))
            box.setToolTip(tx("Mesmo campo da página I/O test → Analog do Test Mode; "
                              "o F10 no jogo aprende a faixa do volante/pedais"))
            cg.addWidget(QLabel(tx(cal_labels[key])), row, 0); cg.addWidget(box, row, 1)
            self.analog[key] = box
        b_import = QPushButton(tx("Ler do registro do Test Mode"))
        b_import.clicked.connect(self.import_analog)
        b_reset = QPushButton(tx("Valores de fábrica"))
        b_reset.clicked.connect(self.reset_analog)
        cg.addWidget(b_import, len(analog.FIELDS), 0)
        cg.addWidget(b_reset, len(analog.FIELDS), 1)
        side.addWidget(cal)

        og = QGroupBox(tx("Opções do jogo")); oo = QVBoxLayout(og)
        self.opts = {}
        for key, text, default, tip in (
                ("PromoItems", "Itens de código promocional (QR) liberados", 1,
                 "Personagens e karts que no fliperama vinham por QR code ficam disponíveis no seu Banapass"),
                ("Narrator", "Narrador nas corridas", 0, "Voz do locutor comentando a corrida"),
                ("FastBoot", "Boot rápido (carregamento do gabinete mais curto)", 1,
                 "Carrega as texturas em várias threads e, só durante o carregamento, desenha sem esperar o vsync"),
                ("SkipNotice", "Pular a tela de aviso (NOTICE)", 0,
                 "Pula o aviso de uso exclusivo no Japão que aparece depois do carregamento "
                 "(padrão: mostra, como o gabinete e o SkipNoticeScreen=0 do TeknoParrot)"),
                ("CardPicker", "Perguntar qual Banapass usar quando o jogo pedir o cartão", 1,
                 "Abre uma janela (com o jogo pausado) para escolher, criar ou apagar cartões"),
                ("PauseCombo", "Pausar com Start + Select (continuar ou sair)", 1,
                 "Teclado: Enter + 5 · Controle: Start + Back/Select. Ao sair, o progresso do Banapass é salvo"),
                ("Gamescope", "Tela cheia estável (gamescope) — Alt+Tab sem bagunçar a tela", 1,
                 "Roda o jogo dentro do gamescope, que estica a imagem para a sua tela. "
                 "Sem isso, o Wine troca a resolução e ao voltar do Alt+Tab a imagem fica no canto"),
                ("OnlineMatching", "Partidas online (matching mundial, 2 ou 4 jogadores)", 0,
                 "Liga o serviço de matching/relay embutido (portas UDP 20200/20201) e a rede do assento. "
                 "Abra 2 ou 4 instâncias com pastas de dados diferentes; [Network] WorldHost aponta para um servidor externo"),
                ("CloneBattles", "Batalhas de clone (o servidor local entrega os clones ao jogo)", 0,
                 "Liga a entrega dos clones de recompdata/clones na resposta /avatar/getData do jogo. "
                 "É o formato local mkdx-clone/1; a corrida de desafio (sel=34) ainda não foi verificada ao vivo no fork")):
            cb = QCheckBox(tx(text)); cb.setToolTip(tx(tip))
            cb.setChecked(self.cfg.getint("Options", key, fallback=default) == 1)
            cb.toggled.connect(self.on_opt)
            oo.addWidget(cb); self.opts[key] = cb
        side.addWidget(og)

        cg = QGroupBox(tx("Chat e voz online")); cl = QGridLayout(cg)
        self.cv_chat = QCheckBox(tx("Chat de texto na sala (janela separada, tecla T)"))
        self.cv_chat.setToolTip(tx("Precisa de Partidas online ligadas. A janela do chat precisa de foco de teclado: T escreve, Enter envia, Esc cancela, F5-F8 frases rápidas. O jogo em si não tem protocolo de chat."))
        self.cv_chat.setChecked(self.cfg.getint("Chat", "Enabled", fallback=1) == 1)
        self.cv_chat.toggled.connect(self.on_opt)
        cl.addWidget(self.cv_chat, 0, 0, 1, 3)
        self.cv_voice_mode = QComboBox()
        for val, text in (("off", "Desligado"), ("listen", "Só ouvir"), ("ptt", "Apertar para falar (V)"), ("open", "Microfone aberto")):
            self.cv_voice_mode.addItem(tx(text), val)
        cur_vm = self.cfg.get("Voice", "Mode", fallback="ptt").strip().lower()
        cur_vm = {"push-to-talk": "ptt", "open-mic": "open"}.get(cur_vm, cur_vm)
        self.cv_voice_mode.setCurrentIndex(max(0, self.cv_voice_mode.findData(cur_vm)))
        self.cv_voice_mode.setToolTip(tx("Nada é gravado: o microfone só abre enquanto transmite. F3 alterna o modo, F4 silencia."))
        self.cv_voice_mode.currentIndexChanged.connect(self.on_opt)
        cl.addWidget(QLabel(tx("Modo de voz")), 1, 0); cl.addWidget(self.cv_voice_mode, 1, 1)
        self.cv_voice_transport = QComboBox()
        for val, text in (("relay", "Via retransmissor da sala"), ("direct", "UDP direto (mesmo PC/rede local)")):
            self.cv_voice_transport.addItem(tx(text), val)
        cur_vt = self.cfg.get("Voice", "Transport", fallback="relay").strip().lower()
        self.cv_voice_transport.setCurrentIndex(max(0, self.cv_voice_transport.findData(cur_vt)))
        self.cv_voice_transport.currentIndexChanged.connect(self.on_opt)
        cl.addWidget(QLabel(tx("Transporte de voz")), 2, 0); cl.addWidget(self.cv_voice_transport, 2, 1)
        self.cv_voice_port = QSpinBox(); self.cv_voice_port.setRange(0, 65535)
        self.cv_voice_port.setValue(max(0, min(65535, self.cfg.getint("Voice", "Port", fallback=0))))
        self.cv_voice_port.setToolTip(tx("Porta UDP anunciada para voz direta (0 = automática). Não usada no transporte via retransmissor."))
        self.cv_voice_port.valueChanged.connect(self.on_opt)
        cl.addWidget(QLabel(tx("Porta de voz (0 = auto)")), 3, 0); cl.addWidget(self.cv_voice_port, 3, 1)
        self.cv_keys = {}
        for row, (label, section, key, default) in enumerate((
                (tx("Tecla do chat (abrir)"), "Chat", "OpenKey", "T"),
                (tx("Tecla de falar (PTT)"), "Voice", "PttKey", "V"),
                (tx("Tecla de alternar modo de voz"), "Voice", "CycleKey", "F3"),
                (tx("Tecla de silenciar"), "Voice", "MuteKey", "F4")), start=4):
            edit = QLineEdit(self.cfg.get(section, key, fallback=default).strip() or default)
            edit.setMaximumWidth(90)
            edit.editingFinished.connect(self.on_opt)
            self.cv_keys[key] = (section, edit)
            cl.addWidget(QLabel(label), row, 0); cl.addWidget(edit, row, 1)
        side.addWidget(cg)

        vg = QGroupBox(tx("Vídeo")); vl = QGridLayout(vg)
        self.v_limit = QCheckBox(tx("Limitar a 60 quadros por segundo (velocidade certa)"))
        self.v_limit.setToolTip(tx("O jogo anda um passo por quadro, como no gabinete (60 Hz). Sem o limite, num monitor "
                                   "de 120/144 Hz ele corre rápido demais."))
        self.v_limit.setChecked(self.cfg.getint("Video", "FpsLimit", fallback=60) > 0)
        self.v_vsync = QCheckBox(tx("VSync (sem cortes na imagem)"))
        self.v_vsync.setToolTip(tx("Desligado: menos atraso nos controles, mas a imagem pode cortar. "
                                   "A velocidade fica certa de qualquer jeito com o limite de 60 quadros."))
        self.v_vsync.setChecked(self.cfg.getint("Video", "VSync", fallback=1) == 1)
        self.v_mode = QComboBox()
        for val, text in (("auto", "Automático"), ("1", "Tela cheia em janela sem borda"), ("0", "Tela cheia exclusiva")):
            self.v_mode.addItem(tx(text), val)
        cur = self.cfg.get("Video", "Borderless", fallback="auto").strip().lower()
        self.v_mode.setCurrentIndex(max(0, self.v_mode.findData(cur)))
        self.v_mode.setToolTip(tx("Windows. Automático = janela sem borda. Na tela cheia exclusiva as janelas de cartão e pausa não aparecem por cima do jogo (tela preta). No Linux o gamescope cuida disso."))
        self.v_res = QComboBox(); self.v_res.setEditable(True)
        for item in resolution.PRESETS:
            self.v_res.addItem(item)
        cur_res = resolution.parse_resolution(self.cfg.get("Video", "CustomResolution", fallback=resolution.DEFAULT))
        self.v_res.setEditText(cur_res or resolution.DEFAULT)
        self.v_res.setToolTip(tx("Resolução do back buffer (swapchain), ex.: 1920x1080. O padrão do gabinete é 1360x768. Inclui presets 21:9 (2560x1080, 3440x1440) e 32:9 (3840x1080, 5120x1440). Valores diferentes de 1360x768 são experimentais: a cena, a interface e a água/iluminação do jogo ainda podem assumir 1360x768."))
        self.v_res.activated.connect(self.on_opt)
        if self.v_res.lineEdit(): self.v_res.lineEdit().editingFinished.connect(self.on_opt)
        self.v_res_aspect = QLabel()
        self.v_res_aspect.setToolTip(tx("Proporção da resolução digitada (16:9 é o gabinete; 21:9 e 32:9 são as telas ultrawide)."))
        res_row = QHBoxLayout(); res_row.addWidget(self.v_res, 1); res_row.addWidget(self.v_res_aspect)
        update_aspect = lambda _t=None: self.v_res_aspect.setText(
            resolution.aspect_label(*resolution.resolution_size(self.v_res.currentText())))
        self.v_res.editTextChanged.connect(update_aspect)
        update_aspect()
        self.v_highres = QCheckBox(tx("Escalar cena, interface e água do jogo (A6)"))
        self.v_highres.setToolTip(tx("Corrige a configuração de vídeo do jogo, a interface 2D e os alvos da água para a resolução escolhida. Só tem efeito quando a resolução é diferente de 1360x768; a validação ao vivo em 1440p ainda está pendente."))
        self.v_highres.setChecked(self.cfg.getint("Video", "HighResPatches", fallback=1) == 1)
        self.v_highres.toggled.connect(self.on_opt)
        self.v_upscaler = QComboBox()
        for val, text in (("off", "Desligado (escala linear)"), ("fsr1", "FSR 1 (AMD)"),
                          ("nis", "NIS (NVIDIA)"), ("sgsr", "SGSR (Snapdragon)")):
            self.v_upscaler.addItem(tx(text), val)
        cur_up = upscaler.parse_upscaler(self.cfg.get("Video", "Upscaler", fallback=upscaler.DEFAULT)) \
            or upscaler.DEFAULT
        self.v_upscaler.setCurrentIndex(max(0, self.v_upscaler.findData(cur_up)))
        self.v_upscaler.setToolTip(tx("Só no Linux com gamescope: o jogo continua renderizando na resolução escolhida e o gamescope amplia a imagem para a tela com este filtro (FSR 1, NIS ou SGSR). FSR 3 e geração de quadros não existem nesta lane: precisam do renderizador nativo do projeto principal."))
        self.v_upscaler.currentIndexChanged.connect(self.on_opt)
        self.v_sharp = QSpinBox()
        self.v_sharp.setRange(upscaler.SHARPNESS_MIN, upscaler.SHARPNESS_MAX)
        self.v_sharp.setValue(upscaler.parse_sharpness(
            self.cfg.get("Video", "UpscalerSharpness", fallback=str(upscaler.SHARPNESS_DEFAULT))))
        self.v_sharp.setToolTip(tx("Nitidez do filtro: 0 = máxima, 20 = mínima (padrão 2). Só vale para FSR 1 e NIS."))
        self.v_sharp.valueChanged.connect(self.on_opt)
        if paths.WINDOWS:
            self.v_upscaler.setEnabled(False)
            self.v_sharp.setEnabled(False)
        self.v_uiaspect = QComboBox()
        for val, text in (("safe", "Manter 16:9 centrado (seguro)"), ("stretch", "Esticar para a tela inteira")):
            self.v_uiaspect.addItem(tx(text), val)
        cur_ui = self.cfg.get("Video", "UIAspect", fallback="safe").strip().lower()
        self.v_uiaspect.setCurrentIndex(max(0, self.v_uiaspect.findData(cur_ui)))
        self.v_uiaspect.setToolTip(tx("Interface 2D em telas ultrawide (21:9, 32:9): seguro mantém a área 16:9 do gabinete centrada, sem esticar o HUD; esticar usa a tela inteira, como antes. A cena 3D usa sempre a tela inteira (o campo de visão alarga)."))
        self.v_uiaspect.currentIndexChanged.connect(self.on_opt)
        vl.addWidget(self.v_limit, 0, 0, 1, 2); vl.addWidget(self.v_vsync, 1, 0, 1, 2)
        vl.addWidget(QLabel(tx("Modo de tela (Windows)")), 2, 0); vl.addWidget(self.v_mode, 2, 1)
        vl.addWidget(QLabel(tx("Resolução de renderização (LxA)")), 3, 0); vl.addLayout(res_row, 3, 1)
        vl.addWidget(QLabel(tx("Upscaler (Linux, gamescope)")), 4, 0); vl.addWidget(self.v_upscaler, 4, 1)
        vl.addWidget(QLabel(tx("Nitidez do upscaler")), 5, 0); vl.addWidget(self.v_sharp, 5, 1)
        vl.addWidget(QLabel(tx("Interface 2D (ultrawide)")), 6, 0); vl.addWidget(self.v_uiaspect, 6, 1)
        vl.addWidget(self.v_highres, 7, 0, 1, 2)
        self.v_limit.toggled.connect(self.on_opt); self.v_vsync.toggled.connect(self.on_opt)
        self.v_mode.currentIndexChanged.connect(self.on_opt)
        side.addWidget(vg)

        fg = QGroupBox(tx("Force feedback (volante)")); fl = QGridLayout(fg)
        self.f_force = QCheckBox(tx("Ativar force feedback"))
        self.f_force.setChecked(self.cfg.getint("Force", "Enabled", fallback=0) == 1)
        self.f_force.toggled.connect(self.on_opt)
        fl.addWidget(self.f_force, 0, 0, 1, 3)
        self.f_gain = QSlider(Qt.Horizontal); self.f_gain.setRange(0, 100)
        self.f_gain.setValue(self.cfg.getint("Force", "Gain", fallback=70))
        self.f_gain_l = QLabel(); self.f_gain.valueChanged.connect(self.on_opt)
        fl.addWidget(QLabel(tx("Força (ganho)")), 1, 0); fl.addWidget(self.f_gain, 1, 1); fl.addWidget(self.f_gain_l, 1, 2)
        self.f_trace = QCheckBox(tx("Registrar quadros do FFB no log"))
        self.f_trace.setChecked(self.cfg.getint("Force", "Trace", fallback=0) == 1)
        self.f_trace.toggled.connect(self.on_opt)
        fl.addWidget(self.f_trace, 2, 0, 1, 3)
        side.addWidget(fg)

        lang = QGroupBox(tx("Idioma do jogo")); lg = QVBoxLayout(lang)
        self.rb_en = QRadioButton(tx("Inglês (EUA) — tradução de fãs MKDX-English-Mod"))
        self.rb_jp = QRadioButton(tx("Japonês (original)"))
        self.lang_group = QButtonGroup(self); self.lang_group.addButton(self.rb_en); self.lang_group.addButton(self.rb_jp)
        lg.addWidget(self.rb_en); lg.addWidget(self.rb_jp)
        self.lang_btn = QPushButton(tx("Aplicar idioma")); self.lang_btn.clicked.connect(self.apply_lang)
        lg.addWidget(self.lang_btn)
        self.lang_log = QLabel(""); self.lang_log.setWordWrap(True); self.lang_log.setProperty("role", "muted")
        lg.addWidget(self.lang_log)
        side.addWidget(lang)
        self.refresh_lang()
        side.addStretch(1)

        btns = QHBoxLayout(); btns.setSpacing(8)
        self.status = QLabel(""); self.status.setProperty("role", "muted"); btns.addWidget(self.status, 1)
        self.banapass = BanapassTab(self)
        self.tabs.addTab(self._scrolled(self.banapass), "💳 Banapass")
        self.account = AccountSyncTab(self)
        self.tabs.addTab(self.account, "☁ " + tx("Conta e sincronização"))
        self.clone_tab = CloneTab(self)
        self.tabs.addTab(self._scrolled(self.clone_tab), "👥 " + tx("Batalhas de clone"))
        b_def = QPushButton(tx("Restaurar padrão")); b_def.clicked.connect(self.defaults)
        b_def.setProperty("ghost", True)
        self.b_save = QPushButton(tx("Salvar")); self.b_save.clicked.connect(self.save)
        b_play = QPushButton("▶  " + tx("Jogar")); b_play.clicked.connect(self.play)
        b_play.setProperty("primary", True); b_play.setProperty("big", True)
        for b in (b_def, self.b_save, b_play): btns.addWidget(b)
        outer.setContentsMargins(12, 10, 12, 10); outer.setSpacing(10)
        outer.addLayout(btns)
        self.setCentralWidget(central)
        screen = QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.resize(min(1180, max(900, area.width() - 40)), min(760, max(560, area.height() - 60)))
        else:
            self.resize(1180, 760)
        from .padnav import PadNavigator
        self.nav = PadNavigator(self, self.tabs,
                                busy=lambda: isinstance(QApplication.activeModalWidget(), CaptureDialog))

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.SeparateChannels)
        self.proc.readyReadStandardOutput.connect(self.on_helper)
        self.start_helper()
        self.timer = QTimer(self); self.timer.timeout.connect(self.refresh_live); self.timer.start(33)
        self.buf = b""
        QApplication.instance().installEventFilter(self)
        for b in self.findChildren(QPushButton) + self.findChildren(QToolButton):
            b.setFocusPolicy(Qt.NoFocus)

    # -------------------------------------------------- ini
    @staticmethod
    def _scrolled(widget):
        """A tab whose content can be taller than a 720p screen scrolls instead
        of forcing the whole window to grow."""
        sc = QScrollArea(); sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setWidget(widget)
        return sc

    def load_ini(self):
        if os.path.exists(INI):
            try:
                self.cfg.read(INI, encoding="utf-8")
            except configparser.Error:
                self.cfg.read(INI, encoding="latin-1")
            self._ini_mtime = os.path.getmtime(INI)
        for s in ("General", "Bindings", "Analog", "Force", "Camera", "Card", "Banapass", "Options", "Video", "Network", "Clone", "Chat", "Voice", "Account"):
            if not self.cfg.has_section(s): self.cfg.add_section(s)

    def save(self):
        for key, r in self.rows.items():
            self.cfg.set("Bindings", key, ", ".join(r.bindings))
        self.cfg.set("Analog", "DeadzonePercent", str(self.dead.value()))
        self.cfg.set("Analog", "KeyboardSteerSpeed", str(self.speed.value()))
        self.cfg.set("Analog", "KeyboardPedalSpeed", str(self.pedal_speed.value()))
        if hasattr(self, "analog"):
            for key, box in self.analog.items(): self.cfg.set("Analog", key, str(box.value()))
        self.cfg.set("General", "InputOnlyWhenFocused", "1" if self.focus.isChecked() else "0")
        if hasattr(self, "prefer_wheel"):
            self.cfg.set("General", "PreferWheel", "1" if self.prefer_wheel.isChecked() else "0")
        if hasattr(self, "pedal_mode"):
            self.cfg.set("Analog", "PedalMode", self.pedal_mode.currentData())
            self.cfg.set("Analog", "CombinedAxis", str(self.combined_axis.value()))
            # keep CombinedJoystick/CombinedRest if present; create defaults otherwise
            if not self.cfg.has_option("Analog", "CombinedJoystick"):
                self.cfg.set("Analog", "CombinedJoystick", "0")
            if not self.cfg.has_option("Analog", "CombinedRest"):
                self.cfg.set("Analog", "CombinedRest", "auto")
        if hasattr(self, "f_force"):
            if not self.cfg.has_section("Force"): self.cfg.add_section("Force")
            self.cfg.set("Force", "Enabled", "1" if self.f_force.isChecked() else "0")
            self.cfg.set("Force", "Gain", str(self.f_gain.value()))
            self.cfg.set("Force", "Trace", "1" if self.f_trace.isChecked() else "0")
        if hasattr(self, "cam"):
            self.cfg.set("General", "Camera", "1" if self.cam.isChecked() else "0")
            if not self.cfg.has_section("Camera"): self.cfg.add_section("Camera")
            if not self.cfg.has_option("Camera", "Device"): self.cfg.set("Camera", "Device", "/dev/video0")
            if not self.cfg.has_option("Camera", "Port"): self.cfg.set("Camera", "Port", "9202")
            self.cfg.set("Camera", "Rotation", str(self.cam_rot.currentData()))
            self.cfg.set("Camera", "Mirror", "1" if self.cam_mirror.isChecked() else "0")
            if hasattr(self, "cam_qr"):
                self.cfg.set("Camera", "QRScan", "1" if self.cam_qr.isChecked() else "0")
                self.cfg.set("Camera", "QRInterval", str(self.cam_qr_interval.value()))
        if hasattr(self, "opts"):
            for k, cb in self.opts.items(): self.cfg.set("Options", k, "1" if cb.isChecked() else "0")
        if hasattr(self, "cv_chat"):
            if not self.cfg.has_section("Chat"): self.cfg.add_section("Chat")
            if not self.cfg.has_section("Voice"): self.cfg.add_section("Voice")
            self.cfg.set("Chat", "Enabled", "1" if self.cv_chat.isChecked() else "0")
            self.cfg.set("Voice", "Mode", self.cv_voice_mode.currentData())
            self.cfg.set("Voice", "Transport", self.cv_voice_transport.currentData())
            self.cfg.set("Voice", "Port", str(self.cv_voice_port.value()))
            for key, (section, edit) in self.cv_keys.items():
                value = edit.text().strip().upper()
                if value:                      # blank keeps the INI value/default
                    self.cfg.set(section, key, value)
        if hasattr(self, "account"):
            # [Account]: opt-in service + CA path only; the token lives in
            # <data>/identity.token.json (0600) and is never written here.
            if not self.cfg.has_section("Account"): self.cfg.add_section("Account")
            service = self.account.service.text().strip().rstrip("/")
            if service: self.cfg.set("Account", "ServiceUrl", service)
            else: self.cfg.remove_option("Account", "ServiceUrl")
            self.cfg.set("Account", "CardSync", "1" if self.account.card_sync.isChecked() else "0")
            ca = self.account.ca_file.text().strip()
            if ca: self.cfg.set("Account", "CACert", os.path.expanduser(ca))
            else: self.cfg.remove_option("Account", "CACert")
        if hasattr(self, "v_mode"):
            if not self.cfg.has_section("Video"): self.cfg.add_section("Video")
            self.cfg.set("Video", "FpsLimit", "60" if self.v_limit.isChecked() else "0")
            self.cfg.set("Video", "VSync", "1" if self.v_vsync.isChecked() else "0")
            self.cfg.set("Video", "Borderless", self.v_mode.currentData())
            self.cfg.set("Video", "HighResPatches", "1" if self.v_highres.isChecked() else "0")
            if hasattr(self, "v_uiaspect"):
                self.cfg.set("Video", "UIAspect", self.v_uiaspect.currentData())
        if hasattr(self, "v_res"):
            if not self.cfg.has_section("Video"): self.cfg.add_section("Video")
            res = resolution.parse_resolution(self.v_res.currentText())
            if res is None:
                self.status.setText("✗ " + tx("Resolução inválida. Use LARGURAxALTURA (ex.: 1920x1080), entre 320x240 e 7680x4320."))
                return
            if self.v_res.currentText().strip() != res:
                self.v_res.setEditText(res)
            self.cfg.set("Video", "CustomResolution", res)
        if hasattr(self, "v_upscaler"):
            if not self.cfg.has_section("Video"): self.cfg.add_section("Video")
            self.cfg.set("Video", "Upscaler", self.v_upscaler.currentData())
            self.cfg.set("Video", "UpscalerSharpness", str(self.v_sharp.value()))
        # o servidor local também grava o [Card] (janela de escolha): não sobrescrever com valor velho
        if hasattr(self, "_ini_mtime") and os.path.exists(INI) and os.path.getmtime(INI) != self._ini_mtime:
            disk = configparser.ConfigParser(interpolation=None, strict=False); disk.optionxform = str
            try:
                disk.read(INI, encoding="utf-8")
                if disk.has_section("Card") and not getattr(self, "_card_dirty", False):
                    for k, v in disk.items("Card"): self.cfg.set("Card", k, v)
            except configparser.Error:
                pass
        self._card_dirty = False
        for k in ("Deadzone", "InvertSteer"):
            self.cfg.remove_option("Analog", k)
        for old in ("Keyboard", "Gamepad"):
            if self.cfg.has_section(old): self.cfg.remove_section(old)
        tmp = INI + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("; Arcade GDX — configuração do loader (editada pela janela de configurações)\n")
            self.cfg.write(f)
        os.replace(tmp, INI)
        # Backend/Binary live in the same INI but are owned by agdx/native.py.
        if hasattr(self, "backend"):
            native.save_settings(backend=self.backend.currentData(),
                                 binary=self.native_binary.text().strip())
        self._ini_mtime = os.path.getmtime(INI)
        self.dirty = False
        self.status.setText("✔ " + tx("Salvo — o jogo já está usando os novos controles."))

    def import_analog(self):
        try:
            path, record = analog.newest_record()
        except Exception as error:
            self.status.setText("✗ " + tx("Nenhum registro do Test Mode encontrado: ") + str(error))
            return
        if record is None:
            self.status.setText("✗ " + tx("Nenhum registro do Test Mode encontrado"))
            return
        for key, value in analog.from_record(record).items():
            self.analog[key].setValue(value)
        self.status.setText(tx("Valores lidos de ") + path + tx(" (aplicados ao salvar)"))

    def reset_analog(self):
        for key, value in analog.factory().items():
            self.analog[key].setValue(value)

    def on_changed(self):
        self.save()

    def on_opt(self, *_, init=False):
        self.dead_l.setText(f"{self.dead.value()}%")
        self.speed_l.setText(str(self.speed.value()))
        self.pedal_speed_l.setText(str(self.pedal_speed.value()))
        if hasattr(self, "f_gain_l"): self.f_gain_l.setText(f"{self.f_gain.value()}%")
        if not init: self.save()

    def defaults(self):
        if QMessageBox.question(self, tx("Restaurar padrão"), tx("Voltar todos os controles ao padrão?")) != QMessageBox.Yes:
            return
        for key, r in self.rows.items(): r.set_bindings(parse_list(DEFAULTS[key]))
        self.dead.setValue(12); self.speed.setValue(10); self.focus.setChecked(True)
        if hasattr(self, "pedal_speed"): self.pedal_speed.setValue(255)
        self.cam.setChecked(False); self.cam_rot.setCurrentIndex(0); self.cam_mirror.setChecked(True)
        if hasattr(self, "cam_qr"):
            self.cam_qr.setChecked(True); self.cam_qr_interval.setValue(6)
        if hasattr(self, "f_force"):
            self.f_force.setChecked(False); self.f_gain.setValue(70); self.f_trace.setChecked(False)
        if hasattr(self, "pedal_mode"):
            self.pedal_mode.setCurrentIndex(max(0, self.pedal_mode.findData("separate")))
            self.combined_axis.setValue(2); self.prefer_wheel.setChecked(True)
        if hasattr(self, "v_res"):
            self.v_res.setEditText(resolution.DEFAULT)
        if hasattr(self, "v_uiaspect"):
            self.v_uiaspect.setCurrentIndex(max(0, self.v_uiaspect.findData("safe")))
        if hasattr(self, "v_upscaler"):
            self.v_upscaler.setCurrentIndex(max(0, self.v_upscaler.findData(upscaler.DEFAULT)))
            self.v_sharp.setValue(upscaler.SHARPNESS_DEFAULT)
        if hasattr(self, "backend"):
            self.backend.setCurrentIndex(max(0, self.backend.findData(native.WINE)))
            self.native_binary.setText("")
            self.on_backend()
        self.save()

    # -------------------------------------------------- perfis
    def profile_selected(self):
        return self.profile_combo.currentData() or ""

    def reload_profiles(self, select=None):
        keep = self.profile_selected() if select is None else profiles.normalize(select)
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem(tx("Padrão (pasta de dados)") + ("  ✓" if not paths.PROFILE else ""), "")
        for name in profiles.names():
            self.profile_combo.addItem(name + ("  ✓" if name == paths.PROFILE else ""), name)
        self.profile_combo.setCurrentIndex(max(0, self.profile_combo.findData(keep)))
        self.profile_combo.blockSignals(False)
        self.refresh_profile_row()

    def refresh_profile_row(self):
        name = self.profile_selected()
        kind = profiles.prefix_kind(name) if name else "shared"
        self.profile_prefix.blockSignals(True)
        self.profile_prefix.setChecked(kind == "own")
        self.profile_prefix.blockSignals(False)
        self.profile_prefix.setEnabled(bool(name))
        for key in ("rename", "delete"):
            self.profile_btns[key].setEnabled(bool(name))
        s = profiles.summary(name)
        self.profile_note.setText(
            tx("Pasta: {path} · saves: {saves} · prefixo: {prefix}", path=s["path"], saves=s["saves"],
               prefix=tx("próprio") if s["prefix"] == "own" else tx("compartilhado")))

    def _restart_profile(self, name):
        """Reopens this window on another profile: the INI is read when the program starts."""
        cmd = paths.self_cmd("--config", "--profile", name or "default")
        try:
            subprocess.Popen(cmd, env=paths.child_env(), creationflags=plat.NO_WINDOW)
        except OSError as e:
            QMessageBox.warning(self, paths.APP, tx("Não foi possível abrir o perfil: {error}", error=e))
            return False
        self.close()
        return True

    def apply_profile(self):
        self.save()
        self._restart_profile(self.profile_selected())

    def profile_new(self):
        name, ok = QInputDialog.getText(
            self, tx("Novo perfil"), tx("Nome do perfil (letras, números, ponto, hífen ou sublinhado):"))
        if not ok or not name.strip():
            return
        try:
            profiles.create(name, source=self.profile_selected())
        except profiles.ProfileError as e:
            QMessageBox.warning(self, tx("Perfis"), str(e))
            return
        self.reload_profiles(select=name)

    def profile_rename(self):
        name = self.profile_selected()
        if not name:
            return
        new, ok = QInputDialog.getText(self, tx("Renomear perfil"), tx("Novo nome:"), text=name)
        if not ok or not new.strip() or new == name:
            return
        try:
            profiles.rename(name, new)
        except profiles.ProfileError as e:
            QMessageBox.warning(self, tx("Perfis"), str(e))
            return
        if name == paths.PROFILE:
            self._restart_profile(profiles.normalize(new))
        else:
            self.reload_profiles(select=new)

    def profile_duplicate(self):
        src = self.profile_selected()
        new, ok = QInputDialog.getText(self, tx("Duplicar perfil"), tx("Nome do novo perfil:"),
                                       text=(src or "default") + "-copy")
        if not ok or not new.strip():
            return
        try:
            profiles.duplicate(src, new)
        except profiles.ProfileError as e:
            QMessageBox.warning(self, tx("Perfis"), str(e))
            return
        self.reload_profiles(select=new)

    def profile_delete(self):
        name = self.profile_selected()
        if not name:
            return
        s = profiles.summary(name)
        if QMessageBox.question(
                self, tx("Excluir perfil"),
                tx("Excluir o perfil '{name}'?\n\n{path}\nsaves: {saves} · prefixo: {prefix}\n\n"
                   "Os saves e o prefixo próprio deste perfil serão apagados.",
                   name=name, path=s["path"], saves=s["saves"],
                   prefix=tx("próprio") if s["prefix"] == "own" else tx("compartilhado"))) != QMessageBox.Yes:
            return
        try:
            profiles.remove(name, force=True)
        except profiles.ProfileError as e:
            QMessageBox.warning(self, tx("Perfis"), str(e))
            return
        if name == paths.PROFILE:
            self._restart_profile("")
        else:
            self.reload_profiles(select="")

    def profile_prefix_changed(self, on):
        name = self.profile_selected()
        if not name:
            return
        try:
            profiles.set_prefix(name, on)
        except profiles.ProfileError as e:
            QMessageBox.warning(self, tx("Perfis"), str(e))
            self.refresh_profile_row()
            return
        self.refresh_profile_row()

    # -------------------------------------------------- backend
    def browse_native(self):
        start = os.path.dirname(self.native_binary.text().strip()) or paths.INSTALL
        path, _ = QFileDialog.getOpenFileName(self, tx("Runtime nativo"), start)
        if path:
            self.native_binary.setText(path)
            self.on_backend()

    def on_backend(self, *_):
        native.save_settings(backend=self.backend.currentData(),
                             binary=self.native_binary.text().strip())
        self.refresh_native()

    def refresh_native(self):
        if not hasattr(self, "backend"):
            return
        if self.backend.currentData() != native.NATIVE:
            self.native_status.setText(tx(
                "Wine + DXVK: o prefixo Wine e o loader (bngrw.dll) são usados (padrão)."))
            return
        try:
            path, origin = native.find_binary(env={})
        except native.NativeError as e:
            self.native_status.setToolTip(str(e))
            self.native_status.setText("✗ " + str(e).splitlines()[0])
            return
        self.native_status.setToolTip(path)
        self.native_status.setText(f"✓ {native.elf_summary(path)} · {path} ({origin})")

    # -------------------------------------------------- helper
    def start_helper(self):
        if getattr(self, "backend", None) is not None and \
                self.backend.currentData() == native.NATIVE:
            self.devices.setText(tx(
                "Backend nativo: o teste ao vivo usa o helper do Wine e fica desligado. "
                "Calibre no jogo (F10) ou no runtime nativo."))
            return
        cmd, envd = plat.helper_cmd()
        if not os.path.exists(paths.HELPER):
            return
        if envd:
            env = QProcessEnvironment()
            for k, v in envd.items(): env.insert(k, v)
            self.proc.setProcessEnvironment(env)
        self.proc.start(cmd[0], cmd[1:])

    def on_helper(self):
        self.buf += bytes(self.proc.readAllStandardOutput())
        *lines, self.buf = self.buf.split(b"\n")
        for ln in lines[-1:]:
            try:
                self.state.update(json.loads(ln))
                self.helper_ok = True
            except ValueError:
                pass

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.KeyPress, QEvent.KeyRelease) and not ev.isAutoRepeat():
            n = key_name(ev)
            if n:
                (self.state.keys.add if t == QEvent.KeyPress else self.state.keys.discard)(n)
        elif t == QEvent.WindowDeactivate and obj is self:
            self.state.keys.clear()
        return False

    def refresh_live(self):
        dz = self.dead.value()
        vals = {}
        steer_full = None
        for key, r in self.rows.items():
            best = 0.0
            for b in r.bindings:
                v, full = self.state.eval(b, dz)
                best = max(best, v)
                if full is not None and key in ("Steer", "SteerLeft", "SteerRight"):
                    if steer_full is None or abs(full) > abs(steer_full): steer_full = full
            vals[key] = best
            r.set_active(best if key != "Steer" else (abs(steer_full) if steer_full else 0))
        steer = steer_full if steer_full is not None and steer_full != 0 else vals["SteerRight"] - vals["SteerLeft"]
        self.m_steer.set(max(-1, min(1, steer)))
        self.m_gas.set(vals["Gas"]); self.m_brake.set(vals["Brake"])
        for k, l in self.lamps.items(): l.set(vals[k] > 0.5)
        if self.helper_ok:
            parts = device_parts(self.state.pads, self.state.joys)
            self.devices.setText(tx("Conectados:") + " " + (" · ".join(parts) if parts else tx("nenhum controle (só teclado)")))

    # -------------------------------------------------- idioma
    def refresh_lang(self):
        en = os.path.exists(os.path.join(BACKUP, "manifest.json"))
        (self.rb_en if en else self.rb_jp).setChecked(True)
        self.lang_log.setText(tx("Atual:") + " " + (tx("inglês (EUA)") if en else tx("japonês")))

    def apply_lang(self):
        en_now = os.path.exists(os.path.join(BACKUP, "manifest.json"))
        want_en = self.rb_en.isChecked()
        if want_en == en_now:
            self.lang_log.setText(tx("O jogo já está nesse idioma.")); return
        if want_en and not os.path.isdir(MOD):
            QMessageBox.warning(self, tx("Idioma"), tx("Os arquivos da tradução não foram encontrados em:") + "\n" + MOD); return
        args = paths.self_cmd("english", "apply" if want_en else "revert", "--game", GAME, "--backup", BACKUP)
        if want_en: args += ["--mod", MOD]
        self.lang_btn.setEnabled(False)
        self.lang_log.setText(tx("Aplicando… (feche o jogo antes; leva cerca de 1 minuto)"))
        self.lp = QProcess(self)
        self.lp.setProcessChannelMode(QProcess.MergedChannels)
        self.lp.readyReadStandardOutput.connect(lambda: self.lang_log.setText(
            bytes(self.lp.readAllStandardOutput()).decode(errors="replace").strip().splitlines()[-1]))
        self.lp.finished.connect(lambda *_: (self.lang_btn.setEnabled(True), self.refresh_lang()))
        env = QProcessEnvironment()
        for k, v in paths.child_env().items(): env.insert(k, v)
        self.lp.setProcessEnvironment(env)
        self.lp.start(args[0], args[1:])

    def play(self):
        self.save()
        cmd = paths.self_cmd("--play")
        subprocess.Popen(cmd, env=paths.child_env(), creationflags=plat.NO_WINDOW,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.status.setText(tx("Iniciando o jogo… (o boot leva cerca de 1 minuto)"))

    def closeEvent(self, e):
        self.nav.stop()
        self.proc.kill(); self.proc.waitForFinished(1000)
        if not paths.WINDOWS and not game_running() and os.path.isdir(paths.PFX) and \
                (getattr(self, "backend", None) is None or
                 self.backend.currentData() != native.NATIVE):
            plat.run_quiet(["wineserver", "-k"], env=paths.wine_env())
        e.accept()


game_running = plat.game_running


def main(argv=None):
    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(app)
    if paths.PROFILE:
        profiles.ensure(paths.PROFILE)          # seed a new profile's ini from the default one
    if not os.path.exists(INI):
        QMessageBox.critical(None, paths.APP, tx("O jogo ainda não foi preparado.\n"
                                                 "Abra o Arcade GDX, escolha a pasta do seu jogo e clique em Build."))
        return 1
    w = MainWindow(); w.show()
    return app.exec()


def apply_theme(app, game_dirs=None):
    return arcade_theme.apply_theme(app, game_dirs or [paths.GAME, paths.DATA])



