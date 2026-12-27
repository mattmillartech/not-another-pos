"""QML screen and controller tests for simulated printer, cash drawer, and barcode scanner."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from napos.__main__ import till_for
from napos.devices import (
    REPRINT_MARKER,
    UNPLUGGED_SCANNER_HINT,
    BarcodeScannerSimulator,
    CashDrawerSimulator,
    ReceiptPrinterSimulator,
)
from napos.ui.controller import Controller
from napos.ui.window import make_view

MESSAGES: list[str] = []


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


def _mount(controller: Controller):
    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    return view


def _unmount(view) -> None:
    view.close()
    errors = [m for m in MESSAGES if ".qml" in m]
    assert not errors, errors


def test_cash_sale_prints_receipt_and_pulses_drawer_once_after_commit(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator(connected=True)
    scanner = BarcodeScannerSimulator(connected=True)
    controller = Controller(printer=printer, drawer=drawer, scanner=scanner)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()

        assert controller.view["screen"] == "saved"
        assert controller.till.sale_count() == 1
        assert len(printer.printed) == 1
        assert not printer.printed[0].reprint
        assert "Receipt #1" in printer.printed[0].text
        assert "Bread loaf" in printer.printed[0].text
        assert drawer.pulses == 1
        saved = controller.view["saved"]
        assert saved["printerAlert"] == ""
        assert saved["drawerAlert"] == ""
    finally:
        _unmount(view)


def test_non_cash_sale_prints_receipt_without_pulsing_drawer(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator(connected=True)
    controller = Controller(printer=printer, drawer=drawer)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.payMode("card")
        controller.stageCard("Debit")
        controller.startCard()
        controller.cardResult("approved")

        assert controller.view["screen"] == "saved"
        assert len(printer.printed) == 1
        assert drawer.pulses == 0
        assert controller.view["saved"]["drawerAlert"] == ""
    finally:
        _unmount(view)


def test_unplugged_printer_and_drawer_commit_sale_show_alerts_and_reprint_without_drawer_pulse(
    app: QGuiApplication,
) -> None:
    printer = ReceiptPrinterSimulator(connected=False)
    drawer = CashDrawerSimulator(connected=False)
    controller = Controller(printer=printer, drawer=drawer)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()

        assert controller.view["screen"] == "saved"
        assert controller.till.sale_count() == 1
        assert len(printer.printed) == 0
        assert drawer.pulses == 0
        saved = controller.view["saved"]
        assert saved["receipt"] == "1"
        assert "Receipt printer is unplugged" in saved["printerAlert"]
        assert "Sale is saved" in saved["printerAlert"]
        assert "Cash drawer is unplugged" in saved["drawerAlert"]

        # Reprinting while still unplugged keeps the alert and never pulses the drawer.
        controller.reprintReceipt()
        assert len(printer.printed) == 0
        assert drawer.pulses == 0
        assert controller.till.sale_count() == 1

        # Reconnect printer and drawer, then reprint: prints a marked copy, never pulses drawer, never duplicates sale.
        printer.connected = True
        drawer.connected = True
        controller.reprintReceipt()
        assert len(printer.printed) == 1
        assert printer.printed[0].reprint
        assert printer.printed[0].lines[0] == REPRINT_MARKER
        assert "Receipt #1" in printer.printed[0].text
        assert drawer.pulses == 0
        assert controller.till.sale_count() == 1
        assert controller.view["saved"]["printerAlert"] == ""
        assert controller.view["saved"]["reprintStatus"] == "Receipt reprinted."
    finally:
        _unmount(view)


def test_sell_screen_scanner_unplugged_hint_and_focus_isolation(app: QGuiApplication) -> None:
    scanner = BarcodeScannerSimulator(connected=False)
    controller = Controller(scanner=scanner)
    view = _mount(controller)
    try:
        controller.start("Alex")
        assert controller.view["screen"] == "sell"
        assert not controller.view["scanner"]["connected"]
        assert controller.view["scanner"]["status"] == UNPLUGGED_SCANNER_HINT

        # Tapping product tiles still works when scanner is unplugged.
        controller.tap("bread")
        assert controller.view["count"] == 1

        # Reconnect scanner and refresh: invented test barcode adds item.
        scanner.connected = True
        controller.refresh_devices()
        assert controller.view["scanner"]["connected"]
        assert controller.view["scanActive"]
        scanner.scan("0001005")  # invented test barcode for Coffee
        assert controller.view["count"] == 2

        # Unknown barcode shows plain-English message without leaking raw input.
        scanner.scan("9999999")
        assert "Unknown barcode" in controller.view["message"]
        assert "9999999" not in controller.view["message"]

        # Focus isolation: while a panel/modal is open, scanActive is False and scans are ignored.
        controller.openDiscount()
        assert not controller.view["scanActive"]
        scanner.scan("0001001")
        assert controller.view["count"] == 2
        controller.closeDiscount()
        assert controller.view["scanActive"]
    finally:
        _unmount(view)


def test_trial_wiring_accepts_cash_drawer_simulator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("napos.__main__.in_terminal", lambda _stream: True)
    drawer = CashDrawerSimulator(connected=True)
    till = till_for(["--trial", str(tmp_path)], drawer=drawer)
    assert till is not None
    try:
        assert till.drawer is drawer
        assert till.opens_drawer
    finally:
        till.store.db.close()
