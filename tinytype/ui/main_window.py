"""Main window and tabs for TinyType (basic native Qt Widgets)."""

from __future__ import annotations

import logging
import os
import platform
import queue
import shutil
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import audio, downloads, models, paste, recognizer
from ..config import (
    AUTO_SUBMIT_KEYS,
    CLIPBOARD_HANDLING,
    MODEL_UNLOAD_TIMEOUTS,
    PASTE_METHODS,
    SHORTCUT_ACTIVATIONS,
    TYPING_TOOLS,
    VERSION,
    launch_command_prefix,
    models_dir,
    set_autostart,
)
from ..app import IDLE, RECORDING, TRANSCRIBING, Controller
from ..x11 import ShortcutError, parse_shortcut
from . import icons
from .sidebar import SidebarNav
from .theme import ACCENT, ACCENT_WASH, ALT_BG, BG, MUTED, TEXT, WASH_HOVER, apply_theme

log = logging.getLogger(__name__)

_UNLOAD_TIMEOUT_LABELS = {
    "never": "Never",
    "immediately": "Immediately",
    "min2": "After 2 minutes",
    "min5": "After 5 minutes",
    "min10": "After 10 minutes",
    "min15": "After 15 minutes",
    "hour1": "After 1 hour",
}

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
    return launch_command_prefix()


def _copy_to_clipboard(button: QPushButton, text: str) -> None:
    QGuiApplication.clipboard().setText(text)
    original = button.text()
    button.setText("Copied!")
    QTimer.singleShot(1200, lambda: button.setText(original))


def _page_layout(widget: QWidget) -> QVBoxLayout:
    """Page layout: the sidebar scroll wrapper supplies the padding."""
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(20)
    return layout


def _muted_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setProperty("muted", True)
    return label


def _section_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def _settings_section(title: str | None = None) -> tuple[QWidget, QVBoxLayout]:
    """Settings group: uppercase heading above one divided card.

    The heading lives outside the border and rows inside the card are separated
    by hairline rules instead of each setting being boxed on its own.
    """
    section = QWidget()
    outer = QVBoxLayout(section)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(8)
    if title:
        header = QHBoxLayout()
        header.setContentsMargins(16, 0, 16, 0)
        header.addWidget(_section_title(title))
        header.addStretch(1)
        outer.addLayout(header)
    box = QFrame()
    box.setObjectName("settingsGroup")
    body = QVBoxLayout(box)
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(0)
    outer.addWidget(box)
    return section, body


def _add_divider(body: QVBoxLayout) -> None:
    if body.count() == 0:
        return
    divider = QFrame()
    divider.setObjectName("rowDivider")
    divider.setFixedHeight(1)
    body.addWidget(divider)


def _setting_label(title: str, description: str | QWidget | None = None) -> QWidget:
    holder = QWidget()
    holder.setObjectName("settingLabel")
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    label = QLabel(title)
    label.setObjectName("settingTitle")
    label.setWordWrap(True)
    layout.addWidget(label)
    if isinstance(description, QWidget):
        layout.addWidget(description)
    elif description:
        layout.addWidget(_muted_label(description))
    return holder


def _new_setting_row() -> tuple[QWidget, QHBoxLayout]:
    row = QWidget()
    row.setObjectName("settingRow")
    layout = QHBoxLayout(row)
    layout.setContentsMargins(16, 10, 16, 12)
    layout.setSpacing(16)
    return row, layout


def _add_setting_row(
    body: QVBoxLayout,
    title: str,
    control: QWidget | object,
    *,
    description: str | QWidget | None = None,
    expand: bool = False,
) -> QWidget:
    """Append a setting row (title left, control right)."""
    row, layout = _new_setting_row()
    left = _setting_label(title, description)
    if expand:
        left.setFixedWidth(170)
    layout.addWidget(left, 0 if expand else 1)
    if not expand:
        layout.addStretch(0)
    if isinstance(control, QWidget):
        if expand:
            layout.addWidget(control, 1)
        else:
            layout.addWidget(
                control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
    else:
        layout.addLayout(control, 1 if expand else 0)
    body.addWidget(row)
    return row


def _add_checkbox_row(body: QVBoxLayout, checkbox: QCheckBox) -> QWidget:
    row = QWidget()
    row.setObjectName("settingRow")
    layout = QHBoxLayout(row)
    layout.setContentsMargins(16, 10, 16, 10)
    layout.addWidget(checkbox)
    layout.addStretch(1)
    body.addWidget(row)
    return row


def _tune_table(table: QTableWidget) -> None:
    table.verticalHeader().setDefaultSectionSize(34)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)


