#!/bin/sh
# Launcher for TinyType that works from desktop shortcuts and any directory.
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -n "${TINYTYPE_PYTHON:-}" ]; then
    PY="$TINYTYPE_PYTHON"
elif [ -x "$DIR/.venv/bin/python" ]; then
    PY="$DIR/.venv/bin/python"
elif [ -x "$DIR/venv/bin/python" ]; then
    PY="$DIR/venv/bin/python"
else
    PY=python3
fi
PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m tinytype "$@"
