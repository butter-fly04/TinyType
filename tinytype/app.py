"""Qt application shell: controller state machine, tray, single instance."""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import signal
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from . import audio, global_shortcut, models, paste, portal_shortcut
from .config import APP_NAME, MODEL_UNLOAD_SECONDS, VERSION, Settings
from .qt_clipboard import QtClipboard, QtClipboardBridge
from .recognizer import RecognizerEngine, _trim_native_heap
from .single_instance import CommandServer, send_command
from .ui import icons

log = logging.getLogger("tinytype.app")

IDLE = "idle"
RECORDING = "recording"
TRANSCRIBING = "transcribing"

_METHOD_LABELS = {
    "shift_insert": "Shift+Insert",
    "ctrl_v": "Ctrl+V",
    "ctrl_shift_v": "Ctrl+Shift+V",
    "direct": "Direct typing",
    "external_script": "External script",
    "none": "no paste",
}

_SWITCH_SHORTCUTS = (
    ("next_language_shortcut", "next_language", "Next language"),
    ("next_model_shortcut", "next_model", "Next model"),
)

# Actions bound directly through the desktop GlobalShortcuts portal from the
# Shortcut tab's fallback Apply buttons.  These use distinct portal IDs so a
# fallback binding remains distinct from the built-in shortcut.  The portal
# sends press and release edges, so the fallback recording binding follows
# the configured Activation mode.
_FALLBACK_ACTIONS = {
    "toggle": {
        "portal_id": "fallback_toggle",
        "label": "Toggle recording",
        "setting": "transcribe_shortcut",
        "default": "ctrl+alt+space",
    },
    "next_language": {
        "portal_id": "fallback_next_language",
        "label": "Next language",
        "setting": "next_language_shortcut",
        "default": "ctrl+alt+l",
    },
    "next_model": {
        "portal_id": "fallback_next_model",
        "label": "Next model",
        "setting": "next_model_shortcut",
        "default": "ctrl+alt+m",
    },
}
_FALLBACK_PORTAL_ACTIONS = {
    info["portal_id"]: action for action, info in _FALLBACK_ACTIONS.items()
}


