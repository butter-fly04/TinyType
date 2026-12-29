import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tinytype import paste as P
from tinytype.config import default_settings


def make_settings(**overrides):
    s = default_settings()
    s.update(paste_delay_ms=0, paste_delay_after_ms=0)
    s.update(overrides)
    return s


class FakeClipboard:
    def __init__(self, text=None, primary=None, events=None):
        self.text = text
        self.primary = primary
        self.events = events if events is not None else []

    def snapshot(self):
        self.events.append(("snapshot", self.text))
        if self.text is None:
            return None
        return P.ClipboardSnapshot("text/plain", self.text.encode(), is_text=True)

    def restore(self, snapshot):
        self.events.append(("restore", snapshot.text if snapshot else None))

    def write_text(self, text, *, sensitive=False):
        self.events.append(("write_text", text, sensitive))

    def clear(self):
        self.events.append(("clear",))

    def read_primary(self):
        self.events.append(("read_primary", self.primary))
        return self.primary

    def write_primary(self, text):
        self.events.append(("write_primary", text))

    def clear_primary(self):
        self.events.append(("clear_primary",))

    def restore_primary(self, saved):
        self.events.append(("restore_primary", saved))


def env_patch(*, wayland=True, kde=False, gnome=False, tools=(), xtest=False):
    names = set(tools)
    return mock.patch.multiple(
        P,
        is_wayland=lambda: wayland,
        is_kde_wayland=lambda: wayland and kde,
        is_gnome_wayland=lambda: wayland and gnome,
        is_tool_available=lambda name: name in names,
        xtest_available=lambda: xtest,
    )


# ---------------------------------------------------------------- flow tests


def test_shift_insert_saves_writes_restores_in_order():
    events = []
    clip = FakeClipboard("old", "old-primary", events)
    sleeps = []

    def send(method):
        events.append(("key", method))
        return "ydotool"

    with mock.patch.object(P, "try_send_key_combo_linux", side_effect=send):
        result = P.paste(
            "hello", make_settings(paste_method="shift_insert"), clip, sleep=sleeps.append
        )

    assert result.status == "pasted"
    assert result.tool == "ydotool"
    assert result.text == "hello"
    assert events == [
        ("snapshot", "old"),
        ("read_primary", "old-primary"),
        ("write_primary", "hello"),
        ("write_text", "hello", True),
        ("key", "shift_insert"),
        ("restore", "old"),
        ("restore_primary", "old-primary"),
    ]
    assert sleeps == [0.0, 0.0]


@pytest.mark.parametrize("method", ["ctrl_v", "ctrl_shift_v"])
def test_ctrl_methods_do_not_touch_primary(method):
    events = []
    clip = FakeClipboard("old", "PRIMARY", events)
    with mock.patch.object(P, "try_send_key_combo_linux", return_value="wtype"):
        result = P.paste("hello", make_settings(paste_method=method), clip)
    assert result.status == "pasted"
    assert not any(e[0] in ("read_primary", "write_primary", "clear_primary", "restore_primary") for e in events)
    assert events[-1] == ("restore", "old")


def test_restores_even_when_no_key_tool_available():
    events = []
    clip = FakeClipboard("old", "old-primary", events)
    sleeps = []
    with mock.patch.object(P, "try_send_key_combo_linux", return_value=None):
        with mock.patch.object(P, "is_kde_wayland", return_value=True):
            result = P.paste(
                "hello", make_settings(paste_method="shift_insert"), clip, sleep=sleeps.append
            )
    assert result.status == "failed"
    assert "No tool available to send Shift+Insert" in result.error
    assert "kwtype" in result.error
    assert events[-2:] == [("restore", "old"), ("restore_primary", "old-primary")]
    # 60ms/500ms defaults replaced with 0 in make_settings, but both waits still happen.
    assert sleeps == [0.0, 0.0]


def test_restores_when_key_tool_raises():
    events = []
    clip = FakeClipboard("old", "primary", events)
    with mock.patch.object(P, "try_send_key_combo_linux", side_effect=P.PasteError("boom")):
        result = P.paste("hello", make_settings(paste_method="shift_insert"), clip)
    assert result.status == "failed"
    assert "boom" in result.error
    assert ("restore", "old") in events
    assert ("restore_primary", "primary") in events


