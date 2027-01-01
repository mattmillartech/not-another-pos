"""What Admin > Devices shows and changes."""

from __future__ import annotations

import inspect
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import datetime
from time import monotonic
from typing import Any

from ..data.store import SavedReceipt, SavedRefundReceipt
from ..devices import DeviceError, Patience, ReceiptPrinter
from ..devices.base import PrinterReadiness
from ..devices.drawer import PrinterDrawer
from ..devices.hardware import Devices, Hardware
from ..devices.printer import EscposPrinter
from ..devices.serial_scale import SerialScale
from ..domain.devices import PAPER_COLUMNS, DeviceSettings
from ..domain.invoices import WAYS
from ..domain.money import CASH_STEPS, CurrencySpec, money, quantity_text
from ..domain.receipt import (
    code128b_bars,
    format_gift_receipt,
    format_gift_receipt_lines,
    format_receipt,
    format_receipt_line,
    format_receipt_lines,
    format_refund_receipt,
    receipt_barcode,
)
from ..domain.refunds import CARDS, GIFT_CARD, INVOICE
from ..domain.scale import ScaleReading
from ..domain.shop import ShopProfile
from ..domain.stored_value import mask_code
from .state import Good, ShellHost
from .workers import DaemonPool

TEST_SLIP = ("Not Another POS", "Test slip", "Price line  $12.50", "Accents: é è ç à")

_FAULT_TEXT: dict[str, str] = {
    "paper_out": "The printer is out of paper.",
    "cover_open": "The printer cover is open.",
    "offline": "The printer is offline.",
    "busy": "The printer is busy.",
    "missing": "The printer was not found. It may be unplugged.",
    "permission_denied": "Permission denied for the printer.",
}


def test_slip() -> tuple[str, ...]:
    """Return a test slip formatted with the active currency."""
    return ("Not Another POS", "Test slip", f"Price line  {money(1250)}", "Accents: é è ç à")


def after[T](current: T, choices: Sequence[T]) -> T:
    """The choice that follows `current`, going round."""
    at = choices.index(current) if current in choices else -1
    return choices[(at + 1) % len(choices)]


def printer_readiness_line(
    readiness: PrinterReadiness | None, *, has_printer: bool, has_drawer: bool = True, probing: bool = False
) -> tuple[str, str]:
    """Return (text, tone) for Admin > Devices printer readiness, where tone is 'good', 'bad', or 'muted'."""
    if not has_printer:
        return "No printer chosen.", "muted"
    if probing:
        return "Checking printer...", "muted"
    if readiness is None:
        return "Printer status not checked yet.", "muted"
    if readiness.state == "ready":
        if has_drawer and readiness.drawer_open is True:
            return "Printer ready (drawer open).", "good"
        if has_drawer and readiness.drawer_open is False:
            return "Printer ready (drawer closed).", "good"
        return "Printer ready.", "good"
    if readiness.state == "unknown":
        if readiness.message:
            return readiness.message, "bad"
        return "Printer status unavailable.", "muted"
    return readiness.message or _FAULT_TEXT.get(readiness.state, "Check the printer."), "bad"


def devices_view(
    settings: DeviceSettings,
    unit: str,
    *,
    printing: bool = False,
    scanning: bool = False,
    scanned: bool = False,
    probing: bool = False,
    readiness: PrinterReadiness | None = None,
) -> dict[str, Any]:
    has_printer = bool(settings.printer)
    has_drawer = settings.drawer and has_printer
    status_text, status_tone = printer_readiness_line(
        readiness, has_printer=has_printer, has_drawer=has_drawer, probing=probing
    )
    return {
        "printer": settings.printer or "No printer",
        "hasPrinter": has_printer,
        "printerStatus": status_text,
        "printerStatusState": readiness.state if (has_printer and readiness is not None) else "",
        "printerStatusGood": status_tone == "good",
        "printerStatusBad": status_tone == "bad",
        "probing": probing,
        "paper": "80 mm" if settings.columns == PAPER_COLUMNS[0] else "58 mm",
        "drawer": has_drawer,
        "port": settings.scale_port or "No scale",
        "speed": str(settings.scale_baud),
        "unit": unit,
        "printing": printing,
        "scanning": scanning,
        "scanned": scanned,
    }


