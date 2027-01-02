"""Tests for Issue #480 LGPL-compatible Qt runtime pruning and third-party compliance."""

from __future__ import annotations

import importlib.util
import json
import os
import re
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


def _make_synthetic_elf64(
    needed: list[str],
    *,
    include_dt_null: bool = True,
    trailing_dynamic_bytes: bytes = b"",
    include_dynamic_section: bool = True,
) -> bytes:
    """Build a minimal valid little-endian ELF64 file with optional ``SHT_DYNAMIC`` listing ``needed``."""
    # Layout:
    # 0x000..0x040: ELF64 header (64 bytes)
    # 0x040..0x040+len(dynstr): .dynstr section (section 1)
    # aligned..: .dynamic section (section 2, if include_dynamic_section)
    # aligned..: section header table (2 or 3 entries)
    dynstr = bytearray(b"\x00")
    name_offsets: list[int] = []
    for name in needed:
        name_offsets.append(len(dynstr))
        dynstr.extend(name.encode("utf-8") + b"\x00")

    dynamic = bytearray()
    for off in name_offsets:
        dynamic.extend(struct.pack("<qQ", 1, off))  # DT_NEEDED
    if include_dt_null:
        dynamic.extend(struct.pack("<qQ", 0, 0))  # DT_NULL
    dynamic.extend(trailing_dynamic_bytes)

    dynstr_off = 0x40
    dyn_off = (dynstr_off + len(dynstr) + 7) & ~7
    shoff = (dyn_off + (len(dynamic) if include_dynamic_section else 0) + 7) & ~7
    sh_fmt = "<IIQQQQIIQQ"
    sh_size = struct.calcsize(sh_fmt)  # 64
    shnum = 3 if include_dynamic_section else 2

    buf = bytearray(shoff + shnum * sh_size)
    # e_ident: magic, ELFCLASS64(2), ELFDATA2LSB(1), EV_CURRENT(1)
    buf[0:7] = b"\x7fELF\x02\x01\x01"
    # e_type=ET_DYN(3), e_machine=EM_X86_64(62), e_version=1, e_entry=0, e_phoff=0, e_shoff=shoff
    struct.pack_into("<HHIQQQ", buf, 16, 3, 62, 1, 0, 0, shoff)
    # e_flags=0, e_ehsize=64, e_phentsize=0, e_phnum=0, e_shentsize=64, e_shnum=shnum, e_shstrndx=0
    struct.pack_into("<IHHHHHH", buf, 48, 0, 64, 0, 0, sh_size, shnum, 0)

    buf[dynstr_off : dynstr_off + len(dynstr)] = dynstr
    if include_dynamic_section:
        buf[dyn_off : dyn_off + len(dynamic)] = dynamic

    # Section 0: SHT_NULL (all zeroes)
    # Section 1: SHT_STRTAB (3)
    struct.pack_into(sh_fmt, buf, shoff + sh_size, 0, 3, 0, 0, dynstr_off, len(dynstr), 0, 0, 1, 0)
    if include_dynamic_section:
        # Section 2: SHT_DYNAMIC (6), sh_link=1 (.dynstr)
        struct.pack_into(sh_fmt, buf, shoff + 2 * sh_size, 0, 6, 0, 0, dyn_off, len(dynamic), 1, 0, 8, 16)
    return bytes(buf)


def _make_synthetic_pe64(
    imported_dlls: list[str],
    *,
    import_rva_override: int | None = None,
    import_size_override: int | None = None,
) -> bytes:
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
    import_rva = sec_rva if import_rva_override is None else import_rva_override
    default_import_size = num_descs * 20 if import_rva else 0
    import_size = default_import_size if import_size_override is None else import_size_override
    struct.pack_into("<II", buf, opt_off + 120, import_rva, import_size)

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
        "Qt6Network.dll",
        "Qt6OpenGL.dll",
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
    (pyside / "plugins" / "imageformats" / "qjpeg.dll").write_bytes(_make_synthetic_pe64(["Qt6Gui.dll"]))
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
        ("not_another_pos", "0.0.2", "BUSL-1.1"),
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


