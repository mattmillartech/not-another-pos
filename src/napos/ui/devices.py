"""What Admin > Devices shows and changes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..domain.devices import PAPER_COLUMNS, DeviceSettings
from ..domain.money import money, quantity_text
from ..domain.scale import ScaleReading

TEST_SLIP = ("Not Another POS", "Test slip", "Price line  $12.50", "Accents: é è ç à")


def test_slip() -> tuple[str, ...]:
    """Return a test slip formatted with the active currency."""
    return ("Not Another POS", "Test slip", f"Price line  {money(1250)}", "Accents: é è ç à")


def after[T](current: T, choices: Sequence[T]) -> T:
    """The choice that follows `current`, going round."""
    at = choices.index(current) if current in choices else -1
    return choices[(at + 1) % len(choices)]


def devices_view(
    settings: DeviceSettings,
    unit: str,
    *,
    printing: bool = False,
    scanning: bool = False,
    scanned: bool = False,
) -> dict[str, Any]:
    return {
        "printer": settings.printer or "No printer",
        "hasPrinter": bool(settings.printer),
        "paper": "80 mm" if settings.columns == PAPER_COLUMNS[0] else "58 mm",
        "drawer": settings.drawer and bool(settings.printer),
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
