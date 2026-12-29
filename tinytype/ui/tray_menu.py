"""System tray context menu, modelled on Handy's tray menu."""

from __future__ import annotations

import logging

from PySide6.QtCore import QLocale, QTimer
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QKeySequence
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


def _model_label(model: dict | None) -> str:
    if not model:
        return "Model"
    return str(model.get("display_name") or model.get("name") or "Model")


class TrayMenu(QMenu):
    """Right-click tray menu mirroring Handy's idle and busy layouts.

    The menu follows the controller signals so it stays correct even on tray
    implementations that show a cached menu (without ``aboutToShow``) and can
    rebuild it from Qt's DBus menu export.  It is also rebuilt before it is
    shown, so it always reflects the current state, selected model, language
    and loaded model.
    """

    def __init__(self, controller, window, on_quit, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.window = window
        self._on_quit = on_quit
        self._model_menu: QMenu | None = None
        self._model_menu_action: QAction | None = None
        self._model_actions: dict[str, QAction] = {}
        self._language_menu: QMenu | None = None
        self._language_menu_action: QAction | None = None
        self._language_actions: dict[str, QAction] = {}
        self._rebuild_scheduled = False
        self.aboutToShow.connect(self.rebuild)
        controller.state_changed.connect(self._on_controller_changed)
        controller.selection_changed.connect(self._on_selection_changed)
        controller.models_changed.connect(self._on_controller_changed)
        controller.setting_changed.connect(self._on_setting_changed)
        self.rebuild()

    # ------------------------------------------------------------- lifecycle
    def _schedule_rebuild(self, delay: int = 0) -> None:
        """Rebuild after the current signal returns.

        Never delete an action synchronously from its own ``triggered``
        handler; the tray menu updates its labels/checks in place immediately
        and the structural rebuild follows on the next event loop turn.
        """
        if self._rebuild_scheduled:
            return
        self._rebuild_scheduled = True
        QTimer.singleShot(delay, self._deferred_rebuild)

    def _deferred_rebuild(self) -> None:
        self._rebuild_scheduled = False
        if self.isVisible():
            # A menu is currently open; wait for it to close.
            self._schedule_rebuild(50)
        else:
            self.rebuild()

    def _on_controller_changed(self, *_args) -> None:
        self._schedule_rebuild()

    def _on_selection_changed(self, model=None) -> None:
        self._sync_model_selection(model)
        self._schedule_rebuild()

    def _on_setting_changed(self, key: str, _value) -> None:
        if key == "language":
            self._sync_language_selection()
            self._schedule_rebuild()

    # ---------------------------------------------------------------- build
    def rebuild(self) -> None:
        # Drop references before clear() deletes the old actions.
        self._model_menu = None
        self._model_menu_action = None
        self._model_actions = {}
        self._language_menu = None
        self._language_menu_action = None
        self._language_actions = {}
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
        self._add_model_menu(selected)
        self._add_language_menu(selected)

        unload_action = self.addAction("Unload Model")
        unload_action.setEnabled(bool(getattr(controller.engine, "loaded_model", None)))
        unload_action.triggered.connect(controller.unload_model)

        self.addSeparator()
        self._add_settings()
        self.addSeparator()
        self._add_quit()

    def _add_model_menu(self, selected: dict | None) -> None:
        model_menu = self.addMenu(_model_label(selected))
        self._model_menu = model_menu
        self._model_menu_action = model_menu.menuAction()
        if not self.controller.models:
            empty = model_menu.addAction("No models found")
            empty.setEnabled(False)
            return

        group = QActionGroup(model_menu)
        group.setExclusive(True)
        selected_path = selected.get("path") if selected else None
        for model in self.controller.models:
            path = str(model.get("path") or "")
            name = model.get("display_name") or model.get("name") or ""
            action = model_menu.addAction(str(name))
            action.setCheckable(True)
            action.setChecked(bool(selected_path and path == selected_path))
            action.setToolTip(path)
            action.setData(path)
            action.triggered.connect(
                lambda _checked=False, target=path: self._select_model(target)
            )
            group.addAction(action)
            self._model_actions[path] = action

    def _select_model(self, path: str) -> None:
        self.controller.select_model(path)

    def _sync_model_selection(self, selected: dict | None) -> None:
        if self._model_menu_action is not None:
            self._model_menu_action.setText(_model_label(selected))
        selected_path = selected.get("path") if selected else None
        for path, action in self._model_actions.items():
            action.setChecked(bool(selected_path and path == selected_path))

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
        self._language_menu = submenu
        self._language_menu_action = submenu.menuAction()

        group = QActionGroup(submenu)
        group.setExclusive(True)
        auto = submenu.addAction("Auto")
        auto.setCheckable(True)
        auto.setChecked(current == "")
        auto.setData("")
        auto.triggered.connect(lambda _checked=False: self._select_language(""))
        group.addAction(auto)
        self._language_actions[""] = auto
        submenu.addSeparator()
        for code in langs:
            code = str(code)
            action = submenu.addAction(language_display_name(code))
            action.setCheckable(True)
            action.setChecked(current == code)
            action.setToolTip(code)
            action.setData(code)
            action.triggered.connect(
                lambda _checked=False, value=code: self._select_language(value)
            )
            group.addAction(action)
            self._language_actions[code] = action

    def _select_language(self, code: str) -> None:
        self.controller.set_setting("language", code)

    def _sync_language_selection(self) -> None:
        if self._language_menu_action is None:
            return
        current = str(self.controller.settings.get("language") or "")
        if current not in self._language_actions:
            current = ""
        self._language_menu_action.setText(
            f"Language ({language_display_name(current)})"
        )
        for code, action in self._language_actions.items():
            action.setChecked(code == current)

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

    # -------------------------------------------------------------- actions
    def copy_last_transcript(self) -> None:
        text = self.controller.latest_transcript()
        if not text:
            log.warning("No transcript available to copy")
            return
        QGuiApplication.clipboard().setText(text)
        log.info("Copied last transcript to clipboard via tray")
