"""The Invoices screen: what its buttons do, mixed into the controller. The rules are in services/invoices.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..services.access import Attempt
from ..services.invoices import InvoiceDesk, InvoiceService
from ..services.till import SaveFailed, Till
from .worker import InvoiceDeskState, TillWorker, capture_invoice_state

if TYPE_CHECKING:
    from ..domain.access import Person
    from .controller import Naming


class Invoicing:
    """The part of the controller behind InvoiceScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till | None
        _worker: TillWorker | None
        _saving: bool
        now: Callable[[], float]
        _screen: str
        _elevated: bool
        _clerk: str
        _naming: Naming | None
        _drawer_activity: int

        def _admins(self) -> list[Person]: ...
        def _emit(self, message: str = "") -> None: ...
        def _run_worker_task(
            self,
            work: Callable[[TillWorker], Any],
            on_done: Callable[[Any, BaseException | None], None],
            *,
            busy: bool = True,
            with_snapshot: bool = True,
        ) -> None: ...
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[str], tuple[Attempt, str]] | None = None,
            record_async: Callable[[str, Callable[[tuple[Attempt, str]], None], Callable[[str], None]], None]
            | None = None,
        ) -> None: ...

    def _start_invoicing(self, cash_step: int) -> None:
        self._invoices_state: InvoiceDeskState | None = None
        if self._worker is not None:
            return
        assert self.till is not None
        self._invoice_service = InvoiceService(self.till, cash_step)
        self._new_invoices()

    def _new_invoices(self) -> None:
        if self._worker is not None:
            self._invoices_state = None

            def done(state: InvoiceDeskState, error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                self._invoices_state = state
                self._emit()

            self._run_worker_task(lambda worker: worker.reset_invoice_desk(), done, with_snapshot=False)
            return
        self._invoices = InvoiceDesk(self._invoice_service)

    def _invoice_does(self, act: Callable[[InvoiceDesk], None], *, mutates: bool = False) -> None:
        """Run one action on the Invoices screen, which needs the admin passcode."""
        if self._saving or not self._elevated or self._screen != "invoices":
            return
        if self._worker is not None:

            def work(worker: TillWorker) -> InvoiceDeskState:
                assert worker.invoice_desk is not None
                act(worker.invoice_desk)
                return capture_invoice_state(worker.invoice_desk)

            def done(state: InvoiceDeskState, error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                self._invoices_state = state
                self._emit()

            self._run_worker_task(work, done, with_snapshot=mutates)
            return
        try:
            act(self._invoices)
        except (SaveFailed, ValueError) as error:
            self._emit(str(error))
            return
        self._emit()

    @Slot(bool)
    def invoicesShow(self, owed: bool) -> None:
        self._invoice_does(lambda desk: desk.show(owed))

    @Slot(int)
    def invoicesTurn(self, by: int) -> None:
        self._invoice_does(lambda desk: desk.turn(by))

    @Slot(int)
    def invoiceLook(self, number: int) -> None:
        self._invoice_does(lambda desk: desk.look_at(number))

    @Slot()
    def invoicePay(self) -> None:
        self._invoice_does(lambda desk: desk.start_paying())

    @Slot()
    def invoiceUndo(self) -> None:
        self._invoice_does(lambda desk: desk.start_undoing())

    @Slot()
    def invoiceCancel(self) -> None:
        self._invoice_does(lambda desk: desk.cancel())

    @Slot(str)
    def invoiceWay(self, way: str) -> None:
        self._invoice_does(lambda desk: desk.choose_way(way))

    @Slot(str)
    def invoiceReason(self, reason: str) -> None:
        self._invoice_does(lambda desk: desk.set_reason(reason))

    @Slot()
    def invoicePaymentNote(self) -> None:
        note = (
            self._invoices_state.note
            if self._worker is not None and self._invoices_state is not None
            else ("" if self._worker is not None else self._invoices.note)
        )
        self._invoice_note("Note, such as a cheque number", note, lambda desk, text: desk.set_note(text))

    @Slot()
    def invoiceTypeReason(self) -> None:
        self._invoice_note("Why is it undone?", "", lambda desk, text: desk.set_reason(text))

    def _invoice_note(self, title: str, text: str, done_fn: Callable[[InvoiceDesk, str], None]) -> None:
        from .controller import Naming

        if self._saving or not self._elevated or self._screen != "invoices":
            return
        if self._worker is not None:

            def take_async(name: str, finish: Callable[[str], None]) -> None:
                def work(worker: TillWorker) -> InvoiceDeskState:
                    assert worker.invoice_desk is not None
                    done_fn(worker.invoice_desk, name)
                    return capture_invoice_state(worker.invoice_desk)

                def on_done(state: InvoiceDeskState, error: BaseException | None) -> None:
                    if error is not None:
                        finish(str(error))
                        return
                    self._invoices_state = state
                    finish("")

                self._run_worker_task(work, on_done, with_snapshot=False)

            self._naming = Naming("invoices", text, title=title, done_async=take_async)
            self._emit()
            return

        def take(name: str) -> str:
            try:
                done_fn(self._invoices, name)
            except ValueError as error:
                return str(error)
            return ""

        self._naming = Naming("invoices", text, title=title, done=take)
        self._emit()

    @Slot()
    def invoiceConfirm(self) -> None:
        """Record what is on screen. The till checks the passcode again for each one."""
        if self._saving or not self._elevated or self._screen != "invoices":
            return
        if self._worker is not None:
            question = self._invoices_state.question if self._invoices_state is not None else ""
            if question:
                self._ask_admin("", question, record_async=self._record_invoice_async)
            return
        if question := self._invoices.question():
            self._ask_admin("", question, record=self._record_invoice)

    def _record_invoice(self, code: str) -> tuple[Attempt, str]:
        attempt, problem = self._invoices.confirm(self._clerk or self._admins()[0].name, code, self.now())
        if self._invoices.moved_cash:
            self._drawer_activity += 1
        return attempt, problem

    def _record_invoice_async(
        self,
        code: str,
        on_done: Callable[[tuple[Attempt, str]], None],
        on_error: Callable[[str], None],
    ) -> None:
        clerk = self._clerk or self._admins()[0].name
        now = self.now()

        def work(worker: TillWorker) -> tuple[Attempt, str, bool, InvoiceDeskState]:
            assert worker.invoice_desk is not None
            attempt, problem = worker.invoice_desk.confirm(clerk, code, now)
            return attempt, problem, worker.invoice_desk.moved_cash, capture_invoice_state(worker.invoice_desk)

        def done(result: tuple[Attempt, str, bool, InvoiceDeskState], error: BaseException | None) -> None:
            if error is not None:
                on_error(str(error))
                return
            attempt, problem, moved_cash, state = result
            self._invoices_state = state
            if moved_cash:
                self._drawer_activity += 1
            on_done((attempt, problem))

        self._run_worker_task(work, done, with_snapshot=True)

    @Slot()
    def invoiceDone(self) -> None:
        self._invoice_does(lambda desk: desk.finish())

    def _invoices_view(self) -> dict[str, Any]:
        if self._worker is not None:
            return dict(self._invoices_state.view) if self._invoices_state is not None else {}
        return self._invoices.view()
