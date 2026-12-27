"""Settings > Other payment methods: what its buttons do, mixed into the controller. See services/methods.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..domain.sale import Sale
from ..services.methods import MethodDesk
from ..services.till import SaveFailed, Till

if TYPE_CHECKING:
    from ..domain.refunds import Method
    from .controller import Naming
    from .worker import WorkerTillProxy


class SettingUpMethods:
    """The part of the controller behind MethodScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till | None
        _proxy: WorkerTillProxy | None
        _saving: bool
        sale: Sale
        _screen: str
        _elevated: bool
        _entry: str
        _naming: Naming | None

        @property
        def _payment_methods(self) -> dict[str, Method]: ...
        def _emit(self, message: str = "") -> None: ...

    def _new_methods(self) -> None:
        source: Any = self._proxy if self._proxy is not None else self.till
        self._methods = MethodDesk(source)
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
            self.sale.methods = self._payment_methods  # what has been paid on it keeps the rules it had
        return ""

    def _method_does(self, act: Callable[[], None]) -> None:
        if not self._saving and self._elevated and self._screen == "methods":
            self._emit(self._change_method(act))

    def _method_types(self, title: str, text: str, done: Callable[[str], None]) -> None:
        from .controller import Naming

        if not self._saving and self._elevated and self._screen == "methods":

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
