#!/bin/bash
# Builds the Linux release: dist/ArcadeGDX-<ver>-Linux-x64.tar.gz and .AppImage
# Needs: python3 with pip, MinGW (or a prebuilt hook/out), curl. Run from the repository root.
#
# The native Linux runtime is not vendored in this repository. Pass
# --with-native to bundle it (about 274 MB) and its pinned DXVK Native
# libraries in the release:
#
#   packaging/build-linux.sh --with-native
#   packaging/build-linux.sh --with-native=/path/to/mariokartdx-linux
#   NATIVE_RUNTIME=... NATIVE_DXVK_DIR=... packaging/build-linux.sh --with-native
#
# Without it the native backend still runs from [Native] Binary or a sibling
# checkout. --dry-run stages only the native part, for inspection.
set -euo pipefail
cd "$(dirname "$0")/.."

with_native=0
native_runtime=${NATIVE_RUNTIME:-}
native_dxvk=${NATIVE_DXVK_DIR:-}
native_strip=${NATIVE_STRIP:-1}
dry_run=${DRY_RUN:-0}

usage() {
  cat <<'EOF'
Usage: packaging/build-linux.sh [options]

  --with-native[=PATH]  bundle the native Linux runtime (default: NATIVE_RUNTIME
                        or ../mkdx-x64-wt/build-check32/mariokartdx-linux)
  --native-dxvk=DIR     DXVK Native libraries for that runtime (default:
                        <runtime repo>/third_party/dxvk-native/lib32|lib64)
  --native-strip        strip debug info from the bundled runtime (default)
  --no-native-strip     keep it (about 274 MB instead of 65 MB)
  --dry-run             stage only the native part in build/native-dry-run and stop
  -h, --help            this text

Environment: NATIVE_RUNTIME, NATIVE_DXVK_DIR, NATIVE_STRIP=0, DRY_RUN=1,
NATIVE_STAGE_DIR (where --dry-run stages).
EOF
}

for arg in "$@"; do
  case "$arg" in
    --with-native) with_native=1 ;;
    --with-native=*) with_native=1; native_runtime=${arg#--with-native=} ;;
    --native-dxvk=*) native_dxvk=${arg#--native-dxvk=} ;;
    --native-strip) native_strip=1 ;;
    --no-native-strip) native_strip=0 ;;
    --dry-run) dry_run=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

VER=$(python3 -c "import re;print(re.search(r'VERSION = \"(.+?)\"', open('agdx/paths.py').read()).group(1))")

# ------------------------------------------------------------------ native runtime
# The runtime links the pinned DXVK Native libraries with
# RUNPATH=$ORIGIN/../third_party/dxvk-native/<lane>. In the release the binary
# lives in native/, so the libraries belong in third_party/dxvk-native/<lane>/
# next to the existing third_party/winetricks.
native_lane=
native_root=

abs_file() { (cd "$(dirname "$1")" && printf '%s/%s\n' "$PWD" "$(basename "$1")"); }
abs_dir() { (cd "$1" && pwd); }

elf_lane() {
  # <lane> for an i386/x86-64 ELF, nothing otherwise. od only: no binutils needed.
  hex=$(od -An -tx1 -N20 -- "$1" 2>/dev/null | tr -d ' \n')
  [ "${#hex}" -eq 40 ] || return 1
  case "$hex" in 7f454c46*) ;; *) return 1 ;; esac
  case "${hex:8:2}:${hex:36:4}" in
    01:0300) printf 'lib32\n' ;;   # ELFCLASS32, EM_386
    02:3e00) printf 'lib64\n' ;;   # ELFCLASS64, EM_X86_64
    01:*)    printf 'lib32\n' ;;   # another 32-bit machine: DXVK has a lib32 lane
    *)       return 1 ;;
  esac
}

stage_native() {
  dest=$1
  mkdir -p "$dest/native" "$dest/third_party/dxvk-native/$native_lane"
  cp -f -- "$native_runtime" "$dest/native/mariokartdx-linux"
  chmod 0755 "$dest/native/mariokartdx-linux"
  if [ "$native_strip" = 1 ]; then
    strip --strip-debug -- "$dest/native/mariokartdx-linux"
  fi
  cp -a -- "$native_dxvk/." "$dest/third_party/dxvk-native/$native_lane/"

  # Notices for what the bundle redistributes: DXVK (zlib) and the main
  # project's runtime (MIT), when the source checkout has the texts.
  if [ -f "$native_root/platform/linux/DXVK-LICENSE.txt" ]; then
    cp -f -- "$native_root/platform/linux/DXVK-LICENSE.txt" \
      "$dest/third_party/dxvk-native/DXVK-LICENSE.txt"
  fi
  if [ -f "$native_root/third_party/dxvk-native/README.md" ]; then
    cp -f -- "$native_root/third_party/dxvk-native/README.md" \
      "$dest/third_party/dxvk-native/README.md"
  fi
  if [ -f "$native_root/LICENSE" ]; then
    cp -f -- "$native_root/LICENSE" "$dest/native/LICENSE-mariokartdx.txt"
  fi
  {
    echo "name=mariokartdx-linux"
    echo "elf_lane=$native_lane"
    echo "size=$(stat -c %s -- "$dest/native/mariokartdx-linux")"
    echo "sha256=$(sha256sum -- "$dest/native/mariokartdx-linux" | cut -d' ' -f1)"
    echo "dxvk_libraries=$(cd "$dest/third_party/dxvk-native/$native_lane" && ls *.so.0 | LC_ALL=C sort | tr '\n' ' ')"
  } > "$dest/native/manifest.txt"
}