class _HoverRowDelegate(QStyledItemDelegate):
    """Paint model rows with a full-width hover/selection background.

    Qt's item ``:hover`` style only reaches the cell directly under the
    pointer and the stylesheet style paints the row background over a
    ``BackgroundRole`` fill.  Painting each cell explicitly keeps the hover
    and selection colours continuous across all four columns.
    """

    def __init__(self, table: QTableWidget, tab: "ModelTab"):
        super().__init__(table)
        self._table = table
        self._tab = tab

    def paint(self, painter, option, index):
        table = self._table
        tab = self._tab
        row = index.row()
        if row >= len(tab._table_rows) or tab._table_rows[row] is None:
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        selected = row == table.currentRow()
        hovered = row == tab._hover_row and not selected
        if selected:
            background = ACCENT_WASH
        elif hovered:
            background = WASH_HOVER
        elif row % 2:
            background = ALT_BG
        else:
            background = BG
        painter.save()
        painter.fillRect(opt.rect, QColor(background))
        rect = opt.rect.adjusted(8, 0, -8, 0)
        if not opt.icon.isNull():
            icon_size = 16
            icon_rect = QRect(
                rect.left(),
                rect.center().y() - icon_size // 2,
                icon_size,
                icon_size,
            )
            opt.icon.paint(painter, icon_rect)
            rect.setLeft(rect.left() + icon_size + 6)
        painter.setPen(QColor(TEXT))
        painter.setFont(opt.font)
        text = opt.fontMetrics.elidedText(
            opt.text, Qt.TextElideMode.ElideRight, max(0, rect.width())
        )
        painter.drawText(
            rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.restore()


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
        self._rows: list[dict] = []
        self._table_rows: list[dict | None] = []
        self._hover_row = -1
        self._catalog: list[dict] = []
        self._loading_catalog = False
        self._downloading = False
        self._active_name = ""
        self._failed_name = ""
        self._download_error = ""
        self._download_percent: int | None = None
        self._cancel_event = threading.Event()
        self._queue: queue.Queue = queue.Queue()
        self._dest_dir = downloads.models_dir()
        self._catalog_fetcher = downloads.fetch_catalog
        self._download_func = downloads.download_model
        self._check_icon = icons.check_icon(ACCENT)
        self._blank_icon = icons.blank_icon()

        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll)

        layout = _page_layout(self)
        intro = _muted_label(
            "Choose the model TinyType uses. Models are loaded on first use and stay "
            "in memory until unloaded or the idle timeout is reached."
        )
        layout.addWidget(intro)

        self.status_label = _muted_label("")
        self.status_label.setVisible(False)
        layout.addWidget(self.status_label)

        models_section, models_body = _settings_section("MODELS")

        toolbar = QWidget()
        toolbar.setObjectName("settingRow")
        buttons = QHBoxLayout(toolbar)
        buttons.setContentsMargins(12, 10, 12, 10)
        buttons.setSpacing(8)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setToolTip("Rescan local models and refresh the Hugging Face list")
        self.refresh_btn.clicked.connect(self._refresh_all)
        self.download_btn = QPushButton("Download selected")
        self.download_btn.setToolTip(
            "Download the selected TinyASR model from Hugging Face into the standard data directory"
        )
        self.download_btn.clicked.connect(self.start_download)
        self.download_btn.setEnabled(False)
        self.cancel_download_btn = QPushButton("Cancel download")
        self.cancel_download_btn.clicked.connect(self.cancel_download)
        self.cancel_download_btn.hide()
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
        buttons.addWidget(self.download_btn)
        buttons.addWidget(self.cancel_download_btn)
        buttons.addWidget(self.import_file_btn)
        buttons.addWidget(self.import_folder_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.remove_btn)
        models_body.addWidget(toolbar)
        _add_divider(models_body)

        self._progress_holder = QWidget()
        progress_layout = QVBoxLayout(self._progress_holder)
        progress_layout.setContentsMargins(12, 8, 12, 0)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        progress_layout.addWidget(self.progress)
        self._progress_holder.hide()
        models_body.addWidget(self._progress_holder)

        table_holder = QWidget()
        table_layout = QVBoxLayout(table_holder)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)

        self.table = QTableWidget(0, 4)
        self.table.setItemDelegate(_HoverRowDelegate(self.table, self))
        self.table.setHorizontalHeaderLabels(["Model", "Type", "Size", "Status"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setProperty("embedded", True)
        # Show twelve model rows at once, plus room for the table header and
        # the section header separating installed from downloadable models.
        self.table.setMinimumHeight(12 * 34 + 39 + 44)
        _tune_table(self.table)
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.viewport().installEventFilter(self)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        self.table.cellDoubleClicked.connect(self._on_row_activated)
        table_layout.addWidget(self.table, 1)

        models_body.addWidget(table_holder, 1)
        layout.addWidget(models_section, 1)

        options_section, options_body = _settings_section("OPTIONS")
        self.language_combo = QComboBox()
        self.language_combo.setMinimumWidth(280)
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 32)
        self.threads_spin.setMinimumWidth(140)
        self.unload_timeout_combo = QComboBox()
        self.unload_timeout_combo.setMinimumWidth(220)
        for value in MODEL_UNLOAD_TIMEOUTS:
            self.unload_timeout_combo.addItem(
                _UNLOAD_TIMEOUT_LABELS.get(value, value), value
            )
        self.greedy_check = QCheckBox("Greedy decoding (faster, slightly less accurate)")
        _add_setting_row(options_body, "Language", self.language_combo)
        _add_divider(options_body)
        _add_setting_row(options_body, "CPU threads", self.threads_spin)
        _add_divider(options_body)
        _add_setting_row(
            options_body,
            "Unload model",
            self.unload_timeout_combo,
            description=(
                "Automatically free GPU/CPU memory when the model hasn't been "
                "used for the specified time"
            ),
        )
        _add_divider(options_body)
        _add_checkbox_row(options_body, self.greedy_check)
        layout.addWidget(options_section)

        self.language_combo.currentIndexChanged.connect(self._on_language_changed)
        self.threads_spin.valueChanged.connect(self._on_threads_changed)
        self.unload_timeout_combo.currentIndexChanged.connect(
            self._on_unload_timeout_changed
        )
        self.greedy_check.toggled.connect(self._on_greedy_changed)

        self._load_option_widgets()
        # Show the built-in TinyASR catalog immediately; the running app
        # refreshes it from Hugging Face once the window is up.
        self._catalog = downloads.fallback_catalog()
        self.refresh(list(controller.models))

    # ------------------------------------------------------------------ data
    def _load_option_widgets(self) -> None:
        self._loading = True
        try:
            self.threads_spin.setValue(max(1, min(32, int(self.controller.settings.get("threads") or 4))))
            timeout = str(self.controller.settings.get("model_unload_timeout") or "min5")
            idx = self.unload_timeout_combo.findData(timeout)
            self.unload_timeout_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.greedy_check.setChecked(bool(self.controller.settings.get("greedy")))
        finally:
            self._loading = False

    def _selected_row_info(self) -> dict | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._table_rows):
            return self._table_rows[row]
        return None

    def _row_for_catalog_name(self, name: str) -> int:
        for info in self._rows:
            if info["source"] == "catalog" and info.get("name") == name:
                return int(info["table_row"])
        return -1

    def _row_for_local_path(self, path: str) -> int:
        for info in self._rows:
            if info["source"] == "local" and info["model"].get("path") == path:
                return int(info["table_row"])
        return -1

    def find_model_row(self, name: str, *, source: str | None = None) -> int:
        """Return the table row for a model name (local rows searched first)."""
        for want in ("local", "catalog"):
            if source is not None and source != want:
                continue
            for info in self._rows:
                if info["source"] == want and info.get("name") == name:
                    return int(info["table_row"])
        return -1

    def _row_status(self, info: dict) -> str:
        if info["source"] == "local":
            return "Installed"
        name = str(info.get("name") or "")
        if self._downloading and name == self._active_name:
            if self._download_percent is not None:
                return f"Downloading… {self._download_percent}%"
            return "Downloading…"
        if name == self._failed_name:
            return "Download failed"
        return "Not downloaded"

    def _insert_model_row(self, info: dict) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        info["table_row"] = row
        self._table_rows.append(info)
        if info["source"] == "local":
            model = info["model"]
            name_item = QTableWidgetItem(
                model.get("display_name") or model.get("name", "")
            )
            base_tooltip = str(model.get("path", ""))
        else:
            entry = info["entry"]
            name_item = QTableWidgetItem(info["name"])
            base_tooltip = str(entry.get("url") or "")
        name_item.setIcon(self._blank_icon)
        name_item.setData(Qt.ItemDataRole.UserRole, info["source"])
        status_text = self._row_status(info)
        tooltip = base_tooltip
        if tooltip:
            tooltip += "\n"
        name_item.setToolTip(tooltip + status_text)
        type_item = QTableWidgetItem(info["type_label"])
        size_item = QTableWidgetItem(info["size_label"])
        status_item = QTableWidgetItem(status_text)
        if info["source"] == "catalog" and info["name"] == self._failed_name and self._download_error:
            status_item.setToolTip(self._download_error)
        self.table.setItem(row, 0, name_item)
        self.table.setItem(row, 1, type_item)
        self.table.setItem(row, 2, size_item)
        self.table.setItem(row, 3, status_item)

    def _insert_section_header(self, title: str, *, separator: bool) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._table_rows.append(None)
        self.table.setSpan(row, 0, 1, self.table.columnCount())
        item = QTableWidgetItem("")
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setData(Qt.ItemDataRole.UserRole, "section")
        self.table.setItem(row, 0, item)
        self.table.setRowHeight(row, 39 if separator else 33)

        holder = QWidget()
        holder.setObjectName("modelSectionHeader")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 6 if separator else 0, 0, 0)
        layout.setSpacing(0)
        if separator:
            divider = QFrame()
            divider.setObjectName("rowDivider")
            divider.setFixedHeight(1)
            layout.addWidget(divider)
        label_holder = QWidget()
        label_layout = QHBoxLayout(label_holder)
        label_layout.setContentsMargins(20, 0, 8, 0)
        label = QLabel(title)
        label.setObjectName("modelSectionLabel")
        font = QFont(label.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.4)
        label.setFont(font)
        label_layout.addWidget(label)
        layout.addWidget(label_holder, 1)
        self.table.setCellWidget(row, 0, holder)
        # Let the table viewport keep receiving mouse moves over the header so
        # the hovered model row is cleared when the pointer leaves the rows.
        holder.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def _set_hover_row(self, row: int) -> None:
        if row < 0 or row >= len(self._table_rows) or self._table_rows[row] is None:
            row = -1
        if row == self.table.currentRow():
            row = -1
        if row == self._hover_row:
            return
        self._hover_row = row
        # The delegate paints the whole row; repaint only the affected cells.
        self.table.viewport().update()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.table.viewport():
            if event.type() == QEvent.Type.MouseMove:
                self._set_hover_row(self.table.rowAt(event.position().toPoint().y()))
            elif event.type() == QEvent.Type.Leave:
                self._set_hover_row(-1)
        return super().eventFilter(obj, event)

    def _rebuild_rows(self) -> None:
        self._loading = True
        try:
            previous = self._selected_row_info()
            previous_key: tuple[str, str] | None = None
            if previous is not None:
                if previous["source"] == "local":
                    previous_key = ("local", str(previous["model"].get("path") or ""))
                else:
                    previous_key = ("catalog", str(previous.get("name") or ""))
            local_rows: list[dict] = []
            for model in self._models:
                local_rows.append(
                    {
                        "source": "local",
                        "name": model.get("name", ""),
                        "model": model,
                        "type_label": model.get("type_label", ""),
                        "size_label": model.get("size_label", ""),
                    }
                )
            catalog_rows: list[dict] = []
            installed_names = {str(m.get("name") or "") for m in self._models}
            for entry in self._catalog:
                name = str(entry.get("name") or "")
                if not name or name in installed_names:
                    continue
                catalog_rows.append(
                    {
                        "source": "catalog",
                        "name": name,
                        "entry": entry,
                        "type_label": "TinyASR",
                        "size_label": str(entry.get("size_label") or "—"),
                    }
                )

            self._hover_row = -1
            self._rows = local_rows + catalog_rows
            self._table_rows = []
            self.table.setRowCount(0)
            for info in local_rows:
                self._insert_model_row(info)
            if catalog_rows:
                self._insert_section_header("Not installed", separator=bool(local_rows))
            for info in catalog_rows:
                self._insert_model_row(info)

            target_row = -1
            if previous_key is not None:
                kind, value = previous_key
                if kind == "local":
                    target_row = self._row_for_local_path(value)
                else:
                    target_row = self._row_for_catalog_name(value)
            if target_row < 0:
                selected = self.controller.selected_model()
                if selected is not None:
                    target_row = self._row_for_local_path(str(selected.get("path") or ""))
            self.table.clearSelection()
            self.table.setCurrentItem(None)
            if target_row >= 0:
                self.table.selectRow(target_row)
        finally:
            self._loading = False
        self._update_details(self.controller.selected_model())
        self._update_buttons()

    def refresh(self, model_list: list[dict] | None = None) -> None:
        if model_list is None:
            model_list = list(self.controller.models)
        self._models = list(model_list)
        single = len(self._models) == 1 and self.controller.selected_model() is None
        self._rebuild_rows()
        if single:
            self.controller.select_model(self._models[0]["path"])
            self._update_details(self.controller.selected_model())
            self._update_buttons()

    def on_selection_changed(self, model: dict | None) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            row_to_select = -1
            if model is not None:
                row_to_select = self._row_for_local_path(str(model.get("path") or ""))
            if row_to_select >= 0:
                if self.table.currentRow() != row_to_select:
                    self.table.selectRow(row_to_select)
            else:
                self.table.clearSelection()
                self.table.setCurrentItem(None)
        finally:
            self._loading = False
        self._update_details(model)
        self._update_buttons()

    def on_setting_changed(self, key: str, value) -> None:
        """Reflect external language changes (tray or shortcut) in the combo."""
        if key != "language" or self._loading:
            return
        idx = self.language_combo.findData(str(value or ""))
        if idx < 0:
            return
        self._loading = True
        try:
            self.language_combo.setCurrentIndex(idx)
        finally:
            self._loading = False

    def _update_selection_indicator(self, selected_path: str | None) -> None:
        for info in self._rows:
            row = int(info["table_row"])
            item = self.table.item(row, 0)
            if item is None:
                continue
            selected = (
                info["source"] == "local"
                and bool(selected_path)
                and info["model"].get("path") == selected_path
            )
            item.setIcon(self._check_icon if selected else self._blank_icon)
            font = item.font()
            font.setBold(selected)
            item.setFont(font)

    def _update_buttons(self) -> None:
        info = self._selected_row_info()
        self.remove_btn.setEnabled(bool(info and info["source"] == "local"))
        remote = bool(info and info["source"] == "catalog")
        self.download_btn.setEnabled(remote and not self._downloading)
        self.cancel_download_btn.setVisible(self._downloading)
        self.cancel_download_btn.setEnabled(self._downloading)

    def _update_details(self, model: dict | None) -> None:
        self._loading = True
        try:
            self._update_selection_indicator(model.get("path") if model else None)
            if model is None:
                self.language_combo.clear()
                self.language_combo.addItem("Select a model first", None)
                self.language_combo.setEnabled(False)
                return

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
        if 0 <= row < len(self._table_rows) and self._table_rows[row] is None:
            # Section header: restore the active model row instead of keeping a
            # meaningless header selection.
            self._loading = True
            try:
                selected = self.controller.selected_model()
                target = (
                    self._row_for_local_path(str(selected.get("path") or ""))
                    if selected is not None
                    else -1
                )
                if target >= 0:
                    self.table.selectRow(target)
                else:
                    self.table.clearSelection()
                    self.table.setCurrentItem(None)
            finally:
                self._loading = False
            self._update_buttons()
            return
        info = self._selected_row_info()
        if info is not None and info["source"] == "local":
            self.controller.select_model(info["model"]["path"])
        if self._hover_row == row:
            self._set_hover_row(-1)
        self._update_buttons()

    def _on_row_activated(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._table_rows):
            info = self._table_rows[row]
            if info is not None and info["source"] == "catalog":
                self.table.selectRow(row)
                self.start_download()

    def _refresh_all(self) -> None:
        self.controller.refresh_models()
        self.refresh_catalog()

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    # --------------------------------------------------------------- catalog
    def refresh_catalog(self) -> None:
        if self._loading_catalog:
            return
        self._loading_catalog = True
        self.refresh_btn.setEnabled(False)
        self._set_status("Checking Hugging Face for the latest model list…")
        q = self._queue

        def worker() -> None:
            try:
                entries = self._catalog_fetcher()
            except Exception as exc:  # noqa: BLE001 - network/API failure
                q.put(("catalog_error", str(exc)))
            else:
                q.put(("catalog", entries))

        threading.Thread(target=worker, name="tinytype-catalog", daemon=True).start()
        self._timer.start()

    # -------------------------------------------------------------- download
    def start_download(self) -> None:
        if self._downloading:
            return
        info = self._selected_row_info()
        if info is None or info["source"] != "catalog":
            self._set_status("Select a model to download.")
            return
        name = str(info.get("name") or "")
        if not name:
            return
        if name in {str(m.get("name") or "") for m in self._models}:
            self._set_status(f"{name} is already downloaded.")
            self._update_buttons()
            return
        entry = info["entry"]
        self._downloading = True
        self._active_name = name
        self._failed_name = ""
        self._download_error = ""
        self._download_percent = 0
        self._cancel_event = threading.Event()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._progress_holder.show()
        self._set_row_status(name, "Downloading… 0%")
        self._set_status(f"Downloading {name}…")
        self._update_buttons()
        self._timer.start()

        cancel = self._cancel_event
        q = self._queue
        expected_size = int(entry.get("size_bytes") or 0)
        expected_sha256 = str(entry.get("sha256") or "")

        def progress(downloaded: int, total: int) -> None:
            q.put(("progress", name, downloaded, total))

        def worker() -> None:
            try:
                path = self._download_func(
                    name,
                    dest_dir=self._dest_dir,
                    progress=progress,
                    cancel=cancel,
                    expected_size=expected_size,
                    expected_sha256=expected_sha256,
                )
            except downloads.DownloadCancelled:
                q.put(("download_cancelled", name))
            except Exception as exc:  # noqa: BLE001 - report to the user
                q.put(("download_error", name, str(exc)))
            else:
                q.put(("download_done", name, str(path)))

        threading.Thread(target=worker, name="tinytype-download", daemon=True).start()

    def cancel_download(self) -> None:
        if not self._downloading:
            return
        self._cancel_event.set()
        self.cancel_download_btn.setEnabled(False)
        self._set_status(f"Cancelling download of {self._active_name}…")

    def shutdown(self) -> None:
        """Stop timers/background work before the window widget tree is destroyed."""
        self._timer.stop()
        self._cancel_event.set()

    def _set_row_status(self, name: str, status: str) -> None:
        row = self._row_for_catalog_name(name)
        if row < 0:
            return
        item = self.table.item(row, 3)
        if item is not None:
            item.setText(status)

    def _poll(self) -> None:
        while True:
            try:
                event = self._queue.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == "catalog":
                self._loading_catalog = False
                self.refresh_btn.setEnabled(True)
                entries = list(event[1])
                if entries:
                    self._catalog = entries
                self._rebuild_rows()
                self._set_status(f"Loaded {len(self._catalog)} models from Hugging Face.")
            elif kind == "catalog_error":
                self._loading_catalog = False
                self.refresh_btn.setEnabled(True)
                log.warning("Could not fetch Hugging Face model list: %s", event[1])
                self._set_status(
                    "Could not reach Hugging Face — showing the built-in model list."
                )
            elif kind == "progress":
                _, name, downloaded, total = event
                if self._downloading and name == self._active_name:
                    downloaded = int(downloaded or 0)
                    total = int(total or 0)
                    if total > 0:
                        percent = min(100, int(downloaded * 100 / total))
                        self._download_percent = percent
                        self.progress.setRange(0, 100)
                        self.progress.setValue(percent)
                        self._set_row_status(name, f"Downloading… {percent}%")
                        self._set_status(
                            f"Downloading {name} — {models.format_size(downloaded)} / {models.format_size(total)}"
                        )
                    else:
                        self._download_percent = None
                        self.progress.setRange(0, 0)
                        self._set_row_status(name, "Downloading…")
                        self._set_status(
                            f"Downloading {name} — {models.format_size(downloaded)}"
                        )
            elif kind == "download_done":
                _, name, path = event
                self._downloading = False
                self._active_name = ""
                self._download_percent = None
                self.progress.setRange(0, 100)
                self.progress.setValue(100)
                self._progress_holder.hide()
                self._set_row_status(name, "Installed")
                self._set_status(f"Downloaded {name} to {path}.")
                try:
                    self.controller.add_scan_dir(str(self._dest_dir))
                    self.controller.select_model(path)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Downloaded model could not be selected: %s", exc)
                self._update_buttons()
            elif kind == "download_cancelled":
                _, name = event
                self._downloading = False
                self._active_name = ""
                self._download_percent = None
                self._progress_holder.hide()
                self._failed_name = ""
                self._set_row_status(name, "Not downloaded")
                self._set_status(f"Download cancelled: {name}")
                self._update_buttons()
            elif kind == "download_error":
                _, name, message = event
                self._downloading = False
                self._active_name = ""
                self._download_percent = None
                self._progress_holder.hide()
                self._failed_name = name
                self._download_error = message
                self._set_row_status(name, "Download failed")
                row = self._row_for_catalog_name(name)
                if row >= 0 and self.table.item(row, 3) is not None:
                    self.table.item(row, 3).setToolTip(message)
                self._set_status(f"Download failed: {message}")
                log.warning("Download failed for %s: %s", name, message)
                self._update_buttons()
        if not self._loading_catalog and not self._downloading:
            self._timer.stop()

    # --------------------------------------------------------------- actions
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
        info = self._selected_row_info()
        if info is not None and info["source"] == "local":
            self.controller.hide_model(info["model"]["path"])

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

    def _on_unload_timeout_changed(self) -> None:
        if self._loading:
            return
        value = self.unload_timeout_combo.currentData()
        if value:
            self.controller.set_setting("model_unload_timeout", str(value))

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

        layout = _page_layout(self)
        intro = _muted_label(
            "How the transcript is delivered to the focused application."
        )
        layout.addWidget(intro)

        paste_section, paste_body = _settings_section("PASTE")

        self.method_combo = QComboBox()
        self.method_combo.setMinimumWidth(300)
        for value in PASTE_METHODS:
            label = _METHOD_LABELS.get(value, value)
            if value == "shift_insert":
                label += " (default)"
            self.method_combo.addItem(label, value)

        self.method_help = _muted_label()
        _add_setting_row(paste_body, "Method", self.method_combo, description=self.method_help)
        _add_divider(paste_body)

        self.tool_combo = QComboBox()
        self.tool_combo.setMinimumWidth(260)
        self.tool_combo.setToolTip(
            "Tool used for Direct typing. Auto picks the first working tool for the "
            "current compositor (kwtype on KDE Wayland, wtype on other Wayland, "
            "xdotool on X11, then dotool / ydotool)."
        )
        _add_setting_row(paste_body, "Typing tool", self.tool_combo)
        _add_divider(paste_body)

        self.delay_before_spin = QSpinBox()
        self.delay_before_spin.setRange(0, 5000)
        self.delay_before_spin.setSingleStep(10)
        self.delay_before_spin.setSuffix(" ms")
        self.delay_before_spin.setMinimumWidth(140)
        self.delay_before_spin.setToolTip("Wait after writing the clipboard before sending the paste keys")
        _add_setting_row(paste_body, "Delay before paste", self.delay_before_spin)
        _add_divider(paste_body)

        self.delay_after_spin = QSpinBox()
        self.delay_after_spin.setRange(0, 5000)
        self.delay_after_spin.setSingleStep(50)
        self.delay_after_spin.setSuffix(" ms")
        self.delay_after_spin.setMinimumWidth(140)
        self.delay_after_spin.setToolTip("Wait after sending the paste keys before restoring the clipboard")
        _add_setting_row(paste_body, "Delay after paste", self.delay_after_spin)
        _add_divider(paste_body)

        self.clipboard_combo = QComboBox()
        self.clipboard_combo.setMinimumWidth(330)
        clipboard_labels = {
            "dont_modify": "Don't modify (restore clipboard after paste)",
            "copy_to_clipboard": "Leave transcript on clipboard",
        }
        for value in CLIPBOARD_HANDLING:
            self.clipboard_combo.addItem(clipboard_labels.get(value, value), value)
        _add_setting_row(paste_body, "Clipboard", self.clipboard_combo)
        _add_divider(paste_body)

        self.trailing_space_check = QCheckBox("Append a trailing space")
        _add_checkbox_row(paste_body, self.trailing_space_check)
        _add_divider(paste_body)

        self.auto_submit_check = QCheckBox("Auto-submit after pasting")
        _add_checkbox_row(paste_body, self.auto_submit_check)
        _add_divider(paste_body)

        self.auto_submit_key_combo = QComboBox()
        self.auto_submit_key_combo.setMinimumWidth(240)
        key_labels = {"enter": "Enter", "ctrl_enter": "Ctrl+Enter", "cmd_enter": "Super/Command+Enter"}
        for value in AUTO_SUBMIT_KEYS:
            self.auto_submit_key_combo.addItem(key_labels.get(value, value), value)
        _add_setting_row(paste_body, "Auto-submit key", self.auto_submit_key_combo)
        _add_divider(paste_body)

        script_row = QHBoxLayout()
        script_row.setSpacing(8)
        self.script_edit = QLineEdit()
        self.script_edit.setPlaceholderText("Path to executable script (receives transcript as $1)")
        self.script_browse_btn = QPushButton("Browse…")
        script_row.addWidget(self.script_edit, 1)
        script_row.addWidget(self.script_browse_btn)
        _add_setting_row(paste_body, "External script", script_row, expand=True)

        layout.addWidget(paste_section)

        app_section, app_body = _settings_section("APPLICATION")
        self.start_minimized_check = QCheckBox("Start minimized in the background")
        self.start_minimized_check.setToolTip(
            "Applies on the next launch; no window is created until TinyType is "
            "reopened or shown from the tray"
        )
        # Backwards-compatible attribute name used by older callers/tests.
        self.start_hidden_check = self.start_minimized_check
        self.show_tray_check = QCheckBox("Show the system tray icon")
        self.autostart_check = QCheckBox("Start TinyType automatically at login")
        self.autostart_check.setToolTip(
            "Creates or removes ~/.config/autostart/tinytype.desktop (XDG autostart)"
        )
        _add_checkbox_row(app_body, self.start_minimized_check)
        _add_divider(app_body)
        _add_checkbox_row(app_body, self.show_tray_check)
        _add_divider(app_body)
        _add_checkbox_row(app_body, self.autostart_check)
        layout.addWidget(app_section)

        self.session_note = _muted_label()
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
        self.start_minimized_check.toggled.connect(self._on_start_minimized_toggled)
        self.show_tray_check.toggled.connect(self._on_show_tray_toggled)
        self.autostart_check.toggled.connect(self._on_autostart_toggled)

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
            self.start_minimized_check.setChecked(
                bool(s.get("start_minimized") or s.get("start_hidden"))
            )
            self.show_tray_check.setChecked(bool(s.get("show_tray")))
            self.autostart_check.setChecked(bool(s.get("autostart_enabled")))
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

    def _on_start_minimized_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self.controller.set_setting("start_minimized", bool(checked))
        self.controller.set_setting("start_hidden", bool(checked))

    def _on_show_tray_toggled(self, checked: bool) -> None:
        if not self._loading:
            self.controller.set_setting("show_tray", bool(checked))

    def _on_autostart_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        try:
            set_autostart(bool(checked))
        except OSError as exc:
            QMessageBox.warning(self, "Autostart", f"Could not update autostart entry: {exc}")
            self._loading = True
            try:
                self.autostart_check.setChecked(not checked)
            finally:
                self._loading = False
            return
        self.controller.set_setting("autostart_enabled", bool(checked))


