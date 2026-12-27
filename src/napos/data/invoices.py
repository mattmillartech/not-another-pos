"""Read what customers owe on invoices, and record how each was paid."""

from __future__ import annotations

from ..domain.invoices import Invoice, InvoicePayment
from ..domain.refunds import INVOICE
from .database import transaction
from .store import STANDING, Store

# An invoice gets smaller with a refund only while it is owed. Once it is paid, the refund gives money back.
ROWS = f"""
    SELECT s.id AS number, s.at, s.clerk, v.customer, v.note, v.amount,
        (SELECT coalesce(sum(m.amount), 0) FROM refund r JOIN refund_method m ON m.refund_id = r.id
         WHERE r.sale_id = s.id AND m.given_by = '{INVOICE}') AS returned,
        i.id AS payment, i.at AS paid_at, i.way, i.amount AS settled, i.paid, i.note AS paid_note,
        i.clerk AS paid_clerk, i.authorised_by,
        EXISTS (SELECT 1 FROM refund r JOIN refund_method m ON m.refund_id = r.id
         WHERE r.sale_id = s.id AND NOT m.held AND m.method = '{INVOICE}' AND m.given_by <> '{INVOICE}') AS refunded
    FROM invoice v JOIN sale s ON s.id = v.sale_id
    LEFT JOIN invoice_payment i ON i.invoice_id = v.sale_id AND {STANDING}
"""
OWED = "payment IS NULL AND amount > returned"


class InvoiceStore:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    @staticmethod
    def _like(text: str) -> str:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def _where(self, query: str = "", bounds: tuple[int, int] | None = None) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if bounds is not None:
            clauses.append("CAST(strftime('%s', at) AS INTEGER) >= ? AND CAST(strftime('%s', at) AS INTEGER) < ?")
            params.extend(bounds)
        cleaned = query.strip()
        if cleaned:
            pattern = self._like(cleaned)
            clauses.append(
                "(customer LIKE ? ESCAPE '\\' OR CAST(number AS TEXT) LIKE ? ESCAPE '\\'"
                " OR note LIKE ? ESCAPE '\\' OR coalesce(paid_note, '') LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern, pattern])
        return " AND ".join(clauses), params

    def customers(self, query: str = "") -> list[str]:
        """Everyone who has had an invoice, the latest first, each as they were last written."""
        rows = self.db.execute(
            "SELECT customer, max(sale_id) FROM invoice GROUP BY customer COLLATE NOCASE ORDER BY max(sale_id) DESC"
        )
        names = [name for name, _ in rows]
        cleaned = query.strip().casefold()
        if not cleaned:
            return names
        return [name for name in names if cleaned in name.casefold()]

    def invoice(self, number: int) -> Invoice:
        row = self.db.execute(f"{ROWS} WHERE s.id = ?", (number,)).fetchone()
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
        extra, params = self._where(query, bounds)
        if extra:
            where = f"({where}) AND {extra}"
        rows = self.db.execute(
            f"SELECT * FROM ({ROWS}) WHERE {where} ORDER BY number DESC LIMIT ? OFFSET ?", (*params, limit, offset)
        )
        return [_invoice(row) for row in rows]

    def counts(self, *, query: str = "", bounds: tuple[int, int] | None = None) -> tuple[int, int, int]:
        """How many are owed, what they come to, and how many are not owed."""
        extra, params = self._where(query, bounds)
        suffix = f" WHERE {extra}" if extra else ""
        count, owed, others = self.db.execute(
            f"SELECT coalesce(sum({OWED}), 0), coalesce(sum(CASE WHEN {OWED} THEN amount - returned ELSE 0 END), 0),"
            f" coalesce(sum(NOT ({OWED})), 0) FROM ({ROWS}){suffix}",
            params,
        ).fetchone()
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
