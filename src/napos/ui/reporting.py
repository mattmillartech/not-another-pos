"""The Reports screen: what its buttons do, mixed into the controller. The rules are in services/reports.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..services.reports import ReportDesk
from ..services.till import SaveFailed, Till
from .importing import CatalogImportDesk, CsvExportPicker, FolderPicker, write_report_file


class Reporting:
    """The part of the controller behind ReportScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        now: Callable[[], float]
        _screen: str
        _elevated: bool
        _importer: CatalogImportDesk

        def _emit(self, message: str = "") -> None: ...
        def _open_naming(
            self,
            purpose: str,
            text: str = "",
            *,
            title: str = "",
            hint: str = "",
            done: Callable[[str], str] | None = None,
        ) -> None: ...
        def _run_action(
            self,
            screen: str,
            act: Callable[[], str | None],
            *,
            allow: bool = True,
            save_prefix: str = "Not saved: ",
            before: Callable[[], None] | None = None,
            after: Callable[[], None] | None = None,
        ) -> None: ...
        def _unfinished(self) -> bool: ...
        def _method_name(self, method: str) -> str: ...
        def _open_close_history(self, close_id: int) -> str: ...
        def _run_off_thread(
            self, work: Callable[[], Any], on_done: Callable[[Any, Exception | None], None]
        ) -> None: ...

    def _new_reports(self) -> None:
        self._reports = ReportDesk(self.till, lambda: datetime.fromtimestamp(self.now()), self._method_name)
        self._report_export = CsvExportPicker(
            mode="files",
            busy_text="Saving the report...",
            importer=lambda: self._importer,
            run=lambda act, saving: self._report_does(act, saving=saving),
            run_off_thread=self._run_off_thread,
            emit=self._emit,
        )

    @property
    def _saving_to(self) -> FolderPicker | None:
        return self._report_export.picker

    @_saving_to.setter
    def _saving_to(self, picker: FolderPicker | None) -> None:
        self._report_export.picker = picker

    @property
    def _report_busy(self) -> bool:
        return self._report_export.busy

    def _reports_view(self) -> dict[str, Any]:
        view = self._reports.view()
        if not self._report_export.apply_view(view, lambda: self._reports.file_name) and self._unfinished():
            view["unfinished"] = "The sale being paid is not in a report until it is finished."
        return view

    def _report_does(self, act: Callable[[], str | None], saving: bool = False) -> None:
        """Run one action on the Reports screen, which needs the admin passcode.

        `saving`: it belongs to choosing a folder, when nothing else on the screen can be touched.
        """
        self._run_action(
            "reports",
            act,
            allow=not self._report_busy and saving == self._report_export.active,
        )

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
        if not self._elevated or self._screen != "reports" or self._report_busy or self._report_export.active:
            return

        def take(name: str) -> str:
            try:
                return self._reports.save_as(name)
            except SaveFailed as error:
                return f"Not saved: {error}"

        self._open_naming("report", title="Name of this report layout", done=take)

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

    @Slot(int)
    def reportOpenClose(self, close_id: int) -> None:
        self._report_does(lambda: self._open_close_history(close_id))

    # ----- exporting it -----

    @Slot()
    def reportExport(self) -> None:
        """Ask for a folder. It starts at the one that the CSV import screen is on."""
        self._report_export.open(lambda: self._reports.table is not None)

    @Slot(str)
    def reportBrowse(self, folder: str) -> None:
        self._report_export.browse(folder)

    @Slot()
    def reportUp(self) -> None:
        self._report_export.go_up()

    @Slot(int)
    def reportFolderTurn(self, by: int) -> None:
        self._report_export.turn(by)

    @Slot()
    def reportCancelExport(self) -> None:
        self._report_export.cancel()

    @Slot()
    def reportSaveHere(self) -> None:
        self._report_export.save_here(self._reports.export, writer=write_report_file)
