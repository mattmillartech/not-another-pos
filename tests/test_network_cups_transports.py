"""Unit tests for CupsQueue, Tcp9100Transport, TCP normalization, routing, and CUPS discovery."""

from __future__ import annotations

import errno
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from napos.devices import DeviceError, escpos, transport
from napos.devices.hardware import Hardware
from napos.devices.transport import (
    CupsQueue,
    DeviceFile,
    Tcp9100Transport,
    list_printers,
    normalize_tcp_printer,
    transport_for,
)
from napos.domain.devices import DeviceSettings

_READY_DLE_EOT = (b"\x12", b"\x12", b"\x12", b"\x12")


class FakeSocket:
    """In-memory socket stand-in with configurable connect, partial writes, recv replies, and failure injection."""

    def __init__(
        self,
        *,
        chunk_size: int | None = None,
        connect_error: Exception | None = None,
        connect_delay: float = 0.0,
        fail_on_send_call: int | None = None,
        send_error: Exception | None = None,
        zero_on_send_call: int | None = None,
        shutdown_error: Exception | None = None,
        recv_chunks: list[bytes] | tuple[bytes, ...] | None = _READY_DLE_EOT,
        recv_error: Exception | None = None,
        block_send: threading.Event | None = None,
        send_started: threading.Event | None = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.connect_error = connect_error
        self.connect_delay = connect_delay
        self.fail_on_send_call = fail_on_send_call
        self.send_error = send_error
        self.zero_on_send_call = zero_on_send_call
        self.shutdown_error = shutdown_error
        self.recv_chunks = list(recv_chunks) if recv_chunks is not None else []
        self.recv_error = recv_error
        self.block_send = block_send
        self.send_started = send_started
        self.connected_address: Any = None
        self.sent = bytearray()
        self.send_calls = 0
        self.recv_calls = 0
        self.timeouts: list[float | None] = []
        self.sockopts: list[tuple[int, int, int]] = []
        self.shutdown_how: list[int] = []
        self.closed = False

    def connect(self, address: Any) -> None:
        self.connected_address = address
        if self.connect_delay > 0:
            time.sleep(self.connect_delay)
        if self.connect_error is not None:
            raise self.connect_error

    def setsockopt(self, level: int, optname: int, value: int) -> None:
        self.sockopts.append((level, optname, value))

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)

    def send(self, data: memoryview | bytes) -> int:
        self.send_calls += 1
        if self.send_started is not None:
            self.send_started.set()
        if self.block_send is not None:
            self.block_send.wait(timeout=5.0)
        if self.fail_on_send_call == self.send_calls and self.send_error is not None:
            raise self.send_error
        if self.zero_on_send_call == self.send_calls:
            return 0
        raw = bytes(data)
        take = len(raw) if self.chunk_size is None else min(len(raw), self.chunk_size)
        self.sent.extend(raw[:take])
        return take

    def recv(self, size: int) -> bytes:
        self.recv_calls += 1
        if self.recv_error is not None:
            raise self.recv_error
        if not self.recv_chunks:
            return b""
        return self.recv_chunks.pop(0)[:size]

    def shutdown(self, how: int) -> None:
        self.shutdown_how.append(how)
        if self.shutdown_error is not None:
            raise self.shutdown_error

    def close(self) -> None:
        self.closed = True


def _completed_lpstat(job_id: str, alerts: str = "job-completed-successfully") -> str:
    return f"{job_id} user 1024 Mon 01 Jan 2026\n\tAlerts: {alerts}\n"


