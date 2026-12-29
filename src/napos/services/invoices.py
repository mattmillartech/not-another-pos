"""Invoices: the till's own checks when one is paid, and one visit to the Invoices screen. No Qt."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from uuid import uuid4

from ..data.invoices import InvoiceStore
from ..domain.invoices import NOTE_LENGTH, WAYS, Invoice, InvoicePayment, to_take
from ..domain.money import money, parse_decimal
from ..domain.payouts import tidy
from ..domain.refunds import CASH
from .access import Attempt
from .refunds import DATE_PRESETS, date_preset_bounds
from .till import Till, writing

ROWS = 6  # invoices on one page
TABS = ("unpaid", "overdue", "paid")
REASONS = ("Not paid after all", "Paid another way", "Wrong invoice")


def short_note(note: str) -> str:
    cleaned = tidy(note)
    if len(cleaned) > NOTE_LENGTH:
        raise ValueError(f"Use {NOTE_LENGTH} letters or fewer.")
    return cleaned


class InvoiceService:
    """What the till allows. Recording an invoice payment, and undoing one, need the admin passcode, checked here."""

    def __init__(self, till: Till, cash_step: int) -> None:
        self.till = till
        self.cash_step = cash_step
        self.book = InvoiceStore(till.store)

    def to_take(self, invoice: Invoice, way: str, amount: int | None = None) -> int:
        return to_take(invoice.owed if amount is None else amount, way, self.cash_step)

    def mark_paid(
        self,
        request: str,
        invoice: Invoice,
        way: str,
        note: str,
        clerk: str,
        code: str,
        now: float,
        *,
        amount: int | None = None,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[bool, Attempt, str]:
        """Record a full or partial payment on `invoice`. Cash opens the drawer once.

        Says whether it is recorded, and what went wrong with anything else.
        """
        if way not in WAYS:
            raise ValueError("choose how it was paid")
        if not invoice.owed:
            raise ValueError("nothing is owed on that invoice")
        pay_amount = invoice.owed if amount is None else amount
        if pay_amount <= 0:
            raise ValueError("payment amount must be more than zero")
        if pay_amount > invoice.owed:
            raise ValueError("payment amount exceeds what is owed")
        note = short_note(note)

        paid = self.to_take(invoice, way, pay_amount)
        if not paid:
            raise ValueError("cash rounds that to nothing; take it another way")

        def write(by: str) -> bool:
            return self.book.mark_paid(
                request, invoice.number, way, invoice.owed, paid, note, clerk, by, amount=pay_amount
            )

        return self._allowed(write, way == CASH, clerk, code, now, verified=verified)

    def undo_paid(
        self,
        request: str,
        invoice: Invoice,
        reason: str,
        clerk: str,
        code: str,
        now: float,
        *,
        payment_id: int | None = None,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[bool, Attempt, str]:
        """Record a reversal entry for one standing payment so its amount is owed again."""
        reason = short_note(reason)
        if not reason:
            raise ValueError("say why it is undone")
        if not invoice.payments:
            raise ValueError("that invoice is not marked as paid")
        target = (
            invoice.payments[-1]
            if payment_id is None
            else next((p for p in invoice.payments if p.id == payment_id), None)
        )
        if target is None:
            raise ValueError("that payment is not standing on this invoice")

        def write(by: str) -> bool:
            return self.book.undo_paid(request, invoice.number, reason, clerk, by, payment_id=target.id)

        return self._allowed(write, target.way == CASH, clerk, code, now, verified=verified)

    def _allowed(
        self,
        write: Callable[[str], bool],
        cash: bool,
        clerk: str,
        code: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[bool, Attempt, str]:
        if clerk not in self.till.people:
            raise ValueError("that is not a clerk on this till")
        attempt, problem = verified if verified is not None else self.till.try_passcode(self.till.admins(), code, now)
        if attempt.person is None:
            return False, attempt, problem
        with writing():
            new = write(attempt.person.name)
        return True, attempt, f"{problem} {self.till.saved(cash=cash and new)}".strip()


class InvoiceDesk:
    """What the Invoices screen shows. It writes nothing but the payment that the admin confirms."""

    def __init__(self, service: InvoiceService, today: Callable[[], date] = date.today) -> None:
        self.service = service
        self.today = today
        self.tab = "unpaid"  # "unpaid", "overdue", or "paid"
        self.page = 0
        self.date_preset = "all"
        self.query = ""
        self._leave()

    @property
    def owed(self) -> bool:
        return self.tab != "paid"

    def _leave(self) -> None:
        self.one: Invoice | None = None
        self.mode = "list"  # "pay" or "undo" while one of them is being entered, then "done"
        self.way = self.note = self.reason = ""
        self.amount_cents = 0
        self.amount_preset = "full"  # "full", "half", or "custom"
        self.amount_entry = ""
        self.undo_payment_id: int | None = None
        self.done: dict[str, str] = {}
        self.request = uuid4().hex  # one for each entry, so that a retry cannot record it twice

    # ----- what the admin does -----

    def show(self, tab: bool | str) -> None:
        if self.mode != "list":
            return
        if isinstance(tab, bool):
            target = "unpaid" if tab else "paid"
        elif tab in TABS:
            target = tab
        else:
            return
        self.tab, self.page = target, 0
        self._leave()

    def set_date_preset(self, preset: str) -> None:
        if self.mode == "list" and preset in DATE_PRESETS:
            self.date_preset, self.page = preset, 0
            self._leave()

    def set_query(self, query: str) -> None:
        if self.mode == "list":
            self.query, self.page = " ".join(query.split()), 0
            self._leave()

    def reset_filters(self) -> None:
        if self.mode == "list":
            self.date_preset, self.query, self.page = "all", "", 0
            self._leave()

    def turn(self, by: int) -> None:
        if self.mode == "list":
            self.page = max(0, min(self.page + by, self._pages() - 1))

    def look_at(self, number: int) -> None:
        """Show one in full. 0 goes back to the list alone."""
        if self.mode == "list":
            self._leave()
            self.one = self.service.book.invoice(number) if number else None

    def start_paying(self) -> None:
        if self.mode == "list" and self.one and self.one.owed:
            self.mode = "pay"
            self.amount_cents = self.one.owed
            self.amount_preset = "full"
            self.amount_entry = ""

    def choose_amount_preset(self, preset: str) -> None:
        if self.mode != "pay" or not self.one:
            return
        if preset == "full":
            self.amount_preset = "full"
            self.amount_cents = self.one.owed
            self.amount_entry = ""
        elif preset == "half" and self.one.owed > 1:
            self.amount_preset = "half"
            self.amount_cents = max(self.one.owed // 2, 1)
            self.amount_entry = ""
        elif preset == "custom":
            self.amount_preset = "custom"
            self.amount_entry = ""
            self.amount_cents = 0

    def type_amount_key(self, pressed: str) -> None:
        if self.mode != "pay" or not self.one:
            return
        if self.amount_preset != "custom":
            self.amount_preset = "custom"
            self.amount_entry = ""
        if pressed == "back":
            self.amount_entry = self.amount_entry[:-1]
        elif pressed == "clear":
            self.amount_entry = ""
        else:
            candidate = self.amount_entry + pressed
            try:
                parse_decimal(candidate if candidate != "." else "0.", 2)
            except ValueError:
                return
            if len(candidate) <= 8:
                self.amount_entry = candidate
        if self.amount_entry in ("", "."):
            self.amount_cents = 0
        else:
            self.amount_cents = parse_decimal(self.amount_entry, 2)

    def start_undoing(self, payment_id: int | None = None) -> None:
        if self.mode == "list" and self.one and self.one.payments and not self.one.refunded:
            target = (
                self.one.payments[-1]
                if payment_id is None
                else next((p for p in self.one.payments if p.id == payment_id), None)
            )
            if target is not None:
                self.mode = "undo"
                self.undo_payment_id = target.id

    def _undo_target(self) -> InvoicePayment | None:
        if not self.one or not self.one.payments:
            return None
        if self.undo_payment_id is None:
            return self.one.payments[-1]
        return next((p for p in self.one.payments if p.id == self.undo_payment_id), None)

    def cancel(self) -> None:
        """Back to the invoice as it was."""
        if self.mode in ("pay", "undo") and self.one:
            one = self.one
            self._leave()
            self.one = one

    def choose_way(self, way: str) -> None:
        if self.mode == "pay" and way in WAYS:
            self.way = way

    def set_note(self, note: str) -> None:
        if self.mode == "pay":
            self.note = short_note(note)

    def set_reason(self, reason: str) -> None:
        if self.mode == "undo":
            self.reason = short_note(reason)

    def _amount_problem(self) -> str:
        if self.mode != "pay" or not self.one:
            return ""
        if self.amount_cents > self.one.owed:
            return f"Amount cannot exceed {money(self.one.owed)} owed."
        if self.amount_cents <= 0 and self.amount_preset == "custom" and self.amount_entry:
            return "Enter an amount above $0.00."
        if self._rounds_to_nothing():
            return f"Cash rounds {money(self.amount_cents)} to $0.00. Choose another way."
        return ""

    def _rounds_to_nothing(self) -> bool:
        """Whether cash rounding would clear that much of the debt with no money taken."""
        return bool(
            self.one
            and self.way
            and self.amount_cents > 0
            and not self.service.to_take(self.one, self.way, self.amount_cents)
        )

    def question(self) -> str:
        """What the passcode will allow, or nothing while it is not all chosen."""
        if not self.one:
            return ""
        if self.mode == "pay" and self.way and 0 < self.amount_cents <= self.one.owed:
            if self._rounds_to_nothing():
                return ""
            return f"{money(self.service.to_take(self.one, self.way, self.amount_cents))} paid by {self.one.customer}"
        if self.mode == "undo" and self.reason and (target := self._undo_target()):
            if len(self.one.payments) > 1 or self.one.owed > 0:
                return f"Undo {money(target.paid)} payment from {self.one.customer}"
            return f"{self.one.customer} has not paid"
        return ""

    def confirm(
        self, clerk: str, code: str, now: float, *, verified: tuple[Attempt, str] | None = None
    ) -> tuple[Attempt, str]:
        """Record what is on screen, with the passcode typed for it."""
        if not self.one or not self.question():
            raise ValueError("there is nothing to record")
        one, till = self.one, self.service.till
        if self.mode == "pay":
            taken, way = self.service.to_take(one, self.way, self.amount_cents), self.way
            made, attempt, problem = self.service.mark_paid(
                self.request, one, way, self.note, clerk, code, now, amount=self.amount_cents, verified=verified
            )
            remaining = one.owed - self.amount_cents
            title = f"Invoice {one.number} is paid" if remaining == 0 else f"Payment recorded on invoice {one.number}"
            todo = f"Put {money(taken)} in the drawer." if way == CASH else f"{money(taken)}, {way.lower()}."
            if remaining > 0:
                todo = f"{todo} {money(remaining)} still owed."
        else:
            target = self._undo_target()
            assert target
            way = target.way
            made, attempt, problem = self.service.undo_paid(
                self.request, one, self.reason, clerk, code, now, payment_id=target.id, verified=verified
            )
            new_owed = one.owed + target.amount
            title = f"Invoice {one.number} is owed again"
            todo = (
                f"{money(new_owed)} is now owed."
                if len(one.payments) > 1 or one.owed > 0
                else "It is back in the list of unpaid invoices."
            )
            if way == CASH:
                todo = f"Take {money(target.paid)} out of the drawer. {todo}"
        if not made:
            return attempt, problem
        drawer = ""
        if way == CASH and not problem:
            drawer = "The demo has a simulated drawer, so nothing opened." if till.drawer_simulated else ""
            drawer = drawer or ("" if till.has_drawer else "Open the drawer with its key.")
        self.mode, self.done = "done", {"title": title, "customer": one.customer, "do": todo, "drawer": drawer}
        return attempt, problem

    @property
    def moved_cash(self) -> bool:
        """Whether what was just recorded changed what is in the drawer."""
        target = self._undo_target()
        way = self.way or (target.way if target else "")
        return self.mode == "done" and way == CASH

    def finish(self) -> None:
        """Leave what was recorded, and look at the invoice as it is now."""
        if self.mode == "done" and self.one:
            number = self.one.number
            self._leave()
            self.one = self.service.book.invoice(number)
            if self.one.owed == 0:
                self.tab = "paid"
            elif self.tab == "paid":
                self.tab = "unpaid"
            self.page = self._page_of(number)

    def _page_of(self, number: int) -> int:
        today = self.today()
        bounds = self._bounds()
        pages = self._pages()
        for page in range(pages):
            found = self.service.book.invoices(
                self.tab, ROWS, page * ROWS, query=self.query, bounds=bounds, today=today
            )
            if any(inv.number == number for inv in found):
                return page
        return max(0, min(self.page, pages - 1))

    # ----- what the screen reads -----

    def _bounds(self) -> tuple[int, int] | None:
        return date_preset_bounds(self.date_preset, self.today())

    def _tab_count(self, owed: int, overdue: int, others: int) -> int:
        if self.tab == "overdue":
            return overdue
        return owed if self.tab == "unpaid" else others

    def _pages(self) -> int:
        owed, _, others, overdue, _ = self.service.book.summary(self.today(), query=self.query, bounds=self._bounds())
        return max((self._tab_count(owed, overdue, others) - 1) // ROWS + 1, 1)

    def view(self) -> dict[str, Any]:
        today = self.today()
        bounds = self._bounds()
        owed, total, others, overdue, overdue_total = self.service.book.summary(today, query=self.query, bounds=bounds)
        if self.query or bounds is not None:
            _, total, _, _, overdue_total = self.service.book.summary(today)  # in all, whatever is listed
        pages = max((self._tab_count(owed, overdue, others) - 1) // ROWS + 1, 1)
        self.page = max(0, min(self.page, pages - 1))
        found = (
            self.service.book.invoices(self.tab, ROWS, self.page * ROWS, query=self.query, bounds=bounds, today=today)
            if self.mode == "list"
            else []
        )
        undo_target = self._undo_target()
        return {
            "mode": self.mode,
            "tab": self.tab,
            "owed": self.owed,
            "tabs": [f"Unpaid ({owed})", f"Overdue ({overdue})", f"Paid ({others})"],
            "tabKeys": list(TABS),
            "totalOwed": money(total),
            "totalOverdue": money(overdue_total),
            "hasOverdue": overdue_total > 0,
            "datePreset": self.date_preset,
            "query": self.query,
            "filtered": self.date_preset != "all" or bool(self.query),
            "rows": [self._row_view(one, today) for one in found],
            "page": self.page,
            "pages": pages,
            "one": self._one_view(self.one, today) if self.one else {},
            "ways": [{"name": way, "on": way == self.way} for way in WAYS],
            "way": self.way,
            "note": self.note,
            "amount": self._amount_display(),
            "amountCents": self.amount_cents,
            "amountPreset": self.amount_preset,
            "fullAmount": money(self.one.owed) if self.one else "",
            "halfAmount": money(max(self.one.owed // 2, 1)) if self.one and self.one.owed > 1 else "",
            "canHalf": bool(self.one and self.one.owed > 1),
            "customAmount": self.amount_preset == "custom",
            "amountProblem": self._amount_problem(),
            "take": self._take_text(),
            "reasons": list(REASONS),
            "reason": self.reason,
            "undoSummary": _payment_summary(undo_target) if undo_target and self.mode == "undo" else "",
            "ready": bool(self.question()),
            "done": self.done,
        }

    def _amount_display(self) -> str:
        if self.amount_preset == "custom":
            if self.amount_entry:
                return f"${self.amount_entry}"
            return "$0.00"
        return money(self.amount_cents)

    def _row_view(self, one: Invoice, today: date) -> dict[str, Any]:
        days = one.overdue_days(today)
        due_text = ""
        if one.due_at and one.owed > 0:
            due_short = _short_iso_date(one.due_at)
            if days > 0:
                label = "1 day overdue" if days == 1 else f"{days} days overdue"
                due_text = f"{label}  \u00b7  Due {due_short}"
            else:
                due_text = f"Due {due_short}"
        if one.state == "Partial":
            state = f"Partial ({money(one.paid_amount)} paid)"
        elif one.state == "Paid" and one.payment:
            state = f"Paid {_day(one.payment.at)}"
        else:
            state = one.state
        shown_amount = one.owed if self.tab != "paid" else one.paid_amount
        return {
            "id": one.number,
            "customer": one.customer,
            "detail": f"Sale {one.number}   {_day(one.at)}" + (f"   {one.note}" if one.note else ""),
            "dueText": due_text,
            "overdue": days > 0,
            "amount": money(shown_amount),
            "state": state,
            "on": self.one is not None and self.one.number == one.number,
        }

    def _take_text(self) -> str:
        if self.mode != "pay" or not self.one or not self.way or not 0 < self.amount_cents <= self.one.owed:
            return ""
        if self._rounds_to_nothing():
            return ""
        taken = self.service.to_take(self.one, self.way, self.amount_cents)
        exact = "" if taken == self.amount_cents else f", {money(self.amount_cents)} before rounding"
        return f"Take {money(taken)}{exact}."

    def _one_view(self, one: Invoice, today: date) -> dict[str, Any]:
        rows = [
            ("Sale", f"{one.number}, {_moment(one.at)}"),
            ("Clerk", one.clerk),
        ]
        if one.terms:
            rows.append(("Terms", one.terms))
        if one.note:
            rows.append(("Note", one.note))
        if one.returned:
            rows.append(("Goods returned", f"{money(one.returned)} taken off"))
        subtitle_parts: list[str] = []
        if one.paid_amount > 0 or one.returned > 0:
            subtitle_parts.append(f"of {money(one.amount)} original")
        days = one.overdue_days(today)
        if one.due_at:
            due_short = _short_iso_date(one.due_at)
            if days > 0:
                overdue_text = "1 day overdue" if days == 1 else f"{days} days overdue"
                subtitle_parts.append(f"Due {due_short} ({overdue_text})")
            elif one.owed > 0:
                subtitle_parts.append(f"Due {due_short}")
        payments = [
            {
                "id": p.id,
                "summary": _payment_summary(p),
                "canUndo": not one.refunded,
            }
            for p in one.payments
        ]
        return {
            "number": one.number,
            "title": one.customer,
            "amount": money(one.owed if one.owed > 0 else one.paid_received),
            "label": {"Paid": "paid", "Unpaid": "owed", "Partial": "owed"}.get(one.state, "owed: everything came back"),
            "subtitle": "  \u00b7  ".join(subtitle_parts),
            "overdue": days > 0,
            "rows": [{"label": label, "text": text} for label, text in rows],
            "payments": payments,
            "paymentCount": len(payments),
            "canPay": one.owed > 0,
            "canUndo": bool(payments) and not one.refunded,
            "stands": "Money for it has been given back since, so payments stand." if one.refunded else "",
        }


def _payment_summary(payment: InvoicePayment) -> str:
    parts = [money(payment.paid), payment.way, _day(payment.at), f"Allowed by {payment.authorised_by}"]
    if payment.note:
        parts.append(payment.note)
    return "  \u00b7  ".join(parts)


def _short_iso_date(iso: str) -> str:
    try:
        parsed = date.fromisoformat(iso)
    except ValueError:
        return iso
    return f"{parsed:%b} {parsed.day}"


def _day(at: str) -> str:
    when = datetime.fromisoformat(at).astimezone()
    return f"{when:%b} {when.day}, {when.year}"


def _moment(at: str) -> str:
    return f"{_day(at)}, {datetime.fromisoformat(at).astimezone():%H:%M}"
