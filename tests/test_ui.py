import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, QEvent, QMimeData, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent, QMouseEvent, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QLabel,
    QPushButton,
)

from tinytype import app as app_module
from tinytype import audio, downloads, models, paste
from tinytype.app import Controller, IDLE, RECORDING, TRANSCRIBING
from tinytype.config import Settings
from tinytype.qt_clipboard import QtClipboard, QtClipboardBridge
from tinytype.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    yield app


def wait_until(qapp, predicate, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def icon_has_visible_pixels(icon) -> bool:
    image = icon.pixmap(16, 16).toImage()
    return any(
        image.pixelColor(x, y).alpha() > 0
        for y in range(image.height())
        for x in range(image.width())
    )


def make_tiny_model(scan_dir: Path, name: str = "tiny.tzf") -> Path:
    scan_dir.mkdir(parents=True, exist_ok=True)
    path = scan_dir / name
    path.write_bytes(b"T" * 64)
    return path


def make_whisper_model(scan_dir: Path) -> Path:
    directory = scan_dir / "sherpa-onnx-whisper-tiny"
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("tiny-encoder.int8.onnx", "tiny-decoder.int8.onnx", "tiny-tokens.txt"):
        (directory / name).write_bytes(b"x" * 16)
    return directory


class FakeRecorder:
    def __init__(self):
        self.fail_start = None
        self.fail_exit = None
        self.pcm = b"\x01\x00" * 4000  # 8000 bytes = 0.25 s at 16 kHz mono S16
        self.level = 0.25
        self.duration = 0.25
        self.error = None
        self.started = False
        self.stopped = False

    def start(self):
        if self.fail_start:
            raise RuntimeError(self.fail_start)
        self.started = True

    def stop(self):
        self.stopped = True
        return self.pcm, self.error

    def check_exited(self):
        return self.fail_exit


class FakeEngine:
    def __init__(self, text="hello world", error=None):
        self.text = text
        self.error = error
        self.calls = []
        self.gate: threading.Event | None = None
        self.loaded_model = None
        self.unloaded = False

    def unload(self):
        self.unloaded = True
        self.loaded_model = None

    def transcribe(self, model, audio_path, *, language="", greedy=False, threads=4, on_status=None):
        self.calls.append(
            {
                "model": model,
                "path": Path(audio_path),
                "exists": Path(audio_path).is_file(),
                "language": language,
                "greedy": greedy,
                "threads": threads,
            }
        )
        if on_status:
            on_status("Loading model: fake")
        if self.gate is not None:
            self.gate.wait(3.0)
        if self.error:
            raise RuntimeError(self.error)
        return self.text


def make_settings(tmp_path: Path, model_path: str = "") -> Settings:
    settings = Settings(tmp_path / "settings.json")
    settings.set("scan_dirs", [str(tmp_path / "models")])
    settings.set("model_path", model_path)
    return settings


def make_controller(tmp_path: Path, *, engine=None, recorder=None, paste_func=None, settings=None):
    settings = settings or make_settings(tmp_path)
    recorder = recorder or FakeRecorder()
    engine = engine or FakeEngine()
    clipboard = SimpleNamespace(tag="clipboard")
    pasted = []

    def default_paste(text, paste_settings, clip):
        pasted.append((text, paste_settings, clip))
        return paste.PasteResult(
            status="pasted", method=paste_settings.get("paste_method", "shift_insert"), text=text, tool="dotool"
        )

    controller = Controller(
        settings,
        engine=engine,
        clipboard=clipboard,
        recorder_factory=lambda: recorder,
        paste_func=paste_func or default_paste,
        enable_timers=False,
    )
    return controller, engine, recorder, pasted, clipboard


# ==========================================================================
# Controller / state machine
# ==========================================================================


def test_controller_start_stop_transcribes_pastes_and_cleans_recording(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    settings.set("threads", 3)
    settings.set("language", "en")
    settings.set("greedy", True)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)

    states, transcripts, notifications = [], [], []
    controller.state_changed.connect(lambda s, m: states.append((s, m)))
    controller.transcript_ready.connect(transcripts.append)
    controller.notification.connect(lambda t, m, e: notifications.append((t, m, e)))

    assert controller.selected_model()["path"] == str(model.resolve())
    controller.toggle()
    assert controller.state == RECORDING
    assert recorder.started is True
    assert states[-1][0] == RECORDING

    controller.toggle()
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert controller.status.startswith("Pasted")
    assert "Shift+Insert" in controller.status
    assert "dotool" in controller.status

    assert len(engine.calls) == 1
    call = engine.calls[0]
    assert call["exists"] is True
    assert call["language"] == "en"
    assert call["greedy"] is True
    assert call["threads"] == 3
    assert not call["path"].exists()  # keep_recordings is false by default
    assert path_in_script_cache(call["path"])

    assert len(pasted) == 1
    assert pasted[0][0] == "hello world"
    assert pasted[0][1]["paste_method"] == "shift_insert"
    assert pasted[0][2] is clipboard
    assert transcripts == ["hello world"]
    assert notifications == []
    state_names = [s for s, _ in states]
    assert state_names[:2] == [RECORDING, TRANSCRIBING]
    assert state_names[-1] == IDLE
    history = settings.get("history")
    assert len(history) == 1 and history[0]["text"] == "hello world"
    assert history[0]["duration"] == pytest.approx(0.25, abs=0.01)


def path_in_script_cache(path: Path) -> bool:
    # The path was under the data dir's recordings folder.
    return "recordings" in path.parts


def test_controller_keep_recordings_keeps_wav(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    settings.set("keep_recordings", True)
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)
    controller.toggle()
    controller.toggle()
    assert wait_until(qapp, lambda: controller.state == IDLE)
    saved = engine.calls[0]["path"]
    assert saved.is_file()
    saved.unlink()


def test_controller_paste_failure_and_no_speech(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))

    def failing_paste(text, paste_settings, clip):
        return paste.PasteResult(
            status="failed",
            method="shift_insert",
            text=text,
            error="No tool available to send Shift+Insert on KDE Wayland",
        )

    controller, engine, recorder, _, _ = make_controller(tmp_path, settings=settings, paste_func=failing_paste)
    notes = []
    controller.notification.connect(lambda t, m, e: notes.append((m, e)))
    controller.toggle()
    controller.toggle()
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert "paste failed" in controller.status
    assert "No tool available" in controller.status
    assert notes and notes[-1][1] is True
    assert len(settings.get("history")) == 1  # transcript preserved in history

    # No speech: no history, no paste, informative status.
    engine.text = "   "
    pasted = []
    controller.paste_func = lambda *a: pasted.append(a)
    controller.toggle()
    controller.toggle()
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert controller.status == "No speech detected"
    assert pasted == []
    assert len(settings.get("history")) == 1


def test_controller_transcription_error(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    engine = FakeEngine(error="model exploded")
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, engine=engine, settings=settings)
    notes = []
    controller.notification.connect(lambda t, m, e: notes.append((m, e)))
    controller.toggle()
    controller.toggle()
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert "Transcription failed: model exploded" in controller.status
    assert notes and "model exploded" in notes[-1][0] and notes[-1][1] is True
    assert not engine.calls[0]["path"].exists()
    assert pasted == []
    assert settings.get("history") == []


def test_controller_cancel_while_recording_and_transcribing(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))

    # Cancel while recording: discard PCM, no transcription.
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)
    controller.toggle()
    assert controller.state == RECORDING
    controller.cancel()
    assert controller.state == IDLE
    assert controller.status == "Cancelled"
    assert recorder.stopped is True
    assert engine.calls == []
    assert settings.get("history") == []

    # Cancel while transcribing: engine finishes but no history/paste.
    engine2 = FakeEngine(text="late text")
    engine2.gate = threading.Event()
    controller2, engine2, recorder2, pasted2, _ = make_controller(
        tmp_path, engine=engine2, settings=settings
    )
    states = []
    controller2.state_changed.connect(lambda s, m: states.append((s, m)))
    controller2.toggle()
    controller2.toggle()
    assert controller2.state == TRANSCRIBING
    assert wait_until(qapp, lambda: bool(engine2.calls))
    controller2.cancel()
    assert controller2.state == TRANSCRIBING
    assert states[-1] == (TRANSCRIBING, "Cancelling…")
    engine2.gate.set()
    assert wait_until(qapp, lambda: controller2.state == IDLE)
    assert controller2.status == "Cancelled"
    assert pasted2 == []
    assert settings.get("history") == []
    assert not engine2.calls[0]["path"].exists()


def test_controller_no_model_and_recorder_failures(qapp, tmp_path):
    # No model available.
    empty_settings = make_settings(tmp_path / "empty")
    controller = Controller(
        empty_settings,
        engine=FakeEngine(),
        clipboard=SimpleNamespace(),
        recorder_factory=FakeRecorder,
        paste_func=lambda *a: None,
        enable_timers=False,
    )
    notes = []
    controller.notification.connect(lambda t, m, e: notes.append((m, e)))
    controller.toggle()
    assert controller.state == IDLE
    assert "No model selected" in controller.status
    assert notes and notes[-1][1] is True

    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))

    # arecord fails to start.
    rec = FakeRecorder()
    rec.fail_start = "no microphone"
    controller2, engine2, rec2, pasted2, _ = make_controller(tmp_path, recorder=rec, settings=settings)
    controller2.start_recording()
    assert controller2.state == IDLE
    assert "Could not start recording: no microphone" in controller2.status

    # Recorder exits on its own while recording.
    rec3 = FakeRecorder()
    controller3, engine3, rec3, _, _ = make_controller(tmp_path, recorder=rec3, settings=settings)
    assert controller3.start_recording() is True
    rec3.fail_exit = "device disappeared"
    controller3.recording_tick()
    assert controller3.state == IDLE
    assert "Recording failed: device disappeared" in controller3.status
    assert engine3.calls == []

    # Recording too short.
    rec4 = FakeRecorder()
    rec4.pcm = b"\x00\x00" * 10
    controller4, engine4, rec4, pasted4, _ = make_controller(tmp_path, recorder=rec4, settings=settings)
    controller4.start_recording()
    controller4.stop_recording()
    assert controller4.state == IDLE
    assert "too short" in controller4.status
    assert engine4.calls == [] and pasted4 == []


def test_controller_commands_and_model_bookkeeping(qapp, tmp_path):
    scan = tmp_path / "models"
    watch_dir = tmp_path / "watch"
    model = make_tiny_model(watch_dir, "imported.tzf")
    settings = Settings(tmp_path / "settings.json")
    settings.set("scan_dirs", [str(scan)])
    rec = FakeRecorder()
    controller, engine, rec, pasted, _ = make_controller(tmp_path, recorder=rec, settings=settings)

    shown, quit_asked = [], []
    controller.show_window_requested.connect(lambda: shown.append(True))
    controller.quit_requested.connect(lambda: quit_asked.append(True))
    controller.handle_command(["--show"])
    controller.handle_command(["--quit"])
    assert shown == [True] and quit_asked == [True]

    with pytest.raises(ValueError, match="does not exist"):
        controller.import_model(str(tmp_path / "missing"))
    junk = tmp_path / "junk.bin"
    junk.write_bytes(b"x")
    with pytest.raises(ValueError, match="No supported model"):
        controller.import_model(str(junk))

    selected_events = []
    controller.selection_changed.connect(selected_events.append)
    found = controller.import_model(str(model))
    assert len(found) == 1
    assert settings.get("imported_models") == [str(model.resolve())]
    assert settings.get("model_path") == str(model.resolve())
    assert controller.selected_model()["path"] == str(model.resolve())
    assert selected_events and selected_events[-1]["path"] == str(model.resolve())

    controller.hide_model(str(model))
    assert str(model.resolve()) in settings.get("hidden_models")
    assert settings.get("model_path") == ""
    assert all(m["path"] != str(model.resolve()) for m in controller.models)

    # Importing again un-hides and selects it.
    controller.import_model(str(model))
    assert settings.get("model_path") == str(model.resolve())

    # Commands drive the state machine.
    controller.handle_command(["--toggle-transcription"])
    assert controller.state == RECORDING
    controller.handle_command(["--cancel"])
    assert controller.state == IDLE and controller.status == "Cancelled"


