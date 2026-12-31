"""Check an installed till and prepare/verify LGPL-compatible Qt runtime compliance.

    check_installed.py PREFIX driver     the packaged driver and screens
    check_installed.py PREFIX till DIR   the database the installed program made in DIR
    check_installed.py prepare ...       prune staged Qt runtime and emit SBOM/notices
    check_installed.py verify ...        verify installed runtime LGPL compliance

PREFIX is where the package put its Python code. Every check raises on failure.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform as py_platform
import secrets
import shutil
import sqlite3
import struct
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
NAPOS_SOURCE_URL = "https://github.com/mattmillartech/not-another-pos"
QT_SOURCE_URL = "https://download.qt.io/official_releases/qt/6.12/6.12.1/single/"
PYSIDE_SOURCE_URL = "https://code.qt.io/cgit/pyside/pyside-setup.git/"

ALLOWED_PYSIDE_MODULES: frozenset[str] = frozenset(
    {
        "QtCore",
        "QtGui",
        "QtNetwork",  # transitively imported by PySide6.QtQml via libshiboken
        "QtOpenGL",  # transitively imported by PySide6.QtQuick via libshiboken
        "QtQml",
        "QtQuick",
        "QtWidgets",
    }
)

ALLOWED_LINUX_PLUGINS: dict[str, frozenset[str]] = {
    "platforms": frozenset({"libqxcb.so", "libqwayland.so", "libqoffscreen.so", "libqminimal.so"}),
    "xcbglintegrations": frozenset({"libqxcb-egl-integration.so", "libqxcb-glx-integration.so"}),
    "wayland-graphics-integration-client": frozenset({"libqt-plugin-wayland-egl.so", "libshm-emulation-server.so"}),
    "wayland-shell-integration": frozenset({"libxdg-shell.so"}),
    "wayland-decoration-client": frozenset({"libbradient.so", "libadwaita.so"}),
    "platforminputcontexts": frozenset(
        {"libcomposeplatforminputcontextplugin.so", "libibusplatforminputcontextplugin.so"}
    ),
    "imageformats": frozenset({"libqgif.so", "libqico.so", "libqjpeg.so", "libqsvg.so", "libqwebp.so"}),
    "iconengines": frozenset({"libqsvgicon.so"}),
}

ALLOWED_WINDOWS_PLUGINS: dict[str, frozenset[str]] = {
    "platforms": frozenset({"qwindows.dll", "qoffscreen.dll", "qminimal.dll"}),
    "imageformats": frozenset({"qgif.dll", "qico.dll", "qjpeg.dll", "qsvg.dll", "qwebp.dll"}),
    "iconengines": frozenset({"qsvgicon.dll"}),
    "styles": frozenset({"qmodernwindowsstyle.dll", "qwindowsvistastyle.dll"}),
}

# Dynamically loaded support DLLs on Windows that may not appear in static PE import tables.
ALLOWED_WINDOWS_SUPPORT_DLLS: frozenset[str] = frozenset(
    {
        "concrt140.dll",
        "d3dcompiler_47.dll",
        "libegl.dll",
        "libglesv2.dll",
        "msvcp140.dll",
        "msvcp140_1.dll",
        "msvcp140_2.dll",
        "opengl32sw.dll",
        "pyside6.abi3.dll",
        "pyside6qml.abi3.dll",
        "qt6core.dll",
        "qt6gui.dll",
        "qt6network.dll",
        "qt6opengl.dll",
        "qt6qml.dll",
        "qt6qmlmeta.dll",
        "qt6qmlmodels.dll",
        "qt6qmlworkerscript.dll",
        "qt6quick.dll",
        "qt6quickcontrols2.dll",
        "qt6quickcontrols2basic.dll",
        "qt6quickcontrols2basicstyleimpl.dll",
        "qt6quickcontrols2impl.dll",
        "qt6quicklayouts.dll",
        "qt6quicktemplates2.dll",
        "qt6svg.dll",
        "qt6widgets.dll",
        "shiboken6.abi3.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
    }
)

ALLOWED_TRANSLATION_PREFIXES: tuple[str, ...] = ("qtbase_", "qtdeclarative_")

# Qt developer/build tools (GPL-3.0-only WITH Qt-GPL-exception-1.0) excluded from runtime packages.
DENIED_QT_TOOL_STEMS: frozenset[str] = frozenset(
    {
        "assistant",
        "balsam",
        "balsamui",
        "designer",
        "lconvert",
        "linguist",
        "lrelease",
        "lupdate",
        "metaobjectdump",
        "qmlcachegen",
        "qmlformat",
        "qmlimportscanner",
        "qmllint",
        "qmlls",
        "qmlpreview",
        "qmlprofiler",
        "qmlscene",
        "qmltestrunner",
        "qmltime",
        "qmltyperegistrar",
        "qsb",
        "rcc",
        "shadergen",
        "svgtoqml",
        "uic",
    }
)

# Substrings identifying GPL-only Qt libraries and plugins (matched case-insensitively on filenames).
DENIED_QT_NAME_SUBSTRINGS: tuple[str, ...] = (
    "virtualkeyboard",
    "waylandcompositor",
    "waylandeglcompositor",
    "qt-wayland-compositor",
    "quicktimeline",
    "lottie",
    "qmlcompiler",
)

# Subtree patterns (lowercase path segments relative to PySide6/ or shiboken6/) that must never exist.
DENIED_QT_RELATIVE_SUBTREES: tuple[tuple[str, ...], ...] = (
    ("qml", "qtquick", "virtualkeyboard"),
    ("qml", "qtwayland", "compositor"),
    ("qml", "qtquick", "timeline"),
    ("plugins", "wayland-graphics-integration-server"),
    ("plugins", "vectorimageformats"),
    ("plugins", "designer"),
    ("plugins", "qmltooling"),
    ("qt", "libexec"),
    ("doc",),
    ("include",),
    ("typesystems",),
    ("glue",),
    ("scripts",),
    ("lib", "cmake"),
)

UPSTREAM_PACKAGE_CATALOG: dict[str, dict[str, str]] = {
    "not-another-pos": {
        "license": "GPL-3.0-or-later",
        "source_url": NAPOS_SOURCE_URL,
        "notes": "Application package (license unchanged in Issue #480).",
    },
    "pyside6-essentials": {
        "license": "LGPL-3.0-only",
        "source_url": PYSIDE_SOURCE_URL,
        "corresponding_source_url": QT_SOURCE_URL,
        "notes": (
            "Pruned to minimal LGPL-3.0-only runtime subset (QtCore, QtGui, QtQml, QtQuick, QtWidgets "
            "and required QML/platform/imageformat plugins). GPL-only Qt modules and Qt developer/build tools excluded."
        ),
    },
    "shiboken6": {
        "license": "LGPL-3.0-only",
        "source_url": PYSIDE_SOURCE_URL,
        "notes": "Runtime dynamic binding library for PySide6 (headers and CMake files excluded).",
    },
    "argon2-cffi": {
        "license": "MIT",
        "source_url": "https://github.com/hynek/argon2-cffi",
    },
    "argon2-cffi-bindings": {
        "license": "MIT",
        "source_url": "https://github.com/hynek/argon2-cffi-bindings",
        "notes": "Includes Argon2 reference implementation (CC0-1.0 OR Apache-2.0).",
    },
    "cffi": {
        "license": "MIT-0",
        "source_url": "https://github.com/python-cffi/cffi",
    },
    "pycparser": {
        "license": "BSD-3-Clause",
        "source_url": "https://github.com/eliben/pycparser",
    },
    "pyserial": {
        "license": "BSD-3-Clause",
        "source_url": "https://github.com/pyserial/pyserial",
    },
    "sqlcipher3": {
        "license": "zlib (Python bindings); BSD-3-Clause (SQLCipher); Apache-2.0 (OpenSSL); Public Domain (SQLite)",
        "source_url": "https://github.com/coleifer/sqlcipher3",
        "notes": "Statically links SQLCipher community edition, OpenSSL, and SQLite.",
    },
}


def _normalize_dist_name(name: str) -> str:
    return "-".join(part for part in name.lower().replace("_", "-").replace(".", "-").split("-") if part)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_elf_dt_needed(path: Path) -> list[str]:
    """Parse ELF32/ELF64 ``DT_NEEDED`` shared library names using only Python stdlib."""
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if len(data) < 64 or data[:4] != b"\x7fELF":
        return []

    ei_class = data[4]
    ei_data = data[5]
    if ei_class not in (1, 2) or ei_data not in (1, 2):
        return []
    endian = "<" if ei_data == 1 else ">"

    if ei_class == 2:
        e_shoff = struct.unpack_from(f"{endian}Q", data, 40)[0]
        e_shentsize, e_shnum = struct.unpack_from(f"{endian}HH", data, 58)
        sh_fmt = f"{endian}IIQQQQIIQQ"
        dyn_fmt = f"{endian}qQ"
        dyn_size = 16
    else:
        e_shoff = struct.unpack_from(f"{endian}I", data, 32)[0]
        e_shentsize, e_shnum = struct.unpack_from(f"{endian}HH", data, 46)
        sh_fmt = f"{endian}IIIIIIIIII"
        dyn_fmt = f"{endian}iI"
        dyn_size = 8

    if e_shoff == 0 or e_shnum == 0 or e_shentsize < struct.calcsize(sh_fmt):
        return []

    sections: list[tuple[int, ...]] = []
    for idx in range(e_shnum):
        off = e_shoff + idx * e_shentsize
        if off + struct.calcsize(sh_fmt) > len(data):
            return []
        sections.append(struct.unpack_from(sh_fmt, data, off))

    needed: list[str] = []
    sht_dynamic = 6
    dt_null = 0
    dt_needed = 1
    for sec in sections:
        sh_type = sec[1]
        if sh_type != sht_dynamic:
            continue
        sh_offset, sh_size, sh_link = sec[4], sec[5], sec[6]
        if sh_link >= len(sections):
            continue
        str_sec = sections[sh_link]
        str_off, str_size = str_sec[4], str_sec[5]
        strtab = data[str_off : str_off + str_size]
        pos = sh_offset
        end = min(len(data), sh_offset + sh_size)
        while pos + dyn_size <= end:
            d_tag, d_val = struct.unpack_from(dyn_fmt, data, pos)
            pos += dyn_size
            if d_tag == dt_null:
                break
            if d_tag == dt_needed and d_val < len(strtab):
                nul = strtab.find(b"\x00", d_val)
                raw = strtab[d_val:nul] if nul >= 0 else strtab[d_val:]
                name = raw.decode("utf-8", errors="replace")
                if name:
                    needed.append(name)
    return needed


def parse_pe_imports(path: Path) -> list[str]:
    """Parse PE32/PE32+ import directory DLL names using only Python stdlib."""
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if len(data) < 0x40 or data[:2] != b"MZ":
        return []
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if e_lfanew + 24 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        return []

    _machine, num_sections = struct.unpack_from("<HH", data, e_lfanew + 4)
    opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    opt_off = e_lfanew + 24
    if opt_off + opt_size > len(data) or opt_size < 112:
        return []

    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic == 0x20B:  # PE32+
        dd_off = opt_off + 112
        num_rva_off = opt_off + 108
    elif magic == 0x10B:  # PE32
        dd_off = opt_off + 96
        num_rva_off = opt_off + 92
    else:
        return []

    num_rva = struct.unpack_from("<I", data, num_rva_off)[0]
    if num_rva < 2 or dd_off + 16 > len(data):
        return []

    import_rva, _import_size = struct.unpack_from("<II", data, dd_off + 8)
    if import_rva == 0:
        return []

    sec_off = opt_off + opt_size
    sections: list[tuple[int, int, int, int]] = []
    for idx in range(num_sections):
        off = sec_off + idx * 40
        if off + 40 > len(data):
            break
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, off + 8)
        sections.append((vaddr, max(vsize, raw_size), raw_ptr, raw_size))

    def rva_to_offset(rva: int) -> int | None:
        for vaddr, span, raw_ptr, raw_size in sections:
            if vaddr <= rva < vaddr + span:
                delta = rva - vaddr
                if delta < raw_size:
                    return raw_ptr + delta
        return None

    desc_off = rva_to_offset(import_rva)
    if desc_off is None:
        return []

    imports: list[str] = []
    while desc_off + 20 <= len(data):
        orig_first, time_stamp, fwd_chain, name_rva, first_thunk = struct.unpack_from("<IIIII", data, desc_off)
        desc_off += 20
        if orig_first == 0 and time_stamp == 0 and fwd_chain == 0 and name_rva == 0 and first_thunk == 0:
            break
        if name_rva == 0:
            continue
        name_off = rva_to_offset(name_rva)
        if name_off is None or name_off >= len(data):
            continue
        nul = data.find(b"\x00", name_off)
        raw = data[name_off:nul] if nul >= 0 else data[name_off:]
        dll_name = raw.decode("ascii", errors="replace").strip()
        if dll_name:
            imports.append(dll_name)
    return imports


def _is_windows_layout(pyside_dir: Path, platform_name: str) -> bool:
    if platform_name == "windows":
        return True
    if (pyside_dir / "Qt").is_dir():
        return False
    return (pyside_dir / "plugins").is_dir() or any(pyside_dir.glob("*.pyd"))


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _prune_qml_tree(qml_dir: Path, *, is_windows: bool) -> list[str]:
    """Prune QML directory to the allowlisted QML modules and return retained module names."""
    if not qml_dir.is_dir():
        return []

    keep_top_files = {"builtins.qmltypes", "jsroot.qmltypes"}
    allowed_controls_styles = (
        {"Basic", "FluentWinUI3", "Fusion", "Windows", "impl"} if is_windows else {"Basic", "Fusion", "impl"}
    )
    allowed_qtquick_children = (
        {"Layouts", "NativeStyle", "Templates", "Window"} if is_windows else {"Layouts", "Templates", "Window"}
    )
    for entry in list(qml_dir.iterdir()):
        if entry.is_file() or entry.is_symlink():
            if entry.name not in keep_top_files:
                _remove_path(entry)
        elif entry.name == "QtQml":
            for child in list(entry.iterdir()):
                if child.is_dir() and child.name not in {"Models", "WorkerScript"}:
                    _remove_path(child)
        elif entry.name == "QtQuick":
            for child in list(entry.iterdir()):
                if child.is_dir():
                    if child.name == "Controls":
                        for ctrl_child in list(child.iterdir()):
                            if ctrl_child.is_dir() and ctrl_child.name not in allowed_controls_styles:
                                _remove_path(ctrl_child)
                    elif child.name not in allowed_qtquick_children:
                        _remove_path(child)
        else:
            _remove_path(entry)

    retained_modules: list[str] = []
    for qmldir_file in sorted(qml_dir.rglob("qmldir")):
        rel = qmldir_file.parent.relative_to(qml_dir).as_posix()
        retained_modules.append(rel.replace("/", "."))
    return retained_modules


def _prune_plugins_tree(
    plugins_dir: Path, allowlist: dict[str, frozenset[str]], *, case_insensitive: bool
) -> list[Path]:
    """Prune Qt plugins directory to the allowlist and return paths to retained plugin binaries."""
    if not plugins_dir.is_dir():
        return []

    retained: list[Path] = []
    for entry in list(plugins_dir.iterdir()):
        if not entry.is_dir():
            _remove_path(entry)
            continue
        allowed_files = allowlist.get(entry.name)
        if not allowed_files:
            _remove_path(entry)
            continue
        allowed_norm = {name.lower() for name in allowed_files} if case_insensitive else set(allowed_files)
        for item in list(entry.iterdir()):
            key = item.name.lower() if case_insensitive else item.name
            if item.is_file() and key in allowed_norm:
                retained.append(item)
            else:
                _remove_path(item)
        if not any(entry.iterdir()):
            _remove_path(entry)
    return sorted(retained)


def _prune_translations_dir(translations_dir: Path) -> None:
    if not translations_dir.is_dir():
        return
    for entry in list(translations_dir.iterdir()):
        if entry.is_dir() or not entry.name.startswith(ALLOWED_TRANSLATION_PREFIXES):
            _remove_path(entry)


def _is_denied_qt_filename(filename: str) -> bool:
    lower = filename.lower()
    if any(sub in lower for sub in DENIED_QT_NAME_SUBSTRINGS):
        return True
    stem = lower.removesuffix(".exe")
    return stem in DENIED_QT_TOOL_STEMS


def _collect_linux_lib_closure(
    roots: Iterable[Path],
    lib_dirs: Iterable[Path],
) -> tuple[set[str], list[Path]]:
    """Compute transitive ELF DT_NEEDED closure over bundled shared libraries."""
    lib_map: dict[str, Path] = {}
    for base in lib_dirs:
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if (entry.is_file() or entry.is_symlink()) and ".so" in entry.name:
                lib_map[entry.name] = entry

    seen_paths: set[Path] = set()
    kept_names: set[str] = set()
    queue: list[Path] = list(roots)

    while queue:
        current = queue.pop()
        resolved = current.resolve()
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        for dep in parse_elf_dt_needed(resolved):
            if dep in lib_map:
                kept_names.add(dep)
                target = lib_map[dep]
                if target.is_symlink():
                    link_target = target.resolve()
                    if link_target.parent == target.parent:
                        kept_names.add(link_target.name)
                if target.resolve() not in seen_paths:
                    queue.append(target)

    kept_paths = sorted({lib_map[name] for name in kept_names if name in lib_map})
    return kept_names, kept_paths


def _collect_windows_dll_closure(
    roots: Iterable[Path],
    dll_dirs: Iterable[Path],
) -> tuple[set[str], list[Path]]:
    """Compute transitive PE import closure + explicit support DLL allowlist on Windows."""
    dll_map: dict[str, list[Path]] = {}
    for base in dll_dirs:
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if entry.is_file() and entry.suffix.lower() == ".dll":
                dll_map.setdefault(entry.name.lower(), []).append(entry)

    seen_paths: set[Path] = set()
    kept_lower: set[str] = set()
    queue: list[Path] = list(roots)

    # Seed with dynamically loaded runtime support DLLs that exist in the wheel.
    for name in ALLOWED_WINDOWS_SUPPORT_DLLS:
        if name in dll_map:
            kept_lower.add(name)
            queue.extend(dll_map[name])

    while queue:
        current = queue.pop()
        resolved = current.resolve()
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        for dep in parse_pe_imports(resolved):
            key = dep.lower()
            if key in dll_map:
                kept_lower.add(key)
                for target in dll_map[key]:
                    if target.resolve() not in seen_paths:
                        queue.append(target)

    kept_paths = sorted({path for name in kept_lower for path in dll_map.get(name, [])})
    return kept_lower, kept_paths


def prune_qt_runtime(site_packages: Path, platform_name: str) -> dict[str, Any]:
    """Prune staged PySide6 and shiboken6 to the minimal LGPL-compatible allowlist."""
    pyside_dir = site_packages / "PySide6"
    shiboken_dir = site_packages / "shiboken6"
    if not pyside_dir.is_dir():
        raise RuntimeError(f"PySide6 directory not found under {site_packages}")

    is_windows = _is_windows_layout(pyside_dir, platform_name)
    qt_root = pyside_dir if is_windows else pyside_dir / "Qt"
    plugins_dir = qt_root / "plugins"
    qml_dir = qt_root / "qml"
    translations_dir = qt_root / "translations"

    # 1. Remove developer/build directories and non-runtime files in PySide6 and shiboken6.
    for dev_dir in ("doc", "include", "typesystems", "glue", "scripts", "lib"):
        target = pyside_dir / dev_dir
        if target.exists():
            _remove_path(target)
    for qt_dev_dir in ("libexec", "metatypes"):
        target = qt_root / qt_dev_dir
        if target.exists():
            _remove_path(target)
    if shiboken_dir.is_dir():
        for dev_dir in ("include", "lib"):
            target = shiboken_dir / dev_dir
            if target.exists():
                _remove_path(target)
        for pyi in shiboken_dir.glob("*.pyi"):
            _remove_path(pyi)

    # 2. Prune PySide6 Python bindings and remove Qt developer executables & .pyi stubs.
    retained_bindings: list[Path] = []
    for entry in list(pyside_dir.iterdir()):
        if entry.is_dir():
            continue
        name = entry.name
        lower = name.lower()
        if lower.endswith(".pyi"):
            _remove_path(entry)
            continue
        if _is_denied_qt_filename(name):
            _remove_path(entry)
            continue
        if (is_windows and lower.endswith(".pyd")) or (not is_windows and name.startswith("Qt") and ".so" in name):
            mod_name = name.split(".", 1)[0]
            if mod_name in ALLOWED_PYSIDE_MODULES:
                retained_bindings.append(entry)
            else:
                _remove_path(entry)

    # 3. Prune QML tree, Qt plugins, and translations.
    retained_qml_modules = _prune_qml_tree(qml_dir, is_windows=is_windows)
    if is_windows:
        retained_plugins = _prune_plugins_tree(plugins_dir, ALLOWED_WINDOWS_PLUGINS, case_insensitive=True)
    else:
        retained_plugins = _prune_plugins_tree(plugins_dir, ALLOWED_LINUX_PLUGINS, case_insensitive=False)
    _prune_translations_dir(translations_dir)

    # Collect QML plugin binaries inside retained QML subtrees as closure roots.
    qml_plugin_binaries: list[Path] = []
    if qml_dir.is_dir():
        for candidate in qml_dir.rglob("*"):
            if candidate.is_file() and (
                (is_windows and candidate.suffix.lower() == ".dll") or (not is_windows and ".so" in candidate.name)
            ):
                qml_plugin_binaries.append(candidate)

    roots = [*retained_bindings, *retained_plugins, *qml_plugin_binaries]

    # 4. Prune shared libraries using transitive binary dependency closure.
    if is_windows:
        kept_dll_lower, retained_libs = _collect_windows_dll_closure(
            roots,
            [pyside_dir, shiboken_dir],
        )
        for base in (pyside_dir, shiboken_dir):
            if not base.is_dir():
                continue
            for entry in list(base.iterdir()):
                if entry.is_file() and entry.suffix.lower() == ".dll" and entry.name.lower() not in kept_dll_lower:
                    _remove_path(entry)
    else:
        qt_lib_dir = qt_root / "lib"
        kept_so_names, retained_libs = _collect_linux_lib_closure(
            roots,
            [qt_lib_dir, pyside_dir, shiboken_dir],
        )
        for base in (qt_lib_dir, pyside_dir, shiboken_dir):
            if not base.is_dir():
                continue
            for entry in list(base.iterdir()):
                if (entry.is_file() or entry.is_symlink()) and ".so" in entry.name:
                    # Keep retained PySide6/Shiboken6 Python extension modules.
                    if entry in retained_bindings or (base == shiboken_dir and entry.name.startswith("Shiboken.")):
                        continue
                    if entry.name not in kept_so_names:
                        _remove_path(entry)

    # 5. Safety check: verify zero denied libraries were pulled into the dependency closure.
    denied_in_closure = [p.name for p in retained_libs if _is_denied_qt_filename(p.name)]
    if denied_in_closure:
        raise RuntimeError(f"Denied GPL-only Qt libraries appeared in runtime closure: {sorted(denied_in_closure)}")

    return {
        "layout": "windows" if is_windows else "linux",
        "bindings": sorted(p.name for p in retained_bindings),
        "shared_libraries": sorted(retained_libs),
        "plugins": sorted(retained_plugins),
        "qml_modules": sorted(retained_qml_modules),
    }


def _query_sqlcipher_runtime(site_packages: Path) -> dict[str, str]:
    """Query runtime SQLCipher/OpenSSL/SQLite provider versions from staged sqlcipher3."""
    added = False
    sp_str = str(site_packages)
    if sp_str not in sys.path:
        sys.path.insert(0, sp_str)
        added = True
    try:
        from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

        conn = sqlcipher.connect(":memory:")
        try:
            conn.execute("PRAGMA key = 'compliance-probe'")
            cipher_ver = conn.execute("PRAGMA cipher_version").fetchone()
            provider = conn.execute("PRAGMA cipher_provider").fetchone()
            provider_ver = conn.execute("PRAGMA cipher_provider_version").fetchone()
            sqlite_ver = conn.execute("SELECT sqlite_version()").fetchone()
            return {
                "cipher_version": str(cipher_ver[0]) if cipher_ver and cipher_ver[0] else "unknown",
                "cipher_provider": str(provider[0]) if provider and provider[0] else "unknown",
                "cipher_provider_version": str(provider_ver[0]) if provider_ver and provider_ver[0] else "unknown",
                "sqlite_version": str(sqlite_ver[0]) if sqlite_ver and sqlite_ver[0] else "unknown",
            }
        finally:
            conn.close()
    except (ImportError, OSError, RuntimeError) as exc:
        return {"error": f"unable to query sqlcipher3 runtime: {exc}"}
    finally:
        if added and sp_str in sys.path:
            sys.path.remove(sp_str)


def _extract_source_url(meta: importlib.metadata.PackageMetadata, catalog_entry: dict[str, str]) -> str:
    if "source_url" in catalog_entry:
        return catalog_entry["source_url"]
    for url_entry in meta.get_all("Project-URL") or []:
        label, _, url = str(url_entry).partition(",")
        if label.strip().lower() in {"repository", "source", "source code", "github", "homepage"} and url.strip():
            return url.strip()
    homepage = meta.get("Home-page")
    if homepage and homepage.strip() and homepage.strip().upper() != "UNKNOWN":
        return homepage.strip()
    return "unknown"


def _collect_python_packages(site_packages: Path) -> list[dict[str, Any]]:
    packages: list[dict[str, Any]] = []
    seen: set[str] = set()
    for dist in importlib.metadata.distributions(path=[str(site_packages)]):
        raw_name = dist.metadata.get("Name") or ""
        norm = _normalize_dist_name(raw_name)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        catalog = UPSTREAM_PACKAGE_CATALOG.get(norm, {})
        meta_license = (
            dist.metadata.get("License-Expression")
            or dist.metadata.get("License")
            or catalog.get("license")
            or "see package metadata"
        )
        # Prefer catalog license for PySide6-Essentials / shiboken6 (pruned to LGPL-3.0-only runtime subset)
        # and for packages whose wheel metadata lacks a License-Expression (e.g. sqlcipher3).
        effective_license = catalog.get("license") or meta_license
        entry: dict[str, Any] = {
            "name": raw_name,
            "normalized_name": norm,
            "version": dist.version,
            "license": effective_license,
            "wheel_license_metadata": meta_license,
            "source_url": _extract_source_url(dist.metadata, catalog),
        }
        if "corresponding_source_url" in catalog:
            entry["corresponding_source_url"] = catalog["corresponding_source_url"]
        if "notes" in catalog:
            entry["notes"] = catalog["notes"]
        packages.append(entry)
    packages.sort(key=lambda item: str(item["normalized_name"]))
    return packages


def _collect_bundled_fonts(site_packages: Path, prefix: Path) -> list[dict[str, str]]:
    fonts_dir = site_packages / "napos" / "ui" / "fonts"
    if not fonts_dir.is_dir():
        return []
    result: list[dict[str, str]] = []
    for font_file in sorted(fonts_dir.glob("*.otf")):
        result.append(
            {
                "name": font_file.name,
                "path": font_file.relative_to(prefix).as_posix(),
                "license": "OFL-1.1",
                "source_url": "https://github.com/rsms/inter",
                "sha256": _sha256_file(font_file),
            }
        )
    return result


def _relinking_instructions_for(platform_name: str) -> list[str]:
    if platform_name == "deb":
        return [
            "Debian/Ubuntu (.deb, installed under /opt/napos):",
            "  1. Qt 6, PySide6, and Shiboken6 are dynamically linked (.so) under:",
            "       /opt/napos/python/lib/python3.15/site-packages/PySide6/Qt/lib/",
            "       /opt/napos/python/lib/python3.15/site-packages/PySide6/",
            "       /opt/napos/python/lib/python3.15/site-packages/shiboken6/",
            "  2. To replace an LGPL-3.0-only Qt/PySide6/Shiboken6 library with an ABI-compatible",
            "     build, replace the corresponding .so file in-place or prepend your build directory",
            "     via LD_LIBRARY_PATH when invoking /usr/bin/napos or /usr/bin/napos-gui.",
            "  3. Upstream Qt 6.12.1 and PySide6 6.12.1 corresponding source:",
            f"       {QT_SOURCE_URL}",
            f"       {PYSIDE_SOURCE_URL}",
        ]
    if platform_name in {"arch", "fedora", "linux"}:
        return [
            f"Linux ({platform_name}, installed under /usr/lib/napos-runtime):",
            "  1. Qt 6, PySide6, and Shiboken6 are dynamically linked (.so) under:",
            "       /usr/lib/napos-runtime/PySide6/Qt/lib/",
            "       /usr/lib/napos-runtime/PySide6/",
            "       /usr/lib/napos-runtime/shiboken6/",
            "  2. To replace an LGPL-3.0-only Qt/PySide6/Shiboken6 library with an ABI-compatible",
            "     build, replace the corresponding .so file in-place or prepend your build directory",
            "     via LD_LIBRARY_PATH when invoking /usr/bin/napos or /usr/bin/napos-gui.",
            "  3. Upstream Qt 6.12.1 and PySide6 6.12.1 corresponding source:",
            f"       {QT_SOURCE_URL}",
            f"       {PYSIDE_SOURCE_URL}",
        ]
    return [
        "Windows (per-user installer under %LOCALAPPDATA%\\Programs\\Not Another POS):",
        "  1. Qt 6, PySide6, and Shiboken6 are dynamically linked (.dll) under:",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\napos-runtime\\Lib\\site-packages\\PySide6\\",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\napos-runtime\\Lib\\site-packages\\shiboken6\\",
        "  2. To replace an LGPL-3.0-only Qt/PySide6/Shiboken6 library with an ABI-compatible",
        "     build, close Not Another POS and replace the corresponding .dll file in-place.",
        "  3. Upstream Qt 6.12.1 and PySide6 6.12.1 corresponding source:",
        f"       {QT_SOURCE_URL}",
        f"       {PYSIDE_SOURCE_URL}",
    ]


def _render_third_party_notices(sbom: dict[str, Any], site_packages: Path) -> str:
    lines: list[str] = [
        "NOT ANOTHER POS - THIRD-PARTY SOFTWARE NOTICES AND LICENSING INFORMATION",
        "=" * 74,
        "",
        f"Platform: {sbom['platform']}",
        f"Architecture: {sbom['architecture']}",
        f"Application License: {sbom['application_license']} (unchanged)",
        f"Application Source: {NAPOS_SOURCE_URL}",
        "",
        "This package redistributes unmodified third-party software components under",
        "their respective original licenses. No third-party component is relicensed.",
        "Qt 6 / PySide6 / Shiboken6 are pruned to an allowlisted LGPL-3.0-only runtime",
        "subset (GPL-only Qt modules and Qt developer/build tools are excluded) and",
        "remain dynamically linked so users can replace or relink LGPL libraries.",
        "",
        "1. PYTHON PACKAGES IN THIS RUNTIME",
        "-" * 74,
    ]
    for pkg in sbom["python_packages"]:
        lines.append(f"- {pkg['name']} {pkg['version']}")
        lines.append(f"  License: {pkg['license']}")
        lines.append(f"  Source:  {pkg['source_url']}")
        if "corresponding_source_url" in pkg:
            lines.append(f"  Corresponding Qt Source: {pkg['corresponding_source_url']}")
        if "notes" in pkg:
            lines.append(f"  Notes:   {pkg['notes']}")

    if sbom.get("bundled_cpython"):
        py_info = sbom["bundled_cpython"]
        lines.extend(
            [
                "",
                "2. BUNDLED CPYTHON RUNTIME",
                "-" * 74,
                f"- CPython {py_info['version']}",
                f"  License: {py_info['license']}",
                f"  Source:  {py_info['source_url']}",
            ]
        )

    sqlcipher_info = sbom.get("sqlcipher_runtime", {})
    lines.extend(
        [
            "",
            "3. SQLCIPHER / CRYPTOGRAPHY RUNTIME",
            "-" * 74,
            f"- SQLCipher version: {sqlcipher_info.get('cipher_version', 'unknown')}",
            f"- Cipher provider:   {sqlcipher_info.get('cipher_provider', 'unknown')} ({sqlcipher_info.get('cipher_provider_version', 'unknown')})",
            f"- SQLite version:    {sqlcipher_info.get('sqlite_version', 'unknown')}",
            "- Licenses:          SQLCipher (BSD-3-Clause), OpenSSL (Apache-2.0), SQLite (Public Domain)",
            "- Sources:           https://github.com/sqlcipher/sqlcipher | https://github.com/openssl/openssl",
        ]
    )

    qt_runtime = sbom["qt_runtime"]
    lines.extend(
        [
            "",
            "4. ALLOWLISTED QT / PYSIDE6 / SHIBOKEN6 DYNAMIC RUNTIME",
            "-" * 74,
            f"- PySide6 bindings ({len(qt_runtime['bindings'])}): {', '.join(qt_runtime['bindings'])}",
            f"- QML modules ({len(qt_runtime['qml_modules'])}): {', '.join(qt_runtime['qml_modules'])}",
            f"- Qt plugins ({len(qt_runtime['plugins'])}): {', '.join(p['path'] for p in qt_runtime['plugins'])}",
            f"- Shared libraries ({len(qt_runtime['shared_libraries'])}):",
        ]
    )
    for lib in qt_runtime["shared_libraries"]:
        lines.append(f"    {lib['path']}  (sha256:{lib['sha256'][:16]}...)")

    lines.extend(
        [
            "",
            "5. LGPL-3.0-ONLY DYNAMIC LIBRARY REPLACEMENT / RELINKING INSTRUCTIONS",
            "-" * 74,
            *_relinking_instructions_for(sbom["platform"]),
        ]
    )

    if sbom.get("bundled_fonts"):
        lines.extend(
            [
                "",
                "6. BUNDLED FONTS",
                "-" * 74,
            ]
        )
        for font in sbom["bundled_fonts"]:
            lines.append(f"- {font['name']} ({font['path']})")
            lines.append(f"  License: {font['license']} | Source: {font['source_url']}")
        font_license = site_packages / "napos" / "ui" / "fonts" / "LICENSE.txt"
        if font_license.is_file():
            lines.extend(
                ["", "--- SIL Open Font License 1.1 (Inter Font) ---", font_license.read_text(encoding="utf-8").strip()]
            )

    lines.append("")
    return "\n".join(lines)


def prepare_runtime(
    *,
    platform_name: str,
    prefix: Path,
    site_packages: Path,
    python_root: Path | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Prune staged Qt runtime and generate SBOM.json and THIRD_PARTY_NOTICES.txt."""
    prefix = prefix.resolve()
    site_packages = site_packages.resolve()
    out_dir = (output_dir or prefix).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    pruned = prune_qt_runtime(site_packages, platform_name)
    python_packages = _collect_python_packages(site_packages)
    sqlcipher_info = _query_sqlcipher_runtime(site_packages)
    bundled_fonts = _collect_bundled_fonts(site_packages, prefix)

    bundled_cpython: dict[str, str] | None = None
    if python_root is not None:
        bundled_cpython = {
            "version": py_platform.python_version(),
            "license": "PSF-2.0",
            "source_url": "https://github.com/python/cpython",
            "path": python_root.resolve().relative_to(prefix).as_posix()
            if python_root.resolve().is_relative_to(prefix)
            else str(python_root),
        }

    shared_lib_entries = [
        {
            "name": lib.name,
            "path": lib.resolve().relative_to(prefix).as_posix()
            if lib.resolve().is_relative_to(prefix)
            else lib.relative_to(prefix).as_posix(),
            "sha256": _sha256_file(lib.resolve()),
        }
        for lib in pruned["shared_libraries"]
    ]
    plugin_entries = [
        {
            "name": plugin.name,
            "path": plugin.relative_to(prefix).as_posix(),
            "sha256": _sha256_file(plugin),
        }
        for plugin in pruned["plugins"]
    ]

    sbom: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "platform": platform_name,
        "architecture": py_platform.machine(),
        "application": "not-another-pos",
        "application_license": "GPL-3.0-or-later",
        "python_packages": python_packages,
        "bundled_cpython": bundled_cpython,
        "sqlcipher_runtime": sqlcipher_info,
        "bundled_fonts": bundled_fonts,
        "qt_runtime": {
            "layout": pruned["layout"],
            "license": "LGPL-3.0-only",
            "dynamic_linking": True,
            "bindings": pruned["bindings"],
            "qml_modules": pruned["qml_modules"],
            "plugins": plugin_entries,
            "shared_libraries": shared_lib_entries,
            "excluded_gpl_components": [
                "Qt Virtual Keyboard",
                "Qt Wayland Compositor",
                "Qt Quick Timeline",
                "Qt Lottie",
                "Qt QML Compiler",
                "Qt developer/build tools (designer, linguist, assistant, qmlcachegen, qmllint, etc.)",
            ],
        },
    }

    sbom_path = out_dir / "SBOM.json"
    notices_path = out_dir / "THIRD_PARTY_NOTICES.txt"
    sbom_path.write_text(json.dumps(sbom, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    notices_path.write_text(_render_third_party_notices(sbom, site_packages), encoding="utf-8")
    return sbom


def find_site_packages(prefix: Path) -> Path:
    """Locate the site-packages directory containing PySide6 under an installed prefix."""
    prefix = prefix.resolve()
    if (prefix / "PySide6").is_dir():
        return prefix
    candidates = [
        prefix / "napos-runtime" / "Lib" / "site-packages",
        *sorted(prefix.glob("python/lib/python*/site-packages")),
        *sorted(prefix.glob("lib/python*/site-packages")),
    ]
    for candidate in candidates:
        if (candidate / "PySide6").is_dir():
            return candidate
    raise RuntimeError(f"Could not locate PySide6 site-packages under {prefix}")


def scan_denied_files(prefix: Path) -> list[str]:
    """Return relative paths of any denied GPL-only Qt files or developer tools under prefix."""
    prefix = prefix.resolve()
    violations: list[str] = []

    for root, dirs, files in os.walk(prefix):
        root_path = Path(root)
        rel_root = root_path.relative_to(prefix)
        parts_lower = tuple(part.lower() for part in rel_root.parts)

        # Skip .dist-info metadata directories (upstream license/SBOM JSON records, not binaries).
        if any(part.endswith(".dist-info") for part in parts_lower):
            dirs[:] = []
            continue

        # Check denied subtrees inside PySide6 or shiboken6.
        for pkg_marker in ("pyside6", "shiboken6"):
            if pkg_marker in parts_lower:
                idx = parts_lower.index(pkg_marker)
                sub_parts = parts_lower[idx + 1 :]
                # Normalize Qt/ prefix so both Linux (PySide6/Qt/qml/...) and Windows (PySide6/qml/...) match.
                norm_parts = sub_parts[1:] if sub_parts and sub_parts[0] == "qt" else sub_parts
                for denied_subtree in DENIED_QT_RELATIVE_SUBTREES:
                    if sub_parts[: len(denied_subtree)] == denied_subtree or (
                        norm_parts[: len(denied_subtree)] == denied_subtree
                    ):
                        violations.append(rel_root.as_posix())
                        dirs[:] = []
                        break

        in_qt_pkg = "pyside6" in parts_lower or "shiboken6" in parts_lower
        for filename in files:
            if not in_qt_pkg:
                # Still catch any stray GPL-only Qt libraries/plugins anywhere in prefix.
                lower = filename.lower()
                if any(sub in lower for sub in DENIED_QT_NAME_SUBSTRINGS):
                    violations.append((rel_root / filename).as_posix())
                continue
            if _is_denied_qt_filename(filename):
                violations.append((rel_root / filename).as_posix())

    return sorted(set(violations))


def _verify_dynamic_linking(site_packages: Path, is_windows: bool) -> list[str]:
    """Verify Qt/PySide6/Shiboken6 are distinct dynamic shared libraries and dynamically linked."""
    errors: list[str] = []
    pyside_dir = site_packages / "PySide6"
    shiboken_dir = site_packages / "shiboken6"

    if is_windows:
        required_dlls = [
            pyside_dir / "Qt6Core.dll",
            pyside_dir / "Qt6Gui.dll",
            pyside_dir / "Qt6Qml.dll",
            pyside_dir / "Qt6Quick.dll",
            pyside_dir / "pyside6.abi3.dll",
            shiboken_dir / "shiboken6.abi3.dll",
        ]
        for dll in required_dlls:
            if not dll.is_file():
                errors.append(f"Missing required LGPL dynamic library: {dll}")
        qtcore_pyd = pyside_dir / "QtCore.pyd"
        if not qtcore_pyd.is_file():
            errors.append(f"Missing QtCore binding: {qtcore_pyd}")
        else:
            imports = {name.lower() for name in parse_pe_imports(qtcore_pyd)}
            for expected in ("qt6core.dll", "pyside6.abi3.dll", "shiboken6.abi3.dll"):
                if expected not in imports:
                    errors.append(
                        f"QtCore.pyd is not dynamically linked against {expected} (imports: {sorted(imports)})"
                    )
    else:
        qt_lib = pyside_dir / "Qt" / "lib"
        required_patterns = [
            (qt_lib, "libQt6Core.so*"),
            (qt_lib, "libQt6Gui.so*"),
            (qt_lib, "libQt6Qml.so*"),
            (qt_lib, "libQt6Quick.so*"),
            (pyside_dir, "libpyside6*.so*"),
            (shiboken_dir, "libshiboken6*.so*"),
        ]
        for folder, pattern in required_patterns:
            matches = [p for p in folder.glob(pattern) if p.is_file()] if folder.is_dir() else []
            if not matches:
                errors.append(f"Missing required LGPL dynamic library matching {folder / pattern}")

        qtcore_bindings = sorted(pyside_dir.glob("QtCore*.so"))
        if not qtcore_bindings:
            errors.append(f"Missing QtCore Python binding under {pyside_dir}")
        else:
            needed = parse_elf_dt_needed(qtcore_bindings[0])
            for prefix_name in ("libQt6Core.so", "libpyside6", "libshiboken6"):
                if not any(dep.startswith(prefix_name) for dep in needed):
                    errors.append(
                        f"{qtcore_bindings[0].name} is not dynamically linked against {prefix_name}* (DT_NEEDED: {needed})"
                    )
    return errors


def verify_installed_runtime(
    *,
    prefix: Path,
    site_packages: Path | None = None,
    notice_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify an installed runtime prefix for LGPL Qt compliance, SBOM, notices, and dynamic linking."""
    prefix = prefix.resolve()
    sp = site_packages.resolve() if site_packages is not None else find_site_packages(prefix)
    notices_root = notice_dir.resolve() if notice_dir is not None else prefix
    errors: list[str] = []

    # 1. Zero denied GPL-only Qt libraries, plugins, QML modules, or build tools.
    violations = scan_denied_files(prefix)
    if violations:
        errors.append(f"Denied GPL-only Qt files or tools found in installed runtime: {violations}")

    # 2. SBOM.json and THIRD_PARTY_NOTICES.txt must exist and be non-empty.
    sbom_path = notices_root / "SBOM.json"
    notices_path = notices_root / "THIRD_PARTY_NOTICES.txt"
    sbom: dict[str, Any] = {}
    if not sbom_path.is_file() or sbom_path.stat().st_size == 0:
        errors.append(f"Missing or empty SBOM.json at {sbom_path}")
    else:
        try:
            sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in {sbom_path}: {exc}")

    if not notices_path.is_file() or notices_path.stat().st_size == 0:
        errors.append(f"Missing or empty THIRD_PARTY_NOTICES.txt at {notices_path}")
    else:
        notices_text = notices_path.read_text(encoding="utf-8")
        for required_phrase in ("LGPL-3.0-only", "PySide6", "SQLCipher", "RELINKING"):
            if required_phrase.lower() not in notices_text.lower():
                errors.append(f"THIRD_PARTY_NOTICES.txt is missing required section/term: {required_phrase}")

    # 3. Verify SBOM matches the actual installed runtime.
    pyside_dir = sp / "PySide6"
    is_windows = _is_windows_layout(pyside_dir, str(sbom.get("platform", "")))
    if sbom:
        qt_rt = sbom.get("qt_runtime", {})
        recorded_libs = qt_rt.get("shared_libraries", [])
        if not recorded_libs:
            errors.append("SBOM.json records zero Qt/PySide6/Shiboken6 shared libraries")
        recorded_lib_paths: set[str] = set()
        for entry in recorded_libs:
            recorded_lib_paths.add(entry["path"])
            lib_path = prefix / entry["path"]
            if not lib_path.is_file():
                errors.append(f"SBOM.json shared library missing on disk: {entry['path']}")
            elif _sha256_file(lib_path) != entry.get("sha256"):
                errors.append(f"SBOM.json SHA-256 mismatch for {entry['path']}")

        # Bidirectional check: every installed Qt/PySide6/Shiboken6 shared library must be recorded in SBOM.json.
        shiboken_dir = sp / "shiboken6"
        actual_lib_paths: set[str] = set()
        if is_windows:
            for base in (pyside_dir, shiboken_dir):
                if base.is_dir():
                    for item in base.iterdir():
                        if item.is_file() and item.suffix.lower() == ".dll":
                            actual_lib_paths.add(item.relative_to(prefix).as_posix())
        else:
            for base in (pyside_dir / "Qt" / "lib", pyside_dir, shiboken_dir):
                if base.is_dir():
                    for item in base.iterdir():
                        if not item.is_file():
                            continue
                        if ".so" not in item.name:
                            continue
                        if base == pyside_dir and item.name.startswith("Qt"):
                            continue
                        if base == shiboken_dir and item.name.startswith("Shiboken."):
                            continue
                        actual_lib_paths.add(item.resolve().relative_to(prefix).as_posix())
        unrecorded = sorted(actual_lib_paths - recorded_lib_paths)
        if unrecorded:
            errors.append(f"Installed Qt/PySide6/Shiboken6 shared libraries missing from SBOM.json: {unrecorded}")

        recorded_pkgs = {pkg.get("normalized_name") for pkg in sbom.get("python_packages", [])}
        actual_pkgs = {pkg["normalized_name"] for pkg in _collect_python_packages(sp)}
        if actual_pkgs and not actual_pkgs.issubset(recorded_pkgs):
            missing = sorted(actual_pkgs - recorded_pkgs)
            errors.append(f"Installed Python packages missing from SBOM.json: {missing}")

    # 4. Verify dynamic library relinking/replacement compliance.
    errors.extend(_verify_dynamic_linking(sp, is_windows))

    if errors:
        raise RuntimeError("Runtime compliance verification failed:\n- " + "\n- ".join(errors))

    return {
        "prefix": str(prefix),
        "site_packages": str(sp),
        "sbom": str(sbom_path),
        "notices": str(notices_path),
        "shared_libraries_verified": len(sbom.get("qt_runtime", {}).get("shared_libraries", [])),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare and verify LGPL-compatible Qt runtime compliance.")
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="Prune staged Qt runtime and generate SBOM.json + THIRD_PARTY_NOTICES.txt.")
    prep.add_argument("--platform", required=True, choices=("deb", "arch", "fedora", "windows", "linux"))
    prep.add_argument("--prefix", required=True, type=Path)
    prep.add_argument("--site-packages", required=True, type=Path)
    prep.add_argument("--python-root", type=Path, default=None)
    prep.add_argument("--output-dir", type=Path, default=None)

    ver = sub.add_parser("verify", help="Verify an installed package prefix for LGPL Qt runtime compliance.")
    ver.add_argument("--prefix", required=True, type=Path)
    ver.add_argument("--site-packages", type=Path, default=None)
    ver.add_argument("--notice-dir", type=Path, default=None)
    return parser


def compliance_main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "prepare":
        sbom = prepare_runtime(
            platform_name=args.platform,
            prefix=args.prefix,
            site_packages=args.site_packages,
            python_root=args.python_root,
            output_dir=args.output_dir,
        )
        qt_rt = sbom["qt_runtime"]
        print(
            f"ok: prepared {args.platform} LGPL Qt runtime "
            f"({len(qt_rt['bindings'])} bindings, {len(qt_rt['shared_libraries'])} shared libs, "
            f"{len(qt_rt['plugins'])} plugins, {len(qt_rt['qml_modules'])} QML modules)"
        )
        return 0
    if args.command == "verify":
        result = verify_installed_runtime(
            prefix=args.prefix,
            site_packages=args.site_packages,
            notice_dir=args.notice_dir,
        )
        print(
            f"ok: verified LGPL Qt runtime compliance at {result['prefix']} "
            f"({result['shared_libraries_verified']} dynamic shared libraries verified, zero denied GPL-only Qt files)"
        )
        return 0
    raise SystemExit(2)


def require(condition: object, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}")


def require_installed(prefix: Path) -> None:
    import PySide6
    import sqlcipher3

    import napos

    for module in (napos, sqlcipher3, PySide6):
        where = Path(str(module.__file__)).resolve()
        require(where.is_relative_to(prefix.resolve()), f"{module.__name__} came from {where}, not {prefix}")
    print(f"ok: napos, sqlcipher3 and PySide6 come from {prefix}")


def require_compiled(prefix: Path) -> None:
    """What the till has loaded was compiled by the package, so no start compiles it again."""
    for module in list(sys.modules.values()):
        source = Path(str(getattr(module, "__file__", None)))
        if source.suffix != ".py" or not source.is_relative_to(prefix):
            continue
        compiled = Path(importlib.util.cache_from_source(str(source)))
        require(compiled.is_file(), f"no bytecode was packaged for {source}")
        if sys.platform == "win32":
            # 1 marks bytecode that is used without looking at its source's time.
            flags = int.from_bytes(compiled.read_bytes()[4:8], "little")
            require(flags == 1, f"the bytecode for {source} depends on the file's time")
    print("ok: what was loaded had been compiled by the package")


def schema_tables(connection: Any) -> int:
    return int(connection.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0])


def require_rejected(library: Any, path: Path, key: bytes | None, label: str) -> None:
    connection = library.connect(str(path))
    try:
        if key is not None:
            connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        try:
            schema_tables(connection)
        except library.DatabaseError as error:
            # Any other error, such as a missing or locked file, proves nothing.
            require("file is not a database" in str(error), f"{label}: unexpected error: {error}")
        else:
            require(False, f"{label} could read the schema")
    finally:
        connection.close()
    print(f"ok: {label} is rejected")


def check_database(path: Path, key: bytes) -> None:
    """The right key reads it; a wrong key and plain SQLite do not."""
    from sqlcipher3 import dbapi2 as sqlcipher

    require(path.is_file(), f"there is no database at {path}")
    connection = sqlcipher.connect(str(path))
    try:
        connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        row = connection.execute("PRAGMA cipher_version").fetchone()
        require(row and row[0], "no cipher version")
        print(f"ok: cipher version {row[0]}")
        require(schema_tables(connection) > 0, "the right key found no tables")
        print("ok: the right key opens the database")
    finally:
        connection.close()
    require_rejected(sqlcipher, path, secrets.token_bytes(32), "a wrong key")
    require_rejected(sqlite3, path, None, "plain SQLite")


def check_driver() -> None:
    from napos.data.database import connect

    with tempfile.TemporaryDirectory() as folder:
        path, key = Path(folder) / "fixture.db", secrets.token_bytes(32)
        connection = connect(path, key)
        connection.execute("INSERT INTO setting (name, value) VALUES ('package_check', 'invented')")
        connection.close()
        check_database(path, key)
        reopened = connect(path, key)
        row = reopened.execute("SELECT value FROM setting WHERE name = 'package_check'").fetchone()
        reopened.close()
        require(row == ("invented",), "the fixture row did not come back")
        print("ok: the fixture row reads back")


def check_devices() -> None:
    from napos.devices import ReceiptPrinterSimulator
    from napos.devices.serial_scale import reading_of

    printer = ReceiptPrinterSimulator()
    printer.print_receipt(["Package check receipt", "Total: 1.00"])
    require(
        len(printer.printed) == 1 and "Package check receipt" in printer.printed[0].text,
        "simulated receipt printer did not capture receipt",
    )

    body = b"S 001.25kg"
    checksum = 0
    for byte in body:
        checksum ^= byte
    frame = b"\x01\x02" + body + bytes([checksum]) + b"\x03\x04"
    reading = reading_of(frame, 1.0)
    require(
        reading is not None and reading.weight == 1250 and reading.unit == "kg" and reading.stable,
        "simulated serial scale frame did not parse",
    )
    print("ok: simulated printer and scale pathways work")


def check_screens() -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent
    from PySide6.QtQuick import QQuickView

    from napos.ui.controller import Controller
    from napos.ui.pictures import PICTURE_PROVIDER, PictureProvider
    from napos.ui.window import CUSTOMER_QML, QML, make_view

    app = QGuiApplication(sys.argv[:1])
    controller = Controller()
    view = make_view(controller, mode="demo")  # raises with the QML errors if a screen will not load

    customer = QQuickView()
    customer.engine().addImageProvider(PICTURE_PROVIDER, PictureProvider(controller.picture_bytes))
    customer.setInitialProperties({"app": controller})
    customer.setSource(QUrl.fromLocalFile(str(CUSTOMER_QML)))
    require(
        customer.status() == QQuickView.Status.Ready,
        f"CustomerScreen.qml failed to load: {'; '.join(e.toString() for e in customer.errors())}",
    )

    qml_dir = QML.parent
    for component_name in ("NameScreen.qml", "Keypad.qml"):
        component = QQmlComponent(view.engine(), QUrl.fromLocalFile(str(qml_dir / component_name)))
        require(
            component.status() == QQmlComponent.Status.Ready,
            f"{component_name} failed to compile: {'; '.join(e.toString() for e in component.errors())}",
        )
        obj = component.createWithInitialProperties({"app": controller})
        require(
            obj is not None and not component.isError(),
            f"{component_name} failed to instantiate: {'; '.join(e.toString() for e in component.errors())}",
        )
        del obj, component

    customer.setSource(QUrl())
    view.setSource(QUrl())
    del customer, view, controller, app
    print("ok: main view, customer display, and on-screen keyboard components load")


def check_compliance(prefix: Path) -> None:
    result = verify_installed_runtime(prefix=prefix)
    print(
        f"ok: LGPL Qt runtime compliance verified ({result['shared_libraries_verified']} dynamic shared libraries, "
        "zero denied GPL-only Qt files, SBOM.json and THIRD_PARTY_NOTICES.txt valid)"
    )


def main(arguments: list[str]) -> None:
    if arguments and arguments[0] in {"prepare", "verify", "-h", "--help"}:
        raise SystemExit(compliance_main(arguments))
    prefix, mode = Path(arguments[0]), arguments[1]
    require_installed(prefix)
    if mode == "driver":
        check_driver()
        check_devices()
        check_screens()
        check_compliance(prefix)
        require_compiled(prefix)
    elif mode == "till":
        from napos.data.keys import read_key

        folder = Path(arguments[2])
        check_database(folder / "till.db", read_key(folder / "till.key"))
    else:
        require(False, f"unknown mode {mode}")


if __name__ == "__main__":
    main(sys.argv[1:])
