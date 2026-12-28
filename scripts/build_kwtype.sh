#!/usr/bin/env bash
# Build KWtype (https://github.com/Sporif/KWtype, MIT) from source using a
# Qt 6 development container and install it as ~/.local/bin/kwtype.
#
# Requirements on the host: dnf (to download kwayland-devel), rpm2cpio, cpio,
# curl, podman, and the runtime libKWaylandClient.so.6 (from the kwayland
# package). The container needs Qt 6 Core/DBus/Gui/WaylandClient devel, g++,
# wayland-client and xkbcommon (localhost/lumaplay-build:fedora44 has them).
#
# Usage: scripts/build_kwtype.sh [OUTPUT_PATH]
set -euo pipefail

IMAGE="${BUILD_IMAGE:-localhost/lumaplay-build:fedora44}"
OUT="${1:-$HOME/.local/bin/kwtype}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$TMP/src" "$TMP/kwayland-root" "$TMP/out"
for f in main.cpp main.h xkb.h; do
    curl -fsSL "https://raw.githubusercontent.com/Sporif/KWtype/master/src/$f" -o "$TMP/src/$f"
done

( cd "$TMP" && dnf download --destdir="$TMP/rpms" kwayland-devel >/dev/null )
RPM="$(ls "$TMP"/rpms/kwayland-devel-*.x86_64.rpm | head -n 1)"
( cd "$TMP/kwayland-root" && rpm2cpio "$RPM" | cpio -idm --quiet )

RUNTIME_LIB="/usr/lib64/libKWaylandClient.so.6"
if [ ! -e "$RUNTIME_LIB" ]; then
    echo "error: $RUNTIME_LIB not found (install the kwayland package)" >&2
    exit 1
fi
cp "$RUNTIME_LIB" "$TMP/kwayland-root/usr/lib64/"
ln -sf libKWaylandClient.so.6 "$TMP/kwayland-root/usr/lib64/libKWaylandClient.so"

# Disable SELinux confinement for the build container instead of relabeling
# anything on the host (no :z/:Z mount options, no chcon/restorecon).
podman run --rm --security-opt label=disable \
    -v "$TMP/kwayland-root:/kroot:ro" \
    -v "$TMP/src:/kwtype:ro" \
    -v "$TMP/out:/kwout:rw" \
    "$IMAGE" bash -lc '
set -e
/usr/lib64/qt6/libexec/moc /kwtype/main.h -o /tmp/moc_main.cpp
g++ -std=c++20 -O2 -fPIC -I/kwtype -I/kroot/usr/include/KWayland \
  $(pkg-config --cflags Qt6Core Qt6DBus Qt6Gui Qt6WaylandClient wayland-client xkbcommon) \
  /kwtype/main.cpp /tmp/moc_main.cpp -o /kwout/kwtype \
  -L/kroot/usr/lib64 -lKWaylandClient \
  $(pkg-config --libs Qt6Core Qt6DBus Qt6Gui Qt6WaylandClient wayland-client xkbcommon)
'

install -Dm755 "$TMP/out/kwtype" "$OUT"
echo "Installed $OUT"
"$OUT" --version
