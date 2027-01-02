"""The real drivers, against stand-ins for the printer's device file and the serial port."""

from __future__ import annotations

import errno
import sys
import threading
import time
from functools import reduce
from operator import xor
from pathlib import Path
from types import SimpleNamespace

import pytest
import serial

from napos import demo
from napos.devices import DeviceError, PrinterReadiness, escpos, serial_scale, transport
from napos.devices.drawer import PrinterDrawer
from napos.devices.hardware import Hardware
from napos.devices.printer import EscposPrinter
from napos.devices.serial_scale import SerialScale, list_serial_ports, reading_of, take_frames
from napos.devices.transport import DeviceFile, list_printers, transport_for
from napos.domain.devices import DeviceSettings
from napos.domain.scale import check_reading, scale_time
from napos.services import till


def frame(weight: str = "01.250", status: str = "S", sign: str = " ", unit: str = "kg") -> bytes:
    body = f"{status}{sign}{weight}{unit}".encode("ascii")
    return b"\x01\x02" + body + bytes((reduce(xor, body),)) + b"\x03\x04"


class Sink:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[bytes] = []
        self.fail = fail

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        if self.fail:
            raise DeviceError("The printer did not take the job.", code="printer_failed")
        self.sent.append(data)

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        if self.fail:
            return PrinterReadiness("offline", "The printer did not take the job.")
        return PrinterReadiness("ready")


def test_a_receipt_is_laid_out_for_the_paper() -> None:
    assert escpos.lay_out("Total  $4.50", 32) == ["Total" + " " * 22 + "$4.50"]
    long = escpos.lay_out("A very long product name that cannot fit on one row  × 12  $1,234.00", 32)
    assert all(len(row) <= 32 for row in long) and long[-1].endswith("$1,234.00")
    assert escpos.lay_out("", 48) == [""]


def test_only_text_the_printer_has_reaches_it() -> None:
    assert escpos.plain("2 × Crème \u2212 é") == "2 x Crème - é"
    assert escpos.plain("Łódź \U0001f353") == "?ódz ?"
    # A product name cannot smuggle a command in, such as the one that opens the drawer.
    assert escpos.KICK_DRAWER not in escpos.receipt(["x\x1bp\x00\x19\xfa"], 48)
    assert escpos.plain("x\x1bp") == "xp"


def test_a_receipt_is_reset_printed_and_cut() -> None:
    sink = Sink()
    EscposPrinter(sink, 48).print_receipt(["Shop", "Total  $1.00"], reprint=True)
    (data,) = sink.sent
    assert data.startswith(escpos.RESET + escpos.TABLE_437) and data.endswith(escpos.FEED_AND_CUT)
    assert b"*** REPRINT ***\nShop\n" in data


def test_a_printer_that_fails_says_so_until_a_job_goes_out() -> None:
    sink = Sink(fail=True)
    printer, drawer = EscposPrinter(sink, 48), PrinterDrawer(sink)
    with pytest.raises(DeviceError):
        printer.print_receipt(["x"])
    with pytest.raises(DeviceError):
        drawer.open()
    assert not printer.status().connected and not drawer.status().connected
    assert not printer.status().simulated and not drawer.status().simulated
    sink.fail = False
    printer.print_receipt(["x"])
    drawer.open()
    assert printer.connected and drawer.connected and sink.sent[-1] == escpos.KICK_DRAWER


@pytest.mark.skipif(sys.platform == "win32", reason="Windows printers go through the spooler")
def test_a_device_file_takes_the_bytes_and_is_never_made(tmp_path: Path) -> None:
    missing = tmp_path / "lp0"
    with pytest.raises(DeviceError):
        transport_for(str(missing)).send(b"x")
    assert not missing.exists()
    missing.write_bytes(b"")
    DeviceFile(str(missing)).send(b"one")
    DeviceFile(str(missing)).send(b"two")
    assert missing.read_bytes() == b"onetwo"


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows spooler")
def test_a_printer_windows_does_not_have_is_refused() -> None:
    with pytest.raises(DeviceError, match="no printer named"):
        transport_for("No such printer 4d1c").send(b"x")
    assert isinstance(Hardware().printers(), list)


