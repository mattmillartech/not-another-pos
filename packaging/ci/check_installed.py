"""Check an installed till and prepare/verify LGPL-compatible Qt runtime compliance.

    check_installed.py PREFIX driver     the packaged driver and screens
    check_installed.py PREFIX till DIR   the database the installed program made in DIR
    check_installed.py prepare ...       prune staged Qt runtime and emit SBOM/notices
    check_installed.py verify ...        verify installed runtime LGPL compliance

PREFIX is where the package put its Python code. Every check raises on failure.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform as py_platform
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
QT_VERSION = "6.12.1"
APPLICATION_VERSION = "0.0.2"
APPLICATION_LICENSE = "BUSL-1.1"
APPLICATION_CHANGE_LICENSE = "GPL-3.0-or-later"
APPLICATION_LICENSOR = "Matt Millar, carrying on business as Matt Millar Technology Solutions"
APPLICATION_FIRST_DISTRIBUTION_DATE = "2027-01-02"
APPLICATION_CHANGE_DATE = "2031-01-01"
BUSL_MAX_CONVERSION_YEARS = 4
CANONICAL_BUSL_HEADER = (
    "Business Source License 1.1 License text copyright \u00a9 2017 MariaDB Corporation Ab, All Rights Reserved. "
    '"Business Source License" is a trademark of MariaDB Corporation Ab.'
)
CANONICAL_BUSL_HEADER_SHA256 = "b03bae71f835cbfee40907babd8e4f4cd6dbadf049c1752901f2b735723027e4"
CANONICAL_BUSL_BODY = (
    "Terms The Licensor hereby grants you the right to copy, modify, create derivative works, redistribute, and make "
    "non-production use of the Licensed Work. The Licensor may make an Additional Use Grant, above, permitting "
    "limited production use. Effective on the Change Date, or the fourth anniversary of the first publicly available "
    "distribution of a specific version of the Licensed Work under this License, whichever comes first, the Licensor "
    "hereby grants you rights under the terms of the Change License, and the rights granted in the paragraph above "
    "terminate. If your use of the Licensed Work does not comply with the requirements currently in effect as "
    "described in this License, you must purchase a commercial license from the Licensor, its affiliated entities, or "
    "authorized resellers, or you must refrain from using the Licensed Work. All copies of the original and modified "
    "Licensed Work, and derivative works of the Licensed Work, are subject to this License. This License applies "
    "separately for each version of the Licensed Work and the Change Date may vary for each version of the Licensed "
    "Work released by Licensor. You must conspicuously display this License on each original or modified copy of the "
    "Licensed Work. If you receive the Licensed Work in original or modified form from a third party, the terms and "
    "conditions set forth in this License apply to your use of that work. Any use of the Licensed Work in violation "
    "of this License will automatically terminate your rights under this License for the current and all other "
    "versions of the Licensed Work. This License does not grant you any right in any trademark or logo of Licensor or "
    "its affiliates (provided that you may use a trademark or logo of Licensor as expressly required by this "
    "License). TO THE EXTENT PERMITTED BY APPLICABLE LAW, THE LICENSED WORK IS PROVIDED ON AN \u201cAS IS\u201d "
    "BASIS. LICENSOR HEREBY DISCLAIMS ALL WARRANTIES AND CONDITIONS, EXPRESS OR IMPLIED, INCLUDING (WITHOUT "
    "LIMITATION) WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE, NON-INFRINGEMENT, AND TITLE. "
    "MariaDB hereby grants you permission to use this License\u2019s text to license your works, and to refer to it "
    "using the trademark \u201cBusiness Source License\u201d, as long as you comply with the Covenants of Licensor "
    "below. Covenants of Licensor In consideration of the right to use this License\u2019s text and the "
    "\u201cBusiness Source License\u201d name and trademark, Licensor covenants to MariaDB, and to all other "
    "recipients of the licensed work to be provided by Licensor: 1. To specify as the Change License the GPL Version "
    "2.0 or any later version, or a license that is compatible with GPL Version 2.0 or a later version, where "
    "\u201ccompatible\u201d means that software provided under the Change License can be included in a program with "
    "software provided under GPL Version 2.0 or a later version. Licensor may specify additional Change Licenses "
    "without limitation. 2. To either: (a) specify an additional grant of rights to use that does not impose any "
    "additional restriction on the right granted in this License, as the Additional Use Grant; or (b) insert the text "
    "\u201cNone\u201d. 3. To specify a Change Date. 4. Not to modify this License in any other way."
)
CANONICAL_BUSL_BODY_SHA256 = "504949d2b3f3a4589d32644a6996c4b75d6b83d11a1ab47ee26052b429c5ef41"
CANONICAL_BUSL_LICENSED_WORK = (
    f"Not Another POS (NAPOS) (version {APPLICATION_VERSION} and subsequent {APPLICATION_LICENSE}-tagged versions)"
)
CANONICAL_BUSL_ADDITIONAL_USE_GRANT = (
    "You may make production use of the Licensed Work for the internal point-of-sale operations of a Business that "
    "operates no more than two (2) Active Sales Tills in total across all of its locations. For the purposes of this "
    'Additional Use Grant, "Business" includes all entities under common control, and "Active Sales Till" means a '
    "distinct terminal or software instance configured and enabled for live checkout (multiple cashiers sharing one "
    "till count as one Active Sales Till; separate checkout instances count separately). Customer-facing displays, "
    "read-only administration or reporting views, inactive standby or backup terminals, and isolated development, test, "
    "or demo environments do not count as Active Sales Tills. Where the Licensed Work is supplied as part of a "
    "commercial preinstallation or hardware bundle for customers, this Additional Use Grant applies to the supplied "
    "installation only if the supplier has arranged commercial production rights from the Licensor covering that "
    "customer's installation; independently installed copies otherwise qualify under the two-till allowance. Nothing "
    "in this Additional Use Grant restricts or modifies the rights granted by the Business Source License 1.1 to copy, "
    "modify, create derivative works, redistribute, or make non-production use of the Licensed Work; no fee is imposed "
    "merely for copying or redistribution; and nothing in this License authorizes checkout lockout or customer data "
    "lockout."
)
APPROVED_BUSL_PARAMETER_KEYS: tuple[str, ...] = (
    "Licensor",
    "Licensed Work",
    "Additional Use Grant",
    "Change Date",
    "Change License",
)
BUSL_REQUIRED_GRANT_MARKERS: tuple[str, ...] = (
    "two (2) Active Sales Tills",
    "common control",
    "commercial preinstallation or hardware bundle",
    "no fee is imposed merely for copying or redistribution",
    "checkout lockout or customer data lockout",
)
FORBIDDEN_LEGAL_OVERCLAIM_PHRASES: tuple[str, ...] = (
    "counsel-reviewed",
    "attorney-approved",
    "legally guaranteed",
)
NAPOS_SOURCE_URL = "https://github.com/mattmillartech/not-another-pos"
NAPOS_ISSUES_URL = "https://github.com/mattmillartech/not-another-pos/issues"
NAPOS_RELEASES_URL = "https://github.com/mattmillartech/not-another-pos/releases"
CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX = "third-party-source-"
CORRESPONDING_SOURCE_RELEASE_TAG = f"{CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX}qt-{QT_VERSION}"
CORRESPONDING_SOURCE_RELEASE_URL = f"{NAPOS_RELEASES_URL}/tag/{CORRESPONDING_SOURCE_RELEASE_TAG}"
CORRESPONDING_SOURCE_DOWNLOAD_BASE = f"{NAPOS_RELEASES_URL}/download/{CORRESPONDING_SOURCE_RELEASE_TAG}"
CORRESPONDING_SOURCE_RETENTION_POLICY = "retain_source_only_release_when_retiring_installers"
QT_SOURCE_URL = f"https://download.qt.io/official_releases/qt/6.12/{QT_VERSION}/single/"
QT_SOURCE_ARCHIVE = f"qt-everywhere-src-{QT_VERSION}.tar.xz"
QT_SOURCE_ARCHIVE_URL = f"{QT_SOURCE_URL}{QT_SOURCE_ARCHIVE}"
QT_SOURCE_DISTRIBUTOR_URL = f"{CORRESPONDING_SOURCE_DOWNLOAD_BASE}/{QT_SOURCE_ARCHIVE}"
QT_SOURCE_SIZE_BYTES = 444372928
QT_SOURCE_SHA256 = "cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f"
PYSIDE_SOURCE_URL = "https://code.qt.io/cgit/pyside/pyside-setup.git/"
PYSIDE_SOURCE_ARCHIVE = f"pyside-setup-everywhere-src-{QT_VERSION}.tar.xz"
PYSIDE_SOURCE_ARCHIVE_URL = (
    f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{QT_VERSION}-src/{PYSIDE_SOURCE_ARCHIVE}"
)
PYSIDE_SOURCE_DISTRIBUTOR_URL = f"{CORRESPONDING_SOURCE_DOWNLOAD_BASE}/{PYSIDE_SOURCE_ARCHIVE}"
PYSIDE_SOURCE_SIZE_BYTES = 18260624
PYSIDE_SOURCE_SHA256 = "0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300"
PYSIDE_SOURCE_GIT_TAG = f"v{QT_VERSION}"
CORRESPONDING_SOURCE_CHECKSUMS_FILENAME = "vendor-SHA256SUMS"
CORRESPONDING_SOURCE_CHECKSUMS_URL = f"{CORRESPONDING_SOURCE_DOWNLOAD_BASE}/{CORRESPONDING_SOURCE_CHECKSUMS_FILENAME}"
CORRESPONDING_SOURCE_CHECKSUMS_SIZE_BYTES = 206
CORRESPONDING_SOURCE_CHECKSUMS_SHA256 = "bae908c10010a87bb8aa1611ed3dcc2e07569b321d6e8adcfcbedff133038692"
WRITTEN_OFFER_VALIDITY_YEARS = 3

# Exact corresponding-source archives hosted in the distributor-controlled source-only release
# (https://github.com/mattmillartech/not-another-pos/releases/tag/third-party-source-qt-6.12.1).
# Keep this source-only release intact when retiring old NAPOS application installers.
CORRESPONDING_SOURCE_ARCHIVES: dict[str, dict[str, Any]] = {
    QT_SOURCE_ARCHIVE: {
        "component": "Qt 6",
        "version": QT_VERSION,
        "archive_filename": QT_SOURCE_ARCHIVE,
        "size_bytes": QT_SOURCE_SIZE_BYTES,
        "sha256": QT_SOURCE_SHA256,
        "distributor_download_url": QT_SOURCE_DISTRIBUTOR_URL,
        "upstream_reference_url": QT_SOURCE_ARCHIVE_URL,
    },
    PYSIDE_SOURCE_ARCHIVE: {
        "component": "PySide6-Essentials & shiboken6",
        "version": QT_VERSION,
        "archive_filename": PYSIDE_SOURCE_ARCHIVE,
        "size_bytes": PYSIDE_SOURCE_SIZE_BYTES,
        "sha256": PYSIDE_SOURCE_SHA256,
        "distributor_download_url": PYSIDE_SOURCE_DISTRIBUTOR_URL,
        "upstream_reference_url": PYSIDE_SOURCE_ARCHIVE_URL,
        "upstream_git_tag": PYSIDE_SOURCE_GIT_TAG,
    },
}

# Exact unmodified canonical license texts bundled under <prefix>/licenses/ on all 4 platforms.
# Verification enforces immutable SHA-256 and byte-length identity against these digests so
# absent, truncated, or altered license texts fail closed even if SBOM.json is forged.
REQUIRED_BUNDLED_LICENSES: dict[str, dict[str, Any]] = {
    "GPL-3.0-only.txt": {
        "id": "GPL-3.0-only",
        "sha256": "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
        "size_bytes": 35149,
        "applies_to": (
            "BUSL-1.1 Change License text (GPL-3.0-or-later), legacy 0.0.1 application line, "
            "and required companion text for LGPL-3.0-only Section 4(c)"
        ),
    },
    "LGPL-3.0-only.txt": {
        "id": "LGPL-3.0-only",
        "sha256": "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118",
        "size_bytes": 7652,
        "applies_to": "Qt 6.12.1, PySide6-Essentials 6.12.1, and shiboken6 6.12.1 runtime libraries",
    },
    "Apache-2.0.txt": {
        "id": "Apache-2.0",
        "sha256": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
        "size_bytes": 11358,
        "applies_to": "OpenSSL (statically linked by sqlcipher3) and Argon2 reference implementation",
    },
    "BSD-3-Clause-pyserial.txt": {
        "id": "BSD-3-Clause (pyserial)",
        "sha256": "39a457010d512b12b61f8cd8124b7e112ceaa6403c2eb7f3f2d27ec1af691702",
        "size_bytes": 1571,
        "applies_to": "pyserial 3.5",
    },
    "BSD-3-Clause-SQLCipher.txt": {
        "id": "BSD-3-Clause (SQLCipher)",
        "sha256": "81e8ea9a56d5dee2453ee71e455b980d06afb35caff6e773a473aed1df6af506",
        "size_bytes": 1520,
        "applies_to": "SQLCipher Community Edition (statically linked by sqlcipher3)",
    },
}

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

# External Qt / loader / Python override variables cleared during clean-environment verification.
QT_OVERRIDE_ENV_VARS: tuple[str, ...] = (
    "QT_PLUGIN_PATH",
    "QML_IMPORT_PATH",
    "QML2_IMPORT_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QT_QPA_PLATFORMTHEME",
    "QT_STYLE_OVERRIDE",
    "QT_IM_MODULE",
    "QT_LOGGING_RULES",
    "QML_DISK_CACHE_PATH",
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONUSERBASE",
)

# LGPL-3.0-only QML module import allowlist (explicitly excludes VirtualKeyboard, Timeline, Compositor, Lottie, etc.).
ALLOWED_QML_IMPORT_MODULES: frozenset[str] = frozenset(
    {
        "QML",
        "QtQml",
        "QtQml.Models",
        "QtQml.WorkerScript",
        "QtQuick",
        "QtQuick.Controls",
        "QtQuick.Controls.Basic",
        "QtQuick.Controls.Basic.impl",
        "QtQuick.Controls.FluentWinUI3",
        "QtQuick.Controls.FluentWinUI3.impl",
        "QtQuick.Controls.Fusion",
        "QtQuick.Controls.Fusion.impl",
        "QtQuick.Controls.Windows",
        "QtQuick.Controls.Windows.impl",
        "QtQuick.Controls.impl",
        "QtQuick.Layouts",
        "QtQuick.NativeStyle",
        "QtQuick.NativeStyle.controls",
        "QtQuick.NativeStyle.impl",
        "QtQuick.NativeStyle.util",
        "QtQuick.Templates",
        "QtQuick.Window",
    }
)

_TRACE_LOADED_LIB_RE = re.compile(r'qt\.core\.library:\s*"([^"]+)"\s+loaded library')
_TRACE_ALT_LOADED_LIB_RE = re.compile(r'loaded library\s+"([^"]+)"')
_TRACE_LOCAL_QMLDIR_RE = re.compile(
    r"qt\.qml\.import:\s*locateLocalQmldir:\s*(\S+)\s+module's qmldir found at\s+\"([^\"]*)\""
)
_TRACE_ADD_LIB_IMPORT_RE = re.compile(r'qt\.qml\.import:\s*addLibraryImport:\s*\S+\s+"([^"]+)"')
_TRACE_IMPORT_EXT_RE = re.compile(r'qt\.qml\.import:\s*importExtension:\s*\S+\s+loaded\s+"([^"]+)"')
_TRACE_QPA_ERROR_RE = re.compile(r"qt\.qpa\.plugin:\s*(Could not load.*|Could not find.*)")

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
        "license": APPLICATION_LICENSE,
        "source_url": NAPOS_SOURCE_URL,
        "notes": (
            "Source-available application package under unmodified BUSL-1.1 (converts to "
            "GPL-3.0-or-later on each version's fixed Change Date; see installed LICENSE)."
        ),
    },
    "pyside6-essentials": {
        "license": "LGPL-3.0-only",
        "source_url": PYSIDE_SOURCE_URL,
        "corresponding_source_url": CORRESPONDING_SOURCE_RELEASE_URL,
        "notes": (
            "Pruned to minimal LGPL-3.0-only runtime subset (QtCore, QtGui, QtQml, QtQuick, QtWidgets "
            "and required QML/platform/imageformat plugins). GPL-only Qt modules and Qt developer/build tools excluded."
        ),
    },
    "shiboken6": {
        "license": "LGPL-3.0-only",
        "source_url": PYSIDE_SOURCE_URL,
        "corresponding_source_url": CORRESPONDING_SOURCE_RELEASE_URL,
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

SUPPORTED_FONT_EXTENSIONS: frozenset[str] = frozenset({".otf", ".ttf"})

BUNDLED_FONT_CATALOG: dict[str, dict[str, str]] = {
    "Inter-Regular.otf": {
        "family": "Inter",
        "license": "OFL-1.1",
        "source_url": "https://github.com/rsms/inter",
        "license_file": "LICENSE.txt",
    },
    "Inter-Bold.otf": {
        "family": "Inter",
        "license": "OFL-1.1",
        "source_url": "https://github.com/rsms/inter",
        "license_file": "LICENSE.txt",
    },
    "JetBrainsMono-Regular.ttf": {
        "family": "JetBrains Mono",
        "license": "OFL-1.1",
        "source_url": "https://github.com/JetBrains/JetBrainsMono",
        "license_file": "OFL-JetBrainsMono.txt",
    },
}

BUNDLED_FONT_LICENSE_FILES: frozenset[str] = frozenset(meta["license_file"] for meta in BUNDLED_FONT_CATALOG.values())


def _normalize_dist_name(name: str) -> str:
    return "-".join(part for part in name.lower().replace("_", "-").replace(".", "-").split("-") if part)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class BinaryMetadataError(RuntimeError):
    """Raised when an ELF or PE binary cannot be read or has malformed/unsupported metadata."""


def _is_bundled_qt_dep(dep_name: str, *, is_windows: bool) -> bool:
    """Return True if a dynamic dependency name belongs to bundled Qt6/PySide6/Shiboken6."""
    lower = dep_name.lower()
    if is_windows:
        return lower.startswith(("qt6", "pyside6", "shiboken6")) and lower.endswith(".dll")
    return lower.startswith(("libqt6", "libpyside6", "libshiboken6"))


def parse_elf_dt_needed(path: Path) -> list[str]:
    """Parse ELF32/ELF64 ``DT_NEEDED`` shared library names using only Python stdlib.

    Returns ``[]`` only for a valid ELF binary whose dynamic section legitimately
    declares no ``DT_NEEDED`` entries (or has valid section headers with no
    ``SHT_DYNAMIC`` section). Raises ``BinaryMetadataError`` on unreadable,
    malformed, truncated, or unsupported inputs.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BinaryMetadataError(f"Unable to read ELF binary {path}: {exc}") from exc
    if len(data) < 52 or data[:4] != b"\x7fELF":
        raise BinaryMetadataError(f"Invalid ELF magic or truncated header in {path}")

    ei_class = data[4]
    ei_data = data[5]
    if ei_class not in (1, 2) or ei_data not in (1, 2):
        raise BinaryMetadataError(f"Unsupported ELF class/endianness ({ei_class}, {ei_data}) in {path}")
    endian = "<" if ei_data == 1 else ">"

    if ei_class == 2:
        if len(data) < 64:
            raise BinaryMetadataError(f"Truncated ELF64 header in {path}")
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

    sh_struct_size = struct.calcsize(sh_fmt)
    if e_shoff == 0 or e_shnum == 0:
        raise BinaryMetadataError(f"Missing ELF section header table in {path}")
    if e_shentsize < sh_struct_size:
        raise BinaryMetadataError(f"Invalid ELF section header entry size ({e_shentsize}) in {path}")
    if e_shoff + e_shnum * e_shentsize > len(data):
        raise BinaryMetadataError(f"Truncated ELF section header table in {path}")

    sections: list[tuple[int, ...]] = []
    for idx in range(e_shnum):
        off = e_shoff + idx * e_shentsize
        sections.append(struct.unpack_from(sh_fmt, data, off))

    needed: list[str] = []
    sht_dynamic = 6
    dt_null = 0
    dt_needed = 1
    for sec in sections:
        sh_type = sec[1]
        if sh_type != sht_dynamic:
            continue
        sh_offset, sh_size, sh_link, sh_entsize = sec[4], sec[5], sec[6], sec[9]
        if sh_link >= len(sections):
            raise BinaryMetadataError(f"Invalid ELF SHT_DYNAMIC sh_link ({sh_link}) in {path}")
        if sh_offset + sh_size > len(data):
            raise BinaryMetadataError(f"Truncated ELF SHT_DYNAMIC section in {path}")
        if sh_entsize not in (0, dyn_size):
            raise BinaryMetadataError(
                f"Invalid ELF SHT_DYNAMIC entry size ({sh_entsize}, expected {dyn_size}) in {path}"
            )
        if sh_size == 0 or sh_size % dyn_size != 0:
            raise BinaryMetadataError(
                f"Malformed ELF SHT_DYNAMIC section size ({sh_size}, expected non-zero multiple of {dyn_size}) in {path}"
            )
        str_sec = sections[sh_link]
        str_off, str_size = str_sec[4], str_sec[5]
        if str_off + str_size > len(data):
            raise BinaryMetadataError(f"Truncated ELF dynamic string table in {path}")
        strtab = data[str_off : str_off + str_size]
        pos = sh_offset
        end = sh_offset + sh_size
        terminated = False
        while pos + dyn_size <= end:
            d_tag, d_val = struct.unpack_from(dyn_fmt, data, pos)
            pos += dyn_size
            if d_tag == dt_null:
                terminated = True
                break
            if d_tag == dt_needed:
                if d_val >= len(strtab):
                    raise BinaryMetadataError(f"ELF DT_NEEDED string offset {d_val} out of bounds in {path}")
                nul = strtab.find(b"\x00", d_val)
                if nul < 0:
                    raise BinaryMetadataError(f"Unterminated ELF DT_NEEDED string in {path}")
                name = strtab[d_val:nul].decode("utf-8", errors="replace")
                if not name:
                    raise BinaryMetadataError(f"Empty ELF DT_NEEDED string in {path}")
                needed.append(name)
        if not terminated:
            raise BinaryMetadataError(f"Unterminated ELF SHT_DYNAMIC section (missing DT_NULL) in {path}")
    return needed


