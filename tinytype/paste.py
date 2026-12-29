"""Linux text input and clipboard pasting — ported from Handy.

Reference: cjpais/Handy ``src-tauri/src/clipboard.rs`` and
``src-tauri/src/primary_selection.rs`` (main, 2026-12-28).

Handy's Linux strategy, reproduced here:

* **Clipboard paste** (Ctrl+V / Ctrl+Shift+V / Shift+Insert): save the current
  clipboard (and PRIMARY for Shift+Insert), write the transcript, send the key
  chord using the first working native tool, wait, then restore.  On Wayland
  the clipboard is written with ``wl-copy`` because an unfocused app cannot
  reliably use the regular clipboard API.  Shift+Insert puts the transcript on
  PRIMARY too because many terminals read PRIMARY instead of the clipboard.
* **Key chord tools** on Wayland: ``wtype`` (not KDE/GNOME), then ``dotool``;
  on X11: ``xdotool``; then ``ydotool`` everywhere.  A tool that is installed
  but fails hands over to the next one.
* **Direct typing**: ``kwtype`` first on KDE Wayland, then ``wtype`` (not
  KDE/GNOME), ``dotool``, ``ydotool``; on X11 ``xdotool`` then ``ydotool``.
* Handy falls back to ``enigo`` when no native tool works.  On Linux enigo
  injects key chords through X11 XTest (``libX11``/``libXtst``), which also
  works under KDE Wayland via XWayland.  TinyType mirrors that fallback with
  ctypes calls to the same libraries (``tinytype.x11``), so Ctrl+V /
  Ctrl+Shift+V / Shift+Insert and auto-submit work without dotool/ydotool.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from . import x11

log = logging.getLogger("tinytype.paste")

# A frozen selection owner must not hang the paste (Handy's READ_TIMEOUT).
PRIMARY_READ_TIMEOUT = 0.5
CLIPBOARD_READ_TIMEOUT = 1.0
# Delay before auto-submit's Return, as in Handy.
AUTO_SUBMIT_DELAY = 0.05

_EXTRA_TOOL_DIRS = (Path.home() / ".local" / "bin",)


class PasteError(RuntimeError):
    """A paste could not be performed."""


# --------------------------------------------------------------------------
# Environment / tool detection
# --------------------------------------------------------------------------


def is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )


def is_kde_plasma() -> bool:
    return "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper() or (
        "KDE_SESSION_VERSION" in os.environ
    )


def is_kde_wayland() -> bool:
    return is_wayland() and is_kde_plasma()


def is_gnome() -> bool:
    return "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()


def is_gnome_wayland() -> bool:
    return is_wayland() and is_gnome()


def find_tool(name: str) -> str | None:
    """Locate an executable on PATH or in ``~/.local/bin``.

    Desktop-environment shortcut launchers often start apps with a minimal
    PATH that omits ``~/.local/bin``, where kwtype/ydotool are commonly
    installed, so check that directory explicitly as well.
    """
    found = shutil.which(name)
    if found:
        return found
    for directory in _EXTRA_TOOL_DIRS:
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def is_tool_available(name: str) -> bool:
    return find_tool(name) is not None


def available_typing_tools() -> list[str]:
    """Tools for the UI, in Handy's order, always starting with ``auto``."""
    tools = ["auto"]
    for name in ("kwtype", "wtype", "dotool", "ydotool", "xdotool"):
        if is_tool_available(name):
            tools.append(name)
    return tools


def _run_tool(
    argv: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: float | None = 60.0,
    env: dict | None = None,
) -> subprocess.CompletedProcess:
    """Run a typing tool, returning its completed process.

    Raises FileNotFoundError only through the caller's mapping to PasteError.
    """
    tool = argv[0]
    exe = find_tool(tool) or tool
    return subprocess.run(
        [exe, *argv[1:]],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        env=env,
    )


def _tool_error(name: str, proc: subprocess.CompletedProcess) -> str:
    stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
    return f"{name} failed: {stderr}" if stderr else f"{name} failed (exit {proc.returncode})"


# --------------------------------------------------------------------------
# Clipboard backends
# --------------------------------------------------------------------------


@dataclass
class ClipboardSnapshot:
    """Saved clipboard contents so they can be put back after pasting."""

    mime: str
    data: bytes
    is_text: bool = False

    @property
    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