class FakePopen:
    """In-memory subprocess.Popen stand-in for `lp`."""

    def __init__(
        self,
        *,
        stdout: bytes = b"request id is receipt-42 (0 file(s))\n",
        stderr: bytes = b"",
        returncode: int = 0,
        timeout_on_communicate: bool = False,
        timeout_stdout: bytes | None = None,
        timeout_on_drain: bool = False,
        block_communicate: threading.Event | None = None,
        communicate_started: threading.Event | None = None,
    ) -> None:
        self.stdout_bytes = stdout
        self.stderr_bytes = stderr
        self.returncode = returncode
        self.timeout_on_communicate = timeout_on_communicate
        self.timeout_stdout = timeout_stdout
        self.timeout_on_drain = timeout_on_drain
        self.block_communicate = block_communicate
        self.communicate_started = communicate_started
        self.received_input: bytes | None = None
        self.killed = False

    def communicate(self, input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.received_input = input
        if self.communicate_started is not None:
            self.communicate_started.set()
        if self.block_communicate is not None:
            self.block_communicate.wait(timeout=5.0)
        if self.timeout_on_communicate and not self.killed:
            raise subprocess.TimeoutExpired(["lp"], timeout or 0.0, output=self.timeout_stdout)
        if self.killed and self.timeout_on_drain:
            raise subprocess.TimeoutExpired(["lp"], timeout or 0.0)
        return self.stdout_bytes, self.stderr_bytes

    def kill(self) -> None:
        self.killed = True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("192.0.2.10", "tcp://192.0.2.10:9100"),
        ("  192.0.2.10:9101  ", "tcp://192.0.2.10:9101"),
        ("tcp://192.0.2.10", "tcp://192.0.2.10:9100"),
        ("TCP://192.0.2.10:9100", "tcp://192.0.2.10:9100"),
        ("Receipt-Printer.Local", "tcp://receipt-printer.local:9100"),
        ("printer1:9102", "tcp://printer1:9102"),
        ("[::1]", "tcp://[::1]:9100"),
        ("[::1]:9101", "tcp://[::1]:9101"),
        ("tcp://[2001:db8::1]:9100", "tcp://[2001:db8::1]:9100"),
        ("2001:db8::1", "tcp://[2001:db8::1]:9100"),
    ],
)
def test_normalize_tcp_printer_valid(raw: str, expected: str) -> None:
    assert normalize_tcp_printer(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "http://192.0.2.10:9100",
        "cups:receipt",
        "192.0.2.10:0",
        "192.0.2.10:65536",
        "192.0.2.10:abc",
        "192.0.2.10:",
        "192.0.2.10/path",
        "192.0.2.10?x=1",
        "user@192.0.2.10:9100",
        "192.0.2.10 9100",
        "-badhost",
        "bad..host",
        "[192.0.2.10]:9100",
        "[::1",
        "192.0.2.10\n",
        "192.168.1.010",
        "192.168.1.010:9100",
        "010.0.0.1",
        "192.168.001.10",
        "0x7f000001",
        "0x7f.0.0.1",
        "192.168.1.0x10",
        "127.1",
        "192.168.1",
        "2130706433",
        "192.168.1.256",
        "0x10",
    ],
)
def test_normalize_tcp_printer_rejects_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_tcp_printer(raw)


