import json
import shlex
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinytype import config as config_module
from tinytype.config import (
    Settings,
    autostart_path,
    default_scan_dir,
    default_settings,
    launch_command_prefix,
    models_dir,
    set_autostart,
)


def test_linux_defaults():
    d = default_settings()
    assert d["paste_method"] == "shift_insert"
    assert d["paste_delay_ms"] == 60
    assert d["paste_delay_after_ms"] == 500
    assert d["clipboard_handling"] == "dont_modify"
    assert d["typing_tool"] == "auto"
    assert d["auto_submit"] is False
    assert d["append_trailing_space"] is False
    assert d["threads"] == 4
    # Shortcut and app-behaviour defaults.
    assert d["transcribe_shortcut"] == "ctrl+alt+space"
    assert d["next_language_shortcut"] == ""
    assert d["next_model_shortcut"] == ""
    assert d["shortcut_activation"] == "push_to_talk"
    assert d["hold_threshold_ms"] == 300
    assert d["history_limit"] == 5
    assert d["start_minimized"] is False
    assert d["start_hidden"] is False
    assert d["show_tray"] is True
    assert d["autostart_enabled"] is False


def test_roundtrip_and_type_repair(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set("paste_method", "ctrl_v")
    s.set("threads", 8)
    s.set("imported_models", ["/tmp/a"])
    s2 = Settings(path)
    assert s2.get("paste_method") == "ctrl_v"
    assert s2.get("threads") == 8
    assert s2.get("imported_models") == ["/tmp/a"]

    # Hand-edited / corrupt values fall back to the default type.
    raw = json.loads(path.read_text())
    raw["threads"] = "many"
    raw["paste_method"] = 3
    raw["unknown_key"] = True
    raw["auto_submit"] = 1
    path.write_text(json.dumps(raw))
    s3 = Settings(path)
    assert s3.get("threads") == 4
    assert s3.get("paste_method") == "shift_insert"
    assert s3.get("auto_submit") is False
    with pytest.raises(KeyError):
        s3.get("unknown_key")


def test_all_boolean_settings_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    bool_keys = [
        key for key, value in default_settings().items() if isinstance(value, bool)
    ]
    assert bool_keys
    # Flip every boolean away from its default and verify a fresh load keeps it.
    changed = {key: not default_settings()[key] for key in bool_keys}
    s.update(changed)
    s2 = Settings(path)
    assert {key: s2.get(key) for key in bool_keys} == changed

    # Saving through the UI-style set() path also persists booleans.
    s2.set("append_trailing_space", True)
    s2.set("auto_submit", False)
    s2.set("start_minimized", True)
    s2.set("show_tray", False)
    s3 = Settings(path)
    assert s3.get("append_trailing_space") is True
    assert s3.get("auto_submit") is False
    assert s3.get("start_minimized") is True
    assert s3.get("show_tray") is False

    # A corrupt boolean is still repaired to the default.
    raw = json.loads(path.read_text())
    raw["auto_submit"] = 1
    raw["show_tray"] = "yes"
    path.write_text(json.dumps(raw))
    s4 = Settings(path)
    assert s4.get("auto_submit") is False
    assert s4.get("show_tray") is True


def test_standard_xdg_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert models_dir() == tmp_path / "data" / "tinytype" / "models"
    assert default_scan_dir() == str(models_dir())
    assert default_settings()["scan_dirs"] == [str(models_dir())]


def test_add_scan_dir_persists_and_deduplicates(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set("scan_dirs", [])
    target = tmp_path / "my-models"
    s.add_scan_dir(str(target))
    s.add_scan_dir(str(target))
    assert s.get("scan_dirs") == [str(target.resolve())]
    s2 = Settings(path)
    assert s2.get("scan_dirs") == [str(target.resolve())]


def test_corrupt_file_uses_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not json")
    s = Settings(path)
    assert s.get("paste_method") == "shift_insert"


def test_history_limit_and_persist(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set("history_limit", 2)
    s.add_history("one")
    s.add_history("  two  ")
    s.add_history("three")
    texts = [h["text"] for h in s.get("history")]
    assert texts == ["three", "two"]
    s.add_history("   ")  # ignored
    assert len(s.get("history")) == 2
    s2 = Settings(path)
    assert [h["text"] for h in s2.get("history")] == ["three", "two"]
    s2.clear_history()
    assert s2.get("history") == []

    # Reducing the limit trims existing history immediately.
    s2.add_history("a")
    s2.add_history("b")
    s2.add_history("c")
    s2.set_history_limit(2)
    assert s2.get("history_limit") == 2
    assert [h["text"] for h in s2.get("history")] == ["c", "b"]
    s2.set_history_limit(0)
    assert s2.get("history_limit") == 1


def test_autostart_file_toggle(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = set_autostart(True, exec_command="/usr/bin/tinytype")
    assert path == tmp_path / "autostart" / "tinytype.desktop"
    text = path.read_text()
    assert "Exec=/usr/bin/tinytype" in text
    assert "Type=Application" in text
    assert autostart_path() == path
    set_autostart(False)
    assert not path.exists()
    set_autostart(False)  # idempotent


def test_launch_command_prefix_prefers_appimage(monkeypatch):
    monkeypatch.setenv("APPIMAGE", "/tmp/My Apps/TinyType.AppImage")
    monkeypatch.setattr(config_module.shutil, "which", lambda name: "/usr/bin/tinytype")
    assert launch_command_prefix() == shlex.quote("/tmp/My Apps/TinyType.AppImage")


def test_launch_command_prefix_installed_command(monkeypatch):
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setattr(config_module.shutil, "which", lambda name: "/usr/bin/tinytype")
    assert launch_command_prefix() == shlex.quote("/usr/bin/tinytype")


def test_launch_command_prefix_falls_back_to_run_sh(monkeypatch):
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setattr(config_module.shutil, "which", lambda name: None)
    root = Path(config_module.__file__).resolve().parents[1]
    assert launch_command_prefix() == shlex.quote(str(root / "run.sh"))


def test_launch_command_prefix_python_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setattr(config_module.shutil, "which", lambda name: None)
    fake_config = tmp_path / "pkg" / "config.py"
    fake_config.parent.mkdir()
    monkeypatch.setattr(config_module, "__file__", str(fake_config))
    assert launch_command_prefix() == shlex.join([sys.executable, "-m", "tinytype"])


def test_appimage_autostart_uses_appimage_and_stable_icon(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPIMAGE", "/tmp/My Apps/TinyType.AppImage")
    path = set_autostart(True)
    text = path.read_text()
    assert f"Exec={shlex.quote('/tmp/My Apps/TinyType.AppImage')}" in text
    assert "Icon=tinytype" in text
    assert "/tmp/My Apps/TinyType.AppImage/tinytype.svg" not in text


def test_paste_settings_keys(tmp_path):
    s = Settings(tmp_path / "s.json")
    ps = s.paste_settings()
    assert set(ps) == {
        "paste_method",
        "typing_tool",
        "paste_delay_ms",
        "paste_delay_after_ms",
        "clipboard_handling",
        "auto_submit",
        "auto_submit_key",
        "append_trailing_space",
        "external_script_path",
    }
    # Snapshot must be independent of later changes.
    s.set("paste_method", "direct")
    assert ps["paste_method"] == "shift_insert"


def test_imported_model_and_hidden(tmp_path):
    s = Settings(tmp_path / "s.json")
    p = tmp_path / "model"
    p.mkdir()
    s.add_imported_model(str(p))
    assert s.get("imported_models") == [str(p.resolve())]
    s.hide_model(str(p))
    assert s.get("hidden_models") == [str(p.resolve())]
    s.add_imported_model(str(p))
    assert s.get("hidden_models") == []