class ClipboardBackend(Protocol):
    """Operations the paste code needs from a clipboard implementation."""

    def snapshot(self) -> ClipboardSnapshot | None: ...
    def restore(self, snapshot: ClipboardSnapshot | None) -> None: ...
    def write_text(self, text: str, *, sensitive: bool = False) -> None: ...
    def clear(self) -> None: ...
    def read_primary(self) -> str | None: ...
    def write_primary(self, text: str) -> None: ...
    def clear_primary(self) -> None: ...


_TEXT_MIMES = {
    "text/plain;charset=utf-8",
    "text/plain;charset=UTF-8",
    "text/plain",
    "UTF8_STRING",
    "STRING",
    "TEXT",
}


class WaylandClipboard:
    """Clipboard + PRIMARY selection via ``wl-copy`` / ``wl-paste``.

    Mirrors Handy's use of wl-clipboard for PRIMARY and its ``wl-copy`` path
    for writing the clipboard on Wayland.
    """

    def _paste_bytes(self, args: list[str], timeout: float) -> tuple[int, bytes] | None:
        exe = find_tool("wl-paste")
        if not exe:
            return None
        try:
            proc = subprocess.run(
                [exe, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("wl-paste %s did not answer in time: %s", " ".join(args), exc)
            return None
        return proc.returncode, proc.stdout

    def list_types(self) -> list[str] | None:
        result = self._paste_bytes(["--list-types"], CLIPBOARD_READ_TIMEOUT)
        if result is None:
            return None
        rc, out = result
        if rc != 0:
            return None
        return [line.strip() for line in out.decode("utf-8", "replace").splitlines() if line.strip()]

    def snapshot(self) -> ClipboardSnapshot | None:
        types = self.list_types()
        if not types:
            return None

        # Prefer a text type so the common case restores as plain text.
        priority = {
            "text/plain;charset=utf-8": 0,
            "text/plain;charset=UTF-8": 0,
            "text/plain": 1,
            "UTF8_STRING": 2,
            "STRING": 3,
            "TEXT": 4,
        }
        text_mimes = sorted(
            (t for t in types if t in _TEXT_MIMES or t.startswith("text/plain")),
            key=lambda t: priority.get(t, 5),
        )
        for mime in text_mimes:
            result = self._paste_bytes(["--no-newline", "--type", mime], CLIPBOARD_READ_TIMEOUT)
            if result and result[0] == 0:
                return ClipboardSnapshot(mime=mime, data=result[1], is_text=True)

        # Otherwise preserve the first non-text type (e.g. an image) verbatim.
        mime = types[0]
        result = self._paste_bytes(["--no-newline", "--type", mime], 5.0)
        if result and result[0] == 0:
            return ClipboardSnapshot(mime=mime, data=result[1], is_text=False)
        return None

    def _copy(self, args: list[str], *, input_bytes: bytes | None = None) -> bool:
        exe = find_tool("wl-copy")
        if not exe:
            return False
        try:
            # wl-copy forks a selection daemon; null stdio keeps it from
            # holding our pipes open (Handy's wl-copy wrappers do the same).
            proc = subprocess.run(
                [exe, *args],
                input=input_bytes,
                stdin=None if input_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("wl-copy failed: %s", exc)
            return False
        return proc.returncode == 0

    def write_text(self, text: str, *, sensitive: bool = False) -> None:
        if sensitive and self._copy(["--sensitive", "--", text]):
            return
        if sensitive:
            # Older wl-clipboard releases reject --sensitive; keep paste working.
            log.debug("wl-copy --sensitive failed; retrying without the hint")
        if not self._copy(["--", text]):
            raise PasteError("wl-copy failed to write the clipboard")

    def write_data(self, mime: str, data: bytes) -> bool:
        return self._copy(["--type", mime], input_bytes=data)

    def clear(self) -> None:
        if not self._copy(["--clear"]):
            log.warning("wl-copy --clear failed")

    def restore(self, snapshot: ClipboardSnapshot | None) -> None:
        if snapshot is None:
            self.clear()
        elif snapshot.is_text:
            self.write_text(snapshot.text)
        elif not self.write_data(snapshot.mime, snapshot.data):
            log.warning("Failed to restore clipboard type %s", snapshot.mime)

    # -- PRIMARY selection -------------------------------------------------
    def read_primary(self) -> str | None:
        result = self._paste_bytes(
            ["--primary", "--no-newline", "--type", "text"], PRIMARY_READ_TIMEOUT
        )
        if not result or result[0] != 0:
            return None
        text = result[1].decode("utf-8", "replace")
        return text or None

    def write_primary(self, text: str) -> None:
        if not self._copy(["--primary", "--", text]):
            raise PasteError(
                "wl-copy --primary failed (does the compositor support the primary selection?)"
            )

    def clear_primary(self) -> None:
        if not self._copy(["--primary", "--clear"]):
            raise PasteError("wl-copy --primary --clear failed")

    def restore_primary(self, saved: str | None) -> None:
        if saved is not None:
            self.write_primary(saved)
        else:
            self.clear_primary()


# --------------------------------------------------------------------------
# Direct typing tools
# --------------------------------------------------------------------------


def type_text_via_wtype(text: str) -> None:
    try:
        proc = _run_tool(["wtype", "--", text])
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute wtype: {exc}") from exc
    if proc.returncode != 0:
        raise PasteError(_tool_error("wtype", proc))


def type_text_via_kwtype(text: str) -> None:
    try:
        proc = _run_tool(["kwtype", "--", text])
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute kwtype: {exc}") from exc
    if proc.returncode != 0:
        raise PasteError(_tool_error("kwtype", proc))


def type_text_via_xdotool(text: str) -> None:
    try:
        proc = _run_tool(["xdotool", "type", "--clearmodifiers", "--", text])
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute xdotool: {exc}") from exc

    # xdotool --clearmodifiers can leave a synthetic modifier latched if the
    # user releases a key while xdotool is typing (#1817). Release both sides
    # of the push modifiers unconditionally; lock keys are left alone.
    try:
        cleanup = _run_tool(
            [
                "xdotool",
                "keyup",
                "Control_L",
                "Control_R",
                "Shift_L",
                "Shift_R",
                "Alt_L",
                "Alt_R",
                "Super_L",
                "Super_R",
            ],
            timeout=10.0,
        )
        if cleanup.returncode != 0:
            log.warning(
                "xdotool modifier cleanup failed with status %s: %s",
                cleanup.returncode,
                (cleanup.stderr or b"").decode("utf-8", "replace").strip(),
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Failed to execute xdotool modifier cleanup: %s", exc)

    if proc.returncode != 0:
        raise PasteError(_tool_error("xdotool", proc))


def dotool_type_script(text: str) -> str:
    """Build the dotool stdin script for ``text``.

    dotool reads one command per line, so each line of text becomes its own
    ``type`` command and line breaks are sent as ``key enter``.
    """
    script: list[str] = []
    for i, line in enumerate(text.split("\n")):
        if i > 0:
            script.append("key enter\n")
        line = line.removesuffix("\r")
        if line:
            script.append(f"type {line}\n")
    return "".join(script)


def type_text_via_dotool(text: str) -> None:
    try:
        proc = _run_tool(["dotool"], input_bytes=dotool_type_script(text).encode("utf-8"))
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to spawn dotool: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PasteError("dotool timed out") from exc
    if proc.returncode != 0:
        raise PasteError(_tool_error("dotool", proc))


def type_text_via_ydotool(text: str) -> None:
    try:
        proc = _run_ydotool(["type", "--", text])
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute ydotool: {exc}") from exc
    if proc.returncode != 0:
        raise PasteError(_ydotool_error(proc))


# --------------------------------------------------------------------------
# ydotool helpers (socket discovery + key syntax detection)
# --------------------------------------------------------------------------

YDOTOOL_RAW = "raw"
YDOTOOL_SYMBOLIC = "symbolic"
_YDOTOOL_SYNTAX: str | None = None
_ydotool_lock = threading.Lock()


def _ydotool_env() -> dict | None:
    """Find ydotoold's socket when YDOTOOL_SOCKET is unset.

    Distro packages place it in different spots (/tmp on Fedora,
    /run/ydotoold on NixOS, $XDG_RUNTIME_DIR for user services).  Only trust
    sockets owned by root or by us, since /tmp is world-writable.
    """
    if os.environ.get("YDOTOOL_SOCKET"):
        return None
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
    candidates = [
        f"{runtime_dir}/.ydotool_socket",
        "/tmp/.ydotool_socket",
        "/run/ydotoold/socket",
    ]
    uid = os.getuid()
    for candidate in candidates:
        try:
            st = os.stat(candidate)
        except OSError:
            continue
        if stat.S_ISSOCK(st.st_mode) and st.st_uid in (0, uid):
            env = os.environ.copy()
            env["YDOTOOL_SOCKET"] = candidate
            return env
    return None


def _run_ydotool(args: list[str], *, timeout: float = 60.0) -> subprocess.CompletedProcess:
    exe = find_tool("ydotool") or "ydotool"
    return subprocess.run(
        [exe, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        env=_ydotool_env(),
    )


def _ydotool_error(proc: subprocess.CompletedProcess) -> str:
    # ydotool prints errors (e.g. missing ydotoold) on stdout rather than stderr.
    stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
    stdout = (proc.stdout or b"").decode("utf-8", "replace").strip()
    message = " ".join(part for part in (stderr, stdout) if part)
    return f"ydotool failed ({proc.returncode}): {message}"


def classify_ydotool_key_syntax(help_text: str) -> str | None:
    """Classify ``ydotool key --help`` output without relying on versions."""
    text = help_text.lower()
    # Check modern markers first in case a future help mentions the legacy syntax.
    if (
        "syntax: <keycode>:<pressed>" in text
        or "[keycodes]" in text
        or "using raw keycodes" in text
    ):
        return YDOTOOL_RAW
    if "separated by plus (+)" in text or ("<key sequence>" in text and "alt+r" in text):
        return YDOTOOL_SYMBOLIC
    return None


def detect_ydotool_key_syntax() -> str:
    """Detect and cache a recognized ydotool key syntax.

    Unknown or failed probes are not cached so a transient problem can recover.
    """
    global _YDOTOOL_SYNTAX
    with _ydotool_lock:
        if _YDOTOOL_SYNTAX is not None:
            return _YDOTOOL_SYNTAX
        try:
            proc = _run_ydotool(["key", "--help"], timeout=10.0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("Could not query ydotool key syntax: %s; using raw-keycode syntax", exc)
            return YDOTOOL_RAW
        help_text = (proc.stdout or b"").decode("utf-8", "replace")
        stderr = (proc.stderr or b"").decode("utf-8", "replace")
        if help_text and stderr:
            help_text += "\n"
        help_text += stderr
        syntax = classify_ydotool_key_syntax(help_text)
        if syntax is not None:
            _YDOTOOL_SYNTAX = syntax
            log.info("Detected ydotool key syntax: %s", syntax)
            return syntax
        log.warning(
            "Could not recognize ydotool key --help output (exit status %s); using raw-keycode syntax",
            proc.returncode,
        )
        return YDOTOOL_RAW


def ydotool_key_args(method: str, syntax: str) -> list[str]:
    raw = {
        "ctrl_v": ["key", "29:1", "47:1", "47:0", "29:0"],
        "ctrl_shift_v": ["key", "29:1", "42:1", "47:1", "47:0", "42:0", "29:0"],
        "shift_insert": ["key", "42:1", "110:1", "110:0", "42:0"],
    }
    symbolic = {
        "ctrl_v": ["key", "ctrl+v"],
        "ctrl_shift_v": ["key", "ctrl+shift+v"],
        "shift_insert": ["key", "shift+insert"],
    }
    table = symbolic if syntax == YDOTOOL_SYMBOLIC else raw
    try:
        return list(table[method])
    except KeyError:
        raise PasteError("Unsupported paste method") from None


# --------------------------------------------------------------------------
# Key chords for clipboard paste
# --------------------------------------------------------------------------


def send_key_combo_via_wtype(method: str) -> None:
    args = {
        "ctrl_v": ["-M", "ctrl", "-k", "v", "-m", "ctrl"],
        "shift_insert": ["-M", "shift", "-k", "Insert", "-m", "shift"],
        "ctrl_shift_v": ["-M", "ctrl", "-M", "shift", "-k", "v", "-m", "shift", "-m", "ctrl"],
    }.get(method)
    if args is None:
        raise PasteError("Unsupported paste method")
    try:
        proc = _run_tool(["wtype", *args], timeout=15.0)
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute wtype: {exc}") from exc
    if proc.returncode != 0:
        raise PasteError(_tool_error("wtype", proc))


def _dotool_key(sequence: str) -> None:
    try:
        proc = _run_tool(["dotool"], input_bytes=f"key {sequence}\n".encode("ascii"), timeout=15.0)
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute dotool: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PasteError("dotool timed out") from exc
    if proc.returncode != 0:
        raise PasteError(_tool_error("dotool", proc))


def send_key_combo_via_dotool(method: str) -> None:
    sequence = {
        "ctrl_v": "ctrl+v",
        "shift_insert": "shift+insert",
        "ctrl_shift_v": "ctrl+shift+v",
    }.get(method)
    if sequence is None:
        raise PasteError("Unsupported paste method")
    _dotool_key(sequence)


def send_key_combo_via_ydotool(method: str) -> None:
    syntax = detect_ydotool_key_syntax()
    args = ydotool_key_args(method, syntax)
    try:
        proc = _run_ydotool(args, timeout=15.0)
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute ydotool: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PasteError("ydotool timed out") from exc
    if proc.returncode != 0:
        raise PasteError(_ydotool_error(proc))


def send_key_combo_via_xdotool(method: str) -> None:
    combo = {
        "ctrl_v": "ctrl+v",
        "ctrl_shift_v": "ctrl+shift+v",
        "shift_insert": "shift+Insert",
    }.get(method)
    if combo is None:
        raise PasteError("Unsupported paste method")
    try:
        proc = _run_tool(["xdotool", "key", "--clearmodifiers", combo], timeout=15.0)
    except FileNotFoundError as exc:
        raise PasteError(f"Failed to execute xdotool: {exc}") from exc
    if proc.returncode != 0:
        raise PasteError(_tool_error("xdotool", proc))


def xtest_available() -> bool:
    """Whether the X11 XTest fallback (Handy's enigo equivalent) can be used."""
    try:
        return x11.xtest_available()
    except Exception:  # noqa: BLE001
        return False


def inject_xtest_key_combo(
    modifiers: tuple[str, ...] | list[str], key: str, *, hold_ms: int = 100
) -> None:
    try:
        x11.inject_key_combo(modifiers, key, hold_ms=hold_ms)
    except (x11.X11Unavailable, x11.ShortcutError, OSError) as exc:
        raise PasteError(f"X11 XTest key injection failed: {exc}") from exc


def send_key_combo_via_xtest(method: str) -> None:
    """Fallback matching Handy's enigo: Ctrl+V / Ctrl+Shift+V / Shift+Insert via XTest."""
    combos = {
        "ctrl_v": (("ctrl",), "v"),
        "ctrl_shift_v": (("ctrl", "shift"), "v"),
        "shift_insert": (("shift",), "Insert"),
    }.get(method)
    if combos is None:
        raise PasteError("Unsupported paste method")
    modifiers, key = combos
    # Handy's legacy enigo path holds the modifier for 100 ms.
    inject_xtest_key_combo(modifiers, key, hold_ms=100)


def key_combo_tools() -> list[tuple[str, Callable[[str], None]]]:
    """Ordered key-chord tools for this session, mirroring Handy."""
    tools: list[tuple[str, Callable[[str], None]]] = []
    if is_wayland():
        # wtype does not work on KDE (no zwp_virtual_keyboard_manager_v1) or on
        # GNOME/Mutter (deliberately does not implement it).
        if not is_kde_wayland() and not is_gnome_wayland() and is_tool_available("wtype"):
            tools.append(("wtype", send_key_combo_via_wtype))
        if is_tool_available("dotool"):
            tools.append(("dotool", send_key_combo_via_dotool))
    elif is_tool_available("xdotool"):
        tools.append(("xdotool", send_key_combo_via_xdotool))
    if is_tool_available("ydotool"):
        tools.append(("ydotool", send_key_combo_via_ydotool))
    # Handy falls back to enigo (XTest) when no external tool worked.  On
    # KDE Wayland XWayland exposes DISPLAY, so this works there without
    # installing dotool/ydotool/wtype.
    if xtest_available():
        tools.append(("xtest", send_key_combo_via_xtest))
    return tools


def try_send_key_combo_linux(method: str) -> str | None:
    """Send the paste chord with the first Linux-native tool that works.

    Returns the tool name, or ``None`` when no tool could send it.
    """
    for name, send in key_combo_tools():
        log.info("Using %s for key combo", name)
        try:
            send(method)
            return name
        except PasteError as exc:
            log.warning("%s could not send the paste keys: %s", name, exc)
    return None


# --------------------------------------------------------------------------
# Direct typing dispatch
# --------------------------------------------------------------------------

_TYPING_DIRECT_TOOLS: dict[str, tuple[str, Callable[[str], None]]] = {
    "wtype": ("wtype", type_text_via_wtype),
    "kwtype": ("kwtype", type_text_via_kwtype),
    "dotool": ("dotool", type_text_via_dotool),
    "ydotool": ("ydotool", type_text_via_ydotool),
    "xdotool": ("xdotool", type_text_via_xdotool),
}


def direct_typing_chain(preferred_tool: str) -> list[tuple[str, Callable[[str], None]]]:
    """Ordered direct-typing tools for this session, mirroring Handy."""
    if preferred_tool != "auto":
        entry = _TYPING_DIRECT_TOOLS.get(preferred_tool)
        if entry is None:
            raise PasteError(f"Unknown typing tool: {preferred_tool}")
        return [entry]

    chain: list[tuple[str, Callable[[str], None]]] = []
    if is_wayland():
        # KDE Wayland: kwtype uses the KDE Fake Input protocol and handles
        # non-ASCII characters well.
        if is_kde_wayland() and is_tool_available("kwtype"):
            chain.append(_TYPING_DIRECT_TOOLS["kwtype"])
        if not is_kde_wayland() and not is_gnome_wayland() and is_tool_available("wtype"):
            chain.append(_TYPING_DIRECT_TOOLS["wtype"])
        if is_tool_available("dotool"):
            chain.append(_TYPING_DIRECT_TOOLS["dotool"])
        if is_tool_available("ydotool"):
            chain.append(_TYPING_DIRECT_TOOLS["ydotool"])
    else:
        if is_tool_available("xdotool"):
            chain.append(_TYPING_DIRECT_TOOLS["xdotool"])
        if is_tool_available("ydotool"):
            chain.append(_TYPING_DIRECT_TOOLS["ydotool"])
    return chain


def try_direct_typing_linux(text: str, preferred_tool: str = "auto") -> str:
    """Type ``text`` directly with a Linux-native tool; return the tool used.

    Unlike Handy, there is no enigo fallback: an unavailable or failing tool
    raises :class:`PasteError` with an actionable message.
    """
    if preferred_tool != "auto":
        entry = _TYPING_DIRECT_TOOLS.get(preferred_tool)
        if entry is None:
            raise PasteError(f"Unknown typing tool: {preferred_tool}")
        name, send = entry
        if not is_tool_available(name):
            raise PasteError(f"Typing tool {preferred_tool} is not available on this system")
        log.info("Using user-specified %s", name)
        send(text)
        return name

    chain = direct_typing_chain("auto")
    if not chain:
        raise PasteError(
            "No typing tool available. On KDE Wayland install kwtype; on other Wayland "
            "compositors install wtype or dotool or ydotool; on X11 install xdotool."
        )
    last_error: PasteError | None = None
    for name, send in chain:
        log.info("Using %s for direct text input", name)
        try:
            send(text)
            return name
        except PasteError as exc:
            log.warning("%s could not type the text: %s", name, exc)
            last_error = exc
    raise PasteError(str(last_error) if last_error else "No typing tool could type the text")


# --------------------------------------------------------------------------
# Auto-submit (Return key)
# --------------------------------------------------------------------------


def send_return_key(key_type: str = "enter") -> str:
    """Send Return (Enter / Ctrl+Enter / Super+Enter) via the first working tool."""
    if key_type not in ("enter", "ctrl_enter", "cmd_enter"):
        raise PasteError(f"Unknown auto-submit key: {key_type}")

    # Each entry maps key type -> (wtype args, dotool sequence, ydotool symbolic, ydotool raw, xdotool combo)
    combos = {
        "enter": (
            ["-k", "Return"],
            "enter",
            "enter",
            ["key", "28:1", "28:0"],
            "Return",
        ),
        "ctrl_enter": (
            ["-M", "ctrl", "-k", "Return", "-m", "ctrl"],
            "ctrl+enter",
            "ctrl+enter",
            ["key", "29:1", "28:1", "28:0", "29:0"],
            "ctrl+Return",
        ),
        "cmd_enter": (
            ["-M", "logo", "-k", "Return", "-m", "logo"],
            "super+enter",
            "super+enter",
            ["key", "125:1", "28:1", "28:0", "125:0"],
            "super+Return",
        ),
    }
    wtype_args, dotool_seq, yd_sym, yd_raw, xdo_combo = combos[key_type]

    runners: list[tuple[str, Callable[[], None]]] = []
    if is_wayland():
        if not is_kde_wayland() and not is_gnome_wayland() and is_tool_available("wtype"):
            runners.append(
                ("wtype", lambda: _check(_run_tool(["wtype", *wtype_args], timeout=15.0), "wtype"))
            )
        if is_tool_available("dotool"):
            runners.append(("dotool", lambda: _dotool_key(dotool_seq)))
    elif is_tool_available("xdotool"):
        runners.append(
            (
                "xdotool",
                lambda: _check(
                    _run_tool(["xdotool", "key", "--clearmodifiers", xdo_combo], timeout=15.0),
                    "xdotool",
                ),
            )
        )
    if is_tool_available("ydotool"):
        def _yd() -> None:
            syntax = detect_ydotool_key_syntax()
            args = yd_sym if syntax == YDOTOOL_SYMBOLIC else yd_raw
            _check(_run_ydotool([*args], timeout=15.0), "ydotool", ydotool=True)

        runners.append(("ydotool", _yd))
    if xtest_available():
        xtest_mods = {"enter": (), "ctrl_enter": ("ctrl",), "cmd_enter": ("super",)}[key_type]
        runners.append(
            (
                "xtest",
                lambda mods=xtest_mods: inject_xtest_key_combo(mods, "Return", hold_ms=50),
            )
        )

    last_error: str | None = None
    for name, run in runners:
        try:
            run()
            return name
        except (PasteError, OSError, subprocess.TimeoutExpired) as exc:
            last_error = f"{name}: {exc}"
            log.warning("Could not send auto-submit key with %s: %s", name, exc)
    raise PasteError(last_error or "No tool available to send the auto-submit key")


def _check(proc: subprocess.CompletedProcess, name: str, *, ydotool: bool = False) -> None:
    if proc.returncode != 0:
        raise PasteError(_ydotool_error(proc) if ydotool else _tool_error(name, proc))


# --------------------------------------------------------------------------
# External script + direct paste
# --------------------------------------------------------------------------


def paste_via_external_script(text: str, script_path: str) -> None:
    log.info("Pasting via external script: %s", script_path)
    if not script_path:
        raise PasteError("External script path is not configured")
    try:
        # Do not capture stdio: wl-copy-like helpers may fork a background
        # daemon that inherits the pipes and would keep us waiting.
        proc = subprocess.run(
            [script_path, text],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PasteError(f"Failed to execute external script '{script_path}': {exc}") from exc
    if proc.returncode != 0:
        raise PasteError(f"External script '{script_path}' failed with exit code {proc.returncode}")


def paste_direct(text: str, typing_tool: str = "auto") -> str:
    return try_direct_typing_linux(text, typing_tool)


# --------------------------------------------------------------------------
# Clipboard paste orchestration
# --------------------------------------------------------------------------

_PASTE_METHOD_LABELS = {
    "ctrl_v": "Ctrl+V",
    "ctrl_shift_v": "Ctrl+Shift+V",
    "shift_insert": "Shift+Insert",
}


def paste_via_clipboard(
    text: str,
    clipboard: ClipboardBackend,
    method: str,
    delay_before_ms: int,
    delay_after_ms: int,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Save clipboard, write ``text``, send the paste chord, restore.

    Returns the key-chord tool used.  Raises :class:`PasteError` after
    restoring the clipboard if the chord could not be sent.
    """
    try:
        saved = clipboard.snapshot()
    except Exception as exc:  # noqa: BLE001 - clipboard read is best-effort
        log.warning("Could not read the clipboard before pasting: %s", exc)
        saved = None

    # Shift+Insert reads PRIMARY in many terminals (kitty, Ghostty, Alacritty,
    # foot, xterm, VTE/GNOME Terminal) and the clipboard in GUI apps, so put
    # the transcript on both.  Only for Shift+Insert: Ctrl+V never reads
    # PRIMARY and writing it would replace the user's highlighted text.
    primary_written = False
    saved_primary: str | None = None
    if method == "shift_insert":
        try:
            saved_primary = clipboard.read_primary()
        except Exception as exc:  # noqa: BLE001
            log.debug("No primary selection to save: %s", exc)
            saved_primary = None
        try:
            clipboard.write_primary(text)
            primary_written = True
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not put the transcript on the primary selection: %s", exc)

    try:
        # Mark the temporary transcript as sensitive so clipboard managers
        # such as Klipper do not keep it in history; the user's saved
        # clipboard is restored with a normal (non-sensitive) write below.
        clipboard.write_text(text, sensitive=True)
    except Exception as exc:
        if primary_written:
            try:
                clipboard.restore_primary(saved_primary)
            except Exception as restore_exc:  # noqa: BLE001
                log.warning("Failed to restore the primary selection: %s", restore_exc)
        raise PasteError(str(exc)) from exc

    sleep(delay_before_ms / 1000.0)

    chord_error: PasteError | None = None
    tool: str | None = None
    try:
        tool = try_send_key_combo_linux(method)
        if tool is None:
            chord_error = PasteError(_no_tool_message(method))
    except Exception as exc:  # noqa: BLE001
        chord_error = exc if isinstance(exc, PasteError) else PasteError(str(exc))

    # Always wait and restore, even when the chord failed (Handy does this so
    # the transcript is never left sitting on the clipboard).
    sleep(delay_after_ms / 1000.0)
    try:
        clipboard.restore(saved)
    except Exception as exc:  # noqa: BLE001
        log.warning("Failed to restore the clipboard: %s", exc)
    if primary_written:
        try:
            clipboard.restore_primary(saved_primary)
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to restore the primary selection: %s", exc)

    if chord_error is not None:
        raise chord_error
    assert tool is not None
    return tool


def _no_tool_message(method: str) -> str:
    combo = _PASTE_METHOD_LABELS.get(method, method)
    where = "KDE Wayland" if is_kde_wayland() else ("Wayland" if is_wayland() else "X11")
    if where == "KDE Wayland":
        hint = (
            "Install dotool or ydotool (or use Direct typing with kwtype), or make "
            "sure an X11/XWayland display (DISPLAY) with libX11 and libXtst is "
            "available for the XTest fallback Handy uses via enigo."
        )
    elif where == "Wayland":
        hint = (
            "Install wtype, dotool or ydotool, or provide an X11/XWayland display "
            "with libX11 and libXtst for the XTest fallback."
        )
    else:
        hint = "Install xdotool or ydotool, or make sure libX11 and libXtst are installed."
    return f"No tool available to send {combo} on {where}. {hint}"


@dataclass
class PasteResult:
    status: str  # "pasted" | "skipped" | "failed"
    method: str
    text: str
    tool: str | None = None
    error: str | None = None
    warning: str | None = None


_paste_lock = threading.Lock()


def paste(
    text: str,
    settings: dict,
    clipboard: ClipboardBackend,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> PasteResult:
    """Paste ``text`` into the focused app according to ``settings``.

    Runs on a worker thread; serialized so overlapping pastes cannot restore
    each other's transcript.  Never raises for ordinary paste failures — the
    failure is reported in :class:`PasteResult`.
    """
    with _paste_lock:
        method = str(settings.get("paste_method") or "shift_insert")
        text_out = f"{text} " if settings.get("append_trailing_space") else text
        status = "skipped"
        tool: str | None = None
        error: str | None = None
        warning: str | None = None

        if method == "none":
            log.info("Paste method is 'none' — skipping paste")
        elif method == "direct":
            try:
                tool = paste_direct(text_out, str(settings.get("typing_tool") or "auto"))
                status = "pasted"
            except Exception as exc:  # noqa: BLE001
                status, error = "failed", str(exc)
        elif method in _PASTE_METHOD_LABELS:
            try:
                tool = paste_via_clipboard(
                    text_out,
                    clipboard,
                    method,
                    int(settings.get("paste_delay_ms", 60)),
                    int(settings.get("paste_delay_after_ms", 500)),
                    sleep=sleep,
                )
                status = "pasted"
            except Exception as exc:  # noqa: BLE001
                status, error = "failed", str(exc)
        elif method == "external_script":
            try:
                paste_via_external_script(text_out, str(settings.get("external_script_path") or ""))
                tool = "external_script"
                status = "pasted"
            except Exception as exc:  # noqa: BLE001
                status, error = "failed", str(exc)
        else:
            status, error = "failed", f"Unknown paste method: {method}"

        # Auto-submit only makes sense after something was pasted.
        if status == "pasted" and settings.get("auto_submit") and method != "none":
            sleep(AUTO_SUBMIT_DELAY)
            try:
                send_return_key(str(settings.get("auto_submit_key") or "enter"))
            except Exception as exc:  # noqa: BLE001
                warning = f"Paste succeeded, but auto-submit failed: {exc}"
                log.warning(warning)

        # Optionally leave the transcript on the clipboard after pasting.
        if settings.get("clipboard_handling") == "copy_to_clipboard":
            try:
                clipboard.write_text(text_out)
            except Exception as exc:  # noqa: BLE001
                if status != "failed":
                    status, error = "failed", f"Could not copy to clipboard: {exc}"

        if status == "failed":
            log.warning("Paste failed (%s): %s", method, error)
        else:
            log.info("Paste %s with method %s%s", status, method, f" via {tool}" if tool else "")
        return PasteResult(status=status, method=method, text=text_out, tool=tool, error=error, warning=warning)
