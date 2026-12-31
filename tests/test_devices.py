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


def test_escpos_dle_eot_constants_and_parsers() -> None:
    from napos.devices import PrinterReadiness, escpos

    assert escpos.STATUS_PRINTER == b"\x10\x04\x01"
    assert escpos.STATUS_OFFLINE == b"\x10\x04\x02"
    assert escpos.STATUS_ERROR == b"\x10\x04\x03"
    assert escpos.STATUS_PAPER == b"\x10\x04\x04"

    assert escpos.is_valid_status_byte(0x12)
    assert escpos.is_valid_status_byte(0x7E)
    for invalid in (0x00, 0x13, 0x92, 0xFF):
        assert not escpos.is_valid_status_byte(invalid)

    # Without an explicitly configured drawer sensor, raw pin level never claims drawer_open.
    assert escpos.readiness_from_escpos(0x12, 0x12, 0x12, 0x12) == PrinterReadiness("ready", drawer_open=None)
    assert escpos.readiness_from_escpos(0x16, 0x12, 0x12, 0x12) == PrinterReadiness("ready", drawer_open=None)
    raw_high = escpos.parse_realtime_status(0x16, 0x12, 0x12, 0x12)
    assert raw_high.drawer_pin_high is True and raw_high.drawer_open is None and raw_high.complete is True

    # With explicit drawer sensor polarity, drawer_open is decoded accordingly.
    assert escpos.readiness_from_escpos(0x12, 0x12, 0x12, 0x12, drawer_sensor_open_high=True) == PrinterReadiness(
        "ready", drawer_open=False
    )
    assert escpos.readiness_from_escpos(0x16, 0x12, 0x12, 0x12, drawer_sensor_open_high=True) == PrinterReadiness(
        "ready", drawer_open=True
    )
    assert escpos.readiness_from_escpos(0x16, 0x12, 0x12, 0x12, drawer_sensor_open_high=False) == PrinterReadiness(
        "ready", drawer_open=False
    )
    assert escpos.readiness_from_escpos(0x12, 0x12, 0x12, 0x12, drawer_sensor_open_high=False) == PrinterReadiness(
        "ready", drawer_open=True
    )

    # Partial responses without a fault return unknown (never affirmative ready), with missing fields as None.
    partial = escpos.parse_realtime_status(0x12)
    assert partial.complete is False
    assert partial.cover_open is None and partial.paper_end is None and partial.error is None
    assert escpos.readiness_from_escpos(0x12) == PrinterReadiness("unknown", drawer_open=None)
    assert escpos.readiness_from_escpos(0x12, 0x12) == PrinterReadiness("unknown", drawer_open=None)
    assert escpos.readiness_from_escpos(0x12, 0x12, 0x12) == PrinterReadiness("unknown", drawer_open=None)

    # Partial responses with a known fault preserve that fault immediately.
    assert escpos.readiness_from_escpos(0x1A).state == "offline"
    assert escpos.readiness_from_escpos(0x1A, 0x16).state == "cover_open"
    assert escpos.readiness_from_escpos(0x12, 0x32).state == "paper_out"
    assert escpos.readiness_from_escpos(0x12, 0x12, 0x1A).state == "offline"

    cover = escpos.readiness_from_escpos(0x1A, 0x16, 0x12, 0x12)
    assert cover.state == "cover_open" and "cover" in cover.message.lower()

    paper_from_offline = escpos.readiness_from_escpos(0x1A, 0x32, 0x12, 0x12)
    assert paper_from_offline.state == "paper_out"

    paper_from_sensor = escpos.readiness_from_escpos(0x12, 0x12, 0x12, 0x72)
    assert paper_from_sensor.state == "paper_out"

    hw_error = escpos.readiness_from_escpos(0x12, 0x12, 0x1A, 0x12)
    assert hw_error.state == "offline" and "error" in hw_error.message.lower()

    offline = escpos.readiness_from_escpos(0x1A, 0x12, 0x12, 0x12)
    assert offline.state == "offline"

    near_end = escpos.parse_realtime_status(0x12, 0x12, 0x12, 0x1E)
    assert near_end.paper_near_end and not near_end.paper_end
    assert escpos.readiness_from_escpos(0x12, 0x12, 0x12, 0x1E).state == "ready"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux usblp LPGETSTATUS ioctl")