def parse_pe_imports(path: Path) -> list[str]:
    """Parse PE32/PE32+ import directory DLL names using only Python stdlib.

    Returns ``[]`` only for a valid PE binary whose import directory is
    legitimately absent or empty. Raises ``BinaryMetadataError`` on unreadable,
    malformed, truncated, or unsupported inputs.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BinaryMetadataError(f"Unable to read PE binary {path}: {exc}") from exc
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise BinaryMetadataError(f"Invalid PE DOS header in {path}")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if e_lfanew + 24 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise BinaryMetadataError(f"Invalid or truncated PE header in {path}")

    _machine, num_sections = struct.unpack_from("<HH", data, e_lfanew + 4)
    opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    opt_off = e_lfanew + 24
    if opt_off + opt_size > len(data) or opt_size < 2:
        raise BinaryMetadataError(f"Truncated PE optional header in {path}")

    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic == 0x20B:  # PE32+
        min_opt_size = 112
        dd_off = opt_off + 112
        num_rva_off = opt_off + 108
    elif magic == 0x10B:  # PE32
        min_opt_size = 96
        dd_off = opt_off + 96
        num_rva_off = opt_off + 92
    else:
        raise BinaryMetadataError(f"Unsupported PE optional header magic 0x{magic:x} in {path}")

    if opt_size < min_opt_size:
        raise BinaryMetadataError(f"Truncated PE optional header (size={opt_size}) in {path}")

    sec_off = opt_off + opt_size
    if sec_off + num_sections * 40 > len(data):
        raise BinaryMetadataError(f"Truncated PE section header table in {path}")

    sections: list[tuple[int, int, int, int]] = []
    for idx in range(num_sections):
        off = sec_off + idx * 40
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, off + 8)
        sections.append((vaddr, max(vsize, raw_size), raw_ptr, raw_size))

    num_rva = struct.unpack_from("<I", data, num_rva_off)[0]
    if num_rva < 2:
        return []
    if dd_off + 16 > opt_off + opt_size:
        raise BinaryMetadataError(f"Truncated PE import data directory in {path}")

    import_rva, import_size = struct.unpack_from("<II", data, dd_off + 8)
    if import_rva == 0:
        if import_size != 0:
            raise BinaryMetadataError(
                f"Invalid PE import directory: zero RVA with non-zero size ({import_size}) in {path}"
            )
        return []
    if import_size < 20:
        raise BinaryMetadataError(f"Truncated PE import directory size ({import_size}) in {path}")

    def rva_section_bounds(rva: int) -> tuple[int, int] | None:
        for vaddr, span, raw_ptr, raw_size in sections:
            if vaddr <= rva < vaddr + span:
                delta = rva - vaddr
                if delta < raw_size and raw_ptr + delta < len(data):
                    avail = min(raw_size - delta, len(data) - (raw_ptr + delta))
                    return raw_ptr + delta, avail
        return None

    import_bounds = rva_section_bounds(import_rva)
    if import_bounds is None:
        raise BinaryMetadataError(f"Unmapped PE import directory RVA 0x{import_rva:x} in {path}")
    desc_off, desc_avail = import_bounds
    if import_size > desc_avail:
        raise BinaryMetadataError(
            f"PE import directory (size={import_size}) exceeds mapped section/file bounds ({desc_avail}) in {path}"
        )
    desc_end = desc_off + import_size

    imports: list[str] = []
    terminated = False
    while desc_off + 20 <= desc_end:
        orig_first, time_stamp, fwd_chain, name_rva, first_thunk = struct.unpack_from("<IIIII", data, desc_off)
        desc_off += 20
        if orig_first == 0 and time_stamp == 0 and fwd_chain == 0 and name_rva == 0 and first_thunk == 0:
            terminated = True
            break
        if name_rva == 0:
            continue
        name_bounds = rva_section_bounds(name_rva)
        if name_bounds is None:
            raise BinaryMetadataError(f"Unmapped PE import DLL name RVA 0x{name_rva:x} in {path}")
        name_off, name_avail = name_bounds
        nul = data.find(b"\x00", name_off, name_off + name_avail)
        if nul < 0:
            raise BinaryMetadataError(f"Unterminated PE import DLL name in {path}")
        dll_name = data[name_off:nul].decode("ascii", errors="replace").strip()
        if not dll_name:
            raise BinaryMetadataError(f"Empty PE import DLL name in {path}")
        imports.append(dll_name)
    if not terminated:
        raise BinaryMetadataError(
            f"Unterminated PE import descriptor table within declared directory extent ({import_size} bytes) in {path}"
        )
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

    # Prune any nested QML submodule directory whose module name is not in ALLOWED_QML_IMPORT_MODULES
    # so prepare_runtime() and verify_installed_runtime() enforce the exact same QML module allowlist.
    for qmldir_file in sorted(qml_dir.rglob("qmldir"), key=lambda p: len(p.parts), reverse=True):
        if not qmldir_file.exists():
            continue
        mod_name = qmldir_file.parent.relative_to(qml_dir).as_posix().replace("/", ".")
        if mod_name not in ALLOWED_QML_IMPORT_MODULES:
            _remove_path(qmldir_file.parent)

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
    unresolved_qt_deps: set[tuple[str, str]] = set()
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
            elif _is_bundled_qt_dep(dep, is_windows=False):
                unresolved_qt_deps.add((current.name, dep))

    if unresolved_qt_deps:
        formatted = ", ".join(f"{src} -> {dep}" for src, dep in sorted(unresolved_qt_deps))
        raise RuntimeError(f"Unresolved bundled Qt/PySide6/Shiboken6 ELF dependencies: {formatted}")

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
    unresolved_qt_deps: set[tuple[str, str]] = set()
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
            elif _is_bundled_qt_dep(dep, is_windows=True):
                unresolved_qt_deps.add((current.name, dep))

    if unresolved_qt_deps:
        formatted = ", ".join(f"{src} -> {dep}" for src, dep in sorted(unresolved_qt_deps))
        raise RuntimeError(f"Unresolved bundled Qt/PySide6/Shiboken6 PE dependencies: {formatted}")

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

    # Collect retained Shiboken6 extension module alongside PySide6 bindings for closure and hashing.
    retained_shiboken_bindings: list[Path] = []
    if shiboken_dir.is_dir():
        for entry in sorted(shiboken_dir.iterdir()):
            if entry.is_file() and (
                (is_windows and entry.suffix.lower() == ".pyd")
                or (not is_windows and entry.name.startswith("Shiboken.") and ".so" in entry.name)
            ):
                retained_shiboken_bindings.append(entry)

    roots = [*retained_bindings, *retained_shiboken_bindings, *retained_plugins, *qml_plugin_binaries]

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

    retained_binding_files: list[Path] = [*retained_bindings, *retained_shiboken_bindings]

    # Collect all retained QML module files (qmldir, QML plugin binaries, .qml, .qmltypes) for SHA-256 inventory.
    retained_qml_files: list[Path] = []
    if qml_dir.is_dir():
        for candidate in sorted(qml_dir.rglob("*")):
            if candidate.is_file():
                retained_qml_files.append(candidate)

    return {
        "layout": "windows" if is_windows else "linux",
        "bindings": sorted(p.name for p in retained_bindings),
        "binding_files": sorted(retained_binding_files),
        "shared_libraries": sorted(retained_libs),
        "plugins": sorted(retained_plugins),
        "qml_modules": sorted(retained_qml_modules),
        "qml_files": retained_qml_files,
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
        # and for third-party packages whose wheel metadata lacks a License-Expression (e.g. sqlcipher3).
        # Never mask the application package's own wheel metadata with the static catalog entry.
        effective_license = meta_license if norm == "not-another-pos" else (catalog.get("license") or meta_license)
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
    font_files = sorted(
        (item for item in fonts_dir.rglob("*") if item.is_file() and item.suffix.lower() in SUPPORTED_FONT_EXTENSIONS),
        key=lambda item: item.relative_to(fonts_dir).as_posix(),
    )
    result: list[dict[str, str]] = []
    for font_file in font_files:
        if font_file.parent != fonts_dir or font_file.name not in BUNDLED_FONT_CATALOG:
            raise RuntimeError(
                f"Uncatalogued bundled font binary in {fonts_dir}: {font_file.relative_to(fonts_dir).as_posix()}"
            )
        meta = BUNDLED_FONT_CATALOG[font_file.name]
        license_path = fonts_dir / meta["license_file"]
        if not license_path.is_file():
            raise RuntimeError(
                f"Missing bundled font license text file {license_path.name} for {font_file.name} in {fonts_dir}"
            )
        if not license_path.read_text(encoding="utf-8").strip():
            raise RuntimeError(f"Empty bundled font license text file {license_path} for {font_file.name}")
        result.append(
            {
                "name": font_file.name,
                "family": meta["family"],
                "path": font_file.relative_to(prefix).as_posix(),
                "license": meta["license"],
                "source_url": meta["source_url"],
                "license_file": license_path.relative_to(prefix).as_posix(),
                "license_sha256": _sha256_file(license_path),
                "sha256": _sha256_file(font_file),
            }
        )
    return result


def _collect_bundled_font_licenses(bundled_fonts: list[dict[str, str]]) -> list[dict[str, str]]:
    licenses_by_path: dict[str, dict[str, str]] = {}
    for font in bundled_fonts:
        rel_path = font["license_file"]
        if rel_path not in licenses_by_path:
            licenses_by_path[rel_path] = {
                "name": Path(rel_path).name,
                "path": rel_path,
                "sha256": font["license_sha256"],
            }
    return [licenses_by_path[rel_path] for rel_path in sorted(licenses_by_path)]


def is_protected_corresponding_source_release(tag: str) -> bool:
    """Return True if *tag* is a protected source-only corresponding-source release.

    Source-only releases carrying LGPL/GPL corresponding source (such as
    ``third-party-source-qt-6.12.1``) must be retained when retiring old NAPOS
    application installers or binary releases.
    """
    normalized = tag.strip()
    return normalized == CORRESPONDING_SOURCE_RELEASE_TAG or normalized.startswith(
        CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX
    )


def assert_release_retirement_safe(tags_to_retire: Iterable[str]) -> list[str]:
    """Fail closed if any release scheduled for retirement is a protected source-only release."""
    retirable: list[str] = []
    blocked: list[str] = []
    for raw_tag in tags_to_retire:
        tag = raw_tag.strip()
        if not tag:
            continue
        if is_protected_corresponding_source_release(tag):
            blocked.append(tag)
        else:
            retirable.append(tag)
    if blocked:
        raise RuntimeError(
            "Retention guard blocked retirement of protected corresponding-source release(s): "
            f"{', '.join(sorted(set(blocked)))}. Keep source-only corresponding-source releases intact "
            "when retiring old application installers."
        )
    return retirable


def _corresponding_source_manifest() -> dict[str, Any]:
    """Return structured corresponding-source metadata with exact distributor-hosted asset URLs and retention guard."""
    return {
        "qt_version": QT_VERSION,
        "pyside_version": QT_VERSION,
        "shiboken_version": QT_VERSION,
        "archives": [
            dict(CORRESPONDING_SOURCE_ARCHIVES[QT_SOURCE_ARCHIVE]),
            dict(CORRESPONDING_SOURCE_ARCHIVES[PYSIDE_SOURCE_ARCHIVE]),
        ],
        "distributor_controlled_mechanism": "distributor_hosted_source_release_and_written_offer",
        "distributor_contact_url": NAPOS_ISSUES_URL,
        "distributor_releases_url": NAPOS_RELEASES_URL,
        "distributor_release_tag": CORRESPONDING_SOURCE_RELEASE_TAG,
        "distributor_release_url": CORRESPONDING_SOURCE_RELEASE_URL,
        "distributor_checksums_manifest": {
            "filename": CORRESPONDING_SOURCE_CHECKSUMS_FILENAME,
            "url": CORRESPONDING_SOURCE_CHECKSUMS_URL,
            "size_bytes": CORRESPONDING_SOURCE_CHECKSUMS_SIZE_BYTES,
            "sha256": CORRESPONDING_SOURCE_CHECKSUMS_SHA256,
        },
        "retention_guard": {
            "policy": CORRESPONDING_SOURCE_RETENTION_POLICY,
            "retain_when_retiring_installers": True,
            "protected_release_tag": CORRESPONDING_SOURCE_RELEASE_TAG,
            "protected_release_tag_prefix": CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX,
            "minimum_retention_years": WRITTEN_OFFER_VALIDITY_YEARS,
            "note": (
                f"Retain the source-only release {CORRESPONDING_SOURCE_RELEASE_TAG!r} "
                f"(and any {CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX!r}* release) when retiring old "
                f"application installers; keep corresponding source publicly available for at least "
                f"{WRITTEN_OFFER_VALIDITY_YEARS} years after the last distribution of binaries depending on Qt {QT_VERSION}."
            ),
        },
        "written_offer_validity_years": WRITTEN_OFFER_VALIDITY_YEARS,
        "upstream_links_alone_sufficient": False,
        "status_note": (
            "Upstream qt.io links are provided for reference only and do not by themselves satisfy "
            "LGPL-3.0-only Section 4(d) / GPL-3.0-only Section 6 distributor-controlled corresponding-source "
            f"obligations. Exact corresponding source archives ({QT_SOURCE_ARCHIVE} and {PYSIDE_SOURCE_ARCHIVE}) "
            f"and {CORRESPONDING_SOURCE_CHECKSUMS_FILENAME} are hosted under distributor control in the "
            f"source-only release {CORRESPONDING_SOURCE_RELEASE_URL}, alongside the 3-year written offer via "
            f"{NAPOS_ISSUES_URL}. Keep this source-only release intact when retiring old application installers. "
            "Third-party components remain under their independent licenses and are never relicensed."
        ),
    }


def _add_calendar_years(start: date, years: int) -> date:
    """Return *start* plus *years* calendar years (clamping Feb 29 to Feb 28 in non-leap years)."""
    target_year = start.year + years
    try:
        return start.replace(year=target_year)
    except ValueError:
        return start.replace(year=target_year, day=28)


def _verify_installed_application_distribution(site_packages: Path) -> list[str]:
    """Fail closed if installed not-another-pos distribution is missing, duplicated, or ambiguous/mismatched."""
    errors: list[str] = []
    app_dists = [
        dist
        for dist in importlib.metadata.distributions(path=[str(site_packages)])
        if any(_normalize_dist_name(name) == "not-another-pos" for name in (dist.metadata.get_all("Name") or []))
    ]
    if not app_dists:
        return [f"Installed not-another-pos distribution metadata is missing under {site_packages}"]
    if len(app_dists) > 1:
        versions = [f"{d.version} ({getattr(d, '_path', 'unknown')})" for d in app_dists]
        return [f"Duplicate not-another-pos distributions found under {site_packages}: {', '.join(versions)}"]

    dist = app_dists[0]
    raw_names = dist.metadata.get_all("Name") or []
    if len(raw_names) != 1 or _normalize_dist_name(raw_names[0].strip()) != "not-another-pos":
        errors.append(
            f"Installed not-another-pos distribution Name header must be unique and unambiguous; got {raw_names!r}"
        )

    raw_versions = dist.metadata.get_all("Version") or []
    if len(raw_versions) != 1 or raw_versions[0].strip() != APPLICATION_VERSION:
        errors.append(
            f"Installed not-another-pos distribution version mismatch: expected unique {APPLICATION_VERSION!r}, "
            f"got {raw_versions!r}"
        )

    raw_lic_exprs = dist.metadata.get_all("License-Expression") or []
    raw_legacy_lics = dist.metadata.get_all("License") or []
    if raw_legacy_lics:
        errors.append(
            f"Installed not-another-pos wheel metadata contains unexpected/legacy License header(s): "
            f"{raw_legacy_lics!r}"
        )
    if len(raw_lic_exprs) != 1:
        errors.append(
            f"Installed not-another-pos wheel License-Expression header must appear exactly once; got {raw_lic_exprs!r}"
        )
    elif raw_lic_exprs[0].strip() != APPLICATION_LICENSE:
        errors.append(
            f"Installed not-another-pos wheel license metadata mismatch: expected {APPLICATION_LICENSE!r}, "
            f"got {raw_lic_exprs[0].strip()!r}"
        )

    for clf in dist.metadata.get_all("Classifier") or []:
        if clf.strip().startswith("License ::"):
            errors.append(
                f"Installed not-another-pos wheel metadata contains unexpected License classifier: {clf.strip()!r}"
            )
    return errors


def validate_busl_license_text(
    license_text: str,
    *,
    expected_change_date: str | None = APPLICATION_CHANGE_DATE,
) -> list[str]:
    """Validate canonical unmodified SPDX/MariaDB BUSL-1.1 text, exact unique parameters, and fixed Change Date."""
    errors: list[str] = []
    normalized = license_text.replace("\r\n", "\n")

    lower = normalized.lower()
    for phrase in FORBIDDEN_LEGAL_OVERCLAIM_PHRASES:
        if phrase in lower:
            errors.append(f"LICENSE contains prohibited legal-clearance phrase: {phrase!r}")

    if "\nParameters\n" not in normalized or "\nTerms\n" not in normalized:
        errors.append("LICENSE must contain canonical 'Parameters' and 'Terms' sections")
        return errors
    if normalized.count("\nParameters\n") != 1 or normalized.count("\nTerms\n") != 1:
        errors.append("LICENSE must contain exactly one 'Parameters' section and one 'Terms' section")
        return errors

    header_raw, after_params = normalized.split("\nParameters\n", 1)
    if "\nTerms\n" not in after_params:
        errors.append("LICENSE 'Terms' section must follow 'Parameters'")
        return errors
    params_raw, body_after_terms = after_params.split("\nTerms\n", 1)

    norm_header = " ".join(header_raw.split())
    header_sha = hashlib.sha256(norm_header.encode("utf-8")).hexdigest()
    if norm_header != CANONICAL_BUSL_HEADER or header_sha != CANONICAL_BUSL_HEADER_SHA256:
        errors.append(
            "LICENSE header does not match canonical SPDX/MariaDB BUSL-1.1 header "
            f"(expected sha256={CANONICAL_BUSL_HEADER_SHA256}, got {header_sha})"
        )

    norm_body = " ".join(("Terms\n" + body_after_terms).split())
    body_sha = hashlib.sha256(norm_body.encode("utf-8")).hexdigest()
    if norm_body != CANONICAL_BUSL_BODY or body_sha != CANONICAL_BUSL_BODY_SHA256:
        errors.append(
            "LICENSE Terms and Covenants of Licensor body does not match canonical unmodified SPDX/MariaDB BUSL-1.1 "
            f"(expected sha256={CANONICAL_BUSL_BODY_SHA256}, got {body_sha})"
        )

    params: dict[str, str] = {}
    for raw_line in params_raw.splitlines():
        if not raw_line.strip():
            continue
        match = re.match(r"^([^:\n]+?):\s*(.+?)\s*$", raw_line)
        if not match:
            errors.append(f"LICENSE Parameters contains unexpected/malformed line: {raw_line!r}")
            continue
        key = match.group(1).strip()
        val = match.group(2).strip()
        if key not in APPROVED_BUSL_PARAMETER_KEYS:
            errors.append(f"LICENSE Parameters contains unknown/extra parameter {key!r}")
            continue
        if key in params:
            errors.append(f"LICENSE Parameters contains duplicate {key!r} parameter")
            continue
        params[key] = val

    licensor_val = params.get("Licensor")
    if licensor_val != APPLICATION_LICENSOR:
        errors.append(f"LICENSE Licensor must be {APPLICATION_LICENSOR!r}")

    work_val = params.get("Licensed Work")
    if work_val != CANONICAL_BUSL_LICENSED_WORK:
        errors.append(f"LICENSE Licensed Work must be {CANONICAL_BUSL_LICENSED_WORK!r}; got {work_val!r}")

    grant_val = params.get("Additional Use Grant")
    if grant_val is None:
        errors.append("LICENSE is missing an 'Additional Use Grant:' parameter line")
    elif " ".join(grant_val.split()) != CANONICAL_BUSL_ADDITIONAL_USE_GRANT:
        errors.append("LICENSE Additional Use Grant does not match the approved canonical grant text")

    change_lic_val = params.get("Change License")
    expected_change_lic = f"GNU General Public License v3.0 or later ({APPLICATION_CHANGE_LICENSE})"
    if change_lic_val != expected_change_lic:
        errors.append(f"LICENSE Change License must be {expected_change_lic!r}")

    change_date_val = params.get("Change Date")
    if change_date_val is None:
        errors.append("LICENSE is missing a 'Change Date:' parameter line")
    else:
        if "tbd" in change_date_val.lower():
            errors.append(f"LICENSE Change Date must be a fixed ISO YYYY-MM-DD date, never TBD: {change_date_val!r}")
        else:
            try:
                parsed_cd = date.fromisoformat(change_date_val)
            except ValueError:
                errors.append(f"LICENSE Change Date must be a valid fixed ISO YYYY-MM-DD date; got {change_date_val!r}")
            else:
                first_dist = date.fromisoformat(APPLICATION_FIRST_DISTRIBUTION_DATE)
                max_cd = _add_calendar_years(first_dist, BUSL_MAX_CONVERSION_YEARS)
                if parsed_cd <= first_dist:
                    errors.append(
                        f"LICENSE Change Date ({parsed_cd}) must be after first public distribution ({first_dist})"
                    )
                elif parsed_cd > max_cd:
                    errors.append(
                        f"LICENSE Change Date ({parsed_cd}) exceeds the 4-year BUSL-1.1 ceiling ({max_cd}) "
                        f"from first public distribution ({first_dist})"
                    )
                if expected_change_date is not None and change_date_val != expected_change_date:
                    errors.append(
                        f"LICENSE Change Date ({change_date_val!r}) does not match expected version Change Date "
                        f"({expected_change_date!r})"
                    )
    return errors


def _stage_application_license(
    out_dir: Path,
    license_src_path: Path | None = None,
) -> dict[str, Any]:
    """Copy the repository BUSL-1.1 LICENSE into <out_dir>/LICENSE, validate it, and return SBOM metadata."""
    src_path = (license_src_path or Path(__file__).resolve().parent.parent.parent / "LICENSE").resolve()
    if not src_path.is_file():
        raise RuntimeError(f"Application LICENSE file not found: {src_path}")
    raw_bytes = src_path.read_bytes().replace(b"\r\n", b"\n")
    text = raw_bytes.decode("utf-8")
    lic_errors = validate_busl_license_text(text)
    if lic_errors:
        raise RuntimeError("Application LICENSE failed BUSL-1.1 validation:\n- " + "\n- ".join(lic_errors))
    dest_file = out_dir / "LICENSE"
    dest_file.write_bytes(raw_bytes)
    return {
        "path": "LICENSE",
        "license": APPLICATION_LICENSE,
        "licensor": APPLICATION_LICENSOR,
        "change_license": APPLICATION_CHANGE_LICENSE,
        "sha256": _sha256_file(dest_file),
        "size_bytes": dest_file.stat().st_size,
    }


def _stage_bundled_licenses(
    out_dir: Path,
    licenses_src_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Copy exact unmodified canonical license texts into <out_dir>/licenses/ and verify SHA-256."""
    src_dir = (licenses_src_dir or Path(__file__).resolve().parent.parent / "licenses").resolve()
    if not src_dir.is_dir():
        raise RuntimeError(f"Canonical license source directory not found: {src_dir}")

    dest_dir = out_dir / "licenses"
    dest_dir.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = []
    texts: dict[str, str] = {}
    for filename, spec in sorted(REQUIRED_BUNDLED_LICENSES.items()):
        src_file = src_dir / filename
        if not src_file.is_file():
            raise RuntimeError(f"Missing canonical license text file: {src_file}")
        raw_bytes = src_file.read_bytes().replace(b"\r\n", b"\n")
        dest_file = dest_dir / filename
        dest_file.write_bytes(raw_bytes)
        actual_sha = _sha256_file(dest_file)
        actual_size = dest_file.stat().st_size
        if actual_sha != spec["sha256"] or actual_size != spec["size_bytes"]:
            raise RuntimeError(
                f"Canonical license file {filename} failed integrity check: "
                f"expected sha256={spec['sha256']} ({spec['size_bytes']} B), "
                f"got sha256={actual_sha} ({actual_size} B)"
            )
        entries.append(
            {
                "id": spec["id"],
                "filename": filename,
                "path": f"licenses/{filename}",
                "sha256": actual_sha,
                "size_bytes": actual_size,
                "applies_to": spec["applies_to"],
            }
        )
        texts[filename] = raw_bytes.decode("utf-8")
    return entries, texts


