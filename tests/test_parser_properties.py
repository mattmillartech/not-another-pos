"""Hypothesis property tests for hardware and MCP protocol parsers.

Covers serial_scale.py (reading_of, take_frames), escpos.py (plain, lay_out, receipt),
scanner.py (KeyboardScanner), and agent/sdk.py (BoundedInput framing and ID extraction).
"""

from __future__ import annotations

import json
from functools import reduce
from operator import xor

import anyio
import pytest
from hypothesis import given
from hypothesis import strategies as st

from napos.devices.escpos import FEED_AND_CUT, RESET, TABLE_437, lay_out, plain, receipt
from napos.devices.scanner import KeyboardScanner
from napos.devices.serial_scale import HEAD, LENGTH, TAIL, UNITS, reading_of, take_frames

# ----- serial_scale.py -----


def _build_scale_frame(status: str, sign: str, digits: str, unit: str) -> bytes:
    body = f"{status}{sign}{digits:>6}{unit:<2}".encode("ascii")
    assert len(body) == 10
    checksum = bytes((reduce(xor, body),))
    return HEAD + body + checksum + TAIL


@given(raw=st.binary(max_size=64))
def test_reading_of_arbitrary_bytes_never_crashes(raw: bytes) -> None:
    result = reading_of(raw, at=100.0)
    if result is not None:
        assert result.unit in UNITS
        assert result.at == 100.0


@given(
    status=st.sampled_from(["S", "U"]),
    sign=st.sampled_from([" ", "-"]),
    thousandths=st.integers(min_value=0, max_value=99_999),
    unit=st.sampled_from(UNITS),
)
def test_reading_of_valid_frame_round_trips(status: str, sign: str, thousandths: int, unit: str) -> None:
    whole, frac = divmod(thousandths, 1000)
    digits = f"{whole}.{frac:03d}"
    frame = _build_scale_frame(status, sign, digits, unit)
    reading = reading_of(frame, at=42.5)
    assert reading is not None
    expected_weight = -thousandths if sign == "-" else thousandths
    assert reading.weight == expected_weight
    assert reading.unit == unit
    assert reading.stable == (status == "S")
    assert not reading.overloaded
    assert reading.at == 42.5


@given(
    thousandths=st.integers(min_value=0, max_value=99_999),
    unit=st.sampled_from(UNITS),
    flip_index=st.integers(min_value=0, max_value=LENGTH - 1),
    flip_mask=st.integers(min_value=1, max_value=255),
)
def test_reading_of_rejects_any_single_byte_corruption(
    thousandths: int, unit: str, flip_index: int, flip_mask: int
) -> None:
    whole, frac = divmod(thousandths, 1000)
    frame = bytearray(_build_scale_frame("S", " ", f"{whole}.{frac:03d}", unit))
    frame[flip_index] ^= flip_mask
    assert reading_of(bytes(frame), at=1.0) is None


@given(
    unit=st.sampled_from(UNITS),
    status=st.sampled_from(["S", "U"]),
)
def test_reading_of_overload_frame(unit: str, status: str) -> None:
    frame = _build_scale_frame(status, "F", "00.000", unit)
    reading = reading_of(frame, at=7.0)
    assert reading is not None
    assert reading.overloaded
    assert reading.weight == 0
    assert not reading.stable
    assert reading.unit == unit


@given(buf=st.binary(max_size=256))
def test_take_frames_arbitrary_bytes_keeps_remainder_bounded(buf: bytes) -> None:
    _, remainder = take_frames(buf, at=10.0)
    assert len(remainder) < LENGTH


@given(
    weights=st.lists(st.integers(min_value=0, max_value=99_999), min_size=1, max_size=5),
    noise=st.lists(st.binary(max_size=10), min_size=2, max_size=6),
    chunk_size=st.integers(min_value=1, max_value=20),
)
def test_take_frames_chunked_stream_matches_whole_stream(
    weights: list[int], noise: list[bytes], chunk_size: int
) -> None:
    parts: list[bytes] = []
    for idx, weight in enumerate(weights):
        if idx < len(noise):
            parts.append(noise[idx].replace(HEAD, b"\x00\x00"))
        whole, frac = divmod(weight, 1000)
        parts.append(_build_scale_frame("S", " ", f"{whole}.{frac:03d}", "kg"))
    parts.append(noise[-1].replace(HEAD, b"\x00\x00"))
    stream = b"".join(parts)

    whole_reading, _ = take_frames(stream, at=5.0)
    assert whole_reading is not None
    assert whole_reading.weight == weights[-1]

    waiting = b""
    latest = None
    for offset in range(0, len(stream), chunk_size):
        waiting += stream[offset : offset + chunk_size]
        reading, waiting = take_frames(waiting, at=5.0)
        latest = reading or latest
    assert latest == whole_reading