@pytest.mark.parametrize(
    "host",
    [
        "192.168.1.010",
        "010.0.0.1",
        "0x7f000001",
        "192.168.1.0x10",
        "127.1",
        "192.168.1",
        "2130706433",
        "192.168.1.256",
    ],
)
def test_tcp9100_rejects_ambiguous_numeric_hosts_without_dns_lookup(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    def fail_if_called(*args: Any, **kwargs: Any) -> list[Any]:
        raise AssertionError(f"getaddrinfo should not be called for ambiguous numeric host {host!r}")

    monkeypatch.setattr(socket, "getaddrinfo", fail_if_called)
    printer = Tcp9100Transport(f"tcp://{host}:9100")

    with pytest.raises(DeviceError) as exc_info:
        printer.send(b"receipt")
    assert exc_info.value.code == "printer_invalid"

    readiness = printer.probe()
    assert readiness.state == "offline"


def test_transport_for_routes_tcp_cups_and_local_by_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(transport_for("tcp://192.0.2.10:9100"), Tcp9100Transport)
    assert isinstance(transport_for("TCP://192.0.2.10:9100"), Tcp9100Transport)
    cups = transport_for("cups:receipt")
    assert isinstance(cups, CupsQueue)
    assert cups.queue == "receipt"
    assert isinstance(transport_for("/dev/usb/lp0"), DeviceFile)

    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(transport_for("tcp://192.0.2.10:9100"), Tcp9100Transport)
    if hasattr(transport, "WindowsQueue"):
        assert isinstance(transport_for("Receipt Printer"), transport.WindowsQueue)


@pytest.mark.skipif(sys.platform == "win32", reason="Linux printer discovery")
def test_list_printers_combines_usb_and_cups_and_skips_missing_lpstat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    lp0 = usb / "lp0"
    lp0.write_bytes(b"")
    monkeypatch.setattr(transport, "_DEV_DIR", tmp_path)

    def fake_lpstat(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args == ["lpstat", "-p"]
        assert kwargs.get("shell") in (None, False)
        return subprocess.CompletedProcess(
            args,
            0,
            stdout=(
                "printer receipt_front is idle.  enabled since Mon 01 Jan 2026\n"
                "printer kitchen-1 now printing kitchen-1-5.\n"
                "printer -invalid-flag is idle.\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_lpstat)
    assert list_printers() == sorted([str(lp0), "cups:kitchen-1", "cups:receipt_front"])

    def missing_lpstat(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("lpstat")

    monkeypatch.setattr(subprocess, "run", missing_lpstat)
    assert list_printers() == [str(lp0)]

    def timed_out_lpstat(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(args, 2.0)

    monkeypatch.setattr(subprocess, "run", timed_out_lpstat)
    assert list_printers() == [str(lp0)]


def test_tcp9100_normal_delivery_and_partial_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket(chunk_size=3)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)
    Tcp9100Transport("tcp://192.0.2.10:9100").send(b"hello receipt")

    assert sock.connected_address == ("192.0.2.10", 9100)
    assert sock.timeouts and sock.timeouts[0] is not None and sock.timeouts[0] > 0
    assert bytes(sock.sent) == b"hello receipt" + b"".join(escpos.STATUS_QUERIES)
    assert sock.send_calls == 9  # 5 payload chunks (13 bytes in 3-byte chunks) + 4 DLE EOT queries
    assert sock.recv_calls == 4
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1) in sock.sockopts
    assert sock.shutdown_how == [socket.SHUT_WR]
    assert sock.closed


@pytest.mark.parametrize(
    ("recv_chunks", "recv_error"),
    [
        ([], None),  # peer closed without bidirectional status reply
        (None, TimeoutError("timed out")),  # unidirectional printer never answers DLE EOT
        ([b"\xff"], None),  # invalid non-ESC/POS framing byte
        ([b"\x12", b"\x12"], None),  # partial status reply cannot confirm readiness
        ([b"\x1a", b"\x12", b"\x12", b"\x12"], None),  # printer reports offline
        ([b"\x12", b"\x32", b"\x12", b"\x12"], None),  # printer reports paper out
        ([b"\x12", b"\x16", b"\x12", b"\x12"], None),  # printer reports cover open
    ],
)
def test_tcp9100_unconfirmed_without_ready_status_reply(
    monkeypatch: pytest.MonkeyPatch,
    recv_chunks: list[bytes] | None,
    recv_error: Exception | None,
) -> None:
    sock = FakeSocket(recv_chunks=recv_chunks, recv_error=recv_error)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://192.0.2.10:9100").send(b"hello receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert bytes(sock.sent).startswith(b"hello receipt")
    assert sock.shutdown_how == [socket.SHUT_WR]
    assert sock.closed


def test_tcp9100_confirmation_bounds_timeout_to_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket(recv_error=TimeoutError("timed out"))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://192.0.2.10:9100", wait=0.04).send(b"hi")
    assert exc_info.value.code == "printer_status_unknown"
    assert all(timeout is not None and timeout <= 0.05 for timeout in sock.timeouts)
    assert sock.closed


def test_tcp9100_empty_payload_connects_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket()
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)
    Tcp9100Transport("tcp://192.0.2.10:9100").send(b"")
    assert sock.send_calls == 0
    assert sock.closed


@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (ConnectionRefusedError("refused"), "printer_refused"),
        (TimeoutError("timed out"), "printer_timeout"),
        (OSError("network unreachable"), "printer_unreachable"),
    ],
)
def test_tcp9100_maps_connection_errors(monkeypatch: pytest.MonkeyPatch, exc: Exception, expected_code: str) -> None:
    sock = FakeSocket(connect_error=exc)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)
    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://192.0.2.10:9100").send(b"receipt")
    assert exc_info.value.code == expected_code
    assert sock.closed