def test_no_previous_clipboard_is_cleared_after_paste():
    events = []
    clip = FakeClipboard(None, None, events)
    with mock.patch.object(P, "try_send_key_combo_linux", return_value="dotool"):
        result = P.paste("hello", make_settings(paste_method="ctrl_v"), clip)
    assert result.status == "pasted"
    assert ("restore", None) in events
    # Shift+Insert with no saved PRIMARY clears PRIMARY on restore (Handy semantics).
    events2 = []
    clip2 = FakeClipboard(None, None, events2)
    with mock.patch.object(P, "try_send_key_combo_linux", return_value="dotool"):
        P.paste("hello", make_settings(paste_method="shift_insert"), clip2)
    assert ("write_primary", "hello") in events2
    assert events2[-1] == ("restore_primary", None)


def test_trailing_space_and_copy_to_clipboard_happens_after_restore():
    events = []
    clip = FakeClipboard("old", None, events)
    with mock.patch.object(P, "try_send_key_combo_linux", return_value="dotool"):
        result = P.paste(
            "hello",
            make_settings(
                paste_method="ctrl_v",
                append_trailing_space=True,
                clipboard_handling="copy_to_clipboard",
            ),
            clip,
        )
    assert result.status == "pasted"
    assert result.text == "hello "
    assert events[-1] == ("write_text", "hello ", False)
    assert events[-2] == ("restore", "old")
    assert ("write_text", "hello ", True) in events


def test_delays_use_configured_milliseconds_and_auto_submit():
    sleeps = []
    clip = FakeClipboard("old")
    with mock.patch.object(P, "try_send_key_combo_linux", return_value="dotool"), mock.patch.object(
        P, "send_return_key", return_value="dotool"
    ) as ret:
        result = P.paste(
            "hello",
            make_settings(
                paste_method="ctrl_v",
                paste_delay_ms=60,
                paste_delay_after_ms=500,
                auto_submit=True,
                auto_submit_key="ctrl_enter",
            ),
            clip,
            sleep=sleeps.append,
        )
    assert result.status == "pasted"
    assert sleeps == [0.06, 0.5, 0.05]
    ret.assert_called_once_with("ctrl_enter")


def test_auto_submit_failure_is_a_warning_not_a_failure():
    clip = FakeClipboard("old")
    with mock.patch.object(P, "try_send_key_combo_linux", return_value="dotool"), mock.patch.object(
        P, "send_return_key", side_effect=P.PasteError("no key tool")
    ):
        result = P.paste("hello", make_settings(paste_method="ctrl_v", auto_submit=True), clip)
    assert result.status == "pasted"
    assert result.warning and "auto-submit failed" in result.warning


def test_method_none_skips_everything_but_copy_to_clipboard():
    events = []
    clip = FakeClipboard("old", events=events)
    with mock.patch.object(P, "try_send_key_combo_linux") as combo, mock.patch.object(
        P, "send_return_key"
    ) as ret:
        result = P.paste("hello", make_settings(paste_method="none", auto_submit=True), clip)
    assert result.status == "skipped"
    combo.assert_not_called()
    ret.assert_not_called()
    assert events == []

    clip2 = FakeClipboard("old")
    result = P.paste(
        "hello", make_settings(paste_method="none", clipboard_handling="copy_to_clipboard"), clip2
    )
    assert result.status == "skipped"
    assert clip2.events == [("write_text", "hello", False)]


def test_direct_method_delegates_without_clipboard():
    clip = FakeClipboard("old")
    with mock.patch.object(P, "paste_direct", return_value="kwtype") as direct:
        result = P.paste("hello", make_settings(paste_method="direct", typing_tool="kwtype"), clip)
    assert result.status == "pasted"
    assert result.tool == "kwtype"
    direct.assert_called_once_with("hello", "kwtype")
    assert clip.events == []


def test_direct_method_failure_reported():
    clip = FakeClipboard("old")
    with mock.patch.object(P, "paste_direct", side_effect=P.PasteError("kwtype missing")):
        result = P.paste("hello", make_settings(paste_method="direct"), clip)
    assert result.status == "failed"
    assert "kwtype missing" in result.error


def test_unknown_method_fails_cleanly():
    clip = FakeClipboard("old")
    result = P.paste("hello", make_settings(paste_method="bogus"), clip)
    assert result.status == "failed"
    assert "Unknown paste method" in result.error