def test_a_frame_is_read() -> None:
    reading = reading_of(frame("03.450", unit="lb"), at=5.0)
    assert reading and (reading.weight, reading.unit, reading.stable, reading.at) == (3450, "lb", True, 5.0)
    moving = reading_of(frame(status="U"), 0)
    assert moving and not moving.stable
    below = reading_of(frame("00.010", sign="-"), 0)
    assert below and below.weight == -10
    heavy = reading_of(frame("------", sign="F"), 0)
    assert heavy and heavy.overloaded
    assert check_reading(heavy, "kg", 0) == (None, "Too heavy for the scale.")


def test_a_damaged_frame_says_nothing() -> None:
    good = frame()
    for at in (0, 4, 12, 14):
        damaged = good[:at] + bytes((good[at] ^ 0x10,)) + good[at + 1 :]
        assert reading_of(damaged, 0) is None, at


def test_the_newest_whole_frame_wins_and_the_rest_waits() -> None:
    stream = b"noise" + frame("00.100") + b"\x00" + frame("00.200") + b"\x00" + frame("00.300")[:6]
    reading, rest = take_frames(stream, 0)
    assert reading and reading.weight == 200 and rest == frame("00.300")[:6]
    reading, rest = take_frames(rest + frame("00.300")[6:], 0)
    assert reading and reading.weight == 300
    # A frame cut short by the next one does not swallow it.
    reading, _ = take_frames(frame()[:9] + frame("00.400"), 0)
    assert reading and reading.weight == 400


def test_the_unit_is_matched_whatever_its_case() -> None:
    assert check_reading(reading_of(frame(unit="lb"), 0), "Lb", 0) == (1250, "")


