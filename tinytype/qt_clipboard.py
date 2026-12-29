"""Clipboard backend for X11 using Qt's ``QClipboard``.

On Wayland an unfocused app cannot reliably talk to the regular clipboard, so
TinyType uses :class:`tinytype.paste.WaylandClipboard` there (``wl-copy`` /
``wl-paste``), matching Handy.  On X11 ``QClipboard`` is the natural owner of
both the CLIPBOARD and PRIMARY selections.

The paste worker runs on a background thread, while Qt clipboard objects may
only be used on the GUI thread, so :class:`QtClipboardBridge` forwards calls to
the main thread through a queue drained by a timer and blocks the worker until
the result is ready.
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

from PySide6.QtCore import QByteArray, QMimeData, QObject, QTimer
from PySide6.QtGui import QClipboard, QGuiApplication

from .paste import ClipboardSnapshot

log = logging.getLogger("tinytype.qt_clipboard")


class QtClipboardSnapshot(ClipboardSnapshot):
    """Clipboard snapshot preserving every MIME type Qt reports."""

    def __init__(self, formats: list[tuple[str, bytes]], mime: str, data: bytes, is_text: bool):
        super().__init__(mime=mime, data=data, is_text=is_text)
        self.formats = formats


class QtClipboardBridge(QObject):
    """Run callables on the Qt GUI thread from worker threads."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._owner = threading.current_thread()
        self._requests: queue.Queue = queue.Queue()
        self._timer = QTimer(self)
        self._timer.setInterval(5)
        self._timer.timeout.connect(self._drain)
        self._timer.start()

    def call(self, fn: Callable, timeout: float = 5.0):
        if threading.current_thread() is self._owner:
            return fn()
        done = threading.Event()
        box: dict = {}

        def run() -> None:
            try:
                box["result"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised in caller
                box["error"] = exc
            finally:
                done.set()

        self._requests.put(run)
        if not done.wait(timeout):
            raise TimeoutError("Timed out waiting for the Qt GUI thread to handle a clipboard request")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def _drain(self) -> None:
        for _ in range(64):
            try:
                run = self._requests.get_nowait()
            except queue.Empty:
                return
            try:
                run()
            except Exception as exc:  # noqa: BLE001 - keep the timer alive
                log.warning("Clipboard request failed on GUI thread: %s", exc)

    def stop(self) -> None:
        self._timer.stop()


def _clipboard() -> QClipboard:
    cb = QGuiApplication.clipboard()
    if cb is None:  # pragma: no cover - only without a QGuiApplication
        raise RuntimeError("Qt clipboard is not available (no QGuiApplication)")
    return cb


class QtClipboard:
    """X11 clipboard + PRIMARY selection via Qt."""

    def __init__(self, bridge: QtClipboardBridge | None = None):
        if bridge is None:
            # Direct (GUI-thread) usage; worker-thread usage needs a bridge.
            bridge = QtClipboardBridge()
        self.bridge = bridge

    def snapshot(self) -> ClipboardSnapshot | None:
        def read():
            cb = _clipboard()
            md = cb.mimeData(QClipboard.Mode.Clipboard)
            if md is None:
                return None
            formats = [(fmt, bytes(md.data(fmt))) for fmt in md.formats()]
            if not formats:
                return None
            text_mime = None
            for fmt in ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING"):
                if any(name == fmt for name, _ in formats):
                    text_mime = fmt
                    break
            if text_mime is None:
                text_mime = next((name for name, _ in formats if name.startswith("text/plain")), None)
            if text_mime is not None:
                data = next(value for name, value in formats if name == text_mime)
                return QtClipboardSnapshot(formats, text_mime, data, True)
            mime, data = formats[0]
            return QtClipboardSnapshot(formats, mime, data, False)

        return self.bridge.call(read)

    def restore(self, snapshot: ClipboardSnapshot | None) -> None:
        def write():
            cb = _clipboard()
            if snapshot is None:
                cb.clear(QClipboard.Mode.Clipboard)
                return
            md = QMimeData()
            formats = getattr(snapshot, "formats", None)
            if formats is None:
                formats = [(snapshot.mime, snapshot.data)]
            for mime, data in formats:
                md.setData(mime, QByteArray(data))
            cb.setMimeData(md, QClipboard.Mode.Clipboard)

        self.bridge.call(write)

    def write_text(self, text: str, *, sensitive: bool = False) -> None:
        def write():
            cb = _clipboard()
            if not sensitive:
                cb.setText(text, QClipboard.Mode.Clipboard)
                return
            md = QMimeData()
            md.setText(text)
            md.setData("x-kde-passwordManagerHint", QByteArray(b"secret"))
            cb.setMimeData(md, QClipboard.Mode.Clipboard)

        self.bridge.call(write)

    def clear(self) -> None:
        self.bridge.call(lambda: _clipboard().clear(QClipboard.Mode.Clipboard))

    # -- PRIMARY selection -------------------------------------------------
    def read_primary(self) -> str | None:
        def read():
            text = _clipboard().text(QClipboard.Mode.Selection)
            return text if text else None

        return self.bridge.call(read)

    def write_primary(self, text: str) -> None:
        self.bridge.call(lambda: _clipboard().setText(text, QClipboard.Mode.Selection))

    def clear_primary(self) -> None:
        self.bridge.call(lambda: _clipboard().clear(QClipboard.Mode.Selection))
