"""Rendered application and tray icons (no image assets required)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _pixmap(color: str, recording: bool = False, size: int = 64) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    bg = QColor("#dc2626") if recording else QColor(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawEllipse(QRectF(2, 2, size - 4, size - 4))

    # Microphone capsule.
    fg = QColor("white")
    p.setBrush(fg)
    cap_w = size * 0.22
    cap_h = size * 0.38
    cap_x = (size - cap_w) / 2
    cap_y = size * 0.20
    p.drawRoundedRect(QRectF(cap_x, cap_y, cap_w, cap_h), cap_w / 2, cap_w / 2)

    # Stand arc + stem + base.
    pen = QPen(fg)
    pen.setWidthF(size * 0.06)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    arc = QPainterPath()
    arc_rect = QRectF(size * 0.31, size * 0.38, size * 0.38, size * 0.30)
    arc.arcMoveTo(arc_rect, 180)
    arc.arcTo(arc_rect, 180, 180)
    p.drawPath(arc)
    p.drawLine(QPointF(size * 0.5, size * 0.68), QPointF(size * 0.5, size * 0.78))
    p.drawLine(QPointF(size * 0.38, size * 0.79), QPointF(size * 0.62, size * 0.79))

    if recording:
        # Small white dot indicator in the corner.
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(size * 0.68, size * 0.70, size * 0.15, size * 0.15))

    p.end()
    return pm


def app_icon(recording: bool = False) -> QIcon:
    return QIcon(_pixmap("#2563eb", recording))


def tray_icon(recording: bool = False) -> QIcon:
    icon = QIcon()
    for size in (16, 22, 24, 32, 48, 64):
        icon.addPixmap(_pixmap("#2563eb", recording, size))
    return icon
