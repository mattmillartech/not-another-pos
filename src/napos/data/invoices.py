"""Read what customers owe on invoices, and record how each was paid."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING

from ..domain.invoices import Invoice, InvoicePayment
from ..domain.refunds import INVOICE
from .database import like_pattern, transaction

if TYPE_CHECKING:
    from .store import Store

# The row that says an invoice is paid: one that no later row has undone.
STANDING = "i.reverses IS NULL AND NOT EXISTS (SELECT 1 FROM invoice_payment u WHERE u.reverses = i.id)"

# An invoice is owed while its net amount (after invoice-credited refunds) exceeds all standing payments.
OWED = "amount > returned + settled"
OVERDUE = "amount > returned + settled AND due_at <> '' AND due_at < ?"


def _returned(sale_id: str) -> str:
    return (
        f"(SELECT coalesce(sum(m.amount), 0) FROM refund r JOIN refund_method m ON m.refund_id = r.id"
        f" WHERE r.sale_id = {sale_id} AND m.given_by = '{INVOICE}')"
    )


def _settled(sale_id: str) -> str:
    return f"(SELECT coalesce(sum(i.amount), 0) FROM invoice_payment i WHERE i.invoice_id = {sale_id} AND {STANDING})"


def _refunded(sale_id: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM refund r JOIN refund_method m ON m.refund_id = r.id"
        f" WHERE r.sale_id = {sale_id} AND NOT m.held AND m.method = '{INVOICE}' AND m.given_by <> '{INVOICE}')"
    )


SINGLE = f"""
    SELECT v.sale_id AS number, s.at, s.clerk, v.customer, v.note, v.amount,
        {_returned("v.sale_id")} AS returned, v.due_at,
        i.id AS payment, i.at AS paid_at, i.way, i.amount AS settled, i.paid, i.note AS paid_note,
        i.clerk AS paid_clerk, i.authorised_by,
        {_refunded("v.sale_id")} AS refunded
    FROM invoice v
    CROSS JOIN sale s ON s.id = v.sale_id
    LEFT JOIN invoice_payment i ON i.invoice_id = v.sale_id AND {STANDING}
    WHERE v.sale_id = ?
    ORDER BY i.id ASC
"""


def _counts_sql(source: str) -> str:
    return f"""
    WITH summary AS MATERIALIZED (
        SELECT v.amount, {_returned("v.sale_id")} AS returned, {_settled("v.sale_id")} AS settled
        {source}
    )
    SELECT coalesce(sum({OWED}), 0),
        coalesce(sum(CASE WHEN {OWED} THEN amount - returned - settled ELSE 0 END), 0),
        coalesce(sum(NOT ({OWED})), 0)
    FROM summary
"""


def _summary_sql(source: str) -> str:
    return f"""
    WITH summary AS MATERIALIZED (
        SELECT v.amount, v.due_at, {_returned("v.sale_id")} AS returned, {_settled("v.sale_id")} AS settled
        {source}
    )
    SELECT coalesce(sum({OWED}), 0),
        coalesce(sum(CASE WHEN {OWED} THEN amount - returned - settled ELSE 0 END), 0),
        coalesce(sum(NOT ({OWED})), 0),
        coalesce(sum({OVERDUE}), 0),
        coalesce(sum(CASE WHEN {OVERDUE} THEN amount - returned - settled ELSE 0 END), 0)
    FROM summary