def test_tcp9100_maps_dns_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_dns(*args: Any, **kwargs: Any) -> list[Any]:
        raise socket.gaierror("name not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail_dns)
    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://printer.invalid:9100").send(b"receipt")
    assert exc_info.value.code == "printer_dns"


def test_tcp9100_slow_dns_is_bounded_and_releases_lock_for_send_and_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    release_dns = threading.Event()

    def slow_dns(*args: Any, **kwargs: Any) -> list[Any]:
        release_dns.wait(timeout=5.0)
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.10", 9100))]

    monkeypatch.setattr(socket, "getaddrinfo", slow_dns)
    printer = Tcp9100Transport("tcp://slow-dns.example:9100", wait=0.05)
    try:
        start = time.monotonic()
        with pytest.raises(DeviceError) as exc_info:
            printer.send(b"receipt")
        assert exc_info.value.code == "printer_timeout"
        assert time.monotonic() - start < 0.5
        assert printer._one_at_a_time.acquire(blocking=False)
        printer._one_at_a_time.release()

        start = time.monotonic()
        readiness = printer.probe()
        assert readiness.state == "offline"
        assert "did not answer" in readiness.message.lower()
        assert time.monotonic() - start < 0.5
        assert printer._one_at_a_time.acquire(blocking=False)
        printer._one_at_a_time.release()
    finally:
        release_dns.set()


def test_tcp9100_multi_address_connect_respects_aggregate_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    addrs = [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2001:db8::1", 9100, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.10", 9100)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.11", 9100)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: addrs)

    created: list[FakeSocket] = []

    def make_slow_sock(*args: Any, **kwargs: Any) -> FakeSocket:
        sock = FakeSocket(connect_delay=0.035, connect_error=OSError("unreachable"))
        created.append(sock)
        return sock

    monkeypatch.setattr(socket, "socket", make_slow_sock)
    start = time.monotonic()
    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://multi.example:9100", wait=0.05).send(b"receipt")
    assert exc_info.value.code == "printer_timeout"
    assert time.monotonic() - start < 0.4
    assert len(created) <= 2
    assert all(s.closed for s in created)

    # Probe also respects aggregate deadline across multiple addresses.
    created.clear()
    start = time.monotonic()
    readiness = Tcp9100Transport("tcp://multi.example:9100", wait=0.05).probe()
    assert readiness.state == "offline"
    assert "did not answer" in readiness.message.lower()
    assert time.monotonic() - start < 0.4
    assert len(created) <= 2

    # When the first address fails fast, the second address succeeds within the deadline.
    attempts = [
        FakeSocket(connect_error=ConnectionRefusedError("v6 refused")),
        FakeSocket(),
    ]
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: attempts.pop(0))
    Tcp9100Transport("tcp://multi.example:9100", wait=0.5).send(b"hello")


def test_tcp9100_socket_creation_failure_falls_back_to_next_address(monkeypatch: pytest.MonkeyPatch) -> None:
    addrs = [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2001:db8::1", 9100, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.10", 9100)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: addrs)

    created: list[FakeSocket] = []

    def make_sock(family: int, *args: Any, **kwargs: Any) -> FakeSocket:
        if family == socket.AF_INET6:
            raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
        sock = FakeSocket()
        created.append(sock)
        return sock

    monkeypatch.setattr(socket, "socket", make_sock)

    Tcp9100Transport("tcp://dualstack.example:9100", wait=0.5).send(b"hello")
    assert len(created) == 1
    assert created[0].connected_address == ("192.0.2.10", 9100)
    assert created[0].closed

    readiness = Tcp9100Transport("tcp://dualstack.example:9100", wait=0.5).probe()
    assert readiness.state == "ready"
    assert len(created) == 2
    assert created[1].connected_address == ("192.0.2.10", 9100)
    assert created[1].closed


def test_tcp9100_enotconn_on_shutdown_after_send_raises_status_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket(shutdown_error=OSError(errno.ENOTCONN, "Transport endpoint is not connected"))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://192.0.2.10:9100").send(b"hello receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert sock.closed


def test_tcp9100_invalid_address_raises_printer_invalid() -> None:
    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://bad host:99999").send(b"receipt")
    assert exc_info.value.code == "printer_invalid"


def test_tcp9100_timeout_after_partial_write_raises_status_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket(chunk_size=4, fail_on_send_call=2, send_error=TimeoutError("stalled"))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://192.0.2.10:9100").send(b"hello receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert sock.closed


def test_tcp9100_timeout_before_any_bytes_sent_raises_printer_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket(fail_on_send_call=1, send_error=TimeoutError("stalled"))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    with pytest.raises(DeviceError) as exc_info:
        Tcp9100Transport("tcp://192.0.2.10:9100").send(b"hello receipt")
    assert exc_info.value.code == "printer_timeout"
    assert sock.closed