class Port:
    """A serial port that keeps sending one frame."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.closed = False
        self.in_waiting = 0

    def read(self, size: int = 1) -> bytes:
        time.sleep(0.005)
        return self.data

    def close(self) -> None:
        self.closed = True


def until(true: object) -> None:
    deadline = time.monotonic() + 5  # far above the few milliseconds a frame takes
    while not true():  # type: ignore[operator]
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_the_scale_listens_and_gives_the_port_back() -> None:
    port = Port(frame("00.750"))
    now = [100.0]
    scale = SerialScale("COM9", 9600, clock=lambda: now[0], opener=lambda name, baud: port)
    until(lambda: scale.connected)
    reading = scale.read()
    assert reading and reading.weight == 750 and scale.status().connected
    scale.close()
    assert port.closed
    now[0] += 60  # what it heard is too old to sell by
    assert scale.read() is None and not scale.connected
    assert scale.status().message == "Nothing heard on COM9."


def test_serial_scale_defaults_to_monotonic_clock_and_rejects_negative_age() -> None:
    port = Port(frame("01.250"))
    before = scale_time()
    default_scale = SerialScale("COM9", 9600, opener=lambda name, baud: port)
    try:
        assert default_scale._clock is scale_time
        until(lambda: default_scale.connected)
        reading = default_scale.read()
        after = scale_time()
        assert reading is not None
        assert reading.weight == 1250
        assert before <= reading.at <= after
    finally:
        default_scale.close()

    frozen_port = Port(frame("01.250"))
    clock = [100.0]
    scale = SerialScale("COM9", 9600, clock=lambda: clock[0], opener=lambda name, baud: frozen_port)
    try:
        until(lambda: scale.connected)
        reading = scale.read()
        assert reading is not None and reading.weight == 1250
    finally:
        scale.close()

    # Negative age (reading timestamp in the future relative to clock) is rejected as stale.
    clock[0] = 99.0
    assert scale.read() is None and not scale.connected
    # Age within [0, MAX_READING_AGE] is accepted; beyond MAX_READING_AGE is rejected.
    clock[0] = 105.0
    assert scale.read() is not None and scale.connected
    clock[0] = 105.01
    assert scale.read() is None and not scale.connected


def test_a_port_another_program_holds_is_said() -> None:
    def refused(name: str, baud: int) -> Port:
        raise serial.SerialException("in use")

    scale = SerialScale("COM9", 9600, opener=refused)
    until(lambda: "Another program" in scale.status().message)
    assert scale.read() is None
    scale.close()


def test_a_till_with_nothing_set_up_has_no_devices() -> None:
    devices = Hardware().open(DeviceSettings())
    assert (devices.printer, devices.drawer, devices.scale) == (None, None, None)
    devices.close()
    assert isinstance(Hardware().ports(), list) and isinstance(Hardware().printers(), list)


def test_a_drawer_needs_a_printer() -> None:
    assert Hardware().open(DeviceSettings(drawer=True)).drawer is None


def test_non_finite_frames_do_not_prevent_later_readings() -> None:
    for weight in ("   Inf", "  -Inf", "   NaN"):
        assert reading_of(frame(weight), 0) is None
        reading, _ = take_frames(frame(weight) + frame("00.750"), 0)
        assert reading is not None and reading.weight == 750


@pytest.mark.parametrize(
    ("weight", "sign"),
    [
        ("  1e20", " "),
        (" 1E+05", " "),
        ("-1.500", " "),
        ("-1.500", "-"),
        ("+1.500", " "),
        ("+1.500", "-"),
        (" 1_000", " "),
        ("      ", " "),
        ("     .", " "),
        ("\t1.250", " "),
    ],
)
def test_malformed_digit_frames_are_rejected_and_skipped(weight: str, sign: str) -> None:
    bad = frame(weight, sign=sign)
    assert reading_of(bad, 0) is None
    reading, _ = take_frames(bad + frame("00.750"), 0)
    assert reading is not None and reading.weight == 750


@pytest.mark.parametrize(
    ("weight", "expected"),
    [
        ("  1250", 1_250_000),
        (" 1250 ", 1_250_000),
        (" 1.250", 1_250),
        ("1.250 ", 1_250),
        ("00.010", 10),
    ],
)
def test_space_padded_fixed_point_frames_still_parse(weight: str, expected: int) -> None:
    reading = reading_of(frame(weight), 0)
    assert reading is not None and reading.weight == expected


def test_hardware_reuses_transport_for_a_printer_across_settings_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Sink] = []

    def make_transport(name: str) -> Sink:
        sink = Sink()
        made.append(sink)
        return sink

    monkeypatch.setattr("napos.devices.hardware.transport_for", make_transport)
    hardware = Hardware()
    first = hardware.open(DeviceSettings(printer="printer", drawer=True))
    second = hardware.open(DeviceSettings(printer="printer", drawer=True, scale_baud=2400))
    assert first.printer is not None and second.drawer is not None
    first.printer.print_receipt(["first"])
    second.drawer.open()
    assert len(made) == 1 and len(made[0].sent) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="the Linux driver accepts USB writes asynchronously")
@pytest.mark.parametrize("finishes", [True, False])
def test_device_file_waits_for_the_final_transfer_or_closes_it_on_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, finishes: bool
) -> None:
    events: list[str] = []
    waits = 0
    path = tmp_path / "lp0"
    path.touch()
    close_device = transport.os.close

    def write(number: int, data: bytes) -> int:
        events.append("submit" if data else "complete")
        return len(data)

    def select(read: list[int], write: list[int], error: list[int], timeout: float) -> tuple:
        nonlocal waits
        waits += 1
        events.append("wait")
        return [], write if waits == 1 or finishes else [], []

    def close(number: int) -> None:
        events.append("close")
        close_device(number)

    with monkeypatch.context() as patch:
        patch.setattr(transport.os, "write", write)
        patch.setattr(transport.os, "close", close)
        patch.setattr(transport.select, "select", select)
        if finishes:
            DeviceFile(str(path)).send(b"receipt")
        else:
            with pytest.raises(DeviceError, match="did not confirm delivery") as failure:
                DeviceFile(str(path)).send(b"receipt")
            assert failure.value.code == "printer_status_unknown"
    assert events == ["wait", "submit", "wait", *(["complete"] if finishes else []), "close"]


@pytest.mark.skipif(sys.platform == "win32", reason="the Linux driver accepts USB writes asynchronously")
@pytest.mark.parametrize("after_submit", [False, True])
def test_device_file_sleeps_on_blocking_io_error_until_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, after_submit: bool
) -> None:
    path = tmp_path / "lp0"
    path.touch()
    close_device = transport.os.close
    now = 10.0
    sleeps: list[float] = []
    writes = 0
    closed = False

    def fake_monotonic() -> float:
        return now

    def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    def fake_select(read: list[int], write: list[int], error: list[int], timeout: float) -> tuple:
        return [], write, []

    def fake_write(number: int, data: bytes) -> int:
        nonlocal writes
        writes += 1
        assert writes < 1000, "writing again and again without waiting"  # fail, not hang: the clock is made up
        if after_submit and writes == 1:
            return len(data)
        raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")

    def fake_close(number: int) -> None:
        nonlocal closed
        closed = True
        close_device(number)

    with monkeypatch.context() as patch:
        patch.setattr(transport, "monotonic", fake_monotonic)
        patch.setattr(transport, "sleep", fake_sleep)
        patch.setattr(transport.select, "select", fake_select)
        patch.setattr(transport.os, "write", fake_write)
        patch.setattr(transport.os, "close", fake_close)
        with pytest.raises(DeviceError) as failure:
            DeviceFile(str(path)).send(b"receipt")

    assert closed
    expected_code = "printer_status_unknown" if after_submit else "printer_busy"
    assert failure.value.code == expected_code
    assert len(sleeps) <= int(transport.SEND_WAIT / transport.LOOK_EVERY) + 1
    assert all(0 < delay <= transport.LOOK_EVERY for delay in sleeps)
    assert sum(sleeps) == pytest.approx(transport.SEND_WAIT)
    assert now == pytest.approx(10.0 + transport.SEND_WAIT)
    assert writes == len(sleeps) + (1 if after_submit else 0)


@pytest.mark.skipif(sys.platform == "win32", reason="the Linux driver accepts USB writes asynchronously")
def test_device_file_clamps_blocking_io_sleep_and_recovers_after_transient_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "lp0"
    path.touch()
    close_device = transport.os.close

    # Clamps final sleep to remaining time when less than LOOK_EVERY remains.
    now = 5.0
    sleeps: list[float] = []
    closed = False

    def fake_monotonic() -> float:
        return now

    def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    def fake_select(read: list[int], write: list[int], error: list[int], timeout: float) -> tuple:
        return [], write, []

    tries = 0

    def always_block(number: int, data: bytes) -> int:
        nonlocal tries
        tries += 1
        assert tries < 1000, "writing again and again without waiting"
        raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")

    def fake_close(number: int) -> None:
        nonlocal closed
        closed = True
        close_device(number)

    with monkeypatch.context() as patch:
        patch.setattr(transport, "monotonic", fake_monotonic)
        patch.setattr(transport, "sleep", fake_sleep)
        patch.setattr(transport.select, "select", fake_select)
        patch.setattr(transport.os, "write", always_block)
        patch.setattr(transport.os, "close", fake_close)
        with pytest.raises(DeviceError) as failure:
            DeviceFile(str(path), wait=0.12).send(b"receipt")

    assert closed
    assert failure.value.code == "printer_busy"
    assert sleeps == pytest.approx([0.05, 0.05, 0.02])
    assert now == pytest.approx(5.12)

    # Recovers cleanly when BlockingIOError is transient before and after submission.
    now = 20.0
    sleeps = []
    closed = False
    events: list[str] = []
    attempts = 0

    def transient_write(number: int, data: bytes) -> int:
        nonlocal attempts
        attempts += 1
        if attempts in (1, 2, 4):
            events.append("blocked")
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        events.append("submit" if data else "complete")
        return len(data)

    with monkeypatch.context() as patch:
        patch.setattr(transport, "monotonic", fake_monotonic)
        patch.setattr(transport, "sleep", fake_sleep)
        patch.setattr(transport.select, "select", fake_select)
        patch.setattr(transport.os, "write", transient_write)
        patch.setattr(transport.os, "close", fake_close)
        DeviceFile(str(path)).send(b"receipt")

    assert closed
    assert events == ["blocked", "blocked", "submit", "blocked", "complete"]
    assert sleeps == [transport.LOOK_EVERY, transport.LOOK_EVERY, transport.LOOK_EVERY]


@pytest.mark.skipif(sys.platform == "win32", reason="a device file stands for a shared printer")
def test_the_till_drops_a_drawer_pulse_waiting_behind_a_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "lp0"
    path.touch()
    shared = DeviceFile(str(path))
    monkeypatch.setattr(till, "DRAWER_WAIT", 0.05)
    desk = till.open_demo(demo.PRODUCTS, demo.TAX, [], demo.people(), drawer=PrinterDrawer(shared))
    try:
        with shared._one_at_a_time:
            warning = desk.saved(cash=True)
            assert warning and path.read_bytes() == b""
        running = desk._drawer_call._running
        assert running is not None
        running.join(5)
        assert not running.is_alive() and path.read_bytes() == b""
        assert desk.saved(cash=True) == ""
        assert path.read_bytes() == escpos.KICK_DRAWER
    finally:
        desk.close()


@pytest.mark.parametrize(
    ("raised", "expected_code", "expected_text"),
    [
        (PermissionError(errno.EACCES, "Permission denied"), "printer_permission", "lp"),
        (OSError(errno.EACCES, "Permission denied"), "printer_permission", "lp"),
        (FileNotFoundError(errno.ENOENT, "No such file or directory"), "printer_missing", "not found"),
        (OSError(errno.ENODEV, "No such device"), "printer_missing", "unplugged"),
        (OSError(errno.EBUSY, "Device or resource busy"), "printer_busy", "busy"),
        (OSError(errno.EIO, "Input/output error"), "printer_failed", "cannot be opened"),
    ],
)
def test_device_file_open_errors_are_classified(
    monkeypatch: pytest.MonkeyPatch,
    raised: OSError,
    expected_code: str,
    expected_text: str,
) -> None:
    def fail_open(path: str, flags: int) -> int:
        raise raised

    monkeypatch.setattr(transport.os, "open", fail_open)
    with pytest.raises(DeviceError) as failure:
        DeviceFile("/dev/usb/lp99").send(b"slip")
    assert failure.value.code == expected_code
    assert expected_text in str(failure.value).lower()


def test_open_port_requests_exclusive_access(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, dict[str, object]]] = []
    fake_port = Port(b"")

    def fake_serial(port: str, baud: int, **kwargs: object) -> Port:
        calls.append((port, baud, kwargs))
        return fake_port

    monkeypatch.setattr(serial_scale.serial, "Serial", fake_serial)
    opened = serial_scale.open_port("/dev/ttyUSB0", 9600)
    assert opened is fake_port
    assert calls == [("/dev/ttyUSB0", 9600, {"timeout": serial_scale.READ_WAIT, "exclusive": True})]


@pytest.mark.parametrize(
    ("make_error", "expected_terms"),
    [
        (lambda: PermissionError(errno.EACCES, "Permission denied"), ("dialout", "uucp")),
        (lambda: serial.SerialException(errno.EACCES, "Permission denied"), ("dialout", "uucp")),
        (lambda: FileNotFoundError(errno.ENOENT, "No such file"), ("not found", "unplugged")),
        (lambda: OSError(errno.ENODEV, "No such device"), ("not found", "unplugged")),
        (lambda: OSError(errno.EIO, "Input/output error"), ("not found", "unplugged")),
        (lambda: OSError(errno.EBUSY, "Resource busy"), ("Another program",)),
        (
            lambda: serial.SerialException(
                errno.EAGAIN,
                "Could not exclusively lock port /dev/ttyUSB99: [Errno 11] Resource temporarily unavailable",
            ),
            ("Another program",),
        ),
        (
            lambda: serial.SerialException(
                errno.EWOULDBLOCK,
                "Could not exclusively lock port /dev/ttyUSB99: [Errno 11] Resource temporarily unavailable",
            ),
            ("Another program",),
        ),
        (
            lambda: serial.SerialException("could not open port 'COM3': FileNotFoundError(2, 'Missing', None, 2)"),
            ("not found", "unplugged"),
        ),
        (lambda: serial.SerialException("port locked"), ("Another program",)),
    ],
)
def test_serial_scale_open_errors_are_classified(
    make_error: object,
    expected_terms: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serial_scale, "platform", "linux")

    def refused(name: str, baud: int) -> Port:
        raise make_error()  # type: ignore[operator]

    scale = SerialScale("/dev/ttyUSB99", 9600, opener=refused)
    try:
        until(lambda: all(term in scale.status().message for term in expected_terms))
        assert "/dev/ttyUSB99" in scale.status().message
        assert not scale.status().connected
    finally:
        scale.close()


def test_serial_scale_windows_access_denied_mentions_other_programs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serial_scale, "platform", "win32")

    def refused(name: str, baud: int) -> Port:
        raise serial.SerialException("could not open port 'COM3': PermissionError(13, 'Access is denied.', None, 5)")

    scale = SerialScale("COM3", 9600, opener=refused)
    try:
        until(lambda: "Close any other program" in scale.status().message)
        assert "COM3" in scale.status().message
        assert not scale.status().connected
    finally:
        scale.close()


def test_serial_scale_classifies_chained_permission_cause_and_read_unplug(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serial_scale, "platform", "linux")

    def chained_permission(name: str, baud: int) -> Port:
        try:
            raise PermissionError(errno.EACCES, "denied")
        except PermissionError as cause:
            raise serial.SerialException("could not open port") from cause

    scale = SerialScale("/dev/ttyUSB98", 9600, opener=chained_permission)
    try:
        until(lambda: "dialout" in scale.status().message and "uucp" in scale.status().message)
    finally:
        scale.close()

    class UnpluggingPort(Port):
        def read(self, size: int = 1) -> bytes:
            raise OSError(errno.EIO, "Input/output error")

    unplugged = SerialScale("/dev/ttyUSB97", 9600, opener=lambda name, baud: UnpluggingPort(b""))
    try:
        until(lambda: "unplugged" in unplugged.status().message)
        assert "/dev/ttyUSB97" in unplugged.status().message
    finally:
        unplugged.close()


def read_failed_after_an_error() -> serial.SerialException:
    """As pyserial's Linux backend raises it: inside the handler, without `from`."""
    try:
        raise OSError(errno.EIO, "Input/output error")
    except OSError as error:
        try:
            raise serial.SerialException(f"read failed: {error}")
        except serial.SerialException as raised:
            return raised


