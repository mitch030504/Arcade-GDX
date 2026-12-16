"""Arcade GDX window: pick your copy of the game, build it, play, open the settings."""
import os
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout,
                               QWidget)

from .i18n import portuguese
from . import paths, plat, prepare

PT = {
    "Your copy of the game": "Sua cópia do jogo",
    "Folder with MK_AGP3_FINAL.exe (Mario Kart Arcade GP DX 1.18.16, JPN)":
        "Pasta com o MK_AGP3_FINAL.exe (Mario Kart Arcade GP DX 1.18.16, JPN)",
    "Browse…": "Procurar…",
    "Language": "Idioma",
    "English (fan translation)": "Inglês (tradução de fãs)",
    "Japanese (original)": "Japonês (original)",
    "Build": "Build",
    "Play": "Jogar",
    "Controls & Banapass": "Controles e Banapass",
    "Data folder": "Pasta de dados",
    "Desktop shortcut": "Atalho no menu",
    "Not built yet.": "Ainda não foi feito o build.",
    "Ready to play.": "Pronto para jogar.",
    "Building…": "Fazendo o build…",
    "The build stopped. The reason is in the last lines above.": "O build parou. O motivo está nas últimas linhas acima.",
    "Pick your game folder first.": "Escolha a pasta do jogo primeiro.",
    "Starting the game… (the arcade boot takes about a minute)":
        "Iniciando o jogo… (o boot do fliperama leva cerca de 1 minuto)",
    "Your copy is never changed: Arcade GDX builds its own game folder from it and keeps everything in its data folder.":
        "A sua cópia nunca é alterada: o Arcade GDX monta a própria pasta do jogo a partir dela e guarda tudo na pasta de dados.",
    "Shortcut added to your applications menu.": "Atalho adicionado ao menu de aplicativos.",
    "Build installs Microsoft's DirectX 9 and Visual C++ 2010 runtimes in the game's own Wine prefix (winetricks), under Microsoft's license.":
        "O build instala o DirectX 9 e o Visual C++ 2010 da Microsoft no Wine do jogo (winetricks), sob a licença da Microsoft.",
}


def tr(s):
    return PT.get(s, s) if portuguese() else s


