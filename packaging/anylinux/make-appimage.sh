#!/bin/sh
# Build TinyType's portable AnyLinux AppImage with pkgforge quick-sharun.

set -eu

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
cd "$ROOT"

ARCH="$(uname -m)"
VERSION="$(cat ~/version)"
export ARCH VERSION
export OUTPATH="$ROOT/dist"
export ADD_HOOKS="self-updater.hook"
export UPINFO="gh-releases-zsync|${GITHUB_REPOSITORY%/*}|${GITHUB_REPOSITORY#*/}|latest|*$ARCH.AppImage.zsync"
export ICON=/usr/share/icons/hicolor/scalable/apps/tinytype.svg
export DESKTOP=/usr/share/applications/tinytype.desktop
export DEPLOY_PYTHON=1
export DEPLOY_QT=1
export QT_DIR=qt6
export DEPLOY_QML=0
# Do not bundle GPU/Mesa drivers. OpenGL/EGL/GLES and dlopened drivers are
# forwarded to the host stack by sharun/cross-libc-dlopen.
export USE_HOST_DRIVERS=1
export STARTUPWMCLASS=tinytype

PY_BIN=$(command -v python)
PY_SITE=$("$PY_BIN" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
PY_STDLIB=$("$PY_BIN" -c 'import sysconfig; print(sysconfig.get_path("platstdlib"))')

rm -rf "$ROOT/AppDir" "$ROOT/dist"

# Deploy dependencies. TinyType is a Python/PySide6 application, so besides
# the launcher and bundled helper tools (arecord, wl-copy/wl-paste, kwtype),
# pass the Qt/PySide6 libraries and native Python extension modules
# explicitly. Their shared-library dependencies are otherwise missed by ldd
# and strace.
set -- /usr/bin/tinytype \
       /usr/bin/arecord \
       /usr/bin/wl-copy \
       /usr/bin/wl-paste \
       /usr/bin/kwtype \
       /usr/lib/alsa-lib/libasound_module_conf_pulse.so \
       /usr/lib/alsa-lib/libasound_module_ctl_pulse.so \
       /usr/lib/alsa-lib/libasound_module_pcm_pulse.so \
       /usr/lib/libQt6Core.so* \
       /usr/lib/libQt6Gui.so* \
       /usr/lib/libQt6Widgets.so* \
       /usr/lib/libQt6DBus.so* \
       /usr/lib/libpyside6.abi3.so* \
       /usr/lib/libshiboken6.abi3.so*

for f in \
	"$PY_SITE"/PySide6/QtCore.abi3.so \
	"$PY_SITE"/PySide6/QtGui.abi3.so \
	"$PY_SITE"/PySide6/QtWidgets.abi3.so \
	"$PY_SITE"/shiboken6/Shiboken.abi3.so \
	"$PY_STDLIB"/lib-dynload/_ssl*.so \
	"$PY_STDLIB"/lib-dynload/_hashlib*.so \
	"$PY_SITE"/sherpa_onnx.libs/*.so* \
	"$PY_SITE"/numpy.libs/*.so* \
	"$PY_SITE"/av.libs/*.so*
do
	if [ -e "$f" ]; then
		set -- "$@" "$f"
	fi
done

# Native extension modules inside the Python packages. shellcheck disable=SC2044
for pkg in av numpy tinyasr sherpa_onnx; do
	for f in $(find "$PY_SITE/$pkg" -type f \( -name '*.so' -o -name '*.so.*' \) 2>/dev/null); do
		set -- "$@" "$f"
	done
done

quick-sharun "$@"

PY_LIB_DEPLOYED=$(echo ./AppDir/lib/python3.*)
SITE_DEPLOYED="$PY_LIB_DEPLOYED/site-packages"

# Keep only the Python packages TinyType uses at runtime. This drops pip,
# setuptools, wheel, Cython, Pillow, type stubs and unrelated system packages
# copied with the system site-packages directory.
for entry in "$SITE_DEPLOYED"/*; do
	name=${entry##*/}
	case "$name" in
		tinytype|tinytype-*.dist-info|\
		tinyasr|tinyasr-*.dist-info|\
		sherpa_onnx|sherpa_onnx.libs|sherpa_onnx-*.dist-info|sherpa_onnx_core-*.dist-info|\
		numpy|numpy.libs|numpy-*.dist-info|\
		av|av.libs|av-*.dist-info|\
		platformdirs|platformdirs-*.dist-info|\
		dbus_next|dbus_next-*.dist-info|\
		PySide6|PySide6-*.dist-info|shiboken6|shiboken6-*.dist-info|shiboken6.egg-info)
			;;
		*)
			rm -rf "$entry"
			;;
	esac
done

# TinyType only imports QtCore, QtGui and QtWidgets from PySide6. Drop all
# other bindings and type stubs to save a lot of space.
for f in "$SITE_DEPLOYED"/PySide6/Qt*.abi3.so; do
	case "${f##*/}" in
		QtCore.abi3.so|QtGui.abi3.so|QtWidgets.abi3.so) ;;
		*) rm -f "$f" ;;
	esac
done
rm -rf "$SITE_DEPLOYED/PySide6/QtAsyncio"

# Trim tests, typing stubs, f2py and build-only Python files from the bundled
# runtime packages.
find "$SITE_DEPLOYED" -type f \
	\( -name '*.pyi' -o -name '*.pyc' -o -name '*.pyx' -o -name '*.pxd' \) -delete
find "$SITE_DEPLOYED" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$SITE_DEPLOYED/numpy" -type d -name tests -prune -exec rm -rf {} + 2>/dev/null || true
rm -rf "$SITE_DEPLOYED/numpy/f2py" \
       "$SITE_DEPLOYED/numpy/_pyinstaller" \
       "$SITE_DEPLOYED/sherpa_onnx/include"

