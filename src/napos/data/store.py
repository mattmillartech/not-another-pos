"""Save and load the catalogue, sales, refunds and stock."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from ..domain.money import round_cash
from ..domain.refunds import Method, MethodReturn, Plan, Refunded, SoldLine, Tender, plan_refund
from ..domain.sale import Product, Sale
from .database import Connection, transaction

CASH = Method("Cash")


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


class Store:
    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    # ----- catalogue and stock -----

    def put_product(self, product: Product) -> None:
        """Add or change a product. Stock is changed only by movements."""
        self.db.execute(
            "INSERT INTO product (key, name, price, category, weighed, unit, counted, voucher_ok)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET name = excluded.name,"
            " price = excluded.price, category = excluded.category, weighed = excluded.weighed,"
            " unit = excluded.unit, counted = excluded.counted, voucher_ok = excluded.voucher_ok",
            (
                product.key,
                product.name,
                product.price,
                product.category,
                product.weighed,
                product.unit,
                product.stock is not None,
                product.voucher_ok,
            ),
        )

    def products(self) -> list[Product]:
        rows = self.db.execute(
            "SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.voucher_ok,"
            " (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " FROM product p ORDER BY p.rowid"
        ).fetchall()
        return [
            Product(key, name, price, category, bool(weighed), unit, count if counted else None, bool(voucher))
            for key, name, price, category, weighed, unit, counted, voucher, count in rows
        ]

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

    def _movement(self, key: str, kind: str, quantity: int, sale_id: int | None, note: str = "") -> None:
        self.db.execute(
            "INSERT INTO stock_movement (product_key, at, kind, quantity, sale_id, note) VALUES (?, ?, ?, ?, ?, ?)",
            (key, self.clock(), kind, quantity, sale_id, note),
        )

    def _counted(self, key: str) -> bool:
        row = self.db.execute("SELECT counted FROM product WHERE key = ?", (key,)).fetchone()
        return bool(row and row[0])

    # ----- sales -----

    def save_sale(self, checkout: str, clerk: str, sale: Sale, methods: dict[str, Method]) -> int:
        """Save a completed sale once and return its receipt number.

        Saving the same checkout again returns the first receipt number and
        writes nothing.
        """
        if not sale.complete:
            raise ValueError("the sale is not paid")
        with transaction(self.db):
            found = self.db.execute("SELECT id FROM sale WHERE checkout = ?", (checkout,)).fetchone()
            if found:
                return int(found[0])
            number = self.db.execute(
                "INSERT INTO sale (checkout, at, clerk, total, rounding) VALUES (?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, sale.total, sale.rounding),
            ).lastrowid
            for position, line in enumerate(sale.lines):
                p = line.product
                self.db.execute(
                    "INSERT INTO sale_line VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, p.key, p.name, p.price, p.unit, line.quantity, line.total,
                     line.typed_weight, p.voucher_ok),
                )  # fmt: skip
                if self._counted(p.key):
                    self._movement(p.key, "sold", -line.quantity, number)
            for position, payment in enumerate(sale.payments):
                method = methods.get(payment.method, Method(payment.method))
                count = payment.received // method.denomination if method.denomination else 0
                self.db.execute(
                    "INSERT INTO payment VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, method.key, payment.applied, payment.received, count,
                     method.denomination, method.restricted, method.same_form),
                )  # fmt: skip
        return int(number)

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
            "SELECT method, applied, vouchers, denomination, restricted, same_form FROM payment"
            " WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tenders = [
            Tender(Method(key, denomination, bool(restricted), bool(same_form)), applied, vouchers)
            for key, applied, vouchers, denomination, restricted, same_form in tender_rows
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
        for refund_id, money in self.db.execute(
            "SELECT id, money FROM refund WHERE sale_id = ? ORDER BY id", (number,)
        ).fetchall():
            parts = self.db.execute(
                "SELECT method, amount, vouchers, forfeited FROM refund_method WHERE refund_id = ?", (refund_id,)
            ).fetchall()
            refunds.append(Refunded(money, tuple(MethodReturn(*part) for part in parts)))
        return PastSale(lines, [r[2] for r in rows], [r[1] for r in rows], tenders, refunds, sale[0])

    # ----- refunds -----

    def plan(self, number: int, quantities: list[int]) -> Plan:
        past = self.past_sale(number)
        return plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)

    def save_refund(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        quantities: list[int],
        choice: int,
        restock: frozenset[int] = frozenset(),
        cash_step: int = 1,
    ) -> int:
        """Save a refund and return the money to hand over, cash rounded.

        The plan is worked out again inside the write, so a refund made meanwhile
        is taken into account. Repeating a request writes nothing.
        """
        if not reason.strip():
            raise ValueError("a refund needs a reason")
        with transaction(self.db):
            found = self.db.execute("SELECT money_paid FROM refund WHERE request = ?", (request,)).fetchone()
            if found:
                return int(found[0])
            past = self.past_sale(number)
            plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
            if not plan.amount:
                raise ValueError("nothing is being returned")
            chosen = plan.choices[choice]
            paid = round_cash(chosen.money, cash_step)
            refund_id = self.db.execute(
                "INSERT INTO refund (request, sale_id, at, clerk, reason, money, money_paid)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (request, number, self.clock(), clerk, reason, chosen.money, paid),
            ).lastrowid
            for position, (quantity, amount) in enumerate(zip(quantities, plan.line_amounts)):
                if not quantity:
                    continue
                self.db.execute("INSERT INTO refund_line VALUES (?, ?, ?, ?)", (refund_id, position, quantity, amount))
                if position in restock and self._counted(past.keys[position]):
                    self._movement(past.keys[position], "returned", quantity, number)
            for part in chosen.methods:
                self.db.execute(
                    "INSERT INTO refund_method VALUES (?, ?, ?, ?, ?)",
                    (refund_id, part.key, part.amount, part.vouchers, part.forfeited),
                )
        return paid
