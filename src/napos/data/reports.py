"""Read what reports are made of, and keep the layouts the owner has saved."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache

from ..domain.money import line_total
from ..domain.payouts import Payout
from ..domain.refunds import CASH
from ..domain.reports import Corrected, Entry, Layout, Payments, SalesBucket, VoucherEntry, Way, returned, sold
from .database import transaction
from .payouts import COLUMNS as PAYOUT_COLUMNS
from .store import CHANGE, Store


@lru_cache(maxsize=4096)
def local(at: str) -> datetime:
    """A saved time by this computer's clock."""
    return datetime.fromisoformat(at).astimezone()


@dataclass(frozen=True)
class Close:
    """How far one day close reached into each ledger."""

    at: str = ""
    sale: int = 0
    refund: int = 0
    payout: int = 0
    invoice_payment: int = 0
    payment_correction: int = 0


@dataclass(frozen=True)
class CloseRecord:
    """One recorded day close from the append-only day_close table."""

    id: int
    at: str
    closed_by: str
    opening_float: int
    cash_sales: int
    cash_refunds: int
    top_ups: int
    drops: int
    payouts: int
    invoice_cash: int
    expected: int
    counted: int
    cash_corrections: int = 0  # corrections of its own sales, which its expected cash took in

    @property
    def difference(self) -> int:
        return self.counted - self.expected


@dataclass(frozen=True)
class Reach:
    """Which records a report takes in: those of some seconds, or those between two closes.

    The second kind goes by number, as the day close does, so the two always agree.
    """

    seconds: tuple[int, int] | None = None
    after: Close = Close()
    upto: Close | None = None  # None: everything since

    def rows(self, table: str, alias: str) -> tuple[str, tuple[int, ...]]:
        """The condition on a ledger table that a close keeps its place in."""
        if self.seconds:
            return _between(alias), self.seconds
        after = getattr(self.after, table)
        if self.upto is None:
            return f"{alias}.id > ?", (after,)
        return f"{alias}.id > ? AND {alias}.id <= ?", (after, getattr(self.upto, table))

    def times(self, alias: str) -> tuple[str, tuple[int, ...]]:
        """The condition on a table the close keeps no place in."""
        if self.seconds:
            return _between(alias), self.seconds
        first = int(local(self.after.at).timestamp()) if self.after.at else 0
        last = int(local(self.upto.at).timestamp()) if self.upto else 1 << 40
        return _between(alias), (first, last)


def _between(alias: str) -> str:
    # Seconds rather than text, so that the offset a time was written with does not matter.
    seconds = f"CAST(strftime('%s', {alias}.at) AS INTEGER)"
    return f"{seconds} >= ? AND {seconds} < ?"


# Exact 64-bit integer halves-up formulas matching domain.money.line_total and domain.tax.tax_on.
_SHELF = "((l.price * l.quantity + 500) / 1000)"
_GROSS = (
    f"CASE WHEN l.tax_included THEN ({_SHELF} * 20000 + (10000 + l.tax_points)) / ((10000 + l.tax_points) * 2)"
    f" ELSE {_SHELF} END"
)
_UNIT = "CASE WHEN l.gross_weight > 0 THEN l.unit ELSE '' END"
_TYPED = "CASE WHEN l.gross_weight > 0 AND l.typed_weight THEN 1 ELSE 0 END"

# Per-grouping SQL key expressions for 3-column GROUP BY (key, unit, typed).
# NULL marks custom amounts for category/supplier; text is grouped verbatim and folded with str.casefold() in Python.
_SINGLE_KEY_SQL: dict[str, tuple[str, str, bool]] = {
    "category": (
        "CASE WHEN l.product_key = '' THEN NULL ELSE l.category END",
        "CASE WHEN l.product_key = '' THEN NULL ELSE l.category END",
        True,
    ),
    "supplier": (
        "CASE WHEN l.product_key = '' THEN NULL ELSE l.supplier END",
        "CASE WHEN l.product_key = '' THEN NULL ELSE l.supplier END",
        True,
    ),
    "day": ("date(s.at, 'localtime')", "date(r.at, 'localtime')", False),
    "clerk": ("s.clerk", "r.clerk", True),
}


