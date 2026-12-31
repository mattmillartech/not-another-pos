"""Admin Customers screen and Sell inline customer picker as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.customers import tidy_customer_name, tidy_customer_note, tidy_email, tidy_phone
from ..domain.sale import Sale
from ..services.customers import CustomerDesk, CustomerService
from ..services.till import SaveFailed
from .state import Good, SellPanel, ShellHost

SELL_CUSTOMER_ROWS = 6  # active customers on one page of the Sell inline picker


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class CustomerController(QObject):
    """Composed QObject behind CustomersScreen.qml and the Sell customer picker."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        sale: Callable[[], Sale],
        get_sell_panel: Callable[[], SellPanel],
        set_sell_panel: Callable[[SellPanel], None],
        open_sale_from_customers: Callable[[int], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._sale = sale
        self._get_sell_panel = get_sell_panel
        self._set_sell_panel = set_sell_panel
        self._open_sale_from_customers = open_sale_from_customers
        self.service = CustomerService(host.till)
        self.reset()
        self.reset_sell_customer()

    def reset(self) -> None:
        self.desk = CustomerDesk(self.service)

    def reset_sell_customer(self) -> None:
        self._sell_customer_query = ""
        self._sell_customer_page = 0
        self._sell_customer_creating = False
        self._sell_customer_new_name = ""
        self._sell_customer_new_phone = ""
        self._sell_customer_new_email = ""
        self._sell_customer_new_note = ""

    # ----- Admin Customers screen -----

    def build_view(self) -> dict[str, Any]:
        return self.desk.view()

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "customers" and self._host.elevated() else {}

    def _customer_does(self, act: Callable[[], Any]) -> None:
        self._host.run_action("customers", lambda: (act(), "")[1])

    def _customer_types(
        self,
        title: str,
        text: str,
        done: Callable[[str], Any],
        *,
        hint: str = "",
    ) -> None:
        if not (self._host.elevated() and self._host.screen() == "customers"):
            return

        def take(value: str) -> str:
            try:
                done(value)
            except SaveFailed as error:
                return f"Not saved: {error}"
            except ValueError as error:
                return str(error)
            return ""

        self._host.open_naming("customers", text, title=title, hint=hint, done=take)

    @Slot()
    def customersSearch(self) -> None:
        self._customer_types(
            "Search customers",
            self.desk.query,
            self.desk.set_query,
            hint="Name, phone or email",
        )

    @Slot()
    def customersToggleActiveOnly(self) -> None:
        self._customer_does(self.desk.toggle_active_only)

    @Slot()
    def customersClearFilters(self) -> None:
        self._customer_does(self.desk.clear_filters)

    @Slot(int)
    def customersTurn(self, by: int) -> None:
        self._customer_does(lambda: self.desk.turn(by))

    @Slot(int)
    def customerPick(self, customer_id: int) -> None:
        self._customer_does(lambda: self.desk.pick(customer_id))

    @Slot(int)
    def customerHistoryTurn(self, by: int) -> None:
        self._customer_does(lambda: self.desk.turn_history(by))

    @Slot()
    def customerNew(self) -> None:
        self._customer_types("New customer name", "", self.desk.create)

    @Slot()
    def customerRename(self) -> None:
        one = self.desk.selected()
        if one is None:
            return
        self._customer_types("Rename customer", one.name, self.desk.rename)

    @Slot()
    def customerEditPhone(self) -> None:
        one = self.desk.selected()
        if one is None:
            return
        self._customer_types("Phone number", one.phone, self.desk.set_phone, hint="Leave blank to clear")

    @Slot()
    def customerEditEmail(self) -> None:
        one = self.desk.selected()
        if one is None:
            return
        self._customer_types("Email address", one.email, self.desk.set_email, hint="Leave blank to clear")

    @Slot()
    def customerEditNote(self) -> None:
        one = self.desk.selected()
        if one is None:
            return
        self._customer_types("Customer note", one.note, self.desk.set_note, hint="Leave blank to clear")

    @Slot()
    def customerToggleActive(self) -> None:
        self._customer_does(self.desk.toggle_active)

    @Slot(int)
    def customerOpenSale(self, number: int) -> None:
        """Jump from a customer's purchase history row directly to that receipt in Sales & refunds."""
        if not (self._host.elevated() and self._host.screen() == "customers"):
            return
        self._open_sale_from_customers(number)

    # ----- Sell inline customer picker -----

    def sell_customer_view(self) -> dict[str, Any]:
        if self._get_sell_panel() != SellPanel.CUSTOMER:
            return {"open": False}
        total = self.service.count_customers(self._sell_customer_query, active_only=True)
        pages = max((total - 1) // SELL_CUSTOMER_ROWS + 1, 1)
        self._sell_customer_page = max(0, min(self._sell_customer_page, pages - 1))
        rows = self.service.list_customers(
            self._sell_customer_query,
            active_only=True,
            limit=SELL_CUSTOMER_ROWS,
            offset=self._sell_customer_page * SELL_CUSTOMER_ROWS,
        )
        sale = self._sale()
        return {
            "open": True,
            "creating": self._sell_customer_creating,
            "query": self._sell_customer_query,
            "rows": [
                {
                    "id": c.id,
                    "name": c.name,
                    "on": sale.customer_id == c.id,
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
        if self._host.screen() != "sell" or self._sale().frozen:
            return
        self._set_sell_panel(SellPanel.CUSTOMER)
        self._sell_customer_creating = False
        self._sell_customer_page = 0
        self._host.emit()

    @Slot()
    def closeSellCustomer(self) -> None:
        if self._get_sell_panel() == SellPanel.CUSTOMER:
            self._set_sell_panel(SellPanel.GRID)
            self._host.emit()

    @Slot()
    def sellCustomerSearch(self) -> None:
        if self._host.screen() != "sell" or self._get_sell_panel() != SellPanel.CUSTOMER:
            return

        def take(query: str) -> str:
            self._sell_customer_query = " ".join(query.split())
            self._sell_customer_page = 0
            return ""

        self._host.open_naming(
            "sell_customer",
            self._sell_customer_query,
            title="Search customers",
            hint="Name, phone or email",
            done=take,
        )

    @Slot()
    def sellCustomerClearSearch(self) -> None:
        if self._host.screen() == "sell" and self._get_sell_panel() == SellPanel.CUSTOMER:
            self._sell_customer_query = ""
            self._sell_customer_page = 0
            self._host.emit()

    @Slot(int)
    def sellCustomerTurn(self, by: int) -> None:
        if self._host.screen() != "sell" or self._get_sell_panel() != SellPanel.CUSTOMER:
            return
        total = self.service.count_customers(self._sell_customer_query, active_only=True)
        pages = max((total - 1) // SELL_CUSTOMER_ROWS + 1, 1)
        self._sell_customer_page = max(0, min(self._sell_customer_page + by, pages - 1))
        self._host.emit()

    @Slot(int)
    def sellCustomerPick(self, customer_id: int) -> None:
        sale = self._sale()
        if self._host.screen() != "sell" or sale.frozen:
            return
        customer = self.service.get(customer_id)
        if customer is None or not customer.active:
            self._host.emit("That customer is no longer available.")
            return
        sale.set_customer(customer.id, customer.name)
        self._set_sell_panel(SellPanel.GRID)
        self._host.emit(Good(f"Customer: {customer.name}"))

    @Slot()
    def sellCustomerClear(self) -> None:
        sale = self._sale()
        if self._host.screen() != "sell" or sale.frozen:
            return
        sale.set_customer(None)
        self._set_sell_panel(SellPanel.GRID)
        self._host.emit()

    @Slot()
    def sellCustomerStartNew(self) -> None:
        if self._host.screen() != "sell" or self._get_sell_panel() != SellPanel.CUSTOMER or self._sale().frozen:
            return
        self._sell_customer_creating = True
        self._sell_customer_new_name = ""
        self._sell_customer_new_phone = ""
        self._sell_customer_new_email = ""
        self._sell_customer_new_note = ""
        self._host.emit()

    @Slot()
    def sellCustomerCancelNew(self) -> None:
        if self._host.screen() == "sell" and self._sell_customer_creating:
            self._sell_customer_creating = False
            self._host.emit()

    @Slot(str)
    def sellCustomerNewField(self, field_name: str) -> None:
        if self._host.screen() != "sell" or not self._sell_customer_creating:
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

        self._host.open_naming("sell_customer", current, title=title, hint=hint, done=take)

    @Slot()
    def sellCustomerSaveNew(self) -> None:
        sale = self._sale()
        if self._host.screen() != "sell" or not self._sell_customer_creating or sale.frozen:
            return
        try:
            customer = self.service.create(
                self._sell_customer_new_name,
                self._sell_customer_new_phone,
                self._sell_customer_new_email,
                self._sell_customer_new_note,
            )
        except SaveFailed as error:
            self._host.emit(f"Not saved: {error}")
            return
        except ValueError as error:
            self._host.emit(str(error))
            return
        sale.set_customer(customer.id, customer.name)
        self._set_sell_panel(SellPanel.GRID)
        self._host.emit(Good(f"Customer added: {customer.name}"))
