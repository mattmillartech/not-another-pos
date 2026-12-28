"""Invoices: the till's own checks when one is paid, and one visit to the Invoices screen. No Qt."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from uuid import uuid4

from ..data.invoices import InvoiceStore
from ..domain.invoices import NOTE_LENGTH, WAYS, Invoice, to_take
from ..domain.money import money
from ..domain.payouts import tidy
from ..domain.refunds import CASH
from .access import Attempt
from .refunds import DATE_PRESETS, date_preset_bounds
from .till import Till, writing

ROWS = 8  # invoices on one page
REASONS = ("Not paid after all", "Paid another way", "Wrong invoice")


def short_note(note: str) -> str:
    cleaned = tidy(note)
    if len(cleaned) > NOTE_LENGTH:
        raise ValueError(f"Use {NOTE_LENGTH} letters or fewer.")
    return cleaned


class InvoiceService:
    """What the till allows. Marking an invoice as paid, and undoing that, need the admin passcode, checked here."""

    def __init__(self, till: Till, cash_step: int) -> None:
        self.till = till
        self.cash_step = cash_step
        self.book = InvoiceStore(till.store)

    def to_take(self, invoice: Invoice, way: str) -> int:
        return to_take(invoice.owed, way, self.cash_step)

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
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[bool, Attempt, str]:
        """Record that `invoice`, as it was shown, is paid in full. Cash opens the drawer once.

        Says whether it is recorded, and what went wrong with anything else.
        """
        if way not in WAYS:
            raise ValueError("choose how it was paid")
        if not invoice.owed:
            raise ValueError("nothing is owed on that invoice")
        note = short_note(note)

        def write(by: str) -> bool:
            paid = self.to_take(invoice, way)
            return self.book.mark_paid(request, invoice.number, way, invoice.owed, paid, note, clerk, by)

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
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[bool, Attempt, str]:
        """Record that a payment was a mistake, so the invoice is owed again."""
        reason = short_note(reason)
        if not reason:
            raise ValueError("say why it is undone")
        if invoice.payment is None:
            raise ValueError("that invoice is not marked as paid")

        def write(by: str) -> bool:
            return self.book.undo_paid(request, invoice.number, reason, clerk, by)

        return self._allowed(write, invoice.payment.way == CASH, clerk, code, now, verified=verified)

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
        self.owed = True  # which list is shown
        self.page = 0
        self.date_preset = "all"
        self.query = ""
        self._leave()

    def _leave(self) -> None:
        self.one: Invoice | None = None
        self.mode = "list"  # "pay" or "undo" while one of them is being entered, then "done"
        self.way = self.note = self.reason = ""
        self.done: dict[str, str] = {}
        self.request = uuid4().hex  # one for each entry, so that a retry cannot record it twice

    # ----- what the admin does -----

    def show(self, owed: bool) -> None:
        if self.mode == "list":
            self.owed, self.page = owed, 0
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

    def start_undoing(self) -> None:
        if self.mode == "list" and self.one and self.one.payment and not self.one.refunded:
            self.mode = "undo"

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

    def question(self) -> str:
        """What the passcode will allow, or nothing while it is not all chosen."""
        if not self.one:
            return ""
        if self.mode == "pay" and self.way:
            return f"{money(self.service.to_take(self.one, self.way))} paid by {self.one.customer}"
        return f"{self.one.customer} has not paid" if self.mode == "undo" and self.reason else ""

    def confirm(
        self, clerk: str, code: str, now: float, *, verified: tuple[Attempt, str] | None = None
    ) -> tuple[Attempt, str]:
        """Record what is on screen, with the passcode typed for it."""
        if not self.one or not self.question():
            raise ValueError("there is nothing to record")
        one, till = self.one, self.service.till
        if self.mode == "pay":
            taken, way = self.service.to_take(one, self.way), self.way
            made, attempt, problem = self.service.mark_paid(
                self.request, one, way, self.note, clerk, code, now, verified=verified
            )
            title = f"Invoice {one.number} is paid"
            todo = f"Put {money(taken)} in the drawer." if way == CASH else f"{money(taken)}, {way.lower()}."
        else:
            assert one.payment
            way = one.payment.way
            made, attempt, problem = self.service.undo_paid(
                self.request, one, self.reason, clerk, code, now, verified=verified
            )
            title = f"Invoice {one.number} is owed again"
            todo = "It is back in the list of unpaid invoices."
            if way == CASH:
                todo = f"Take {money(one.payment.paid)} out of the drawer. {todo}"
        if not made:
            return attempt, problem
        drawer = ""
        if way == CASH and not problem:
            drawer = "The demo has a simulated drawer, so nothing opened." if till.drawer_simulated else ""
            drawer = drawer or ("" if till.opens_drawer else "Open the drawer with its key.")
        self.mode, self.done = "done", {"title": title, "customer": one.customer, "do": todo, "drawer": drawer}
        return attempt, problem

    @property
    def moved_cash(self) -> bool:
        """Whether what was just recorded changed what is in the drawer."""
        way = self.way or (self.one.payment.way if self.one and self.one.payment else "")
        return self.mode == "done" and way == CASH

    def finish(self) -> None:
        """Leave what was recorded, and look at the invoice as it is now."""
        if self.mode == "done" and self.one:
            number = self.one.number
            self._leave()
            self.one = self.service.book.invoice(number)
            self.page = max(0, min(self.page, self._pages() - 1))

    # ----- what the screen reads -----

    def _bounds(self) -> tuple[int, int] | None:
        return date_preset_bounds(self.date_preset, self.today())

    def _pages(self) -> int:
        owed, _, others = self.service.book.counts(query=self.query, bounds=self._bounds())
        return max(((owed if self.owed else others) - 1) // ROWS + 1, 1)

    def view(self) -> dict[str, Any]:
        bounds = self._bounds()
        owed, total, others = self.service.book.counts(query=self.query, bounds=bounds)
        if self.query or bounds is not None:
            total = self.service.book.counts()[1]  # what is owed in all, whatever is listed
        pages = max(((owed if self.owed else others) - 1) // ROWS + 1, 1)
        self.page = max(0, min(self.page, pages - 1))
        found = (
            self.service.book.invoices(self.owed, ROWS, self.page * ROWS, query=self.query, bounds=bounds)
            if self.mode == "list"
            else []
        )
        return {
            "mode": self.mode,
            "owed": self.owed,
            "tabs": [f"Unpaid ({owed})", f"Paid ({others})"],
            "totalOwed": money(total),
            "datePreset": self.date_preset,
            "query": self.query,
            "filtered": self.date_preset != "all" or bool(self.query),
            "rows": [
                {
                    "id": one.number,
                    "customer": one.customer,
                    "detail": f"Sale {one.number}   {_day(one.at)}" + (f"   {one.note}" if one.note else ""),
                    "amount": money(one.owed if self.owed else one.payment.amount if one.payment else 0),
                    "state": one.state if not one.payment else f"Paid {_day(one.payment.at)}",
                    "on": self.one is not None and self.one.number == one.number,
                }
                for one in found
            ],
            "page": self.page,
            "pages": pages,
            "one": self._one_view(self.one) if self.one else {},
            "ways": [{"name": way, "on": way == self.way} for way in WAYS],
            "way": self.way,
            "note": self.note,
            "take": self._take_text(),
            "reasons": list(REASONS),
            "reason": self.reason,
            "ready": bool(self.question()),
            "done": self.done,
        }

    def _take_text(self) -> str:
        if self.mode != "pay" or not self.one or not self.way:
            return ""
        taken = self.service.to_take(self.one, self.way)
        exact = "" if taken == self.one.owed else f", {money(self.one.owed)} before rounding"
        return f"Take {money(taken)}{exact}."

    def _one_view(self, one: Invoice) -> dict[str, Any]:
        rows = [
            ("Sale", f"{one.number}, {_moment(one.at)}"),
            ("Clerk", one.clerk),
            ("On the invoice", money(one.amount)),
        ]
        if one.note:
            rows.append(("Note", one.note))
        if one.returned:
            rows.append(("Goods returned", f"{money(one.returned)} taken off"))
        if paid := one.payment:
            rows += [("Paid", f"{money(paid.paid)}, {paid.way.lower()}"), ("On", _moment(paid.at))]
            rows += [("Allowed by", paid.authorised_by)] + ([("Payment note", paid.note)] if paid.note else [])
        return {
            "title": one.customer,
            "amount": money(one.owed if not one.payment else one.payment.paid),
            "label": {"Paid": "paid", "Unpaid": "owed"}.get(one.state, "owed: everything came back"),
            "rows": [{"label": label, "text": text} for label, text in rows],
            "canPay": one.owed > 0,
            "canUndo": one.payment is not None and not one.refunded,
            "stands": "Money for it has been given back since, so this payment stands." if one.refunded else "",
        }


def _day(at: str) -> str:
    when = datetime.fromisoformat(at).astimezone()
    return f"{when:%b} {when.day}, {when.year}"


def _moment(at: str) -> str:
    return f"{_day(at)}, {datetime.fromisoformat(at).astimezone():%H:%M}"