def scan_summary(printers: int, ports: int) -> str:
    printer_word = "printer" if printers == 1 else "printers"
    port_word = "scale port" if ports == 1 else "scale ports"
    return f"Found {printers} {printer_word} and {ports} {port_word}."


def scale_line(reading: ScaleReading) -> str:
    if reading.overloaded:
        return "Too heavy for the scale."
    steady = "steady" if reading.stable else "moving"
    return f"Scale reads {quantity_text(reading.weight)} {reading.unit}, {steady}."


def printer_accepts_barcode(printer: ReceiptPrinter) -> bool:
    try:
        params = inspect.signature(printer.print_receipt).parameters
    except (TypeError, ValueError):
        return False
    return "barcode" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def printer_accepts_logo(printer: ReceiptPrinter) -> bool:
    if not getattr(printer, "supports_raster_logo", True):
        return False
    try:
        params = inspect.signature(printer.print_receipt).parameters
    except (TypeError, ValueError):
        return False
    return "logo" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def send_receipt(
    printer: ReceiptPrinter,
    gate: Patience,
    lines: tuple[str, ...],
    *,
    reprint: bool = False,
    barcode: str = "",
    currency: CurrencySpec | str | None = None,
    logo: bytes = b"",
    wait: float = 5.0,
) -> None:
    if not isinstance(printer, EscposPrinter):
        kwargs: dict[str, Any] = {"reprint": reprint}
        if barcode and printer_accepts_barcode(printer):
            kwargs["barcode"] = barcode
        if logo and printer_accepts_logo(printer):
            kwargs["logo"] = logo
        gate.call(lambda: printer.print_receipt(lines, **kwargs))
        return
    deadline = monotonic() + wait
    try:
        gate.call(
            lambda: printer.print_receipt(
                lines, reprint=reprint, barcode=barcode, logo=logo, deadline=deadline, currency=currency
            ),
            deadline=deadline,
        )
    except DeviceError as error:
        if error.code == "timeout":
            raise DeviceError(
                "The printer did not answer. Check the printer and its queue before retrying.",
                code="printer_status_unknown",
            ) from error
        raise


def run_test_print(
    host: ShellHost,
    *,
    screen: str,
    printer: ReceiptPrinter | None,
    get_test_print: Callable[[], object | None],
    set_test_print: Callable[[object | None], None],
    printer_gate: Callable[[], Patience],
    send_receipt: Callable[..., None],
    lines_factory: Callable[[], tuple[str, ...]],
    ok_message: str,
    fail_message: str,
    barcode: str = "",
    logo: bytes = b"",
    currency: CurrencySpec | str | None = None,
    on_start: Callable[[], None] | None = None,
    drawer: PrinterDrawer | None = None,
    refresh_readiness: bool = False,
    wait: float = 5.0,
) -> None:
    """Run an off-thread test print with screen/elevation guards and stale-token cancellation."""
    if not (host.elevated() and host.screen() == screen) or printer is None or get_test_print() is not None:
        return
    lines = lines_factory()
    if on_start is not None:
        on_start()
    request = object()
    set_test_print(request)
    gate = printer_gate()

    def work() -> None:
        kwargs: dict[str, Any] = {}
        if barcode or logo:
            kwargs["barcode"] = barcode
            kwargs["logo"] = logo
        if currency is not None:
            kwargs["currency"] = currency
        send_receipt(printer, gate, lines, **kwargs)
        if refresh_readiness and isinstance(printer, EscposPrinter):
            deadline = monotonic() + wait

            def run_probe() -> None:
                readiness = printer.refresh_status(deadline=deadline)
                if drawer is not None:
                    drawer.update_readiness(readiness)

            # Print was already accepted; leave readiness unconfirmed if post-print probe fails.
            with suppress(DeviceError):
                gate.call(run_probe, deadline=deadline)

    def done(_result: Any, error: Exception | None) -> None:
        if get_test_print() is not request:
            return
        set_test_print(None)
        if (
            refresh_readiness
            and drawer is not None
            and isinstance(printer, EscposPrinter)
            and printer.readiness is not None
        ):
            drawer.update_readiness(printer.readiness)
        if error is None:
            host.emit(Good(ok_message))
        else:
            host.emit(str(error) if isinstance(error, DeviceError) else fail_message)

    host.emit()
    host.run_off_thread(work, done)


