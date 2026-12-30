from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_and_appdata_metadata():
    desktop = (ROOT / "packaging/tinytype.desktop").read_text()
    assert "Exec=tinytype" in desktop
    assert "Icon=tinytype" in desktop
    assert "Accessibility" in desktop
    assert "Utility" in desktop

    appdata = (ROOT / "packaging/tinytype.appdata.xml").read_text()
    assert "GPL-3.0-or-later" in appdata
    assert "<id>tinytype</id>" in appdata


def test_appimage_recipe_references_assets_and_portability():
    script = (ROOT / "packaging/build-appimage.sh").read_text()
    assert "bundle_tools.py" in script
    assert "make-icon.py" in script
    assert "tinytype.spec" in script
    assert ":z" not in script and ":Z" not in script

    apprun = (ROOT / "packaging/AppRun").read_text()
    assert "usr/bin/tinytype-tools" in apprun
    assert "usr/bin/tinytype" in apprun

    spec = (ROOT / "packaging/tinytype.spec").read_text()
    assert "tinytype/assets" in spec
    assert "tinyasr" in spec
    assert "sherpa_onnx" in spec
    assert "av.libs" in spec


def test_license_file_is_gpl3():
    text = (ROOT / "LICENSE").read_text()
    assert "GNU GENERAL PUBLIC LICENSE" in text
    assert "Version 3, 29 June 2007" in text


def test_ci_recipe_builds_without_selinux_relabeling():
    workflow = (ROOT / ".github/workflows/build-appimage.yml").read_text()
    assert "fedora:44" in workflow
    assert "packaging/build-appimage.sh" in workflow
    assert ":z" not in workflow and ":Z" not in workflow
