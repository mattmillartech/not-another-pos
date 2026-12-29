"""Customer directory service and Admin Customers screen desk. Plain Python, no Qt."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.customers import CustomerStore
from ..domain.customers import Customer, CustomerPurchase, CustomerSummary
from ..domain.money import money
from ..domain.refunds import INVOICE
from .till import SaveFailed, Till, _plain_save_error

CUSTOMER_ROWS = 7  # customers on one page of Admin Customers
HISTORY_ROWS = 4  # purchase history rows on one page


@contextmanager
def _writing_customer() -> Iterator[None]:
    """Turn database or OS write errors into SaveFailed; let validation ValueError pass unlogged."""
    try:
        yield
    except (sqlcipher.Error, OSError) as error:
        logging.getLogger(__name__).exception("database write failed")
        raise SaveFailed(_plain_save_error(error)) from error


class CustomerService:
    """What the screens act on for the canonical customer directory."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.book = CustomerStore(till.store)

    def list_customers(
        self,
        query: str = "",
        *,
        active_only: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Customer]:
        return self.book.list_customers(query, active_only=active_only, limit=limit, offset=offset)

    def count_customers(self, query: str = "", *, active_only: bool = False) -> int:
        return self.book.count_customers(query, active_only=active_only)

    def customer_matches(self, customer_id: int, query: str = "", *, active_only: bool = False) -> bool:
        return self.book.customer_matches(customer_id, query, active_only=active_only)

    def customer_position(self, customer_id: int, query: str = "", *, active_only: bool = False) -> int | None:
        return self.book.customer_position(customer_id, query, active_only=active_only)

    def get(self, customer_id: int) -> Customer | None:
        return self.book.get(customer_id)

    def find_by_name(self, name: str) -> Customer | None:
        return self.book.find_by_name(name)

    def create(self, name: str, phone: str = "", email: str = "", note: str = "") -> Customer:
        with _writing_customer():
            return self.book.create(name, phone, email, note)

    def ensure(self, name: str) -> Customer:
        with _writing_customer():
            return self.book.ensure(name)

    def rename(self, customer_id: int, name: str) -> Customer:
        with _writing_customer():
            return self.book.update(customer_id, name=name)

    def set_phone(self, customer_id: int, phone: str) -> Customer:
        with _writing_customer():
            return self.book.update(customer_id, phone=phone)

    def set_email(self, customer_id: int, email: str) -> Customer:
        with _writing_customer():
            return self.book.update(customer_id, email=email)

    def set_note(self, customer_id: int, note: str) -> Customer:
        with _writing_customer():
            return self.book.update(customer_id, note=note)

    def set_active(self, customer_id: int, active: bool) -> Customer:
        with _writing_customer():
            return self.book.update(customer_id, active=active)

    def summary(self, customer_id: int) -> CustomerSummary:
        return self.book.summary(customer_id)

    def history(self, customer_id: int, limit: int, offset: int = 0) -> list[CustomerPurchase]:
        return self.book.history(customer_id, limit, offset)

    def history_count(self, customer_id: int) -> int:
        return self.book.history_count(customer_id)