# ----- escpos.py -----


@given(text=st.text(max_size=200))
def test_plain_always_returns_printable_cp437(text: str) -> None:
    cleaned = plain(text)
    assert all(ch.isprintable() for ch in cleaned)
    cleaned.encode("cp437")


@given(
    line=st.text(max_size=200),
    columns=st.integers(min_value=1, max_value=80),
)
def test_lay_out_respects_column_width_and_encoding(line: str, columns: int) -> None:
    rows = lay_out(line, columns)
    assert len(rows) >= 1
    for row in rows:
        assert len(row) <= columns
        row.encode("cp437")


@given(
    lines=st.lists(st.text(max_size=80), max_size=15),
    columns=st.integers(min_value=8, max_value=64),
)
def test_receipt_always_has_escpos_framing(lines: list[str], columns: int) -> None:
    payload = receipt(lines, columns)
    assert payload.startswith(RESET + TABLE_437)
    assert payload.endswith(FEED_AND_CUT)


# ----- scanner.py -----


@given(
    events=st.lists(
        st.tuples(
            st.one_of(
                st.text(min_size=0, max_size=2),
                st.sampled_from(["\r", "\n", "\t", "\x00", "\x1b"]),
            ),
            st.integers(min_value=0, max_value=400),
            st.booleans(),
        ),
        max_size=80,
    )
)
def test_keyboard_scanner_arbitrary_events_only_emit_valid_codes(
    events: list[tuple[str, int, bool]],
) -> None:
    scanner = KeyboardScanner()
    emitted: list[str] = []
    scanner.subscribe(emitted.append)
    clock = 1000
    for text, delta, repeated in events:
        clock += delta
        fired = scanner.key(text, clock, repeated=repeated)
        if fired:
            assert emitted
            code = emitted[-1]
            assert KeyboardScanner.SHORTEST <= len(code) <= KeyboardScanner.LONGEST
            assert all(ch.isprintable() for ch in code)


@given(
    code=st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126),
        min_size=KeyboardScanner.SHORTEST,
        max_size=KeyboardScanner.LONGEST,
    ),
    gaps=st.lists(st.integers(min_value=0, max_value=KeyboardScanner.GAP), min_size=1, max_size=65),
    terminator=st.sampled_from(["\r", "\n", "\t"]),
)
def test_keyboard_scanner_clean_fast_burst_always_emits_code(code: str, gaps: list[int], terminator: str) -> None:
    scanner = KeyboardScanner()
    emitted: list[str] = []
    scanner.subscribe(emitted.append)
    clock = 1000
    for idx, ch in enumerate(code):
        clock += gaps[idx % len(gaps)]
        assert not scanner.key(ch, clock)
    clock += gaps[-1]
    assert scanner.key(terminator, clock)
    assert emitted == [code]


@given(
    code=st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126),
        min_size=KeyboardScanner.SHORTEST,
        max_size=20,
    ),
    slow_at=st.integers(min_value=1, max_value=19),
    slow_gap=st.integers(min_value=KeyboardScanner.GAP + 1, max_value=KeyboardScanner.SPLIT_GUARD),
)
def test_keyboard_scanner_rejects_burst_with_internal_stall(code: str, slow_at: int, slow_gap: int) -> None:
    idx_stall = slow_at % len(code)
    if idx_stall == 0:
        idx_stall = 1
    scanner = KeyboardScanner()
    emitted: list[str] = []
    scanner.subscribe(emitted.append)
    clock = 1000
    for idx, ch in enumerate(code):
        clock += slow_gap if idx == idx_stall else 10
        scanner.key(ch, clock)
    scanner.key("\r", clock + 10)
    assert emitted == []


# ----- agent/sdk.py (optional agent extra) -----


@given(
    payload=st.binary(max_size=512).filter(lambda b: b"\n" not in b),
)
def test_bounded_input_returns_in_bound_lines_verbatim(payload: bytes) -> None:
    pytest.importorskip("mcp")
    from napos.agent.sdk import BoundedInput

    line = payload + b"\n"

    class FakeBoundedInput(BoundedInput):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)

        async def _read(self, limit: int) -> bytes:
            if not self._chunks:
                return b""
            chunk = self._chunks.pop(0)
            return chunk[:limit]

    async def _run() -> str:
        stream = FakeBoundedInput([line])
        return await stream.readline()

    assert anyio.run(_run) == line.decode("utf-8", errors="replace")


