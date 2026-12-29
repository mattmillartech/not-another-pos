"""Settings > Staff as a composed QObject sub-controller. See services/staff.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..services.staff import StaffDesk
from ..services.till import SaveFailed, Till
from .state import Good, Naming

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class StaffController(QObject):
    """Composed QObject behind StaffScreen.qml."""

    def __init__(
        self,
        *,
        till: Till,
        screen: Callable[[], str],
        elevated: Callable[[], bool],
        clerk: Callable[[], str],
        pending_owner: Callable[[], str],
        rename_owner: Callable[[str, str], None],
        open_naming: Callable[[Naming], None],
        emit: Callable[[str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._till = till
        self._screen = screen
        self._elevated = elevated
        self._clerk = clerk
        self._pending_owner = pending_owner
        self._rename_owner = rename_owner
        self._open_naming = open_naming
        self._emit = emit
        self._desk = StaffDesk(till)

    def reset(self) -> None:
        self._desk = StaffDesk(self._till)

    def view(self) -> dict[str, Any]:
        return self._desk.view()

    def _change_staff(self, act: Callable[[], None]) -> str:
        """Run one change, and say what is wrong with it, if anything."""
        try:
            act()
        except SaveFailed as error:
            return f"Not saved: {error}"
        except ValueError as error:
            return str(error)
        return ""

    def _staff_does(self, act: Callable[[], None]) -> None:
        if self._elevated() and self._screen() == "staff":
            self._emit(self._change_staff(act))

    def _staff_types(self, title: str, text: str, done: Callable[[str], None]) -> None:
        if self._elevated() and self._screen() == "staff":

            def take(name: str) -> str:
                return self._change_staff(lambda: done(name))

            self._open_naming(Naming("staff", text, title=title, done=take))

    @Slot(int)
    def turn(self, by: int) -> None:
        self._staff_does(lambda: self._desk.turn(by))

    @Slot(str)
    def pick(self, name: str) -> None:
        self._staff_does(lambda: self._desk.pick(name))

    @Slot()
    def add(self) -> None:
        self._staff_types("Name of the new staff member", "", self._desk.add)

    @Slot()
    def rename(self) -> None:
        if not (self._elevated() and self._screen() == "staff"):
            return
        one = self._desk.one
        if one is None:
            return
        if reason := self._till.clerk_block_reason(
            one.name, "renaming", signed_in=self._clerk(), pending_owner=self._pending_owner()
        ):
            self._emit(reason)
            return

        def do_rename(name: str) -> None:
            old = one.name
            self._desk.rename(name, signed_in=self._clerk(), pending_owner=self._pending_owner())
            self._rename_owner(old, self._desk.picked)

        self._staff_types("New name", one.name, do_rename)

    @Slot()
    def toggleActive(self) -> None:
        if not (self._elevated() and self._screen() == "staff"):
            return
        one = self._desk.one
        if one is None:
            self._emit("")
            return
        name, was_active = one.name, one.active
        problem = self._change_staff(
            lambda: self._desk.toggle_active(signed_in=self._clerk(), pending_owner=self._pending_owner())
        )
        if problem:
            self._emit(problem)
        else:
            self._emit(Good(f"{name} deactivated." if was_active else f"{name} reactivated."))
