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
from .state import Good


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
        def _scan_picker(
            self,
            picker: FolderPicker,
            folder: Path | None = None,
            *,
            probe_usb: bool = True,
            require_dir: bool = False,
            reset_page: bool = False,
            clear_messages: bool = False,
            busy_text: str = "Loading folder...",
            is_active: Callable[[], bool] | None = None,
        ) -> None: ...

    def _new_reports(self) -> None:
        self._reports = ReportDesk(self.till, lambda: datetime.fromtimestamp(self.now()), self._method_name)
        self._saving_to: FolderPicker | None = None  # where to save, while that is being chosen

    @property
    def _report_busy(self) -> bool:
        return self._saving_to is not None and self._saving_to.io_busy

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
        self._run_action(
            "reports",
            act,
            allow=not self._report_busy and saving == (self._saving_to is not None),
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
        if not self._elevated or self._screen != "reports" or self._report_busy or self._saving_to is not None:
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

        def ask() -> None:
            if self._reports.table is None:
                return
            picker = FolderPicker(
                self._importer.folder,
                default_folder=self._importer.default_folder,
                scan=False,
            )
            self._saving_to = picker
            self._scan_picker(
                picker,
                probe_usb=True,
                is_active=lambda: self._elevated and self._screen == "reports" and self._saving_to is picker,
            )

        self._report_does(ask)

    def _picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._saving_to
        if picker is not None:
            self._report_does(lambda: act(picker), saving=True)

    @Slot(str)
    def reportBrowse(self, folder: str) -> None:
        def browse(picker: FolderPicker) -> None:
            self._scan_picker(
                picker,
                Path(folder),
                probe_usb=True,
                require_dir=True,
                reset_page=True,
                clear_messages=True,
                is_active=lambda: self._elevated and self._screen == "reports" and self._saving_to is picker,
            )

        self._picker_does(browse)

    @Slot()
    def reportUp(self) -> None:
        def up(picker: FolderPicker) -> None:
            parent = picker.folder.parent
            if parent != picker.folder:
                self._scan_picker(
                    picker,
                    parent,
                    probe_usb=True,
                    require_dir=True,
                    reset_page=True,
                    clear_messages=True,
                    is_active=lambda: self._elevated and self._screen == "reports" and self._saving_to is picker,
                )

        self._picker_does(up)

    @Slot(int)
    def reportFolderTurn(self, by: int) -> None:
        def turn(picker: FolderPicker) -> None:
            if not picker.busy:
                picker.turn(by)

        self._picker_does(turn)

    @Slot()
    def reportCancelExport(self) -> None:
        def cancel(picker: FolderPicker) -> None:
            picker.cancel_pending()
            self._saving_to = None

        self._picker_does(cancel)

    @Slot()
    def reportSaveHere(self) -> None:
        def save(picker: FolderPicker) -> None:
            if picker.io_busy:
                return
            picker.cancel_pending()
            name, text = self._reports.export()
            folder = picker.folder
            picker.busy, picker.busy_text, picker.error = True, "Saving the report...", ""

            def done(result: Any, error: Exception | None) -> None:
                picker.busy = False
                picker.busy_text = ""
                if error is not None:
                    picker.error = f"Not saved: {error}"
                    self._emit()
                    return
                self._saving_to = None
                self._importer.set_folder(folder)  # the next one starts here
                self._emit(Good(f"Saved {result.name} in {folder.name or folder}."))

            self._run_off_thread(lambda: write_report_file(folder, name, text), done)

        self._picker_does(save)
