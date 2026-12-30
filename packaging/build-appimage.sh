#!/usr/bin/env bash
#
# Build a TinyType AppImage with PyInstaller (onedir) + appimagetool.
#
#   PYTHON=.venv/bin/python packaging/build-appimage.sh
#   SUFFIX=fedora packaging/build-appimage.sh
#
# The Python used must have the runtime requirements (PySide6, tinyasr,
# numpy, sherpa-onnx, av) plus PyInstaller installed.  Installing the package
# with `pip install -e ".[sherpa,build]"` provides these.  The resulting
# AppImage bundles Python, Qt/PySide6, TinyASR, Sherpa ONNX, NumPy, PyAV and
# optional helper tools found on the build host.
#
# Environment:
#   PYTHON               Python interpreter (default: repo .venv/venv, else python3)
#   VERSION              version string (default: git describe, else config.py)
#   SUFFIX               artifact suffix, e.g. fedora (default: none)
#   APPIMAGETOOL         path to appimagetool (default: downloaded to packaging/.cache/)
#   APPIMAGE_UPDATE_INFO appimagetool -u value (e.g. gh-releases-zsync|...)
#   APPIMAGE_UPDATE_URL  URL embedded in the generated .zsync file
#   OUTDIR               output directory (default: <project>/dist)
#   BUILD_DIR            build working directory (default: <project>/build)
#   CACHE                appimagetool cache (default: <project>/packaging/.cache)
#   BUNDLE_TOOLS         space-separated helpers to bundle (default: ffmpeg arecord wl-copy wl-paste kwtype)
#
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
if [ -z "${PYTHON:-}" ]; then
    if [ -x "$ROOT/.venv/bin/python" ]; then
        PYTHON="$ROOT/.venv/bin/python"
    elif [ -x "$ROOT/venv/bin/python" ]; then
        PYTHON="$ROOT/venv/bin/python"
    else
        PYTHON=python3
    fi
fi
BUILD_DIR="${BUILD_DIR:-$ROOT/build}"
# Deliberately not called APPDIR: when this script itself runs inside an
# AppImage (including some CI/editor environments), $APPDIR points at the
# read-only mount and must never be used as an output directory.
APPDIR_BUILD="${APPDIR_BUILD:-$BUILD_DIR/AppDir}"
PYINSTALLER_DIST="$BUILD_DIR/pyinstaller-dist"
OUTDIR="${OUTDIR:-$ROOT/dist}"
CACHE="${CACHE:-$ROOT/packaging/.cache}"
VERSION="${VERSION:-$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$ROOT/tinytype/config.py" 2>/dev/null | head -n1 || true)}"
if [ -z "$VERSION" ]; then
    VERSION="$(git -C "$ROOT" describe --tags --always 2>/dev/null || true)"
fi
VERSION="${VERSION:-0.0.0}"
VERSION="${VERSION#v}"
VERSION="${VERSION//[^A-Za-z0-9._-]/-}"
SUFFIX="${SUFFIX:-}"
SUFFIX="${SUFFIX//[^A-Za-z0-9._-]/-}"
OUT="$OUTDIR/TinyType-${VERSION}${SUFFIX:+-$SUFFIX}-x86_64.AppImage"
BUNDLE_TOOLS="${BUNDLE_TOOLS-ffmpeg arecord wl-copy wl-paste kwtype}"

log() { printf '\n==> %s\n' "$*"; }

if [ ! -f "$ROOT/tinytype/cli.py" ]; then
    echo "Source package not found at $ROOT/tinytype" >&2
    exit 1
fi

log "Checking build dependencies with $PYTHON"
"$PYTHON" - <<'PY'
import os
import sys
import sysconfig

missing = []
for name, required in (
    ("PyInstaller", True),
    ("PySide6", True),
    ("tinyasr", True),
    ("numpy", True),
    ("av", True),
    ("sherpa_onnx", True),
):
    try:
        __import__(name)
    except Exception as e:
        if required:
            missing.append(f"{name}: {e}")

# PyInstaller needs the interpreter's shared library.  Fedora provides it via
# python3-devel (or python3-libs on some releases); Debian/Ubuntu via libpython3-dev.
if not sysconfig.get_config_var("Py_ENABLE_SHARED"):
    missing.append("Python was built without a shared library (--enable-shared)")
else:
    lib = sysconfig.get_config_var("LDLIBRARY")
    libdir = sysconfig.get_config_var("LIBDIR") or ""
    candidates = [lib, lib + ".1.0"] if lib else []
    if not any(os.path.exists(os.path.join(libdir, c)) for c in candidates):
        missing.append(
            f"Python shared library {lib or '?'} not found in {libdir} "
            "(install python3-devel / libpython3-dev)"
        )

if missing:
    print("Missing build dependencies:\n  " + "\n  ".join(missing))
    print('\nInstall them with:  pip install -e ".[sherpa,build]"')
    sys.exit(1)
print("ok")
PY

log "Cleaning build folders"
case "$BUILD_DIR" in
    ""|"/"|"$HOME"|"$HOME/"|"$ROOT")
        echo "Refusing to delete BUILD_DIR='$BUILD_DIR'" >&2
        exit 1
        ;;
esac
rm -rf "$BUILD_DIR" "$APPDIR_BUILD"
mkdir -p "$BUILD_DIR" "$OUTDIR"

log "Running PyInstaller"
"$PYTHON" -m PyInstaller \
    --noconfirm --clean --log-level WARN \
    --distpath "$PYINSTALLER_DIST" \
    --workpath "$BUILD_DIR/pyinstaller" \
    "$ROOT/packaging/tinytype.spec"

