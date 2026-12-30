#!/usr/bin/env bash
# Install a desktop entry, icon and optional desktop shortcut for TinyType so it
# can be launched by double-clicking from the application menu / desktop.
#
# This only writes regular user files; it never runs chcon/restorecon or passes
# SELinux relabel mount options (:z / :Z).
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS_DIR="$DATA_HOME/applications"
ICONS_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
DESKTOP_FILE="$APPS_DIR/tinytype.desktop"
ICON_SOURCE="$ROOT/tinytype/assets/tinytype.svg"

mkdir -p "$APPS_DIR" "$ICONS_DIR" "$HOME/.local/bin"
install -m 0644 "$ICON_SOURCE" "$ICONS_DIR/tinytype.svg"

LAUNCHER="$HOME/.local/bin/tinytype"
if [ -L "$LAUNCHER" ] || [ ! -e "$LAUNCHER" ]; then
    ln -sfn "$ROOT/run.sh" "$LAUNCHER"
fi

cat >"$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=TinyType
GenericName=Voice Typing
Comment=Offline voice typing with TinyASR and Sherpa ONNX
Exec=$LAUNCHER
Icon=tinytype
Terminal=false
Categories=AudioVideo;Audio;Accessibility;Utility;
Keywords=voice;dictation;speech;transcription;asr;tinyasr;
StartupNotify=true
StartupWMClass=tinytype
SingleMainWindow=true
EOF
chmod 0644 "$DESKTOP_FILE"

DESKTOP_DIR="${XDG_DESKTOP_DIR:-$HOME/Desktop}"
if [ -d "$DESKTOP_DIR" ]; then
    ln -sfn "$DESKTOP_FILE" "$DESKTOP_DIR/TinyType.desktop"
fi

echo "Installed $DESKTOP_FILE"
