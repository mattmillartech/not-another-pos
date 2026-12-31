"""Choosing a category, group or supplier in Admin Products, mixed into the controller.

See qml/ChoicePicker.qml. A choice is always a tap on a name already in use, a new one typed, or none.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.sale import Product, supplier_problem
from ..services.catalog import filter_products
from ..services.names import alphabetical, as_known
from .state import AdminPanel, ShellHost

CHOICES = 21  # one page of the picker: three across and seven down
UNGROUPED = "\x01"  # the choice that shows the products in no group; no name can be typed like it


@dataclass
class GroupEdit:
    """A group whose members are being chosen."""

    name: str
    order: list[str]  # product keys, as they were when it opened, so that a tap moves nothing
    page: int = 0
    query: str = ""
    removing: bool = False


@dataclass
class Picking:
    purpose: str  # a key of TITLES
    key: str = ""  # the product it is chosen for, when it is not a filter of the list
    page: int = 0
    query: str = ""
    covered: AdminPanel | None = None
    editing: GroupEdit | None = None  # opened from the list of groups, and covers it


TITLES = {
    "category": "Category for {}",
    "bulk_category": "Category for bulk edit",
    "filter_category": "Show one category",
    "supplier": "Supplier of {}",
    "bulk_supplier": "Supplier for bulk edit",
    "group": "Group for {}",
    "filter_group": "Show one group",
    "groups": "Groups: tap one to change it",
    "stocktake_category": "Stocktake one category",
    "stocktake_supplier": "Stocktake one supplier",
}
# What a picker of each sort offers beside the names: to choose none, and to type a new one.
BESIDE = {
    "category": ("", "New category"),
    "bulk_category": ("No change", "New category"),
    "filter_category": ("All categories", ""),
    "supplier": ("No supplier", "New supplier"),
    "bulk_supplier": ("No supplier", "New supplier"),
    "group": ("No group", "New group"),
    "filter_group": ("All groups", ""),
    "groups": ("", "New group"),
    "stocktake_category": ("All counted products", ""),
    "stocktake_supplier": ("All counted products", ""),
}
NO_KEY = (
    "filter_category",
    "filter_group",
    "groups",
    "bulk_category",
    "bulk_supplier",
    "stocktake_category",
    "stocktake_supplier",
)  # not about one product
STOCKTAKE_PURPOSES = ("stocktake_category", "stocktake_supplier")


def counted(number: int) -> str:
    return f"{number} product" if number == 1 else f"{number} products"


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class PickerController(QObject):
    """Composed QObject sub-controller behind ChoicePicker.qml and GroupEditor.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        products: Callable[[], dict[str, Product]],
        get_admin: Callable[[], str],
        get_admin_category: Callable[[], str],
        set_admin_category: Callable[[str], None],
        get_admin_group: Callable[[], str],
        set_admin_group: Callable[[str], None],
        reset_admin_page: Callable[[], None],
        get_known_categories: Callable[[], list[str]],
        set_known_categories: Callable[[list[str]], None],
        supplier_names: Callable[[], list[str]],
        save: Callable[[Callable[[], Any]], bool],
        change_product: Callable[..., bool],
        new_category: Callable[[], None],
        edit_supplier: Callable[[bool], None],
        get_message: Callable[[], str],
        get_admin_panel: Callable[[], AdminPanel],
        set_admin_panel: Callable[[AdminPanel], None],
        set_admin_panel_raw: Callable[[AdminPanel], None],
        get_bulk_category: Callable[[], str | None] = lambda: None,
        set_bulk_category: Callable[[str | None], None] = lambda _: None,
        get_bulk_supplier: Callable[[], str | None] = lambda: None,
        set_bulk_supplier: Callable[[str | None], None] = lambda _: None,
        clear_bulk_confirming: Callable[[], None] = lambda: None,
        get_stocktake_scope: Callable[[], tuple[str, str]] = lambda: ("all", ""),
        apply_stocktake_scope: Callable[[str, str], None] = lambda _k, _v: None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._products = products
        self._get_admin = get_admin
        self._get_admin_category = get_admin_category
        self._set_admin_category = set_admin_category
        self._get_admin_group = get_admin_group
        self._set_admin_group = set_admin_group
        self._reset_admin_page = reset_admin_page
        self._get_known_categories = get_known_categories
        self._set_known_categories = set_known_categories
        self._supplier_names = supplier_names
        self._save = save
        self._change_product = change_product
        self._new_category = new_category
        self._edit_supplier = edit_supplier
        self._get_message = get_message
        self._get_admin_panel = get_admin_panel
        self._set_admin_panel = set_admin_panel
        self._set_admin_panel_raw = set_admin_panel_raw
        self._get_bulk_category = get_bulk_category
        self._set_bulk_category = set_bulk_category
        self._get_bulk_supplier = get_bulk_supplier
        self._set_bulk_supplier = set_bulk_supplier
        self._clear_bulk_confirming = clear_bulk_confirming
        self._get_stocktake_scope = get_stocktake_scope
        self._apply_stocktake_scope = apply_stocktake_scope
        self._choosing: Picking | None = None

    def _in_products(self) -> bool:
        return self._host.elevated() and self._host.screen() == "admin"

    def _picker_allowed(self, purpose: str) -> bool:
        if purpose in STOCKTAKE_PURPOSES:
            return self._host.elevated() and self._host.screen() == "stocktake"
        return self._in_products()

    def _category_names(self) -> list[str]:
        """Those products are in, and those one has moved out of since the till started."""
        return alphabetical([*(p.category for p in self._products().values()), *self._get_known_categories()])

    def _group_names(self) -> list[str]:
        return alphabetical(p.group_name for p in self._products().values())

    def _groups_by_key(self) -> dict[str, list[Product]]:
        groups: dict[str, list[Product]] = {}
        for product in self._products().values():
            if product.group_name:
                groups.setdefault(product.group_name.casefold(), []).append(product)
        return groups

    def members(self, group: str) -> list[Product]:
        folded = group.casefold()
        return [p for p in self._products().values() if folded and p.group_name.casefold() == folded]

    def _set_group(self, keys: list[str], group: str) -> bool:
        return self._save(lambda: self._host.till.set_group(keys, group))

    def _choices(self, picking: Picking) -> list[tuple[str, str, str]]:
        """What can be chosen, as value, words and a note under them."""
        if picking.purpose in ("category", "bulk_category"):
            found = [(name, name, "") for name in self._category_names()]
        elif picking.purpose == "filter_category":
            found = [(name, name, "") for name in alphabetical(p.category for p in self._products().values())]
        elif picking.purpose in ("supplier", "bulk_supplier"):
            found = [(name, name, "") for name in alphabetical(self._supplier_names())]
        elif picking.purpose == "stocktake_category":
            counted_products = [p for p in self._products().values() if p.stock is not None]
            by_cat: dict[str, list[Product]] = {}
            for p in counted_products:
                if p.category:
                    by_cat.setdefault(p.category.casefold(), []).append(p)
            found = [(by_cat[k][0].category, by_cat[k][0].category, counted(len(by_cat[k]))) for k in sorted(by_cat)]
        elif picking.purpose == "stocktake_supplier":
            counted_products = [p for p in self._products().values() if p.stock is not None]
            by_sup: dict[str, list[Product]] = {}
            for p in counted_products:
                if p.supplier:
                    by_sup.setdefault(p.supplier.casefold(), []).append(p)
            found = [(by_sup[k][0].supplier, by_sup[k][0].supplier, counted(len(by_sup[k]))) for k in sorted(by_sup)]
        else:
            groups = self._groups_by_key()
            found = [
                (groups[key][0].group_name, groups[key][0].group_name, counted(len(groups[key])))
                for key in sorted(groups)
            ]
            if picking.purpose == "filter_group":
                found.insert(0, (UNGROUPED, "Not grouped", ""))
        query = picking.query.casefold()
        return [choice for choice in found if query in choice[1].casefold()]

    def _chosen(self, picking: Picking) -> str:
        if picking.purpose == "filter_category":
            return self._get_admin_category()
        if picking.purpose == "filter_group":
            return self._get_admin_group()
        if picking.purpose == "stocktake_category":
            kind, value = self._get_stocktake_scope()
            return value if kind == "category" else ""
        if picking.purpose == "stocktake_supplier":
            kind, value = self._get_stocktake_scope()
            return value if kind == "supplier" else ""
        if picking.purpose == "bulk_category":
            return self._get_bulk_category() or ""
        if picking.purpose == "bulk_supplier":
            return self._get_bulk_supplier() or ""
        product = self._products().get(picking.key)
        if product is None:
            return ""
        values = {"category": product.category, "supplier": product.supplier, "group": product.group_name}
        return values.get(picking.purpose, "")

    @Slot(str)
    def openPicker(self, purpose: str) -> None:
        if purpose not in TITLES or not self._picker_allowed(purpose):
            return
        key = "" if purpose in NO_KEY else self._get_admin()
        if purpose not in NO_KEY and key not in self._products():
            return
        self._show_picker(Picking(purpose, key))

    def _show_picker(self, picking: Picking) -> None:
        """Open it at the page that has what is chosen now."""
        chosen = self._chosen(picking).casefold()
        at = next((i for i, c in enumerate(self._choices(picking)) if c[0].casefold() == chosen), 0)
        picking.page = at // CHOICES
        if picking.purpose in STOCKTAKE_PURPOSES:
            self._choosing = picking
            self._host.emit()
            return
        if picking.purpose in ("filter_category", "filter_group"):
            if self._get_admin_panel() == AdminPanel.PICKER:
                return
            picking.covered = self._get_admin_panel()
            self._set_admin_panel_raw(AdminPanel.PICKER)
        else:
            self._set_admin_panel(AdminPanel.PICKER)
        self._choosing = picking
        self._host.emit()

    @Slot()
    def closePicker(self) -> None:
        picking = self._choosing
        if picking is None or not self._picker_allowed(picking.purpose):
            return
        if picking.purpose in STOCKTAKE_PURPOSES:
            self._choosing = None
            self._host.emit()
            return
        if picking.covered is None:
            self._set_admin_panel(AdminPanel.DETAIL)
        else:
            self._set_admin_panel_raw(picking.covered)
            self._choosing = None
        self._host.emit()

    @Slot(int)
    def turnPicker(self, by: int) -> None:
        picking = self._choosing
        if picking is None:
            return
        last = max((len(self._choices(picking)) - 1) // CHOICES, 0)
        picking.page = max(min(picking.page, last) + by, 0)
        picking.page = min(picking.page, last)
        self._host.emit()

    @Slot(str)
    def choose(self, value: str) -> None:
        picking = self._choosing
        if picking is None or not self._picker_allowed(picking.purpose):
            return
        if picking.purpose == "stocktake_category":
            self._apply_stocktake_scope("category", value)
            self.closePicker()
            return
        if picking.purpose == "stocktake_supplier":
            self._apply_stocktake_scope("supplier", value)
            self.closePicker()
            return
        if picking.purpose == "filter_category":
            self._set_admin_category(value)
            self._reset_admin_page()
        elif picking.purpose == "filter_group":
            self._set_admin_group(value)
            self._reset_admin_page()
        elif picking.purpose == "bulk_category":
            if not value:
                self._set_bulk_category(None)
            else:
                names = self._category_names()
                self._set_bulk_category(as_known(value, names))
                self._set_known_categories(names)
            self._clear_bulk_confirming()
        elif picking.purpose == "bulk_supplier":
            if value:
                if problem := supplier_problem(value):
                    self._host.emit(problem)
                    return
                self._set_bulk_supplier(as_known(value, self._supplier_names()))
            else:
                self._set_bulk_supplier("")
            self._clear_bulk_confirming()
        elif picking.purpose == "groups":
            if value:
                self._edit_group(picking, value)
            return
        elif picking.key != self._get_admin() or self._products().get(picking.key) is None:
            pass
        elif picking.purpose == "category":
            names = self._category_names()
            if not value or not self._change_product(category=as_known(value, names)):
                return
            self._set_known_categories(names)
        elif picking.purpose == "group":
            if not self._set_group([picking.key], value and as_known(value, self._group_names())):
                return
        else:
            if problem := supplier_problem(value):
                self._host.emit(problem)
                return
            if not self._change_product(supplier=value):
                return
        self.closePicker()

    @Slot()
    def newChoice(self) -> None:
        picking = self._choosing
        if picking is None or not self._in_products():
            return
        if picking.purpose == "category":
            self._new_category()
        elif picking.purpose == "bulk_category":
            self._host.open_naming(
                "bulk_category",
                title="New category for bulk edit",
                hint="Type a category name for the selected products.",
                done=self._new_bulk_category,
            )
        elif picking.purpose == "supplier":
            self._edit_supplier(True)
        elif picking.purpose == "bulk_supplier":
            self._host.open_naming(
                "bulk_supplier",
                title="New supplier for bulk edit",
                hint="Where the selected products come from.",
                done=self._new_bulk_supplier,
            )
        elif picking.purpose in ("group", "groups"):
            self._host.open_naming(
                "group_new",
                title="New group",
                hint="The products in a group share one tile on Sell.",
                done=lambda name: self._new_group(picking, name),
            )

    def _new_bulk_category(self, name: str) -> str:
        if not name:
            return "Type a category name."
        if name.casefold() == "favourites":
            return "Favourites is the till's own tab. Choose another name."
        names = self._category_names()
        self._set_known_categories(names)
        category = as_known(name, names)
        self._set_bulk_category(category)
        self._clear_bulk_confirming()
        self._set_admin_panel(AdminPanel.DETAIL)
        return ""

    def _new_bulk_supplier(self, name: str) -> str:
        if not name:
            return "Type a supplier name."
        if problem := supplier_problem(name):
            return problem
        self._set_bulk_supplier(as_known(name, self._supplier_names()))
        self._clear_bulk_confirming()
        self._set_admin_panel(AdminPanel.DETAIL)
        return ""

    def _new_group(self, picking: Picking, name: str) -> str:
        """What is wrong with the name typed, if anything. A name in use is that group."""
        if not name:
            return "Type a group name."
        name = as_known(name, self._group_names())
        if picking.purpose == "groups":
            self._edit_group(picking, name)
            return ""
        if not self._set_group([picking.key], name):
            return str(self._get_message())
        self._set_admin_panel(AdminPanel.DETAIL)
        return ""

    @Slot()
    def manageGroups(self) -> None:
        self.openPicker("groups")

    # ----- one group's members -----

    def _edit_group(self, picking: Picking, name: str) -> None:
        members = {p.key for p in self.members(name)}
        in_order = sorted(self._products().values(), key=lambda p: (p.key not in members, p.display_name.casefold()))
        picking.editing = GroupEdit(name, [p.key for p in in_order])
        self._host.emit()

    def _editing(self) -> GroupEdit | None:
        return self._choosing.editing if self._choosing is not None and self._in_products() else None

    def _listed(self, edit: GroupEdit) -> list[Product]:
        products = self._products()
        ordered = [p for key in edit.order if (p := products.get(key)) is not None]
        found = {p.key for p in filter_products(ordered, edit.query, include_hidden=True)}
        return [p for p in ordered if p.key in found]

    @Slot(str)
    def toggleMember(self, key: str) -> None:
        edit = self._editing()
        products = self._products()
        if edit is None or edit.removing or key not in products:
            return
        member = products[key].group_name.casefold() == edit.name.casefold()
        if self._set_group([key], "" if member else edit.name):
            if self._get_admin_group().casefold() == edit.name.casefold() and not self.members(edit.name):
                self._set_admin_group("")  # no group of that name is left to show
            self._host.emit()

    @Slot(int)
    def turnMembers(self, by: int) -> None:
        edit = self._editing()
        if edit is None:
            return
        last = max((len(self._listed(edit)) - 1) // CHOICES, 0)
        edit.page = max(min(edit.page + by, last), 0)
        self._host.emit()

    @Slot()
    def searchMembers(self) -> None:
        edit = self._editing()
        if edit is None:
            return
        if edit.query:
            edit.query, edit.page = "", 0
            self._host.emit()
            return

        def search(text: str) -> str:
            edit.query, edit.page = text, 0
            return ""

        self._host.open_naming(
            "pick_search",
            title="Search products",
            hint="Name, code, category, supplier or group.",
            done=search,
        )

    @Slot()
    def renameGroup(self) -> None:
        edit = self._editing()
        if edit is None:
            return

        def rename(name: str) -> str:
            if not name:
                return "Type a group name."
            old = edit.name.casefold()
            others = [other for other in self._group_names() if other.casefold() != old]
            if (taken := as_known(name, others)) in others:
                return f"There is already a group called {taken}."
            if not self._set_group([p.key for p in self.members(edit.name)], name):
                return str(self._get_message())
            if self._get_admin_group().casefold() == old:
                self._set_admin_group(name)
            edit.name = name
            return ""

        self._host.open_naming("group_rename", edit.name, title=f"Rename {edit.name}", done=rename)

    @Slot(bool)
    def askRemoveGroup(self, asking: bool) -> None:
        edit = self._editing()
        if edit is not None:
            edit.removing = asking
            self._host.emit()

    @Slot()
    def removeGroup(self) -> None:
        """Take every product out of the group. None of them is deleted."""
        edit, picking = self._editing(), self._choosing
        if edit is None or picking is None or not edit.removing:
            return
        if self._set_group([p.key for p in self.members(edit.name)], ""):
            if self._get_admin_group().casefold() == edit.name.casefold():
                self._set_admin_group("")
            picking.editing = None
            self._host.emit()

    @Slot()
    def closeGroup(self) -> None:
        if self._choosing is not None:
            self._choosing.editing = None
            self._host.emit()

    def group_view(self) -> dict[str, Any]:
        edit = self._choosing.editing if self._choosing is not None else None
        if edit is None:
            return {"open": False}
        found = self._listed(edit)
        pages = max((len(found) - 1) // CHOICES + 1, 1)
        page = min(edit.page, pages - 1)
        folded = edit.name.casefold()
        members = len(self.members(edit.name))
        shown = []
        for p in found[page * CHOICES : (page + 1) * CHOICES]:
            inside = p.group_name.casefold() == folded
            note = "In this group" if inside else f"Now in {p.group_name}" if p.group_name else ""
            label = p.display_name + (" (hidden)" if p.hidden else "")
            shown.append({"value": p.key, "label": label, "note": note, "on": inside})
        return {
            "open": True,
            "name": edit.name,
            "count": counted(members),
            "members": members,
            "products": shown,
            "page": page,
            "pages": pages,
            "query": edit.query,
            "removing": edit.removing,
        }

    @Property(dict, notify=changed)
    def groupView(self) -> dict[str, Any]:
        return self.group_view()

    @Slot()
    def searchPicker(self) -> None:
        picking = self._choosing
        if picking is None or not self._picker_allowed(picking.purpose):
            return
        if picking.query:
            picking.query, picking.page = "", 0
            self._host.emit()
            return

        def search(text: str) -> str:
            picking.query, picking.page = text, 0
            return ""

        self._host.open_naming("pick_search", title="Search this list", done=search)

    def picker_view(self) -> dict[str, Any]:
        picking = self._choosing
        if picking is None:
            return {"open": False}
        found = self._choices(picking)
        pages = max((len(found) - 1) // CHOICES + 1, 1)
        page = min(picking.page, pages - 1)
        chosen = self._chosen(picking).casefold()
        product = self._products().get(picking.key)
        none_label, new_label = BESIDE[picking.purpose]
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
            "noneOn": self._get_bulk_supplier() == ""
            if picking.purpose == "bulk_supplier"
            else self._get_bulk_category() is None
            if picking.purpose == "bulk_category"
            else not chosen,
            "newLabel": new_label,
            "canManage": picking.purpose == "group",
        }

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.picker_view()
