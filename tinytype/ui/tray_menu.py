"""System tray context menu, modelled on Handy's tray menu."""

from __future__ import annotations

import logging

from PySide6.QtCore import QLocale
from PySide6.QtGui import QGuiApplication, QKeySequence
from PySide6.QtWidgets import QMenu

from .. import models
from ..app import IDLE, RECORDING
from ..config import VERSION

log = logging.getLogger("tinytype.tray")


def language_display_name(code: str) -> str:
    """Human-readable language name, falling back to the code itself."""
    code = str(code or "").strip()
    if not code:
        return "Auto"
    try:
        locale = QLocale(code)
        name = locale.languageToString(locale.language())
    except Exception:  # noqa: BLE001 - locale names are cosmetic
        name = ""
    if not name or name == "C":
        return code.upper()
    return name


class TrayMenu(QMenu):
    """Right-click tray menu mirroring Handy's idle and busy layouts.

    The menu is rebuilt before it is shown, so it always reflects the current
    state, selected model, language and loaded model.
    """

    def __init__(self, controller, window, on_quit, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.window = window
        self._on_quit = on_quit
        self.aboutToShow.connect(self.rebuild)
        self.rebuild()

    # ---------------------------------------------------------------- build
    def rebuild(self) -> None:
        self.clear()
        controller = self.controller
        state = controller.state
        busy = state != IDLE

        version = self.addAction(f"TinyType v{VERSION}")
        version.setEnabled(False)
        self.addSeparator()

        if busy:
            toggle = self.addAction(
                "Stop & Transcribe" if state == RECORDING else "Transcribing…"
            )
            toggle.setEnabled(state == RECORDING)
            toggle.triggered.connect(controller.toggle)
            cancel = self.addAction("Cancel")
            cancel.triggered.connect(controller.cancel)
            self.addSeparator()
            self._add_copy_last_transcript()
            self.addSeparator()
            self._add_settings()
            self.addSeparator()
            self._add_quit()
            return

        toggle = self.addAction("Start Recording")
        toggle.triggered.connect(controller.toggle)
        self._add_copy_last_transcript()
        self.addSeparator()

        selected = controller.selected_model()
        if selected:
            label = selected.get("display_name") or selected.get("name") or "Model"
        else:
            label = "Model"
        model_menu = self.addMenu(str(label))
        if not controller.models:
            empty = model_menu.addAction("No models found")
            empty.setEnabled(False)
        else:
            for model in controller.models:
                name = model.get("display_name") or model.get("name") or ""
                action = model_menu.addAction(str(name))
                action.setCheckable(True)
                action.setChecked(bool(selected and selected.get("path") == model.get("path")))
                action.setToolTip(str(model.get("path") or ""))
                action.triggered.connect(
                    lambda _checked=False, path=model["path"]: controller.select_model(path)
                )

        self._add_language_menu(selected)

        unload_action = self.addAction("Unload Model")
        unload_action.setEnabled(bool(getattr(controller.engine, "loaded_model", None)))
        unload_action.triggered.connect(controller.unload_model)

        self.addSeparator()
        self._add_settings()
        self.addSeparator()
        self._add_quit()

    def _add_copy_last_transcript(self) -> None:
        action = self.addAction("Copy Last Transcript")
        action.triggered.connect(self.copy_last_transcript)

    def _add_settings(self) -> None:
        action = self.addAction("Settings…")
        action.setShortcut(QKeySequence("Ctrl+,"))
        action.triggered.connect(self.window.show_and_raise)

    def _add_quit(self) -> None:
        action = self.addAction("Quit")
        action.setShortcut(QKeySequence("Ctrl+Q"))
        action.triggered.connect(self._on_quit)

    def _add_language_menu(self, selected: dict | None) -> None:
        if not selected:
            return
        try:
            langs = models.supported_languages(selected)
        except Exception:  # noqa: BLE001 - best effort metadata
            langs = None
        if not langs or len(langs) <= 1:
            return
        current = str(self.controller.settings.get("language") or "")
        if current not in langs:
            current = ""
        submenu = self.addMenu(f"Language ({language_display_name(current)})")
        auto = submenu.addAction("Auto")
        auto.setCheckable(True)
        auto.setChecked(current == "")
        auto.triggered.connect(
            lambda _checked=False: self.controller.set_setting("language", "")
        )
        submenu.addSeparator()
        for code in langs:
            action = submenu.addAction(language_display_name(str(code)))
            action.setCheckable(True)
            action.setChecked(current == code)
            action.setToolTip(str(code))
            action.triggered.connect(
                lambda _checked=False, value=str(code): self.controller.set_setting(
                    "language", value
                )
            )

    # -------------------------------------------------------------- actions
    def copy_last_transcript(self) -> None:
        text = self.controller.latest_transcript()
        if not text:
            log.warning("No transcript available to copy")
            return
        QGuiApplication.clipboard().setText(text)
        log.info("Copied last transcript to clipboard via tray")
