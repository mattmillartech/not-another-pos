"""Settings > Staff: what its buttons do, mixed into the controller. See services/staff.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..domain.sale import Sale
from ..services.staff import StaffDesk
from ..services.till import SaveFailed, Till
from .state import Naming


class ManagingStaff:
    """The part of the controller behind StaffScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        sale: Sale
        _screen: str
        _elevated: bool
        _clerk: str
        _owner: str
        _restored: bool
        _naming: Naming | None

        def _emit(self, message: str = "") -> None: ...

    def _new_staff(self) -> None:
        self._staff = StaffDesk(self.till)

    def _staff_view(self) -> dict[str, Any]:
        return self._staff.view()

    def _pending_owner(self) -> str:
        return self._owner if self._restored and self.sale.lines else ""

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
        if self._elevated and self._screen == "staff":
            self._emit(self._change_staff(act))

    def _staff_types(self, title: str, text: str, done: Callable[[str], None]) -> None:
        if self._elevated and self._screen == "staff":

            def take(name: str) -> str:
                return self._change_staff(lambda: done(name))

            self._naming = Naming("staff", text, title=title, done=take)
            self._emit()

    @Slot(int)
    def staffTurn(self, by: int) -> None:
        self._staff_does(lambda: self._staff.turn(by))

    @Slot(str)
    def staffPick(self, name: str) -> None:
        self._staff_does(lambda: self._staff.pick(name))

    @Slot()
    def staffAdd(self) -> None:
        self._staff_types("Name of the new staff member", "", self._staff.add)

    @Slot()
    def staffRename(self) -> None:
        if not (self._elevated and self._screen == "staff"):
            return
        one = self._staff.one
        if one is None:
            return
        if reason := self.till.clerk_block_reason(
            one.name, "renaming", signed_in=self._clerk, pending_owner=self._pending_owner()
        ):
            self._emit(reason)
            return

        def rename(name: str) -> None:
            old = one.name
            self._staff.rename(name, signed_in=self._clerk, pending_owner=self._pending_owner())
            if self._owner == old:  # the basket left on screen is theirs under the new name
                self._owner = self._staff.picked

        self._staff_types("New name", one.name, rename)

    @Slot()
    def staffToggleActive(self) -> None:
        self._staff_does(lambda: self._staff.toggle_active(signed_in=self._clerk, pending_owner=self._pending_owner()))
