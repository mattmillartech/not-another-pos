"""Record corrections of the way a saved sale was paid, and read them back. Rows are only ever added."""

from __future__ import annotations

from dataclasses import dataclass

from ..domain.corrections import Standing, blocked, corrected_amount, refused_target
from ..domain.payouts import tidy
from .database import transaction
from .store import ROUNDING, Store

REASON_LENGTH = 60


@dataclass(frozen=True)
class Correction:
    """One correction as it was recorded."""

    id: int
    at: str
    sale: int
    position: int
    old_method: str
    old_amount: int
    new_method: str
    new_amount: int
    reason: str
    clerk: str  # who was at the till
    authorised_by: str  # the admin whose passcode allowed it


COLUMNS = (
    "c.id, c.at, c.sale_id, c.position, c.old_method, c.old_amount, c.new_method, c.new_amount, c.reason,"
    " c.clerk, c.authorised_by"
)


class CorrectionStore:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    def standing(self, number: int) -> list[Standing]:
        """The payments on a sale as they stand now, in the order they were taken."""
        rows = self.db.execute(
            "SELECT position, method, applied, received, denomination, restricted, same_form, gives_change,"
            " correction FROM standing_payment WHERE sale_id = ? ORDER BY position",
            (number,),
        )
        return [
            Standing(position, method, amount, received, face, bool(one), bool(two), bool(three), correction)
            for position, method, amount, received, face, one, two, three, correction in rows
        ]

    def history(self, number: int) -> list[Correction]:
        """Every correction made to this sale, oldest first."""
        rows = self.db.execute(
            f"SELECT {COLUMNS} FROM payment_correction c WHERE c.sale_id = ? ORDER BY c.id", (number,)
        )
        return [Correction(*row) for row in rows]

    def check(self, number: int) -> None:
        """Refuse a sale that nothing can be corrected on."""
        if not self.db.execute("SELECT 1 FROM sale WHERE id = ?", (number,)).fetchone():
            raise ValueError(
                f"There is no saved sale {number}. An unfinished checkout is not a sale yet: use Reverse payment."
            )
        if self.db.execute("SELECT 1 FROM refund WHERE sale_id = ?", (number,)).fetchone():
            raise ValueError("This sale has a refund, which went back by the way it was paid, so it stays as it is.")

    def closed(self, number: int) -> bool:
        """Whether the day this sale was made in has been closed."""
        row = self.db.execute("SELECT coalesce(max(last_sale), 0) FROM day_close").fetchone()
        return number <= int(row[0])

    def cash_step(self, number: int) -> int:
        """The smallest coin in use when this sale was made."""
        row = self.db.execute("SELECT cash_step FROM sale WHERE id = ?", (number,)).fetchone()
        return int(row[0]) if row else 1

    def _name(self, method: str) -> str:
        row = self.db.execute("SELECT name FROM payment_method WHERE key = ?", (method,)).fetchone()
        return str(row[0]) if row else method

    def amount_as(self, number: int, payment: Standing, method: str) -> int:
        """What the payment would come to in `method`, or why it cannot be put that way."""
        self.check(number)
        if problem := blocked(payment, self._name(payment.method)):
            raise ValueError(problem)
        held = self.standing(number)
        rounding, step = self.db.execute(f"SELECT {ROUNDING}, cash_step FROM sale WHERE id = ?", (number,)).fetchone()
        last = bool(held) and payment.position == held[-1].position
        rules = next((m.rules for m in self.store.methods() if m.key == method and m.active), None)
        if problem := refused_target(method, rules, self._name(method), held, payment, last, step):
            raise ValueError(problem)
        if method == payment.method:
            raise ValueError("That payment is already recorded that way.")
        return corrected_amount(payment.amount, method, last, rounding, step)

    def correct(
        self,
        request: str,
        number: int,
        shown: Standing,
        method: str,
        reason: str,
        clerk: str,
        authorised_by: str,
    ) -> bool:
        """Record that a payment was really made in `method`, and say whether that is new.

        `shown` is the payment as the admin saw it. If it has changed since, nothing is written.
        Repeating a request writes nothing.
        """
        reason = tidy(reason)
        if not reason or len(reason) > REASON_LENGTH:
            raise ValueError(f"A correction needs a reason of {REASON_LENGTH} letters or fewer.")
        if not clerk or not authorised_by:
            raise ValueError("A correction needs who made it and the admin who allowed it.")
        with transaction(self.db):
            found = self.db.execute(
                "SELECT sale_id, position, new_method FROM payment_correction WHERE request = ?", (request,)
            ).fetchone()
            if found:
                if tuple(found) != (number, shown.position, method):
                    raise ValueError("that request already recorded something else")
                return False
            self.check(number)
            payment = next((p for p in self.standing(number) if p.position == shown.position), None)
            if payment != shown:
                raise ValueError("That payment has changed since it was shown; look at it again.")
            amount = self.amount_as(number, payment, method)
            self.db.execute(
                "INSERT INTO payment_correction (request, at, sale_id, position, previous, old_method, old_amount,"
                " new_method, new_amount, reason, clerk, authorised_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (request, self.store.clock(), number, payment.position, payment.correction or None, payment.method,
                 payment.amount, method, amount, reason, clerk, authorised_by),
            )  # fmt: skip
        return True
