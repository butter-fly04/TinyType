import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tinytype import downloads
from tinytype.config import models_dir


class FakeResponse:
    def __init__(self, data, headers=None):
        self.data = data if isinstance(data, bytes) else str(data).encode()
        self.headers = headers or {}
        self.pos = 0
        self.closed = False

    def read(self, n=-1):
        if n is None or n < 0:
            chunk = self.data[self.pos :]
            self.pos = len(self.data)
        else:
            chunk = self.data[self.pos : self.pos + n]
            self.pos += len(chunk)
        return chunk

    def close(self):
        self.closed = True


def test_models_dir_uses_xdg_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert models_dir() == tmp_path / "data" / "tinytype" / "models"


def test_fallback_catalog_has_models_and_urls():
    entries = downloads.fallback_catalog()
    names = [e["name"] for e in entries]
    assert len(entries) == len(downloads.FALLBACK_MODEL_NAMES)
    assert names == sorted(names)
    assert "en-ru-uk.tzf.gz" in names
    assert "silero_vad.onnx.gz" not in names
    assert "tinylid.bin.gz" not in names
    assert entries[0]["url"].startswith(
        "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/"
    )


@pytest.mark.parametrize(
    "name",
    ["", "..", "../x.tzf.gz", "a/b.tzf.gz", ".hidden.tzf.gz", "notes.txt", "x.tzf.gz/"],
)
def test_validate_model_name_rejects_unsafe_input(name):
    with pytest.raises(downloads.DownloadError):
        downloads.validate_model_name(name)


def test_validate_model_name_accepts_supported_models():
    assert downloads.validate_model_name("en-ru-uk.tzf.gz") == "en-ru-uk.tzf.gz"
    assert downloads.validate_model_name("bn.tzf") == "bn.tzf"


def test_fetch_catalog_parses_huggingface_tree():
    payload = [
        {
            "type": "file",
            "path": "models/en-ru-uk.tzf.gz",
            "size": 100,
            "lfs": {"size": 33400935, "oid": "a" * 64},
        },
        {"type": "file", "path": "models/silero_vad.onnx.gz", "size": 10},
        {"type": "directory", "path": "models/subdir"},
        {"type": "file", "path": "models/bn.tzf", "size": 555},
        {"type": "file", "path": "other/en.tzf.gz", "size": 999},
    ]
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        return FakeResponse(json.dumps(payload))

    entries = downloads.fetch_catalog(urlopen=fake_urlopen, timeout=1.0)
    assert seen["url"].startswith(
        "https://huggingface.co/api/models/TelegramMessenger/TinyASR/tree/main/models"
    )
    assert [e["name"] for e in entries] == ["bn.tzf", "en-ru-uk.tzf.gz"]
    big = entries[1]
    assert big["size_bytes"] == 33400935
    assert big["sha256"] == "a" * 64
    assert big["size_label"] == "31.9 MB"
    assert big["url"].endswith("/models/en-ru-uk.tzf.gz")
    assert entries[0]["sha256"] == ""
    assert entries[0]["size_label"] == "555 B"


def test_fetch_catalog_errors_on_empty_or_bad_payload():
    with pytest.raises(downloads.DownloadError):
        downloads.fetch_catalog(urlopen=lambda request, timeout=None: FakeResponse("[]"))
    with pytest.raises(downloads.DownloadError):
        downloads.fetch_catalog(urlopen=lambda request, timeout=None: FakeResponse("{}"))


def test_download_model_writes_atomically_with_progress(tmp_path):
    data = b"x" * (2 * 1024 * 1024 + 7)
    sha = hashlib.sha256(data).hexdigest()
    requests = []

    def fake_urlopen(request, timeout=None):
        requests.append((request.full_url, timeout, request.headers))
        return FakeResponse(data, {"Content-Length": str(len(data))})

    progress = []
    dest = tmp_path / "models"
    path = downloads.download_model(
        "en-ru-uk.tzf.gz",
        dest_dir=dest,
        progress=lambda done, total: progress.append((done, total)),
        expected_size=len(data),
        expected_sha256=sha,
        urlopen=fake_urlopen,
    )
    assert path == dest / "en-ru-uk.tzf.gz"
    assert path.read_bytes() == data
    assert not (dest / "en-ru-uk.tzf.gz.part").exists()
    assert requests[0][0].endswith("/resolve/main/models/en-ru-uk.tzf.gz")
    assert requests[0][1] == 30.0
    assert progress[0] == (0, len(data))
    assert progress[-1] == (len(data), len(data))
    assert [p[0] for p in progress] == sorted(p[0] for p in progress)


