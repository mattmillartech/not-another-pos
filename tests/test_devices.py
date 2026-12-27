"""Plain-Python unit tests for `napos.devices` protocols, simulators, and `Till` drawer compatibility."""

from __future__ import annotations

import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from napos.data.database import connect
from napos.data.store import Store
from napos.demo import METHODS, PRODUCTS, TAX
from napos.devices import (
    REPRINT_MARKER,
    UNPLUGGED_SCANNER_HINT,
    BarcodeScanner,
    BarcodeScannerSimulator,
    CashDrawer,
    CashDrawerSimulator,
    DeviceError,
    ReceiptPrinter,
    ReceiptPrinterSimulator,
    drawer_connected,
    open_cash_drawer,
)
from napos.domain.access import Person
from napos.domain.scale import ScaleSimulator
from napos.services.access import hash_passcode
from napos.services.till import Till


def test_devices_package_does_not_import_qt() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, napos.devices; assert not any(m.startswith('PySide6') for m in sys.modules)",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_receipt_printer_simulator_connected_unplugged_and_reprint() -> None:
    printer = ReceiptPrinterSimulator()
    assert isinstance(printer, ReceiptPrinter)
    assert printer.connected and printer.status().connected

    printer.print_receipt(["Demo Stall", "Receipt #1", "Bread loaf  $6.50"])
    assert len(printer.printed) == 1
    assert not printer.printed[0].reprint
    assert "Bread loaf" in printer.printed[0].text

    printer.print_receipt(["Demo Stall", "Receipt #1"], reprint=True)
    assert len(printer.printed) == 2
    assert printer.printed[1].reprint
    assert printer.printed[1].lines[0] == REPRINT_MARKER

    printer.connected = False
    assert not printer.connected
    status = printer.status()
    assert not status.connected and "unplugged" in status.message.lower()
    with pytest.raises(DeviceError, match="unplugged") as exc_info:
        printer.print_receipt(["Demo Stall"])
    assert exc_info.value.code == "printer_unplugged"


def test_cash_drawer_simulator_and_callable_compatibility() -> None:
    drawer = CashDrawerSimulator()
    assert isinstance(drawer, CashDrawer)
    assert drawer.connected and drawer_connected(drawer)

    open_cash_drawer(drawer)
    assert drawer.pulses == 1

    drawer.set_connected(False)
    assert not drawer.connected and not drawer_connected(drawer)
    with pytest.raises(DeviceError, match="unplugged") as exc_info:
        open_cash_drawer(drawer)
    assert exc_info.value.code == "drawer_unplugged"
    assert drawer.pulses == 1

    # PR #10 plain callable compatibility
    calls: list[str] = []
    callback = lambda: calls.append("pulse")
    assert drawer_connected(callback)
    open_cash_drawer(callback)
    assert calls == ["pulse"]
    assert not drawer_connected(None)


def test_barcode_scanner_simulator_delivery_and_unplugged_state() -> None:
    scanner = BarcodeScannerSimulator()
    assert isinstance(scanner, BarcodeScanner)
    received: list[str] = []
    scanner.subscribe(received.append)

    assert scanner.scan("  0001001\r\n") == "0001001"
    assert received == ["0001001"]
    assert scanner.scans == ["0001001"]

    scanner.unsubscribe(received.append)
    scanner.scan("0001002")
    assert received == ["0001001"]

    with pytest.raises(DeviceError) as empty_exc:
        scanner.scan("   ")
    assert empty_exc.value.code == "scanner_empty"

    scanner.connected = False
    assert scanner.status().message == UNPLUGGED_SCANNER_HINT
    with pytest.raises(DeviceError, match="unplugged") as exc_info:
        scanner.scan("0001003")
    assert exc_info.value.code == "scanner_unplugged"


def test_till_accepts_cash_drawer_protocol_and_preserves_events_when_unplugged() -> None:
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(PRODUCTS, TAX)
    store.put_people([Person("Admin", admin=True, passcode=hash_passcode("4321")), Person("Alex")])

    drawer = CashDrawerSimulator(connected=True)
    till = Till(store, METHODS, saves=False, drawer=drawer)
    assert till.opens_drawer

    event, _, problem = till.record_drawer_event("req-1", "no_sale", 0, "Alex", "Check drawer", "4321", 10.0)
    assert event is not None and problem == "" and drawer.pulses == 1

    drawer.connected = False
    assert not till.opens_drawer
    event2, _, problem2 = till.record_drawer_event("req-2", "no_sale", 0, "Alex", "Make change", "4321", 20.0)
    assert event2 is not None and "unplugged" in problem2.lower() and drawer.pulses == 1
    assert store.drawer_day("").events == 2


def test_scale_simulator_coexists_with_devices_package() -> None:
    scale = ScaleSimulator(connected=True)
    scale.set_reading(500, unit="kg", stable=True)
    reading = scale.read()
    assert reading is not None and reading.weight == 500