def test_tcp9100_serializes_concurrent_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    sock = FakeSocket(block_send=release, send_started=started)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    shared = Tcp9100Transport("tcp://192.0.2.10:9100")
    first = threading.Thread(target=shared.send, args=(b"first",))
    first.start()
    try:
        assert started.wait(timeout=5.0)
        with pytest.raises(DeviceError) as exc_info:
            shared.send(b"second", deadline=time.monotonic() + 0.03)
        assert exc_info.value.code == "printer_busy"
    finally:
        release.set()
        first.join(timeout=5.0)


def test_cups_normal_delivery_and_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    run_calls: list[list[str]] = []
    popen_calls: list[list[str]] = []
    poll_count = 0
    fake_proc = FakePopen(stdout=b"request id is receipt-42 (0 file(s))\n")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal poll_count
        assert kwargs.get("shell") in (None, False)
        run_calls.append(args)
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[:2] == ["lpstat", "-o"]:
            poll_count += 1
            out = "receipt-42 user 1024 Mon 01 Jan 2026\n" if poll_count == 1 else ""
            return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")
        if args == ["lpstat", "-W", "completed", "-l", "-o", "receipt"]:
            return subprocess.CompletedProcess(args, 0, stdout=_completed_lpstat("receipt-42"), stderr="")
        raise AssertionError(f"unexpected subprocess.run: {args}")

    def fake_popen(args: list[str], **kwargs: Any) -> FakePopen:
        assert kwargs.get("shell") in (None, False)
        popen_calls.append(args)
        return fake_proc

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(transport, "LOOK_EVERY", 0.001)

    CupsQueue("cups:receipt").send(b"\x1b@Hello\n")
    assert run_calls[:2] == [["lpstat", "-p", "receipt"], ["lpstat", "-a", "receipt"]]
    assert run_calls[-1] == ["lpstat", "-W", "completed", "-l", "-o", "receipt"]
    assert popen_calls == [["lp", "-d", "receipt", "-o", "raw"]]
    assert fake_proc.received_input == b"\x1b@Hello\n"
    assert poll_count == 2


def test_cups_missing_job_id_in_lp_output_raises_status_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_proc = FakePopen(stdout=b"submitted without recognizable id\n")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)

    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt").send(b"receipt")
    assert exc_info.value.code == "printer_status_unknown"


@pytest.mark.parametrize(
    ("completed_rc", "completed_stdout"),
    [
        (0, _completed_lpstat("receipt-42", "job-canceled-by-user")),
        (0, _completed_lpstat("receipt-42", "aborted-by-system")),
        (0, _completed_lpstat("receipt-42", "job-completed-with-errors")),
        (0, "receipt-42 user 1024 Mon 01 Jan 2026\n\tqueued for receipt\n"),
        (0, ""),
        (1, ""),
    ],
)
def test_cups_disappeared_job_without_confirmed_completion_raises_status_unknown(
    monkeypatch: pytest.MonkeyPatch,
    completed_rc: int,
    completed_stdout: str,
) -> None:
    fake_proc = FakePopen(stdout=b"request id is receipt-42 (0 file(s))\n")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[:2] == ["lpstat", "-o"]:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        if args == ["lpstat", "-W", "completed", "-l", "-o", "receipt"]:
            return subprocess.CompletedProcess(args, completed_rc, stdout=completed_stdout, stderr="")
        raise AssertionError(f"unexpected subprocess.run: {args}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)

    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt").send(b"receipt")
    assert exc_info.value.code == "printer_status_unknown"


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "expected_code"),
    [
        (1, "", 'lpstat: Invalid destination name in list "receipt".', "printer_missing"),
        (1, "", "lpstat: Permission denied", "printer_permission"),
        (1, "", "lpstat: Scheduler is not running.", "printer_cups_unavailable"),
        (0, "printer receipt disabled since Mon 01 Jan 2026 -\n\treason unknown\n", "", "printer_offline"),
    ],
)
def test_cups_queue_check_errors(
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stdout: str,
    stderr: str,
    expected_code: str,
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr=stderr),
    )
    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt").send(b"receipt")
    assert exc_info.value.code == expected_code


