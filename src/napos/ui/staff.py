"""Settings > Staff as a composed QObject sub-controller. See services/staff.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..services.staff import StaffDesk
from ..services.till import SaveFailed
from .state import Good, ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class StaffController(QObject):
    """Composed QObject behind StaffScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        pending_owner: Callable[[], str],
        rename_owner: Callable[[str, str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._pending_owner = pending_owner
        self._rename_owner = rename_owner
        self._desk = StaffDesk(host.till)

    def reset(self) -> None:
        self._desk = StaffDesk(self._host.till)

    def build_view(self) -> dict[str, Any]:
        return self._desk.view()

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "staff" and self._host.elevated() else {}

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
        if self._host.elevated() and self._host.screen() == "staff":
            self._host.emit(self._change_staff(act))

    def _staff_types(self, title: str, text: str, done: Callable[[str], None]) -> None:
        if self._host.elevated() and self._host.screen() == "staff":

            def take(name: str) -> str:
                return self._change_staff(lambda: done(name))

            self._host.open_naming("staff", text, title=title, done=take)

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
        if not (self._host.elevated() and self._host.screen() == "staff"):
            return
        one = self._desk.one
        if one is None:
            return
        if reason := self._host.till.clerk_block_reason(
            one.name, "renaming", signed_in=self._host.clerk(), pending_owner=self._pending_owner()
        ):
            self._host.emit(reason)
            return

        def do_rename(name: str) -> None:
            old = one.name
            self._desk.rename(name, signed_in=self._host.clerk(), pending_owner=self._pending_owner())
            self._rename_owner(old, self._desk.picked)

        self._staff_types("New name", one.name, do_rename)

    @Slot()
    def toggleActive(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "staff"):
            return
        one = self._desk.one
        if one is None:
            self._host.emit("")
            return
        name, was_active = one.name, one.active
        problem = self._change_staff(
            lambda: self._desk.toggle_active(signed_in=self._host.clerk(), pending_owner=self._pending_owner())
        )
        if problem:
            self._host.emit(problem)
        else:
            self._host.emit(Good(f"{name} deactivated." if was_active else f"{name} reactivated."))
