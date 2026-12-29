"""Left sidebar navigation for the TinyType window."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import VERSION
from . import icons
from .theme import ACCENT_INK


def _paint_nav_glyph(painter: QPainter, name: str) -> None:
    if name == "model":
        painter.drawRoundedRect(QRectF(5, 5, 14, 14), 3, 3)
        painter.drawRoundedRect(QRectF(9, 9, 6, 6), 1.5, 1.5)
        for pos in (8, 12, 16):
            painter.drawLine(pos, 2.5, pos, 5)
            painter.drawLine(pos, 19, pos, 21.5)
            painter.drawLine(2.5, pos, 5, pos)
            painter.drawLine(19, pos, 21.5, pos)
    elif name == "paste":
        painter.drawRoundedRect(QRectF(5, 5, 14, 16), 2.5, 2.5)
        painter.drawRoundedRect(QRectF(9, 3, 6, 4), 1.4, 1.4)
        painter.drawLine(8, 11, 16, 11)
        painter.drawLine(8, 14.5, 16, 14.5)
        painter.drawLine(8, 18, 13, 18)
    elif name == "shortcut":
        painter.drawRoundedRect(QRectF(2.5, 6, 19, 12), 2.5, 2.5)
        for x in (6.5, 10, 14, 17.5):
            painter.drawPoint(x, 9.5)
        painter.drawLine(8, 14.5, 16, 14.5)
    elif name == "history":
        painter.drawEllipse(QRectF(4, 4, 16, 16))
        painter.drawLine(12, 7.5, 12, 12)
        painter.drawLine(12, 12, 15.5, 14)
    elif name == "diagnostics":
        for y, knob in ((7, 9), (12, 15), (17, 8)):
            painter.drawLine(4, y, 20, y)
            painter.drawEllipse(QRectF(knob - 2, y - 2, 4, 4))
    else:
        painter.drawEllipse(QRectF(5, 5, 14, 14))


def nav_icon(name: str, *, active: bool = False) -> QIcon:
    color = QColor(ACCENT_INK if active else "#d9d7d4")
    logical = 18
    scale = 2
    pixmap = QPixmap(logical * scale, logical * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(scale)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(logical / 24.0, logical / 24.0)
    pen = QPen(color)
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    _paint_nav_glyph(painter, name)
    painter.end()
    return QIcon(pixmap)


class SidebarNav(QWidget):
    """Left navigation rail + scrollable stacked pages.

    Exposes a small QTabWidget-like API (``count``, ``widget``, ``currentIndex``,
    ``setCurrentIndex``, ``setCurrentWidget``, ``indexOf`` and
    ``currentChanged``) so the rest of the window does not care that the
    navigation is a sidebar instead of a tab bar.
    """

    currentChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("appRoot")
        self._pages: list[QWidget] = []
        self._scrolls: list[QScrollArea] = []
        self._buttons: list[QPushButton] = []
        self._icon_names: list[str] = []
        self._current = -1

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(178)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(10, 16, 10, 12)
        side_layout.setSpacing(8)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(4, 2, 4, 2)
        brand_row.setSpacing(9)
        brand_icon = QLabel()
        brand_icon.setFixedSize(28, 28)
        brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_icon.setPixmap(icons.app_icon().pixmap(QSize(26, 26)))
        brand_title = QLabel("TinyType")
        brand_title.setObjectName("brandTitle")
        brand_row.addWidget(brand_icon)
        brand_row.addWidget(brand_title, 1)
        side_layout.addLayout(brand_row)

        divider = QFrame()
        divider.setObjectName("sidebarDivider")
        divider.setFixedHeight(1)
        side_layout.addWidget(divider)

        self._nav_layout = QVBoxLayout()
        self._nav_layout.setContentsMargins(0, 2, 0, 0)
        self._nav_layout.setSpacing(4)
        side_layout.addLayout(self._nav_layout)
        side_layout.addStretch(1)

        footer = QLabel(f"v{VERSION}")
        footer.setObjectName("sidebarFooter")
        footer.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        side_layout.addWidget(footer)

        root.addWidget(sidebar)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

    # ------------------------------------------------------------ QTabWidget-like API
    def count(self) -> int:
        return len(self._pages)

    def widget(self, index: int) -> QWidget | None:
        if 0 <= index < len(self._pages):
            return self._pages[index]
        return None

    def indexOf(self, widget: QWidget) -> int:  # noqa: N802 - Qt API name
        try:
            return self._pages.index(widget)
        except ValueError:
            return -1

    def currentIndex(self) -> int:  # noqa: N802 - Qt API name
        return self._current

    def currentWidget(self) -> QWidget | None:  # noqa: N802 - Qt API name
        return self.widget(self._current)

    def addPage(self, widget: QWidget, title: str, icon_name: str) -> int:  # noqa: N802 - Qt API name
        index = len(self._pages)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("pageContainer")
        outer = QHBoxLayout(container)
        outer.setContentsMargins(16, 16, 16, 20)
        outer.setSpacing(0)
        outer.addStretch(1)
        widget.setParent(container)
        widget.setObjectName("pageBody")
        widget.setMaximumWidth(780)
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        outer.addWidget(widget, 100)
        outer.addStretch(1)
        scroll.setWidget(container)
        self._stack.addWidget(scroll)
        self._pages.append(widget)
        self._scrolls.append(scroll)
        self._icon_names.append(icon_name)

        button = QPushButton(title)
        button.setObjectName("navButton")
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setIcon(nav_icon(icon_name))
        button.setIconSize(QSize(18, 18))
        button.clicked.connect(lambda _checked=False, i=index: self._activate(i))
        self._nav_layout.addWidget(button)
        self._buttons.append(button)

        if self._current < 0:
            self._activate(0, emit=False)
        return index

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 - Qt API name
        if 0 <= index < len(self._pages) and index != self._current:
            self._activate(index)

    def setCurrentWidget(self, widget: QWidget) -> None:  # noqa: N802 - Qt API name
        index = self.indexOf(widget)
        if index >= 0:
            self.setCurrentIndex(index)

    def _activate(self, index: int, *, emit: bool = True) -> None:
        if not (0 <= index < len(self._pages)):
            return
        changed = index != self._current
        self._current = index
        self._stack.setCurrentIndex(index)
        for i, button in enumerate(self._buttons):
            active = i == index
            button.setChecked(active)
            button.setIcon(nav_icon(self._icon_names[i], active=active))
        self._scrolls[index].verticalScrollBar().setValue(0)
        if emit and changed:
            self.currentChanged.emit(index)
