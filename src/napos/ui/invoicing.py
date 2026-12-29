"""The Invoices screen as a composed QObject sub-controller. The rules are in services/invoices.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..services.access import Attempt
from ..services.invoices import InvoiceDesk, InvoiceService
from .state import ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class InvoiceController(QObject):
    """Composed QObject behind InvoiceScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        cash_step: int,
        clear_past_reprint: Callable[[], None],
        clear_receipt_preview: Callable[[], None],
        open_receipt_preview: Callable[[int, str], None],
        reprint_past: Callable[[int, str], None],
        past_reprint_view: Callable[[str, int | None], dict[str, Any]],
        note_drawer_activity: Callable[[], None],
        dispatch_drawer: Callable[[list[Callable[[], str]], Callable[[str], None]], None],
        emit_drawer_fallback: Callable[[str], None],
        current_message: Callable[[], str],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._clear_past_reprint = clear_past_reprint
        self._clear_receipt_preview = clear_receipt_preview
        self._open_receipt_preview = open_receipt_preview
        self._reprint_past = reprint_past
        self._past_reprint_view = past_reprint_view
        self._note_drawer_activity = note_drawer_activity
        self._dispatch_drawer = dispatch_drawer
        self._emit_drawer_fallback = emit_drawer_fallback
        self._current_message = current_message
        self.start(cash_step)

    def start(self, cash_step: int) -> None:
        self.service = InvoiceService(self._host.till, cash_step)
        self.reset()

    def reset(self) -> None:
        self.desk = InvoiceDesk(self.service, lambda: datetime.fromtimestamp(self._host.now()).date())

    def _invoice_does(self, act: Callable[[], None]) -> None:
        """Run one action on the Invoices screen, which needs the admin passcode."""
        self._host.run_action("invoices", act, save_prefix="")

    @Slot(str)
    def invoicesTab(self, tab: str) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(lambda: self.desk.show(tab))

    def invoicesShow(self, owed: bool) -> None:
        self.invoicesTab("unpaid" if owed else "paid")

    @Slot(str)
    def invoicesDatePreset(self, preset: str) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(lambda: self.desk.set_date_preset(preset))

    @Slot()
    def invoicesSearch(self) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_note("Search invoices", self.desk.query, self.desk.set_query)

    @Slot()
    def invoicesResetFilters(self) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(self.desk.reset_filters)

    @Slot(int)
    def invoicesTurn(self, by: int) -> None:
        self._invoice_does(lambda: self.desk.turn(by))

    @Slot(int)
    def invoiceLook(self, number: int) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(lambda: self.desk.look_at(number))

    @Slot()
    def invoiceViewReceipt(self) -> None:
        if (
            self._host.elevated()
            and self._host.screen() == "invoices"
            and self.desk.mode in ("list", "done")
            and self.desk.one
        ):
            self._open_receipt_preview(self.desk.one.number, "invoices")

    @Slot()
    def invoiceReprint(self) -> None:
        if (
            self._host.elevated()
            and self._host.screen() == "invoices"
            and self.desk.mode in ("list", "done")
            and self.desk.one
        ):
            self._reprint_past(self.desk.one.number, "invoices")

    @Slot()
    def invoicePay(self) -> None:
        self._clear_receipt_preview()
        self._invoice_does(self.desk.start_paying)

    @Slot()
    def invoiceUndo(self) -> None:
        self._clear_receipt_preview()
        self._invoice_does(self.desk.start_undoing)

    @Slot(int)
    def invoiceUndoPayment(self, payment_id: int) -> None:
        self._clear_receipt_preview()
        self._invoice_does(lambda: self.desk.start_undoing(payment_id))

    @Slot(str)
    def invoiceAmountPreset(self, preset: str) -> None:
        self._invoice_does(lambda: self.desk.choose_amount_preset(preset))

    @Slot(str)
    def invoiceAmountKey(self, pressed: str) -> None:
        self._invoice_does(lambda: self.desk.type_amount_key(pressed))

    @Slot()
    def invoiceCancel(self) -> None:
        self._invoice_does(self.desk.cancel)

    @Slot(str)
    def invoiceWay(self, way: str) -> None:
        self._invoice_does(lambda: self.desk.choose_way(way))

    @Slot(str)
    def invoiceReason(self, reason: str) -> None:
        self._invoice_does(lambda: self.desk.set_reason(reason))

    @Slot()
    def invoicePaymentNote(self) -> None:
        self._invoice_note("Note, such as a cheque number", self.desk.note, self.desk.set_note)

    @Slot()
    def invoiceTypeReason(self) -> None:
        self._invoice_note("Why is it undone?", "", self.desk.set_reason)

    def _invoice_note(self, title: str, text: str, done: Callable[[str], None]) -> None:
        def take(name: str) -> str:
            try:
                done(name)
            except ValueError as error:
                return str(error)
            return ""

        if self._host.elevated() and self._host.screen() == "invoices":
            self._host.open_naming("invoices", text, title=title, done=take)

    @Slot()
    def invoiceConfirm(self) -> None:
        """Record what is on screen. The till checks the passcode again for each one."""
        if self._host.elevated() and self._host.screen() == "invoices" and (question := self.desk.question()):
            self._host.ask_admin("", question, record=self._record_invoice)

    def _record_invoice(self, verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
        pulses: list[Callable[[], str]] = []
        with self._host.till.defer_drawer(pulses.append):
            attempt, problem = self.desk.confirm(
                self._host.clerk() or self._host.till.admins()[0].name, "", self._host.now(), verified=verified
            )
        if self.desk.moved_cash:
            self._note_drawer_activity()
        done = self.desk.done

        def on_invoice_drawer_problem(drawer_problem: str) -> None:
            if self._host.screen() == "invoices" and self.desk.mode == "done" and self.desk.done is done:
                self.desk.done["drawer"] = drawer_problem
                self._host.emit(self._current_message())
            else:
                self._emit_drawer_fallback(drawer_problem)

        self._dispatch_drawer(pulses, on_invoice_drawer_problem)
        return attempt, problem

    @Slot()
    def invoiceDone(self) -> None:
        self._clear_past_reprint()
        self._clear_receipt_preview()
        self._invoice_does(self.desk.finish)

    def build_view(self) -> dict[str, Any]:
        view = self.desk.view()
        number = self.desk.one.number if self.desk.one and self.desk.mode in ("list", "done") else None
        view.update(self._past_reprint_view("invoices", number))
        return view

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "invoices" and self._host.elevated() else {}
