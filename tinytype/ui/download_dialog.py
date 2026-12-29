"""Dialog for downloading TinyASR models from Hugging Face."""

from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .. import downloads
from ..models import format_size
from .theme import apply_theme

log = logging.getLogger("tinytype.downloads.ui")


class DownloadModelsDialog(QDialog):
    """List TinyASR models from Hugging Face and download them to XDG data."""

    def __init__(
        self,
        controller,
        parent=None,
        *,
        catalog_fetcher=None,
        download_func=None,
        dest_dir=None,
    ):
        super().__init__(parent)
        apply_theme()
        self.setWindowTitle("Download TinyASR models")
        self.resize(820, 560)
        self.controller = controller
        self._dest_dir = Path(dest_dir) if dest_dir is not None else downloads.models_dir()
        self._catalog_fetcher = catalog_fetcher or downloads.fetch_catalog
        self._download_func = download_func or downloads.download_model
        self._entries: list[dict] = []
        self._loading_catalog = False
        self._downloading = False
        self._active_name = ""
        self._cancel_event = threading.Event()
        self._queue: queue.Queue = queue.Queue()
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        intro = QLabel(
            "Models are downloaded from "
            "<b>huggingface.co/TelegramMessenger/TinyASR</b> to "
            f"<code>{self._dest_dir}</code> (standard XDG data directory) and added "
            "to your model list automatically."
        )
        intro.setWordWrap(True)
        intro.setProperty("muted", True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        intro.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(intro)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Model", "Size", "Status"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.cellDoubleClicked.connect(lambda _row, _col: self.start_download())
        layout.addWidget(self.table, 1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setProperty("muted", True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        layout.addWidget(self.progress)

        buttons = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh List")
        self.refresh_btn.clicked.connect(self.refresh_catalog)
        self.download_btn = QPushButton("Download Selected")
        self.download_btn.setProperty("variant", "primary")
        self.download_btn.clicked.connect(self.start_download)
        self.cancel_download_btn = QPushButton("Cancel Download")
        self.cancel_download_btn.clicked.connect(self.cancel_download)
        self.cancel_download_btn.hide()
        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self.reject)
        buttons.addWidget(self.refresh_btn)
        buttons.addWidget(self.download_btn)
        buttons.addWidget(self.cancel_download_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.close_btn)
        layout.addLayout(buttons)

        # Show the built-in list immediately, then refresh it from Hugging Face.
        self._set_entries(downloads.fallback_catalog())
        self.refresh_catalog()

    # --------------------------------------------------------------- catalog
    def _refresh_installed(self) -> set[str]:
        return set(downloads.installed_model_names(self._dest_dir))

    def _set_entries(self, entries: list[dict]) -> None:
        current_name = ""
        row = self.table.currentRow()
        if 0 <= row < len(self._entries):
            current_name = str(self._entries[row].get("name") or "")
        installed = self._refresh_installed()
        self._entries = [dict(entry) for entry in entries]
        self.table.setRowCount(0)
        for entry in self._entries:
            name = str(entry.get("name") or "")
            row = self.table.rowCount()
            self.table.insertRow(row)
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(str(entry.get("url") or ""))
            name_item.setData(Qt.ItemDataRole.UserRole, entry)
            size_item = QTableWidgetItem(str(entry.get("size_label") or "—"))
            if name in installed:
                status = "Installed"
            elif self._downloading and name == self._active_name:
                status = "Downloading…"
            else:
                status = "Not downloaded"
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, size_item)
            self.table.setItem(row, 2, QTableWidgetItem(status))
        if current_name:
            for row, entry in enumerate(self._entries):
                if entry.get("name") == current_name:
                    self.table.selectRow(row)
                    break
        self._update_buttons()

    def refresh_catalog(self) -> None:
        if self._loading_catalog:
            return
        self._loading_catalog = True
        self.refresh_btn.setEnabled(False)
        self.status_label.setText("Checking Hugging Face for the latest model list…")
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
    def _selected_entry(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._entries):
            return None
        item = self.table.item(row, 0)
        if item is not None:
            entry = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, dict):
                return entry
        return self._entries[row]

    def _set_row_status(self, name: str, status: str) -> None:
        for row, entry in enumerate(self._entries):
            if entry.get("name") == name:
                self.table.setItem(row, 2, QTableWidgetItem(status))
                return

    def start_download(self) -> None:
        if self._downloading:
            return
        entry = self._selected_entry()
        if entry is None:
            self.status_label.setText("Select a model to download.")
            return
        name = str(entry.get("name") or "")
        if not name:
            return
        if name in self._refresh_installed():
            self.status_label.setText(f"{name} is already downloaded.")
            self._update_buttons()
            return

        self._downloading = True
        self._active_name = name
        self._cancel_event = threading.Event()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.show()
        self._set_row_status(name, "Downloading…")
        self.status_label.setText(f"Downloading {name}…")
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
        self.status_label.setText(f"Cancelling download of {self._active_name}…")

    # ---------------------------------------------------------------- events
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
                self._set_entries(event[1])
                self.status_label.setText(
                    f"Loaded {len(self._entries)} models from Hugging Face."
                )
            elif kind == "catalog_error":
                self._loading_catalog = False
                self.refresh_btn.setEnabled(True)
                log.warning("Could not fetch Hugging Face model list: %s", event[1])
                self.status_label.setText(
                    "Could not reach Hugging Face — showing the built-in model list."
                )
            elif kind == "progress":
                _, name, downloaded, total = event
                if self._downloading and name == self._active_name:
                    downloaded = int(downloaded or 0)
                    total = int(total or 0)
                    if total > 0:
                        self.progress.setRange(0, 100)
                        self.progress.setValue(min(100, int(downloaded * 100 / total)))
                        self.status_label.setText(
                            f"Downloading {name} — {format_size(downloaded)} / {format_size(total)}"
                        )
                    else:
                        self.progress.setRange(0, 0)
                        self.status_label.setText(
                            f"Downloading {name} — {format_size(downloaded)}"
                        )
            elif kind == "download_done":
                _, name, path = event
                self._downloading = False
                self._active_name = ""
                self.progress.setRange(0, 100)
                self.progress.setValue(100)
                self._set_row_status(name, "Installed")
                self.status_label.setText(f"Downloaded {name} to {path}.")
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
                self.progress.hide()
                self._set_row_status(name, "Not downloaded")
                self.status_label.setText(f"Download cancelled: {name}")
                self._update_buttons()
            elif kind == "download_error":
                _, name, message = event
                self._downloading = False
                self._active_name = ""
                self.progress.hide()
                self._set_row_status(name, "Download failed")
                self.status_label.setText(f"Download failed: {message}")
                log.warning("Download failed for %s: %s", name, message)
                self._update_buttons()
        if not self._loading_catalog and not self._downloading:
            self._timer.stop()

    def _update_buttons(self) -> None:
        self.cancel_download_btn.setVisible(self._downloading)
        self.cancel_download_btn.setEnabled(self._downloading)
        entry = self._selected_entry()
        installed = bool(entry and entry.get("name") in self._refresh_installed())
        self.download_btn.setEnabled(
            not self._downloading and entry is not None and not installed
        )
        if entry is not None and installed and not self._downloading:
            self.download_btn.setText("Installed")
        else:
            self.download_btn.setText("Download Selected")

    def reject(self) -> None:  # noqa: D401 - Qt override
        self._cancel_event.set()
        self._timer.stop()
        super().reject()
