# Third-party software in this release

- **winetricks** (`third_party/winetricks`, Linux only) — LGPL-2.1-or-later, https://github.com/Winetricks/winetricks.
  Used only when your system has no winetricks, to install DirectX 9 (d3dx9_43, d3dx10_43, d3dcompiler_43),
  the Visual C++ 2010 runtime and DXVK into Arcade GDX's own Wine prefix. Those are downloaded on your PC
  from their official sources by winetricks; none of them ships with Arcade GDX.
- **Qt for Python (PySide6)** — LGPL-3.0, https://www.qt.io/qt-for-python. Bundled by PyInstaller.
- **PyInstaller bootloader** — GPL-2.0 with the bootloader exception, https://pyinstaller.org.
- **MKDX-English-Mod** by Harmmmm and contributors — https://github.com/Harmmmm/MKDX-English-Mod.
  Not shipped: downloaded from its own repository on your PC when you pick English.
- **ffmpeg** (optional, Linux only) — LGPL/GPL depending on build, https://ffmpeg.org.
  Not shipped: used only when the PC camera option is enabled, if `ffmpeg` is installed on the system.
- **DXVK Native** (`third_party/dxvk-native`, Linux only) — zlib, https://github.com/doitsujin/dxvk.
  Only in releases built with `--with-native`; the game's renderer libraries, not game data.
- **mariokartdx-linux** (`native/`, Linux only) — MIT, from the main Mario Kart Arcade GP DX
  static-recompilation project. Only in releases built with `--with-native`; the runtime, not
  game data: you still need your own dump.