if [ "$with_native" = 1 ]; then
  if [ -z "$native_runtime" ]; then
    for cand in ../mkdx-x64-wt/build-check32/mariokartdx-linux \
                ../mkdx-x64-wt/build-linux/mariokartdx-linux; do
      if [ -f "$cand" ]; then native_runtime=$cand; break; fi
    done
  fi
  [ -n "$native_runtime" ] || {
    echo "ERROR: --with-native: no NATIVE_RUNTIME and no sibling checkout at ../mkdx-x64-wt" >&2
    exit 2
  }
  [ -f "$native_runtime" ] || { echo "ERROR: native runtime not found: $native_runtime" >&2; exit 2; }
  [ -x "$native_runtime" ] || { echo "ERROR: native runtime is not executable: $native_runtime" >&2; exit 2; }
  native_runtime=$(abs_file "$native_runtime")
  native_lane=$(elf_lane "$native_runtime") || {
    echo "ERROR: $native_runtime is not an i386 or x86-64 ELF executable" >&2
    exit 2
  }
  native_root=$(abs_dir "$(dirname "$native_runtime")/..")
  if [ -z "$native_dxvk" ]; then
    native_dxvk=$native_root/third_party/dxvk-native/$native_lane
  fi
  [ -d "$native_dxvk" ] || { echo "ERROR: DXVK Native directory not found: $native_dxvk" >&2; exit 2; }
  native_dxvk=$(abs_dir "$native_dxvk")
  for lib in libdxvk_d3d10core.so.0 libdxvk_dxgi.so.0 libdxvk_d3d11.so.0 libdxvk_d3d9.so.0; do
    [ -e "$native_dxvk/$lib" ] || { echo "ERROR: $native_dxvk/$lib is missing" >&2; exit 2; }
  done

  if [ "$dry_run" = 1 ]; then
    stage=${NATIVE_STAGE_DIR:-build/native-dry-run}
    case "$stage" in
      /|.|..|"$PWD") echo "ERROR: refusing NATIVE_STAGE_DIR=$stage" >&2; exit 2 ;;
    esac
    rm -rf -- "$stage"
    stage_native "$stage"
    echo "DRY RUN: native part staged in $stage (no PyInstaller, archive or AppImage)"
    find "$stage" -mindepth 1 -printf '%y %10s %p\n' | LC_ALL=C sort -k3
    echo "native runtime: $(du -h "$stage/native/mariokartdx-linux" | cut -f1), DXVK: $(du -sh "$stage/third_party/dxvk-native/$native_lane" | cut -f1)"
    exit 0
  fi
elif [ "$dry_run" = 1 ]; then
  echo "DRY RUN: ArcadeGDX v$VER Linux release; add --with-native to stage the native runtime"
  exit 0
fi

[ -f hook/out/bngrw.dll ] || hook/build.sh
python3 -m pip install --quiet ${PIP_EXTRA:-} pyinstaller PySide6-Essentials
rm -rf build/pyi dist/ArcadeGDX
python3 -m PyInstaller --noconfirm --clean --name agdx --onedir --workpath build/pyi --distpath build/pyi/dist \
  --collect-submodules agdx --exclude-module tkinter run.py
# Qt's platform plugins must be there, or the windows can't open (PyInstaller drops them silently when
# QtCore can't load on the build machine, as happened up to 1.0.9)
P=build/pyi/dist/agdx/_internal/PySide6/Qt/plugins/platforms
for f in libqxcb.so libqwayland.so; do
  [ -f "$P/$f" ] || { echo "ERROR: $P/$f is missing (Qt platform plugin)"; exit 1; }
done
R=dist/ArcadeGDX
mkdir -p "$R/bin" "$R/hook" "$R/third_party"
cp -r build/pyi/dist/agdx "$R/bin/agdx"
cp hook/out/bngrw.dll hook/out/mkdxinput.exe hook/mkdxhook.ini "$R/hook/"
cp packaging/ArcadeGDX.sh packaging/AppRun packaging/arcadegdx.desktop packaging/arcadegdx.png "$R/"
cp recomplauncher.json README.md LICENSE "$R/"
curl -fsSL https://raw.githubusercontent.com/Winetricks/winetricks/master/src/winetricks -o "$R/third_party/winetricks"
cp packaging/THIRD_PARTY.md "$R/third_party/README.md"
chmod +x "$R/ArcadeGDX.sh" "$R/AppRun" "$R/third_party/winetricks"
if [ "$with_native" = 1 ]; then
  stage_native "$R"
  echo "native runtime bundled: $(du -sh "$R/native" "$R/third_party/dxvk-native/$native_lane" | tr '\n' ' ')"
fi
tar -C dist -czf "dist/ArcadeGDX-v$VER-Linux-x64.tar.gz" ArcadeGDX
if [ "${NO_APPIMAGE:-0}" != 1 ]; then
  [ -x build/appimagetool ] || { curl -fsSL -o build/appimagetool \
    https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage; chmod +x build/appimagetool; }
  ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 build/appimagetool --no-appstream "$R" "dist/ArcadeGDX-v$VER-Linux-x64.AppImage"
fi
ls -la dist
