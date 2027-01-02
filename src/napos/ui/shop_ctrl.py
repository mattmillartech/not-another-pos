"""Shop identity, receipt settings, and test-receipt preview as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..devices import Patience, ReceiptPrinter
from ..domain.branding import resolve_theme
from ..domain.invoices import TERM_DAYS, TERMS
from ..domain.money import CASH_STEPS
from ..domain.receipt import code128b_bars, sample_receipt, sample_receipt_barcode
from ..domain.shop import ShopProfile
from ..services.till import SaveFailed
from .devices import run_test_print
from .pictures import receipt_logo_preview_url
from .state import ShellHost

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

    def build_view(self) -> dict[str, Any]:
        profile = self._host.till.shop_profile
        headers = profile.header_lines
        barcode = sample_receipt_barcode()
        bars, modules = code128b_bars(barcode)
        return {
            "name": profile.name,
            "headerLine1": headers[0] if len(headers) > 0 else "",
            "headerLine2": headers[1] if len(headers) > 1 else "",
            "footer": profile.receipt_footer,
            "brandingSummary": self._branding_summary(),
            "cashStep": profile.cash_step,
            "terms": [
                {"key": key, "label": label, "on": key == self._host.till.invoice_default_terms}
                for key, label, _ in TERMS
            ],
            "preview": "\n".join(self._shop_preview_lines()),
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

    def _save_shop_profile(self, profile: ShopProfile) -> str:
        before_step = self._host.till.shop_profile.cash_step
        try:
            self._host.till.set_shop_profile(profile)
        except (SaveFailed, ValueError) as error:
            return f"Not saved: {error}"
        if self._host.till.shop_profile.cash_step != before_step:
            self._apply_cash_step()
        return ""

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
        if not (self._host.elevated() and self._host.screen() in ("settings", "shop")) or step not in CASH_STEPS:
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
        )