def test_download_model_skips_existing_file(tmp_path):
    dest = tmp_path / "models"
    dest.mkdir()
    existing = dest / "bn.tzf.gz"
    existing.write_bytes(b"already here")

    def fail_urlopen(*args, **kwargs):
        raise AssertionError("network should not be used")

    assert downloads.download_model("bn.tzf.gz", dest_dir=dest, urlopen=fail_urlopen) == existing
    assert existing.read_bytes() == b"already here"


def test_download_model_cancel_removes_partial(tmp_path):
    data = b"y" * (3 * 1024 * 1024)
    cancel = threading.Event()

    def fake_urlopen(request, timeout=None):
        return FakeResponse(data, {"Content-Length": str(len(data))})

    def progress(done, total):
        if done > 0:
            cancel.set()

    dest = tmp_path / "models"
    with pytest.raises(downloads.DownloadCancelled):
        downloads.download_model(
            "ja.tzf.gz", dest_dir=dest, cancel=cancel, progress=progress, urlopen=fake_urlopen
        )
    assert not (dest / "ja.tzf.gz").exists()
    assert not (dest / "ja.tzf.gz.part").exists()


def test_download_model_verifies_sha_and_size(tmp_path):
    data = b"hello world"
    dest = tmp_path / "models"

    def fake_urlopen(request, timeout=None):
        return FakeResponse(data, {"Content-Length": str(len(data))})

    with pytest.raises(downloads.DownloadError, match="SHA-256"):
        downloads.download_model(
            "bn.tzf.gz",
            dest_dir=dest,
            expected_sha256="0" * 64,
            urlopen=fake_urlopen,
        )
    assert not (dest / "bn.tzf.gz").exists()
    assert not (dest / "bn.tzf.gz.part").exists()

    with pytest.raises(downloads.DownloadError, match="size mismatch"):
        downloads.download_model(
            "bn.tzf.gz",
            dest_dir=dest,
            expected_size=len(data) + 100,
            urlopen=fake_urlopen,
        )
    assert not (dest / "bn.tzf.gz").exists()


def test_installed_model_names_lists_only_supported_files(tmp_path):
    directory = tmp_path / "models"
    directory.mkdir()
    (directory / "b.tzf.gz").write_bytes(b"x")
    (directory / "a.tzf").write_bytes(b"x")
    (directory / "empty.tzf.gz").write_bytes(b"")
    (directory / "tokens.txt").write_text("x")
    (directory / "nested").mkdir()
    (directory / "nested" / "c.tzf.gz").write_bytes(b"x")
    assert downloads.installed_model_names(directory) == ["a.tzf", "b.tzf.gz"]
    assert downloads.installed_model_names(tmp_path / "missing") == []


def test_fetch_and_download_through_real_http_with_redirect(tmp_path, monkeypatch):
    payload = b"tinyasr model data" * 5000
    sha = hashlib.sha256(payload).hexdigest()
    tree = json.dumps(
        [
            {
                "type": "file",
                "path": "models/local.tzf.gz",
                "size": len(payload),
            }
        ]
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            if self.path == "/api/tree":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(tree)))
                self.end_headers()
                self.wfile.write(tree)
            elif self.path == "/models/local.tzf.gz":
                # Mimic Hugging Face's redirect to its CDN.
                self.send_response(302)
                self.send_header("Location", "/cdn/local.tzf.gz")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/cdn/local.tzf.gz":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(downloads, "HF_TREE_URL", base + "/api/tree")
        monkeypatch.setattr(downloads, "HF_RESOLVE_BASE", base + "/models")
        entries = downloads.fetch_catalog(timeout=5)
        assert len(entries) == 1
        entry = entries[0]
        assert entry["name"] == "local.tzf.gz"
        assert entry["size_bytes"] == len(payload)
        assert entry["url"] == base + "/models/local.tzf.gz"
        path = downloads.download_model(
            entry["name"],
            dest_dir=tmp_path / "models",
            expected_size=entry["size_bytes"],
            expected_sha256=sha,
            timeout=5,
        )
        assert path.read_bytes() == payload
        assert downloads.installed_model_names(tmp_path / "models") == ["local.tzf.gz"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
