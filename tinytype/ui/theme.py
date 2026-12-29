"""Visual theme for TinyType's Qt Widgets UI.

A narrow left sidebar with a brand mark and icon navigation, a centred
scrollable content column, grouped cards with thin borders, soft 8-12 px
corner radii and a small set of muted grey tokens on a warm dark background
(``#2c2b29``).

The accent matches the current KDE desktop accent (``AccentColor=0,211,184``,
teal ``#00d3b8``) with darker teal shades for filled controls and text contrast.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

# ---- warm dark palette -------------------------------------------------

BG = "#2c2b29"
BG_DEEP = "#242321"
TEXT = "#fbfbfb"
MUTED = "#a9a7a5"
FAINT = "#808080"
LINE = "#3e3c3a"
LINE_STRONG = "#6f6d6a"
WASH = "#383735"
WASH_HOVER = "#444240"
ALT_BG = "#302f2d"
DISABLED_BG = "#343230"
DISABLED_TEXT = "#777471"

# Desktop teal accent (KDE AccentColor=0,211,184) with darker fills for
# contrast on primary buttons and selection.
ACCENT = "#00d3b8"
ACCENT_STRONG = "#007a70"
ACCENT_HOVER = "#00857a"
ACCENT_PRESSED = "#00665d"
ACCENT_INK = "#04211d"
ACCENT_WASH = "#234d46"
ACCENT_HOVER_WASH = "#26413c"

# Status colours.
MOSS = "#86c9a4"
WARNING = "#fbbf24"
ERROR = "#f87171"
ERROR_WASH = "#493533"

_ASSETS = Path(__file__).resolve().parents[1] / "assets"
_CHECK_ICON = (_ASSETS / "check.svg").as_posix()
_CHEVRON_DOWN = (_ASSETS / "chevron-down.svg").as_posix()
_CHEVRON_UP = (_ASSETS / "chevron-up.svg").as_posix()


def _palette() -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(WASH))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(ALT_BG))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(BG_DEEP))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(WASH))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Light, QColor(LINE_STRONG))
    palette.setColor(QPalette.ColorRole.Midlight, QColor(LINE))
    palette.setColor(QPalette.ColorRole.Mid, QColor(MUTED))
    palette.setColor(QPalette.ColorRole.Dark, QColor(BG_DEEP))
    palette.setColor(QPalette.ColorRole.Shadow, QColor("#000000"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT_STRONG))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Link, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.LinkVisited, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(FAINT))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(DISABLED_TEXT))
    return palette


STYLESHEET = f"""
QWidget {{
    color: {TEXT};
    font-size: 14px;
}}
QMainWindow, QDialog {{
    background-color: {BG};
}}
QWidget#appRoot, QWidget#pageContainer, QWidget#pageBody {{
    background-color: {BG};
}}
QStackedWidget {{
    background-color: {BG};
    border: none;
}}
QScrollArea {{
    background-color: {BG};
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background-color: {BG};
}}
QFrame#sidebar {{
    background-color: {BG};
    border: none;
    border-right: 1px solid {LINE};
}}
QLabel {{
    background: transparent;
}}
QLabel[muted="true"] {{
    color: {MUTED};
    font-size: 13px;
}}
QLabel[error="true"] {{
    color: {ERROR};
}}
QLabel#brandTitle {{
    font-size: 17px;
    font-weight: 700;
}}
QLabel#pageTitle {{
    font-size: 20px;
    font-weight: 600;
}}
QLabel#sectionTitle {{
    color: {FAINT};
    font-size: 11px;
    font-weight: 600;
}}
QLabel#settingTitle {{
    color: {TEXT};
    font-size: 13px;
    font-weight: 500;
}}
QFrame#card {{
    background-color: {BG};
    border: 1px solid {LINE};
    border-radius: 10px;
}}
QFrame#settingsGroup {{
    background-color: {BG};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QWidget#settingRow, QWidget#settingLabel {{
    background: transparent;
    border: none;
}}
QFrame#rowDivider {{
    background-color: {LINE};
    border: none;
    min-height: 1px;
    max-height: 1px;
}}
QLabel#heroTitle {{
    font-size: 20px;
    font-weight: 600;
}}
QLabel#heroStatus {{
    color: {MUTED};
    font-size: 13px;
}}
QFrame#sidebarDivider {{
    background-color: {LINE};
    border: none;
    max-height: 1px;
    min-height: 1px;
}}
QLabel#sidebarFooter {{
    color: {FAINT};
    font-size: 11px;
}}

