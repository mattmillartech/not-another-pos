"""The Reports screen: what its buttons do, mixed into the controller. The rules are in services/reports.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..services.reports import ReportDesk
from ..services.till import SaveFailed, Till
from .importing import CatalogImportDesk, FolderPicker, write_report_file

if TYPE_CHECKING:
    from .controller import Naming


class Reporting:
    """The part of the controller behind ReportScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        now: Callable[[], float]
        _screen: str
        _elevated: bool
        _naming: Naming | None
        _importer: CatalogImportDesk

        def _emit(self, message: str = "") -> None: ...
        def _unfinished(self) -> bool: ...
        def _method_name(self, method: str) -> str: ...
        def _run_off_thread(
            self, work: Callable[[], Any], on_done: Callable[[Any, Exception | None], None]
        ) -> None: ...

    def _new_reports(self) -> None:
        self._reports = ReportDesk(self.till, lambda: datetime.fromtimestamp(self.now()), self._method_name)
        self._saving_to: FolderPicker | None = None  # where to save, while that is being chosen

    @property
    def _report_busy(self) -> bool:
        return self._saving_to is not None and self._saving_to.busy

    def _reports_view(self) -> dict[str, Any]:
        view = self._reports.view()
        if self._saving_to is not None:
            view["mode"] = "files"
            view["files"] = self._saving_to.folder_view()
            view["fileName"] = self._reports.file_name
        elif self._unfinished():
            view["unfinished"] = "The sale being paid is not in a report until it is finished."
        return view

    def _report_does(self, act: Callable[[], str | None], saving: bool = False) -> None:
        """Run one action on the Reports screen, which needs the admin passcode.

        `saving`: it belongs to choosing a folder, when nothing else on the screen can be touched.
        """
        if not self._elevated or self._screen != "reports" or self._report_busy:
            return
        if saving != (self._saving_to is not None):
            return
        try:
            problem = act() or ""
        except SaveFailed as error:
            problem = f"Not saved: {error}"
        except ValueError as error:
            problem = str(error)
        self._emit(problem)

    # ----- what to show -----

    @Slot(str)
    def reportTab(self, report: str) -> None:
        self._report_does(lambda: self._reports.choose_report(report))

    @Slot(str)
    def reportPeriod(self, name: str) -> None:
        self._report_does(lambda: self._reports.choose_period(name))

    @Slot(str, str, int)
    def reportStep(self, which: str, unit: str, by: int) -> None:
        self._report_does(lambda: self._reports.step(which, unit, by))

    @Slot(str)
    def reportOpenCalendar(self, which: str) -> None:
        self._report_does(lambda: self._reports.open_calendar(which))

    @Slot()
    def reportCloseCalendar(self) -> None:
        self._report_does(self._reports.close_calendar)

    @Slot(int)
    def reportCalendarMonth(self, by: int) -> None:
        self._report_does(lambda: self._reports.calendar_step_month(by))

    @Slot(str)
    def reportPickDate(self, iso: str) -> None:
        self._report_does(lambda: self._reports.pick_date(iso))

    @Slot()
    def reportPickToday(self) -> None:
        self._report_does(self._reports.pick_today)

    @Slot(int)
    def reportBack(self, by: int) -> None:
        self._report_does(lambda: self._reports.look_back(by))

    @Slot(str)
    def reportGroup(self, group: str) -> None:
        self._report_does(lambda: self._reports.choose_group(group))

    @Slot(str)
    def reportColumn(self, column: str) -> None:
        self._report_does(lambda: self._reports.toggle_column(column))

    # ----- layouts -----

    @Slot(int)
    def reportPick(self, number: int) -> None:
        self._report_does(lambda: self._reports.pick_layout(number))

    @Slot()
    def reportSaveAs(self) -> None:
        from .controller import Naming

        def take(name: str) -> str:
            try:
                return self._reports.save_as(name)
            except SaveFailed as error:
                return f"Not saved: {error}"

        def ask() -> None:
            self._naming = Naming("report", title="Name of this report layout", done=take)

        self._report_does(ask)

    @Slot()
    def reportSaveChanges(self) -> None:
        self._report_does(self._reports.save_changes)

    @Slot()
    def reportRemove(self) -> None:
        self._report_does(self._reports.ask_remove)

    @Slot()
    def reportKeep(self) -> None:
        self._report_does(self._reports.keep_layout)

    @Slot()
    def reportConfirmRemove(self) -> None:
        self._report_does(self._reports.remove_layout)

    # ----- the report -----

    @Slot()
    def reportShow(self) -> None:
        self._report_does(self._reports.show)

    @Slot()
    def reportChange(self) -> None:
        self._report_does(self._reports.change)

    @Slot(int)
    def reportTurn(self, by: int) -> None:
        self._report_does(lambda: self._reports.turn(by))

    @Slot()
    def reportMoreLines(self) -> None:
        self._report_does(self._reports.more_lines)

    # ----- exporting it -----

    @Slot()
    def reportExport(self) -> None:
        """Ask for a folder. It starts at the one that the CSV import screen is on."""

        def ask() -> None:
            if self._reports.table is None:
                return
            self._saving_to = FolderPicker(self._importer.default_folder)
            self._saving_to.browse(self._importer.folder)

        self._report_does(ask)

    def _picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._saving_to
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
        def cancel(picker: FolderPicker) -> None:
            self._saving_to = None

        self._picker_does(cancel)

    @Slot()
    def reportSaveHere(self) -> None:
        def save(picker: FolderPicker) -> None:
            name, text = self._reports.export()
            folder = picker.folder
            picker.busy, picker.busy_text, picker.error = True, "Saving the report...", ""

            def done(result: Any, error: Exception | None) -> None:
                from .controller import Good

                picker.busy = False
                if error is not None:
                    picker.error = f"Not saved: {error}"
                    self._emit()
                    return
                self._saving_to = None
                self._importer.browse(folder)  # the next one starts here
                self._emit(Good(f"Saved {result.name} in {folder.name or folder}."))

            self._run_off_thread(lambda: write_report_file(folder, name, text), done)

        self._picker_does(save)
