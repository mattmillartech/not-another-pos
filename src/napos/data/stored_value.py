"""Persistence for the append-only stored-value ledger (gift cards and store credit)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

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
from .database import Connection, like_pattern, transaction


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class StoredValueStore:
    """Append-only queries and writes for `stored_value_card` and `stored_value_entry`."""

    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    @staticmethod
    def _card_from_row(row: tuple[Any, ...]) -> StoredValueCard:
        return StoredValueCard(
            str(row[0]),
            str(row[1]),
            str(row[2]),
            int(row[3]),
            str(row[4]),
            int(row[5]) if row[5] is not None else None,
            int(row[6]) if row[6] is not None else None,
        )

    @staticmethod
    def _entry_from_row(row: tuple[Any, ...]) -> StoredValueEntry:
        return StoredValueEntry(
            int(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]),
            str(row[4]),
            int(row[5]),
            int(row[6]) if row[6] is not None else None,
            int(row[7]) if row[7] is not None else None,
            str(row[8]),
            str(row[9]),
            str(row[10]),
            str(row[11]),
        )

    def _retry(
        self,
        request: str,
        code: str,
        kind: str,
        amount: int,
        clerk: str,
        *,
        at: str = "",
        sale_id: int | None = None,
        refund_id: int | None = None,
        checkout: str = "",
        authorised_by: str = "",
        note: str = "",
        card_kind: str | None = None,
    ) -> StoredValueEntry | None:
        row = self.db.execute(
            "SELECT id, request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note"
            " FROM stored_value_entry WHERE request = ?",
            (request,),
        ).fetchone()
        if row is None:
            return None
        expected = (code, at or row[3], kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)
        if (
            type(amount) is not int
            or row[2:] != expected
            or (
                card_kind is not None
                and not self.db.execute(
                    "SELECT 1 FROM stored_value_card WHERE code = ? AND kind = ?", (code, card_kind)
                ).fetchone()
            )
        ):
            raise ValueError("Request already used for a different card operation.")
        return self._entry_from_row(row)

    def _card_exists(self, code: str) -> bool:
        return self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (code,)).fetchone() is not None

    def _insert_entry(
        self,
        request: str,
        code: str,
        at: str,
        kind: str,
        amount: int,
        clerk: str,
        *,
        sale_id: int | None = None,
        refund_id: int | None = None,
        checkout: str = "",
        authorised_by: str = "",
        note: str = "",
    ) -> int:
        cursor = self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note),
        )
        return int(cursor.lastrowid)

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
        return self._card_from_row(row)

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

    def entries(self, code: str) -> list[StoredValueEntry]:
        normalized = validate_code(code)
        rows = self.db.execute(
            "SELECT id, request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note"
            " FROM stored_value_entry WHERE code = ? ORDER BY id ASC",
            (normalized,),
        ).fetchall()
        return [self._entry_from_row(row) for row in rows]

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        """Share the outer transaction or start a deferred read transaction."""
        if self.db.in_transaction:
            yield
            return
        already_readonly = self.db.execute("PRAGMA query_only").fetchone()[0]
        self.db.execute("PRAGMA query_only = ON")
        try:
            self.db.execute("BEGIN")
            try:
                yield
            finally:
                self.db.rollback()
        finally:
            if not already_readonly:
                self.db.execute("PRAGMA query_only = OFF")

    def entries_page(self, code: str, limit: int = 50, offset: int = 0) -> tuple[list[StoredValueEntry], int]:
        """Return one newest-first page of entries for `code` together with the total entry count."""
        with self.read_snapshot():
            return self._entries_page(code, limit, offset)

    def _entries_page(self, code: str, limit: int, offset: int) -> tuple[list[StoredValueEntry], int]:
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
        return [self._entry_from_row(row) for row in rows], total

    def summary(self, code: str) -> CardSummary | None:
        card = self.card(code)
        if card is None:
            return None
        history = tuple(self.entries(card.code))
        return CardSummary(card, sum(entry.amount for entry in history), history)

    def card_count(self, query: str = "") -> int:
        cleaned = query.strip()
        if not cleaned:
            return int(self.db.execute("SELECT count(*) FROM stored_value_card").fetchone()[0])
        pattern = like_pattern(cleaned)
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
            pattern = like_pattern(cleaned)
            where = " WHERE c.code LIKE ? ESCAPE '\\' OR c.clerk LIKE ? ESCAPE '\\'"
            params.extend([pattern, pattern])
        rows = self.db.execute(
            "SELECT c.code, c.created_at, c.kind, c.initial_amount, c.clerk, c.sale_id, c.refund_id,"
            " coalesce(b.balance, 0)"
            f" FROM stored_value_card c LEFT JOIN stored_value_balance b ON b.code = c.code{where}"
            " ORDER BY c.created_at DESC, c.code ASC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [(self._card_from_row(row), int(row[7])) for row in rows]

    def total_liability(self) -> int:
        """Total unredeemed stored-value balance across all cards."""
        row = self.db.execute("SELECT total_liability FROM stored_value_totals WHERE id = 1").fetchone()
        return int(row[0]) if row else 0

    def has_outstanding_balance(self) -> bool:
        """Whether any stored-value card (gift card or store credit) has a non-zero balance."""
        return self.db.execute("SELECT 1 FROM stored_value_balance WHERE balance <> 0 LIMIT 1").fetchone() is not None

    def _outstanding_as_of(self, as_of: tuple[str, tuple[int, ...]]) -> int:
        predicate, params = as_of
        if predicate == "1" and not params:
            return self.total_liability()
        if predicate.strip() == "e.id <= ?" and len(params) == 1:
            # Both the cached total and the compensating entries must come
            # from one snapshot even when a second connection commits a sale.
            row = self.db.execute(
                """SELECT CASE
                    WHEN ?1 >= last_entry_id THEN total_liability
                    WHEN ?1 > last_entry_id / 2 THEN total_liability -
                        (SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE id > ?1)
                    ELSE (SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE id <= ?1)
                END FROM stored_value_totals WHERE id = 1""",
                params,
            ).fetchone()
            return int(row[0])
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

    # ----- transactional ledger writes (re-entrant via savepoints) -----

    def issue(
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
        """Create a new card and record its initial credit entry atomically."""
        normalized = validate_code(code)
        check_load_amount(amount)
        with transaction(self.db):
            entry_kind = ENTRY_REFUND_CREDIT if kind == KIND_STORE_CREDIT and refund_id is not None else ENTRY_ISSUE
            if self._retry(
                request,
                normalized,
                entry_kind,
                amount,
                clerk,
                sale_id=sale_id,
                refund_id=refund_id,
                note=note,
                at=at,
                card_kind=kind,
            ):
                return self.balance(normalized)
            if self._card_exists(normalized):
                raise ValueError(f"Gift card {normalized} already exists. Use reload instead.")
            timestamp = at or self.clock()
            self.db.execute(
                "INSERT INTO stored_value_card (code, created_at, kind, initial_amount, clerk, sale_id, refund_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (normalized, timestamp, kind, amount, clerk, sale_id, refund_id),
            )
            self._insert_entry(
                request,
                normalized,
                timestamp,
                entry_kind,
                amount,
                clerk,
                sale_id=sale_id,
                refund_id=refund_id,
                note=note,
            )
            return self.balance(normalized)

    def reload(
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
        """Add value to an existing stored-value card atomically."""
        normalized = validate_code(code)
        check_load_amount(amount)
        with transaction(self.db):
            if self._retry(request, normalized, ENTRY_RELOAD, amount, clerk, sale_id=sale_id, note=note, at=at):
                return self.balance(normalized)
            if not self._card_exists(normalized):
                raise ValueError(f"Gift card {normalized} was not found.")
            timestamp = at or self.clock()
            self._insert_entry(
                request,
                normalized,
                timestamp,
                ENTRY_RELOAD,
                amount,
                clerk,
                sale_id=sale_id,
                note=note,
            )
            return self.balance(normalized)

    def refund_credit(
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
        """Credit a new or existing card from a refund atomically."""
        normalized = validate_code(code)
        if type(amount) is not int or amount <= 0:
            raise ValueError("Store credit amount must be above zero.")
        with transaction(self.db):
            if self._retry(
                request, normalized, ENTRY_REFUND_CREDIT, amount, clerk, refund_id=refund_id, note=note, at=at
            ):
                return self.balance(normalized)
            timestamp = at or self.clock()
            if not self._card_exists(normalized):
                self.db.execute(
                    "INSERT INTO stored_value_card (code, created_at, kind, initial_amount, clerk, sale_id, refund_id)"
                    " VALUES (?, ?, ?, ?, ?, NULL, ?)",
                    (normalized, timestamp, KIND_STORE_CREDIT, amount, clerk, refund_id),
                )
            self._insert_entry(
                request,
                normalized,
                timestamp,
                ENTRY_REFUND_CREDIT,
                amount,
                clerk,
                refund_id=refund_id,
                note=note,
            )
            return self.balance(normalized)

    def redeem(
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
        """Deduct `amount` (positive cents) from a card atomically. Idempotent by `request`."""
        normalized = validate_code(code)
        if type(amount) is not int or amount <= 0:
            raise ValueError("Redemption amount must be above zero.")
        with transaction(self.db):
            if self._retry(
                request, normalized, ENTRY_REDEEM, -amount, clerk, sale_id=sale_id, checkout=checkout, note=note, at=at
            ):
                return self.balance(normalized)
            if not self._card_exists(normalized):
                raise ValueError(f"Gift card {normalized} was not found.")
            current = self.balance(normalized)
            if amount > current:
                raise ValueError("Redemption amount exceeds the card balance.")
            timestamp = at or self.clock()
            self._insert_entry(
                request,
                normalized,
                timestamp,
                ENTRY_REDEEM,
                -amount,
                clerk,
                sale_id=sale_id,
                checkout=checkout,
                note=note,
            )
            return current - amount

    def refund_debit(self, *, request: str, code: str, amount: int, clerk: str, refund_id: int) -> None:
        """Take back what a refunded gift card sale or reload put on the card."""
        normalized = validate_code(code)
        with transaction(self.db):
            if self._retry(request, normalized, ENTRY_REFUND_DEBIT, -amount, clerk, refund_id=refund_id):
                return
            self._insert_entry(
                request,
                normalized,
                self.clock(),
                ENTRY_REFUND_DEBIT,
                -amount,
                clerk,
                refund_id=refund_id,
            )

    def reverse(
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
        with transaction(self.db):
            if self._retry(
                request,
                normalized,
                ENTRY_REVERSAL,
                amount,
                clerk,
                checkout=checkout,
                authorised_by=authorised_by,
                note=note,
                at=at,
            ):
                return self.balance(normalized)
            timestamp = at or self.clock()
            self._insert_entry(
                request,
                normalized,
                timestamp,
                ENTRY_REVERSAL,
                amount,
                clerk,
                checkout=checkout,
                authorised_by=authorised_by,
                note=note,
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
            existing = self._retry(
                request,
                normalized,
                ENTRY_ADJUSTMENT,
                delta,
                clerk,
                authorised_by=authorised_by,
                note=" ".join(reason.split()),
            )
            if existing:
                return existing
            if not self._card_exists(normalized):
                raise ValueError(f"Gift card {normalized} was not found.")
            current = self.balance(normalized)
            cleaned = check_adjustment(current, delta, reason, authorised_by)
            timestamp = self.clock()
            entry_id = self._insert_entry(
                request,
                normalized,
                timestamp,
                ENTRY_ADJUSTMENT,
                delta,
                clerk,
                authorised_by=authorised_by,
                note=cleaned,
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
