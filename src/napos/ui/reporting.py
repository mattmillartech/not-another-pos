"""The Reports screen as a composed QObject sub-controller. The rules are in services/reports.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..services.reports import ReportDesk
from ..services.till import SaveFailed
from .importing import FolderPicker, write_report_file
from .state import Good, ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class ReportController(QObject):
    """Composed QObject behind ReportScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        method_name: Callable[[str], str],
        unfinished: Callable[[], bool],
        open_close_history: Callable[[int], str],
        default_folder: Callable[[], Path],
        current_folder: Callable[[], Path],
        browse_folder: Callable[[Path], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._method_name = method_name
        self._unfinished = unfinished
        self._open_close_history = open_close_history
        self._default_folder = default_folder
        self._current_folder = current_folder
        self._browse_folder = browse_folder
        self.reset()

    def reset(self) -> None:
        self.desk = ReportDesk(self._host.till, lambda: datetime.fromtimestamp(self._host.now()), self._method_name)
        self.saving_to: FolderPicker | None = None  # where to save, while that is being chosen

    @property
    def busy(self) -> bool:
        return self.saving_to is not None and self.saving_to.busy

    def build_view(self) -> dict[str, Any]:
        view = self.desk.view()
        if self.saving_to is not None:
            view["mode"] = "files"
            view["files"] = self.saving_to.folder_view()
            view["fileName"] = self.desk.file_name
        elif self._unfinished():
            view["unfinished"] = "The sale being paid is not in a report until it is finished."
        return view

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "reports" and self._host.elevated() else {}

    def _report_does(self, act: Callable[[], str | None], saving: bool = False) -> None:
        """Run one action on the Reports screen, which needs the admin passcode.

        `saving`: it belongs to choosing a folder, when nothing else on the screen can be touched.
        """
        self._host.run_action(
            "reports",
            act,
            allow=not self.busy and saving == (self.saving_to is not None),
        )

    # ----- what to show -----

    @Slot(str)
    def reportTab(self, report: str) -> None:
        self._report_does(lambda: self.desk.choose_report(report))

    @Slot(str)
    def reportPeriod(self, name: str) -> None:
        self._report_does(lambda: self.desk.choose_period(name))

    @Slot(str)
    def reportOpenCalendar(self, which: str) -> None:
        self._report_does(lambda: self.desk.open_calendar(which))

    @Slot()
    def reportCloseCalendar(self) -> None:
        self._report_does(self.desk.close_calendar)

    @Slot(int)
    def reportCalendarMonth(self, by: int) -> None:
        self._report_does(lambda: self.desk.calendar_step_month(by))

    @Slot(str)
    def reportPickDate(self, iso: str) -> None:
        self._report_does(lambda: self.desk.pick_date(iso))

    @Slot()
    def reportPickToday(self) -> None:
        self._report_does(self.desk.pick_today)

    @Slot(int)
    def reportBack(self, by: int) -> None:
        self._report_does(lambda: self.desk.look_back(by))

    @Slot(str)
    def reportGroup(self, group: str) -> None:
        self._report_does(lambda: self.desk.choose_group(group))

    @Slot(str)
    def reportColumn(self, column: str) -> None:
        self._report_does(lambda: self.desk.toggle_column(column))

    # ----- layouts -----

    @Slot(int)
    def reportPick(self, number: int) -> None:
        self._report_does(lambda: self.desk.pick_layout(number))

    @Slot()
    def reportSaveAs(self) -> None:
        if not self._host.elevated() or self._host.screen() != "reports" or self.busy or self.saving_to is not None:
            return

        def take(name: str) -> str:
            try:
                return self.desk.save_as(name)
            except SaveFailed as error:
                return f"Not saved: {error}"

        self._host.open_naming("report", title="Name of this report layout", done=take)

    @Slot()
    def reportSaveChanges(self) -> None:
        self._report_does(self.desk.save_changes)

    @Slot()
    def reportRemove(self) -> None:
        self._report_does(self.desk.ask_remove)

    @Slot()
    def reportKeep(self) -> None:
        self._report_does(self.desk.keep_layout)

    @Slot()
    def reportConfirmRemove(self) -> None:
        self._report_does(self.desk.remove_layout)

    # ----- the report -----

    @Slot()
    def reportShow(self) -> None:
        self._report_does(self.desk.show)

    @Slot()
    def reportChange(self) -> None:
        self._report_does(self.desk.change)

    @Slot(int)
    def reportTurn(self, by: int) -> None:
        self._report_does(lambda: self.desk.turn(by))

    @Slot()
    def reportMoreLines(self) -> None:
        self._report_does(self.desk.more_lines)

    @Slot(int)
    def reportOpenClose(self, close_id: int) -> None:
        self._report_does(lambda: self._open_close_history(close_id))

    @Slot(str)
    def reportClosesDatePreset(self, preset: str) -> None:
        self._report_does(lambda: self.desk.set_closes_date_preset(preset))

    @Slot()
    def reportClosesVarianceOnly(self) -> None:
        self._report_does(self.desk.toggle_closes_variance_only)

    @Slot()
    def reportClosesResetFilters(self) -> None:
        self._report_does(self.desk.reset_closes_filters)

    @Slot(str)
    def reportAuditDatePreset(self, preset: str) -> None:
        self._report_does(lambda: self.desk.set_audit_date_preset(preset))

    @Slot(str)
    def reportAuditEventType(self, event_type: str) -> None:
        self._report_does(lambda: self.desk.set_audit_event_type(event_type))

    @Slot()
    def reportAuditCycleClerk(self) -> None:
        self._report_does(self.desk.cycle_audit_clerk)

    @Slot()
    def reportAuditResetFilters(self) -> None:
        self._report_does(self.desk.reset_audit_filters)

    # ----- exporting it -----

    @Slot()
    def reportExport(self) -> None:
        """Ask for a folder. It starts at the one that the CSV import screen is on."""

        def ask() -> None:
            if not self.desk.can_export:
                return
            self.saving_to = FolderPicker(self._default_folder())
            self.saving_to.browse(self._current_folder())

        self._report_does(ask)

    def _picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self.saving_to
        if picker is not None:
            self._report_does(lambda: act(picker), saving=True)

    @Slot(str)
    def reportBrowse(self, folder: str) -> None:
        self._picker_does(lambda picker: picker.browse(Path(folder)))

    @Slot()
    def reportUp(self) -> None:
        self._picker_does(lambda picker: picker.go_up())

    @Slot(int)
    def reportFolderTurn(self, by: int) -> None:
        self._picker_does(lambda picker: picker.turn(by))

    @Slot()
    def reportCancelExport(self) -> None:
        def cancel(_picker: FolderPicker) -> None:
            self.saving_to = None

        self._picker_does(cancel)

    @Slot()
    def reportSaveHere(self) -> None:
        picker = self.saving_to
        if not self._host.elevated() or self._host.screen() != "reports" or picker is None or picker.busy:
            return
        folder = picker.folder
        try:
            build = self.desk.prepare_export()
        except ValueError as error:
            self._host.emit(str(error))
            return
        picker.busy, picker.busy_text, picker.error = True, "Saving the report...", ""
        self._host.emit()

        def work() -> Path:
            name, text = build()
            return write_report_file(folder, name, text)

        def done(result: Any, error: Exception | None) -> None:
            picker.busy = False
            if error is not None:
                picker.error = f"Not saved: {error}"
                self._host.emit()
                return
            self.saving_to = None
            self._browse_folder(folder)  # the next one starts here
            self._host.emit(Good(f"Saved {result.name} in {folder.name or folder}."))

        self._host.run_off_thread(work, done)
