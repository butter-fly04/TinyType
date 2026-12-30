#!/usr/bin/env bash
# Build KWtype (https://github.com/Sporif/KWtype, MIT) from source in a Fedora
# container and install it as ~/.local/bin/kwtype.
#
# Requirements on the host: podman (or docker) with network access.  The
# container needs no pre-built image and no files are relabeled on the host
# (--security-opt label=disable instead of :z/:Z mounts).
#
# Usage: scripts/build_kwtype.sh [OUTPUT_PATH]
#
# Environment:
#   CONTAINER    podman or docker (default: podman)
#   BUILD_IMAGE  Fedora image providing Qt 6 packages (default: fedora:44)
set -euo pipefail

CONTAINER="${CONTAINER:-podman}"
IMAGE="${BUILD_IMAGE:-fedora:44}"
OUT="${1:-$HOME/.local/bin/kwtype}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if ! command -v "$CONTAINER" >/dev/null 2>&1; then
    echo "error: $CONTAINER not found; install podman or docker" >&2
    exit 1
fi

mkdir -p "$TMP/out"

# Disable SELinux confinement for the build container instead of relabeling
# anything on the host (no :z/:Z mount options, no chcon/restorecon).
"$CONTAINER" run --rm --security-opt label=disable \
    -v "$TMP/out:/out:rw" \
    "$IMAGE" bash -lc '
set -euo pipefail
dnf install -y --setopt=install_weak_deps=False \
    gcc-c++ make pkgconf-pkg-config \
    qt6-qtbase-devel qt6-qtwayland-devel \
    kwayland-devel wayland-devel libxkbcommon-devel \
    curl ca-certificates git >/dev/null
rm -rf /tmp/KWtype
git clone --depth 1 https://github.com/Sporif/KWtype /tmp/KWtype >/dev/null 2>&1
cd /tmp/KWtype
MOC="$(find /usr/lib64/qt6 -path "*/libexec/moc" -type f | head -n 1)"
"$MOC" src/main.h -o /tmp/moc_main.cpp
g++ -std=c++20 -O2 -fPIC -Isrc \
    $(pkg-config --cflags Qt6Core Qt6DBus Qt6Gui Qt6WaylandClient wayland-client xkbcommon) \
    src/main.cpp /tmp/moc_main.cpp -o /out/kwtype \
    $(pkg-config --libs Qt6Core Qt6DBus Qt6Gui Qt6WaylandClient wayland-client xkbcommon)
'

install -Dm755 "$TMP/out/kwtype" "$OUT"
echo "Installed $OUT"
"$OUT" --version
