"""Settings > Other payment methods as a composed QObject sub-controller. See services/methods.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.money import active_currency, format_entry
from ..domain.sale import Sale
from ..services.methods import MethodDesk
from ..services.till import SaveFailed
from .state import ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class MethodsController(QObject):
    """Composed QObject behind MethodScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        sale: Callable[[], Sale],
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        take_marks: Callable[[], list[str]],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._sale = sale
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._take_marks = take_marks
        self.desk = MethodDesk(host.till)

    def reset(self) -> None:
        self.desk = MethodDesk(self._host.till)
        self._set_entry("")

    def build_view(self) -> dict[str, Any]:
        return self.desk.view()

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        if self._host.screen() != "methods" or not self._host.elevated():
            return {}
        spec = active_currency()
        entry = self._get_entry()
        return {
            **self.build_view(),
            "entry": entry,
            "entryText": format_entry(entry, spec),
            "allowDecimal": spec.decimals > 0,
        }

    def sync_methods(self) -> None:
        self._sale().methods = self._host.till.methods  # what has been paid on it keeps the rules it had
        self._take_marks()

    def _change_method(self, act: Callable[[], None]) -> str:
        """Run one change, and say what is wrong with it, if anything."""
        try:
            act()
        except SaveFailed as error:
            return f"Not saved: {error}"
        except ValueError as error:
            return str(error)
        finally:
            self.sync_methods()
        return ""

    def _method_does(self, act: Callable[[], None]) -> None:
        self._host.run_action("methods", act, after=self.sync_methods)

    def _method_types(self, title: str, text: str, done: Callable[[str], None]) -> None:
        if self._host.elevated() and self._host.screen() == "methods":

            def take(name: str) -> str:
                return self._change_method(lambda: done(name))

            self._host.open_naming("method", text, title=title, done=take)

    @Slot(int)
    def methodTurn(self, by: int) -> None:
        self._method_does(lambda: self.desk.turn(by))

    @Slot(str)
    def methodPick(self, key: str) -> None:
        self._set_entry("")
        self._method_does(lambda: self.desk.pick(key))

    @Slot()
    def methodAdd(self) -> None:
        self._method_types("Name of the new payment method", "", self.desk.add)

    @Slot()
    def methodRename(self) -> None:
        if self.desk.one:
            self._method_types("New name", self.desk.one.name, self.desk.rename)

    @Slot(str)
    def methodToggle(self, rule: str) -> None:
        self._method_does(lambda: self.desk.toggle(rule))

    @Slot()
    def methodAnyAmount(self) -> None:
        self._method_does(self.desk.any_amount)

    @Slot()
    def methodTypeFace(self) -> None:
        self._set_entry("")
        self._method_does(self.desk.type_face)

    @Slot()
    def methodSaveFace(self) -> None:
        self._method_does(lambda: self.desk.set_face(self._get_entry()))
        if not self.desk.pricing:
            self._set_entry("")

    @Slot()
    def methodOpenMarking(self) -> None:
        self._set_entry("")
        self._method_does(self.desk.open_marking)

    @Slot()
    def methodCloseMarking(self) -> None:
        self._method_does(self.desk.close_marking)

    @Slot(str)
    def methodToggleCategory(self, category: str) -> None:
        self._method_does(lambda: self.desk.toggle_category(category))

    @Slot(str)
    def methodToggleProduct(self, key: str) -> None:
        self._method_does(lambda: self.desk.toggle_product(key))

    @Slot(int)
    def methodTurnProducts(self, by: int) -> None:
        self._method_does(lambda: self.desk.turn_products(by))

    @Slot(int)
    def methodTurnCategories(self, by: int) -> None:
        self._method_does(lambda: self.desk.turn_categories(by))
