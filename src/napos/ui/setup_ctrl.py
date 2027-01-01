"""First-run setup screen as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.access import DIGITS, usable
from ..domain.money import CURRENCIES, cash_step_label, currency_spec
from ..services.access import hash_passcode
from ..services.till import SaveFailed
from .currency import currency_picker_view, currency_summary
from .state import ShellHost
from .workers import DaemonPool

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class SetupController(QObject):
    """Composed QObject sub-controller behind SetupScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        passcode_executor: Callable[[], DaemonPool],
        clear_locked_monotonic: Callable[[], None],
        apply_cash_step: Callable[[], None],
        set_screen: Callable[[str], None],
        reset_close_denominations: Callable[[], None] = lambda: None,
        hash_passcode_fn: Callable[[str], str] = hash_passcode,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._passcode_executor = passcode_executor
        self._clear_locked_monotonic = clear_locked_monotonic
        self._apply_cash_step = apply_cash_step
        self._set_screen = set_screen
        self._reset_close_denominations = reset_close_denominations
        self._hash_passcode = hash_passcode_fn
        self.confirmed = False
        self.first = ""
        self.entry = ""
        self.message = ""
        self.shop_name = host.till.shop_profile.name
        self.cash_step = host.till.shop_profile.cash_step
        self.currency_code = host.till.shop_profile.currency_code
        self.currency_picker_open = False
        self.currency_picker_page = 0
        self.busy = False
        self.token = 0

    def build_view(self) -> dict[str, Any]:
        if not self._host.till.needs_setup:
            return {}
        groups = self._host.till.recovery_key.split()
        spec = currency_spec(self.currency_code)
        digit_count = len(self.entry)
        return {
            "recoveryKey": "\n".join("   ".join(groups[at : at + 4]) for at in range(0, len(groups), 4)),
            "confirmed": self.confirmed,
            "confirming": bool(self.first),
            "shopName": self.shop_name,
            "currencyCode": spec.code,
            "currencySummary": currency_summary(spec.code),
            "currencyPicker": currency_picker_view(
                spec.code, self.currency_picker_page, is_open=self.currency_picker_open, locked=False
            ),
            "cashStep": self.cash_step,
            "cashSteps": [{"step": s, "label": cash_step_label(s, spec)} for s in spec.cash_steps],
            "prompt": "Type the admin passcode again" if self.first else "Choose an admin passcode (4 to 8 digits)",
            "dots": "\u25cf " * digit_count,
            "digitCount": digit_count,
            "busy": self.busy,
            "canSubmit": digit_count > 0 and not self.busy,
            "message": self.message,
        }

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view()

    @Slot()
    def setupEditShopName(self) -> None:
        if not self._host.till.needs_setup or self.busy:
            return

        def done(text: str) -> str:
            self.shop_name = text
            self.message = ""
            return ""

        self._host.open_naming(
            "setup_shop_name",
            self.shop_name,
            title="Shop name",
            hint="Shown on the till screens and printed receipts.",
            done=done,
        )

    @Slot()
    def openCurrencyPicker(self) -> None:
        if not self._host.till.needs_setup or self.busy:
            return
        codes = list(CURRENCIES)
        idx = codes.index(self.currency_code) if self.currency_code in codes else 0
        self.currency_picker_page = idx // 6
        self.currency_picker_open = True
        self._host.emit()

    @Slot()
    def closeCurrencyPicker(self) -> None:
        if not self.currency_picker_open:
            return
        self.currency_picker_open = False
        self._host.emit()

    @Slot(int)
    def turnCurrencyPicker(self, by: int) -> None:
        if not self.currency_picker_open:
            return
        pages = max((len(CURRENCIES) - 1) // 6 + 1, 1)
        self.currency_picker_page = max(0, min(self.currency_picker_page + by, pages - 1))
        self._host.emit()

    @Slot(str)
    def chooseCurrency(self, code: str) -> None:
        if not self._host.till.needs_setup or self.busy:
            return
        try:
            spec = currency_spec(code)
        except ValueError:
            return
        self.currency_code = spec.code
        if self.cash_step not in spec.cash_steps:
            self.cash_step = spec.cash_steps[0]
        self.currency_picker_open = False
        self.message = ""
        self._host.emit()

    @Slot(int)
    def setupCashStep(self, step: int) -> None:
        spec = currency_spec(self.currency_code)
        if not self._host.till.needs_setup or self.busy or step not in spec.cash_steps:
            return
        self.cash_step = step
        self.message = ""
        self._host.emit()

    @Slot()
    def setupRestart(self) -> None:
        if not self._host.till.needs_setup or self.busy:
            return
        if not self.first and not self.entry:
            return
        self.first = ""
        self.entry = ""
        self.message = ""
        self._host.emit()

    @Slot()
    def setupToggleConfirm(self) -> None:
        if not self._host.till.needs_setup or self.busy:
            return
        self.confirmed = not self.confirmed
        self.message = ""
        self._host.emit()

    def setupKey(self, digit: str) -> None:
        if (
            self._host.till.needs_setup
            and not self.busy
            and digit in "0123456789"
            and len(digit) == 1
            and len(self.entry) < DIGITS[-1]
        ):
            self.entry += digit
            self.message = ""
            self._host.emit()

    @Slot(str)
    def setupTap(self, digit: str) -> None:
        """A digit tapped on the screen: the one that completes a passcode sends it."""
        self.setupKey(digit)
        if len(self.entry) == (len(self.first) or DIGITS[-1]):
            self.setupOk()

    @Slot()
    def setupBack(self) -> None:
        if self._host.till.needs_setup and not self.busy:
            self.entry = self.entry[:-1]
            self.message = ""
            self._host.emit()

    @Slot()
    def setupOk(self) -> None:
        if not self._host.till.needs_setup or self.busy:
            return
        if not self.confirmed:
            self.message = "Confirm that you have recorded the recovery key first."
            self._host.emit()
            return
        code, self.entry = self.entry, ""
        if not usable(code):
            self.message = "Use 4 to 8 digits."
            self._host.emit()
            return
        if not self.first:
            self.first = code
            self.message = ""
            self._host.emit()
            return
        if code != self.first:
            self.first = ""
            self.message = "They did not match. Start again."
            self._host.emit()
            return
        profile = replace(
            self._host.till.shop_profile,
            name=self.shop_name,
            cash_step=self.cash_step,
            currency_code=self.currency_code,
        )
        self.busy = True
        self.token += 1
        token = self.token
        self.message = ""
        self._host.emit()

        def done(hashed: Any, error: Exception | None) -> None:
            if token != self.token or not self._host.till.needs_setup:
                return
            self.busy = False
            if error is not None:
                self.first = ""
                self.message = f"Not saved: {error}"
                self._host.emit()
                return
            try:
                self._host.till.complete_setup(code, shop=profile, hashed=hashed)
            except (SaveFailed, ValueError) as save_error:
                self.first = ""
                self.message = f"Not saved: {save_error}"
                self._host.emit()
                return
            self._clear_locked_monotonic()
            self.confirmed = False
            self.first = ""
            self.message = ""
            self._apply_cash_step()
            self._reset_close_denominations()
            self.currency_picker_open = False
            self._set_screen("start")
            self._host.emit()

        self._host.run_off_thread(lambda: self._hash_passcode(code), done, executor=self._passcode_executor())