def test_cups_missing_binary_and_invalid_queue_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("lpstat")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt").send(b"receipt")
    assert exc_info.value.code == "printer_cups_unavailable"

    with pytest.raises(DeviceError) as bad_info:
        CupsQueue("cups:-bad-option").send(b"receipt")
    assert bad_info.value.code == "printer_invalid"


def test_cups_lp_timeout_kills_process_and_raises_status_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled: list[list[str]] = []
    fake_proc = FakePopen(stdout=b"", timeout_on_communicate=True)

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "cancel":
            cancelled.append(args)
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)

    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt", wait=0.1).send(b"receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert fake_proc.killed
    assert cancelled == []


@pytest.mark.parametrize(
    ("timeout_stdout", "drain_stdout", "timeout_on_drain", "expected_job_id"),
    [
        (b"request id is receipt-77 (0 file(s))\n", b"", True, "receipt-77"),
        (None, b"request id is receipt-77 (0 file(s))\n", False, "receipt-77"),
        (b"request id is ", b"receipt-77 (0 file(s))\n", False, "receipt-77"),
        (b"request id is receipt-1", b"23 (0 file(s))\n", False, "receipt-123"),
        (b"request id is receipt-1", b"request id is receipt-123 (0 file(s))\n", False, "receipt-123"),
    ],
)
def test_cups_lp_timeout_cancels_emitted_job_id_before_raising_status_unknown(
    monkeypatch: pytest.MonkeyPatch,
    timeout_stdout: bytes | None,
    drain_stdout: bytes,
    timeout_on_drain: bool,
    expected_job_id: str,
) -> None:
    cancelled: list[list[str]] = []
    fake_proc = FakePopen(
        stdout=drain_stdout,
        timeout_on_communicate=True,
        timeout_stdout=timeout_stdout,
        timeout_on_drain=timeout_on_drain,
    )

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[0] == "cancel":
            cancelled.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)

    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt", wait=0.1).send(b"receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert fake_proc.killed
    assert cancelled == [["cancel", expected_job_id]]


@pytest.mark.parametrize(
    ("timeout_stdout", "drain_stdout", "timeout_on_drain"),
    [
        (b"request id is receipt-1", b"", True),
        (b"request id is receipt-1", b"23", False),
        (b"request id is receipt-", b"", True),
        (b"request id is -bad-7 (0 file(s))\n", b"", True),
    ],
)
def test_cups_lp_timeout_does_not_cancel_truncated_or_invalid_job_id(
    monkeypatch: pytest.MonkeyPatch,
    timeout_stdout: bytes | None,
    drain_stdout: bytes,
    timeout_on_drain: bool,
) -> None:
    cancelled: list[list[str]] = []
    fake_proc = FakePopen(
        stdout=drain_stdout,
        timeout_on_communicate=True,
        timeout_stdout=timeout_stdout,
        timeout_on_drain=timeout_on_drain,
    )

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[0] == "cancel":
            cancelled.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)

    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt", wait=0.1).send(b"receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert fake_proc.killed
    assert cancelled == []


def test_cups_poll_timeout_cancels_job_and_raises_status_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled: list[list[str]] = []
    fake_proc = FakePopen(stdout=b"request id is receipt-99 (0 file(s))\n")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[:2] == ["lpstat", "-o"]:
            return subprocess.CompletedProcess(args, 0, stdout="receipt-99 user 128 Mon\n", stderr="")
        if args[0] == "cancel":
            cancelled.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)
    monkeypatch.setattr(transport, "LOOK_EVERY", 0.005)

    with pytest.raises(DeviceError) as exc_info:
        CupsQueue("cups:receipt", wait=0.03).send(b"receipt")
    assert exc_info.value.code == "printer_status_unknown"
    assert cancelled == [["cancel", "receipt-99"]]


def test_cups_serializes_concurrent_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    fake_proc = FakePopen(block_communicate=release, communicate_started=started)

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[:2] == ["lpstat", "-W"]:
            return subprocess.CompletedProcess(args, 0, stdout=_completed_lpstat("receipt-42"), stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: fake_proc)

    shared = CupsQueue("cups:receipt")
    first = threading.Thread(target=shared.send, args=(b"first",))
    first.start()
    try:
        assert started.wait(timeout=5.0)
        with pytest.raises(DeviceError) as exc_info:
            shared.send(b"second", deadline=time.monotonic() + 0.03)
        assert exc_info.value.code == "printer_busy"
    finally:
        release.set()
        first.join(timeout=5.0)