def test_device_file_lpgetstatus_bitmasks_and_preflight_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    from napos.devices.transport import DeviceFile

    path = tmp_path / "lp0"
    path.write_bytes(b"")

    def set_ioctl(value: int | OSError) -> None:
        def fake_ioctl(number: int, operation: int, buf: object, mutate: bool) -> int:
            assert operation == 0x060B
            if isinstance(value, OSError):
                raise value
            buf[0] = value  # type: ignore[index]
            return 0

        monkeypatch.setattr(fcntl, "ioctl", fake_ioctl)

    device = DeviceFile(str(path))

    # Ready: selected (0x10) + no error (0x08), paper ok
    set_ioctl(0x18)
    assert device.probe().state == "ready"

    # Paper out (0x20): fails fast before writing any bytes
    set_ioctl(0x38)
    assert device.probe().state == "paper_out"
    with pytest.raises(DeviceError) as paper_exc:
        device.send(b"receipt")
    assert paper_exc.value.code == "printer_paper_out"
    assert path.read_bytes() == b""

    # Offline (not selected: 0x08) and error (0x10): fail fast before writing
    for bits in (0x08, 0x10, 0x00):
        set_ioctl(bits)
        assert device.probe().state == "offline"
        with pytest.raises(DeviceError) as off_exc:
            device.send(b"receipt")
        assert off_exc.value.code == "printer_offline"
        assert path.read_bytes() == b""

    # Unsupported ioctl (ENOTTY): probe returns unknown and send proceeds normally
    set_ioctl(OSError(errno.ENOTTY, "Inappropriate ioctl for device"))
    assert device.probe().state == "unknown"
    device.send(b"hello")
    assert path.read_bytes() == b"hello"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux bidirectional DLE EOT probe")
def test_device_file_dle_eot_enrichment_and_timeout_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    from napos.devices import transport
    from napos.devices.transport import DeviceFile

    path = tmp_path / "lp0"
    path.write_bytes(b"")

    def lp_ready(number: int, operation: int, buf: object, mutate: bool) -> int:
        buf[0] = 0x18  # type: ignore[index]
        return 0

    monkeypatch.setattr(fcntl, "ioctl", lp_ready)
    monkeypatch.setattr(transport, "_is_bidirectional", lambda _fd: True)

    # 1. DLE EOT enriches LPGETSTATUS with cover_open and fails fast before printing
    replies = iter([b"\x1a", b"\x16", b"\x12", b"\x12"])
    written_chunks: list[bytes] = []

    def fake_select_ok(read: list[int], write: list[int], err: list[int], timeout: float) -> tuple:
        return (list(read), list(write), [])

    def fake_write(fd: int, data: bytes) -> int:
        written_chunks.append(data)
        return len(data)

    def fake_read(fd: int, size: int) -> bytes:
        return next(replies, b"")

    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", fake_select_ok)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", fake_read)
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "cover_open"
        assert readiness.drawer_open is None

        replies = iter([b"\x1a", b"\x16", b"\x12", b"\x12"])
        written_chunks.clear()
        with pytest.raises(DeviceError) as exc_info:
            DeviceFile(str(path)).send(b"RECEIPT_DATA")
        assert exc_info.value.code == "printer_cover_open"
        assert b"RECEIPT_DATA" not in written_chunks

    # 2. Without a verified/configured drawer sensor, raw pin 3 high does not claim drawer_open
    replies = iter([b"\x16", b"\x12", b"\x12", b"\x12"])
    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", fake_select_ok)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", fake_read)
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "ready"
        assert readiness.drawer_open is None

        # Explicitly configured drawer sensor polarity reports drawer_open accurately
        replies = iter([b"\x16", b"\x12", b"\x12", b"\x12"])
        configured_high = DeviceFile(str(path), drawer_sensor_open_high=True).probe()
        assert configured_high.state == "ready"
        assert configured_high.drawer_open is True

        replies = iter([b"\x16", b"\x12", b"\x12", b"\x12"])
        configured_low = DeviceFile(str(path), drawer_sensor_open_high=False).probe()
        assert configured_low.state == "ready"
        assert configured_low.drawer_open is False

    # 3. Clone printer ignores DLE EOT reads: times out within DLE_EOT_TIMEOUT and falls back to LPGETSTATUS
    read_timeouts: list[float] = []
    written_chunks.clear()

    def fake_select_silent(read: list[int], write: list[int], err: list[int], timeout: float) -> tuple:
        if read:
            read_timeouts.append(timeout)
            return ([], [], [])
        return ([], list(write), [])

    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", fake_select_silent)
        patch.setattr(transport.os, "write", fake_write)
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "ready"
        assert readiness.drawer_open is None
        assert len(read_timeouts) == 1 and 0 < read_timeouts[0] <= transport.DLE_EOT_TIMEOUT

        # Printing still succeeds despite silent DLE EOT
        written_chunks.clear()
        DeviceFile(str(path)).send(b"RECEIPT_OK")
        assert b"RECEIPT_OK" in written_chunks


