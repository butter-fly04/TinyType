"""Download TinyASR models from Hugging Face.

Models are listed under the ``models/`` folder of
https://huggingface.co/TelegramMessenger/TinyASR and saved to the standard
XDG data directory (``~/.local/share/tinytype/models`` by default).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .config import VERSION, models_dir
from .models import format_size

log = logging.getLogger("tinytype.downloads")

HF_REPO = "TelegramMessenger/TinyASR"
HF_TREE_URL = (
    f"https://huggingface.co/api/models/{HF_REPO}/tree/main/models"
    "?recursive=true&expand=false"
)
HF_RESOLVE_BASE = f"https://huggingface.co/{HF_REPO}/resolve/main/models"
MODEL_SUFFIXES = (".tzf", ".tzf.gz")
# Smaller reads keep progress smooth and avoid socket timeouts on slow links.
CHUNK_SIZE = 64 * 1024

# Built-in fallback list (used when the Hugging Face tree API cannot be
# reached). The remote list is preferred so new models appear automatically.
FALLBACK_MODEL_NAMES = (
    "am.tzf.gz",
    "ar.tzf.gz",
    "be.tzf.gz",
    "bg-sr-hr-bs-sl-mk.tzf.gz",
    "bn.tzf.gz",
    "el.tzf.gz",
    "en-es-it-pt.tzf.gz",
    "en-fa.tzf.gz",
    "en-km.tzf.gz",
    "en-ru-uk.tzf.gz",
    "fa.tzf.gz",
    "fr-de.tzf.gz",
    "gu-bn-pa-si-or-as.tzf.gz",
    "he.tzf.gz",
    "hi-mr-ur.tzf.gz",
    "hu-fi-et.tzf.gz",
    "id-ms.tzf.gz",
    "ja.tzf.gz",
    "ka-hy.tzf.gz",
    "kk-ky.tzf.gz",
    "ko.tzf.gz",
    "ku.tzf.gz",
    "lt-lv.tzf.gz",
    "mn.tzf.gz",
    "my.tzf.gz",
    "nl-sv-no-da-is-af.tzf.gz",
    "pl-cs-sk.tzf.gz",
    "ro-sq.tzf.gz",
    "ta-te-kn-ml.tzf.gz",
    "tg.tzf.gz",
    "th-lo.tzf.gz",
    "tk.tzf.gz",
    "tr-az.tzf.gz",
    "tt-ba.tzf.gz",
    "uz.tzf.gz",
    "vi.tzf.gz",
    "yue.tzf.gz",
    "zh.tzf.gz",
)


class DownloadError(RuntimeError):
    """A model download failed or the downloaded file was invalid."""


class DownloadCancelled(DownloadError):
    """A model download was cancelled by the user."""


def model_url(name: str) -> str:
    return f"{HF_RESOLVE_BASE}/{urllib.parse.quote(name)}"


def validate_model_name(name: str) -> str:
    name = str(name).strip()
    if (
        not name
        or name in (".", "..")
        or name.startswith(".")
        or Path(name).name != name
        or "/" in name
        or "\\" in name
        or not name.lower().endswith(MODEL_SUFFIXES)
    ):
        raise DownloadError(f"Invalid model file name: {name!r}")
    return name


def _entry(name: str, size_bytes: int = 0, sha256: str = "") -> dict:
    size_bytes = max(0, int(size_bytes or 0))
    return {
        "name": name,
        "size_bytes": size_bytes,
        "size_label": format_size(size_bytes) if size_bytes else "—",
        "sha256": str(sha256 or ""),
        "url": model_url(name),
    }


def fallback_catalog() -> list[dict]:
    return [_entry(name) for name in sorted(FALLBACK_MODEL_NAMES)]


def fetch_catalog(
    *,
    urlopen: Callable | None = None,
    timeout: float = 15.0,
) -> list[dict]:
    """Fetch the list of downloadable models from Hugging Face."""
    opener = urlopen or urllib.request.urlopen
    request = urllib.request.Request(
        HF_TREE_URL,
        headers={"User-Agent": f"TinyType/{VERSION}", "Accept": "application/json"},
    )
    response = opener(request, timeout=timeout)
    try:
        raw = response.read()
    finally:
        close = getattr(response, "close", None)
        if close is not None:
            close()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    data = json.loads(raw)
    if not isinstance(data, list):
        raise DownloadError("Unexpected response from Hugging Face")

    entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict) or item.get("type") != "file":
            continue
        path = str(item.get("path") or "")
        parts = [p for p in path.split("/") if p]
        if not parts:
            continue
        name = parts[-1]
        if not name.lower().endswith(MODEL_SUFFIXES):
            continue
        if len(parts) > 1 and parts[0] != "models":
            continue
        try:
            validate_model_name(name)
        except DownloadError:
            continue
        lfs = item.get("lfs") if isinstance(item.get("lfs"), dict) else {}
        size = int(lfs.get("size") or item.get("size") or 0)
        sha = str(lfs.get("oid") or "")
        if len(sha) != 64:
            sha = ""
        entries.append(_entry(name, size, sha))
    entries.sort(key=lambda entry: entry["name"].lower())
    if not entries:
        raise DownloadError("No TinyASR models found on Hugging Face")
    return entries


def installed_model_names(dest_dir: str | Path | None = None) -> list[str]:
    directory = Path(dest_dir) if dest_dir is not None else models_dir()
    try:
        names = [
            p.name
            for p in directory.iterdir()
            if p.is_file() and p.stat().st_size > 0 and p.name.lower().endswith(MODEL_SUFFIXES)
        ]
    except OSError:
        return []
    return sorted(names)


def download_model(
    name: str,
    *,
    dest_dir: str | Path | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    urlopen: Callable | None = None,
    timeout: float = 30.0,
    expected_size: int = 0,
    expected_sha256: str = "",
    overwrite: bool = False,
) -> Path:
    """Download one model file atomically (``.part`` then rename).

    Returns the final path. An existing non-empty file is left alone unless
    ``overwrite`` is true. ``progress`` is called as ``(downloaded, total)``
    with ``total`` set to 0 when the server does not report a size.
    """
    name = validate_model_name(name)
    directory = Path(dest_dir) if dest_dir is not None else models_dir()
    dest = directory / name
    if not overwrite:
        try:
            if dest.is_file() and dest.stat().st_size > 0:
                return dest
        except OSError:
            pass

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = dest.with_name(dest.name + ".part")
    opener = urlopen or urllib.request.urlopen
    url = model_url(name)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": f"TinyType/{VERSION}", "Accept": "*/*"},
    )
    partial_written = False
    try:
        response = opener(request, timeout=timeout)
        try:
            headers = getattr(response, "headers", None) or {}
            try:
                total = int(headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            if total <= 0 and expected_size:
                total = int(expected_size)
            hasher = hashlib.sha256() if expected_sha256 else None
            downloaded = 0
            if progress is not None:
                progress(0, total)
            with part.open("wb") as fh:
                partial_written = True
                while True:
                    if cancel is not None and cancel.is_set():
                        raise DownloadCancelled("Download cancelled")
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if hasher is not None:
                        hasher.update(chunk)
                    if progress is not None:
                        progress(downloaded, total)
        finally:
            close = getattr(response, "close", None)
            if close is not None:
                close()

        if expected_size and total and downloaded != expected_size:
            raise DownloadError(
                f"Downloaded size mismatch for {name}: expected {expected_size} bytes, got {downloaded}"
            )
        if hasher is not None and hasher.hexdigest().lower() != expected_sha256.strip().lower():
            raise DownloadError(f"SHA-256 verification failed for {name}")
        os.replace(part, dest)
        log.info("Downloaded model %s (%d bytes) to %s", name, downloaded, dest)
        return dest
    except BaseException:
        if partial_written or part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        raise
