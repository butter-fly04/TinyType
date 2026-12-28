import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinytype.config import Settings, default_settings


def test_defaults_match_handy_linux():
    d = default_settings()
    assert d["paste_method"] == "shift_insert"
    assert d["paste_delay_ms"] == 60
    assert d["paste_delay_after_ms"] == 500
    assert d["clipboard_handling"] == "dont_modify"
    assert d["typing_tool"] == "auto"
    assert d["auto_submit"] is False
    assert d["append_trailing_space"] is False
    assert d["threads"] == 4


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
