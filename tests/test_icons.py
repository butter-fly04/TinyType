from pathlib import Path

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from tinytype.ui import icons


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _pixel(icon, x, y, size=64):
    image = icon.pixmap(size, size).toImage()
    return image.pixelColor(x * image.width() // size, y * image.height() // size)


def _opaque_bbox(icon, size=64):
    image = icon.pixmap(size, size).toImage()
    points = [
        (x, y)
        for y in range(size)
        for x in range(size)
        if image.pixelColor(x, y).alpha() > 64
    ]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def test_svg_uses_live_caption_voice_bubble_palette():
    svg = (Path(__file__).resolve().parents[1] / "tinytype/assets/tinytype.svg").read_text()
    assert "#2f3439" in svg  # Live Caption bubble fill
    assert "#ffffff" in svg  # outline and waveform
    assert "#202326" not in svg  # no outside tile/background fill
    assert "#2563eb" not in svg
    assert "<circle" not in svg


def test_app_icon_fills_only_the_bubble_interior(qapp):
    icon = icons.app_icon()
    sizes = {s.width() for s in icon.availableSizes()}
    assert {16, 24, 32, 48, 64} <= sizes

    # Transparent outside the bubble (no filled tile behind it).
    assert _pixel(icon, 0, 0).alpha() == 0
    assert _pixel(icon, 32, 2).alpha() == 0
    assert _pixel(icon, 2, 32).alpha() == 0

    # Bubble interior is filled #2f3439; outline and bars are white.
    assert _pixel(icon, 17, 28).name() == icons.APP_BUBBLE_FILL
    assert _pixel(icon, 32, 13).name() == "#ffffff"
    assert _pixel(icon, 32, 27).name() == "#ffffff"


def test_icons_are_large_and_near_square(qapp):
    for icon in (icons.app_icon(), icons.tray_icon(False, dark=True)):
        left, top, right, bottom = _opaque_bbox(icon)
        width = right - left + 1
        height = bottom - top + 1
        # Similar footprint to Live Caption's icon (~86% of the canvas) and
        # roughly square instead of the earlier short, wide bubble.
        assert width >= 52 and height >= 52
        assert abs(width - height) <= 3
        assert left <= 5 and top <= 5
        assert right >= 58 and bottom >= 58


def test_tray_icon_is_monochrome_outlined_and_not_filled(qapp):
    for dark, expected in ((True, icons.TRAY_DARK), (False, icons.TRAY_LIGHT)):
        icon = icons.tray_icon(False, dark=dark)
        assert icon.pixmap(16, 16).size().width() == 16
        # No tile background and no bubble fill: transparent in both places.
        assert _pixel(icon, 32, 2).alpha() == 0
        assert _pixel(icon, 17, 28).alpha() == 0
        # Single-colour outline and waveform bars.
        stroke = _pixel(icon, 32, 13)
        assert stroke.alpha() > 200
        assert stroke.name() == expected
        assert _pixel(icon, 32, 27).name() == expected


def test_tray_icon_turns_red_while_listening(qapp):
    idle = icons.tray_icon(False, dark=True)
    listening = icons.tray_icon(True, dark=True)
    assert _pixel(listening, 32, 13).name() == icons.LISTENING_RED
    assert _pixel(listening, 32, 27).name() == icons.LISTENING_RED
    assert _pixel(listening, 32, 2).alpha() == 0
    assert _pixel(listening, 17, 28).alpha() == 0
    assert _pixel(idle, 32, 13).name() != _pixel(listening, 32, 13).name()

    # The state-aware app icon also uses the red accent when recording, while
    # still filling only the inside of the bubble.
    recording_app = icons.app_icon(recording=True)
    assert _pixel(recording_app, 32, 13).name() == icons.LISTENING_RED
    assert _pixel(recording_app, 32, 2).alpha() == 0
    assert _pixel(recording_app, 17, 28).name() == icons.APP_BUBBLE_FILL
    assert QColor(icons.LISTENING_RED).isValid()
