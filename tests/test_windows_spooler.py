"""Exercise the Windows transport against a fake spooler, including on Linux."""

from __future__ import annotations

import ctypes
import importlib.util
import sys
from ctypes import wintypes
from types import ModuleType
from unittest.mock import MagicMock

import pytest

from napos import demo
from napos.devices import DeviceError
from napos.devices.drawer import PrinterDrawer
from napos.services.till import open_demo

INVALID_PARAMETER = 87
INSUFFICIENT_BUFFER = 122
RPC_UNAVAILABLE = 1722
PAUSED = 0x1
DELETING = 0x4
PRINTER_OFFLINE = 0x20
PRINTED = 0x80
DELETED = 0x100
WORK_OFFLINE = 0x00000400
LOCAL_PRINTER = 0x00000040
ENABLE_BIDI = 0x00000800


def report_printer(
    driver: ModuleType, api: MagicMock, last_error: MagicMock, *, status: int = 0, attributes: int = 0
) -> None:
    previous_error: list[object] = []

    def get_printer(handle: object, level: int, buffer: object, size: int, needed: object) -> bool:
        assert level == 2
        required = ctypes.sizeof(driver._PrinterInfo2)
        if buffer is None or size < required:
            if not previous_error:
                previous_error.append(last_error.return_value)
            ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = required
            last_error.return_value = INSUFFICIENT_BUFFER
            return False
        if previous_error:
            last_error.return_value = previous_error.pop()
        info = driver._PrinterInfo2.from_buffer(buffer)
        info.status = status
        info.attributes = attributes
        return True

    api.GetPrinterW.side_effect = get_printer


@pytest.fixture
def spooler(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, MagicMock, MagicMock]:
    api = MagicMock()
    last_error = MagicMock()
    # Load a separate copy of the Windows branch with the DLL calls replaced.
    spec = importlib.util.find_spec("napos.devices.transport")
    assert spec is not None and spec.loader is not None
    driver = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: api, raising=False)
        patch.setattr(sys, "platform", "win32")
        spec.loader.exec_module(driver)
    monkeypatch.setattr(ctypes, "get_last_error", last_error, raising=False)
    report_printer(driver, api, last_error)
    api.StartDocPrinterW.return_value = 123

    def write(handle: object, data: bytes, size: int, written: object) -> bool:
        ctypes.cast(written, ctypes.POINTER(wintypes.DWORD)).contents.value = size
        return True

    api.WritePrinter.side_effect = write
    api.SetJobW.return_value = True
    return driver, api, last_error


def report_job(driver: ModuleType, api: MagicMock, last_error: MagicMock, status: int) -> None:
    def get_job(handle: object, job: int, level: int, buffer: object, size: int, needed: object) -> bool:
        if buffer is None:
            ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = ctypes.sizeof(driver._JobInfo)
            last_error.return_value = INSUFFICIENT_BUFFER
            return False
        driver._JobInfo.from_buffer(buffer).status = status
        return True

    api.GetJobW.side_effect = get_job


@pytest.mark.parametrize("probe_succeeds", [False, True])
def test_a_spooler_query_error_is_not_success(spooler: tuple[ModuleType, MagicMock, MagicMock], probe_succeeds: bool):
    driver, api, last_error = spooler

    def get_job(handle: object, job: int, level: int, buffer: object, size: int, needed: object) -> bool:
        if probe_succeeds and buffer is None:
            ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = ctypes.sizeof(driver._JobInfo)
            last_error.return_value = INSUFFICIENT_BUFFER
        else:
            last_error.return_value = RPC_UNAVAILABLE
        return False

    api.GetJobW.side_effect = get_job
    with pytest.raises(DeviceError, match="could not check") as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    assert failure.value.code == "printer_status_unknown"
    api.SetJobW.assert_called_once()


def test_a_job_that_leaves_the_queue_is_success(spooler: tuple[ModuleType, MagicMock, MagicMock]) -> None:
    driver, api, last_error = spooler
    api.GetJobW.return_value = False
    last_error.return_value = INVALID_PARAMETER
    driver.WindowsQueue("fake").send(b"receipt")
    api.SetJobW.assert_not_called()


def test_a_retained_printed_job_is_success(spooler: tuple[ModuleType, MagicMock, MagicMock]) -> None:
    driver, api, last_error = spooler
    report_job(driver, api, last_error, PRINTED)
    driver.WindowsQueue("fake").send(b"receipt")
    api.SetJobW.assert_not_called()


