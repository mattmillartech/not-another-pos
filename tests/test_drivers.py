"""The real drivers, against stand-ins for the printer's device file and the serial port."""

from __future__ import annotations

import sys
import time
from functools import reduce
from operator import xor
from pathlib import Path

import pytest
import serial

from napos.devices import DeviceError, escpos
from napos.devices.drawer import PrinterDrawer
from napos.devices.hardware import Hardware
from napos.devices.printer import EscposPrinter
from napos.devices.serial_scale import SerialScale, reading_of, take_frames
from napos.devices.transport import DeviceFile, transport_for
from napos.domain.devices import DeviceSettings
from napos.domain.scale import check_reading


def frame(weight: str = "01.250", status: str = "S", sign: str = " ", unit: str = "kg") -> bytes:
    body = f"{status}{sign}{weight}{unit}".encode("ascii")
    return b"\x01\x02" + body + bytes((reduce(xor, body),)) + b"\x03\x04"


class Sink:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[bytes] = []
        self.fail = fail

    def send(self, data: bytes) -> None:
        if self.fail:
            raise DeviceError("The printer did not take the job.", code="printer_failed")
        self.sent.append(data)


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
