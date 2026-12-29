"""Plain-Python unit tests for `napos.devices` protocols, simulators, and `Till` drawer handling."""

from __future__ import annotations

import secrets
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from napos.data.database import connect
from napos.data.store import Store
from napos.demo import PRODUCTS, TAX
from napos.devices import (
    REPRINT_MARKER,
    UNPLUGGED_SCANNER_HINT,
    BarcodeScanner,
    BarcodeScannerSimulator,
    CashDrawer,
    CashDrawerSimulator,
    DeviceError,
    DeviceStatus,
    KeyboardScanner,
    Patience,
    ReceiptPrinter,
    ReceiptPrinterSimulator,
)
from napos.domain.access import Person
from napos.domain.sale import Product, Sale, scanned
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


def test_cash_drawer_simulator() -> None:
    drawer = CashDrawerSimulator()
    assert isinstance(drawer, CashDrawer)
    assert drawer.connected and drawer.status().connected

    drawer.open()
    assert drawer.pulses == 1

    drawer.set_connected(False)
    assert not drawer.connected and not drawer.status().connected
    with pytest.raises(DeviceError, match="unplugged") as exc_info:
        drawer.open()
    assert exc_info.value.code == "drawer_unplugged"
    assert drawer.pulses == 1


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
    till = Till(store, saves=False, drawer=drawer)
    assert till.has_drawer and drawer.connected

    event, _, problem = till.record_drawer_event("req-1", "no_sale", 0, "Alex", "Check drawer", "4321", 10.0)
    assert event is not None and problem == "" and drawer.pulses == 1

    drawer.connected = False
    assert till.has_drawer and not drawer.connected
    event2, _, problem2 = till.record_drawer_event("req-2", "no_sale", 0, "Alex", "Make change", "4321", 20.0)
    assert event2 is not None and "unplugged" in problem2.lower() and drawer.pulses == 1
    assert store.day_totals().events == 2


def wait_for_thread(patience: Patience) -> None:
    assert patience._running
    patience._running.join(5)


def test_a_device_that_hangs_is_given_up_on_and_nothing_piles_up_behind_it() -> None:
    patience, stuck, calls = Patience("drawer", 0.05), threading.Event(), []

    def hang() -> None:
        calls.append("first")
        stuck.wait(5)

    with pytest.raises(DeviceError, match="did not answer"):
        patience.call(hang)
    with pytest.raises(DeviceError, match="still not answering"):
        patience.call(lambda: calls.append("late"))
    stuck.set()
    wait_for_thread(patience)
    assert calls == ["first"]
    patience.call(lambda: calls.append("next"))
    assert calls == ["first", "next"]


def sold(store: Store, checkout: str, card: bool = False) -> int:
    sale = Sale()
    sale.add(PRODUCTS[0])
    if card:
        sale.pay_exact("Debit", sale.due)
    else:
        sale.pay_cash(1000)
    return store.save_sale(checkout, "Alex", sale)


def test_the_drawer_opens_once_for_a_saved_cash_sale_and_for_nothing_else() -> None:
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(PRODUCTS, TAX)
    drawer = CashDrawerSimulator()
    till = Till(store, saves=False, drawer=drawer)
    assert till.open_for_sale(1) == "" and drawer.pulses == 0  # there is no such sale
    assert till.open_for_sale(sold(store, "card", card=True)) == "" and drawer.pulses == 0
    cash = sold(store, "cash")
    assert till.open_for_sale(cash) == "" and drawer.pulses == 1
    assert till.open_for_sale(cash) == "" and drawer.pulses == 1


def test_a_drawer_that_hangs_costs_a_moment_and_keeps_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("napos.services.till.DRAWER_WAIT", 0.05)
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(PRODUCTS, TAX)
    store.put_people([Person("Admin", admin=True, passcode=hash_passcode("4321")), Person("Alex")])
    stuck = threading.Event()

    class HangingDrawer:
        @property
        def connected(self) -> bool:
            return True

        def status(self) -> DeviceStatus:
            return DeviceStatus("Cash drawer", connected=True, simulated=False)

        def open(self) -> None:
            stuck.wait(5)

    till = Till(store, saves=False, drawer=HangingDrawer())
    event, _, problem = till.record_drawer_event("a", "no_sale", 0, "Alex", "Check drawer", "4321", 1.0)
    assert event and "did not answer" in problem and store.day_totals().events == 1
    stuck.set()


def typed(scanner: KeyboardScanner, text: str, at: int, gap: int) -> int:
    for letter in text:
        scanner.key(letter, at)
        at += gap
    return at


def test_a_keyboard_scan_is_told_from_typing_by_its_speed() -> None:
    scanner, got = KeyboardScanner(), []
    scanner.subscribe(got.append)
    at = typed(scanner, "0001005\r", 1000, 10)
    assert got == ["0001005"]
    at = typed(scanner, "\n", at, 10)  # a scanner that sends both
    at = typed(scanner, "0001001\t", at, 10)  # and the next scan straight after
    assert got == ["0001005", "0001001"]
    got.clear()
    at = typed(scanner, "0001005\r", at + 500, 90)  # a quick typist
    at = typed(scanner, "12\r", at + 500, 5)
    at = typed(scanner, "7", at + 500, 0)
    at = typed(scanner, "0001005\r", at + 300, 10)  # a stray key does not join a scan
    assert got == ["0001005"]


