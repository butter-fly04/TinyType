import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinytype import x11


def test_parse_shortcut_canonicalizes_modifiers_and_keys():
    parsed = x11.parse_shortcut(" Control + Alt + Space ")
    assert parsed.canonical == "ctrl+alt+space"
    assert parsed.modifier_mask == x11.CONTROL_MASK | x11.MOD1_MASK
    assert parsed.keysym_name == "space"

    parsed = x11.parse_shortcut("ctrl+shift+f9")
    assert parsed.canonical == "ctrl+shift+f9"
    assert parsed.keysym_name == "F9"

    assert x11.parse_shortcut("meta+Return").canonical == "super+return"
    assert x11.parse_shortcut("option+Escape").canonical == "alt+escape"
    assert x11.parse_shortcut("cmd+v").modifier_mask == x11.MOD4_MASK
    assert x11.parse_shortcut("F9").canonical == "f9"


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "ctrl+", "+space", "ctrl+space+v", "ctrl+shift", "ctrl+bogus"],
)
def test_parse_shortcut_rejects_invalid(raw):
    with pytest.raises(x11.ShortcutError):
        x11.parse_shortcut(raw)


def test_xtest_available_handles_missing_display(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    assert x11.xtest_available() is False
    with pytest.raises(x11.X11Unavailable):
        x11.open_display()
