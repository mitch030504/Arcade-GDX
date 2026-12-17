"""Arcade GDX window: pick your copy of the game, build it, play, open the settings."""
import os
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout,
                               QWidget)

from .i18n import portuguese
from .theme import Banner, role
from . import paths, plat, prepare, native

PT = {
    "Your copy of the game": "Sua cópia do jogo",
    "Folder with MK_AGP3_FINAL.exe (Mario Kart Arcade GP DX 1.18.16, JPN)":
        "Pasta com o MK_AGP3_FINAL.exe (Mario Kart Arcade GP DX 1.18.16, JPN)",
    "Browse…": "Procurar…",
    "Language": "Idioma",
    "English (fan translation)": "Inglês (tradução de fãs)",
    "Japanese (original)": "Japonês (original)",
    "Backend": "Backend",
    "Wine + DXVK (compatible)": "Wine + DXVK (compatível)",
    "Native Linux (Vulkan, no Wine)": "Nativo Linux (Vulkan, sem Wine)",
    "Native runtime": "Runtime nativo",
    "mariokartdx-linux (empty = detect)": "mariokartdx-linux (vazio = detectar)",
    "Wine + DXVK: the original Windows executable runs in a Wine prefix.":
        "Wine + DXVK: o executável original do Windows roda num prefixo Wine.",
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
        w = QWidget(); w.setObjectName("page"); lay = QVBoxLayout(w)
        lay.setContentsMargins(18, 16, 18, 16); lay.setSpacing(12)

        banner = Banner()
        bl = QVBoxLayout(banner); bl.setContentsMargins(26, 14, 18, 18); bl.setSpacing(2)
        title = role(QLabel(f"🏁 {paths.APP}"), "display")
        subtitle = role(QLabel("Mario Kart Arcade GP DX · Linux &amp; Windows · offline Banapass · "
                               "controllers · English"), "subtitle")
        subtitle.setWordWrap(True)
        bl.addWidget(title); bl.addWidget(subtitle)
        lay.addWidget(banner)

        setup = QFrame(); setup.setProperty("role", "card")
        sl = QVBoxLayout(setup); sl.setContentsMargins(16, 14, 16, 14); sl.setSpacing(10)
        note = role(QLabel(tr("Your copy is never changed: Arcade GDX builds its own game folder from it and keeps everything in its data folder.")), "muted")
        note.setWordWrap(True); sl.addWidget(note)

        self.lic = None
        if not paths.WINDOWS:
            self.lic = role(QLabel(tr("Build installs Microsoft's DirectX 9 and Visual C++ 2010 runtimes in the game's own Wine prefix (winetricks), under Microsoft's license.")), "faint")
            self.lic.setWordWrap(True); sl.addWidget(self.lic)
        sl.addWidget(role(QLabel(tr("Your copy of the game")), "h2"))
        row = QHBoxLayout()
        self.src = QLineEdit(prepare.setting("source"))
        self.src.setPlaceholderText(tr("Folder with MK_AGP3_FINAL.exe (Mario Kart Arcade GP DX 1.18.16, JPN)"))
        b = QPushButton(tr("Browse…")); b.clicked.connect(self.browse)
        row.addWidget(self.src, 1); row.addWidget(b); sl.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(role(QLabel(tr("Language")), "h2"))
        self.lang = QComboBox()
        self.lang.addItem(tr("English (fan translation)"), "en")
        self.lang.addItem(tr("Japanese (original)"), "ja")
        self.lang.setCurrentIndex(0 if prepare.setting("lang", "en") == "en" else 1)
        row.addWidget(self.lang); row.addStretch(1); sl.addLayout(row)

        if not paths.WINDOWS:
            stored = native.read_settings()
            row = QHBoxLayout()
            row.addWidget(role(QLabel(tr("Backend")), "h2"))
            self.backend = QComboBox()
            self.backend.addItem(tr("Wine + DXVK (compatible)"), native.WINE)
            self.backend.addItem(tr("Native Linux (Vulkan, no Wine)"), native.NATIVE)
            self.backend.setCurrentIndex(max(0, self.backend.findData(
                native.parse_backend(stored["backend"])[0])))
            row.addWidget(self.backend)
            self.native_binary = QLineEdit(stored["binary"])
            self.native_binary.setPlaceholderText(tr("mariokartdx-linux (empty = detect)"))
            b_nb = QPushButton(tr("Browse…")); b_nb.clicked.connect(self.browse_native)
            row.addWidget(self.native_binary, 1); row.addWidget(b_nb)
            sl.addLayout(row)
            self.native_status = role(QLabel(), "muted"); self.native_status.setWordWrap(True)
            sl.addWidget(self.native_status)
            self.backend.currentIndexChanged.connect(self.on_backend)
            self.native_binary.editingFinished.connect(self.on_backend)
            self.refresh_native()
        lay.addWidget(setup)

        self.bar = QProgressBar(); self.bar.setRange(0, 1000); lay.addWidget(self.bar)
        self.status = role(QLabel(), "accent"); lay.addWidget(self.status)
        self.log = QPlainTextEdit(); self.log.setObjectName("log"); self.log.setProperty("mono", True)
        self.log.setReadOnly(True); lay.addWidget(self.log, 1)

        row = QHBoxLayout(); row.setSpacing(8)
        self.b_build = QPushButton("🔨 " + tr("Build")); self.b_build.clicked.connect(self.build)
        self.b_play = QPushButton("▶  " + tr("Play")); self.b_play.clicked.connect(self.play)
        self.b_play.setProperty("primary", True); self.b_play.setProperty("big", True)
        b_cfg = QPushButton("🎮 " + tr("Controls & Banapass")); b_cfg.clicked.connect(self.config)
        b_cfg.setProperty("ghost", True)
        b_dir = QPushButton("📁 " + tr("Data folder")); b_dir.clicked.connect(lambda: plat.open_folder(paths.DATA))
        b_dir.setProperty("ghost", True)
        row.addWidget(self.b_build); row.addWidget(b_cfg); row.addWidget(b_dir)
        if not paths.WINDOWS and os.environ.get("RECOMPLAUNCHER") != "1":
            b_sc = QPushButton("⭐ " + tr("Desktop shortcut")); b_sc.clicked.connect(self.shortcut)
            b_sc.setProperty("ghost", True)
            row.addWidget(b_sc)
        row.addStretch(1); row.addWidget(self.b_play)
        lay.addLayout(row)
        self.setCentralWidget(w)
        from .padnav import PadNavigator
        self.nav = PadNavigator(self)
        self.resize(980, 680)
        self.proc = None
        self.refresh()

    def refresh(self):
        built = prepare.is_built()
        self.b_play.setEnabled(built)
        self.status.setText(tr("Ready to play.") if built else tr("Not built yet."))
        if built:
            self.bar.setValue(1000)
        self.refresh_native()

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, tr("Your copy of the game"), self.src.text() or os.path.expanduser("~"))
        if d:
            self.src.setText(d)

    def browse_native(self):
        start = os.path.dirname(self.native_binary.text().strip()) or paths.INSTALL
        path, _ = QFileDialog.getOpenFileName(self, tr("Native runtime"), start)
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
        if self.lic is not None:
            self.lic.setVisible(self.backend.currentData() != native.NATIVE)
        if self.backend.currentData() != native.NATIVE:
            self.native_status.setText(tr(
                "Wine + DXVK: the original Windows executable runs in a Wine prefix."))
            return
        try:
            path, origin = native.find_binary(env={})
        except native.NativeError as e:
            self.native_status.setToolTip(str(e))
            self.native_status.setText("✗ " + str(e).splitlines()[0])
            return
        self.native_status.setToolTip(path)
        self.native_status.setText(f"✓ {native.elf_summary(path)} · {path} ({origin})")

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
        cmd = paths.self_cmd("--prepare", f"--game={src}", f"--lang={self.lang.currentData()}", "--force")
        if not (hasattr(self, "backend") and self.backend.currentData() == native.NATIVE):
            cmd.append("--accept-microsoft-runtimes")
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
        if hasattr(self, "backend") and self.backend.currentData() == native.NATIVE:
            try:
                native.find_binary()
            except native.NativeError as e:
                QMessageBox.warning(self, paths.APP, str(e))
                return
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


def main(start_minimized=False):
    app = QApplication.instance() or QApplication(sys.argv)
    from .theme import apply_theme
    apply_theme(app, [paths.GAME, prepare.setting("source")])
    w = Builder()
    if start_minimized:
        w.showMinimized()
    else:
        w.show()
    return app.exec()
