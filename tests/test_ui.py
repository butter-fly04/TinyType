import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, QMimeData
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from tinytype import app as app_module
from tinytype import audio, models, paste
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

        # Single discovered model is auto-selected.
        assert settings.get("model_path") == str(whisper.resolve())
        assert window.model_tab.table.rowCount() == 1
        assert window.model_tab.table.item(0, 0).text() == whisper.name
        assert window.model_tab.path_label.text().startswith("Selected model: ")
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
        assert st.cancel_edit.text().endswith("--cancel")
        assert st.signal_edit.text() == "pkill -USR2 -n tinytype"
        assert "KDE Plasma" in st.instructions.toPlainText()
        assert "GNOME" in st.instructions.toPlainText()
        st.refresh()
        assert st.toggle_edit.text().endswith("--toggle-transcription")

        # --- Diagnostics tab ------------------------------------------
        dt = window.diagnostics_tab
        text = dt.view.toPlainText()
        assert "TinyType 0.1.0" in text
        assert "Session:" in text
        assert "Tools:" in text
        assert "wl-copy" in text and "arecord" in text and "ffmpeg" in text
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


def test_model_tab_empty_state_and_import_hide(qapp, tmp_path):
    settings = make_settings(tmp_path)
    controller, engine, recorder, pasted, clipboard = make_controller(tmp_path, settings=settings)
    window = MainWindow(controller, tray_available=False)
    try:
        mt = window.model_tab
        assert mt.table.rowCount() == 0
        assert mt.table.isHidden() is True
        assert mt.empty_label.isHidden() is False
        assert "No models found" in mt.empty_label.text()
        assert "No model selected" in mt.path_label.text()
        assert mt.language_combo.isEnabled() is False
        assert mt.remove_btn.isEnabled() is False

        imported_dir = tmp_path / "elsewhere"
        model = make_tiny_model(imported_dir, "outside.tzf")
        controller.import_model(str(model))
        qapp.processEvents()
        assert mt.table.rowCount() == 1
        assert mt.table.isHidden() is False
        assert mt.empty_label.isHidden() is True
        assert mt.path_label.text() == f"Selected model: {model.resolve()}"
        assert mt.remove_btn.isEnabled() is True
        assert mt.language_combo.isEnabled() is False  # fake .tzf has unreadable metadata

        mt._remove_selected()
        qapp.processEvents()
        assert mt.table.rowCount() == 0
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
        assert mt.table.rowCount() == 2
        # No auto-selection when more than one model exists.
        assert settings.get("model_path") == ""
        mt.table.selectRow(1)
        qapp.processEvents()
        # Rows are sorted by name: a.tzf (0), b.tzf.gz (1).
        assert settings.get("model_path") == str(b.resolve())
        assert controller.selected_model()["path"] == str(b.resolve())

        # External selection (controller API) updates the table selection.
        controller.select_model(str(a.resolve()))
        assert mt.table.currentRow() == 0
        assert settings.get("model_path") == str(a.resolve())
    finally:
        window.close()