def set_process_name(name: str = "tinytype") -> None:
    """Set /proc/self/comm so ``pkill -USR2 -n tinytype`` can find the app.

    A Python process is otherwise named
    ``python3`` and would never match.
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        PR_SET_NAME = 15
        libc.prctl(PR_SET_NAME, ctypes.c_char_p(name.encode("utf-8")[:15]), 0, 0, 0)
    except Exception:  # noqa: BLE001 - best effort only
        pass


class Controller(QObject):
    """Owns recording/transcription state and talks to the UI via signals."""

    state_changed = Signal(str, str)  # state, human status message
    recording_progress = Signal(float, float)  # level 0..1, seconds
    transcript_ready = Signal(str)
    history_changed = Signal()
    models_changed = Signal(list)
    selection_changed = Signal(object)  # selected model dict or None
    notification = Signal(str, str, bool)  # title, message, is_error
    show_window_requested = Signal()
    quit_requested = Signal()
    job_finished = Signal(object)
    shortcut_status_changed = Signal(str, bool)  # message, is_active
    fallback_shortcut_status = Signal(str, str, str)  # action, state, message
    tray_visibility_changed = Signal(bool)
    setting_changed = Signal(str, object)  # setting key, new value

    def __init__(
        self,
        settings: Settings,
        *,
        engine: RecognizerEngine | None = None,
        clipboard=None,
        recorder_factory=None,
        paste_func=None,
        enable_timers: bool = True,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.settings = settings
        self.engine = engine if engine is not None else RecognizerEngine()
        self.clipboard = clipboard
        self.recorder_factory = recorder_factory or audio.Recorder
        self.paste_func = paste_func or paste.paste
        self._enable_timers = enable_timers

        self.state = IDLE
        self.status = "Ready"
        self.last_transcript = ""
        self.models: list[dict] = []
        self.recorder = None
        self.current_job_id = 0
        self._job_counter = 0
        self._cancel_event: threading.Event | None = None
        self._current_audio: Path | None = None
        self._model_last_activity = time.monotonic()

        # Global shortcut state. One X11 listener per active action:
        # "transcribe", "next_language" and "next_model"; on Wayland the
        # XDG Desktop Portal listener handles all bindings in one session.
        self._shortcut_queue: queue.Queue[tuple[str, bool, float]] = queue.Queue()
        self._shortcut_listeners: dict[str, global_shortcut.X11ShortcutListener] = {}
        self._portal_listener: portal_shortcut.PortalShortcutListener | None = None
        self._portal_control_queue: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self._portal_generation = 0
        self._portal_bindings: dict[str, str] = {}
        self._portal_active = False
        self._portal_display = ""
        self._fallback_portal_listeners: dict[str, portal_shortcut.PortalShortcutListener] = {}
        self._fallback_portal_queue: queue.Queue[tuple[str, int, str, object]] = queue.Queue()
        self._fallback_portal_generations: dict[str, int] = {}
        self._shortcuts_enabled = False
        self._shortcut_suspended = False
        self._shortcut_key_down = False
        self._shortcut_locked = False
        self._shortcut_pressed_at = 0.0
        self.shortcut_status = ""
        self.shortcut_active = False

        self.command_queue: queue.Queue[list[str]] = queue.Queue()

        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self.recording_tick)

        # Poll the idle model-unload timeout every 10 seconds, like an idle
        # watcher; skipped while recording or transcribing.
        self._unload_timer = QTimer(self)
        self._unload_timer.setInterval(10_000)
        self._unload_timer.timeout.connect(self._check_idle_unload)
        if self._enable_timers:
            self._unload_timer.start()

        self.job_finished.connect(self._on_job_finished)
        self.refresh_models()
        if self.selected_model() is None:
            self.status = "Ready — select a model in the Model tab"

    # ---------------------------------------------------------------- models
    def refresh_models(self) -> list[dict]:
        self.models = models.load_models(
            self.settings.get("scan_dirs"),
            self.settings.get("imported_models"),
            self.settings.get("hidden_models"),
        )
        self.models_changed.emit(list(self.models))
        self.selection_changed.emit(self.selected_model())
        return self.models

    def selected_model(self) -> dict | None:
        path = self.settings.get("model_path")
        if not path:
            return None
        target = str(Path(path).expanduser().resolve())
        for model in self.models:
            if model["path"] == target:
                return model
        info = models.detect_model(path)
        return info

    def select_model(self, path: str | None) -> None:
        path = str(Path(path).expanduser().resolve()) if path else ""
        self.settings.set("model_path", path)
        self.selection_changed.emit(self.selected_model())

    def import_model(self, path: str) -> list[dict]:
        p = Path(path).expanduser()
        if not p.exists():
            raise ValueError(f"Path does not exist: {path}")
        found = models.iter_models_in(p)
        if not found:
            raise ValueError(f"No supported model found at {path}")
        self.settings.add_imported_model(str(p))
        self.refresh_models()
        if len(found) == 1:
            self.select_model(found[0]["path"])
        return found

    def hide_model(self, path: str) -> None:
        target = str(Path(path).expanduser().resolve())
        self.settings.hide_model(target)
        if self.settings.get("model_path") == target:
            self.settings.set("model_path", "")
        self.refresh_models()

    def add_scan_dir(self, path: str) -> None:
        self.settings.add_scan_dir(path)
        self.refresh_models()

    def _unload_timeout_seconds(self) -> int | None:
        value = str(self.settings.get("model_unload_timeout") or "never")
        if value not in MODEL_UNLOAD_SECONDS:
            value = "never"
        return MODEL_UNLOAD_SECONDS[value]

    def _auto_unload_model(self, reason: str) -> bool:
        loaded = getattr(self.engine, "loaded_model", None)
        if not loaded:
            return False
        try:
            self.engine.unload()
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not unload model: %s", exc)
            return False
        log.info("Model unloaded (%s): %s", reason, loaded)
        return True

    def check_idle_unload(self, now: float | None = None) -> bool:
        """Unload the model when the configured idle timeout has passed."""
        if self.state != IDLE:
            self._model_last_activity = time.monotonic() if now is None else float(now)
            return False
        timeout = self._unload_timeout_seconds()
        if timeout is None:
            return False
        if timeout <= 0:
            unloaded = self._auto_unload_model("timeout is Immediately")
            if unloaded:
                self.state_changed.emit(self.state, self.status)
            return unloaded
        if not getattr(self.engine, "loaded_model", None):
            return False
        now = time.monotonic() if now is None else float(now)
        if now - self._model_last_activity < timeout:
            return False
        unloaded = self._auto_unload_model(f"idle for {timeout} seconds")
        if unloaded:
            self.state_changed.emit(self.state, self.status)
        return unloaded

    def _check_idle_unload(self) -> None:
        self.check_idle_unload()

    def unload_model(self) -> bool:
        """Unload the cached model on request (for example from the tray)."""
        if self.state != IDLE:
            return False
        loaded = getattr(self.engine, "loaded_model", None)
        if not loaded:
            return False
        if not self._auto_unload_model("manually"):
            return False
        self._set_idle(f"Unloaded model: {loaded}")
        return True

    def latest_transcript(self) -> str:
        """Latest transcript text, for the tray's Copy Last Transcript action."""
        if self.last_transcript:
            return self.last_transcript
        for entry in self.settings.get("history") or []:
            if isinstance(entry, dict):
                text = str(entry.get("text") or "").strip()
                if text:
                    return text
        return ""

    def set_setting(self, key: str, value) -> None:
        before = self.settings.get(key)
        self.settings.set(key, value)
        self.setting_changed.emit(key, value)
        if key == "model_path":
            self.selection_changed.emit(self.selected_model())
        elif (
            key in ("transcribe_shortcut", "next_language_shortcut", "next_model_shortcut")
            and self._shortcuts_enabled
            and not self._shortcut_suspended
        ):
            if before != value:
                self.apply_global_shortcut()
        elif key in ("shortcut_activation", "hold_threshold_ms") and self._shortcuts_enabled:
            if self._portal_active:
                mode = self._shortcut_activation()
                self._set_shortcut_status(
                    f"Global shortcut active via Wayland portal: {self._portal_display} "
                    f"({self._shortcut_mode_label(mode)})",
                    True,
                )
            else:
                listener = self._shortcut_listener
                if listener is not None and listener.running:
                    mode = self._shortcut_activation()
                    self._set_shortcut_status(
                        f"Global shortcut active: {listener.parsed.canonical} "
                        f"({self._shortcut_mode_label(mode)})",
                        True,
                    )
        elif key == "show_tray":
            self.tray_visibility_changed.emit(bool(value))

    # ------------------------------------------------------------- shortcuts
    def start_global_shortcuts(self) -> None:
        """Start the built-in X11/XWayland global shortcut listener.

        Called by the GUI (and not by headless tests) so Ctrl+Space works
        without adding a custom shortcut in desktop settings.
        """
        self._shortcuts_enabled = True
        self.apply_global_shortcut()

    def suspend_global_shortcuts(self) -> None:
        """Release the global grabs while the UI captures a new key binding."""
        self._shortcut_suspended = True
        self._stop_shortcut_listeners()
        if self._shortcuts_enabled:
            self._set_shortcut_status(
                "Global shortcut paused while capturing a new shortcut", False
            )

    def resume_global_shortcuts(self) -> None:
        """Restore the global grabs after shortcut capture finishes or cancels."""
        if not self._shortcut_suspended:
            return
        self._shortcut_suspended = False
        if self._shortcuts_enabled:
            self.apply_global_shortcut()

    @property
    def _shortcut_listener(self) -> global_shortcut.X11ShortcutListener | None:
        """The primary transcription listener (kept for compatibility)."""
        return self._shortcut_listeners.get("transcribe")

    @_shortcut_listener.setter
    def _shortcut_listener(self, listener: global_shortcut.X11ShortcutListener | None) -> None:
        if listener is None:
            self._shortcut_listeners.pop("transcribe", None)
        else:
            self._shortcut_listeners["transcribe"] = listener

    def _start_shortcut_listener(
        self, action: str, binding: str
    ) -> global_shortcut.X11ShortcutListener:
        def callback(pressed: bool, at: float, action: str = action) -> None:
            self._on_global_shortcut_event(action, pressed, at)

        listener = global_shortcut.X11ShortcutListener(binding, callback)
        listener.start()
        self._shortcut_listeners[action] = listener
        return listener

    def _shortcut_bindings(self) -> dict[str, str]:
        bindings: dict[str, str] = {}
        primary = str(self.settings.get("transcribe_shortcut") or "").strip()
        if primary:
            bindings["transcribe"] = primary
        for setting_key, action, _label in _SWITCH_SHORTCUTS:
            binding = str(self.settings.get(setting_key) or "").strip()
            if binding:
                bindings[action] = binding
        return bindings

    def _prefer_portal_shortcuts(self) -> bool:
        """Use XDG Desktop Portal on GNOME Wayland (where XWayland grabs fail).

        KDE Wayland's XWayland XGrabKey path works today and needs no portal
        prompt, so keep that default.  ``TINYTYPE_SHORTCUT_BACKEND=portal``
        can force the portal for testing or other compositors.
        """
        override = os.environ.get("TINYTYPE_SHORTCUT_BACKEND", "").strip().lower()
        if override == "portal":
            return True
        if override == "x11":
            return False
        return paste.is_gnome_wayland()

    def _start_x11_shortcuts(
        self,
        bindings: dict[str, str],
        *,
        portal_error: str = "",
    ) -> None:
        primary_error = ""
        primary_listener = None
        for action, binding in bindings.items():
            try:
                listener = self._start_shortcut_listener(action, binding)
            except Exception as exc:  # noqa: BLE001
                if action == "transcribe":
                    primary_error = str(exc)
                    log.warning("Global shortcut unavailable: %s", exc)
                else:
                    label = dict(
                        (a, l) for _k, a, l in _SWITCH_SHORTCUTS
                    ).get(action, action)
                    log.warning("%s shortcut unavailable: %s", label, exc)
                    self.notification.emit(
                        "TinyType", f"{label} shortcut unavailable: {exc}", True
                    )
            else:
                if action == "transcribe":
                    primary_listener = listener
                log.info(
                    "%s shortcut active: %s",
                    "Global" if action == "transcribe" else action,
                    listener.parsed.canonical,
                )

        if primary_listener is not None:
            mode = self._shortcut_activation()
            suffix = " — X11 fallback" if portal_error else ""
            if portal_error:
                log.warning(
                    "Wayland portal shortcuts unavailable (%s); using X11 fallback",
                    portal_error,
                )
            self._set_shortcut_status(
                f"Global shortcut active: {primary_listener.parsed.canonical} "
                f"({self._shortcut_mode_label(mode)}){suffix}",
                True,
            )
            return

        if "transcribe" in bindings:
            message = f"Global shortcut unavailable: {primary_error}"
            if portal_error:
                message = (
                    f"Global shortcut unavailable: {primary_error} "
                    f"(Wayland portal: {portal_error})"
                )
            self._set_shortcut_status(message, False)
            self.notification.emit("TinyType", message, True)
            return

        # No primary binding; optional shortcuts alone don't activate a
        # recording shortcut.
        self._set_shortcut_status("Global shortcut disabled (no binding)", False)

    def _start_portal_shortcuts(self, bindings: dict[str, str]) -> None:
        self._portal_generation += 1
        generation = self._portal_generation

        def on_event(action: str, pressed: bool, at: float) -> None:
            self._on_global_shortcut_event(action, pressed, at)

        def on_control(kind: str, payload: object) -> None:
            self._portal_control_queue.put(
                (generation, str(kind), payload)
            )

        self._portal_bindings = dict(bindings)
        self._portal_active = False
        self._portal_display = ""
        try:
            listener = portal_shortcut.PortalShortcutListener(
                bindings, on_event, on_control
            )
            self._portal_listener = listener
            listener.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not start Wayland portal shortcuts: %s", exc)
            self._portal_listener = None
            self._portal_generation += 1
            self._start_x11_shortcuts(
                bindings, portal_error=str(exc) or exc.__class__.__name__
            )
            return
        self._set_shortcut_status(
            "Connecting to Wayland desktop portal…", False
        )

    def _handle_portal_ready(self, bound: object) -> None:
        primary_binding = self._portal_bindings.get("transcribe", "")
        display = ""
        if isinstance(bound, dict):
            display = str(bound.get("transcribe") or "").strip()
        if not display and primary_binding:
            try:
                display = x11.parse_shortcut(primary_binding).canonical
            except Exception:  # noqa: BLE001
                display = primary_binding
        self._portal_active = bool(primary_binding)
        self._portal_display = display or "enabled"
        if primary_binding:
            mode = self._shortcut_activation()
            self._set_shortcut_status(
                f"Global shortcut active via Wayland portal: {self._portal_display} "
                f"({self._shortcut_mode_label(mode)})",
                True,
            )
            log.info(
                "Global shortcut active via Wayland portal: %s (%s)",
                self._portal_display,
                mode,
            )
        else:
            self._set_shortcut_status("Global shortcut disabled (no binding)", False)

    def _handle_portal_failure(self, message: str) -> None:
        bindings = dict(self._portal_bindings)
        self._portal_bindings = {}
        self._stop_portal_listener()
        self._start_x11_shortcuts(bindings, portal_error=message)

    @staticmethod
    def _shortcut_mode_label(mode: str) -> str:
        return {
            "push_to_talk": "hold to record, release to stop",
            "hold_or_toggle": "hold to record or tap to toggle",
            "toggle": "press to start/stop",
        }.get(mode, mode)

    def _set_shortcut_status(self, message: str, active: bool) -> None:
        self.shortcut_status = message
        self.shortcut_active = active
        self.shortcut_status_changed.emit(message, active)

    def _stop_portal_listener(self) -> None:
        self._portal_generation += 1
        self._portal_active = False
        self._portal_display = ""
        listener, self._portal_listener = self._portal_listener, None
        if listener is not None:
            try:
                listener.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("Error stopping Wayland portal listener: %s", exc)

    def _stop_shortcut_listeners(self) -> None:
        listeners, self._shortcut_listeners = self._shortcut_listeners, {}
        for action, listener in listeners.items():
            try:
                listener.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("Error stopping %s shortcut listener: %s", action, exc)
        self._stop_portal_listener()

    def apply_global_shortcut(self) -> None:
        self._stop_shortcut_listeners()
        if not self._shortcuts_enabled or self._shortcut_suspended:
            return
        bindings = self._shortcut_bindings()
        if not bindings:
            self._set_shortcut_status("Global shortcut disabled (no binding)", False)
            return
        if self._prefer_portal_shortcuts():
            self._start_portal_shortcuts(bindings)
        else:
            self._start_x11_shortcuts(bindings)

    def _next_fallback_generation(self, action: str) -> int:
        generation = self._fallback_portal_generations.get(action, 0) + 1
        self._fallback_portal_generations[action] = generation
        return generation

    def _stop_fallback_portal_listener(self, action: str) -> None:
        self._next_fallback_generation(action)
        listener = self._fallback_portal_listeners.pop(action, None)
        if listener is not None:
            try:
                listener.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "Error stopping fallback portal listener for %s: %s", action, exc
                )

    def _stop_fallback_portal_listeners(self) -> None:
        for action in list(self._fallback_portal_listeners):
            self._stop_fallback_portal_listener(action)

    def apply_fallback_shortcut(self, action: str) -> None:
        """Bind a fallback command directly through the desktop portal.

        The desktop shows its normal shortcut dialog (the same GlobalShortcuts
        prompt used for the built-in shortcut on GNOME), so users do not have
        to edit desktop settings manually.  The session stays alive until the
        app exits or the user applies the same row again.
        """
        info = _FALLBACK_ACTIONS.get(action)
        if info is None:
            return
        label = str(info["label"])
        portal_action = str(info["portal_id"])
        binding = str(self.settings.get(info["setting"]) or "").strip()
        if not binding:
            binding = str(info["default"])

        self._stop_fallback_portal_listener(action)
        generation = self._next_fallback_generation(action)

        def on_event(action_id: str, pressed: bool, at: float) -> None:
            self._on_global_shortcut_event(action_id, pressed, at)

        def on_control(kind: str, payload: object) -> None:
            self._fallback_portal_queue.put(
                (action, generation, str(kind), payload)
            )

        try:
            listener = portal_shortcut.PortalShortcutListener(
                {portal_action: binding}, on_event, on_control
            )
            self._fallback_portal_listeners[action] = listener
            listener.start()
        except Exception as exc:  # noqa: BLE001
            self._fallback_portal_listeners.pop(action, None)
            message = f"Could not add {label} shortcut: {exc}"
            log.warning("Could not bind fallback shortcut via portal: %s", exc)
            self.fallback_shortcut_status.emit(action, "failed", message)
            return
        self.fallback_shortcut_status.emit(
            action,
            "waiting",
            f"Opening the desktop shortcut dialog for {label}…",
        )

    def _on_global_shortcut_event(self, action: str, pressed: bool, at: float) -> None:
        # Runs on the listener thread; the Qt thread drains this queue.
        self._shortcut_queue.put((str(action), bool(pressed), float(at)))

    def process_shortcut_events(self, limit: int = 32) -> None:
        for _ in range(limit):
            try:
                generation, kind, payload = self._portal_control_queue.get_nowait()
            except queue.Empty:
                break
            if generation != self._portal_generation:
                continue
            if kind == "waiting":
                self._set_shortcut_status(str(payload), False)
            elif kind == "ready":
                self._handle_portal_ready(payload)
            elif kind == "failed":
                self._handle_portal_failure(str(payload))
        for _ in range(limit):
            try:
                action, generation, kind, payload = (
                    self._fallback_portal_queue.get_nowait()
                )
            except queue.Empty:
                break
            if generation != self._fallback_portal_generations.get(action, 0):
                continue
            info = _FALLBACK_ACTIONS.get(action)
            if info is None:
                continue
            label = str(info["label"])
            if kind == "waiting":
                self.fallback_shortcut_status.emit(
                    action,
                    "waiting",
                    f"Waiting for the desktop shortcut dialog to confirm {label}…",
                )
            elif kind == "ready":
                display = ""
                if isinstance(payload, dict):
                    display = str(payload.get(info["portal_id"]) or "").strip()
                suffix = f": {display}" if display else ""
                self.fallback_shortcut_status.emit(
                    action,
                    "ready",
                    f"{label} shortcut added via desktop portal{suffix}",
                )
            elif kind == "failed":
                self._stop_fallback_portal_listener(action)
                message = (
                    f"Could not add {label} shortcut: {payload}. "
                    "Use Copy to add it manually."
                )
                log.warning("Fallback shortcut %s failed: %s", action, payload)
                self.fallback_shortcut_status.emit(action, "failed", message)
        for _ in range(limit):
            try:
                action, pressed, at = self._shortcut_queue.get_nowait()
            except queue.Empty:
                break
            if action == "transcribe":
                self.handle_shortcut_event(pressed, at)
            elif action in _FALLBACK_PORTAL_ACTIONS:
                fallback = _FALLBACK_PORTAL_ACTIONS[action]
                if fallback == "toggle":
                    # The portal reports Activated/Deactivated as press/release
                    # edges, so the fallback recording binding follows the
                    # same activation mode as the built-in shortcut.
                    self.handle_shortcut_event(pressed, at)
                elif pressed:
                    self._handle_switch_shortcut(fallback)
            elif pressed:
                self._handle_switch_shortcut(action)

    def _shortcut_activation(self) -> str:
        mode = str(self.settings.get("shortcut_activation") or "push_to_talk")
        if mode not in ("push_to_talk", "hold_or_toggle", "toggle"):
            mode = "push_to_talk"
        return mode

    def _reset_shortcut_hold(self) -> None:
        self._shortcut_key_down = False
        self._shortcut_locked = False
        self._shortcut_pressed_at = 0.0

    def handle_shortcut_event(self, pressed: bool, at: float | None = None) -> None:
        """Apply shortcut activation modes to a press/release edge.

        * push_to_talk: press starts recording, release stops.
        * toggle: press starts/stops, releases ignored.
        * hold_or_toggle: a release at/after hold_threshold_ms stops;
          an earlier release (a tap) locks recording on until the next press.
        """
        at = time.monotonic() if at is None else float(at)
        mode = self._shortcut_activation()

        if pressed:
            if self.state == IDLE:
                if not self.start_recording():
                    return
                self._shortcut_key_down = True
                self._shortcut_pressed_at = at
                self._shortcut_locked = mode == "toggle"
                self.status = {
                    "push_to_talk": "Recording… release the shortcut to stop",
                    "toggle": "Recording… press the shortcut again to stop",
                    "hold_or_toggle": "Recording… release to stop, or tap to keep recording",
                }[mode]
                self.state_changed.emit(RECORDING, self.status)
            elif self.state == RECORDING:
                if self._shortcut_locked or mode == "toggle":
                    self._reset_shortcut_hold()
                    self.stop_recording()
                # Otherwise the key is still held: repeated presses are noise.
            else:
                log.debug("Shortcut press ignored while %s", self.state)
            return

        # Release
        if self.state != RECORDING or not self._shortcut_key_down:
            return
        if mode == "toggle" or self._shortcut_locked:
            self._shortcut_key_down = False
            return
        if mode == "push_to_talk":
            self._reset_shortcut_hold()
            self.stop_recording()
            return
        # hold_or_toggle
        held = at - self._shortcut_pressed_at if self._shortcut_pressed_at else 0.0
        threshold = max(0, int(self.settings.get("hold_threshold_ms") or 300)) / 1000.0
        self._shortcut_key_down = False
        if held >= threshold:
            self._reset_shortcut_hold()
            self.stop_recording()
        else:
            self._shortcut_locked = True
            self._shortcut_pressed_at = 0.0
            self.status = "Recording… press the shortcut again to stop"
            self.state_changed.emit(RECORDING, self.status)

    # ------------------------------------------------------- model / language switching
    def _handle_switch_shortcut(self, action: str) -> None:
        if action == "next_language":
            self.next_language()
        elif action == "next_model":
            self.next_model()

    def _can_switch(self, what: str) -> bool:
        if self.state == IDLE:
            return True
        message = f"Finish recording or transcription before switching {what}."
        self.notification.emit("TinyType", message, True)
        return False

    def _normalize_language_for_model(self, model: dict) -> None:
        """Reset a language the new model does not support (matching the UI)."""
        if model.get("kind") not in ("tinyasr", "whisper"):
            return
        current = str(self.settings.get("language") or "")
        if not current:
            return
        try:
            langs = models.supported_languages(model)
        except Exception:  # noqa: BLE001 - metadata is best effort
            langs = ()
        if not langs or current not in langs:
            self.set_setting("language", "")

    def next_language(self) -> str | None:
        """Cycle Auto -> supported languages for the selected model."""
        if not self._can_switch("languages"):
            return None
        model = self.selected_model()
        if model is None:
            message = "No model selected. Open the Model tab to choose one first."
            self.notification.emit("TinyType", message, True)
            return None
        if model.get("kind") not in ("tinyasr", "whisper"):
            message = "The current model has no language setting."
            self.notification.emit("TinyType", message, True)
            return None
        try:
            langs = models.supported_languages(model)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not list model languages: %s", exc)
            langs = None
        if not langs:
            message = "Language list is unavailable for the current model."
            self.notification.emit("TinyType", message, True)
            return None
        options = ("", *(str(code) for code in langs))
        current = str(self.settings.get("language") or "")
        if current not in options:
            current = ""
        selected = options[(options.index(current) + 1) % len(options)]
        self.set_setting("language", selected)
        self.notification.emit("TinyType", f"Language: {selected or 'Auto'}", False)
        log.info("Language switched to %s", selected or "auto")
        return selected

    def next_model(self) -> str | None:
        """Cycle through the locally discovered models."""
        if not self._can_switch("models"):
            return None
        candidates = [model for model in self.models if model.get("path")]
        if not candidates:
            message = "No models found. Open the Model tab to add or download one."
            self.notification.emit("TinyType", message, True)
            return None
        if len(candidates) == 1:
            name = candidates[0].get("display_name") or candidates[0].get("name") or "model"
            self.notification.emit("TinyType", f"Only one model available: {name}", False)
            return None
        selected = self.selected_model()
        selected_path = str(selected.get("path") or "") if selected else ""
        paths = [str(model.get("path") or "") for model in candidates]
        if selected_path in paths:
            index = (paths.index(selected_path) + 1) % len(candidates)
        else:
            index = 0
        target = candidates[index]
        self._normalize_language_for_model(target)
        self.select_model(target["path"])
        name = target.get("display_name") or target.get("name") or "model"
        self.notification.emit("TinyType", f"Model: {name}", False)
        log.info("Model switched to %s", target["path"])
        return str(target["path"])

    # ------------------------------------------------------------ state flow
    def toggle(self) -> None:
        if self.state == IDLE:
            self.start_recording()
        elif self.state == RECORDING:
            self.stop_recording()
        else:
            log.info("Toggle ignored while %s", self.state)

    def start_recording(self) -> bool:
        if self.state != IDLE:
            return False
        if self.selected_model() is None:
            msg = "No model selected. Open the Model tab to choose, import or download one."
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return False
        try:
            recorder = self.recorder_factory()
            recorder.start()
        except Exception as exc:  # noqa: BLE001
            msg = f"Could not start recording: {exc}"
            log.warning(msg)
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return False
        self.recorder = recorder
        self.state = RECORDING
        log.info("Recording started")
        if self._enable_timers:
            self._timer.start()
        self.status = "Recording… press the shortcut again to stop"
        self.state_changed.emit(RECORDING, self.status)
        self.recording_progress.emit(0.0, 0.0)
        return True

    def stop_recording(self) -> None:
        if self.state != RECORDING:
            return
        self._reset_shortcut_hold()
        self._timer.stop()
        recorder, self.recorder = self.recorder, None
        if recorder is None:
            self._set_idle("Cancelled")
            return
        pcm, err = recorder.stop()
        if err and not pcm:
            msg = f"Recording failed: {err}"
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return
        if len(pcm) < audio.MIN_SPEECH_BYTES:
            self._set_idle("Recording too short — nothing transcribed")
            return
        if err:
            log.warning("arecord reported: %s", err)

        model = self.selected_model()
        if model is None:
            msg = "No model selected. Open the Model tab to choose, import or download one."
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return
        try:
            wav_path = self._new_recording_path()
            audio.write_wav(wav_path, pcm)
        except Exception as exc:  # noqa: BLE001
            msg = f"Could not save recording: {exc}"
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return

        self._job_counter += 1
        job_id = self._job_counter
        self.current_job_id = job_id
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self._current_audio = wav_path
        self.state = TRANSCRIBING
        self.status = "Transcribing…"
        duration = audio.pcm_duration(pcm)
        log.info("Recording stopped (%.1f s); transcribing with %s", duration, model.get("display_name") or model.get("name"))
        self.state_changed.emit(TRANSCRIBING, self.status)

        worker = threading.Thread(
            target=self._run_job,
            args=(job_id, model, wav_path, duration, cancel_event),
            name="tinytype-transcribe",
            daemon=True,
        )
        worker.start()

    @staticmethod
    def _new_recording_path() -> Path:
        directory = audio.recordings_dir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory / f"tinytype-{time.time_ns()}.wav"

    def _run_job(
        self,
        job_id: int,
        model: dict,
        wav_path: Path,
        duration: float,
        cancel_event: threading.Event,
    ) -> None:
        result: dict = {"job_id": job_id, "audio_path": str(wav_path), "model": model}
        try:
            language = str(self.settings.get("language") or "")
            greedy = bool(self.settings.get("greedy"))
            threads = max(1, int(self.settings.get("threads") or 4))

            def on_status(message: str) -> None:
                if not cancel_event.is_set():
                    text = message if message.endswith("…") else f"{message}…"
                    self.status = text
                    self.state_changed.emit(TRANSCRIBING, text)

            text = self.engine.transcribe(
                model,
                wav_path,
                language=language,
                greedy=greedy,
                threads=threads,
                on_status=on_status,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Transcription failed: %s", exc)
            result["error"] = str(exc)
            self.job_finished.emit(result)
            return

        if cancel_event.is_set():
            result["cancelled"] = True
            self.job_finished.emit(result)
            return

        text = (text or "").strip()
        result["text"] = text
        if not text:
            result["note"] = "No speech detected"
            self.job_finished.emit(result)
            return

        self.settings.add_history(
            text,
            model=model.get("display_name") or model.get("name", ""),
            duration=duration,
        )
        self.history_changed.emit()

        paste_settings = self.settings.paste_settings()
        try:
            pr = self.paste_func(text, paste_settings, self.clipboard)
            result["paste"] = {
                "status": pr.status,
                "method": pr.method,
                "tool": pr.tool,
                "error": pr.error,
                "warning": pr.warning,
            }
        except Exception as exc:  # noqa: BLE001
            result["paste"] = {
                "status": "failed",
                "method": paste_settings.get("paste_method"),
                "error": str(exc),
            }
        self.job_finished.emit(result)

    def _on_job_finished(self, result: dict) -> None:
        audio_path = result.get("audio_path")
        if audio_path and not self.settings.get("keep_recordings"):
            try:
                Path(audio_path).unlink(missing_ok=True)
            except OSError:
                pass
        self._current_audio = None
        if result.get("job_id") != self.current_job_id:
            return
        self._cancel_event = None

        if result.get("cancelled"):
            self._set_idle("Cancelled")
            return
        if result.get("error"):
            msg = f"Transcription failed: {result['error']}"
            log.warning(msg)
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return
        text = result.get("text") or ""
        if not text:
            self._set_idle(result.get("note") or "No speech detected")
            return

        self.last_transcript = text
        self.transcript_ready.emit(text)
        paste_info = result.get("paste") or {}
        pstatus = paste_info.get("status")
        method_label = _METHOD_LABELS.get(paste_info.get("method") or "", paste_info.get("method") or "")
        if pstatus == "pasted":
            tool = paste_info.get("tool")
            status = f"Pasted ({method_label} via {tool})" if tool else f"Pasted ({method_label})"
            if paste_info.get("warning"):
                status += f" — {paste_info['warning']}"
            self._set_idle(status)
        elif pstatus == "skipped":
            self._set_idle("Transcribed — paste skipped")
        elif pstatus == "failed":
            msg = f"Transcribed, but paste failed: {paste_info.get('error')}"
            log.warning(msg)
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
        else:
            self._set_idle("Transcribed")

    def cancel(self) -> None:
        if self.state == RECORDING:
            log.info("Recording cancelled")
            self._timer.stop()
            recorder, self.recorder = self.recorder, None
            if recorder is not None:
                try:
                    recorder.stop()
                except Exception as exc:  # noqa: BLE001
                    log.warning("Error stopping recorder during cancel: %s", exc)
            self._set_idle("Cancelled")
        elif self.state == TRANSCRIBING:
            if self._cancel_event is not None:
                log.info("Transcription cancel requested")
                self._cancel_event.set()
                self.status = "Cancelling…"
                self.state_changed.emit(TRANSCRIBING, self.status)
        else:
            log.debug("Cancel ignored while idle")

    def _set_idle(self, status: str) -> None:
        self._timer.stop()
        self._reset_shortcut_hold()
        self.state = IDLE
        self.status = status
        self._model_last_activity = time.monotonic()
        # "Immediately" unloads right after each completed interaction, while
        # keeping the transcription/paste status message intact.
        if self._unload_timeout_seconds() == 0:
            self._auto_unload_model("timeout is Immediately")
        self.state_changed.emit(IDLE, status)

    def recording_tick(self) -> None:
        if self.state != RECORDING or self.recorder is None:
            return
        error = self.recorder.check_exited()
        if error:
            recorder, self.recorder = self.recorder, None
            try:
                recorder.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("Error cleaning up failed recorder: %s", exc)
            msg = f"Recording failed: {error}"
            log.warning(msg)
            self._set_idle(msg)
            self.notification.emit("TinyType", msg, True)
            return
        duration = self.recorder.duration
        self.recording_progress.emit(self.recorder.level, duration)
        if duration >= audio.MAX_RECORDING_SECONDS:
            log.info("Recording hit %.0f s limit; stopping", audio.MAX_RECORDING_SECONDS)
            self.stop_recording()

    # --------------------------------------------------------------- commands
    def handle_command(self, argv: list[str]) -> None:
        for arg in argv:
            if arg == "--toggle-transcription":
                self.toggle()
            elif arg == "--cancel":
                self.cancel()
            elif arg == "--next-language":
                self.next_language()
            elif arg == "--next-model":
                self.next_model()
            elif arg == "--show":
                self.show_window_requested.emit()
            elif arg == "--quit":
                self.quit_requested.emit()

    def shutdown(self) -> None:
        self._shortcuts_enabled = False
        self._shortcut_suspended = False
        self._stop_shortcut_listeners()
        self._stop_fallback_portal_listeners()
        self._timer.stop()
        self._unload_timer.stop()
        if self.recorder is not None:
            try:
                self.recorder.stop()
            except Exception:  # noqa: BLE001
                pass
            self.recorder = None
        if self._cancel_event is not None:
            self._cancel_event.set()


# --------------------------------------------------------------------------
# GUI entry point
# --------------------------------------------------------------------------


def _make_clipboard() -> tuple[object, QtClipboardBridge | None]:
    if paste.is_wayland():
        return paste.WaylandClipboard(), None
    bridge = QtClipboardBridge()
    return QtClipboard(bridge), bridge


def _configure_platform_theme() -> None:
    """Let Qt's native file dialogs use xdg-desktop-portal when available.

    Qt's bundled ``xdgdesktopportal`` platform theme plugin routes
    ``QFileDialog`` to the portal's native file chooser (KDE/GNOME).  Respect an
    explicit user/platform override if one is already set.
    """
    if not os.environ.get("QT_QPA_PLATFORMTHEME"):
        os.environ["QT_QPA_PLATFORMTHEME"] = "xdgdesktopportal"


class WindowManager:
    """Own the main window only while it is visible.

    Closing to the background/tray destroys the whole widget tree; showing the
    app again builds a fresh window from the resident controller and settings.
    Starting minimized never imports or constructs the main window at all.
    ``background_enabled`` is independent of whether a tray host actually
    exists, so GNOME (which has no tray) still keeps running after the window
    is closed.
    """

    def __init__(
        self,
        controller: Controller,
        *,
        tray_available: bool = False,
        icon: QIcon,
        background_enabled: bool | None = None,
    ):
        self._controller = controller
        self._tray_available = bool(tray_available)
        self._background_enabled = (
            self._tray_available
            if background_enabled is None
            else bool(background_enabled)
        )
        self._icon = icon
        self._window = None

    @property
    def window(self):
        return self._window

    def _ensure_window(self):
        if self._window is None:
            from .ui.main_window import MainWindow

            self._controller.refresh_models()
            window = MainWindow(
                self._controller,
                tray_available=self._tray_available,
                background_enabled=self._background_enabled,
            )
            window.setWindowIcon(self._icon)
            window.hide_to_tray.connect(self._on_hide_to_tray)
            self._window = window
            # Merge downloaded-catalog information from Hugging Face when the
            # window is first opened; the table already shows the built-in list.
            window.model_tab.refresh_catalog()
        return self._window

    def show_and_raise(self) -> None:
        self._ensure_window().show_and_raise()

    def set_icon(self, icon: QIcon) -> None:
        self._icon = icon
        if self._window is not None:
            self._window.setWindowIcon(icon)

    def _on_hide_to_tray(self, window) -> None:
        if window is not self._window:
            return
        # Let closeEvent/signal delivery return before deleting this window.
        QTimer.singleShot(0, lambda w=window: self._destroy_hidden(w))

    def _destroy_hidden(self, window) -> None:
        if window is not self._window or window.isVisible():
            return
        self._window = None
        try:
            window.shutdown()
        finally:
            window.deleteLater()
            QTimer.singleShot(0, self._reclaim_memory)

    @staticmethod
    def _reclaim_memory() -> None:
        import gc

        gc.collect()
        _trim_native_heap()

    def shutdown(self) -> None:
        window, self._window = self._window, None
        if window is None:
            return
        try:
            window.shutdown()
        finally:
            window.hide()
            window.deleteLater()


def start_minimized_requested(args, settings: Settings) -> bool:
    return bool(
        getattr(args, "start_minimized", False)
        or getattr(args, "start_hidden", False)
        or settings.get("start_minimized")
        or settings.get("start_hidden")
    )


def should_start_minimized(args, settings: Settings) -> bool:
    """Start minimized only when background residency is enabled."""
    return start_minimized_requested(args, settings) and background_mode_enabled(
        args, settings
    )


def background_mode_enabled(args, settings: Settings) -> bool:
    """Whether closing the window should keep TinyType running in background.

    This deliberately does not depend on a system tray host: GNOME has no tray
    by default, but keeping the app alive for the global shortcut and the
    single-instance ``--show`` command is still useful.  ``--no-tray`` explicitly
    disables background residency; turning off "Show the system tray icon"
    keeps the previous behaviour of quitting on close.
    """
    return not getattr(args, "no_tray", False) and bool(settings.get("show_tray"))


def run_gui(args) -> int:
    set_process_name("tinytype")
    _configure_platform_theme()
    qapp = QApplication.instance()
    if qapp is None:
        qapp = QApplication(sys.argv[:1])
    qapp.setApplicationName(APP_NAME)
    qapp.setApplicationDisplayName("TinyType")
    qapp.setOrganizationName("TinyType")
    qapp.setDesktopFileName("tinytype")
    app_icon = icons.app_icon()
    qapp.setWindowIcon(app_icon)

    settings = Settings()
    clipboard, bridge = _make_clipboard()
    controller = Controller(settings=settings, clipboard=clipboard)

    background_enabled = background_mode_enabled(args, settings)
    tray_ok = background_enabled and QSystemTrayIcon.isSystemTrayAvailable()
    window = WindowManager(
        controller,
        tray_available=tray_ok,
        background_enabled=background_enabled,
        icon=app_icon,
    )

    # --- single instance --------------------------------------------------
    server = CommandServer(controller.command_queue.put)
    if not server.start():
        forward: list[str] = []
        if getattr(args, "toggle_transcription", False):
            forward.append("--toggle-transcription")
        if getattr(args, "cancel", False):
            forward.append("--cancel")
        if getattr(args, "next_language", False):
            forward.append("--next-language")
        if getattr(args, "next_model", False):
            forward.append("--next-model")
        if not forward:
            forward = ["--show"]
        send_command(forward)
        if bridge is not None:
            bridge.stop()
        return 0

    # --- signal handling --------------------------------------------------
    def _usr2(_signum, _frame):
        controller.command_queue.put(["--toggle-transcription"])

    def _sigint(_signum, _frame):
        controller.command_queue.put(["--quit"])

    old_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for sig, handler in (
            (getattr(signal, "SIGUSR2", None), _usr2),
            (signal.SIGINT, _sigint),
            (getattr(signal, "SIGTERM", None), _sigint),
        ):
            if sig is not None:
                try:
                    old_handlers[sig] = signal.signal(sig, handler)
                except (OSError, ValueError):
                    pass

    # --- tray -------------------------------------------------------------
    tray = None
    if tray_ok:
        from .ui.tray_menu import TrayMenu

        tray = QSystemTrayIcon(icons.tray_icon(False), qapp)
        tray.setToolTip("TinyType")
        menu = TrayMenu(controller, window, qapp.quit)
        tray.setContextMenu(menu)

        def on_tray_activated(reason):
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                window.show_and_raise()

        tray.activated.connect(on_tray_activated)
        tray.show()

        def on_state(state: str, status: str) -> None:
            tray.setIcon(icons.tray_icon(state == RECORDING))

        controller.state_changed.connect(on_state)

        def on_notification(title: str, message: str, is_error: bool) -> None:
            icon = (
                QSystemTrayIcon.MessageIcon.Warning
                if is_error
                else QSystemTrayIcon.MessageIcon.Information
            )
            tray.showMessage(title, message, icon, 4000)

        controller.notification.connect(on_notification)

        def on_tray_visibility(visible: bool) -> None:
            tray.setVisible(bool(visible))

        controller.tray_visibility_changed.connect(on_tray_visibility)

    def on_app_state(state: str, status: str) -> None:
        icon = icons.app_icon(state == RECORDING)
        qapp.setWindowIcon(icon)
        window.set_icon(icon)

    controller.state_changed.connect(on_app_state)
    controller.show_window_requested.connect(window.show_and_raise)
    controller.quit_requested.connect(qapp.quit)

    # --- command pump -----------------------------------------------------
    poll_timer = QTimer()
    poll_timer.setInterval(50)

    def pump_commands() -> None:
        for _ in range(32):
            try:
                argv = controller.command_queue.get_nowait()
            except queue.Empty:
                break
            controller.handle_command(argv)
        controller.process_shortcut_events()

    poll_timer.timeout.connect(pump_commands)
    poll_timer.start()

    # Built-in global shortcut (X11/XWayland XGrabKey).
    controller.start_global_shortcuts()

    if getattr(args, "toggle_transcription", False):
        controller.command_queue.put(["--toggle-transcription"])
    if getattr(args, "next_language", False):
        controller.command_queue.put(["--next-language"])
    if getattr(args, "next_model", False):
        controller.command_queue.put(["--next-model"])

    # Startup status reflects the real state (e.g. "select a model").
    controller.state_changed.emit(controller.state, controller.status)

    minimized = should_start_minimized(args, settings)
    if not minimized:
        window.show_and_raise()
    elif tray is not None:
        tray.showMessage(
            "TinyType",
            "TinyType started minimized. Use the tray icon or your shortcut to record.",
            QSystemTrayIcon.MessageIcon.Information,
            3000,
        )

    def cleanup() -> None:
        poll_timer.stop()
        controller.shutdown()
        window.shutdown()
        server.stop()
        if tray is not None:
            tray.hide()
        if bridge is not None:
            bridge.stop()
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass

    qapp.aboutToQuit.connect(cleanup)
    log.info("TinyType %s started (wayland=%s)", VERSION, paste.is_wayland())
    return int(qapp.exec())
