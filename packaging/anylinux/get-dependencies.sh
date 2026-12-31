#!/bin/sh
# Install TinyType's runtime/build dependencies inside the pkgforge ArchLinux
# AnyLinux container and install TinyType, its Python wheels, metadata and
# helper tools into /usr so quick-sharun can deploy them.

set -eu

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
cd "$ROOT"

VERSION="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' tinytype/config.py | head -n 1)"
VERSION="${VERSION:-0.3.0}"
echo "$VERSION" > ~/version

echo "Installing package dependencies..."
echo "---------------------------------------------------------------"
# Build/runtime dependencies. qt6-base (with headers, qmake6 and moc),
# kwayland and meson/ninja are needed to build KWtype below. All of these are
# installed while the full packages are still present; debloated equivalents
# are installed afterwards.
pacman -Syu --noconfirm \
	alsa-plugins \
	alsa-utils \
	base-devel \
	ca-certificates-mozilla \
	desktop-file-utils \
	ffmpeg \
	git \
	hicolor-icon-theme \
	kwayland \
	libxkbcommon \
	libxtst \
	meson \
	ninja \
	pkgconf \
	pyside6 \
	python \
	python-av \
	python-numpy \
	python-pip \
	python-platformdirs \
	python-setuptools \
	pulseaudio-alsa \
	qt6-base \
	qt6-wayland \
	shiboken6 \
	wayland \
	wl-clipboard

echo "Building KWtype from source..."
echo "---------------------------------------------------------------"
KW_TYPE_COMMIT=ac2c3864aaacc31afc252d88d1d4b669270f2f44
rm -rf /tmp/kwtype-src /tmp/kwtype-build
git clone https://github.com/Sporif/KWtype.git /tmp/kwtype-src
git -C /tmp/kwtype-src checkout --detach "$KW_TYPE_COMMIT"
meson setup /tmp/kwtype-build /tmp/kwtype-src --buildtype=release
ninja -C /tmp/kwtype-build
install -Dm755 /tmp/kwtype-build/kwtype /usr/bin/kwtype
rm -rf /tmp/kwtype-src /tmp/kwtype-build

echo "Installing TinyType and pinned Python wheels..."
echo "---------------------------------------------------------------"
# Install TinyASR and Sherpa ONNX with their dependencies disabled: the
# system already provides NumPy, PyAV, platformdirs and PySide6. Installing
# with --no-deps also avoids the PyPI PyAV wheel and its large bundled FFmpeg.
python -m pip install \
	--break-system-packages \
	--no-cache-dir \
	--no-deps \
	--prefix=/usr \
	tinyasr==0.2.0 \
	sherpa-onnx==1.13.8 \
	sherpa-onnx-core==1.13.8 \
	dbus-next==0.2.3

python -m pip install \
	--break-system-packages \
	--no-cache-dir \
	--no-build-isolation \
	--no-deps \
	--prefix=/usr \
	.

echo "Installing desktop entry, AppStream metadata and icon..."
echo "---------------------------------------------------------------"
install -Dm644 packaging/tinytype.desktop /usr/share/applications/tinytype.desktop
install -Dm644 packaging/tinytype.appdata.xml /usr/share/metainfo/tinytype.appdata.xml
install -Dm644 tinytype/assets/tinytype.svg \
	/usr/share/icons/hicolor/scalable/apps/tinytype.svg

echo "Installing debloated packages..."
echo "---------------------------------------------------------------"
# ffmpeg-mini keeps all seven FFmpeg libraries PyAV needs (including
# libavdevice and libavfilter) while omitting the full ffmpeg CLI and its
# encoder/extra codec dependencies. quick-sharun bundles only the libraries
# actually required by the application.
get-debloated-pkgs --add-common --prefer-nano ffmpeg-mini

if command -v update-desktop-database >/dev/null 2>&1; then
	update-desktop-database -q /usr/share/applications || true
fi
