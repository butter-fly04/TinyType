"""Microphone capture with ``arecord`` (16 kHz mono signed 16-bit PCM)."""

from __future__ import annotations

import array
import math
import os
import shutil
import signal
import subprocess
import threading
import time
import wave
from pathlib import Path

from .config import data_dir

SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # S16_LE mono
MIN_SPEECH_BYTES = BYTES_PER_SECOND // 5  # ignore recordings shorter than 0.2 s
MAX_RECORDING_SECONDS = 300.0  # tinyasr's streaming limit; also a safety net


def recordings_dir() -> Path:
    return data_dir() / "recordings"


def write_wav(path: str | Path, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)


def read_wav_pcm(path: str | Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"expected mono 16-bit WAV: {path}")
        return w.readframes(w.getnframes()), w.getframerate()


def pcm_duration(pcm: bytes) -> float:
    return len(pcm) / BYTES_PER_SECOND


def _rms_level(chunk: bytes) -> float:
    """Rough 0..1 level from a chunk of S16_LE samples, for the UI meter."""
    samples = array.array("h")
    samples.frombytes(chunk[: len(chunk) - (len(chunk) % 2)])
    if not samples:
        return 0.0
    # Energy is dominated by recent audio; use the whole small chunk.
    total = 0
    for value in samples:
        total += value * value
    rms = math.sqrt(total / len(samples))
    return min(1.0, rms / 8000.0)


class Recorder:
    """Start/stop a single microphone recording.

    ``start()`` spawns ``arecord`` in its own process group and reads raw PCM
    on a background thread so the Qt GUI thread never blocks.  ``stop()``
    interrupts arecord, joins the readers and returns the captured PCM.
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._err_reader: threading.Thread | None = None
        self._pcm = bytearray()
        self._lock = threading.Lock()
        self._level = 0.0
        self._stderr = bytearray()
        self._started_at = 0.0
        self._error: str | None = None

    # ----------------------------------------------------------- properties
    @property
    def active(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    @property
    def duration(self) -> float:
        with self._lock:
            return len(self._pcm) / BYTES_PER_SECOND

    @property
    def level(self) -> float:
        return self._level

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def peak_bytes(self) -> int:
        with self._lock:
            return len(self._pcm)

    # -------------------------------------------------------------- control
    def start(self) -> None:
        if self._proc is not None:
            raise RuntimeError("recording already in progress")
        exe = shutil.which("arecord")
        if not exe:
            raise RuntimeError("arecord not found (install alsa-utils / alsa-utils-tools)")
        cmd = [
            exe,
            "-q",
            "-f",
            "S16_LE",
            "-r",
            str(SAMPLE_RATE),
            "-c",
            "1",
            "-t",
            "raw",
            "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise RuntimeError(f"Failed to start arecord: {exc}") from exc
        self._proc = proc
        self._pcm = bytearray()
        self._stderr = bytearray()
        self._level = 0.0
        self._error = None
        self._started_at = time.monotonic()
        self._reader = threading.Thread(target=self._read_stdout, args=(proc,), name="tinytype-rec-pcm", daemon=True)
        self._err_reader = threading.Thread(target=self._read_stderr, args=(proc,), name="tinytype-rec-err", daemon=True)
        self._reader.start()
        self._err_reader.start()

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                with self._lock:
                    self._pcm.extend(chunk)
                self._level = _rms_level(chunk)
        except (OSError, ValueError):
            pass

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(1024)
                if not chunk:
                    break
                if len(self._stderr) < 8192:
                    self._stderr.extend(chunk)
        except (OSError, ValueError):
            pass

    def check_exited(self) -> str | None:
        """Return an error message if arecord exited on its own, else None."""
        proc = self._proc
        if proc is None or proc.poll() is None:
            return None
        code = proc.returncode
        err = self._stderr.decode("utf-8", "replace").strip()
        msg = err or f"arecord exited unexpectedly (exit code {code})"
        self._error = msg
        return msg

    def stop(self) -> tuple[bytes, str | None]:
        """Stop recording. Returns (pcm_bytes, error_message_or_None)."""
        proc = self._proc
        if proc is None:
            return b"", self._error
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.send_signal(signal.SIGINT)
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        for thread in (self._reader, self._err_reader):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=1.0)
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        self._proc = None
        self._reader = None
        self._err_reader = None

        with self._lock:
            pcm = bytes(self._pcm)
        pcm = pcm[: len(pcm) - (len(pcm) % 2)]  # whole S16 samples only
        stderr = self._stderr.decode("utf-8", "replace").strip()
        rc = proc.returncode
        # SIGINT is how we stop arecord ourselves; treat 0, 130, 255 and
        # negative SIGINT as normal shutdown.
        normal = rc in (0, 130, 255, -signal.SIGINT)
        error: str | None = None
        if not normal and stderr:
            error = stderr
        elif not pcm and stderr:
            error = stderr
        elif not pcm and not normal:
            error = f"arecord exited with code {rc}"
        self._error = error
        return pcm, error
