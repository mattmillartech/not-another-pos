"""Admin Customers screen and Sell inline customer picker, mixed into the controller."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Slot

from ..domain.customers import tidy_customer_name, tidy_customer_note, tidy_email, tidy_phone
from ..services.customers import CustomerDesk, CustomerService
from ..services.till import SaveFailed
from .state import ControllerHost, Good

SELL_CUSTOMER_ROWS = 6  # active customers on one page of the Sell inline picker


class ManagingCustomers(ControllerHost):
    """The part of the controller behind CustomersScreen.qml and the Sell customer picker."""

    def _start_customers(self) -> None:
        self._customer_service = CustomerService(self.till)
        self._new_customers()
        self._reset_sell_customer()

    def _new_customers(self) -> None:
        self._customer_desk = CustomerDesk(self._customer_service)

    def _reset_sell_customer(self) -> None:
        self._sell_customer_open = False
        self._sell_customer_query = ""
        self._sell_customer_page = 0
        self._sell_customer_creating = False
        self._sell_customer_new_name = ""
        self._sell_customer_new_phone = ""
        self._sell_customer_new_email = ""
        self._sell_customer_new_note = ""

    # ----- Admin Customers screen -----

    def _customers_view(self) -> dict[str, Any]:
        return self._customer_desk.view()

    def _customer_does(self, act: Callable[[], Any]) -> None:
        self._run_action("customers", lambda: (act(), "")[1])

    def _customer_types(
        self,
        title: str,
        text: str,
        done: Callable[[str], Any],
        *,
        hint: str = "",
    ) -> None:
        if not (self._elevated and self._screen == "customers"):
            return

        def take(value: str) -> str:
            try:
                done(value)
            except SaveFailed as error:
                return f"Not saved: {error}"
            except ValueError as error:
                return str(error)
            return ""

        self._open_naming("customers", text, title=title, hint=hint, done=take)

    @Slot()
    def customersSearch(self) -> None:
        self._customer_types(
            "Search customers",
            self._customer_desk.query,
            self._customer_desk.set_query,
            hint="Name, phone or email",
        )

    @Slot()
    def customersToggleActiveOnly(self) -> None:
        self._customer_does(self._customer_desk.toggle_active_only)

    @Slot()
    def customersClearFilters(self) -> None:
        self._customer_does(self._customer_desk.clear_filters)

    @Slot(int)
    def customersTurn(self, by: int) -> None:
        self._customer_does(lambda: self._customer_desk.turn(by))

    @Slot(int)
    def customerPick(self, customer_id: int) -> None:
        self._customer_does(lambda: self._customer_desk.pick(customer_id))

    @Slot(int)
    def customerHistoryTurn(self, by: int) -> None:
        self._customer_does(lambda: self._customer_desk.turn_history(by))

    @Slot()
    def customerNew(self) -> None:
        self._customer_types("New customer name", "", self._customer_desk.create)

    @Slot()
    def customerRename(self) -> None:
        one = self._customer_desk.selected()
        if one is None:
            return
        self._customer_types("Rename customer", one.name, self._customer_desk.rename)

    @Slot()
    def customerEditPhone(self) -> None:
        one = self._customer_desk.selected()
        if one is None:
            return
        self._customer_types("Phone number", one.phone, self._customer_desk.set_phone, hint="Leave blank to clear")

    @Slot()
    def customerEditEmail(self) -> None:
        one = self._customer_desk.selected()
        if one is None:
            return
        self._customer_types("Email address", one.email, self._customer_desk.set_email, hint="Leave blank to clear")

    @Slot()
    def customerEditNote(self) -> None:
        one = self._customer_desk.selected()
        if one is None:
            return
        self._customer_types("Customer note", one.note, self._customer_desk.set_note, hint="Leave blank to clear")

    @Slot()
    def customerToggleActive(self) -> None:
        self._customer_does(self._customer_desk.toggle_active)

    @Slot(int)
    def customerOpenSale(self, number: int) -> None:
        """Jump from a customer's purchase history row directly to that receipt in Sales & refunds."""
        if not (self._elevated and self._screen == "customers"):
            return
        self._open_sale_from_customers(number)

    # ----- Sell inline customer picker -----

    def _sell_customer_view(self) -> dict[str, Any]:
        if not self._sell_customer_open:
            return {"open": False}
        total = self._customer_service.count_customers(self._sell_customer_query, active_only=True)
        pages = max((total - 1) // SELL_CUSTOMER_ROWS + 1, 1)
        self._sell_customer_page = max(0, min(self._sell_customer_page, pages - 1))
        rows = self._customer_service.list_customers(
            self._sell_customer_query,
            active_only=True,
            limit=SELL_CUSTOMER_ROWS,
            offset=self._sell_customer_page * SELL_CUSTOMER_ROWS,
        )
        return {
            "open": True,
            "creating": self._sell_customer_creating,
            "query": self._sell_customer_query,
            "rows": [
                {
                    "id": c.id,
                    "name": c.name,
                    "detail": c.phone or c.email,
                    "on": self.sale.customer_id == c.id,
                }
                for c in rows
            ],
            "page": self._sell_customer_page,
            "pages": pages,
            "newName": self._sell_customer_new_name,
            "newPhone": self._sell_customer_new_phone,
            "newEmail": self._sell_customer_new_email,
            "newNote": self._sell_customer_new_note,
        }

    @Slot()
    def openSellCustomer(self) -> None:
        if self._screen != "sell" or self.sale.frozen:
            return
        self._close_sell_panels_for_customer()
        self._sell_customer_open = True
        self._sell_customer_creating = False
        self._sell_customer_page = 0
        self._emit()

    @Slot()
    def closeSellCustomer(self) -> None:
        if self._sell_customer_open:
            self._reset_sell_customer()
            self._emit()

    @Slot()
    def sellCustomerSearch(self) -> None:
        if self._screen != "sell" or not self._sell_customer_open:
            return

        def take(query: str) -> str:
            self._sell_customer_query = " ".join(query.split())
            self._sell_customer_page = 0
            return ""

        self._open_naming(
            "sell_customer",
            self._sell_customer_query,
            title="Search customers",
            hint="Name, phone or email",
            done=take,
        )

    @Slot()
    def sellCustomerClearSearch(self) -> None:
        if self._screen == "sell" and self._sell_customer_open:
            self._sell_customer_query = ""
            self._sell_customer_page = 0
            self._emit()

    @Slot(int)
    def sellCustomerTurn(self, by: int) -> None:
        if self._screen != "sell" or not self._sell_customer_open:
            return
        total = self._customer_service.count_customers(self._sell_customer_query, active_only=True)
        pages = max((total - 1) // SELL_CUSTOMER_ROWS + 1, 1)
        self._sell_customer_page = max(0, min(self._sell_customer_page + by, pages - 1))
        self._emit()

    @Slot(int)
    def sellCustomerPick(self, customer_id: int) -> None:
        if self._screen != "sell" or self.sale.frozen:
            return
        customer = self._customer_service.get(customer_id)
        if customer is None or not customer.active:
            self._emit("That customer is no longer available.")
            return
        self.sale.set_customer(customer.id, customer.name)
        self._reset_sell_customer()
        self._emit(Good(f"Customer: {customer.name}"))

    @Slot()
    def sellCustomerClear(self) -> None:
        if self._screen != "sell" or self.sale.frozen:
            return
        self.sale.set_customer(None)
        self._reset_sell_customer()
        self._emit()

    @Slot()
    def sellCustomerStartNew(self) -> None:
        if self._screen != "sell" or not self._sell_customer_open or self.sale.frozen:
            return
        self._sell_customer_creating = True
        self._sell_customer_new_name = ""
        self._sell_customer_new_phone = ""
        self._sell_customer_new_email = ""
        self._sell_customer_new_note = ""
        self._emit()

    @Slot()
    def sellCustomerCancelNew(self) -> None:
        if self._screen == "sell" and self._sell_customer_creating:
            self._sell_customer_creating = False
            self._emit()

    @Slot(str)
    def sellCustomerNewField(self, field_name: str) -> None:
        if self._screen != "sell" or not self._sell_customer_creating:
            return
        prompts = {
            "name": ("Customer name", self._sell_customer_new_name, ""),
            "phone": ("Phone number (optional)", self._sell_customer_new_phone, "Leave blank to skip"),
            "email": ("Email address (optional)", self._sell_customer_new_email, "Leave blank to skip"),
            "note": ("Note (optional)", self._sell_customer_new_note, "Leave blank to skip"),
        }
        if field_name not in prompts:
            return
        title, current, hint = prompts[field_name]

        def take(value: str) -> str:
            try:
                if field_name == "name":
                    self._sell_customer_new_name = tidy_customer_name(value)
                elif field_name == "phone":
                    self._sell_customer_new_phone = tidy_phone(value)
                elif field_name == "email":
                    self._sell_customer_new_email = tidy_email(value)
                elif field_name == "note":
                    self._sell_customer_new_note = tidy_customer_note(value)
            except ValueError as error:
                return str(error)
            return ""

        self._open_naming("sell_customer", current, title=title, hint=hint, done=take)

    @Slot()
    def sellCustomerSaveNew(self) -> None:
        if self._screen != "sell" or not self._sell_customer_creating or self.sale.frozen:
            return
        try:
            customer = self._customer_service.create(
                self._sell_customer_new_name,
                self._sell_customer_new_phone,
                self._sell_customer_new_email,
                self._sell_customer_new_note,
            )
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return
        except ValueError as error:
            self._emit(str(error))
            return
        self.sale.set_customer(customer.id, customer.name)
        self._reset_sell_customer()
        self._emit(Good(f"Customer added: {customer.name}"))
