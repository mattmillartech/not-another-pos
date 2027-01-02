"""Admin > Settings > Config export & import as a composed QObject sub-controller.

Handles touch-first export/import folder and file browsing, off-thread bundle
I/O, read-only preview/diff pagination, and explicit admin confirmation.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.branding import resolve_theme
from ..domain.config_bundle import (
    CONFIG_SCHEMA_VERSION,
    ConfigImportPreview,
    ConfigValidationError,
    ProfileConfigBundle,
)
from ..services.config_migration import (
    AdminRequiredError,
    BundleFileFingerprint,
    build_config_bundle,
    bundle_file_fingerprint,
    import_config,
    load_config_bundle_with_fingerprint,
    preview_config_import,
    require_admin,
    write_config_bundle,
)
from ..services.till import SaveFailed
from .importing import FolderPicker
from .state import Good, ShellHost
from .workers import DaemonPool

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1

PREVIEW_ROWS = 5  # diff rows shown per page on 1024x768 ConfigScreen


def _format_ui_error(error: Exception, *, fallback: str) -> str:
    """Return a user-safe message without leaking host-specific OS paths, logging raw OSError locally."""
    if (
        isinstance(error, OSError)
        and not isinstance(error, AdminRequiredError)
        and (error.errno is not None or error.filename is not None or error.filename2 is not None)
    ):
        logging.getLogger(__name__).warning(
            "Configuration UI I/O error (%s, errno=%s): %s",
            type(error).__name__,
            error.errno,
            error,
        )
        reason = error.strerror or "I/O error"
        return f"{fallback}: {reason}."
    return str(error)


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]
class ConfigController(QObject):
    """Composed QObject behind ConfigScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        default_folder: Callable[[], Path],
        bg_executor: Callable[[], DaemonPool],
        on_applied: Callable[[], None],
        reconcile_close: Callable[[], None] = lambda: None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._default_folder = default_folder
        self._bg_executor = bg_executor
        self._on_applied = on_applied
        self._reconcile_close = reconcile_close
        self._mode: str = "home"  # "home" | "export" | "import_pick" | "preview"
        self._picker: FolderPicker | None = None
        self._picker_files: dict[str, Any] = {}
        self._busy: bool = False
        self._busy_text: str = ""
        self._source_path: str = ""
        self._source_fingerprint: BundleFileFingerprint | None = None
        self._bundle: ProfileConfigBundle | None = None
        self._preview: ConfigImportPreview | None = None
        self._preview_page: int = 0
        self._last_export_path: str = ""
        self._generation: int = 0

    def release(self) -> None:
        """Reset transient UI state when the till closes."""
        self._reset_state()

    def note_told(self) -> None:
        """Clear transient chooser/preview state when leaving ConfigScreen or locking."""
        if self._host.screen() != "config" or not self._host.elevated():
            self._reset_state()

    def _reset_state(self) -> None:
        self._generation += 1
        self._mode = "home"
        self._picker = None
        self._picker_files = {}
        self._busy = False
        self._busy_text = ""
        self._source_path = ""
        self._source_fingerprint = None
        self._bundle = None
        self._preview = None
        self._preview_page = 0

    def _authenticated_admin(self) -> str:
        if not self._host.elevated():
            raise AdminRequiredError("Admin sign-in is required.")
        return require_admin(self._host.till.store, self._host.admin_actor())

    def _callback_is_current(
        self,
        *,
        generation: int,
        picker: FolderPicker | None,
        mode: str,
        actor: str,
    ) -> str | None:
        """Return the current authenticated admin iff an async callback still matches the active flow."""
        if (
            self._generation != generation
            or self._mode != mode
            or self._picker is not picker
            or self._host.screen() != "config"
            or not self._host.elevated()
        ):
            return None
        try:
            current_actor = self._authenticated_admin()
        except AdminRequiredError:
            return None
        if current_actor != actor:
            return None
        return current_actor

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view()

    def build_view(self) -> dict[str, Any]:
        if self._host.screen() != "config" or not self._host.elevated():
            return {}
        till = self._host.till
        shop = till.shop_profile
        branding = till.branding
        devices = till.devices
        tax = till.tax
        picker_view: dict[str, Any] = {}
        if self._picker is not None:
            picker_view = {
                **self._picker_files,
                "busy": self._busy or self._picker.busy,
                "error": self._picker.error,
            }
        preview_view: dict[str, Any] = {}
        if self._preview is not None:
            all_items = self._preview.all_items
            pages = max(1, (len(all_items) + PREVIEW_ROWS - 1) // PREVIEW_ROWS)
            page = min(self._preview_page, pages - 1)
            start = page * PREVIEW_ROWS
            rows = [
                {
                    "section": item.section,
                    "label": item.label,
                    "current": item.current_value,
                    "incoming": item.incoming_value,
                    "status": item.status,
                    "note": item.note,
                }
                for item in all_items[start : start + PREVIEW_ROWS]
            ]
            preview_view = {
                "fileName": Path(self._source_path).name if self._source_path else "",
                "schemaVersion": self._preview.schema_version,
                "exportedAt": self._preview.exported_at,
                "changesCount": len(self._preview.changes),
                "preservedCount": len(self._preview.preserved),
                "hardwareCount": len(self._preview.hardware_review),
                "unchangedCount": self._preview.unchanged_count,
                "warnings": list(self._preview.warnings),
                "blockingErrors": list(self._preview.blocking_errors),
                "canApply": self._preview.can_apply and not self._busy,
                "rows": rows,
                "page": page,
                "pages": pages,
            }
        logo_uses = [
            label
            for enabled, label in ((branding.header_logo, "clerk header"), (branding.receipt_logo, "receipts"))
            if enabled
        ]
        logo_status = (
            ("Logo saved" + (f" ({', '.join(logo_uses)})" if logo_uses else "")) if branding.has_logo else "No logo"
        )
        return {
            "mode": self._mode,
            "busy": self._busy,
            "busyText": self._busy_text,
            "files": picker_view,
            "preview": preview_view,
            "schemaVersion": CONFIG_SCHEMA_VERSION,
            "lastExportPath": self._last_export_path,
            "summary": {
                "shopName": shop.name or "(not set)",
                "themeName": resolve_theme(branding.theme).name,
                "logoStatus": logo_status,
                "paperWidth": f"{devices.columns} cols ({'80 mm' if devices.columns >= 48 else '58 mm'})",
                "cashStep": "Off (1c)" if shop.cash_step == 1 else f"Nearest {shop.cash_step}c",
                "taxStatus": ("On (" + ("included" if tax.included else "added") + ")") if tax.enabled else "Off",
            },
        }

    def _run(self, act: Callable[[], str | None], *, allow_busy: bool = False) -> None:
        self._host.run_action("config", act, allow=allow_busy or not self._busy)

    @Slot()
    def startExport(self) -> None:
        def act() -> str | None:
            try:
                self._authenticated_admin()
            except AdminRequiredError as error:
                return str(error)
            self._generation += 1
            self._mode = "export"
            self._picker = FolderPicker(self._default_folder(), files=False)
            self._picker_files = self._picker.folder_view()
            return None

        self._run(act)

    @Slot()
    def startImport(self) -> None:
        def act() -> str | None:
            try:
                self._authenticated_admin()
            except AdminRequiredError as error:
                return str(error)
            self._generation += 1
            self._mode = "import_pick"
            self._bundle = None
            self._preview = None
            self._source_path = ""
            self._source_fingerprint = None
            self._preview_page = 0
            self._picker = FolderPicker(self._default_folder(), files=True, extensions=(".json",))
            self._picker_files = self._picker.folder_view()
            return None

        self._run(act)

    @Slot()
    def cancelFlow(self) -> None:
        def act() -> str | None:
            self._reset_state()
            return None

        self._run(act, allow_busy=True)

    def _picking(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._picker
        if picker is None:
            return

        def do() -> str | None:
            act(picker)
            self._picker_files = picker.folder_view()
            return None

        self._run(do)

    @Slot()
    def up(self) -> None:
        self._picking(lambda picker: picker.go_up())

    @Slot()
    def refreshChooser(self) -> None:
        def refresh(picker: FolderPicker) -> None:
            picker.error = ""
            picker.refresh_entries()

        self._picking(refresh)

    @Slot(str)
    def browse(self, path_text: str) -> None:
        target = Path(path_text)
        if self._mode == "import_pick" and target.is_file():
            self.selectImportFile(path_text)
            return
        self._picking(lambda picker: picker.browse(target))

    @Slot(int)
    def folderTurn(self, delta: int) -> None:
        self._picking(lambda picker: picker.turn(delta))

    @Slot()
    def exportHere(self) -> None:
        def act() -> str | None:
            picker = self._picker
            if self._mode != "export" or picker is None:
                return None
            try:
                actor = self._authenticated_admin()
                bundle = build_config_bundle(self._host.till.store)
            except (AdminRequiredError, ConfigValidationError, ValueError) as error:
                picker.error = str(error)
                return str(error)

            self._generation += 1
            generation = self._generation
            destination = picker.folder
            self._busy = True
            self._busy_text = "Exporting configuration..."
            picker.busy = True
            picker.error = ""

            def done(written: Any, error: Exception | None) -> None:
                if (
                    self._callback_is_current(
                        generation=generation,
                        picker=picker,
                        mode="export",
                        actor=actor,
                    )
                    is None
                ):
                    return
                self._busy = False
                self._busy_text = ""
                picker.busy = False
                if error is not None:
                    message = _format_ui_error(error, fallback="Could not save configuration file")
                    picker.error = message
                    self._host.emit(message)
                    return
                self._last_export_path = str(written)
                self._reset_state()
                self._host.emit(Good(f"Configuration exported to {Path(str(written)).name}."))

            self._host.run_off_thread(
                lambda: write_config_bundle(bundle, destination),
                done,
                executor=self._bg_executor(),
            )
            return None

        self._run(act)

    @Slot(str)
    def selectImportFile(self, path_text: str) -> None:
        def act() -> str | None:
            picker = self._picker
            if self._mode != "import_pick" or picker is None:
                return None
            try:
                actor = self._authenticated_admin()
            except AdminRequiredError as error:
                return str(error)
            self._generation += 1
            generation = self._generation
            target = Path(path_text)
            self._busy = True
            self._busy_text = "Checking configuration bundle..."
            picker.busy = True
            picker.error = ""

            def done(loaded: Any, error: Exception | None) -> None:
                current_actor = self._callback_is_current(
                    generation=generation,
                    picker=picker,
                    mode="import_pick",
                    actor=actor,
                )
                if current_actor is None:
                    return
                self._busy = False
                self._busy_text = ""
                picker.busy = False
                if error is not None:
                    message = _format_ui_error(error, fallback="Could not read configuration file")
                    picker.error = message
                    self._host.emit(message)
                    return
                assert isinstance(loaded, tuple) and len(loaded) == 2
                bundle_obj, file_fingerprint = loaded
                assert isinstance(bundle_obj, ProfileConfigBundle)
                assert isinstance(file_fingerprint, BundleFileFingerprint)
                try:
                    preview = preview_config_import(self._host.till, bundle_obj, actor=current_actor)
                except (AdminRequiredError, ConfigValidationError, ValueError) as preview_error:
                    picker.error = str(preview_error)
                    self._host.emit(str(preview_error))
                    return
                self._source_path = str(target)
                self._source_fingerprint = file_fingerprint
                self._bundle = bundle_obj
                self._preview = preview
                self._preview_page = 0
                self._mode = "preview"
                self._picker = None
                self._picker_files = {}
                self._host.emit()

            self._host.run_off_thread(
                lambda: load_config_bundle_with_fingerprint(target),
                done,
                executor=self._bg_executor(),
            )
            return None

        self._run(act)

    @Slot(int)
    def previewTurn(self, delta: int) -> None:
        def act() -> str | None:
            if self._preview is None:
                return None
            total = len(self._preview.all_items)
            pages = max(1, (total + PREVIEW_ROWS - 1) // PREVIEW_ROWS)
            self._preview_page = max(0, min(self._preview_page + delta, pages - 1))
            return None

        self._run(act)

    @Slot()
    def applyImport(self) -> None:
        def act() -> str | None:
            if self._mode != "preview" or self._bundle is None or self._preview is None:
                return None
            try:
                actor = self._authenticated_admin()
            except AdminRequiredError as error:
                self._reset_state()
                return str(error)
            if self._source_path and self._source_fingerprint is not None:
                try:
                    current_file_fp = bundle_file_fingerprint(Path(self._source_path))
                except ConfigValidationError:
                    self._reset_state()
                    return (
                        "The selected configuration file is no longer available on disk. "
                        "Select the file again to preview before applying."
                    )
                if current_file_fp != self._source_fingerprint:
                    self._reset_state()
                    return (
                        "The selected configuration file changed on disk since preview. "
                        "Select the file again to preview before applying."
                    )
            try:
                fresh_preview = preview_config_import(self._host.till, self._bundle, actor=actor)
            except (AdminRequiredError, ConfigValidationError, ValueError) as error:
                return str(error)
            if fresh_preview.target_fingerprint != self._preview.target_fingerprint or fresh_preview != self._preview:
                self._preview = fresh_preview
                self._preview_page = 0
                return (
                    "Target configuration changed since preview. "
                    "Review the updated preview and tap Apply configuration again to confirm."
                )
            before_currency = self._host.till.shop_profile.currency_code
            try:
                result = import_config(
                    self._host.till,
                    self._bundle,
                    actor=actor,
                    expected_target_fingerprint=self._preview.target_fingerprint,
                )
            except (AdminRequiredError, ConfigValidationError, SaveFailed, ValueError) as error:
                return str(error)
            self._on_applied()
            if self._host.till.shop_profile.currency_code != before_currency:
                self._reconcile_close()
            self._reset_state()
            if result.logo_mirror_pending:
                if result.applied_changes == 0:
                    return (
                        "Configuration is saved in the database, but local logo sync is pending. "
                        "Fix folder permissions and retry import or restart the till."
                    )
                word = "setting" if result.applied_changes == 1 else "settings"
                note = (
                    f"Configuration saved to database ({result.applied_changes} {word} updated), "
                    "but local logo sync is pending. Retry import or restart the till."
                )
                if result.hardware_review_count:
                    note += " Review hardware bindings in Devices."
                return note
            if result.applied_changes == 0:
                note = "Configuration already matches this bundle. No changes made."
            else:
                word = "setting" if result.applied_changes == 1 else "settings"
                note = f"Configuration imported ({result.applied_changes} {word} updated)."
                if result.hardware_review_count:
                    note += " Review hardware bindings in Devices."
            return Good(note)

        self._run(act)