/* ---- Sidebar navigation ------------------------------------------------ */
QPushButton#navButton {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 8px 10px;
    text-align: left;
    color: {TEXT};
    font-weight: 500;
    min-height: 22px;
}}
QPushButton#navButton:hover {{
    background-color: {WASH};
    border-color: {LINE};
}}
QPushButton#navButton:checked {{
    background-color: {ACCENT};
    border-color: {ACCENT};
    color: {ACCENT_INK};
    font-weight: 600;
}}
QPushButton#navButton:checked:hover {{
    background-color: {ACCENT};
    border-color: {ACCENT};
}}

/* ---- Buttons ----------------------------------------------------------- */
QPushButton {{
    background-color: {WASH};
    border: 1px solid {LINE_STRONG};
    border-radius: 8px;
    padding: 6px 14px;
    min-height: 18px;
    color: {TEXT};
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {ACCENT_HOVER_WASH};
    border-color: {ACCENT};
}}
QPushButton:pressed {{
    background-color: {ACCENT_WASH};
}}
QPushButton:focus {{
    border-color: {ACCENT};
}}
QPushButton:disabled {{
    background-color: {DISABLED_BG};
    border-color: {LINE};
    color: {DISABLED_TEXT};
}}
QPushButton[variant="primary"] {{
    background-color: {ACCENT_STRONG};
    border-color: {ACCENT_STRONG};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton[variant="primary"]:hover {{
    background-color: {ACCENT_HOVER};
    border-color: {ACCENT_HOVER};
}}
QPushButton[variant="primary"]:pressed {{
    background-color: {ACCENT_PRESSED};
    border-color: {ACCENT_PRESSED};
}}
QPushButton[variant="primary"]:disabled {{
    background-color: #2a3a37;
    border-color: #2a3a37;
    color: #829b97;
}}
QPushButton#recordButton {{
    padding: 9px 20px;
    font-size: 15px;
    font-weight: 600;
    border-radius: 9px;
}}