# ==========================================================================
# Shortcut tab
# ==========================================================================

_CAPTURE_MODIFIER_KEYS = frozenset(
    int(getattr(Qt.Key, name))
    for name in (
        "Key_Control",
        "Key_Shift",
        "Key_Alt",
        "Key_Meta",
        "Key_Super_L",
        "Key_Super_R",
        "Key_AltGr",
        "Key_CapsLock",
        "Key_NumLock",
        "Key_ScrollLock",
    )
    if hasattr(Qt.Key, name)
)


def _qt_key_token(key: int) -> str | None:
    """Map a Qt key code to the token notation understood by parse_shortcut."""
    key = int(key)
    special = {
        int(Qt.Key.Key_Space): "space",
        int(Qt.Key.Key_Escape): "escape",
        int(Qt.Key.Key_Return): "return",
        int(Qt.Key.Key_Enter): "return",
        int(Qt.Key.Key_Tab): "tab",
        int(Qt.Key.Key_Backtab): "tab",
        int(Qt.Key.Key_Backspace): "backspace",
        int(Qt.Key.Key_Delete): "delete",
        int(Qt.Key.Key_Insert): "insert",
        int(Qt.Key.Key_Home): "home",
        int(Qt.Key.Key_End): "end",
        int(Qt.Key.Key_PageUp): "pageup",
        int(Qt.Key.Key_PageDown): "pagedown",
        int(Qt.Key.Key_Up): "up",
        int(Qt.Key.Key_Down): "down",
        int(Qt.Key.Key_Left): "left",
        int(Qt.Key.Key_Right): "right",
        int(Qt.Key.Key_Comma): "comma",
        int(Qt.Key.Key_Period): "period",
        int(Qt.Key.Key_Slash): "slash",
        int(Qt.Key.Key_Backslash): "backslash",
        int(Qt.Key.Key_Minus): "minus",
        int(Qt.Key.Key_Plus): "plus",
        int(Qt.Key.Key_Equal): "equal",
        int(Qt.Key.Key_Semicolon): "semicolon",
        int(Qt.Key.Key_Apostrophe): "apostrophe",
        int(Qt.Key.Key_QuoteLeft): "grave",
        int(Qt.Key.Key_BracketLeft): "bracketleft",
        int(Qt.Key.Key_BracketRight): "bracketright",
    }
    if key in special:
        return special[key]
    if ord("A") <= key <= ord("Z"):
        return chr(key).lower()
    if ord("0") <= key <= ord("9"):
        return chr(key)
    f1 = int(Qt.Key.Key_F1)
    if f1 <= key <= f1 + 23:
        return f"f{key - f1 + 1}"
    return None


