"""Shop identity, receipt settings, and test-receipt preview as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..devices import DeviceError, Patience, ReceiptPrinter
from ..devices.escpos import lay_out
from ..domain.invoices import TERM_DAYS, TERMS
from ..domain.money import CURRENCIES, QUICK_CURRENCIES, active_currency, cash_step_label, currency_spec
from ..domain.receipt import code128b_bars, sample_receipt, sample_receipt_barcode
from ..domain.shop import ShopProfile
from ..services.till import SaveFailed
from .currency import currency_picker_view, currency_summary
from .pictures import receipt_logo_preview_url
from .state import Good, ShellHost

if TYPE_CHECKING:
    from .setup_ctrl import SetupController

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class ShopController(QObject):
    """Composed QObject sub-controller behind ShopScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        seller: Callable[[], str],
        printer: Callable[[], ReceiptPrinter | None],
        get_test_print: Callable[[], object | None],
        set_test_print: Callable[[object | None], None],
        printer_gate: Callable[[], Patience],
        send_receipt: Callable[..., None],
        apply_cash_step: Callable[[], None],
        reconcile_close: Callable[[], None] = lambda: None,
        setup_ctrl: Callable[[], SetupController | None] = lambda: None,
        active_sale: Callable[[], tuple[Any, Any]] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._seller = seller
        self._printer = printer
        self._get_test_print = get_test_print
        self._set_test_print = set_test_print
        self._printer_gate = printer_gate
        self._send_receipt = send_receipt
        self._apply_cash_step = apply_cash_step
        self._reconcile_close = reconcile_close
        self._setup_ctrl = setup_ctrl
        self._active_sale = active_sale
        self.currency_picker_open = False
        self.currency_picker_page = 0

    def _has_active_sale_amounts(self) -> bool:
        if self._active_sale is None:
            return False
        sale, unsaved = self._active_sale()
        if (
            unsaved is not None
            or bool(sale.payments)
            or sale.pending is not None
            or sale.total > 0
            or sale.subtotal > 0
            or sale.paid > 0
            or (sale.discount is not None and bool(sale.discount.amount))
        ):
            return True
        return any(
            line.product.price > 0
            or line.product.pack_price > 0
            or (line.discount is not None and bool(line.discount.amount))
            for line in sale.lines
        )

    def _shop_preview_lines(self) -> tuple[str, ...]:
        when = datetime.fromtimestamp(self._host.now()).strftime("%Y-%m-%d %H:%M")
        clerk = self._seller() or next(iter(self._host.till.clerks()), "Alex")
        return sample_receipt(self._host.till.shop_profile, when=when, clerk=clerk)

    def build_view(self) -> dict[str, Any]:
        profile = self._host.till.shop_profile
        headers = profile.header_lines
        spec = currency_spec(profile.currency_code)
        persisted_locked = self._host.till.currency_precision_locked
        active_sale_locked = self._has_active_sale_amounts()
        locked = persisted_locked or active_sale_locked
        switch_blocked_reason = self._host.till.currency_switch_blocked_reason
        all_blocked = bool(switch_blocked_reason)
        if switch_blocked_reason:
            lock_note = switch_blocked_reason
            picker_lock_note = switch_blocked_reason
        elif persisted_locked:
            lock_note = "Decimal places are locked after products or monetary records exist. Start a new till database to switch between 0 and 2 decimals."
            picker_lock_note = ""
        elif active_sale_locked:
            lock_note = (
                "Decimal places are locked while an active sale has monetary amounts. Clear or finish the sale first."
            )
            picker_lock_note = lock_note
        else:
            lock_note = ""
            picker_lock_note = ""
        columns = self._host.till.devices.columns
        preview_rows = [
            row for line in self._shop_preview_lines() for row in lay_out(line, columns, encoding=spec.escpos_codepage)
        ]
        barcode = sample_receipt_barcode()
        bars, modules = code128b_bars(barcode)
        return {
            "name": profile.name,
            "headerLine1": headers[0] if len(headers) > 0 else "",
            "headerLine2": headers[1] if len(headers) > 1 else "",
            "footer": profile.receipt_footer,
            "currencyCode": spec.code,
            "currencyName": spec.name,
            "currencySymbol": spec.symbol,
            "currencySummary": currency_summary(spec.code),
            "currencyPresets": [
                {
                    "code": preset.code,
                    "label": f"{preset.code} {preset.symbol}",
                    "on": preset.code == spec.code,
                    "enabled": preset.code == spec.code
                    or (not all_blocked and not (locked and preset.decimals != spec.decimals)),
                }
                for code in QUICK_CURRENCIES
                for preset in (CURRENCIES[code],)
            ],
            "currencyPrecisionLocked": locked,
            "currencyLockNote": lock_note,
            "currencyPicker": currency_picker_view(
                spec.code,
                self.currency_picker_page,
                is_open=self.currency_picker_open,
                locked=locked,
                all_blocked=all_blocked,
                lock_note=picker_lock_note,
            ),
            "cashStep": profile.cash_step,
            "cashSteps": [{"step": s, "label": cash_step_label(s, spec)} for s in spec.cash_steps],
            "terms": [
                {"key": key, "label": label, "on": key == self._host.till.invoice_default_terms}
                for key, label, _ in TERMS
            ],
            "preview": "\n".join(preview_rows),
            "printerNote": spec.escpos_note,
            "receiptLogoSource": self._receipt_logo_preview_source(),
            "barcode": barcode,
            "barcodeBars": bars,
            "barcodeModules": modules,
            "hasPrinter": self._printer() is not None,
            "printing": self._get_test_print() is not None and self._host.screen() == "shop",
        }

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view() if self._host.screen() == "shop" and self._host.elevated() else {}

    def _save_shop_profile(self, profile: ShopProfile) -> str:
        before_step = self._host.till.shop_profile.cash_step
        before_currency = self._host.till.shop_profile.currency_code
        try:
            self._host.till.set_shop_profile(profile)
        except (SaveFailed, ValueError) as error:
            return f"Not saved: {error}"
        if self._host.till.shop_profile.cash_step != before_step:
            self._apply_cash_step()
        if self._host.till.shop_profile.currency_code != before_currency:
            self._reconcile_close()
        return ""

    @Slot()
    def openCurrencyPicker(self) -> None:
        if self._host.till.needs_setup:
            if (setup := self._setup_ctrl()) is not None:
                setup.openCurrencyPicker()
            return
        if not (self._host.elevated() and self._host.screen() == "shop"):
            return
        selected = self._host.till.shop_profile.currency_code
        codes = list(CURRENCIES)
        idx = codes.index(selected) if selected in codes else 0
        self.currency_picker_page = idx // 6
        self.currency_picker_open = True
        self._host.emit()

    @Slot()
    def closeCurrencyPicker(self) -> None:
        if self._host.till.needs_setup:
            if (setup := self._setup_ctrl()) is not None:
                setup.closeCurrencyPicker()
            return
        if not self.currency_picker_open:
            return
        self.currency_picker_open = False
        self._host.emit()

    @Slot(int)
    def turnCurrencyPicker(self, by: int) -> None:
        if self._host.till.needs_setup:
            if (setup := self._setup_ctrl()) is not None:
                setup.turnCurrencyPicker(by)
            return
        if not self.currency_picker_open:
            return
        pages = max((len(CURRENCIES) - 1) // 6 + 1, 1)
        self.currency_picker_page = max(0, min(self.currency_picker_page + by, pages - 1))
        self._host.emit()

    @Slot(str)
    def chooseCurrency(self, code: str) -> None:
        if self._host.till.needs_setup:
            if (setup := self._setup_ctrl()) is not None:
                setup.chooseCurrency(code)
            return
        try:
            spec = currency_spec(code)
        except ValueError:
            return
        if not (self._host.elevated() and self._host.screen() == "shop"):
            return
        current_spec = currency_spec(self._host.till.shop_profile.currency_code)
        if spec.decimals != current_spec.decimals and self._has_active_sale_amounts():
            self._host.emit("Not saved: Clear or finish the active sale before changing decimal places.")
            return
        step = self._host.till.shop_profile.cash_step
        if step not in spec.cash_steps:
            step = spec.cash_steps[0]
        problem = self._save_shop_profile(
            replace(self._host.till.shop_profile, currency_code=spec.code, cash_step=step)
        )
        if not problem:
            self.currency_picker_open = False
        self._host.emit(problem)

    def _edit_shop_profile_field(
        self,
        text: str,
        *,
        title: str,
        hint: str,
        update: Callable[[ShopProfile, str], ShopProfile],
        empty_error: str = "",
    ) -> None:
        if not (self._host.elevated() and self._host.screen() == "shop"):
            return

        def done(value: str) -> str:
            if empty_error and not value:
                return empty_error
            return self._save_shop_profile(update(self._host.till.shop_profile, value))

        self._host.open_naming("shop_profile", text, title=title, hint=hint, done=done)

    @Slot()
    def editShopName(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.name,
            title="Shop name",
            hint="Shown on the till screens and printed receipts.",
            update=lambda profile, text: replace(profile, name=text),
            empty_error="Type a shop name.",
        )

    @Slot(int)
    def editReceiptHeader(self, line_index: int) -> None:
        if line_index not in (0, 1):
            return
        headers = list(self._host.till.shop_profile.header_lines)
        while len(headers) < 2:
            headers.append("")

        def update(profile: ShopProfile, text: str) -> ShopProfile:
            updated = list(headers)
            updated[line_index] = text
            header = "\n".join(line for line in updated if line)
            return replace(profile, receipt_header=header)

        self._edit_shop_profile_field(
            headers[line_index],
            title="Receipt header" if line_index == 0 else "Receipt header (line 2)",
            hint="Optional address, phone number, or tax ID. Leave blank to remove.",
            update=update,
        )

    @Slot()
    def editReceiptFooter(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.receipt_footer,
            title="Receipt footer",
            hint="Optional return policy or thank-you note. Leave blank to remove.",
            update=lambda profile, text: replace(profile, receipt_footer=text),
        )

    @Slot(int)
    def setCashStep(self, step: int) -> None:
        spec = currency_spec(self._host.till.shop_profile.currency_code)
        if not (self._host.elevated() and self._host.screen() == "shop") or step not in spec.cash_steps:
            return
        problem = self._save_shop_profile(replace(self._host.till.shop_profile, cash_step=step))
        self._host.emit(problem)

    @Slot(str)
    def setDefaultInvoiceTerm(self, term: str) -> None:
        if not (self._host.elevated() and self._host.screen() == "shop") or term not in TERM_DAYS:
            return
        problem = ""
        try:
            self._host.till.set_invoice_default_terms(term)
        except (SaveFailed, ValueError) as error:
            problem = f"Not saved: {error}"
        self._host.emit(problem)

    def _receipt_logo_preview_source(self) -> str:
        branding = self._host.till.branding
        if not (branding.receipt_logo and branding.logo_png):
            return ""
        return receipt_logo_preview_url(branding.logo_png, self._host.till.devices.columns)

    def _active_receipt_logo(self) -> bytes:
        branding = self._host.till.branding
        return branding.logo_png if branding.receipt_logo and branding.logo_png else b""

    @Slot()
    def printTestReceipt(self) -> None:
        printer = self._printer()
        if not (self._host.elevated() and self._host.screen() == "shop") or printer is None:
            return
        if self._get_test_print() is not None:
            return
        lines = self._shop_preview_lines()
        request = object()
        self._set_test_print(request)

        def done(_result: Any, error: Exception | None) -> None:
            if self._get_test_print() is not request:
                return
            self._set_test_print(None)
            if error is None:
                self._host.emit(Good("Test receipt sent to printer."))
            else:
                self._host.emit(str(error) if isinstance(error, DeviceError) else "The test receipt did not print.")

        gate = self._printer_gate()
        barcode = sample_receipt_barcode()
        currency = active_currency()
        logo = self._active_receipt_logo()
        self._host.emit()
        self._host.run_off_thread(
            lambda: self._send_receipt(printer, gate, lines, barcode=barcode, currency=currency, logo=logo),
            done,
        )
