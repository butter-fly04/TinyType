"""Persistent settings for TinyType.

Stored as JSON in ``$XDG_CONFIG_HOME/tinytype/settings.json`` (usually
``~/.config/tinytype/settings.json``).
"""

from __future__ import annotations

import copy
import json
import os
import shlex
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

APP_NAME = "tinytype"
VERSION = "0.3.0"

# Paste methods.
PASTE_METHODS = ("shift_insert", "ctrl_v", "ctrl_shift_v", "direct", "external_script", "none")
TYPING_TOOLS = ("auto", "kwtype", "wtype", "dotool", "ydotool", "xdotool")
CLIPBOARD_HANDLING = ("dont_modify", "copy_to_clipboard")
AUTO_SUBMIT_KEYS = ("enter", "ctrl_enter", "cmd_enter")
SHORTCUT_ACTIVATIONS = ("push_to_talk", "hold_or_toggle", "toggle")
MODEL_UNLOAD_TIMEOUTS = (
    "never",
    "immediately",
    "min2",
    "min5",
    "min10",
    "min15",
    "hour1",
)
MODEL_UNLOAD_SECONDS = {
    "never": None,
    "immediately": 0,
    "min2": 120,
    "min5": 300,
    "min10": 600,
    "min15": 900,
    "hour1": 3600,
}


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_NAME


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def models_dir() -> Path:
    """Standard directory for downloaded models ($XDG_DATA_HOME/tinytype/models)."""
    return data_dir() / "models"


def default_scan_dir() -> str:
    return str(models_dir())


def settings_path() -> Path:
    return config_dir() / "settings.json"


def autostart_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / "tinytype.desktop"


def launch_command_prefix() -> str:
    """Command prefix for launching TinyType from desktop entries/shortcuts.

    Prefer the AppImage file itself, then an installed ``tinytype`` command,
    then this checkout's ``run.sh``, and finally the current interpreter.
    """
    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage:
        return shlex.quote(appimage)
    found = shutil.which("tinytype")
    if found:
        return shlex.quote(found)
    root = Path(__file__).resolve().parents[1]
    run_sh = root / "run.sh"
    if run_sh.is_file():
        return shlex.quote(str(run_sh))
    return shlex.join([sys.executable, "-m", "tinytype"])


def _autostart_command() -> str:
    return launch_command_prefix()


def _autostart_icon() -> str:
    # An AppImage is mounted at a temporary path, so never persist an icon path
    # inside the mount point in an autostart entry.
    if os.environ.get("APPIMAGE", "").strip():
        return "tinytype"
    root = Path(__file__).resolve().parents[1]
    icon = root / "tinytype" / "assets" / "tinytype.svg"
    return str(icon) if icon.is_file() else "tinytype"


def set_autostart(enabled: bool, *, exec_command: str | None = None) -> Path:
    """Create or remove the XDG autostart desktop entry."""
    path = autostart_path()
    if not enabled:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    command = exec_command or _autostart_command()
    icon = _autostart_icon()
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=TinyType\n"
        "Comment=Offline voice typing\n"
        f"Exec={command}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def default_settings() -> dict:
    return {
        "version": 1,
        # --- models -----------------------------------------------------
        "model_path": "",
        "imported_models": [],  # extra model files/dirs to scan
        "hidden_models": [],  # paths the user removed from the list
        "scan_dirs": [default_scan_dir()],
        "language": "",  # "" = model default / auto
        "threads": 4,
        "greedy": False,
        "model_unload_timeout": "min5",
        # --- input / paste ----------------------------------------------
        "paste_method": "shift_insert",
        "typing_tool": "auto",
        "paste_delay_ms": 60,
        "paste_delay_after_ms": 500,
        "clipboard_handling": "dont_modify",
        "auto_submit": False,
        "auto_submit_key": "enter",
        "append_trailing_space": False,
        "external_script_path": "",
        # --- shortcuts --------------------------------------------------
        "transcribe_shortcut": "ctrl+alt+space",
        "next_language_shortcut": "",  # optional; empty = disabled
        "next_model_shortcut": "",  # optional; empty = disabled
        "shortcut_activation": "push_to_talk",
        "hold_threshold_ms": 300,
        # --- app behaviour ----------------------------------------------
        "start_minimized": False,
        "start_hidden": False,  # legacy alias for start_minimized
        "show_tray": True,
        "autostart_enabled": False,
        "keep_recordings": False,
        "history_limit": 5,
        "history": [],
    }