def test_hardware_open_shares_tcp_and_cups_transports_with_drawer(monkeypatch: pytest.MonkeyPatch) -> None:
    # TCP/9100: both printer and drawer share one Tcp9100Transport and send bytes over socket.
    socks: list[FakeSocket] = []

    def make_sock(*args: Any, **kwargs: Any) -> FakeSocket:
        sock = FakeSocket()
        socks.append(sock)
        return sock

    monkeypatch.setattr(socket, "socket", make_sock)
    hw = Hardware()
    tcp_devices = hw.open(DeviceSettings(printer="tcp://192.0.2.10:9100", drawer=True))
    assert tcp_devices.printer is not None and tcp_devices.drawer is not None
    assert tcp_devices.printer._transport is tcp_devices.drawer._transport
    assert isinstance(tcp_devices.printer._transport, Tcp9100Transport)
    tcp_devices.printer.print_receipt(["Test"])
    tcp_devices.drawer.open()
    assert len(socks) == 2
    assert b"Test" in bytes(socks[0].sent)
    assert bytes(socks[1].sent).startswith(escpos.KICK_DRAWER)

    # CUPS on Linux: both printer and drawer share one CupsQueue.
    monkeypatch.setattr(sys, "platform", "linux")
    procs: list[FakePopen] = []

    def fake_cups_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["lpstat", "-p"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args[:2] == ["lpstat", "-a"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        if args[:2] == ["lpstat", "-W"]:
            return subprocess.CompletedProcess(args, 0, stdout=_completed_lpstat("receipt-42"), stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_cups_run)

    def make_proc(args: list[str], **kwargs: Any) -> FakePopen:
        proc = FakePopen()
        procs.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", make_proc)
    cups_devices = hw.open(DeviceSettings(printer="cups:receipt", drawer=True))
    assert cups_devices.printer is not None and cups_devices.drawer is not None
    assert cups_devices.printer._transport is cups_devices.drawer._transport
    assert isinstance(cups_devices.printer._transport, CupsQueue)
    cups_devices.printer.print_receipt(["CUPS Test"])
    cups_devices.drawer.open()
    assert len(procs) == 2
    assert procs[0].received_input is not None and b"CUPS Test" in procs[0].received_input
    assert procs[1].received_input == escpos.KICK_DRAWER


def test_tcp9100_probe_ready_and_fault_states(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket()
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)
    ready = Tcp9100Transport("tcp://192.0.2.10:9100").probe()
    assert ready.state == "ready"
    assert sock.closed
    assert bytes(sock.sent) == b"".join(escpos.STATUS_QUERIES)

    monkeypatch.setattr(
        socket, "socket", lambda *args, **kwargs: FakeSocket(connect_error=ConnectionRefusedError("refused"))
    )
    refused = Tcp9100Transport("tcp://192.0.2.10:9100").probe()
    assert refused.state == "offline"
    assert "refused" in refused.message.lower()

    def fail_dns(*args: Any, **kwargs: Any) -> list[Any]:
        raise socket.gaierror("not found")

    monkeypatch.setattr(socket, "getaddrinfo", fail_dns)
    dns_fail = Tcp9100Transport("tcp://printer.invalid:9100").probe()
    assert dns_fail.state == "offline"
    assert "printer.invalid" in dns_fail.message

    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: FakeSocket(connect_error=TimeoutError("timed out")))
    timed_out = Tcp9100Transport("tcp://192.0.2.10:9100").probe()
    assert timed_out.state == "offline"
    assert "did not answer" in timed_out.message.lower()

    invalid = Tcp9100Transport("http://192.0.2.10:9100").probe()
    assert invalid.state == "offline"

    busy = Tcp9100Transport("tcp://192.0.2.10:9100").probe(deadline=0.0)
    assert busy.state == "busy"


@pytest.mark.parametrize(
    ("recv_chunks", "recv_error", "expected_state", "expected_connected"),
    [
        ([b"\x12", b"\x16", b"\x12", b"\x12"], None, "cover_open", False),
        ([b"\x12", b"\x32", b"\x12", b"\x12"], None, "paper_out", False),
        ([b"\x12", b"\x12", b"\x12", b"\x72"], None, "paper_out", False),
        ([b"\x12", b"\x12", b"\x1a", b"\x12"], None, "offline", False),
        ([b"\x1a", b"\x12", b"\x12", b"\x12"], None, "offline", False),
        ([], None, "unknown", True),
        (None, TimeoutError("timed out"), "unknown", True),
        ([b"\xff"], None, "unknown", True),
        ([b"\x12", b"\x12"], None, "unknown", True),
    ],
)
def test_tcp9100_probe_reports_escpos_faults_and_unknown_readiness(
    monkeypatch: pytest.MonkeyPatch,
    recv_chunks: list[bytes] | None,
    recv_error: Exception | None,
    expected_state: str,
    expected_connected: bool,
) -> None:
    sock = FakeSocket(recv_chunks=recv_chunks, recv_error=recv_error)
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: sock)

    hw = Hardware()
    printer, _drawer = hw.open_printer(DeviceSettings(printer="tcp://192.0.2.10:9100"))
    assert printer is not None
    readiness = printer.refresh_status()
    assert readiness.state == expected_state
    assert printer.readiness == readiness
    assert printer.connected is expected_connected
    assert sock.closed
    assert bytes(sock.sent).startswith(escpos.STATUS_PRINTER)