def build_gift_receipt(
    shop: ShopProfile,
    *,
    number: int,
    clerk: str,
    now_ts: float,
    lines: Sequence[str],
    trial: bool,
) -> tuple[str, ...]:
    """Build a price-hidden gift receipt for the current sale."""
    when = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M")
    prefix = ("TRIAL: not a real sale",) if trial else ()
    return format_gift_receipt(shop, number=number, clerk=clerk, when=when, lines=lines, prefix=prefix)


def build_saved_receipt(
    shop: ShopProfile,
    saved: SavedReceipt,
    *,
    method_name: Callable[[str], str],
    trial: bool,
) -> tuple[str, ...]:
    """Reprint persisted transaction values with the current shop header and method names."""
    when = datetime.fromisoformat(saved.at).astimezone().strftime("%Y-%m-%d %H:%M")
    payments = []
    for payment in saved.payments:
        name = method_name(payment.method)
        if payment.method == INVOICE:
            name = f"Invoice to {payment.customer}, not paid yet"
        payments.append((name, payment.received or payment.applied, payment.note))
    exempt_lines = (
        ()
        if saved.tax_exempt
        else tuple((line.name, line.tax_exempt_reason, line.tax_exempt_ref) for line in saved.lines if line.tax_exempt)
    )
    tx_currency = saved.currency_code or shop.currency_code
    return format_receipt(
        shop,
        number=saved.number,
        clerk=saved.clerk,
        when=when,
        lines=format_receipt_lines(saved.lines, currency=tx_currency),
        total=saved.total,
        payments=payments,
        discounts=saved.discount,
        tax_total=saved.tax_total,
        tax_exempt=saved.tax_exempt,
        tax_exempt_reason=saved.tax_exempt_reason,
        tax_exempt_ref=saved.tax_exempt_ref,
        exempt_lines=exempt_lines,
        rounding=saved.rounding,
        change=saved.change,
        sale_note=saved.note,
        prefix=(
            *(("TRIAL: not a real sale",) if trial else ()),
            *(("Way of paying corrected after the sale",) if saved.corrected else ()),
        ),
        customer=saved.customer_name,
        currency=tx_currency,
    )


def build_saved_refund_receipt(
    shop: ShopProfile,
    saved: SavedRefundReceipt,
    *,
    method_name: Callable[[str], str],
    gift_card_balance: Callable[[str, int], int],
    trial: bool,
) -> tuple[str, ...]:
    """Format a persisted refund receipt with the current shop header and method names."""
    tx_currency = saved.currency_code or shop.currency_code
    when = datetime.fromisoformat(saved.at).astimezone().strftime("%Y-%m-%d %H:%M")
    tenders: list[tuple[str, int, str]] = []
    # What the coins added or took off: the cash handed over, less what was owed in cash.
    owed = saved.total - sum(back.amount for back in saved.handover.other) - saved.handover.forfeited
    rounding = saved.handover.cash - (owed - saved.voucher_amount)
    if 0 < abs(rounding) < max(CASH_STEPS):
        tenders.append(("Cash rounding", rounding, ""))
    if saved.handover.cash:
        tenders.append(("Cash", saved.handover.cash, ""))
    for back in saved.handover.other:
        note = ""
        if back.method == INVOICE:
            label = "Take off the invoice"
        elif back.method == GIFT_CARD:
            label = "Store credit" if back.originally == 0 else "Back on gift card"
            if back.gift_card_code:
                bal = gift_card_balance(back.gift_card_code, saved.refund_id)
                note = f"Card {mask_code(back.gift_card_code)}  \u00b7  Balance {money(bal, tx_currency)}"
        elif back.method in CARDS:
            label = f"Back on {back.method}"
        elif back.method in WAYS:
            label = "Back another way" if back.method == WAYS[-1] else f"Back by {back.method.lower()}"
        else:
            label = f"Back on {method_name(back.method)}"
        tenders.append((label, back.amount, note))
    if saved.handover.vouchers:
        name = method_name(saved.voucher_method) if saved.voucher_method else "voucher"
        face = saved.handover.vouchers * saved.voucher_denomination
        note = f"Face value {money(face, tx_currency)}" if face > saved.voucher_amount else ""
        tenders.append((f"{saved.handover.vouchers} \u00d7 {name}", saved.voucher_amount, note))
    return format_refund_receipt(
        shop,
        refund_id=saved.refund_id,
        sale_number=saved.sale_number,
        clerk=saved.clerk,
        when=when,
        lines=[format_receipt_line(line, currency=tx_currency) for line in saved.lines],
        total=saved.total,
        tenders=tenders,
        tax_total=saved.tax_total,
        forfeited=saved.handover.forfeited,
        reason=saved.reason,
        prefix=("TRIAL: not a real sale",) if trial else (),
        currency=tx_currency,
    )


