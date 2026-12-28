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
from .worker import ReportDeskState, TillWorker, capture_report_state

if TYPE_CHECKING:
    from .controller import Naming


class Reporting:
    """The part of the controller behind ReportScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till | None
        _worker: TillWorker | None
        _saving: bool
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
        def _run_worker_task(
            self,
            work: Callable[[TillWorker], Any],
            on_done: Callable[[Any, BaseException | None], None],
            *,
            busy: bool = True,
            with_snapshot: bool = True,
        ) -> None: ...

    def _new_reports(self, *, fetch: bool = True) -> None:
        self._saving_to: FolderPicker | None = None  # where to save, while that is being chosen
        self._reports_state: ReportDeskState | None = None
        if self._worker is not None:
            if not fetch:
                return

            def done(state: ReportDeskState, error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                self._reports_state = state
                self._emit()

            self._run_worker_task(lambda worker: worker.reset_report_desk(), done, with_snapshot=False)
            return
        assert self.till is not None
        self._reports = ReportDesk(self.till, lambda: datetime.fromtimestamp(self.now()), self._method_name)

    @property
    def _report_busy(self) -> bool:
        return self._saving_to is not None and self._saving_to.busy

    def _reports_view(self) -> dict[str, Any]:
        if self._worker is not None:
            if self._reports_state is None:
                return {}
            view = dict(self._reports_state.view)
            file_name = self._reports_state.file_name
        else:
            view = self._reports.view()
            file_name = self._reports.file_name
        if self._saving_to is not None:
            view["mode"] = "files"
            view["files"] = self._saving_to.folder_view()
            view["fileName"] = file_name
        elif self._unfinished():
            view["unfinished"] = "The sale being paid is not in a report until it is finished."
        return view

    def _report_does(
        self, act: Callable[[ReportDesk], str | None], saving: bool = False, *, mutates: bool = False
    ) -> None:
        """Run one action on the Reports screen, which needs the admin passcode.

        `saving`: it belongs to choosing a folder, when nothing else on the screen can be touched.
        """
        if self._saving or not self._elevated or self._screen != "reports" or self._report_busy:
            return
        if saving != (self._saving_to is not None):
            return
        if self._worker is not None:

            def work(worker: TillWorker) -> tuple[str, ReportDeskState]:
                assert worker.report_desk is not None
                try:
                    problem = act(worker.report_desk) or ""
                except SaveFailed as error:
                    problem = f"Not saved: {error}"
                except ValueError as error:
                    problem = str(error)
                return problem, capture_report_state(worker.report_desk)

            def done(result: tuple[str, ReportDeskState], error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                problem, state = result
                self._reports_state = state
                self._emit(problem)

            self._run_worker_task(work, done, with_snapshot=mutates)
            return
        try:
            problem = act(self._reports) or ""
        except SaveFailed as error:
            problem = f"Not saved: {error}"
        except ValueError as error:
            problem = str(error)
        self._emit(problem)

    # ----- what to show -----

    @Slot(str)
    def reportTab(self, report: str) -> None:
        self._report_does(lambda desk: desk.choose_report(report))

    @Slot(str)
    def reportPeriod(self, name: str) -> None:
        self._report_does(lambda desk: desk.choose_period(name))

    @Slot(str, str, int)
    def reportStep(self, which: str, unit: str, by: int) -> None:
        self._report_does(lambda desk: desk.step(which, unit, by))

    @Slot(int)
    def reportBack(self, by: int) -> None:
        self._report_does(lambda desk: desk.look_back(by))

    @Slot(str)
    def reportGroup(self, group: str) -> None:
        self._report_does(lambda desk: desk.choose_group(group))

    @Slot(str)
    def reportColumn(self, column: str) -> None:
        self._report_does(lambda desk: desk.toggle_column(column))

    # ----- layouts -----

    @Slot(int)
    def reportPick(self, number: int) -> None:
        self._report_does(lambda desk: desk.pick_layout(number))

    @Slot()
    def reportSaveAs(self) -> None:
        from .controller import Naming

        if self._saving or not self._elevated or self._screen != "reports" or self._report_busy:
            return
        if self._saving_to is not None:
            return
        if self._worker is not None:

            def take_async(name: str, finish: Callable[[str], None]) -> None:
                def work(worker: TillWorker) -> tuple[str, ReportDeskState]:
                    assert worker.report_desk is not None
                    try:
                        problem = worker.report_desk.save_as(name)
                    except SaveFailed as error:
                        problem = f"Not saved: {error}"
                    return problem, capture_report_state(worker.report_desk)

                def done(result: tuple[str, ReportDeskState], error: BaseException | None) -> None:
                    if error is not None:
                        finish(str(error))
                        return
                    problem, state = result
                    self._reports_state = state
                    finish(problem)

                self._run_worker_task(work, done, with_snapshot=False)

            self._naming = Naming("report", title="Name of this report layout", done_async=take_async)
            self._emit()
            return

        def take(name: str) -> str:
            try:
                return self._reports.save_as(name)
            except SaveFailed as error:
                return f"Not saved: {error}"

        self._naming = Naming("report", title="Name of this report layout", done=take)
        self._emit()

    @Slot()
    def reportSaveChanges(self) -> None:
        self._report_does(lambda desk: desk.save_changes())

    @Slot()
    def reportRemove(self) -> None:
        self._report_does(lambda desk: desk.ask_remove())

    @Slot()
    def reportKeep(self) -> None:
        self._report_does(lambda desk: desk.keep_layout())

    @Slot()
    def reportConfirmRemove(self) -> None:
        self._report_does(lambda desk: desk.remove_layout())

    # ----- the report -----

    @Slot()
    def reportShow(self) -> None:
        self._report_does(lambda desk: desk.show())

    @Slot()
    def reportChange(self) -> None:
        self._report_does(lambda desk: desk.change())

    @Slot(int)
    def reportTurn(self, by: int) -> None:
        self._report_does(lambda desk: desk.turn(by))

    @Slot()
    def reportMoreLines(self) -> None:
        self._report_does(lambda desk: desk.more_lines())

    # ----- exporting it -----

    @Slot()
    def reportExport(self) -> None:
        """Ask for a folder. It starts at the one that the CSV import screen is on."""
        if self._saving or not self._elevated or self._screen != "reports" or self._report_busy:
            return
        if self._saving_to is not None:
            return
        has_table = (
            self._reports_state.has_table
            if self._worker is not None and self._reports_state is not None
            else (False if self._worker is not None else self._reports.table is not None)
        )
        if not has_table:
            return
        self._saving_to = FolderPicker(self._importer.default_folder)
        self._saving_to.browse(self._importer.folder)
        self._emit()

    def _picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._saving_to
        if picker is None or self._saving or not self._elevated or self._screen != "reports" or self._report_busy:
            return
        try:
            act(picker)
        except (SaveFailed, ValueError) as error:
            self._emit(str(error))
            return
        self._emit()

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
        def start_write(picker: FolderPicker, name: str, text: str) -> None:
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

        def save(picker: FolderPicker) -> None:
            if self._worker is not None:

                def work(worker: TillWorker) -> tuple[str, str]:
                    assert worker.report_desk is not None
                    return worker.report_desk.export()

                def exported(result: tuple[str, str], error: BaseException | None) -> None:
                    if error is not None:
                        picker.error = f"Not saved: {error}"
                        self._emit()
                        return
                    name, text = result
                    start_write(picker, name, text)
                    self._emit()

                self._run_worker_task(work, exported, with_snapshot=False)
                return
            name, text = self._reports.export()
            start_write(picker, name, text)

        self._picker_does(save)
