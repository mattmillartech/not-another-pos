"""Past sales and refunds screen as a composed QObject sub-controller."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from .. import demo
from ..devices import Patience, ReceiptPrinter
from ..domain.corrections import blocked as correction_blocked
from ..domain.receipt import is_sample_receipt_barcode, parse_receipt_barcode
from ..domain.refunds import INVOICE
from ..services.refunds import RefundDesk
from .state import ShellHost

if TYPE_CHECKING:
    from ..data.store import SavedRefundReceipt
    from ..services.corrections import CorrectionDesk

REFUND_PRINTER_FAILED = "The refund receipt did not print. The refund is saved."


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class RefundController(QObject):
    """Composed QObject sub-controller behind RefundScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        corrections: Callable[[], CorrectionDesk],
        method_name: Callable[[str], str],
        printer: Callable[[], ReceiptPrinter | None],
        printer_gate: Callable[[], Patience],
        past_reprint: Callable[[], dict[str, Any]],
        past_reprint_view: Callable[[str, int | None], dict[str, Any]],
        clear_past_reprint: Callable[[], None],
        clear_receipt_preview: Callable[[], None],
        open_receipt_preview: Callable[[int, str], None],
        refund_receipt_for_saved: Callable[[SavedRefundReceipt], tuple[str, ...]],
        print_refund_receipt: Callable[..., None],
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        set_screen: Callable[[str], None],
        get_approver: Callable[[], str],
        get_message: Callable[[], str],
        note_drawer_activity: Callable[[], None],
        dispatch_drawer: Callable[..., None],
        emit_drawer_fallback: Callable[[str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._corrections = corrections
        self._method_name = method_name
        self._printer = printer
        self._printer_gate = printer_gate
        self._past_reprint = past_reprint
        self._past_reprint_view = past_reprint_view
        self._clear_past_reprint = clear_past_reprint
        self._clear_receipt_preview = clear_receipt_preview
        self._open_receipt_preview = open_receipt_preview
        self._refund_receipt_for_saved = refund_receipt_for_saved
        self._print_refund_receipt = print_refund_receipt
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._set_screen = set_screen
        self._get_approver = get_approver
        self._get_message = get_message
        self._note_drawer_activity = note_drawer_activity
        self._dispatch_drawer = dispatch_drawer
        self._emit_drawer_fallback = emit_drawer_fallback
        self.desk = self.new_desk()
        self.refund_return = ""  # "customers" when a receipt was opened from CustomersScreen
        self.refund_print: dict[str, Any] = {}

    def new_desk(self) -> RefundDesk:
        return RefundDesk(self._host.till, lambda: datetime.fromtimestamp(self._host.now()).date())

    def reset_desk(self) -> None:
        self.desk = self.new_desk()

    def clear_refund_print(self) -> None:
        if not self.refund_print.get("printing"):
            self.refund_print = {}

    def _correction_eligibility(self, number: int) -> tuple[bool, str]:
        """Whether any payment on `number` can be corrected, and a short inline reason when not."""
        book = self._corrections().book
        try:
            book.check(number)
        except ValueError as error:
            if book.history(number):
                return True, ""
            return False, "Sale has a refund" if "refund" in str(error).lower() else "Cannot be corrected"
        standing = book.standing(number)
        if not standing:
            return False, "Cannot be corrected"
        if any(not correction_blocked(p, self._method_name(p.method)) for p in standing):
            return True, ""
        if all(p.method == INVOICE for p in standing):
            return False, "Use Invoices screen"
        return False, "Cannot be corrected"

    def build_view(self) -> dict[str, Any]:
        view = self.desk.view()
        mode = view.get("mode")
        view["clerkRefunds"] = not self._host.elevated()
        if mode == "done":
            refund_id = self.desk.done_refund_id
            same = (
                refund_id is not None
                and self.refund_print.get("mode") == "done"
                and self.refund_print.get("refundId") == refund_id
            )
            view.update(
                {
                    "canReprint": self._printer() is not None and refund_id is not None,
                    "printing": bool(self.refund_print.get("printing") or self._past_reprint().get("printing")),
                    "printerAlert": str(self.refund_print.get("printerAlert", "")) if same else "",
                    "reprintStatus": str(self.refund_print.get("reprintStatus", "")) if same else "",
                }
            )
            return view
        number = self.desk.number if mode == "sale" else None
        reprint = self._past_reprint_view("refund", number)
        if mode == "sale":
            same_refund = (
                number is not None
                and self.refund_print.get("mode") == "sale"
                and self.refund_print.get("saleNumber") == number
            )
            reprint["printing"] = bool(reprint["printing"] or self.refund_print.get("printing"))
            if same_refund and (self.refund_print.get("printerAlert") or self.refund_print.get("reprintStatus")):
                reprint["printerAlert"] = str(self.refund_print.get("printerAlert", ""))
                reprint["reprintStatus"] = str(self.refund_print.get("reprintStatus", ""))
        view.update(reprint)
        has_tenders = number is not None and bool(self.desk.past and self.desk.past.tenders)
        can_correct, correct_reason = (
            self._correction_eligibility(number) if has_tenders and number is not None else (False, "")
        )
        view["showCorrect"] = has_tenders and self._host.elevated()  # corrections stay admin-only
        view["canCorrect"] = can_correct
        view["correctReason"] = correct_reason
        view["fromCustomers"] = self.refund_return == "customers"
        if number is not None and self._corrections().book.history(number):
            view["paid"] += " (corrected)"
        return view

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        if self._host.screen() != "refund" or not self._host.refund_allowed():
            return {}
        data = self.build_view()
        data["entry"] = self._get_entry()
        return data

    def open_sale_from_customers(self, number: int) -> None:
        self.desk = self.new_desk()
        self._set_entry("")
        self._clear_past_reprint()
        self.clear_refund_print()
        self._clear_receipt_preview()
        problem = self.desk.open(number)
        if problem:
            self._host.emit(problem)
            return
        self.refund_return = "customers"
        self._set_screen("refund")
        self._host.emit()

    def _desk_does(self, act: Callable[[], str | None]) -> None:
        """Run one action on the Sales screen, which needs the admin passcode."""
        if self._host.refund_allowed() and self._host.screen() == "refund":
            self._host.emit(act() or "")

    @Slot(str)
    def refundDatePreset(self, preset: str) -> None:
        self._desk_does(lambda: self.desk.set_date_preset(preset))

    @Slot()
    def refundSearch(self) -> None:
        if self._host.refund_allowed() and self._host.screen() == "refund" and self.desk.number is None:

            def take(query: str) -> str:
                self.desk.set_query(query)
                return ""

            self._host.open_naming(
                "refund_search",
                self.desk.query,
                title="Search sales",
                hint="Customer, clerk, payment method, product or amount",
                done=take,
            )

    @Slot()
    def refundResetFilters(self) -> None:
        self._desk_does(self.desk.reset_filters)

    @Slot(str, str)
    def refundSetDateRange(self, date_from: str, date_to: str) -> None:
        self._desk_does(lambda: self.desk.set_date_range(date_from, date_to))

    @Slot(str, str)
    def refundSetTimeRange(self, time_from: str, time_to: str) -> None:
        self._desk_does(lambda: self.desk.set_time_range(time_from, time_to))

    @Slot(str)
    def refundSetItemQuery(self, value: str) -> None:
        self._desk_does(lambda: self.desk.set_item_query(value))

    @Slot(str)
    def refundSetClerkFilter(self, clerk: str) -> None:
        self._desk_does(lambda: self.desk.set_clerk_filter(clerk))

    @Slot(str)
    def refundSetCustomerFilter(self, customer: str) -> None:
        self._desk_does(lambda: self.desk.set_customer_filter(customer))

    @Slot(str)
    def refundSetPaymentMethod(self, method: str) -> None:
        self._desk_does(lambda: self.desk.set_payment_method(method))

    @Slot(str, str)
    def refundSetAmountRange(self, min_text: str, max_text: str) -> None:
        self._desk_does(lambda: self.desk.set_amount_range(min_text, max_text))

    @Slot(str)
    def refundSetAmountExact(self, value: str) -> None:
        self._desk_does(lambda: self.desk.set_amount_exact(value))

    @Slot(str)
    def refundClearFilter(self, field: str) -> None:
        self._desk_does(lambda: self.desk.clear_filter(field))

    @Slot(str)
    def refundEditFilter(self, field: str) -> None:
        if not (self._host.refund_allowed() and self._host.screen() == "refund" and self.desk.number is None):
            return
        min_text = f"{self.desk.amount_min / 100:.2f}" if self.desk.amount_min is not None else ""
        max_text = f"{self.desk.amount_max / 100:.2f}" if self.desk.amount_max is not None else ""
        exact_text = (
            min_text if self.desk.amount_min is not None and self.desk.amount_min == self.desk.amount_max else ""
        )
        specs: dict[str, tuple[str, str, str, Callable[[str], str]]] = {
            "date_from": (
                self.desk.date_from,
                "Start date",
                "Local date in YYYY-MM-DD (for example, 2026-06-15). Leave blank to clear.",
                self.desk.set_date_from,
            ),
            "date_to": (
                self.desk.date_to,
                "End date",
                "Local date in YYYY-MM-DD (for example, 2026-06-15). Leave blank to clear.",
                self.desk.set_date_to,
            ),
            "time_from": (
                self.desk.time_from,
                "Start time",
                "Local 24-hour time in HH:MM (for example, 09:00). Leave blank to clear.",
                self.desk.set_time_from,
            ),
            "time_to": (
                self.desk.time_to,
                "End time",
                "Local 24-hour time in HH:MM (for example, 17:30). Leave blank to clear.",
                self.desk.set_time_to,
            ),
            "item": (
                self.desk.item_query,
                "Filter by product or code",
                "Historical sold item name, product key, code, or barcode. Leave blank to clear.",
                self.desk.set_item_query,
            ),
            "customer": (
                self.desk.customer_filter,
                "Filter by customer",
                "Customer name, phone, or email. Leave blank to clear.",
                self.desk.set_customer_filter,
            ),
            "amount_min": (
                min_text,
                "Minimum sale total",
                "Minimum amount in dollars (for example, 10.00). Leave blank to clear.",
                self.desk.set_amount_min,
            ),
            "amount_max": (
                max_text,
                "Maximum sale total",
                "Maximum amount in dollars (for example, 25.00). Leave blank to clear.",
                self.desk.set_amount_max,
            ),
            "amount_exact": (
                exact_text,
                "Exact sale total",
                "Exact amount in dollars (for example, 12.50). Leave blank to clear.",
                self.desk.set_amount_exact,
            ),
        }
        spec = specs.get(field)
        if spec is None:
            return
        initial, title, hint, handler = spec
        self._host.open_naming(
            f"refund_filter_{field}",
            initial,
            title=title,
            hint=hint,
            done=handler,
        )

    @Slot(int)
    def refundTurn(self, by: int) -> None:
        self._desk_does(lambda: self.desk.turn(by))

    @Slot(int)
    def refundOpen(self, number: int) -> None:
        self._set_entry("")
        self._clear_past_reprint()
        self.clear_refund_print()
        self._clear_receipt_preview()
        self._desk_does(lambda: self.desk.open(number))

    @Slot()
    def refundViewReceipt(self) -> None:
        if (
            self._host.refund_allowed()
            and self._host.screen() == "refund"
            and self.desk.number is not None
            and not self.desk.reviewing
            and self.desk.done is None
        ):
            self._open_receipt_preview(self.desk.number, "refund")

    @Slot(int)
    def refundReprintSlip(self, refund_id: int = 0) -> None:
        """Rebuild and reprint a saved refund receipt off-thread. Never opens the drawer or alters records."""
        printer = self._printer()
        if (
            not self._host.refund_allowed()
            or self._host.screen() != "refund"
            or printer is None
            or self.refund_print.get("printing")
            or self._past_reprint().get("printing")
        ):
            return
        if self.desk.done is not None:
            mode = "done"
            target_id = refund_id if refund_id > 0 else (self.desk.done_refund_id or 0)
            sale_number = self.desk.number
        elif self.desk.number is not None and not self.desk.reviewing:
            mode = "sale"
            sale_number = self.desk.number
            sale_refunds = self._host.till.sale_refund_ids(sale_number)
            if not sale_refunds:
                return
            target_id = refund_id if refund_id > 0 else sale_refunds[0]
            if target_id not in sale_refunds:
                return
        else:
            return
        if target_id <= 0 or sale_number is None:
            return
        try:
            saved_refund = self._host.till.refund_receipt(target_id)
        except KeyError:
            self._host.emit(f"There is no refund {target_id}.")
            return
        receipt = self._refund_receipt_for_saved(saved_refund)
        self._clear_past_reprint()
        token = object()
        self.refund_print = {
            "token": token,
            "mode": mode,
            "saleNumber": sale_number,
            "refundId": target_id,
            "printing": True,
            "printerAlert": "",
            "reprintStatus": "",
        }
        gate = self._printer_gate()
        self._host.emit()
        self._print_refund_receipt(
            printer,
            gate,
            receipt,
            target_id,
            sale_number,
            mode=mode,
            reprint=True,
            token=token,
            currency=saved_refund.currency_code or None,
        )

    @Slot()
    def refundOpenTyped(self) -> None:
        entry = self._get_entry()
        if entry.isdigit():
            self.refundOpen(int(entry))
        else:
            self._desk_does(lambda: "Type a whole receipt number.")

    @Slot()
    def refundBack(self) -> None:
        self._set_entry("")
        self._clear_past_reprint()
        self.clear_refund_print()
        self._clear_receipt_preview()
        if (
            self._host.refund_allowed()
            and self._host.screen() == "refund"
            and self.refund_return == "customers"
            and self.desk.number is not None
            and not self.desk.reviewing
            and self.desk.done is None
        ):
            self.refund_return = ""
            self.desk = self.new_desk()
            self._set_screen("customers")
            self._host.emit()
            return
        self._desk_does(self.desk.leave_sale)

    @Slot(int, int)
    def refundStep(self, row: int, by: int) -> None:
        self._desk_does(lambda: self.desk.step(row, by))

    @Slot(int)
    def refundLineAll(self, row: int) -> None:
        self._desk_does(lambda: self.desk.all(row))

    @Slot(bool)
    def refundAll(self, everything: bool) -> None:
        self._desk_does(lambda: self.desk.everything(everything))

    @Slot(int)
    def refundType(self, row: int) -> None:
        self._set_entry("")
        self._desk_does(lambda: self.desk.type_for(row))

    @Slot()
    def refundTyped(self) -> None:
        def act() -> str:
            problem = self.desk.typed(self._get_entry())
            if not problem:
                self._set_entry("")
            return problem

        self._desk_does(act)

    @Slot()
    def refundTypeCancel(self) -> None:
        self._set_entry("")
        self._desk_does(lambda: self.desk.type_for(-1))

    @Slot(int)
    def refundRestock(self, row: int) -> None:
        self._desk_does(lambda: self.desk.toggle_restock(row))

    @Slot()
    def refundCashInstead(self) -> None:
        self._desk_does(self.desk.toggle_cash)

    @Slot()
    def refundStoreCredit(self) -> None:
        self._desk_does(self.desk.toggle_store_credit)

    @Slot()
    def refundStoreCreditNewCode(self) -> None:
        self._desk_does(self.desk.new_store_credit_code)

    @Slot()
    def refundStoreCreditEnterCode(self) -> None:
        if not self._host.refund_allowed() or self._host.screen() != "refund":
            return

        def take(text: str) -> str:
            return self.desk.set_store_credit_code(text)

        self._host.open_naming(
            "refund_sc_code",
            self.desk.store_credit_code,
            title="Store credit card code",
            hint="Enter an existing gift card code to reload, or a new code.",
            done=take,
        )

    @Slot(int)
    def refundChoose(self, index: int) -> None:
        self._desk_does(lambda: self.desk.choose(index))

    @Slot(str)
    def refundReason(self, reason: str) -> None:
        self._desk_does(lambda: self.desk.set_reason(reason))

    @Slot()
    def refundReview(self) -> None:
        self._desk_does(self.desk.review)

    @Slot()
    def refundConfirm(self) -> None:
        pulses: list[Callable[[], str]] = []
        just_saved: list[tuple[int, int]] = []

        def act() -> str:
            saved = self.desk.done
            with self._host.till.defer_drawer(pulses.append):
                problem = self.desk.confirm(self._host.clerk() or self._get_approver() or demo.ADMIN)
            if saved is None and self.desk.done is not None:
                if self.desk.done.cash:
                    self._note_drawer_activity()
                if self.desk.done_refund_id is not None and self.desk.number is not None:
                    just_saved.append((self.desk.done_refund_id, self.desk.number))
            return problem

        self._desk_does(act)
        start_print: Callable[[], None] | None = None
        printer = self._printer()
        if just_saved and printer is not None:
            refund_id, sale_number = just_saved[0]
            gate = self._printer_gate()
            token = object()
            self.refund_print = {
                "token": token,
                "mode": "done",
                "saleNumber": sale_number,
                "refundId": refund_id,
                "printing": True,
                "printerAlert": "",
                "reprintStatus": "",
            }
            self._host.emit(self._get_message())

            def _start() -> None:
                try:
                    saved_refund = self._host.till.refund_receipt(refund_id)
                    receipt = self._refund_receipt_for_saved(saved_refund)
                except Exception:
                    logging.getLogger(__name__).exception("the refund receipt could not be made")
                    self.refund_print = {**self.refund_print, "printing": False}
                    self.refund_print["printerAlert"] = REFUND_PRINTER_FAILED
                    self._host.emit(self._get_message())
                    return
                self._print_refund_receipt(
                    printer,
                    gate,
                    receipt,
                    refund_id,
                    sale_number,
                    mode="done",
                    reprint=False,
                    token=token,
                    currency=saved_refund.currency_code or None,
                )

            start_print = _start
        self._dispatch_drawer(pulses, self._emit_drawer_fallback, then=start_print)

    def handle_scan(self, code: str) -> None:
        if is_sample_receipt_barcode(code):
            self._host.emit("That is a sample test receipt barcode, not a real sale.")
            return
        sale_number = parse_receipt_barcode(code)
        if sale_number is None:
            self._host.emit("Scan a receipt barcode (for example R-104) or type the receipt number.")
            return
        self.refundOpen(sale_number)