def _collect_wheel_license_texts(site_packages: Path) -> list[tuple[str, str, str]]:
    """Collect third-party copyright/license texts shipped inside installed .dist-info directories."""
    collected: list[tuple[str, str, str]] = []
    seen_norms: set[str] = set()
    dists = sorted(
        importlib.metadata.distributions(path=[str(site_packages)]),
        key=lambda d: _normalize_dist_name(d.metadata.get("Name") or ""),
    )
    for dist in dists:
        raw_name = dist.metadata.get("Name") or ""
        norm = _normalize_dist_name(raw_name)
        if not norm or norm == "not-another-pos" or norm in seen_norms:
            continue
        seen_norms.add(norm)
        dist_path = getattr(dist, "_path", None)
        if not isinstance(dist_path, Path) or not dist_path.is_dir():
            continue
        candidate_files: list[Path] = []
        lic_dir = dist_path / "licenses"
        if lic_dir.is_dir():
            candidate_files.extend(sorted(p for p in lic_dir.rglob("*") if p.is_file()))
        for top in sorted(dist_path.iterdir()):
            if top.is_file() and top.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                candidate_files.append(top)
        parts: list[str] = []
        for lic_file in candidate_files:
            text = lic_file.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()
            if text:
                parts.append(text)
        if parts:
            collected.append((raw_name, dist.version, "\n\n".join(parts)))
    return collected


