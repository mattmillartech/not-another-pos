"""Check all Qt Quick screens against Qt, .qmllint.ini, and generated Python QML type metadata."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from subprocess import run
from typing import Any

import PySide6
from PySide6.QtCore import QLibraryInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
QML_DIR = REPO_ROOT / "src" / "napos" / "ui" / "qml"
QMLTYPES_PATH = QML_DIR / "napos.qmltypes"

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1
QML_IMPORT_MINOR_VERSION = 0

CONTROLLER_SOURCES = (
    "src/napos/ui/controller.py",
    "src/napos/ui/backing_up.py",
    "src/napos/ui/configuring.py",
    "src/napos/ui/staff.py",
    "src/napos/ui/methods.py",
    "src/napos/ui/paying.py",
    "src/napos/ui/models.py",
)

CONTROLLER_MIXIN_SOURCES = (
    "src/napos/ui/gift_cards.py",
    "src/napos/ui/paying_out.py",
    "src/napos/ui/invoicing.py",
    "src/napos/ui/customers.py",
    "src/napos/ui/correcting.py",
    "src/napos/ui/reporting.py",
    "src/napos/ui/promotions.py",
    "src/napos/ui/picking.py",
)

REGISTERED_CLASSES = (
    "BackupController",
    "ConfigController",
    "StaffController",
    "PayingController",
    "MethodsController",
    "TileListModel",
    "CartListModel",
    "CategoryListModel",
    "Controller",
)
QOBJECT_TYPES = set(REGISTERED_CLASSES)


def find_core_metatypes(
    arch_data_path: Path | None = None,
    pyside_dir: Path | None = None,
) -> Path:
    """Locate Qt's Core metatypes JSON across Linux, macOS, and Windows PySide6 layouts."""
    candidates: list[Path] = []
    if arch_data_path is not None:
        candidates.append(arch_data_path / "metatypes")
    else:
        qt_arch_data = QLibraryInfo.path(QLibraryInfo.LibraryPath.ArchDataPath)
        if qt_arch_data:
            candidates.append(Path(qt_arch_data) / "metatypes")
    pkg_dir = pyside_dir if pyside_dir is not None else Path(PySide6.__file__).resolve().parent
    candidates.extend([pkg_dir / "Qt" / "metatypes", pkg_dir / "metatypes"])

    for metatypes_dir in candidates:
        if not metatypes_dir.is_dir():
            continue
        matches = sorted(metatypes_dir.glob("qt6core_*metatypes.json"))
        if matches:
            return matches[0]
    raise FileNotFoundError(
        "Could not locate qt6core_*metatypes.json in PySide6 metatypes directories: "
        + ", ".join(str(p) for p in candidates)
    )


def _normalize_property_types(cls_entry: dict[str, Any]) -> None:
    for prop in cls_entry.get("properties", []):
        prop_type = prop.get("type")
        if prop_type == "dict":
            prop["type"] = "QVariantMap"
        elif prop_type in QOBJECT_TYPES:
            prop["type"] = f"{prop_type}*"


