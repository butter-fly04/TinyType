#!/bin/sh
# Launcher for TinyType that works from desktop shortcuts and any directory.
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PY="${TINYTYPE_PYTHON:-$HOME/devel/python/venv/bin/python}"
if [ ! -x "$PY" ]; then
    PY=python3
fi
PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m tinytype "$@"
