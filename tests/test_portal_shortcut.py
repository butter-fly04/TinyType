import threading
import time

import pytest

from tinytype import portal_shortcut
from tinytype.x11 import ShortcutError, parse_shortcut


class Variant:
    """Stand-in for dbus_next.Variant (only .value and class name matter)."""

    def __init__(self, value):
        self.value = value


def test_preferred_trigger_uses_xdg_shortcut_format():
    assert portal_shortcut.preferred_trigger("ctrl+alt+space") == "CTRL+ALT+space"
    assert portal_shortcut.preferred_trigger("Ctrl+Shift+F9") == "CTRL+SHIFT+F9"
    assert portal_shortcut.preferred_trigger("super+v") == "LOGO+v"
    assert portal_shortcut.preferred_trigger("cmd+option+escape") == "LOGO+ALT+Escape"
    assert portal_shortcut.preferred_trigger("F8") == "F8"
    with pytest.raises(ShortcutError):
        portal_shortcut.preferred_trigger("ctrl+alt")


def test_extract_session_handle_unwraps_variant():
    assert (
        portal_shortcut.extract_session_handle(
            {"session_handle": Variant("/org/freedesktop/portal/desktop/session/1/a")}
        )
        == "/org/freedesktop/portal/desktop/session/1/a"
    )
    assert portal_shortcut.extract_session_handle({"session_handle": "plain"}) == "plain"
    assert portal_shortcut.extract_session_handle({"session_handle": ""}) == ""
    assert portal_shortcut.extract_session_handle({}) == ""
    assert portal_shortcut.extract_session_handle(None) == ""


def test_parse_bound_shortcuts_handles_portal_results():
    assert portal_shortcut.parse_bound_shortcuts({}) is None
    assert portal_shortcut.parse_bound_shortcuts({"session_handle": "x"}) is None
    assert portal_shortcut.parse_bound_shortcuts({"shortcuts": []}) == {}

    raw = [
        [
            "transcribe",
            {
                "description": Variant("Start/stop"),
                "trigger_description": Variant("CTRL+ALT+space"),
            },
        ],
        ["next_language", {"trigger_description": "CTRL+ALT+L"}],
        ["next_model", {}],
        ["malformed"],
        ["bad_info", "not-a-dict"],
    ]
    assert portal_shortcut.parse_bound_shortcuts({"shortcuts": Variant(raw)}) == {
        "transcribe": "CTRL+ALT+space",
        "next_language": "CTRL+ALT+L",
        "next_model": "",
    }


def test_portal_listener_reports_binding_validation_failure_and_stops():
    events = []
    failed = threading.Event()

    def on_control(kind, payload):
        events.append((kind, payload))
        if kind == "failed":
            failed.set()

    listener = portal_shortcut.PortalShortcutListener(
        {"transcribe": "not+a+valid+binding"},
        lambda *args: None,
        on_control,
    )
    listener.start()
    assert failed.wait(2.0)
    listener.stop()
    assert not listener.running
    assert events
    assert events[-1][0] == "failed"
    assert "shortcut" in str(events[-1][1]).lower() or "key" in str(events[-1][1]).lower()

    # Stopping is idempotent and suppresses late notifications.
    count = len(events)
    listener.stop()
    time.sleep(0.05)
    assert len(events) == count
