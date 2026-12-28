"""The Admin CSV import screen: browse files, auto-map columns, dry-run preview, and commit."""

from __future__ import annotations

import getpass
import os
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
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

FILE_ROWS = 6  # folders and CSV files per page
MAP_ROWS = 6  # product fields per page
PREVIEW_ROWS = 6  # dry-run preview rows per page

_MEDIA_ROOTS = (Path("/media"), Path("/run/media"))
_MNT_ROOTS = (Path("/mnt"),)
USB_ROOTS_TTL = 5.0  # seconds before a same-folder refresh re-probes removable drives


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


@dataclass(frozen=True)
class FolderScan:
    """Result of one off-thread directory scan and optional USB root probe."""

    folder: Path
    entries: list[dict[str, Any]]
    error: str = ""
    usb_roots: list[tuple[str, Path, Path]] | None = None
    is_dir: bool = True


def _resolve_usb_roots() -> list[tuple[str, Path, Path]]:
    resolved_roots: list[tuple[str, Path, Path]] = []
    for label, path in _usb_roots():
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            resolved = path
        resolved_roots.append((label, path, resolved))
    return resolved_roots


def scan_folder(
    folder: Path,
    *,
    files: bool = False,
    probe_usb: bool = True,
    require_dir: bool = False,
) -> FolderScan:
    """Scan one folder with os.scandir() and optionally probe USB mounts. Safe to run off the UI thread."""
    if require_dir:
        try:
            if not folder.is_dir():
                return FolderScan(folder=folder, entries=[], is_dir=False)
        except OSError:
            return FolderScan(folder=folder, entries=[], is_dir=False)
    try:
        target = folder.resolve()
    except (OSError, RuntimeError) as err:
        usb_roots = _resolve_usb_roots() if probe_usb else None
        return FolderScan(folder=folder, entries=[], error=f"Cannot open folder: {err}", usb_roots=usb_roots)

    dirs: list[tuple[str, str]] = []
    csvs: list[tuple[str, str]] = []
    error = ""
    try:
        with os.scandir(target) as it:
            for entry in it:
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    if entry.is_dir():
                        dirs.append((name, entry.path))
                    elif files and name.casefold().endswith(".csv") and entry.is_file():
                        csvs.append((name, entry.path))
                except OSError:
                    continue
    except OSError as err:
        error = f"Cannot open folder: {err}"
        entries: list[dict[str, Any]] = []
    else:
        dirs.sort(key=lambda item: item[0].casefold())
        csvs.sort(key=lambda item: item[0].casefold())
        entries = [
            *({"name": name + "/", "path": path, "isDir": True} for name, path in dirs),
            *({"name": name, "path": path, "isDir": False} for name, path in csvs),
        ]
    usb_roots = _resolve_usb_roots() if probe_usb else None
    return FolderScan(folder=target, entries=entries, error=error, usb_roots=usb_roots, is_dir=True)


