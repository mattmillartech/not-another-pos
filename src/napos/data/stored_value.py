"""Persistence for the append-only stored-value ledger (gift cards and store credit)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ..domain.stored_value import (
    ENTRY_ADJUSTMENT,
    ENTRY_ISSUE,
    ENTRY_REDEEM,
    ENTRY_REFUND_CREDIT,
    ENTRY_REFUND_VOID,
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

    def balance_at_sale(self, code: str, sale_id: int, checkout: str = "") -> int:
        """Card balance as of the end of `sale_id` (or `checkout` for pending-recorded redemptions)."""
        normalized = validate_code(code)
        if checkout:
            row = self.db.execute(
                "SELECT max(id) FROM stored_value_entry WHERE code = ? AND (sale_id = ? OR checkout = ?)",
                (normalized, sale_id, checkout),
            ).fetchone()
        else:
            row = self.db.execute(
                "SELECT max(id) FROM stored_value_entry WHERE code = ? AND sale_id = ?",
                (normalized, sale_id),
            ).fetchone()
        entry_id = int(row[0]) if row and row[0] is not None else None
        if entry_id is None:
            return self.balance(normalized)
        bal = self.db.execute(
            "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE code = ? AND id <= ?",
            (normalized, entry_id),
        ).fetchone()
        return int(bal[0]) if bal else 0

    def balance_at_refund(self, code: str, refund_id: int) -> int:
        """Card balance as of the end of `refund_id`."""
        normalized = validate_code(code)
        row = self.db.execute(
            "SELECT max(id) FROM stored_value_entry WHERE code = ? AND refund_id = ?",
            (normalized, refund_id),
        ).fetchone()
        entry_id = int(row[0]) if row and row[0] is not None else None
        if entry_id is None:
            return self.balance(normalized)
        bal = self.db.execute(
            "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE code = ? AND id <= ?",
            (normalized, entry_id),
        ).fetchone()
        return int(bal[0]) if bal else 0

    def entries(self, code: str) -> list[StoredValueEntry]:
        normalized = validate_code(code)
        rows = self.db.execute(
            "SELECT id, request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note"
            " FROM stored_value_entry WHERE code = ? ORDER BY id ASC",
            (normalized,),
        ).fetchall()
        return [
            StoredValueEntry(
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
            for row in rows
        ]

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
            " coalesce((SELECT sum(e.amount) FROM stored_value_entry e WHERE e.code = c.code), 0)"
            f" FROM stored_value_card c{where}"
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
        row = self.db.execute("SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE id > 0").fetchone()
        return int(row[0]) if row else 0

    def period_summary(
        self,
        where: str,
        values: tuple[int, ...],
        *,
        liability_where: str = "",
        liability_values: tuple[int, ...] = (),
    ) -> StoredValueSummary:
        """Aggregate stored-value flows for a report/day-close slice plus point-in-time outstanding liability."""
        totals: dict[str, int] = {}
        for kind, total in self.db.execute(
            f"SELECT e.kind, coalesce(sum(e.amount), 0) FROM stored_value_entry e WHERE {where} GROUP BY e.kind",
            values,
        ).fetchall():
            totals[str(kind)] = int(total)
        if liability_where:
            row = self.db.execute(
                f"SELECT coalesce(sum(e.amount), 0) FROM stored_value_entry e WHERE {liability_where}",
                liability_values,
            ).fetchone()
            outstanding = int(row[0]) if row else 0
        else:
            outstanding = self.total_liability()
        return StoredValueSummary(
            issued=totals.get(ENTRY_ISSUE, 0),
            reloaded=totals.get(ENTRY_RELOAD, 0),
            refund_credited=totals.get(ENTRY_REFUND_CREDIT, 0),
            refund_voided=-totals.get(ENTRY_REFUND_VOID, 0),
            redeemed=-totals.get(ENTRY_REDEEM, 0),
            reversed_amount=totals.get(ENTRY_REVERSAL, 0),
            adjusted=totals.get(ENTRY_ADJUSTMENT, 0),
            outstanding=outstanding,
        )

    def code_reserved(
        self,
        code: str,
        *,
        exclude_parked_id: int | None = None,
        exclude_checkout: str = "",
    ) -> str | None:
        """Return a reason if `code` is already reserved for issuance in a held or pending basket."""
        try:
            normalized = validate_code(code)
        except ValueError:
            return None
        if exclude_parked_id is None:
            parked = self.db.execute(
                "SELECT 1 FROM parked_line WHERE gift_card_code = ? AND gift_card_action = 'issue' LIMIT 1",
                (normalized,),
            ).fetchone()
        else:
            parked = self.db.execute(
                "SELECT 1 FROM parked_line WHERE gift_card_code = ? AND gift_card_action = 'issue'"
                " AND parked_id <> ? LIMIT 1",
                (normalized, exclude_parked_id),
            ).fetchone()
        if parked:
            return f"Card {normalized} is already reserved in a held basket."
        if exclude_checkout:
            pending = self.db.execute(
                "SELECT 1 FROM pending_line WHERE gift_card_code = ? AND gift_card_action = 'issue'"
                " AND checkout <> ? LIMIT 1",
                (normalized, exclude_checkout),
            ).fetchone()
        else:
            pending = self.db.execute(
                "SELECT 1 FROM pending_line WHERE gift_card_code = ? AND gift_card_action = 'issue' LIMIT 1",
                (normalized,),
            ).fetchone()
        if pending:
            return f"Card {normalized} is already reserved in an unfinished checkout."
        return None

    def generate_unique_code(self, prefix: str = "GC") -> str:
        """Generate a unique code not currently in `stored_value_card`, `parked_line`, or `pending_line`."""
        for _ in range(64):
            candidate = generate_code(prefix)
            if (
                not self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (candidate,)).fetchone()
                and self.code_reserved(candidate) is None
            ):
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

    def refund_void_in_tx(
        self,
        *,
        request: str,
        code: str,
        amount: int,
        clerk: str,
        sale_id: int,
        refund_id: int,
        note: str = "",
        at: str = "",
    ) -> int:
        """Debit `amount` (positive cents) when a gift card sale or reload line is refunded."""
        normalized = validate_code(code)
        if type(amount) is not int or amount <= 0:
            raise ValueError("Refunded gift card amount must be above zero.")
        if self.db.execute("SELECT 1 FROM stored_value_entry WHERE request = ?", (request,)).fetchone():
            return self.balance(normalized)
        if not self.db.execute("SELECT 1 FROM stored_value_card WHERE code = ?", (normalized,)).fetchone():
            raise ValueError(f"Gift card {normalized} was not found.")
        current = self.balance(normalized)
        if amount > current:
            raise ValueError(f"Gift card {normalized} has already been used.")
        timestamp = at or self.clock()
        self.db.execute(
            "INSERT INTO stored_value_entry"
            " (request, code, at, kind, amount, sale_id, refund_id, checkout, clerk, authorised_by, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, '', ?)",
            (request, normalized, timestamp, ENTRY_REFUND_VOID, -amount, sale_id, refund_id, clerk, note),
        )
        return current - amount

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
