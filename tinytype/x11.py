"""Minimal X11/XTest bindings via ctypes (no extra Python packages).

Handy's Linux key-injection fallback is ``enigo``, which on X11/XWayland uses
XTest (``libXtst``).  Handy's global-shortcut plugin uses XGrabKey through
``global-hotkey``; that works under KDE Wayland because XWayland still exposes
the X11 root window.  TinyType mirrors both with direct ctypes calls to
``libX11`` and ``libXtst``, including on KDE Wayland with ``DISPLAY=:0``.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import threading
import time
from dataclasses import dataclass

log = logging.getLogger("tinytype.x11")


class X11Unavailable(RuntimeError):
    """The X11 libraries or display are not available."""


class ShortcutError(RuntimeError):
    """A shortcut could not be parsed or grabbed."""


# X11 constants
KEY_PRESS = 2
KEY_RELEASE = 3
SHIFT_MASK = 1 << 0
LOCK_MASK = 1 << 1
CONTROL_MASK = 1 << 2
MOD1_MASK = 1 << 3  # Alt
MOD2_MASK = 1 << 4  # NumLock on most layouts
MOD4_MASK = 1 << 6  # Super/Windows/Meta
GRAB_MODE_ASYNC = 1
CURRENT_TIME = 0

# X error codes
BAD_ACCESS = 10

_MODIFIER_ALIASES = {
    "ctrl": ("ctrl", CONTROL_MASK),
    "control": ("ctrl", CONTROL_MASK),
    "shift": ("shift", SHIFT_MASK),
    "alt": ("alt", MOD1_MASK),
    "option": ("alt", MOD1_MASK),
    "super": ("super", MOD4_MASK),
    "meta": ("super", MOD4_MASK),
    "cmd": ("super", MOD4_MASK),
    "command": ("super", MOD4_MASK),
    "win": ("super", MOD4_MASK),
    "windows": ("super", MOD4_MASK),
    "logo": ("super", MOD4_MASK),
}

_KEY_ALIASES = {
    "space": "space",
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "tab": "Tab",
    "backspace": "BackSpace",
    "back_space": "BackSpace",
    "del": "Delete",
    "delete": "Delete",
    "ins": "Insert",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "page_up": "Prior",
    "prior": "Prior",
    "pagedown": "Next",
    "page_down": "Next",
    "next": "Next",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "comma": "comma",
    "period": "period",
    "dot": "period",
    "slash": "slash",
    "backslash": "backslash",
    "minus": "minus",
    "plus": "plus",
    "equal": "equal",
    "semicolon": "semicolon",
    "apostrophe": "apostrophe",
    "quote": "apostrophe",
    "grave": "grave",
    "backtick": "grave",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
}

_MODIFIER_KEYSYMS = {
    "ctrl": "Control_L",
    "shift": "Shift_L",
    "alt": "Alt_L",
    "super": "Super_L",
}


@dataclass(frozen=True)
class ParsedShortcut:
    modifiers: tuple[str, ...]
    modifier_mask: int
    key: str  # canonical token, e.g. "space" or "v"
    keysym_name: str  # name accepted by XStringToKeysym, e.g. "space"

    @property
    def canonical(self) -> str:
        return "+".join((*self.modifiers, self.key))


def _key_token(token: str) -> tuple[str, str]:
    token = token.strip().lower()
    if not token:
        raise ShortcutError("Shortcut cannot contain an empty key")
    if token in _KEY_ALIASES:
        return token, _KEY_ALIASES[token]
    if len(token) == 1:
        # XStringToKeysym accepts one-character names for the base keysym.
        return token, token
    if token.startswith("f") and token[1:].isdigit() and 1 <= int(token[1:]) <= 24:
        return token, token.upper()
    raise ShortcutError(f"Unsupported shortcut key: {token}")


def parse_shortcut(binding: str) -> ParsedShortcut:
    """Parse ``ctrl+shift+space`` into modifiers and a main key.

    Modifier names follow Handy/Tauri accelerators (``ctrl``, ``shift``,
    ``alt``/``option``, ``super``/``meta``/``cmd``).  Names are case
    insensitive; whitespace around ``+`` is ignored.
    """
    if not isinstance(binding, str) or not binding.strip():
        raise ShortcutError("Shortcut cannot be empty")
    parts = [part.strip() for part in binding.split("+")]
    if any(not part for part in parts):
        raise ShortcutError("Shortcut has an empty key or modifier")

    modifiers: list[str] = []
    mask = 0
    main_key: tuple[str, str] | None = None
    for raw in parts:
        token = raw.lower()
        if token in _MODIFIER_ALIASES:
            canonical, bit = _MODIFIER_ALIASES[token]
            mask |= bit
            if canonical not in modifiers:
                modifiers.append(canonical)
        else:
            if main_key is not None:
                raise ShortcutError("Shortcut must contain exactly one main key")
            main_key = _key_token(token)

    if main_key is None:
        raise ShortcutError("Shortcut must include a main key (letter, number, F-key, etc.)")
    key, keysym_name = main_key
    if not modifiers and not key.startswith("f"):
        raise ShortcutError("Shortcut needs at least one modifier unless it is an F-key")
    return ParsedShortcut(tuple(modifiers), mask, key, keysym_name)


# --------------------------------------------------------------------------
# ctypes Xlib load
# --------------------------------------------------------------------------

_X11 = None
_XTST = None
_load_lock = threading.Lock()
_init_threads_called = False
_error_handler_ref = None
_tls = threading.local()


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


class _XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xkey", _XKeyEvent),
        ("pad", ctypes.c_long * 24),
    ]


_ERROR_HANDLER_TYPE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _x_error_handler(_display, event_ptr):
    code = 0
    if event_ptr:
        try:
            code = int(ctypes.cast(event_ptr, ctypes.POINTER(_XErrorEvent)).contents.error_code)
        except Exception:  # noqa: BLE001
            code = 0
    _tls.last_error = code
    return 0


def _ensure_xlib():
    """Load libX11/libXtst once and install a non-fatal X error handler.

    Xlib's default error handler exits the process.  A shortcut conflict
    (BadAccess) or a failed XTest call must never kill TinyType, so errors are
    recorded per-thread instead.
    """
    global _X11, _XTST, _init_threads_called, _error_handler_ref
    with _load_lock:
        if _X11 is not None and _XTST is not None:
            return _X11, _XTST
        x11_name = ctypes.util.find_library("X11") or "libX11.so.6"
        xtst_name = ctypes.util.find_library("Xtst") or "libXtst.so.6"
        try:
            x11 = ctypes.CDLL(x11_name)
            xtst = ctypes.CDLL(xtst_name)
        except OSError as exc:
            raise X11Unavailable(f"Could not load libX11/libXtst: {exc}") from exc

        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.restype = ctypes.c_int
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XKeysymToKeycode.restype = ctypes.c_uint
        x11.XGrabKey.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        x11.XGrabKey.restype = ctypes.c_int
        x11.XUngrabKey.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_ulong,
        ]
        x11.XUngrabKey.restype = ctypes.c_int
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XSync.restype = ctypes.c_int
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XFlush.restype = ctypes.c_int
        x11.XPending.argtypes = [ctypes.c_void_p]
        x11.XPending.restype = ctypes.c_int
        x11.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XEvent)]
        x11.XNextEvent.restype = ctypes.c_int
        x11.XConnectionNumber.argtypes = [ctypes.c_void_p]
        x11.XConnectionNumber.restype = ctypes.c_int
        x11.XSetErrorHandler.argtypes = [_ERROR_HANDLER_TYPE]
        x11.XSetErrorHandler.restype = ctypes.c_void_p

        if hasattr(x11, "XInitThreads"):
            x11.XInitThreads.argtypes = []
            x11.XInitThreads.restype = ctypes.c_int
            if not _init_threads_called:
                x11.XInitThreads()
        if hasattr(x11, "XkbSetDetectableAutoRepeat"):
            x11.XkbSetDetectableAutoRepeat.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
            ]
            x11.XkbSetDetectableAutoRepeat.restype = ctypes.c_int

        _error_handler_ref = _ERROR_HANDLER_TYPE(_x_error_handler)
        x11.XSetErrorHandler(_error_handler_ref)

        xtst.XTestFakeKeyEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        xtst.XTestFakeKeyEvent.restype = ctypes.c_int

        _X11 = x11
        _XTST = xtst
        _init_threads_called = True
        return _X11, _XTST


def _require_display() -> str:
    display_name = os.environ.get("DISPLAY", "")
    if not display_name:
        raise X11Unavailable("DISPLAY is not set (no X11/XWayland display)")
    return display_name


def open_display() -> int:
    x11, _ = _ensure_xlib()
    name = _require_display()
    display = x11.XOpenDisplay(name.encode("utf-8"))
    if not display:
        raise X11Unavailable(f"Could not open X11 display {name!r}")
    return display


def close_display(display: int) -> None:
    x11, _ = _ensure_xlib()
    if display:
        x11.XCloseDisplay(display)


def xtest_available() -> bool:
    """Whether a usable X11/XWayland display and XTest library exist."""
    try:
        display = open_display()
    except (X11Unavailable, OSError):
        return False
    close_display(display)
    return True


def _keysym_name_for_key(key: str) -> str:
    if key in (
        "Return",
        "Insert",
        "Escape",
        "space",
        "Tab",
        "BackSpace",
        "Delete",
        "Home",
        "End",
        "Prior",
        "Next",
        "Up",
        "Down",
        "Left",
        "Right",
    ):
        return key
    if len(key) == 1:
        return key
    if key.lower().startswith("f") and key[1:].isdigit():
        return key.upper()
    _, keysym = _key_token(key)
    return keysym


def keysym_to_keycode(x11, display: int, keysym_name: str) -> int:
    keysym = x11.XStringToKeysym(keysym_name.encode("ascii"))
    if not keysym:
        raise ShortcutError(f"Unknown X11 keysym: {keysym_name}")
    keycode = int(x11.XKeysymToKeycode(display, keysym))
    if not keycode:
        raise ShortcutError(f"Key has no X11 keycode in the current layout: {keysym_name}")
    return keycode


def inject_key_combo(modifiers: tuple[str, ...] | list[str], key: str, *, hold_ms: int = 100) -> None:
    """Press modifiers + key via XTest, hold briefly, release in reverse.

    Mirrors Handy's enigo path: modifier press, key click, sleep, modifier
    release.  Raises X11Unavailable/ShortcutError on failure.
    """
    x11, xtst = _ensure_xlib()
    display = open_display()
    pressed: list[int] = []
    try:
        keysym_name = _keysym_name_for_key(key)
        main_code = keysym_to_keycode(x11, display, keysym_name)
        for mod in modifiers:
            mod_keysym = _MODIFIER_KEYSYMS.get(mod)
            if mod_keysym is None:
                raise ShortcutError(f"Unknown modifier: {mod}")
            mod_code = keysym_to_keycode(x11, display, mod_keysym)
            if not xtst.XTestFakeKeyEvent(display, mod_code, 1, CURRENT_TIME):
                raise X11Unavailable("XTestFakeKeyEvent failed while pressing modifier")
            pressed.append(mod_code)
        if not xtst.XTestFakeKeyEvent(display, main_code, 1, CURRENT_TIME):
            raise X11Unavailable("XTestFakeKeyEvent failed while pressing key")
        if not xtst.XTestFakeKeyEvent(display, main_code, 0, CURRENT_TIME):
            raise X11Unavailable("XTestFakeKeyEvent failed while releasing key")
        x11.XFlush(display)
        if hold_ms > 0:
            time.sleep(hold_ms / 1000.0)
        for code in reversed(pressed):
            xtst.XTestFakeKeyEvent(display, code, 0, CURRENT_TIME)
        x11.XFlush(display)
        x11.XSync(display, 0)
    finally:
        # Best-effort release if an exception interrupted the chord.
        for code in reversed(pressed):
            try:
                xtst.XTestFakeKeyEvent(display, code, 0, CURRENT_TIME)
            except Exception:  # noqa: BLE001
                pass
        try:
            x11.XSync(display, 0)
        except Exception:  # noqa: BLE001
            pass
        close_display(display)


def grab_shortcut(display: int, parsed: ParsedShortcut) -> tuple[int, int, int]:
    """Grab ``parsed`` on the root window; return (root, keycode, mask)."""
    x11, _ = _ensure_xlib()
    root = int(x11.XDefaultRootWindow(display))
    keycode = keysym_to_keycode(x11, display, parsed.keysym_name)
    ignored = LOCK_MASK | MOD2_MASK
    variants = [parsed.modifier_mask]
    for extra in (LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK):
        variants.append(parsed.modifier_mask | extra)
    _tls.last_error = 0
    for mask in variants:
        x11.XGrabKey(display, keycode, mask, root, 0, GRAB_MODE_ASYNC, GRAB_MODE_ASYNC)
    x11.XSync(display, 0)
    error = getattr(_tls, "last_error", 0)
    if error:
        for mask in variants:
            x11.XUngrabKey(display, keycode, mask, root)
        x11.XSync(display, 0)
        if error == BAD_ACCESS:
            raise ShortcutError(
                f"Shortcut '{parsed.canonical}' is already in use by another application "
                "(for example Handy or a desktop shortcut)"
            )
        raise ShortcutError(f"Could not grab shortcut '{parsed.canonical}' (X11 error {error})")
    return root, keycode, parsed.modifier_mask & ~ignored


def ungrab_shortcut(display: int, root: int, keycode: int, mask: int) -> None:
    x11, _ = _ensure_xlib()
    for extra in (0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK):
        x11.XUngrabKey(display, keycode, mask | extra, root)
    x11.XSync(display, 0)


__all__ = [
    "ParsedShortcut",
    "ShortcutError",
    "X11Unavailable",
    "XEvent",
    "XKeyEvent",
    "KEY_PRESS",
    "KEY_RELEASE",
    "LOCK_MASK",
    "MOD2_MASK",
    "parse_shortcut",
    "open_display",
    "close_display",
    "xtest_available",
    "inject_key_combo",
    "grab_shortcut",
    "ungrab_shortcut",
    "XEvent",
]

# Public aliases for the event structs used by the listener.
XEvent = _XEvent
XKeyEvent = _XKeyEvent
