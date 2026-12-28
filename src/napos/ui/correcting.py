"""The screen that corrects how a saved sale was paid, mixed into the controller. See services/corrections.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Slot

from ..services.access import Attempt
from ..services.corrections import CorrectionDesk
from ..services.refunds import RefundDesk
from ..services.till import Till


class Correcting:
    """The part of the controller behind CorrectionScreen.qml, reached from a sale on the Sales screen."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        now: Callable[[], float]
        _screen: str
        _elevated: bool
        _clerk: str
        _desk: RefundDesk

        def _emit(self, message: str = "") -> None: ...
        def _open_naming(
            self,
            purpose: str,
            text: str = "",
            *,
            title: str = "",
            hint: str = "",
            done: Callable[[str], str] | None = None,
        ) -> None: ...
        def _run_action(
            self,
            screen: str,
            act: Callable[[], str | None],
            *,
            allow: bool = True,
            save_prefix: str = "Not saved: ",
            before: Callable[[], None] | None = None,
            after: Callable[[], None] | None = None,
        ) -> None: ...
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
        ) -> None: ...

    def _start_correcting(self) -> None:
        self._corrections = CorrectionDesk(self.till)

    def _correction_does(self, act: Callable[[], None]) -> None:
        """Run one action on the screen, which needs the admin passcode."""
        self._run_action("correction", act, save_prefix="")

    @Slot()
    def correctionOpen(self) -> None:
        desk = self._desk
        if (
            self._elevated
            and self._screen == "refund"
            and desk.number is not None
            and not desk.reviewing
            and desk.done is None
        ):
            self._corrections.open(desk.number)
            self._screen = "correction"
            self._emit()

    @Slot()
    def correctionBack(self) -> None:
        """Back to the sale, read again as it now stands."""
        if self._elevated and self._screen == "correction":
            self._screen = "refund"
            self._emit(self._desk.open(self._corrections.number))

    @Slot(int)
    def correctionPayment(self, position: int) -> None:
        self._correction_does(lambda: self._corrections.choose_payment(position))

    @Slot(str)
    def correctionMethod(self, method: str) -> None:
        self._correction_does(lambda: self._corrections.choose_method(method))

    @Slot(str)
    def correctionReason(self, reason: str) -> None:
        self._correction_does(lambda: self._corrections.set_reason(reason))

    @Slot(int)
    def correctionTurn(self, by: int) -> None:
        self._correction_does(lambda: self._corrections.turn(by))

    @Slot()
    def correctionTypeReason(self) -> None:
        def take(text: str) -> str:
            try:
                self._corrections.set_reason(text)
            except ValueError as error:
                return str(error)
            return ""

        if self._elevated and self._screen == "correction":
            self._open_naming("correction", "", title="Why is it corrected?", done=take)

    @Slot()
    def correctionConfirm(self) -> None:
        """Record what is on screen. The till checks the passcode again for each one."""
        if self._elevated and self._screen == "correction" and (question := self._corrections.question()):
            self._ask_admin("", question, record=self._record_correction)

    def _record_correction(self, verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
        return self._corrections.confirm(self._clerk, "", self.now(), verified=verified)