def test_external_script_receives_text(tmp_path):
    out = tmp_path / "arg.txt"
    script = tmp_path / "hook.sh"
    script.write_text(f"#!/bin/sh\nprintf '%s' \"$1\" > {out}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    clip = FakeClipboard("old")
    result = P.paste(
        "hello world",
        make_settings(paste_method="external_script", external_script_path=str(script)),
        clip,
    )
    assert result.status == "pasted"
    assert out.read_text() == "hello world"
    assert clip.events == []

    failing = tmp_path / "fail.sh"
    failing.write_text("#!/bin/sh\nexit 3\n")
    failing.chmod(failing.stat().st_mode | stat.S_IXUSR)
    result = P.paste(
        "hello",
        make_settings(paste_method="external_script", external_script_path=str(failing)),
        clip,
    )
    assert result.status == "failed"
    assert "exit code 3" in result.error

    result = P.paste("hello", make_settings(paste_method="external_script", external_script_path=""), clip)
    assert result.status == "failed"
    assert "not configured" in result.error


# ------------------------------------------------------------- chain ordering


def test_key_combo_tool_order_kde_wayland_prefers_dotool_then_ydotool():
    with env_patch(wayland=True, kde=True, tools=["wtype", "dotool", "ydotool", "xdotool"]):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["dotool", "ydotool"]


def test_key_combo_tool_order_gnome_skips_wtype():
    with env_patch(wayland=True, gnome=True, tools=["wtype", "dotool", "ydotool"]):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["dotool", "ydotool"]


def test_key_combo_tool_order_other_wayland_uses_wtype_first():
    with env_patch(wayland=True, tools=["wtype", "dotool", "ydotool"]):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["wtype", "dotool", "ydotool"]


def test_key_combo_tool_order_x11_uses_xdotool_then_ydotool():
    with env_patch(wayland=False, tools=["wtype", "xdotool", "ydotool", "dotool"]):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["xdotool", "ydotool"]
    with env_patch(wayland=False, tools=["ydotool"]):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["ydotool"]


def test_key_combo_tool_order_includes_xtest_fallback_last():
    with env_patch(wayland=True, kde=True, tools=["dotool"], xtest=True):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["dotool", "xtest"]

    with env_patch(wayland=True, kde=True, tools=[], xtest=True):
        names = [name for name, _ in P.key_combo_tools()]
    assert names == ["xtest"]


def test_send_key_combo_via_xtest_maps_methods():
    calls = []
    with mock.patch.object(
        P, "inject_xtest_key_combo", side_effect=lambda mods, key, hold_ms=100: calls.append((mods, key, hold_ms))
    ):
        P.send_key_combo_via_xtest("ctrl_v")
        P.send_key_combo_via_xtest("ctrl_shift_v")
        P.send_key_combo_via_xtest("shift_insert")
        with pytest.raises(P.PasteError, match="Unsupported paste method"):
            P.send_key_combo_via_xtest("direct")
    assert calls == [
        (("ctrl",), "v", 100),
        (("ctrl", "shift"), "v", 100),
        (("shift",), "Insert", 100),
    ]


def test_try_send_key_combo_uses_xtest_when_no_native_tool():
    with env_patch(wayland=True, kde=True, tools=[], xtest=True), mock.patch.object(
        P, "inject_xtest_key_combo"
    ) as inject:
        tool = P.try_send_key_combo_linux("ctrl_v")
    assert tool == "xtest"
    inject.assert_called_once_with(("ctrl",), "v", hold_ms=100)


def test_try_send_key_combo_falls_back_to_next_working_tool():
    calls = []

    def failing(method):
        calls.append("wtype")
        raise P.PasteError("no protocol")

    def working(method):
        calls.append(("dotool", method))

    with mock.patch.object(P, "key_combo_tools", return_value=[("wtype", failing), ("dotool", working)]):
        tool = P.try_send_key_combo_linux("shift_insert")
    assert tool == "dotool"
    assert calls == ["wtype", ("dotool", "shift_insert")]


def test_direct_typing_chain_kde_prefers_kwtype():
    with env_patch(wayland=True, kde=True, tools=["kwtype", "wtype", "dotool", "ydotool", "xdotool"]):
        names = [name for name, _ in P.direct_typing_chain("auto")]
    assert names == ["kwtype", "dotool", "ydotool"]


def test_direct_typing_chain_kde_without_kwtype_never_uses_wtype():
    with env_patch(wayland=True, kde=True, tools=["wtype", "dotool"]):
        names = [name for name, _ in P.direct_typing_chain("auto")]
    assert names == ["dotool"]


def test_direct_typing_chain_other_wayland_and_x11():
    with env_patch(wayland=True, tools=["wtype", "dotool", "ydotool"]):
        names = [name for name, _ in P.direct_typing_chain("auto")]
    assert names == ["wtype", "dotool", "ydotool"]
    with env_patch(wayland=False, tools=["xdotool", "ydotool", "wtype"]):
        names = [name for name, _ in P.direct_typing_chain("auto")]
    assert names == ["xdotool", "ydotool"]


def test_preferred_tool_is_restricted_even_if_unavailable():
    with env_patch(wayland=True, kde=True, tools=[]):
        chain = P.direct_typing_chain("kwtype")
        assert [name for name, _ in chain] == ["kwtype"]
        with pytest.raises(P.PasteError, match="not available"):
            P.try_direct_typing_linux("hi", "kwtype")
        with pytest.raises(P.PasteError, match="No typing tool available"):
            P.try_direct_typing_linux("hi", "auto")
        with pytest.raises(P.PasteError, match="Unknown typing tool"):
            P.try_direct_typing_linux("hi", "bogus")


def test_try_direct_typing_uses_preferred_tool():
    sent = []

    def kwtype(t):
        sent.append(("kwtype", t))

    def dotool(t):
        sent.append(("dotool", t))

    tools = {"kwtype": ("kwtype", kwtype), "dotool": ("dotool", dotool)}
    with env_patch(wayland=True, kde=True, tools=["kwtype", "dotool"]), mock.patch.dict(
        P._TYPING_DIRECT_TOOLS, tools
    ):
        tool = P.try_direct_typing_linux("héllo", "auto")
    assert tool == "kwtype"
    assert sent == [("kwtype", "héllo")]


def test_try_direct_typing_falls_back_when_tool_fails():
    sent = []

    def kwtype(t):
        raise P.PasteError("denied")

    def dotool(t):
        sent.append(t)

    tools = {"kwtype": ("kwtype", kwtype), "dotool": ("dotool", dotool)}
    with env_patch(wayland=True, kde=True, tools=["kwtype", "dotool"]), mock.patch.dict(
        P._TYPING_DIRECT_TOOLS, tools
    ):
        tool = P.try_direct_typing_linux("hi", "auto")
    assert tool == "dotool"
    assert sent == ["hi"]
    with env_patch(wayland=True, kde=True, tools=["kwtype", "dotool"]), mock.patch.dict(
        P._TYPING_DIRECT_TOOLS, tools
    ):
        with pytest.raises(P.PasteError, match="denied"):
            P.try_direct_typing_linux("hi", "kwtype")


# ------------------------------------------------------------- pure helpers


def test_dotool_type_script_multiline():
    assert P.dotool_type_script("one\ntwo\r\n\nthree") == (
        "type one\nkey enter\ntype two\nkey enter\nkey enter\ntype three\n"
    )
    assert P.dotool_type_script("\n") == "key enter\n"
    assert P.dotool_type_script("") == ""
    assert P.dotool_type_script("-x --y") == "type -x --y\n"


def test_classify_ydotool_key_syntax():
    assert P.classify_ydotool_key_syntax("Usage: ydotool key [keycodes]\n") == P.YDOTOOL_RAW
    assert P.classify_ydotool_key_syntax("syntax: <keycode>:<pressed>") == P.YDOTOOL_RAW
    assert P.classify_ydotool_key_syntax("Using raw keycodes") == P.YDOTOOL_RAW
    assert P.classify_ydotool_key_syntax("key sequence separated by plus (+) e.g. alt+r") == P.YDOTOOL_SYMBOLIC
    assert P.classify_ydotool_key_syntax("<key sequence> examples: alt+r") == P.YDOTOOL_SYMBOLIC
    assert P.classify_ydotool_key_syntax("something else") is None


def test_ydotool_key_args_raw_and_symbolic():
    assert P.ydotool_key_args("ctrl_v", P.YDOTOOL_RAW) == ["key", "29:1", "47:1", "47:0", "29:0"]
    assert P.ydotool_key_args("ctrl_v", P.YDOTOOL_SYMBOLIC) == ["key", "ctrl+v"]
    assert P.ydotool_key_args("shift_insert", P.YDOTOOL_RAW) == ["key", "42:1", "110:1", "110:0", "42:0"]
    assert P.ydotool_key_args("shift_insert", P.YDOTOOL_SYMBOLIC) == ["key", "shift+insert"]
    assert P.ydotool_key_args("ctrl_shift_v", P.YDOTOOL_SYMBOLIC) == ["key", "ctrl+shift+v"]
    with pytest.raises(P.PasteError):
        P.ydotool_key_args("bogus", P.YDOTOOL_RAW)


def test_command_args_for_tools():
    seen = []

    def fake_run(argv, **kwargs):
        seen.append((argv, kwargs.get("input_bytes")))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    with mock.patch.object(P, "_run_tool", side_effect=fake_run):
        P.send_key_combo_via_wtype("ctrl_v")
        P.send_key_combo_via_wtype("shift_insert")
        P.send_key_combo_via_wtype("ctrl_shift_v")
        P.send_key_combo_via_xdotool("shift_insert")
        P.send_key_combo_via_dotool("shift_insert")
        P.type_text_via_wtype("-hello")
        P.type_text_via_kwtype("héllo")
        P.type_text_via_xdotool("-x")
        P.type_text_via_dotool("a\nb")

    assert seen[0][0] == ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]
    assert seen[1][0] == ["wtype", "-M", "shift", "-k", "Insert", "-m", "shift"]
    assert seen[2][0] == ["wtype", "-M", "ctrl", "-M", "shift", "-k", "v", "-m", "shift", "-m", "ctrl"]
    assert seen[3][0] == ["xdotool", "key", "--clearmodifiers", "shift+Insert"]
    assert seen[4][0] == ["dotool"]
    assert seen[4][1] == b"key shift+insert\n"
    assert seen[5][0] == ["wtype", "--", "-hello"]
    assert seen[6][0] == ["kwtype", "--", "héllo"]
    # xdotool type followed by modifier cleanup.
    assert seen[7][0] == ["xdotool", "type", "--clearmodifiers", "--", "-x"]
    assert seen[8][0][0:2] == ["xdotool", "keyup"]
    assert seen[9] == (["dotool"], b"type a\nkey enter\ntype b\n")


