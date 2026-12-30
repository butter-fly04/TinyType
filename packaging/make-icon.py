#!/usr/bin/env python3
"""Render TinyType's SVG icon into an AppDir (PNG sizes + SVG).

Usage: python3 packaging/make-icon.py build/AppDir
"""

from __future__ import annotations

import os
import shutil
import sys

# Rendering an SVG into a QImage works without a display, but Qt still wants an
# offscreen platform plugin in headless build environments.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize, Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

SIZES = (16, 22, 24, 32, 48, 64, 128, 256)


def render_svg(svg_path: str, size: int) -> QImage:
    renderer = QSvgRenderer(svg_path)
    if not renderer.isValid():
        raise RuntimeError(f"invalid SVG icon: {svg_path}")
    image = QImage(QSize(size, size), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    return image


def main(appdir: str) -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    svg = os.path.join(root, "tinytype", "assets", "tinytype.svg")
    icons = os.path.join(appdir, "usr", "share", "icons", "hicolor")

    for size in SIZES:
        folder = os.path.join(icons, f"{size}x{size}", "apps")
        os.makedirs(folder, exist_ok=True)
        out = os.path.join(folder, "tinytype.png")
        if not render_svg(svg, size).save(out, "PNG"):
            raise RuntimeError(f"could not write {out}")

    scalable = os.path.join(icons, "scalable", "apps")
    os.makedirs(scalable, exist_ok=True)
    shutil.copyfile(svg, os.path.join(scalable, "tinytype.svg"))

    # appimagetool expects a root icon matching Icon= in the desktop file and a
    # .DirIcon for file managers / AppImageLauncher.  .DirIcon has no filename
    # extension, so the PNG format is passed explicitly.
    icon256 = render_svg(svg, 256)
    if not icon256.save(os.path.join(appdir, "tinytype.png"), "PNG"):
        raise RuntimeError("could not write root tinytype.png")
    if not icon256.save(os.path.join(appdir, ".DirIcon"), "PNG"):
        raise RuntimeError("could not write .DirIcon")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "AppDir")
