"""Read what customers owe on invoices, and record how each was paid."""

from __future__ import annotations

from ..domain.invoices import Invoice, InvoicePayment
from ..domain.refunds import INVOICE
from .database import transaction
from .store import STANDING, Store

# An invoice gets smaller with a refund only while it is owed. Once it is paid, the refund gives money back.
OWED = "payment IS NULL AND amount > returned"


def _returned(sale_id: str) -> str:
    return (
        f"(SELECT coalesce(sum(m.amount), 0) FROM refund r JOIN refund_method m ON m.refund_id = r.id"
        f" WHERE r.sale_id = {sale_id} AND m.given_by = '{INVOICE}')"
    )


def _refunded(sale_id: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM refund r JOIN refund_method m ON m.refund_id = r.id"
        f" WHERE r.sale_id = {sale_id} AND NOT m.held AND m.method = '{INVOICE}' AND m.given_by <> '{INVOICE}')"
    )


SINGLE = f"""
    SELECT v.sale_id AS number, s.at, s.clerk, v.customer, v.note, v.amount,
        {_returned("v.sale_id")} AS returned,
        i.id AS payment, i.at AS paid_at, i.way, i.amount AS settled, i.paid, i.note AS paid_note,
        i.clerk AS paid_clerk, i.authorised_by,
        {_refunded("v.sale_id")} AS refunded
    FROM invoice v
    CROSS JOIN sale s ON s.id = v.sale_id
    LEFT JOIN invoice_payment i ON i.invoice_id = v.sale_id AND {STANDING}
    WHERE v.sale_id = ?
"""


def _counts_sql(source: str) -> str:
    return f"""
    WITH summary AS MATERIALIZED (
        SELECT v.amount, {_returned("v.sale_id")} AS returned, i.id AS payment
        {source}
    )
    SELECT coalesce(sum({OWED}), 0), coalesce(sum(CASE WHEN {OWED} THEN amount - returned ELSE 0 END), 0),
        coalesce(sum(NOT ({OWED})), 0)
    FROM summary
"""


def _invoices_sql(where: str, source: str) -> str:
    # OFFSET prevents SQLite from flattening the ordered base into the filter and
    # evaluating returned twice. The page consumes the base as a stream.
    return f"""
        WITH base AS (
            SELECT v.sale_id AS number, v.amount, {_returned("v.sale_id")} AS returned, i.id AS payment
            {source}
            ORDER BY v.sale_id DESC LIMIT -1 OFFSET 0
        ),
        page AS MATERIALIZED (
            SELECT number, returned, payment FROM base WHERE {where} LIMIT ? OFFSET ?
        )
        SELECT v.sale_id AS number, s.at, s.clerk, v.customer, v.note, v.amount, b.returned,
            i.id AS payment, i.at AS paid_at, i.way, i.amount AS settled, i.paid, i.note AS paid_note,
            i.clerk AS paid_clerk, i.authorised_by,
            {_refunded("v.sale_id")} AS refunded
        FROM page b
        CROSS JOIN invoice v ON v.sale_id = b.number
        CROSS JOIN sale s ON s.id = b.number
        LEFT JOIN invoice_payment i ON i.id = b.payment
        ORDER BY b.number DESC
    """


