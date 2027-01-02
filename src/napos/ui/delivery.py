"""Multi-item supplier delivery receiving sub-controller behind DeliveryReceiveView.qml."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.money import line_total, money, parse_decimal, quantity_text
from ..domain.sale import DeliveryLine, Product, part_of_a_piece
from ..services.catalog import filter_products
from .state import AdminPanel, ShellHost

DELIVERY_PRODUCT_ROWS = 5  # counted products on one page of Receive delivery
DELIVERY_BATCH_ROWS = 3  # batch lines on one page of Receive delivery


@dataclass
class _DeliveryDraft:
    key: str
    quantity: int  # thousandths
    edited_cost: int | None = None  # cents explicitly edited by the user, or None if untouched


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class DeliveryController(QObject):
    """Composed QObject sub-controller behind DeliveryReceiveView.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        products: Callable[[], dict[str, Product]],
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        typed_cents: Callable[[], int | None],
        is_export_open: Callable[[], bool],
        set_admin_panel: Callable[[AdminPanel], None],
        save: Callable[[Callable[[], Any]], bool],
        open_payout: Callable[[str, list[int], int | None], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._products = products
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._typed_cents = typed_cents
        self._is_export_open = is_export_open
        self._set_admin_panel = set_admin_panel
        self._save = save
        self._open_payout = open_payout
        self._open = False
        self._supplier = ""
        self._query = ""
        self._low_stock = False
        self._product_page = 0
        self._batch_page = 0
        self._lines: list[_DeliveryDraft] = []
        self._edit_key = ""
        self._edit_field = ""
        self._done: dict[str, Any] | None = None

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def supplier(self) -> str:
        return self._supplier

    @property
    def edit_key(self) -> str:
        return self._edit_key

    @property
    def edit_field(self) -> str:
        return self._edit_field

    def _valid_lines(self, products: dict[str, Product] | None = None) -> list[_DeliveryDraft]:
        catalogue = self._products() if products is None else products
        return [d for d in self._lines if d.key in catalogue and catalogue[d.key].stock is not None]

    def _has_active_entry(self, products: dict[str, Product] | None = None) -> bool:
        if not self._edit_key:
            return False
        catalogue = self._products() if products is None else products
        product = catalogue.get(self._edit_key)
        return product is not None and product.stock is not None

    @property
    def can_change_supplier(self) -> bool:
        products = self._products()
        return not self._valid_lines(products) and not self._has_active_entry(products)

    def set_supplier(self, value: str) -> bool:
        if not self.can_change_supplier and value.casefold() != self._supplier.casefold():
            return False
        self._supplier = value
        self._product_page = 0
        return True

    def reset_product_page(self) -> None:
        self._product_page = 0

    def set_search(self, query: str) -> None:
        self._query = query
        self._product_page = 0

    def reset(self) -> None:
        self._open = False
        self._supplier = ""
        self._query = ""
        self._low_stock = False
        self._product_page = 0
        self._batch_page = 0
        self._lines = []
        self._edit_key = ""
        self._edit_field = ""
        self._done = None

    def keypad_active(self) -> bool:
        return self._host.screen() == "admin" and self._open and self._done is None and bool(self._edit_key)

    def integer_only(self) -> bool:
        if self._edit_field != "qty":
            return False
        product = self._products().get(self._edit_key)
        return product is not None and not product.weighed and not product.decimals

    def _active(self) -> bool:
        return self._host.elevated() and self._host.screen() == "admin" and self._open and self._done is None

    def _delivery_products(self) -> list[Product]:
        items: Iterable[Product] = (p for p in self._products().values() if p.stock is not None)
        if self._supplier:
            wanted = self._supplier.casefold()
            items = (p for p in items if p.supplier.casefold() == wanted)
        if self._low_stock:
            items = (p for p in items if p.is_low_stock)
        return filter_products(items, self._query, include_hidden=True)

    def _low_stock_count(self) -> int:
        items: Iterable[Product] = (p for p in self._products().values() if p.stock is not None)
        if self._supplier:
            wanted = self._supplier.casefold()
            items = (p for p in items if p.supplier.casefold() == wanted)
        return sum(1 for p in items if p.is_low_stock)

    def delivery_view(self) -> dict[str, Any]:
        if not self._open:
            return {"open": False}
        products = self._products()
        elevated = self._host.elevated()
        entry = self._get_entry()

        every = self._delivery_products()
        product_pages = max((len(every) - 1) // DELIVERY_PRODUCT_ROWS + 1, 1)
        product_page = min(self._product_page, product_pages - 1)
        shown_products = every[product_page * DELIVERY_PRODUCT_ROWS : (product_page + 1) * DELIVERY_PRODUCT_ROWS]

        valid_lines = self._valid_lines(products)
        in_batch = {d.key for d in valid_lines}
        supplier_locked = bool(valid_lines) or self._has_active_entry(products)
        batch_pages = max((len(valid_lines) - 1) // DELIVERY_BATCH_ROWS + 1, 1)
        batch_page = min(self._batch_page, batch_pages - 1)
        shown_lines = valid_lines[batch_page * DELIVERY_BATCH_ROWS : (batch_page + 1) * DELIVERY_BATCH_ROWS]

        total_cents = 0
        unknown_cost_count = 0
        cost_updates = 0
        for d in valid_lines:
            product = products[d.key]
            effective_cost = d.edited_cost if d.edited_cost is not None else product.cost
            if effective_cost is None:
                unknown_cost_count += 1
            else:
                total_cents += line_total(effective_cost, d.quantity)
            if d.edited_cost is not None and d.edited_cost != product.cost:
                cost_updates += 1
        valuation_complete = bool(valid_lines) and unknown_cost_count == 0
        if not valid_lines:
            summary_note = "Tap products on the left to build a delivery batch"
        elif unknown_cost_count == 1:
            summary_note = "1 item has no unit cost \u2014 enter payout amount manually"
        elif unknown_cost_count > 1:
            summary_note = f"{unknown_cost_count} items have no unit cost \u2014 enter payout amount manually"
        elif cost_updates == 0:
            summary_note = "Updates stock in one save"
        elif cost_updates == 1:
            summary_note = "Updates stock and 1 unit cost in one save"
        else:
            summary_note = f"Updates stock and {cost_updates} unit costs in one save"

        editing: dict[str, Any] | None = None
        if self._edit_key and (ep := products.get(self._edit_key)) is not None and ep.stock is not None:
            if self._edit_field == "cost":
                typed_cost = self._typed_cents()
                cost_invalid = entry != "" and (typed_cost is None or typed_cost < 0)
                editing = {
                    "field": "cost",
                    "key": ep.key,
                    "name": ep.display_name,
                    "unit": ep.unit,
                    "allowDecimal": True,
                    "title": f"Unit cost \u00b7 {ep.display_name}",
                    "subtitle": f"Current saved cost: {money(ep.cost) if elevated and ep.cost is not None else 'none'}",
                    "readout": f"${entry or '0'}",
                    "canSave": typed_cost is not None and typed_cost >= 0,
                    "saveLabel": "Save cost",
                    "reason": "Enter a unit cost",
                    "hint": "Unit cost must be $0.00 or more." if cost_invalid else "",
                }
            else:
                editing = {
                    "field": "qty",
                    "key": ep.key,
                    "name": ep.display_name,
                    "unit": ep.unit,
                    "allowDecimal": ep.weighed or ep.decimals,
                    "title": f"Receive \u00b7 {ep.display_name}",
                    "subtitle": f"In stock: {quantity_text(ep.stock or 0)}" + (f" {ep.unit}" if ep.unit else ""),
                    "readout": (entry or "0") + (f" {ep.unit}" if ep.unit else ""),
                    "canSave": entry != "",
                    "saveLabel": "Save quantity" if ep.key in in_batch else "Add to batch",
                    "reason": "Enter a quantity",
                    "hint": "",
                }

        return {
            "open": True,
            "supplier": self._supplier,
            "supplierLocked": supplier_locked,
            "search": self._query,
            "lowStock": self._low_stock,
            "lowStockCount": self._low_stock_count(),
            "filtered": bool(self._query or self._low_stock)
            if supplier_locked
            else bool(self._supplier or self._query or self._low_stock),
            "products": [
                {
                    "key": p.key,
                    "name": p.display_name + (" (hidden)" if p.hidden else ""),
                    "stockText": "Out" if (p.stock or 0) <= 0 else f"{quantity_text(p.stock or 0)} left",
                    "outOfStock": (p.stock or 0) <= 0,
                    "lowStock": p.is_low_stock,
                    "costText": f"Unit cost {money(p.cost)}" if elevated and p.cost is not None else "Unit cost none",
                    "inBatch": p.key in in_batch,
                }
                for p in shown_products
            ],
            "productPage": product_page,
            "productPages": product_pages,
            "lines": [self._line_view(d, products[d.key], elevated) for d in shown_lines],
            "batchPage": batch_page,
            "batchPages": batch_pages,
            "lineCount": len(valid_lines),
            "costUpdates": cost_updates,
            "unknownCostCount": unknown_cost_count,
            "valuationComplete": valuation_complete,
            "summaryNote": summary_note,
            "total": (
                (money(total_cents) if (not valid_lines or valuation_complete) else "Incomplete") if elevated else ""
            ),
            "totalCents": total_cents if valuation_complete else None,
            "canReceive": len(valid_lines) > 0,
            "editing": editing,
            "done": self._done,
        }

    @staticmethod
    def _line_view(draft: _DeliveryDraft, product: Product, elevated: bool) -> dict[str, Any]:
        effective_cost = draft.edited_cost if draft.edited_cost is not None else product.cost
        cost_updated = draft.edited_cost is not None and draft.edited_cost != product.cost
        return {
            "key": draft.key,
            "name": product.display_name,
            "qtyText": quantity_text(draft.quantity) + (f" {product.unit}" if product.unit else ""),
            "costText": money(effective_cost) if elevated and effective_cost is not None else "none",
            "costUpdated": cost_updated,
            "lineTotalText": (
                money(line_total(effective_cost, draft.quantity))
                if elevated and effective_cost is not None
                else "\u2014"
            ),
        }

    @Slot()
    def openDelivery(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "admin" and not self._is_export_open()):
            return
        self.reset()
        self._set_admin_panel(AdminPanel.DETAIL)
        self._open = True
        self._host.emit()

    @Slot()
    def closeDelivery(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "admin" and self._open):
            return
        self.reset()
        self._set_entry("")
        self._host.emit()

    @Slot()
    def openDeliverySearch(self) -> None:
        if self._active():
            self._host.open_naming(
                "delivery_search",
                self._query,
                title="Search counted products",
                hint="Name, code, category, supplier or group. Blank shows all.",
            )

    @Slot()
    def toggleDeliveryLowStock(self) -> None:
        if self._active():
            self._low_stock = not self._low_stock
            self._product_page = 0
            self._host.emit()

    @Slot()
    def clearDeliveryFilters(self) -> None:
        if self._active():
            if self.can_change_supplier:
                self._supplier = ""
            self._query = ""
            self._low_stock = False
            self._product_page = 0
            self._host.emit()

    @Slot(int)
    def turnDeliveryProducts(self, by: int) -> None:
        if not self._active():
            return
        last = max((len(self._delivery_products()) - 1) // DELIVERY_PRODUCT_ROWS, 0)
        self._product_page = max(0, min(min(self._product_page, last) + by, last))
        self._host.emit()

    @Slot(int)
    def turnDeliveryBatch(self, by: int) -> None:
        if not self._active():
            return
        last = max((len(self._lines) - 1) // DELIVERY_BATCH_ROWS, 0)
        self._batch_page = max(0, min(min(self._batch_page, last) + by, last))
        self._host.emit()

    @Slot(str)
    def editDeliveryQty(self, key: str) -> None:
        if not self._active():
            return
        product = self._products().get(key)
        if product is None or product.stock is None:
            return
        self._edit_key = key
        self._edit_field = "qty"
        self._set_entry("")
        self._host.emit()

    @Slot(str)
    def editDeliveryCost(self, key: str) -> None:
        if not self._active():
            return
        if not any(d.key == key for d in self._lines) or key not in self._products():
            return
        self._edit_key = key
        self._edit_field = "cost"
        self._set_entry("")
        self._host.emit()

    @Slot()
    def cancelDeliveryEntry(self) -> None:
        if self._edit_key:
            self._edit_key = ""
            self._edit_field = ""
            self._set_entry("")
            self._host.emit()

    @Slot()
    def saveDeliveryEntry(self) -> None:
        if not self.keypad_active():
            return
        product = self._products().get(self._edit_key)
        if product is None or product.stock is None:
            self.cancelDeliveryEntry()
            return
        if self._edit_field == "cost":
            typed = self._typed_cents()
            if typed is None or typed < 0:
                self._host.emit("Unit cost must be $0.00 or more.")
                return
            for draft in self._lines:
                if draft.key == product.key:
                    draft.edited_cost = typed
                    break
            self._edit_key = ""
            self._edit_field = ""
            self._set_entry("")
            self._host.emit()
            return
        try:
            quantity = parse_decimal(self._get_entry(), 3)
        except ValueError:
            self._host.emit("Type a quantity.")
            return
        if quantity <= 0:
            self._host.emit("Type a quantity above zero.")
            return
        if part_of_a_piece(quantity, product.weighed, product.decimals):
            self._host.emit("Use at most two decimal places." if product.decimals else "Receive whole items.")
            return
        existing_idx = next((i for i, d in enumerate(self._lines) if d.key == product.key), None)
        if existing_idx is not None:
            self._lines[existing_idx].quantity = quantity
            self._batch_page = existing_idx // DELIVERY_BATCH_ROWS
        else:
            self._lines.append(_DeliveryDraft(product.key, quantity))
            self._batch_page = (len(self._lines) - 1) // DELIVERY_BATCH_ROWS
        self._edit_key = ""
        self._edit_field = ""
        self._set_entry("")
        self._host.emit()

    @Slot(str)
    def removeDeliveryLine(self, key: str) -> None:
        if not self._active():
            return
        self._lines = [d for d in self._lines if d.key != key]
        if self._edit_key == key:
            self._edit_key = ""
            self._edit_field = ""
            self._set_entry("")
        last = max((len(self._lines) - 1) // DELIVERY_BATCH_ROWS, 0)
        self._batch_page = min(self._batch_page, last)
        self._host.emit()

    @Slot()
    def clearDeliveryBatch(self) -> None:
        if not self._active():
            return
        self._lines = []
        self._batch_page = 0
        self._edit_key = ""
        self._edit_field = ""
        self._set_entry("")
        self._host.emit()

    @Slot(bool)
    def receiveDeliveryBatch(self, and_payout: bool) -> None:
        if not (self._active() and self._lines):
            return
        products = self._products()
        valid = self._valid_lines(products)
        if not valid:
            self._host.emit("Add at least one item.")
            return
        supplier = self._supplier
        batch_lines: list[DeliveryLine] = []
        summary_lines: list[dict[str, Any]] = []
        cost_updates = 0
        total_cents = 0
        unknown_cost_count = 0
        for d in valid:
            product = products[d.key]
            effective_cost = d.edited_cost if d.edited_cost is not None else product.cost
            changed = d.edited_cost is not None and d.edited_cost != product.cost
            if changed:
                cost_updates += 1
            if effective_cost is None:
                unknown_cost_count += 1
            else:
                total_cents += line_total(effective_cost, d.quantity)
            batch_lines.append(DeliveryLine(d.key, d.quantity, d.edited_cost if changed else None))
            summary_lines.append(
                {
                    "name": product.display_name,
                    "qtyText": quantity_text(d.quantity) + (f" {product.unit}" if product.unit else ""),
                    "costText": money(effective_cost) if effective_cost is not None else "none",
                    "costUpdated": changed,
                    "lineTotalText": money(line_total(effective_cost, d.quantity))
                    if effective_cost is not None
                    else "\u2014",
                }
            )
        valuation_complete = unknown_cost_count == 0
        payout_total_cents: int | None = total_cents if valuation_complete else None
        movement_ids: list[int] = []

        actor = self._host.admin_actor()

        def commit() -> None:
            movement_ids.extend(self._host.till.receive_batch(batch_lines, supplier, actor=actor))

        if not self._save(commit):
            return
        if and_payout:
            self._open_payout(supplier, movement_ids, payout_total_cents)
            return
        self._lines = []
        self._edit_key = ""
        self._edit_field = ""
        self._set_entry("")
        self._done = {
            "supplier": supplier,
            "lineCount": len(batch_lines),
            "costUpdates": cost_updates,
            "unknownCostCount": unknown_cost_count,
            "valuationComplete": valuation_complete,
            "total": money(total_cents) if valuation_complete else "Incomplete",
            "totalCents": payout_total_cents,
            "movementIds": movement_ids,
            "lines": summary_lines[:6],
            "moreLines": max(0, len(summary_lines) - 6),
        }
        self._host.emit()

    @Slot()
    def deliveryRecordPayout(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "admin" and self._open and self._done is not None):
            return
        done = self._done
        raw_total = done.get("totalCents")
        payout_total = int(raw_total) if (done.get("valuationComplete", True) and raw_total is not None) else None
        self._open_payout(
            str(done.get("supplier", "")),
            [int(mid) for mid in done.get("movementIds", [])],
            payout_total,
        )