@pytest.mark.skipif(sys.platform != "linux", reason="Linux partial DLE EOT and unsupported LPGETSTATUS probe")
def test_device_file_partial_dle_eot_and_unsupported_lpgetstatus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    from napos.devices import transport
    from napos.devices.transport import DeviceFile

    path = tmp_path / "lp0"
    path.write_bytes(b"")

    def lp_unsupported(number: int, operation: int, buf: object, mutate: bool) -> int:
        raise OSError(errno.ENOTTY, "Inappropriate ioctl for device")

    monkeypatch.setattr(fcntl, "ioctl", lp_unsupported)
    monkeypatch.setattr(transport, "_is_bidirectional", lambda _fd: True)

    written_chunks: list[bytes] = []

    def fake_write(fd: int, data: bytes) -> int:
        written_chunks.append(data)
        return len(data)

    # 1. LPGETSTATUS unsupported + first good DLE EOT 1 byte followed by timeout -> unknown, send still allowed
    read_calls = 0

    def select_first_ok_then_timeout(read: list[int], write: list[int], err: list[int], timeout: float) -> tuple:
        nonlocal read_calls
        if read:
            read_calls += 1
            return (list(read), [], []) if read_calls == 1 else ([], [], [])
        return ([], list(write), [])

    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", select_first_ok_then_timeout)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", lambda _fd, _size: b"\x12")
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "unknown"
        assert readiness.drawer_open is None

        read_calls = 0
        written_chunks.clear()
        DeviceFile(str(path)).send(b"RECEIPT_PARTIAL_TIMEOUT")
        assert b"RECEIPT_PARTIAL_TIMEOUT" in written_chunks

    # 2. LPGETSTATUS unsupported + first good DLE EOT 1 byte followed by invalid framing byte -> unknown, send allowed
    def select_ok(read: list[int], write: list[int], err: list[int], timeout: float) -> tuple:
        return (list(read), list(write), [])

    replies = iter([b"\x12", b"\xff"])
    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", select_ok)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", lambda _fd, _size: next(replies, b""))
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "unknown"
        assert readiness.drawer_open is None

        replies = iter([b"\x12", b"\x00"])
        written_chunks.clear()
        DeviceFile(str(path)).send(b"RECEIPT_PARTIAL_INVALID")
        assert b"RECEIPT_PARTIAL_INVALID" in written_chunks

    # 3. Partial DLE EOT that reports a known fault (offline on byte 1, then timeout) preserves fault & fails fast
    read_calls = 0
    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", select_first_ok_then_timeout)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", lambda _fd, _size: b"\x1a")
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "offline"
        assert readiness.drawer_open is None

        read_calls = 0
        written_chunks.clear()
        with pytest.raises(DeviceError) as off_exc:
            DeviceFile(str(path)).send(b"SHOULD_NOT_PRINT")
        assert off_exc.value.code == "printer_offline"
        assert b"SHOULD_NOT_PRINT" not in written_chunks

    # 4. LPGETSTATUS paper_out is preserved when DLE EOT returns a partial non-fault byte
    def lp_paper_out(number: int, operation: int, buf: object, mutate: bool) -> int:
        buf[0] = 0x38  # type: ignore[index]
        return 0

    read_calls = 0
    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "ioctl", lp_paper_out)
        patch.setattr(transport.select, "select", select_first_ok_then_timeout)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", lambda _fd, _size: b"\x12")
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "paper_out"
        assert readiness.drawer_open is None

    # 5. LPGETSTATUS unsupported + complete DLE EOT 1..4 confirms ready without claiming drawer state
    replies = iter([b"\x12", b"\x12", b"\x12", b"\x12"])
    with monkeypatch.context() as patch:
        patch.setattr(transport.select, "select", select_ok)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "read", lambda _fd, _size: next(replies, b""))
        readiness = DeviceFile(str(path)).probe()
        assert readiness.state == "ready"
        assert readiness.drawer_open is None


