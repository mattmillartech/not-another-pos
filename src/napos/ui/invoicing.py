"""The Invoices screen: what its buttons do, mixed into the controller. The rules are in services/invoices.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..services.access import Attempt
from ..services.invoices import InvoiceDesk, InvoiceService
from ..services.till import Till


class Invoicing:
    """The part of the controller behind InvoiceScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        now: Callable[[], float]
        _screen: str
        _elevated: bool
        _clerk: str
        _drawer_activity: int
        _message: str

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
        def _emit_drawer_fallback(self, problem: str) -> None: ...
        def _dispatch_drawer(
            self,
            pulses: list[Callable[[], str]],
            on_problem: Callable[[str], None],
            *,
            then: Callable[[], None] | None = None,
        ) -> None: ...
        def _clear_past_reprint(self) -> None: ...
        def _clear_receipt_preview(self) -> None: ...
        def _open_receipt_preview(self, number: int, screen: str) -> None: ...
        def _past_reprint_view(self, screen: str, number: int | None) -> dict[str, Any]: ...
        def _reprint_past(self, number: int, screen: str) -> None: ...
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
        ) -> None: ...

    def _start_invoicing(self, cash_step: int) -> None:
        self._invoice_service = InvoiceService(self.till, cash_step)
        self._new_invoices()

    def _new_invoices(self) -> None:
        self._invoices = InvoiceDesk(self._invoice_service, lambda: datetime.fromtimestamp(self.now()).date())

    def _invoice_does(self, act: Callable[[], None]) -> None:
        """Run one action on the Invoices screen, which needs the admin passcode."""
        self._run_action("invoices", act, save_prefix="")

    @Slot(str)
    def invoicesTab(self, tab: str) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(lambda: self._invoices.show(tab))

    def invoicesShow(self, owed: bool) -> None:
        self.invoicesTab("unpaid" if owed else "paid")

    @Slot(str)
    def invoicesDatePreset(self, preset: str) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(lambda: self._invoices.set_date_preset(preset))

    @Slot()
    def invoicesSearch(self) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_note("Search invoices", self._invoices.query, self._invoices.set_query)

    @Slot()
    def invoicesResetFilters(self) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(self._invoices.reset_filters)

    @Slot(int)
    def invoicesTurn(self, by: int) -> None:
        self._invoice_does(lambda: self._invoices.turn(by))

    @Slot(int)
    def invoiceLook(self, number: int) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(lambda: self._invoices.look_at(number))

    @Slot()
    def invoiceViewReceipt(self) -> None:
        if self._elevated and self._screen == "invoices" and self._invoices.mode == "list" and self._invoices.one:
            self._open_receipt_preview(self._invoices.one.number, "invoices")

    @Slot()
    def invoiceReprint(self) -> None:
        if self._elevated and self._screen == "invoices" and self._invoices.mode == "list" and self._invoices.one:
            self._reprint_past(self._invoices.one.number, "invoices")

    @Slot()
    def invoicePay(self) -> None:
        self._clear_receipt_preview()
        self._invoice_does(self._invoices.start_paying)

    @Slot()
    def invoiceUndo(self) -> None:
        self._clear_receipt_preview()
        self._invoice_does(self._invoices.start_undoing)

    @Slot(int)
    def invoiceUndoPayment(self, payment_id: int) -> None:
        self._clear_receipt_preview()
        self._invoice_does(lambda: self._invoices.start_undoing(payment_id))

    @Slot(str)
    def invoiceAmountPreset(self, preset: str) -> None:
        self._invoice_does(lambda: self._invoices.choose_amount_preset(preset))

    @Slot(str)
    def invoiceAmountKey(self, pressed: str) -> None:
        self._invoice_does(lambda: self._invoices.type_amount_key(pressed))

    @Slot()
    def invoiceCancel(self) -> None:
        self._invoice_does(self._invoices.cancel)

    @Slot(str)
    def invoiceWay(self, way: str) -> None:
        self._invoice_does(lambda: self._invoices.choose_way(way))

    @Slot(str)
    def invoiceReason(self, reason: str) -> None:
        self._invoice_does(lambda: self._invoices.set_reason(reason))

    @Slot()
    def invoicePaymentNote(self) -> None:
        self._invoice_note("Note, such as a cheque number", self._invoices.note, self._invoices.set_note)

    @Slot()
    def invoiceTypeReason(self) -> None:
        self._invoice_note("Why is it undone?", "", self._invoices.set_reason)

    def _invoice_note(self, title: str, text: str, done: Callable[[str], None]) -> None:
        def take(name: str) -> str:
            try:
                done(name)
            except ValueError as error:
                return str(error)
            return ""

        if self._elevated and self._screen == "invoices":
            self._open_naming("invoices", text, title=title, done=take)

    @Slot()
    def invoiceConfirm(self) -> None:
        """Record what is on screen. The till checks the passcode again for each one."""
        if self._elevated and self._screen == "invoices" and (question := self._invoices.question()):
            self._ask_admin("", question, record=self._record_invoice)

    def _record_invoice(self, verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
        pulses: list[Callable[[], str]] = []
        with self.till.defer_drawer(pulses.append):
            attempt, problem = self._invoices.confirm(
                self._clerk or self.till.admins()[0].name, "", self.now(), verified=verified
            )
        if self._invoices.moved_cash:
            self._drawer_activity += 1
        done = self._invoices.done

        def on_invoice_drawer_problem(drawer_problem: str) -> None:
            if self._screen == "invoices" and self._invoices.mode == "done" and self._invoices.done is done:
                self._invoices.done["drawer"] = drawer_problem
                self._emit(self._message)
            else:
                self._emit_drawer_fallback(drawer_problem)

        self._dispatch_drawer(pulses, on_invoice_drawer_problem)
        return attempt, problem

    @Slot()
    def invoiceDone(self) -> None:
        self._invoice_does(self._invoices.finish)

    def _invoices_view(self) -> dict[str, Any]:
        view = self._invoices.view()
        number = self._invoices.one.number if self._invoices.one and self._invoices.mode == "list" else None
        view.update(self._past_reprint_view("invoices", number))
        return view
