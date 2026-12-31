from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_and_appdata_metadata():
    desktop = (ROOT / "packaging/tinytype.desktop").read_text()
    assert "Exec=tinytype" in desktop
    assert "Icon=tinytype" in desktop
    assert "StartupWMClass=tinytype" in desktop
    assert "Accessibility" in desktop
    assert "Utility" in desktop

    appdata = (ROOT / "packaging/tinytype.appdata.xml").read_text()
    assert "GPL-3.0-or-later" in appdata
    assert "<id>tinytype</id>" in appdata


def test_anylinux_dependency_recipe_installs_runtime_and_builds_kwtype():
    script = (ROOT / "packaging/anylinux/get-dependencies.sh").read_text()
    assert "tinytype/config.py" in script
    assert "~/version" in script
    assert "alsa-plugins" in script
    assert "pulseaudio-alsa" in script
    assert "pyside6" in script
    assert "python-av" in script
    assert "python-numpy" in script
    assert "kwayland" in script
    assert "meson" in script
    assert "ninja" in script
    assert "Sporif/KWtype" in script
    assert "tinyasr==0.2.0" in script
    assert "sherpa-onnx==1.13.8" in script
    assert "sherpa-onnx-core==1.13.8" in script
    assert "dbus-next==0.2.3" in script
    assert "--no-deps" in script
    assert "tinytype.svg" in script
    assert "tinytype.desktop" in script
    assert "tinytype.appdata.xml" in script
    assert "get-debloated-pkgs --add-common --prefer-nano ffmpeg-mini" in script
    # KWtype is compiled before debloated packages replace the Qt6 headers/moc.
    assert script.index("Sporif/KWtype") < script.index("get-debloated-pkgs")


def test_anylinux_appimage_recipe_bundles_python_qt_and_helpers():
    script = (ROOT / "packaging/anylinux/make-appimage.sh").read_text()
    for expected in (
        "DEPLOY_PYTHON=1",
        "DEPLOY_QT=1",
        "QT_DIR=qt6",
        "USE_HOST_DRIVERS=1",
        "ADD_HOOKS=\"self-updater.hook\"",
        "UPINFO=",
        "ICON=/usr/share/icons/hicolor/scalable/apps/tinytype.svg",
        "DESKTOP=/usr/share/applications/tinytype.desktop",
        "STARTUPWMCLASS=tinytype",
        "/usr/bin/tinytype",
        "/usr/bin/arecord",
        "/usr/bin/wl-copy",
        "/usr/bin/wl-paste",
        "/usr/bin/kwtype",
        "/usr/lib/alsa-lib/libasound_module_conf_pulse.so",
        "/usr/lib/alsa-lib/libasound_module_ctl_pulse.so",
        "/usr/lib/alsa-lib/libasound_module_pcm_pulse.so",
        "AppDir/lib/alsa-lib/libasound_module_conf_pulse.so",
        "AppDir/lib/alsa-lib/libasound_module_ctl_pulse.so",
        "AppDir/lib/alsa-lib/libasound_module_pcm_pulse.so",
        "99-pulseaudio-default.conf",
        "libQt6Core.so",
        "libQt6Gui.so",
        "libQt6Widgets.so",
        "libQt6DBus.so",
        "PySide6/QtCore.abi3.so",
        "PySide6/QtGui.abi3.so",
        "PySide6/QtWidgets.abi3.so",
        "shiboken6/Shiboken.abi3.so",
        "_ssl",
        "_hashlib",
        "libavcodec.so",
        "libavfilter.so",
        "libavdevice.so",
        "tinyasr",
        "sherpa_onnx",
        "numpy",
        "platformdirs",
        "dbus_next",
        "quick-sharun \"$@\"",
        "quick-sharun --make-appimage",
        "quick-sharun --test",
    ):
        assert expected in script, expected
    # NumPy imports numpy._typing at runtime, so it must not be trimmed.
    assert 'numpy/_typing/__init__.py' in script
    assert 'rm -rf "$SITE_DEPLOYED/numpy/f2py"' in script
    assert '"$SITE_DEPLOYED/numpy/_typing"' not in script
    # dbus_next is pure Python; keep its package and metadata for the
    # Wayland GlobalShortcuts portal backend.
    assert "dbus_next|dbus_next-*.dist-info" in script
    assert 'dbus_next/aio/message_bus.py' in script
    assert "dbus-next>=0.2.3" in (ROOT / "pyproject.toml").read_text()
    # Native FFmpeg libs come from ffmpeg-mini; no ffmpeg CLI is bundled.
    assert "/usr/bin/ffmpeg" not in script
    assert ":z" not in script and ":Z" not in script
    for relabel in ("chcon", "restorecon", "semanage"):
        assert relabel not in script


def test_legacy_fedora_packaging_is_removed():
    for rel in (
        "packaging/AppRun",
        "packaging/build-appimage.sh",
        "packaging/bundle_tools.py",
        "packaging/make-icon.py",
        "packaging/tinytype.spec",
        "packaging/tinytype_entry.py",
        ".github/workflows/build-appimage.yml",
    ):
        assert not (ROOT / rel).exists(), rel


def test_license_file_is_gpl3():
    text = (ROOT / "LICENSE").read_text()
    assert "GNU GENERAL PUBLIC LICENSE" in text
    assert "Version 3, 29 June 2007" in text


def test_anylinux_workflow_uses_pkgforge_container_without_selinux_relabeling():
    workflow = (ROOT / ".github/workflows/anylinux-appimage.yml").read_text()
    assert "ghcr.io/pkgforge-dev/archlinux:latest" in workflow
    assert "pkgforge-dev/anylinux-setup-action" in workflow
    assert "pkgforge-dev/make-stable-appimage-release" in workflow
    assert "packaging/anylinux/get-dependencies.sh" in workflow
    assert "packaging/anylinux/make-appimage.sh" in workflow
    assert "fedora" not in workflow.lower()
    assert ":z" not in workflow and ":Z" not in workflow
    for relabel in ("chcon", "restorecon", "semanage"):
        assert relabel not in workflow


def test_audio_decoder_is_pyav_and_qss_icons_are_present():
    recognizer = (ROOT / "tinytype/recognizer.py").read_text()
    assert "import av" in recognizer
    assert "load_audio_ffmpeg" not in recognizer
    assert "subprocess" not in recognizer
    theme = (ROOT / "tinytype/ui/theme.py").read_text()
    assert "image: url" in theme
    for name in ("check.svg", "chevron-down.svg", "chevron-up.svg"):
        assert (ROOT / "tinytype/assets" / name).is_file(), name
        assert name in theme
    assert (ROOT / "tinytype/assets/tinytype.svg").is_file()
    assert (ROOT / "tinytype/assets/silero_vad.onnx").is_file()