def test_part_of_a_code_is_never_taken_for_a_whole_one() -> None:
    scanner, got = KeyboardScanner(), []
    scanner.subscribe(got.append)
    at = typed(scanner, "0109\x1d0001005\r", 1000, 10)
    at = typed(scanner, "9" * 65 + "\r", at + 500, 10)
    at = typed(scanner, "000", at + 500, 10)
    at = typed(scanner, "1005", at + 200, 10)  # broken in two, with no end
    for _ in range(9):  # a key held down
        scanner.key("5", at, repeated=True)
        at += 30
    scanner.key("\r", at)
    assert got == []


@pytest.mark.parametrize("terminator", ["\r", "\t"])
def test_jitter_split_scan_within_guard_window_is_spoilt_and_emits_nothing(terminator: str) -> None:
    scanner, got = KeyboardScanner(), []
    scanner.subscribe(got.append)

    # 10 ms key spacing with a single 55 ms mid-scan gap after character 6
    at = typed(scanner, "123456", 1000, 10)
    assert not scanner.starts_burst(at - 10 + 55)
    at = typed(scanner, "7890128", at - 10 + 55, 10)
    assert scanner.ends_burst(at)
    assert scanner.take() is None
    assert got == []

    # Same 55 ms split followed by Enter or Tab via key() emits nothing
    at = typed(scanner, "123456", at + 500, 10)
    at = typed(scanner, "7890128" + terminator, at - 10 + 55, 10)
    assert got == []

    # Split code with a 200 ms gap followed by Enter emits nothing
    at = typed(scanner, "000", at + 500, 10)
    at = typed(scanner, "1005" + terminator, at - 10 + 200, 10)
    assert got == []


def test_late_code_split_with_short_suffix_still_ends_burst_and_spoils() -> None:
    scanner, got = KeyboardScanner(), []
    scanner.subscribe(got.append)

    # 11-character rapid prefix, 55 ms gap, 2 trailing characters
    at = typed(scanner, "12345678901", 1000, 10)
    at = typed(scanner, "28", at - 10 + 55, 10)
    assert scanner.ends_burst(at)
    assert scanner.take() is None
    assert got == []

    # Same sequence ended by key("\r") emits nothing and resets cleanly
    at = typed(scanner, "12345678901", at + 500, 10)
    at = typed(scanner, "28", at - 10 + 55, 10)
    assert scanner.ends_burst(at)
    assert not scanner.key("\r", at)
    assert got == []


def test_clean_scan_succeeds_after_guard_window_and_manual_typing_does_not_end_burst() -> None:
    scanner, got = KeyboardScanner(), []
    scanner.subscribe(got.append)

    # Pause longer than SPLIT_GUARD (250 ms) allows a clean scan
    at = typed(scanner, "123", 1000, 10)
    start_after_pause = at - 10 + 260
    assert scanner.starts_burst(start_after_pause)
    at = typed(scanner, "0001005\r", start_after_pause, 10)
    assert got == ["0001005"]

    # Manual typing at 90 ms per key followed by Enter within 40 ms does not trigger ends_burst
    got.clear()
    at = typed(scanner, "1234", at + 500, 90)
    enter_at = at - 90 + 40
    assert not scanner.ends_burst(enter_at)
    assert not scanner.key("\r", enter_at)
    assert got == []


def test_a_scan_finds_the_barcode_first_then_the_short_code() -> None:
    def item(key: str, barcode: str = "", code: str = "") -> Product:
        return Product(key, key, 100, "Food", barcode=barcode, code=code)

    upc, clash = item("upc", "0123456789012", "101"), item("clash", "101")
    assert scanned([upc, clash], "101") is clash
    assert scanned([upc], "101") is upc
    assert scanned([upc], "123456789012") is upc  # the same code without its leading zero
    assert scanned([upc], "23456789012") is None
    assert scanned([upc, item("twin", "00123456789012")], "123456789012") is None  # it could be either
    assert scanned([upc, item("none")], "") is None and scanned([upc], "upc") is None


def test_scale_simulator_coexists_with_devices_package() -> None:
    scale = ScaleSimulator(connected=True)
    scale.set_reading(500, unit="kg", stable=True)
    reading = scale.read()
    assert reading is not None and reading.weight == 500


@pytest.mark.parametrize("kind", ["simulator", "keyboard"])
def test_scanner_listener_subscribe_unsubscribe_and_removal_during_notify(kind: str) -> None:
    scanner: BarcodeScannerSimulator | KeyboardScanner
    at = 1000
    scanner = BarcodeScannerSimulator() if kind == "simulator" else KeyboardScanner()
    assert isinstance(scanner, BarcodeScanner)

    def deliver(code: str) -> None:
        nonlocal at
        if isinstance(scanner, BarcodeScannerSimulator):
            scanner.scan(code)
        else:
            at = typed(scanner, f"{code}\r", at + 500, 10)

    first_seen: list[str] = []
    second_seen: list[str] = []

    def one_shot(code: str) -> None:
        first_seen.append(code)
        scanner.unsubscribe(one_shot)

    # Duplicate subscribe delivers only once per scan
    scanner.subscribe(one_shot)
    scanner.subscribe(one_shot)
    scanner.subscribe(second_seen.append)
    scanner.subscribe(second_seen.append)

    # Listener removal during notification still notifies remaining listeners
    deliver("0001001")
    assert first_seen == ["0001001"]
    assert second_seen == ["0001001"]

    # Removed listener does not receive subsequent scans
    deliver("0001002")
    assert first_seen == ["0001001"]
    assert second_seen == ["0001001", "0001002"]

    # Unsubscribe is idempotent for already-removed and never-subscribed listeners
    scanner.unsubscribe(one_shot)
    scanner.unsubscribe(lambda _code: None)
    scanner.unsubscribe(second_seen.append)
    scanner.unsubscribe(second_seen.append)
    deliver("0001003")
    assert second_seen == ["0001001", "0001002"]