def test_windows_queue_probe_and_send_getprinterw_status_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes
    import importlib.util
    from ctypes import wintypes
    from unittest.mock import MagicMock

    api = MagicMock()
    spec = importlib.util.find_spec("napos.devices.transport")
    assert spec is not None and spec.loader is not None
    driver = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: api, raising=False)
        patch.setattr(sys, "platform", "win32")
        spec.loader.exec_module(driver)

    last_error = MagicMock(return_value=0)
    monkeypatch.setattr(ctypes, "get_last_error", last_error, raising=False)

    def set_state(flags: int, attributes: int = 0) -> None:
        def report(handle: object, level: int, buf: object, size: int, needed: object) -> bool:
            assert level == 2
            required = ctypes.sizeof(driver._PrinterInfo2)
            if buf is None or size < required:
                ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = required
                last_error.return_value = 122  # ERROR_INSUFFICIENT_BUFFER
                return False
            info = driver._PrinterInfo2.from_buffer(buf)
            info.status = flags
            info.attributes = attributes
            return True

        api.GetPrinterW.side_effect = report

    queue = driver.WindowsQueue("Receipt")
    cases = [
        (0x10, 0, "paper_out", "printer_paper_out"),  # PAPER_OUT
        (0x400000, 0, "cover_open", "printer_cover_open"),  # DOOR_OPEN
        (0x80, 0, "offline", "printer_offline"),  # OFFLINE
        (0x1, 0, "offline", "printer_offline"),  # PAUSED
        (0x2, 0, "offline", "printer_offline"),  # ERROR
        (0x8, 0, "paper_out", "printer_paper_out"),  # PAPER_JAM
        (0x1000, 0, "missing", "printer_missing"),  # NOT_AVAILABLE
        (0, 0x00000400, "offline", "printer_offline"),  # PRINTER_ATTRIBUTE_WORK_OFFLINE
    ]
    for flags, attributes, expected_state, expected_code in cases:
        api.StartDocPrinterW.reset_mock()
        set_state(flags, attributes)
        readiness = queue.probe()
        assert readiness.state == expected_state
        with pytest.raises(DeviceError) as exc_info:
            queue.send(b"receipt")
        assert exc_info.value.code == expected_code
        api.StartDocPrinterW.assert_not_called()

    set_state(0)
    assert queue.probe().state == "ready"


def test_escpos_printer_and_drawer_cache_readiness_and_clear_errors_on_ready_probe() -> None:
    from napos.devices import PrinterReadiness
    from napos.devices.drawer import PrinterDrawer
    from napos.devices.printer import EscposPrinter

    class FakeTransport:
        def __init__(self) -> None:
            self.readiness = PrinterReadiness("ready", drawer_open=False)
            self.sent: list[bytes] = []

        def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
            return self.readiness

        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            if self.readiness.state != "ready":
                raise DeviceError(self.readiness.message, code=f"printer_{self.readiness.state}")
            self.sent.append(data)

    transport = FakeTransport()
    printer = EscposPrinter(transport, 48)
    drawer = PrinterDrawer(transport)

    # Fault during print/open latches non-connected status
    transport.readiness = PrinterReadiness("paper_out", "The printer is out of paper.")
    with pytest.raises(DeviceError) as p_exc:
        printer.print_receipt(["Test"])
    assert p_exc.value.code == "printer_paper_out"
    with pytest.raises(DeviceError):
        drawer.open()
    assert not printer.connected and "out of paper" in printer.status().message
    assert not drawer.connected and "out of paper" in drawer.status().message

    # A ready probe clears latched errors on both printer and drawer without sending a dummy job
    transport.readiness = PrinterReadiness("ready", drawer_open=False)
    assert printer.refresh_status().state == "ready"
    assert drawer.refresh_status().state == "ready"
    assert printer.connected and printer.status().message == ""
    assert drawer.connected and drawer.status().message == ""
    assert drawer.drawer_open is False
    assert transport.sent == []

    # Transport with unknown readiness retains permission to send without fabricating green readiness
    transport.readiness = PrinterReadiness("unknown")
    assert printer.refresh_status() == PrinterReadiness("unknown")
    assert drawer.refresh_status() == PrinterReadiness("unknown")

    class UnknownTransport:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
            return PrinterReadiness("unknown")

        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            self.sent.append(data)

    unknown_transport = UnknownTransport()
    unknown_printer = EscposPrinter(unknown_transport, 48)
    unknown_drawer = PrinterDrawer(unknown_transport)
    assert unknown_printer.refresh_status() == PrinterReadiness("unknown")
    assert unknown_drawer.refresh_status() == PrinterReadiness("unknown")
    unknown_printer.print_receipt(["Test"])
    unknown_drawer.open()
    assert len(unknown_transport.sent) == 2
    assert unknown_printer.connected and unknown_printer.readiness == PrinterReadiness("unknown")
    assert unknown_drawer.connected and unknown_drawer.readiness == PrinterReadiness("unknown")

    # Accepted send after a latched fault clears the fault without fabricating ready
    unknown_printer.update_readiness(PrinterReadiness("cover_open", "The printer cover is open."))
    unknown_drawer.update_readiness(PrinterReadiness("cover_open", "The printer cover is open."))
    unknown_printer.print_receipt(["Recovered"])
    unknown_drawer.open()
    assert unknown_printer.connected and unknown_printer.status().message == ""
    assert unknown_printer.readiness is None
    assert unknown_drawer.connected and unknown_drawer.status().message == ""
    assert unknown_drawer.readiness is None
