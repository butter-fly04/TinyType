"""Single-instance command forwarding over a Unix socket.

Handy uses Tauri's single-instance plugin so that running ``handy
--toggle-transcription`` from a desktop-environment shortcut forwards the flag
to the already-running app (or starts it).  On Wayland global shortcuts belong
to the desktop environment, so this CLI/socket path *is* the shortcut
mechanism.  TinyType implements the same idea with a small line-delimited JSON
protocol on a private Unix socket.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import socket
import threading
from pathlib import Path
from typing import Callable, Sequence

log = logging.getLogger("tinytype.single_instance")

MAX_REQUEST_BYTES = 256 * 1024


def runtime_dir() -> Path:
    """Per-user runtime directory for the socket."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base and os.path.isdir(base):
        return Path(base) / "tinytype"
    return Path("/tmp") / f"tinytype-{os.getuid()}"


def socket_path() -> Path:
    return runtime_dir() / "tinytype.sock"


def _connect(path: Path, timeout: float) -> socket.socket | None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
        return sock
    except OSError:
        sock.close()
        return None


def send_command(
    argv: Sequence[str], path: str | Path | None = None, timeout: float = 2.0
) -> bool:
    """Forward ``argv`` to the running instance.

    Returns ``True`` when a running instance accepted the command and
    acknowledged it, ``False`` when no instance is listening (or it did not
    answer).
    """
    path = Path(path) if path is not None else socket_path()
    sock = _connect(path, timeout)
    if sock is None:
        return False
    try:
        payload = json.dumps({"argv": [str(a) for a in argv]}) + "\n"
        sock.sendall(payload.encode("utf-8"))
        data = b""
        while b"\n" not in data and len(data) < 64 * 1024:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        try:
            reply = json.loads(data.split(b"\n", 1)[0].decode("utf-8")) if data.strip() else {}
        except (ValueError, UnicodeDecodeError):
            reply = {}
        return bool(reply.get("ok", False))
    except OSError as exc:
        log.debug("Failed to send command to %s: %s", path, exc)
        return False
    finally:
        sock.close()


class CommandServer:
    """Background Unix-socket server that delivers ``argv`` to a callback.

    The callback runs on the server thread; it should only enqueue work (the
    Qt app uses a thread-safe queue drained by a QTimer on the GUI thread).
    """

    def __init__(
        self,
        callback: Callable[[list[str]], None],
        path: str | Path | None = None,
        on_error: Callable[[str], None] | None = None,
    ):
        self.path = Path(path) if path is not None else socket_path()
        self._callback = callback
        self._on_error = on_error
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._inode: int | None = None
        self._started = threading.Event()

    def start(self) -> bool:
        """Try to become the primary instance. Returns False if one already runs."""
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            self._fail(f"cannot create runtime directory {self.path.parent}: {exc}")
            return False
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass

        # A leftover socket from a crashed process is stale if nobody accepts
        # connections on it; remove it. If a live instance answers, back off.
        if self.path.exists():
            if _connect(self.path, 0.3) is not None:
                return False
            try:
                self.path.unlink()
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    log.warning("Could not remove stale socket %s: %s", self.path, exc)

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(self.path))
        except OSError as exc:
            sock.close()
            if exc.errno == errno.EADDRINUSE:
                # Lost a race with another instance starting simultaneously.
                return False
            self._fail(f"cannot bind {self.path}: {exc}")
            return False
        try:
            os.chmod(self.path, 0o600)
            self._inode = self.path.stat().st_ino
            sock.listen(8)
            sock.settimeout(0.2)
        except OSError as exc:
            sock.close()
            self._unlink_own_socket()
            self._fail(f"cannot listen on {self.path}: {exc}")
            return False

        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, name="tinytype-socket", daemon=True)
        self._thread.start()
        return True

    def _fail(self, message: str) -> None:
        log.error(message)
        if self._on_error is not None:
            try:
                self._on_error(message)
            except Exception:  # noqa: BLE001
                pass

    def _serve(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle(conn)
            except Exception as exc:  # noqa: BLE001 - never kill the accept loop
                log.warning("Error handling single-instance request: %s", exc)
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(1.0)
        data = b""
        while b"\n" not in data and len(data) < MAX_REQUEST_BYTES:
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            data += chunk
        reply: dict
        try:
            request = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
            raw_argv = request.get("argv", [])
            if not isinstance(raw_argv, list):
                raise ValueError("argv must be a list")
            argv = [str(a) for a in raw_argv]
        except (ValueError, UnicodeDecodeError, AttributeError) as exc:
            reply = {"ok": False, "error": f"invalid request: {exc}"}
        else:
            try:
                self._callback(argv)
                reply = {"ok": True}
            except Exception as exc:  # noqa: BLE001
                reply = {"ok": False, "error": str(exc)}
        try:
            conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
        except OSError:
            pass

    def _unlink_own_socket(self) -> None:
        try:
            if self._inode is not None and self.path.exists():
                if self.path.stat().st_ino == self._inode:
                    self.path.unlink()
        except OSError:
            pass

    def stop(self) -> None:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._unlink_own_socket()
        self._inode = None

    def __enter__(self) -> "CommandServer":
        if not self.start():
            raise RuntimeError("another TinyType instance is already listening")
        return self

    def __exit__(self, *exc) -> None:
        self.stop()
