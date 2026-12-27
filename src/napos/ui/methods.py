"""Settings > Other payment methods: what its buttons do, mixed into the controller. See services/methods.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..domain.sale import Sale
from ..services.methods import MethodDesk
from ..services.till import SaveFailed, Till

if TYPE_CHECKING:
    from .controller import Naming


class SettingUpMethods:
    """The part of the controller behind MethodScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        sale: Sale
        _screen: str
        _elevated: bool
        _entry: str
        _naming: Naming | None

        def _emit(self, message: str = "") -> None: ...
        def _take_marks(self) -> list[str]: ...

    def _new_methods(self) -> None:
        self._methods = MethodDesk(self.till)
        self._entry = ""

    def _methods_view(self) -> dict[str, Any]:
        return self._methods.view()

    def _change_method(self, act: Callable[[], None]) -> str:
        """Run one change, and say what is wrong with it, if anything."""
        try:
            act()
        except SaveFailed as error:
            return f"Not saved: {error}"
        except ValueError as error:
            return str(error)
        finally:
            self.sale.methods = self.till.methods  # what has been paid on it keeps the rules it had
            self._take_marks()
        return ""

    def _method_does(self, act: Callable[[], None]) -> None:
        if self._elevated and self._screen == "methods":
            self._emit(self._change_method(act))

    def _method_types(self, title: str, text: str, done: Callable[[str], None]) -> None:
        from .controller import Naming

        if self._elevated and self._screen == "methods":

            def take(name: str) -> str:
                return self._change_method(lambda: done(name))

            self._naming = Naming("method", text, title=title, done=take)
            self._emit()

    @Slot(int)
    def methodTurn(self, by: int) -> None:
        self._method_does(lambda: self._methods.turn(by))

    @Slot(str)
    def methodPick(self, key: str) -> None:
        self._entry = ""
        self._method_does(lambda: self._methods.pick(key))

    @Slot()
    def methodAdd(self) -> None:
        self._method_types("Name of the new payment method", "", self._methods.add)

    @Slot()
    def methodRename(self) -> None:
        if self._methods.one:
            self._method_types("New name", self._methods.one.name, self._methods.rename)

    @Slot(str)
    def methodToggle(self, rule: str) -> None:
        self._method_does(lambda: self._methods.toggle(rule))

    @Slot()
    def methodAnyAmount(self) -> None:
        self._method_does(self._methods.any_amount)

    @Slot()
    def methodTypeFace(self) -> None:
        self._entry = ""
        self._method_does(self._methods.type_face)

    @Slot()
    def methodSaveFace(self) -> None:
        self._method_does(lambda: self._methods.set_face(self._entry))
        if not self._methods.pricing:
            self._entry = ""

    @Slot()
    def methodOpenMarking(self) -> None:
        self._entry = ""
        self._method_does(self._methods.open_marking)

    @Slot()
    def methodCloseMarking(self) -> None:
        self._method_does(self._methods.close_marking)

    @Slot(str)
    def methodToggleCategory(self, category: str) -> None:
        self._method_does(lambda: self._methods.toggle_category(category))

    @Slot(str)
    def methodToggleProduct(self, key: str) -> None:
        self._method_does(lambda: self._methods.toggle_product(key))

    @Slot(int)
    def methodTurnProducts(self, by: int) -> None:
        self._method_does(lambda: self._methods.turn_products(by))

    @Slot(int)
    def methodTurnCategories(self, by: int) -> None:
        self._method_does(lambda: self._methods.turn_categories(by))
