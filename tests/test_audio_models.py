import shutil
import sys
import time
import wave
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinytype import audio, models, recognizer


# --------------------------------------------------------------------- models


def make_zipformer(dirpath: Path, *, streaming: bool | None) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
        (dirpath / name).write_bytes(b"x" * 16)
    if streaming is True:
        with (dirpath / "encoder.onnx").open("ab") as fh:
            fh.write(b"\0" * 64 + b"streaming zipformer2")
    elif streaming is False:
        with (dirpath / "encoder.onnx").open("ab") as fh:
            fh.write(b"\0" * 64 + b"non-streaming zipformer2")
    return dirpath


def make_whisper(dirpath: Path) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    for name in ("tiny-encoder.int8.onnx", "tiny-decoder.int8.onnx", "tiny-tokens.txt"):
        (dirpath / name).write_bytes(b"x" * 16)
    return dirpath


def test_detect_zipformer_kinds(tmp_path):
    off = make_zipformer(tmp_path / "zip-off", streaming=False)
    info = models.detect_model(off)
    assert info["kind"] == "sherpa_offline"
    assert info["type_label"] == "Sherpa Zipformer (offline)"

    on = make_zipformer(tmp_path / "zip-on", streaming=True)
    assert models.detect_model(on)["kind"] == "sherpa_streaming"

    # No metadata: the name heuristics decide (Local-ASR behaviour).
    named = make_zipformer(tmp_path / "sherpa-onnx-streaming-zipformer-x", streaming=None)
    assert models.detect_model(named)["kind"] == "sherpa_streaming"
    plain = make_zipformer(tmp_path / "zip-plain", streaming=None)
    assert models.detect_model(plain)["kind"] == "sherpa_offline"

    # Incomplete model.
    (off / "joiner.onnx").unlink()
    assert models.detect_model(off) is None


def test_detect_whisper_and_english_only(tmp_path):
    d = make_whisper(tmp_path / "sherpa-onnx-whisper-tiny")
    info = models.detect_model(d)
    assert info["kind"] == "whisper"
    assert models.whisper_is_english_only(d) is False
    assert len(models.supported_languages(info)) == len(models.WHISPER_LANGUAGES)

    en = make_whisper(tmp_path / "sherpa-onnx-whisper-base.en")
    assert models.detect_model(en)["kind"] == "whisper"
    assert models.supported_languages(models.detect_model(en)) == ("en",)
    assert models.find_whisper_files(d) is not None
    assert models.find_sherpa_files(d) is None
    zip_info = models.detect_model(make_zipformer(tmp_path / "z", streaming=False))
    assert models.supported_languages(zip_info) is None


def test_detect_tinyasr_file_and_dir_with_bundled_vad(tmp_path):
    tzf = tmp_path / "bn.tzf.gz"
    tzf.write_bytes(b"x" * 32)
    info = models.detect_model(tzf)
    assert info["kind"] == "tinyasr"
    assert info["path"] == str(tzf.resolve())
    assert info["vad"] == str(models.BUNDLED_VAD)
    assert models.BUNDLED_VAD.is_file()

    d = tmp_path / "tiny-folder"
    d.mkdir()
    (d / "en.tzf").write_bytes(b"x" * 32)
    assert models.detect_model(d)["kind"] == "tinyasr"
    assert models.detect_model(d)["path"] == str((d / "en.tzf").resolve())

    assert models.detect_model(tmp_path / "nope") is None
    assert models.detect_model(tmp_path / "random.bin") is None


