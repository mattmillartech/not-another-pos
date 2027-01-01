"""Settings > Staff as a composed QObject sub-controller. See services/staff.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.money import money
from ..services.staff import StaffDesk
from ..services.till import SaveFailed
from .state import Good, ShellHost


def _percent(points: int) -> str:
    whole, part = divmod(points, 100)
    return f"{whole}.{part:02d}".rstrip("0").rstrip(".") + "%"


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

    def _limited_clerk(self) -> str:
        """The picked clerk, if allowances apply to them (an admin has none)."""
        one = self._desk.one
        return one.name if one is not None and not one.admin else ""

    def limits_view(self) -> dict[str, Any]:
        """Payout limits and allowances for the Staff screen."""
        till = self._host.till
        name = self._limited_clerk()
        per, daily = till.clerk_limits(name) if name else (0, 0)
        return {
            "per": money(till.clerk_payout_limit) if till.clerk_payout_limit else "Off",
            "day": money(till.clerk_daily_limit) if till.clerk_daily_limit else "No limit",
            "name": name,
            "ownPer": money(per) if per else "Off",
            "ownDay": money(daily) if daily else "No limit",
            "own": bool(name and till.own_clerk_limits(name)),
            "discountOwn": bool(name and till.own_staff_discount_limit(name) is not None),
            "discountLimit": _percent(till.staff_discount_limit_for(name)) if name else "",
            "refundAllowed": bool(name and till.clerk_can_refund(name)),
        }

    @Slot()
    def shareOwnStaffDiscountLimit(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "staff"):
            return
        if name := self._limited_clerk():
            problem = self._change_staff(lambda: self._host.till.set_own_staff_discount_limit(name, None))
            self._host.emit(problem or Good(f"{name} now uses everyone's staff discount limit."))

    @Slot()
    def toggleClerkRefund(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "staff"):
            return
        if name := self._limited_clerk():
            allowed = not self._host.till.clerk_can_refund(name)
            problem = self._change_staff(lambda: self._host.till.set_clerk_can_refund(name, allowed))
            self._host.emit(problem or Good(f"{name} can {'now' if allowed else 'no longer'} do refunds."))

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
