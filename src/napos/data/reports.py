"""Read what reports are made of, and keep the layouts the owner has saved."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import lru_cache

from ..domain.money import shelf_total
from ..domain.payouts import CASH as PAYOUT_CASH
from ..domain.payouts import PayeeTotal, Payout
from ..domain.refunds import CASH
from ..domain.reports import Corrected, Entry, Layout, Payments, VoucherEntry, Way, returned, sold
from .database import transaction
from .store import CHANGE, Store, parse_denominations
from .stored_value import StoredValueStore

# Report payout queries never read reversed_by, so omit the per-row correlated scalar subquery.
_PAYOUT_COLUMNS = (
    "p.id, p.at, p.payee_id, p.payee, p.kind, p.rate, p.unit, p.quantity, p.amount, p.paid, p.source, p.note,"
    " p.clerk, p.authorised_by, p.reverses"
)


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
    stored_value_entry: int = 0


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
    denominations: dict[int, int] | None = None

    @property
    def difference(self) -> int:
        return self.counted - self.expected


@dataclass(frozen=True)
class AuditRecord:
    """One immutable drawer, payment reversal, or payment correction audit event."""

    id: int
    at: str
    category: str  # "drawer", "reversal", or "correction"
    kind: str  # "no_sale", "cash_drop", "float_top_up", "payment_reversal", or "payment_correction"
    clerk: str
    authorised_by: str
    amount: int  # signed cents: 0 for no_sale, negative for cash_drop/reversal, positive for top-up, new_amount for correction
    reason: str = ""
    method: str = ""
    sale_id: int = 0
    old_method: str = ""
    old_amount: int = 0
    new_method: str = ""
    new_amount: int = 0
    reference: str = ""


@dataclass(frozen=True)
class AuditSummary:
    """Summary counts and totals for audit events matching active filters."""

    count: int
    no_sale_count: int
    net_drawer: int
    reversals_total: int


@dataclass(frozen=True)
class PayoutSummary:
    """Totals for payouts in a reach, computed in SQL without loading individual rows."""

    payout_count: int
    payee_count: int
    cash: int
    other: int
    rounding: int


@dataclass(frozen=True)
class VoucherKindSummary:
    """Totals for one (method, denomination) bucket in a voucher claim sheet."""

    method: str
    each: int
    vouchers: int
    face: int


@dataclass(frozen=True)
class VoucherSummary:
    """Totals and per-method breakdown for voucher claims in a reach."""

    count: int
    vouchers: int
    face: int
    used: int
    kinds: tuple[VoucherKindSummary, ...]

    @property
    def unused(self) -> int:
        return self.face - self.used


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
            if self.upto is not None:
                return f"{_between(alias)} AND {alias}.id <= ?", (*self.seconds, getattr(self.upto, table))
            return _between(alias), self.seconds
        after = getattr(self.after, table)
        if self.upto is None:
            return f"{alias}.id > ?", (after,)
        return f"{alias}.id > ? AND {alias}.id <= ?", (after, getattr(self.upto, table))

    def until(self, table: str, alias: str) -> tuple[str, tuple[int, ...]]:
        """Everything on a ledger table up to the end of this reach."""
        if self.seconds:
            return f"CAST(strftime('%s', {alias}.at) AS INTEGER) < ?", (self.seconds[1],)
        if self.upto is None:
            return "1", ()
        return f"{alias}.id <= ?", (getattr(self.upto, table),)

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


class ReportStore:
    def __init__(self, store: Store) -> None:
        self.db = store.db

    # ----- the days that were closed -----

    def closes(self) -> int:
        return int(self.db.execute("SELECT count(*) FROM day_close").fetchone()[0])

    def last_close_at(self) -> str | None:
        """The timestamp of the newest recorded day close, or None if none exist."""
        row = self.db.execute("SELECT at FROM day_close ORDER BY id DESC LIMIT 1").fetchone()
        return str(row[0]) if row else None

    @staticmethod
    def _close_where(seconds: tuple[int, int] | None, variance_only: bool) -> tuple[str, tuple[int, ...]]:
        clauses: list[str] = []
        params: list[int] = []
        if seconds is not None:
            clauses.append(_between("day_close"))
            params.extend(seconds)
        if variance_only:
            clauses.append("counted <> expected")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, tuple(params)

    def close_summary(
        self,
        seconds: tuple[int, int] | None = None,
        variance_only: bool = False,
    ) -> tuple[int, int]:
        """Return (count, net_variance) for recorded day closes matching the filters."""
        where, params = self._close_where(seconds, variance_only)
        row = self.db.execute(
            f"SELECT count(*), coalesce(sum(counted - expected), 0) FROM day_close{where}",
            params,
        ).fetchone()
        return int(row[0]), int(row[1])

    def close_history(
        self,
        seconds: tuple[int, int] | None = None,
        variance_only: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[CloseRecord]:
        """Recorded day closes matching the filters, newest first."""
        where, params = self._close_where(seconds, variance_only)
        sql = (
            "SELECT id, at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
            " payouts, invoice_cash, expected, counted, cash_corrections, denominations"
            f" FROM day_close{where} ORDER BY id DESC"
        )
        query_params: list[int] = list(params)
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            query_params.extend((limit, offset))
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            query_params.append(offset)
        rows = self.db.execute(sql, tuple(query_params)).fetchall()
        return [self._close_record(row) for row in rows]

    def close_record(self, close_id: int) -> CloseRecord | None:
        """One recorded day close by id, or None if not found."""
        row = self.db.execute(
            "SELECT id, at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
            " payouts, invoice_cash, expected, counted, cash_corrections, denominations FROM day_close WHERE id = ?",
            (close_id,),
        ).fetchone()
        return self._close_record(row) if row else None

    @staticmethod
    def _close_record(row: tuple[object, ...]) -> CloseRecord:
        (
            close_id,
            at,
            closed_by,
            opening_float,
            cash_sales,
            cash_refunds,
            top_ups,
            drops,
            payouts,
            invoice_cash,
            expected,
            counted,
            cash_corrections,
            denominations,
        ) = row
        return CloseRecord(
            int(close_id),  # type: ignore[call-overload]
            str(at),
            str(closed_by),
            int(opening_float),  # type: ignore[call-overload]
            int(cash_sales),  # type: ignore[call-overload]
            int(cash_refunds),  # type: ignore[call-overload]
            int(top_ups),  # type: ignore[call-overload]
            int(drops),  # type: ignore[call-overload]
            int(payouts),  # type: ignore[call-overload]
            int(invoice_cash),  # type: ignore[call-overload]
            int(expected),  # type: ignore[call-overload]
            int(counted),  # type: ignore[call-overload]
            int(cash_corrections),  # type: ignore[call-overload]
            parse_denominations(str(denominations) if denominations is not None else None),
        )

    def close_reach(self, close_id: int) -> Reach:
        """The ledger reach for a specific recorded day close, derived via between_closes()."""
        back = int(self.db.execute("SELECT count(*) FROM day_close WHERE id >= ?", (close_id,)).fetchone()[0])
        if back < 1:
            raise ValueError("there is no such closed day")
        return self.between_closes(back)

    def between_closes(self, back: int) -> Reach:
        """What came after the last close (0), or in the closed day that many before it."""
        rows = self.db.execute(
            "SELECT at, last_sale, last_refund, last_payout, last_invoice_payment, last_payment_correction,"
            " last_stored_value_entry FROM day_close ORDER BY id DESC LIMIT 2 OFFSET ?",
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
        line = (
            "l.product_key, l.name, l.category, CASE WHEN l.gross_weight > 0 THEN l.unit ELSE '' END,"
            " l.typed_weight, l.supplier, l.tax_exempt"
        )
        where, values = reach.rows("sale", "s")
        found = [
            sold(
                (when := local(at)).date(), clerk, key, name, category, unit, bool(typed), quantity,
                shelf_total(price, quantity, size, pack), net, tax, points, bool(included), supplier, cost,
                hour=when.hour, tax_exempt=bool(exempt),
            )
            for at, clerk, key, name, category, unit, typed, supplier, exempt, cost, quantity, price, net, tax, points, included, size, pack
            in self.db.execute(
                f"SELECT s.at, s.clerk, {line}, l.cost, l.quantity, l.price, l.net, l.tax, l.tax_points, l.tax_included,"
                " l.pack_size, l.pack_price"
                f" FROM sale s JOIN sale_line l ON l.sale_id = s.id WHERE {where} AND l.gift_card_code = '' ORDER BY s.id, l.position",
                values,
            )
        ]  # fmt: skip
        where, values = reach.rows("refund", "r")
        found += [
            returned(
                (when := local(at)).date(), clerk, key, name, category, unit, bool(typed), quantity, amount, tax,
                supplier, back, hour=when.hour, tax_exempt=bool(exempt),
            )
            for at, clerk, key, name, category, unit, typed, supplier, exempt, back, quantity, amount, tax in self.db.execute(
                f"SELECT r.at, r.clerk, {line},"
                " CASE WHEN l.cost IS NOT NULL THEN coalesce(b.cost_back, 0) END,"
                " b.quantity, b.amount, b.tax FROM refund r"
                " JOIN refund_line b ON b.refund_id = r.id"
                " JOIN sale_line l ON l.sale_id = r.sale_id AND l.position = b.position"
                f" WHERE {where} AND l.gift_card_code = '' ORDER BY r.id, b.position",
                values,
            )
        ]  # fmt: skip
        return found

    def payments(self, reach: Reach) -> Payments:
        """The money taken and given back, by the way it moved: a card refunded in cash is cash."""
        where, values = reach.rows("sale", "s")
        sales, sale_rounding = self.db.execute(
            f"SELECT coalesce(sum(s.total), 0), coalesce(sum(s.rounding), 0) FROM sale s WHERE {where}", values
        ).fetchone()
        gift_cards_sold = int(
            self.db.execute(
                "SELECT coalesce(sum(l.net), 0) FROM sale s JOIN sale_line l ON l.sale_id = s.id"
                f" WHERE {where} AND l.gift_card_code <> ''",
                values,
            ).fetchone()[0]
        )
        back_where, back_values = reach.rows("refund", "r")
        gift_cards_sold -= int(
            self.db.execute(
                "SELECT coalesce(sum(b.amount), 0) FROM refund r JOIN refund_line b ON b.refund_id = r.id"
                " JOIN sale_line l ON l.sale_id = r.sale_id AND l.position = b.position"
                f" WHERE {back_where} AND l.gift_card_code <> ''",
                back_values,
            ).fetchone()[0]
        )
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
        sv_where, sv_values = reach.rows("stored_value_entry", "e")
        stored_value = StoredValueStore(self.db).period_summary(
            sv_where, sv_values, reach.until("stored_value_entry", "e")
        )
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
            gift_cards_sold,
            stored_value,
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

    def paged_reach(self, reach: Reach) -> Reach:
        """Freeze the append-only ledgers used by voucher and payout pages and exports."""
        if reach.upto is not None:
            return reach
        sale, refund, payout = self.db.execute(
            "SELECT (SELECT max(id) FROM sale), (SELECT max(id) FROM refund), (SELECT max(id) FROM payout)"
        ).fetchone()
        return replace(reach, upto=Close(sale=sale or 0, refund=refund or 0, payout=payout or 0))

    def voucher_summary(self, reach: Reach) -> VoucherSummary:
        """Totals and per-(method, denomination) lines for voucher claims in a reach."""
        total_count = total_vouchers = total_face = total_used = 0
        kinds: dict[tuple[str, int], tuple[int, int]] = {}
        where, values = reach.rows("sale", "s")
        for method, each, count, vouchers, face, used in self.db.execute(
            "SELECT p.method, p.denomination, count(*), sum(p.vouchers), sum(p.received),"
            f" sum(p.applied + {CHANGE})"
            f" FROM sale s JOIN payment p ON p.sale_id = s.id WHERE {where}"
            " AND (p.denomination > 0 OR p.restricted) GROUP BY p.method, p.denomination",
            values,
        ):
            total_count += int(count)
            total_vouchers += int(vouchers)
            total_face += int(face)
            total_used += int(used)
            prev_vouchers, prev_face = kinds.get((method, int(each)), (0, 0))
            kinds[method, int(each)] = (prev_vouchers + int(vouchers), prev_face + int(face))
        where, values = reach.rows("refund", "r")
        for method, each, count, vouchers, face, used in self.db.execute(
            "SELECT method, each, count(*), -sum(vouchers), -sum(face), -sum(settled) FROM ("
            " SELECT m.method AS method, max(p.denomination) AS each, m.vouchers AS vouchers,"
            "  CASE WHEN max(p.denomination) > 0 THEN m.vouchers * max(p.denomination)"
            "   ELSE m.amount + m.forfeited END AS face,"
            "  m.amount + m.forfeited AS settled"
            " FROM refund r CROSS JOIN refund_method m ON m.refund_id = r.id AND m.held"
            " JOIN payment p ON p.sale_id = r.sale_id AND p.method = m.method"
            "  AND (p.denomination > 0 OR p.restricted)"
            f" WHERE {where} GROUP BY r.id, m.rowid"
            ") GROUP BY method, each",
            values,
        ):
            total_count += int(count)
            total_vouchers += int(vouchers)
            total_face += int(face)
            total_used += int(used)
            prev_vouchers, prev_face = kinds.get((method, int(each)), (0, 0))
            kinds[method, int(each)] = (prev_vouchers + int(vouchers), prev_face + int(face))
        ordered_kinds = tuple(
            VoucherKindSummary(method, each, count, face) for (method, each), (count, face) in sorted(kinds.items())
        )
        return VoucherSummary(total_count, total_vouchers, total_face, total_used, ordered_kinds)

    def vouchers(self, reach: Reach, limit: int | None = None, offset: int = 0) -> list[VoucherEntry]:
        """Payments with vouchers, or with a method for marked products only, and what of them was given back."""
        sale_where, sale_values = reach.rows("sale", "s")
        refund_where, refund_values = reach.rows("refund", "r")
        sql = (
            "SELECT s.at AS at, s.id AS receipt, p.method AS method, s.clerk AS clerk,"
            f" p.vouchers AS vouchers, p.denomination AS each, p.received AS face, p.applied + {CHANGE} AS used,"
            " 0 AS back, CAST(strftime('%s', s.at) AS INTEGER) AS epoch, s.id AS seq1, p.position AS seq2"
            f" FROM sale s JOIN payment p ON p.sale_id = s.id WHERE {sale_where}"
            " AND (p.denomination > 0 OR p.restricted)"
            " UNION ALL"
            " SELECT r.at AS at, r.sale_id AS receipt, m.method AS method, r.clerk AS clerk,"
            " -m.vouchers AS vouchers, max(p.denomination) AS each,"
            " -(CASE WHEN max(p.denomination) > 0 THEN m.vouchers * max(p.denomination)"
            "   ELSE m.amount + m.forfeited END) AS face,"
            " -(m.amount + m.forfeited) AS used, 1 AS back,"
            " CAST(strftime('%s', r.at) AS INTEGER) AS epoch, r.id AS seq1, m.rowid AS seq2"
            " FROM refund r CROSS JOIN refund_method m ON m.refund_id = r.id AND m.held"
            " JOIN payment p ON p.sale_id = r.sale_id AND p.method = m.method"
            "  AND (p.denomination > 0 OR p.restricted)"
            f" WHERE {refund_where} GROUP BY r.id, m.rowid"
            " ORDER BY epoch, back, seq1, seq2"
        )
        params: list[object] = [*sale_values, *refund_values]
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        rows = self.db.execute(sql, tuple(params)).fetchall()
        return [
            VoucherEntry(local(at), receipt, method, clerk, count, each, face, used, back=bool(back))
            for at, receipt, method, clerk, count, each, face, used, back, *_ in rows
        ]

    # ----- payouts -----

    def payout_summary(self, reach: Reach) -> PayoutSummary:
        """Totals and row counts for payouts in a reach."""
        where, values = reach.rows("payout", "p")
        row = self.db.execute(
            "SELECT count(*), count(DISTINCT p.payee_id),"
            " coalesce(sum(CASE WHEN p.source = ? THEN p.paid ELSE 0 END), 0),"
            " coalesce(sum(CASE WHEN p.source = ? THEN 0 ELSE p.paid END), 0),"
            " coalesce(sum(p.paid - p.amount), 0)"
            f" FROM payout p WHERE {where}",
            (PAYOUT_CASH, PAYOUT_CASH, *values),
        ).fetchone()
        return PayoutSummary(int(row[0]), int(row[1]), int(row[2]), int(row[3]), int(row[4]))

    def payouts_by_payee(self, reach: Reach, limit: int | None = None, offset: int = 0) -> list[PayeeTotal]:
        """Per-payee payout totals, using each payee's latest name and kind in the reach."""
        where, values = reach.rows("payout", "p")
        sql = (
            "SELECT latest.payee, latest.kind, agg.cash, agg.other FROM ("
            " SELECT p.payee_id,"
            "  sum(CASE WHEN p.source = ? THEN p.paid ELSE 0 END) AS cash,"
            "  sum(CASE WHEN p.source = ? THEN 0 ELSE p.paid END) AS other,"
            "  min(p.id) AS first_id, max(p.id) AS last_id"
            f" FROM payout p WHERE {where} GROUP BY p.payee_id"
            ") agg JOIN payout latest ON latest.id = agg.last_id"
            " ORDER BY latest.payee COLLATE CASEFOLD, latest.kind COLLATE CASEFOLD, agg.first_id"
        )
        params: list[object] = [PAYOUT_CASH, PAYOUT_CASH, *values]
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        rows = self.db.execute(sql, tuple(params)).fetchall()
        return [PayeeTotal(payee, kind, cash, other) for payee, kind, cash, other in rows]

    def payouts(self, reach: Reach, limit: int | None = None, offset: int = 0) -> list[Payout]:
        """Payouts and the entries that reverse them, oldest first."""
        where, values = reach.rows("payout", "p")
        sql = f"SELECT {_PAYOUT_COLUMNS} FROM payout p WHERE {where} ORDER BY p.id"
        params: list[object] = list(values)
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        rows = self.db.execute(sql, tuple(params)).fetchall()
        return [Payout(*row) for row in rows]

    # ----- audit log -----

    @staticmethod
    def _audit_where(alias: str, seconds: tuple[int, int] | None, clerk: str) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if seconds is not None:
            clauses.append(_between(alias))
            params.extend(seconds)
        if clerk:
            clauses.append(f"{alias}.clerk = ?")
            params.append(clerk)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def audit_clerks(self) -> list[str]:
        """Distinct clerk names recorded across all audit event tables, sorted case-insensitively."""
        rows = self.db.execute(
            "SELECT clerk FROM ("
            " SELECT DISTINCT clerk FROM cash_drawer_event WHERE clerk <> ''"
            " UNION"
            " SELECT DISTINCT clerk FROM payment_reversal WHERE clerk <> ''"
            " UNION"
            " SELECT DISTINCT clerk FROM payment_correction WHERE clerk <> ''"
            ") ORDER BY clerk COLLATE CASEFOLD"
        ).fetchall()
        return [str(row[0]) for row in rows]

    def audit_summary(
        self,
        seconds: tuple[int, int] | None = None,
        event_type: str = "all",
        clerk: str = "",
    ) -> AuditSummary:
        """Return matching event count, no-sale count, net cash drawer movement, and total reversed amount."""
        count = 0
        no_sale_count = 0
        net_drawer = 0
        reversals_total = 0

        if event_type in ("all", "drawer"):
            where, params = self._audit_where("d", seconds, clerk)
            row = self.db.execute(
                "SELECT count(*), coalesce(sum(CASE WHEN d.kind = 'no_sale' THEN 1 ELSE 0 END), 0),"
                f" coalesce(sum(d.amount), 0) FROM cash_drawer_event d{where}",
                tuple(params),
            ).fetchone()
            count += int(row[0])
            no_sale_count += int(row[1])
            net_drawer += int(row[2])

        if event_type in ("all", "reversals"):
            where, params = self._audit_where("v", seconds, clerk)
            row = self.db.execute(
                f"SELECT count(*), coalesce(sum(v.amount), 0) FROM payment_reversal v{where}",
                tuple(params),
            ).fetchone()
            count += int(row[0])
            reversals_total += int(row[1])

        if event_type in ("all", "corrections"):
            where, params = self._audit_where("c", seconds, clerk)
            row = self.db.execute(
                f"SELECT count(*) FROM payment_correction c{where}",
                tuple(params),
            ).fetchone()
            count += int(row[0])

        return AuditSummary(count, no_sale_count, net_drawer, reversals_total)

    def audit_events(
        self,
        seconds: tuple[int, int] | None = None,
        event_type: str = "all",
        clerk: str = "",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[AuditRecord]:
        """Merged cash drawer, payment reversal, and payment correction events, newest first."""
        branches: list[str] = []
        params: list[object] = []

        if event_type in ("all", "drawer"):
            where, branch_params = self._audit_where("d", seconds, clerk)
            branches.append(
                "SELECT d.id AS id, d.at AS at, 'drawer' AS category, d.kind AS kind, d.clerk AS clerk,"
                " d.authorised_by AS authorised_by, d.amount AS amount, d.reason AS reason, '' AS method,"
                " 0 AS sale_id, '' AS old_method, 0 AS old_amount, '' AS new_method, 0 AS new_amount,"
                " '' AS reference, CAST(strftime('%s', d.at) AS INTEGER) AS epoch, 1 AS source_order"
                f" FROM cash_drawer_event d{where}"
            )
            params.extend(branch_params)

        if event_type in ("all", "reversals"):
            where, branch_params = self._audit_where("v", seconds, clerk)
            branches.append(
                "SELECT v.id AS id, v.at AS at, 'reversal' AS category, 'payment_reversal' AS kind,"
                " v.clerk AS clerk, v.authorised_by AS authorised_by, -v.amount AS amount, '' AS reason,"
                " v.method AS method, 0 AS sale_id, '' AS old_method, 0 AS old_amount, '' AS new_method,"
                " 0 AS new_amount, v.checkout AS reference, CAST(strftime('%s', v.at) AS INTEGER) AS epoch,"
                f" 2 AS source_order FROM payment_reversal v{where}"
            )
            params.extend(branch_params)

        if event_type in ("all", "corrections"):
            where, branch_params = self._audit_where("c", seconds, clerk)
            branches.append(
                "SELECT c.id AS id, c.at AS at, 'correction' AS category, 'payment_correction' AS kind,"
                " c.clerk AS clerk, c.authorised_by AS authorised_by, c.new_amount AS amount, c.reason AS reason,"
                " '' AS method, c.sale_id AS sale_id, c.old_method AS old_method, c.old_amount AS old_amount,"
                " c.new_method AS new_method, c.new_amount AS new_amount,"
                " ('Sale #' || c.sale_id) AS reference, CAST(strftime('%s', c.at) AS INTEGER) AS epoch,"
                f" 3 AS source_order FROM payment_correction c{where}"
            )
            params.extend(branch_params)

        if not branches:
            return []

        sql = " UNION ALL ".join(branches) + " ORDER BY epoch DESC, source_order DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)

        rows = self.db.execute(sql, tuple(params)).fetchall()
        return [
            AuditRecord(
                id=int(row[0]),
                at=str(row[1]),
                category=str(row[2]),
                kind=str(row[3]),
                clerk=str(row[4]),
                authorised_by=str(row[5]),
                amount=int(row[6]),
                reason=str(row[7]),
                method=str(row[8]),
                sale_id=int(row[9]),
                old_method=str(row[10]),
                old_amount=int(row[11]),
                new_method=str(row[12]),
                new_amount=int(row[13]),
                reference=str(row[14]),
            )
            for row in rows
        ]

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
