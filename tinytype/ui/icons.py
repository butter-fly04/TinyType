"""Rendered application and tray icons (no image assets required).

The mark is an outlined voice bubble with waveform bars. Its palette follows
the Live Caption desktop app:

* application icon: transparent background, ``#2f3439`` bubble fill, white
  outline/bars (the same colours as Live Caption's application icon);
* system tray icon: monochrome outline on a transparent background, in a
  light/dark-theme colour taken from Live Caption's tray icon palette;
* listening/recording: the same red ``#c42828`` used by Live Caption's tray.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)

# Live Caption palette (live_caption icon and caption_tray.py).
APP_BUBBLE_FILL = "#2f3439"
APP_FOREGROUND = "#ffffff"
TRAY_DARK = "#eeeeee"
TRAY_LIGHT = "#191919"
LISTENING_RED = "#c42828"


def _bubble_path() -> QPainterPath:
    """Speech bubble with a bottom-left tail, in a 64x64 coordinate grid.

    The outer bounds (including the 4 px stroke) are about 56x52: slightly
    wider than tall, matching the Live Caption icon's near-square proportions.
    """
    path = QPainterPath()
    path.moveTo(14, 8)
    path.lineTo(50, 8)
    path.cubicTo(54.418, 8, 58, 11.582, 58, 16)
    path.lineTo(58, 35)
    path.cubicTo(58, 39.418, 54.418, 43, 50, 43)
    path.lineTo(29, 43)
    path.lineTo(15, 56)
    path.lineTo(15, 43)
    path.lineTo(14, 43)
    path.cubicTo(9.582, 43, 6, 39.418, 6, 35)
    path.lineTo(6, 16)
    path.cubicTo(6, 11.582, 9.582, 8, 14, 8)
    path.closeSubpath()
    return path


def _bars_path() -> QPainterPath:
    """Three rounded waveform bars centred inside the bubble."""
    path = QPainterPath()
    path.moveTo(22, 20)
    path.lineTo(22, 31)
    path.moveTo(32, 15)
    path.lineTo(32, 36)
    path.moveTo(42, 18)
    path.lineTo(42, 33)
    return path


def _draw_voice_bubble(
    painter: QPainter,
    color: str,
    *,
    fill: str | None = None,
    stroke: float = 4.0,
) -> None:
    pen = QPen(QColor(color))
    pen.setWidthF(stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if fill:
        painter.setBrush(QColor(fill))
    else:
        painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(_bubble_path())
    painter.drawPath(_bars_path())


def _app_pixmap(recording: bool = False, size: int = 64) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(size / 64.0, size / 64.0)

    foreground = LISTENING_RED if recording else APP_FOREGROUND
    _draw_voice_bubble(
        painter,
        foreground,
        fill=APP_BUBBLE_FILL,
        stroke=4.0,
    )
    painter.end()
    return pm


def _is_dark_theme() -> bool:
    app = QGuiApplication.instance()
    if app is None:
        return True
    try:
        scheme = app.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except (AttributeError, RuntimeError):
        pass
    window = app.palette().color(QPalette.ColorRole.Window)
    return window.lightness() < 128


def _tray_pixmap(color: str, size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(size / 64.0, size / 64.0)
    _draw_voice_bubble(painter, color, fill=None, stroke=4.0)
    painter.end()
    return pm


def check_pixmap(color: str, size: int = 16) -> QPixmap:
    """A crisp check mark used beside the selected model row."""
    ratio = 2
    pm = QPixmap(size * ratio, size * ratio)
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(ratio)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(size / 16.0, size / 16.0)
    pen = QPen(QColor(color))
    pen.setWidthF(2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    path = QPainterPath()
    path.moveTo(3.5, 8.2)
    path.lineTo(6.4, 11.1)
    path.lineTo(12.5, 5.0)
    painter.drawPath(path)
    painter.end()
    return pm


def check_icon(color: str, size: int = 16) -> QIcon:
    return QIcon(check_pixmap(color, size))


def blank_icon(size: int = 16) -> QIcon:
    """Transparent icon reserving the indicator space on unselected rows."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    return QIcon(pm)


def app_icon(recording: bool = False) -> QIcon:
    icon = QIcon()
    for size in (16, 22, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(_app_pixmap(recording, size))
    return icon


def tray_icon(recording: bool = False, *, dark: bool | None = None) -> QIcon:
    """Monochrome outlined tray icon; red in the listening/recording state."""
    if recording:
        color = LISTENING_RED
    else:
        is_dark = _is_dark_theme() if dark is None else bool(dark)
        color = TRAY_DARK if is_dark else TRAY_LIGHT
    icon = QIcon()
    for size in (16, 22, 24, 32, 48, 64):
        icon.addPixmap(_tray_pixmap(color, size))
    return icon
