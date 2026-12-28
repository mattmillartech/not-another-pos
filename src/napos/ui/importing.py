"""The Admin CSV import screen: browse files, auto-map columns, dry-run preview, and commit."""

from __future__ import annotations

import getpass
import os
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..domain.catalog_csv import (
    CANONICAL_HEADERS,
    FIELD_LABELS,
    PRESET_LABELS,
    DryRunResult,
    ImportMode,
    ParsedCsv,
    PresetName,
    auto_map_headers,
    build_mapping,
    export_catalog_csv,
    export_errors_csv,
    starter_template_csv,
)
from ..domain.sale import Product
from .state import Good

FILE_ROWS = 6  # folders and CSV files per page
MAP_ROWS = 6  # product fields per page
PREVIEW_ROWS = 6  # dry-run preview rows per page

_MEDIA_ROOTS = (Path("/media"), Path("/run/media"))
_MNT_ROOTS = (Path("/mnt"),)


def _usb_roots() -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    if sys.platform == "win32":  # a USB stick is a drive letter of its own there
        home_drive = Path.home().anchor.casefold()
        for drive in os.listdrives():
            if drive.casefold() != home_drive and len(roots) < 2 and os.path.isdir(drive):
                roots.append((f"Drive {drive[:2]}", Path(drive)))
        return roots
    user = os.environ.get("USER", "")
    if not user:
        try:
            user = getpass.getuser()
        except (OSError, KeyError):
            user = ""
    user_dirs = [base / user for base in _MEDIA_ROOTS] if user else []
    candidates = [*user_dirs, *_MEDIA_ROOTS, *_MNT_ROOTS]
    skip: set[Path] = set()
    for user_dir in user_dirs:
        with suppress(OSError, RuntimeError):
            skip.add(user_dir.resolve())
    seen: set[Path] = set()
    for base in candidates:
        if not base.is_dir():
            continue
        try:
            children = sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        for child in children:
            try:
                resolved = child.resolve()
            except (OSError, RuntimeError):
                continue
            if resolved not in skip and resolved not in seen:
                seen.add(resolved)
                roots.append((f"USB: {child.name[:12]}", child))
                if len(roots) >= 2:
                    return roots
    return roots