class InvoiceStore:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    @staticmethod
    def _like(text: str) -> str:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def _source(self, query: str = "", bounds: tuple[int, int] | None = None) -> tuple[str, list[object]]:
        source = "FROM invoice v"
        if bounds is not None:
            source += " CROSS JOIN sale s ON s.id = v.sale_id"
        source += f" LEFT JOIN invoice_payment i ON i.invoice_id = v.sale_id AND {STANDING}"
        clauses: list[str] = []
        params: list[object] = []
        if bounds is not None:
            clauses.append("CAST(strftime('%s', s.at) AS INTEGER) >= ? AND CAST(strftime('%s', s.at) AS INTEGER) < ?")
            params.extend(bounds)
        cleaned = query.strip()
        if cleaned:
            pattern = self._like(cleaned)
            clauses.append(
                "(v.customer LIKE ? ESCAPE '\\' OR CAST(v.sale_id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR v.note LIKE ? ESCAPE '\\' OR coalesce(i.note, '') LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern, pattern])
        if clauses:
            source += " WHERE " + " AND ".join(clauses)
        return source, params

    def customers(self, query: str = "") -> list[str]:
        """Active customers from the unified directory, matching name, phone, or email; recently used first."""
        cleaned = query.strip()
        params: list[object] = []
        where = "WHERE c.active = 1"
        if cleaned:
            pattern = self._like(cleaned)
            where += " AND (c.name LIKE ? ESCAPE '\\' OR c.phone LIKE ? ESCAPE '\\' OR c.email LIKE ? ESCAPE '\\')"
            params.extend([pattern, pattern, pattern])
        rows = self.db.execute(
            f"SELECT c.name FROM customer c"
            f" LEFT JOIN sale s ON s.customer_id = c.id"
            f" {where}"
            f" GROUP BY c.id"
            f" ORDER BY coalesce(max(s.id), 0) DESC, c.name COLLATE NOCASE",
            params,
        ).fetchall()
        return [str(name) for (name,) in rows]

    def invoice(self, number: int) -> Invoice:
        row = self.db.execute(SINGLE, (number,)).fetchone()
        if not row:
            raise ValueError("there is no such invoice")
        return _invoice(row)

    def invoices(
        self,
        owed: bool,
        limit: int,
        offset: int = 0,
        *,
        query: str = "",
        bounds: tuple[int, int] | None = None,
    ) -> list[Invoice]:
        """Those still owed, or the others, newest first."""
        where = OWED if owed else f"NOT ({OWED})"
        source, params = self._source(query, bounds)
        rows = self.db.execute(_invoices_sql(where, source), (*params, limit, offset))
        return [_invoice(row) for row in rows]

    def counts(self, *, query: str = "", bounds: tuple[int, int] | None = None) -> tuple[int, int, int]:
        """How many are owed, what they come to, and how many are not owed."""
        source, params = self._source(query, bounds)
        count, owed, others = self.db.execute(_counts_sql(source), params).fetchone()
        return int(count), int(owed), int(others)

    def _for_request(self, request: str) -> tuple[int, str, int, bool] | None:
        row = self.db.execute(
            "SELECT invoice_id, way, amount, reverses FROM invoice_payment WHERE request = ?", (request,)
        ).fetchone()
        return (row[0], row[1], row[2], row[3] is not None) if row else None

    def mark_paid(
        self, request: str, number: int, way: str, owed: int, paid: int, note: str, clerk: str, authorised_by: str
    ) -> bool:
        """Record that an invoice is paid in full, and say whether that is new.

        `owed` is what the admin was shown. If a refund has changed it since, nothing is written.
        Repeating a request writes nothing.
        """
        with transaction(self.db):
            if found := self._for_request(request):
                if found != (number, way, owed, False):
                    raise ValueError("that request already recorded something else")
                return False
            invoice = self.invoice(number)
            if invoice.payment:
                raise ValueError("that invoice is already paid")
            if not invoice.owed or invoice.owed != owed:
                raise ValueError("what is owed has changed; look at the invoice again")
            self._insert(request, number, way, owed, paid, note, clerk, authorised_by, None)
            return True

    def undo_paid(self, request: str, number: int, reason: str, clerk: str, authorised_by: str) -> bool:
        """Add the entry that says an invoice was not paid after all, and say whether that is new."""
        with transaction(self.db):
            if found := self._for_request(request):
                if found[0] != number or not found[3]:
                    raise ValueError("that request already recorded something else")
                return False
            invoice = self.invoice(number)
            wrong = invoice.payment
            if wrong is None:
                raise ValueError("that invoice is not marked as paid")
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


def _invoice(row: tuple[object, ...]) -> Invoice:
    payment = InvoicePayment(*row[7:15]) if row[7] is not None else None  # type: ignore[arg-type]
    return Invoice(*row[:7], payment, bool(row[15]))  # type: ignore[arg-type, call-arg]
