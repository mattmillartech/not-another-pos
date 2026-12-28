"""One visit to the screen that corrects how a saved sale was paid. No Qt.

Recording a correction needs the admin passcode, checked here, for that one record.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from ..data.corrections import REASON_LENGTH, Correction, CorrectionStore
from ..domain.corrections import REASONS, Standing, blocked, refused_target
from ..domain.money import money
from ..domain.payouts import tidy
from ..domain.refunds import CARDS, CASH
from .access import Attempt
from .till import Till, writing

ROWS = 4  # payments on one page
HISTORY = 3  # the latest corrections shown


class CorrectionDesk:
    """What the screen shows. It writes nothing but the correction that the admin confirms."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.book = CorrectionStore(till.store)
        self.number = 0
        self._leave()

    def _leave(self) -> None:
        self.shown: Standing | None = None  # the payment picked, as the admin sees it
        self.method = self.reason = ""
        self.page = 0
        self.history_page = 0
        self.done: dict[str, str] = {}
        self.request = uuid4().hex  # one for each entry, so that a retry cannot record it twice

    # ----- what the admin does -----

    def open(self, number: int) -> None:
        self.number = number
        self._leave()
        payments = self.book.standing(number)
        if len(payments) == 1:
            self.shown = payments[0]

    def choose_payment(self, position: int) -> None:
        if not self.done:
            self.shown = next((p for p in self.book.standing(self.number) if p.position == position), None)
            self.method = ""

    def choose_method(self, method: str) -> None:
        if not self.done and self.shown and any(key == method for key, _ in self._targets(self.shown)):
            self.method = method

    def set_reason(self, reason: str) -> None:
        reason = tidy(reason)
        if not reason:
            raise ValueError("Type a reason.")
        if len(reason) > REASON_LENGTH:
            raise ValueError(f"Use {REASON_LENGTH} letters or fewer.")
        if not self.done:
            self.reason = reason

    def turn(self, by: int) -> None:
        pages = max((len(self.book.standing(self.number)) - 1) // ROWS + 1, 1)
        self.page = max(0, min(self.page + by, pages - 1))

    def turn_history(self, by: int) -> None:
        pages = max((len(self.book.history(self.number)) - 1) // HISTORY + 1, 1)
        self.history_page = max(0, min(self.history_page + by, pages - 1))

    def question(self) -> str:
        """What the passcode will allow, or nothing while it is not all chosen."""
        if self.done or not (self.shown and self.method and self.reason):
            return ""
        try:
            amount = self.book.amount_as(self.number, self.shown, self.method)
        except ValueError:
            return ""
        return (
            f"Sale {self.number}: {money(amount)} {self._name(self.method)},"
            f" not {money(self.shown.amount)} {self._name(self.shown.method)}"
        )

    def confirm(
        self, clerk: str, code: str, now: float, *, verified: tuple[Attempt, str] | None = None
    ) -> tuple[Attempt, str]:
        """Record what is on screen. With no clerk signed in, the admin is recorded as having made it."""
        if not self.question() or not self.shown:
            raise ValueError("there is nothing to record")
        attempt, problem = verified if verified is not None else self.till.try_passcode(self.till.admins(), code, now)
        if attempt.person is None:
            return attempt, problem
        with writing():
            self.book.correct(
                self.request,
                self.number,
                self.shown,
                self.method,
                self.reason,
                clerk or attempt.person.name,
                attempt.person.name,
            )
        self.till.saved()  # no money moves now, so the drawer stays shut
        self.done = self._done(self.book.history(self.number)[-1])
        return attempt, problem

    # ----- what the screen reads -----

    def _name(self, method: str) -> str:
        return self.till.method_name(method)

    def _targets(self, payment: Standing) -> list[tuple[str, str]]:
        """The ways this payment could be put to, none when it cannot be corrected."""
        if blocked(payment, self._name(payment.method)):
            return []
        rules = self.till.methods
        held = self.book.standing(self.number)
        last = bool(held) and payment.position == held[-1].position
        step = self.book.cash_step(self.number)
        keys = dict.fromkeys([CASH, *CARDS, *(m.key for m in self.till.others.values() if m.active)])
        return [
            (key, self._name(key))
            for key in keys
            if key != payment.method
            and not refused_target(key, rules.get(key), self._name(key), held, payment, last, step)
        ]

    def _cash_missing(self, payment: Standing) -> str:
        """Why Cash is not among the choices for a payment that could otherwise be corrected."""
        offered = [key for key, _ in self._targets(payment)]
        if payment.method == CASH or CASH in offered or not offered:
            return ""
        return "Not cash: this amount cannot be paid in coins, and only the last payment is rounded."

    def _cash_note(self, old: str, old_amount: int, new: str, new_amount: int) -> str:
        change = (new_amount if new == CASH else 0) - (old_amount if old == CASH else 0)
        if CASH not in (old, new):
            return "No cash is involved."
        if self.book.closed(self.number):
            return (
                "That day is closed and its drawer was counted as it was. This shows in today's payment totals"
                " and leaves the expected cash alone."
            )
        if not change:
            return "Expected cash in the drawer does not change. The drawer is not opened."
        way = "up" if change > 0 else "down"
        return f"Expected cash in the drawer goes {way} by {money(abs(change))}. The drawer is not opened."

    def _done(self, made: Correction) -> dict[str, str]:
        return {
            "title": f"Sale {made.sale} is corrected",
            "change": (
                f"{money(made.new_amount)} {self._name(made.new_method)},"
                f" not {money(made.old_amount)} {self._name(made.old_method)}"
            ),
            "cash": self._cash_note(made.old_method, made.old_amount, made.new_method, made.new_amount),
        }

    def _line(self, made: Correction) -> str:
        when = datetime.fromisoformat(made.at).astimezone()
        return (
            f"{when:%b} {when.day}, {when:%H:%M}: {self._name(made.old_method)} {money(made.old_amount)} to"
            f" {self._name(made.new_method)} {money(made.new_amount)}. {made.reason}. By {made.clerk},"
            f" allowed by {made.authorised_by}."
        )

    def view(self) -> dict[str, Any]:
        payments = self.book.standing(self.number)
        try:
            self.book.check(self.number)
            sale_problem = "" if payments else "Nothing was paid on this sale."
        except ValueError as error:
            sale_problem = str(error)
        problem = sale_problem
        shown = self.shown
        if shown and not problem:
            problem = blocked(shown, self._name(shown.method))
        elif payments and not problem and all(blocked(p, self._name(p.method)) for p in payments):
            problem = blocked(payments[0], self._name(payments[0].method))
        preview, notes = "", []
        if shown and self.method and not problem and not self.done:
            try:
                amount = self.book.amount_as(self.number, shown, self.method)
            except ValueError as error:
                problem = str(error)
            else:
                preview = (
                    f"Record {money(amount)} {self._name(self.method)}"
                    f" instead of {money(shown.amount)} {self._name(shown.method)}."
                )
                if amount != shown.amount:
                    notes.append("Only cash is rounded to the smallest coin in use.")
                if {shown.method, self.method} & set(CARDS):
                    notes.append("Check the card terminal's slip. Nothing is charged or refunded by this.")
                notes.append(self._cash_note(shown.method, shown.amount, self.method, amount))
        history = list(reversed(self.book.history(self.number)))
        history_pages = max((len(history) - 1) // HISTORY + 1, 1)
        history_page = min(self.history_page, history_pages - 1)
        return {
            "title": f"Correct payment  \u00b7  sale {self.number}",
            "sale": self.number,
            "payments": [
                {
                    "position": p.position,
                    "text": f"{self._name(p.method)}   {money(p.amount)}" + ("   (corrected)" if p.correction else ""),
                    "on": shown is not None and p.position == shown.position,
                    "enabled": not sale_problem and not blocked(p, self._name(p.method)),
                }
                for p in payments[self.page * ROWS : (self.page + 1) * ROWS]
            ],
            "page": self.page,
            "pages": max((len(payments) - 1) // ROWS + 1, 1),
            "targets": [
                {"key": key, "name": name, "on": key == self.method}
                for key, name in (self._targets(shown) if shown and not problem else [])
            ],
            "reasons": list(REASONS),
            "reason": self.reason,
            "preview": preview,
            "notes": " ".join(notes),
            "problem": problem,
            "cashNote": self._cash_missing(shown) if shown and not problem else "",
            "history": [self._line(made) for made in history[history_page * HISTORY : (history_page + 1) * HISTORY]],
            "historyPage": history_page,
            "historyPages": history_pages,
            "ready": bool(self.question()),
            "done": self.done,
        }