def _relinking_instructions_for(platform_name: str) -> list[str]:
    if platform_name == "deb":
        return [
            "Debian/Ubuntu (.deb, installed under /opt/napos):",
            "  1. User-accessible license & notice files are installed at:",
            "       /opt/napos/LICENSE",
            "       /opt/napos/THIRD_PARTY_NOTICES.txt",
            "       /opt/napos/SBOM.json",
            "       /opt/napos/THIRD_PARTY_COMPLIANCE.md",
            "       /opt/napos/licenses/LGPL-3.0-only.txt",
            "       /opt/napos/licenses/GPL-3.0-only.txt",
            "  2. Qt 6, PySide6, and Shiboken6 are dynamically linked (.so) under:",
            "       /opt/napos/python/lib/python3.15/site-packages/PySide6/Qt/lib/",
            "       /opt/napos/python/lib/python3.15/site-packages/PySide6/",
            "       /opt/napos/python/lib/python3.15/site-packages/shiboken6/",
            "  3. To replace an LGPL-3.0-only Qt/PySide6/Shiboken6 library with an ABI-compatible",
            "     build, replace the corresponding .so file in-place or prepend your build directory",
            "     via LD_LIBRARY_PATH when invoking /usr/bin/napos or /usr/bin/napos-gui.",
            "  4. Corresponding source versions and distributor-controlled availability are",
            "     specified in Section 6 below.",
        ]
    if platform_name in {"arch", "fedora", "linux"}:
        extra_paths = (
            [
                "       /usr/share/licenses/not-another-pos/THIRD_PARTY_NOTICES.txt",
                "       /usr/share/licenses/not-another-pos/licenses/LGPL-3.0-only.txt",
                "       /usr/share/licenses/not-another-pos/licenses/GPL-3.0-only.txt",
            ]
            if platform_name == "arch"
            else []
        )
        return [
            f"Linux ({platform_name}, installed under /usr/lib/napos-runtime):",
            "  1. User-accessible license & notice files are installed at:",
            "       /usr/lib/napos-runtime/LICENSE",
            "       /usr/lib/napos-runtime/THIRD_PARTY_NOTICES.txt",
            "       /usr/lib/napos-runtime/SBOM.json",
            "       /usr/lib/napos-runtime/licenses/LGPL-3.0-only.txt",
            "       /usr/lib/napos-runtime/licenses/GPL-3.0-only.txt",
            *extra_paths,
            "  2. Qt 6, PySide6, and Shiboken6 are dynamically linked (.so) under:",
            "       /usr/lib/napos-runtime/PySide6/Qt/lib/",
            "       /usr/lib/napos-runtime/PySide6/",
            "       /usr/lib/napos-runtime/shiboken6/",
            "  3. To replace an LGPL-3.0-only Qt/PySide6/Shiboken6 library with an ABI-compatible",
            "     build, replace the corresponding .so file in-place or prepend your build directory",
            "     via LD_LIBRARY_PATH when invoking /usr/bin/napos or /usr/bin/napos-gui.",
            "  4. Corresponding source versions and distributor-controlled availability are",
            "     specified in Section 6 below.",
        ]
    return [
        "Windows (per-user installer under %LOCALAPPDATA%\\Programs\\Not Another POS):",
        "  1. User-accessible license & notice files are installed at:",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\LICENSE",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\THIRD_PARTY_NOTICES.txt",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\SBOM.json",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\THIRD_PARTY_COMPLIANCE.md",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\licenses\\LGPL-3.0-only.txt",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\licenses\\GPL-3.0-only.txt",
        "  2. Qt 6, PySide6, and Shiboken6 are dynamically linked (.dll) under:",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\napos-runtime\\Lib\\site-packages\\PySide6\\",
        "       %LOCALAPPDATA%\\Programs\\Not Another POS\\napos-runtime\\Lib\\site-packages\\shiboken6\\",
        "  3. To replace an LGPL-3.0-only Qt/PySide6/Shiboken6 library with an ABI-compatible",
        "     build, close Not Another POS and replace the corresponding .dll file in-place.",
        "  4. Corresponding source versions and distributor-controlled availability are",
        "     specified in Section 6 below.",
    ]


def _render_third_party_notices(
    sbom: dict[str, Any],
    site_packages: Path,
    license_texts: Mapping[str, str],
    python_root: Path | None = None,
) -> str:
    corr = sbom["corresponding_source"]
    lines: list[str] = [
        "NOT ANOTHER POS - THIRD-PARTY SOFTWARE NOTICES AND LICENSING INFORMATION",
        "=" * 74,
        "",
        f"Platform: {sbom['platform']}",
        f"Architecture: {sbom['architecture']}",
        f"Application License: {sbom['application_license']} (source-available; converts to {APPLICATION_CHANGE_LICENSE} on Change Date — see LICENSE)",
        f"Application Licensor: {APPLICATION_LICENSOR}",
        f"Application Source: {NAPOS_SOURCE_URL}",
        "",
        "PROMINENT LGPL-3.0-ONLY NOTICE & USER RIGHTS",
        "-" * 74,
        f"This package uses Qt {QT_VERSION}, PySide6-Essentials {QT_VERSION}, and shiboken6 {QT_VERSION}",
        "(Copyright (C) The Qt Company Ltd. and other contributors) under the terms",
        "of the GNU Lesser General Public License, version 3 (LGPL-3.0-only).",
        "No third-party component is relicensed. Qt 6 / PySide6 / Shiboken6 are pruned",
        "to an allowlisted LGPL-3.0-only runtime subset (GPL-only Qt modules and Qt",
        "developer/build tools are excluded) and remain dynamically linked so users",
        "can modify, debug, and replace/relink any LGPL-3.0-only shared library with",
        "an ABI-compatible build (LGPL-3.0-only Section 4).",
        "",
        "Exact unmodified copies of the GNU Lesser General Public License v3.0",
        "(licenses/LGPL-3.0-only.txt) and GNU General Public License v3.0",
        "(licenses/GPL-3.0-only.txt), together with third-party copyright and license",
        "texts, are bundled in the installed licenses/ directory and reproduced",
        "verbatim in Sections 7 and 8 of this document.",
        "",
        "1. PYTHON PACKAGES IN THIS RUNTIME",
        "-" * 74,
    ]
    for pkg in sbom["python_packages"]:
        lines.append(f"- {pkg['name']} {pkg['version']}")
        lines.append(f"  License: {pkg['license']}")
        lines.append(f"  Source:  {pkg['source_url']}")
        if "corresponding_source_url" in pkg:
            lines.append(f"  Corresponding Source Release: {pkg['corresponding_source_url']}")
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

    lines.extend(
        [
            "",
            "6. CORRESPONDING SOURCE VERSIONS, HOSTED ARCHIVES & WRITTEN OFFER",
            "-" * 74,
            "Distributor-controlled source-only release:",
            f"  Release Tag: {corr['distributor_release_tag']}",
            f"  Release URL: {corr['distributor_release_url']}",
            (
                f"  Checksums:   {corr['distributor_checksums_manifest']['url']} "
                f"({corr['distributor_checksums_manifest']['size_bytes']} bytes, "
                f"sha256:{corr['distributor_checksums_manifest']['sha256']})"
            ),
            "",
            "Exact corresponding source archives for the bundled LGPL-3.0-only Qt runtime:",
        ]
    )
    for arch in corr["archives"]:
        lines.append(
            f"- {arch['component']} {arch['version']}: {arch['archive_filename']} ({arch['size_bytes']} bytes)"
        )
        lines.append(f"  Distributor download URL: {arch['distributor_download_url']}")
        lines.append(f"  SHA-256:                  {arch['sha256']}")
        lines.append(f"  Upstream reference (informational only): {arch['upstream_reference_url']}")
        if "upstream_git_tag" in arch:
            lines.append(f"  Upstream git tag: {arch['upstream_git_tag']}")
    retention = corr["retention_guard"]
    lines.extend(
        [
            "",
            "IMPORTANT: Links to upstream qt.io servers are provided for reference only",
            "and do NOT by themselves satisfy LGPL-3.0-only Section 4(d) / GPL-3.0-only",
            "Section 6 distributor-controlled corresponding-source obligations.",
            "",
            "RETENTION GUARD (SOURCE-ONLY RELEASE):",
            f"  Protected Release Tag: {retention['protected_release_tag']} (prefix: {retention['protected_release_tag_prefix']}*)",
            f"  Minimum Retention:     {retention['minimum_retention_years']} years after last binary distribution",
            f"  Policy:                {retention['note']}",
            "",
            f"WRITTEN OFFER FOR CORRESPONDING SOURCE (VALID FOR {corr['written_offer_validity_years']} YEARS):",
            f"The distributor of Not Another POS ({NAPOS_SOURCE_URL}) hereby offers, valid",
            f"for at least {corr['written_offer_validity_years']} years from the date you received this package, to provide",
            "any third party with a complete machine-readable copy of the Corresponding",
            f"Source for the bundled LGPL-3.0-only components (Qt {QT_VERSION},",
            f"PySide6-Essentials {QT_VERSION}, and shiboken6 {QT_VERSION}, matching archives",
            f"{QT_SOURCE_ARCHIVE} and {PYSIDE_SOURCE_ARCHIVE}) at no charge beyond the",
            "reasonable cost of physically performing source distribution (or free of",
            "charge via electronic transfer). To request Corresponding Source under this",
            f"offer, download directly from {corr['distributor_release_url']} or open a",
            f"corresponding-source request at: {corr['distributor_contact_url']}",
        ]
    )

    lines.extend(
        [
            "",
            "7. THIRD-PARTY COPYRIGHT & LICENSE TEXTS",
            "-" * 74,
            "Bundled standalone license files under licenses/:",
        ]
    )
    for lic_entry in sbom["license_files"]:
        lines.append(
            f"- {lic_entry['path']} ({lic_entry['id']}, {lic_entry['size_bytes']} bytes, sha256:{lic_entry['sha256']})"
        )
        lines.append(f"  Applies to: {lic_entry['applies_to']}")

    for pkg_name, pkg_ver, lic_text in _collect_wheel_license_texts(site_packages):
        lines.extend(["", f"--- {pkg_name} {pkg_ver} ---", lic_text])

    lines.extend(
        [
            "",
            "--- pyserial 3.5 (BSD-3-Clause) ---",
            license_texts["BSD-3-Clause-pyserial.txt"].strip(),
            "",
            "--- SQLCipher Community Edition (BSD-3-Clause) ---",
            license_texts["BSD-3-Clause-SQLCipher.txt"].strip(),
            "",
            "--- Apache License 2.0 (OpenSSL / Argon2) ---",
            license_texts["Apache-2.0.txt"].strip(),
        ]
    )

    if python_root is not None:
        for cpython_lic in (
            python_root / "LICENSE.txt",
            python_root / "lib" / "python3.15" / "LICENSE.txt",
            python_root / "Lib" / "LICENSE.txt",
        ):
            if cpython_lic.is_file():
                lines.extend(
                    [
                        "",
                        "--- Bundled CPython License (PSF-2.0) ---",
                        cpython_lic.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip(),
                    ]
                )
                break

    if sbom.get("bundled_fonts"):
        lines.extend(
            [
                "",
                "--- Bundled Fonts ---",
            ]
        )
        fonts_dir = site_packages / "napos" / "ui" / "fonts"
        font_license_names: set[str] = set()
        for font in sbom["bundled_fonts"]:
            font_name = str(font.get("name", ""))
            catalog_entry = BUNDLED_FONT_CATALOG.get(font_name)
            lic_rel = font.get("license_file")
            if isinstance(lic_rel, str) and lic_rel:
                lic_name = Path(lic_rel).name
            elif catalog_entry is not None:
                lic_name = catalog_entry["license_file"]
            else:
                raise RuntimeError(f"Bundled font {font_name!r} has no catalogued license file")
            lic_path = fonts_dir / lic_name
            if not lic_path.is_file():
                raise RuntimeError(f"Missing bundled font license text file {lic_path} for font {font_name}")
            font_license_names.add(lic_name)
            lines.append(f"- {font['name']} ({font['path']})")
            if isinstance(lic_rel, str) and lic_rel:
                lines.append(f"  License: {font['license']} | Source: {font['source_url']} | License file: {lic_rel}")
            else:
                lines.append(f"  License: {font['license']} | Source: {font['source_url']}")
        for lic_name in sorted(font_license_names):
            lic_path = fonts_dir / lic_name
            lic_text = lic_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
            if not lic_text:
                raise RuntimeError(f"Empty bundled font license text file {lic_path}")
            lines.extend(
                [
                    "",
                    f"=== BEGIN napos/ui/fonts/{lic_name} ===",
                    lic_text,
                    f"=== END napos/ui/fonts/{lic_name} ===",
                ]
            )

    lines.extend(
        [
            "",
            "8. COMPLETE UNMODIFIED GNU LICENSE TEXTS (LGPL-3.0-only & GPL-3.0-only)",
            "-" * 74,
            "",
            "=== BEGIN licenses/LGPL-3.0-only.txt ===",
            license_texts["LGPL-3.0-only.txt"].rstrip("\n"),
            "=== END licenses/LGPL-3.0-only.txt ===",
            "",
            "=== BEGIN licenses/GPL-3.0-only.txt ===",
            license_texts["GPL-3.0-only.txt"].rstrip("\n"),
            "=== END licenses/GPL-3.0-only.txt ===",
            "",
        ]
    )
    return "\n".join(lines)