# NumPy imports numpy._typing at runtime (numpy.linalg), and numpy.typing is
# tiny; keep both and only drop their type-checking tests/docs.
rm -rf "$SITE_DEPLOYED/numpy/typing/tests" \
       "$SITE_DEPLOYED/numpy/_typing/tests"

# Trim Python stdlib parts not used by TinyType (quick-sharun already drops
# idlelib, pydoc_data, Tools and turtledemo).
rm -rf "$PY_LIB_DEPLOYED"/ensurepip \
       "$PY_LIB_DEPLOYED"/venv \
       "$PY_LIB_DEPLOYED"/tkinter \
       "$PY_LIB_DEPLOYED"/turtle.py \
       "$PY_LIB_DEPLOYED"/turtledemo \
       "$PY_LIB_DEPLOYED"/test
find "$PY_LIB_DEPLOYED" -type f -name '*.pyc' -delete
find "$PY_LIB_DEPLOYED" -type d -name '__pycache__' -prune -exec rm -rf {} +

# AppStream metadata and license, matching what quick-sharun puts in AppDir.
mkdir -p ./AppDir/share/metainfo ./AppDir/share/licenses/tinytype
cp packaging/tinytype.appdata.xml ./AppDir/share/metainfo/tinytype.appdata.xml
cp LICENSE ./AppDir/share/licenses/tinytype/LICENSE

# Sanity checks
test -x ./AppDir/bin/tinytype
head -n 1 ./AppDir/bin/tinytype | grep -q '^#!/usr/bin/env python'
test -x ./AppDir/bin/arecord
test -x ./AppDir/bin/wl-copy
test -x ./AppDir/bin/wl-paste
test -x ./AppDir/bin/kwtype
test -x ./AppDir/bin/python3
# ALSA's bundled config loads the Pulse/PipeWire plugin modules from
# AppDir/lib/alsa-lib. Keep conf_pulse/ctl_pulse/pcm_pulse together so the
# AppImage fallback does not fail with "Unknown PCM default" on systems whose
# default ALSA device routes through PulseAudio/PipeWire.
ls ./AppDir/lib/alsa-lib/libasound_module_conf_pulse.so >/dev/null
ls ./AppDir/lib/alsa-lib/libasound_module_ctl_pulse.so >/dev/null
ls ./AppDir/lib/alsa-lib/libasound_module_pcm_pulse.so >/dev/null
test -f ./AppDir/share/alsa/alsa.conf.d/99-pulseaudio-default.conf
grep -q 'type pulse' ./AppDir/share/alsa/alsa.conf.d/99-pulseaudio-default.conf
ls ./AppDir/lib/libQt6Core.so* >/dev/null
ls ./AppDir/lib/libQt6Gui.so* >/dev/null
ls ./AppDir/lib/libQt6Widgets.so* >/dev/null
ls ./AppDir/lib/libQt6DBus.so* >/dev/null
ls ./AppDir/lib/libpyside6.abi3.so* >/dev/null
ls ./AppDir/lib/libshiboken6.abi3.so* >/dev/null
ls ./AppDir/lib/libavcodec.so* >/dev/null
ls ./AppDir/lib/libavfilter.so* >/dev/null
ls ./AppDir/lib/libavdevice.so* >/dev/null
ls ./AppDir/lib/libssl.so* >/dev/null
ls ./AppDir/lib/libcrypto.so* >/dev/null
find ./AppDir -name 'libqxcb.so' | grep -q .
find ./AppDir -name 'libqwayland*.so' | grep -q .
test -f "$SITE_DEPLOYED/tinytype/cli.py"
test -f "$SITE_DEPLOYED/tinyasr/__init__.py"
test -f "$SITE_DEPLOYED/sherpa_onnx/__init__.py"
ls "$SITE_DEPLOYED"/sherpa_onnx/lib/libonnxruntime.so* >/dev/null
ls "$SITE_DEPLOYED"/av/_core*.so >/dev/null
test -f "$SITE_DEPLOYED/numpy/__init__.py"
test -f "$SITE_DEPLOYED/numpy/_typing/__init__.py"
test -f "$SITE_DEPLOYED/dbus_next/aio/message_bus.py"
test -f "$SITE_DEPLOYED/PySide6/QtCore.abi3.so"
test -f "$SITE_DEPLOYED/PySide6/QtGui.abi3.so"
test -f "$SITE_DEPLOYED/PySide6/QtWidgets.abi3.so"
test -f "$SITE_DEPLOYED/shiboken6/Shiboken.abi3.so"
test -f "$SITE_DEPLOYED/shiboken6/__init__.py"
ls "$PY_LIB_DEPLOYED"/lib-dynload/_ssl*.so >/dev/null
ls "$PY_LIB_DEPLOYED"/lib-dynload/_hashlib*.so >/dev/null
! test -e "$SITE_DEPLOYED/PySide6/QtQuick.abi3.so"
! test -e "$SITE_DEPLOYED/PySide6/QtWebEngineCore.abi3.so"
! test -e "$SITE_DEPLOYED/PySide6/QtCore.pyi"
! test -d "$SITE_DEPLOYED/pip"
! test -d "$SITE_DEPLOYED/setuptools"
! test -d "$SITE_DEPLOYED/PIL"
test -f ./AppDir/share/metainfo/tinytype.appdata.xml
test -f ./AppDir/share/licenses/tinytype/LICENSE
grep -q '^StartupWMClass=tinytype' ./AppDir/*.desktop

# Turn AppDir into AppImage
quick-sharun --make-appimage

# Test the final app under Xvfb
quick-sharun --test ./dist/*.AppImage
