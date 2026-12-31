"""What Admin > Devices shows and changes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..devices.base import PrinterReadiness
from ..domain.devices import PAPER_COLUMNS, DeviceSettings
from ..domain.money import money, quantity_text
from ..domain.scale import ScaleReading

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