def test_tool_errors_include_stderr():
    def fail_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 2, b"", b"bad things")

    with mock.patch.object(P, "_run_tool", side_effect=fail_run):
        with pytest.raises(P.PasteError, match="bad things"):
            P.type_text_via_wtype("hi")
        with pytest.raises(P.PasteError, match="xdotool failed: bad things"):
            P.send_key_combo_via_xdotool("ctrl_v")


def test_send_return_key_uses_first_working_tool():
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    with env_patch(wayland=True, kde=True, tools=["kwtype", "ydotool"]), mock.patch.object(
        P, "_run_ydotool", side_effect=lambda args, **kw: fake_run(["ydotool", *args], **kw)
    ), mock.patch.object(P, "detect_ydotool_key_syntax", return_value=P.YDOTOOL_RAW):
        assert P.send_return_key("enter") == "ydotool"
        assert P.send_return_key("ctrl_enter") == "ydotool"
        assert P.send_return_key("cmd_enter") == "ydotool"
    assert seen[0] == ["ydotool", "key", "28:1", "28:0"]
    assert seen[1] == ["ydotool", "key", "29:1", "28:1", "28:0", "29:0"]
    assert seen[2] == ["ydotool", "key", "125:1", "28:1", "28:0", "125:0"]

    with env_patch(wayland=False, tools=[]):
        with pytest.raises(P.PasteError, match="No tool available"):
            P.send_return_key("enter")
        with pytest.raises(P.PasteError, match="Unknown auto-submit key"):
            P.send_return_key("bogus")


