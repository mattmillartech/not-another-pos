"""The Admin CSV import screen: browse files, auto-map columns, dry-run preview, and commit."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path, PureWindowsPath
from typing import Any
from uuid import uuid4

from ..data.keys import sync_folder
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
from .drives import removable_roots

FILE_ROWS = 6  # folders and CSV files per page
MAP_ROWS = 6  # product fields per page
PREVIEW_ROWS = 6  # dry-run preview rows per page
MAX_USB_ROOTS = 2  # FolderList.qml fits Up, Refresh, Home, and two USB buttons in 600px
REQUIRED_IMPORT_FIELDS: tuple[str, ...] = ("name", "price")


def _drives() -> Iterable[Path]:
    """Removable drives first. On Windows the others follow: Up stops at the root of a drive, so a second
    disk or a mapped share has no other way in.
    """
    yield from removable_roots()
    if sys.platform == "win32":
        home_drive = Path.home().anchor.casefold()
        yield from (Path(drive) for drive in os.listdrives() if drive.casefold() != home_drive)


def _usb_roots() -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    is_windows = sys.platform == "win32"
    for root in _drives():
        if not os.path.isdir(root):
            continue
        try:
            resolved = root.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if is_windows:
            drive = PureWindowsPath(root).drive or str(root)[:2]
            label = f"Drive {drive}"
        else:
            label = f"USB: {root.name[:12]}"
        roots.append((label, root))
        if len(roots) >= MAX_USB_ROOTS:
            break
    return roots


class FolderPicker:
    """Folders gone through by touch, starting at home or on a USB stick. `files` also lists matching files."""

    def __init__(
        self,
        start_folder: Path | None = None,
        files: bool = False,
        extensions: tuple[str, ...] = (".csv",),
    ) -> None:
        self.files = files
        self.extensions = tuple(ext.casefold() for ext in extensions)
        self.folder: Path = (start_folder or Path.home()).resolve()
        self.default_folder: Path = self.folder
        self.file_page: int = 0
        self.notice: str = ""
        self.error: str = ""
        self.busy: bool = False
        self.busy_text: str = ""
        self._entries_cache: list[dict[str, Any]] = []
        self._roots_cache: list[tuple[str, Path, Path]] | None = None  # label, path, resolved path
        self.refresh_entries()

    def _drives(self) -> list[tuple[str, Path, Path]]:
        """Looked up at the first draw after a folder is read, not on every redraw and not when the till starts:
        a slow stick or an unreachable share would hold the screen."""
        if self._roots_cache is None:
            self._roots_cache = []
            for label, path in _usb_roots():
                try:
                    self._roots_cache.append((label, path, path.resolve()))
                except OSError:
                    continue
        return self._roots_cache

    def refresh_entries(self) -> None:
        self._roots_cache = None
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
        matched_files = sorted(
            (
                p
                for p in items
                if self.files
                and kinds[p] == "file"
                and p.suffix.casefold() in self.extensions
                and not p.name.startswith(".")
            ),
            key=lambda p: p.name.casefold(),
        )
        for d in dirs:
            entries.append({"name": d.name + "/", "path": str(d), "isDir": True})
        for f in matched_files:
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
        else:
            self._roots_cache = None  # a stick pulled out: its button goes
            if not self.folder.is_dir() and self.default_folder.is_dir():
                self.folder = self.default_folder.resolve()
                self.file_page = 0
            self.refresh_entries()
            self.notice = ""
            self.error = "That folder or USB drive is no longer available. Reconnect the drive."
            if self.files:
                self.error += " Tap Refresh to try again."

    def go_up(self) -> None:
        parent = self.folder.parent
        if parent != self.folder:
            self.browse(parent)

    def turn(self, by: int) -> None:
        last = max((len(self._entries_cache) - 1) // FILE_ROWS, 0)
        self.file_page = max(0, min(self.file_page + by, last))

    def _folder_label(self) -> str:
        candidates = [(label, resolved) for label, _, resolved in self._drives()]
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
        roots = [{"label": "Home", "path": str(self.default_folder)}]
        for label, path, _ in self._drives():
            roots.append({"label": label, "path": str(path)})
        start = self.file_page * FILE_ROWS
        return {
            "busy": self.busy,
            "busyText": self.busy_text,
            "folder": str(self.folder),
            "folderLabel": self._folder_label(),
            "canUp": self.folder.parent != self.folder,
            "roots": roots,
            "entries": self._entries_cache[start : start + FILE_ROWS],
            "filePage": self.file_page,
            "filePages": max((len(self._entries_cache) - 1) // FILE_ROWS + 1, 1),
            "notice": self.notice,
            "error": self.error,
        }


class CatalogImportDesk(FolderPicker):
    """State for one visit to the guided Admin CSV import screen."""

    def __init__(self, start_folder: Path | None = None) -> None:
        super().__init__(start_folder, files=True)
        self.step: str = "files"  # "files" | "mapping" | "preview" | "done"
        self.mode: ImportMode = "upsert"
        self.file_path: Path | None = None
        self.parsed: ParsedCsv | None = None
        self.headers: tuple[str, ...] = ()
        self.preset: PresetName = "native"
        self.source: PresetName = "native"  # whose file it is, also once a column is mapped by hand
        self.mapping: dict[str, str] = {}
        self._ignored: set[str] = set()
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
        self.headers = ()
        self.mapping = {}
        self._ignored.clear()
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

    def set_parsed(self, path: Path, parsed: ParsedCsv, *, preserve_mapping: bool = False) -> None:
        same_headers = self.headers == parsed.headers
        self.headers = parsed.headers
        self.file_path = path
        self.parsed = parsed
        if not preserve_mapping or not same_headers:
            prior = self.mapping if preserve_mapping else {}
            if not preserve_mapping:
                self._ignored.clear()
            self.source, self.mapping = auto_map_headers(parsed.headers)
            self.preset = self.source
            available = set(parsed.headers)
            for field, column in prior.items():
                if field in self._ignored or (column and column in available):
                    if self.mapping.get(field) != column:
                        self.preset = "custom"
                    self.mapping[field] = column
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
        self._ignored.clear()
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
        if self.mapping[field_name]:
            self._ignored.discard(field_name)
        else:
            self._ignored.add(field_name)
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
        if self.step == "preview" and self.parsed is not None:
            self.step = "mapping"
            return True
        if self.step in ("mapping", "preview"):
            self.step = "files"
            self.refresh_entries()
            if self.error and self.folder != self.default_folder:
                self.folder = self.default_folder
                self.file_page = 0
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

    def _sample_value(self, col: str) -> str:
        if not col or self.parsed is None:
            return ""
        return self.parsed.samples.get(col, "")

    def missing_required_fields(self) -> list[str]:
        if self.parsed is None:
            return []
        return [FIELD_LABELS[field_name] for field_name in REQUIRED_IMPORT_FIELDS if not self.mapping.get(field_name)]

    def _map_rows(self) -> list[dict[str, str]]:
        start = self.map_page * MAP_ROWS
        result: list[dict[str, str]] = []
        for field_name in CANONICAL_HEADERS[start : start + MAP_ROWS]:
            col = self.mapping.get(field_name, "")
            val = self._sample_value(col)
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
        missing_required = self.missing_required_fields()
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
            "canPreview": bool(self.parsed is not None and not missing_required and not self.busy),
            "missingRequired": missing_required,
            "missingRequiredText": (
                f"Map required fields before previewing: {', '.join(missing_required)}." if missing_required else ""
            ),
            "newCount": len(dry.new_products) if dry else 0,
            "updateCount": len(dry.updated_products) if dry else 0,
            "unchangedCount": dry.unchanged_count if dry else 0,
            "stockCount": len(dry.stock_counts) if dry else 0,
            "skippedCount": dry.skipped if dry else 0,
            "errorCount": len(dry.errors) if dry else 0,
            "hasPreview": dry is not None,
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
    return write_report_file(folder, "napos-catalogue-template.csv", starter_template_csv())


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
                # Directory sync persists names, not the picture contents.
                file.flush()
                os.fsync(file.fileno())
            files[product.key] = dest.relative_to(folder).as_posix()
        sync_folder(sidecars)
        exported = _write_report_file(
            folder, "napos-catalogue-export.csv", export_catalog_csv(products, methods, files)
        )
    except BaseException:
        for dest in written:
            with suppress(OSError):
                dest.unlink(missing_ok=True)
        with suppress(OSError):
            sidecars.rmdir()
        raise
    sync_folder(folder)
    return exported


def write_errors_file(folder: Path, dry_run: DryRunResult) -> Path:
    return write_report_file(folder, "napos-import-errors.csv", export_errors_csv(dry_run.errors))


def write_report_file(folder: Path, name: str, text: str) -> Path:
    """Write a report beside any made before: one that exists is never replaced. Returns the file."""
    dest = _write_report_file(folder, name, text)
    sync_folder(folder)
    return dest


def _write_report_file(folder: Path, name: str, text: str) -> Path:
    stem, number = name.removesuffix(".csv"), 1
    while True:
        dest = folder / (f"{stem}.csv" if number == 1 else f"{stem}-{number}.csv")
        # Windows creates a link's missing target through "x", so a link counts as a name taken.
        if os.path.lexists(dest):
            number += 1
            continue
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
            with suppress(OSError):
                dest.unlink(missing_ok=True)  # half a report must not pass for a whole one
            raise
        return dest