class ReportStore:
    def __init__(self, store: Store) -> None:
        self.db = store.db

    # ----- the days that were closed -----

    def closes(self) -> int:
        return int(self.db.execute("SELECT count(*) FROM day_close").fetchone()[0])

    def close_history(self) -> list[CloseRecord]:
        """All recorded day closes, newest first."""
        rows = self.db.execute(
            "SELECT id, at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
            " payouts, invoice_cash, expected, counted, cash_corrections FROM day_close ORDER BY id DESC"
        ).fetchall()
        return [CloseRecord(*row) for row in rows]

    def close_record(self, close_id: int) -> CloseRecord | None:
        """One recorded day close by id, or None if not found."""
        row = self.db.execute(
            "SELECT id, at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
            " payouts, invoice_cash, expected, counted, cash_corrections FROM day_close WHERE id = ?",
            (close_id,),
        ).fetchone()
        return CloseRecord(*row) if row else None

    def close_reach(self, close_id: int) -> Reach:
        """The ledger reach for a specific recorded day close, derived via between_closes()."""
        back = int(self.db.execute("SELECT count(*) FROM day_close WHERE id >= ?", (close_id,)).fetchone()[0])
        if back < 1:
            raise ValueError("there is no such closed day")
        return self.between_closes(back)

    def between_closes(self, back: int) -> Reach:
        """What came after the last close (0), or in the closed day that many before it."""
        rows = self.db.execute(
            "SELECT at, last_sale, last_refund, last_payout, last_invoice_payment, last_payment_correction"
            " FROM day_close ORDER BY id DESC LIMIT 2 OFFSET ?",
            (max(back - 1, 0),),
        ).fetchall()
        closes = [Close(*row) for row in rows]
        if not back:
            return Reach(after=closes[0] if closes else Close())
        if not closes:
            raise ValueError("there is no such closed day")
        return Reach(after=closes[1] if len(closes) > 1 else Close(), upto=closes[0])

    # ----- sales and refunds -----

    def entries(self, reach: Reach) -> list[Entry]:
        """Every line sold and every line that came back, sales first, each oldest first."""
        line = "l.product_key, l.name, l.category, CASE WHEN l.gross_weight > 0 THEN l.unit ELSE '' END, l.typed_weight, l.supplier"
        where, values = reach.rows("sale", "s")
        found = [
            sold(
                local(at).date(), clerk, key, name, category, unit, bool(typed), quantity,
                line_total(price, quantity), net, tax, points, bool(included), supplier,
            )
            for at, clerk, key, name, category, unit, typed, supplier, quantity, price, net, tax, points, included
            in self.db.execute(
                f"SELECT s.at, s.clerk, {line}, l.quantity, l.price, l.net, l.tax, l.tax_points, l.tax_included"
                f" FROM sale s JOIN sale_line l ON l.sale_id = s.id WHERE {where} ORDER BY s.id, l.position",
                values,
            )
        ]  # fmt: skip
        where, values = reach.rows("refund", "r")
        found += [
            returned(local(at).date(), clerk, key, name, category, unit, bool(typed), quantity, amount, tax, supplier)
            for at, clerk, key, name, category, unit, typed, supplier, quantity, amount, tax in self.db.execute(
                f"SELECT r.at, r.clerk, {line}, b.quantity, b.amount, b.tax FROM refund r"
                " JOIN refund_line b ON b.refund_id = r.id"
                " JOIN sale_line l ON l.sale_id = r.sale_id AND l.position = b.position"
                f" WHERE {where} ORDER BY r.id, b.position",
                values,
            )
        ]
        return found

    def goods_total(self, reach: Reach) -> int:
        """Net value of goods sold less goods refunded, tax included, computed in SQL."""
        where, values = reach.rows("sale", "s")
        sold_total = self.db.execute(
            f"SELECT coalesce(sum(l.net), 0) FROM sale s JOIN sale_line l ON l.sale_id = s.id WHERE {where}",
            values,
        ).fetchone()[0]
        where, values = reach.rows("refund", "r")
        refunded_total = self.db.execute(
            f"SELECT coalesce(sum(b.amount), 0) FROM refund r JOIN refund_line b ON b.refund_id = r.id WHERE {where}",
            values,
        ).fetchone()[0]
        return int(sold_total - refunded_total)

    def sales_summary(self, group: str, reach: Reach) -> list[SalesBucket]:
        """Pre-aggregated sale and refund buckets for one sales report grouping."""
        if group == "product":
            return self._product_summary(reach)
        if group not in _SINGLE_KEY_SQL:
            raise ValueError(f"unsupported sales summary grouping: {group!r}")
        sale_key, refund_key, track_order = _SINGLE_KEY_SQL[group]
        sale_order = ", min((s.id << 32) + l.position), max((s.id << 32) + l.position)" if track_order else ", 0, 0"
        refund_order = ", min((r.id << 32) + b.position)" if track_order else ", 0"
        where, values = reach.rows("sale", "s")
        buckets = [
            SalesBucket(key, "", unit, bool(typed), qty, gross, discounts, 0, tax, first, last, True)
            for key, unit, typed, qty, gross, discounts, tax, first, last in self.db.execute(
                f"SELECT {sale_key}, {_UNIT}, {_TYPED},"
                f" sum(l.quantity), sum({_GROSS}), sum({_GROSS}) - sum(l.net) + sum(l.tax), sum(l.tax)"
                f"{sale_order}"
                f" FROM sale s JOIN sale_line l ON l.sale_id = s.id WHERE {where}"
                " GROUP BY 1, 2, 3",
                values,
            )
        ]
        where, values = reach.rows("refund", "r")
        buckets += [
            SalesBucket(key, "", unit, bool(typed), -qty, 0, 0, refunds, -tax, first, first, False)
            for key, unit, typed, qty, refunds, tax, first in self.db.execute(
                f"SELECT {refund_key}, {_UNIT}, {_TYPED},"
                f" sum(b.quantity), sum(b.amount) - sum(b.tax), sum(b.tax){refund_order}"
                " FROM refund r JOIN refund_line b ON b.refund_id = r.id"
                " JOIN sale_line l ON l.sale_id = r.sale_id AND l.position = b.position"
                f" WHERE {where} GROUP BY 1, 2, 3",
                values,
            )
        ]
        return buckets

    def _product_summary(self, reach: Reach) -> list[SalesBucket]:
        where, values = reach.rows("sale", "s")
        buckets = [
            SalesBucket(key, label, unit, bool(typed), qty, gross, discounts, 0, tax, first, last, True)
            for key, label, unit, typed, qty, gross, discounts, tax, first, last in self.db.execute(
                f"SELECT l.product_key, l.name, {_UNIT}, {_TYPED},"
                f" sum(l.quantity), sum({_GROSS}), sum({_GROSS}) - sum(l.net) + sum(l.tax), sum(l.tax),"
                " min((s.id << 32) + l.position), max((s.id << 32) + l.position)"
                f" FROM sale s JOIN sale_line l ON l.sale_id = s.id WHERE {where}"
                " GROUP BY 1, 2, 3, 4",
                values,
            )
        ]
        where, values = reach.rows("refund", "r")
        buckets += [
            SalesBucket(key, label, unit, bool(typed), -qty, 0, 0, refunds, -tax, first, first, False)
            for key, label, unit, typed, qty, refunds, tax, first in self.db.execute(
                f"SELECT l.product_key, l.name, {_UNIT}, {_TYPED},"
                " sum(b.quantity), sum(b.amount) - sum(b.tax), sum(b.tax),"
                " min((r.id << 32) + b.position)"
                " FROM refund r JOIN refund_line b ON b.refund_id = r.id"
                " JOIN sale_line l ON l.sale_id = r.sale_id AND l.position = b.position"
                f" WHERE {where} GROUP BY 1, 2, 3, 4",
                values,
            )
        ]
        return buckets

    def payments(self, reach: Reach) -> Payments:
        """The money taken and given back, by the way it moved: a card refunded in cash is cash."""
        where, values = reach.rows("sale", "s")
        sales, sale_rounding = self.db.execute(
            f"SELECT coalesce(sum(s.total), 0), coalesce(sum(s.rounding), 0) FROM sale s WHERE {where}", values
        ).fetchone()
        took = {}
        change_given = 0  # in cash, for another method: that one took it, and the drawer gave it
        for method, count, amount, change in self.db.execute(
            f"SELECT p.method, count(*), sum(p.applied), sum({CHANGE}) FROM sale s JOIN payment p ON p.sale_id = s.id"
            f" WHERE {where} GROUP BY p.method",
            values,
        ):
            took[method] = (count, amount + change)
            change_given += change
        if change_given:
            count, amount = took.get(CASH, (0, 0))
            took[CASH] = (count, amount - change_given)
        where, values = reach.rows("refund", "r")
        cash, money = self.db.execute(
            f"SELECT coalesce(sum(r.money_paid), 0), coalesce(sum(r.money), 0) FROM refund r WHERE {where}", values
        ).fetchone()
        gave = {CASH: cash}
        # Cash is what was handed over, after rounding, so its unrounded parts are left out here.
        for method, amount in self.db.execute(
            "SELECT CASE WHEN m.held THEN m.method ELSE m.given_by END AS way, sum(m.amount)"
            " FROM refund r JOIN refund_method m ON m.refund_id = r.id"
            f" WHERE {where} AND (m.held OR m.given_by <> ?) GROUP BY way",
            (*values, CASH),
        ):
            gave[method] = gave.get(method, 0) + amount
        held, forfeited = self.db.execute(
            "SELECT coalesce(sum(m.amount), 0), coalesce(sum(m.forfeited), 0) FROM refund r"
            f" JOIN refund_method m ON m.refund_id = r.id WHERE {where} AND m.held",
            values,
        ).fetchone()
        goods_back = self.db.execute(
            f"SELECT coalesce(sum(b.amount), 0) FROM refund r JOIN refund_line b ON b.refund_id = r.id WHERE {where}",
            values,
        ).fetchone()[0]
        where, values = reach.times("v")
        reversals, undone = self.db.execute(
            f"SELECT count(*), coalesce(sum(v.amount), 0) FROM payment_reversal v WHERE {where}", values
        ).fetchone()
        where, values = reach.rows("invoice_payment", "i")
        invoices = self.db.execute(
            f"SELECT i.way, sum(i.paid) FROM invoice_payment i WHERE {where} GROUP BY i.way HAVING sum(i.paid) <> 0"
            " ORDER BY min(i.id)",
            values,
        ).fetchall()
        corrections = self.corrections(reach)
        moved: dict[str, int] = {}
        for each in corrections:
            moved[each.old_method] = moved.get(each.old_method, 0) - each.old_amount
            moved[each.new_method] = moved.get(each.new_method, 0) + each.new_amount
        ways = tuple(
            Way(method, *took.get(method, (0, 0)), gave.get(method, 0), moved.get(method, 0))
            for method in dict.fromkeys([*took, *gave, *moved])
        )
        settled = money + held + forfeited
        return Payments(
            ways,
            sales,
            sale_rounding,
            goods_back,
            settled,
            forfeited,
            reversals,
            undone,
            tuple(map(tuple, invoices)),
            corrections,
        )

    def corrections(self, reach: Reach) -> tuple[Corrected, ...]:
        """The corrections made in the period, oldest first, whenever their sales were."""
        where, values = reach.rows("payment_correction", "c")
        rows = self.db.execute(
            "SELECT c.sale_id, s.at, c.at, c.old_method, c.old_amount, c.new_method, c.new_amount, c.reason,"
            " c.clerk, c.authorised_by FROM payment_correction c JOIN sale s ON s.id = c.sale_id"
            f" WHERE {where} ORDER BY c.id",
            values,
        )
        return tuple(Corrected(sale, local(sold_at), local(at), *rest) for sale, sold_at, at, *rest in rows)

    # ----- vouchers -----

    def vouchers(self, reach: Reach) -> list[VoucherEntry]:
        """Payments with vouchers, or with a method for marked products only, and what of them was given back."""
        where, values = reach.rows("sale", "s")
        found = [
            VoucherEntry(local(at), receipt, method, clerk, count, each, received, applied)
            for at, receipt, method, clerk, count, each, received, applied in self.db.execute(
                "SELECT s.at, s.id, p.method, s.clerk, p.vouchers, p.denomination, p.received,"
                f" p.applied + {CHANGE}"
                f" FROM sale s JOIN payment p ON p.sale_id = s.id WHERE {where}"
                " AND (p.denomination > 0 OR p.restricted) ORDER BY s.id, p.position",
                values,
            )
        ]
        where, values = reach.rows("refund", "r")
        for at, receipt, method, clerk, count, each, settled in self.db.execute(
            "SELECT r.at, r.sale_id, m.method, r.clerk, m.vouchers,"
            " (SELECT max(p.denomination) FROM payment p WHERE p.sale_id = r.sale_id AND p.method = m.method),"
            " m.amount + m.forfeited"
            " FROM refund r JOIN refund_method m ON m.refund_id = r.id AND m.held"
            f" WHERE {where} AND EXISTS ("
            "  SELECT 1 FROM payment p WHERE p.sale_id = r.sale_id AND p.method = m.method"
            "  AND (p.denomination > 0 OR p.restricted)"
            " ) ORDER BY r.id, m.rowid",
            values,
        ):
            face = count * each if each else settled
            found.append(VoucherEntry(local(at), receipt, method, clerk, -count, each, -face, -settled, back=True))
        return sorted(found, key=lambda entry: entry.at)

    # ----- payouts -----

    def payouts(self, reach: Reach) -> list[Payout]:
        """Payouts and the entries that reverse them, oldest first."""
        where, values = reach.rows("payout", "p")
        rows = self.db.execute(f"SELECT {PAYOUT_COLUMNS} FROM payout p WHERE {where} ORDER BY p.id", values)
        return [Payout(*row) for row in rows]

    # ----- layouts -----

    def layouts(self) -> list[Layout]:
        found = []
        for number, name, report, group, columns, period, first, last in self.db.execute(
            "SELECT id, name, report, grouping, columns, period, first_day, last_day FROM report_layout"
        ):
            days = [date.fromisoformat(day) if day else None for day in (first, last)]
            chosen = tuple(columns.split(",")) if columns else ()
            found.append(Layout(report, group, chosen, period, days[0], days[1], name, number))
        return sorted(found, key=lambda layout: (layout.name.casefold(), layout.id))

    def put_layout(self, layout: Layout) -> int:
        """Add a layout (id 0) or change one. Returns its id."""
        values = (
            layout.name, layout.report, layout.group, ",".join(layout.columns), layout.period,
            layout.first.isoformat() if layout.first else "", layout.last.isoformat() if layout.last else "",
        )  # fmt: skip
        with transaction(self.db):
            if not layout.id:
                added = self.db.execute(
                    "INSERT INTO report_layout (name, report, grouping, columns, period, first_day, last_day)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    values,
                )
                return int(added.lastrowid)
            changed = self.db.execute(
                "UPDATE report_layout SET name = ?, report = ?, grouping = ?, columns = ?, period = ?,"
                " first_day = ?, last_day = ? WHERE id = ?",
                (*values, layout.id),
            )
            if not changed.rowcount:
                raise ValueError("that layout is no longer there")
        return layout.id

    def remove_layout(self, number: int) -> None:
        with transaction(self.db):
            self.db.execute("DELETE FROM report_layout WHERE id = ?", (number,))