class FolderPicker:
    """Folders gone through by touch, starting at home or on a USB stick. `files` also lists the CSV files."""

    def __init__(self, start_folder: Path | None = None, files: bool = False) -> None:
        self.files = files
        self.folder: Path = (start_folder or Path.home()).resolve()
        self.default_folder: Path = self.folder
        self.file_page: int = 0
        self.notice: str = ""
        self.error: str = ""
        self.busy: bool = False
        self.busy_text: str = ""
        self._entries_cache: list[dict[str, Any]] = []
        self.refresh_entries()

    def refresh_entries(self) -> None:
        entries: list[dict[str, Any]] = []
        try:
            items = list(self.folder.iterdir())
            kinds = {p: "dir" if os.path.isdir(p) else "file" if os.path.isfile(p) else "" for p in items}
        except OSError as err:
            self._entries_cache = []
            self.error = f"Cannot open folder: {err}"
            return
        dirs = sorted(
            (p for p in items if kinds[p] == "dir" and not p.name.startswith(".")), key=lambda p: p.name.casefold()
        )
        csvs = sorted(
            (
                p
                for p in items
                if self.files and kinds[p] == "file" and p.suffix.casefold() == ".csv" and not p.name.startswith(".")
            ),
            key=lambda p: p.name.casefold(),
        )
        for d in dirs:
            entries.append({"name": d.name + "/", "path": str(d), "isDir": True})
        for f in csvs:
            entries.append({"name": f.name, "path": str(f), "isDir": False})
        self._entries_cache = entries
        pages = max((len(entries) - 1) // FILE_ROWS + 1, 1)
        self.file_page = min(self.file_page, pages - 1)

    def browse(self, folder: Path) -> None:
        if folder.is_dir():
            self.folder = folder.resolve()
            self.file_page = 0
            self.error = ""
            self.notice = ""
            self.refresh_entries()

    def go_up(self) -> None:
        parent = self.folder.parent
        if parent != self.folder:
            self.browse(parent)

    def turn(self, by: int) -> None:
        last = max((len(self._entries_cache) - 1) // FILE_ROWS, 0)
        self.file_page = max(0, min(self.file_page + by, last))

    def _folder_label(self, usb_roots: list[tuple[str, Path]]) -> str:
        candidates = [(label, path.resolve()) for label, path in usb_roots]
        candidates.append(("Home", self.default_folder))
        candidates.sort(key=lambda item: len(item[1].parts), reverse=True)
        for label, root in candidates:
            try:
                rel = self.folder.relative_to(root)
            except ValueError:
                continue
            return " / ".join((label, *rel.parts)) if rel.parts else label
        return str(self.folder)

    def folder_view(self) -> dict[str, Any]:
        usb_roots = _usb_roots()
        roots = [{"label": "Home", "path": str(self.default_folder)}]
        for label, path in usb_roots:
            roots.append({"label": label, "path": str(path)})
        start = self.file_page * FILE_ROWS
        return {
            "busy": self.busy,
            "busyText": self.busy_text,
            "folder": str(self.folder),
            "folderLabel": self._folder_label(usb_roots),
            "canUp": self.folder.parent != self.folder,
            "roots": roots,
            "entries": self._entries_cache[start : start + FILE_ROWS],
            "filePage": self.file_page,
            "filePages": max((len(self._entries_cache) - 1) // FILE_ROWS + 1, 1),
            "notice": self.notice,
            "error": self.error,
        }


class CsvExportPicker:
    """Shared folder-picker lifecycle and off-thread CSV export flow for admin screens."""

    def __init__(
        self,
        *,
        mode: str,
        busy_text: str,
        importer: Callable[[], CatalogImportDesk],
        run: Callable[[Callable[[], str | None], bool], None],
        run_off_thread: Callable[[Callable[[], Any], Callable[[Any, Exception | None], None]], None],
        emit: Callable[[str], None],
    ) -> None:
        self._mode = mode
        self._busy_text = busy_text
        self._importer = importer
        self._run = run
        self._run_off_thread = run_off_thread
        self._emit = emit
        self.picker: FolderPicker | None = None

    @property
    def active(self) -> bool:
        return self.picker is not None

    @property
    def busy(self) -> bool:
        return self.picker is not None and self.picker.busy

    def apply_view(self, view: dict[str, Any], file_name: Callable[[], str]) -> bool:
        """Populate export mode/files/fileName in *view* when active. Returns whether active."""
        if self.picker is None:
            return False
        view["mode"] = self._mode
        view["files"] = self.picker.folder_view()
        view["fileName"] = file_name()
        return True

    def open(self, can_open: Callable[[], bool] | None = None) -> None:
        def ask() -> None:
            if can_open is not None and not can_open():
                return
            importer = self._importer()
            self.picker = FolderPicker(importer.default_folder)
            self.picker.browse(importer.folder)

        self._run(ask, False)

    def _with_picker(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self.picker
        if picker is not None:
            self._run(lambda: act(picker), True)

    def browse(self, folder: str) -> None:
        self._with_picker(lambda picker: picker.browse(Path(folder)))

    def go_up(self) -> None:
        self._with_picker(lambda picker: picker.go_up())

    def turn(self, by: int) -> None:
        self._with_picker(lambda picker: picker.turn(by))

    def cancel(self) -> None:
        def close(_picker: FolderPicker) -> None:
            self.picker = None

        self._with_picker(close)

    def save_here(
        self,
        produce: Callable[[], tuple[str, str]],
        *,
        writer: Callable[[Path, str, str], Path] | None = None,
    ) -> None:
        write = writer or write_report_file

        def save(picker: FolderPicker) -> None:
            name, text = produce()
            folder = picker.folder
            picker.busy, picker.busy_text, picker.error = True, self._busy_text, ""

            def done(result: Any, error: Exception | None) -> None:
                picker.busy = False
                if error is not None:
                    picker.error = f"Not saved: {error}"
                    self._emit("")
                    return
                self.picker = None
                self._importer().browse(folder)  # the next one starts here
                self._emit(Good(f"Saved {result.name} in {folder.name or folder}."))

            self._run_off_thread(lambda: write(folder, name, text), done)

        self._with_picker(save)


class CatalogImportDesk(FolderPicker):
    """State for one visit to the guided Admin CSV import screen."""

    def __init__(self, start_folder: Path | None = None) -> None:
        super().__init__(start_folder, files=True)
        self.step: str = "files"  # "files" | "mapping" | "preview" | "done"
        self.mode: ImportMode = "upsert"
        self.file_path: Path | None = None
        self.parsed: ParsedCsv | None = None
        self.preset: PresetName = "native"
        self.source: PresetName = "native"  # whose file it is, also once a column is mapped by hand
        self.mapping: dict[str, str] = {}
        self.dry_run: DryRunResult | None = None
        self.filter_mode: str = "all"  # "all" | "errors" | "changes"
        self.map_page: int = 0
        self.preview_page: int = 0
        self.done_added: int = 0
        self.done_updated: int = 0
        self.done_unchanged: int = 0
        self.done_notice: str = ""

    def reset(self, folder: Path | None = None) -> None:
        if folder is not None:
            self.folder = folder.resolve()
        self.step = "files"
        self.busy = False
        self.busy_text = ""
        self.file_path = None
        self.parsed = None
        self.preset = self.source = "native"
        self.mapping = {}
        self.dry_run = None
        self.filter_mode = "all"
        self.file_page = 0
        self.map_page = 0
        self.preview_page = 0
        self.done_added = 0
        self.done_updated = 0
        self.done_unchanged = 0
        self.done_notice = ""
        self.notice = ""
        self.error = ""
        self.refresh_entries()

    def set_parsed(self, path: Path, parsed: ParsedCsv) -> None:
        self.file_path = path
        self.parsed = parsed
        self.preset, self.mapping = auto_map_headers(parsed.headers)
        self.source = self.preset
        self.dry_run = None
        self.map_page = 0
        self.preview_page = 0
        self.step = "mapping"
        self.error = ""
        self.notice = ""

    def set_preset(self, preset: PresetName) -> None:
        if self.parsed is None:
            return
        if preset == "custom":
            self.preset = "custom"
            return
        self.preset = self.source = preset
        self.mapping = build_mapping(self.parsed.headers, preset)
        self.dry_run = None

    def set_mode(self, mode: ImportMode) -> None:
        self.mode = mode
        self.dry_run = None

    def cycle_column(self, field_name: str, by: int = 1) -> None:
        if self.parsed is None or field_name not in CANONICAL_HEADERS:
            return
        options = ["", *self.parsed.headers]
        current = self.mapping.get(field_name, "")
        idx = options.index(current) if current in options else 0
        self.mapping[field_name] = options[(idx + by) % len(options)]
        self.preset = "custom"
        self.dry_run = None

    def set_dry_run(self, result: DryRunResult) -> None:
        self.dry_run = result
        self.step = "preview"
        self.preview_page = 0
        self.filter_mode = "errors" if result.errors else "all"
        self.error = ""
        self.notice = ""

    def set_filter(self, mode: str) -> None:
        if mode in ("all", "errors", "changes"):
            self.filter_mode = mode
            self.preview_page = 0

    def set_done(self, added: int, updated: int) -> None:
        self.done_added = added
        self.done_updated = updated
        self.done_unchanged = self.dry_run.unchanged_count if self.dry_run else 0
        self.done_notice = ""
        self.step = "done"
        self.error = ""
        self.notice = ""

    def back_step(self) -> bool:
        """Go back one step inside the import wizard; returns False if already on step 1."""
        self.error = ""
        self.notice = ""
        if self.step == "preview":
            self.step = "mapping"
            return True
        if self.step == "mapping":
            self.step = "files"
            self.refresh_entries()
            return True
        if self.step == "done":
            self.reset()
            return True
        return False

    def turn(self, by: int) -> None:
        if self.step == "files":
            super().turn(by)
        elif self.step == "mapping":
            last = max((len(CANONICAL_HEADERS) - 1) // MAP_ROWS, 0)
            self.map_page = max(0, min(self.map_page + by, last))
        elif self.step == "preview":
            rows = self._filtered_preview()
            last = max((len(rows) - 1) // PREVIEW_ROWS, 0)
            self.preview_page = max(0, min(self.preview_page + by, last))

    def _filtered_preview(self) -> list[dict[str, Any]]:
        if self.dry_run is None:
            return []
        if self.filter_mode == "errors":
            return [
                {
                    "row": e.row,
                    "badge": "ERROR",
                    "action": "error",
                    "title": f"Row {e.row} · {e.column}",
                    "detail": f"{e.message} {e.fix}",
                    "price": "",
                }
                for e in self.dry_run.errors
            ]
        items = self.dry_run.preview_rows
        if self.filter_mode == "changes":
            items = tuple(r for r in items if r.action in ("add", "update"))
        badges = {"add": "NEW", "update": "UPDATE", "unchanged": "SAME", "error": "ERROR"}
        return [
            {
                "row": r.row,
                "badge": badges[r.action],
                "action": r.action,
                "title": f"Row {r.row} · {r.name} ({r.key})",
                "detail": r.detail,
                "price": r.price_text,
            }
            for r in items
        ]

    def _map_rows(self) -> list[dict[str, str]]:
        sample = self.parsed.rows[0] if self.parsed and self.parsed.rows else {}
        start = self.map_page * MAP_ROWS
        result: list[dict[str, str]] = []
        for field_name in CANONICAL_HEADERS[start : start + MAP_ROWS]:
            col = self.mapping.get(field_name, "")
            val = sample.get(col, "").strip() if col else ""
            result.append(
                {
                    "field": field_name,
                    "label": FIELD_LABELS[field_name],
                    "column": col or "(unmapped)",
                    "sample": val[:28] if val else "—",
                }
            )
        return result

    def view(self) -> dict[str, Any]:
        map_pages = max((len(CANONICAL_HEADERS) - 1) // MAP_ROWS + 1, 1)
        preview_all = self._filtered_preview()
        preview_pages = max((len(preview_all) - 1) // PREVIEW_ROWS + 1, 1)
        p_page = min(self.preview_page, preview_pages - 1)
        p_start = p_page * PREVIEW_ROWS
        dry = self.dry_run
        return {
            **self.folder_view(),
            "step": self.step,
            "mode": self.mode,
            "fileName": self.file_path.name if self.file_path else "",
            "rowCount": len(self.parsed.rows) if self.parsed else 0,
            "preset": self.preset,
            "presetLabel": PRESET_LABELS[self.preset],
            "mapRows": self._map_rows(),
            "mapPage": self.map_page,
            "mapPages": map_pages,
            "newCount": len(dry.new_products) if dry else 0,
            "updateCount": len(dry.updated_products) if dry else 0,
            "unchangedCount": dry.unchanged_count if dry else 0,
            "stockCount": len(dry.stock_counts) if dry else 0,
            "skippedCount": dry.skipped if dry else 0,
            "errorCount": len(dry.errors) if dry else 0,
            "canCommit": bool(dry and dry.can_commit and not self.busy),
            "filterMode": self.filter_mode,
            "previewRows": preview_all[p_start : p_start + PREVIEW_ROWS],
            "previewPage": p_page,
            "previewPages": preview_pages,
            "doneAdded": self.done_added,
            "doneUpdated": self.done_updated,
            "doneUnchanged": self.done_unchanged,
            "doneNotice": self.done_notice,
        }


def write_template_file(folder: Path) -> Path:
    dest = folder / "napos-catalogue-template.csv"
    dest.write_text(starter_template_csv(), encoding="utf-8")
    return dest


def write_catalog_file(folder: Path, products: list[Product], methods: dict[str, str]) -> Path:
    pictures = [product for product in products if product.picture]
    if not pictures:
        return write_report_file(folder, "napos-catalogue-export.csv", export_catalog_csv(products, methods))

    sidecars = folder / f"napos-pictures-{uuid4().hex}"
    sidecars.mkdir()
    written: list[Path] = []
    files: dict[str, str] = {}
    try:
        for index, product in enumerate(pictures, start=1):
            dest = sidecars / f"{index}.jpg"
            written.append(dest)
            with dest.open("xb") as file:
                file.write(product.picture)
                file.flush()
                os.fsync(file.fileno())
            files[product.key] = dest.relative_to(folder).as_posix()
        return write_report_file(folder, "napos-catalogue-export.csv", export_catalog_csv(products, methods, files))
    except BaseException:
        for dest in written:
            dest.unlink(missing_ok=True)
        sidecars.rmdir()
        raise


def write_errors_file(folder: Path, dry_run: DryRunResult) -> Path:
    dest = folder / "napos-import-errors.csv"
    dest.write_text(export_errors_csv(dry_run.errors), encoding="utf-8")
    return dest


def write_report_file(folder: Path, name: str, text: str) -> Path:
    """Write a report beside any made before: one that exists is never replaced. Returns the file."""
    stem, number = name.removesuffix(".csv"), 1
    while True:
        dest = folder / (f"{stem}.csv" if number == 1 else f"{stem}-{number}.csv")
        try:
            file = dest.open("x", encoding="utf-8-sig", newline="")  # the mark tells Excel that it is UTF-8
        except FileExistsError:
            number += 1
            continue
        try:
            with file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())  # it may be on a stick about to be pulled out
        except BaseException:
            dest.unlink(missing_ok=True)  # half a report must not pass for a whole one
            raise
        return dest