# The words pyserial uses, on each system, once a port that was open goes away.
UNPLUGGED = [
    ("linux", read_failed_after_an_error()),
    ("win32", serial.SerialException("ClearCommError failed (PermissionError(13, 'Access is denied.', None, 5))")),
    ("win32", serial.SerialException("ClearCommError failed (OSError(22, 'Not recognized.', None, 22))")),
    ("win32", serial.SerialException("ReadFile failed (PermissionError(13, 'Access is denied.', None, 5))")),
    ("win32", serial.SerialException("GetOverlappedResult failed (PermissionError(13, 'Denied.', None, 5))")),
]


@pytest.mark.parametrize(("platform_name", "error"), UNPLUGGED)
def test_serial_scale_says_that_a_port_which_went_away_was_unplugged(
    platform_name: str, error: serial.SerialException, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serial_scale, "platform", platform_name)

    class Disconnecting(Port):
        def read(self, size: int = 1) -> bytes:
            raise error

    scale = SerialScale("PORT9", 9600, opener=lambda name, baud: Disconnecting(b""))
    try:
        until(lambda: scale.status().message == "PORT9 was not found or the scale was unplugged.")
        assert not scale.status().connected
    finally:
        scale.close()


def test_serial_scale_names_both_causes_when_pyserial_cannot_tell_them_apart() -> None:
    error = serial.SerialException(
        "device reports readiness to read but returned no data (device disconnected or multiple access on port?)"
    )

    class Silent(Port):
        def read(self, size: int = 1) -> bytes:
            raise error

    scale = SerialScale("PORT9", 9600, opener=lambda name, baud: Silent(b""))
    try:
        until(lambda: "unplugged" in scale.status().message and "another program" in scale.status().message)
        assert "PORT9" in scale.status().message
    finally:
        scale.close()