def generate_qmltypes(repo_root: Path = REPO_ROOT) -> str:
    """Generate napos.qmltypes text from Python controller and mixin sources."""
    core_meta = find_core_metatypes()
    all_sources = [*CONTROLLER_SOURCES, *CONTROLLER_MIXIN_SOURCES]

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        raw_meta = tmp_dir / "meta.json"
        dump_result = run(
            ["pyside6-metaobjectdump", *all_sources, "-o", str(raw_meta)],
            cwd=repo_root,
            check=False,
        )
        if dump_result.returncode != 0:
            raise SystemExit(dump_result.returncode)

        raw_entries: list[dict[str, Any]] = json.loads(raw_meta.read_text(encoding="utf-8"))
        classes_by_name: dict[str, tuple[str, dict[str, Any]]] = {}
        resolved_root = repo_root.resolve()
        for entry in raw_entries:
            raw_file = (resolved_root / entry.get("inputFile", "")).resolve()
            input_file = raw_file.relative_to(resolved_root).as_posix()
            for cls_entry in entry.get("classes", []):
                classes_by_name[cls_entry["className"]] = (input_file, cls_entry)

        # Flatten Controller mixin slots into Controller so qmltyperegistrar exposes them all.
        ctrl_file, ctrl_entry = classes_by_name["Controller"]
        merged_slots: list[dict[str, Any]] = list(ctrl_entry.get("slots", []))
        seen_slots = {slot["name"] for slot in merged_slots}
        for super_cls in ctrl_entry.get("superClasses", []):
            mixin_name = super_cls["name"]
            if mixin_name in classes_by_name:
                _, mixin_entry = classes_by_name[mixin_name]
                for slot in mixin_entry.get("slots", []):
                    if slot["name"] not in seen_slots:
                        merged_slots.append(slot)
                        seen_slots.add(slot["name"])
        ctrl_entry["slots"] = merged_slots
        ctrl_entry["superClasses"] = [{"access": "public", "name": "QObject"}]
        classes_by_name["Controller"] = (ctrl_file, ctrl_entry)

        registrar_entries: list[dict[str, Any]] = []
        for cls_name in REGISTERED_CLASSES:
            input_file, cls_entry = classes_by_name[cls_name]
            _normalize_property_types(cls_entry)
            registrar_entries.append(
                {
                    "classes": [cls_entry],
                    "outputRevision": 68,
                    "QML_IMPORT_NAME": QML_IMPORT_NAME,
                    "QML_IMPORT_MAJOR_VERSION": QML_IMPORT_MAJOR_VERSION,
                    "QML_IMPORT_MINOR_VERSION": QML_IMPORT_MINOR_VERSION,
                    "QT_MODULES": ["QtCore", "QtQml"],
                    "inputFile": input_file,
                }
            )

        flat_meta = tmp_dir / "flat.json"
        flat_meta.write_text(json.dumps(registrar_entries, indent=2), encoding="utf-8")
        out_qmltypes = tmp_dir / "napos.qmltypes"
        reg_result = run(
            [
                "pyside6-qmltyperegistrar",
                f"--import-name={QML_IMPORT_NAME}",
                f"--major-version={QML_IMPORT_MAJOR_VERSION}",
                f"--minor-version={QML_IMPORT_MINOR_VERSION}",
                f"--foreign-types={core_meta}",
                "--generate-qmltypes",
                str(out_qmltypes),
                "-o",
                str(tmp_dir / "qmltyperegistrar_dummy.cpp"),
                str(flat_meta),
            ],
            cwd=repo_root,
            check=False,
        )
        if reg_result.returncode != 0:
            raise SystemExit(reg_result.returncode)
        return out_qmltypes.read_text(encoding="utf-8").replace("\r\n", "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update-types",
        action="store_true",
        help="Regenerate src/napos/ui/qml/napos.qmltypes from Python sources.",
    )
    args = parser.parse_args(argv)

    generated = generate_qmltypes(REPO_ROOT)
    if args.update_types:
        QMLTYPES_PATH.write_text(generated, encoding="utf-8", newline="\n")
        return 0

    stale = not QMLTYPES_PATH.exists() or QMLTYPES_PATH.read_text(encoding="utf-8").replace("\r\n", "\n") != generated
    if stale:
        print(
            "src/napos/ui/qml/napos.qmltypes is out of date with Python QML types. "
            "Run: uv run --locked python scripts/lint_qml.py --update-types",
            file=sys.stderr,
        )

    qml_files = sorted(QML_DIR.glob("*.qml"))
    result = run(
        [
            "pyside6-qmllint",
            "-i",
            str(QML_DIR / "qmldir"),
            *map(str, qml_files),
        ],
        cwd=REPO_ROOT,
        check=False,
    )
    return 1 if stale else result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
