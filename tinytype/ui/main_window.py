"""Main window and tabs for TinyType (basic native Qt Widgets)."""

from __future__ import annotations

import os
import platform
import shlex
import shutil
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import audio, models, paste
from ..config import (
    AUTO_SUBMIT_KEYS,
    CLIPBOARD_HANDLING,
    PASTE_METHODS,
    TYPING_TOOLS,
    VERSION,
)
from ..app import IDLE, RECORDING, TRANSCRIBING, Controller

_METHOD_LABELS = {
    "shift_insert": "Shift+Insert",
    "ctrl_v": "Ctrl+V",
    "ctrl_shift_v": "Ctrl+Shift+V",
    "direct": "Direct typing",
    "external_script": "External script",
    "none": "None",
}

_METHOD_HELP = {
    "shift_insert": (
        "Saves clipboard and PRIMARY selection, puts the transcript on both, sends "
        "Shift+Insert, then restores both. Works best in terminals and most GUI apps."
    ),
    "ctrl_v": (
        "Saves the clipboard, puts the transcript on it, sends Ctrl+V, then restores "
        "the clipboard. PRIMARY selection is left untouched."
    ),
    "ctrl_shift_v": (
        "Saves the clipboard, puts the transcript on it, sends Ctrl+Shift+V, then "
        "restores the clipboard. PRIMARY selection is left untouched."
    ),
    "direct": "Types the characters directly without using the clipboard.",
    "external_script": "Runs the chosen program with the transcript as its first argument.",
    "none": "Only transcribes; the text stays in Last transcript and History.",
}


def shortcut_command_prefix() -> str:
    """Best command prefix for desktop shortcut definitions."""
    root = Path(__file__).resolve().parents[2]
    run_sh = root / "run.sh"
    if run_sh.is_file():
        return shlex.quote(str(run_sh))
    found = shutil.which("tinytype")
    if found:
        return shlex.quote(found)
    return shlex.join([sys.executable, "-m", "tinytype"])


def _copy_to_clipboard(button: QPushButton, text: str) -> None:
    QGuiApplication.clipboard().setText(text)
    original = button.text()
    button.setText("Copied!")
    QTimer.singleShot(1200, lambda: button.setText(original))


# ==========================================================================
# Model tab
# ==========================================================================