def test_list_serial_ports_includes_symlinks(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    def fake_comports(include_links: bool = False) -> list[SimpleNamespace]:
        calls.append(include_links)
        return [
            SimpleNamespace(device="/dev/ttyUSB10"),
            SimpleNamespace(device="/dev/scale"),
            SimpleNamespace(device="/dev/ttyUSB2"),
        ]

    monkeypatch.setattr(serial_scale.list_ports, "comports", fake_comports)
    assert list_serial_ports() == ["/dev/scale", "/dev/ttyUSB2", "/dev/ttyUSB10"]
    assert calls == [True]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /dev/serial/by-id symlinks")
def test_list_serial_ports_includes_linux_by_id_symlinks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    by_id = tmp_path / "serial" / "by-id"
    by_id.mkdir(parents=True)

    tty0 = tmp_path / "ttyUSB0"
    tty2 = tmp_path / "ttyUSB2"
    tty10 = tmp_path / "ttyUSB10"
    for device in (tty0, tty2, tty10):
        device.write_bytes(b"")

    abs_link = by_id / "usb-Example_Scale_0001-if00-port0"
    abs_link.symlink_to(tty0)
    rel_link = by_id / "usb-Example_Scale_0002-if00-port0"
    rel_link.symlink_to(Path("../../ttyUSB2"))

    (by_id / "usb-Broken_Scale-if00-port0").symlink_to(tmp_path / "ttyUSB9")
    unrelated = tmp_path / "ttyS0"
    unrelated.write_bytes(b"")
    (by_id / "usb-Other_Device-if00-port0").symlink_to(unrelated)
    (by_id / "not-a-symlink").write_bytes(b"")
    subdir = by_id / "subdir"
    subdir.mkdir()
    (by_id / "dir-link").symlink_to(subdir)

    def fake_comports(include_links: bool = False) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(device=str(tty10)),
            SimpleNamespace(device=str(tty0)),
            SimpleNamespace(device=str(tty2)),
        ]

    monkeypatch.setattr(serial_scale.list_ports, "comports", fake_comports)
    monkeypatch.setattr(serial_scale, "_SERIAL_BY_ID_DIR", by_id)
    assert list_serial_ports() == [str(abs_link), str(rel_link), str(tty0), str(tty2), str(tty10)]

    monkeypatch.setattr(serial_scale, "_SERIAL_BY_ID_DIR", tmp_path / "missing")
    assert list_serial_ports() == [str(tty0), str(tty2), str(tty10)]

    monkeypatch.setattr(serial_scale, "_SERIAL_BY_ID_DIR", by_id)
    monkeypatch.setattr(sys, "platform", "win32")
    assert list_serial_ports() == [str(tty0), str(tty2), str(tty10)]


