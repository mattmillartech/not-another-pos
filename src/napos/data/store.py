"""Save and load the catalogue, sales, refunds and stock."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from ..domain.access import Person
from ..domain.discount import Discount
from ..domain.money import round_cash
from ..domain.refunds import CARDS, INVOICE, Choice, Method, MethodReturn, Plan, Refunded, SoldLine, Tender, plan_refund
from ..domain.refunds import CASH as CASH_KEY
from ..domain.sale import Line, Payment, Product, Sale
from ..domain.tax import TaxRate, TaxSettings
from .database import Connection, transaction


class RefundChanged(ValueError):
    """The sale changed since the clerk saw the refund; show it again."""


@dataclass(frozen=True)
class Back:
    """One amount to give back other than cash or vouchers."""

    method: str
    amount: int
    payment: int  # which payment on the sale, counting from 0
    originally: int  # what that payment covered, so the clerk can tell two cards apart


@dataclass(frozen=True)
class Handover:
    """What the clerk hands back or keys in for one refund."""

    cash: int  # already rounded
    other: tuple[Back, ...]  # card refunds (one per card), invoice reduction, gift value
    vouchers: int
    forfeited: int


@dataclass(frozen=True)
class Quote:
    """One way to make a refund, exactly as the clerk is shown and confirms it."""

    quantities: tuple[int, ...]
    choice: Choice
    handover: Handover


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class PastSale:
    lines: list[SoldLine]
    names: list[str]
    keys: list[str]
    tenders: list[Tender]
    refunds: list[Refunded]
    rounding: int


@dataclass(frozen=True)
class PendingCheckout:
    """An unresolved checkout persisted before external terminal action or after partial tenders."""

    checkout: str
    clerk: str
    sale: Sale


class Store:
    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    # ----- catalogue and stock -----

    def put_product(self, product: Product) -> None:
        """Add or change a product. Stock is changed only by movements."""
        with transaction(self.db):
            self._put_product(product)

    def code_tries(self) -> tuple[int, float, float]:
        """Wrong discount codes so far, when the next may be tried, and when the last was."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'codes.tries'").fetchone()
        if not row:
            return 0, 0.0, 0.0
        count, until, last = json.loads(row[0])
        return count, until, last

    def put_code_tries(self, count: int, until: float, last: float) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('codes.tries', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (json.dumps([count, until, last]),),
            )

    def discount_codes(self) -> dict[str, Discount]:
        rows = self.db.execute("SELECT code, points, amount FROM discount_code ORDER BY rowid")
        return {code: Discount(f"Code {code}", points, amount) for code, points, amount in rows}

    def put_discount_code(self, code: str, discount: Discount) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO discount_code VALUES (?, ?, ?) ON CONFLICT(code) DO UPDATE SET"
                " points = excluded.points, amount = excluded.amount",
                (code, discount.points, discount.amount),
            )

    def remove_discount_code(self, code: str) -> None:
        with transaction(self.db):
            self.db.execute("DELETE FROM discount_code WHERE code = ?", (code,))

    def people(self) -> list[Person]:
        rows = self.db.execute("SELECT name, admin, passcode, failures, locked_until FROM person ORDER BY rowid")
        return [Person(name, bool(admin), passcode, failures, until) for name, admin, passcode, failures, until in rows]

    def put_people(self, people: Iterable[Person]) -> None:
        with transaction(self.db):
            for person in people:
                self.db.execute(
                    "INSERT INTO person VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET admin = excluded.admin,"
                    " passcode = excluded.passcode, failures = excluded.failures, locked_until = excluded.locked_until",
                    (person.name, person.admin, person.passcode, person.failures, person.locked_until),
                )

    def initialised(self) -> bool:
        return self.db.execute("SELECT 1 FROM setting WHERE name = 'setup.done'").fetchone() is not None

    def initialise(self, products: Iterable[Product], tax: TaxSettings) -> None:
        """Fill a new database with its first products and settings, all or nothing."""
        with transaction(self.db):
            self._put_tax_settings(tax)
            for product in products:
                self._put_product(product)
            self.db.execute("INSERT INTO setting VALUES ('setup.done', '1')")

    def _put_product(self, product: Product) -> None:
        was_counted = self._counted(product.key)
        known = "SELECT 1 FROM tax_rate WHERE key = ?"
        if product.tax not in ("", "none") and not self.db.execute(known, (product.tax,)).fetchone():
            raise ValueError(f"there is no tax rate called {product.tax!r}")
        self.db.execute(
            "INSERT INTO product (key, name, price, category, weighed, unit, counted, voucher_ok, tax, hidden)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET name = excluded.name,"
            " price = excluded.price, category = excluded.category, weighed = excluded.weighed,"
            " unit = excluded.unit, counted = excluded.counted, voucher_ok = excluded.voucher_ok,"
            " tax = excluded.tax, hidden = excluded.hidden",
            (
                product.key,
                product.name,
                product.price,
                product.category,
                product.weighed,
                product.unit,
                product.stock is not None,
                product.voucher_ok,
                product.tax,
                product.hidden,
            ),
        )
        # Counting starts, or starts again, from the count given now: sales made
        # while it was off left no movement.
        if product.stock is not None and not was_counted:
            opening = product.stock - self.stock(product.key)
            if opening:
                self._movement(product.key, "corrected", opening, None, "opening count")

    def products(self, keys: Iterable[str] | None = None) -> list[Product]:
        params: tuple[str, ...] = ()
        where = ""
        if keys is not None:
            wanted = tuple(dict.fromkeys(keys))
            if not wanted:
                return []
            where = f" WHERE p.key IN ({', '.join('?' for _ in wanted)})"
            params = wanted
        rows = self.db.execute(
            "SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.voucher_ok, p.tax, p.hidden,"
            " CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END"
            f" FROM product p{where} ORDER BY p.rowid",
            params,
        ).fetchall()
        return [
            Product(
                key, name, price, category, bool(weighed), unit, count if counted else None, bool(voucher), tax,
                bool(hidden),
            )
            for key, name, price, category, weighed, unit, counted, voucher, tax, hidden, count in rows
        ]

    # ----- tax -----

    def put_tax_settings(self, settings: TaxSettings) -> None:
        """Replace the till's tax settings. Saved sales keep the tax they were made with."""
        with transaction(self.db):
            self._put_tax_settings(settings)

    def _put_tax_settings(self, settings: TaxSettings) -> None:
            keys = {rate.key for rate in settings.rates}
            used = self.db.execute("SELECT DISTINCT tax FROM product WHERE tax NOT IN ('', 'none')").fetchall()
            missing = {row[0] for row in used} | ({settings.default} - {""})
            if missing - keys:
                raise ValueError(f"tax rates still in use: {sorted(missing - keys)}")
            self.db.execute("DELETE FROM tax_rate")
            for rate in settings.rates:
                self.db.execute("INSERT INTO tax_rate VALUES (?, ?, ?)", (rate.key, rate.name, rate.points))
            for name, value in (
                ("tax.enabled", str(int(settings.enabled))),
                ("tax.included", str(int(settings.included))),
                ("tax.default", settings.default),
            ):
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (name, value))

    def tax_settings(self) -> TaxSettings:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'tax.%'").fetchall())
        rates = self.db.execute("SELECT key, name, points FROM tax_rate ORDER BY rowid").fetchall()
        return TaxSettings(
            enabled=values.get("tax.enabled") == "1",
            included=values.get("tax.included") == "1",
            rates=tuple(TaxRate(*rate) for rate in rates),
            default=values.get("tax.default", ""),
        )

    def stock(self, key: str) -> int:
        row = self.db.execute("SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?", (key,))
        return int(row.fetchone()[0])

    def move_stock(self, key: str, kind: str, quantity: int, note: str = "") -> None:
        """Record stock received or thrown out, or a correction."""
        if kind not in ("received", "corrected", "thrown out"):
            raise ValueError(kind)
        if (kind == "received" and quantity <= 0) or (kind == "thrown out" and quantity >= 0):
            raise ValueError("the sign does not match the kind of movement")
        self._movement(key, kind, quantity, None, note)

    def correct_stock(self, key: str, counted: int) -> None:
        """Bring a counted product's stock to what was counted on the shelf."""
        with transaction(self.db):
            difference = counted - self.stock(key)
            if difference and self._counted(key):
                self._movement(key, "corrected", difference, None, "counted")

    def _movement(self, key: str, kind: str, quantity: int, sale_id: int | None, note: str = "") -> None:
        self.db.execute(
            "INSERT INTO stock_movement (product_key, at, kind, quantity, sale_id, note) VALUES (?, ?, ?, ?, ?, ?)",
            (key, self.clock(), kind, quantity, sale_id, note),
        )

    def _counted(self, key: str) -> bool:
        row = self.db.execute("SELECT counted FROM product WHERE key = ?", (key,)).fetchone()
        return bool(row and row[0])

    # ----- pending checkouts -----

    def save_pending(self, checkout: str, clerk: str, sale: Sale) -> None:
        """Persist a frozen basket, taken partial tenders, and any pending card attempt atomically."""
        if not sale.lines:
            raise ValueError("cannot save an empty pending checkout")
        if not sale.frozen:
            raise ValueError("checkout has no taken or pending payments")
        discount = sale.discount
        with transaction(self.db):
            self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))
            self.db.execute(
                "INSERT INTO pending_checkout (checkout, at, clerk, total, rounding, discount,"
                " discount_label, discount_points, discount_amount, cash_step)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    checkout,
                    self.clock(),
                    clerk,
                    sale.total,
                    sale.rounding,
                    sale.discount_total,
                    discount.label if discount else "",
                    discount.points if discount else 0,
                    discount.amount if discount else 0,
                    sale.cash_step,
                ),
            )
            for position, line in enumerate(sale.priced()):
                p = line.product
                self.db.execute(
                    "INSERT INTO pending_line (checkout, position, product_key, name, price, category,"
                    " weighed, unit, quantity, net, typed_weight, voucher_ok, tax_points, tax,"
                    " tax_included, discount) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        checkout,
                        position,
                        p.key,
                        p.name,
                        p.price,
                        p.category,
                        int(p.weighed),
                        p.unit,
                        line.quantity,
                        line.gross,
                        int(line.typed_weight),
                        int(p.voucher_ok),
                        line.tax_points,
                        line.tax,
                        int(line.tax_included),
                        line.off,
                    ),
                )
            entries: list[tuple[Payment, int]] = [(payment, 0) for payment in sale.payments]
            if sale.pending is not None:
                entries.append((sale.pending, 1))
            for position, (payment, is_pending) in enumerate(entries):
                method = payment.rules
                if method is None:
                    raise ValueError("a payment has no method rules")
                count = payment.received // method.denomination if method.denomination else 0
                self.db.execute(
                    "INSERT INTO pending_payment (checkout, position, method, applied, received,"
                    " vouchers, denomination, restricted, same_form, pending)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        checkout,
                        position,
                        method.key,
                        payment.applied,
                        payment.received,
                        count,
                        method.denomination,
                        int(method.restricted),
                        int(method.same_form),
                        is_pending,
                    ),
                )

    def delete_pending(self, checkout: str) -> None:
        """Remove a pending checkout once it no longer has taken or pending tenders."""
        with transaction(self.db):
            self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))

    def pending_checkouts(self, tax: TaxSettings, methods: dict[str, Method]) -> list[PendingCheckout]:
        """Return any unresolved checkouts in the order they were saved."""
        rows = self.db.execute(
            "SELECT checkout, clerk, rounding, discount_label, discount_points, discount_amount, cash_step"
            " FROM pending_checkout ORDER BY rowid"
        ).fetchall()
        found: list[PendingCheckout] = []
        for checkout, clerk, rounding, label, points, amount, cash_step in rows:
            line_rows = self.db.execute(
                "SELECT product_key, name, price, category, weighed, unit, quantity, typed_weight,"
                " voucher_ok, tax_points, tax_included, discount"
                " FROM pending_line WHERE checkout = ? ORDER BY position",
                (checkout,),
            ).fetchall()
            lines = [
                Line(
                    Product(
                        product_key,
                        name,
                        price,
                        category,
                        bool(weighed),
                        unit,
                        None,
                        bool(voucher_ok),
                    ),
                    quantity,
                    bool(typed_weight),
                    tax_points,
                    bool(tax_included),
                    off,
                )
                for (
                    product_key,
                    name,
                    price,
                    category,
                    weighed,
                    unit,
                    quantity,
                    typed_weight,
                    voucher_ok,
                    tax_points,
                    tax_included,
                    off,
                ) in line_rows
            ]
            payment_rows = self.db.execute(
                "SELECT method, applied, received, denomination, restricted, same_form, pending"
                " FROM pending_payment WHERE checkout = ? ORDER BY position",
                (checkout,),
            ).fetchall()
            payments: list[Payment] = []
            pending: Payment | None = None
            for method_key, applied, received, denomination, restricted, same_form, is_pending in payment_rows:
                rules = Method(method_key, denomination, bool(restricted), bool(same_form))
                payment = Payment(method_key, applied, received, rules)
                if is_pending:
                    pending = payment
                else:
                    payments.append(payment)
            discount = Discount(label or "Discount", points, amount) if (points or amount) else None
            sale = Sale(
                cash_step=cash_step,
                tax=tax,
                lines=lines,
                payments=payments,
                rounding=rounding,
                pending=pending,
                methods=methods,
                discount=discount,
            )
            found.append(PendingCheckout(checkout, clerk, sale))
        return found

    # ----- sales -----

    def save_sale(self, checkout: str, clerk: str, sale: Sale) -> int:
        """Save a completed sale once and return its receipt number.

        Saving the same checkout again returns the first receipt number and
        writes nothing. Any matching pending checkout is deleted in the same
        transaction.
        """
        if not sale.complete:
            raise ValueError("the sale is not paid")
        with transaction(self.db):
            found = self.db.execute("SELECT id FROM sale WHERE checkout = ?", (checkout,)).fetchone()
            if found:
                self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))
                return int(found[0])
            number = self.db.execute(
                "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, sale.total, sale.rounding, sale.discount_total,
                 sale.discount.label if sale.discount and sale.discount_total else ""),
            ).lastrowid  # fmt: skip
            for position, line in enumerate(sale.priced()):
                p = line.product
                self.db.execute(
                    "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                    " typed_weight, voucher_ok, tax_points, tax, tax_included, discount)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, p.key, p.name, p.price, p.unit, line.quantity, line.gross,
                     line.typed_weight, p.voucher_ok, line.tax_points, line.tax, line.tax_included, line.off),
                )  # fmt: skip
                if self._counted(p.key):
                    self._movement(p.key, "sold", -line.quantity, number)
            for position, payment in enumerate(sale.payments):
                method = payment.rules
                if method is None:  # every payment taken by Sale carries its rules
                    raise ValueError("a payment has no method rules")
                count = payment.received // method.denomination if method.denomination else 0
                self.db.execute(
                    "INSERT INTO payment VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, method.key, payment.applied, payment.received, count,
                     method.denomination, method.restricted, method.same_form),
                )  # fmt: skip
            self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))
        return int(number)

    def sale_count(self) -> int:
        return int(self.db.execute("SELECT count(*) FROM sale").fetchone()[0])

    def recent_sales(self, limit: int, offset: int = 0) -> list[tuple[int, str, str, int, int]]:
        """Newest first: receipt number, time, clerk, total and how many refunds it has."""
        rows = self.db.execute(
            "SELECT s.id, s.at, s.clerk, s.total, (SELECT count(*) FROM refund r WHERE r.sale_id = s.id)"
            " FROM sale s ORDER BY s.id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [(int(n), at, clerk, int(total), int(refunds)) for n, at, clerk, total, refunds in rows]

    def past_sale(self, number: int) -> PastSale:
        sale = self.db.execute("SELECT rounding FROM sale WHERE id = ?", (number,)).fetchone()
        if not sale:
            raise KeyError(number)
        rows = self.db.execute(
            "SELECT position, product_key, name, net, quantity, voucher_ok FROM sale_line"
            " WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tender_rows = self.db.execute(
            "SELECT method, applied, vouchers, denomination, restricted, same_form, position FROM payment"
            " WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tenders = [
            Tender(Method(key, denomination, bool(restricted), bool(same_form)), applied, vouchers, position)
            for key, applied, vouchers, denomination, restricted, same_form, position in tender_rows
        ]
        marked = frozenset(t.method.key for t in tenders if t.method.restricted)
        lines = []
        for position, _, _, net, quantity, voucher_ok in rows:
            returned, amount = self.db.execute(
                "SELECT coalesce(sum(l.quantity), 0), coalesce(sum(l.amount), 0) FROM refund_line l"
                " JOIN refund r ON r.id = l.refund_id WHERE r.sale_id = ? AND l.position = ?",
                (number, position),
            ).fetchone()
            lines.append(SoldLine(net, quantity, marked if voucher_ok else frozenset(), returned, amount))
        refunds = []
        for (refund_id,) in self.db.execute(
            "SELECT id FROM refund WHERE sale_id = ? ORDER BY id", (number,)
        ).fetchall():
            parts: dict[int, list[MethodReturn]] = {0: [], 1: []}
            for method, held, amount_back, vouchers, forfeited, payment in self.db.execute(
                "SELECT method, held, amount, vouchers, forfeited, payment FROM refund_method WHERE refund_id = ?",
                (refund_id,),
            ).fetchall():
                parts[held].append(MethodReturn(method, amount_back, vouchers, forfeited, payment))
            refunds.append(Refunded(tuple(parts[0]), tuple(parts[1])))
        return PastSale(lines, [r[2] for r in rows], [r[1] for r in rows], tenders, refunds, sale[0])

    # ----- refunds -----

    def _tax_back(self, number: int, position: int, line: SoldLine, quantity: int) -> int:
        """Tax reversed with this return, cumulatively so a full return reverses every cent."""
        tax = self.db.execute(
            "SELECT tax FROM sale_line WHERE sale_id = ? AND position = ?", (number, position)
        ).fetchone()[0]
        already = self.db.execute(
            "SELECT coalesce(sum(l.tax), 0) FROM refund_line l JOIN refund r ON r.id = l.refund_id"
            " WHERE r.sale_id = ? AND l.position = ?",
            (number, position),
        ).fetchone()[0]
        after = line.returned + quantity
        return int((tax * after * 2 + line.quantity) // (line.quantity * 2) - already)

    def plan(self, number: int, quantities: list[int]) -> Plan:
        past = self.past_sale(number)
        return plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)

    def quotes(
        self, number: int, quantities: list[int], cash_step: int = 1, cash_instead_of_card: bool = False
    ) -> list[Quote]:
        """What would be handed back, for the review screen. The usual way first."""
        return [
            Quote(tuple(quantities), choice, self._hand(number, choice, cash_step, cash_instead_of_card))
            for choice in self.plan(number, quantities).choices
        ]

    @staticmethod
    def _given_by(method: str, cash_instead_of_card: bool) -> str:
        if method == INVOICE or (method in CARDS and not cash_instead_of_card):
            return method
        return CASH_KEY

    def _hand(self, number: int, choice: Choice, cash_step: int, cash_instead_of_card: bool) -> Handover:
        cash_before, paid_before = self.db.execute(
            "SELECT coalesce(sum(m.amount), 0),"
            " (SELECT coalesce(sum(money_paid), 0) FROM refund WHERE sale_id = ?)"
            " FROM refund_method m JOIN refund r ON r.id = m.refund_id"
            " WHERE r.sale_id = ? AND m.held = 0 AND m.given_by = ?",
            (number, number, CASH_KEY),
        ).fetchone()
        tenders = self.db.execute(
            "SELECT position, method, applied FROM payment WHERE sale_id = ? ORDER BY position", (number,)
        ).fetchall()

        def back(method: str, amount: int, payment: int) -> Back:
            mine = [(position, applied) for position, key, applied in tenders if key == method]
            position = payment if method in CARDS else mine[0][0]
            originally = sum(applied for p, applied in mine if method not in CARDS or p == position)
            return Back(method, amount, position, originally)

        cash_now = 0
        other: list[Back] = []
        for part in choice.money_parts:
            by = self._given_by(part.key, cash_instead_of_card)
            if by == CASH_KEY:
                cash_now += part.amount
            else:
                other.append(back(by, part.amount, part.payment))
        other += [back(part.key, part.amount, 0) for part in choice.methods if part.amount and not part.vouchers]
        # Rounded on the running total for the sale, less what has already been handed over.
        cash = max(0, round_cash(cash_before + cash_now, cash_step) - paid_before) if cash_now else 0
        return Handover(cash, tuple(other), choice.vouchers, choice.forfeited)

    def save_refund(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        confirmed: Quote,
        restock: frozenset[int] = frozenset(),
        cash_step: int = 1,
        cash_instead_of_card: bool = False,
    ) -> Handover:
        """Save the refund the clerk confirmed and return what was handed back.

        The quote is worked out again inside the write. If it is no longer the
        same, nothing is saved. Repeating a request writes nothing.
        """
        if not reason.strip():
            raise ValueError("a refund needs a reason")
        quantities = list(confirmed.quantities)
        with transaction(self.db):
            found = self.db.execute("SELECT handover FROM refund WHERE request = ?", (request,)).fetchone()
            if found:
                return _handover_from(found[0])
            if not any(quantities):
                raise ValueError("nothing is being returned")
            past = self.past_sale(number)
            sold = [line.quantity for line in past.lines]
            if len(quantities) != len(sold) or any(not 0 <= q <= s for q, s in zip(quantities, sold)):
                raise ValueError("those quantities are not on this sale")
            try:
                plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
            except ValueError as error:  # it could be quoted before, so something has changed since
                raise RefundChanged("this sale has changed; look at the refund again") from error
            if confirmed.choice not in plan.choices:
                raise RefundChanged("this sale has changed; look at the refund again")
            handover = self._hand(number, confirmed.choice, cash_step, cash_instead_of_card)
            if handover != confirmed.handover:
                raise RefundChanged("the amounts have changed; look at the refund again")

            refund_id = self.db.execute(
                "INSERT INTO refund (request, sale_id, at, clerk, reason, money, money_paid, handover)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (request, number, self.clock(), clerk, reason, confirmed.choice.money, handover.cash,
                 _handover_text(handover)),
            ).lastrowid  # fmt: skip
            for position, (quantity, amount) in enumerate(zip(quantities, plan.line_amounts)):
                if not quantity:
                    continue
                tax = self._tax_back(number, position, past.lines[position], quantity)
                self.db.execute(
                    "INSERT INTO refund_line VALUES (?, ?, ?, ?, ?)", (refund_id, position, quantity, amount, tax)
                )
                if position in restock and self._counted(past.keys[position]):
                    self._movement(past.keys[position], "returned", quantity, number)
            rows = [(part, 1, part.key) for part in confirmed.choice.methods]
            rows += [(part, 0, self._given_by(part.key, cash_instead_of_card)) for part in confirmed.choice.money_parts]
            for part, held, by in rows:
                self.db.execute(
                    "INSERT INTO refund_method VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, part.key, held, part.amount, part.vouchers, part.forfeited, by, part.payment),
                )
        return handover


def _handover_text(handover: Handover) -> str:
    other = [[b.method, b.amount, b.payment, b.originally] for b in handover.other]
    return json.dumps([handover.cash, other, handover.vouchers, handover.forfeited])


def _handover_from(text: str) -> Handover:
    cash, other, vouchers, forfeited = json.loads(text)
    return Handover(cash, tuple(Back(*entry) for entry in other), vouchers, forfeited)
