"""Built-in global shortcut listener using XGrabKey (X11/XWayland).

Handy/Tauri can register global shortcuts on KDE Wayland because XWayland
still exposes the X11 root window: the global-hotkey crate grabs the key on
the root window and receives KeyPress/KeyRelease events while any app (native
Wayland or X11) has focus.  This listener mirrors that so TinyType's default
``ctrl+space`` push-to-talk works without adding a custom desktop shortcut.

A 50 ms release grace ignores X11 auto-repeat (which can arrive as
Release+Press pairs); key repeats while held are also ignored.
"""

from __future__ import annotations

import logging
import select
import threading
import time
from typing import Callable

from . import x11

log = logging.getLogger("tinytype.global_shortcut")

# Same timings as Handy's transcription coordinator.
DEBOUNCE_SECONDS = 0.03
RELEASE_GRACE_SECONDS = 0.05


class X11ShortcutListener:
    """Thread that grabs one key binding and reports press/release events.

    ``callback(pressed: bool, at: float)`` runs on the listener thread with a
    ``time.monotonic()`` timestamp taken when the key event was observed.
    """

    def __init__(
        self,
        binding: str,
        callback: Callable[[bool, float], None],
        *,
        debounce: float = DEBOUNCE_SECONDS,
        release_grace: float = RELEASE_GRACE_SECONDS,
    ):
        self.binding = binding
        self.parsed = x11.parse_shortcut(binding)
        self.callback = callback
        self.debounce = debounce
        self.release_grace = release_grace
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        ready = threading.Event()
        state: dict = {}
        self._thread = threading.Thread(
            target=self._run,
            args=(ready, state),
            name="tinytype-shortcut",
            daemon=True,
        )
        self._thread.start()
        if not ready.wait(timeout=3.0):
            self._stop.set()
            raise x11.ShortcutError("Timed out starting the global shortcut listener")
        error = state.get("error")
        if error is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
            raise error

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def _emit(self, pressed: bool, at: float) -> None:
        try:
            self.callback(pressed, at)
        except Exception:  # noqa: BLE001
            log.exception("Global shortcut callback failed")

    def _run(self, ready: threading.Event, state: dict) -> None:
        display = 0
        root = 0
        keycode = 0
        mask = 0
        try:
            try:
                x11._ensure_xlib()
                display = x11.open_display()
            except (x11.X11Unavailable, OSError) as exc:
                raise x11.ShortcutError(str(exc)) from exc

            # Suppress synthetic release/press pairs on auto-repeat where the
            # server supports it; the release grace still handles servers that
            # do not.
            xlib = x11._X11
            if hasattr(xlib, "XkbSetDetectableAutoRepeat"):
                try:
                    supported = x11.ctypes.c_int(0)
                    xlib.XkbSetDetectableAutoRepeat(display, 1, x11.ctypes.byref(supported))
                except Exception:  # noqa: BLE001
                    pass

            root, keycode, mask = x11.grab_shortcut(display, self.parsed)
            fd = xlib.XConnectionNumber(display)
            ready.set()

            held = False
            press_at = 0.0
            last_press = 0.0
            pending_release: tuple[float, float] | None = None  # (deadline, released_at)
            ignored_state = x11.LOCK_MASK | x11.MOD2_MASK
            event = x11.XEvent()

            while not self._stop.is_set():
                now = time.monotonic()
                timeout = 0.05
                if pending_release is not None:
                    remaining = pending_release[0] - now
                    if remaining <= 0:
                        if held:
                            held = False
                            self._emit(False, pending_release[1])
                        pending_release = None
                        timeout = 0.05
                    else:
                        timeout = min(timeout, remaining)

                try:
                    readable, _, _ = select.select([fd], [], [], timeout)
                except (OSError, ValueError):
                    break
                if not readable:
                    continue

                while xlib.XPending(display) > 0:
                    xlib.XNextEvent(display, x11.ctypes.byref(event))
                    etype = int(event.type)
                    if etype not in (x11.KEY_PRESS, x11.KEY_RELEASE):
                        continue
                    xkey = event.xkey
                    if int(xkey.keycode) != keycode:
                        continue
                    if etype == x11.KEY_PRESS and (int(xkey.state) & ~ignored_state) != mask:
                        continue

                    stamp = time.monotonic()
                    if etype == x11.KEY_PRESS:
                        if pending_release is not None:
                            # Auto-repeat release/press pair: cancel the release.
                            pending_release = None
                            continue
                        if held:
                            # Repeated press while the key is still held.
                            continue
                        if last_press and stamp - last_press < self.debounce:
                            continue
                        last_press = stamp
                        held = True
                        press_at = stamp
                        self._emit(True, press_at)
                    else:
                        if not held:
                            continue
                        if pending_release is None:
                            pending_release = (stamp + self.release_grace, stamp)
        except BaseException as exc:  # noqa: BLE001
            if not ready.is_set():
                state["error"] = exc if isinstance(exc, Exception) else x11.ShortcutError(str(exc))
                ready.set()
            else:
                log.warning("Global shortcut listener stopped: %s", exc)
        finally:
            if not ready.is_set():
                ready.set()
            if display:
                try:
                    if root and keycode:
                        x11.ungrab_shortcut(display, root, keycode, mask)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    x11.close_display(display)
                except Exception:  # noqa: BLE001
                    pass


__all__ = ["X11ShortcutListener", "ShortcutError", "x11"]