@given(
    request_id=st.one_of(
        st.integers(min_value=-(10**12), max_value=10**12),
        st.text(
            alphabet=st.characters(min_codepoint=32, max_codepoint=126, exclude_characters='"\\'),
            min_size=0,
            max_size=64,
        ),
    ),
    id_first=st.booleans(),
    nested_id=st.integers(min_value=1, max_value=999),
)
def test_bounded_input_refuses_oversized_frame_and_extracts_top_level_id(
    request_id: int | str,
    id_first: bool,
    nested_id: int,
) -> None:
    pytest.importorskip("mcp")
    from mcp import types

    from napos.agent.sdk import MAX_FRAME, BoundedInput

    padding = "x" * (MAX_FRAME + 256)
    id_json = json.dumps(request_id)
    if id_first:
        oversized = (
            f'{{"jsonrpc":"2.0","id":{id_json},"method":"tools/call",'
            f'"params":{{"id":{nested_id},"blob":"{padding}"}}}}\n'
        ).encode()
    else:
        oversized = (
            f'{{"jsonrpc":"2.0","method":"tools/call",'
            f'"params":{{"id":{nested_id},"blob":"{padding}"}},"id":{id_json}}}\n'
        ).encode()
    follow_up = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'

    class FakeBoundedInput(BoundedInput):
        def __init__(self, data: bytes) -> None:
            self._buf = data
            self._pos = 0

        async def _read(self, limit: int) -> bytes:
            if self._pos >= len(self._buf):
                return b""
            nl = self._buf.find(b"\n", self._pos, self._pos + limit)
            end = nl + 1 if nl != -1 else min(len(self._buf), self._pos + limit)
            out = self._buf[self._pos : end]
            self._pos = end
            return out

    async def _run() -> tuple[str, list[object]]:
        send_stream, recv_stream = anyio.create_memory_object_stream[object](16)
        stream = FakeBoundedInput(oversized + follow_up)
        stream.replies = send_stream  # type: ignore[assignment]
        next_line = await stream.readline()
        await send_stream.aclose()
        sent = [msg async for msg in recv_stream]
        return next_line, sent

    returned_line, sent_messages = anyio.run(_run)
    assert returned_line == follow_up.decode("utf-8")
    assert len(sent_messages) == 1
    msg = sent_messages[0]
    root = getattr(msg, "message", None)
    assert isinstance(root, types.JSONRPCError)
    assert root.id == request_id
    assert root.error.code == types.INVALID_REQUEST


@given(nested_id=st.integers(min_value=1, max_value=10**9))
def test_bounded_input_does_not_extract_nested_params_id_from_oversized_notification(nested_id: int) -> None:
    pytest.importorskip("mcp")
    from mcp import types

    from napos.agent.sdk import MAX_FRAME, BoundedInput

    padding = "y" * (MAX_FRAME + 256)
    oversized = (
        f'{{"jsonrpc":"2.0","method":"notifications/progress","params":{{"blob":"{padding}","id":{nested_id}}}}}\n'
    ).encode()

    class FakeBoundedInput(BoundedInput):
        def __init__(self, data: bytes) -> None:
            self._buf = data
            self._pos = 0

        async def _read(self, limit: int) -> bytes:
            if self._pos >= len(self._buf):
                return b""
            nl = self._buf.find(b"\n", self._pos, self._pos + limit)
            end = nl + 1 if nl != -1 else min(len(self._buf), self._pos + limit)
            out = self._buf[self._pos : end]
            self._pos = end
            return out

    async def _run() -> list[object]:
        send_stream, recv_stream = anyio.create_memory_object_stream[object](16)
        stream = FakeBoundedInput(oversized)
        stream.replies = send_stream  # type: ignore[assignment]
        eof = await stream.readline()
        assert eof == ""
        await send_stream.aclose()
        return [msg async for msg in recv_stream]

    sent_messages = anyio.run(_run)
    assert len(sent_messages) == 1
    root = getattr(sent_messages[0], "message", None)
    assert isinstance(root, types.JSONRPCError)
    assert root.id is None
    assert root.error.code == types.INVALID_REQUEST