_BINDING_SETTINGS = {
    "transcribe": "transcribe_shortcut",
    "next_language": "next_language_shortcut",
    "next_model": "next_model_shortcut",
}


class ShortcutTab(QWidget):
    def __init__(self, controller: Controller, window: "MainWindow"):
        super().__init__()
        self.controller = controller
        self.window = window
        self._loading = False
        self._capturing = False
        self._capture_target: str | None = None
        self._binding_rows: dict[str, dict] = {}
        layout = _page_layout(self)

        intro = _muted_label(
            "<b>TinyType registers the global shortcut itself</b> using the desktop "
            "portal on GNOME Wayland or X11/XWayland (XGrabKey) elsewhere, so you do not "
            "need to add a shortcut in desktop settings. The default is "
            "<b>Ctrl+Alt+Space</b>. If the built-in shortcut is unavailable, use the "
            "fallback commands below: <b>Apply</b> binds a shortcut directly through the "
            "desktop shortcut dialog, or <b>Copy</b> lets you add it manually."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        shortcut_section, shortcut_body = _settings_section("GLOBAL SHORTCUT")

        self.status_label = QLabel("Global shortcut not started.")
        self.status_label.setWordWrap(True)
        _add_setting_row(shortcut_body, "Status", self.status_label, expand=True)
        _add_divider(shortcut_body)

        self._build_binding_row(
            shortcut_body,
            "transcribe",
            "Shortcut",
            "ctrl+alt+space",
            default="ctrl+alt+space",
            optional=False,
        )
        primary_row = self._binding_rows["transcribe"]
        self.binding_edit = primary_row["edit"]
        self.capture_btn = primary_row["capture"]
        self.apply_btn = primary_row["apply"]
        self.reset_btn = primary_row["reset"]
        self.binding_error = primary_row["error"]
        _add_divider(shortcut_body)

        self.activation_combo = QComboBox()
        self.activation_combo.setMinimumWidth(360)
        activation_labels = {
            "push_to_talk": "Push-to-talk — hold to record, release to stop",
            "hold_or_toggle": "Hold or toggle — hold to record, or tap to keep recording",
            "toggle": "Toggle — press once to start, press again to stop",
        }
        for value in SHORTCUT_ACTIVATIONS:
            self.activation_combo.addItem(activation_labels.get(value, value), value)
        _add_setting_row(shortcut_body, "Activation", self.activation_combo)
        _add_divider(shortcut_body)

        self.hold_threshold_spin = QSpinBox()
        self.hold_threshold_spin.setRange(100, 2000)
        self.hold_threshold_spin.setSingleStep(50)
        self.hold_threshold_spin.setSuffix(" ms")
        self.hold_threshold_spin.setMinimumWidth(140)
        self.hold_threshold_spin.setToolTip(
            "Hold-or-toggle: how long the shortcut must be held to count as a hold"
        )
        self.hold_help = _muted_label()
        _add_setting_row(
            shortcut_body, "Hold threshold", self.hold_threshold_spin, description=self.hold_help
        )
        layout.addWidget(shortcut_section)

        switch_section, switch_body = _settings_section("LANGUAGE & MODEL SWITCHING")
        switch_help = _muted_label(
            "Optional global shortcuts that cycle the active language (Auto plus the "
            "selected model's supported languages) or the installed models while idle. "
            "Leave a row blank to disable it."
        )
        switch_help.setWordWrap(True)
        switch_body.addWidget(switch_help)
        _add_divider(switch_body)
        self._build_binding_row(
            switch_body,
            "next_language",
            "Next language",
            "Disabled — click Capture…",
            default="",
            optional=True,
        )
        _add_divider(switch_body)
        self._build_binding_row(
            switch_body,
            "next_model",
            "Next model",
            "Disabled — click Capture…",
            default="",
            optional=True,
        )
        layout.addWidget(switch_section)

        fallback_note = _muted_label(
            "<b>Fallback: desktop-environment commands.</b> Use these if the built-in "
            "global shortcut is unavailable (for example on pure Wayland without "
            "XWayland) or if you prefer the desktop to own the key. <b>Apply</b> opens "
            "the desktop shortcut dialog directly and receives press/release edges, "
            "so it follows the Activation mode; no manual shortcut setup is needed "
            "where the GlobalShortcuts portal is available."
        )
        fallback_note.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(fallback_note)

        fallback_section, fallback_body = _settings_section("FALLBACK COMMANDS")
        self._fallback_buttons: dict[str, QPushButton] = {}

        self.toggle_edit = QLineEdit()
        self.toggle_edit.setReadOnly(True)
        self.toggle_apply_btn = self._fallback_apply_button("toggle")
        self.toggle_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.toggle_edit, 1)
        row.addWidget(self.toggle_apply_btn)
        row.addWidget(self.toggle_copy_btn)
        _add_setting_row(fallback_body, "Toggle recording", row, expand=True)
        self.toggle_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.toggle_copy_btn, self.toggle_edit.text())
        )
        _add_divider(fallback_body)

        self.next_language_edit = QLineEdit()
        self.next_language_edit.setReadOnly(True)
        self.next_language_apply_btn = self._fallback_apply_button("next_language")
        self.next_language_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.next_language_edit, 1)
        row.addWidget(self.next_language_apply_btn)
        row.addWidget(self.next_language_copy_btn)
        _add_setting_row(fallback_body, "Next language", row, expand=True)
        self.next_language_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(
                self.next_language_copy_btn, self.next_language_edit.text()
            )
        )
        _add_divider(fallback_body)

        self.next_model_edit = QLineEdit()
        self.next_model_edit.setReadOnly(True)
        self.next_model_apply_btn = self._fallback_apply_button("next_model")
        self.next_model_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.next_model_edit, 1)
        row.addWidget(self.next_model_apply_btn)
        row.addWidget(self.next_model_copy_btn)
        _add_setting_row(fallback_body, "Next model", row, expand=True)
        self.next_model_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.next_model_copy_btn, self.next_model_edit.text())
        )
        _add_divider(fallback_body)

        self.signal_edit = QLineEdit()
        self.signal_edit.setReadOnly(True)
        self.signal_copy_btn = QPushButton("Copy")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.signal_edit, 1)
        row.addWidget(self.signal_copy_btn)
        _add_setting_row(fallback_body, "Or send SIGUSR2", row, expand=True)
        self.signal_copy_btn.clicked.connect(
            lambda: _copy_to_clipboard(self.signal_copy_btn, self.signal_edit.text())
        )
        layout.addWidget(fallback_section)
        self.fallback_status_label = QLabel("")
        self.fallback_status_label.setWordWrap(True)
        self.fallback_status_label.hide()
        layout.addWidget(self.fallback_status_label)

        self.instructions = QTextBrowser()
        self.instructions.setOpenExternalLinks(False)
        self.instructions.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.instructions.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.instructions.setMinimumHeight(180)
        layout.addWidget(self.instructions)
        self._fitting_instructions = False
        self.instructions.document().documentLayout().documentSizeChanged.connect(
            self._fit_instructions_height
        )

        self.activation_combo.currentIndexChanged.connect(self._on_activation_changed)
        self.hold_threshold_spin.valueChanged.connect(self._on_hold_threshold_changed)
        self.controller.shortcut_status_changed.connect(self._on_shortcut_status)
        self.controller.fallback_shortcut_status.connect(
            self._on_fallback_shortcut_status
        )

        self.load_settings()
        self.refresh()

    def _fallback_apply_button(self, action: str) -> QPushButton:
        button = QPushButton("Apply")
        button.setToolTip(
            "Bind this fallback action directly through the desktop shortcut dialog."
        )
        button.clicked.connect(
            lambda _checked=False, a=action: self._apply_fallback_shortcut(a)
        )
        self._fallback_buttons[action] = button
        return button

    def _apply_fallback_shortcut(self, action: str) -> None:
        button = self._fallback_buttons.get(action)
        if button is not None and not button.isEnabled():
            return
        self.controller.apply_fallback_shortcut(action)

    def _on_fallback_shortcut_status(
        self, action: str, state: str, message: str
    ) -> None:
        button = self._fallback_buttons.get(action)
        if button is not None:
            if state == "waiting":
                button.setEnabled(False)
                button.setText("Waiting…")
            else:
                button.setEnabled(True)
                button.setText("Apply")
        self.fallback_status_label.setText(message)
        if state == "ready":
            self.fallback_status_label.setStyleSheet(
                "color: #86c9a4; font-weight: 600;"
            )
        elif state == "failed":
            self.fallback_status_label.setStyleSheet(
                "color: #f87171; font-weight: 600;"
            )
        else:
            self.fallback_status_label.setStyleSheet(f"color: {MUTED};")
        self.fallback_status_label.show()

    def _build_binding_row(
        self,
        body,
        target: str,
        label: str,
        placeholder: str,
        *,
        default: str,
        optional: bool,
    ) -> None:
        row_widget = QHBoxLayout()
        row_widget.setSpacing(8)
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setToolTip(
            "Shortcut string such as ctrl+alt+space or ctrl+shift+F9. "
            "Modifiers: ctrl, shift, alt, super; main key: letter, number, space, F-key, etc."
        )
        capture = QPushButton("Capture…")
        capture.setToolTip(
            "Click, then press the key combination you want to use. Press Esc to cancel."
        )
        apply_btn = QPushButton("Apply")
        reset_btn = QPushButton("Clear" if optional else "Default")
        row_widget.addWidget(edit, 1)
        row_widget.addWidget(capture)
        row_widget.addWidget(apply_btn)
        row_widget.addWidget(reset_btn)
        _add_setting_row(body, label, row_widget, expand=True)

        error = QLabel("")
        error.setWordWrap(True)
        error.setProperty("error", True)
        error.hide()
        error_holder = QWidget()
        error_layout = QVBoxLayout(error_holder)
        error_layout.setContentsMargins(16, 0, 16, 10)
        error_layout.addWidget(error)
        body.addWidget(error_holder)

        edit.returnPressed.connect(lambda t=target: self._apply_binding(t))
        capture.clicked.connect(
            lambda _checked=False, t=target: self._start_capture(t)
        )
        capture.installEventFilter(self)
        apply_btn.clicked.connect(
            lambda _checked=False, t=target: self._apply_binding(t)
        )
        if optional:
            reset_btn.clicked.connect(
                lambda _checked=False, t=target: self._clear_binding(t)
            )
        else:
            reset_btn.clicked.connect(
                lambda _checked=False, t=target: self._reset_binding(t)
            )
        self._binding_rows[target] = {
            "edit": edit,
            "capture": capture,
            "apply": apply_btn,
            "reset": reset_btn,
            "error": error,
            "default": default,
            "optional": optional,
        }

    def _fit_instructions_height(self, *_args) -> None:
        """Size the help box to its full content so it never scrolls internally."""
        if self._fitting_instructions:
            return
        self._fitting_instructions = True
        try:
            doc = self.instructions.document()
            width = max(120, self.instructions.viewport().width())
            doc.setTextWidth(width)
            doc_height = int(doc.documentLayout().documentSize().height())
            margins = self.instructions.contentsMargins()
            frame = self.instructions.frameWidth()
            chrome = margins.top() + margins.bottom() + 2 * frame + 6
            self.instructions.setFixedHeight(max(180, doc_height + chrome))
        finally:
            self._fitting_instructions = False

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_instructions_height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self._fit_instructions_height()

    def load_settings(self) -> None:
        s = self.controller.settings
        self._loading = True
        try:
            for target, row in self._binding_rows.items():
                key = _BINDING_SETTINGS[target]
                row["edit"].setText(str(s.get(key) or ""))
            idx = self.activation_combo.findData(s.get("shortcut_activation") or "push_to_talk")
            self.activation_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.hold_threshold_spin.setValue(int(s.get("hold_threshold_ms") or 300))
        finally:
            self._loading = False
        self._sync_enabled()
        self._on_shortcut_status(self.controller.shortcut_status, self.controller.shortcut_active)

    def _sync_enabled(self) -> None:
        hold_or_toggle = self.activation_combo.currentData() == "hold_or_toggle"
        self.hold_threshold_spin.setEnabled(hold_or_toggle)
        self.hold_help.setText(
            "A release at or after this hold time stops recording; a shorter tap "
            "keeps recording until the next press."
            if hold_or_toggle
            else "Used only by Hold or toggle; Push-to-talk stops on every release and "
            "Toggle ignores releases."
        )

    def _on_shortcut_status(self, message: str, active: bool) -> None:
        if not message:
            self.status_label.setText("Global shortcut not started.")
            self.status_label.setStyleSheet(f"color: {MUTED};")
            return
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            "color: #86c9a4; font-weight: 600;" if active else "color: #f87171; font-weight: 600;"
        )

    def _show_binding_error(self, message: str, target: str = "transcribe") -> None:
        error = self._binding_rows[target]["error"]
        error.setText(message)
        error.show()

    def _apply_binding(self, target: str = "transcribe") -> None:
        row = self._binding_rows[target]
        key = _BINDING_SETTINGS[target]
        text = row["edit"].text().strip()
        if row["optional"] and not text:
            row["error"].hide()
            row["edit"].setText("")
            self.controller.set_setting(key, "")
            return
        try:
            parsed = parse_shortcut(text)
        except ShortcutError as exc:
            self._show_binding_error(str(exc), target)
            return
        row["error"].hide()
        row["edit"].setText(parsed.canonical)
        self.controller.set_setting(key, parsed.canonical)
        if target == "transcribe":
            self._on_shortcut_status(
                self.controller.shortcut_status, self.controller.shortcut_active
            )

    def _reset_binding(self, target: str = "transcribe") -> None:
        row = self._binding_rows[target]
        row["edit"].setText(row["default"])
        self._apply_binding(target)

    def _clear_binding(self, target: str) -> None:
        row = self._binding_rows[target]
        row["error"].hide()
        row["edit"].setText("")
        self.controller.set_setting(_BINDING_SETTINGS[target], "")

    def _set_binding_rows_enabled(self, enabled: bool) -> None:
        for target, row in self._binding_rows.items():
            row["edit"].setEnabled(enabled)
            row["apply"].setEnabled(enabled)
            row["reset"].setEnabled(enabled)
            row["capture"].setEnabled(enabled or target == self._capture_target)

    # ------------------------------------------------------- key capture
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt API name
        if self._capturing and self._capture_target in self._binding_rows:
            row = self._binding_rows[self._capture_target]
            if obj is row["capture"]:
                etype = event.type()
                if etype == QEvent.Type.KeyPress:
                    self._handle_capture_key(event)
                    return True
                if etype == QEvent.Type.KeyRelease:
                    return True
                if etype == QEvent.Type.FocusOut:
                    self.cancel_capture()
        return super().eventFilter(obj, event)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if self._capturing:
            self.cancel_capture()
        super().hideEvent(event)

    def _start_capture(self, target: str = "transcribe") -> None:
        if self._capturing:
            return
        if target not in self._binding_rows:
            return
        self._capturing = True
        self._capture_target = target
        row = self._binding_rows[target]
        row["error"].hide()
        self.controller.suspend_global_shortcuts()
        self._set_binding_rows_enabled(False)
        row["capture"].setText("Press keys… (Esc cancels)")
        row["capture"].setFocus(Qt.FocusReason.OtherFocusReason)

    def _end_capture(self) -> None:
        if not self._capturing:
            return
        target = self._capture_target
        self._capturing = False
        self._capture_target = None
        if target in self._binding_rows:
            self._binding_rows[target]["capture"].setText("Capture…")
        self._set_binding_rows_enabled(True)
        self.controller.resume_global_shortcuts()

    def cancel_capture(self) -> None:
        self._end_capture()

    def _handle_capture_key(self, event) -> None:
        target = self._capture_target or "transcribe"
        row = self._binding_rows[target]
        key = int(event.key())
        modifiers = event.modifiers()
        if key in _CAPTURE_MODIFIER_KEYS:
            return
        mod_flags = (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        if key == int(Qt.Key.Key_Escape) and not (modifiers & mod_flags):
            self.cancel_capture()
            return
        token = _qt_key_token(key)
        if token is None:
            self._end_capture()
            self._show_binding_error(
                "Unsupported key. Use a letter, number, F-key, space, or a standard "
                "navigation/punctuation key.",
                target,
            )
            return
        parts: list[str] = []
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            parts.append("ctrl")
        if modifiers & Qt.KeyboardModifier.AltModifier:
            parts.append("alt")
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            parts.append("shift")
        if modifiers & Qt.KeyboardModifier.MetaModifier:
            parts.append("super")
        parts.append(token)
        try:
            parsed = parse_shortcut("+".join(parts))
        except ShortcutError as exc:
            self._end_capture()
            self._show_binding_error(str(exc), target)
            return
        row["error"].hide()
        row["edit"].setText(parsed.canonical)
        self.controller.set_setting(_BINDING_SETTINGS[target], parsed.canonical)
        self._end_capture()
        if target == "transcribe":
            self._on_shortcut_status(
                self.controller.shortcut_status, self.controller.shortcut_active
            )

    def _on_activation_changed(self) -> None:
        if self._loading:
            return
        value = self.activation_combo.currentData()
        if value:
            self.controller.set_setting("shortcut_activation", str(value))
        self._sync_enabled()

    def _on_hold_threshold_changed(self, value: int) -> None:
        if not self._loading:
            self.controller.set_setting("hold_threshold_ms", int(value))

    def refresh(self) -> None:
        prefix = shortcut_command_prefix()
        toggle_cmd = f"{prefix} --toggle-transcription"
        next_language_cmd = f"{prefix} --next-language"
        next_model_cmd = f"{prefix} --next-model"
        signal_cmd = "pkill -USR2 -n tinytype"
        self.toggle_edit.setText(toggle_cmd)
        self.next_language_edit.setText(next_language_cmd)
        self.next_model_edit.setText(next_model_cmd)
        self.signal_edit.setText(signal_cmd)
        for edit in (
            self.toggle_edit,
            self.next_language_edit,
            self.next_model_edit,
            self.signal_edit,
        ):
            edit.setCursorPosition(0)
        self.load_settings()
        self.instructions.setHtml(
            f"""
            <h3>Built-in global shortcut</h3>
            <p>On GNOME Wayland TinyType uses the XDG Desktop Portal
               <i>GlobalShortcuts</i> API: the desktop asks you to confirm or choose the
               shortcut the first time, then tells TinyType when the key is pressed
               (<i>Activated</i>) and released (<i>Deactivated</i>). That makes
               push-to-talk work while any app has focus, which XWayland key grabbing
               cannot do on GNOME. Elsewhere the shortcut is grabbed directly on the
               X11/XWayland root window. Press and hold it to record; release to stop (or
               tap to toggle depending on Activation). If another program already owns the
               key, TinyType reports the conflict instead of stealing it — choose a free
               combination such as <b>Ctrl+Alt+Space</b> or close the other program.</p>
            <h3>Switching language and model</h3>
            <p>The optional <b>Next language</b> and <b>Next model</b> shortcuts cycle
               through Auto / the selected model's languages and through installed models.
               They apply while idle and show a notification with the new choice. On
               Wayland where the built-in grab is unavailable, bind these commands in your
               desktop settings instead:<br>
               <code>{next_language_cmd}</code><br>
               <code>{next_model_cmd}</code></p>
            <h3>Fallback: KDE Plasma (Wayland or X11)</h3>
            <p>Click <b>Apply</b> above to open the desktop shortcut dialog and bind
               the action directly; KDE's portal binding sends press and release edges,
               so it follows the Activation mode. To add it manually instead, open
               <i>System Settings → Keyboard → Shortcuts</i>, click
               <i>Add New… → Command or Script…</i> (or <i>Edit → Add → Command or
               Script</i>), name it <b>Toggle TinyType</b>, set the command to
               <code>{toggle_cmd}</code>, then assign a key such as
               <b>Meta+Alt+Space</b>.</p>
            <h3>Fallback: GNOME</h3>
            <p>Click <b>Apply</b> above to bind the action directly through the same
               desktop shortcut dialog used for the built-in shortcut. To add it
               manually instead, open <i>Settings → Keyboard → Custom Shortcuts</i>
               (or <i>Keyboard → View and Customize Shortcuts → Custom Shortcuts</i>),
               click <b>+</b>, name it <b>Toggle TinyType</b>, set the command to
               <code>{toggle_cmd}</code>, and click <i>Set Shortcut…</i> to press a key.</p>
            <p>Manual GNOME custom shortcuts only run a command when the key is
               pressed, so a manually bound command toggles (press the same shortcut
               again to stop). The <b>Apply</b> buttons instead bind through the
               desktop GlobalShortcuts portal, which receives press and release edges
               and follows the Activation mode above. For hold-to-record push-to-talk,
               use <b>Apply</b> or the built-in portal shortcut above.</p>
            <h3>Fallback: Sway / Hyprland / other Wayland compositors</h3>
            <p>Bind the same command in your compositor config, for example:<br>
               <code>bindsym $mod+space exec {escape_html(toggle_cmd)}</code><br>
               <code>bind = SUPER, SPACE, exec, {dispatch_escape(toggle_cmd)}</code></p>
            <h3>SIGUSR2</h3>
            <p>The app sets its process name to <code>tinytype</code>, so
               <code>{signal_cmd}</code> also toggles recording when it is running.
               The single-instance command above is more reliable because it also starts
               TinyType when it is not running yet.</p>
            <h3>Using the shortcut</h3>
            <p>The transcript is pasted into the window that had focus when recording
               ended. Requirements for the paste/key tools are listed on the
               Diagnostics tab.</p>
            """
        )
        self._fit_instructions_height()
        QTimer.singleShot(0, self._fit_instructions_height)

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
        layout = _page_layout(self)
        self._loading = False

        intro = _muted_label(
            "Recent transcripts are kept here so nothing is lost if a paste fails or the "
            "clipboard is overwritten. Double-click a row to copy its text."
        )
        layout.addWidget(intro)

        history_section, history_body = _settings_section("HISTORY")
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 100)
        self.limit_spin.setSuffix(" transcripts")
        self.limit_spin.setMinimumWidth(180)
        self.limit_spin.setToolTip("How many history entries to keep (default: 5)")
        self.limit_spin.setValue(int(self.controller.settings.get("history_limit") or 5))
        _add_setting_row(history_body, "Keep last", self.limit_spin)
        layout.addWidget(history_section)
        self.limit_spin.valueChanged.connect(self._on_limit_changed)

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
        _tune_table(self.table)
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

    def _on_limit_changed(self, value: int) -> None:
        if self._loading:
            return
        self.controller.settings.set_history_limit(int(value))
        self.controller.history_changed.emit()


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
        layout = _page_layout(self)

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
        lines.append(
            f"X11 XTest fallback: {'available' if paste.xtest_available() else 'unavailable'} "
            f"(DISPLAY={os.environ.get('DISPLAY', '') or 'unset'}; needs libX11 + libXtst)"
        )
        lines.append(
            f"Global shortcut: {s.get('transcribe_shortcut')} "
            f"({s.get('shortcut_activation')}, hold {s.get('hold_threshold_ms')} ms) — "
            f"{self.controller.shortcut_status or 'not started'}"
        )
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
        )
        for name, _ in tool_checks:
            path = paste.find_tool(name) or shutil.which(name)
            state = path if path else "not found"
            lines.append(f"  {name:<10} {state}")
        lines.append(
            f"  {'xtest':<10} "
            f"{'available' if paste.xtest_available() else 'unavailable'} (libX11/libXtst)"
        )
        ydotool_socket = os.environ.get("YDOTOOL_SOCKET")
        if paste.is_tool_available("ydotool"):
            lines.append(
                f"  ydotool socket env: {ydotool_socket or '(not set; auto-detect $XDG_RUNTIME_DIR, /tmp, /run/ydotoold)'}"
            )
        decoder_ok, decoder_detail = recognizer._decode_audio_capability()
        lines.append(
            f"  {'audio dec':<10} "
            f"{decoder_detail if decoder_ok else 'unavailable (' + decoder_detail + ')'}"
        )
        lines.append("")

        lines.append("Paths:")
        lines.append(f"  Settings:     {s.path}")
        lines.append(f"  Models dir:   {models_dir()}")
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
        lines.append(
            f"  shortcut={s.get('transcribe_shortcut')} activation={s.get('shortcut_activation')} "
            f"hold_threshold={s.get('hold_threshold_ms')} ms "
            f"next_language={s.get('next_language_shortcut') or '(disabled)'} "
            f"next_model={s.get('next_model_shortcut') or '(disabled)'} "
            f"start_minimized={s.get('start_minimized')} "
            f"start_hidden={s.get('start_hidden')} show_tray={s.get('show_tray')} "
            f"autostart={s.get('autostart_enabled')} history_limit={s.get('history_limit')}"
        )
        lines.append("")

        hints: list[str] = []
        method = s.get("paste_method")
        if method in ("shift_insert", "ctrl_v", "ctrl_shift_v"):
            if not combo:
                hints.append(
                    "No clipboard-paste key tool or X11 XTest fallback found. On KDE Wayland "
                    "install dotool or ydotool, or make sure XWayland (DISPLAY) and "
                    "libX11/libXtst are available; on other Wayland install wtype, dotool or "
                    "ydotool; on X11 install xdotool or libX11/libXtst."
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
        if selected and selected.get("kind") != "tinyasr" and not decoder_ok:
            hints.append(
                "PyAV audio decoder unavailable; Sherpa ONNX models need it to decode audio "
                f"({decoder_detail})."
            )
        if selected is None:
            hints.append("No model selected. Open the Model tab to choose, import or download one.")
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
    hide_to_tray = Signal(object)

    def __init__(
        self,
        controller: Controller,
        tray_available: bool = False,
        *,
        background_enabled: bool | None = None,
    ):
        super().__init__()
        apply_theme(QApplication.instance())
        self.controller = controller
        self._tray_available = bool(tray_available)
        self._background_enabled = (
            self._tray_available
            if background_enabled is None
            else bool(background_enabled)
        )
        self._last_state = IDLE
        self._shutdown = False

        self.setWindowTitle("TinyType")
        self.resize(1060, 780)
        self.setMinimumSize(880, 640)

        central = QWidget()
        central.setObjectName("appRoot")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Left navigation rail; the Model page still owns the
        # status/recording controls and last transcript at its top.
        self.status_panel = self._build_status_panel()

        self.tabs = SidebarNav()
        self.model_tab = ModelTab(controller, self)
        self.paste_tab = PasteTab(controller, self)
        self.shortcut_tab = ShortcutTab(controller, self)
        self.history_tab = HistoryTab(controller, self)
        self.diagnostics_tab = DiagnosticsTab(controller, self)
        self.tabs.addPage(self.model_tab, "Model", "model")
        self.tabs.addPage(self.paste_tab, "Paste && Input", "paste")
        self.tabs.addPage(self.shortcut_tab, "Shortcut", "shortcut")
        self.tabs.addPage(self.history_tab, "History", "history")
        self.tabs.addPage(self.diagnostics_tab, "Diagnostics", "diagnostics")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.model_tab.layout().insertWidget(0, self.status_panel)
        root.addWidget(self.tabs, 1)

        controller.state_changed.connect(self._on_state_changed)
        controller.transcript_ready.connect(self._on_transcript)
        controller.recording_progress.connect(self._on_progress)
        controller.history_changed.connect(self.history_tab.refresh)
        controller.models_changed.connect(self.model_tab.refresh)
        controller.selection_changed.connect(self.model_tab.on_selection_changed)
        controller.setting_changed.connect(self.model_tab.on_setting_changed)

        self._on_state_changed(controller.state, controller.status)
        if controller.last_transcript:
            self._on_transcript(controller.last_transcript)

    def _build_status_panel(self) -> QWidget:
        controller = self.controller
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Header
        header = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(2)
        title = QLabel("TinyType")
        title.setObjectName("heroTitle")
        self.status_label = QLabel(controller.status)
        self.status_label.setObjectName("heroStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        left.addWidget(title)
        left.addWidget(self.status_label)
        header.addLayout(left, 1)

        self.toggle_btn = QPushButton("Start Recording")
        self.toggle_btn.setObjectName("recordButton")
        self.toggle_btn.setProperty("variant", "primary")
        self.toggle_btn.setMinimumWidth(190)
        self.toggle_btn.clicked.connect(controller.toggle)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumWidth(90)
        self.cancel_btn.clicked.connect(controller.cancel)
        header.addWidget(self.toggle_btn)
        header.addWidget(self.cancel_btn)
        layout.addLayout(header)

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
        layout.addWidget(self.recording_row)
        self.recording_row.setVisible(False)

        # Last transcript (no nested border: the card itself is the container)
        transcript_title = _section_title("LAST TRANSCRIPT")
        layout.addWidget(transcript_title)
        self.transcript_edit = QPlainTextEdit()
        self.transcript_edit.setReadOnly(True)
        self.transcript_edit.setPlaceholderText("Your latest transcript will appear here.")
        self.transcript_edit.setMaximumHeight(110)
        layout.addWidget(self.transcript_edit)
        t_row = QHBoxLayout()
        self.copy_transcript_btn = QPushButton("Copy transcript")
        self.copy_transcript_btn.clicked.connect(self._copy_transcript)
        self.copy_transcript_btn.setEnabled(False)
        self.paste_label = _muted_label("")
        t_row.addWidget(self.copy_transcript_btn)
        t_row.addWidget(self.paste_label, 1)
        layout.addLayout(t_row)
        return panel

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
                "background-color: #dc2626; border-color: #dc2626; color: white;"
            )
        else:
            self.toggle_btn.setStyleSheet("")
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

    def shutdown(self) -> None:
        """Detach from the long-lived controller before destroying this window."""
        if self._shutdown:
            return
        self._shutdown = True
        self.shortcut_tab.cancel_capture()
        connections = (
            (self.controller.state_changed, self._on_state_changed),
            (self.controller.transcript_ready, self._on_transcript),
            (self.controller.recording_progress, self._on_progress),
            (self.controller.history_changed, self.history_tab.refresh),
            (self.controller.models_changed, self.model_tab.refresh),
            (self.controller.selection_changed, self.model_tab.on_selection_changed),
            (self.controller.setting_changed, self.model_tab.on_setting_changed),
            (self.controller.shortcut_status_changed, self.shortcut_tab._on_shortcut_status),
            (
                self.controller.fallback_shortcut_status,
                self.shortcut_tab._on_fallback_shortcut_status,
            ),
        )
        for signal, slot in connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self.model_tab.shutdown()
        for tab in (
            self.model_tab,
            self.paste_tab,
            self.shortcut_tab,
            self.history_tab,
            self.diagnostics_tab,
        ):
            if hasattr(tab, "window"):
                tab.window = None

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if self._background_enabled and self.controller.settings.get("show_tray"):
            event.ignore()
            self.hide()
            self.hide_to_tray.emit(self)
            return
        event.accept()
