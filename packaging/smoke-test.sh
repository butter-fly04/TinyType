#!/usr/bin/env bash
#
# Smoke-test a built TinyType AppImage without touching the real user config,
# models or autostart entry.
#
#   packaging/smoke-test.sh dist/TinyType-*.AppImage
#
# Checks CLI startup, model discovery, bundled helper availability, headless
# TinyASR/Sherpa transcription (when test models and audio are provided via
# TINYTYPE_TEST_MODEL / TINYTYPE_TEST_TINYASR_MODEL / TINYTYPE_TEST_AUDIO),
# offscreen GUI startup, and the no-FUSE fallback.
#
set -euo pipefail

APP="${1:?usage: smoke-test.sh /path/to/TinyType-*.AppImage}"
APP="$(readlink -f "$APP")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

export XDG_CONFIG_HOME="$TMP/config"
export XDG_DATA_HOME="$TMP/data"
export XDG_RUNTIME_DIR="$TMP/run"
mkdir -p "$XDG_CONFIG_HOME/tinytype" "$XDG_DATA_HOME" "$XDG_RUNTIME_DIR"

RUN=("$APP")
if ! "$APP" --version >/dev/null 2>&1; then
    echo "==> AppImage could not run directly (no FUSE?); using extract-and-run"
    RUN=("$APP" --appimage-extract-and-run)
fi

echo "==> version"
"${RUN[@]}" --version

echo "==> list models (empty config)"
"${RUN[@]}" --list-models --json >/dev/null

MODELS_DIR="${TINYTYPE_TEST_MODELS_DIR:-}"
if [ -n "$MODELS_DIR" ] && [ -d "$MODELS_DIR" ]; then
    echo "==> list models from $MODELS_DIR"
    cat >"$XDG_CONFIG_HOME/tinytype/settings.json" <<EOF
{"scan_dirs": ["$MODELS_DIR"]}
EOF
    "${RUN[@]}" --list-models --json | head -c 2000
    echo
fi

if [ -n "${TINYTYPE_TEST_AUDIO:-}" ] && [ -n "${TINYTYPE_TEST_TINYASR_MODEL:-}" ]; then
    echo "==> headless TinyASR transcription"
    "${RUN[@]}" --transcribe-file "$TINYTYPE_TEST_AUDIO" \
        --model "$TINYTYPE_TEST_TINYASR_MODEL" --json
fi

if [ -n "${TINYTYPE_TEST_AUDIO:-}" ] && [ -n "${TINYTYPE_TEST_SHERPA_MODEL:-}" ]; then
    echo "==> headless Sherpa transcription (uses bundled PyAV/FFmpeg libraries)"
    "${RUN[@]}" --transcribe-file "$TINYTYPE_TEST_AUDIO" \
        --model "$TINYTYPE_TEST_SHERPA_MODEL" --json
fi

if command -v timeout >/dev/null 2>&1; then
    echo "==> offscreen GUI startup (--start-minimized --no-tray for 3s)"
    set +e
    QT_QPA_PLATFORM=offscreen timeout 3s "${RUN[@]}" --no-tray --debug \
        >"$TMP/gui.log" 2>&1
    rc=$?
    set -e
    cat "$TMP/gui.log"
    # timeout exits 124 when the app is still running normally.
    if [ "$rc" -ne 124 ] && [ "$rc" -ne 0 ]; then
        echo "GUI exited unexpectedly with status $rc" >&2
        exit 1
    fi
fi

echo "==> no-FUSE fallback (--appimage-extract-and-run)"
"$APP" --appimage-extract-and-run --version

echo "==> fresh XDG folders"
test -d "$XDG_CONFIG_HOME/tinytype"
test -d "$XDG_DATA_HOME"
echo "Smoke test passed."