def test_controller_cycles_models_and_languages(qapp, tmp_path):
    scan = tmp_path / "models"
    tiny = make_tiny_model(scan, "a.tzf")
    whisper = make_whisper_model(scan)
    settings = make_settings(tmp_path, str(tiny.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    notes = []
    controller.notification.connect(lambda title, message, error: notes.append((message, error)))
    assert [m["name"] for m in controller.models] == ["a.tzf", "sherpa-onnx-whisper-tiny"]

    # Next model cycles forward and wraps around.
    assert controller.next_model() == str(whisper.resolve())
    assert settings.get("model_path") == str(whisper.resolve())
    assert notes[-1] == ("Model: sherpa-onnx-whisper-tiny", False)
    assert controller.next_model() == str(tiny.resolve())
    assert controller.next_model() == str(whisper.resolve())

    # Next language cycles Auto -> supported languages -> Auto.
    first = models.WHISPER_LANGUAGES[0]
    second = models.WHISPER_LANGUAGES[1]
    assert controller.next_language() == first
    assert settings.get("language") == first
    assert notes[-1] == (f"Language: {first}", False)
    assert controller.next_language() == second
    settings.set("language", models.WHISPER_LANGUAGES[-1])
    assert controller.next_language() == ""
    assert notes[-1] == ("Language: Auto", False)

    # Switching to a model that does not support the active language resets it.
    settings.set("language", "fr")
    controller.select_model(str(tiny.resolve()))
    assert controller.next_model() == str(whisper.resolve())
    controller.select_model(str(whisper.resolve()))
    settings.set("language", "fr")
    assert controller.next_model() == str(tiny.resolve())
    assert settings.get("language") == ""

    # Switching is ignored while recording/transcribing.
    controller.select_model(str(whisper.resolve()))
    controller.toggle()
    assert controller.state == RECORDING
    assert controller.next_language() is None
    assert controller.next_model() is None
    assert notes[-1][1] is True
    controller.cancel()

    # Models without a configurable language report that clearly.
    controller.select_model(str(tiny.resolve()))
    settings.set("model_path", "")
    controller.import_model(str(tiny))
    notes.clear()
    assert controller.next_language() is None
    assert notes[-1][1] is True


def test_controller_auto_unloads_model_after_idle_and_immediately(qapp, tmp_path):
    from tinytype import config

    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(
        tmp_path, settings=settings
    )
    assert config.MODEL_UNLOAD_TIMEOUTS == (
        "never",
        "immediately",
        "min2",
        "min5",
        "min10",
        "min15",
        "hour1",
    )
    assert settings.get("model_unload_timeout") == "min5"

    # Timeout unload waits for the configured idle interval.
    engine.loaded_model = "cached-model"
    controller._model_last_activity = 100.0
    assert controller.check_idle_unload(now=399.0) is False
    assert engine.unloaded is False

    # Recording/transcribing count as activity and never unload the model.
    for busy in (RECORDING, TRANSCRIBING):
        controller.state = busy
        assert controller.check_idle_unload(now=1000.0) is False
        assert engine.unloaded is False
    controller.state = IDLE
    assert controller.check_idle_unload(now=1299.0) is False
    assert controller.check_idle_unload(now=1300.0) is True
    assert engine.unloaded is True
    assert engine.loaded_model is None

    # Never keeps the model loaded no matter how long it is idle.
    settings.set("model_unload_timeout", "never")
    engine.unloaded = False
    engine.loaded_model = "cached-model"
    controller._model_last_activity = 0.0
    assert controller.check_idle_unload(now=10**9) is False
    assert engine.unloaded is False

    # Immediately frees the model when the interaction finishes but keeps the
    # status message from the transcription/paste.
    settings.set("model_unload_timeout", "immediately")
    engine.loaded_model = "cached-model"
    controller._set_idle("Pasted (test)")
    assert engine.unloaded is True
    assert controller.status == "Pasted (test)"

    # The GUI idle-unload timer polls every 10 seconds.
    timer_controller = Controller(
        settings,
        engine=FakeEngine(),
        clipboard=SimpleNamespace(),
        recorder_factory=FakeRecorder,
        paste_func=lambda *a, **k: None,
        enable_timers=True,
    )
    try:
        assert timer_controller._unload_timer.interval() == 10_000
        assert timer_controller._unload_timer.isActive() is True
    finally:
        timer_controller.shutdown()


def test_configure_platform_theme_enables_xdg_portal(monkeypatch):
    monkeypatch.delenv("QT_QPA_PLATFORMTHEME", raising=False)
    app_module._configure_platform_theme()
    assert os.environ.get("QT_QPA_PLATFORMTHEME") == "xdgdesktopportal"

    monkeypatch.setenv("QT_QPA_PLATFORMTHEME", "kde")
    app_module._configure_platform_theme()
    assert os.environ["QT_QPA_PLATFORMTHEME"] == "kde"


def test_make_clipboard_chooses_backend_by_session(qapp, monkeypatch):
    monkeypatch.setattr(paste, "is_wayland", lambda: True)
    clip, bridge = app_module._make_clipboard()
    assert isinstance(clip, paste.WaylandClipboard) and bridge is None

    monkeypatch.setattr(paste, "is_wayland", lambda: False)
    clip, bridge = app_module._make_clipboard()
    assert isinstance(clip, QtClipboard) and isinstance(bridge, QtClipboardBridge)
    bridge.stop()


# ==========================================================================
# Qt clipboard backend
# ==========================================================================


def test_qt_clipboard_bridge_worker_and_restore(qapp):
    cb = QGuiApplication.clipboard()
    if cb is None:
        pytest.skip("no Qt clipboard")
    bridge = QtClipboardBridge()
    clip = QtClipboard(bridge)
    try:
        # Direct call (GUI thread) and snapshot/restore.
        clip.write_text("initial ✓")
        snap = clip.snapshot()
        assert snap is not None and snap.is_text and snap.text == "initial ✓"

        md = QMimeData()
        md.setText("rich")
        md.setData("application/x-tinytype-test", QByteArray(b"abc123"))
        cb.setMimeData(md)
        rich_snap = clip.snapshot()
        clip.write_text("replaced")
        assert cb.text() == "replaced"
        clip.write_text("secret transcript", sensitive=True)
        assert cb.text() == "secret transcript"
        sensitive_mime = cb.mimeData()
        assert sensitive_mime is not None
        assert bytes(sensitive_mime.data("x-kde-passwordManagerHint")) == b"secret"
        clip.restore(rich_snap)
        restored = cb.mimeData()
        assert bytes(restored.data("application/x-tinytype-test")) == b"abc123"
        assert cb.text() == "rich"

        # Worker-thread call is marshalled to the GUI thread through the bridge.
        result = {}

        def worker():
            try:
                result["before"] = clip.snapshot().text
                clip.write_text("from worker ✓")
                result["after"] = clip.snapshot().text
                clip.restore(snap)
                result["final"] = clip.snapshot().text
            except Exception as exc:  # noqa: BLE001
                result["error"] = repr(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.time() + 3
        while thread.is_alive() and time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.005)
        thread.join(timeout=1)
        assert "error" not in result, result
        assert result == {"before": "rich", "after": "from worker ✓", "final": "initial ✓"}

        # Primary selection helpers exist; reading an unset selection is None.
        assert clip.read_primary() in (None, "")
    finally:
        bridge.stop()


# ==========================================================================
# Main window / tabs
# ==========================================================================


def test_window_construction_tabs_and_settings_persistence(qapp, tmp_path):
    whisper = make_whisper_model(tmp_path / "models")
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        assert window.tabs.count() == 5
        assert window.status_label.text() == controller.status
        assert window.toggle_btn.text() == "Start Recording"
        assert window.cancel_btn.isEnabled() is False

        # Single discovered model is auto-selected and appears in the merged
        # installed + downloadable model list.
        assert settings.get("model_path") == str(whisper.resolve())
        mt = window.model_tab
        row = mt.find_model_row(whisper.name, source="local")
        assert row >= 0
        assert mt.table.item(row, 0).text() == whisper.name
        assert icon_has_visible_pixels(mt.table.item(row, 0).icon())
        assert mt.find_model_row("en-ru-uk.tzf.gz", source="catalog") >= 0
        assert window.model_tab.language_combo.isEnabled()
        assert window.model_tab.language_combo.count() == len(models.WHISPER_LANGUAGES) + 1
        assert window.model_tab.language_combo.itemData(0) == ""

        idx = window.model_tab.language_combo.findData("fr")
        assert idx > 0
        window.model_tab.language_combo.setCurrentIndex(idx)
        assert settings.get("language") == "fr"

        window.model_tab.threads_spin.setValue(6)
        assert settings.get("threads") == 6
        window.model_tab.greedy_check.setChecked(True)
        assert settings.get("greedy") is True
        # Changing options must not lose model selection.
        assert controller.selected_model()["kind"] == "whisper"

        # --- Paste tab -------------------------------------------------
        pt = window.paste_tab
        assert pt.script_edit.isEnabled() is False
        assert pt.auto_submit_key_combo.isEnabled() is False
        pt.method_combo.setCurrentIndex(pt.method_combo.findData("ctrl_v"))
        assert settings.get("paste_method") == "ctrl_v"
        pt.method_combo.setCurrentIndex(pt.method_combo.findData("external_script"))
        assert settings.get("paste_method") == "external_script"
        assert pt.script_edit.isEnabled() is True
        assert pt.script_browse_btn.isEnabled() is True
        pt.script_edit.setText("/bin/true")
        pt.script_edit.editingFinished.emit()
        assert settings.get("external_script_path") == "/bin/true"
        pt.delay_before_spin.setValue(123)
        assert settings.get("paste_delay_ms") == 123
        pt.delay_after_spin.setValue(456)
        assert settings.get("paste_delay_after_ms") == 456
        pt.clipboard_combo.setCurrentIndex(pt.clipboard_combo.findData("copy_to_clipboard"))
        assert settings.get("clipboard_handling") == "copy_to_clipboard"
        pt.trailing_space_check.setChecked(True)
        assert settings.get("append_trailing_space") is True
        pt.auto_submit_check.setChecked(True)
        assert settings.get("auto_submit") is True
        assert pt.auto_submit_key_combo.isEnabled() is True
        pt.auto_submit_key_combo.setCurrentIndex(pt.auto_submit_key_combo.findData("ctrl_enter"))
        assert settings.get("auto_submit_key") == "ctrl_enter"
        pt.tool_combo.setCurrentIndex(pt.tool_combo.findData("ydotool"))
        assert settings.get("typing_tool") == "ydotool"
        pt.refresh_tools()
        assert pt.tool_combo.currentData() == "ydotool"
        pt.method_combo.setCurrentIndex(pt.method_combo.findData("none"))
        assert settings.get("paste_method") == "none"
        assert pt.script_edit.isEnabled() is False
        assert pt.auto_submit_check.isEnabled() is False

        # Switching back to a clipboard method re-enables clipboard controls.
        pt.method_combo.setCurrentIndex(pt.method_combo.findData("shift_insert"))
        assert pt.delay_before_spin.isEnabled() and pt.auto_submit_check.isEnabled()

        # --- Shortcut tab ---------------------------------------------
        st = window.shortcut_tab
        assert st.toggle_edit.text().endswith("--toggle-transcription")
        assert st.toggle_apply_btn.text() == "Apply"
        assert st.next_language_apply_btn.text() == "Apply"
        assert st.next_model_apply_btn.text() == "Apply"
        assert not hasattr(st, "cancel_edit")
        assert st.signal_edit.text() == "pkill -USR2 -n tinytype"
        assert "KDE Plasma" in st.instructions.toPlainText()
        assert "GNOME" in st.instructions.toPlainText()
        st.refresh()
        assert st.toggle_edit.text().endswith("--toggle-transcription")

        # --- Diagnostics tab ------------------------------------------
        dt = window.diagnostics_tab
        text = dt.view.toPlainText()
        assert "TinyType 0.3.0" in text
        assert "Session:" in text
        assert "Tools:" in text
        assert "wl-copy" in text and "arecord" in text and "PyAV" in text
        assert str(settings.path) in text
        assert "sherpa-onnx-whisper-tiny" in text
        assert "Models found: 1" in text
        dt.refresh()
        assert "Models found: 1" in dt.view.toPlainText()

        # --- History tab ----------------------------------------------
        settings.add_history("first line", model="whisper", duration=1.5)
        settings.add_history("second\nline", model="whisper", duration=0.0)
        ht = window.history_tab
        ht.refresh()
        assert ht.table.rowCount() == 2
        assert ht.table.item(0, 0).data(0x0100) == "second\nline"
        assert "⏎" in ht.table.item(0, 3).text()
        ht.table.selectRow(0)
        qapp.processEvents()
        assert ht.copy_btn.isEnabled() is True
        ht._copy_selected()
        assert ht.status_label.text() == "Copied to clipboard."
        ht._clear()
        assert settings.get("history") == []
        assert ht.table.rowCount() == 0

        # Tab switching triggers refreshes without errors.
        for i in range(window.tabs.count()):
            window.tabs.setCurrentIndex(i)
            qapp.processEvents()

        # Unknown/extra model names in language settings are normalised.
        controller.set_setting("language", "not-a-language")
        window.model_tab.on_selection_changed(controller.selected_model())
        assert settings.get("language") == ""
    finally:
        window.close()


def test_window_follows_controller_state_and_close_to_tray(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    window.show()
    try:
        window._on_progress(0.5, 3.2)
        assert window.level_bar.value() == 50
        assert window.duration_label.text() == "3.2 s"
        assert window.recording_row.isHidden() is True

        controller.toggle()
        assert controller.state == RECORDING
        assert window.toggle_btn.text() == "Stop & Transcribe"
        assert window.cancel_btn.isEnabled() is True
        assert window.recording_row.isHidden() is False
        assert "dc2626" in window.toggle_btn.styleSheet()

        controller.cancel()
        assert controller.state == IDLE
        assert window.toggle_btn.text() == "Start Recording"
        assert window.cancel_btn.isEnabled() is False
        assert window.recording_row.isHidden() is True
        assert "dc2626" not in window.toggle_btn.styleSheet()

        controller.transcript_ready.emit("hello\nthere")
        assert window.transcript_edit.toPlainText() == "hello\nthere"
        assert window.copy_transcript_btn.isEnabled() is True
        window._copy_transcript()
        assert "Copied" in window.paste_label.text()

        # Paste through real state changes updates status label.
        controller.toggle()
        controller.toggle()
        assert wait_until(qapp, lambda: controller.state == IDLE)
        assert window.toggle_btn.text() == "Start Recording"
        assert window.transcript_edit.toPlainText() == "hello world"
        assert window.status_label.text().startswith("Pasted")
    finally:
        window.close()

    # With a tray available, closing hides the window instead of quitting.
    window2 = MainWindow(controller, tray_available=True)
    window2.show()
    qapp.processEvents()
    assert window2.isVisible()
    window2.close()
    qapp.processEvents()
    assert window2.isVisible() is False
    window2.show_and_raise()
    qapp.processEvents()
    assert window2.isVisible()
    window2.hide()


def test_window_manager_destroys_hidden_window_and_recreates_it(qapp, tmp_path, monkeypatch):
    from shiboken6 import isValid

    from tinytype.app import WindowManager
    from tinytype.ui import icons

    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    monkeypatch.setattr(downloads, "fetch_catalog", lambda *a, **k: [])
    manager = WindowManager(controller, tray_available=True, icon=icons.app_icon())
    try:
        assert manager.window is None
        manager.show_and_raise()
        qapp.processEvents()
        first = manager.window
        assert first is not None and first.isVisible()
        assert first.transcript_edit.toPlainText() == ""
        controller.last_transcript = "kept across window recreation"

        first.close()
        qapp.processEvents()
        assert first.isVisible() is False
        assert wait_until(qapp, lambda: manager.window is None)
        qapp.processEvents()
        assert isValid(first) is False

        # Controller signals must no longer target the destroyed window.
        controller.refresh_models()
        qapp.processEvents()
        assert manager.window is None

        manager.show_and_raise()
        qapp.processEvents()
        second = manager.window
        assert second is not None and second is not first and second.isVisible()
        assert second.transcript_edit.toPlainText() == "kept across window recreation"
        assert second.copy_transcript_btn.isEnabled() is True
    finally:
        manager.shutdown()
        qapp.processEvents()


def test_background_mode_without_tray_and_start_minimized(tmp_path):
    settings = make_settings(tmp_path)
    args = SimpleNamespace(no_tray=False, start_minimized=True, start_hidden=False)
    assert app_module.background_mode_enabled(args, settings) is True
    assert app_module.should_start_minimized(args, settings) is True

    args.start_minimized = False
    settings.set("start_minimized", False)
    assert app_module.should_start_minimized(args, settings) is False

    settings.set("start_minimized", True)
    settings.set("show_tray", False)
    assert app_module.background_mode_enabled(args, settings) is False
    assert app_module.should_start_minimized(args, settings) is False

    settings.set("show_tray", True)
    no_tray = SimpleNamespace(no_tray=True, start_minimized=True, start_hidden=False)
    assert app_module.background_mode_enabled(no_tray, settings) is False
    assert app_module.should_start_minimized(no_tray, settings) is False


def test_window_close_hides_in_background_without_tray_host(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    # GNOME has no tray host, but background_enabled keeps the app resident.
    window = MainWindow(controller, tray_available=False, background_enabled=True)
    try:
        window.show()
        qapp.processEvents()
        hidden = []
        window.hide_to_tray.connect(hidden.append)
        window.close()
        qapp.processEvents()
        assert window.isVisible() is False
        assert hidden == [window]

        # Reopening (e.g. a second launch forwarding --show) shows the same
        # window again instead of quitting the app.
        window.show_and_raise()
        qapp.processEvents()
        assert window.isVisible() is True

        # Explicitly turning off the tray/background option restores close=quit.
        settings.set("show_tray", False)
        window.close()
        qapp.processEvents()
        assert window.isVisible() is False
    finally:
        settings.set("show_tray", True)
        window.close()


def test_window_manager_keeps_background_resident_without_tray(qapp, tmp_path, monkeypatch):
    from shiboken6 import isValid

    from tinytype.app import WindowManager
    from tinytype.ui import icons

    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    monkeypatch.setattr(downloads, "fetch_catalog", lambda *a, **k: [])
    manager = WindowManager(
        controller,
        tray_available=False,
        background_enabled=True,
        icon=icons.app_icon(),
    )
    try:
        manager.show_and_raise()
        qapp.processEvents()
        first = manager.window
        assert first is not None and first.isVisible()
        first.close()
        qapp.processEvents()
        assert wait_until(qapp, lambda: manager.window is None)
        assert isValid(first) is False

        manager.show_and_raise()
        qapp.processEvents()
        second = manager.window
        assert second is not None and second is not first and second.isVisible()
    finally:
        manager.shutdown()
        qapp.processEvents()


def test_start_minimized_requested_from_flag_or_setting(tmp_path):
    from types import SimpleNamespace

    settings = make_settings(tmp_path)
    assert app_module.start_minimized_requested(SimpleNamespace(start_minimized=False, start_hidden=False), settings) is False
    assert app_module.start_minimized_requested(SimpleNamespace(start_minimized=True, start_hidden=False), settings) is True
    assert app_module.start_minimized_requested(SimpleNamespace(start_minimized=False, start_hidden=True), settings) is True
    settings.set("start_minimized", True)
    assert app_module.start_minimized_requested(SimpleNamespace(start_minimized=False, start_hidden=False), settings) is True
    settings.set("start_minimized", False)
    settings.set("start_hidden", True)
    assert app_module.start_minimized_requested(SimpleNamespace(start_minimized=False, start_hidden=False), settings) is True


def test_model_tab_empty_state_and_import_hide(qapp, tmp_path):
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        fallback_count = len(downloads.fallback_catalog())
        # With no local models the merged list still shows downloadable TinyASR
        # models from the built-in catalog.
        assert mt.table.rowCount() == fallback_count + 1
        assert mt.table.isHidden() is False
        # Even with no installed models the downloadable section is labelled.
        assert mt._table_rows[0] is None
        assert mt.find_model_row("en-ru-uk.tzf.gz", source="catalog") >= 0
        assert not hasattr(mt, "empty_label")
        assert not hasattr(mt, "path_label")
        assert mt.table.property("embedded") is True
        assert mt.language_combo.isEnabled() is False
        assert mt.remove_btn.isEnabled() is False

        imported_dir = tmp_path / "elsewhere"
        model = make_tiny_model(imported_dir, "outside.tzf")
        controller.import_model(str(model))
        qapp.processEvents()
        row = mt.find_model_row("outside.tzf", source="local")
        assert row >= 0
        assert mt.table.rowCount() == fallback_count + 2
        assert icon_has_visible_pixels(mt.table.item(row, 0).icon())
        assert mt.remove_btn.isEnabled() is True
        assert mt.language_combo.isEnabled() is False  # fake .tzf has unreadable metadata

        mt._remove_selected()
        qapp.processEvents()
        assert mt.find_model_row("outside.tzf") < 0
        assert mt.table.rowCount() == fallback_count + 1
        assert settings.get("model_path") == ""
        assert settings.get("hidden_models") == [str(model.resolve())]
    finally:
        window.close()


def test_model_tab_selecting_row_updates_controller(qapp, tmp_path):
    scan = tmp_path / "models"
    a = make_tiny_model(scan, "a.tzf")
    b = make_tiny_model(scan, "b.tzf.gz")
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        row_a = mt.find_model_row("a.tzf", source="local")
        row_b = mt.find_model_row("b.tzf.gz", source="local")
        assert row_a >= 0 and row_b >= 0
        # No auto-selection when more than one model exists.
        assert settings.get("model_path") == ""
        mt.table.selectRow(row_b)
        qapp.processEvents()
        assert settings.get("model_path") == str(b.resolve())
        assert controller.selected_model()["path"] == str(b.resolve())
        assert not icon_has_visible_pixels(mt.table.item(row_a, 0).icon())
        assert icon_has_visible_pixels(mt.table.item(row_b, 0).icon())
        assert mt.table.item(row_b, 0).font().bold() is True
        assert mt.table.item(row_a, 0).font().bold() is False

        # External selection (controller API) updates the table selection and
        # moves the check indicator to the active model.
        controller.select_model(str(a.resolve()))
        assert mt.table.currentRow() == row_a
        assert settings.get("model_path") == str(a.resolve())
        assert icon_has_visible_pixels(mt.table.item(row_a, 0).icon())
        assert not icon_has_visible_pixels(mt.table.item(row_b, 0).icon())

        # Selecting a downloadable catalog row does not change the active model.
        remote_row = mt.find_model_row("en-ru-uk.tzf.gz", source="catalog")
        assert remote_row >= 0
        mt.table.selectRow(remote_row)
        qapp.processEvents()
        assert settings.get("model_path") == str(a.resolve())
        assert mt.download_btn.isEnabled() is True
        assert mt.remove_btn.isEnabled() is False
    finally:
        window.close()


def test_model_page_unload_timeout_setting(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(
        tmp_path, settings=settings
    )
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        combo = mt.unload_timeout_combo
        labels = [combo.itemText(i) for i in range(combo.count())]
        assert labels == [
            "Never",
            "Immediately",
            "After 2 minutes",
            "After 5 minutes",
            "After 10 minutes",
            "After 15 minutes",
            "After 1 hour",
        ]
        assert combo.currentData() == "min5"
        combo.setCurrentIndex(combo.findData("min15"))
        assert settings.get("model_unload_timeout") == "min15"

        settings.set("model_unload_timeout", "immediately")
        mt._load_option_widgets()
        assert combo.currentData() == "immediately"
        combo.setCurrentIndex(combo.findData("never"))
        assert settings.get("model_unload_timeout") == "never"
    finally:
        window.close()


def test_model_tab_import_uses_qt_file_dialog(qapp, tmp_path, monkeypatch):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(
        tmp_path, settings=settings
    )
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        imported = []
        monkeypatch.setattr(mt, "_do_import", imported.append)
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileName",
            lambda *args, **kwargs: (str(model), "TinyASR models (*.tzf)"),
        )
        monkeypatch.setattr(
            QFileDialog,
            "getExistingDirectory",
            lambda *args, **kwargs: str(model.parent),
        )
        mt._import_file()
        mt._import_folder()
        assert imported == [str(model), str(model.parent)]
    finally:
        window.close()


def test_model_table_fits_twelve_rows_and_has_not_installed_section(qapp, tmp_path):
    scan = tmp_path / "models"
    for i in range(8):
        make_tiny_model(scan, f"model-{i}.tzf")
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        window.show()
        qapp.processEvents()
        mt = window.model_tab
        assert mt.find_model_row("model-7.tzf", source="local") >= 0
        assert mt.table.rowCount() == 8 + len(downloads.fallback_catalog()) + 1
        assert mt.table.property("embedded") is True
        row_height = mt.table.verticalHeader().defaultSectionSize()
        header_height = mt.table.horizontalHeader().height()
        section_height = 39
        # Twelve model rows fit without the table's own scrollbar, even with
        # the section header between installed and not-installed models.
        assert mt.table.minimumHeight() >= header_height + 12 * row_height + section_height
        assert mt.table.viewport().height() >= 12 * row_height + section_height

        # Installed models come first, then a spaced divider with a
        # "Not installed" header, then the downloadable catalog models.
        last_local = mt.find_model_row("model-7.tzf", source="local")
        first_catalog = mt.find_model_row("am.tzf.gz", source="catalog")
        assert first_catalog == last_local + 2
        header_row = last_local + 1
        assert mt._table_rows[header_row] is None
        assert mt.table.rowHeight(header_row) == section_height
        header_widget = mt.table.cellWidget(header_row, 0)
        assert header_widget is not None
        assert [label.text() for label in header_widget.findChildren(QLabel)] == ["Not installed"]
        assert header_widget.findChildren(QFrame, "rowDivider")

        # Hovering an unselected model row highlights the whole row.
        selected_row = mt.table.currentRow()
        hover_row = mt.find_model_row("model-3.tzf", source="local")
        assert hover_row != selected_row
        rect = mt.table.visualItemRect(mt.table.item(hover_row, 0))
        point = rect.center()
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            point,
            point,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(mt.table.viewport(), move)
        qapp.processEvents()
        assert mt._hover_row == hover_row

        # The custom delegate paints the hover background across every column
        # in the row, not just the cell under the pointer.
        mt.table.viewport().repaint()
        image = mt.table.viewport().grab().toImage()
        hover_color = "#444240"
        for column in range(mt.table.columnCount()):
            cell = mt.table.visualItemRect(mt.table.item(hover_row, column))
            x = max(cell.left() + 2, cell.right() - 2)
            y = cell.center().y()
            assert image.pixelColor(x, y).name().lower() == hover_color

        qapp.sendEvent(mt.table.viewport(), QEvent(QEvent.Type.Leave))
        qapp.processEvents()
        assert mt._hover_row == -1
        mt.table.viewport().repaint()
        image = mt.table.viewport().grab().toImage()
        cell = mt.table.visualItemRect(mt.table.item(hover_row, 0))
        x = max(cell.left() + 2, cell.right() - 2)
        assert image.pixelColor(x, cell.center().y()).name().lower() not in {
            hover_color,
            "#234d46",
        }
        # The table fills the bordered models card edge-to-edge, like the old
        # download dialog's table filled its remaining space.
        table_holder = mt.table.parentWidget()
        assert table_holder.layout().contentsMargins().left() == 0
        assert table_holder.layout().contentsMargins().top() == 0
        assert table_holder.layout().contentsMargins().right() == 0
        assert table_holder.layout().contentsMargins().bottom() == 0
    finally:
        window.close()


# ==========================================================================
# Shortcut activation modes and settings
# ==========================================================================


def test_controller_push_to_talk_shortcut(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    settings.set("shortcut_activation", "push_to_talk")
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)

    # Release without a press is ignored.
    controller.handle_shortcut_event(False, 1.0)
    assert controller.state == IDLE

    controller.handle_shortcut_event(True, 10.0)
    assert controller.state == RECORDING
    assert recorder.started is True
    assert "release" in controller.status
    # Repeated presses while held are ignored in hold modes.
    controller.handle_shortcut_event(True, 10.1)
    assert controller.state == RECORDING
    controller.handle_shortcut_event(False, 10.2)
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert controller.status.startswith("Pasted")
    assert len(pasted) == 1


def test_controller_toggle_and_hold_or_toggle_shortcuts(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))

    # Toggle: press starts, release ignored, next press stops.
    settings.set("shortcut_activation", "toggle")
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)
    controller.handle_shortcut_event(True, 1.0)
    assert controller.state == RECORDING
    controller.handle_shortcut_event(False, 1.1)
    assert controller.state == RECORDING
    controller.handle_shortcut_event(True, 2.0)
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)

    # Hold-or-toggle: short release locks recording; next press stops.
    settings.set("shortcut_activation", "hold_or_toggle")
    settings.set("hold_threshold_ms", 300)
    rec2 = FakeRecorder()
    controller2, engine2, rec2, pasted2, _ = make_controller(
        tmp_path, recorder=rec2, settings=settings
    )
    controller2.handle_shortcut_event(True, 10.0)
    assert controller2.state == RECORDING
    controller2.handle_shortcut_event(False, 10.1)  # tap < 300 ms
    assert controller2.state == RECORDING
    assert rec2.stopped is False
    assert "press the shortcut again" in controller2.status
    controller2.handle_shortcut_event(True, 11.0)
    assert controller2.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller2.state == IDLE)

    # Hold-or-toggle: long hold stops on release.
    rec3 = FakeRecorder()
    controller3, engine3, rec3, pasted3, _ = make_controller(
        tmp_path, recorder=rec3, settings=settings
    )
    controller3.handle_shortcut_event(True, 20.0)
    assert controller3.state == RECORDING
    controller3.handle_shortcut_event(False, 20.4)  # 400 ms >= 300 ms
    assert controller3.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller3.state == IDLE)
    assert len(pasted3) == 1