@pytest.mark.skipif(sys.platform == "win32", reason="Linux printer device files and udev symlinks")
def test_list_printers_includes_valid_linux_symlinks_and_ignores_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    lp0 = usb / "lp0"
    lp1 = usb / "lp1"
    lp0.write_bytes(b"")
    lp1.write_bytes(b"")

    receipt_abs = tmp_path / "receipt-abs"
    receipt_abs.symlink_to(lp0)
    receipt_rel = tmp_path / "receipt-rel"
    receipt_rel.symlink_to(Path("usb/lp1"))
    receipt_usb = usb / "receipt-usb"
    receipt_usb.symlink_to("lp0")
    lp_alias = usb / "lp-alias"
    lp_alias.symlink_to("lp1")

    (tmp_path / "broken-printer").symlink_to(usb / "lp9")
    (usb / "lp-broken").symlink_to(usb / "lp9")
    other = tmp_path / "ttyS0"
    other.write_bytes(b"")
    (tmp_path / "scale-link").symlink_to(other)
    (usb / "other-link").symlink_to(other)

    monkeypatch.setattr(transport, "_DEV_DIR", tmp_path)
    monkeypatch.setattr(transport, "_cups_printers", list)
    assert list_printers() == sorted(
        [str(lp0), str(lp1), str(receipt_abs), str(receipt_rel), str(receipt_usb), str(lp_alias)]
    )

    monkeypatch.setattr(transport, "_DEV_DIR", tmp_path / "missing")
    assert list_printers() == []


