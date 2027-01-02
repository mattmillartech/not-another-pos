"""SQLite persistence for resumable stocktake sessions and atomic variance commits."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..domain.sale import part_of_a_piece
from ..domain.stocktake import (
    SCOPE_ALL,
    SCOPE_CATEGORY,
    SCOPE_KINDS,
    SCOPE_SUPPLIER,
    STATUS_COMMITTED,
    STATUS_DRAFT,
    StocktakeCommitResult,
    StocktakeLine,
    StocktakeSession,
    StocktakeSummary,
    signed_cost_impact,
)
from .database import Connection, transaction


class StocktakeStore:
    """Create, update, resume, discard, commit, and list stocktake sessions."""

    def __init__(self, db: Connection, clock: Callable[[], str]) -> None:
        self.db = db
        self.clock = clock

    def _stock(self, product_key: str) -> int:
        row = self.db.execute(
            "SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
            (product_key,),
        ).fetchone()
        return int(row[0])

    def list_drafts(self) -> list[StocktakeSummary]:
        """Active draft sessions, most recently updated first."""
        rows = self.db.execute(
            "SELECT s.id, s.status, s.scope_kind, s.scope_value, s.created_at, s.updated_at,"
            " s.committed_at, s.started_by, s.committed_by, s.reason,"
            " count(l.product_key) AS total_lines,"
            " sum(CASE WHEN l.counted_qty IS NOT NULL THEN 1 ELSE 0 END) AS counted_lines,"
            " sum(CASE WHEN l.counted_qty IS NOT NULL AND l.counted_qty <> l.snapshot_qty THEN 1 ELSE 0 END) AS changed_lines"
            " FROM stocktake_session s"
            " LEFT JOIN stocktake_line l ON l.session_id = s.id"
            " WHERE s.status = ?"
            " GROUP BY s.id"
            " ORDER BY s.updated_at DESC, s.id DESC",
            (STATUS_DRAFT,),
        ).fetchall()
        return [
            StocktakeSummary(
                id=int(row[0]),
                status=str(row[1]),
                scope_kind=str(row[2]),
                scope_value=str(row[3]),
                created_at=str(row[4]),
                updated_at=str(row[5]),
                committed_at=str(row[6]),
                started_by=str(row[7]),
                committed_by=str(row[8]),
                reason=str(row[9]),
                total_lines=int(row[10] or 0),
                counted_lines=int(row[11] or 0),
                changed_lines=int(row[12] or 0),
                net_cost_impact=0,
            )
            for row in rows
        ]

    def get_session(self, session_id: int) -> StocktakeSession | None:
        """Load one stocktake session and all of its lines."""
        row = self.db.execute(
            "SELECT id, status, scope_kind, scope_value, created_at, updated_at,"
            " committed_at, started_by, committed_by, reason, note"
            " FROM stocktake_session WHERE id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        line_rows = self.db.execute(
            "SELECT session_id, product_key, product_name, category, supplier, weighed, unit, decimals,"
            " snapshot_qty, counted_qty, unit_cost, committed_expected_qty, variance_qty, cost_impact, movement_id"
            " FROM stocktake_line WHERE session_id = ?"
            " ORDER BY lower(product_name) ASC, product_key ASC",
            (session_id,),
        ).fetchall()
        lines = tuple(self._row_to_line(r) for r in line_rows)
        return StocktakeSession(
            id=int(row[0]),
            status=str(row[1]),
            scope_kind=str(row[2]),
            scope_value=str(row[3]),
            created_at=str(row[4]),
            updated_at=str(row[5]),
            committed_at=str(row[6]),
            started_by=str(row[7]),
            committed_by=str(row[8]),
            reason=str(row[9]),
            note=str(row[10]),
            lines=lines,
        )

    def create_session(
        self,
        scope_kind: str = SCOPE_ALL,
        scope_value: str = "",
        started_by: str = "",
    ) -> StocktakeSession:
        """Start a new draft stocktake scoped to all counted products, one category, or one supplier."""
        if scope_kind not in SCOPE_KINDS:
            raise ValueError(f"unsupported stocktake scope: {scope_kind}")
        cleaned_value = scope_value.strip()
        if scope_kind in (SCOPE_CATEGORY, SCOPE_SUPPLIER) and not cleaned_value:
            raise ValueError(f"choose a {scope_kind} for this stocktake")
        if scope_kind == SCOPE_ALL:
            cleaned_value = ""

        now = self.clock()
        folded_scope = cleaned_value.casefold()
        with transaction(self.db):
            raw_products = self.db.execute(
                "SELECT p.key, p.name, p.size_label, p.category, p.supplier, p.weighed, p.unit, p.decimals, p.cost,"
                " coalesce((SELECT sum(m.quantity) FROM stock_movement m WHERE m.product_key = p.key), 0)"
                " FROM product p WHERE p.counted = 1",
            ).fetchall()
            if scope_kind == SCOPE_CATEGORY:
                products = [r for r in raw_products if str(r[3]).strip().casefold() == folded_scope]
            elif scope_kind == SCOPE_SUPPLIER:
                products = [r for r in raw_products if str(r[4]).strip().casefold() == folded_scope]
            else:
                products = list(raw_products)
            products.sort(key=lambda r: (str(r[1]).casefold(), str(r[2]).casefold(), str(r[0])))
            if not products:
                raise ValueError("No counted products match this stocktake scope.")
            cursor = self.db.execute(
                "INSERT INTO stocktake_session"
                " (status, scope_kind, scope_value, created_at, updated_at, started_by)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (STATUS_DRAFT, scope_kind, cleaned_value, now, now, started_by),
            )
            session_id = int(cursor.lastrowid)
            for key, name, size_label, category, supplier, weighed, unit, decimals, cost, stock_qty in products:
                display_name = f"{name} \u2014 {size_label}" if size_label else str(name)
                self.db.execute(
                    "INSERT INTO stocktake_line"
                    " (session_id, product_key, product_name, category, supplier, weighed, unit, decimals,"
                    "  snapshot_qty, counted_qty, unit_cost)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                    (
                        session_id,
                        str(key),
                        display_name,
                        str(category),
                        str(supplier),
                        int(bool(weighed)),
                        str(unit),
                        int(bool(decimals)),
                        int(stock_qty),
                        None if cost is None else int(cost),
                    ),
                )
            session = self.get_session(session_id)
            assert session is not None
        return session

    def set_line_count(self, session_id: int, product_key: str, counted_qty: int | None) -> StocktakeLine:
        """Persist a counted quantity (or None to mark uncounted) for one line in a draft session."""
        if counted_qty is not None and counted_qty < 0:
            raise ValueError("counted quantity cannot be negative")
        with transaction(self.db):
            self._require_draft(session_id)
            row = self.db.execute(
                "SELECT l.product_name, p.counted, p.weighed, p.unit, p.decimals"
                " FROM stocktake_line l"
                " JOIN product p ON p.key = l.product_key"
                " WHERE l.session_id = ? AND l.product_key = ?",
                (session_id, product_key),
            ).fetchone()
            if row is None:
                raise ValueError("That product is not in this stocktake.")
            product_name, is_counted, prod_weighed, prod_unit, prod_decimals = row
            if counted_qty is not None:
                if not bool(is_counted):
                    raise ValueError(f"{product_name} does not track stock.")
                if part_of_a_piece(counted_qty, bool(prod_weighed), bool(prod_decimals)):
                    raise ValueError("The stock quantity is too precise for this product.")
            now = self.clock()
            self.db.execute(
                "UPDATE stocktake_line"
                " SET counted_qty = ?, weighed = ?, unit = ?, decimals = ?"
                " WHERE session_id = ? AND product_key = ?",
                (
                    counted_qty,
                    int(bool(prod_weighed)),
                    str(prod_unit),
                    int(bool(prod_decimals)),
                    session_id,
                    product_key,
                ),
            )
            self.db.execute(
                "UPDATE stocktake_session SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
            updated = self._get_line(session_id, product_key)
            assert updated is not None
        return updated

    def increment_line_count(self, session_id: int, product_key: str, delta: int) -> StocktakeLine:
        """Add `delta` (in thousandths) to a draft line's counted quantity, starting from 0 if uncounted."""
        with transaction(self.db):
            self._require_draft(session_id)
            row = self.db.execute(
                "SELECT l.product_name, l.weighed, l.unit, l.counted_qty,"
                " p.counted, p.weighed, p.unit, p.decimals"
                " FROM stocktake_line l"
                " JOIN product p ON p.key = l.product_key"
                " WHERE l.session_id = ? AND l.product_key = ?",
                (session_id, product_key),
            ).fetchone()
            if row is None:
                raise ValueError("That product is not in this stocktake.")
            product_name, line_weighed, line_unit, counted_qty, is_counted, prod_weighed, prod_unit, prod_decimals = row
            if not bool(is_counted):
                raise ValueError(f"{product_name} does not track stock.")
            if counted_qty is not None and (
                bool(prod_weighed) != bool(line_weighed) or str(prod_unit) != str(line_unit)
            ):
                raise ValueError(
                    f"{product_name} changed unit or weighing rules since this draft started."
                    " Update or clear its count before scanning."
                )
            current = 0 if counted_qty is None else int(counted_qty)
            new_qty = current + delta
            if new_qty < 0:
                raise ValueError("counted quantity cannot be negative")
            if part_of_a_piece(new_qty, bool(prod_weighed), bool(prod_decimals)):
                raise ValueError("The stock quantity is too precise for this product.")
            now = self.clock()
            self.db.execute(
                "UPDATE stocktake_line"
                " SET counted_qty = ?, weighed = ?, unit = ?, decimals = ?"
                " WHERE session_id = ? AND product_key = ?",
                (
                    new_qty,
                    int(bool(prod_weighed)),
                    str(prod_unit),
                    int(bool(prod_decimals)),
                    session_id,
                    product_key,
                ),
            )
            self.db.execute(
                "UPDATE stocktake_session SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
            updated = self._get_line(session_id, product_key)
            assert updated is not None
        return updated

    def discard_draft(self, session_id: int) -> None:
        """Delete an uncommitted draft stocktake session."""
        with transaction(self.db):
            self._require_draft(session_id)
            self.db.execute("DELETE FROM stocktake_session WHERE id = ? AND status = ?", (session_id, STATUS_DRAFT))

    def commit_session(self, session_id: int, reason: str, committed_by: str = "") -> StocktakeCommitResult:
        """Atomically reconcile all counted lines against live stock and record linked stock_movement rows."""
        cleaned = " ".join(reason.split())
        if not cleaned:
            raise ValueError("a stocktake commit needs a reason")
        now = self.clock()
        adjusted = 0
        drifted = 0
        counted_total = 0
        net_cost = 0
        affected_keys: list[str] = []

        with transaction(self.db):
            self._require_draft(session_id)
            rows = self.db.execute(
                "SELECT l.product_key, l.product_name, l.weighed, l.unit, l.decimals,"
                " l.snapshot_qty, l.counted_qty, l.unit_cost,"
                " p.counted, p.cost, p.weighed, p.unit, p.decimals"
                " FROM stocktake_line l"
                " JOIN product p ON p.key = l.product_key"
                " WHERE l.session_id = ?"
                " ORDER BY l.product_key ASC",
                (session_id,),
            ).fetchall()
            for (
                product_key,
                product_name,
                line_weighed,
                line_unit,
                _line_decimals,
                snapshot_qty,
                counted_qty,
                line_cost,
                is_counted,
                prod_cost,
                prod_weighed,
                prod_unit,
                prod_decimals,
            ) in rows:
                if counted_qty is None:
                    continue
                if not bool(is_counted):
                    raise ValueError(f"{product_name} no longer tracks stock. Clear its count before committing.")
                if bool(prod_weighed) != bool(line_weighed) or str(prod_unit) != str(line_unit):
                    raise ValueError(
                        f"{product_name} changed unit or weighing rules since this draft started."
                        " Update or clear its count before committing."
                    )
                counted_int = int(counted_qty)
                if part_of_a_piece(counted_int, bool(prod_weighed), bool(prod_decimals)):
                    raise ValueError(f"{product_name}: stock quantity is too precise for its current quantity rules.")
                counted_total += 1
                live_expected = self._stock(str(product_key))
                if live_expected != int(snapshot_qty):
                    drifted += 1
                delta = counted_int - live_expected
                effective_cost = None if prod_cost is None else int(prod_cost)
                if effective_cost is None and line_cost is not None:
                    effective_cost = int(line_cost)
                impact = signed_cost_impact(effective_cost, delta)
                if impact is not None:
                    net_cost += impact
                movement_id: int | None = None
                if delta != 0:
                    note = f"Stocktake #{session_id}: {cleaned}"
                    inserted = self.db.execute(
                        "INSERT INTO stock_movement"
                        " (product_key, at, kind, quantity, sale_id, note)"
                        " VALUES (?, ?, 'corrected', ?, NULL, ?)",
                        (str(product_key), now, delta, note),
                    )
                    movement_id = int(inserted.lastrowid)
                    adjusted += 1
                    affected_keys.append(str(product_key))
                self.db.execute(
                    "UPDATE stocktake_line"
                    " SET weighed = ?, unit = ?, decimals = ?, unit_cost = ?,"
                    "     committed_expected_qty = ?, variance_qty = ?,"
                    "     cost_impact = ?, movement_id = ?"
                    " WHERE session_id = ? AND product_key = ?",
                    (
                        int(bool(prod_weighed)),
                        str(prod_unit),
                        int(bool(prod_decimals)),
                        effective_cost,
                        live_expected,
                        delta,
                        impact,
                        movement_id,
                        session_id,
                        str(product_key),
                    ),
                )
            if counted_total == 0:
                raise ValueError("Count at least one item before committing the stocktake.")
            self.db.execute(
                "UPDATE stocktake_session"
                " SET status = ?, updated_at = ?, committed_at = ?, committed_by = ?, reason = ?"
                " WHERE id = ?",
                (STATUS_COMMITTED, now, now, committed_by, cleaned, session_id),
            )

        return StocktakeCommitResult(
            session_id=session_id,
            counted_lines=counted_total,
            adjusted_lines=adjusted,
            drifted_lines=drifted,
            net_cost_impact=net_cost,
            affected_keys=tuple(affected_keys),
        )

    def completed_summary(self) -> tuple[int, int]:
        """Return (count, net_cost_impact) across all committed stocktake sessions."""
        count = int(
            self.db.execute(
                "SELECT count(*) FROM stocktake_session WHERE status = ?",
                (STATUS_COMMITTED,),
            ).fetchone()[0]
        )
        if not count:
            return 0, 0
        net_cost = int(
            self.db.execute(
                "SELECT coalesce(sum(l.cost_impact), 0)"
                " FROM stocktake_session s"
                " JOIN stocktake_line l ON l.session_id = s.id"
                " WHERE s.status = ?",
                (STATUS_COMMITTED,),
            ).fetchone()[0]
        )
        return count, net_cost

    def list_completed(self, *, limit: int | None = None, offset: int = 0) -> tuple[list[StocktakeSummary], int]:
        """Completed stocktake sessions newest first, with total count."""
        total = int(
            self.db.execute(
                "SELECT count(*) FROM stocktake_session WHERE status = ?",
                (STATUS_COMMITTED,),
            ).fetchone()[0]
        )
        if not total or (limit is not None and (limit <= 0 or offset >= total)):
            return [], total
        sql = (
            "SELECT s.id, s.status, s.scope_kind, s.scope_value, s.created_at, s.updated_at,"
            " s.committed_at, s.started_by, s.committed_by, s.reason,"
            " count(l.product_key) AS total_lines,"
            " sum(CASE WHEN l.counted_qty IS NOT NULL THEN 1 ELSE 0 END) AS counted_lines,"
            " sum(CASE WHEN l.variance_qty IS NOT NULL AND l.variance_qty <> 0 THEN 1 ELSE 0 END) AS changed_lines,"
            " coalesce(sum(l.cost_impact), 0) AS net_cost_impact,"
            " sum(CASE WHEN l.variance_qty IS NOT NULL AND l.variance_qty <> 0 AND l.cost_impact IS NULL THEN 1 ELSE 0 END) AS missing_cost"
            " FROM stocktake_session s"
            " LEFT JOIN stocktake_line l ON l.session_id = s.id"
            " WHERE s.status = ?"
            " GROUP BY s.id"
            " ORDER BY s.committed_at DESC, s.id DESC"
        )
        params: list[object] = [STATUS_COMMITTED]
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        rows = self.db.execute(sql, params).fetchall()
        summaries = [
            StocktakeSummary(
                id=int(row[0]),
                status=str(row[1]),
                scope_kind=str(row[2]),
                scope_value=str(row[3]),
                created_at=str(row[4]),
                updated_at=str(row[5]),
                committed_at=str(row[6]),
                started_by=str(row[7]),
                committed_by=str(row[8]),
                reason=str(row[9]),
                total_lines=int(row[10] or 0),
                counted_lines=int(row[11] or 0),
                changed_lines=int(row[12] or 0),
                net_cost_impact=int(row[13] or 0),
                missing_cost_lines=int(row[14] or 0),
            )
            for row in rows
        ]
        return summaries, total

    def _require_draft(self, session_id: int) -> None:
        row = self.db.execute("SELECT status FROM stocktake_session WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            raise ValueError("That stocktake session was not found.")
        if row[0] != STATUS_DRAFT:
            raise ValueError("That stocktake has already been committed.")

    def _get_line(self, session_id: int, product_key: str) -> StocktakeLine | None:
        row = self.db.execute(
            "SELECT session_id, product_key, product_name, category, supplier, weighed, unit, decimals,"
            " snapshot_qty, counted_qty, unit_cost, committed_expected_qty, variance_qty, cost_impact, movement_id"
            " FROM stocktake_line WHERE session_id = ? AND product_key = ?",
            (session_id, product_key),
        ).fetchone()
        return None if row is None else self._row_to_line(row)

    @staticmethod
    def _row_to_line(row: tuple[Any, ...]) -> StocktakeLine:
        return StocktakeLine(
            session_id=int(row[0]),
            product_key=str(row[1]),
            product_name=str(row[2]),
            category=str(row[3]),
            supplier=str(row[4]),
            weighed=bool(row[5]),
            unit=str(row[6]),
            decimals=bool(row[7]),
            snapshot_qty=int(row[8]),
            counted_qty=None if row[9] is None else int(row[9]),
            unit_cost=None if row[10] is None else int(row[10]),
            committed_expected_qty=None if row[11] is None else int(row[11]),
            variance_qty=None if row[12] is None else int(row[12]),
            cost_impact=None if row[13] is None else int(row[13]),
            movement_id=None if row[14] is None else int(row[14]),
        )