def test_controller_shortcut_listener_lifecycle(qapp, tmp_path, monkeypatch):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)
    statuses = []
    controller.shortcut_status_changed.connect(lambda m, ok: statuses.append((m, ok)))

    class FakeListener:
        created = []

        def __init__(self, binding, callback):
            import tinytype.x11 as x11

            self.parsed = x11.parse_shortcut(binding)
            self.callback = callback
            self.started = False
            self.stopped = False
            FakeListener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        @property
        def running(self):
            return self.started and not self.stopped

    monkeypatch.setattr(app_module.global_shortcut, "X11ShortcutListener", FakeListener)
    controller.start_global_shortcuts()
    assert controller.shortcut_active is True
    assert FakeListener.created[-1].started is True
    assert "ctrl+alt+space" in controller.shortcut_status
    assert statuses[-1][1] is True

    controller.set_setting("shortcut_activation", "toggle")
    assert "press to start/stop" in controller.shortcut_status
    assert FakeListener.created[-1].started is True

    controller.set_setting("transcribe_shortcut", "ctrl+shift+f9")
    assert FakeListener.created[0].stopped is True
    assert FakeListener.created[-1].parsed.canonical == "ctrl+shift+f9"

    # Emitting from the listener thread queues events processed on the Qt side.
    controller._shortcut_listener.callback(True, 30.0)
    assert controller.state == IDLE
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    controller.shutdown()
    assert FakeListener.created[-1].stopped is True
    assert recorder.stopped is True

    # A conflicting binding reports the error instead of raising at startup.
    settings2 = make_settings(tmp_path / "conflict", str(model.resolve()))
    controller2, _, _, _, _ = make_controller(tmp_path / "conflict", settings=settings2)

    class FailingListener:
        def __init__(self, binding, callback):
            raise app_module.global_shortcut.x11.ShortcutError("already in use")

    monkeypatch.setattr(app_module.global_shortcut, "X11ShortcutListener", FailingListener)
    notes = []
    controller2.notification.connect(lambda t, m, e: notes.append((m, e)))
    controller2.start_global_shortcuts()
    assert controller2.shortcut_active is False
    assert "unavailable" in controller2.shortcut_status
    assert "already in use" in controller2.shortcut_status
    assert notes and notes[-1][1] is True