def build_saved_gift_receipt(shop: ShopProfile, saved: SavedReceipt, *, trial: bool) -> tuple[str, ...]:
    """Build a price-hidden gift receipt for a persisted sale with the current shop header."""
    when = datetime.fromisoformat(saved.at).astimezone().strftime("%Y-%m-%d %H:%M")
    prefix = ("TRIAL: not a real sale",) if trial else ()
    return format_gift_receipt(
        shop,
        number=saved.number,
        clerk=saved.clerk,
        when=when,
        lines=format_gift_receipt_lines(saved.lines),
        prefix=prefix,
    )


def build_receipt_preview(
    screen: str,
    number: int,
    lines: tuple[str, ...],
    gift_lines: tuple[str, ...] = (),
) -> dict[str, Any]:
    barcode = receipt_barcode(number)
    bars, modules = code128b_bars(barcode)
    return {
        "screen": screen,
        "number": number,
        "title": f"Receipt #{number}",
        "mode": "standard",
        "standardText": "\n".join(lines),
        "giftText": "\n".join(gift_lines),
        "barcode": barcode,
        "barcodeBars": bars,
        "barcodeModules": modules,
    }


def receipt_preview_view(
    preview: dict[str, Any],
    past_reprint: dict[str, Any],
    *,
    receipt_logo_source: str = "",
) -> dict[str, Any]:
    mode = str(preview.get("mode", "standard"))
    text_key = "giftText" if mode == "gift" else "standardText"
    return {
        "open": True,
        "number": int(preview["number"]),
        "title": str(preview["title"]),
        "mode": mode,
        "text": str(preview.get(text_key, preview.get("text", ""))),
        "receiptLogoSource": receipt_logo_source,
        "barcode": str(preview.get("barcode", "")),
        "barcodeBars": preview.get("barcodeBars", []),
        "barcodeModules": int(preview.get("barcodeModules", 0)),
        **past_reprint,
    }


class ScaleLifecycle:
    """Serialize background scale open/close swaps and guard against stale completions."""

    def __init__(self) -> None:
        self.executor = DaemonPool(max_workers=1, thread_name_prefix="scale")
        self._lock = threading.Lock()
        self._generation = 0
        self._opened: SerialScale | None = None
        self._closed = False

    def set_opened(self, scale: SerialScale | None) -> None:
        with self._lock:
            self._opened = scale

    def mark_closed(self) -> None:
        with self._lock:
            self._closed = True
            self._generation += 1

    def close_all(self, devices: Devices | None) -> None:
        with self._lock:
            self._generation += 1
            opened_scale = self._opened
            self._opened = None
        if opened_scale is not None:
            opened_scale.close()
        if devices is not None and devices.scale is not None and devices.scale is not opened_scale:
            devices.close()

    def reopen(
        self,
        hardware: Hardware,
        settings: DeviceSettings,
        *,
        run_off_thread: Callable[..., Any],
        on_done: Callable[[SerialScale | None, Exception | None], None],
    ) -> None:
        with self._lock:
            self._generation += 1
            generation = self._generation

        def swap() -> SerialScale | None:
            with self._lock:
                previous = self._opened
                self._opened = None
            if previous is not None:
                previous.close()
            with self._lock:
                if self._closed or self._generation != generation:
                    return None
            opened = hardware.open_scale(settings)
            if opened is None:
                return None
            with self._lock:
                if self._closed or self._generation != generation:
                    keep = False
                else:
                    self._opened = opened
                    keep = True
            if not keep:
                opened.close()
                return None
            return opened

        def done(opened: Any, error: Exception | None) -> None:
            with self._lock:
                stale = self._closed or self._generation != generation
            if stale:
                return
            on_done(opened, error)

        run_off_thread(swap, done, executor=self.executor)
