"""Peripheral device protocols and deterministic in-memory simulators.

Everything in this package is plain Python with no Qt imports.
"""

from __future__ import annotations

from .base import DeviceError, DeviceStatus, Patience, PrinterReadiness, ReadinessState
from .drawer import CashDrawer, CashDrawerSimulator
from .printer import REPRINT_MARKER, PrintedReceipt, ReceiptPrinter, ReceiptPrinterSimulator
from .scanner import UNPLUGGED_SCANNER_HINT, BarcodeScanner, BarcodeScannerSimulator, KeyboardScanner

__all__ = [
    "REPRINT_MARKER",
    "UNPLUGGED_SCANNER_HINT",
    "BarcodeScanner",
    "BarcodeScannerSimulator",
    "CashDrawer",
    "CashDrawerSimulator",
    "DeviceError",
    "DeviceStatus",
    "KeyboardScanner",
    "Patience",
    "PrintedReceipt",
    "PrinterReadiness",
    "ReadinessState",
    "ReceiptPrinter",
    "ReceiptPrinterSimulator",
]
