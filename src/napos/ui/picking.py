"""Choosing a category, group or supplier in Admin Products, mixed into the controller.

See qml/ChoicePicker.qml. A choice is always a tap on a name already in use, a new one typed, or none.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..domain.sale import Product, supplier_problem
from ..services.names import alphabetical, as_known
from ..services.till import Till

CHOICES = 21  # one page of the picker: three across and seven down


@dataclass
class Picking:
    purpose: str  # a key of TITLES
    key: str = ""  # the product it is chosen for, when it is not a filter of the list
    page: int = 0
    query: str = ""


TITLES = {
    "category": "Category for {}",
    "filter_category": "Show one category",
    "supplier": "Supplier of {}",
}


class Choosing:
    """The part of the controller behind ChoicePicker.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        products: dict[str, Product]
        _screen: str
        _elevated: bool
        _admin: str
        _admin_category: str
        _admin_page: int
        _known_categories: list[str]
        _picking: Picking | None

        def _emit(self, message: str = "") -> None: ...
        def _change_product(self, **changes: object) -> bool: ...
        def _supplier_names(self) -> list[str]: ...
        def newCategory(self) -> None: ...
        def editSupplier(self) -> None: ...
        def _open_naming(
            self,
            purpose: str,
            text: str = "",
            *,
            title: str = "",
            hint: str = "",
            done: Callable[[str], str] | None = None,
        ) -> None: ...

    def _in_products(self) -> bool:
        return self._elevated and self._screen == "admin"

    def _category_names(self) -> list[str]:
        """Those products are in, and those one has moved out of since the till started."""
        return alphabetical([*(p.category for p in self.products.values()), *self._known_categories])

    def _choices(self, picking: Picking) -> list[tuple[str, str, str]]:
        """What can be chosen, as value, words and a note under them."""
        if picking.purpose == "category":
            found = [(name, name, "") for name in self._category_names()]
        elif picking.purpose == "filter_category":
            found = [(name, name, "") for name in alphabetical(p.category for p in self.products.values())]
        else:
            found = [(name, name, "") for name in alphabetical(self._supplier_names())]
        query = picking.query.casefold()
        return [choice for choice in found if query in choice[1].casefold()]

    def _chosen(self, picking: Picking) -> str:
        if picking.purpose == "filter_category":
            return self._admin_category
        product = self.products.get(picking.key)
        if product is None:
            return ""
        return product.category if picking.purpose == "category" else product.supplier

    @Slot(str)
    def openPicker(self, purpose: str) -> None:
        if not self._in_products() or purpose not in TITLES:
            return
        key = "" if purpose.startswith("filter_") else self._admin
        if not purpose.startswith("filter_") and key not in self.products:
            return
        self._show_picker(Picking(purpose, key))

    def _show_picker(self, picking: Picking) -> None:
        """Open it at the page that has what is chosen now."""
        chosen = self._chosen(picking).casefold()
        at = next((i for i, c in enumerate(self._choices(picking)) if c[0].casefold() == chosen), 0)
        picking.page = at // CHOICES
        self._picking = picking
        self._emit()

    @Slot()
    def closePicker(self) -> None:
        self._picking = None
        self._emit()

    @Slot(int)
    def turnPicker(self, by: int) -> None:
        picking = self._picking
        if picking is None:
            return
        last = max((len(self._choices(picking)) - 1) // CHOICES, 0)
        picking.page = max(min(picking.page, last) + by, 0)
        picking.page = min(picking.page, last)
        self._emit()

    @Slot(str)
    def choose(self, value: str) -> None:
        picking = self._picking
        if picking is None or not self._in_products():
            return
        if picking.purpose == "filter_category":
            self._admin_category, self._admin_page = value, 0
        elif picking.key != self._admin or self.products.get(picking.key) is None:
            pass
        elif picking.purpose == "category":
            names = self._category_names()
            if not value or not self._change_product(category=as_known(value, names)):
                return
            self._known_categories = names
        else:
            if problem := supplier_problem(value):
                self._emit(problem)
                return
            if not self._change_product(supplier=value):
                return
        self._picking = None
        self._emit()

    @Slot()
    def newChoice(self) -> None:
        picking = self._picking
        if picking is None or not self._in_products():
            return
        if picking.purpose == "category":
            self.newCategory()
        elif picking.purpose == "supplier":
            self.editSupplier()

    @Slot()
    def searchPicker(self) -> None:
        picking = self._picking
        if picking is None or not self._in_products():
            return
        if picking.query:
            picking.query, picking.page = "", 0
            self._emit()
            return

        def search(text: str) -> str:
            picking.query, picking.page = text, 0
            return ""

        self._open_naming("pick_search", title="Search this list", done=search)

    def _picker_view(self) -> dict[str, Any]:
        picking = self._picking
        if picking is None:
            return {"open": False}
        found = self._choices(picking)
        pages = max((len(found) - 1) // CHOICES + 1, 1)
        page = min(picking.page, pages - 1)
        chosen = self._chosen(picking).casefold()
        product = self.products.get(picking.key)
        none_label, new_label = {
            "category": ("", "New category"),
            "filter_category": ("All categories", ""),
            "supplier": ("No supplier", "New supplier"),
        }[picking.purpose]
        return {
            "open": True,
            "title": TITLES[picking.purpose].format(product.display_name if product else ""),
            "choices": [
                {"value": value, "label": label, "note": note, "on": bool(chosen) and value.casefold() == chosen}
                for value, label, note in found[page * CHOICES : (page + 1) * CHOICES]
            ],
            "page": page,
            "pages": pages,
            "query": picking.query,
            "empty": "No matches" if picking.query else "There are none yet.",
            "noneLabel": none_label,
            "noneOn": not chosen,
            "newLabel": new_label,
            "canManage": False,
        }
