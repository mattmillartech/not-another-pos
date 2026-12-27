"""Settings > Staff: what its buttons do, mixed into the controller. See services/staff.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..domain.access import Person
from ..domain.sale import Sale
from ..services.staff import StaffDesk
from ..services.till import SaveFailed, Till

if TYPE_CHECKING:
    from .controller import Naming


class ManagingStaff:
    """The part of the controller behind StaffScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        sale: Sale
        _screen: str
        _elevated: bool
        _clerk: str
        _owner: str
        _settling: str
        _naming: Naming | None

        @property
        def _seller(self) -> str: ...
        def _emit(self, message: str = "") -> None: ...

    def _new_staff(self) -> None:
        self._staff = StaffDesk(self.till)

    def _staff_deactivate_blocked(self, person: Person) -> str:
        """Why switching this person off is blocked right now, or empty when allowed."""
        if person.admin and len(self.till.admins()) <= 1:
            return "The last admin account cannot be switched off."
        if (self.till.pending is not None and self.till.pending.clerk == person.name) or (
            self.sale.frozen and (self._seller == person.name or self._owner == person.name)
        ):
            return f"{person.name} has an unfinished checkout. Settle or reverse it first."
        if self.sale.lines and (self._clerk == person.name or self._owner == person.name):
            return f"{person.name} has an unpaid basket on screen. Hold, clear, or finish it first."
        return ""

    def _staff_view(self) -> dict[str, Any]:
        return self._staff.view(self._staff_deactivate_blocked)

    def _change_staff(self, act: Callable[[], None]) -> str:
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
        from .controller import Naming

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
        def add(name: str) -> None:
            self._staff.add(name)

        self._staff_types("Name of the new clerk", "", add)

    @Slot()
    def staffRename(self) -> None:
        if self._staff.one is None:
            return

        def finish(new_name: str) -> None:
            result = self._staff.rename(new_name)
            if result is None:
                return
            old_name, renamed = result
            if self._clerk == old_name:
                self._clerk = renamed.name
            if self._owner == old_name:
                self._owner = renamed.name
            if self._settling == old_name:
                self._settling = renamed.name

        self._staff_types("New name", self._staff.one.name, finish)

    @Slot()
    def staffToggleActive(self) -> None:
        def toggle() -> None:
            changed = self._staff.toggle_active(self._staff_deactivate_blocked)
            if changed is not None and not changed.active:
                if self._clerk == changed.name:
                    self._clerk = ""
                if self._owner == changed.name:
                    self._owner = ""

        self._staff_does(toggle)