def test_linux_paper_warning_precedes_writing(tmp_path, monkeypatch) -> None:
    import sys

    if sys.platform != "linux":
        pytest.skip("Linux printer status")
    import fcntl

    def paper_out(number, operation, buffer, mutate):
        buffer[0] = 0x38
        return 0

    monkeypatch.setattr(fcntl, "ioctl", paper_out)
    path = tmp_path / "printer"
    path.touch()
    with pytest.raises(DeviceError, match="out of paper"):
        DeviceFile(str(path)).send(b"receipt")
    assert path.read_bytes() == b""


def test_serial_scale_close_calls_cancel_read_and_exits_promptly() -> None:
    read_started = threading.Event()
    cancelled = threading.Event()

    class BlockingPort:
        def __init__(self) -> None:
            self.in_waiting = 0
            self.closed = False
            self.cancel_calls = 0
            self.woken_by_cancel = False

        def read(self, size: int = 1) -> bytes:
            read_started.set()
            self.woken_by_cancel = cancelled.wait(timeout=5.0)
            return b""

        def cancel_read(self) -> None:
            self.cancel_calls += 1
            cancelled.set()

        def close(self) -> None:
            self.closed = True

    port = BlockingPort()
    scale = SerialScale("COM9", 9600, opener=lambda name, baud: port)
    try:
        assert read_started.wait(timeout=5.0)
        scale.close()
        assert port.woken_by_cancel is True
        assert port.cancel_calls == 1
        assert port.closed
        assert not scale._thread.is_alive()
    finally:
        cancelled.set()
        scale.close()


