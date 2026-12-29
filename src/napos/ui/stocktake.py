"""Stocktake session screen controller mixin for StocktakeScreen.qml."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Slot

from ..domain.money import ONE, parse_decimal, quantity_text
from ..domain.sale import part_of_a_piece, scanned
from ..domain.stocktake import (
    SCOPE_ALL,
    SCOPE_CATEGORY,
    SCOPE_SUPPLIER,
    STATUS_DRAFT,
    StocktakeLine,
    StocktakeSession,
    format_qty,
    format_signed_money,
    format_signed_qty,
    scope_label,
    signed_cost_impact,
)
from .state import ControllerHost, Good

STOCKTAKE_ROWS = 6  # items per page on StocktakeScreen table
DRAFT_ROWS = 4  # open drafts per page on StocktakeScreen landing view
STOCKTAKE_REASONS = ("Stock count", "Damaged", "Spoiled", "Missing")


def _pages(count: int, size: int) -> int:
    return max((count - 1) // size + 1, 1)


def _when_short(iso: str) -> str:
    if not iso:
        return ""
    dt = datetime.fromisoformat(iso).astimezone()
    return f"{dt:%b} {dt.day}, {dt:%H:%M}"


class Stocktaking(ControllerHost):
    """The part of the controller behind StocktakeScreen.qml."""

    def _init_stocktake(self) -> None:
        self._st_session_id: int = 0
        self._st_scope_kind: str = SCOPE_ALL
        self._st_scope_value: str = ""
        self._st_draft_page: int = 0
        self._st_filter: str = "all"
        self._st_page: int = 0
        self._st_selected_key: str = ""
        self._st_reason: str = ""
        self._st_asking_discard: bool = False

    def _reset_stocktake_screen(self) -> None:
        self._st_selected_key = ""
        self._st_asking_discard = False
        self._entry = ""
        # Keep _st_session_id only if that draft still exists in SQLite
        if self._st_session_id:
            session = self.till.stocktake_session(self._st_session_id)
            if session is None or session.status != STATUS_DRAFT:
                self._st_session_id = 0

    def _in_stocktake(self) -> bool:
        return self._elevated and self._screen == "stocktake"

    def _stocktake_scan_active(self) -> bool:
        """Whether a barcode scan on StocktakeScreen counts/selects an item."""
        return (
            self._in_stocktake()
            and self._st_session_id > 0
            and self._lock is None
            and self._naming is None
            and self._drawer_action is None
            and self._choosing is None
            and not self._st_selected_key
        )

    def _stocktake_keypad_active(self) -> bool:
        """Whether the numeric keypad on StocktakeScreen is open for count entry."""
        return (
            self._in_stocktake()
            and self._st_session_id > 0
            and bool(self._st_selected_key)
            and self._lock is None
            and self._naming is None
            and self._drawer_action is None
            and self._choosing is None
        )

    def _stocktake_apply_scope(self, scope_kind: str, scope_value: str) -> None:
        if not scope_value:
            self._st_scope_kind = SCOPE_ALL
            self._st_scope_value = ""
        else:
            self._st_scope_kind = scope_kind
            self._st_scope_value = scope_value

    def _stocktake_matching_count(self) -> int:
        products = [p for p in self.products.values() if p.stock is not None]
        if self._st_scope_kind == SCOPE_CATEGORY and self._st_scope_value:
            folded = self._st_scope_value.casefold()
            return sum(1 for p in products if p.category.casefold() == folded)
        if self._st_scope_kind == SCOPE_SUPPLIER and self._st_scope_value:
            folded = self._st_scope_value.casefold()
            return sum(1 for p in products if p.supplier.casefold() == folded)
        return len(products)

    def _active_stocktake(self) -> StocktakeSession | None:
        if not self._st_session_id:
            return None
        session = self.till.stocktake_session(self._st_session_id)
        if session is None or session.status != STATUS_DRAFT:
            self._st_session_id = 0
            return None
        return session

    def _live_expected(self, line: StocktakeLine) -> int:
        product = self.products.get(line.product_key)
        if product is not None and product.stock is not None:
            return product.stock
        return line.snapshot_qty

    def _live_cost(self, line: StocktakeLine) -> int | None:
        product = self.products.get(line.product_key)
        if product is not None and product.cost is not None:
            return product.cost
        return line.unit_cost

    def _stocktake_rows(self, session: StocktakeSession) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for line in session.lines:
            expected = self._live_expected(line)
            drifted = expected != line.snapshot_qty
            unit_cost = self._live_cost(line)
            counted = line.counted_qty
            if counted is None:
                variance: int | None = None
                cost_impact: int | None = None
                has_variance = False
            else:
                variance = counted - expected
                cost_impact = signed_cost_impact(unit_cost, variance)
                has_variance = variance != 0
            rows.append(
                {
                    "key": line.product_key,
                    "name": line.product_name,
                    "unit": line.unit,
                    "weighed": line.weighed,
                    "decimals": line.decimals,
                    "expectedQty": expected,
                    "snapshotQty": line.snapshot_qty,
                    "expected": format_qty(expected, line.unit),
                    "counted": "\u2014" if counted is None else format_qty(counted, line.unit),
                    "isCounted": counted is not None,
                    "variance": "\u2014" if variance is None else format_signed_qty(variance, line.unit),
                    "varianceQty": 0 if variance is None else variance,
                    "hasVariance": has_variance,
                    "varianceNegative": variance is not None and variance < 0,
                    "variancePositive": variance is not None and variance > 0,
                    "cost": ("\u2014" if cost_impact is None else format_signed_money(cost_impact)),
                    "costImpact": cost_impact,
                    "costNegative": cost_impact is not None and cost_impact < 0,
                    "costPositive": cost_impact is not None and cost_impact > 0,
                    "drifted": drifted,
                    "driftNote": f"Live stock changed (was {format_qty(line.snapshot_qty, line.unit)})"
                    if drifted
                    else "",
                }
            )
        return rows

    def _filtered_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self._st_filter == "variances":
            return [r for r in rows if r["hasVariance"]]
        if self._st_filter == "uncounted":
            return [r for r in rows if not r["isCounted"]]
        return rows

    def _stocktake_on_scan(self, code: str) -> None:
        session = self._active_stocktake()
        if session is None:
            return
        product = scanned(self.products.values(), code)
        if product is None:
            self._emit(f"No product has the barcode {code[:20]}.")
            return
        line = next((item for item in session.lines if item.product_key == product.key), None)
        if line is None:
            if product.stock is None:
                self._emit(f"{product.display_name} does not count stock.")
            else:
                self._emit(f"{product.display_name} is not in this stocktake.")
            return
        self._st_asking_discard = False
        if product.weighed:
            self._st_selected_key = product.key
            self._entry = "" if line.counted_qty is None else quantity_text(line.counted_qty)
            self._jump_to_key(session, product.key)
            self._emit(Good(f"Scanned {product.display_name} \u2014 enter weight."))
            return
        updated_holder: list[StocktakeLine] = []

        def do_inc() -> None:
            updated_holder.append(self.till.increment_stocktake_count(session.id, product.key, ONE))

        if not self._save(do_inc):
            return
        refreshed = self._active_stocktake()
        if refreshed is not None:
            self._jump_to_key(refreshed, product.key)
        counted_now = updated_holder[0].counted_qty or 0 if updated_holder else ONE
        self._emit(Good(f"Scanned {product.display_name} \u2014 counted {format_qty(counted_now, product.unit)}."))

    def _jump_to_key(self, session: StocktakeSession, key: str) -> None:
        rows = self._stocktake_rows(session)
        visible = self._filtered_rows(rows)
        keys = [r["key"] for r in visible]
        if key not in keys:
            self._st_filter = "all"
            keys = [r["key"] for r in rows]
        if key in keys:
            self._st_page = keys.index(key) // STOCKTAKE_ROWS

    def _stocktake_manual_scan(self, code: str) -> str:
        cleaned = code.strip()
        if not cleaned:
            return "Scan or type a barcode."
        session = self._active_stocktake()
        if session is None:
            return "No active stocktake draft."
        product = scanned(self.products.values(), cleaned)
        if product is None:
            return f"No product has the barcode {cleaned[:20]}."
        line = next((item for item in session.lines if item.product_key == product.key), None)
        if line is None:
            if product.stock is None:
                return f"{product.display_name} does not count stock."
            return f"{product.display_name} is not in this stocktake."
        self._st_asking_discard = False
        if product.weighed:
            self._st_selected_key = product.key
            self._entry = "" if line.counted_qty is None else quantity_text(line.counted_qty)
            self._jump_to_key(session, product.key)
            return ""

        def do_inc() -> None:
            self.till.increment_stocktake_count(session.id, product.key, ONE)

        if not self._save(do_inc):
            return str(self._message)
        refreshed = self._active_stocktake()
        if refreshed is not None:
            self._jump_to_key(refreshed, product.key)
        return ""

    # ----- start / resume / pause -----

    @Slot()
    def stocktakeSelectAll(self) -> None:
        if not self._in_stocktake() or self._st_session_id:
            return
        self._st_scope_kind = SCOPE_ALL
        self._st_scope_value = ""
        self._emit()

    @Slot(str)
    def stocktakePickScope(self, kind: str) -> None:
        if not self._in_stocktake() or self._st_session_id:
            return
        if kind == SCOPE_CATEGORY:
            self.openPicker("stocktake_category")
        elif kind == SCOPE_SUPPLIER:
            self.openPicker("stocktake_supplier")

    @Slot()
    def stocktakeStart(self) -> None:
        if not self._in_stocktake() or self._st_session_id:
            return
        started: list[StocktakeSession] = []

        def create() -> None:
            started.append(
                self.till.start_stocktake(
                    self._st_scope_kind,
                    self._st_scope_value,
                    self._admin_actor,
                )
            )

        if not self._save(create):
            return
        session = started[0]
        self._st_session_id = session.id
        self._st_filter = "all"
        self._st_page = 0
        self._st_selected_key = ""
        self._st_reason = ""
        self._st_asking_discard = False
        self._entry = ""
        self._emit(Good(f"Started Draft #{session.id}."))

    @Slot(int)
    def stocktakeResume(self, session_id: int) -> None:
        if not self._in_stocktake():
            return
        session = self.till.stocktake_session(session_id)
        if session is None or session.status != STATUS_DRAFT:
            self._emit("That draft stocktake was not found.")
            return
        self._st_session_id = session.id
        self._st_filter = "all"
        self._st_page = 0
        self._st_selected_key = ""
        self._st_reason = ""
        self._st_asking_discard = False
        self._entry = ""
        self._emit(Good(f"Resumed Draft #{session.id}."))

    @Slot()
    def stocktakePause(self) -> None:
        if not self._in_stocktake() or not self._st_session_id:
            return
        session_id = self._st_session_id
        self._st_session_id = 0
        self._st_selected_key = ""
        self._st_asking_discard = False
        self._entry = ""
        self._emit(Good(f"Draft #{session_id} paused and saved."))

    @Slot(int)
    def stocktakeDraftTurn(self, by: int) -> None:
        if not self._in_stocktake() or self._st_session_id:
            return
        drafts = self.till.stocktake_drafts()
        last = _pages(len(drafts), DRAFT_ROWS) - 1
        self._st_draft_page = max(0, min(self._st_draft_page + by, last))
        self._emit()

    # ----- active draft: filters, paging, scanning, manual count -----

    @Slot(str)
    def stocktakeFilter(self, mode: str) -> None:
        if not self._in_stocktake() or not self._st_session_id:
            return
        if mode in ("all", "variances", "uncounted"):
            self._st_filter = mode
            self._st_page = 0
            self._emit()

    @Slot(int)
    def stocktakeTurn(self, by: int) -> None:
        session = self._active_stocktake()
        if not self._in_stocktake() or session is None:
            return
        visible = self._filtered_rows(self._stocktake_rows(session))
        last = _pages(len(visible), STOCKTAKE_ROWS) - 1
        self._st_page = max(0, min(self._st_page + by, last))
        self._emit()

    @Slot()
    def stocktakeScanInput(self) -> None:
        if not self._in_stocktake() or not self._st_session_id:
            return
        self._st_asking_discard = False
        self._open_naming(
            "stocktake_scan",
            title="Scan or type barcode",
            hint="Scan a barcode or type a barcode or short code.",
            done=self._stocktake_manual_scan,
        )

    @Slot(str)
    def stocktakeEditLine(self, product_key: str) -> None:
        session = self._active_stocktake()
        if not self._in_stocktake() or session is None:
            return
        line = next((item for item in session.lines if item.product_key == product_key), None)
        if line is None:
            return
        self._st_selected_key = product_key
        self._st_asking_discard = False
        self._entry = "" if line.counted_qty is None else quantity_text(line.counted_qty)
        self._emit()

    @Slot()
    def stocktakeCancelEdit(self) -> None:
        if not self._in_stocktake():
            return
        self._st_selected_key = ""
        self._entry = ""
        self._emit()

    @Slot(int)
    def stocktakeStepEdit(self, delta: int) -> None:
        session = self._active_stocktake()
        if not self._in_stocktake() or session is None or not self._st_selected_key:
            return
        line = next((item for item in session.lines if item.product_key == self._st_selected_key), None)
        if line is None or line.weighed:
            return
        try:
            current = parse_decimal(self._entry, 3) if self._entry else 0
        except ValueError:
            current = 0
        new_qty = max(0, current + delta * ONE)
        self._entry = quantity_text(new_qty)
        self._emit()

    @Slot()
    def stocktakeClearEdit(self) -> None:
        session = self._active_stocktake()
        if not self._in_stocktake() or session is None or not self._st_selected_key:
            return
        key = self._st_selected_key

        def do_clear() -> None:
            self.till.set_stocktake_count(session.id, key, None)

        if self._save(do_clear):
            self._st_selected_key = ""
            self._entry = ""
            self._emit(Good("Count cleared."))

    @Slot()
    def stocktakeSaveEdit(self) -> None:
        session = self._active_stocktake()
        if not self._in_stocktake() or session is None or not self._st_selected_key:
            return
        line = next((item for item in session.lines if item.product_key == self._st_selected_key), None)
        if line is None:
            return
        try:
            counted = parse_decimal(self._entry, 3)
        except ValueError:
            self._emit("Enter a valid count.")
            return
        if part_of_a_piece(counted, line.weighed, line.decimals):
            self._emit("Use at most two decimal places." if line.decimals else "Count whole items.")
            return
        key = line.product_key

        def do_save() -> None:
            self.till.set_stocktake_count(session.id, key, counted)

        if self._save(do_save):
            self._st_selected_key = ""
            self._entry = ""
            self._emit(Good(f"{line.product_name} counted as {format_qty(counted, line.unit)}."))

    # ----- reason, discard, commit -----

    @Slot(str)
    def stocktakeReason(self, reason: str) -> None:
        if not self._in_stocktake() or not self._st_session_id:
            return
        self._st_reason = reason.strip()
        self._st_asking_discard = False
        self._emit()

    @Slot()
    def stocktakeTypeReason(self) -> None:
        if not self._in_stocktake() or not self._st_session_id:
            return
        self._st_asking_discard = False

        def save_reason(text: str) -> str:
            cleaned = " ".join(text.split())
            if not cleaned:
                return "Type a reason."
            self._st_reason = cleaned
            return ""

        self._open_naming(
            "stocktake_reason",
            self._st_reason,
            title="Reason for stocktake",
            done=save_reason,
        )

    @Slot(bool)
    def stocktakeAskDiscard(self, asking: bool) -> None:
        if not self._in_stocktake() or not self._st_session_id:
            return
        self._st_asking_discard = asking
        self._emit()

    @Slot()
    def stocktakeDiscard(self) -> None:
        if not self._in_stocktake() or not self._st_session_id or not self._st_asking_discard:
            return
        session_id = self._st_session_id
        if self._save(lambda: self.till.discard_stocktake(session_id)):
            self._st_session_id = 0
            self._st_selected_key = ""
            self._st_asking_discard = False
            self._entry = ""
            self._emit(Good(f"Draft #{session_id} discarded."))

    @Slot()
    def stocktakeCommit(self) -> None:
        session = self._active_stocktake()
        if not self._in_stocktake() or session is None:
            return
        reason = " ".join(self._st_reason.split())
        if not reason:
            self._emit("Choose or type a reason before committing.")
            return
        if not any(line.counted for line in session.lines):
            self._emit("Count at least one item before committing.")
            return
        committed: list[Any] = []

        def do_commit() -> None:
            committed.append(self.till.commit_stocktake(session.id, reason, self._admin_actor))

        if not self._save(do_commit):
            return
        result = committed[0]
        self._st_session_id = 0
        self._st_selected_key = ""
        self._st_reason = ""
        self._st_asking_discard = False
        self._entry = ""
        items_word = "item" if result.adjusted_lines == 1 else "items"
        self._emit(Good(f"Stocktake #{result.session_id} committed: {result.adjusted_lines} {items_word} adjusted."))

    # ----- view model -----

    def _stocktake_view(self) -> dict[str, Any]:
        session = self._active_stocktake()
        if session is None:
            return self._stocktake_landing_view()
        return self._stocktake_session_view(session)

    def _stocktake_landing_view(self) -> dict[str, Any]:
        drafts = self.till.stocktake_drafts()
        draft_pages = _pages(len(drafts), DRAFT_ROWS)
        draft_page = min(self._st_draft_page, draft_pages - 1)
        matching = self._stocktake_matching_count()
        counted_total = sum(1 for p in self.products.values() if p.stock is not None)
        return {
            "active": False,
            "scopeKind": self._st_scope_kind,
            "scopeValue": self._st_scope_value,
            "scopeLabel": scope_label(self._st_scope_kind, self._st_scope_value),
            "matchingCount": matching,
            "countedTotal": counted_total,
            "canStart": matching > 0,
            "startReason": "" if matching > 0 else "No counted products in this scope",
            "drafts": [
                {
                    "id": d.id,
                    "title": f"Draft #{d.id} \u00b7 {d.scope_label}",
                    "progress": f"{d.counted_lines} of {d.total_lines} counted",
                    "updated": _when_short(d.updated_at),
                }
                for d in drafts[draft_page * DRAFT_ROWS : (draft_page + 1) * DRAFT_ROWS]
            ],
            "draftCount": len(drafts),
            "draftPage": draft_page,
            "draftPages": draft_pages,
            "picker": self._picker_view(),
        }

    def _stocktake_session_view(self, session: StocktakeSession) -> dict[str, Any]:
        all_rows = self._stocktake_rows(session)
        total_count = len(all_rows)
        counted_count = sum(1 for r in all_rows if r["isCounted"])
        variance_count = sum(1 for r in all_rows if r["hasVariance"])
        uncounted_count = total_count - counted_count
        drifted_count = sum(1 for r in all_rows if r["drifted"])

        net_by_unit: dict[str, int] = {}
        total_cost = 0
        missing_cost_count = 0
        for r in all_rows:
            if r["hasVariance"]:
                unit = str(r["unit"])
                net_by_unit[unit] = net_by_unit.get(unit, 0) + int(r["varianceQty"])
                if r["costImpact"] is None:
                    missing_cost_count += 1
                else:
                    total_cost += int(r["costImpact"])
        net_parts = [format_signed_qty(net_by_unit[u], u) for u in sorted(net_by_unit) if net_by_unit[u]]
        net_units_text = " + ".join(net_parts) or "0"
        net_units_negative = len(net_by_unit) == 1 and next(iter(net_by_unit.values())) < 0
        net_units_positive = len(net_by_unit) == 1 and next(iter(net_by_unit.values())) > 0

        visible = self._filtered_rows(all_rows)
        pages = _pages(len(visible), STOCKTAKE_ROWS)
        page = min(self._st_page, pages - 1)
        page_rows = visible[page * STOCKTAKE_ROWS : (page + 1) * STOCKTAKE_ROWS]

        editing_row = next((r for r in all_rows if r["key"] == self._st_selected_key), None)
        editing_view: dict[str, Any] = {"open": False}
        if editing_row is not None:
            editing_view = {
                "open": True,
                "key": editing_row["key"],
                "name": editing_row["name"],
                "unit": editing_row["unit"],
                "weighed": editing_row["weighed"],
                "allowDecimal": editing_row["weighed"] or editing_row["decimals"],
                "expected": editing_row["expected"],
                "entry": self._entry,
                "canSave": self._entry != "",
                "canClear": editing_row["isCounted"],
                "driftNote": editing_row["driftNote"],
            }

        has_reason = bool(" ".join(self._st_reason.split()))
        can_commit = counted_count > 0 and has_reason
        if counted_count == 0:
            commit_reason = "Count at least one item"
        elif not has_reason:
            commit_reason = "Choose a reason"
        else:
            commit_reason = ""

        drift_warning = ""
        if drifted_count:
            item_word = "item" if drifted_count == 1 else "items"
            drift_warning = (
                f"Live stock changed on {drifted_count} {item_word} since this draft started. "
                "Adjustments will use live stock."
            )

        return {
            "active": True,
            "id": session.id,
            "headerText": f"Draft #{session.id} \u00b7 {session.scope_label} \u00b7 {counted_count} of {total_count} counted",
            "filter": self._st_filter,
            "allCount": total_count,
            "varianceCount": variance_count,
            "uncountedCount": uncounted_count,
            "countedCount": counted_count,
            "rows": page_rows,
            "page": page,
            "pages": pages,
            "itemsChanged": variance_count,
            "netUnits": net_units_text,
            "netUnitsNegative": net_units_negative,
            "netUnitsPositive": net_units_positive,
            "costImpact": format_signed_money(total_cost),
            "costNegative": total_cost < 0,
            "costPositive": total_cost > 0,
            "missingCostNote": (
                f"{missing_cost_count} changed item{'s' if missing_cost_count != 1 else ''} missing unit cost."
                if missing_cost_count
                else ""
            ),
            "driftWarning": drift_warning,
            "reasons": list(STOCKTAKE_REASONS),
            "reason": self._st_reason,
            "canCommit": can_commit,
            "commitReason": commit_reason,
            "askingDiscard": self._st_asking_discard,
            "editing": editing_view,
            "picker": {"open": False},
        }