def test_load_models_dedupes_names_hides_and_orders(tmp_path):
    scan = tmp_path / "scan"
    make_zipformer(scan / "model", streaming=False)
    make_whisper(scan / "tiny-whisper")
    imported = tmp_path / "imported.tzf"
    imported.write_bytes(b"x" * 16)
    mods = models.load_models([str(scan)], [str(imported)], hidden=[])
    names = [m["display_name"] for m in mods]
    assert "imported.tzf" in names
    assert "tiny-whisper" in names
    assert "model" in names
    # Duplicate import is ignored.
    again = models.load_models([str(scan)], [str(imported), str(imported)], hidden=[])
    assert [m["path"] for m in again] == [m["path"] for m in mods]
    # Hidden entries disappear.
    hidden = models.load_models([str(scan)], [str(imported)], hidden=[str(imported.resolve())])
    assert all(m["path"] != str(imported.resolve()) for m in hidden)
    # Duplicate names get a parent-folder suffix.
    make_zipformer(tmp_path / "other" / "model", streaming=False)
    dup = models.load_models([str(scan), str(tmp_path / "other")], [], [])
    labels = [m["display_name"] for m in dup if m["name"] == "model"]
    assert sorted(labels) == ["model [other]", "model [scan]"]
    # Missing sources are harmless.
    assert models.load_models([str(tmp_path / "missing")], [""], []) == []


def test_iter_models_in_container(tmp_path):
    container = tmp_path / "models"
    make_zipformer(container / "zip", streaming=False)
    make_whisper(container / "whisper")
    (container / "loose.tzf").write_bytes(b"x" * 16)
    found = {m["kind"] for m in models.iter_models_in(container)}
    assert found == {"sherpa_offline", "whisper", "tinyasr"}


# ---------------------------------------------------------------------- audio


def test_write_read_wav_roundtrip(tmp_path):
    pcm = bytes(range(256)) * 40  # 5120 even bytes
    path = tmp_path / "a.wav"
    audio.write_wav(path, pcm)
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
    data, rate = audio.read_wav_pcm(path)
    assert data == pcm and rate == 16000
    assert audio.pcm_duration(pcm) == pytest.approx(len(pcm) / 32000)


def test_recorder_missing_arecord_raises(monkeypatch):
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    rec = audio.Recorder()
    with pytest.raises(RuntimeError, match="arecord not found"):
        rec.start()
    assert rec.stop() == (b"", None)


def test_rms_level():
    assert audio._rms_level(b"") == 0.0
    assert audio._rms_level(b"\x00\x00" * 100) == 0.0
    loud = (10000).to_bytes(2, "little", signed=True) * 100
    assert 0.5 < audio._rms_level(loud) <= 1.0


def test_recorder_real_arecord_short_capture():
    if not shutil.which("arecord"):
        pytest.skip("arecord not installed")
    rec = audio.Recorder()
    try:
        rec.start()
    except RuntimeError as exc:
        pytest.skip(f"arecord unavailable: {exc}")
    time.sleep(0.6)
    if rec.check_exited():
        pcm, err = rec.stop()
        pytest.skip(f"microphone not available: {err}")
    pcm, err = rec.stop()
    if err and not pcm:
        pytest.skip(f"microphone not available: {err}")
    assert len(pcm) % 2 == 0
    assert len(pcm) > 0
    assert rec.duration > 0
    assert 0.0 <= rec.level <= 1.0
    # A second stop on an already-stopped recorder is harmless.
    assert rec.stop() == (b"", err)


# ------------------------------------------------------------------ recognizer


def test_missing_model_reason_and_unsupported_kind(tmp_path):
    eng = recognizer.RecognizerEngine()
    with pytest.raises(recognizer.RecognizerError, match="path does not exist"):
        eng.transcribe({"kind": "tinyasr", "path": str(tmp_path / "nope.tzf")}, tmp_path / "a.wav")
    with pytest.raises(recognizer.RecognizerError, match="incomplete Zipformer"):
        bad = tmp_path / "bad"
        bad.mkdir()
        eng.transcribe({"kind": "sherpa_offline", "path": str(bad)}, tmp_path / "a.wav")
    with pytest.raises(recognizer.RecognizerError, match="Unsupported model kind"):
        f = tmp_path / "f.bin"
        f.write_bytes(b"x")
        eng.transcribe({"kind": "mystery", "path": str(f)}, tmp_path / "a.wav")