def prepare_runtime(
    *,
    platform_name: str,
    prefix: Path,
    site_packages: Path,
    python_root: Path | None = None,
    output_dir: Path | None = None,
    licenses_src_dir: Path | None = None,
) -> dict[str, Any]:
    """Prune staged Qt runtime and generate SBOM.json, THIRD_PARTY_NOTICES.txt, and licenses/."""
    prefix = prefix.resolve()
    site_packages = site_packages.resolve()
    out_dir = (output_dir or prefix).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    app_dist_errors = _verify_installed_application_distribution(site_packages)
    if app_dist_errors:
        raise RuntimeError(
            "Staged not-another-pos distribution failed compliance validation:\n- " + "\n- ".join(app_dist_errors)
        )

    pruned = prune_qt_runtime(site_packages, platform_name)
    python_packages = _collect_python_packages(site_packages)
    sqlcipher_info = _query_sqlcipher_runtime(site_packages)
    bundled_fonts = _collect_bundled_fonts(site_packages, prefix)
    bundled_font_licenses = _collect_bundled_font_licenses(bundled_fonts)
    app_license_file = _stage_application_license(out_dir)
    license_files, license_texts = _stage_bundled_licenses(out_dir, licenses_src_dir)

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
    binding_file_entries = [
        {
            "name": binding.name,
            "path": binding.relative_to(prefix).as_posix(),
            "sha256": _sha256_file(binding),
        }
        for binding in pruned["binding_files"]
    ]
    qml_file_entries = [
        {
            "path": qml_file.relative_to(prefix).as_posix(),
            "sha256": _sha256_file(qml_file),
        }
        for qml_file in pruned["qml_files"]
    ]

    sbom: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "platform": platform_name,
        "architecture": py_platform.machine(),
        "application": "not-another-pos",
        "application_license": APPLICATION_LICENSE,
        "application_license_file": app_license_file,
        "python_packages": python_packages,
        "bundled_cpython": bundled_cpython,
        "sqlcipher_runtime": sqlcipher_info,
        "bundled_fonts": bundled_fonts,
        "bundled_font_licenses": bundled_font_licenses,
        "license_files": license_files,
        "corresponding_source": _corresponding_source_manifest(),
        "qt_runtime": {
            "layout": pruned["layout"],
            "license": "LGPL-3.0-only",
            "dynamic_linking": True,
            "bindings": pruned["bindings"],
            "binding_files": binding_file_entries,
            "qml_modules": pruned["qml_modules"],
            "qml_files": qml_file_entries,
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
    notices_content = _render_third_party_notices(sbom, site_packages, license_texts, python_root=python_root)
    notices_bytes = notices_content.encode("utf-8")
    notices_path.write_bytes(notices_bytes)
    sbom["notices_file"] = {
        "path": "THIRD_PARTY_NOTICES.txt",
        "sha256": _sha256_file(notices_path),
        "size_bytes": len(notices_bytes),
    }
    sbom_path.write_bytes((json.dumps(sbom, indent=2, sort_keys=True) + "\n").encode("utf-8"))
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
    qt_root = pyside_dir if is_windows else pyside_dir / "Qt"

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
            try:
                imports = {name.lower() for name in parse_pe_imports(qtcore_pyd)}
            except BinaryMetadataError as exc:
                errors.append(f"Failed to parse PE imports for {qtcore_pyd}: {exc}")
            else:
                for expected in ("qt6core.dll", "pyside6.abi3.dll", "shiboken6.abi3.dll"):
                    if expected not in imports:
                        errors.append(
                            f"QtCore.pyd is not dynamically linked against {expected} (imports: {sorted(imports)})"
                        )
        roots: list[Path] = []
        if pyside_dir.is_dir():
            roots.extend(p for p in pyside_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pyd")
        if shiboken_dir.is_dir():
            roots.extend(p for p in shiboken_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pyd")
        for sub_dir in (qt_root / "plugins", qt_root / "qml"):
            if sub_dir.is_dir():
                roots.extend(p for p in sub_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".dll")
        if roots:
            try:
                _collect_windows_dll_closure(roots, [pyside_dir, shiboken_dir])
            except RuntimeError as exc:
                errors.append(str(exc))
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
            try:
                needed = parse_elf_dt_needed(qtcore_bindings[0])
            except BinaryMetadataError as exc:
                errors.append(f"Failed to parse ELF DT_NEEDED for {qtcore_bindings[0]}: {exc}")
            else:
                for prefix_name in ("libQt6Core.so", "libpyside6", "libshiboken6"):
                    if not any(dep.startswith(prefix_name) for dep in needed):
                        errors.append(
                            f"{qtcore_bindings[0].name} is not dynamically linked against {prefix_name}* (DT_NEEDED: {needed})"
                        )
        elf_roots: list[Path] = []
        if pyside_dir.is_dir():
            elf_roots.extend(
                p for p in pyside_dir.iterdir() if p.is_file() and p.name.startswith("Qt") and ".so" in p.name
            )
        if shiboken_dir.is_dir():
            elf_roots.extend(
                p for p in shiboken_dir.iterdir() if p.is_file() and p.name.startswith("Shiboken.") and ".so" in p.name
            )
        for sub_dir in (qt_root / "plugins", qt_root / "qml"):
            if sub_dir.is_dir():
                elf_roots.extend(p for p in sub_dir.rglob("*") if p.is_file() and ".so" in p.name)
        if elf_roots:
            try:
                _collect_linux_lib_closure(elf_roots, [qt_lib, pyside_dir, shiboken_dir])
            except RuntimeError as exc:
                errors.append(str(exc))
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

    # 2. SBOM.json, bundled immutable canonical license texts, and THIRD_PARTY_NOTICES.txt.
    sbom_path = notices_root / "SBOM.json"
    notices_path = notices_root / "THIRD_PARTY_NOTICES.txt"
    licenses_dir = notices_root / "licenses"
    sbom: dict[str, Any] = {}
    if not sbom_path.is_file() or sbom_path.stat().st_size == 0:
        errors.append(f"Missing or empty SBOM.json at {sbom_path}")
    else:
        try:
            sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in {sbom_path}: {exc}")

    # 2a. Verify installed application BUSL-1.1 LICENSE exists, is valid, and matches SBOM.json.
    errors.extend(_verify_installed_application_distribution(sp))
    app_license_path = notices_root / "LICENSE"
    if not app_license_path.is_file() or app_license_path.stat().st_size == 0:
        errors.append(f"Missing or empty installed BUSL-1.1 LICENSE at {app_license_path}")
    else:
        app_license_text = app_license_path.read_text(encoding="utf-8", errors="replace")
        for lic_err in validate_busl_license_text(app_license_text):
            errors.append(f"Installed {app_license_path} validation error: {lic_err}")
        if sbom:
            if sbom.get("application_license") != APPLICATION_LICENSE:
                errors.append(
                    f"SBOM.json application_license mismatch: expected {APPLICATION_LICENSE!r}, "
                    f"got {sbom.get('application_license')!r}"
                )
            app_lic_meta = sbom.get("application_license_file")
            if not isinstance(app_lic_meta, dict):
                errors.append("SBOM.json application_license_file section is missing or invalid")
            else:
                actual_app_lic_sha = _sha256_file(app_license_path)
                actual_app_lic_size = app_license_path.stat().st_size
                if (
                    app_lic_meta.get("path") != "LICENSE"
                    or app_lic_meta.get("license") != APPLICATION_LICENSE
                    or app_lic_meta.get("sha256") != actual_app_lic_sha
                    or app_lic_meta.get("size_bytes") != actual_app_lic_size
                ):
                    errors.append(
                        "Installed LICENSE does not match SBOM.json application_license_file identity "
                        f"(recorded sha256={app_lic_meta.get('sha256')}, size={app_lic_meta.get('size_bytes')}; "
                        f"actual sha256={actual_app_lic_sha}, size={actual_app_lic_size})"
                    )

    # 2b. Verify every required unmodified canonical license file exists under licenses/ with exact SHA-256 and size.
    verified_license_texts: dict[str, str] = {}
    for filename, spec in sorted(REQUIRED_BUNDLED_LICENSES.items()):
        lic_path = licenses_dir / filename
        if not lic_path.is_file():
            errors.append(f"Missing required unmodified license text file: {lic_path}")
            continue
        actual_sha = _sha256_file(lic_path)
        actual_size = lic_path.stat().st_size
        if actual_sha != spec["sha256"] or actual_size != spec["size_bytes"]:
            errors.append(
                f"Bundled license file {lic_path} does not match canonical unmodified text "
                f"(expected sha256={spec['sha256']}, {spec['size_bytes']} B; got sha256={actual_sha}, {actual_size} B)"
            )
        else:
            verified_license_texts[filename] = lic_path.read_text(encoding="utf-8")

    if sbom:
        recorded_lic_raw = sbom.get("license_files")
        if not isinstance(recorded_lic_raw, list):
            errors.append("SBOM.json license_files section is missing or not a list")
        else:
            recorded_lic_by_path: dict[str, dict[str, Any]] = {}
            for lic_entry in recorded_lic_raw:
                if not isinstance(lic_entry, dict):
                    errors.append(f"Malformed license_files entry in SBOM.json: {lic_entry!r}")
                    continue
                rel_path = lic_entry.get("path")
                if not isinstance(rel_path, str) or not rel_path:
                    errors.append(f"Malformed license_files entry in SBOM.json (missing path): {lic_entry!r}")
                    continue
                if rel_path in recorded_lic_by_path:
                    errors.append(f"Duplicate license_files path in SBOM.json: {rel_path}")
                    continue
                recorded_lic_by_path[rel_path] = lic_entry
            expected_lic_paths = {f"licenses/{name}" for name in REQUIRED_BUNDLED_LICENSES}
            missing_lic_paths = sorted(expected_lic_paths - recorded_lic_by_path.keys())
            if missing_lic_paths:
                errors.append(f"Required license files missing from SBOM.json license_files: {missing_lic_paths}")
            extra_lic_paths = sorted(recorded_lic_by_path.keys() - expected_lic_paths)
            if extra_lic_paths:
                errors.append(f"Unexpected license files recorded in SBOM.json license_files: {extra_lic_paths}")
            for filename, spec in sorted(REQUIRED_BUNDLED_LICENSES.items()):
                rel_path = f"licenses/{filename}"
                rec = recorded_lic_by_path.get(rel_path)
                if rec is not None and (
                    rec.get("sha256") != spec["sha256"] or rec.get("size_bytes") != spec["size_bytes"]
                ):
                    errors.append(
                        f"SBOM.json license_files identity mismatch for {rel_path}: "
                        f"recorded=({rec.get('sha256')}, {rec.get('size_bytes')}), "
                        f"canonical=({spec['sha256']}, {spec['size_bytes']})"
                    )

        # Verify corresponding_source metadata in SBOM.json.
        corr = sbom.get("corresponding_source")
        if not isinstance(corr, dict):
            errors.append("SBOM.json corresponding_source section is missing or invalid")
        else:
            for key in ("qt_version", "pyside_version", "shiboken_version"):
                if corr.get(key) != QT_VERSION:
                    errors.append(
                        f"SBOM.json corresponding_source.{key} mismatch: expected {QT_VERSION!r}, got {corr.get(key)!r}"
                    )
            if corr.get("upstream_links_alone_sufficient") is not False:
                errors.append("SBOM.json corresponding_source.upstream_links_alone_sufficient must be False")
            validity = corr.get("written_offer_validity_years")
            if not isinstance(validity, int) or validity < WRITTEN_OFFER_VALIDITY_YEARS:
                errors.append(
                    f"SBOM.json corresponding_source.written_offer_validity_years must be >= {WRITTEN_OFFER_VALIDITY_YEARS}"
                )
            for url_key in ("distributor_contact_url", "distributor_releases_url"):
                val = corr.get(url_key)
                if not isinstance(val, str) or not val.startswith("https://"):
                    errors.append(f"SBOM.json corresponding_source.{url_key} is missing or invalid: {val!r}")
            if corr.get("distributor_release_tag") != CORRESPONDING_SOURCE_RELEASE_TAG:
                errors.append(
                    "SBOM.json corresponding_source.distributor_release_tag mismatch: "
                    f"expected {CORRESPONDING_SOURCE_RELEASE_TAG!r}, got {corr.get('distributor_release_tag')!r}"
                )
            if corr.get("distributor_release_url") != CORRESPONDING_SOURCE_RELEASE_URL:
                errors.append(
                    "SBOM.json corresponding_source.distributor_release_url mismatch: "
                    f"expected {CORRESPONDING_SOURCE_RELEASE_URL!r}, got {corr.get('distributor_release_url')!r}"
                )
            checksums_manifest = corr.get("distributor_checksums_manifest")
            if not isinstance(checksums_manifest, dict) or (
                checksums_manifest.get("filename") != CORRESPONDING_SOURCE_CHECKSUMS_FILENAME
                or checksums_manifest.get("url") != CORRESPONDING_SOURCE_CHECKSUMS_URL
                or checksums_manifest.get("size_bytes") != CORRESPONDING_SOURCE_CHECKSUMS_SIZE_BYTES
                or checksums_manifest.get("sha256") != CORRESPONDING_SOURCE_CHECKSUMS_SHA256
            ):
                errors.append(
                    "SBOM.json corresponding_source.distributor_checksums_manifest does not match "
                    f"published {CORRESPONDING_SOURCE_CHECKSUMS_FILENAME} metadata"
                )
            retention = corr.get("retention_guard")
            if not isinstance(retention, dict):
                errors.append("SBOM.json corresponding_source.retention_guard is missing or invalid")
            else:
                if retention.get("policy") != CORRESPONDING_SOURCE_RETENTION_POLICY:
                    errors.append(
                        "SBOM.json corresponding_source.retention_guard.policy mismatch: "
                        f"expected {CORRESPONDING_SOURCE_RETENTION_POLICY!r}, got {retention.get('policy')!r}"
                    )
                if retention.get("retain_when_retiring_installers") is not True:
                    errors.append(
                        "SBOM.json corresponding_source.retention_guard.retain_when_retiring_installers must be True"
                    )
                if retention.get("protected_release_tag") != CORRESPONDING_SOURCE_RELEASE_TAG:
                    errors.append(
                        "SBOM.json corresponding_source.retention_guard.protected_release_tag mismatch: "
                        f"expected {CORRESPONDING_SOURCE_RELEASE_TAG!r}, got {retention.get('protected_release_tag')!r}"
                    )
                if retention.get("protected_release_tag_prefix") != CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX:
                    errors.append(
                        "SBOM.json corresponding_source.retention_guard.protected_release_tag_prefix mismatch: "
                        f"expected {CORRESPONDING_SOURCE_PROTECTED_TAG_PREFIX!r}, "
                        f"got {retention.get('protected_release_tag_prefix')!r}"
                    )
                min_years = retention.get("minimum_retention_years")
                if not isinstance(min_years, int) or min_years < WRITTEN_OFFER_VALIDITY_YEARS:
                    errors.append(
                        "SBOM.json corresponding_source.retention_guard.minimum_retention_years "
                        f"must be >= {WRITTEN_OFFER_VALIDITY_YEARS}"
                    )
            archives = corr.get("archives")
            archives_by_name: dict[str, dict[str, Any]] = {}
            if not isinstance(archives, list):
                errors.append("SBOM.json corresponding_source.archives must be a list")
            else:
                for arch in archives:
                    if not isinstance(arch, dict):
                        errors.append(f"Malformed corresponding_source.archives entry: {arch!r}")
                        continue
                    fname = arch.get("archive_filename")
                    if not isinstance(fname, str) or not fname:
                        errors.append(f"Malformed corresponding_source.archives filename: {arch!r}")
                        continue
                    if fname in archives_by_name:
                        errors.append(f"Duplicate corresponding_source.archives entry: {fname}")
                        continue
                    archives_by_name[fname] = arch
            for required_archive, expected_spec in CORRESPONDING_SOURCE_ARCHIVES.items():
                recorded_arch = archives_by_name.get(required_archive)
                if recorded_arch is None:
                    errors.append(f"SBOM.json corresponding_source.archives missing {required_archive}")
                    continue
                for field in (
                    "version",
                    "size_bytes",
                    "sha256",
                    "distributor_download_url",
                    "upstream_reference_url",
                ):
                    if recorded_arch.get(field) != expected_spec[field]:
                        errors.append(
                            f"SBOM.json corresponding_source.archives[{required_archive}].{field} mismatch: "
                            f"expected {expected_spec[field]!r}, got {recorded_arch.get(field)!r}"
                        )

    # 2b. Verify THIRD_PARTY_NOTICES.txt identity (SBOM SHA-256 + byte length) and embedded full license texts.
    notices_text: str | None = None
    if not notices_path.is_file() or notices_path.stat().st_size == 0:
        errors.append(f"Missing or empty THIRD_PARTY_NOTICES.txt at {notices_path}")
    else:
        notices_text = notices_path.read_text(encoding="utf-8")
        if sbom:
            notices_meta = sbom.get("notices_file")
            if not isinstance(notices_meta, dict):
                errors.append("SBOM.json notices_file section is missing or invalid")
            else:
                actual_notices_sha = _sha256_file(notices_path)
                actual_notices_size = notices_path.stat().st_size
                if (
                    notices_meta.get("path") != "THIRD_PARTY_NOTICES.txt"
                    or notices_meta.get("sha256") != actual_notices_sha
                    or notices_meta.get("size_bytes") != actual_notices_size
                ):
                    errors.append(
                        "THIRD_PARTY_NOTICES.txt does not match SBOM.json notices_file identity "
                        f"(recorded sha256={notices_meta.get('sha256')}, size={notices_meta.get('size_bytes')}; "
                        f"actual sha256={actual_notices_sha}, size={actual_notices_size})"
                    )
        for required_phrase in (
            "LGPL-3.0-only",
            "PySide6",
            "SQLCipher",
            "RELINKING",
            QT_SOURCE_ARCHIVE,
            PYSIDE_SOURCE_ARCHIVE,
            CORRESPONDING_SOURCE_RELEASE_URL,
            QT_SOURCE_DISTRIBUTOR_URL,
            QT_SOURCE_SHA256,
            PYSIDE_SOURCE_DISTRIBUTOR_URL,
            PYSIDE_SOURCE_SHA256,
            CORRESPONDING_SOURCE_CHECKSUMS_URL,
            "RETENTION GUARD",
            "WRITTEN OFFER FOR CORRESPONDING SOURCE",
            NAPOS_ISSUES_URL,
            "GNU LESSER GENERAL PUBLIC LICENSE",
            "GNU GENERAL PUBLIC LICENSE",
            "Chris Liechti",
            "ZETETIC LLC",
        ):
            if required_phrase.lower() not in notices_text.lower():
                errors.append(f"THIRD_PARTY_NOTICES.txt is missing required section/term: {required_phrase}")
        for required_embedded in ("LGPL-3.0-only.txt", "GPL-3.0-only.txt"):
            canonical_text = verified_license_texts.get(required_embedded)
            if canonical_text is not None and canonical_text.rstrip("\n") not in notices_text:
                errors.append(
                    f"THIRD_PARTY_NOTICES.txt does not embed the exact unmodified full text of {required_embedded}"
                )

    # 3. Verify SBOM matches the actual installed runtime.
    pyside_dir = sp / "PySide6"
    is_windows = _is_windows_layout(pyside_dir, str(sbom.get("platform", "")))
    if sbom:
        qt_rt = sbom.get("qt_runtime", {})
        if not isinstance(qt_rt, dict):
            errors.append("SBOM.json qt_runtime section is missing or invalid")
            qt_rt = {}

        def _verify_hashed_entries(entries: Any, label: str, *, require_non_empty: bool = True) -> set[str]:
            if not isinstance(entries, list):
                errors.append(f"SBOM.json {label} section must be a list")
                return set()
            if require_non_empty and not entries:
                errors.append(f"SBOM.json records zero {label}")
            recorded_paths: set[str] = set()
            for entry in entries:
                if not isinstance(entry, dict):
                    errors.append(f"Malformed {label} entry in SBOM.json: {entry!r}")
                    continue
                rel_path = entry.get("path")
                expected_hash = entry.get("sha256")
                if (
                    not isinstance(rel_path, str)
                    or not rel_path
                    or not isinstance(expected_hash, str)
                    or not expected_hash
                ):
                    errors.append(f"Malformed {label} entry in SBOM.json (missing path/sha256): {entry!r}")
                    continue
                if rel_path in recorded_paths:
                    errors.append(f"Duplicate {label} path in SBOM.json: {rel_path}")
                    continue
                recorded_paths.add(rel_path)
                file_path = prefix / rel_path
                if not file_path.is_file():
                    errors.append(f"SBOM.json {label} missing on disk: {rel_path}")
                elif _sha256_file(file_path) != expected_hash:
                    errors.append(f"SBOM.json SHA-256 mismatch for {label} {rel_path}")
            return recorded_paths

        recorded_lib_paths = _verify_hashed_entries(qt_rt.get("shared_libraries"), "shared library")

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

        # Bidirectional check + allowlist enforcement for retained Qt plugins.
        qt_root = pyside_dir if is_windows else pyside_dir / "Qt"
        plugins_dir = qt_root / "plugins"
        recorded_plugin_paths = _verify_hashed_entries(qt_rt.get("plugins"), "plugin")
        plugin_allowlist = ALLOWED_WINDOWS_PLUGINS if is_windows else ALLOWED_LINUX_PLUGINS
        actual_plugin_paths: set[str] = set()
        if plugins_dir.is_dir():
            for item in sorted(plugins_dir.rglob("*")):
                if item.is_file():
                    actual_plugin_paths.add(item.relative_to(prefix).as_posix())
                    rel_parts = item.relative_to(plugins_dir).parts
                    if len(rel_parts) != 2:
                        errors.append(
                            f"Unexpected Qt plugin layout outside allowlist: {item.relative_to(prefix).as_posix()}"
                        )
                    else:
                        subdir, plugin_name = rel_parts
                        allowed_in_subdir = plugin_allowlist.get(subdir)
                        if allowed_in_subdir is None:
                            errors.append(f"Non-allowlisted Qt plugin category present on disk: {subdir}/{plugin_name}")
                        else:
                            ok = (
                                plugin_name.lower() in {n.lower() for n in allowed_in_subdir}
                                if is_windows
                                else plugin_name in allowed_in_subdir
                            )
                            if not ok:
                                errors.append(f"Non-allowlisted Qt plugin present on disk: {subdir}/{plugin_name}")
        unrecorded_plugins = sorted(actual_plugin_paths - recorded_plugin_paths)
        if unrecorded_plugins:
            errors.append(f"Installed Qt plugins missing from SBOM.json: {unrecorded_plugins}")

        # Bidirectional check + allowlist enforcement for retained PySide6/Shiboken6 binding extension files.
        recorded_binding_paths = _verify_hashed_entries(qt_rt.get("binding_files"), "binding")
        actual_binding_paths: set[str] = set()
        actual_pyside_binding_names: list[str] = []
        if pyside_dir.is_dir():
            for item in sorted(pyside_dir.iterdir()):
                if item.is_file() and (
                    (is_windows and item.suffix.lower() == ".pyd")
                    or (not is_windows and item.name.startswith("Qt") and ".so" in item.name)
                ):
                    actual_binding_paths.add(item.relative_to(prefix).as_posix())
                    actual_pyside_binding_names.append(item.name)
                    mod_name = item.name.split(".", 1)[0]
                    if mod_name not in ALLOWED_PYSIDE_MODULES:
                        errors.append(f"Non-allowlisted PySide6 binding present on disk: {item.name}")
        if shiboken_dir.is_dir():
            for item in sorted(shiboken_dir.iterdir()):
                if item.is_file() and (
                    (is_windows and item.suffix.lower() == ".pyd")
                    or (not is_windows and item.name.startswith("Shiboken.") and ".so" in item.name)
                ):
                    actual_binding_paths.add(item.relative_to(prefix).as_posix())
        unrecorded_bindings = sorted(actual_binding_paths - recorded_binding_paths)
        if unrecorded_bindings:
            errors.append(f"Installed PySide6/Shiboken6 bindings missing from SBOM.json: {unrecorded_bindings}")
        recorded_binding_names = qt_rt.get("bindings", [])
        if sorted(actual_pyside_binding_names) != sorted(recorded_binding_names):
            errors.append(
                f"SBOM.json qt_runtime.bindings mismatch: recorded={sorted(recorded_binding_names)}, "
                f"actual={sorted(actual_pyside_binding_names)}"
            )

        # Bidirectional check + allowlist enforcement for retained QML module files and module inventory.
        qml_dir = qt_root / "qml"
        recorded_qml_paths = _verify_hashed_entries(qt_rt.get("qml_files"), "QML file")
        actual_qml_paths: set[str] = set()
        actual_qml_modules: list[str] = []
        if qml_dir.is_dir():
            for item in sorted(qml_dir.rglob("*")):
                if item.is_file():
                    actual_qml_paths.add(item.relative_to(prefix).as_posix())
            for qmldir_file in sorted(qml_dir.rglob("qmldir")):
                mod_name = qmldir_file.parent.relative_to(qml_dir).as_posix().replace("/", ".")
                actual_qml_modules.append(mod_name)
                if mod_name not in ALLOWED_QML_IMPORT_MODULES:
                    errors.append(f"Non-allowlisted QML module present on disk: {mod_name}")
        unrecorded_qml = sorted(actual_qml_paths - recorded_qml_paths)
        if unrecorded_qml:
            errors.append(f"Installed QML files missing from SBOM.json: {unrecorded_qml}")
        recorded_qml_modules = qt_rt.get("qml_modules", [])
        if sorted(actual_qml_modules) != sorted(recorded_qml_modules):
            errors.append(
                f"SBOM.json qt_runtime.qml_modules mismatch: recorded={sorted(recorded_qml_modules)}, "
                f"actual={sorted(actual_qml_modules)}"
            )

        # Bidirectional verification of bundled fonts and their license texts under napos/ui/fonts/.
        fonts_dir = sp / "napos" / "ui" / "fonts"
        recorded_font_paths = _verify_hashed_entries(sbom.get("bundled_fonts", []), "font", require_non_empty=False)
        expected_font_license_paths: set[str] = set()
        recorded_fonts_raw = sbom.get("bundled_fonts", [])
        if isinstance(recorded_fonts_raw, list):
            for font_entry in recorded_fonts_raw:
                if not isinstance(font_entry, dict):
                    continue
                font_name = font_entry.get("name")
                if not isinstance(font_name, str) or font_name not in BUNDLED_FONT_CATALOG:
                    errors.append(f"Uncatalogued bundled font recorded in SBOM.json: {font_name!r}")
                    continue
                meta = BUNDLED_FONT_CATALOG[font_name]
                for field in ("license", "source_url"):
                    if font_entry.get(field) != meta[field]:
                        errors.append(
                            f"SBOM.json bundled font metadata mismatch for {font_name} ({field}): "
                            f"recorded={font_entry.get(field)!r}, expected={meta[field]!r}"
                        )
                expected_lic_rel = (fonts_dir / meta["license_file"]).relative_to(prefix).as_posix()
                expected_font_license_paths.add(expected_lic_rel)
                rec_lic_rel = font_entry.get("license_file")
                rec_lic_sha = font_entry.get("license_sha256")
                if rec_lic_rel != expected_lic_rel:
                    errors.append(
                        f"SBOM.json bundled font license_file mismatch for {font_name}: "
                        f"recorded={rec_lic_rel!r}, expected={expected_lic_rel!r}"
                    )
                lic_disk_path = prefix / expected_lic_rel
                if not lic_disk_path.is_file():
                    errors.append(f"Bundled font license file missing on disk for {font_name}: {expected_lic_rel}")
                elif not isinstance(rec_lic_sha, str) or _sha256_file(lic_disk_path) != rec_lic_sha:
                    errors.append(f"SBOM.json SHA-256 mismatch for font license {expected_lic_rel} ({font_name})")

        recorded_font_license_paths = _verify_hashed_entries(
            sbom.get("bundled_font_licenses", []),
            "font license",
            require_non_empty=bool(recorded_font_paths),
        )
        missing_recorded_font_licenses = sorted(expected_font_license_paths - recorded_font_license_paths)
        if missing_recorded_font_licenses:
            errors.append(
                f"Required bundled font license files missing from SBOM.json bundled_font_licenses: "
                f"{missing_recorded_font_licenses}"
            )
        extra_recorded_font_licenses = sorted(recorded_font_license_paths - expected_font_license_paths)
        if extra_recorded_font_licenses:
            errors.append(
                f"Orphaned/unexpected bundled font license files recorded in SBOM.json bundled_font_licenses: "
                f"{extra_recorded_font_licenses}"
            )

        actual_font_paths: set[str] = set()
        actual_font_license_paths: set[str] = set()
        unexpected_font_dir_files: list[str] = []
        if fonts_dir.is_dir():
            for item in sorted(fonts_dir.rglob("*"), key=lambda p: p.relative_to(fonts_dir).as_posix()):
                if not item.is_file():
                    continue
                rel = item.relative_to(prefix).as_posix()
                if item.suffix.lower() in SUPPORTED_FONT_EXTENSIONS:
                    actual_font_paths.add(rel)
                    if item.parent != fonts_dir or item.name not in BUNDLED_FONT_CATALOG:
                        errors.append(f"Uncatalogued bundled font present on disk: {rel}")
                elif item.parent == fonts_dir and item.name in BUNDLED_FONT_LICENSE_FILES:
                    actual_font_license_paths.add(rel)
                else:
                    unexpected_font_dir_files.append(rel)

        unrecorded_fonts = sorted(actual_font_paths - recorded_font_paths)
        if unrecorded_fonts:
            errors.append(f"Installed bundled fonts missing from SBOM.json: {unrecorded_fonts}")
        orphaned_font_licenses = sorted(actual_font_license_paths - expected_font_license_paths)
        if orphaned_font_licenses:
            errors.append(f"Orphaned/unrecorded bundled font license files present on disk: {orphaned_font_licenses}")
        unrecorded_font_licenses = sorted(
            (actual_font_license_paths & expected_font_license_paths) - recorded_font_license_paths
        )
        if unrecorded_font_licenses:
            errors.append(f"Installed bundled font license files missing from SBOM.json: {unrecorded_font_licenses}")
        if unexpected_font_dir_files:
            errors.append(
                f"Unexpected non-font files present in bundled fonts directory: {sorted(unexpected_font_dir_files)}"
            )

        if notices_text is not None:
            for lic_rel in sorted(recorded_font_license_paths):
                lic_disk_path = prefix / lic_rel
                if lic_disk_path.is_file():
                    expected_lic_text = lic_disk_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
                    if not expected_lic_text:
                        errors.append(f"Bundled font license file is empty on disk: {lic_rel}")
                    elif expected_lic_text not in notices_text:
                        errors.append(
                            f"THIRD_PARTY_NOTICES.txt does not embed the verbatim bundled font license text from {lic_rel}"
                        )

        # Exact bidirectional verification of installed Python package metadata (name, version, license, source).
        actual_pkgs_list = _collect_python_packages(sp)
        actual_pkgs_by_norm = {pkg["normalized_name"]: pkg for pkg in actual_pkgs_list}
        recorded_pkgs_raw = sbom.get("python_packages")
        if not isinstance(recorded_pkgs_raw, list):
            errors.append("SBOM.json python_packages section is missing or not a list")
        else:
            recorded_pkgs_by_norm: dict[str, dict[str, Any]] = {}
            for pkg_entry in recorded_pkgs_raw:
                if not isinstance(pkg_entry, dict):
                    errors.append(f"Malformed python_packages entry in SBOM.json: {pkg_entry!r}")
                    continue
                norm = pkg_entry.get("normalized_name")
                if not isinstance(norm, str) or not norm.strip():
                    errors.append(
                        f"Malformed python_packages entry in SBOM.json (missing normalized_name): {pkg_entry!r}"
                    )
                    continue
                if norm in recorded_pkgs_by_norm:
                    errors.append(f"Duplicate Python package entry in SBOM.json: {norm}")
                    continue
                recorded_pkgs_by_norm[norm] = pkg_entry

            missing_pkgs = sorted(actual_pkgs_by_norm.keys() - recorded_pkgs_by_norm.keys())
            if missing_pkgs:
                errors.append(f"Installed Python packages missing from SBOM.json: {missing_pkgs}")
            extra_pkgs = sorted(recorded_pkgs_by_norm.keys() - actual_pkgs_by_norm.keys())
            if extra_pkgs:
                errors.append(f"Stale/extra Python packages in SBOM.json not installed on disk: {extra_pkgs}")

            for norm in sorted(actual_pkgs_by_norm.keys() & recorded_pkgs_by_norm.keys()):
                actual_pkg = actual_pkgs_by_norm[norm]
                recorded_pkg = recorded_pkgs_by_norm[norm]
                for field in ("version", "license", "wheel_license_metadata", "source_url"):
                    if recorded_pkg.get(field) != actual_pkg.get(field):
                        errors.append(
                            f"SBOM.json Python package metadata mismatch for {norm} ({field}): "
                            f"recorded={recorded_pkg.get(field)!r}, actual={actual_pkg.get(field)!r}"
                        )
                if (
                    "corresponding_source_url" in actual_pkg or "corresponding_source_url" in recorded_pkg
                ) and recorded_pkg.get("corresponding_source_url") != actual_pkg.get("corresponding_source_url"):
                    errors.append(
                        f"SBOM.json Python package metadata mismatch for {norm} (corresponding_source_url): "
                        f"recorded={recorded_pkg.get('corresponding_source_url')!r}, "
                        f"actual={actual_pkg.get('corresponding_source_url')!r}"
                    )
            recorded_app = recorded_pkgs_by_norm.get("not-another-pos")
            if recorded_app is None:
                errors.append("SBOM.json python_packages is missing required 'not-another-pos' entry")
            else:
                if recorded_app.get("version") != APPLICATION_VERSION:
                    errors.append(
                        f"SBOM.json not-another-pos version must be {APPLICATION_VERSION!r}, "
                        f"got {recorded_app.get('version')!r}"
                    )
                if recorded_app.get("license") != APPLICATION_LICENSE:
                    errors.append(
                        f"SBOM.json not-another-pos license must be {APPLICATION_LICENSE!r}, "
                        f"got {recorded_app.get('license')!r}"
                    )
                if recorded_app.get("wheel_license_metadata") != APPLICATION_LICENSE:
                    errors.append(
                        f"SBOM.json not-another-pos wheel_license_metadata must be {APPLICATION_LICENSE!r}, "
                        f"got {recorded_app.get('wheel_license_metadata')!r}"
                    )

    # 4. Verify dynamic library relinking/replacement compliance.
    errors.extend(_verify_dynamic_linking(sp, is_windows))

    if errors:
        raise RuntimeError("Runtime compliance verification failed:\n- " + "\n- ".join(errors))

    return {
        "prefix": str(prefix),
        "site_packages": str(sp),
        "sbom": str(sbom_path),
        "notices": str(notices_path),
        "license_files_verified": len(verified_license_texts),
        "bundled_fonts_verified": len(sbom.get("bundled_fonts", [])),
        "bundled_font_licenses_verified": len(sbom.get("bundled_font_licenses", [])),
        "shared_libraries_verified": len(sbom.get("qt_runtime", {}).get("shared_libraries", [])),
        "plugins_verified": len(sbom.get("qt_runtime", {}).get("plugins", [])),
        "bindings_verified": len(sbom.get("qt_runtime", {}).get("binding_files", [])),
        "qml_files_verified": len(sbom.get("qt_runtime", {}).get("qml_files", [])),
    }


def build_clean_qt_env(
    base_env: Mapping[str, str],
    *,
    backend: str,
    cache_mode: str = "normal",
    cache_dir: Path | None = None,
    enable_trace: bool = True,
) -> dict[str, str]:
    """Return a sanitized environment with external Qt overrides removed."""
    env = dict(base_env)
    for var in QT_OVERRIDE_ENV_VARS:
        env.pop(var, None)
    env["QT_QPA_PLATFORM"] = backend
    env["QT_QUICK_BACKEND"] = "software"
    if enable_trace:
        env["QML_IMPORT_TRACE"] = "1"
        env["QT_DEBUG_PLUGINS"] = "1"
        # Ensure Qt debug/trace output reaches stderr even when captured via pipes (especially on Windows).
        env["QT_ASSUME_STDERR_HAS_CONSOLE"] = "1"
        env["QT_FORCE_STDERR_LOGGING"] = "1"
    if cache_mode == "cold":
        env["QML_DISABLE_DISK_CACHE"] = "1"
        if cache_dir is not None:
            env["XDG_CACHE_HOME"] = str(cache_dir)
    else:
        env.pop("QML_DISABLE_DISK_CACHE", None)
    return env


def _normalize_trace_path(raw_path: str) -> str:
    return raw_path.strip().replace("\\", "/")


def _path_is_within_prefix(raw_path: str, prefix: Path) -> bool:
    norm_raw = _normalize_trace_path(raw_path)
    raw_prefix = _normalize_trace_path(str(prefix)).rstrip("/")
    if not norm_raw:
        return False
    # Handle Windows drive-letter paths case-insensitively on any host (including unit tests on Linux).
    if re.match(r"^[A-Za-z]:/", norm_raw) or re.match(r"^[A-Za-z]:/", raw_prefix):
        if sys.platform == "win32":
            try:
                norm_raw = _normalize_trace_path(str(Path(raw_path).resolve()))
                raw_prefix = _normalize_trace_path(str(prefix.resolve())).rstrip("/")
            except OSError:
                pass
        lhs = norm_raw.lower()
        rhs = raw_prefix.lower()
        return lhs == rhs or lhs.startswith(rhs + "/")
    norm_prefix = _normalize_trace_path(str(prefix.resolve())).rstrip("/")
    try:
        candidate = Path(raw_path).resolve()
        return candidate.is_relative_to(prefix.resolve())
    except OSError:
        return norm_raw == norm_prefix or norm_raw.startswith(norm_prefix + "/")


def _is_non_qt_os_library(raw_lib: str, *, is_windows: bool) -> bool:
    """Return True if a QLibrary trace entry is a non-Qt OS system library (e.g. Win32 user32, Linux Xcursor/dbus)."""
    norm = _normalize_trace_path(raw_lib)
    lower = norm.lower()
    filename = lower.rsplit("/", 1)[-1]
    qt_markers = (
        "qt6",
        "qt5",
        "libqt",
        "pyside",
        "shiboken",
        "qml",
        "/plugins/",
        "/qt/",
        "/qt6/",
        "/qt5/",
        "qwindows",
        "qoffscreen",
        "qminimal",
        "qxcb",
        "qwayland",
        "libq",
        "xdg-shell",
        "bradient",
        "adwaita",
        "platforminputcontext",
        "wayland-egl",
        "wayland-shell",
        "wayland-decoration",
        "xcbglintegration",
    )
    if _is_denied_qt_filename(filename) or any(marker in lower for marker in qt_markers):
        return False
    if is_windows:
        if "/" not in norm:
            return True
        return lower.startswith(("c:/windows/system32/", "c:/windows/syswow64/"))
    if "/" not in norm:
        return True
    return lower.startswith(("/usr/lib/", "/usr/lib64/", "/lib/", "/lib64/"))


def parse_qt_trace(trace_text: str) -> dict[str, Any]:
    """Parse QT_DEBUG_PLUGINS=1 and QML_IMPORT_TRACE=1 output into structured records."""
    loaded_libraries: set[str] = set()
    qml_local_dirs: list[tuple[str, str]] = []
    qml_local_seen: set[tuple[str, str]] = set()
    qml_modules: set[str] = set()
    qml_extensions: set[str] = set()
    qpa_errors: list[str] = []

    for line in trace_text.splitlines():
        m_lib = _TRACE_LOADED_LIB_RE.search(line) or _TRACE_ALT_LOADED_LIB_RE.search(line)
        if m_lib:
            loaded_libraries.add(m_lib.group(1).strip())
            continue

        m_local = _TRACE_LOCAL_QMLDIR_RE.search(line)
        if m_local:
            mod_name, qmldir_path = m_local.group(1).strip(), m_local.group(2).strip()
            qml_modules.add(mod_name)
            pair = (mod_name, qmldir_path)
            if pair not in qml_local_seen:
                qml_local_seen.add(pair)
                qml_local_dirs.append(pair)
            continue

        m_add = _TRACE_ADD_LIB_IMPORT_RE.search(line)
        if m_add:
            qml_modules.add(m_add.group(1).strip())
            continue

        m_ext = _TRACE_IMPORT_EXT_RE.search(line)
        if m_ext:
            qml_extensions.add(m_ext.group(1).strip())
            continue

        m_qpa = _TRACE_QPA_ERROR_RE.search(line)
        if m_qpa:
            qpa_errors.append(m_qpa.group(1).strip())

    return {
        "loaded_libraries": sorted(loaded_libraries),
        "qml_local_dirs": sorted(qml_local_dirs),
        "qml_modules": sorted(qml_modules),
        "qml_extensions": sorted(qml_extensions),
        "qpa_errors": qpa_errors,
    }


def _extract_plugin_relpath(norm_path: str) -> tuple[str, str] | None:
    """Return (plugin_subdir, plugin_filename) if path is inside a Qt plugins/ directory."""
    parts = [part for part in norm_path.split("/") if part]
    lower_parts = [part.lower() for part in parts]
    if "plugins" not in lower_parts:
        return None
    idx = lower_parts.index("plugins")
    if idx + 2 < len(parts):
        return parts[idx + 1], parts[idx + 2]
    return None


def validate_qt_trace(
    trace_text: str,
    prefix: Path,
    *,
    expected_platform_plugin: str | None = None,
    is_windows: bool | None = None,
    strict_allowlist: bool = True,
) -> dict[str, Any]:
    """Validate captured QT_DEBUG_PLUGINS + QML_IMPORT_TRACE output against prefix and LGPL allowlist."""
    parsed = parse_qt_trace(trace_text)
    loaded_libraries: list[str] = parsed["loaded_libraries"]
    qml_local_dirs: list[tuple[str, str]] = parsed["qml_local_dirs"]
    qml_modules: list[str] = parsed["qml_modules"]
    qml_extensions: list[str] = parsed["qml_extensions"]
    qpa_errors: list[str] = parsed["qpa_errors"]

    if is_windows is None:
        is_windows = any(lib.lower().endswith(".dll") for lib in loaded_libraries) or sys.platform == "win32"

    errors: list[str] = []
    if qpa_errors:
        errors.append(f"Qt platform plugin load errors observed: {qpa_errors}")
    if not loaded_libraries:
        errors.append("No loaded Qt libraries/plugins observed in QT_DEBUG_PLUGINS trace")
    if not qml_modules:
        errors.append("No QML module imports observed in QML_IMPORT_TRACE output")

    plugin_allowlist = ALLOWED_WINDOWS_PLUGINS if is_windows else ALLOWED_LINUX_PLUGINS
    loaded_plugins: list[str] = []
    loaded_qml_plugins: list[str] = []

    for raw_lib in loaded_libraries:
        if _is_non_qt_os_library(raw_lib, is_windows=is_windows):
            continue
        norm_lib = _normalize_trace_path(raw_lib)
        filename = norm_lib.rsplit("/", 1)[-1]
        if not _path_is_within_prefix(raw_lib, prefix):
            errors.append(f"System Qt fallback detected: loaded library outside prefix {prefix}: {raw_lib}")
        if _is_denied_qt_filename(filename):
            errors.append(f"Denied GPL-only Qt library/plugin loaded: {raw_lib}")

        plugin_info = _extract_plugin_relpath(norm_lib)
        if plugin_info is not None:
            subdir, plugin_name = plugin_info
            loaded_plugins.append(f"{subdir}/{plugin_name}")
            if strict_allowlist:
                allowed_in_subdir = plugin_allowlist.get(subdir)
                if allowed_in_subdir is None:
                    errors.append(f"Non-allowlisted Qt plugin category loaded: {subdir}/{plugin_name} ({raw_lib})")
                else:
                    if is_windows:
                        ok = plugin_name.lower() in {n.lower() for n in allowed_in_subdir}
                    else:
                        ok = plugin_name in allowed_in_subdir
                    if not ok:
                        errors.append(f"Non-allowlisted Qt plugin loaded: {subdir}/{plugin_name} ({raw_lib})")
        elif "/qml/" in norm_lib.lower():
            loaded_qml_plugins.append(norm_lib)

    for mod_name in qml_modules:
        lower_mod = mod_name.lower()
        if any(sub in lower_mod for sub in DENIED_QT_NAME_SUBSTRINGS):
            errors.append(f"Denied GPL-only QML module imported: {mod_name}")
        elif strict_allowlist and mod_name not in ALLOWED_QML_IMPORT_MODULES:
            errors.append(f"Non-allowlisted QML module imported: {mod_name}")

    for mod_name, qmldir_path in qml_local_dirs:
        if not qmldir_path or qmldir_path.startswith(":/"):
            continue
        if not _path_is_within_prefix(qmldir_path, prefix):
            errors.append(
                f"System QML fallback detected: module {mod_name} resolved outside prefix {prefix}: {qmldir_path}"
            )

    for ext_path in qml_extensions:
        if not ext_path or ext_path.startswith((":/", "qrc:")):
            continue
        if not _path_is_within_prefix(ext_path, prefix):
            errors.append(f"System QML extension fallback detected outside prefix {prefix}: {ext_path}")

    platform_plugin_verified = False
    if expected_platform_plugin is not None:
        expected_key = expected_platform_plugin.lower() if is_windows else expected_platform_plugin
        loaded_basenames = [
            (
                _normalize_trace_path(lib).rsplit("/", 1)[-1].lower()
                if is_windows
                else _normalize_trace_path(lib).rsplit("/", 1)[-1]
            )
            for lib in loaded_libraries
        ]
        if expected_key not in loaded_basenames:
            errors.append(
                f"Expected platform plugin {expected_platform_plugin!r} was not loaded (loaded: {loaded_libraries})"
            )
        else:
            platform_plugin_verified = True

    if errors:
        raise RuntimeError("Qt runtime trace verification failed:\n- " + "\n- ".join(errors))

    return {
        "loaded_libraries": loaded_libraries,
        "loaded_plugins": sorted(set(loaded_plugins)),
        "loaded_qml_plugins": sorted(set(loaded_qml_plugins)),
        "qml_modules": qml_modules,
        "qml_local_dirs": qml_local_dirs,
        "platform_plugin_verified": platform_plugin_verified,
    }


def _inspect_loaded_qt_modules_linux(prefix: Path) -> list[str]:
    """Return any Qt/PySide6/Shiboken6 shared objects mapped in /proc/self/maps outside prefix."""
    maps_file = Path("/proc/self/maps")
    if not maps_file.is_file():
        return []
    outside: set[str] = set()
    qt_markers = ("libqt6", "libqt5", "libpyside6", "libshiboken6", "/pyside6/", "/shiboken6/", "/qt6/", "/qt5/")
    for line in maps_file.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        mapped = parts[5].strip()
        if not mapped.startswith("/"):
            continue
        # Strip trailing " (deleted)" if present.
        mapped = mapped.removesuffix(" (deleted)")
        lower = mapped.lower()
        if any(marker in lower for marker in qt_markers) and not _path_is_within_prefix(mapped, prefix):
            outside.add(mapped)
    return sorted(outside)


def _inspect_loaded_qt_modules_windows(prefix: Path) -> list[str]:
    """Return any Qt/PySide6/Shiboken6 DLLs loaded in the current Windows process outside prefix."""
    if sys.platform != "win32":
        return []
    try:
        windll: Any = getattr(ctypes, "windll", None)
        if windll is None:
            return []
        kernel32 = windll.kernel32
        psapi = windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.EnumProcessModules.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        psapi.EnumProcessModules.restype = ctypes.c_bool
        psapi.GetModuleFileNameExW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_ulong,
        ]
        psapi.GetModuleFileNameExW.restype = ctypes.c_ulong
        h_process = kernel32.GetCurrentProcess()
        array_type = ctypes.c_void_p * 1024
        modules = array_type()
        cb_needed = ctypes.c_ulong(0)
        if not psapi.EnumProcessModules(
            h_process, ctypes.byref(modules), ctypes.sizeof(modules), ctypes.byref(cb_needed)
        ):
            return []
        count = min(cb_needed.value // ctypes.sizeof(ctypes.c_void_p), 1024)
        buf = ctypes.create_unicode_buffer(1024)
        outside: set[str] = set()
        qt_markers = ("qt6", "qt5", "pyside6", "shiboken6", "qwindows.dll", "qoffscreen.dll", "qminimal.dll")
        for idx in range(count):
            length = psapi.GetModuleFileNameExW(h_process, ctypes.c_void_p(modules[idx]), buf, len(buf))
            if length <= 0:
                continue
            mod_path = buf.value
            lower = mod_path.lower()
            if any(marker in lower for marker in qt_markers) and not _path_is_within_prefix(mod_path, prefix):
                outside.add(mod_path)
        return sorted(outside)
    except (AttributeError, OSError):
        return []


def check_no_system_qt_fallback(prefix: Path) -> None:
    """Assert zero external Qt overrides and zero system-provided Qt libraries/paths outside prefix."""
    from PySide6.QtCore import QLibraryInfo

    resolved_prefix = prefix.resolve()
    for var in (
        "QT_PLUGIN_PATH",
        "QML_IMPORT_PATH",
        "QML2_IMPORT_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "LD_LIBRARY_PATH",
    ):
        val = os.environ.get(var, "").strip()
        if val:
            require(
                False,
                f"External Qt/loader override {var}={val!r} must be unset for clean-environment qualification",
            )

    for label, lib_path_enum in (
        ("PluginsPath", QLibraryInfo.LibraryPath.PluginsPath),
        ("QmlImportsPath", QLibraryInfo.LibraryPath.QmlImportsPath),
        ("LibrariesPath", QLibraryInfo.LibraryPath.LibrariesPath),
    ):
        qt_path = QLibraryInfo.path(lib_path_enum)
        require(
            bool(qt_path) and _path_is_within_prefix(qt_path, resolved_prefix),
            f"QLibraryInfo.{label} resolved outside prefix {resolved_prefix}: {qt_path!r}",
        )

    if sys.platform == "win32":
        outside = _inspect_loaded_qt_modules_windows(resolved_prefix)
    else:
        outside = _inspect_loaded_qt_modules_linux(resolved_prefix)
    require(
        not outside,
        f"System-provided Qt libraries loaded outside installed prefix {resolved_prefix}: {outside}",
    )
    print(f"ok: zero system-provided Qt libraries or paths loaded outside {resolved_prefix}")


def _parse_semver_tuple(version: str) -> tuple[int, ...]:
    parts = version.strip().split(".")
    if not parts or not all(part.isdigit() for part in parts):
        raise ValueError(f"Non-numeric version string: {version!r}")
    return tuple(int(part) for part in parts)


def verify_repository_license_consistency(
    repo_root: Path,
    *,
    run_attempt: int = 1,
    event_name: str = "",
) -> dict[str, Any]:
    """Fail-closed repository consistency & legacy-rerun gate for BUSL-1.1 (0.0.2+) packaging."""
    repo_root = repo_root.resolve()
    errors: list[str] = []

    pyproject_path = repo_root / "pyproject.toml"
    if not pyproject_path.is_file():
        raise RuntimeError(f"Missing pyproject.toml at {pyproject_path}")
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = pyproject.get("project", {})
    version = str(project.get("version", "")).strip()
    pkg_license = str(project.get("license", "")).strip()
    description = str(project.get("description", "")).strip()

    try:
        ver_tuple = _parse_semver_tuple(version)
    except ValueError as exc:
        errors.append(f"pyproject.toml has invalid version: {exc}")
        ver_tuple = (0, 0, 0)

    if ver_tuple < _parse_semver_tuple(APPLICATION_VERSION):
        errors.append(
            f"Refusing to package legacy version {version!r} (< {APPLICATION_VERSION!r}); "
            f"official binary publication requires BUSL-1.1 version >= {APPLICATION_VERSION} "
            f"(event={event_name or 'unknown'}, run_attempt={run_attempt})"
        )

    if pkg_license != APPLICATION_LICENSE:
        errors.append(f"pyproject.toml project.license must be {APPLICATION_LICENSE!r}, got {pkg_license!r}")

    if "open-source" in description.lower() or "open source" in description.lower():
        errors.append(f"pyproject.toml description must not mislabel BUSL-1.1 as open source: {description!r}")

    # 1. Verify root LICENSE file.
    license_path = repo_root / "LICENSE"
    if not license_path.is_file():
        errors.append(f"Missing root LICENSE file at {license_path}")
    else:
        license_text = license_path.read_text(encoding="utf-8")
        errors.extend(validate_busl_license_text(license_text))

    # 2. Verify uv.lock records matching not-another-pos version.
    lock_path = repo_root / "uv.lock"
    if not lock_path.is_file():
        errors.append(f"Missing uv.lock at {lock_path}")
    else:
        lock_data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
        lock_pkgs = [pkg for pkg in lock_data.get("package", []) if pkg.get("name") == "not-another-pos"]
        if len(lock_pkgs) != 1:
            errors.append(f"Expected exactly one not-another-pos entry in uv.lock, found {len(lock_pkgs)}")
        elif str(lock_pkgs[0].get("version", "")) != version:
            errors.append(
                f"uv.lock not-another-pos version ({lock_pkgs[0].get('version')!r}) "
                f"does not match pyproject.toml ({version!r})"
            )

    # 3. Verify CHANGE_DATES.md records legacy 0.0.1 GPL and current BUSL-1.1 version with valid <=4y Change Date.
    ledger_path = repo_root / "CHANGE_DATES.md"
    if not ledger_path.is_file():
        errors.append(f"Missing version-specific Change Date ledger at {ledger_path}")
    else:
        ledger_text = ledger_path.read_text(encoding="utf-8")
        if APPLICATION_LICENSOR not in ledger_text:
            errors.append(f"CHANGE_DATES.md is missing Licensor {APPLICATION_LICENSOR!r}")
        for phrase in FORBIDDEN_LEGAL_OVERCLAIM_PHRASES:
            if phrase in ledger_text.lower():
                errors.append(f"CHANGE_DATES.md contains prohibited legal-clearance phrase: {phrase!r}")

        legacy_row = re.search(
            r"(?m)^\|\s*`0\.0\.1`\s*\|\s*`GPL-3\.0-or-later`\s*\|",
            ledger_text,
        )
        if not legacy_row:
            errors.append("CHANGE_DATES.md is missing the preserved legacy `0.0.1` (`GPL-3.0-or-later`) entry")

        current_row = re.search(
            rf"(?m)^\|\s*`{re.escape(version)}`\s*\|\s*`{re.escape(APPLICATION_LICENSE)}`\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*`{re.escape(APPLICATION_CHANGE_LICENSE)}`\s*\|",
            ledger_text,
        )
        if not current_row:
            errors.append(
                f"CHANGE_DATES.md is missing a valid `{version}` | `{APPLICATION_LICENSE}` | ... | `{APPLICATION_CHANGE_LICENSE}` row"
            )
        else:
            dist_raw = current_row.group(1).strip().strip("`")
            change_raw = current_row.group(2).strip().strip("`")
            if "tbd" in dist_raw.lower() or "tbd" in change_raw.lower():
                errors.append(
                    f"CHANGE_DATES.md `{version}` must record fixed ISO YYYY-MM-DD dates, never TBD: "
                    f"dist={dist_raw!r}, change={change_raw!r}"
                )
            else:
                try:
                    dist_date = date.fromisoformat(dist_raw)
                    change_date = date.fromisoformat(change_raw)
                except ValueError:
                    errors.append(
                        f"CHANGE_DATES.md `{version}` dates must both be valid fixed ISO YYYY-MM-DD dates; "
                        f"got dist={dist_raw!r}, change={change_raw!r}"
                    )
                else:
                    max_change_date = _add_calendar_years(dist_date, BUSL_MAX_CONVERSION_YEARS)
                    if change_date <= dist_date:
                        errors.append(
                            f"CHANGE_DATES.md `{version}` Change Date ({change_date}) must be after first public "
                            f"distribution date ({dist_date})"
                        )
                    elif change_date > max_change_date:
                        errors.append(
                            f"CHANGE_DATES.md `{version}` Change Date ({change_date}) exceeds the 4-year BUSL-1.1 "
                            f"ceiling ({max_change_date}) from first public distribution ({dist_date})"
                        )
                    if change_raw != APPLICATION_CHANGE_DATE:
                        errors.append(
                            f"CHANGE_DATES.md `{version}` Change Date ({change_raw!r}) does not match "
                            f"expected Change Date ({APPLICATION_CHANGE_DATE!r})"
                        )
                    if license_path.is_file():
                        lic_cd = re.search(r"(?m)^Change Date:\s*(.+?)\s*$", license_path.read_text(encoding="utf-8"))
                        if lic_cd and lic_cd.group(1).strip() != change_raw:
                            errors.append(
                                f"LICENSE Change Date ({lic_cd.group(1).strip()!r}) does not match "
                                f"CHANGE_DATES.md ({change_raw!r})"
                            )

    # 4. Verify all 4 packaging manifests align on version and BUSL-1.1.
    pkgbuild_path = repo_root / "packaging" / "arch" / "PKGBUILD"
    if pkgbuild_path.is_file():
        pkgbuild = pkgbuild_path.read_text(encoding="utf-8")
        if f"pkgver={version}" not in pkgbuild:
            errors.append(f"packaging/arch/PKGBUILD pkgver does not match {version!r}")
        if f"license=('{APPLICATION_LICENSE}')" not in pkgbuild:
            errors.append(f"packaging/arch/PKGBUILD license must be ({APPLICATION_LICENSE!r})")
    else:
        errors.append(f"Missing {pkgbuild_path}")

    spec_path = repo_root / "packaging" / "fedora" / "not-another-pos.spec"
    if spec_path.is_file():
        spec_text = spec_path.read_text(encoding="utf-8")
        if not re.search(rf"(?m)^Version:\s*{re.escape(version)}\s*$", spec_text):
            errors.append(f"packaging/fedora/not-another-pos.spec Version does not match {version!r}")
        if not re.search(rf"(?m)^License:\s*{re.escape(APPLICATION_LICENSE)}\s*$", spec_text):
            errors.append(f"packaging/fedora/not-another-pos.spec License must be {APPLICATION_LICENSE!r}")
    else:
        errors.append(f"Missing {spec_path}")

    deb_changelog_path = repo_root / "packaging" / "debian" / "changelog"
    if deb_changelog_path.is_file():
        first_line = (
            deb_changelog_path.read_text(encoding="utf-8").splitlines()[0] if deb_changelog_path.stat().st_size else ""
        )
        if not first_line.startswith(f"not-another-pos ({version}-"):
            errors.append(f"packaging/debian/changelog top entry ({first_line!r}) does not match version {version!r}")
    else:
        errors.append(f"Missing {deb_changelog_path}")

    deb_copyright_path = repo_root / "packaging" / "debian" / "copyright"
    if deb_copyright_path.is_file():
        deb_copyright = deb_copyright_path.read_text(encoding="utf-8")
        if f"License: {APPLICATION_LICENSE}" not in deb_copyright:
            errors.append(f"packaging/debian/copyright missing 'License: {APPLICATION_LICENSE}'")
        if APPLICATION_LICENSOR not in deb_copyright:
            errors.append(f"packaging/debian/copyright missing Licensor {APPLICATION_LICENSOR!r}")
    else:
        errors.append(f"Missing {deb_copyright_path}")

    for doc_rel in ("README.md", "CHANGE_DATES.md", "packaging/THIRD_PARTY_COMPLIANCE.md"):
        doc_path = repo_root / doc_rel
        if doc_path.is_file():
            doc_lower = doc_path.read_text(encoding="utf-8").lower()
            for phrase in FORBIDDEN_LEGAL_OVERCLAIM_PHRASES:
                if phrase in doc_lower:
                    errors.append(f"{doc_rel} contains prohibited legal-clearance phrase: {phrase!r}")

    if errors:
        raise RuntimeError("Release license/version gate failed:\n- " + "\n- ".join(errors))

    return {
        "version": version,
        "license": APPLICATION_LICENSE,
        "licensor": APPLICATION_LICENSOR,
        "change_license": APPLICATION_CHANGE_LICENSE,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare and verify LGPL-compatible Qt runtime and BUSL-1.1 compliance."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="Prune staged Qt runtime and generate SBOM.json + THIRD_PARTY_NOTICES.txt.")
    prep.add_argument("--platform", required=True, choices=("deb", "arch", "fedora", "windows", "linux"))
    prep.add_argument("--prefix", required=True, type=Path)
    prep.add_argument("--site-packages", required=True, type=Path)
    prep.add_argument("--python-root", type=Path, default=None)
    prep.add_argument("--output-dir", type=Path, default=None)

    ver = sub.add_parser(
        "verify", help="Verify an installed package prefix for LGPL Qt runtime and BUSL-1.1 compliance."
    )
    ver.add_argument("--prefix", required=True, type=Path)
    ver.add_argument("--site-packages", type=Path, default=None)
    ver.add_argument("--notice-dir", type=Path, default=None)

    gate = sub.add_parser(
        "verify-release-gate",
        help="Verify repository BUSL-1.1 license/version/ledger consistency and block legacy 0.0.1 binary replays.",
    )
    gate.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent.parent)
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
            f"ok: verified LGPL Qt runtime and BUSL-1.1 compliance at {result['prefix']} "
            f"({result['shared_libraries_verified']} dynamic shared libraries verified, zero denied GPL-only Qt files)"
        )
        return 0
    if args.command == "verify-release-gate":
        run_attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "1") or "1")
        event_name = os.environ.get("GITHUB_EVENT_NAME", "")
        summary = verify_repository_license_consistency(
            args.repo_root,
            run_attempt=run_attempt,
            event_name=event_name,
        )
        print(
            f"ok: release license/version gate passed "
            f"(version={summary['version']}, license={summary['license']}, change_license={summary['change_license']})"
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


def check_screens(*, exercise_workflows: bool = False, prefix: Path | None = None) -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent
    from PySide6.QtQuick import QQuickView
    from PySide6.QtWidgets import QApplication

    from napos.devices import ReceiptPrinterSimulator
    from napos.domain.scale import ScaleSimulator
    from napos.ui.controller import Controller, demo_till
    from napos.ui.pictures import PICTURE_PROVIDER, PictureProvider
    from napos.ui.window import CUSTOMER_QML, QML, make_view, use_bundled_font

    app = QApplication(sys.argv[:1])
    use_bundled_font()
    printer = ReceiptPrinterSimulator()
    scale = ScaleSimulator()
    controller = Controller(till=demo_till(), printer=printer, scale=scale)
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

    if exercise_workflows:
        view.show()
        customer.show()
        app.processEvents()

        # 1. Start shift and verify application-owned on-screen keyboard (NameScreen / nameKey).
        controller.start("Alex")
        controller.openSearch()
        controller.nameKey("a")
        controller.nameKey("p")
        app.processEvents()
        require(
            controller._naming is not None and controller._naming.text.lower() == "ap",
            "On-screen keyboard (nameKey) workflow did not update naming buffer",
        )
        controller.nameCancel()
        app.processEvents()

        # 2. Add a catalog item to cart.
        product_key = next(
            (key for key, product in controller.products.items() if not product.weighed and product.price > 0),
            None,
        )
        require(product_key is not None, "No non-weighed demo product found in catalog")
        assert product_key is not None
        controller.tap(product_key)
        app.processEvents()
        require(
            controller.sale.total > 0 and len(controller.sale.lines) == 1,
            f"Catalog/cart workflow failed: total={controller.sale.total}, lines={len(controller.sale.lines)}",
        )

        # 3. Tender exact cash and verify simulated receipt printer output.
        controller.go("pay")
        controller.payMode("cash")
        controller.quickCash(controller.sale.total)
        controller.acceptCash()
        app.processEvents()
        require(
            len(printer.printed) >= 1,
            "Cash tender workflow did not produce a simulated receipt",
        )

        # 4. Simulated serial scale workflow.
        check_devices()

        if prefix is not None:
            check_no_system_qt_fallback(prefix)

        customer.close()
        view.close()
        app.processEvents()

    customer.setSource(QUrl())
    view.setSource(QUrl())
    del customer, view, controller, app
    if exercise_workflows:
        print("ok: full startup, customer display, catalog/cart/tender/receipt, scale, and on-screen keyboard verified")
    else:
        print("ok: main view, customer display, and on-screen keyboard components load")


def check_compliance(prefix: Path) -> None:
    result = verify_installed_runtime(prefix=prefix)
    print(
        f"ok: LGPL Qt runtime compliance verified ({result['shared_libraries_verified']} dynamic shared libraries, "
        f"{result['plugins_verified']} plugins, {result['bindings_verified']} bindings, "
        f"{result['qml_files_verified']} QML files, {result['license_files_verified']} canonical license texts, "
        "zero denied GPL-only Qt files, SBOM.json and THIRD_PARTY_NOTICES.txt valid)"
    )


def _print_trace_summary(
    *,
    backend: str,
    cache_mode: str,
    summary: dict[str, Any],
    expected_plugin: str | None,
) -> None:
    print(
        f"ok: traced Qt runtime qualification passed "
        f"[backend={backend}, cache={cache_mode}, expected_plugin={expected_plugin or 'any'}]"
    )
    print(f"    loaded Qt plugins ({len(summary['loaded_plugins'])}): {', '.join(summary['loaded_plugins']) or 'none'}")
    print(
        f"    loaded QML plugins ({len(summary['loaded_qml_plugins'])}): "
        f"{', '.join(p.rsplit('/', 1)[-1] for p in summary['loaded_qml_plugins']) or 'none'}"
    )
    print(f"    resolved QML modules ({len(summary['qml_modules'])}): {', '.join(summary['qml_modules'])}")
    print("    system Qt fallback: none (100% inside installed prefix, zero GPL-only loads)")


def _run_trace_verify(prefix: Path, extra_args: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="check_installed.py PREFIX trace-verify")
    parser.add_argument("--backend", required=True)
    parser.add_argument("--cache-mode", choices=("normal", "cold"), default="normal")
    parser.add_argument("--expected-plugin", default=None)
    parser.add_argument("--trace-file", type=Path, default=None)
    opts = parser.parse_args(extra_args)

    if opts.trace_file is not None:
        trace_text = opts.trace_file.read_text(encoding="utf-8", errors="replace")
        summary = validate_qt_trace(
            trace_text,
            prefix,
            expected_platform_plugin=opts.expected_plugin,
        )
        _print_trace_summary(
            backend=opts.backend,
            cache_mode=opts.cache_mode,
            summary=summary,
            expected_plugin=opts.expected_plugin,
        )
        return

    with tempfile.TemporaryDirectory(prefix=f"napos-qml-{opts.cache_mode}-") as cache_tmp:
        env = build_clean_qt_env(
            os.environ,
            backend=opts.backend,
            cache_mode=opts.cache_mode,
            cache_dir=Path(cache_tmp),
            enable_trace=True,
        )
        script_path = Path(__file__).resolve()
        if (prefix / "PySide6").is_dir():
            cmd = [
                sys.executable,
                "-I",
                "-c",
                "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')",
                str(prefix),
                str(script_path),
                str(prefix),
                "workflow-probe",
            ]
        else:
            cmd = [sys.executable, "-I", str(script_path), str(prefix), "workflow-probe"]
        try:
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=60)
        except subprocess.TimeoutExpired as exc:
            out_s = (
                exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            )
            err_s = (
                exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            )
            tail = "\n".join((out_s + "\n" + err_s).splitlines()[-80:])
            raise SystemExit(
                f"FAILED: workflow-probe timed out after 60s under backend={opts.backend} "
                f"cache={opts.cache_mode}:\n{tail}"
            ) from None
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0:
            tail = "\n".join(combined.splitlines()[-80:])
            raise SystemExit(
                f"FAILED: workflow-probe failed under backend={opts.backend} cache={opts.cache_mode} "
                f"(exit={proc.returncode}):\n{tail}"
            )
        summary = validate_qt_trace(
            combined,
            prefix,
            expected_platform_plugin=opts.expected_plugin,
        )
        _print_trace_summary(
            backend=opts.backend,
            cache_mode=opts.cache_mode,
            summary=summary,
            expected_plugin=opts.expected_plugin,
        )


def main(arguments: list[str]) -> None:
    if arguments and arguments[0] in {"prepare", "verify", "verify-release-gate", "-h", "--help"}:
        raise SystemExit(compliance_main(arguments))
    prefix, mode = Path(arguments[0]), arguments[1]
    if mode == "trace-verify":
        _run_trace_verify(prefix, arguments[2:])
        return
    require_installed(prefix)
    if mode == "driver":
        check_driver()
        check_devices()
        check_screens(exercise_workflows=True, prefix=prefix)
        check_compliance(prefix)
        require_compiled(prefix)
    elif mode == "workflow-probe":
        check_screens(exercise_workflows=True, prefix=prefix)
    elif mode == "till":
        from napos.data.keys import read_key

        folder = Path(arguments[2])
        check_database(folder / "till.db", read_key(folder / "till.key"))
    else:
        require(False, f"unknown mode {mode}")


if __name__ == "__main__":
    main(sys.argv[1:])