def test_cups_queue_probe_ready_and_fault_states(monkeypatch: pytest.MonkeyPatch) -> None:
    def ready_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == ["lpstat", "-p", "receipt"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args == ["lpstat", "-a", "receipt"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="receipt accepting requests since Mon 01 Jan 2026\n", stderr=""
            )
        raise AssertionError(f"unexpected subprocess.run: {args}")

    monkeypatch.setattr(subprocess, "run", ready_run)
    assert CupsQueue("cups:receipt").probe().state == "ready"

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 0, stdout="printer receipt disabled since Mon Jan 01 00:00:00 2026 -\n", stderr=""
        ),
    )
    disabled = CupsQueue("cups:receipt").probe()
    assert disabled.state == "offline"
    assert "disabled" in disabled.message.lower()

    def rejecting_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == ["lpstat", "-p", "receipt"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args == ["lpstat", "-a", "receipt"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout="receipt not accepting requests since Mon Jan 01 00:00:00 2026 -\n\treason unknown\n",
                stderr="",
            )
        raise AssertionError(f"unexpected subprocess.run: {args}")

    monkeypatch.setattr(subprocess, "run", rejecting_run)
    rejecting = CupsQueue("cups:receipt").probe()
    assert rejecting.state == "offline"
    assert "not accepting" in rejecting.message.lower()

    def fail_if_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("lp should not be started when queue is rejecting jobs")

    monkeypatch.setattr(subprocess, "Popen", fail_if_popen)
    with pytest.raises(DeviceError) as reject_exc:
        CupsQueue("cups:receipt").send(b"receipt")
    assert reject_exc.value.code == "printer_offline"

    def unconfirmed_accept_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == ["lpstat", "-p", "receipt"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args == ["lpstat", "-a", "receipt"]:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {args}")

    monkeypatch.setattr(subprocess, "run", unconfirmed_accept_run)
    assert CupsQueue("cups:receipt").probe().state == "offline"

    timeouts: list[float] = []

    def timed_out_accept_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        if args == ["lpstat", "-p", "receipt"]:
            return subprocess.CompletedProcess(args, 0, stdout="printer receipt is idle.\n", stderr="")
        if args == ["lpstat", "-a", "receipt"]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        raise AssertionError(f"unexpected subprocess.run: {args}")

    monkeypatch.setattr(subprocess, "run", timed_out_accept_run)
    timed_out = CupsQueue("cups:receipt", wait=0.05).probe()
    assert timed_out.state == "busy"
    assert len(timeouts) == 2
    assert all(0 < t <= 0.05 for t in timeouts)

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 1, stdout="", stderr='lpstat: Invalid destination name in list "receipt".\n'
        ),
    )
    assert CupsQueue("cups:receipt").probe().state == "missing"

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 1, stdout="", stderr="Permission denied\n"),
    )
    assert CupsQueue("cups:receipt").probe().state == "permission_denied"

    assert CupsQueue("cups:-bad").probe().state == "offline"
    assert CupsQueue("cups:receipt").probe(deadline=0.0).state == "busy"