@pytest.mark.parametrize(
    "error",
    [
        OSError("bad file descriptor"),
        serial.SerialException("port closed"),
        ValueError("I/O operation on closed file"),
    ],
)
def test_serial_scale_close_suppresses_cancel_read_errors(error: Exception) -> None:
    read_started = threading.Event()
    release_read = threading.Event()

    class FailingCancelPort:
        def __init__(self) -> None:
            self.in_waiting = 0
            self.closed = False
            self.cancel_calls = 0

        def read(self, size: int = 1) -> bytes:
            read_started.set()
            release_read.wait(timeout=5.0)
            return b""

        def cancel_read(self) -> None:
            self.cancel_calls += 1
            release_read.set()
            raise error

        def close(self) -> None:
            self.closed = True

    port = FailingCancelPort()
    scale = SerialScale("COM9", 9600, opener=lambda name, baud: port)
    try:
        assert read_started.wait(timeout=5.0)
        scale.close()
        assert port.cancel_calls == 1
        assert port.closed
        assert not scale._thread.is_alive()
    finally:
        release_read.set()
        scale.close()


def test_serial_scale_closes_late_opened_link_without_reading() -> None:
    opener_entered = threading.Event()
    release_opener = threading.Event()

    class LatePort:
        def __init__(self) -> None:
            self.in_waiting = 0
            self.read_calls = 0
            self.closed = False

        def read(self, size: int = 1) -> bytes:
            self.read_calls += 1
            return b""

        def close(self) -> None:
            self.closed = True

    port = LatePort()

    def slow_opener(name: str, baud: int) -> LatePort:
        opener_entered.set()
        release_opener.wait(timeout=5.0)
        return port

    scale = SerialScale("COM9", 9600, opener=slow_opener)
    try:
        assert opener_entered.wait(timeout=5.0)
        closer = threading.Thread(target=scale.close)
        closer.start()
        until(lambda: scale._stop.is_set())
        release_opener.set()
        closer.join(timeout=5.0)
        assert not closer.is_alive()
        assert port.closed
        assert port.read_calls == 0
        assert not scale._thread.is_alive()
    finally:
        release_opener.set()
        scale.close()
