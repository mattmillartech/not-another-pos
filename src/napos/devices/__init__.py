"""Peripheral device protocols and deterministic in-memory simulators.

Everything in this package is plain Python with no Qt imports.
"""

from __future__ import annotations

from .base import DeviceError, DeviceStatus
from .drawer import CashDrawer, CashDrawerSimulator, DrawerDevice, drawer_connected, open_cash_drawer
from .printer import REPRINT_MARKER, PrintedReceipt, ReceiptPrinter, ReceiptPrinterSimulator
from .scanner import UNPLUGGED_SCANNER_HINT, BarcodeScanner, BarcodeScannerSimulator

__all__ = [
    "REPRINT_MARKER",
    "UNPLUGGED_SCANNER_HINT",
    "BarcodeScanner",
    "BarcodeScannerSimulator",
    "CashDrawer",
    "CashDrawerSimulator",
    "DeviceError",
    "DeviceStatus",
    "DrawerDevice",
    "PrintedReceipt",
    "ReceiptPrinter",
    "ReceiptPrinterSimulator",
    "drawer_connected",
    "open_cash_drawer",
]