def test_send_return_key_xtest_fallback():
    seen = []

    def fake_inject(mods, key, hold_ms=50):
        seen.append((mods, key, hold_ms))

    with env_patch(wayland=False, tools=[], xtest=True), mock.patch.object(
        P, "inject_xtest_key_combo", side_effect=fake_inject
    ):
        assert P.send_return_key("enter") == "xtest"
        assert P.send_return_key("ctrl_enter") == "xtest"
        assert P.send_return_key("cmd_enter") == "xtest"
    assert seen == [
        ((), "Return", 50),
        (("ctrl",), "Return", 50),
        (("super",), "Return", 50),
    ]


def test_xtest_available_delegates_to_x11():
    with mock.patch.object(P.x11, "xtest_available", return_value=True):
        assert P.xtest_available() is True
    with mock.patch.object(P.x11, "xtest_available", side_effect=OSError("no x11")):
        assert P.xtest_available() is False


# ---------------------------------------------------------- Wayland clipboard


def test_wayland_clipboard_snapshot_prefers_text():
    clip = P.WaylandClipboard()
    reads = []

    def fake_paste_bytes(args, timeout):
        reads.append((args, timeout))
        if args == ["--list-types"]:
            return 0, b"image/png\nUTF8_STRING\ntext/plain\n"
        if args == ["--no-newline", "--type", "text/plain"]:
            return 0, b"hello"
        raise AssertionError(args)

    with mock.patch.object(clip, "_paste_bytes", side_effect=fake_paste_bytes):
        snap = clip.snapshot()
    assert snap.is_text and snap.text == "hello"
    assert reads[1][0] == ["--no-newline", "--type", "text/plain"]