def test_controller_portal_shortcut_ready_events_and_lifecycle(
    qapp, tmp_path, monkeypatch
):
    scan = tmp_path / "models"
    tiny = make_tiny_model(scan, "a.tzf")
    whisper = make_whisper_model(scan)
    settings = make_settings(tmp_path, str(whisper.resolve()))
    settings.set("next_language_shortcut", "ctrl+alt+l")
    settings.set("next_model_shortcut", "ctrl+alt+m")
    controller, engine, recorder, pasted, _ = make_controller(
        tmp_path, settings=settings
    )
    statuses = []
    controller.shortcut_status_changed.connect(
        lambda message, active: statuses.append((message, active))
    )

    class FakePortalListener:
        created = []

        def __init__(self, bindings, callback, control_callback=None):
            self.bindings = dict(bindings)
            self.callback = callback
            self.control_callback = control_callback
            self.started = False
            self.stopped = False
            FakePortalListener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        @property
        def running(self):
            return self.started and not self.stopped

        def control(self, kind, payload):
            self.control_callback(kind, payload)

        def event(self, action, pressed, at):
            self.callback(action, pressed, at)

    class UnexpectedX11Listener:
        def __init__(self, *args, **kwargs):
            raise AssertionError("portal backend should be preferred on GNOME Wayland")

    monkeypatch.delenv("TINYTYPE_SHORTCUT_BACKEND", raising=False)
    monkeypatch.setattr(app_module.paste, "is_gnome_wayland", lambda: True)
    monkeypatch.setattr(
        app_module.portal_shortcut, "PortalShortcutListener", FakePortalListener
    )
    monkeypatch.setattr(
        app_module.global_shortcut, "X11ShortcutListener", UnexpectedX11Listener
    )

    controller.start_global_shortcuts()
    assert len(FakePortalListener.created) == 1
    portal = FakePortalListener.created[0]
    assert portal.started is True
    assert portal.bindings == {
        "transcribe": "ctrl+alt+space",
        "next_language": "ctrl+alt+l",
        "next_model": "ctrl+alt+m",
    }
    assert "portal" in controller.shortcut_status.lower()
    assert controller.shortcut_active is False

    portal.control("waiting", "Waiting for Wayland desktop portal shortcut permission…")
    controller.process_shortcut_events()
    assert "Waiting for Wayland desktop portal" in controller.shortcut_status
    assert controller.shortcut_active is False

    portal.control(
        "ready",
        {
            "transcribe": "CTRL+ALT+space",
            "next_language": "CTRL+ALT+L",
            "next_model": "CTRL+ALT+M",
        },
    )
    controller.process_shortcut_events()
    assert controller.shortcut_active is True
    assert "via Wayland portal" in controller.shortcut_status
    assert "CTRL+ALT+space" in controller.shortcut_status
    assert "hold to record" in controller.shortcut_status
    assert statuses[-1][1] is True

    # Changing the activation mode updates the portal status without restarting.
    controller.set_setting("shortcut_activation", "toggle")
    assert len(FakePortalListener.created) == 1
    assert "via Wayland portal" in controller.shortcut_status
    assert "press to start/stop" in controller.shortcut_status
    controller.set_setting("shortcut_activation", "push_to_talk")
    assert "hold to record" in controller.shortcut_status

    # Activated starts recording and Deactivated stops/transcribes.
    portal.event("transcribe", True, 10.0)
    assert controller.state == IDLE  # queued from the portal thread
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    assert recorder.started is True
    portal.event("transcribe", False, 10.2)
    controller.process_shortcut_events()
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert len(pasted) == 1

    # Optional switching shortcuts work through the same portal session.
    portal.event("next_language", True, 20.0)
    controller.process_shortcut_events()
    assert settings.get("language") == models.WHISPER_LANGUAGES[0]
    language = settings.get("language")
    portal.event("next_language", False, 20.1)
    controller.process_shortcut_events()
    assert settings.get("language") == language
    portal.event("next_model", True, 21.0)
    controller.process_shortcut_events()
    assert settings.get("model_path") == str(tiny.resolve())

    # Capture suspension closes the portal session; resume creates a new one.
    controller.suspend_global_shortcuts()
    assert portal.stopped is True
    assert "paused" in controller.shortcut_status
    assert controller.shortcut_active is False
    controller.resume_global_shortcuts()
    assert len(FakePortalListener.created) == 2
    portal2 = FakePortalListener.created[1]
    assert portal2.started is True
    assert portal2.bindings["transcribe"] == "ctrl+alt+space"

    controller.set_setting("transcribe_shortcut", "ctrl+shift+f9")
    assert portal2.stopped is True
    assert len(FakePortalListener.created) == 3
    portal3 = FakePortalListener.created[2]
    assert portal3.bindings["transcribe"] == "ctrl+shift+f9"

    controller.shutdown()
    assert portal3.stopped is True