/* ---- Text and numeric inputs ------------------------------------------ */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextBrowser, QTextEdit {{
    background-color: {WASH};
    border: 1px solid {LINE_STRONG};
    border-radius: 7px;
    padding: 6px 10px;
    color: {TEXT};
    selection-background-color: {ACCENT_STRONG};
    selection-color: #ffffff;
}}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QPlainTextEdit:hover, QTextBrowser:hover, QTextEdit:hover {{
    border-color: #817e79;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextBrowser:focus, QTextEdit:focus, QComboBox:on {{
    border-color: {ACCENT};
    background-color: #3f3d3b;
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QPlainTextEdit:disabled, QTextBrowser:disabled, QTextEdit:disabled {{
    background-color: {DISABLED_BG};
    border-color: {LINE};
    color: {DISABLED_TEXT};
}}
QLineEdit:read-only {{
    background-color: #343331;
}}
QPlainTextEdit, QTextEdit {{
    padding: 10px;
}}
QTextBrowser {{
    padding: 10px;
}}
QComboBox {{
    padding-right: 30px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    border: none;
    border-left: 1px solid {LINE};
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url("{_CHEVRON_DOWN}");
    width: 12px;
    height: 12px;
}}
QComboBox QAbstractItemView {{
    background-color: {BG};
    border: 1px solid {LINE_STRONG};
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: {ACCENT_WASH};
    selection-color: {TEXT};
}}
QComboBox QAbstractItemView::item {{
    min-height: 28px;
    padding: 4px 8px;
    border-radius: 4px;
}}
QSpinBox {{
    padding-right: 26px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: border;
    width: 22px;
    background-color: #403e3c;
    border-left: 1px solid {LINE_STRONG};
}}
QSpinBox::up-button {{
    subcontrol-position: top right;
    border-top-right-radius: 6px;
}}
QSpinBox::down-button {{
    subcontrol-position: bottom right;
    border-bottom-right-radius: 6px;
    border-top: 1px solid {LINE};
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {WASH_HOVER};
}}
QSpinBox::up-arrow {{
    image: url("{_CHEVRON_UP}");
    width: 9px;
    height: 9px;
}}
QSpinBox::down-arrow {{
    image: url("{_CHEVRON_DOWN}");
    width: 9px;
    height: 9px;
}}

/* ---- Check boxes ------------------------------------------------------- */
QCheckBox {{
    spacing: 8px;
    background: transparent;
}}
QCheckBox::indicator {{
    width: 17px;
    height: 17px;
    border: 1px solid {LINE_STRONG};
    border-radius: 4px;
    background-color: {WASH};
}}
QCheckBox::indicator:hover {{
    border-color: {ACCENT};
    background-color: {ACCENT_HOVER_WASH};
}}
QCheckBox::indicator:checked {{
    background-color: {ACCENT_STRONG};
    border-color: {ACCENT_STRONG};
    image: url("{_CHECK_ICON}");
}}
QCheckBox::indicator:disabled {{
    background-color: {DISABLED_BG};
    border-color: {LINE};
}}

/* ---- Tables ------------------------------------------------------------ */
QTableWidget {{
    background-color: {BG};
    alternate-background-color: {ALT_BG};
    border: 1px solid {LINE};
    border-radius: 8px;
    gridline-color: {LINE};
    selection-color: {TEXT};
}}
QTableWidget::item {{
    padding: 6px 8px;
    border: none;
    background-color: transparent;
}}
QTableWidget::item:selected {{
    background-color: {ACCENT_WASH};
    color: {TEXT};
}}
QLabel#modelSectionLabel {{
    color: {FAINT};
    background: transparent;
}}
QTableWidget[embedded="true"] {{
    background-color: transparent;
    border: none;
    border-radius: 0;
}}
QTableWidget[embedded="true"] QHeaderView::section:first {{
    border-top-left-radius: 0;
}}
QTableWidget[embedded="true"] QHeaderView::section:last {{
    border-top-right-radius: 0;
}}
QHeaderView {{
    background-color: transparent;
}}
QHeaderView::section {{
    background-color: {WASH};
    color: {FAINT};
    border: none;
    border-bottom: 1px solid {LINE};
    padding: 7px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QHeaderView::section:first {{
    border-top-left-radius: 7px;
}}
QHeaderView::section:last {{
    border-top-right-radius: 7px;
}}
QTableCornerButton::section {{
    background-color: {WASH};
    border: none;
    border-bottom: 1px solid {LINE};
}}

/* ---- Progress bars ----------------------------------------------------- */
QProgressBar {{
    background-color: {WASH};
    border: 1px solid {LINE_STRONG};
    border-radius: 6px;
    min-height: 10px;
    max-height: 12px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background-color: {ACCENT};
    border-radius: 5px;
}}

/* ---- Menus / tooltips -------------------------------------------------- */
QMenu {{
    background-color: {BG};
    border: 1px solid {LINE_STRONG};
    border-radius: 8px;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 24px 6px 10px;
    border-radius: 5px;
}}
QMenu::item:selected {{
    background-color: {ACCENT_WASH};
}}
QMenu::item:disabled {{
    color: {FAINT};
}}
QMenu::separator {{
    height: 1px;
    background-color: {LINE};
    margin: 4px 8px;
}}
QToolTip {{
    background-color: {BG_DEEP};
    color: {TEXT};
    border: 1px solid {LINE_STRONG};
    border-radius: 6px;
    padding: 5px 8px;
}}

/* ---- Scroll bars ------------------------------------------------------- */
QScrollBar:vertical {{
    background: transparent;
    width: 12px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #5b5956;
    border-radius: 4px;
    min-height: 32px;
    margin: 0 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: #777470;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 12px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: #5b5956;
    border-radius: 4px;
    min-width: 32px;
    margin: 2px 0;
}}
QScrollBar::handle:horizontal:hover {{
    background: #777470;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0;
}}
"""


def apply_theme(app: QApplication | None = None) -> None:
    """Apply the palette, Fusion style and stylesheet.

    Idempotent: called from the GUI entry point and from the main window so
    tests and standalone dialogs get the same theme as the running app.
    """
    if app is None:
        app = QApplication.instance()
    if app is None:
        return
    if app.property("tinytypeTheme"):
        return
    app.setStyle("Fusion")
    app.setPalette(_palette())
    app.setStyleSheet(STYLESHEET)
    app.setProperty("tinytypeTheme", True)


def repolish(widget) -> None:
    """Re-evaluate style sheet selectors after changing a dynamic property."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