class ModelTab(QWidget):
    def __init__(self, controller: Controller, window: "MainWindow"):
        super().__init__()
        self.controller = controller
        self.window = window
        self._loading = False
        self._models: list[dict] = []

        layout = QVBoxLayout(self)
        intro = QLabel(
            "Choose the model TinyType uses. Models are loaded on first use and kept "
            "in memory between dictations."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        buttons = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.controller.refresh_models)
        self.import_file_btn = QPushButton("Import file…")
        self.import_file_btn.setToolTip("Import a TinyASR .tzf / .tzf.gz model file")
        self.import_file_btn.clicked.connect(self._import_file)
        self.import_folder_btn = QPushButton("Import folder…")
        self.import_folder_btn.setToolTip("Import a model folder (TinyASR, Zipformer or Whisper)")
        self.import_folder_btn.clicked.connect(self._import_folder)
        self.remove_btn = QPushButton("Remove from list")
        self.remove_btn.setToolTip("Hide the selected model from TinyType (files are not deleted)")
        self.remove_btn.clicked.connect(self._remove_selected)
        self.remove_btn.setEnabled(False)
        buttons.addWidget(self.refresh_btn)
        buttons.addWidget(self.import_file_btn)
        buttons.addWidget(self.import_folder_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.remove_btn)
        layout.addLayout(buttons)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Model", "Type", "Size"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(140)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        layout.addWidget(self.table, 1)

        self.empty_label = QLabel()
        self.empty_label.setWordWrap(True)
        self.empty_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.empty_label)

        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.path_label)

        options = QGroupBox("Options")
        form = QFormLayout(options)
        self.language_combo = QComboBox()
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 32)
        self.greedy_check = QCheckBox("Greedy decoding (faster, slightly less accurate)")
        form.addRow("Language", self.language_combo)
        form.addRow("CPU threads", self.threads_spin)
        form.addRow("", self.greedy_check)
        layout.addWidget(options)

        self.language_combo.currentIndexChanged.connect(self._on_language_changed)
        self.threads_spin.valueChanged.connect(self._on_threads_changed)
        self.greedy_check.toggled.connect(self._on_greedy_changed)

        self._load_option_widgets()
        self.refresh(list(controller.models))

    # ------------------------------------------------------------------ data
    def _load_option_widgets(self) -> None:
        self._loading = True
        try:
            self.threads_spin.setValue(max(1, min(32, int(self.controller.settings.get("threads") or 4))))
            self.greedy_check.setChecked(bool(self.controller.settings.get("greedy")))
        finally:
            self._loading = False

    def refresh(self, model_list: list[dict] | None = None) -> None:
        if model_list is None:
            model_list = list(self.controller.models)
        self._loading = True
        try:
            self._models = list(model_list)
            self.table.setRowCount(0)
            for model in self._models:
                row = self.table.rowCount()
                self.table.insertRow(row)
                name_item = QTableWidgetItem(model.get("display_name") or model.get("name", ""))
                name_item.setToolTip(model.get("path", ""))
                type_item = QTableWidgetItem(model.get("type_label", ""))
                size_item = QTableWidgetItem(model.get("size_label", ""))
                self.table.setItem(row, 0, name_item)
                self.table.setItem(row, 1, type_item)
                self.table.setItem(row, 2, size_item)
            has_models = bool(self._models)
            self.table.setVisible(has_models)
            self.empty_label.setVisible(not has_models)
            if not has_models:
                dirs = self.controller.settings.get("scan_dirs") or []
                dirs_text = "\n".join(f"  • {d}" for d in dirs) or "  (none)"
                self.empty_label.setText(
                    "No models found. Put TinyASR .tzf / .tzf.gz files or Sherpa ONNX "
                    "model folders in one of these scan folders:\n"
                    f"{dirs_text}\n"
                    "or use “Import file…” / “Import folder…” above."
                )

            current = self.controller.settings.get("model_path")
            selected_row = -1
            for row, model in enumerate(self._models):
                if model["path"] == current:
                    selected_row = row
                    break
            if selected_row >= 0:
                self.table.selectRow(selected_row)
            else:
                self.table.clearSelection()
            single = len(self._models) == 1 and selected_row < 0
        finally:
            self._loading = False
        if single:
            self.controller.select_model(self._models[0]["path"])
        self._update_details(self.controller.selected_model())

    def on_selection_changed(self, model: dict | None) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            path = model["path"] if model else None
            row_to_select = -1
            for row, m in enumerate(self._models):
                if m["path"] == path:
                    row_to_select = row
                    break
            if row_to_select >= 0:
                if self.table.currentRow() != row_to_select:
                    self.table.selectRow(row_to_select)
            else:
                self.table.clearSelection()
        finally:
            self._loading = False
        self._update_details(model)

    def _update_details(self, model: dict | None) -> None:
        self._loading = True
        try:
            self.remove_btn.setEnabled(model is not None)
            if model is None:
                self.path_label.setText("No model selected.")
                self.language_combo.clear()
                self.language_combo.addItem("Select a model first", None)
                self.language_combo.setEnabled(False)
                return

            self.path_label.setText(f"Selected model: {model['path']}")
            kind = model.get("kind")
            langs: tuple[str, ...] | None = None
            if kind in ("tinyasr", "whisper"):
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    langs = models.supported_languages(model)
                finally:
                    QApplication.restoreOverrideCursor()
            self.language_combo.clear()
            if kind not in ("tinyasr", "whisper"):
                self.language_combo.addItem("Not configurable for this model", None)
                self.language_combo.setEnabled(False)
            elif not langs:
                self.language_combo.addItem("Unknown — using model default", "")
                self.language_combo.setEnabled(False)
                if self.controller.settings.get("language"):
                    self.controller.set_setting("language", "")
            else:
                self.language_combo.setEnabled(True)
                self.language_combo.addItem("Auto (model default)", "")
                for code in langs:
                    self.language_combo.addItem(str(code), str(code))
                current_lang = self.controller.settings.get("language") or ""
                idx = self.language_combo.findData(current_lang)
                if idx < 0:
                    idx = 0
                    if current_lang:
                        self.controller.set_setting("language", "")
                self.language_combo.setCurrentIndex(idx)
        finally:
            self._loading = False

    # --------------------------------------------------------------- actions
    def _on_row_selected(self) -> None:
        if self._loading:
            return
        row = self.table.currentRow()
        if 0 <= row < len(self._models):
            self.controller.select_model(self._models[row]["path"])

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import TinyASR model",
            str(Path.home()),
            "TinyASR models (*.tzf *.tzf.gz);;All files (*)",
        )
        if path:
            self._do_import(path)

    def _import_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Import model folder", str(Path.home()))
        if directory:
            self._do_import(directory)

    def _do_import(self, path: str) -> None:
        try:
            self.controller.import_model(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Import failed", str(exc))

    def _remove_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._models):
            self.controller.hide_model(self._models[row]["path"])

    def _on_language_changed(self) -> None:
        if self._loading:
            return
        value = self.language_combo.currentData()
        if value is None:
            return
        self.controller.set_setting("language", str(value))

    def _on_threads_changed(self, value: int) -> None:
        if self._loading:
            return
        self.controller.set_setting("threads", int(value))

    def _on_greedy_changed(self, checked: bool) -> None:
        if self._loading:
            return
        self.controller.set_setting("greedy", bool(checked))