class Builder(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{paths.APP} {paths.VERSION}"
                            + (f" — {paths.PROFILE}" if paths.PROFILE else ""))
        w = QWidget(); lay = QVBoxLayout(w)
        title = QLabel(f"<h1 style='margin:0'>🏁 {paths.APP}</h1>"
                       "<div style='color:#bbb'>Mario Kart Arcade GP DX · Linux &amp; Windows · "
                       "offline Banapass · controllers · English</div>")
        lay.addWidget(title)
        note = QLabel(tr("Your copy is never changed: Arcade GDX builds its own game folder from it and keeps everything in its data folder."))
        note.setWordWrap(True); note.setStyleSheet("color:#aaa"); lay.addWidget(note)

        if not paths.WINDOWS:
            lic = QLabel(tr("Build installs Microsoft's DirectX 9 and Visual C++ 2010 runtimes in the game's own Wine prefix (winetricks), under Microsoft's license."))
            lic.setWordWrap(True); lic.setStyleSheet("color:#aaa"); lay.addWidget(lic)
        lay.addWidget(QLabel("<b>" + tr("Your copy of the game") + "</b>"))
        row = QHBoxLayout()
        self.src = QLineEdit(prepare.setting("source"))
        self.src.setPlaceholderText(tr("Folder with MK_AGP3_FINAL.exe (Mario Kart Arcade GP DX 1.18.16, JPN)"))
        b = QPushButton(tr("Browse…")); b.clicked.connect(self.browse)
        row.addWidget(self.src, 1); row.addWidget(b); lay.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("<b>" + tr("Language") + "</b>"))
        self.lang = QComboBox()
        self.lang.addItem(tr("English (fan translation)"), "en")
        self.lang.addItem(tr("Japanese (original)"), "ja")
        self.lang.setCurrentIndex(0 if prepare.setting("lang", "en") == "en" else 1)
        row.addWidget(self.lang); row.addStretch(1); lay.addLayout(row)

        self.bar = QProgressBar(); self.bar.setRange(0, 1000); lay.addWidget(self.bar)
        self.status = QLabel(); lay.addWidget(self.status)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        self.log.setFont(QFont("monospace", 9)); lay.addWidget(self.log, 1)

        row = QHBoxLayout()
        self.b_build = QPushButton("🔨 " + tr("Build")); self.b_build.clicked.connect(self.build)
        self.b_play = QPushButton("▶  " + tr("Play")); self.b_play.clicked.connect(self.play)
        self.b_play.setStyleSheet("QPushButton{background:#e62828;color:white;font-weight:700;padding:8px 22px;border-radius:6px;}")
        b_cfg = QPushButton("🎮 " + tr("Controls & Banapass")); b_cfg.clicked.connect(self.config)
        b_dir = QPushButton("📁 " + tr("Data folder")); b_dir.clicked.connect(lambda: plat.open_folder(paths.DATA))
        row.addWidget(self.b_build); row.addWidget(b_cfg); row.addWidget(b_dir)
        if not paths.WINDOWS and os.environ.get("RECOMPLAUNCHER") != "1":
            b_sc = QPushButton("⭐ " + tr("Desktop shortcut")); b_sc.clicked.connect(self.shortcut); row.addWidget(b_sc)
        row.addStretch(1); row.addWidget(self.b_play)
        lay.addLayout(row)
        self.setCentralWidget(w)
        from .padnav import PadNavigator
        self.nav = PadNavigator(self)
        self.resize(900, 620)
        self.proc = None
        self.refresh()

    def refresh(self):
        built = prepare.is_built()
        self.b_play.setEnabled(built)
        self.status.setText(tr("Ready to play.") if built else tr("Not built yet."))
        if built:
            self.bar.setValue(1000)

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, tr("Your copy of the game"), self.src.text() or os.path.expanduser("~"))
        if d:
            self.src.setText(d)

    def build(self):
        src = self.src.text().strip()
        if not src:
            QMessageBox.information(self, paths.APP, tr("Pick your game folder first.")); return
        self.log.clear(); self.bar.setValue(0)
        self.status.setText(tr("Building…"))
        self.b_build.setEnabled(False); self.b_play.setEnabled(False)
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment()
        for k, v in paths.child_env().items():
            env.insert(k, v)
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self.on_out)
        self.proc.finished.connect(self.on_done)
        cmd = paths.self_cmd("--prepare", f"--game={src}", f"--lang={self.lang.currentData()}", "--force",
                             "--accept-microsoft-runtimes")
        self.proc.start(cmd[0], cmd[1:])

    def on_out(self):
        for line in bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace").splitlines():
            if line.startswith("progress "):
                parts = line.split(" ", 2)
                try:
                    self.bar.setValue(int(float(parts[1]) * 1000))
                except ValueError:
                    pass
                self.status.setText(parts[2] if len(parts) > 2 else "")
            elif line.startswith("wrong-input "):
                continue
            self.log.appendPlainText(line)

    def on_done(self, code, *_):
        self.b_build.setEnabled(True)
        self.refresh()
        if code != 0:
            self.status.setText(tr("The build stopped. The reason is in the last lines above."))

    def play(self):
        cmd = paths.self_cmd("--play", f"--lang={self.lang.currentData()}")
        QProcess.startDetached(cmd[0], cmd[1:])
        self.status.setText(tr("Starting the game… (the arcade boot takes about a minute)"))

    def config(self):
        cmd = paths.self_cmd("--config")
        QProcess.startDetached(cmd[0], cmd[1:])

    def shortcut(self):
        launcher = os.environ.get("ARCADEGDX_LAUNCHER") or os.path.join(paths.INSTALL, "ArcadeGDX.sh")
        apps = os.path.expanduser("~/.local/share/applications")
        os.makedirs(apps, exist_ok=True)
        icon = os.path.join(paths.INSTALL, "arcadegdx.png")
        profile = f" --profile {paths.PROFILE}" if paths.PROFILE else ""
        for name, args, label in (("arcade-gdx", "--play", paths.APP),
                                  ("arcade-gdx-builder", "", paths.APP + " — Build & Settings")):
            with open(os.path.join(apps, name + ".desktop"), "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nType=Application\n"
                        f"Name={label}\nComment=Mario Kart Arcade GP DX\n"
                        f"Exec=\"{launcher}\" {args} --data \"{paths.DATA}\"{profile}\n"
                        f"Icon={icon if os.path.exists(icon) else 'applications-games'}\n"
                        "Terminal=false\nCategories=Game;\n")
        QMessageBox.information(self, paths.APP, tr("Shortcut added to your applications menu."))


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    from .config import apply_theme
    apply_theme(app)
    w = Builder(); w.show()
    return app.exec()