@pytest.mark.skipif(sys.platform != "win32", reason="PE real wheel check is Windows-specific")
def test_pe_imports_real_windows_pyside6_binaries() -> None:
    rc = _load_compliance_module()
    pyside_dir = Path(str(PySide6.__file__)).resolve().parent
    qtcore_pyd = next(pyside_dir.glob("QtCore*.pyd"))
    parsed = rc.parse_pe_imports(qtcore_pyd)
    lower = {dep.lower() for dep in parsed}
    assert "qt6core.dll" in lower
    assert any(dep.startswith("pyside6") for dep in lower)
    assert any(dep.startswith("shiboken6") for dep in lower)

    # Verify real Windows wheel binaries parse cleanly with strict directory-extent bounds.
    checked = 0
    for binary in sorted(pyside_dir.glob("*.dll"))[:20]:
        rc.parse_pe_imports(binary)
        checked += 1
    assert checked > 0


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
            ("not_another_pos", "pyside6", "shiboken6", "sqlcipher3", "pyserial", "argon2", "cffi", "pycparser")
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
    for required in (
        "BUSL-1.1",
        "GPL-3.0-or-later",
        "LGPL-3.0-only",
        "LD_LIBRARY_PATH",
        "SBOM.json",
        "THIRD_PARTY_NOTICES.txt",
    ):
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

    # 1. Modified allowed plugin bytes on disk must fail SHA-256 verification.
    allowed_plugin = sp / "PySide6" / "plugins" / "imageformats" / "qjpeg.dll"
    orig_plugin_bytes = allowed_plugin.read_bytes()
    allowed_plugin.write_bytes(_make_synthetic_pe64(["Qt6Gui.dll", "user32.dll"]))
    with pytest.raises(RuntimeError, match="SHA-256 mismatch for plugin"):
        rc.verify_installed_runtime(prefix=prefix)
    allowed_plugin.write_bytes(orig_plugin_bytes)

    # 2. Unexpected non-denylist Qt plugin must fail (both unrecorded and even if added to SBOM.json).
    stray_plugin = sp / "PySide6" / "plugins" / "imageformats" / "qwbmp.dll"
    stray_plugin.write_bytes(_make_synthetic_pe64(["Qt6Gui.dll"]))
    with pytest.raises(RuntimeError, match=r"Qt plugins missing from SBOM\.json"):
        rc.verify_installed_runtime(prefix=prefix)

    sbom_path = prefix / "SBOM.json"
    original_sbom = sbom_path.read_text(encoding="utf-8")
    with_stray = json.loads(original_sbom)
    with_stray["qt_runtime"]["plugins"].append(
        {
            "name": "qwbmp.dll",
            "path": stray_plugin.relative_to(prefix).as_posix(),
            "sha256": rc._sha256_file(stray_plugin),
        }
    )
    sbom_path.write_text(json.dumps(with_stray), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Non-allowlisted Qt plugin present on disk"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")
    stray_plugin.unlink()

    # 3. Unrecorded QML file must fail.
    stray_qml = sp / "PySide6" / "qml" / "QtQuick" / "Extra.qml"
    stray_qml.write_text("import QtQuick\nItem {}\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"QML files missing from SBOM\.json"):
        rc.verify_installed_runtime(prefix=prefix)
    stray_qml.unlink()

    # 4. Tampered binding SHA-256 must fail.
    tampered = json.loads(original_sbom)
    tampered["qt_runtime"]["binding_files"][0]["sha256"] = "f" * 64
    sbom_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch for binding"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 5. Tampered bundled font SHA-256 must fail.
    tampered_font = json.loads(original_sbom)
    tampered_font["bundled_fonts"][0]["sha256"] = "e" * 64
    sbom_path.write_text(json.dumps(tampered_font), encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch for font"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")


def test_elf_and_pe_parsers_fail_closed_and_preserve_empty_tables(tmp_path: Path) -> None:
    rc = _load_compliance_module()

    # Legitimate empty tables return [].
    empty_elf = tmp_path / "empty.so"
    empty_elf.write_bytes(_make_synthetic_elf64([]))
    assert rc.parse_elf_dt_needed(empty_elf) == []

    no_dyn_elf = tmp_path / "no_dyn.so"
    no_dyn_elf.write_bytes(_make_synthetic_elf64([], include_dynamic_section=False))
    assert rc.parse_elf_dt_needed(no_dyn_elf) == []

    populated_elf = tmp_path / "populated.so"
    populated_elf.write_bytes(_make_synthetic_elf64(["libQt6Core.so.6", "libc.so.6"]))
    assert rc.parse_elf_dt_needed(populated_elf) == ["libQt6Core.so.6", "libc.so.6"]

    empty_pe_desc = tmp_path / "empty_desc.dll"
    empty_pe_desc.write_bytes(_make_synthetic_pe64([]))
    assert rc.parse_pe_imports(empty_pe_desc) == []

    empty_pe_zero_rva = tmp_path / "empty_rva.dll"
    empty_pe_zero_rva.write_bytes(_make_synthetic_pe64([], import_rva_override=0))
    assert rc.parse_pe_imports(empty_pe_zero_rva) == []

    # Unreadable/missing files fail closed with BinaryMetadataError.
    missing = tmp_path / "does_not_exist.so"
    with pytest.raises(rc.BinaryMetadataError, match="Unable to read ELF binary"):
        rc.parse_elf_dt_needed(missing)
    with pytest.raises(rc.BinaryMetadataError, match="Unable to read PE binary"):
        rc.parse_pe_imports(missing)

    # Malformed / truncated ELF inputs fail closed.
    bad_elf = tmp_path / "bad.so"
    bad_elf.write_bytes(b"not-an-elf")
    with pytest.raises(rc.BinaryMetadataError, match="Invalid ELF magic"):
        rc.parse_elf_dt_needed(bad_elf)

    truncated_elf = tmp_path / "truncated.so"
    truncated_elf.write_bytes(_make_synthetic_elf64(["libQt6Core.so.6"])[:-16])
    with pytest.raises(rc.BinaryMetadataError, match="Truncated ELF section header table"):
        rc.parse_elf_dt_needed(truncated_elf)

    unterminated_elf = tmp_path / "unterminated.so"
    unterminated_elf.write_bytes(_make_synthetic_elf64(["libQt6Core.so.6"], include_dt_null=False))
    with pytest.raises(rc.BinaryMetadataError, match=r"Unterminated ELF SHT_DYNAMIC section \(missing DT_NULL\)"):
        rc.parse_elf_dt_needed(unterminated_elf)

    partial_elf = tmp_path / "partial_dyn.so"
    partial_elf.write_bytes(
        _make_synthetic_elf64(["libQt6Core.so.6"], include_dt_null=True, trailing_dynamic_bytes=b"\x01\x00\x00\x00")
    )
    with pytest.raises(rc.BinaryMetadataError, match="Malformed ELF SHT_DYNAMIC section size"):
        rc.parse_elf_dt_needed(partial_elf)

    partial_no_null_elf = tmp_path / "partial_no_null.so"
    partial_no_null_elf.write_bytes(
        _make_synthetic_elf64(["libQt6Core.so.6"], include_dt_null=False, trailing_dynamic_bytes=b"\x00" * 8)
    )
    with pytest.raises(rc.BinaryMetadataError, match="Malformed ELF SHT_DYNAMIC section size"):
        rc.parse_elf_dt_needed(partial_no_null_elf)

    # Malformed / truncated PE inputs fail closed.
    bad_pe = tmp_path / "bad.dll"
    bad_pe.write_bytes(b"not-a-pe")
    with pytest.raises(rc.BinaryMetadataError, match="Invalid PE DOS header"):
        rc.parse_pe_imports(bad_pe)

    truncated_pe = tmp_path / "truncated.dll"
    truncated_pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll"])[:0x208])
    with pytest.raises(rc.BinaryMetadataError, match="exceeds mapped section/file bounds"):
        rc.parse_pe_imports(truncated_pe)

    short_dir_pe = tmp_path / "short_dir.dll"
    short_dir_pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll"], import_size_override=12))
    with pytest.raises(rc.BinaryMetadataError, match="Truncated PE import directory size"):
        rc.parse_pe_imports(short_dir_pe)

    # A valid zero terminator exists in the file right after descriptor 0, but outside declared import_size=20.
    term_outside_pe = tmp_path / "term_outside.dll"
    term_outside_pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll"], import_size_override=20))
    with pytest.raises(
        rc.BinaryMetadataError, match="Unterminated PE import descriptor table within declared directory extent"
    ):
        rc.parse_pe_imports(term_outside_pe)

    term_partial_pe = tmp_path / "term_partial.dll"
    term_partial_pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll"], import_size_override=36))
    with pytest.raises(
        rc.BinaryMetadataError, match="Unterminated PE import descriptor table within declared directory extent"
    ):
        rc.parse_pe_imports(term_partial_pe)

    oversized_dir_pe = tmp_path / "oversized_dir.dll"
    oversized_dir_pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll"], import_size_override=0x400))
    with pytest.raises(rc.BinaryMetadataError, match="exceeds mapped section/file bounds"):
        rc.parse_pe_imports(oversized_dir_pe)

    zero_rva_nonzero_size_pe = tmp_path / "zero_rva_nonzero_size.dll"
    zero_rva_nonzero_size_pe.write_bytes(_make_synthetic_pe64([], import_rva_override=0, import_size_override=20))
    with pytest.raises(rc.BinaryMetadataError, match="zero RVA with non-zero size"):
        rc.parse_pe_imports(zero_rva_nonzero_size_pe)

    unmapped_pe = tmp_path / "unmapped.dll"
    unmapped_pe.write_bytes(_make_synthetic_pe64(["Qt6Core.dll"], import_rva_override=0x9000))
    with pytest.raises(rc.BinaryMetadataError, match="Unmapped PE import directory RVA"):
        rc.parse_pe_imports(unmapped_pe)


def test_closure_collectors_fail_closed_on_corrupt_unreadable_and_unresolved_qt_deps(tmp_path: Path) -> None:
    rc = _load_compliance_module()

    # 1. Windows: truncated required plugin (qjpeg.dll) fails prepare_runtime.
    prefix_trunc, sp_trunc, py_root_trunc = _create_synthetic_windows_prefix(tmp_path / "win-trunc")
    (sp_trunc / "PySide6" / "plugins" / "imageformats" / "qjpeg.dll").write_bytes(
        _make_synthetic_pe64(["Qt6Gui.dll"])[:0x120]
    )
    with pytest.raises(rc.BinaryMetadataError, match="Truncated PE"):
        rc.prepare_runtime(
            platform_name="windows", prefix=prefix_trunc, site_packages=sp_trunc, python_root=py_root_trunc
        )

    # 1b. Windows: required plugin whose import terminator sits outside declared directory extent fails prepare_runtime.
    prefix_ext, sp_ext, py_root_ext = _create_synthetic_windows_prefix(tmp_path / "win-term-outside")
    (sp_ext / "PySide6" / "plugins" / "imageformats" / "qjpeg.dll").write_bytes(
        _make_synthetic_pe64(["Qt6Gui.dll"], import_size_override=20)
    )
    with pytest.raises(
        rc.BinaryMetadataError, match="Unterminated PE import descriptor table within declared directory extent"
    ):
        rc.prepare_runtime(platform_name="windows", prefix=prefix_ext, site_packages=sp_ext, python_root=py_root_ext)

    # 2. Windows: unreadable required binding (QtQuick.pyd, not just QtCore) fails closure.
    unreadable_pyd = tmp_path / "missing-binding" / "QtQuick.pyd"
    with pytest.raises(rc.BinaryMetadataError, match="Unable to read PE binary"):
        rc._collect_windows_dll_closure([unreadable_pyd], [sp_trunc / "PySide6", sp_trunc / "shiboken6"])

    # 3. Windows: unresolved bundled Qt DLL dependency on a required plugin fails closed.
    prefix_unres, sp_unres, py_root_unres = _create_synthetic_windows_prefix(tmp_path / "win-unres")
    (sp_unres / "PySide6" / "plugins" / "imageformats" / "qjpeg.dll").write_bytes(
        _make_synthetic_pe64(["Qt6Gui.dll", "Qt6MissingHelper.dll"])
    )
    with pytest.raises(
        RuntimeError, match=r"Unresolved bundled Qt/PySide6/Shiboken6 PE dependencies.*Qt6MissingHelper\.dll"
    ):
        rc.prepare_runtime(
            platform_name="windows", prefix=prefix_unres, site_packages=sp_unres, python_root=py_root_unres
        )

    # 4. Linux ELF closure: legitimate empty-table library succeeds, while truncated plugin,
    #    missing DT_NULL terminator, partial SHT_DYNAMIC metadata, unreadable binding, and
    #    unresolved bundled Qt dependency all fail closed.
    elf_dir = tmp_path / "elf-closure"
    lib_dir = elf_dir / "lib"
    lib_dir.mkdir(parents=True)
    (lib_dir / "libQt6Core.so.6").write_bytes(_make_synthetic_elf64([]))
    (lib_dir / "libQt6Gui.so.6").write_bytes(_make_synthetic_elf64(["libQt6Core.so.6", "libc.so.6"]))

    ok_plugin = elf_dir / "libqjpeg.so"
    ok_plugin.write_bytes(_make_synthetic_elf64(["libQt6Gui.so.6"]))
    kept_names, _kept_paths = rc._collect_linux_lib_closure([ok_plugin], [lib_dir])
    assert kept_names == {"libQt6Core.so.6", "libQt6Gui.so.6"}

    trunc_plugin = elf_dir / "libqsvg.so"
    trunc_plugin.write_bytes(_make_synthetic_elf64(["libQt6Gui.so.6"])[:-16])
    with pytest.raises(rc.BinaryMetadataError, match="Truncated ELF"):
        rc._collect_linux_lib_closure([trunc_plugin], [lib_dir])

    missing_null_plugin = elf_dir / "libqjpeg_no_null.so"
    missing_null_plugin.write_bytes(_make_synthetic_elf64(["libQt6Gui.so.6"], include_dt_null=False))
    with pytest.raises(rc.BinaryMetadataError, match=r"Unterminated ELF SHT_DYNAMIC section \(missing DT_NULL\)"):
        rc._collect_linux_lib_closure([missing_null_plugin], [lib_dir])

    partial_meta_plugin = elf_dir / "libqjpeg_partial.so"
    partial_meta_plugin.write_bytes(
        _make_synthetic_elf64(["libQt6Gui.so.6"], include_dt_null=False, trailing_dynamic_bytes=b"\x01\x00\x00\x00")
    )
    with pytest.raises(rc.BinaryMetadataError, match="Malformed ELF SHT_DYNAMIC section size"):
        rc._collect_linux_lib_closure([partial_meta_plugin], [lib_dir])

    unreadable_binding = elf_dir / "QtQuick.abi3.so"
    with pytest.raises(rc.BinaryMetadataError, match="Unable to read ELF binary"):
        rc._collect_linux_lib_closure([unreadable_binding], [lib_dir])

    unresolved_binding = elf_dir / "QtQml.abi3.so"
    unresolved_binding.write_bytes(_make_synthetic_elf64(["libQt6Core.so.6", "libQt6MissingQml.so.6"]))
    with pytest.raises(
        RuntimeError,
        match=r"Unresolved bundled Qt/PySide6/Shiboken6 ELF dependencies.*libQt6MissingQml\.so\.6",
    ):
        rc._collect_linux_lib_closure([unresolved_binding], [lib_dir])


def test_verify_enforces_exact_python_package_metadata_and_rejects_stale_or_mismatched_sbom(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path)
    rc.prepare_runtime(platform_name="windows", prefix=prefix, site_packages=sp, python_root=py_root)

    sbom_path = prefix / "SBOM.json"
    original_sbom = sbom_path.read_text(encoding="utf-8")

    # 1. Wrong package version must fail.
    bad_ver = json.loads(original_sbom)
    for pkg in bad_ver["python_packages"]:
        if pkg["normalized_name"] == "pyside6-essentials":
            pkg["version"] = "6.11.0"
    sbom_path.write_text(json.dumps(bad_ver), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"metadata mismatch for pyside6-essentials \(version\)"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 2. Wrong effective license must fail.
    bad_lic = json.loads(original_sbom)
    for pkg in bad_lic["python_packages"]:
        if pkg["normalized_name"] == "pyside6-essentials":
            pkg["license"] = "MIT"
    sbom_path.write_text(json.dumps(bad_lic), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"metadata mismatch for pyside6-essentials \(license\)"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 3. Wrong source_url must fail.
    bad_src = json.loads(original_sbom)
    for pkg in bad_src["python_packages"]:
        if pkg["normalized_name"] == "shiboken6":
            pkg["source_url"] = "https://example.invalid/wrong"
    sbom_path.write_text(json.dumps(bad_src), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"metadata mismatch for shiboken6 \(source_url\)"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 4. Stale/extra Python package entry in SBOM.json must fail.
    extra_pkg = json.loads(original_sbom)
    extra_pkg["python_packages"].append(
        {
            "name": "stale-pkg",
            "normalized_name": "stale-pkg",
            "version": "1.0.0",
            "license": "MIT",
            "wheel_license_metadata": "MIT",
            "source_url": "https://example.invalid/stale",
        }
    )
    sbom_path.write_text(json.dumps(extra_pkg), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"Stale/extra Python packages in SBOM\.json.*stale-pkg"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_text(original_sbom, encoding="utf-8")

    # 5. Missing installed Python package in SBOM.json must fail.
    missing_pkg = json.loads(original_sbom)
    missing_pkg["python_packages"] = [
        pkg for pkg in missing_pkg["python_packages"] if pkg["normalized_name"] != "shiboken6"
    ]
    sbom_path.write_text(json.dumps(missing_pkg), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"Installed Python packages missing from SBOM\.json.*shiboken6"):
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


def test_check_screens_closes_controller_and_drains_deferred_deletes_before_app_teardown(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    env = rc.build_clean_qt_env(
        dict(os.environ),
        backend="offscreen",
        cache_mode="cold",
        cache_dir=tmp_path / "cold-cache",
        enable_trace=False,
    )
    probe_code = (
        "import gc, importlib.util, json\n"
        "from PySide6 import QtWidgets\n"
        "from PySide6.QtCore import QCoreApplication, QEvent\n"
        "from napos.ui.controller import Controller\n"
        "events = []\n"
        "closed_states = []\n"
        "app_alive_during_teardown = []\n"
        "orig_close = Controller.close\n"
        "def tracked_close(self):\n"
        "    app_alive_during_teardown.append(QCoreApplication.instance() is not None)\n"
        "    events.append('controller.close')\n"
        "    orig_close(self)\n"
        "    closed_states.append(bool(self._closed))\n"
        "Controller.close = tracked_close\n"
        "orig_send = QCoreApplication.sendPostedEvents\n"
        "def tracked_send(receiver=None, event_type=0):\n"
        "    if int(event_type) == int(QEvent.Type.DeferredDelete):\n"
        "        app_alive_during_teardown.append(QCoreApplication.instance() is not None)\n"
        "        events.append('deferred_delete_drain')\n"
        "    return orig_send(receiver, event_type)\n"
        "QCoreApplication.sendPostedEvents = staticmethod(tracked_send)\n"
        "orig_gc_collect = gc.collect\n"
        "def tracked_gc_collect(*args, **kwargs):\n"
        "    app_alive_during_teardown.append(QCoreApplication.instance() is not None)\n"
        "    events.append('gc.collect')\n"
        "    return orig_gc_collect(*args, **kwargs)\n"
        "gc.collect = tracked_gc_collect\n"
        "OrigQApp = QtWidgets.QApplication\n"
        "class TrackedQApplication(OrigQApp):\n"
        "    def processEvents(self, *args, **kwargs):\n"
        "        if 'gc.collect' in events:\n"
        "            app_alive_during_teardown.append(QCoreApplication.instance() is not None)\n"
        "            events.append('final.processEvents')\n"
        "        return super().processEvents(*args, **kwargs)\n"
        "QtWidgets.QApplication = TrackedQApplication\n"
        f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.check_screens(exercise_workflows=True)\n"
        "events.append('check_screens.returned')\n"
        "print('TEARDOWN_JSON:' + json.dumps({\n"
        "    'events': events,\n"
        "    'closed_states': closed_states,\n"
        "    'app_alive_during_teardown': app_alive_during_teardown,\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, combined
    marker_lines = [line for line in (proc.stdout or "").splitlines() if line.startswith("TEARDOWN_JSON:")]
    assert len(marker_lines) == 1, combined
    payload = json.loads(marker_lines[0].removeprefix("TEARDOWN_JSON:"))
    events: list[str] = payload["events"]
    assert payload["closed_states"] == [True], payload
    assert payload["app_alive_during_teardown"] and all(payload["app_alive_during_teardown"]), payload
    assert "controller.close" in events, events
    assert "gc.collect" in events, events
    assert "final.processEvents" in events, events
    assert events[-1] == "check_screens.returned", events

    close_idx = events.index("controller.close")
    gc_idx = events.index("gc.collect")
    final_pe_idx = events.index("final.processEvents")
    drain_indices = [idx for idx, name in enumerate(events) if name == "deferred_delete_drain"]

    # Ad-hoc QQmlComponent probes (NameScreen.qml, Keypad.qml) and view/customer teardown drain before controller.close().
    assert len([idx for idx in drain_indices if idx < close_idx]) >= 3, events
    # Post-close DeferredDelete drain happens after controller.close() and before gc.collect() / final processEvents().
    assert any(close_idx < idx < gc_idx for idx in drain_indices), events
    assert close_idx < gc_idx < final_pe_idx < len(events) - 1, events


def test_wait_for_qt_condition_converges_and_times_out() -> None:
    rc = _load_compliance_module()

    class _FakeApp:
        def __init__(self) -> None:
            self.calls = 0

        def processEvents(self, *_args: object) -> None:
            self.calls += 1

    fake_app = _FakeApp()
    assert rc._wait_for_qt_condition(fake_app, lambda: True, timeout_s=0.1) is True
    assert fake_app.calls == 0

    assert (
        rc._wait_for_qt_condition(fake_app, lambda: fake_app.calls >= 3, timeout_s=0.5, poll_interval_s=0.001) is True
    )
    assert fake_app.calls == 3

    slow_app = _FakeApp()
    assert rc._wait_for_qt_condition(slow_app, lambda: False, timeout_s=0.03, poll_interval_s=0.005) is False
    assert slow_app.calls >= 1


def test_workflow_probe_waits_for_delayed_async_receipt_print(tmp_path: Path) -> None:
    """Issue #506 regression: delayed background receipt worker must synchronize deterministically."""
    rc = _load_compliance_module()
    env = rc.build_clean_qt_env(
        dict(os.environ),
        backend="offscreen",
        cache_mode="normal",
        cache_dir=tmp_path / "normal-cache",
        enable_trace=False,
    )
    probe_code = "\n".join(
        [
            "import importlib.util, time",
            "from napos.devices import ReceiptPrinterSimulator",
            "orig = ReceiptPrinterSimulator.print_receipt",
            "def delayed(self, lines, *, reprint=False, barcode='', logo=b''):",
            "    time.sleep(0.08)",
            "    return orig(self, lines, reprint=reprint, barcode=barcode, logo=logo)",
            "ReceiptPrinterSimulator.print_receipt = delayed",
            f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r})",
            "mod = importlib.util.module_from_spec(spec)",
            "spec.loader.exec_module(mod)",
            "mod.check_screens(exercise_workflows=True)",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, combined
    assert (
        "ok: full startup, customer display, catalog/cart/tender/receipt, scale, and on-screen keyboard verified"
        in combined
    )


def test_workflow_probe_waits_for_withheld_async_receipt_barrier(tmp_path: Path) -> None:
    """Issue #506 regression: deterministic barrier withholds print worker past the first Qt pump."""
    rc = _load_compliance_module()
    env = rc.build_clean_qt_env(
        dict(os.environ),
        backend="offscreen",
        cache_mode="normal",
        cache_dir=tmp_path / "barrier-cache",
        enable_trace=False,
    )
    probe_code = "\n".join(
        [
            "import importlib.util, threading",
            "from PySide6.QtWidgets import QApplication",
            "from napos.devices import ReceiptPrinterSimulator",
            "from napos.ui.controller import Controller",
            "accepted = threading.Event()",
            "worker_entered = threading.Event()",
            "release_worker = threading.Event()",
            "post_accept_pumps = 0",
            "orig_accept = Controller.acceptCash",
            "def wrapped_accept(self):",
            "    result = orig_accept(self)",
            "    accepted.set()",
            "    return result",
            "Controller.acceptCash = wrapped_accept",
            "orig_print = ReceiptPrinterSimulator.print_receipt",
            "def gated_print(self, lines, *, reprint=False, barcode='', logo=b''):",
            "    worker_entered.set()",
            "    if not release_worker.wait(timeout=5.0):",
            "        raise RuntimeError('test barrier was never released')",
            "    return orig_print(self, lines, reprint=reprint, barcode=barcode, logo=logo)",
            "ReceiptPrinterSimulator.print_receipt = gated_print",
            "orig_process_events = QApplication.processEvents",
            "def wrapped_process_events(*args, **kwargs):",
            "    global post_accept_pumps",
            "    if args and isinstance(args[0], QApplication):",
            "        args = args[1:]",
            "    result = orig_process_events(*args, **kwargs)",
            "    if accepted.is_set() and not release_worker.is_set():",
            "        post_accept_pumps += 1",
            "        if post_accept_pumps == 1:",
            "            assert worker_entered.wait(timeout=5.0), 'print worker never started'",
            "        elif post_accept_pumps >= 2:",
            "            release_worker.set()",
            "    return result",
            "QApplication.processEvents = wrapped_process_events",
            f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r})",
            "mod = importlib.util.module_from_spec(spec)",
            "spec.loader.exec_module(mod)",
            "mod.check_screens(exercise_workflows=True)",
            "assert worker_entered.is_set() and release_worker.is_set() and post_accept_pumps >= 2",
            "print(f'barrier-ok pumps={post_accept_pumps}')",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, combined
    assert "barrier-ok pumps=2" in combined
    assert (
        "ok: full startup, customer display, catalog/cart/tender/receipt, scale, and on-screen keyboard verified"
        in combined
    )


def test_workflow_probe_fails_closed_when_receipt_not_emitted_or_printer_errors(tmp_path: Path) -> None:
    """Issue #506 regression: receipt gate must fail closed on missing output, printer errors, or hung worker."""
    rc = _load_compliance_module()
    env = rc.build_clean_qt_env(
        dict(os.environ),
        backend="offscreen",
        cache_mode="normal",
        cache_dir=tmp_path / "fail-closed-cache",
        enable_trace=False,
    )

    silent_drop_code = "\n".join(
        [
            "import importlib.util",
            "from napos.devices import ReceiptPrinterSimulator",
            "ReceiptPrinterSimulator.print_receipt = lambda self, lines, **kwargs: None",
            f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r})",
            "mod = importlib.util.module_from_spec(spec)",
            "spec.loader.exec_module(mod)",
            "mod.check_screens(exercise_workflows=True)",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", silent_drop_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode != 0
    assert "Cash tender workflow did not produce a simulated receipt" in combined

    printer_error_code = "\n".join(
        [
            "import importlib.util",
            "from napos.devices import DeviceError, ReceiptPrinterSimulator",
            "def broken(self, lines, **kwargs):",
            "    raise DeviceError('Simulated unplug', code='printer_unplugged')",
            "ReceiptPrinterSimulator.print_receipt = broken",
            f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r})",
            "mod = importlib.util.module_from_spec(spec)",
            "spec.loader.exec_module(mod)",
            "mod.check_screens(exercise_workflows=True)",
        ]
    )
    proc_err = subprocess.run(
        [sys.executable, "-c", printer_error_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    combined_err = (proc_err.stdout or "") + "\n" + (proc_err.stderr or "")
    assert proc_err.returncode != 0
    assert "Cash tender receipt reported printer alert" in combined_err

    never_completes_code = "\n".join(
        [
            "import importlib.util, threading",
            "from napos.devices import ReceiptPrinterSimulator",
            "never = threading.Event()",
            "def hung(self, lines, **kwargs):",
            "    never.wait(timeout=5.0)",
            "ReceiptPrinterSimulator.print_receipt = hung",
            f"spec = importlib.util.spec_from_file_location('ci', {str(ROOT / 'packaging' / 'ci' / 'check_installed.py')!r})",
            "mod = importlib.util.module_from_spec(spec)",
            "spec.loader.exec_module(mod)",
            "orig_wait = mod._wait_for_qt_condition",
            "def bounded_wait(app, predicate, *, timeout_s=5.0, poll_interval_s=0.01):",
            "    return orig_wait(app, predicate, timeout_s=min(timeout_s, 0.2), poll_interval_s=poll_interval_s)",
            "mod._wait_for_qt_condition = bounded_wait",
            "mod.check_screens(exercise_workflows=True)",
        ]
    )
    proc_hang = subprocess.run(
        [sys.executable, "-c", never_completes_code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    combined_hang = (proc_hang.stdout or "") + "\n" + (proc_hang.stderr or "")
    assert proc_hang.returncode != 0
    assert "Cash tender receipt print job did not finish within 5.0s" in combined_hang
    assert "printed=0, printing=True" in combined_hang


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


def _load_retirement_module() -> ModuleType:
    path = ROOT / "packaging" / "ci" / "retire_legacy_binaries.py"
    spec = importlib.util.spec_from_file_location("napos_retire_legacy_binaries_test", str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_busl_license_declarations_and_release_gate_consistency(tmp_path: Path) -> None:
    """Verify Issue #479 BUSL-1.1 / 0.0.2 metadata consistency across root, lockfile, and all 4 targets."""
    rc = _load_compliance_module()
    summary = rc.verify_repository_license_consistency(ROOT)
    assert summary["version"] == "0.0.2"
    assert summary["license"] == "BUSL-1.1"
    assert summary["change_license"] == "GPL-3.0-or-later"
    assert summary["licensor"] == "Matt Millar, carrying on business as Matt Millar Technology Solutions"

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "0.0.2"
    assert pyproject["project"]["license"] == "BUSL-1.1"
    assert "license=('BUSL-1.1')" in (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    assert "License:        BUSL-1.1" in (ROOT / "packaging" / "fedora" / "not-another-pos.spec").read_text(
        encoding="utf-8"
    )
    assert "License: BUSL-1.1" in (ROOT / "packaging" / "debian" / "copyright").read_text(encoding="utf-8")
    assert (ROOT / "CHANGE_DATES.md").is_file()

    # CI workflow must enforce verify-release-gate in test and all four package-* jobs.
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert ci_text.count("check_installed.py verify-release-gate") >= 5

    # Build a minimal temporary repo copy to test fail-closed negative cases.
    fake_repo = tmp_path / "repo"
    for rel in (
        "LICENSE",
        "CHANGE_DATES.md",
        "README.md",
        "pyproject.toml",
        "uv.lock",
        "packaging/arch/PKGBUILD",
        "packaging/fedora/not-another-pos.spec",
        "packaging/debian/changelog",
        "packaging/debian/copyright",
        "packaging/THIRD_PARTY_COMPLIANCE.md",
    ):
        src = ROOT / rel
        dst = fake_repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    assert rc.verify_repository_license_consistency(fake_repo)["version"] == "0.0.2"

    # 1. Legacy 0.0.1 / GPL-3.0-or-later metadata must be blocked by the release gate.
    orig_pyproject = (fake_repo / "pyproject.toml").read_text(encoding="utf-8")
    (fake_repo / "pyproject.toml").write_text(
        orig_pyproject.replace('version = "0.0.2"', 'version = "0.0.1"'), encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match=r"Refusing to package legacy version '0\.0\.1'"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "pyproject.toml").write_text(
        orig_pyproject.replace('license = "BUSL-1.1"', 'license = "GPL-3.0-or-later"'), encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match=r"pyproject\.toml project\.license must be 'BUSL-1\.1'"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "pyproject.toml").write_text(orig_pyproject, encoding="utf-8")

    # 2. TBD Change Date in LICENSE or CHANGE_DATES.md must fail closed.
    orig_license = (fake_repo / "LICENSE").read_text(encoding="utf-8")
    orig_change_dates = (fake_repo / "CHANGE_DATES.md").read_text(encoding="utf-8")
    assert "TBD" not in orig_license
    assert "| `0.0.2` | `BUSL-1.1` | `2027-01-02` | `2031-01-01` | `GPL-3.0-or-later` |" in orig_change_dates
    (fake_repo / "LICENSE").write_text(
        orig_license.replace(rc.APPLICATION_CHANGE_DATE, "TBD"),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match=r"never TBD"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "LICENSE").write_text(orig_license, encoding="utf-8")

    (fake_repo / "CHANGE_DATES.md").write_text(
        orig_change_dates.replace(rc.APPLICATION_CHANGE_DATE, "TBD"),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match=r"never TBD"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "CHANGE_DATES.md").write_text(orig_change_dates, encoding="utf-8")

    # 3. Mutated BUSL-1.1 canonical body (e.g. altering conversion sentence or omitting Covenants) must fail closed.
    mutated_conversion = orig_license.replace(
        "and the rights granted in the paragraph\nabove terminate.",
        "and the limitations in the paragraph\nabove continue forever.",
    )
    assert mutated_conversion != orig_license
    assert any(
        "does not match canonical unmodified SPDX/MariaDB BUSL-1.1" in e
        for e in rc.validate_busl_license_text(mutated_conversion)
    )
    (fake_repo / "LICENSE").write_text(mutated_conversion, encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"does not match canonical unmodified SPDX/MariaDB BUSL-1\.1"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "LICENSE").write_text(orig_license, encoding="utf-8")

    # 4. Change Date more than 4 years after first distribution date (or inconsistent with expected date) must fail closed.
    (fake_repo / "LICENSE").write_text(
        orig_license.replace(rc.APPLICATION_CHANGE_DATE, "2031-05-01"),
        encoding="utf-8",
    )
    (fake_repo / "CHANGE_DATES.md").write_text(
        orig_change_dates.replace(rc.APPLICATION_CHANGE_DATE, "2031-05-01"),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match=r"exceeds the 4-year BUSL-1\.1 ceiling"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "LICENSE").write_text(orig_license, encoding="utf-8")
    (fake_repo / "CHANGE_DATES.md").write_text(orig_change_dates, encoding="utf-8")

    # 5. Duplicate/extra Parameters lines and mutated Additional Use Grant must fail closed.
    dup_change_date = orig_license.replace(
        f"Change Date:          {rc.APPLICATION_CHANGE_DATE}\n",
        f"Change Date:          {rc.APPLICATION_CHANGE_DATE}\nChange Date:          2099-01-01\n",
    )
    assert any("duplicate 'Change Date'" in e for e in rc.validate_busl_license_text(dup_change_date))

    extra_param_line = orig_license.replace(
        "Change License:",
        "Extra Clause:         Unlimited hidden override\nChange License:",
    )
    assert any("unknown/extra parameter 'Extra Clause'" in e for e in rc.validate_busl_license_text(extra_param_line))

    stray_param_line = orig_license.replace(
        "Change License:",
        "Unstructured stray text in Parameters\nChange License:",
    )
    assert any("unexpected/malformed line" in e for e in rc.validate_busl_license_text(stray_param_line))

    mutated_grant = orig_license.replace(
        "customer data lockout.",
        "customer data lockout. Additional unauthorized restriction.",
    )
    assert any(
        "Additional Use Grant does not match the approved canonical grant text" in e
        for e in rc.validate_busl_license_text(mutated_grant)
    )

    # 6. Forbidden legal-overclaim language in docs/license must fail closed.
    orig_readme = (fake_repo / "README.md").read_text(encoding="utf-8")
    (fake_repo / "README.md").write_text(
        orig_readme + "\nThis license is attorney-approved.\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match=r"prohibited legal-clearance phrase"):
        rc.verify_repository_license_consistency(fake_repo)
    (fake_repo / "README.md").write_text(orig_readme, encoding="utf-8")


def test_canonical_bundled_license_files_match_immutable_digests() -> None:
    rc = _load_compliance_module()
    licenses_dir = ROOT / "packaging" / "licenses"
    assert licenses_dir.is_dir()

    # All five canonical third-party license texts (including GPL-3.0-only.txt and LGPL-3.0-only.txt)
    # must remain byte-for-byte identical to their immutable SHA-256 digests.
    for filename, spec in rc.REQUIRED_BUNDLED_LICENSES.items():
        path = licenses_dir / filename
        assert path.is_file(), f"Missing canonical license file {path}"
        normalized = path.read_bytes().replace(b"\r\n", b"\n")
        assert len(normalized) == spec["size_bytes"]
        assert rc.hashlib.sha256(normalized).hexdigest() == spec["sha256"]


def test_verify_enforces_canonical_license_texts_notices_and_corresponding_source(tmp_path: Path) -> None:
    rc = _load_compliance_module()
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path)
    sbom = rc.prepare_runtime(platform_name="windows", prefix=prefix, site_packages=sp, python_root=py_root)

    # Positive verification: all canonical license files, embedded full texts, and corresponding-source offer pass.
    result = rc.verify_installed_runtime(prefix=prefix)
    assert result["license_files_verified"] == len(rc.REQUIRED_BUNDLED_LICENSES)
    corr = sbom["corresponding_source"]
    assert corr["upstream_links_alone_sufficient"] is False
    assert corr["written_offer_validity_years"] >= 3
    assert corr["distributor_release_tag"] == "third-party-source-qt-6.12.1"
    assert (
        corr["distributor_release_url"]
        == "https://github.com/mattmillartech/not-another-pos/releases/tag/third-party-source-qt-6.12.1"
    )
    assert corr["retention_guard"]["retain_when_retiring_installers"] is True
    assert corr["retention_guard"]["protected_release_tag"] == "third-party-source-qt-6.12.1"
    assert corr["retention_guard"]["minimum_retention_years"] >= 3
    archives_by_name = {a["archive_filename"]: a for a in corr["archives"]}
    assert archives_by_name["qt-everywhere-src-6.12.1.tar.xz"]["size_bytes"] == 444372928
    assert (
        archives_by_name["qt-everywhere-src-6.12.1.tar.xz"]["sha256"]
        == "cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f"
    )
    assert (
        archives_by_name["qt-everywhere-src-6.12.1.tar.xz"]["distributor_download_url"]
        == "https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/qt-everywhere-src-6.12.1.tar.xz"
    )
    assert archives_by_name["pyside-setup-everywhere-src-6.12.1.tar.xz"]["size_bytes"] == 18260624
    assert (
        archives_by_name["pyside-setup-everywhere-src-6.12.1.tar.xz"]["sha256"]
        == "0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300"
    )
    assert (
        archives_by_name["pyside-setup-everywhere-src-6.12.1.tar.xz"]["distributor_download_url"]
        == "https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/pyside-setup-everywhere-src-6.12.1.tar.xz"
    )

    sbom_path = prefix / "SBOM.json"
    notices_path = prefix / "THIRD_PARTY_NOTICES.txt"
    lgpl_path = prefix / "licenses" / "LGPL-3.0-only.txt"
    gpl_path = prefix / "licenses" / "GPL-3.0-only.txt"
    original_sbom = sbom_path.read_bytes()
    original_notices = notices_path.read_bytes()
    original_lgpl = lgpl_path.read_bytes()
    original_gpl = gpl_path.read_bytes()

    # 1. Absent LGPL-3.0-only.txt must fail closed.
    lgpl_path.unlink()
    with pytest.raises(RuntimeError, match=r"Missing required unmodified license text file.*LGPL-3\.0-only\.txt"):
        rc.verify_installed_runtime(prefix=prefix)
    lgpl_path.write_bytes(original_lgpl)

    # 2. Absent GPL-3.0-only.txt must fail closed.
    gpl_path.unlink()
    with pytest.raises(RuntimeError, match=r"Missing required unmodified license text file.*GPL-3\.0-only\.txt"):
        rc.verify_installed_runtime(prefix=prefix)
    gpl_path.write_bytes(original_gpl)

    # 3. Truncated LGPL-3.0-only.txt must fail closed EVEN IF SBOM.json is forged to match the truncated file.
    truncated_lgpl = original_lgpl[:400]
    lgpl_path.write_bytes(truncated_lgpl)
    forged_sbom = json.loads(original_sbom.decode("utf-8"))
    for entry in forged_sbom["license_files"]:
        if entry["filename"] == "LGPL-3.0-only.txt":
            entry["sha256"] = rc._sha256_file(lgpl_path)
            entry["size_bytes"] = len(truncated_lgpl)
    sbom_path.write_text(json.dumps(forged_sbom), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"LGPL-3\.0-only\.txt does not match canonical unmodified text"):
        rc.verify_installed_runtime(prefix=prefix)
    lgpl_path.write_bytes(original_lgpl)
    sbom_path.write_bytes(original_sbom)

    # 4. Truncated THIRD_PARTY_NOTICES.txt (missing full LGPLv3 text) must fail even with forged notices_file hash.
    truncated_notices = b"LGPL-3.0-only PySide6 SQLCipher RELINKING\n"
    notices_path.write_bytes(truncated_notices)
    forged_notices_sbom = json.loads(original_sbom.decode("utf-8"))
    forged_notices_sbom["notices_file"] = {
        "path": "THIRD_PARTY_NOTICES.txt",
        "sha256": rc._sha256_file(notices_path),
        "size_bytes": len(truncated_notices),
    }
    sbom_path.write_text(json.dumps(forged_notices_sbom), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"does not embed the exact unmodified full text of LGPL-3\.0-only\.txt"):
        rc.verify_installed_runtime(prefix=prefix)
    notices_path.write_bytes(original_notices)
    sbom_path.write_bytes(original_sbom)

    # 5. Tampered THIRD_PARTY_NOTICES.txt without updating SBOM.json must fail identity check.
    notices_path.write_bytes(original_notices + b"\n# tampered\n")
    with pytest.raises(RuntimeError, match=r"THIRD_PARTY_NOTICES\.txt does not match SBOM\.json notices_file"):
        rc.verify_installed_runtime(prefix=prefix)
    notices_path.write_bytes(original_notices)

    # 6. Missing or invalid corresponding_source metadata in SBOM.json must fail closed.
    bad_corr = json.loads(original_sbom.decode("utf-8"))
    bad_corr["corresponding_source"]["upstream_links_alone_sufficient"] = True
    sbom_path.write_text(json.dumps(bad_corr), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"upstream_links_alone_sufficient must be False"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_bytes(original_sbom)

    missing_archive = json.loads(original_sbom.decode("utf-8"))
    missing_archive["corresponding_source"]["archives"] = []
    sbom_path.write_text(json.dumps(missing_archive), encoding="utf-8")
    with pytest.raises(
        RuntimeError, match=r"corresponding_source\.archives missing qt-everywhere-src-6\.12\.1\.tar\.xz"
    ):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_bytes(original_sbom)

    # 7. Wrong distributor archive download URL or SHA-256 must fail closed.
    bad_url = json.loads(original_sbom.decode("utf-8"))
    bad_url["corresponding_source"]["archives"][0]["distributor_download_url"] = "https://example.invalid/qt.tar.xz"
    sbom_path.write_text(json.dumps(bad_url), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"distributor_download_url mismatch"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_bytes(original_sbom)

    bad_sha = json.loads(original_sbom.decode("utf-8"))
    bad_sha["corresponding_source"]["archives"][1]["sha256"] = "0" * 64
    sbom_path.write_text(json.dumps(bad_sha), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"pyside-setup-everywhere-src-6\.12\.1\.tar\.xz\]\.sha256 mismatch"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_bytes(original_sbom)

    # 8. Disabled or missing retention_guard must fail closed.
    bad_retention = json.loads(original_sbom.decode("utf-8"))
    bad_retention["corresponding_source"]["retention_guard"]["retain_when_retiring_installers"] = False
    sbom_path.write_text(json.dumps(bad_retention), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"retain_when_retiring_installers must be True"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_bytes(original_sbom)

    bad_checksums = json.loads(original_sbom.decode("utf-8"))
    bad_checksums["corresponding_source"]["distributor_checksums_manifest"]["sha256"] = "f" * 64
    sbom_path.write_text(json.dumps(bad_checksums), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"distributor_checksums_manifest does not match"):
        rc.verify_installed_runtime(prefix=prefix)
    sbom_path.write_bytes(original_sbom)

    # 9. Missing or tampered installed application BUSL-1.1 LICENSE must fail closed.
    app_license_path = prefix / "LICENSE"
    original_app_license = app_license_path.read_bytes()
    app_license_path.unlink()
    with pytest.raises(RuntimeError, match=r"Missing or empty installed BUSL-1\.1 LICENSE"):
        rc.verify_installed_runtime(prefix=prefix)
    app_license_path.write_text("GNU GENERAL PUBLIC LICENSE\nVersion 3\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"canonical 'Parameters' and 'Terms' sections"):
        rc.verify_installed_runtime(prefix=prefix)
    app_license_path.write_bytes(original_app_license)


def test_installed_app_metadata_and_forged_sbom_rejected(tmp_path: Path) -> None:
    """Adversarial checks: wrong/missing/duplicate app wheel metadata and rehashed mutated LICENSE must fail closed."""
    rc = _load_compliance_module()

    # 1. prepare_runtime must reject a staged runtime whose not-another-pos wheel declares GPL-3.0-or-later.
    prefix_bad_prep, sp_bad_prep, py_root_bad_prep = _create_synthetic_windows_prefix(tmp_path / "bad-prep")
    app_meta = sp_bad_prep / "not_another_pos-0.0.2.dist-info" / "METADATA"
    app_meta.write_text(
        app_meta.read_text(encoding="utf-8").replace(
            "License-Expression: BUSL-1.1", "License-Expression: GPL-3.0-or-later"
        ),
        encoding="utf-8",
    )
    with pytest.raises(
        RuntimeError, match=r"wheel license metadata mismatch: expected 'BUSL-1\.1', got 'GPL-3\.0-or-later'"
    ):
        rc.prepare_runtime(
            platform_name="windows",
            prefix=prefix_bad_prep,
            site_packages=sp_bad_prep,
            python_root=py_root_bad_prep,
        )

    # Prepare a valid baseline runtime for verify_installed_runtime adversarial tests.
    prefix, sp, py_root = _create_synthetic_windows_prefix(tmp_path / "adv-verify")
    rc.prepare_runtime(platform_name="windows", prefix=prefix, site_packages=sp, python_root=py_root)
    sbom_path = prefix / "SBOM.json"
    notices_path = prefix / "THIRD_PARTY_NOTICES.txt"
    app_license_path = prefix / "LICENSE"
    app_dist_dir = sp / "not_another_pos-0.0.2.dist-info"
    app_meta_path = app_dist_dir / "METADATA"

    orig_sbom = sbom_path.read_bytes()
    orig_notices = notices_path.read_bytes()
    orig_license = app_license_path.read_bytes()
    orig_meta = app_meta_path.read_text(encoding="utf-8")

    # 2. Forged consistent SBOM + wrong app wheel license (both say GPL-3.0-or-later) must fail closed.
    app_meta_path.write_text(
        orig_meta.replace("License-Expression: BUSL-1.1", "License-Expression: GPL-3.0-or-later"),
        encoding="utf-8",
    )
    forged = json.loads(orig_sbom.decode("utf-8"))
    for pkg in forged["python_packages"]:
        if pkg["normalized_name"] == "not-another-pos":
            pkg["license"] = "GPL-3.0-or-later"
            pkg["wheel_license_metadata"] = "GPL-3.0-or-later"
    sbom_path.write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(
        RuntimeError, match=r"wheel license metadata mismatch: expected 'BUSL-1\.1', got 'GPL-3\.0-or-later'"
    ):
        rc.verify_installed_runtime(prefix=prefix)
    app_meta_path.write_text(orig_meta, encoding="utf-8")
    sbom_path.write_bytes(orig_sbom)

    # 3. Absent not-another-pos dist-info must fail closed even if SBOM omits it.
    backup_dist = tmp_path / "backup_app_dist"
    shutil.move(str(app_dist_dir), str(backup_dist))
    forged_no_app = json.loads(orig_sbom.decode("utf-8"))
    forged_no_app["python_packages"] = [
        pkg for pkg in forged_no_app["python_packages"] if pkg["normalized_name"] != "not-another-pos"
    ]
    sbom_path.write_text(json.dumps(forged_no_app), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"Installed not-another-pos distribution metadata is missing"):
        rc.verify_installed_runtime(prefix=prefix)
    shutil.move(str(backup_dist), str(app_dist_dir))
    sbom_path.write_bytes(orig_sbom)

    # 4. Duplicate not-another-pos dist-info must fail closed in both prepare and verify.
    dup_dir = sp / "not_another_pos-0.0.1.dist-info"
    dup_dir.mkdir()
    (dup_dir / "METADATA").write_text(
        "Metadata-Version: 2.3\nName: not-another-pos\nVersion: 0.0.1\nLicense-Expression: GPL-3.0-or-later\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match=r"Duplicate not-another-pos distributions found"):
        rc.verify_installed_runtime(prefix=prefix)
    shutil.rmtree(dup_dir)

    # 5. Contradictory repeated License-Expression, legacy License, duplicate Version/Name, or License classifier
    # in a single dist-info METADATA must fail closed.
    ambiguous_meta_cases = [
        (
            orig_meta + "License-Expression: GPL-3.0-or-later\n",
            r"License-Expression header must appear exactly once",
        ),
        (
            orig_meta + "License: GPL-3.0-or-later\n",
            r"unexpected/legacy License header",
        ),
        (
            orig_meta + "Version: 0.0.1\n",
            r"distribution version mismatch: expected unique '0\.0\.2'",
        ),
        (
            orig_meta + "Name: other-package\n",
            r"distribution Name header must be unique and unambiguous",
        ),
        (
            orig_meta + "Classifier: License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)\n",
            r"unexpected License classifier",
        ),
    ]
    for mutated_meta, expected_pattern in ambiguous_meta_cases:
        app_meta_path.write_text(mutated_meta, encoding="utf-8")
        assert any(re.search(expected_pattern, err) for err in rc._verify_installed_application_distribution(sp))
        with pytest.raises(RuntimeError, match=expected_pattern):
            rc.verify_installed_runtime(prefix=prefix)
    app_meta_path.write_text(orig_meta, encoding="utf-8")

    # 6. Altered LICENSE (mutated body) WITH rehashed SBOM.json and THIRD_PARTY_NOTICES.txt must fail closed.
    mutated_lic = orig_license.decode("utf-8").replace(
        "and the rights granted in the paragraph\nabove terminate.",
        "and the limitations in the paragraph\nabove continue forever.",
    )
    app_license_path.write_text(mutated_lic, encoding="utf-8")
    forged_lic_sbom = json.loads(orig_sbom.decode("utf-8"))
    forged_lic_sbom["application_license_file"]["sha256"] = rc._sha256_file(app_license_path)
    forged_lic_sbom["application_license_file"]["size_bytes"] = app_license_path.stat().st_size
    forged_lic_sbom["notices_file"]["sha256"] = rc._sha256_file(notices_path)
    forged_lic_sbom["notices_file"]["size_bytes"] = len(orig_notices)
    sbom_path.write_text(json.dumps(forged_lic_sbom), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"does not match canonical unmodified SPDX/MariaDB BUSL-1\.1"):
        rc.verify_installed_runtime(prefix=prefix)
    app_license_path.write_bytes(orig_license)
    sbom_path.write_bytes(orig_sbom)


def test_corresponding_source_release_retention_guard() -> None:
    rc = _load_compliance_module()
    assert rc.is_protected_corresponding_source_release("third-party-source-qt-6.12.1") is True
    assert rc.is_protected_corresponding_source_release("third-party-source-qt-6.13.0") is True
    assert rc.is_protected_corresponding_source_release("v0.1.0") is False
    assert rc.is_protected_corresponding_source_release("v1.0.0-rc1") is False

    # Retiring old application installer releases is permitted.
    assert rc.assert_release_retirement_safe(["v0.1.0", "v0.2.0"]) == ["v0.1.0", "v0.2.0"]

    # Attempting to retire the source-only corresponding-source release must fail closed.
    with pytest.raises(RuntimeError, match=r"Retention guard blocked retirement.*third-party-source-qt-6\.12\.1"):
        rc.assert_release_retirement_safe(["v0.1.0", "third-party-source-qt-6.12.1"])


def test_four_platform_packaging_wires_canonical_license_bundles() -> None:
    pkgbuild = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    assert "/usr/share/licenses/${pkgname}/licenses/" in pkgbuild

    rpm_spec = (ROOT / "packaging" / "fedora" / "not-another-pos.spec").read_text(encoding="utf-8")
    assert "packaging/licenses/LGPL-3.0-only.txt" in rpm_spec
    assert "packaging/licenses/GPL-3.0-only.txt" in rpm_spec

    deb_copyright = (ROOT / "packaging" / "debian" / "copyright").read_text(encoding="utf-8")
    assert "/opt/napos/licenses/" in deb_copyright

    verify_linux = (ROOT / "packaging" / "ci" / "verify-linux.sh").read_text(encoding="utf-8")
    assert "LGPL-3.0-only.txt" in verify_linux
    assert "/usr/share/licenses/not-another-pos/licenses/" in verify_linux

    verify_windows = (ROOT / "packaging" / "ci" / "verify-windows.ps1").read_text(encoding="utf-8")
    assert "LGPL-3.0-only.txt" in verify_windows
    assert r"Uninstalling left licenses directory behind." in verify_windows

    compliance_doc = (ROOT / "packaging" / "THIRD_PARTY_COMPLIANCE.md").read_text(encoding="utf-8")
    assert (
        "https://github.com/mattmillartech/not-another-pos/releases/tag/third-party-source-qt-6.12.1" in compliance_doc
    )
    assert (
        "https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/qt-everywhere-src-6.12.1.tar.xz"
        in compliance_doc
    )
    assert (
        "https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/pyside-setup-everywhere-src-6.12.1.tar.xz"
        in compliance_doc
    )
    assert "cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f" in compliance_doc
    assert "0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300" in compliance_doc
    assert "Retention Guard" in compliance_doc
    assert "Written Offer" in compliance_doc


def test_retire_legacy_binaries_guard_dry_run_and_fail_closed(tmp_path: Path) -> None:
    retire = _load_retirement_module()
    repo = "mattmillartech/not-another-pos"
    qualified_run_id = "24607854831"

    safe_inventory = {
        "releases": [
            {
                "id": 1001,
                "tag": "third-party-source-qt-6.12.1",
                "assets": [
                    "qt-everywhere-src-6.12.1.tar.xz",
                    "pyside-setup-everywhere-src-6.12.1.tar.xz",
                    "vendor-SHA256SUMS",
                ],
                "retire": False,
            },
            {
                "id": 1002,
                "tag": "v0.0.1",
                "version": "0.0.1",
                "license": "GPL-3.0-or-later",
                "assets": ["not-another-pos_0.0.1-1_amd64.deb"],
                "retire": True,
            },
            {
                "id": 1003,
                "tag": "v0.0.2",
                "version": "0.0.2",
                "license": "BUSL-1.1",
                "assets": ["not-another-pos_0.0.2-1_amd64.deb"],
                "retire": False,
            },
        ],
        "artifacts": [
            {
                "id": 2001,
                "name": "package-deb",
                "workflow_run_id": 999001,
                "version": "0.0.1",
                "license": "GPL-3.0-or-later",
                "retire": True,
            },
            {
                "id": 2002,
                "name": "package-windows",
                "workflow_run_id": 999002,
                "version": "0.0.2",
                "license": "BUSL-1.1",
                "retire": False,
            },
            {
                "id": 2003,
                "name": "install-windows-setup-logs",
                "workflow_run_id": 999001,
                "version": "0.0.1",
                "license": "GPL-3.0-or-later",
                "retire": False,
            },
        ],
    }

    plan = retire.plan_legacy_binary_retirement(safe_inventory)
    assert plan["minimum_retention_years"] >= 3
    assert [r["tag"] for r in plan["releases_to_retire"]] == ["v0.0.1"]
    assert [a["name"] for a in plan["artifacts_to_retire"]] == ["package-deb"]
    preserved_tags = {r["tag"] for r in plan["preserved_releases"]}
    assert "third-party-source-qt-6.12.1" in preserved_tags
    assert "v0.0.2" in preserved_tags

    # Default execution mode is dry-run: zero deletions occur.
    dry_report = retire.execute_retirement_plan(plan)
    assert dry_report["mode"] == "dry-run"
    assert dry_report["executed"] is False
    assert dry_report["deleted_releases"] == []
    assert dry_report["deleted_artifacts"] == []

    # Strictly dry-run-only: execute=True MUST unconditionally fail closed even with a run ID and repo.
    with pytest.raises(RuntimeError, match=r"strictly dry-run-only"):
        retire.execute_retirement_plan(
            plan,
            execute=True,
            bsl_qualified_run_id=qualified_run_id,
            repo=repo,
        )

    # Adversarial planning: unknown-version generic package-windows + unknown v9.0.0 release must fail closed.
    with pytest.raises(RuntimeError, match=r"explicit approved legacy version"):
        retire.plan_legacy_binary_retirement(
            {
                "artifacts": [{"id": 111, "name": "package-windows"}],
                "releases": [{"id": 222, "tag": "v9.0.0", "retire": True, "assets": []}],
            }
        )

    # Generic package-windows without retire=True or without explicit 0.0.1/GPL metadata is NEVER planned.
    unmarked_plan = retire.plan_legacy_binary_retirement(
        {"artifacts": [{"id": 111, "name": "package-windows"}], "releases": []}
    )
    assert unmarked_plan["artifacts_to_retire"] == []
    assert unmarked_plan["preserved_artifacts"][0]["name"] == "package-windows"

    with pytest.raises(RuntimeError, match=r"protected, unknown-version, or non-legacy artifact"):
        retire.plan_legacy_binary_retirement(
            {"artifacts": [{"id": 111, "name": "package-windows", "retire": True}], "releases": []}
        )

    # Fail closed if protected third-party-source-qt-6.12.1 release is marked for retirement.
    bad_source_release = {
        "releases": [{"id": 1001, "tag": "third-party-source-qt-6.12.1", "assets": [], "retire": True}],
        "artifacts": [],
    }
    with pytest.raises(RuntimeError, match=r"Retention guard blocked retirement.*third-party-source-qt-6\.12\.1"):
        retire.plan_legacy_binary_retirement(bad_source_release)

    # Fail closed if a non-protected release tag contains corresponding-source assets.
    bad_asset_release = {
        "releases": [
            {
                "id": 1004,
                "tag": "v0.0.1",
                "version": "0.0.1",
                "license": "GPL-3.0-or-later",
                "assets": ["qt-everywhere-src-6.12.1.tar.xz"],
                "retire": True,
            }
        ],
        "artifacts": [],
    }
    with pytest.raises(RuntimeError, match=r"contains protected corresponding-source asset"):
        retire.plan_legacy_binary_retirement(bad_asset_release)

    # Fail closed if a 0.0.2 / BUSL-1.1 artifact is marked for retirement.
    bad_bsl_artifact = {
        "releases": [],
        "artifacts": [
            {
                "id": 2002,
                "name": "package-deb",
                "workflow_run_id": 999002,
                "version": "0.0.2",
                "license": "BUSL-1.1",
                "retire": True,
            }
        ],
    }
    with pytest.raises(
        RuntimeError, match=r"Retention guard blocked retirement of protected, unknown-version, or non-legacy artifact"
    ):
        retire.plan_legacy_binary_retirement(bad_bsl_artifact)

    # Fail closed if retention period is below 3 years.
    with pytest.raises(RuntimeError, match=r"min_retention_years >= 3"):
        retire.plan_legacy_binary_retirement(safe_inventory, min_retention_years=2)

    # CLI dry-run smoke test via subprocess.
    inv_path = tmp_path / "inventory.json"
    out_path = tmp_path / "report.json"
    inv_path.write_text(json.dumps(safe_inventory), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "packaging" / "ci" / "retire_legacy_binaries.py"),
            "--inventory",
            str(inv_path),
            "--output",
            str(out_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    cli_report = json.loads(proc.stdout)
    assert cli_report["mode"] == "dry-run"
    assert cli_report["executed"] is False
    assert out_path.is_file()

    # CLI --execute must fail closed with non-zero exit code.
    exec_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "packaging" / "ci" / "retire_legacy_binaries.py"),
            "--inventory",
            str(inv_path),
            "--execute",
            "--bsl-qualified-run-id",
            qualified_run_id,
            "--repo",
            repo,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert exec_proc.returncode != 0
    assert "strictly dry-run-only" in exec_proc.stderr