class FolderPicker:
    """Folders gone through by touch, starting at home or on a USB stick. `files` also lists the CSV files."""

    def __init__(
        self,
        start_folder: Path | None = None,
        files: bool = False,
        *,
        default_folder: Path | None = None,
        scan: bool = True,
    ) -> None:
        self.files = files
        if scan:
            start = (start_folder or Path.home()).resolve()
            default = default_folder.resolve() if default_folder is not None else start
        else:
            start = start_folder if start_folder is not None else Path.home().resolve()
            default = default_folder if default_folder is not None else start
        self.folder: Path = start
        self.default_folder: Path = default
        self.file_page: int = 0
        self.notice: str = ""
        self.error: str = ""
        self.busy: bool = False
        self.busy_text: str = ""
        self.scanning: bool = False
        self.scanned_once: bool = False
        self._request_gen: int = 0
        self._entries_cache: list[dict[str, Any]] = []
        self._usb_roots_cache: list[tuple[str, Path, Path]] = []
        self._usb_roots_at: float | None = None
        if scan:
            self.refresh_entries(probe_usb=True)

    @property
    def io_busy(self) -> bool:
        """True while a non-cancellable file read/write/export operation is in flight."""
        return self.busy and not self.scanning

    def next_request(self) -> int:
        self._request_gen += 1
        return self._request_gen

    def is_current(self, gen: int) -> bool:
        return gen == self._request_gen

    def cancel_pending(self) -> None:
        self._request_gen += 1
        if self.scanning:
            self.busy = False
            self.busy_text = ""
            self.scanning = False

    def usb_roots_stale(self, ttl: float = USB_ROOTS_TTL) -> bool:
        return self._usb_roots_at is None or (monotonic() - self._usb_roots_at) >= ttl

    def set_folder(self, folder: Path) -> None:
        """Remember the current folder in memory without scanning the filesystem."""
        self.folder = folder
        self.file_page = 0
        self.scanned_once = False

    def apply_scan(self, scan: FolderScan, *, reset_page: bool = False, clear_messages: bool = False) -> None:
        if not scan.is_dir:
            return
        self.folder = scan.folder
        self.scanned_once = True
        if scan.usb_roots is not None:
            self._usb_roots_cache = scan.usb_roots
            self._usb_roots_at = monotonic()
        if clear_messages:
            self.error = ""
            self.notice = ""
        if scan.error:
            self._entries_cache = []
            self.error = scan.error
            return
        self._entries_cache = scan.entries
        pages = max((len(scan.entries) - 1) // FILE_ROWS + 1, 1)
        self.file_page = 0 if reset_page else min(self.file_page, pages - 1)

    def refresh_entries(self, *, probe_usb: bool = True) -> None:
        scan = scan_folder(self.folder, files=self.files, probe_usb=probe_usb)
        self.apply_scan(scan, reset_page=False)

    def browse(self, folder: Path) -> None:
        scan = scan_folder(folder, files=self.files, probe_usb=True, require_dir=True)
        self.apply_scan(scan, reset_page=True, clear_messages=True)

    def go_up(self) -> None:
        parent = self.folder.parent
        if parent != self.folder:
            self.browse(parent)

    def turn(self, by: int) -> None:
        last = max((len(self._entries_cache) - 1) // FILE_ROWS, 0)
        self.file_page = max(0, min(self.file_page + by, last))

    def _folder_label(self) -> str:
        candidates = [(label, resolved) for label, _path, resolved in self._usb_roots_cache]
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
        for label, path, _resolved in self._usb_roots_cache:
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

    def __init__(self, start_folder: Path | None = None, *, scan: bool = True) -> None:
        super().__init__(start_folder, files=True, scan=scan)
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

    def reset(self, folder: Path | None = None, *, scan: bool = True) -> None:
        self.cancel_pending()
        if folder is not None:
            self.folder = folder.resolve() if scan else folder
        self.step = "files"
        self.busy = False
        self.busy_text = ""
        self.scanning = False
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
        if scan:
            self.refresh_entries(probe_usb=True)

    def set_parsed(self, path: Path, parsed: ParsedCsv) -> None:
        self.cancel_pending()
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
        self.cancel_pending()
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
        self.cancel_pending()
        self.done_added = added
        self.done_updated = updated
        self.done_unchanged = self.dry_run.unchanged_count if self.dry_run else 0
        self.done_notice = ""
        self.step = "done"
        self.error = ""
        self.notice = ""

    def back_step(self, *, scan: bool = True) -> bool:
        """Go back one step inside the import wizard; returns False if already on step 1."""
        self.error = ""
        self.notice = ""
        if self.step == "preview":
            self.step = "mapping"
            return True
        if self.step == "mapping":
            self.step = "files"
            if scan:
                self.refresh_entries(probe_usb=self.usb_roots_stale())
            return True
        if self.step == "done":
            self.reset(scan=scan)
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
        picker_view = (
            self.folder_view()
            if self.step == "files"
            else {
                "busy": self.busy,
                "busyText": self.busy_text,
                "folder": str(self.folder),
                "folderLabel": "",
                "canUp": False,
                "roots": [],
                "entries": [],
                "filePage": 0,
                "filePages": 1,
                "notice": self.notice,
                "error": self.error,
            }
        )
        return {
            **picker_view,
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