def test_controller_portal_failure_falls_back_to_x11(qapp, tmp_path, monkeypatch):
    import tinytype.x11 as x11

    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, _ = make_controller(
        tmp_path, settings=settings
    )

    class FakePortalListener:
        created = []

        def __init__(self, bindings, callback, control_callback=None):
            self.bindings = dict(bindings)
            self.callback = callback
            self.control_callback = control_callback
            self.started = False
            self.stopped = False
            FakePortalListener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        def fail(self, message):
            self.control_callback("failed", message)

    class FakeX11Listener:
        created = []

        def __init__(self, binding, callback):
            self.parsed = x11.parse_shortcut(binding)
            self.callback = callback
            self.started = False
            self.stopped = False
            FakeX11Listener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        @property
        def running(self):
            return self.started and not self.stopped

    monkeypatch.setenv("TINYTYPE_SHORTCUT_BACKEND", "portal")
    monkeypatch.setattr(
        app_module.portal_shortcut, "PortalShortcutListener", FakePortalListener
    )
    monkeypatch.setattr(
        app_module.global_shortcut, "X11ShortcutListener", FakeX11Listener
    )

    controller.start_global_shortcuts()
    assert len(FakePortalListener.created) == 1
    portal = FakePortalListener.created[0]
    portal.fail("dialog dismissed")
    controller.process_shortcut_events()
    assert portal.stopped is True
    assert len(FakeX11Listener.created) == 1
    fallback = FakeX11Listener.created[0]
    assert fallback.started is True
    assert fallback.parsed.canonical == "ctrl+alt+space"
    assert controller.shortcut_active is True
    assert "X11 fallback" in controller.shortcut_status
    controller.shutdown()
    assert fallback.stopped is True

    # If both portal and X11 fail, report both errors and notify the user.
    settings2 = make_settings(tmp_path / "bothfail", str(model.resolve()))
    controller2, _, _, _, _ = make_controller(
        tmp_path / "bothfail", settings=settings2
    )
    notes = []
    controller2.notification.connect(lambda t, m, e: notes.append((m, e)))

    class FailingX11Listener:
        def __init__(self, binding, callback):
            raise app_module.global_shortcut.x11.ShortcutError("already grabbed")

    monkeypatch.setattr(
        app_module.global_shortcut, "X11ShortcutListener", FailingX11Listener
    )
    controller2.start_global_shortcuts()
    portal2 = FakePortalListener.created[-1]
    portal2.fail("portal unavailable")
    controller2.process_shortcut_events()
    assert portal2.stopped is True
    assert controller2.shortcut_active is False
    assert "unavailable" in controller2.shortcut_status
    assert "already grabbed" in controller2.shortcut_status
    assert "portal unavailable" in controller2.shortcut_status
    assert notes and notes[-1][1] is True
    controller2.shutdown()


def test_controller_fallback_shortcuts_bind_through_portal(
    qapp, tmp_path, monkeypatch
):
    scan = tmp_path / "models"
    tiny = make_tiny_model(scan, "a.tzf")
    whisper = make_whisper_model(scan)
    settings = make_settings(tmp_path, str(whisper.resolve()))
    settings.set("next_language_shortcut", "ctrl+alt+l")
    settings.set("next_model_shortcut", "ctrl+alt+m")
    controller, engine, recorder, pasted, _ = make_controller(
        tmp_path, settings=settings
    )
    statuses = []
    controller.fallback_shortcut_status.connect(
        lambda action, state, message: statuses.append((action, state, message))
    )

    class FakePortalListener:
        created = []

        def __init__(self, bindings, callback, control_callback=None):
            self.bindings = dict(bindings)
            self.callback = callback
            self.control_callback = control_callback
            self.started = False
            self.stopped = False
            FakePortalListener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        def control(self, kind, payload):
            self.control_callback(kind, payload)

        def event(self, action, pressed, at):
            self.callback(action, pressed, at)

    monkeypatch.setattr(
        app_module.portal_shortcut, "PortalShortcutListener", FakePortalListener
    )

    controller.apply_fallback_shortcut("toggle")
    listener = FakePortalListener.created[-1]
    assert listener.started is True
    assert listener.bindings == {"fallback_toggle": "ctrl+alt+space"}
    assert statuses[-1][0:2] == ("toggle", "waiting")
    listener.control("waiting", "Waiting for permission")
    controller.process_shortcut_events()
    assert statuses[-1][0:2] == ("toggle", "waiting")
    listener.control("ready", {"fallback_toggle": "CTRL+ALT+space"})
    controller.process_shortcut_events()
    assert statuses[-1] == (
        "toggle",
        "ready",
        "Toggle recording shortcut added via desktop portal: CTRL+ALT+space",
    )
    assert listener.stopped is False

    # Fallback recording follows the activation mode through portal edges.
    # Default push-to-talk: Activated starts, Deactivated stops/transcribes.
    listener.event("fallback_toggle", True, 1.0)
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    assert "release" in controller.status
    listener.event("fallback_toggle", False, 1.1)
    controller.process_shortcut_events()
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert len(pasted) == 1

    # Toggle: press starts, release is ignored, next press stops.
    controller.set_setting("shortcut_activation", "toggle")
    listener.event("fallback_toggle", True, 2.0)
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    listener.event("fallback_toggle", False, 2.1)
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    listener.event("fallback_toggle", True, 3.0)
    controller.process_shortcut_events()
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert len(pasted) == 2

    # Hold-or-toggle: a short tap locks recording, next press stops.
    controller.set_setting("shortcut_activation", "hold_or_toggle")
    controller.set_setting("hold_threshold_ms", 300)
    listener.event("fallback_toggle", True, 4.0)
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    listener.event("fallback_toggle", False, 4.1)
    controller.process_shortcut_events()
    assert controller.state == RECORDING
    assert "press the shortcut again" in controller.status
    listener.event("fallback_toggle", True, 5.0)
    controller.process_shortcut_events()
    assert controller.state == TRANSCRIBING
    assert wait_until(qapp, lambda: controller.state == IDLE)
    assert len(pasted) == 3
    controller.set_setting("shortcut_activation", "push_to_talk")

    # Next language binds and cycles through the same mechanism.
    controller.apply_fallback_shortcut("next_language")
    language_listener = FakePortalListener.created[-1]
    assert language_listener.bindings == {"fallback_next_language": "ctrl+alt+l"}
    language_listener.control(
        "ready", {"fallback_next_language": "CTRL+ALT+L"}
    )
    controller.process_shortcut_events()
    assert statuses[-1][0:2] == ("next_language", "ready")
    language_listener.event("fallback_next_language", True, 3.0)
    controller.process_shortcut_events()
    assert settings.get("language") == models.WHISPER_LANGUAGES[0]

    # Next model does the same for installed models.
    controller.apply_fallback_shortcut("next_model")
    model_listener = FakePortalListener.created[-1]
    assert model_listener.bindings == {"fallback_next_model": "ctrl+alt+m"}
    model_listener.control("ready", {"fallback_next_model": "CTRL+ALT+M"})
    controller.process_shortcut_events()
    assert statuses[-1][0:2] == ("next_model", "ready")
    model_listener.event("fallback_next_model", True, 4.0)
    controller.process_shortcut_events()
    assert settings.get("model_path") == str(tiny.resolve())

    # Applying again replaces the old portal session.
    controller.apply_fallback_shortcut("toggle")
    replacement = FakePortalListener.created[-1]
    assert listener.stopped is True
    assert replacement is not listener
    assert replacement.started is True

    # Failure reports inline and cleans up the failed session.
    replacement.control("failed", "dialog dismissed")
    controller.process_shortcut_events()
    assert replacement.stopped is True
    assert statuses[-1][0:2] == ("toggle", "failed")
    assert "dialog dismissed" in statuses[-1][2]
    assert "Copy" in statuses[-1][2]

    controller.shutdown()
    assert language_listener.stopped is True
    assert model_listener.stopped is True


def test_controller_shortcut_backend_selection(qapp, tmp_path, monkeypatch):
    controller, _, _, _, _ = make_controller(tmp_path)
    monkeypatch.delenv("TINYTYPE_SHORTCUT_BACKEND", raising=False)
    monkeypatch.setattr(app_module.paste, "is_gnome_wayland", lambda: True)
    assert controller._prefer_portal_shortcuts() is True
    monkeypatch.setattr(app_module.paste, "is_gnome_wayland", lambda: False)
    assert controller._prefer_portal_shortcuts() is False
    monkeypatch.setenv("TINYTYPE_SHORTCUT_BACKEND", "portal")
    assert controller._prefer_portal_shortcuts() is True
    monkeypatch.setenv("TINYTYPE_SHORTCUT_BACKEND", " PORTAL ")
    assert controller._prefer_portal_shortcuts() is True
    monkeypatch.setenv("TINYTYPE_SHORTCUT_BACKEND", "x11")
    monkeypatch.setattr(app_module.paste, "is_gnome_wayland", lambda: True)
    assert controller._prefer_portal_shortcuts() is False