"""


def _invoices_sql(where: str, source: str, order_base: str, order_outer: str) -> str:
    # OFFSET prevents SQLite from flattening the ordered base into the filter and
    # evaluating returned/settled twice. The page consumes the base as a stream.
    return f"""
        WITH base AS (
            SELECT v.sale_id AS number, v.amount, v.due_at,
                {_returned("v.sale_id")} AS returned, {_settled("v.sale_id")} AS settled
            {source}
            ORDER BY {order_base} LIMIT -1 OFFSET 0
        ),
        page AS MATERIALIZED (
            SELECT number, returned, due_at FROM base WHERE {where} LIMIT ? OFFSET ?
        )
        SELECT v.sale_id AS number, s.at, s.clerk, v.customer, v.note, v.amount, b.returned, v.due_at,
            i.id AS payment, i.at AS paid_at, i.way, i.amount AS settled, i.paid, i.note AS paid_note,
            i.clerk AS paid_clerk, i.authorised_by,
            {_refunded("v.sale_id")} AS refunded
        FROM page b
        CROSS JOIN invoice v ON v.sale_id = b.number
        CROSS JOIN sale s ON s.id = b.number
        LEFT JOIN invoice_payment i ON i.invoice_id = b.number AND {STANDING}
        ORDER BY {order_outer}, i.id ASC
    """


class InvoiceStore:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    def _source(self, query: str = "", bounds: tuple[int, int] | None = None) -> tuple[str, list[object]]:
        source = "FROM invoice v"
        if bounds is not None:
            source += " CROSS JOIN sale s ON s.id = v.sale_id"
        clauses: list[str] = []
        params: list[object] = []
        if bounds is not None:
            clauses.append("CAST(strftime('%s', s.at) AS INTEGER) >= ? AND CAST(strftime('%s', s.at) AS INTEGER) < ?")
            params.extend(bounds)
        cleaned = query.strip()
        if cleaned:
            pattern = like_pattern(cleaned)
            clauses.append(
                "(v.customer LIKE ? ESCAPE '\\' OR CAST(v.sale_id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR v.note LIKE ? ESCAPE '\\'"
                f" OR EXISTS (SELECT 1 FROM invoice_payment i WHERE i.invoice_id = v.sale_id AND {STANDING}"
                " AND i.note LIKE ? ESCAPE '\\'))"
            )
            params.extend([pattern, pattern, pattern, pattern])
        if clauses:
            source += " WHERE " + " AND ".join(clauses)
        return source, params

    def customers(self, query: str = "") -> list[str]:
        """Active customers from the unified directory, matching name, phone, or email; recently used first."""
        return self.store.customers.recent_active_names(query)

    def customer_page(self, query: str = "", limit: int = 4, offset: int = 0) -> tuple[list[str], int]:
        """One page of active directory customers and total matching count; recently used first."""
        return self.store.customers.recent_active_page(query, limit, offset)

    def canonical_customer(self, name: str) -> str | None:
        """Return the canonical active directory name matching `name` case-insensitively, or None."""
        return self.store.customers.canonical_active_name(name)

    def create(
        self,
        sale_id: int,
        customer: str,
        note: str,
        amount: int,
        due_at: str = "",
        customer_id: int | None = None,
    ) -> None:
        """Record an invoice for a saved sale."""
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO invoice (sale_id, customer, note, amount, due_at, customer_id) VALUES (?, ?, ?, ?, ?, ?)",
                (sale_id, customer, note, amount, due_at, customer_id),
            )

    def invoice(self, number: int) -> Invoice:
        rows = self.db.execute(SINGLE, (number,)).fetchall()
        if not rows:
            raise ValueError("there is no such invoice")
        return _invoices(rows)[0]

    def position(self, number: int, tab: str, *, query: str, bounds: tuple[int, int] | None, today: date) -> int | None:
        """Rank a filtered invoice in one pass without loading payment rows."""
        source, params = self._source(query, bounds)
        order = "number DESC"
        if tab == "overdue":
            where = OVERDUE
            order = "due_at, number"
            params.append(today.isoformat())
        else:
            where = OWED if tab == "unpaid" else f"NOT ({OWED})"
        sql = f"""
            WITH base AS (
                SELECT v.sale_id AS number, v.amount, v.due_at,
                    {_returned("v.sale_id")} AS returned, {_settled("v.sale_id")} AS settled
                {source}
            ), ranked AS (
                SELECT number, row_number() OVER (ORDER BY {order}) - 1 AS position
                FROM base WHERE {where}
            )
            SELECT position FROM ranked WHERE number = ?
        """
        row = self.db.execute(sql, (*params, number)).fetchone()
        return int(row[0]) if row else None

    def invoices(
        self,
        owed: bool | str,
        limit: int,
        offset: int = 0,
        *,
        query: str = "",
        bounds: tuple[int, int] | None = None,
        today: date | None = None,
    ) -> list[Invoice]:
        """Those still owed (or overdue, oldest-due-first), or the others, newest first."""
        source, params = self._source(query, bounds)
        if owed == "overdue":
            as_of = (today or date.today()).isoformat()
            where = OVERDUE
            order_base = "v.due_at ASC, v.sale_id ASC"
            order_outer = "b.due_at ASC, b.number ASC"
            sql_params = (*params, as_of, limit, offset)
        elif owed is True or owed == "unpaid":
            where = OWED
            order_base = "v.sale_id DESC"
            order_outer = "b.number DESC"
            sql_params = (*params, limit, offset)
        else:
            where = f"NOT ({OWED})"
            order_base = "v.sale_id DESC"
            order_outer = "b.number DESC"
            sql_params = (*params, limit, offset)
        rows = self.db.execute(_invoices_sql(where, source, order_base, order_outer), sql_params).fetchall()
        return _invoices(rows)

    def counts(self, *, query: str = "", bounds: tuple[int, int] | None = None) -> tuple[int, int, int]:
        """How many are owed, what they come to, and how many are not owed."""
        source, params = self._source(query, bounds)
        count, owed, others = self.db.execute(_counts_sql(source), params).fetchone()
        return int(count), int(owed), int(others)

    def has_unpaid(self) -> bool:
        """Whether any invoice still has an unpaid balance owed."""
        row = self.db.execute(
            f"SELECT EXISTS("
            f" SELECT 1 FROM invoice v"
            f" WHERE v.amount > {_returned('v.sale_id')} + {_settled('v.sale_id')}"
            f" LIMIT 1)"
        ).fetchone()
        return bool(row and row[0])

    def summary(
        self, today: date, *, query: str = "", bounds: tuple[int, int] | None = None
    ) -> tuple[int, int, int, int, int]:
        """Unpaid count, total owed, paid/returned count, overdue count, and overdue total."""
        source, params = self._source(query, bounds)
        as_of = today.isoformat()
        count, owed, others, overdue_count, overdue_owed = self.db.execute(
            _summary_sql(source), (*params, as_of, as_of)
        ).fetchone()
        return int(count), int(owed), int(others), int(overdue_count), int(overdue_owed)

    def _for_request(self, request: str) -> tuple[int, str, int, int | None] | None:
        row = self.db.execute(
            "SELECT invoice_id, way, amount, reverses FROM invoice_payment WHERE request = ?", (request,)
        ).fetchone()
        return (int(row[0]), str(row[1]), int(row[2]), int(row[3]) if row[3] is not None else None) if row else None

    def mark_paid(
        self,
        request: str,
        number: int,
        way: str,
        owed: int,
        paid: int,
        note: str,
        clerk: str,
        authorised_by: str,
        *,
        amount: int | None = None,
    ) -> bool:
        """Record a full or partial payment on an invoice, and say whether that is new.

        `owed` is what the admin was shown. If a refund or payment has changed it since, nothing is written.
        `amount` is the principal applied (defaults to `owed` for full settlement).
        Repeating a request writes nothing.
        """
        pay_amount = owed if amount is None else amount
        with transaction(self.db):
            if found := self._for_request(request):
                if found != (number, way, pay_amount, None):
                    raise ValueError("that request already recorded something else")
                return False
            invoice = self.invoice(number)
            if invoice.owed == 0:
                if invoice.payments:
                    raise ValueError("that invoice is already paid")
                raise ValueError("what is owed has changed; look at the invoice again")
            if invoice.owed != owed:
                raise ValueError("what is owed has changed; look at the invoice again")
            if pay_amount <= 0 or pay_amount > invoice.owed:
                raise ValueError("payment amount must be more than zero and at most what is owed")
            self._insert(request, number, way, pay_amount, paid, note, clerk, authorised_by, None)
            return True

    def undo_paid(
        self,
        request: str,
        number: int,
        reason: str,
        clerk: str,
        authorised_by: str,
        *,
        payment_id: int | None = None,
    ) -> bool:
        """Add the reversal entry for one standing payment, and say whether that is new."""
        with transaction(self.db):
            if found := self._for_request(request):
                if found[0] != number or found[3] is None or (payment_id is not None and found[3] != payment_id):
                    raise ValueError("that request already recorded something else")
                return False
            invoice = self.invoice(number)
            if not invoice.payments:
                raise ValueError("that invoice is not marked as paid")
            wrong = (
                invoice.payments[-1]
                if payment_id is None
                else next((p for p in invoice.payments if p.id == payment_id), None)
            )
            if wrong is None:
                raise ValueError("that payment is not standing on this invoice")
            if invoice.refunded:
                raise ValueError("money for it has been given back since, so its payment stands")
            self._insert(request, number, wrong.way, -wrong.amount, -wrong.paid, reason, clerk, authorised_by, wrong.id)
            return True

    def _insert(self, request: str, *values: object) -> None:
        self.db.execute(
            "INSERT INTO invoice_payment (request, at, invoice_id, way, amount, paid, note, clerk, authorised_by,"
            " reverses) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (request, self.store.clock(), *values),
        )


def _invoices(rows: Iterable[tuple[object, ...]]) -> list[Invoice]:
    grouped: dict[int, tuple[tuple[object, ...], list[InvoicePayment], bool]] = {}
    for row in rows:
        number = int(row[0])  # type: ignore[call-overload]
        if number not in grouped:
            grouped[number] = (row[:8], [], bool(row[16]))
        if row[8] is not None:
            grouped[number][1].append(InvoicePayment(*row[8:16]))  # type: ignore[arg-type]
    result: list[Invoice] = []
    for head, payments, refunded in grouped.values():
        number, at, clerk, customer, note, amount, returned, due_at = head
        result.append(
            Invoice(
                number=int(number),  # type: ignore[call-overload]
                at=str(at),
                clerk=str(clerk),
                customer=str(customer),
                note=str(note),
                amount=int(amount),  # type: ignore[call-overload]
                returned=int(returned),  # type: ignore[call-overload]
                payments=tuple(payments),
                refunded=refunded,
                due_at=str(due_at),
            )
        )
    return result
