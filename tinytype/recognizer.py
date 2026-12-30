"""ASR engines: TinyASR plus Sherpa ONNX Zipformer / Whisper.

The Sherpa helper functions are ported from Local-ASR's ``transcribe_bangla.py``
and ``asr_worker.py`` (same model layouts).  Models are loaded lazily and the
last used one is kept alive between dictations.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from pathlib import Path
from typing import Callable

from . import models

SAMPLE_RATE = 16000
MAX_CHUNK_SECONDS = 20.0  # Sherpa zipformer model cards recommend <= ~20 s per decode


class RecognizerError(RuntimeError):
    pass


def _trim_native_heap() -> None:
    """Return freed native model pages to the OS after unloading.

    TinyASR and Sherpa free their model weights with ``free()``.  glibc often
    keeps the freed arena resident, so RSS stays high until the allocator is
    asked to release pages.  ``malloc_trim(0)`` makes the unload setting
    actually reduce CPU memory usage on Linux; ignore platforms without it.
    """
    if not sys.platform.startswith("linux"):
        return
    try:
        trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        if trim is not None:
            trim(0)
    except (OSError, AttributeError):
        pass


# --------------------------------------------------------------------------
# Sherpa helpers (ported from Local-ASR)
# --------------------------------------------------------------------------


def _require_sherpa():
    try:
        import sherpa_onnx  # type: ignore
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RecognizerError(
            "sherpa-onnx is not installed. Install it with: pip install sherpa-onnx"
        ) from exc
    return sherpa_onnx


def _sherpa_files(model_dir: Path) -> tuple[Path, Path, Path, Path]:
    files = models.find_sherpa_files(model_dir)
    if files is None:
        raise RecognizerError(
            f"no complete Sherpa transducer model found in {model_dir} "
            "(need encoder*.onnx, decoder*.onnx, joiner*.onnx and tokens.txt)"
        )
    return files


def build_offline_recognizer(model_dir: Path, threads: int, greedy: bool):
    sherpa_onnx = _require_sherpa()
    encoder, decoder, joiner, tokens = _sherpa_files(model_dir)
    kwargs = dict(
        encoder=str(encoder),
        decoder=str(decoder),
        joiner=str(joiner),
        tokens=str(tokens),
        num_threads=int(threads),
        sample_rate=SAMPLE_RATE,
        feature_dim=80,
        decoding_method="greedy_search" if greedy else "modified_beam_search",
        provider="cpu",
    )
    if not greedy:
        kwargs["max_active_paths"] = 4
    return sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)


def build_online_recognizer(model_dir: Path, threads: int, greedy: bool):
    sherpa_onnx = _require_sherpa()
    encoder, decoder, joiner, tokens = _sherpa_files(model_dir)
    kwargs = dict(
        encoder=str(encoder),
        decoder=str(decoder),
        joiner=str(joiner),
        tokens=str(tokens),
        num_threads=int(threads),
        sample_rate=SAMPLE_RATE,
        feature_dim=80,
        dither=3e-5,
        decoding_method="greedy_search" if greedy else "modified_beam_search",
        provider="cpu",
        model_type="zipformer2",
    )
    if not greedy:
        kwargs["max_active_paths"] = 10
    return sherpa_onnx.OnlineRecognizer.from_transducer(**kwargs)


def build_whisper_recognizer(model_dir: Path, threads: int, language: str = ""):
    sherpa_onnx = _require_sherpa()
    files = models.find_whisper_files(model_dir)
    if files is None:
        raise RecognizerError(
            f"no complete Sherpa Whisper model found in {model_dir} "
            "(need *encoder*.onnx, *decoder*.onnx and *tokens*.txt)"
        )
    encoder, decoder, tokens = files
    if not language and models.whisper_is_english_only(model_dir, encoder):
        language = "en"
    return sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=str(encoder),
        decoder=str(decoder),
        tokens=str(tokens),
        language=language,
        task="transcribe",
        num_threads=int(threads),
        decoding_method="greedy_search",
        provider="cpu",
    )


def load_audio(path: str | Path):
    """Decode any audio file to mono 16 kHz float32 using PyAV."""
    try:
        import av
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RecognizerError(
            "PyAV (av) is not installed; it is needed to decode audio for Sherpa models"
        ) from exc
    import numpy as np

    audio_path = Path(path)
    if not audio_path.is_file():
        raise RecognizerError(f"Audio file not found: {audio_path}")

    chunks: list = []
    try:
        with av.open(str(audio_path)) as container:
            stream = next(iter(container.streams.audio), None)
            if stream is None:
                raise RecognizerError(f"No audio stream found in {audio_path}")
            resampler = av.AudioResampler(
                format="flt",
                layout="mono",
                rate=SAMPLE_RATE,
            )
            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    chunks.append(out.to_ndarray().reshape(-1))
            for out in resampler.resample(None):
                chunks.append(out.to_ndarray().reshape(-1))
    except RecognizerError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RecognizerError(f"Failed to decode audio {audio_path}: {exc}") from exc

    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.ascontiguousarray(np.concatenate(chunks).astype(np.float32, copy=False))



def _decode_audio_capability() -> tuple[bool, str]:
    """Return (available, detail) for the bundled PyAV audio decoder."""
    try:
        import av  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    return True, f"PyAV {getattr(av, '__version__', '?')}"


def transcribe_chunked(recognizer, audio) -> str:
    if audio.size == 0:
        return ""
    chunk_len = int(MAX_CHUNK_SECONDS * SAMPLE_RATE)
    texts: list[str] = []
    for start in range(0, audio.size, chunk_len):
        chunk = audio[start : start + chunk_len]
        stream = recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, chunk)
        recognizer.decode_stream(stream)
        texts.append(stream.result.text.strip())
    return " ".join(t for t in texts if t)


def transcribe_streaming_audio(recognizer, audio) -> str:
    if audio.size == 0:
        return ""
    import numpy as np

    stream = recognizer.create_stream()
    chunk_len = SAMPLE_RATE // 2
    for start in range(0, audio.size, chunk_len):
        stream.accept_waveform(SAMPLE_RATE, audio[start : start + chunk_len])
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
    tail = np.zeros(SAMPLE_RATE, dtype=np.float32)
    stream.accept_waveform(SAMPLE_RATE, tail)
    stream.input_finished()
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    return recognizer.get_result(stream).strip()


# --------------------------------------------------------------------------
# Engine with last-model caching
# --------------------------------------------------------------------------


def _cache_key(model: dict, language: str, greedy: bool, threads: int) -> tuple:
    kind = model.get("kind", "")
    path = str(model.get("path", ""))
    if kind == "tinyasr":
        return (kind, path, str(model.get("vad", "")), int(threads))
    if kind == "whisper":
        return (kind, path, language.strip().lower(), int(threads))
    if kind in ("sherpa_offline", "sherpa_streaming"):
        return (kind, path, bool(greedy), int(threads))
    return (kind, path, language, bool(greedy), int(threads))


class RecognizerEngine:
    """Loads one model at a time and transcribes audio files with it."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._key: tuple | None = None
        self._impl = None
        self._model: dict | None = None

    @property
    def loaded_model(self) -> str | None:
        if not self._model:
            return None
        return self._model.get("display_name") or self._model.get("name")

    def unload(self) -> None:
        with self._lock:
            self._key = None
            self._impl = None
            self._model = None
        _trim_native_heap()

    def _load(self, model: dict, language: str, greedy: bool, threads: int):
        kind = model.get("kind")
        path = Path(str(model.get("path", "")))
        name = model.get("display_name") or model.get("name") or path.name
        missing = self._missing_reason(model)
        if missing:
            raise RecognizerError(f"Cannot use model '{name}': {missing}")

        if kind == "tinyasr":
            try:
                from tinyasr import Model
            except ImportError as exc:  # pragma: no cover
                raise RecognizerError("tinyasr is not installed (pip install tinyasr)") from exc
            vad = model.get("vad") or models.find_vad(path)
            if not vad:
                raise RecognizerError(
                    f"Cannot use TinyASR model '{name}': silero_vad.onnx not found"
                )
            try:
                return Model(path, vad=vad, offline=True, threads=int(threads))
            except Exception as exc:  # noqa: BLE001
                raise RecognizerError(f"Failed to load TinyASR model '{name}': {exc}") from exc

        if kind == "sherpa_offline":
            try:
                return build_offline_recognizer(path, int(threads), bool(greedy))
            except RecognizerError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RecognizerError(f"Failed to load Sherpa model '{name}': {exc}") from exc

        if kind == "sherpa_streaming":
            try:
                return build_online_recognizer(path, int(threads), bool(greedy))
            except RecognizerError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RecognizerError(f"Failed to load Sherpa streaming model '{name}': {exc}") from exc

        if kind == "whisper":
            try:
                return build_whisper_recognizer(path, int(threads), language)
            except RecognizerError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RecognizerError(f"Failed to load Whisper model '{name}': {exc}") from exc

        raise RecognizerError(f"Unsupported model kind: {kind!r}")

    @staticmethod
    def _missing_reason(model: dict) -> str:
        path = Path(str(model.get("path", "")))
        if not str(path) or not path.exists():
            return f"path does not exist: {path}"
        kind = model.get("kind")
        if kind in ("sherpa_offline", "sherpa_streaming") and models.find_sherpa_files(path) is None:
            return "incomplete Zipformer files (need encoder*.onnx, decoder*.onnx, joiner*.onnx, tokens.txt)"
        if kind == "whisper" and models.find_whisper_files(path) is None:
            return "incomplete Whisper files (need *encoder*.onnx, *decoder*.onnx, *tokens*.txt)"
        if kind == "tinyasr" and not path.is_file():
            return f"TinyASR model file missing: {path}"
        return ""

    def transcribe(
        self,
        model: dict,
        audio_path: str | Path,
        *,
        language: str = "",
        greedy: bool = False,
        threads: int = 4,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Transcribe ``audio_path`` with ``model`` and return stripped text."""
        with self._lock:
            key = _cache_key(model, language, greedy, threads)
            if self._key != key or self._impl is None:
                name = model.get("display_name") or model.get("name")
                if on_status:
                    on_status(f"Loading model: {name}")
                impl = self._load(model, language, greedy, threads)
                self._impl = impl
                self._key = key
                self._model = dict(model)
                if on_status:
                    on_status("Transcribing")

            kind = model.get("kind")
            impl = self._impl
            try:
                if kind == "tinyasr":
                    result = impl.transcribe(str(audio_path), language=language or None)
                    return (result.text or "").strip()
                if kind == "sherpa_streaming":
                    audio = load_audio(audio_path)
                    return transcribe_streaming_audio(impl, audio).strip()
                # sherpa_offline and whisper both use an OfflineRecognizer.
                audio = load_audio(audio_path)
                return transcribe_chunked(impl, audio).strip()
            except RecognizerError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RecognizerError(f"Transcription failed: {exc}") from exc