def test_controller_switch_shortcut_listeners_cycle_and_suspend(
    qapp, tmp_path, monkeypatch
):
    scan = tmp_path / "models"
    tiny = make_tiny_model(scan, "a.tzf")
    whisper = make_whisper_model(scan)
    settings = make_settings(tmp_path, str(whisper.resolve()))
    settings.set("next_language_shortcut", "ctrl+alt+l")
    settings.set("next_model_shortcut", "ctrl+alt+m")
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)

    class FakeListener:
        created = []

        def __init__(self, binding, callback):
            import tinytype.x11 as x11

            self.parsed = x11.parse_shortcut(binding)
            self.callback = callback
            self.started = False
            self.stopped = False
            FakeListener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        @property
        def running(self):
            return self.started and not self.stopped

    monkeypatch.setattr(app_module.global_shortcut, "X11ShortcutListener", FakeListener)
    controller.start_global_shortcuts()
    active = {
        listener.parsed.canonical: listener
        for listener in FakeListener.created
        if listener.started and not listener.stopped
    }
    assert set(active) == {"ctrl+alt+space", "ctrl+alt+l", "ctrl+alt+m"}
    assert controller._shortcut_listener is active["ctrl+alt+space"]

    # Pressing the next-language binding changes language; release does nothing.
    active["ctrl+alt+l"].callback(True, 1.0)
    controller.process_shortcut_events()
    assert settings.get("language") == models.WHISPER_LANGUAGES[0]
    language = settings.get("language")
    active["ctrl+alt+l"].callback(False, 1.1)
    controller.process_shortcut_events()
    assert settings.get("language") == language

    # Pressing the next-model binding selects the next installed model.
    active["ctrl+alt+m"].callback(True, 2.0)
    controller.process_shortcut_events()
    assert settings.get("model_path") == str(tiny.resolve())

    # Capture-time suspension releases and restores all three grabs.
    controller.suspend_global_shortcuts()
    assert all(listener.stopped for listener in FakeListener.created)
    assert "paused" in controller.shortcut_status
    controller.resume_global_shortcuts()
    active = {
        listener.parsed.canonical
        for listener in FakeListener.created
        if listener.started and not listener.stopped
    }
    assert active == {"ctrl+alt+space", "ctrl+alt+l", "ctrl+alt+m"}

    # Clearing a binding restarts listeners without that grab.
    controller.set_setting("next_model_shortcut", "")
    active = {
        listener.parsed.canonical
        for listener in FakeListener.created
        if listener.started and not listener.stopped
    }
    assert active == {"ctrl+alt+space", "ctrl+alt+l"}
    controller.shutdown()


def test_shortcut_instructions_show_all_text_without_inner_scroll(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        window.show()
        window.tabs.setCurrentIndex(2)
        for _ in range(10):
            qapp.processEvents()
        ins = window.shortcut_tab.instructions
        assert ins.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert "Built-in global shortcut" in ins.toPlainText()
        assert "Diagnostics tab" in ins.toPlainText()
        assert ins.verticalScrollBar().maximum() == 0
        doc_height = ins.document().documentLayout().documentSize().height()
        assert ins.viewport().height() >= doc_height
        tall_height = ins.height()
        assert tall_height > 600

        # Shrinking the window reflows the text and grows the box instead of
        # introducing an internal scrollbar.
        window.resize(900, 700)
        for _ in range(10):
            qapp.processEvents()
        assert ins.verticalScrollBar().maximum() == 0
        doc_height = ins.document().documentLayout().documentSize().height()
        assert ins.viewport().height() >= doc_height
        assert ins.height() >= tall_height
    finally:
        window.close()


def test_shortcut_capture_records_key_combination_and_suspends_listener(
    qapp, tmp_path, monkeypatch
):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, _ = make_controller(
        tmp_path, settings=settings
    )

    class FakeListener:
        created = []

        def __init__(self, binding, callback):
            import tinytype.x11 as x11

            self.parsed = x11.parse_shortcut(binding)
            self.callback = callback
            self.started = False
            self.stopped = False
            FakeListener.created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        @property
        def running(self):
            return self.started and not self.stopped

    monkeypatch.setattr(app_module.global_shortcut, "X11ShortcutListener", FakeListener)
    controller.start_global_shortcuts()
    initial = FakeListener.created[-1]
    assert controller.shortcut_active is True
    window = MainWindow(controller, tray_available=False)
    try:
        st = window.shortcut_tab
        st._start_capture()
        assert st._capturing is True
        assert st.capture_btn.text().startswith("Press keys")
        assert st.binding_edit.isEnabled() is False
        assert initial.stopped is True
        assert controller.shortcut_active is False
        assert "paused" in controller.shortcut_status

        # Modifier-only key presses wait for the main key.
        qapp.sendEvent(
            st.capture_btn,
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Control,
                Qt.KeyboardModifier.ControlModifier,
            ),
        )
        assert st._capturing is True

        # Ctrl+Shift+F9 is captured, normalized, saved and re-grabbed.
        qapp.sendEvent(
            st.capture_btn,
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_F9,
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.ShiftModifier,
            ),
        )
        assert st._capturing is False
        assert st.capture_btn.text() == "Capture…"
        assert st.binding_edit.isEnabled() is True
        assert st.binding_edit.text() == "ctrl+shift+f9"
        assert st.binding_error.isHidden() is True
        assert settings.get("transcribe_shortcut") == "ctrl+shift+f9"
        assert FakeListener.created[-1].parsed.canonical == "ctrl+shift+f9"
        assert FakeListener.created[-1].started is True
        assert controller.shortcut_active is True

        # Escape cancels and restores the previous binding.
        active = FakeListener.created[-1]
        st._start_capture()
        assert active.stopped is True
        qapp.sendEvent(
            st.capture_btn,
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
        )
        assert st._capturing is False
        assert settings.get("transcribe_shortcut") == "ctrl+shift+f9"
        assert FakeListener.created[-1].parsed.canonical == "ctrl+shift+f9"
        assert controller.shortcut_active is True

        # A combination without a modifier is rejected with an inline error.
        st._start_capture()
        qapp.sendEvent(
            st.capture_btn,
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_K, Qt.KeyboardModifier.NoModifier),
        )
        assert st._capturing is False
        assert st.binding_error.isHidden() is False
        assert "modifier" in st.binding_error.text().lower()
        assert settings.get("transcribe_shortcut") == "ctrl+shift+f9"
        assert FakeListener.created[-1].parsed.canonical == "ctrl+shift+f9"

        # Losing focus cancels capture and resumes the listener.
        active = FakeListener.created[-1]
        st._start_capture()
        assert active.stopped is True
        qapp.sendEvent(st.capture_btn, QEvent(QEvent.Type.FocusOut))
        assert st._capturing is False
        assert settings.get("transcribe_shortcut") == "ctrl+shift+f9"
        assert FakeListener.created[-1].parsed.canonical == "ctrl+shift+f9"
        assert controller.shortcut_active is True
    finally:
        window.close()


def test_switch_shortcut_capture_clear_and_model_tab_sync(qapp, tmp_path):
    scan = tmp_path / "models"
    tiny = make_tiny_model(scan, "a.tzf")
    whisper = make_whisper_model(scan)
    settings = make_settings(tmp_path, str(whisper.resolve()))
    controller, engine, recorder, pasted, _ = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        st = window.shortcut_tab
        assert st.next_language_edit.text().endswith("--next-language")
        assert st.next_model_edit.text().endswith("--next-model")
        language_row = st._binding_rows["next_language"]
        model_row = st._binding_rows["next_model"]
        assert language_row["edit"].text() == ""
        assert model_row["edit"].text() == ""

        # Optional switching shortcuts use the same click-and-press capture.
        st._start_capture("next_language")
        assert st._capturing is True
        assert st._capture_target == "next_language"
        assert st.binding_edit.isEnabled() is False
        assert language_row["edit"].isEnabled() is False
        qapp.sendEvent(
            language_row["capture"],
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_L,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
            ),
        )
        assert st._capturing is False
        assert settings.get("next_language_shortcut") == "ctrl+alt+l"
        assert language_row["edit"].text() == "ctrl+alt+l"
        assert st.binding_edit.isEnabled() is True

        # A blank optional row disables the binding instead of erroring.
        language_row["edit"].setText("")
        st._apply_binding("next_language")
        assert settings.get("next_language_shortcut") == ""
        assert language_row["error"].isHidden() is True

        st._start_capture("next_model")
        qapp.sendEvent(
            model_row["capture"],
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_M,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
            ),
        )
        assert settings.get("next_model_shortcut") == "ctrl+alt+m"
        model_row["edit"].setText("ctrl+alt+shift+m")
        st._apply_binding("next_model")
        assert settings.get("next_model_shortcut") == "ctrl+alt+shift+m"
        st._clear_binding("next_model")
        assert settings.get("next_model_shortcut") == ""
        assert model_row["edit"].text() == ""

        # Shortcut-driven language changes update the Model tab combo.
        first = controller.next_language()
        assert first == models.WHISPER_LANGUAGES[0]
        assert window.model_tab.language_combo.currentData() == first
        second = controller.next_language()
        assert second == models.WHISPER_LANGUAGES[1]
        assert window.model_tab.language_combo.currentData() == second

        # Shortcut-driven model switching updates the table and resets an
        # incompatible language when moving from Whisper to a TinyASR model.
        assert controller.next_model() == str(tiny.resolve())
        assert settings.get("language") == ""
        assert window.model_tab.language_combo.isEnabled() is False
    finally:
        window.close()


def test_shortcut_capture_key_token_mapping():
    from tinytype.ui.main_window import _qt_key_token

    assert _qt_key_token(Qt.Key.Key_A) == "a"
    assert _qt_key_token(Qt.Key.Key_7) == "7"
    assert _qt_key_token(Qt.Key.Key_F9) == "f9"
    assert _qt_key_token(Qt.Key.Key_F24) == "f24"
    assert _qt_key_token(Qt.Key.Key_Space) == "space"
    assert _qt_key_token(Qt.Key.Key_Return) == "return"
    assert _qt_key_token(Qt.Key.Key_PageDown) == "pagedown"
    assert _qt_key_token(Qt.Key.Key_BracketLeft) == "bracketleft"
    assert _qt_key_token(Qt.Key.Key_unknown) is None


def test_fallback_apply_buttons_bind_and_show_status(qapp, tmp_path, monkeypatch):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, _ = make_controller(
        tmp_path, settings=settings
    )
    window = MainWindow(controller, tray_available=False)
    try:
        st = window.shortcut_tab
        assert not hasattr(st, "cancel_edit")
        instructions = st.instructions.toPlainText()
        assert "--cancel" not in instructions
        assert "Cancel TinyType" not in instructions
        assert "Click Apply above" in instructions

        calls = []
        monkeypatch.setattr(
            app_module.Controller,
            "apply_fallback_shortcut",
            lambda self, action: calls.append(action),
        )
        st.toggle_apply_btn.click()
        st.next_language_apply_btn.click()
        st.next_model_apply_btn.click()
        assert calls == ["toggle", "next_language", "next_model"]

        st._on_fallback_shortcut_status(
            "toggle", "waiting", "Opening the desktop shortcut dialog…"
        )
        assert st.toggle_apply_btn.isEnabled() is False
        assert st.toggle_apply_btn.text() == "Waiting…"
        assert st.fallback_status_label.isHidden() is False
        assert "Opening" in st.fallback_status_label.text()

        st._on_fallback_shortcut_status(
            "toggle",
            "ready",
            "Toggle recording shortcut added via desktop portal: CTRL+ALT+space",
        )
        assert st.toggle_apply_btn.isEnabled() is True
        assert st.toggle_apply_btn.text() == "Apply"
        assert "added via desktop portal" in st.fallback_status_label.text()

        st._on_fallback_shortcut_status(
            "toggle", "failed", "Could not add Toggle recording shortcut: nope"
        )
        assert st.toggle_apply_btn.isEnabled() is True
        assert "Could not add" in st.fallback_status_label.text()
    finally:
        window.close()
        controller.shutdown()