# ==========================================================================
# Paste & input tab
# ==========================================================================


class PasteTab(QWidget):
    def __init__(self, controller: Controller, window: "MainWindow"):
        super().__init__()
        self.controller = controller
        self.window = window
        self._loading = False

        layout = QVBoxLayout(self)
        intro = QLabel(
            "How the transcript is delivered to the focused application. These "
            "defaults mirror Handy on Linux."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        group = QGroupBox("Paste")
        form = QFormLayout(group)

        self.method_combo = QComboBox()
        for value in PASTE_METHODS:
            label = _METHOD_LABELS.get(value, value)
            if value == "shift_insert":
                label += " (Handy default)"
            self.method_combo.addItem(label, value)
        form.addRow("Method", self.method_combo)

        self.method_help = QLabel()
        self.method_help.setWordWrap(True)
        self.method_help.setStyleSheet("color: palette(mid);")
        form.addRow("", self.method_help)

        self.tool_combo = QComboBox()
        self.tool_combo.setToolTip(
            "Tool used for Direct typing. Auto picks the first working tool for the "
            "current compositor (kwtype on KDE Wayland, wtype on other Wayland, "
            "xdotool on X11, then dotool / ydotool)."
        )
        form.addRow("Typing tool", self.tool_combo)

        self.delay_before_spin = QSpinBox()
        self.delay_before_spin.setRange(0, 5000)
        self.delay_before_spin.setSingleStep(10)
        self.delay_before_spin.setSuffix(" ms")
        self.delay_before_spin.setToolTip("Wait after writing the clipboard before sending the paste keys")
        form.addRow("Delay before paste", self.delay_before_spin)

        self.delay_after_spin = QSpinBox()
        self.delay_after_spin.setRange(0, 5000)
        self.delay_after_spin.setSingleStep(50)
        self.delay_after_spin.setSuffix(" ms")
        self.delay_after_spin.setToolTip("Wait after sending the paste keys before restoring the clipboard")
        form.addRow("Delay after paste", self.delay_after_spin)

        self.clipboard_combo = QComboBox()
        clipboard_labels = {
            "dont_modify": "Don't modify (restore clipboard after paste)",
            "copy_to_clipboard": "Leave transcript on clipboard",
        }
        for value in CLIPBOARD_HANDLING:
            self.clipboard_combo.addItem(clipboard_labels.get(value, value), value)
        form.addRow("Clipboard", self.clipboard_combo)

        self.trailing_space_check = QCheckBox("Append a trailing space")
        form.addRow("", self.trailing_space_check)

        self.auto_submit_check = QCheckBox("Auto-submit after pasting")
        form.addRow("", self.auto_submit_check)

        self.auto_submit_key_combo = QComboBox()
        key_labels = {"enter": "Enter", "ctrl_enter": "Ctrl+Enter", "cmd_enter": "Super/Command+Enter"}
        for value in AUTO_SUBMIT_KEYS:
            self.auto_submit_key_combo.addItem(key_labels.get(value, value), value)
        form.addRow("Auto-submit key", self.auto_submit_key_combo)

        script_row = QHBoxLayout()
        self.script_edit = QLineEdit()
        self.script_edit.setPlaceholderText("Path to executable script (receives transcript as $1)")
        self.script_browse_btn = QPushButton("Browse…")
        script_row.addWidget(self.script_edit, 1)
        script_row.addWidget(self.script_browse_btn)
        form.addRow("External script", script_row)

        layout.addWidget(group)

        self.session_note = QLabel()
        self.session_note.setWordWrap(True)
        self.session_note.setStyleSheet("color: palette(mid);")
        layout.addWidget(self.session_note)
        layout.addStretch(1)

        self.method_combo.currentIndexChanged.connect(self._on_method_changed)
        self.tool_combo.currentIndexChanged.connect(self._on_tool_changed)
        self.delay_before_spin.valueChanged.connect(self._on_delay_before_changed)
        self.delay_after_spin.valueChanged.connect(self._on_delay_after_changed)
        self.clipboard_combo.currentIndexChanged.connect(self._on_clipboard_changed)
        self.trailing_space_check.toggled.connect(self._on_trailing_space_toggled)
        self.auto_submit_check.toggled.connect(self._on_auto_submit_toggled)
        self.auto_submit_key_combo.currentIndexChanged.connect(self._on_auto_submit_key_changed)
        self.script_edit.editingFinished.connect(self._on_script_edited)
        self.script_browse_btn.clicked.connect(self._browse_script)

        self.refresh_tools()
        self.load_settings()

    def refresh_tools(self) -> None:
        self._loading = True
        try:
            current = self.controller.settings.get("typing_tool") or "auto"
            self.tool_combo.clear()
            self.tool_combo.addItem("auto (compositor-aware)", "auto")
            for tool in TYPING_TOOLS:
                if tool == "auto":
                    continue
                installed = paste.is_tool_available(tool)
                suffix = "installed" if installed else "not found"
                self.tool_combo.addItem(f"{tool} ({suffix})", tool)
            idx = self.tool_combo.findData(current)
            if idx < 0:
                idx = 0
                self.controller.settings.set("typing_tool", "auto")
            self.tool_combo.setCurrentIndex(idx)
        finally:
            self._loading = False
        self._refresh_session_note()

    def load_settings(self) -> None:
        s = self.controller.settings
        self._loading = True
        try:
            idx = self.method_combo.findData(s.get("paste_method"))
            self.method_combo.setCurrentIndex(idx if idx >= 0 else 0)
            idx = self.clipboard_combo.findData(s.get("clipboard_handling"))
            self.clipboard_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.delay_before_spin.setValue(int(s.get("paste_delay_ms") or 0))
            self.delay_after_spin.setValue(int(s.get("paste_delay_after_ms") or 0))
            self.trailing_space_check.setChecked(bool(s.get("append_trailing_space")))
            self.auto_submit_check.setChecked(bool(s.get("auto_submit")))
            idx = self.auto_submit_key_combo.findData(s.get("auto_submit_key"))
            self.auto_submit_key_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.script_edit.setText(s.get("external_script_path") or "")
        finally:
            self._loading = False
        self._sync_enabled()
        self._refresh_session_note()

    def _sync_enabled(self) -> None:
        method = self.method_combo.currentData()
        external = method == "external_script"
        self.script_edit.setEnabled(external)
        self.script_browse_btn.setEnabled(external)
        self.auto_submit_key_combo.setEnabled(self.auto_submit_check.isChecked())
        self.tool_combo.setEnabled(method == "direct")
        self.delay_before_spin.setEnabled(method in ("shift_insert", "ctrl_v", "ctrl_shift_v"))
        self.delay_after_spin.setEnabled(method in ("shift_insert", "ctrl_v", "ctrl_shift_v"))
        self.clipboard_combo.setEnabled(method != "external_script")
        self.trailing_space_check.setEnabled(method != "none")
        self.auto_submit_check.setEnabled(method != "none")
        self.method_help.setText(_METHOD_HELP.get(str(method), ""))

    def _refresh_session_note(self) -> None:
        session = _session_label()
        combo = [name for name, _ in paste.key_combo_tools()]
        direct = [name for name, _ in paste.direct_typing_chain("auto")]
        combo_text = ", ".join(combo) if combo else "none found"
        direct_text = ", ".join(direct) if direct else "none found"
        self.session_note.setText(
            f"Session: {session}. Available paste-key tools: {combo_text}. "
            f"Direct typing chain: {direct_text}. See the Diagnostics tab for tool paths."
        )

    # ---------------------------------------------------------------- events
    def _on_method_changed(self) -> None:
        if self._loading:
            return
        value = self.method_combo.currentData()
        if value is None:
            return
        self.controller.set_setting("paste_method", str(value))
        self._sync_enabled()

    def _on_tool_changed(self) -> None:
        if self._loading:
            return
        value = self.tool_combo.currentData()
        if value:
            self.controller.set_setting("typing_tool", str(value))

    def _on_delay_before_changed(self, value: int) -> None:
        if not self._loading:
            self.controller.set_setting("paste_delay_ms", int(value))

    def _on_delay_after_changed(self, value: int) -> None:
        if not self._loading:
            self.controller.set_setting("paste_delay_after_ms", int(value))

    def _on_clipboard_changed(self) -> None:
        if self._loading:
            return
        value = self.clipboard_combo.currentData()
        if value:
            self.controller.set_setting("clipboard_handling", str(value))

    def _on_trailing_space_toggled(self, checked: bool) -> None:
        if not self._loading:
            self.controller.set_setting("append_trailing_space", bool(checked))

    def _on_auto_submit_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self.controller.set_setting("auto_submit", bool(checked))
        self._sync_enabled()

    def _on_auto_submit_key_changed(self) -> None:
        if self._loading:
            return
        value = self.auto_submit_key_combo.currentData()
        if value:
            self.controller.set_setting("auto_submit_key", str(value))

    def _on_script_edited(self) -> None:
        if self._loading:
            return
        self.controller.set_setting("external_script_path", self.script_edit.text().strip())

    def _browse_script(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose external paste script", str(Path.home()), "Scripts (*.sh);;All files (*)"
        )
        if path:
            self.script_edit.setText(path)
            self._on_script_edited()


# ==========================================================================
# Shortcut tab
# ==========================================================================


class ShortcutTab(QWidget):
    def __init__(self, controller: Controller, window: "MainWindow"):
        super().__init__()
        self.controller = controller
        self.window = window
        layout = QVBoxLayout(self)

        intro = QLabel(
            "<b>Wayland global shortcuts are owned by the desktop environment.</b> "
            "Like Handy, TinyType does not grab keys itself. Create a custom shortcut "
            "in your desktop settings that runs the command below. If TinyType is "
            "already running, the command is forwarded to it over a single-instance "
            "socket; if not, it starts TinyType and triggers the action."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        form = QFormLayout()
        self.toggle_edit = QLineEdit()
        self.toggle_edit.setReadOnly(True)
        self.toggle_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.addWidget(self.toggle_edit, 1)
        row.addWidget(self.toggle_copy_btn)
        form.addRow("Toggle recording", row)
        self.toggle_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.toggle_copy_btn, self.toggle_edit.text())
        )

        self.cancel_edit = QLineEdit()
        self.cancel_edit.setReadOnly(True)
        self.cancel_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.addWidget(self.cancel_edit, 1)
        row.addWidget(self.cancel_copy_btn)
        form.addRow("Cancel", row)
        self.cancel_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.cancel_copy_btn, self.cancel_edit.text())
        )

        self.signal_edit = QLineEdit()
        self.signal_edit.setReadOnly(True)
        self.signal_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.addWidget(self.signal_edit, 1)
        row.addWidget(self.signal_copy_btn)
        form.addRow("Or send SIGUSR2", row)
        self.signal_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.signal_copy_btn, self.signal_edit.text())
        )
        layout.addLayout(form)

        self.instructions = QTextBrowser()
        self.instructions.setOpenExternalLinks(False)
        layout.addWidget(self.instructions, 1)

        self.refresh()

    def refresh(self) -> None:
        prefix = shortcut_command_prefix()
        toggle_cmd = f"{prefix} --toggle-transcription"
        cancel_cmd = f"{prefix} --cancel"
        signal_cmd = "pkill -USR2 -n tinytype"
        self.toggle_edit.setText(toggle_cmd)
        self.cancel_edit.setText(cancel_cmd)
        self.signal_edit.setText(signal_cmd)
        self.instructions.setHtml(
            f"""
            <h3>KDE Plasma (Wayland or X11)</h3>
            <ol>
              <li>Open <i>System Settings → Keyboard → Shortcuts</i>.</li>
              <li>Click <i>Add New… → Command or Script…</i> (or <i>Edit → Add → Command or Script</i>).</li>
              <li>Name it <b>Toggle TinyType</b> and set the command to:<br>
                  <code>{toggle_cmd}</code></li>
              <li>Add it, then click <i>Add Custom Shortcut</i> / assign a key such as <b>Meta+Alt+Space</b>.</li>
              <li>Repeat with the name <b>Cancel TinyType</b>, command
                  <code>{cancel_cmd}</code>, e.g. <b>Meta+Alt+Escape</b>.</li>
            </ol>
            <h3>GNOME</h3>
            <ol>
              <li>Open <i>Settings → Keyboard → Custom Shortcuts</i> (or <i>Keyboard →
                  View and Customize Shortcuts → Custom Shortcuts</i>) and click <b>+</b>.</li>
              <li>Name: <b>Toggle TinyType</b>; Command: <code>{toggle_cmd}</code>; click <i>Set Shortcut…</i> and press a key.</li>
              <li>Add another entry for Cancel with <code>{cancel_cmd}</code>.</li>
            </ol>
            <h3>Sway / Hyprland / other Wayland compositors</h3>
            <p>Bind the same command in your compositor config, for example:<br>
               <code>bindsym $mod+space exec {escape_html(toggle_cmd)}</code><br>
               <code>bind = SUPER, SPACE, exec, {dispatch_escape(toggle_cmd)}</code></p>
            <h3>SIGUSR2</h3>
            <p>The app sets its process name to <code>tinytype</code>, so
               <code>{signal_cmd}</code> also toggles recording when it is running. The
               single-instance command above is more reliable because it also starts
               TinyType when it is not running yet, and supports Cancel.</p>
            <h3>Using the shortcut</h3>
            <p>Press the toggle shortcut, speak, then press it again (or press Cancel to
               discard). The transcript is pasted into the window that had focus before
               you pressed the shortcut. Requirements for the paste/key tools are listed
               on the Diagnostics tab.</p>
            """
        )


def escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def dispatch_escape(text: str) -> str:
    # Hyprland splits the command on commas.
    return escape_html(text.replace(",", "\\,"))


# ==========================================================================
# History tab
# ==========================================================================


class HistoryTab(QWidget):
    def __init__(self, controller: Controller, window: "MainWindow"):
        super().__init__()
        self.controller = controller
        self.window = window
        layout = QVBoxLayout(self)

        intro = QLabel(
            "Recent transcripts are kept here so nothing is lost if a paste fails or the "
            "clipboard is overwritten. Double-click a row to copy its text."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Time", "Model", "Length", "Text"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(self._on_double_clicked)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.copy_btn = QPushButton("Copy selected")
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self._copy_selected)
        self.clear_btn = QPushButton("Clear history")
        self.clear_btn.clicked.connect(self._clear)
        self.status_label = QLabel("")
        buttons.addWidget(self.copy_btn)
        buttons.addWidget(self.clear_btn)
        buttons.addWidget(self.status_label, 1)
        layout.addLayout(buttons)

        self.table.itemSelectionChanged.connect(
            lambda: self.copy_btn.setEnabled(self.table.currentRow() >= 0)
        )
        self.refresh()

    def refresh(self) -> None:
        history = self.controller.settings.get("history") or []
        self.table.setRowCount(0)
        for entry in history:
            if not isinstance(entry, dict):
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            ts = float(entry.get("ts") or 0)
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""
            text = str(entry.get("text") or "")
            duration = entry.get("duration") or 0
            duration_text = f"{float(duration):.1f} s" if duration else "—"
            items = [
                QTableWidgetItem(when),
                QTableWidgetItem(str(entry.get("model") or "")),
                QTableWidgetItem(duration_text),
                QTableWidgetItem(text.replace("\n", " ⏎ ")),
            ]
            items[3].setToolTip(text)
            items[0].setData(Qt.ItemDataRole.UserRole, text)
            for col, item in enumerate(items):
                self.table.setItem(row, col, item)
        self.copy_btn.setEnabled(False)
        self.status_label.setText("" if history else "No transcripts yet.")

    def _selected_text(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _copy_selected(self) -> None:
        text = self._selected_text()
        if text:
            QGuiApplication.clipboard().setText(text)
            self.status_label.setText("Copied to clipboard.")

    def _on_double_clicked(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            text = item.data(Qt.ItemDataRole.UserRole)
            if text:
                QGuiApplication.clipboard().setText(text)
                self.status_label.setText("Copied to clipboard.")

    def _clear(self) -> None:
        self.controller.settings.clear_history()
        self.controller.history_changed.emit()
        self.status_label.setText("History cleared.")


# ==========================================================================
# Diagnostics tab
# ==========================================================================


def _session_label() -> str:
    if paste.is_wayland():
        desktop = os.environ.get("XDG_CURRENT_DESKTOP") or "unknown desktop"
        return f"Wayland ({desktop})"
    session = os.environ.get("XDG_SESSION_TYPE") or "x11"
    return "X11" if session.lower() == "x11" or not paste.is_wayland() else session


class DiagnosticsTab(QWidget):
    def __init__(self, controller: Controller, window: "MainWindow"):
        super().__init__()
        self.controller = controller
        self.window = window
        layout = QVBoxLayout(self)

        self.view = QTextBrowser()
        self.view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self.view, 1)

        buttons = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.refresh)
        self.copy_btn = QPushButton("Copy diagnostics")
        self.copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.copy_btn, self.view.toPlainText())
        )
        buttons.addWidget(self.refresh_btn)
        buttons.addWidget(self.copy_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.refresh()

    def build_diagnostics(self) -> str:
        s = self.controller.settings
        lines: list[str] = []
        lines.append(f"TinyType {VERSION}")
        lines.append(f"Python: {platform.python_version()} ({sys.executable})")
        lines.append(
            "Session: "
            f"XDG_SESSION_TYPE={os.environ.get('XDG_SESSION_TYPE', '')!s}, "
            f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')!s}, "
            f"XDG_CURRENT_DESKTOP={os.environ.get('XDG_CURRENT_DESKTOP', '')!s}"
        )
        lines.append(f"Detected: {_session_label()}")
        lines.append(f"Clipboard backend: {type(self.controller.clipboard).__name__ if self.controller.clipboard is not None else 'unavailable'}")
        combo = [name for name, _ in paste.key_combo_tools()]
        direct = [name for name, _ in paste.direct_typing_chain("auto")]
        lines.append(f"Paste key-chord tools (auto order): {', '.join(combo) if combo else 'NONE FOUND'}")
        lines.append(f"Direct typing tools (auto order): {', '.join(direct) if direct else 'NONE FOUND'}")
        lines.append("")

        lines.append("Tools:")
        tool_checks = (
            ("wl-copy", paste.is_tool_available("wl-copy")),
            ("wl-paste", paste.is_tool_available("wl-paste")),
            ("kwtype", paste.is_tool_available("kwtype")),
            ("wtype", paste.is_tool_available("wtype")),
            ("dotool", paste.is_tool_available("dotool")),
            ("ydotool", paste.is_tool_available("ydotool")),
            ("xdotool", paste.is_tool_available("xdotool")),
            ("arecord", shutil.which("arecord") is not None),
            ("ffmpeg", shutil.which("ffmpeg") is not None),
        )
        for name, _ in tool_checks:
            path = paste.find_tool(name) or shutil.which(name)
            state = path if path else "not found"
            lines.append(f"  {name:<10} {state}")
        ydotool_socket = os.environ.get("YDOTOOL_SOCKET")
        if paste.is_tool_available("ydotool"):
            lines.append(
                f"  ydotool socket env: {ydotool_socket or '(not set; auto-detect $XDG_RUNTIME_DIR, /tmp, /run/ydotoold)'}"
            )
        lines.append("")

        lines.append("Paths:")
        lines.append(f"  Settings:     {s.path}")
        lines.append(f"  Recordings:   {audio.recordings_dir()}")
        lines.append(
            f"  Bundled VAD:  {models.BUNDLED_VAD} "
            f"({'found' if models.BUNDLED_VAD.is_file() else 'MISSING'})"
        )
        lines.append(f"  Scan dirs:    {', '.join(s.get('scan_dirs') or []) or '(none)'}")
        lines.append(f"  Models found: {len(self.controller.models)}")
        selected = self.controller.selected_model()
        lines.append(f"  Selected:     {selected['path'] if selected else '(none)'}")
        lines.append(f"  Loaded model: {self.controller.engine.loaded_model or '(none yet)'}")
        lines.append("")

        lines.append("Current settings:")
        lines.append(
            f"  paste_method={s.get('paste_method')} typing_tool={s.get('typing_tool')} "
            f"delays={s.get('paste_delay_ms')}/{s.get('paste_delay_after_ms')} ms "
            f"clipboard={s.get('clipboard_handling')}"
        )
        lines.append(
            f"  auto_submit={s.get('auto_submit')} key={s.get('auto_submit_key')} "
            f"trailing_space={s.get('append_trailing_space')} "
            f"language={s.get('language') or 'auto'} threads={s.get('threads')} "
            f"greedy={s.get('greedy')}"
        )
        lines.append("")

        hints: list[str] = []
        method = s.get("paste_method")
        if method in ("shift_insert", "ctrl_v", "ctrl_shift_v"):
            if not combo:
                hints.append(
                    "No clipboard-paste key tool found. On KDE Wayland install dotool or "
                    "ydotool (or use Direct typing with kwtype); on other Wayland install "
                    "wtype, dotool or ydotool; on X11 install xdotool."
                )
        elif method == "direct" and not direct:
            hints.append(
                "No direct-typing tool found. On KDE Wayland install kwtype; on other "
                "Wayland install wtype/dotool/ydotool; on X11 install xdotool."
            )
        elif method == "external_script" and not s.get("external_script_path"):
            hints.append("External script paste is selected but no script path is configured.")
        if paste.is_wayland() and not (paste.is_tool_available("wl-copy") and paste.is_tool_available("wl-paste")):
            hints.append(
                "wl-copy / wl-paste (wl-clipboard) not found. On Wayland they are needed to "
                "save/restore the clipboard and write the transcript."
            )
        if not shutil.which("arecord"):
            hints.append("arecord not found; recording requires alsa-utils.")
        if selected and selected.get("kind") != "tinyasr" and not shutil.which("ffmpeg"):
            hints.append("ffmpeg not found; Sherpa ONNX models need it to decode audio.")
        if selected is None:
            hints.append("No model selected. Open the Model tab to choose or import one.")
        if hints:
            lines.append("Warnings / hints:")
            for hint in hints:
                lines.append(f"  • {hint}")
        return "\n".join(lines)

    def refresh(self) -> None:
        self.view.setPlainText(self.build_diagnostics())


# ==========================================================================
# Main window
# ==========================================================================


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, tray_available: bool = False):
        super().__init__()
        self.controller = controller
        self._tray_available = tray_available
        self._last_state = IDLE

        self.setWindowTitle("TinyType")
        self.resize(940, 760)
        self.setMinimumSize(760, 620)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header
        header = QHBoxLayout()
        left = QVBoxLayout()
        title = QLabel("TinyType")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        self.status_label = QLabel(controller.status)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.setStyleSheet("font-size: 13px;")
        left.addWidget(title)
        left.addWidget(self.status_label)
        header.addLayout(left, 1)

        self.toggle_btn = QPushButton("Start Recording")
        self.toggle_btn.setMinimumWidth(190)
        self.toggle_btn.setStyleSheet("font-size: 15px; font-weight: 600; padding: 10px 18px;")
        self.toggle_btn.clicked.connect(controller.toggle)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumWidth(90)
        self.cancel_btn.clicked.connect(controller.cancel)
        header.addWidget(self.toggle_btn)
        header.addWidget(self.cancel_btn)
        root.addLayout(header)

        # Recording progress row
        self.recording_row = QWidget()
        rec_layout = QHBoxLayout(self.recording_row)
        rec_layout.setContentsMargins(0, 0, 0, 0)
        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedHeight(10)
        self.duration_label = QLabel("0.0 s")
        self.duration_label.setMinimumWidth(70)
        self.duration_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        rec_layout.addWidget(QLabel("Input level"))
        rec_layout.addWidget(self.level_bar, 1)
        rec_layout.addWidget(self.duration_label)
        root.addWidget(self.recording_row)
        self.recording_row.setVisible(False)

        hint = QLabel(
            "Press your desktop shortcut (see the Shortcut tab) or use the buttons above. "
            "The transcript is pasted into the focused app when recording stops."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(mid);")
        root.addWidget(hint)

        # Last transcript
        transcript_group = QGroupBox("Last transcript")
        t_layout = QVBoxLayout(transcript_group)
        self.transcript_edit = QPlainTextEdit()
        self.transcript_edit.setReadOnly(True)
        self.transcript_edit.setPlaceholderText("Your latest transcript will appear here.")
        self.transcript_edit.setMaximumHeight(110)
        t_layout.addWidget(self.transcript_edit)
        t_row = QHBoxLayout()
        self.copy_transcript_btn = QPushButton("Copy transcript")
        self.copy_transcript_btn.clicked.connect(self._copy_transcript)
        self.copy_transcript_btn.setEnabled(False)
        self.paste_label = QLabel("")
        self.paste_label.setWordWrap(True)
        t_row.addWidget(self.copy_transcript_btn)
        t_row.addWidget(self.paste_label, 1)
        t_layout.addLayout(t_row)
        root.addWidget(transcript_group)

        # Tabs
        self.tabs = QTabWidget()
        self.model_tab = ModelTab(controller, self)
        self.paste_tab = PasteTab(controller, self)
        self.shortcut_tab = ShortcutTab(controller, self)
        self.history_tab = HistoryTab(controller, self)
        self.diagnostics_tab = DiagnosticsTab(controller, self)
        self.tabs.addTab(self.model_tab, "Model")
        self.tabs.addTab(self.paste_tab, "Paste && Input")
        self.tabs.addTab(self.shortcut_tab, "Shortcut")
        self.tabs.addTab(self.history_tab, "History")
        self.tabs.addTab(self.diagnostics_tab, "Diagnostics")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        controller.state_changed.connect(self._on_state_changed)
        controller.transcript_ready.connect(self._on_transcript)
        controller.recording_progress.connect(self._on_progress)
        controller.history_changed.connect(self.history_tab.refresh)
        controller.models_changed.connect(self.model_tab.refresh)
        controller.selection_changed.connect(self.model_tab.on_selection_changed)

        self._on_state_changed(controller.state, controller.status)

    # ---------------------------------------------------------------- slots
    def _on_state_changed(self, state: str, status: str) -> None:
        self._last_state = state
        self.status_label.setText(status)
        labels = {IDLE: "Start Recording", RECORDING: "Stop & Transcribe", TRANSCRIBING: "Transcribing…"}
        self.toggle_btn.setText(labels.get(state, "Toggle"))
        self.toggle_btn.setEnabled(state != TRANSCRIBING)
        self.cancel_btn.setEnabled(state != IDLE)
        if state == RECORDING:
            self.toggle_btn.setStyleSheet(
                "font-size: 15px; font-weight: 600; padding: 10px 18px; "
                "background-color: #dc2626; color: white;"
            )
        else:
            self.toggle_btn.setStyleSheet("font-size: 15px; font-weight: 600; padding: 10px 18px;")
        self.recording_row.setVisible(state == RECORDING)
        if state != RECORDING:
            self.level_bar.setValue(0)
            self.duration_label.setText("0.0 s")

    def _on_progress(self, level: float, seconds: float) -> None:
        self.level_bar.setValue(int(max(0.0, min(1.0, level)) * 100))
        self.duration_label.setText(f"{seconds:.1f} s")

    def _on_transcript(self, text: str) -> None:
        self.transcript_edit.setPlainText(text)
        self.copy_transcript_btn.setEnabled(bool(text))
        self.paste_label.setText("")

    def _copy_transcript(self) -> None:
        text = self.transcript_edit.toPlainText()
        if text:
            QGuiApplication.clipboard().setText(text)
            self.paste_label.setText("Copied transcript to clipboard.")

    def _on_tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self.diagnostics_tab:
            self.diagnostics_tab.refresh()
        elif widget is self.history_tab:
            self.history_tab.refresh()
        elif widget is self.shortcut_tab:
            self.shortcut_tab.refresh()
        elif widget is self.paste_tab:
            self.paste_tab.refresh_tools()
            self.paste_tab.load_settings()

    # -------------------------------------------------------------- window
    def show_and_raise(self) -> None:
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if self._tray_available and self.controller.settings.get("show_tray"):
            event.ignore()
            self.hide()
            return
        event.accept()