def test_wayland_clipboard_snapshot_preserves_binary_when_no_text():
    clip = P.WaylandClipboard()

    def fake_paste_bytes(args, timeout):
        if args == ["--list-types"]:
            return 0, b"image/png\n"
        if args == ["--no-newline", "--type", "image/png"]:
            return 0, b"\x89PNGdata"
        raise AssertionError(args)

    with mock.patch.object(clip, "_paste_bytes", side_effect=fake_paste_bytes):
        snap = clip.snapshot()
    assert snap.mime == "image/png" and snap.data == b"\x89PNGdata" and not snap.is_text

    copied = []
    with mock.patch.object(clip, "_copy", side_effect=lambda args, **kw: copied.append((args, kw)) or True):
        clip.restore(snap)
    assert copied == [(["--type", "image/png"], {"input_bytes": b"\x89PNGdata"})]


def test_wayland_clipboard_restore_none_clears_and_primary_helpers():
    clip = P.WaylandClipboard()
    copied = []
    with mock.patch.object(clip, "_copy", side_effect=lambda args, **kw: copied.append(args) or True):
        clip.restore(None)
        clip.write_primary("hi")
        clip.clear_primary()
        clip.restore_primary("saved")
        clip.restore_primary(None)
    assert copied == [
        ["--clear"],
        ["--primary", "--", "hi"],
        ["--primary", "--clear"],
        ["--primary", "--", "saved"],
        ["--primary", "--clear"],
    ]


def test_wayland_clipboard_write_text_and_read_primary():
    clip = P.WaylandClipboard()
    with mock.patch.object(clip, "_copy", return_value=False):
        with pytest.raises(P.PasteError, match="wl-copy failed"):
            clip.write_text("hi")
    with mock.patch.object(clip, "_paste_bytes", return_value=(0, b"selected")):
        assert clip.read_primary() == "selected"
    with mock.patch.object(clip, "_paste_bytes", return_value=(1, b"")):
        assert clip.read_primary() is None


def test_wayland_clipboard_write_text_sensitive_adds_flag_and_falls_back():
    clip = P.WaylandClipboard()
    calls = []
    with mock.patch.object(clip, "_copy", side_effect=lambda args: calls.append(args) or True):
        clip.write_text("secret", sensitive=True)
        clip.write_text("plain")
    assert calls == [
        ["--sensitive", "--", "secret"],
        ["--", "plain"],
    ]

    # Older wl-copy without --sensitive still gets the transcript copied.
    calls.clear()
    results = iter([False, True])
    with mock.patch.object(clip, "_copy", side_effect=lambda args: calls.append(args) or next(results)):
        clip.write_text("secret", sensitive=True)
    assert calls == [["--sensitive", "--", "secret"], ["--", "secret"]]


def test_actual_wl_clipboard_roundtrip_on_wayland():
    if not P.is_wayland() or not P.is_tool_available("wl-copy") or not P.is_tool_available("wl-paste"):
        pytest.skip("wl-clipboard / Wayland session not available")
    if not os.environ.get("WAYLAND_DISPLAY"):
        pytest.skip("no WAYLAND_DISPLAY in this process")
    clip = P.WaylandClipboard()
    original = clip.snapshot()
    try:
        # Sensitive so the test write does not land in Klipper's history.
        clip.write_text("tinytype clipboard test ✓", sensitive=True)
        snap = clip.snapshot()
        assert snap is not None and snap.is_text and snap.text == "tinytype clipboard test ✓"
    finally:
        clip.restore(original)
    restored = clip.snapshot()
    assert (restored.text if restored else None) == (original.text if original else None)
