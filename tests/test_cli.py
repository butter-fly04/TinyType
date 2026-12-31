import json
import sys
import time
from pathlib import Path

import pytest

from tinytype import cli
from tinytype.config import Settings
from tinytype.single_instance import CommandServer


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    runtime_dir = tmp_path / "run"
    runtime_dir.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_dir))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))
    return tmp_path


def make_model(path: Path, name: str = "model.tzf") -> Path:
    target = path / name if path.is_dir() or not path.suffix else path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x" * 64)
    return target


def configure_models(scan_dir: Path, model_path: str = ""):
    s = Settings()
    s.set("scan_dirs", [str(scan_dir)])
    s.set("model_path", model_path)
    return s


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    out = capsys.readouterr().out
    assert exc.value.code == 0
    assert out.strip() == "tinytype 0.2.0"


def test_list_models_text_and_json(isolated_env, capsys):
    scan = isolated_env / "models"
    a = make_model(scan / "a.tzf")
    b = make_model(scan / "b.tzf.gz")
    configure_models(scan, str(a))

    assert cli.main(["--list-models"]) == 0
    out = capsys.readouterr().out
    assert "* a.tzf" in out
    assert "b.tzf.gz" in out
    assert "TinyASR" in out

    assert cli.main(["--list-models", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in payload] == ["a.tzf", "b.tzf.gz"]
    assert payload[0]["selected"] is True and payload[1]["selected"] is False
    assert payload[0]["path"] == str(a.resolve())
    assert payload[0]["kind"] == "tinyasr"

    assert cli.main(["--list-models", "--json", "--model", "b.tzf"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["selected"] for item in payload] == [False, True]

    assert cli.main(["--list-models", "--model", "does-not-exist"]) == 1
    assert "not found" in capsys.readouterr().err


def test_list_models_empty(isolated_env, capsys):
    configure_models(isolated_env / "empty")
    assert cli.main(["--list-models"]) == 0
    assert "No models found" in capsys.readouterr().out
    assert cli.main(["--list-models", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_transcribe_file_missing_audio_and_model_errors(isolated_env, capsys):
    assert cli.main(["--transcribe-file", str(isolated_env / "nope.wav")]) == 1
    assert "audio file not found" in capsys.readouterr().err

    scan = isolated_env / "models"
    make_model(scan / "a.tzf")
    make_model(scan / "b.tzf.gz")
    configure_models(scan)
    wav = isolated_env / "audio.wav"
    wav.write_bytes(b"RIFF")
    assert cli.main(["-f", str(wav)]) == 1
    assert "No model selected" in capsys.readouterr().err

    assert cli.main(["-f", str(wav), "--model", "nope"]) == 1
    assert "not found" in capsys.readouterr().err


def test_transcribe_file_uses_engine_and_json_output(isolated_env, capsys, monkeypatch):
    scan = isolated_env / "models"
    model = make_model(scan / "a.tzf")
    configure_models(scan, str(model))
    wav = isolated_env / "audio.wav"
    wav.write_bytes(b"RIFF")

    from tinytype import audio

    audio.write_wav(wav, b"\x00\x00" * 1600)

    calls = []

    class FakeEngine:
        loaded_model = None

        def transcribe(self, model_info, audio_path, **kwargs):
            calls.append((model_info, str(audio_path), kwargs))
            return "hello from fake engine"

    monkeypatch.setattr(cli, "RecognizerEngine", FakeEngine)
    assert cli.main(["-f", str(wav), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["text"] == "hello from fake engine"
    assert payload["model"] == "a.tzf"
    assert payload["model_path"] == str(model.resolve())
    assert payload["audio"] == str(wav)
    assert "elapsed_seconds" in payload
    assert calls and calls[0][0]["path"] == str(model.resolve())
    assert calls[0][1] == str(wav)
    assert calls[0][2]["threads"] == 4
    assert calls[0][2]["language"] == ""

    assert cli.main(["-f", str(wav)]) == 0
    assert capsys.readouterr().out.strip() == "hello from fake engine"

    class FailingEngine:
        def transcribe(self, *a, **k):
            raise RuntimeError("model exploded")

    monkeypatch.setattr(cli, "RecognizerEngine", FailingEngine)
    assert cli.main(["-f", str(wav), "--json"]) == 1
    assert "model exploded" in capsys.readouterr().err


def test_gui_commands_are_forwarded_to_running_instance(isolated_env, monkeypatch):
    from tinytype import app as app_module

    calls = []
    monkeypatch.setattr(cli, "send_command", lambda argv, **kw: calls.append(list(argv)) or True)

    def fail_run_gui(args):
        raise AssertionError("run_gui should not be called when forwarded")

    monkeypatch.setattr(app_module, "run_gui", fail_run_gui)
    assert cli.main(["--toggle-transcription"]) == 0
    assert cli.main(["--cancel"]) == 0
    assert cli.main(["--next-language"]) == 0
    assert cli.main(["--next-model"]) == 0
    assert cli.main([]) == 0
    assert calls == [
        ["--toggle-transcription"],
        ["--cancel"],
        ["--next-language"],
        ["--next-model"],
        ["--show"],
    ]


def test_next_shortcut_without_running_instance_launches_gui(isolated_env, monkeypatch):
    from tinytype import app as app_module

    monkeypatch.setattr(cli, "send_command", lambda argv, **kw: False)
    seen = []
    monkeypatch.setattr(app_module, "run_gui", lambda args: seen.append(args) or 0)
    assert cli.main(["--next-language", "--next-model", "--start-minimized"]) == 0
    assert len(seen) == 1
    assert seen[0].next_language is True
    assert seen[0].next_model is True
    assert seen[0].start_minimized is True


def test_cancel_without_running_instance_does_nothing(isolated_env, monkeypatch):
    from tinytype import app as app_module

    monkeypatch.setattr(cli, "send_command", lambda argv, **kw: False)
    monkeypatch.setattr(
        app_module, "run_gui", lambda args: (_ for _ in ()).throw(AssertionError("should not launch"))
    )
    assert cli.main(["--cancel"]) == 0


def test_toggle_without_running_instance_launches_gui(isolated_env, monkeypatch):
    from tinytype import app as app_module

    monkeypatch.setattr(cli, "send_command", lambda argv, **kw: False)
    seen = []
    monkeypatch.setattr(app_module, "run_gui", lambda args: seen.append(args) or 0)
    assert cli.main(["--toggle-transcription", "--no-tray"]) == 0
    assert len(seen) == 1
    assert seen[0].toggle_transcription is True and seen[0].no_tray is True


def test_start_minimized_flag_does_not_raise_running_window(isolated_env, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "send_command", lambda argv, **kw: calls.append(list(argv)) or True)
    assert cli.main(["--start-minimized"]) == 0
    assert calls == [["--start-minimized"]]
    calls.clear()
    assert cli.main(["--start-hidden"]) == 0
    assert calls == [["--start-minimized"]]


def test_start_minimized_without_running_instance_launches_gui(isolated_env, monkeypatch):
    from tinytype import app as app_module

    monkeypatch.setattr(cli, "send_command", lambda argv, **kw: False)
    seen = []
    monkeypatch.setattr(app_module, "run_gui", lambda args: seen.append(args) or 0)
    assert cli.main(["--start-minimized"]) == 0
    assert len(seen) == 1
    assert seen[0].start_minimized is True


def test_forwarding_over_real_unix_socket(isolated_env):
    received = []
    server = CommandServer(lambda argv: received.append(argv))
    assert server.start() is True
    try:
        assert cli.main(["--cancel"]) == 0
        assert cli.main(["--toggle-transcription"]) == 0
        deadline = time.time() + 2
        while len(received) < 2 and time.time() < deadline:
            time.sleep(0.01)
        assert received == [["--cancel"], ["--toggle-transcription"]]
    finally:
        server.stop()


def test_list_models_and_transcribe_file_conflict(isolated_env):
    with pytest.raises(SystemExit):
        cli.main(["--list-models", "--transcribe-file", "x.wav"])
