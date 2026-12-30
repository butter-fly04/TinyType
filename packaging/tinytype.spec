# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for TinyType (onedir).

Build from the project root with:

    pyinstaller packaging/tinytype.spec

The AppImage wrapper copies the resulting ``dist/tinytype`` folder into
``AppDir/usr/bin/tinytype``.  Do not switch to onefile: an AppImage is already
a single read-only file, and onefile would unpack the whole runtime to /tmp on
every launch.
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

project_root = os.path.abspath(os.path.join(SPECPATH, os.pardir))

datas = []
binaries = []
hiddenimports = []

# TinyType's own package data (Silero VAD, SVG icons) is not discovered by
# static analysis.
datas.append((os.path.join(project_root, "tinytype", "assets"), "tinytype/assets"))

# Backends and native helpers.  ``tinyasr`` ships a compiled extension plus
# models.json; ``sherpa_onnx`` ships ONNX Runtime and C API shared libraries.
for package in ("tinyasr", "sherpa_onnx", "av"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# The sherpa-onnx Python extension has an rpath pointing at the sibling
# ``sherpa_onnx.libs`` directory in site-packages.  PyInstaller does not move
# that directory on its own, so collect it explicitly; otherwise the extension
# cannot load its hashed libasound dependency.
import sherpa_onnx  # noqa: E402

site_packages = Path(sherpa_onnx.__file__).resolve().parent.parent
sherpa_libs = site_packages / "sherpa_onnx.libs"
if sherpa_libs.is_dir():
    binaries += [
        (str(path), "sherpa_onnx.libs")
        for path in sorted(sherpa_libs.iterdir())
        if path.is_file()
    ]

# PyAV (used by TinyASR to decode audio) also keeps its FFmpeg libraries in a
# sibling ``av.libs`` directory.  Their hashed names do not clash with system
# libraries, and copying them as data preserves the wheel's layout and rpath.
import av  # noqa: E402

av_libs = Path(av.__file__).resolve().parent.parent / "av.libs"
if av_libs.is_dir():
    datas += [
        (str(path), "av.libs")
        for path in sorted(av_libs.iterdir())
        if path.is_file()
    ]

# Some TinyType modules are imported lazily (inside methods) so that starting
# minimized never constructs the window or loads heavier UI dependencies.
hiddenimports += [
    "tinytype",
    "tinytype.app",
    "tinytype.audio",
    "tinytype.cli",
    "tinytype.config",
    "tinytype.downloads",
    "tinytype.global_shortcut",
    "tinytype.models",
    "tinytype.paste",
    "tinytype.qt_clipboard",
    "tinytype.recognizer",
    "tinytype.single_instance",
    "tinytype.ui",
    "tinytype.ui.icons",
    "tinytype.ui.main_window",
    "tinytype.ui.sidebar",
    "tinytype.ui.theme",
    "tinytype.ui.tray_menu",
    "tinytype.x11",
    "tinytype.__main__",
]
hiddenimports += collect_submodules("tinyasr")

a = Analysis(
    [os.path.join(SPECPATH, "tinytype_entry.py")],
    pathex=[project_root],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "tkinter",
        "PIL",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtPdf",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.Qt3DCore",
        "numpy.tests",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="tinytype",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="tinytype",
)