class CustomerDesk:
    """State and view model for the Admin Customers screen."""

    def __init__(self, service: CustomerService) -> None:
        self.service = service
        self.query = ""
        self.active_only = True
        self.page = 0
        self.picked_id: int | None = None
        self.history_page = 0

    def set_query(self, query: str) -> None:
        self.query = " ".join(query.split())
        self.page = 0
        self.history_page = 0

    def toggle_active_only(self) -> None:
        self.active_only = not self.active_only
        self.page = 0
        self.history_page = 0

    def clear_filters(self) -> None:
        self.query = ""
        self.active_only = True
        self.page = 0
        self.history_page = 0

    def turn(self, by: int) -> None:
        total = self.service.count_customers(self.query, active_only=self.active_only)
        pages = max((total - 1) // CUSTOMER_ROWS + 1, 1)
        self.page = max(0, min(self.page + by, pages - 1))

    def pick(self, customer_id: int) -> None:
        if self.service.get(customer_id) is not None:
            self.picked_id = customer_id
            self.history_page = 0

    def turn_history(self, by: int) -> None:
        one = self._selected()
        if one is None:
            return
        total = self.service.history_count(one.id)
        pages = max((total - 1) // HISTORY_ROWS + 1, 1)
        self.history_page = max(0, min(self.history_page + by, pages - 1))

    def create(self, name: str, phone: str = "", email: str = "", note: str = "") -> Customer:
        created = self.service.create(name, phone, email, note)
        self.query = ""
        self.picked_id = created.id
        self.history_page = 0
        self._jump_to_selected()
        return created

    def rename(self, name: str) -> Customer | None:
        one = self._selected()
        if one is None:
            return None
        updated = self.service.rename(one.id, name)
        self._jump_to_selected()
        return updated

    def set_phone(self, phone: str) -> Customer | None:
        one = self._selected()
        if one is None:
            return None
        return self.service.set_phone(one.id, phone)

    def set_email(self, email: str) -> Customer | None:
        one = self._selected()
        if one is None:
            return None
        return self.service.set_email(one.id, email)

    def set_note(self, note: str) -> Customer | None:
        one = self._selected()
        if one is None:
            return None
        return self.service.set_note(one.id, note)

    def toggle_active(self) -> Customer | None:
        one = self._selected()
        if one is None:
            return None
        updated = self.service.set_active(one.id, not one.active)
        if self.active_only and not updated.active:
            # Keep the deactivated customer visible by switching filter off, or let user see its updated state.
            self.active_only = False
            self._jump_to_selected()
        return updated

    def _jump_to_selected(self) -> None:
        if self.picked_id is None:
            return
        position = self.service.customer_position(self.picked_id, self.query, active_only=self.active_only)
        if position is not None:
            self.page = position // CUSTOMER_ROWS

    def _selected(self) -> Customer | None:
        if self.picked_id is not None:
            found = self.service.get(self.picked_id)
            if found is not None and (not self.active_only or found.active):
                return found
        rows = self.service.list_customers(self.query, active_only=self.active_only, limit=1, offset=0)
        if rows:
            self.picked_id = rows[0].id
            return rows[0]
        self.picked_id = None
        return None

    def selected(self) -> Customer | None:
        return self._selected()

    def view(self) -> dict[str, Any]:
        total = self.service.count_customers(self.query, active_only=self.active_only)
        pages = max((total - 1) // CUSTOMER_ROWS + 1, 1)
        self.page = max(0, min(self.page, pages - 1))
        rows = self.service.list_customers(
            self.query,
            active_only=self.active_only,
            limit=CUSTOMER_ROWS,
            offset=self.page * CUSTOMER_ROWS,
        )
        one = self._selected()
        # If the selected customer is not in the current filtered set, pick the first visible row.
        if (
            one is not None
            and self.query
            and not self.service.customer_matches(one.id, self.query, active_only=self.active_only)
        ):
            one = rows[0] if rows else None
            self.picked_id = one.id if one else None
            self.history_page = 0

        one_view: dict[str, Any] = {}
        if one is not None:
            summary = self.service.summary(one.id)
            hist_total = self.service.history_count(one.id)
            hist_pages = max((hist_total - 1) // HISTORY_ROWS + 1, 1)
            self.history_page = max(0, min(self.history_page, hist_pages - 1))
            purchases = self.service.history(one.id, HISTORY_ROWS, self.history_page * HISTORY_ROWS)
            one_view = {
                "id": one.id,
                "name": one.name,
                "phone": one.phone,
                "email": one.email,
                "note": one.note,
                "active": one.active,
                "summary": _summary_text(summary),
                "history": [self._purchase_row(item) for item in purchases],
                "historyPage": self.history_page,
                "historyPages": hist_pages,
                "saleCount": summary.sale_count,
                "unpaidInvoices": summary.unpaid_invoices,
            }

        return {
            "query": self.query,
            "activeOnly": self.active_only,
            "filtered": bool(self.query) or not self.active_only,
            "rows": [
                {
                    "id": c.id,
                    "name": c.name + ("" if c.active else " (inactive)"),
                    "detail": c.phone or c.email,
                    "active": c.active,
                    "on": one is not None and c.id == one.id,
                }
                for c in rows
            ],
            "page": self.page,
            "pages": pages,
            "one": one_view,
        }

    def _purchase_row(self, item: CustomerPurchase) -> dict[str, Any]:
        when = _short_day(item.at)
        method_labels = []
        for method in item.methods:
            label = self.service.till.method_name(method)
            if method == INVOICE and item.invoice_state:
                label = f"{label} ({item.invoice_state})"
            method_labels.append(label)
        way = ", ".join(method_labels) if method_labels else "Sale"
        if item.refund_count > 0:
            way += " (Refunded)"
        return {
            "saleId": item.sale_id,
            "label": f"Sale {item.sale_id} \u00b7 {when} \u00b7 {way}",
            "amount": money(item.total),
            "refunded": item.refund_count > 0,
            "invoiceState": item.invoice_state,
        }


def _short_day(at: str) -> str:
    when = datetime.fromisoformat(at).astimezone()
    return f"{when:%b} {when.day:02d}"


def _summary_text(summary: CustomerSummary) -> str:
    if summary.sale_count == 0:
        return "No purchases yet"
    sales = f"{summary.sale_count} {'sale' if summary.sale_count == 1 else 'sales'}"
    parts = [sales, f"{money(summary.lifetime_spend)} lifetime"]
    if summary.unpaid_invoices:
        parts.append(f"{summary.unpaid_invoices} unpaid {'invoice' if summary.unpaid_invoices == 1 else 'invoices'}")
    if summary.refund_count:
        parts.append(f"{summary.refund_count} {'refund' if summary.refund_count == 1 else 'refunds'}")
    return " \u00b7 ".join(parts)