def test_shortcut_tab_and_easy_settings(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        st = window.shortcut_tab
        assert st.binding_edit.text() == "ctrl+alt+space"
        assert st.activation_combo.currentData() == "push_to_talk"
        assert st.hold_threshold_spin.isEnabled() is False

        # Invalid shortcut is rejected with an inline error and not saved.
        st.binding_edit.setText("ctrl+")
        st._apply_binding()
        assert st.binding_error.isHidden() is False
        assert settings.get("transcribe_shortcut") == "ctrl+alt+space"

        # Valid shortcut is normalized and saved.
        st.binding_edit.setText("Control+Shift+F9")
        st._apply_binding()
        assert st.binding_error.isHidden() is True
        assert settings.get("transcribe_shortcut") == "ctrl+shift+f9"
        assert st.binding_edit.text() == "ctrl+shift+f9"

        st._reset_binding()
        assert settings.get("transcribe_shortcut") == "ctrl+alt+space"

        st.activation_combo.setCurrentIndex(st.activation_combo.findData("hold_or_toggle"))
        assert settings.get("shortcut_activation") == "hold_or_toggle"
        assert st.hold_threshold_spin.isEnabled() is True
        st.hold_threshold_spin.setValue(450)
        assert settings.get("hold_threshold_ms") == 450
        st.activation_combo.setCurrentIndex(st.activation_combo.findData("toggle"))
        assert settings.get("shortcut_activation") == "toggle"
        assert st.hold_threshold_spin.isEnabled() is False

        pt = window.paste_tab
        assert pt.start_minimized_check.text() == "Start minimized in the background"
        pt.start_minimized_check.setChecked(True)
        assert settings.get("start_minimized") is True
        assert settings.get("start_hidden") is True
        pt.start_minimized_check.setChecked(False)
        assert settings.get("start_minimized") is False
        assert settings.get("start_hidden") is False
        tray_events = []
        controller.tray_visibility_changed.connect(tray_events.append)
        pt.show_tray_check.setChecked(False)
        assert settings.get("show_tray") is False
        assert tray_events[-1] is False
        pt.show_tray_check.setChecked(True)
        assert tray_events[-1] is True

        pt.autostart_check.setChecked(True)
        assert settings.get("autostart_enabled") is True
        autostart_file = tmp_path / "xdg" / "autostart" / "tinytype.desktop"
        assert autostart_file.is_file()
        pt.autostart_check.setChecked(False)
        assert settings.get("autostart_enabled") is False
        assert not autostart_file.exists()

        settings.add_history("one")
        settings.add_history("two")
        settings.add_history("three")
        ht = window.history_tab
        ht.limit_spin.setValue(2)
        assert settings.get("history_limit") == 2
        assert [h["text"] for h in settings.get("history")] == ["three", "two"]

        dt = window.diagnostics_tab
        dt.refresh()
        text = dt.view.toPlainText()
        assert "X11 XTest fallback:" in text
        assert "Global shortcut:" in text
        assert "shortcut=" in text
        assert "autostart=" in text
    finally:
        window.close()


# ==========================================================================
# Tray context menu and model downloads
# ==========================================================================


def _action_texts(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def _action_by_text(menu, text_prefix):
    for action in menu.actions():
        if action.text() == text_prefix or action.text().startswith(text_prefix):
            return action
    raise AssertionError(f"action starting with {text_prefix!r} not found in {_action_texts(menu)}")


def test_tray_menu_idle_options(qapp, tmp_path):
    from tinytype.ui.tray_menu import TrayMenu

    scan = tmp_path / "models"
    whisper = make_whisper_model(scan)
    tiny = make_tiny_model(scan, "zz.tzf")
    settings = make_settings(tmp_path, str(whisper.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=True)
    quits = []
    try:
        menu = TrayMenu(controller, window, lambda: quits.append(True))
        texts = _action_texts(menu)
        assert texts == [
            "Start Recording",
            "Copy Last Transcript",
            "sherpa-onnx-whisper-tiny",
            "Language (Auto)",
            "Unload Model",
            "Settings…",
            "Quit",
        ]
        actions = [a for a in menu.actions() if not a.isSeparator()]
        assert actions[0].isEnabled() is True
        assert actions[-1].shortcut().toString() == "Ctrl+Q"
        assert actions[-2].shortcut().toString() == "Ctrl+,"

        # Model submenu lists all models, checks the active one, and switches.
        model_menu = _action_by_text(menu, "sherpa-onnx-whisper-tiny").menu()
        assert model_menu is not None
        model_actions = model_menu.actions()
        assert [a.text() for a in model_actions] == ["sherpa-onnx-whisper-tiny", "zz.tzf"]
        assert all(a.isCheckable() for a in model_actions)
        assert [a.isChecked() for a in model_actions] == [True, False]
        model_actions[1].trigger()
        assert settings.get("model_path") == str(tiny.resolve())
        menu.rebuild()
        assert _action_texts(menu)[2] == "zz.tzf"

        # Copy Last Transcript uses the latest transcript (history fallback).
        settings.add_history("tray history text")
        _action_by_text(menu, "Copy Last Transcript").trigger()
        assert QGuiApplication.clipboard().text() == "tray history text"
        controller.last_transcript = "newest transcript"
        _action_by_text(menu, "Copy Last Transcript").trigger()
        assert QGuiApplication.clipboard().text() == "newest transcript"

        # Language submenu reflects the model languages and updates settings.
        controller.select_model(str(whisper.resolve()))
        menu.rebuild()
        lang_action = _action_by_text(menu, "Language (")
        lang_menu = lang_action.menu()
        assert lang_menu is not None
        assert lang_menu.actions()[0].text() == "Auto"
        assert lang_menu.actions()[0].isChecked() is True
        russian = next(
            a for a in lang_menu.actions() if a.toolTip() == "ru"
        )
        assert russian.text() == "Russian"
        russian.trigger()
        assert settings.get("language") == "ru"
        menu.rebuild()
        lang_action = _action_by_text(menu, "Language (Russian)")
        assert next(a for a in lang_action.menu().actions() if a.toolTip() == "ru").isChecked()
        lang_action.menu().actions()[0].trigger()
        assert settings.get("language") == ""

        # Unload Model is enabled only when a model is loaded.
        unload = _action_by_text(menu, "Unload Model")
        assert unload.isEnabled() is False
        engine.loaded_model = "test-model"
        menu.rebuild()
        unload = _action_by_text(menu, "Unload Model")
        assert unload.isEnabled() is True
        unload.trigger()
        assert engine.unloaded is True
        assert controller.status == "Unloaded model: test-model"
        assert controller.state == IDLE

        # Settings opens the main window; Quit invokes the callback.
        shown = []
        window.show_and_raise = lambda: shown.append(True)
        _action_by_text(menu, "Settings…").trigger()
        assert shown == [True]
        _action_by_text(menu, "Quit").trigger()
        assert quits == [True]

        # Busy layout: no model/language submenu, Cancel present.
        controller.select_model(str(whisper.resolve()))
        controller.toggle()
        assert controller.state == RECORDING
        menu.rebuild()
        busy_texts = _action_texts(menu)
        assert busy_texts == [
            "Stop & Transcribe",
            "Cancel",
            "Copy Last Transcript",
            "Settings…",
            "Quit",
        ]
        _action_by_text(menu, "Cancel").trigger()
        assert controller.state == IDLE

        controller.state = TRANSCRIBING
        # aboutToShow rebuilds, so the menu is fresh whenever it is opened.
        menu.aboutToShow.emit()
        transcribing = _action_by_text(menu, "Transcribing…")
        assert transcribing.isEnabled() is False
        assert _action_by_text(menu, "Cancel").isEnabled() is True
        controller.state = IDLE
        menu.aboutToShow.emit()
        assert "Start Recording" in _action_texts(menu)
    finally:
        window.close()


def test_tray_copy_last_transcript_with_no_history_is_noop(qapp, tmp_path):
    from tinytype.ui.tray_menu import TrayMenu

    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=True)
    try:
        QGuiApplication.clipboard().setText("keep me")
        menu = TrayMenu(controller, window, lambda: None)
        _action_by_text(menu, "Copy Last Transcript").trigger()
        assert QGuiApplication.clipboard().text() == "keep me"
    finally:
        window.close()


def test_model_tab_lists_catalog_and_downloads_into_xdg_dir(qapp, tmp_path):
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    dest = tmp_path / "data" / "tinytype" / "models"
    catalog = [
        {
            "name": "xx.tzf.gz",
            "size_bytes": 5,
            "size_label": "5 B",
            "sha256": "",
            "url": "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/xx.tzf.gz",
        }
    ]
    calls = []

    def fake_download(name, *, dest_dir=None, progress=None, cancel=None, expected_size=0, expected_sha256=""):
        calls.append((name, str(dest_dir), expected_size, expected_sha256))
        path = Path(dest_dir) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = b"model"
        path.write_bytes(data)
        if progress:
            progress(2, 5)
            progress(5, 5)
        return path

    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        mt._dest_dir = dest
        mt._catalog_fetcher = lambda: catalog
        mt._download_func = fake_download
        mt.refresh_catalog()
        assert wait_until(
            qapp,
            lambda: not mt._loading_catalog
            and mt.find_model_row("xx.tzf.gz", source="catalog") >= 0,
        )
        row = mt.find_model_row("xx.tzf.gz", source="catalog")
        assert mt.table.item(row, 0).text() == "xx.tzf.gz"
        assert mt.table.item(row, 1).text() == "TinyASR"
        assert mt.table.item(row, 2).text() == "5 B"
        assert mt.table.item(row, 3).text() == "Not downloaded"
        mt.table.selectRow(row)
        qapp.processEvents()
        assert mt.download_btn.isEnabled() is True
        assert settings.get("model_path") == ""
        mt.start_download()
        assert wait_until(
            qapp,
            lambda: not mt._downloading and "Downloaded" in mt.status_label.text(),
        )
        assert calls == [("xx.tzf.gz", str(dest), 5, "")]
        downloaded = dest / "xx.tzf.gz"
        assert downloaded.read_bytes() == b"model"
        # The downloaded model is merged into the same list as an Installed
        # local row and the duplicate catalog row disappears.
        local_row = mt.find_model_row("xx.tzf.gz", source="local")
        assert local_row >= 0
        assert mt.find_model_row("xx.tzf.gz", source="catalog") < 0
        assert mt.table.item(local_row, 3).text() == "Installed"
        assert icon_has_visible_pixels(mt.table.item(local_row, 0).icon())
        assert mt.download_btn.isEnabled() is False
        assert mt.progress.value() == 100
        assert mt._progress_holder.isHidden() is True
        assert str(dest.resolve()) in settings.get("scan_dirs")
        assert settings.get("model_path") == str(downloaded.resolve())
        assert any(m["name"] == "xx.tzf.gz" for m in controller.models)
    finally:
        window.close()


def test_model_tab_catalog_error_and_download_failure(qapp, tmp_path):
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        mt._catalog_fetcher = lambda: (_ for _ in ()).throw(OSError("offline"))
        mt.refresh_catalog()
        assert wait_until(
            qapp,
            lambda: not mt._loading_catalog
            and "Could not reach Hugging Face" in mt.status_label.text(),
        )
        # Falls back to the built-in catalog when the API cannot be reached.
        assert mt.table.rowCount() == len(downloads.fallback_catalog()) + 1
        assert mt.find_model_row("am.tzf.gz", source="catalog") >= 0

        dest = tmp_path / "models-dest"
        catalog = [{"name": "yy.tzf.gz", "size_bytes": 1, "size_label": "1 B", "sha256": "", "url": ""}]
        mt._dest_dir = dest
        mt._catalog_fetcher = lambda: catalog
        mt.refresh_catalog()
        assert wait_until(
            qapp,
            lambda: not mt._loading_catalog
            and mt.find_model_row("yy.tzf.gz", source="catalog") >= 0,
        )
        row = mt.find_model_row("yy.tzf.gz", source="catalog")
        mt.table.selectRow(row)
        qapp.processEvents()

        def failing_download(name, **kwargs):
            raise RuntimeError("network down")

        mt._download_func = failing_download
        mt.start_download()
        assert wait_until(
            qapp,
            lambda: not mt._downloading
            and "Download failed: network down" in mt.status_label.text(),
        )
        row = mt.find_model_row("yy.tzf.gz", source="catalog")
        assert mt.table.item(row, 3).text() == "Download failed"
        assert mt.table.item(row, 3).toolTip() == "network down"
        assert mt._downloading is False
        assert mt._progress_holder.isHidden() is True
    finally:
        window.close()


def test_model_tab_cancel_download(qapp, tmp_path):
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    dest = tmp_path / "models-dest"
    catalog = [{"name": "zz.tzf.gz", "size_bytes": 10, "size_label": "10 B", "sha256": "", "url": ""}]
    started = []

    def slow_download(name, *, dest_dir=None, progress=None, cancel=None, expected_size=0, expected_sha256=""):
        started.append(name)
        if progress:
            progress(1, 10)
        cancel.wait(3.0)
        raise downloads.DownloadCancelled("cancelled")

    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        mt._dest_dir = dest
        mt._catalog_fetcher = lambda: catalog
        mt._download_func = slow_download
        mt.refresh_catalog()
        assert wait_until(
            qapp,
            lambda: not mt._loading_catalog
            and mt.find_model_row("zz.tzf.gz", source="catalog") >= 0,
        )
        row = mt.find_model_row("zz.tzf.gz", source="catalog")
        mt.table.selectRow(row)
        qapp.processEvents()
        mt.start_download()
        assert wait_until(qapp, lambda: len(started) == 1 and mt._downloading)
        assert mt.cancel_download_btn.isHidden() is False
        mt.cancel_download()
        assert wait_until(
            qapp,
            lambda: not mt._downloading
            and "Download cancelled: zz.tzf.gz" in mt.status_label.text(),
        )
        row = mt.find_model_row("zz.tzf.gz", source="catalog")
        assert mt.table.item(row, 3).text() == "Not downloaded"
        assert mt._progress_holder.isHidden() is True
        assert mt.cancel_download_btn.isHidden() is True
    finally:
        window.close()


def test_model_tab_merged_list_has_no_dialog_or_shortcut_hint(qapp, tmp_path, monkeypatch):
    import importlib.util

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdgdata"))
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        assert mt.download_btn.text() == "Download selected"
        assert importlib.util.find_spec("tinytype.ui.download_dialog") is None
        assert [mt.table.horizontalHeaderItem(i).text() for i in range(4)] == [
            "Model",
            "Type",
            "Size",
            "Status",
        ]
        assert mt.find_model_row("en-ru-uk.tzf.gz", source="catalog") >= 0
        for label in window.findChildren(QLabel):
            assert "Use the global shortcut" not in label.text()
        dt = window.diagnostics_tab
        dt.refresh()
        assert "Models dir:" in dt.view.toPlainText()
    finally:
        window.close()


def test_tray_model_and_language_submenus_single_select_and_label_update(qapp, tmp_path):
    from tinytype.ui.tray_menu import TrayMenu, language_display_name

    scan = tmp_path / "models"
    a = make_tiny_model(scan, "a.tzf")
    b = make_tiny_model(scan, "b.tzf")
    whisper = make_whisper_model(scan)
    settings = make_settings(tmp_path, str(a.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=True)
    try:
        menu = TrayMenu(controller, window, lambda: None)
        assert menu._model_menu is not None
        assert menu._model_menu_action.text() == "a.tzf"
        model_actions = menu._model_menu.actions()
        assert [a.isChecked() for a in model_actions] == [True, False, False]

        # Selecting a model checks only it and renames the Model submenu at once.
        model_actions[2].trigger()
        assert settings.get("model_path") == str(whisper.resolve())
        assert menu._model_menu_action.text() == whisper.name
        assert [a.isChecked() for a in menu._model_menu.actions()] == [False, False, True]
        assert sum(a.isChecked() for a in menu._model_menu.actions()) == 1
        qapp.processEvents()
        assert _action_texts(menu)[2] == whisper.name
        assert sum(a.isChecked() for a in menu._model_menu.actions()) == 1

        # Clicking the already active model keeps it checked (no toggle-off) and
        # does not tick another model.
        menu._model_menu.actions()[2].trigger()
        assert sum(a.isChecked() for a in menu._model_menu.actions()) == 1
        assert menu._model_menu.actions()[2].isChecked() is True

        # Selecting a model from the main window also updates the tray menu
        # immediately, without waiting for aboutToShow.
        controller.select_model(str(b.resolve()))
        assert menu._model_menu_action.text() == "b.tzf"
        assert [a.isChecked() for a in menu._model_menu.actions()] == [False, True, False]
        qapp.processEvents()
        assert _action_texts(menu)[2] == "b.tzf"
        assert [a.isChecked() for a in menu._model_menu.actions()] == [False, True, False]

        # Language submenu is also exclusive and updates its label in place.
        controller.select_model(str(whisper.resolve()))
        assert wait_until(qapp, lambda: menu._language_menu is not None)
        lang_action = _action_by_text(menu, "Language (")
        lang_menu = lang_action.menu()
        assert lang_action.text() == "Language (Auto)"
        checkable = [a for a in lang_menu.actions() if a.isCheckable()]
        assert sum(a.isChecked() for a in checkable) == 1
        russian = next(a for a in checkable if a.toolTip() == "ru")
        russian.trigger()
        assert settings.get("language") == "ru"
        assert menu._language_menu_action.text() == f"Language ({language_display_name('ru')})"
        checkable = [a for a in menu._language_menu.actions() if a.isCheckable()]
        assert sum(a.isChecked() for a in checkable) == 1
        assert next(a for a in checkable if a.toolTip() == "ru").isChecked() is True
        qapp.processEvents()
        assert menu._language_menu_action.text() == f"Language ({language_display_name('ru')})"

        # Controller state changes refresh the busy/idle menu through signals
        # even when the tray never emits aboutToShow.
        controller.toggle()
        assert controller.state == RECORDING
        qapp.processEvents()
        assert _action_texts(menu) == [
            "Stop & Transcribe",
            "Cancel",
            "Copy Last Transcript",
            "Settings…",
            "Quit",
        ]
        controller.cancel()
        qapp.processEvents()
        assert _action_texts(menu)[2] == whisper.name
        assert _action_texts(menu)[0] == "Start Recording"
    finally:
        window.close()


def test_main_window_tabs_at_top_and_status_controls_on_model_page(qapp, tmp_path):
    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        window.show()
        qapp.processEvents()
        root = window.centralWidget().layout()
        assert root.count() == 1
        assert root.itemAt(0).widget() is window.tabs

        mt = window.model_tab
        assert mt.layout().itemAt(0).widget() is window.status_panel
        for widget in (
            window.status_label,
            window.toggle_btn,
            window.cancel_btn,
            window.recording_row,
            window.transcript_edit,
            window.copy_transcript_btn,
            window.paste_label,
        ):
            assert mt.isAncestorOf(widget)

        # Navigation lives in a left rail beside the scrollable
        # page content rather than in a tab strip above it.
        sidebar = window.tabs.findChild(QFrame, "sidebar")
        assert sidebar is not None
        nav_buttons = window.tabs.findChildren(QPushButton, "navButton")
        assert len(nav_buttons) == window.tabs.count() == 5
        sidebar_right = sidebar.mapTo(window, sidebar.rect().topRight()).x()
        page_left = mt.mapTo(window, mt.rect().topLeft()).x()
        assert sidebar_right <= page_left

        status_pos = window.status_label.mapTo(
            window, window.status_label.rect().topLeft()
        )
        nav_pos = nav_buttons[0].mapTo(window, nav_buttons[0].rect().topLeft())
        assert nav_pos.x() < status_pos.x()
        assert status_pos.x() > sidebar_right

        # Other pages no longer sit below the status/controls block.
        window.tabs.setCurrentWidget(window.paste_tab)
        qapp.processEvents()
        assert window.toggle_btn.isVisible() is False
        assert not window.paste_tab.isAncestorOf(window.toggle_btn)
        assert all(button.isVisible() for button in nav_buttons)
        window.tabs.setCurrentWidget(mt)
        qapp.processEvents()
        assert window.toggle_btn.isVisible() is True

        # Controls moved into the Model page still drive the controller.
        window.toggle_btn.click()
        assert controller.state == RECORDING
        assert window.toggle_btn.text() == "Stop & Transcribe"
        window.cancel_btn.click()
        assert controller.state == IDLE
        assert window.toggle_btn.text() == "Start Recording"
    finally:
        window.close()


def test_theme_uses_teal_accent_and_section_cards(qapp, tmp_path):
    from tinytype.ui import theme

    # The warm dark background stays, while the accent is the fixed teal
    # #00d3b8 (no desktop accent lookup is required).
    assert theme.BG.lower() == "#2c2b29"
    assert theme.ACCENT.lower() == "#00d3b8"
    assert theme.ACCENT_STRONG.lower() == "#007a70"
    assert qapp.palette().color(QPalette.ColorRole.Window).name().lower() == "#2c2b29"
    assert (
        qapp.palette().color(QPalette.ColorRole.Highlight).name().lower()
        == theme.ACCENT_STRONG
    )
    stylesheet = qapp.styleSheet()
    assert theme.ACCENT in stylesheet
    assert "QPushButton#navButton:checked" in stylesheet
    assert "QPushButton[variant=\"primary\"]" in stylesheet

    model = make_tiny_model(tmp_path / "models")
    settings = make_settings(tmp_path, str(model.resolve()))
    controller, engine, recorder, pasted, clipboard = make_controller(
        tmp_path, settings=settings
    )
    window = MainWindow(controller, tray_available=False)
    try:
        window.show()
        qapp.processEvents()

        # Sections are grouped cards: one bordered card per section with
        # the heading outside and rows divided by hairlines. No QGroupBox
        # floating titles and no border per individual setting.
        assert window.findChildren(QGroupBox) == []
        groups = window.findChildren(QFrame, "settingsGroup")
        assert len(groups) >= 6
        headings = window.findChildren(QLabel, "sectionTitle")
        assert {
            "MODELS",
            "OPTIONS",
            "PASTE",
            "APPLICATION",
            "GLOBAL SHORTCUT",
            "FALLBACK COMMANDS",
            "HISTORY",
            "LAST TRANSCRIPT",
        } <= {heading.text() for heading in headings}
        assert not any(group.isAncestorOf(heading) for group in groups for heading in headings)
        assert window.findChildren(QFrame, "rowDivider")

        # Primary actions and the recording button are styled via the theme,
        # never via one-off inline stylesheets unless recording.
        assert window.toggle_btn.property("variant") == "primary"
        assert window.toggle_btn.objectName() == "recordButton"

    finally:
        window.close()
