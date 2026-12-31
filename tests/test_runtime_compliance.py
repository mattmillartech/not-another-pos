"""Tests for Issue #480 LGPL-compatible Qt runtime pruning and third-party compliance."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import PySide6
import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_compliance_module() -> ModuleType:
    path = ROOT / "packaging" / "ci" / "check_installed.py"
    spec = importlib.util.spec_from_file_location("napos_runtime_compliance_test", str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_synthetic_pe64(imported_dlls: list[str]) -> bytes:
    """Build a minimal valid PE32+ file with an Import Directory listing ``imported_dlls``."""
    e_lfanew = 0x80
    sec_rva = 0x1000
    sec_raw_ptr = 0x200

    # Build import descriptors + null-terminated DLL name strings inside section 0.
    num_descs = len(imported_dlls) + 1  # +1 null terminator descriptor
    names_offset_in_sec = num_descs * 20
    name_blobs = bytearray()
    name_rvas: list[int] = []
    for dll in imported_dlls:
        name_rvas.append(sec_rva + names_offset_in_sec + len(name_blobs))
        name_blobs.extend(dll.encode("ascii") + b"\x00")

    sec_data = bytearray()
    for name_rva in name_rvas:
        sec_data.extend(struct.pack("<IIIII", 0, 0, 0, name_rva, 0))
    sec_data.extend(b"\x00" * 20)
    sec_data.extend(name_blobs)

    buf = bytearray(sec_raw_ptr + max(len(sec_data), 0x200))
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, e_lfanew)
    buf[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"

    # COFF header (20 bytes): machine=AMD64, NumberOfSections=1, SizeOfOptionalHeader=240
    opt_size = 240
    struct.pack_into("<HHIIIHH", buf, e_lfanew + 4, 0x8664, 1, 0, 0, 0, opt_size, 0x2022)

    # PE32+ Optional header
    opt_off = e_lfanew + 24
    struct.pack_into("<H", buf, opt_off, 0x20B)  # PE32+ magic
    struct.pack_into("<I", buf, opt_off + 108, 16)  # NumberOfRvaAndSizes
    # DataDirectory[1] = Import Table (offset 112 + 8)
    struct.pack_into("<II", buf, opt_off + 120, sec_rva, num_descs * 20)

    # Section header (40 bytes)
    sec_hdr = opt_off + opt_size
    buf[sec_hdr : sec_hdr + 8] = b".idata\x00\x00"
    struct.pack_into("<IIII", buf, sec_hdr + 8, len(sec_data), sec_rva, len(sec_data), sec_raw_ptr)

    buf[sec_raw_ptr : sec_raw_ptr + len(sec_data)] = sec_data
    return bytes(buf)


def _create_synthetic_windows_prefix(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create a realistic staged Windows runtime tree with both allowed and denied Qt files."""
    prefix = tmp_path / "win-payload"
    py_root = prefix / "napos-runtime"
    sp = py_root / "Lib" / "site-packages"
    pyside = sp / "PySide6"
    shiboken = sp / "shiboken6"
    fonts_dir = sp / "napos" / "ui" / "fonts"
    for d in (
        pyside / "plugins" / "platforms",
        pyside / "plugins" / "imageformats",
        pyside / "plugins" / "iconengines",
        pyside / "plugins" / "styles",
        pyside / "plugins" / "platforminputcontexts",
        pyside / "plugins" / "vectorimageformats",
        pyside / "plugins" / "designer",
        pyside / "plugins" / "qmltooling",
        pyside / "qml" / "QtQml" / "Models",
        pyside / "qml" / "QtQml" / "WorkerScript",
        pyside / "qml" / "QtQml" / "StateMachine",
        pyside / "qml" / "QtQuick" / "Controls" / "Basic" / "impl",
        pyside / "qml" / "QtQuick" / "Controls" / "impl",
        pyside / "qml" / "QtQuick" / "Controls" / "FluentWinUI3",
        pyside / "qml" / "QtQuick" / "Controls" / "Fusion",
        pyside / "qml" / "QtQuick" / "Layouts",
        pyside / "qml" / "QtQuick" / "NativeStyle",
        pyside / "qml" / "QtQuick" / "Templates",
        pyside / "qml" / "QtQuick" / "Window",
        pyside / "qml" / "QtQuick" / "VirtualKeyboard",
        pyside / "qml" / "QtQuick" / "Timeline",
        pyside / "qml" / "QtWayland" / "Compositor",
        pyside / "translations",
        pyside / "metatypes",
        pyside / "doc",
        pyside / "include",
        pyside / "typesystems",
        pyside / "glue",
        pyside / "scripts",
        shiboken / "include",
        shiboken / "lib" / "cmake",
        fonts_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)

    # Allowed bindings (PE32+ with dynamic DLL imports)
    (pyside / "QtCore.pyd").write_bytes(_make_synthetic_pe64(["Qt6Core.dll", "pyside6.abi3.dll", "shiboken6.abi3.dll"]))
    (pyside / "QtGui.pyd").write_bytes(_make_synthetic_pe64(["Qt6Gui.dll", "Qt6Core.dll", "pyside6.abi3.dll"]))
    (pyside / "QtNetwork.pyd").write_bytes(_make_synthetic_pe64(["Qt6Network.dll", "Qt6Core.dll", "pyside6.abi3.dll"]))
    (pyside / "QtOpenGL.pyd").write_bytes(_make_synthetic_pe64(["Qt6OpenGL.dll", "Qt6Gui.dll", "pyside6.abi3.dll"]))
    (pyside / "QtQml.pyd").write_bytes(_make_synthetic_pe64(["Qt6Qml.dll", "pyside6qml.abi3.dll"]))
    (pyside / "QtQuick.pyd").write_bytes(_make_synthetic_pe64(["Qt6Quick.dll", "Qt6Qml.dll", "Qt6Gui.dll"]))
    (pyside / "QtWidgets.pyd").write_bytes(_make_synthetic_pe64(["Qt6Widgets.dll", "Qt6Gui.dll"]))
    # Unused binding & stubs
    (pyside / "QtDesigner.pyd").write_bytes(_make_synthetic_pe64(["Qt6Designer.dll"]))
    (pyside / "QtCore.pyi").write_text("# stub\n", encoding="utf-8")

    # Allowed DLLs
    for dll in (
        "Qt6Core.dll",
        "Qt6Gui.dll",
        "Qt6Qml.dll",
        "Qt6Quick.dll",
        "Qt6Widgets.dll",
        "Qt6QuickControls2.dll",
        "Qt6QuickControls2Basic.dll",
        "Qt6Svg.dll",
        "pyside6.abi3.dll",
        "pyside6qml.abi3.dll",
        "opengl32sw.dll",
        "msvcp140.dll",
        "vcruntime140.dll",
    ):
        (pyside / dll).write_bytes(_make_synthetic_pe64([]))
    (shiboken / "shiboken6.abi3.dll").write_bytes(_make_synthetic_pe64([]))
    # Real Windows wheels ship duplicate MSVC CRT DLLs in both PySide6/ and shiboken6/.
    (shiboken / "msvcp140.dll").write_bytes(_make_synthetic_pe64([]))
    (shiboken / "vcruntime140.dll").write_bytes(_make_synthetic_pe64([]))
    (shiboken / "Shiboken.pyd").write_bytes(_make_synthetic_pe64(["shiboken6.abi3.dll"]))
    # Real Windows wheels also include metatypes/ containing GPL-only module metadata.
    (pyside / "metatypes" / "qt6lottie_metatypes.json").write_text("{}", encoding="utf-8")

    # Denied GPL-only DLLs and Qt developer .exe tools
    for denied in (
        "Qt6QmlCompiler.dll",
        "Qt6QuickTimeline.dll",
        "Qt6Lottie.dll",
        "Qt6WaylandCompositor.dll",
        "designer.exe",
        "linguist.exe",
        "assistant.exe",
        "qmlcachegen.exe",
        "qmllint.exe",
        "rcc.exe",
        "uic.exe",
    ):
        (pyside / denied).write_bytes(b"denied")

    # Allowed & denied plugins
    (pyside / "plugins" / "platforms" / "qwindows.dll").write_bytes(_make_synthetic_pe64(["Qt6Gui.dll"]))
    (pyside / "plugins" / "platforms" / "qoffscreen.dll").write_bytes(_make_synthetic_pe64(["Qt6Gui.dll"]))
    (pyside / "plugins" / "imageformats" / "qsvg.dll").write_bytes(_make_synthetic_pe64(["Qt6Svg.dll"]))
    (pyside / "plugins" / "iconengines" / "qsvgicon.dll").write_bytes(_make_synthetic_pe64(["Qt6Svg.dll"]))
    (pyside / "plugins" / "styles" / "qmodernwindowsstyle.dll").write_bytes(_make_synthetic_pe64(["Qt6Widgets.dll"]))
    (pyside / "plugins" / "platforminputcontexts" / "qtvirtualkeyboardplugin.dll").write_bytes(b"gpl")
    (pyside / "plugins" / "vectorimageformats" / "qlottievectorimage.dll").write_bytes(b"gpl")
    (pyside / "plugins" / "designer" / "PySidePlugin.dll").write_bytes(b"gpl")
    (pyside / "plugins" / "qmltooling" / "qmldbg_debugger.dll").write_bytes(b"gpl")

    # QML trees (allowed + denied)
    for rel in (
        "QtQml/qmldir",
        "QtQml/Models/qmldir",
        "QtQml/WorkerScript/qmldir",
        "QtQml/StateMachine/qmldir",
        "QtQuick/qmldir",
        "QtQuick/Controls/qmldir",
        "QtQuick/Controls/impl/qmldir",
        "QtQuick/Controls/Basic/qmldir",
        "QtQuick/Controls/Basic/impl/qmldir",
        "QtQuick/Controls/FluentWinUI3/qmldir",
        "QtQuick/Controls/Fusion/qmldir",
        "QtQuick/Layouts/qmldir",
        "QtQuick/NativeStyle/qmldir",
        "QtQuick/Templates/qmldir",
        "QtQuick/Window/qmldir",
        "QtQuick/VirtualKeyboard/qmldir",
        "QtQuick/Timeline/qmldir",
        "QtWayland/Compositor/qmldir",
    ):
        (pyside / "qml" / rel).write_text("module test\n", encoding="utf-8")

    # Translations
    (pyside / "translations" / "qtbase_en.qm").write_bytes(b"qm")
    (pyside / "translations" / "designer_en.qm").write_bytes(b"qm")

    # Bundled Inter font
    (fonts_dir / "Inter-Regular.otf").write_bytes(b"OTTO-regular")
    (fonts_dir / "Inter-Bold.otf").write_bytes(b"OTTO-bold")
    (fonts_dir / "LICENSE.txt").write_text("SIL OPEN FONT LICENSE Version 1.1\n", encoding="utf-8")

    # Minimal dist-info metadata
    for dist_name, version, lic in (
        ("not_another_pos", "0.0.1", "GPL-3.0-or-later"),
        ("pyside6_essentials", "6.12.1", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only"),
        ("shiboken6", "6.12.1", "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only"),
    ):
        di = sp / f"{dist_name}-{version}.dist-info"
        di.mkdir()
        (di / "METADATA").write_text(
            f"Metadata-Version: 2.3\nName: {dist_name.replace('_', '-')}\nVersion: {version}\nLicense-Expression: {lic}\n",
            encoding="utf-8",
        )

    return prefix, sp, py_root


def test_pe64_import_parser_extracts_dll_names(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    pe = tmp_path / "sample.pyd"
    pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll", "pyside6.abi3.dll", "shiboken6.abi3.dll"]))
    assert rc.parse_pe_imports(pe) == ["Qt6Core.dll", "pyside6.abi3.dll", "shiboken6.abi3.dll"]


@pytest.mark.skipif(sys.platform == "win32", reason="ELF binary check is Linux-specific")
def test_elf_dt_needed_parser_matches_readelf_on_real_qtcore() -> None:
    rc = _load_compliance_module()
    pyside_dir = Path(str(PySide6.__file__)).resolve().parent
    qtcore_so = next(pyside_dir.glob("QtCore*.so"))
    parsed = rc.parse_elf_dt_needed(qtcore_so)
    assert any(dep.startswith("libQt6Core.so") for dep in parsed)
    assert any(dep.startswith("libpyside6") for dep in parsed)
    assert any(dep.startswith("libshiboken6") for dep in parsed)

    readelf = shutil.which("readelf")
    if readelf is not None:
        out = subprocess.check_output([readelf, "-d", str(qtcore_so)], text=True)
        expected = [line.split("[", 1)[1].split("]", 1)[0] for line in out.splitlines() if "(NEEDED)" in line]
        assert parsed == expected


def test_prepare_and_verify_on_real_venv_pyside6_copy(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    site_packages_src = Path(str(PySide6.__file__)).resolve().parent.parent

    prefix = tmp_path / "staged-runtime"
    prefix.mkdir()
    shutil.copytree(site_packages_src / "PySide6", prefix / "PySide6", symlinks=True)
    shutil.copytree(site_packages_src / "shiboken6", prefix / "shiboken6", symlinks=True)
    for dist_info in site_packages_src.glob("*.dist-info"):
        if dist_info.name.lower().startswith(
            ("pyside6", "shiboken6", "sqlcipher3", "pyserial", "argon2", "cffi", "pycparser")
        ):
            shutil.copytree(dist_info, prefix / dist_info.name)

    platform_name = "windows" if sys.platform == "win32" else "arch"
    sbom = rc.prepare_runtime(platform_name=platform_name, prefix=prefix, site_packages=prefix)

    qt_rt = sbom["qt_runtime"]
    assert len(qt_rt["bindings"]) == 7
    assert {name.split(".", 1)[0] for name in qt_rt["bindings"]} == rc.ALLOWED_PYSIDE_MODULES
    assert qt_rt["license"] == "LGPL-3.0-only"
    assert qt_rt["dynamic_linking"] is True
    assert "QtQuick.Controls.Basic" in qt_rt["qml_modules"]
    assert "QtQuick.Layouts" in qt_rt["qml_modules"]
    assert not any("VirtualKeyboard" in mod or "Timeline" in mod or "Compositor" in mod for mod in qt_rt["qml_modules"])

    if sys.platform != "win32":
        assert len(qt_rt["shared_libraries"]) == 28
        lib_names = {entry["name"] for entry in qt_rt["shared_libraries"]}
        assert "libQt6Core.so.6" in lib_names
        assert "libQt6QuickControls2Fusion.so.6" in lib_names
        assert "libQt6WaylandClient.so.6" in lib_names
        assert "libQt6XcbQpa.so.6" in lib_names
        assert "libQt6QmlCompiler.so.6" not in lib_names
        assert "libQt6WaylandCompositor.so.6" not in lib_names

    assert (prefix / "SBOM.json").is_file()
    assert (prefix / "THIRD_PARTY_NOTICES.txt").is_file()
    notices = (prefix / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    assert "LGPL-3.0-only" in notices
    assert "RELINKING" in notices

    result = rc.verify_installed_runtime(prefix=prefix)
    assert result["shared_libraries_verified"] == len(qt_rt["shared_libraries"])


def test_prepare_and_verify_on_synthetic_windows_layout(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path)

    sbom = rc.prepare_runtime(
        platform_name="windows",
        prefix=prefix,
        site_packages=sp,
        python_root=py_root,
    )

    assert sbom["platform"] == "windows"
    assert sbom["bundled_cpython"]["license"] == "PSF-2.0"
    assert len(sbom["bundled_fonts"]) == 2
    assert {f["name"] for f in sbom["bundled_fonts"]} == {"Inter-Regular.otf", "Inter-Bold.otf"}
    assert sbom["qt_runtime"]["layout"] == "windows"
    assert len(sbom["qt_runtime"]["bindings"]) == 7

    pyside = sp / "PySide6"
    assert not (pyside / "Qt6QmlCompiler.dll").exists()
    assert not (pyside / "Qt6QuickTimeline.dll").exists()
    assert not (pyside / "Qt6Lottie.dll").exists()
    assert not (pyside / "designer.exe").exists()
    assert not (pyside / "plugins" / "platforminputcontexts").exists()
    assert not (pyside / "qml" / "QtQuick" / "VirtualKeyboard").exists()
    assert not (pyside / "metatypes").exists()
    assert (pyside / "qml" / "QtQuick" / "Controls" / "Fusion" / "qmldir").is_file()
    assert (pyside / "qml" / "QtQuick" / "NativeStyle" / "qmldir").is_file()
    assert (pyside / "plugins" / "platforms" / "qwindows.dll").is_file()
    assert (pyside / "opengl32sw.dll").is_file()
    sbom_lib_paths = {entry["path"] for entry in sbom["qt_runtime"]["shared_libraries"]}
    assert "napos-runtime/Lib/site-packages/PySide6/vcruntime140.dll" in sbom_lib_paths
    assert "napos-runtime/Lib/site-packages/shiboken6/vcruntime140.dll" in sbom_lib_paths

    notices = (prefix / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE" in notices
    assert "CPython" in notices
    assert "%LOCALAPPDATA%\\Programs\\Not Another POS" in notices

    verified = rc.verify_installed_runtime(prefix=prefix)
    assert verified["shared_libraries_verified"] == len(sbom["qt_runtime"]["shared_libraries"])


@pytest.mark.parametrize(
    "denied_relpath",
    [
        "PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so",
        "PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
        "PySide6/Qt/qml/QtQuick/VirtualKeyboard/qmldir",
        "PySide6/Qt/lib/libQt6WaylandCompositor.so.6",
        "PySide6/Qt/lib/libQt6WaylandEglCompositorHwIntegration.so.6",
        "PySide6/Qt/plugins/wayland-graphics-integration-server/libqt-wayland-compositor-wayland-egl.so",
        "PySide6/Qt/qml/QtWayland/Compositor/qmldir",
        "PySide6/Qt/lib/libQt6QuickTimeline.so.6",
        "PySide6/Qt/qml/QtQuick/Timeline/qmldir",
        "PySide6/Qt/lib/libQt6Lottie.so.6",
        "PySide6/Qt/plugins/vectorimageformats/libqlottievectorimage.so",
        "PySide6/Qt/lib/libQt6QmlCompiler.so.6",
        "PySide6/Qt6QmlCompiler.dll",
        "PySide6/Qt/libexec/qmlcachegen",
        "PySide6/Qt/libexec/qmlimportscanner",
        "PySide6/Qt/libexec/qmltyperegistrar",
        "PySide6/Qt/libexec/rcc",
        "PySide6/Qt/libexec/uic",
        "PySide6/designer",
        "PySide6/qmllint.exe",
        "PySide6/assistant",
        "PySide6/linguist",
        "PySide6/lrelease",
        "PySide6/lupdate",
        "PySide6/qmlformat",
        "PySide6/qmlls",
        "PySide6/svgtoqml",
        "PySide6/Qt/plugins/designer/libPySidePlugin.so",
        "PySide6/Qt/plugins/qmltooling/libqmldbg_debugger.so",
        "PySide6/doc/index.html",
        "PySide6/include/pyside.h",
        "PySide6/typesystems/typesystem_core.xml",
        "PySide6/glue/qtcore.cpp",
        "PySide6/scripts/pyside_tool.py",
    ],
)
def test_verify_rejects_every_known_gpl_only_qt_component_and_tool(tmp_path: Path, denied_relpath: str) -> None:
    rc = _load_compliance_module()
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path)
    rc.prepare_runtime(platform_name="windows", prefix=prefix, site_packages=sp, python_root=py_root)

    # Plant one denied artifact into the otherwise compliant installed runtime.
    planted = sp / denied_relpath
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_bytes(b"planted-gpl-artifact")

    with pytest.raises(RuntimeError, match="Denied GPL-only Qt files or tools"):
        rc.verify_installed_runtime(prefix=prefix)


def test_verify_detects_tampered_sbom_unrecorded_library_and_missing_notices(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path)
    rc.prepare_runtime(platform_name="windows", prefix=prefix, site_packages=sp, python_root=py_root)

    # 1. Unrecorded shared library must fail verification.
    stray = sp / "PySide6" / "Qt6PrintSupport.dll"
    stray.write_bytes(b"stray")
    with pytest.raises(RuntimeError, match=r"missing from SBOM\.json"):
        rc.verify_installed_runtime(prefix=prefix)
    stray.unlink()

    # 2. Tampered SHA-256 must fail verification.
    sbom_path = prefix / "SBOM.json"
    original_sbom = sbom_path.read_text(encoding="utf-8")
    tampered = json.loads(original_sbom)
    tampered["qt_runtime"]["shared_libraries"][0]["sha256"] = "0" * 64
    sbom_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 3. Missing THIRD_PARTY_NOTICES.txt must fail verification.
    notices_path = prefix / "THIRD_PARTY_NOTICES.txt"
    notices_path.unlink()
    with pytest.raises(RuntimeError, match=r"Missing or empty THIRD_PARTY_NOTICES\.txt"):
        rc.verify_installed_runtime(prefix=prefix)


def test_all_four_platforms_wire_runtime_compliance_and_docs() -> None:
    compliance_doc = ROOT / "packaging" / "THIRD_PARTY_COMPLIANCE.md"
    assert compliance_doc.is_file()
    doc_text = compliance_doc.read_text(encoding="utf-8")
    for required in ("GPL-3.0-or-later", "LGPL-3.0-only", "LD_LIBRARY_PATH", "SBOM.json", "THIRD_PARTY_NOTICES.txt"):
        assert required in doc_text

    install_runtime = (ROOT / "packaging" / "linux" / "install-runtime.sh").read_text(encoding="utf-8")
    assert "ci/check_installed.py" in install_runtime
    assert "prepare" in install_runtime

    install_payload = (ROOT / "packaging" / "debian" / "install-payload.sh").read_text(encoding="utf-8")
    assert "ci/check_installed.py" in install_payload
    assert "--platform deb" in install_payload

    pkgbuild = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    assert "install-runtime.sh /usr/bin/python3" in pkgbuild
    assert "SBOM.json" in pkgbuild
    assert "THIRD_PARTY_NOTICES.txt" in pkgbuild

    spec = (ROOT / "packaging" / "fedora" / "not-another-pos.spec").read_text(encoding="utf-8")
    assert "install-runtime.sh %{__python3}" in spec
    assert "THIRD_PARTY_COMPLIANCE.md" in spec

    build_win = (ROOT / "packaging" / "ci" / "build-windows.ps1").read_text(encoding="utf-8")
    assert r"ci\check_installed.py" in build_win
    assert "--platform windows" in build_win

    verify_linux = (ROOT / "packaging" / "ci" / "verify-linux.sh").read_text(encoding="utf-8")
    assert "check_installed.py" in verify_linux
    assert "SBOM.json" in verify_linux
    assert "THIRD_PARTY_NOTICES.txt" in verify_linux
    assert "/proc/$till_pid/maps" in verify_linux
    assert "QML_DISABLE_DISK_CACHE=1" in verify_linux
    assert "trace-verify" in verify_linux
    assert "libqxcb.so" in verify_linux
    assert "libqwayland.so" in verify_linux
    assert "weston" in verify_linux

    verify_win = (ROOT / "packaging" / "ci" / "verify-windows.ps1").read_text(encoding="utf-8")
    assert "check_installed.py" in verify_win
    assert "SBOM.json" in verify_win
    assert "THIRD_PARTY_NOTICES.txt" in verify_win
    assert "trace-verify" in verify_win
    assert "qwindows.dll" in verify_win
    assert "qoffscreen.dll" in verify_win
    assert "QT_PLUGIN_PATH" in verify_win

    check_installed = (ROOT / "packaging" / "ci" / "check_installed.py").read_text(encoding="utf-8")
    assert "QML_IMPORT_TRACE" in check_installed
    assert "QT_DEBUG_PLUGINS" in check_installed
    assert "CustomerScreen.qml" in check_installed or "CUSTOMER_QML" in check_installed
    assert "NameScreen.qml" in check_installed
    assert "Keypad.qml" in check_installed
    assert "ReceiptPrinterSimulator" in check_installed
    assert "reading_of" in check_installed
    assert "verify_installed_runtime" in check_installed
    assert "validate_qt_trace" in check_installed
    assert "check_no_system_qt_fallback" in check_installed


def test_clean_qt_env_strips_overrides_and_sets_cold_cache(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    dirty = {
        "PATH": "/usr/bin",
        "QT_PLUGIN_PATH": "/usr/lib/qt6/plugins",
        "QML_IMPORT_PATH": "/usr/lib/qt6/qml",
        "QML2_IMPORT_PATH": "/usr/lib/qt6/qml",
        "QT_QPA_PLATFORM_PLUGIN_PATH": "/usr/lib/qt6/plugins/platforms",
        "LD_LIBRARY_PATH": "/usr/lib/qt6",
        "PYTHONPATH": "/tmp/poison",
        "QML_DISABLE_DISK_CACHE": "1",
    }
    normal = rc.build_clean_qt_env(dirty, backend="xcb", cache_mode="normal")
    for var in (
        "QT_PLUGIN_PATH",
        "QML_IMPORT_PATH",
        "QML2_IMPORT_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "LD_LIBRARY_PATH",
        "PYTHONPATH",
    ):
        assert var not in normal
    assert normal["QT_QPA_PLATFORM"] == "xcb"
    assert normal["QML_IMPORT_TRACE"] == "1"
    assert normal["QT_DEBUG_PLUGINS"] == "1"
    assert "QML_DISABLE_DISK_CACHE" not in normal

    cold_dir = tmp_path / "cold-cache"
    cold = rc.build_clean_qt_env(dirty, backend="wayland", cache_mode="cold", cache_dir=cold_dir)
    assert cold["QT_QPA_PLATFORM"] == "wayland"
    assert cold["QML_DISABLE_DISK_CACHE"] == "1"
    assert cold["XDG_CACHE_HOME"] == str(cold_dir)


def test_validate_qt_trace_accepts_clean_linux_and_windows_traces(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    linux_prefix = tmp_path / "opt-napos"
    linux_prefix.mkdir()
    linux_prefix_str = linux_prefix.as_posix()
    linux_trace = "\n".join(
        [
            f'qt.core.library: "{linux_prefix_str}/python/lib/python3.15/site-packages/PySide6/Qt/plugins/platforms/libqwayland.so" loaded library',
            f'qt.core.library: "{linux_prefix_str}/python/lib/python3.15/site-packages/PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so" loaded library',
            f'qt.core.library: "{linux_prefix_str}/python/lib/python3.15/site-packages/PySide6/Qt/qml/QtQuick/Controls/Basic/libqtquickcontrols2basicstyleplugin.so" loaded library',
            f'qt.qml.import: locateLocalQmldir: QtQuick module\'s qmldir found at "{linux_prefix_str}/python/lib/python3.15/site-packages/PySide6/Qt/qml/QtQuick/qmldir"',
            f'qt.qml.import: locateLocalQmldir: QtQuick.Controls.Basic module\'s qmldir found at "{linux_prefix_str}/python/lib/python3.15/site-packages/PySide6/Qt/qml/QtQuick/Controls/Basic/qmldir"',
            'qt.qml.import: addLibraryImport: file:///main.qml "QtQuick.Layouts" version "(latest)" as ""',
            'qt.qml.import: importExtension: file:///main.qml loaded ":/qt-project.org/imports/QtQuick/qmldir"',
        ]
    )
    summary = rc.validate_qt_trace(
        linux_trace,
        linux_prefix,
        expected_platform_plugin="libqwayland.so",
        is_windows=False,
    )
    assert summary["platform_plugin_verified"] is True
    assert "platforms/libqwayland.so" in summary["loaded_plugins"]
    assert "wayland-shell-integration/libxdg-shell.so" in summary["loaded_plugins"]
    assert "QtQuick.Controls.Basic" in summary["qml_modules"]

    win_prefix = Path("C:/Users/tester/AppData/Local/Programs/Not Another POS")
    win_trace = (
        'qt.core.library: "C:/Users/tester/AppData/Local/Programs/Not Another POS/napos-runtime/Lib/site-packages/PySide6/plugins/platforms/qwindows.dll" loaded library\n'
        'qt.core.library: "C:/Users/tester/AppData/Local/Programs/Not Another POS/napos-runtime/Lib/site-packages/PySide6/plugins/styles/qmodernwindowsstyle.dll" loaded library\n'
        'qt.qml.import: locateLocalQmldir: QtQuick module\'s qmldir found at "C:/Users/tester/AppData/Local/Programs/Not Another POS/napos-runtime/Lib/site-packages/PySide6/qml/QtQuick/qmldir"\n'
        'qt.qml.import: addLibraryImport: file:///main.qml "QtQuick.Controls.Basic" version "(latest)" as ""'
    )
    win_summary = rc.validate_qt_trace(
        win_trace,
        win_prefix,
        expected_platform_plugin="qwindows.dll",
        is_windows=True,
    )
    assert win_summary["platform_plugin_verified"] is True
    assert "platforms/qwindows.dll" in win_summary["loaded_plugins"]


def test_validate_qt_trace_rejects_system_qt_fallback_and_gpl_loads(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    prefix = tmp_path / "opt-napos"
    prefix.mkdir()

    # 1. System-provided Qt plugin outside installed prefix must fail.
    sys_plugin_trace = "\n".join(
        [
            'qt.core.library: "/usr/lib/x86_64-linux-gnu/qt6/plugins/platforms/libqxcb.so" loaded library',
            f'qt.qml.import: locateLocalQmldir: QtQuick module\'s qmldir found at "{prefix}/PySide6/Qt/qml/QtQuick/qmldir"',
        ]
    )
    with pytest.raises(RuntimeError, match="System Qt fallback detected"):
        rc.validate_qt_trace(sys_plugin_trace, prefix, expected_platform_plugin="libqxcb.so", is_windows=False)

    # 2. System-provided QML module outside installed prefix must fail.
    sys_qml_trace = "\n".join(
        [
            f'qt.core.library: "{prefix}/PySide6/Qt/plugins/platforms/libqxcb.so" loaded library',
            'qt.qml.import: locateLocalQmldir: QtQuick module\'s qmldir found at "/usr/lib/x86_64-linux-gnu/qt6/qml/QtQuick/qmldir"',
        ]
    )
    with pytest.raises(RuntimeError, match="System QML fallback detected"):
        rc.validate_qt_trace(sys_qml_trace, prefix, expected_platform_plugin="libqxcb.so", is_windows=False)

    # 3. Denied GPL-only QML module or plugin must fail even inside prefix.
    gpl_trace = "\n".join(
        [
            f'qt.core.library: "{prefix}/PySide6/Qt/plugins/platforms/libqxcb.so" loaded library',
            f'qt.core.library: "{prefix}/PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so" loaded library',
            'qt.qml.import: addLibraryImport: file:///main.qml "QtQuick.VirtualKeyboard" version "(latest)" as ""',
        ]
    )
    with pytest.raises(RuntimeError, match="Denied GPL-only"):
        rc.validate_qt_trace(gpl_trace, prefix, expected_platform_plugin="libqxcb.so", is_windows=False)

    # 4. Expected platform plugin not loaded must fail.
    wrong_plugin_trace = "\n".join(
        [
            f'qt.core.library: "{prefix}/PySide6/Qt/plugins/platforms/libqoffscreen.so" loaded library',
            f'qt.qml.import: locateLocalQmldir: QtQuick module\'s qmldir found at "{prefix}/PySide6/Qt/qml/QtQuick/qmldir"',
        ]
    )
    with pytest.raises(RuntimeError, match=r"Expected platform plugin 'libqwayland\.so' was not loaded"):
        rc.validate_qt_trace(wrong_plugin_trace, prefix, expected_platform_plugin="libqwayland.so", is_windows=False)


def test_verify_detects_tampered_or_unrecorded_plugin_binding_qml_and_font(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path)
    sbom = rc.prepare_runtime(platform_name="windows", prefix=prefix, site_packages=sp, python_root=py_root)
    assert sbom["qt_runtime"]["binding_files"]
    assert sbom["qt_runtime"]["qml_files"]

    # 1. Unrecorded Qt plugin must fail.
    stray_plugin = sp / "PySide6" / "plugins" / "imageformats" / "qwbmp.dll"
    stray_plugin.write_bytes(b"stray-plugin")
    with pytest.raises(RuntimeError, match=r"Qt plugins missing from SBOM\.json"):
        rc.verify_installed_runtime(prefix=prefix)
    stray_plugin.unlink()

    # 2. Unrecorded QML file must fail.
    stray_qml = sp / "PySide6" / "qml" / "QtQuick" / "Extra.qml"
    stray_qml.write_text("import QtQuick\nItem {}\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"QML files missing from SBOM\.json"):
        rc.verify_installed_runtime(prefix=prefix)
    stray_qml.unlink()

    # 3. Tampered binding SHA-256 must fail.
    sbom_path = prefix / "SBOM.json"
    original_sbom = sbom_path.read_text(encoding="utf-8")
    tampered = json.loads(original_sbom)
    tampered["qt_runtime"]["binding_files"][0]["sha256"] = "f" * 64
    sbom_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch for binding"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 4. Tampered bundled font SHA-256 must fail.
    tampered_font = json.loads(original_sbom)
    tampered_font["bundled_fonts"][0]["sha256"] = "e" * 64
    sbom_path.write_text(json.dumps(tampered_font), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch for font"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")


def test_workflow_probe_exercises_core_journeys_and_zero_fallback(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    site_packages = Path(str(PySide6.__file__)).resolve().parent.parent
    env = rc.build_clean_qt_env(
        dict(os.environ),
        backend="offscreen",
        cache_mode="cold",
        cache_dir=tmp_path / "cold-cache",
        enable_trace=True,
    )
    probe_code = (
        "import importlib.util; from pathlib import Path; "
        f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        f"mod.check_screens(exercise_workflows=True, prefix=Path({str(site_packages)!r}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, combined
    assert (
        "ok: full startup, customer display, catalog/cart/tender/receipt, scale, and on-screen keyboard verified"
        in combined
    )
    assert "ok: zero system-provided Qt libraries or paths loaded outside" in combined

    # Filter out the editable checkout's src/napos/ui/qml/qmldir (in installed packages it lives inside prefix).
    filtered = "\n".join(line for line in combined.splitlines() if "napos/ui/qml/qmldir" not in line.replace("\\", "/"))
    expected_plugin = "qoffscreen.dll" if sys.platform == "win32" else "libqoffscreen.so"
    # This test runs against the unpruned dev venv (e.g. qwindowsvistastyle.dll on Windows),
    # so disable strict allowlist pruning while still enforcing 100% prefix containment and zero GPL loads.
    summary = rc.validate_qt_trace(
        filtered,
        site_packages,
        expected_platform_plugin=expected_plugin,
        strict_allowlist=False,
    )
    assert summary["platform_plugin_verified"] is True
    assert "QtQuick.Controls.Basic" in summary["qml_modules"]


def test_validate_qt_trace_allows_linux_non_qt_os_libs_but_rejects_system_qt() -> None:
    rc = _load_compliance_module()
    prefix = Path("/usr/lib/napos-runtime")
    trace = (
        'qt.core.library: "/usr/lib/napos-runtime/PySide6/Qt/plugins/platforms/libqwayland.so" loaded library\n'
        'qt.core.library: "/usr/lib/napos-runtime/PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so" loaded library\n'
        'qt.core.library: "Xcursor" loaded library\n'
        'qt.core.library: "/usr/lib/libXcursor.so.1" loaded library\n'
        'qt.core.library: "/usr/lib/libdbus-1.so.3" loaded library\n'
        'qt.core.library: "/usr/lib/libcrypto.so.3" loaded library\n'
        'qt.qml.import: addLibraryImport: qml "QtQuick" version "2.15"\n'
        'qt.qml.import: locateLocalQmldir: QtQuick module\'s qmldir found at "/usr/lib/napos-runtime/PySide6/Qt/qml/QtQuick/qmldir"'
    )
    summary = rc.validate_qt_trace(trace, prefix, expected_platform_plugin="libqwayland.so", is_windows=False)
    assert summary["platform_plugin_verified"] is True
    assert "platforms/libqwayland.so" in summary["loaded_plugins"]

    system_qt_trace = trace + '\nqt.core.library: "/usr/lib/libQt6Core.so.6" loaded library'
    with pytest.raises(RuntimeError, match="System Qt fallback detected"):
        rc.validate_qt_trace(system_qt_trace, prefix, expected_platform_plugin="libqwayland.so", is_windows=False)

    system_plugin_trace = trace + '\nqt.core.library: "/usr/lib/qt6/plugins/platforms/libqwayland.so" loaded library'
    with pytest.raises(RuntimeError, match="System Qt fallback detected"):
        rc.validate_qt_trace(system_plugin_trace, prefix, expected_platform_plugin="libqwayland.so", is_windows=False)


def test_gpl_license_declarations_remain_untouched() -> None:
    """Strict boundary for Issue #480: NAPOS remains GPL-3.0-or-later everywhere."""
    assert "GNU GENERAL PUBLIC LICENSE" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["license"] == "GPL-3.0-or-later"
    assert "license=('GPL-3.0-or-later')" in (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    assert "License:        GPL-3.0-or-later" in (ROOT / "packaging" / "fedora" / "not-another-pos.spec").read_text(
        encoding="utf-8"
    )
    assert "License: GPL-3.0-or-later" in (ROOT / "packaging" / "debian" / "copyright").read_text(encoding="utf-8")
