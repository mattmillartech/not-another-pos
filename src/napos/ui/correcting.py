"""The screen that corrects how a saved sale was paid, as a composed QObject sub-controller. See services/corrections.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.corrections import REASONS
from ..services.access import Attempt
from ..services.corrections import CorrectionDesk
from ..services.refunds import RefundDesk
from .state import ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class CorrectionController(QObject):
    """Composed QObject behind CorrectionScreen.qml, reached from a sale on the Sales screen."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        refund_desk: Callable[[], RefundDesk],
        set_screen: Callable[[str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._refund_desk = refund_desk
        self._set_screen = set_screen
        self.desk = CorrectionDesk(host.till)
        self._correction_saved = False

    def build_view(self) -> dict[str, Any]:
        return self.desk.view()

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "correction" and self._host.elevated() else {}

    def _correction_does(self, act: Callable[[], None]) -> None:
        """Run one action on the screen, which needs the admin passcode."""
        self._host.run_action("correction", act, save_prefix="")

    @Slot()
    def correctionOpen(self) -> None:
        desk = self._refund_desk()
        if (
            self._host.elevated()
            and self._host.screen() == "refund"
            and desk.number is not None
            and not desk.reviewing
            and desk.done is None
        ):
            self.desk.open(desk.number)
            self._correction_saved = False
            self._set_screen("correction")
            self._host.emit()

    @Slot()
    def correctionBack(self) -> None:
        """Back to the sale, reloading only when a correction was saved."""
        if self._host.elevated() and self._host.screen() == "correction":
            self._set_screen("refund")
            if self._correction_saved:
                self._correction_saved = False
                self._host.emit(self._refund_desk().open(self.desk.number))
            else:
                self._host.emit()

    @Slot(int)
    def correctionPayment(self, position: int) -> None:
        self._correction_does(lambda: self.desk.choose_payment(position))

    @Slot(str)
    def correctionMethod(self, method: str) -> None:
        self._correction_does(lambda: self.desk.choose_method(method))

    @Slot(str)
    def correctionReason(self, reason: str) -> None:
        self._correction_does(lambda: self.desk.set_reason(reason))

    @Slot(int)
    def correctionTurn(self, by: int) -> None:
        self._correction_does(lambda: self.desk.turn(by))

    @Slot(int)
    def correctionHistoryTurn(self, by: int) -> None:
        self._correction_does(lambda: self.desk.turn_history(by))

    @Slot()
    def correctionTypeReason(self) -> None:
        def take(text: str) -> str:
            try:
                self.desk.set_reason(text)
            except ValueError as error:
                return str(error)
            return ""

        if self._host.elevated() and self._host.screen() == "correction":
            current = self.desk.reason if self.desk.reason not in REASONS else ""
            self._host.open_naming("correction", current, title="Why is it corrected?", done=take)

    @Slot()
    def correctionConfirm(self) -> None:
        """Record what is on screen. The till checks the passcode again for each one."""
        if self._host.elevated() and self._host.screen() == "correction" and (question := self.desk.question()):
            self._host.ask_admin("", question, record=self._record_correction)

    def _record_correction(self, verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
        attempt, problem = self.desk.confirm(self._host.clerk(), "", self._host.now(), verified=verified)
        if self.desk.done:
            self._correction_saved = True
        return attempt, problem
