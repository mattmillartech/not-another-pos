"""CSV catalogue import and export screen as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..domain.catalog_csv import MAX_CSV_BYTES, ImportMode, PresetName, parse_csv_bytes, validate_import
from ..domain.sale import Product
from ..domain.tax import TaxSettings
from ..services.till import SaveFailed
from .importing import CatalogImportDesk, FolderPicker, write_catalog_file, write_errors_file, write_template_file
from .pictures import read_csv_picture
from .state import ShellHost

MAX_IMPORT_PICTURES = 512  # bound decoder calls per CSV preview, including failed reads
MAX_IMPORT_PICTURE_MIB = 16  # bound the JPEG data retained across the preview and commit
MAX_IMPORT_PICTURE_BYTES = MAX_IMPORT_PICTURE_MIB * 1024 * 1024


class ImportController(QObject):
    """Composed QObject sub-controller behind ImportScreen.qml and Admin CSV export."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        products: Callable[[], dict[str, Product]],
        tax: Callable[[], TaxSettings],
        set_admin_notice: Callable[[str], None],
        go: Callable[[str], None],
        write_template: Callable[[Path], Path] = write_template_file,
        write_catalog: Callable[[Path, list[Product], dict[str, str]], Path] = write_catalog_file,
        read_picture: Callable[[Path, str], bytes] = read_csv_picture,
        max_pictures: Callable[[], int] = lambda: MAX_IMPORT_PICTURES,
        max_picture_bytes: Callable[[], int] = lambda: MAX_IMPORT_PICTURE_BYTES,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._products = products
        self._tax = tax
        self._set_admin_notice = set_admin_notice
        self._go = go
        self._write_template = write_template
        self._write_catalog = write_catalog
        self._read_picture = read_picture
        self._max_pictures = max_pictures
        self._max_picture_bytes = max_picture_bytes
        self.desk = CatalogImportDesk()
        self.admin_export_picker: FolderPicker | None = None
        self.admin_export_kind = ""

    @property
    def admin_export_busy(self) -> bool:
        return self.admin_export_picker is not None and self.admin_export_picker.busy

    def build_view(self) -> dict[str, Any]:
        return self.desk.view()

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "import" and self._host.elevated() else {}

    def set_import_folder(self, folder: Path) -> None:
        """Set the starting folder for CSV import/export (used by tests and configuration)."""
        self.desk.default_folder = folder.resolve()
        self.desk.browse(folder)

    def _open_admin_export_picker(self, kind: str) -> None:
        if self.admin_export_busy or self.admin_export_picker is not None:
            return
        picker = FolderPicker(self.desk.default_folder)
        picker.browse(self.desk.folder)
        self.admin_export_picker = picker
        self.admin_export_kind = kind
        self._host.emit()

    def _admin_export_picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self.admin_export_picker
        if not self._host.elevated() or self._host.screen() != "admin" or self.admin_export_busy or picker is None:
            return
        act(picker)
        self._host.emit()

    @Slot(str)
    def adminExportBrowse(self, folder: str) -> None:
        self._admin_export_picker_does(lambda picker: picker.browse(Path(folder)))

    @Slot()
    def adminExportUp(self) -> None:
        self._admin_export_picker_does(lambda picker: picker.go_up())

    @Slot(int)
    def adminExportFolderTurn(self, by: int) -> None:
        self._admin_export_picker_does(lambda picker: picker.turn(by))

    @Slot()
    def adminExportCancel(self) -> None:
        def cancel(_picker: FolderPicker) -> None:
            self.admin_export_picker = None
            self.admin_export_kind = ""

        self._admin_export_picker_does(cancel)

    @Slot()
    def adminExportSaveHere(self) -> None:
        picker = self.admin_export_picker
        if not self._host.elevated() or self._host.screen() != "admin" or picker is None or picker.busy:
            return
        kind = self.admin_export_kind
        folder = picker.folder
        if kind == "template":
            picker.busy, picker.busy_text, picker.error = True, "Exporting template...", ""
            err_prefix = "Could not export template"

            def work() -> Path:
                return self._write_template(folder)

        else:
            snapshot, methods = list(self._products().values()), self._host.till.for_marked
            picker.busy, picker.busy_text, picker.error = True, "Exporting catalogue...", ""
            err_prefix = "Could not export catalogue"

            def work() -> Path:
                return self._write_catalog(folder, snapshot, methods)

        self._host.emit()

        def done(result: Any, error: Exception | None) -> None:
            picker.busy = False
            if error is not None:
                picker.error = f"{err_prefix}: {error}"
                self._host.emit()
                return
            dest: Path = result
            self.admin_export_picker = None
            self.admin_export_kind = ""
            self.desk.browse(folder)
            self._set_admin_notice(f"Saved {dest.name} in {dest.parent.name or dest.parent}")
            self._host.emit()

        self._host.run_off_thread(work, done)

    @Slot()
    def exportTemplate(self) -> None:
        if not self._host.elevated() or self._host.screen() not in ("admin", "import"):
            return
        if self._host.screen() == "admin":
            self._open_admin_export_picker("template")
            return
        if self.desk.busy:
            return
        folder = self.desk.folder
        self.desk.busy, self.desk.busy_text = True, "Exporting template..."
        self.desk.error, self.desk.notice = "", ""
        self._host.emit()

        def done(result: Any, error: Exception | None) -> None:
            self.desk.busy = False
            if error is not None:
                self.desk.error = f"Could not export template: {error}"
                self._host.emit()
                return
            dest: Path = result
            self.desk.refresh_entries()
            self.desk.notice = f"Saved template: {dest.name}"
            self._host.emit()

        self._host.run_off_thread(lambda: self._write_template(folder), done)

    @Slot()
    def exportCatalog(self) -> None:
        if not self._host.elevated() or self._host.screen() not in ("admin", "import"):
            return
        if self._host.screen() == "admin":
            self._open_admin_export_picker("catalogue")
            return
        if self.desk.busy:
            return
        folder = self.desk.folder
        snapshot, methods = list(self._products().values()), self._host.till.for_marked
        self.desk.busy, self.desk.busy_text = True, "Exporting catalogue..."
        self.desk.error, self.desk.notice = "", ""
        self._host.emit()

        def done(result: Any, error: Exception | None) -> None:
            self.desk.busy = False
            if error is not None:
                self.desk.error = f"Could not export catalogue: {error}"
                self._host.emit()
                return
            dest: Path = result
            self.desk.refresh_entries()
            self.desk.notice = f"Exported {len(snapshot)} products to {dest.name}"
            self._host.emit()

        self._host.run_off_thread(lambda: self._write_catalog(folder, snapshot, methods), done)

    @Slot(str)
    def importBrowse(self, folder_path: str) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.browse(Path(folder_path))
            self._host.emit()

    @Slot()
    def importUp(self) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.go_up()
            self._host.emit()

    @Slot()
    def importRefresh(self) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.error = ""
            self.desk.notice = ""
            if not self.desk.folder.is_dir() and self.desk.default_folder.is_dir():
                self.desk.folder = self.desk.default_folder.resolve()
                self.desk.file_page = 0
            self.desk.refresh_entries()
            self._host.emit()

    @staticmethod
    def _friendly_import_file_error(path: Path, error: OSError) -> str:
        if isinstance(error, FileNotFoundError):
            return f"Could not find {path.name}. Check that the file or USB drive is still connected, then tap Refresh."
        if isinstance(error, PermissionError):
            return (
                f"Could not open {path.name} because permission was denied. Check the file permissions and try again."
            )
        if isinstance(error, IsADirectoryError):
            return f"{path.name} is a folder, not a CSV file."
        return f"Could not read {path.name}. Check that the file or USB drive is still connected and try again."

    @Slot(str)
    def importSelectFile(self, file_path: str) -> None:
        if not self._host.elevated() or self._host.screen() != "import" or self.desk.busy:
            return
        path = Path(file_path)
        was_dir = any(entry["path"] == file_path and entry["isDir"] for entry in self.desk._entries_cache)
        if path.is_dir() or was_dir:
            self.desk.browse(path)
            self._host.emit()
            return
        self.desk.busy = True
        self.desk.busy_text = f"Reading {path.name}..."
        self.desk.error = ""
        self.desk.notice = ""
        self._host.emit()

        def work() -> Any:
            with path.open("rb") as stream:
                return parse_csv_bytes(stream.read(MAX_CSV_BYTES + 1))

        def done(result: Any, error: Exception | None) -> None:
            self.desk.busy = False
            if error is not None:
                if isinstance(error, OSError):
                    self.desk.refresh_entries()
                    self.desk.error = self._friendly_import_file_error(path, error)
                else:
                    self.desk.error = str(error)
            else:
                self.desk.set_parsed(path, result)
            self._host.emit()

        self._host.run_off_thread(work, done)

    @Slot(int)
    def importTurn(self, by: int) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.turn(by)
            self._host.emit()

    @Slot(str)
    def importSetMode(self, mode: str) -> None:
        if (
            self._host.elevated()
            and self._host.screen() == "import"
            and not self.desk.busy
            and mode in ("upsert", "add_only")
        ):
            typed_mode: ImportMode = "add_only" if mode == "add_only" else "upsert"
            self.desk.set_mode(typed_mode)
            self._host.emit()

    @Slot(str)
    def importSetPreset(self, preset: str) -> None:
        if (
            self._host.elevated()
            and self._host.screen() == "import"
            and not self.desk.busy
            and preset in ("native", "square", "shopify", "custom")
        ):
            typed_preset: PresetName = preset  # type: ignore[assignment]
            self.desk.set_preset(typed_preset)
            self._host.emit()

    @Slot(str)
    def importCycleColumn(self, field_name: str) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.cycle_column(field_name)
            self._host.emit()

    @Slot(str)
    def importCycleColumnBack(self, field_name: str) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.cycle_column(field_name, -1)
            self._host.emit()

    def _start_import_preview(self) -> None:
        parsed = self.desk.parsed
        if parsed is None:
            return
        path = self.desk.file_path
        mapping = dict(self.desk.mapping)
        existing = dict(self._products())
        tax_keys = tuple(r.key for r in self._tax().rates)
        mode = self.desk.mode
        source, methods = self.desk.source, self._host.till.for_marked
        self.desk.busy = True
        self.desk.busy_text = "Validating rows..."
        self.desk.error = ""
        self._host.emit()

        def work() -> Any:
            folder = path.resolve().parent if path else None
            pictures: dict[str, bytes | str] = {}
            picture_bytes = 0
            byte_limit_reached = False

            def load_picture(name: str) -> bytes:
                nonlocal picture_bytes, byte_limit_reached
                if folder is None:
                    raise ValueError("Picture files need a CSV folder.")
                too_big = f"Pictures exceed {MAX_IMPORT_PICTURE_MIB} MiB per CSV. Split the import."
                cached = pictures.get(name)
                if cached is None:
                    max_pics = self._max_pictures()
                    if len(pictures) >= max_pics:
                        raise ValueError(f"Use at most {max_pics} different pictures per CSV. Split the import.")
                    if byte_limit_reached:
                        raise ValueError(too_big)
                    try:
                        cached = self._read_picture(folder, name)
                    except ValueError as error:
                        cached = str(error)
                    pictures[name] = cached
                if isinstance(cached, str):
                    raise ValueError(cached)  # noqa: TRY004  (a remembered failure, not a wrong type)
                # Each product stores its own copy, so a picture counts once for every row that uses it.
                if picture_bytes + len(cached) > self._max_picture_bytes():
                    byte_limit_reached = True
                    raise ValueError(too_big)
                picture_bytes += len(cached)
                return cached

            return validate_import(parsed, mapping, existing, tax_keys, mode, source, methods, load_picture)

        def done(result: Any, error: Exception | None) -> None:
            self.desk.busy = False
            if error is not None:
                self.desk.error = str(error)
            else:
                self.desk.set_dry_run(result)
            self._host.emit()

        self._host.run_off_thread(work, done)

    @Slot()
    def importRunPreview(self) -> None:
        if not self._host.elevated() or self._host.screen() != "import" or self.desk.busy or self.desk.parsed is None:
            return
        missing = self.desk.missing_required_fields()
        if missing:
            self.desk.error = f"Map required fields before previewing: {', '.join(missing)}."
            self._host.emit()
            return
        self._start_import_preview()

    @Slot()
    def importReloadFile(self) -> None:
        if (
            not self._host.elevated()
            or self._host.screen() != "import"
            or self.desk.busy
            or self.desk.file_path is None
        ):
            return
        path = self.desk.file_path
        self.desk.dry_run = None
        self.desk.parsed = None
        self.desk.busy = True
        self.desk.busy_text = f"Reloading {path.name}..."
        self.desk.error = ""
        self.desk.notice = ""
        self._host.emit()

        def work() -> Any:
            with path.open("rb") as stream:
                return parse_csv_bytes(stream.read(MAX_CSV_BYTES + 1))

        def done(result: Any, error: Exception | None) -> None:
            if error is not None:
                self.desk.busy = False
                if isinstance(error, OSError):
                    self.desk.error = self._friendly_import_file_error(path, error)
                else:
                    self.desk.error = str(error)
                self._host.emit()
                return
            prior = self.desk.mapping.copy()
            old_headers = self.desk.headers
            self.desk.set_parsed(path, result, preserve_mapping=True)
            if prior != self.desk.mapping or old_headers != self.desk.headers:
                self.desk.busy = False
                self.desk.notice = "Columns changed. Check the mapping before previewing."
                self._host.emit()
                return
            if self.desk.missing_required_fields():
                self.desk.busy = False
                self._host.emit()
                return
            self._start_import_preview()

        self._host.run_off_thread(work, done)

    @Slot(str)
    def importSetFilter(self, mode: str) -> None:
        if self._host.elevated() and self._host.screen() == "import" and not self.desk.busy:
            self.desk.set_filter(mode)
            self._host.emit()

    @Slot()
    def importExportErrors(self) -> None:
        if not self._host.elevated() or self._host.screen() != "import" or self.desk.busy:
            return
        dry = self.desk.dry_run
        if dry is None or not dry.errors:
            return
        folder = self.desk.folder
        folder_label = self.desk._folder_label()
        self.desk.busy = True
        self.desk.busy_text = "Saving error report..."
        self.desk.error = ""
        self._host.emit()

        def done(result: Any, error: Exception | None) -> None:
            self.desk.busy = False
            if error is not None:
                self.desk.error = f"Could not save error report: {error}"
            else:
                dest: Path = result
                self.desk.notice = f"Saved error report: {dest.name} in {folder_label}"
            self._host.emit()

        self._host.run_off_thread(lambda: write_errors_file(folder, dry), done)

    @Slot()
    def importCommit(self) -> None:
        if not self._host.elevated() or self._host.screen() != "import" or self.desk.busy:
            return
        dry = self.desk.dry_run
        if dry is None or not dry.can_commit:
            return
        batch, counts = dry.commit_products, dry.stock_counts
        add_only = self.desk.mode == "add_only"
        self.desk.busy = True
        self.desk.busy_text = f"Importing {len(batch)} products..."
        self.desk.error = ""
        self._host.emit()

        # On this thread: the database connection belongs to it, and nothing else can write meanwhile.
        try:
            added, updated = self._host.till.import_products(batch, counts, add_only=add_only)
        except SaveFailed as error:
            self.desk.error = f"Nothing was imported: {error}"
        else:
            self.desk.set_done(added, updated)
            if off := ", ".join(self._host.till.switched_off):
                self.desk.done_notice = f"{off} is now switched off: no product is marked for it."
        self.desk.busy = False
        self._host.emit()

    @Slot()
    def importBack(self) -> None:
        if not self._host.elevated() or self._host.screen() != "import" or self.desk.busy:
            return
        if not self.desk.back_step():
            self._go("admin")
        else:
            self._host.emit()
