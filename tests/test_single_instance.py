import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinytype import single_instance as SI


def wait_for(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_runtime_dir_prefers_xdg_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert SI.runtime_dir() == tmp_path / "tinytype"
    assert SI.socket_path() == tmp_path / "tinytype" / "tinytype.sock"


def test_runtime_dir_fallback_is_per_user(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert SI.runtime_dir() == Path("/tmp") / f"tinytype-{os.getuid()}"


def test_forward_commands_and_single_owner(tmp_path):
    sock_path = tmp_path / "run" / "tinytype.sock"
    received = []

    def on_command(argv):
        assert threading.current_thread().name == "tinytype-socket"
        received.append(argv)

    server = SI.CommandServer(on_command, path=sock_path)
    assert server.start() is True
    try:
        mode = sock_path.stat().st_mode & 0o777
        assert mode == 0o600
        assert (sock_path.parent.stat().st_mode & 0o777) == 0o700

        # No instance case.
        assert SI.send_command(["--cancel"], path=tmp_path / "missing.sock", timeout=0.2) is False

        assert SI.send_command(["--toggle-transcription"], path=sock_path) is True
        assert SI.send_command(["--cancel"], path=sock_path) is True
        assert SI.send_command([], path=sock_path) is True
        assert wait_for(lambda: len(received) == 3)
        assert received == [["--toggle-transcription"], ["--cancel"], []]

        # A second server must refuse to start while the first is alive.
        second = SI.CommandServer(lambda argv: None, path=sock_path)
        assert second.start() is False
        # And the original still works.
        assert SI.send_command(["--toggle-transcription"], path=sock_path) is True
        assert wait_for(lambda: len(received) == 4)
    finally:
        server.stop()
    assert not sock_path.exists()
    assert SI.send_command(["--cancel"], path=sock_path, timeout=0.2) is False


def test_stale_socket_is_replaced(tmp_path):
    sock_path = tmp_path / "tinytype.sock"
    sock_path.write_text("stale leftover")
    received = []
    server = SI.CommandServer(lambda argv: received.append(argv), path=sock_path)
    assert server.start() is True
    try:
        assert SI.send_command(["--toggle-transcription"], path=sock_path) is True
        assert wait_for(lambda: received == [["--toggle-transcription"]])
    finally:
        server.stop()


def test_invalid_request_gets_error_reply_but_server_survives(tmp_path):
    import socket

    sock_path = tmp_path / "tinytype.sock"
    received = []
    server = SI.CommandServer(lambda argv: received.append(argv), path=sock_path)
    assert server.start() is True
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect(str(sock_path))
        s.sendall(b"not json\n")
        reply = s.recv(1024).decode()
        s.close()
        assert '"ok": false' in reply

        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect(str(sock_path))
        s.sendall(b'{"argv": [1, "--cancel"]}\n')
        reply = s.recv(1024).decode()
        s.close()
        assert '"ok": true' in reply
        assert wait_for(lambda: received == [["1", "--cancel"]])
    finally:
        server.stop()


def test_callback_exception_is_reported_not_fatal(tmp_path):
    sock_path = tmp_path / "tinytype.sock"

    def bad(argv):
        raise RuntimeError("boom")

    server = SI.CommandServer(bad, path=sock_path)
    assert server.start() is True
    try:
        assert SI.send_command(["--cancel"], path=sock_path) is False
    finally:
        server.stop()
    assert not sock_path.exists()


def test_context_manager_and_restart_on_same_path(tmp_path):
    sock_path = tmp_path / "tinytype.sock"
    with SI.CommandServer(lambda argv: None, path=sock_path):
        assert sock_path.exists()
    assert not sock_path.exists()
    # Can be bound again immediately after stop.
    with SI.CommandServer(lambda argv: None, path=sock_path):
        assert SI.send_command([], path=sock_path) is True
