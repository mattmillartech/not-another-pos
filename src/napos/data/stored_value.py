"""Persistence for the append-only stored-value ledger (gift cards and store credit)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ..domain.stored_value import (
    ENTRY_ADJUSTMENT,
    ENTRY_ISSUE,
    ENTRY_REDEEM,
    ENTRY_REFUND_CREDIT,
    ENTRY_REFUND_DEBIT,
    ENTRY_RELOAD,
    ENTRY_REVERSAL,
    KIND_GIFT_CARD,
    KIND_STORE_CREDIT,
    CardSummary,
    StoredValueCard,
    StoredValueEntry,
    StoredValueSummary,
    check_adjustment,
    check_load_amount,
    generate_code,
    validate_code,
)
from .database import Connection, transaction


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class StoredValueStore:
    """Append-only queries and writes for `stored_value_card` and `stored_value_entry`."""

    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    def card(self, code: str) -> StoredValueCard | None:
        try:
            normalized = validate_code(code)
        except ValueError:
            return None
        row = self.db.execute(
            "SELECT code, created_at, kind, initial_amount, clerk, sale_id, refund_id"
            " FROM stored_value_card WHERE code = ?",
            (normalized,),
        ).fetchone()
        if not row:
            return None
        return StoredValueCard(
            str(row[0]),
            str(row[1]),
            str(row[2]),
            int(row[3]),
            str(row[4]),
            int(row[5]) if row[5] is not None else None,
            int(row[6]) if row[6] is not None else None,
        )

    def balance(self, code: str) -> int:
        normalized = validate_code(code)
        row = self.db.execute(
            "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE code = ?",
            (normalized,),
        ).fetchone()
        return int(row[0]) if row else 0

    def balance_after(
        self, code: str, *, sale_id: int | None = None, checkout: str = "", refund_id: int | None = None
    ) -> int:
        """The balance as it stood once that sale or refund had moved the card: what a reprint shows."""
        normalized = validate_code(code)
        row = self.db.execute(
            "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE code = ? AND id <= coalesce("
            " (SELECT max(id) FROM stored_value_entry WHERE code = ?"
            "  AND (sale_id = ? OR refund_id = ? OR (checkout <> '' AND checkout = ?))), ?)",
            (normalized, normalized, sale_id, refund_id, checkout, 1 << 62),
        ).fetchone()
        return int(row[0])

    def held(self, checkout: str, code: str) -> int:
        """What an unfinished or saved checkout now has off this card: redeemed less given back."""
        row = self.db.execute(
            "SELECT coalesce(-sum(amount), 0) FROM stored_value_entry"
            " WHERE checkout = ? AND code = ? AND kind IN (?, ?)",
            (checkout, validate_code(code), ENTRY_REDEEM, ENTRY_REVERSAL),
        ).fetchone()
        return int(row[0])

    @staticmethod
    def _entry(row: tuple[object, ...]) -> StoredValueEntry:
        return StoredValueEntry(
            int(row[0]),  # type: ignore[call-overload]
            str(row[1]),
            str(row[2]),
            str(row[3]),
            str(row[4]),
            int(row[5]),  # type: ignore[call-overload]
            int(row[6]) if row[6] is not None else None,  # type: ignore[call-overload]
            int(row[7]) if row[7] is not None else None,  # type: ignore[call-overload]
            str(row[8]),
            str(row[9]),
            str(row[10]),
            str(row[11]),
        )

    def entries(self, code: str) -> list[StoredValueEntry]:
        normalized = validate_code(code)
        rows = self.db.execute(
            "SELECT id, request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note"
            " FROM stored_value_entry WHERE code = ? ORDER BY id ASC",
            (normalized,),
        ).fetchall()
        return [self._entry(row) for row in rows]

    def entries_page(self, code: str, limit: int = 50, offset: int = 0) -> tuple[list[StoredValueEntry], int]:
        """Return one newest-first page of entries for `code` together with the total entry count."""
        normalized = validate_code(code)
        total = int(
            self.db.execute(
                "SELECT count(*) FROM stored_value_entry WHERE code = ?",
                (normalized,),
            ).fetchone()[0]
        )
        if limit <= 0 or total == 0:
            return [], total
        rows = self.db.execute(
            "SELECT id, request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note"
            " FROM stored_value_entry WHERE code = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (normalized, limit, offset),
        ).fetchall()
        return [self._entry(row) for row in rows], total

    def summary(self, code: str) -> CardSummary | None:
        card = self.card(code)
        if card is None:
            return None
        history = tuple(self.entries(card.code))
        return CardSummary(card, sum(entry.amount for entry in history), history)

    @staticmethod
    def _like(text: str) -> str:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def card_count(self, query: str = "") -> int:
        cleaned = query.strip()
        if not cleaned:
            return int(self.db.execute("SELECT count(*) FROM stored_value_card").fetchone()[0])
        pattern = self._like(cleaned)
        return int(
            self.db.execute(
                "SELECT count(*) FROM stored_value_card WHERE code LIKE ? ESCAPE '\\' OR clerk LIKE ? ESCAPE '\\'",
                (pattern, pattern),
            ).fetchone()[0]
        )

    def list_cards(self, query: str = "", limit: int = 50, offset: int = 0) -> list[tuple[StoredValueCard, int]]:
        cleaned = query.strip()
        params: list[object] = []
        where = ""
        if cleaned:
            pattern = self._like(cleaned)
            where = " WHERE c.code LIKE ? ESCAPE '\\' OR c.clerk LIKE ? ESCAPE '\\'"
            params.extend([pattern, pattern])
        rows = self.db.execute(
            "SELECT c.code, c.created_at, c.kind, c.initial_amount, c.clerk, c.sale_id, c.refund_id,"
            " coalesce(b.balance, 0)"
            f" FROM stored_value_card c LEFT JOIN stored_value_balance b ON b.code = c.code{where}"
            " ORDER BY c.created_at DESC, c.code ASC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [
            (
                StoredValueCard(
                    str(row[0]),
                    str(row[1]),
                    str(row[2]),
                    int(row[3]),
                    str(row[4]),
                    int(row[5]) if row[5] is not None else None,
                    int(row[6]) if row[6] is not None else None,
                ),
                int(row[7]),
            )
            for row in rows
        ]

    def total_liability(self) -> int:
        """Total unredeemed stored-value balance across all cards."""
        row = self.db.execute("SELECT total_liability FROM stored_value_totals WHERE id = 1").fetchone()
        return int(row[0]) if row else 0

    def _outstanding_as_of(self, as_of: tuple[str, tuple[int, ...]]) -> int:
        predicate, params = as_of
        if predicate == "1" and not params:
            return self.total_liability()
        if predicate.strip() == "e.id <= ?" and len(params) == 1:
            upto_id = params[0]
            row = self.db.execute(
                "SELECT total_liability, last_entry_id FROM stored_value_totals WHERE id = 1"
            ).fetchone()
            total_liability = int(row[0]) if row else 0
            last_entry_id = int(row[1]) if row else 0
            if upto_id >= last_entry_id:
                return total_liability
            if upto_id > last_entry_id // 2:
                after = int(
                    self.db.execute(
                        "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE id > ?",
                        (upto_id,),
                    ).fetchone()[0]
                )
                return total_liability - after
            return int(
                self.db.execute(
                    "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE id <= ?",
                    (upto_id,),
                ).fetchone()[0]
            )
        return int(
            self.db.execute(
                f"SELECT coalesce(sum(e.amount), 0) FROM stored_value_entry e WHERE {predicate}", params
            ).fetchone()[0]
        )

    def period_summary(
        self, where: str, values: tuple[int, ...], as_of: tuple[str, tuple[int, ...]] = ("1", ())
    ) -> StoredValueSummary:
        """Stored-value flows of a report or day-close slice, and the liability at the end of it (`as_of`)."""
        totals: dict[str, int] = {}
        for kind, total in self.db.execute(
            f"SELECT e.kind, coalesce(sum(e.amount), 0) FROM stored_value_entry e WHERE {where} GROUP BY e.kind",
            values,
        ).fetchall():
            totals[str(kind)] = int(total)
        return StoredValueSummary(
            issued=totals.get(ENTRY_ISSUE, 0),
            reloaded=totals.get(ENTRY_RELOAD, 0),
            refund_credited=totals.get(ENTRY_REFUND_CREDIT, 0),
            redeemed=-totals.get(ENTRY_REDEEM, 0),
            reversed_amount=totals.get(ENTRY_REVERSAL, 0),
            adjusted=totals.get(ENTRY_ADJUSTMENT, 0),
            outstanding=self._outstanding_as_of(as_of),
            refunded=-totals.get(ENTRY_REFUND_DEBIT, 0),
        )

    def generate_unique_code(self, prefix: str = "GC") -> str:
        """Generate a unique code not currently in `stored_value_card`."""
        for _ in range(64):
            candidate = generate_code(prefix)
            if not self.db.execute(
                "SELECT 1 FROM stored_value_card WHERE code = ? UNION ALL SELECT 1 FROM parked_line"
                " WHERE gift_card_code = ? UNION ALL SELECT 1 FROM pending_line WHERE gift_card_code = ?",
                (candidate, candidate, candidate),
            ).fetchone():
                return candidate
        raise RuntimeError("could not generate a unique gift card code")

    # ----- in-transaction ledger writes (caller owns transaction) -----

    def issue_in_tx(
        self,
        *,
        request: str,
        code: str,
        amount: int,
        clerk: str,
        kind: str = KIND_GIFT_CARD,
        sale_id: int | None = None,
        refund_id: int | None = None,
        note: str = "",
        at: str = "",
    ) -> int:
        """Create a new card and record its initial credit entry inside an active transaction."""
        normalized = validate_code(code)
        check_load_amount(amount)
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return self.balance(normalized)
        if self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (normalized,)).fetchone():
            raise ValueError(f"Gift card {normalized} already exists. Use reload instead.")
        timestamp = at or self.clock()
        self.db.execute(
            "INSERT INTO stored_value_card (code, created_at, kind, initial_amount, clerk, sale_id, refund_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (normalized, timestamp, kind, amount, clerk, sale_id, refund_id),
        )
        entry_kind = ENTRY_REFUND_CREDIT if kind == KIND_STORE_CREDIT and refund_id is not None else ENTRY_ISSUE
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, '', ?)",
            (request, normalized, timestamp, entry_kind, amount, sale_id, refund_id, clerk, note),
        )
        return self.balance(normalized)

    def reload_in_tx(
        self,
        *,
        request: str,
        code: str,
        amount: int,
        clerk: str,
        sale_id: int | None = None,
        note: str = "",
        at: str = "",
    ) -> int:
        """Add value to an existing stored-value card inside an active transaction."""
        normalized = validate_code(code)
        check_load_amount(amount)
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return self.balance(normalized)
        if not self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (normalized,)).fetchone():
            raise ValueError(f"Gift card {normalized} was not found.")
        timestamp = at or self.clock()
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, '', ?, '', ?)",
            (request, normalized, timestamp, ENTRY_RELOAD, amount, sale_id, clerk, note),
        )
        return self.balance(normalized)

    def refund_credit_in_tx(
        self,
        *,
        request: str,
        code: str,
        amount: int,
        clerk: str,
        refund_id: int,
        note: str = "",
        at: str = "",
    ) -> int:
        """Credit a new or existing card from a refund inside an active transaction."""
        normalized = validate_code(code)
        if type(amount) is not int or amount <= 0:
            raise ValueError("Store credit amount must be above zero.")
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return self.balance(normalized)
        timestamp = at or self.clock()
        if not self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (normalized,)).fetchone():
            self.db.execute(
                "INSERT INTO stored_value_card (code, created_at, kind, initial_amount, clerk, sale_id, refund_id)"
                " VALUES (?, ?, ?, ?, ?, NULL, ?)",
                (normalized, timestamp, KIND_STORE_CREDIT, amount, clerk, refund_id),
            )
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, NULL, ?, '', ?, '', ?)",
            (request, normalized, timestamp, ENTRY_REFUND_CREDIT, amount, refund_id, clerk, note),
        )
        return self.balance(normalized)

    def redeem_in_tx(
        self,
        *,
        request: str,
        code: str,
        amount: int,
        clerk: str,
        checkout: str = "",
        sale_id: int | None = None,
        note: str = "",
        at: str = "",
    ) -> int:
        """Deduct `amount` (positive cents) from a card inside an active transaction. Idempotent by `request`."""
        normalized = validate_code(code)
        if type(amount) is not int or amount <= 0:
            raise ValueError("Redemption amount must be above zero.")
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return self.balance(normalized)
        if not self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (normalized,)).fetchone():
            raise ValueError(f"Gift card {normalized} was not found.")
        current = self.balance(normalized)
        if amount > current:
            raise ValueError("Redemption amount exceeds the card balance.")
        timestamp = at or self.clock()
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, '', ?)",
            (request, normalized, timestamp, ENTRY_REDEEM, -amount, sale_id, checkout, clerk, note),
        )
        return current - amount

    def refund_debit_in_tx(self, *, request: str, code: str, amount: int, clerk: str, refund_id: int) -> None:
        """Take back what a refunded gift card sale or reload put on the card."""
        normalized = validate_code(code)
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, NULL, ?, '', ?, '', '')",
            (request, normalized, self.clock(), ENTRY_REFUND_DEBIT, -amount, refund_id, clerk),
        )

    def reverse_in_tx(
        self,
        *,
        request: str,
        code: str,
        amount: int,
        clerk: str,
        authorised_by: str,
        checkout: str = "",
        note: str = "",
        at: str = "",
    ) -> int:
        """Restore `amount` (positive cents) to a card when reversing an unfinished checkout."""
        normalized = validate_code(code)
        if type(amount) is not int or amount <= 0:
            raise ValueError("Reversal amount must be above zero.")
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return self.balance(normalized)
        timestamp = at or self.clock()
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?)",
            (request, normalized, timestamp, ENTRY_REVERSAL, amount, checkout, clerk, authorised_by, note),
        )
        return self.balance(normalized)

    def adjust(
        self,
        request: str,
        code: str,
        delta: int,
        clerk: str,
        authorised_by: str,
        reason: str,
    ) -> StoredValueEntry:
        """Record an admin-approved balance adjustment (e.g., voiding a lost card or correcting a balance)."""
        normalized = validate_code(code)
        with transaction(self.db):
            existing = self.db.execute(
                "SELECT id, request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note"
                " FROM stored_value_entry WHERE request = ?",
                (request,),
            ).fetchone()
            if existing:
                return StoredValueEntry(
                    int(existing[0]),
                    str(existing[1]),
                    str(existing[2]),
                    str(existing[3]),
                    str(existing[4]),
                    int(existing[5]),
                    int(existing[6]) if existing[6] is not None else None,
                    int(existing[7]) if existing[7] is not None else None,
                    str(existing[8]),
                    str(existing[9]),
                    str(existing[10]),
                    str(existing[11]),
                )
            if not self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (normalized,)).fetchone():
                raise ValueError(f"Gift card {normalized} was not found.")
            current = self.balance(normalized)
            cleaned = check_adjustment(current, delta, reason, authorised_by)
            timestamp = self.clock()
            entry_id = int(
                self.db.execute(
                    "INSERT INTO stored_value_entry"
                    " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
                    " VALUES (?, ?, ?, ?, ?, NULL, NULL, '', ?, ?, ?)",
                    (request, normalized, timestamp, ENTRY_ADJUSTMENT, delta, clerk, authorised_by, cleaned),
                ).lastrowid
            )
        return StoredValueEntry(
            entry_id,
            request,
            normalized,
            timestamp,
            ENTRY_ADJUSTMENT,
            delta,
            None,
            None,
            "",
            clerk,
            authorised_by,
            cleaned,
        )
