"""Shop identity, receipt settings, and test-receipt preview as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..devices import Patience, ReceiptPrinter, escpos
from ..domain.branding import resolve_theme
from ..domain.invoices import TERM_DAYS, TERMS
from ..domain.money import CURRENCIES, QUICK_CURRENCIES, active_currency, cash_step_label, currency_spec
from ..domain.receipt import code128b_bars, sample_receipt, sample_receipt_barcode
from ..domain.shop import (
    IDENTITY_TOKENS,
    MAX_IDENTITY_FIELD_LEN,
    MAX_RECEIPT_LINE_LEN,
    MAX_SHOP_NAME_LEN,
    ShopProfile,
)
from ..services.till import SaveFailed
from .currency import currency_picker_view, currency_summary
from .devices import run_test_print
from .pictures import logo_picture_url, receipt_logo_preview_url
from .state import ShellHost

if TYPE_CHECKING:
    from .setup_ctrl import SetupController

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1

_NAME_MAX_LEN = MAX_SHOP_NAME_LEN
_IDENTITY_MAX_LEN = MAX_IDENTITY_FIELD_LEN
_RECEIPT_LINE_MAX_LEN = MAX_RECEIPT_LINE_LEN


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
        self._section = "receipts"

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

    def _branding_summary(self) -> str:
        branding = self._host.till.branding
        theme_name = resolve_theme(branding.theme).name
        if not branding.has_logo:
            return f"{theme_name} · No logo"
        places = [
            label for label, on in (("clerk header", branding.header_logo), ("receipt", branding.receipt_logo)) if on
        ]
        return f"{theme_name} · Logo on {' & '.join(places)}" if places else f"{theme_name} · Logo saved"

    def _identity_picker_tokens(self) -> tuple[dict[str, Any], ...]:
        profile = self._host.till.shop_profile.normalized()
        return tuple(
            {
                "key": entry.key,
                "token": entry.token,
                "label": entry.label,
                "value": profile.identity_value(entry.key),
                "available": bool(profile.identity_value(entry.key)),
            }
            for entry in IDENTITY_TOKENS
        )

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
        barcode = sample_receipt_barcode()
        bars, modules = code128b_bars(barcode)
        rendered_preview = escpos.render_receipt_lines(self._shop_preview_lines(), columns, currency=spec)
        branding = self._host.till.branding
        clerk = self._seller() or next(iter(self._host.till.clerks()), "Alex")
        return {
            "section": self._section,
            "name": profile.name,
            "shortName": profile.short_name,
            "phone": profile.phone,
            "website": profile.website,
            "address": profile.address,
            "social": profile.social,
            "clerkHeaderName": profile.clerk_header_name or "Not Another POS",
            "clerkName": clerk,
            "headerLogoSource": (
                logo_picture_url(branding.logo_png) if (branding.header_logo and branding.has_logo) else ""
            ),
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
            "brandingSummary": self._branding_summary(),
            "cashStep": profile.cash_step,
            "cashSteps": [{"step": s, "label": cash_step_label(s, spec)} for s in spec.cash_steps],
            "paperColumns": columns,
            "terms": [
                {"key": key, "label": label, "on": key == self._host.till.invoice_default_terms}
                for key, label, _ in TERMS
            ],
            "preview": "\n".join(rendered_preview),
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
        return self.build_view() if self._host.screen() in ("shop", "settings") and self._host.elevated() else {}

    @Slot(str)
    def setSection(self, section: str) -> None:
        if not (self._host.elevated() and self._host.screen() == "shop"):
            return
        if section not in ("receipts", "identity"):
            return
        if self._section != section:
            self._section = section
            self._host.emit()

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
        max_length: int = _IDENTITY_MAX_LEN,
        tokens: tuple[dict[str, Any], ...] = (),
        purpose: str = "shop_profile",
    ) -> None:
        if not (self._host.elevated() and self._host.screen() == "shop"):
            return

        def done(value: str) -> str:
            if empty_error and not value:
                return empty_error
            return self._save_shop_profile(update(self._host.till.shop_profile, value))

        self._host.open_naming(
            purpose,
            text,
            title=title,
            hint=hint,
            done=done,
            max_length=max_length,
            tokens=tokens,
        )

    @Slot()
    def editShopName(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.name,
            title="Shop name",
            hint="Full name shown on receipts, sign-in, customer display, and clerk header fallback.",
            update=lambda profile, text: replace(profile, name=text),
            empty_error="Type a shop name.",
            max_length=_NAME_MAX_LEN,
        )

    @Slot()
    def editShortName(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.short_name,
            title="Short name",
            hint="Optional compact name for the clerk header (falls back to Full name). Leave blank to clear.",
            update=lambda profile, text: replace(profile, short_name=text),
            max_length=_NAME_MAX_LEN,
        )

    @Slot()
    def editPhone(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.phone,
            title="Shop phone",
            hint="Optional phone number reusable in receipts via {phone}. Leave blank to clear.",
            update=lambda profile, text: replace(profile, phone=text),
            max_length=_IDENTITY_MAX_LEN,
        )

    @Slot()
    def editWebsite(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.website,
            title="Shop website",
            hint="Optional website URL reusable in receipts via {website}. Leave blank to clear.",
            update=lambda profile, text: replace(profile, website=text),
            max_length=_IDENTITY_MAX_LEN,
            purpose="shop_profile_lower",
        )

    @Slot()
    def editAddress(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.address,
            title="Shop address",
            hint="Optional street or mailing address reusable in receipts via {address}. Leave blank to clear.",
            update=lambda profile, text: replace(profile, address=text),
            max_length=_IDENTITY_MAX_LEN,
        )

    @Slot()
    def editSocial(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.social,
            title="Shop social",
            hint="Optional social handle or URL reusable in receipts via {social}. Leave blank to clear.",
            update=lambda profile, text: replace(profile, social=text),
            max_length=_IDENTITY_MAX_LEN,
            purpose="shop_profile_lower",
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
            hint="Type literal text or tap a shop field below to insert it. Unset fields are omitted cleanly.",
            update=update,
            max_length=_RECEIPT_LINE_MAX_LEN,
            tokens=self._identity_picker_tokens(),
        )

    @Slot()
    def editReceiptFooter(self) -> None:
        self._edit_shop_profile_field(
            self._host.till.shop_profile.receipt_footer,
            title="Receipt footer",
            hint="Optional return policy, thank-you note, or inserted shop fields. Leave blank to remove.",
            update=lambda profile, text: replace(profile, receipt_footer=text),
            max_length=_RECEIPT_LINE_MAX_LEN,
            tokens=self._identity_picker_tokens(),
        )

    @Slot(int)
    def setCashStep(self, step: int) -> None:
        spec = currency_spec(self._host.till.shop_profile.currency_code)
        if not (self._host.elevated() and self._host.screen() in ("settings", "shop")) or step not in spec.cash_steps:
            return
        problem = self._save_shop_profile(replace(self._host.till.shop_profile, cash_step=step))
        self._host.emit(problem)

    @Slot(str)
    def setDefaultInvoiceTerm(self, term: str) -> None:
        if not (self._host.elevated() and self._host.screen() in ("settings", "shop")) or term not in TERM_DAYS:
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
        run_test_print(
            self._host,
            screen="shop",
            printer=self._printer(),
            get_test_print=self._get_test_print,
            set_test_print=self._set_test_print,
            printer_gate=self._printer_gate,
            send_receipt=self._send_receipt,
            lines_factory=self._shop_preview_lines,
            ok_message="Test receipt sent to printer.",
            fail_message="The test receipt did not print.",
            barcode=sample_receipt_barcode(),
            logo=self._active_receipt_logo(),
            currency=active_currency(),
        )