def test_engine_unload_clears_model_and_trims_native_heap(monkeypatch):
    eng = recognizer.RecognizerEngine()
    eng._key = ("tinyasr", "/a", "", 4)
    eng._impl = object()
    eng._model = {"name": "model.tzf", "display_name": "model.tzf"}
    assert eng.loaded_model == "model.tzf"
    trimmed = []
    monkeypatch.setattr(recognizer, "_trim_native_heap", lambda: trimmed.append(True))
    eng.unload()
    assert eng.loaded_model is None
    assert eng._impl is None and eng._key is None
    assert trimmed == [True]
    # Calling unload again is harmless.
    eng.unload()
    assert trimmed == [True, True]


def test_trim_native_heap_is_best_effort(monkeypatch):
    class FakeLibc:
        def __init__(self, trim=None):
            if trim is not None:
                self.malloc_trim = trim

    calls = []
    monkeypatch.setattr(recognizer.sys, "platform", "linux")
    monkeypatch.setattr(recognizer.ctypes, "CDLL", lambda name: FakeLibc(lambda flag: calls.append(flag)))
    recognizer._trim_native_heap()
    assert calls == [0]

    # Old/non-glibc libc without malloc_trim, and CDLL failures, are ignored.
    monkeypatch.setattr(recognizer.ctypes, "CDLL", lambda name: FakeLibc())
    recognizer._trim_native_heap()

    def fail(name):
        raise OSError("no libc")

    monkeypatch.setattr(recognizer.ctypes, "CDLL", fail)
    recognizer._trim_native_heap()


def test_cache_key_distinguishes_backends():
    k = recognizer._cache_key
    assert k({"kind": "tinyasr", "path": "/a"}, "bn", False, 4) == k({"kind": "tinyasr", "path": "/a"}, "", True, 4)
    assert k({"kind": "tinyasr", "path": "/a"}, "", False, 4) != k({"kind": "tinyasr", "path": "/a"}, "", False, 8)
    assert k({"kind": "sherpa_offline", "path": "/a"}, "", False, 4) != k({"kind": "sherpa_offline", "path": "/a"}, "", True, 4)
    assert k({"kind": "whisper", "path": "/a"}, "en", False, 4) != k({"kind": "whisper", "path": "/a"}, "bn", False, 4)


def test_pcm_duration_and_read_wav_rejects_stereo(tmp_path):
    path = tmp_path / "stereo.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0" * 8)
    with pytest.raises(ValueError, match="mono 16-bit"):
        audio.read_wav_pcm(path)


def test_requires_sherpa_error_is_helpful():
    with mock.patch.dict(sys.modules, {"sherpa_onnx": None}):
        with pytest.raises(recognizer.RecognizerError, match="not installed"):
            recognizer._require_sherpa()


def test_load_audio_decodes_to_mono_16k_float32(tmp_path):
    import numpy as np

    path = tmp_path / "stereo-44k.wav"
    rate = 44100
    samples = (np.sin(np.linspace(0, 200, rate)) * 6000).astype("<i2")
    stereo = np.column_stack((samples, samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(stereo.tobytes())

    decoded = recognizer.load_audio(path)
    assert decoded.dtype == np.float32
    assert decoded.ndim == 1
    # 1 s at 44.1 kHz resampled to 16 kHz (plus/minus resampler padding).
    assert abs(decoded.size - 16000) < 200
    assert 0.05 < float(np.max(np.abs(decoded))) <= 1.0


def test_load_audio_missing_and_corrupt_files_raise_recognizer_error(tmp_path):
    with pytest.raises(recognizer.RecognizerError, match="not found"):
        recognizer.load_audio(tmp_path / "missing.wav")
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not audio at all")
    with pytest.raises(recognizer.RecognizerError):
        recognizer.load_audio(bad)


def test_decode_audio_capability_reports_pyav():
    ok, detail = recognizer._decode_audio_capability()
    assert ok and "PyAV" in detail