@pytest.mark.parametrize("cancelled", [True, False])
def test_a_failed_job_reports_whether_cancellation_was_confirmed(
    spooler: tuple[ModuleType, MagicMock, MagicMock], cancelled: bool
) -> None:
    driver, api, last_error = spooler
    report_job(driver, api, last_error, PRINTER_OFFLINE)
    api.SetJobW.return_value = cancelled
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    api.SetJobW.assert_called_once()
    assert failure.value.code == ("printer_status_unknown" if cancelled else "printer_cancel_unconfirmed")
    if not cancelled:
        assert "may still run" in str(failure.value)


def test_a_drawer_job_delayed_opening_the_queue_does_not_submit_bytes(
    spooler: tuple[ModuleType, MagicMock, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    driver, api, _ = spooler
    clock = [0.0]

    def open_queue(*args: object) -> bool:
        clock[0] = 2.0
        return True

    monkeypatch.setattr(driver, "monotonic", lambda: clock[0])
    api.OpenPrinterW.side_effect = open_queue
    queue = driver.WindowsQueue("fake")
    with pytest.raises(DeviceError, match="not taking data"):
        queue.send(b"drawer", deadline=1.0)
    api.GetPrinterW.assert_not_called()
    api.StartDocPrinterW.assert_not_called()
    api.WritePrinter.assert_not_called()
    api.ClosePrinter.assert_called_once()


def test_unknown_spooler_status_warns_the_clerk_before_using_the_key(
    spooler: tuple[ModuleType, MagicMock, MagicMock],
) -> None:
    driver, api, last_error = spooler
    api.GetJobW.return_value = False
    last_error.return_value = RPC_UNAVAILABLE
    till = open_demo(demo.PRODUCTS, demo.TAX, [], demo.people(), drawer=PrinterDrawer(driver.WindowsQueue("fake")))
    try:
        warning = till.saved(cash=True)
        assert "Drawer pulse unconfirmed" in warning
        assert "before using key" in warning
        api.SetJobW.assert_called_once()
    finally:
        till.close()


def test_expiry_during_a_windows_write_withdraws_the_job_before_ending_it(
    spooler: tuple[ModuleType, MagicMock, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    driver, api, _ = spooler
    clock = [0.0]
    write = api.WritePrinter.side_effect

    def slow_write(*args: object) -> bool:
        clock[0] = 2.0
        return write(*args)

    monkeypatch.setattr(driver, "monotonic", lambda: clock[0])
    api.WritePrinter.side_effect = slow_write
    with pytest.raises(DeviceError, match="could not confirm submission"):
        driver.WindowsQueue("fake").send(b"drawer", deadline=1.0)
    api.SetJobW.assert_called_once()
    api.EndDocPrinter.assert_not_called()


def test_a_job_that_finishes_during_the_last_polling_sleep_is_kept(
    spooler: tuple[ModuleType, MagicMock, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    driver, api, last_error = spooler
    clock = [0.0]
    monkeypatch.setattr(driver, "monotonic", lambda: clock[0])
    report_job(driver, api, last_error, 0)

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        report_job(driver, api, last_error, PRINTED)

    monkeypatch.setattr(driver, "sleep", sleep)
    driver.WindowsQueue("fake", wait=0.01).send(b"receipt")
    api.SetJobW.assert_not_called()


@pytest.mark.parametrize("status", [PAUSED, DELETING, DELETED, DELETED | 0x1000])
def test_a_paused_or_deleted_job_fails_immediately(
    spooler: tuple[ModuleType, MagicMock, MagicMock], status: int
) -> None:
    driver, api, last_error = spooler
    report_job(driver, api, last_error, status)
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    assert failure.value.code == "printer_status_unknown"
    assert api.GetJobW.call_count == 2
    api.SetJobW.assert_called_once()


@pytest.mark.parametrize("status", [PRINTED | DELETING, PRINTED | DELETED])
def test_a_printed_job_being_removed_is_still_success(
    spooler: tuple[ModuleType, MagicMock, MagicMock], status: int
) -> None:
    driver, api, last_error = spooler
    report_job(driver, api, last_error, status)
    driver.WindowsQueue("fake").send(b"receipt")
    api.SetJobW.assert_not_called()


def test_cancelling_a_job_that_already_left_the_queue_reports_uncertain_delivery(
    spooler: tuple[ModuleType, MagicMock, MagicMock],
) -> None:
    driver, api, last_error = spooler
    report_job(driver, api, last_error, DELETING)

    def delete_job(*args: object) -> bool:
        last_error.return_value = INVALID_PARAMETER
        return False

    api.SetJobW.side_effect = delete_job
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    api.SetJobW.assert_called_once()
    assert failure.value.code == "printer_cancel_unconfirmed"


@pytest.mark.parametrize(
    "flags",
    [
        1,
        2,
        4,
        8,
        0x10,
        0x20,
        0x40,
        0x80,
        0x800,
        0x1000,
        0x40000,
        0x100000,
        0x400000,
        0x02000000,
        0x02000400,
        0x80000000,
    ],
)
def test_unready_printer_never_starts_a_job(spooler, flags) -> None:
    driver, api, last_error = spooler
    report_printer(driver, api, last_error, status=flags)
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    expected_code = "printer_paper" if flags & (0x10 | 0x20) else "printer_offline"
    assert failure.value.code == expected_code
    api.StartDocPrinterW.assert_not_called()
    api.ClosePrinter.assert_called_once()


@pytest.mark.parametrize("flags", [0, 0x400, 0x20000, 0x1000000])
def test_available_windows_queues_accept_jobs(spooler, flags) -> None:
    driver, api, last_error = spooler
    report_printer(driver, api, last_error, status=flags)
    report_job(driver, api, last_error, PRINTED)
    driver.WindowsQueue("fake").send(b"receipt")
    api.StartDocPrinterW.assert_called_once()


@pytest.mark.parametrize("attributes", [WORK_OFFLINE, WORK_OFFLINE | LOCAL_PRINTER | ENABLE_BIDI])
def test_work_offline_printer_fails_immediately_without_spooling(
    spooler: tuple[ModuleType, MagicMock, MagicMock], attributes: int
) -> None:
    driver, api, last_error = spooler
    report_printer(driver, api, last_error, status=0, attributes=attributes)
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    assert failure.value.code == "printer_offline"
    api.StartDocPrinterW.assert_not_called()
    api.WritePrinter.assert_not_called()
    api.ClosePrinter.assert_called_once()


@pytest.mark.parametrize("attributes", [0, LOCAL_PRINTER, LOCAL_PRINTER | ENABLE_BIDI])
def test_online_printer_attributes_without_work_offline_accept_jobs(
    spooler: tuple[ModuleType, MagicMock, MagicMock], attributes: int
) -> None:
    driver, api, last_error = spooler
    report_printer(driver, api, last_error, status=0, attributes=attributes)
    report_job(driver, api, last_error, PRINTED)
    driver.WindowsQueue("fake").send(b"receipt")
    api.StartDocPrinterW.assert_called_once()


@pytest.mark.parametrize("probe_succeeds", [False, True])
def test_get_printer_failure_raises_printer_status(
    spooler: tuple[ModuleType, MagicMock, MagicMock], probe_succeeds: bool
) -> None:
    driver, api, last_error = spooler

    def get_printer(handle: object, level: int, buffer: object, size: int, needed: object) -> bool:
        if probe_succeeds and buffer is None:
            ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = ctypes.sizeof(driver._PrinterInfo2)
            last_error.return_value = INSUFFICIENT_BUFFER
        else:
            last_error.return_value = RPC_UNAVAILABLE
        return False

    api.GetPrinterW.side_effect = get_printer
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    assert failure.value.code == "printer_status"
    api.StartDocPrinterW.assert_not_called()
    api.ClosePrinter.assert_called_once()


def test_get_printer_undersized_buffer_raises_printer_status(
    spooler: tuple[ModuleType, MagicMock, MagicMock],
) -> None:
    driver, api, last_error = spooler

    def get_printer(handle: object, level: int, buffer: object, size: int, needed: object) -> bool:
        ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = ctypes.sizeof(driver._PrinterInfo2) - 1
        last_error.return_value = INSUFFICIENT_BUFFER
        return False

    api.GetPrinterW.side_effect = get_printer
    with pytest.raises(DeviceError) as failure:
        driver.WindowsQueue("fake").send(b"receipt")
    assert failure.value.code == "printer_status"
    api.StartDocPrinterW.assert_not_called()
    api.ClosePrinter.assert_called_once()


def test_get_printer_retries_when_buffer_grows_between_calls(
    spooler: tuple[ModuleType, MagicMock, MagicMock],
) -> None:
    driver, api, last_error = spooler
    base_size = ctypes.sizeof(driver._PrinterInfo2)
    grown_size = base_size + 64
    calls = 0

    def get_printer(handle: object, level: int, buffer: object, size: int, needed: object) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = base_size
            last_error.return_value = INSUFFICIENT_BUFFER
            return False
        if calls == 2:
            ctypes.cast(needed, ctypes.POINTER(wintypes.DWORD)).contents.value = grown_size
            last_error.return_value = INSUFFICIENT_BUFFER
            return False
        assert size == grown_size
        info = driver._PrinterInfo2.from_buffer(buffer)
        info.status = 0
        info.attributes = LOCAL_PRINTER
        return True

    api.GetPrinterW.side_effect = get_printer
    report_job(driver, api, last_error, PRINTED)
    driver.WindowsQueue("fake").send(b"receipt")
    assert calls == 3
    api.StartDocPrinterW.assert_called_once()