class Settings:
    """Thread-safe settings store backed by a JSON file."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else settings_path()
        self._lock = threading.RLock()
        self._data = default_settings()
        self.load()

    # ------------------------------------------------------------------ io
    def load(self) -> None:
        with self._lock:
            data = default_settings()
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, dict):
                for key, value in raw.items():
                    if key in data:
                        data[key] = value
            # Basic type repair so a hand-edited file cannot crash the app.
            # Check bool before int: bool is a subclass of int, so valid
            # booleans must not fall through to the integer branch.
            for key, default in default_settings().items():
                if isinstance(default, bool):
                    if not isinstance(data[key], bool):
                        data[key] = default
                elif isinstance(default, int):
                    if isinstance(data[key], bool) or not isinstance(data[key], (int, float)):
                        data[key] = default
                    else:
                        data[key] = int(data[key])
                elif isinstance(default, list) and not isinstance(data[key], list):
                    data[key] = default
                elif isinstance(default, str) and not isinstance(data[key], str):
                    data[key] = default
            self._data = data

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            payload = json.dumps(self._data, indent=2, ensure_ascii=False) + "\n"
            fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

    # --------------------------------------------------------------- access
    def get(self, key: str):
        with self._lock:
            return copy.deepcopy(self._data[key])

    def set(self, key: str, value, *, save: bool = True) -> None:
        if key not in self._data:
            raise KeyError(key)
        with self._lock:
            if self._data[key] == value:
                return
            self._data[key] = copy.deepcopy(value)
            if save:
                self.save()

    def update(self, values: dict, *, save: bool = True) -> None:
        with self._lock:
            changed = False
            for key, value in values.items():
                if key not in self._data:
                    raise KeyError(key)
                if self._data[key] != value:
                    self._data[key] = copy.deepcopy(value)
                    changed = True
            if changed and save:
                self.save()

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def reset(self) -> None:
        with self._lock:
            self._data = default_settings()
            self.save()

    # -------------------------------------------------------------- history
    def add_history(self, text: str, *, model: str = "", duration: float = 0.0) -> None:
        text = text.strip()
        if not text:
            return
        with self._lock:
            limit = max(1, int(self._data.get("history_limit") or 10))
            history = [h for h in self._data.get("history", []) if isinstance(h, dict)]
            history.insert(
                0,
                {
                    "text": text,
                    "ts": time.time(),
                    "model": model,
                    "duration": round(float(duration), 2),
                },
            )
            self._data["history"] = history[:limit]
            self.save()

    def clear_history(self) -> None:
        with self._lock:
            self._data["history"] = []
            self.save()

    def set_history_limit(self, limit: int) -> None:
        with self._lock:
            limit = max(1, int(limit))
            self._data["history_limit"] = limit
            history = [h for h in self._data.get("history", []) if isinstance(h, dict)]
            self._data["history"] = history[:limit]
            self.save()

    # ----------------------------------------------------- model bookkeeping
    def add_imported_model(self, path: str) -> None:
        with self._lock:
            path = str(Path(path).expanduser().resolve())
            imported = list(self._data.get("imported_models", []))
            if path not in imported:
                imported.append(path)
            hidden = [p for p in self._data.get("hidden_models", []) if p != path]
            self._data["imported_models"] = imported
            self._data["hidden_models"] = hidden
            self.save()

    def add_scan_dir(self, path: str) -> None:
        """Add a folder to scan_dirs if it is not already there."""
        with self._lock:
            path = str(Path(path).expanduser().resolve())
            scan_dirs = [str(p) for p in self._data.get("scan_dirs", []) if str(p).strip()]
            if path not in scan_dirs:
                scan_dirs.append(path)
                self._data["scan_dirs"] = scan_dirs
                self.save()

    def hide_model(self, path: str) -> None:
        with self._lock:
            path = str(Path(path).expanduser().resolve())
            hidden = list(self._data.get("hidden_models", []))
            if path not in hidden:
                hidden.append(path)
            self._data["hidden_models"] = hidden
            self.save()

    def paste_settings(self) -> dict:
        """Only the keys the paste worker needs."""
        with self._lock:
            keys = (
                "paste_method",
                "typing_tool",
                "paste_delay_ms",
                "paste_delay_after_ms",
                "clipboard_handling",
                "auto_submit",
                "auto_submit_key",
                "append_trailing_space",
                "external_script_path",
            )
            return {k: copy.deepcopy(self._data[k]) for k in keys}