if [ ! -x "$PYINSTALLER_DIST/tinytype/tinytype" ]; then
    echo "PyInstaller did not produce build/pyinstaller-dist/tinytype/tinytype" >&2
    exit 1
fi

log "Checking frozen bundle for unresolved shared libraries"
if ldd "$PYINSTALLER_DIST/tinytype/tinytype" | grep -q "not found"; then
    echo "Frozen executable has unresolved shared libraries:" >&2
    ldd "$PYINSTALLER_DIST/tinytype/tinytype" >&2
    exit 1
fi

log "Assembling AppDir"
install -d "$APPDIR_BUILD/usr/bin"
cp -a "$PYINSTALLER_DIST/tinytype" "$APPDIR_BUILD/usr/bin/tinytype"
install -Dm755 "$ROOT/packaging/AppRun" "$APPDIR_BUILD/AppRun"
install -Dm644 "$ROOT/packaging/tinytype.desktop" "$APPDIR_BUILD/tinytype.desktop"
install -Dm644 "$ROOT/packaging/tinytype.desktop" \
    "$APPDIR_BUILD/usr/share/applications/tinytype.desktop"
install -Dm644 "$ROOT/packaging/tinytype.appdata.xml" \
    "$APPDIR_BUILD/usr/share/metainfo/tinytype.appdata.xml"
install -Dm644 "$ROOT/LICENSE" "$APPDIR_BUILD/usr/share/licenses/tinytype/LICENSE"
"$PYTHON" "$ROOT/packaging/make-icon.py" "$APPDIR_BUILD"

if [ -n "$BUNDLE_TOOLS" ]; then
    log "Bundling helper tools: $BUNDLE_TOOLS"
    # shellcheck disable=SC2086
    "$PYTHON" "$ROOT/packaging/bundle_tools.py" "$APPDIR_BUILD" $BUNDLE_TOOLS
fi

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$APPDIR_BUILD/tinytype.desktop" || true
fi

log "Finding appimagetool"
mkdir -p "$CACHE"
TOOL="${APPIMAGETOOL:-}"
if [ -z "$TOOL" ]; then
    if [ -x "$CACHE/appimagetool-x86_64.AppImage" ]; then
        TOOL="$CACHE/appimagetool-x86_64.AppImage"
    else
        TOOL="$CACHE/appimagetool-x86_64.AppImage"
        curl -fL --retry 3 -o "$TOOL" \
            "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
        chmod +x "$TOOL"
    fi
fi
if [ ! -x "$TOOL" ]; then
    echo "appimagetool not found or not executable: $TOOL" >&2
    exit 1
fi

# appimagetool is itself an AppImage, so running it normally needs FUSE - which
# is missing in containers and on many newer distros.  "--appimage-version" is
# handled by the runtime before mounting, so it cannot be used to test whether
# mounting works.  Extract once instead: extraction never needs FUSE and the
# extracted AppRun behaves identically.
TOOL_EXTRACTED="$CACHE/appimagetool-extracted"
if "$TOOL" --appimage-version >/dev/null 2>&1; then
    if [ ! -x "$TOOL_EXTRACTED/AppRun" ]; then
        rm -rf "$CACHE/squashfs-root" "$TOOL_EXTRACTED"
        ( cd "$CACHE" && "$TOOL" --appimage-extract >/dev/null )
        mv "$CACHE/squashfs-root" "$TOOL_EXTRACTED"
    fi
    run_appimagetool() { "$TOOL_EXTRACTED/AppRun" "$@"; }
else
    # A distro-provided, non-AppImage appimagetool.
    run_appimagetool() { "$TOOL" "$@"; }
fi

log "Building AppImage"
# AppStream validation needs a real homepage/licence and is stricter than the
# metadata we ship, so it is opt-in.  The .appdata.xml is still installed.
TOOL_ARGS=(-n)
if [ "${APPIMAGE_APPSTREAM:-0}" = "1" ]; then
    TOOL_ARGS=()
fi
if [ -n "${APPIMAGE_UPDATE_INFO:-}" ]; then
    TOOL_ARGS+=(-u "$APPIMAGE_UPDATE_INFO")
fi
# Unlink an existing artifact first.  If it is currently running, mksquashfs
# would otherwise fail with "Text file busy"; unlinking lets the old process
# keep its inode while the new file is written.
rm -f "$OUT" "$OUT.sha256" "$OUT.zsync"
ARCH=x86_64 VERSION="$VERSION" run_appimagetool "${TOOL_ARGS[@]}" "$APPDIR_BUILD" "$OUT"

if command -v zsyncmake >/dev/null 2>&1; then
    log "Creating zsync delta file"
    if [ -n "${APPIMAGE_UPDATE_URL:-}" ]; then
        zsyncmake -u "$APPIMAGE_UPDATE_URL" -o "$OUT.zsync" "$OUT"
    else
        zsyncmake -o "$OUT.zsync" "$OUT"
    fi
elif [ -n "${APPIMAGE_UPDATE_INFO:-}" ]; then
    echo "Warning: APPIMAGE_UPDATE_INFO is set but zsyncmake is not installed." >&2
fi

( cd "$OUTDIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256" )

log "Done"
ls -lh "$OUT" "$OUT.sha256"
if [ -f "$OUT.zsync" ]; then
    ls -lh "$OUT.zsync"
fi
echo
echo "Run it with:  $OUT"
echo "If FUSE is unavailable:  $OUT --appimage-extract-and-run"
