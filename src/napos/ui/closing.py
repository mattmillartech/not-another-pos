"""Cash drawer actions and day-close / Z-report screens as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from .. import demo
from ..data.reports import local as local_time
from ..data.store import MAX_DRAWER_CASH
from ..devices import Patience, ReceiptPrinter
from ..domain.money import money
from ..domain.reports import Corrected
from ..domain.stored_value import StoredValueSummary
from ..services.access import Attempt
from ..services.day_close import (
    DayCloseService,
    DaySummary,
    corrections_listed,
    corrections_text,
    denomination_label,
    denomination_lines,
    denomination_total,
    denominations_for,
    format_x_report,
    format_z_report,
)
from ..services.till import SaveFailed
from .state import Good, ShellHost

if TYPE_CHECKING:
    from ..services.reports import ReportDesk

CLOSE_METHOD_ROWS = 4  # payment methods on one page of CloseScreen
MOST_OF_A_DENOMINATION = 9999  # notes or coins of one kind in a drawer count
CLOSE_DONE_METHOD_ROWS = 5  # payment methods on one page of CloseDoneScreen

DRAWER_TITLES = {
    "no_sale": "No-Sale",
    "cash_drop": "Cash Drop",
    "float_top_up": "Float Top-Up",
}
DRAWER_REASONS = {
    "no_sale": ["Make change", "Check drawer", "Mistake"],
    "cash_drop": ["Safe drop", "Bank deposit", "Excess cash"],
    "float_top_up": ["Add change", "Mid-shift float", "Manager top-up"],
}


@dataclass
class DrawerAction:
    """A no-sale, cash drop or float top-up being entered. It holds no approval: the till checks that."""

    kind: str  # "no_sale", "cash_drop", or "float_top_up"
    reason: str = ""
    message: str = ""
    asking: str = ""  # a question to answer before going on
    done: str = ""  # what was recorded, shown until the clerk taps Done
    request: str = field(default_factory=lambda: uuid4().hex)  # so a retry cannot record it twice


def _over_short(cents: int, currency: str | None = None) -> str:
    """How far a count is from the cash expected, in words: a minus sign is easily missed."""
    return money(abs(cents), currency) + (" over" if cents > 0 else " short" if cents < 0 else "")


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class CloseController(QObject):
    """Composed QObject sub-controller behind CloseScreen, CloseDoneScreen, and DrawerScreen."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        day: Callable[[], DaySummary],
        unfinished: Callable[[], bool],
        method_name: Callable[[str], str],
        reports: Callable[[], ReportDesk],
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        typed_cents: Callable[[], int | None],
        get_drawer_activity: Callable[[], int],
        note_drawer_activity: Callable[[], None],
        can_open_drawer: Callable[[], bool],
        sale_pending: Callable[[], bool],
        prepare_drawer_open: Callable[[], None],
        get_approver: Callable[[], str],
        get_message: Callable[[], str],
        save: Callable[[Callable[[], Any]], bool],
        printer: Callable[[], ReceiptPrinter | None],
        printer_gate: Callable[[], Patience],
        dispatch_print: Callable[..., None],
        has_hardware: Callable[[], bool],
        is_simulated: Callable[[], bool],
        dispatch_drawer: Callable[..., None],
        emit_drawer_fallback: Callable[[str], None],
        set_screen: Callable[[str], None],
        go: Callable[[str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._day = day
        self._unfinished = unfinished
        self._method_name = method_name
        self._reports = reports
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._typed_cents = typed_cents
        self._get_drawer_activity = get_drawer_activity
        self._note_drawer_activity = note_drawer_activity
        self._can_open_drawer = can_open_drawer
        self._sale_pending = sale_pending
        self._prepare_drawer_open = prepare_drawer_open
        self._get_approver = get_approver
        self._get_message = get_message
        self._save = save
        self._printer = printer
        self._printer_gate = printer_gate
        self._dispatch_print = dispatch_print
        self._has_hardware = has_hardware
        self._is_simulated = is_simulated
        self._dispatch_drawer = dispatch_drawer
        self._emit_drawer_fallback = emit_drawer_fallback
        self._set_screen = set_screen
        self._go = go

        self.drawer_action: DrawerAction | None = None
        self.day_close = DayCloseService(host.till)
        saved_denoms = self.day_close.denominations
        self.close_mode = "denominations" if saved_denoms is not None else "lump_sum"
        self.close_denominations: dict[int, int] = {
            denom: (saved_denoms.get(denom, 0) if saved_denoms is not None else 0) for denom in denominations_for()
        }
        self.close_saved_counts = dict(self.close_denominations)
        self.close_typing = 0
        self.close_typing_fresh = False
        self.close_typing_prior: int | None = None
        self.close_confirm_clear = False
        self.close_method_page = 0
        self.confirming_close = False
        self.x_report_printing = False
        self.close_done: dict[str, Any] = {}
        self.last_z_report: tuple[str, ...] = ()
        self.last_z_report_currency: str = ""
        self.close_done_method_page = 0
        self.close_done_from_history = False

    def build_drawer_view(self) -> dict[str, Any]:
        action = self.drawer_action
        if action is None:
            return {}
        needs_amount = action.kind != "no_sale"
        cents = self._typed_cents() or 0
        hint = ""
        if needs_amount and cents <= 0:
            hint = "Type an amount above zero."
        elif needs_amount and cents > MAX_DRAWER_CASH:
            hint = f"The most for one is {money(MAX_DRAWER_CASH)}."
        elif not action.reason:
            hint = "Pick or type a reason."
        verb = {"no_sale": "Record no-sale", "cash_drop": "Record drop", "float_top_up": "Record top-up"}[action.kind]
        return {
            "kind": action.kind,
            "title": DRAWER_TITLES[action.kind],
            "needsAmount": needs_amount,
            "reason": action.reason,
            "reasons": DRAWER_REASONS[action.kind],
            "canConfirm": not hint,
            "confirmText": f"{verb} {money(cents)}" if needs_amount and cents and not hint else verb,
            "hint": hint,
            "message": action.message,
            "asking": action.asking,
            "done": action.done,
            "admin": self._host.elevated(),
        }

    def _corrections_view(
        self,
        corrections: Sequence[tuple[str, int]],
        drawer_cash: int,
        entries: Sequence[Corrected] = (),
        *,
        currency: str | None = None,
    ) -> dict[str, Any]:
        note, ways = corrections_listed(corrections, drawer_cash, self._method_name, currency=currency)
        items = [
            {
                "sale": f"Sale {each.sale}",
                "when": f"{each.at:%b} {each.at.day}, {each.at:%H:%M}",
                "change": (
                    f"{self._method_name(each.old_method)} {money(each.old_amount, currency)}"
                    f" to {self._method_name(each.new_method)} {money(each.new_amount, currency)}"
                ),
                "reason": each.reason,
                "by": f"By {each.clerk}, allowed by {each.authorised_by}",
            }
            for each in reversed(entries)
        ]
        return {
            "corrections": corrections_text(corrections, drawer_cash, self._method_name, currency=currency),
            "correctionNote": note,
            "correctionWays": [{"way": way, "amount": amount} for way, amount in ways],
            "correctionEntries": items,
        }

    def build_close_view(self) -> dict[str, Any]:
        day, close = self._day(), self.day_close
        counted = close.counted
        activity = self._get_drawer_activity()
        stale = close.is_stale(activity)
        blocked = self._close_blocked()
        refunds = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*dict(day.sales_by_method), *refunds])
        by_method = [
            {
                "method": self._method_name(method),
                "sales": money(dict(day.sales_by_method).get(method, 0)),
                "refunds": money(refunds.get(method, 0)),
            }
            for method in methods
        ]
        method_pages = max((len(by_method) - 1) // CLOSE_METHOD_ROWS + 1, 1)
        method_page = min(self.close_method_page, method_pages - 1)
        paged_methods = by_method[method_page * CLOSE_METHOD_ROWS : (method_page + 1) * CLOSE_METHOD_ROWS]
        diff = 0 if counted is None or stale else counted - day.expected
        since = day.totals.since and datetime.fromisoformat(day.totals.since).astimezone()
        denom_total = denomination_total(self.close_denominations)
        denom_diff = denom_total - day.expected
        denom_status = (
            "Matches expected"
            if denom_diff == 0
            else f"Over by {money(denom_diff)}"
            if denom_diff > 0
            else f"Short by {money(abs(denom_diff))}"
        )
        denom_rows = [
            {
                "cents": denom,
                "label": denomination_label(denom),
                "count": self.close_denominations.get(denom, 0),
                "subtotal": money(denom * self.close_denominations.get(denom, 0)),
            }
            for denom in denominations_for()
        ]
        reports = self._reports()
        return {
            "since": f"Since the last close, {since:%b} {since.day}, {since:%H:%M}" if since else "Not closed before",
            "float": money(day.opening_float),
            "sales": money(day.cash_sales),
            "topUps": money(day.totals.top_ups),
            "refunds": money(day.totals.cash_refunds),
            "payouts": money(day.payouts),
            "drops": money(day.totals.drops),
            "invoiceCash": money(day.totals.invoice_cash) if day.totals.invoice_cash else "",
            "invoicesPaid": ", ".join(f"{way} {money(paid)}" for way, paid in day.totals.invoices_by_way),
            "cashCorrections": money(day.totals.drawer_corrections) if day.totals.drawer_corrections else "",
            **self._corrections_view(
                day.totals.corrections,
                day.totals.drawer_corrections,
                reports.book.corrections(reports.book.between_closes(0)),
            ),
            "expected": money(day.expected),
            "byMethod": by_method,
            "pagedMethods": paged_methods,
            "methodPage": method_page,
            "methodPages": method_pages,
            "totalSales": money(day.total_sales),
            "totalRefunds": money(day.total_refunds),
            "drawerEvents": day.totals.events,
            "counted": "" if counted is None else money(counted),
            "countedLabel": "Previous count" if stale else "Counted",
            "difference": "" if counted is None or stale else _over_short(diff),
            "hasVariance": diff != 0,
            "stale": stale,
            "mode": self.close_mode,
            "denominations": denom_rows,
            "denominationTotal": money(denom_total),
            "denominationStatus": denom_status,
            "denominationDiff": denom_diff,
            "typing": self.close_typing,
            "typingLabel": denomination_label(self.close_typing) if self.close_typing else "",
            "typingCount": self.close_denominations.get(self.close_typing, 0),
            "confirmClear": self.close_confirm_clear,
            "hasDenominations": denom_total > 0,
            "unsaved": self._close_unsaved(),
            "canSave": True if self.close_mode == "denominations" else self._typed_cents() is not None,
            "canFinish": not blocked,
            "finishReason": blocked,
            "confirming": self.confirming_close and not blocked,
            "canPrint": self._printer() is not None,
            "printingXReport": self.x_report_printing,
            "parkedCount": len(self._host.till.parked),
            "storedValue": (
                f"Gift cards & store credit  \u00b7  Liability {money(day.totals.stored_value.outstanding)}"
                if day.totals.stored_value.any_activity
                else ""
            ),
        }

    def build_close_done_view(self) -> dict[str, Any]:
        if not self.close_done:
            return {}
        by_method = self.close_done.get("byMethod", [])
        pages = max((len(by_method) - 1) // CLOSE_DONE_METHOD_ROWS + 1, 1)
        page = min(self.close_done_method_page, pages - 1)
        return {
            **self.close_done,
            "pagedMethods": by_method[page * CLOSE_DONE_METHOD_ROWS : (page + 1) * CLOSE_DONE_METHOD_ROWS],
            "methodPage": page,
            "methodPages": pages,
        }

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        if self._host.screen() != "close" or not self._host.elevated():
            return {}
        data = self.build_close_view()
        data["entry"] = self._get_entry()
        return data

    @Property(dict, notify=changed)
    def doneView(self) -> dict[str, Any]:
        return self.build_close_done_view() if self._host.screen() == "close_done" and self._host.elevated() else {}

    @Property(dict, notify=changed)
    def drawerView(self) -> dict[str, Any]:
        data = self.build_drawer_view()
        if data:
            data["entry"] = self._get_entry()
        return data

    # ----- cash drawer actions -----

    @Slot()
    def toggleDrawerPasscode(self) -> None:
        """The till asks for the admin passcode again, so an open settings screen is not enough."""
        if self._host.elevated():
            self._host.ask_admin("drawer_passcode")

    @Slot(str)
    def openDrawer(self, kind: str) -> None:
        screen = self._host.screen()
        if kind not in DRAWER_TITLES or screen not in ("sell", "close") or not self._can_open_drawer():
            return
        if screen == "close" and not self._host.elevated():
            return
        if self._sale_pending():
            self._host.emit("Settle the card payment first.")
            return
        self._prepare_drawer_open()
        self.confirming_close = False
        self.reset_close_typing()
        self.drawer_action = DrawerAction(kind)
        self._host.emit()

    @Slot(str)
    def drawerKind(self, kind: str) -> None:
        """Start again as another kind. Nothing typed for the first one carries over."""
        action = self.drawer_action
        if action and not action.done and kind in DRAWER_TITLES and kind != action.kind:
            self.drawer_action = DrawerAction(kind)
            self._set_entry("")
            self._host.emit()

    @Slot(str)
    def drawerReason(self, reason: str) -> None:
        action = self.drawer_action
        if action and not action.done:
            action.reason, action.message = " ".join(reason.split()), ""
            self._host.emit()

    @Slot()
    def drawerTypeReason(self) -> None:
        action = self.drawer_action
        if action and not action.done:
            self._host.open_naming(
                "drawer_reason",
                "" if action.reason in DRAWER_REASONS[action.kind] else action.reason,
            )

    @Slot()
    def drawerCancel(self) -> None:
        """Leave the panel, also once the event is recorded."""
        if self.drawer_action:
            self.drawer_action = None
            self._set_entry("")
            self._host.emit()

    @Slot()
    def drawerConfirm(self) -> None:
        action = self.drawer_action
        if action is None or action.done or action.asking or not self.build_drawer_view()["canConfirm"]:
            return
        day = self._day()
        if action.kind == "cash_drop" and (self._typed_cents() or 0) > day.expected:
            action.asking = f"That is more than the {money(max(day.expected, 0))} expected in the drawer."
            if self._host.till.saves and not day.totals.since:
                action.asking += " An opening float counts only once it is recorded as a Float Top-Up."
            self._host.emit()
            return
        self._ask_or_record_drawer()

    @Slot(bool)
    def drawerAnswer(self, yes: bool) -> None:
        action = self.drawer_action
        if action and action.asking:
            action.asking = ""
            if yes:
                self._ask_or_record_drawer()
            else:
                self._host.emit()

    def _ask_or_record_drawer(self) -> None:
        if self._host.till.drawer_passcode:
            self._host.ask_admin("drawer", self.build_drawer_view()["confirmText"])
            return
        try:
            self.record_drawer("")
        except (SaveFailed, ValueError) as error:
            assert self.drawer_action
            self.drawer_action.message = f"Not recorded: {error}"
        self._host.emit()

    def record_drawer(self, code: str, *, verified: tuple[Attempt, str] | None = None) -> tuple[Attempt, str]:
        """Have the till record what the panel shows, with the passcode typed for it."""
        action = self.drawer_action
        if action is None or action.done:
            raise ValueError("there is nothing to record")
        cents = 0 if action.kind == "no_sale" else (self._typed_cents() or 0)
        clerk = self._host.clerk() or self._host.till.admins()[0].name
        pulses: list[Callable[[], str]] = []
        with self._host.till.defer_drawer(pulses.append):
            event, attempt, problem = self._host.till.record_drawer_event(
                action.request, action.kind, cents, clerk, action.reason, code, self._host.now(), verified=verified
            )
        if event is None:
            return attempt, problem
        self._note_drawer_activity()
        self._set_entry("")
        label = DRAWER_TITLES[event.kind]
        action.done = f"{label} of {money(abs(event.amount))} recorded." if event.amount else f"{label} recorded."
        action.message = problem or ("" if self._host.till.has_drawer else "Open the drawer with its key.")
        if self._host.till.drawer_simulated and not problem:
            action.message = "The demo has a simulated drawer, so nothing opened."

        def on_drawer_problem(drawer_problem: str) -> None:
            if self.drawer_action is action:
                action.message = f"{problem} {drawer_problem}".strip()
                self._host.emit(self._get_message())
            else:
                self._emit_drawer_fallback(drawer_problem)

        self._dispatch_drawer(pulses, on_drawer_problem)
        return attempt, ""

    # ----- close day -----

    def reset_close_typing(self) -> None:
        self.close_typing = 0
        self.close_typing_fresh = False
        self.close_typing_prior = None
        self.close_confirm_clear = False

    @Slot(str)
    def setCloseMode(self, mode: str) -> None:
        if not self._host.elevated() or self._host.screen() != "close" or mode not in ("lump_sum", "denominations"):
            return
        if self.close_mode != mode:
            self.close_mode = mode
            self.reset_close_typing()
            self._set_entry("")  # nothing half typed stays out of sight
            self._host.emit()

    def _set_denomination(self, cents: int, count: int) -> None:
        self.close_denominations[cents] = count
        self.confirming_close = False

    @Slot(int, int)
    def stepDenomination(self, cents: int, delta: int) -> None:
        if not self._host.elevated() or self._host.screen() != "close" or cents not in self.close_denominations:
            return
        was_confirm = self.close_confirm_clear
        self.close_confirm_clear = False
        updated = max(0, min(self.close_denominations[cents] + delta, MOST_OF_A_DENOMINATION))
        if updated != self.close_denominations[cents]:
            self._set_denomination(cents, updated)
            self.close_typing_fresh = True
            self._host.emit()
        elif was_confirm:
            self._host.emit()

    @Slot(int)
    def typeDenomination(self, cents: int) -> None:
        """Type how many there are of one denomination on the keypad."""
        if not self._host.elevated() or self._host.screen() != "close" or cents not in self.close_denominations:
            return
        self.close_typing = cents
        self.close_typing_fresh = True
        self.close_typing_prior = self.close_denominations[cents]
        self.close_confirm_clear = False
        self._host.emit()

    @Slot()
    def cancelDenomination(self) -> None:
        """Cancel row typing and restore the denomination's prior count."""
        cents = self.close_typing
        if not self._host.elevated() or self._host.screen() != "close" or not cents:
            return
        if self.close_typing_prior is not None and cents in self.close_denominations:
            self.close_denominations[cents] = self.close_typing_prior
        self.reset_close_typing()
        self._host.emit()

    @Slot(str)
    def denominationKey(self, pressed: str) -> None:
        cents = self.close_typing
        if not self._host.elevated() or self._host.screen() != "close" or not cents:
            return
        count = self.close_denominations[cents]
        if pressed == "OK":
            self.reset_close_typing()
        elif pressed == "back":
            self.close_confirm_clear = False
            self._set_denomination(cents, count // 10)
            self.close_typing_fresh = False
        elif pressed.isascii() and pressed.isdigit() and len(pressed) == 1:
            typed = int(pressed) + (0 if self.close_typing_fresh else count * 10)
            if typed > MOST_OF_A_DENOMINATION:
                return
            self.close_confirm_clear = False
            self._set_denomination(cents, typed)
            self.close_typing_fresh = False
        else:
            return
        self._host.emit()

    @Slot()
    def clearDenominations(self) -> None:
        if not self._host.elevated() or self._host.screen() != "close" or self.close_typing:
            return
        if not any(self.close_denominations.values()):
            if self.close_confirm_clear:
                self.close_confirm_clear = False
                self._host.emit()
            return
        if not self.close_confirm_clear:
            self.close_confirm_clear = True
            self._host.emit()
            return
        self.close_denominations = dict.fromkeys(denominations_for(), 0)
        self.reset_close_typing()
        self.confirming_close = False
        self._host.emit()

    def reset_denominations(self) -> None:
        self.close_denominations = dict.fromkeys(denominations_for(), 0)
        self.close_saved_counts = dict(self.close_denominations)

    def reconcile_after_currency_change(self) -> None:
        """Reset in-memory close state after a currency switch atomically invalidated any persisted drawer count."""
        self.day_close.reset_count()
        self.reset_denominations()
        self.reset_close_typing()
        self.confirming_close = False

    def _close_unsaved(self) -> bool:
        """Whether something was counted or typed in the active mode since Save count."""
        if self.day_close.counted is None:
            return False
        if self.close_mode == "denominations":
            return self.close_denominations != self.close_saved_counts
        return self.drawer_action is None and bool(self._get_entry())

    def _close_blocked(self) -> str:
        """Why the day cannot be finished from this screen, or nothing when it can."""
        problem = self.day_close.blocked(self._get_drawer_activity(), self._unfinished())
        if not problem and self._close_unsaved():
            problem = "The count changed after Save count. Save it again."
        return problem

    @Slot()
    def saveCount(self) -> None:
        if not self._host.elevated() or self._host.screen() != "close":
            return
        activity = self._get_drawer_activity()
        if self.close_mode == "denominations":
            total = denomination_total(self.close_denominations)
            counts = {denom: qty for denom, qty in self.close_denominations.items() if qty > 0}
            if self._save(lambda: self.day_close.save_count(total, activity, counts)):
                self.close_saved_counts = dict(self.close_denominations)
                self.reset_close_typing()
                self._set_entry("")
                self.confirming_close = False
                self._host.emit()
            return
        typed = self._typed_cents()
        if typed is None:
            return
        if self._save(lambda: self.day_close.save_count(typed, activity, None)):
            self.close_saved_counts = dict(self.close_denominations)
            self.close_confirm_clear = False
            self.confirming_close = False
            self._set_entry("")
            self._host.emit()

    @Slot(int)
    def closeTurnMethods(self, by: int) -> None:
        if not self._host.elevated() or self._host.screen() != "close":
            return
        day = self._day()
        count = len(dict.fromkeys([*dict(day.sales_by_method), *dict(day.totals.refunds_by_method)]))
        pages = max((count - 1) // CLOSE_METHOD_ROWS + 1, 1)
        self.close_method_page = max(0, min(self.close_method_page + by, pages - 1))
        self._host.emit()

    @Slot()
    def finishDay(self) -> None:
        if not self._host.elevated() or self._host.screen() != "close":
            return
        self.close_confirm_clear = False
        problem = self._close_blocked()
        if problem or self.day_close.counted is None:
            self._host.emit(f"Not closed: {problem}")
            return
        day = self._day()
        difference = self.day_close.counted - day.expected
        if difference != 0 or self._host.till.parked:
            self.confirming_close = True
            self._host.emit()
            return
        self._commit_close()

    @Slot()
    def cancelClose(self) -> None:
        if self._host.screen() == "close" and self.confirming_close:
            self.confirming_close = False
            self._host.emit()

    @Slot()
    def confirmClose(self) -> None:
        if not self._host.elevated() or self._host.screen() != "close" or not self.confirming_close:
            return
        self.confirming_close = False
        if problem := self._close_blocked():
            self._host.emit(f"Not closed: {problem}")
            return
        self._commit_close()

    def _commit_close(self) -> None:
        day = self._day()
        parked = len(self._host.till.parked)
        try:
            closed = self.day_close.finish(self._get_approver(), self._get_drawer_activity(), self._unfinished())
        except (SaveFailed, ValueError) as error:
            self._host.emit(f"Not closed: {error}")
            return
        sales_map = dict(day.sales_by_method)
        refunds_map = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*sales_map, *refunds_map])
        by_method = [(self._method_name(m), sales_map.get(m, 0), refunds_map.get(m, 0)) for m in methods]
        close_currency = closed.currency_code or self._host.till.shop_profile.currency_code
        invoices_paid = ", ".join(f"{way} {money(paid, close_currency)}" for way, paid in day.totals.invoices_by_way)
        reports = self._reports()
        self._set_close_done(
            at=closed.at,
            closed_by=closed.closed_by,
            by_method=by_method,
            total_sales=day.total_sales,
            total_refunds=day.total_refunds,
            opening_float=day.opening_float,
            cash_sales=day.cash_sales,
            invoice_cash=day.totals.invoice_cash,
            top_ups=day.totals.top_ups,
            cash_refunds=day.totals.cash_refunds,
            payouts=day.payouts,
            drops=day.totals.drops,
            expected=closed.expected,
            counted=closed.counted,
            denominations=closed.denominations,
            invoices_paid=invoices_paid,
            cash_corrections=day.totals.drawer_corrections,
            corrections=day.totals.corrections,
            correction_entries=reports.book.corrections(reports.book.between_closes(1)),
            stored_value=day.totals.stored_value,
            parked_count=parked,
            from_history=False,
            reprint=False,
            currency_code=close_currency,
        )
        self.close_denominations = dict.fromkeys(denominations_for(), 0)
        self.close_saved_counts = dict(self.close_denominations)
        self.close_mode = "lump_sum"
        self.reset_close_typing()
        self._set_screen("close_done")
        self._host.emit()

    def open_close_history(self, close_id: int) -> str:
        """Open a historical day_close row on CloseDoneScreen using ReportStore.between_closes()."""
        reports = self._reports()
        record = reports.book.close_record(close_id)
        if record is None:
            return "That day close could not be found."
        close_currency = record.currency_code or self._host.till.shop_profile.currency_code
        reach = reports.book.close_reach(close_id)
        payments = reports.book.payments(reach, currency_code=close_currency)
        by_method = [
            (self._method_name(way.method), way.taken, way.back) for way in payments.ways if way.taken or way.back
        ]
        cards = payments.stored_value
        total_sales = sum(sales for _, sales, _ in by_method) - cards.issued - cards.reloaded
        total_refunds = sum(refunds for _, _, refunds in by_method) - cards.refunded
        invoices_paid = ", ".join(f"{way} {money(paid, close_currency)}" for way, paid in payments.invoices)
        self._set_close_done(
            at=record.at,
            closed_by=record.closed_by,
            by_method=by_method,
            total_sales=total_sales,
            total_refunds=total_refunds,
            opening_float=record.opening_float,
            cash_sales=record.cash_sales,
            invoice_cash=record.invoice_cash,
            top_ups=record.top_ups,
            cash_refunds=record.cash_refunds,
            payouts=record.payouts,
            drops=record.drops,
            expected=record.expected,
            counted=record.counted,
            denominations=record.denominations,
            invoices_paid=invoices_paid,
            cash_corrections=record.cash_corrections,
            corrections=[(way.method, way.corrected) for way in payments.ways if way.corrected],
            correction_entries=payments.corrections,
            stored_value=payments.stored_value,
            parked_count=0,
            from_history=True,
            reprint=True,
            currency_code=close_currency,
        )
        self._set_screen("close_done")
        return ""

    def _set_close_done(
        self,
        *,
        at: str,
        closed_by: str,
        by_method: list[tuple[str, int, int]],
        total_sales: int,
        total_refunds: int,
        opening_float: int,
        cash_sales: int,
        invoice_cash: int,
        top_ups: int,
        cash_refunds: int,
        payouts: int,
        drops: int,
        expected: int,
        counted: int,
        denominations: dict[int, int] | None = None,
        invoices_paid: str,
        cash_corrections: int,
        corrections: Sequence[tuple[str, int]],
        correction_entries: Sequence[Corrected] = (),
        stored_value: StoredValueSummary | None = None,
        parked_count: int,
        from_history: bool,
        reprint: bool,
        currency_code: str = "",
    ) -> None:
        cur = currency_code or self._host.till.shop_profile.currency_code
        moment = local_time(at)
        when = f"{moment:%b} {moment.day}, {moment.year}  \u00b7  {moment:%H:%M}"
        diff = counted - expected
        diff_words = _over_short(diff, cur)
        diff_text = f"Difference {diff_words}" if diff else "No difference"
        self.last_z_report_currency = cur
        self.last_z_report = format_z_report(
            shop=self._host.till.shop_profile.name or demo.SHOP,
            when=when,
            closed_by=closed_by,
            by_method=by_method,
            total_sales=total_sales,
            total_refunds=total_refunds,
            opening_float=opening_float,
            cash_sales=cash_sales,
            invoice_cash=invoice_cash,
            top_ups=top_ups,
            cash_refunds=cash_refunds,
            payouts=payouts,
            drops=drops,
            expected=expected,
            counted=counted,
            denominations=denominations,
            invoices_paid=invoices_paid,
            cash_corrections=cash_corrections,
            corrections=corrections_text(corrections, cash_corrections, self._method_name, currency=cur),
            stored_value=stored_value,
            parked_count=parked_count,
            trial=self._has_hardware(),
            currency=cur,
        )
        self.close_done_method_page = 0
        self.close_done_from_history = from_history
        denom_lines = denomination_lines(denominations, currency=cur)
        self.close_done = {
            "token": uuid4().hex,
            "when": when,
            "closedBy": closed_by,
            "counted": money(counted, cur),
            "expected": money(expected, cur),
            "difference": diff_words,
            "differenceText": diff_text,
            "hasVariance": diff != 0,
            "nextFloat": money(counted, cur),
            "denominations": [
                {"label": label, "count": qty, "subtotal": money(subtotal, cur)} for label, qty, subtotal in denom_lines
            ],
            "denominationSummary": ", ".join(f"{label} \u00d7 {qty}" for label, qty, _ in denom_lines),
            "byMethod": [
                {"method": name, "sales": money(sales, cur), "refunds": money(refunds, cur)}
                for name, sales, refunds in by_method
            ],
            "totalSales": money(total_sales, cur),
            "totalRefunds": money(total_refunds, cur),
            "invoicesPaid": invoices_paid,
            "storedValue": (
                f"Gift cards & store credit  \u00b7  Liability {money(stored_value.outstanding, cur)}"
                if stored_value is not None and stored_value.any_activity
                else ""
            ),
            "cashCorrections": money(cash_corrections, cur) if cash_corrections else "",
            **self._corrections_view(corrections, cash_corrections, correction_entries, currency=cur),
            "float": money(opening_float, cur),
            "sales": money(cash_sales, cur),
            "invoiceCash": money(invoice_cash, cur) if invoice_cash else "",
            "topUps": money(top_ups, cur),
            "refunds": money(cash_refunds, cur),
            "payouts": money(payouts, cur),
            "drops": money(drops, cur),
            "parkedCount": parked_count,
            "fromHistory": from_history,
            "canPrint": self._printer() is not None,
            "reprint": reprint,
            "printing": False,
            "printerAlert": "",
            "printStatus": "",
            "simulated": "Demo: the printer is simulated, so nothing prints." if self._is_simulated() else "",
        }

    @Slot()
    def printXReport(self) -> None:
        """Print a non-closing mid-day X-report snapshot via ReceiptPrinter.print_receipt()."""
        printer = self._printer()
        if not self._host.elevated() or self._host.screen() != "close" or printer is None or self.x_report_printing:
            return
        if self._unfinished():
            self._host.emit("Settle the unfinished checkout first.")
            return
        if not self._host.till.day_totals_current():
            self._host.emit("Could not read current totals. Try again before printing.")
            return
        day = self._day()
        moment = datetime.fromtimestamp(self._host.now()).astimezone()
        when = f"{moment:%b} {moment.day}, {moment.year}  \u00b7  {moment:%H:%M}"
        sales_map = dict(day.sales_by_method)
        refunds_map = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*sales_map, *refunds_map])
        by_method = [(self._method_name(m), sales_map.get(m, 0), refunds_map.get(m, 0)) for m in methods]
        invoices_paid = ", ".join(f"{way} {money(paid)}" for way, paid in day.totals.invoices_by_way)
        lines = format_x_report(
            shop=self._host.till.shop_profile.name or demo.SHOP,
            when=when,
            by_method=by_method,
            total_sales=day.total_sales,
            total_refunds=day.total_refunds,
            tax_net=day.totals.tax_net,
            opening_float=day.opening_float,
            cash_sales=day.cash_sales,
            invoice_cash=day.totals.invoice_cash,
            top_ups=day.totals.top_ups,
            cash_refunds=day.totals.cash_refunds,
            payouts=day.payouts,
            drops=day.totals.drops,
            expected=day.expected,
            invoices_paid=invoices_paid,
            cash_corrections=day.totals.drawer_corrections,
            corrections=corrections_text(day.totals.corrections, day.totals.drawer_corrections, self._method_name),
            stored_value=day.totals.stored_value,
            parked_count=len(self._host.till.parked),
            trial=self._has_hardware(),
        )
        gate = self._printer_gate()
        self.x_report_printing = True
        self._host.emit()

        def on_done(problem: str, _unconfirmed: bool) -> None:
            self.x_report_printing = False
            if self._host.screen() != "close" or self._get_message():
                self._host.emit(self._get_message())
                return
            if problem:
                self._host.emit(problem)
            else:
                status = (
                    "Simulated X-report sent to printer (demo mode)." if self._is_simulated() else "X-report printed."
                )
                self._host.emit(Good(status))

        self._dispatch_print(
            printer=printer,
            gate=gate,
            lines=lines,
            log_label="the X-report",
            fallback_problem="The X-report did not print.",
            on_done=on_done,
        )

    @Slot()
    def printZReport(self) -> None:
        """Print or reprint the Z-report slip via ReceiptPrinter.print_receipt()."""
        printer = self._printer()
        if (
            not self._host.elevated()
            or self._host.screen() != "close_done"
            or printer is None
            or self.close_done.get("printing")
        ):
            return
        gate = self._printer_gate()
        lines = self.last_z_report
        reprint = bool(self.close_done.get("reprint"))
        token = self.close_done.get("token")
        self.close_done = {**self.close_done, "printing": True, "printerAlert": "", "printStatus": ""}
        self._host.emit()

        def on_done(problem: str, _unconfirmed: bool) -> None:
            if self.close_done.get("token") == token:
                if problem:
                    self.close_done = {
                        **self.close_done,
                        "printing": False,
                        "printerAlert": problem,
                        "printStatus": "",
                    }
                else:
                    status = (
                        "Simulated Z-report sent to printer (demo mode)."
                        if self._is_simulated()
                        else ("Z-report reprinted." if reprint else "Z-report printed.")
                    )
                    self.close_done = {
                        **self.close_done,
                        "printing": False,
                        "reprint": True,
                        "printerAlert": "",
                        "printStatus": status,
                    }
                self._host.emit(self._get_message())

        self._dispatch_print(
            printer=printer,
            gate=gate,
            lines=lines,
            log_label="the Z-report",
            fallback_problem="The Z-report did not print.",
            on_done=on_done,
            reprint=reprint,
            currency=self.last_z_report_currency or None,
        )

    @Slot(int)
    def closeDoneTurnMethods(self, by: int) -> None:
        if not self._host.elevated() or self._host.screen() != "close_done" or not self.close_done:
            return
        count = len(self.close_done.get("byMethod", []))
        pages = max((count - 1) // CLOSE_DONE_METHOD_ROWS + 1, 1)
        self.close_done_method_page = max(0, min(self.close_done_method_page + by, pages - 1))
        self._host.emit()

    @Slot()
    def closeDone(self) -> None:
        """Leave CloseDoneScreen: return to StartScreen (or Reports when opened from history)."""
        if not self._host.elevated() or self._host.screen() != "close_done":
            return
        if self.close_done_from_history:
            self.close_done, self.last_z_report, self.last_z_report_currency, self.close_done_method_page = (
                {},
                (),
                "",
                0,
            )
            self.close_done_from_history = False
            self._reports().refresh_closes()
            self._set_screen("reports")
            self._host.emit()
            return
        counted = self.close_done.get("counted", "")
        has_var = self.close_done.get("hasVariance", False)
        diff = self.close_done.get("difference", "")
        self._go("start")  # clears transient close state and signs out clerk
        off = f", {diff}" if has_var else ", as expected"
        self._host.emit(Good(f"Day closed with {counted} in the drawer{off}."))
