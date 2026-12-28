"""Offline pure-Python ISO/IEC 18004 QR code generator and compact QR receipt payload formatter."""

from __future__ import annotations

import base64
import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

from .money import money, quantity_text
from .receipt import ReceiptLine
from .shop import ShopProfile

# Keep QR receipts at most Version 14 (73x73 modules) at EC Level L so every module
# renders crisply (>= 4 px per module) and scans reliably on a 1024x768 touch screen.
MAX_QR_BYTES = 450
QUIET_ZONE = 4

# (total_codewords, ec_per_block, g1_blocks, g1_data, g2_blocks, g2_data)
_RS_BLOCKS: dict[str, dict[int, tuple[int, int, int, int, int, int]]] = {
    "L": {
        1: (26, 7, 1, 19, 0, 0),
        2: (44, 10, 1, 34, 0, 0),
        3: (70, 15, 1, 55, 0, 0),
        4: (100, 20, 1, 80, 0, 0),
        5: (134, 26, 1, 108, 0, 0),
        6: (172, 18, 2, 68, 0, 0),
        7: (196, 20, 2, 78, 0, 0),
        8: (242, 24, 2, 97, 0, 0),
        9: (292, 30, 2, 116, 0, 0),
        10: (346, 18, 2, 68, 2, 69),
        11: (404, 20, 4, 81, 0, 0),
        12: (466, 24, 2, 92, 2, 93),
        13: (532, 26, 4, 107, 0, 0),
        14: (581, 30, 3, 115, 1, 116),
        15: (655, 22, 5, 87, 1, 88),
        16: (733, 24, 5, 98, 1, 99),
    },
    "M": {
        1: (26, 10, 1, 16, 0, 0),
        2: (44, 16, 1, 28, 0, 0),
        3: (70, 26, 1, 44, 0, 0),
        4: (100, 18, 2, 32, 0, 0),
        5: (134, 24, 2, 43, 0, 0),
        6: (172, 16, 4, 27, 0, 0),
        7: (196, 18, 4, 31, 0, 0),
        8: (242, 22, 2, 38, 2, 39),
        9: (292, 22, 3, 36, 2, 37),
        10: (346, 26, 4, 43, 1, 44),
        11: (404, 30, 1, 50, 4, 51),
        12: (466, 22, 6, 36, 2, 37),
        13: (532, 22, 8, 37, 1, 38),
        14: (581, 24, 4, 40, 5, 41),
        15: (655, 24, 5, 41, 5, 42),
        16: (733, 28, 7, 45, 3, 46),
    },
}

_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
    11: (6, 30, 54),
    12: (6, 32, 58),
    13: (6, 34, 62),
    14: (6, 26, 46, 66),
    15: (6, 26, 48, 70),
    16: (6, 26, 50, 74),
}

_EC_FORMAT_BITS = {"L": 0b01, "M": 0b00}


def _build_gf_tables() -> tuple[tuple[int, ...], tuple[int, ...]]:
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return tuple(exp), tuple(log)


_GF_EXP, _GF_LOG = _build_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: Sequence[int], ec_count: int) -> list[int]:
    gen = _rs_generator(ec_count)
    reg = [0] * ec_count
    for byte in data:
        factor = byte ^ reg[0]
        reg = [*reg[1:], 0]
        if factor:
            for i in range(ec_count):
                reg[i] ^= _gf_mul(gen[i + 1], factor)
    return reg


def _needs_utf8_eci(payload: bytes) -> bool:
    return any(b >= 0x80 for b in payload)


def _choose_version(byte_len: int, ec: str, *, eci: bool = False) -> int:
    table = _RS_BLOCKS[ec]
    eci_bits = 12 if eci else 0
    for version in range(1, 17):
        _, _, g1_b, g1_d, g2_b, g2_d = table[version]
        data_capacity = g1_b * g1_d + g2_b * g2_d
        count_bits = 8 if version <= 9 else 16
        header_bits = eci_bits + 4 + count_bits
        if header_bits + byte_len * 8 <= data_capacity * 8:
            return version
    raise ValueError(f"payload of {byte_len} bytes exceeds supported QR capacity")


def _encode_codewords(payload: bytes, version: int, ec: str) -> list[int]:
    _, ec_per_block, g1_b, g1_d, g2_b, g2_d = _RS_BLOCKS[ec][version]
    data_capacity = g1_b * g1_d + g2_b * g2_d
    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Declare UTF-8 via ECI 26 when non-ASCII bytes are present.
    if _needs_utf8_eci(payload):
        push(0b0111, 4)
        push(26, 8)

    # Byte mode (0100) + length + payload bytes
    push(0b0100, 4)
    push(len(payload), 8 if version <= 9 else 16)
    for b in payload:
        push(b, 8)

    # Terminator (up to 4 zero bits) and pad to byte boundary
    cap_bits = data_capacity * 8
    term = min(4, cap_bits - len(bits))
    bits.extend([0] * term)
    while len(bits) % 8:
        bits.append(0)

    data_bytes = [0] * (len(bits) // 8)
    for i in range(len(data_bytes)):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i * 8 + j]
        data_bytes[i] = byte

    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(data_bytes) < data_capacity:
        data_bytes.append(pad_cycle[pad_idx & 1])
        pad_idx += 1

    # Split into RS blocks and compute EC bytes
    blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, length in ((g1_b, g1_d), (g2_b, g2_d)):
        for _ in range(count):
            block = data_bytes[offset : offset + length]
            offset += length
            blocks.append(block)
            ec_blocks.append(_rs_remainder(block, ec_per_block))

    # Interleave data codewords, then EC codewords
    interleaved: list[int] = []
    max_data = max(len(blk) for blk in blocks)
    for i in range(max_data):
        for blk in blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_per_block):
        for eb in ec_blocks:
            interleaved.append(eb[i])
    return interleaved


def _format_bits(ec: str, mask: int) -> int:
    data = (_EC_FORMAT_BITS[ec] << 3) | mask
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (version << 12) | rem


def _place_function_patterns(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    function = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, dark: bool) -> None:
        modules[r][c] = dark
        function[r][c] = True

    # Finder patterns + 1-module white separators
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < size and 0 <= c < size:
                    dark = (
                        0 <= dr <= 6
                        and 0 <= dc <= 6
                        and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                    )
                    set_fn(r, c, dark)

    # Timing patterns
    for i in range(8, size - 8):
        dark = i % 2 == 0
        set_fn(6, i, dark)
        set_fn(i, 6, dark)

    # Alignment patterns (skip only the three corners that overlap finder patterns;
    # alignment patterns along row 6 / column 6 in versions >= 7 overlap timing patterns and must be placed).
    centers = _ALIGNMENT_CENTERS[version]
    if centers:
        first, last = centers[0], centers[-1]
        for ar in centers:
            for ac in centers:
                if (ar, ac) in ((first, first), (first, last), (last, first)):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        dark = max(abs(dr), abs(dc)) != 1
                        set_fn(ar + dr, ac + dc, dark)

    # Dark module
    set_fn(4 * version + 9, 8, True)

    # Reserve format info modules
    for i in range(9):
        if i != 6:
            function[8][i] = True
            function[i][8] = True
    for i in range(8):
        function[8][size - 1 - i] = True
        function[size - 1 - i][8] = True

    # Version info (versions >= 7)
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            dark = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            set_fn(b, a, dark)
            set_fn(a, b, dark)

    return modules, function


def _write_format_info(modules: list[list[bool]], ec: str, mask: int) -> None:
    size = len(modules)
    fbits = _format_bits(ec, mask)
    # Top-left around finder
    coords_a = (
        (8, 0),
        (8, 1),
        (8, 2),
        (8, 3),
        (8, 4),
        (8, 5),
        (8, 7),
        (8, 8),
        (7, 8),
        (5, 8),
        (4, 8),
        (3, 8),
        (2, 8),
        (1, 8),
        (0, 8),
    )
    # Bottom-left + top-right
    coords_b = (
        (size - 1, 8),
        (size - 2, 8),
        (size - 3, 8),
        (size - 4, 8),
        (size - 5, 8),
        (size - 6, 8),
        (size - 7, 8),
        (8, size - 8),
        (8, size - 7),
        (8, size - 6),
        (8, size - 5),
        (8, size - 4),
        (8, size - 3),
        (8, size - 2),
        (8, size - 1),
    )
    for i in range(15):
        dark = bool((fbits >> (14 - i)) & 1)
        r1, c1 = coords_a[i]
        r2, c2 = coords_b[i]
        modules[r1][c1] = dark
        modules[r2][c2] = dark


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _penalty(modules: list[list[bool]]) -> int:
    size = len(modules)
    score = 0

    # Rule 1: adjacent runs of 5+ same-color modules in rows and columns
    for r in range(size):
        row = modules[r]
        run_color = row[0]
        run_len = 1
        for c in range(1, size):
            if row[c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += run_len - 2
                run_color = row[c]
                run_len = 1
        if run_len >= 5:
            score += run_len - 2

    for c in range(size):
        run_color = modules[0][c]
        run_len = 1
        for r in range(1, size):
            if modules[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += run_len - 2
                run_color = modules[r][c]
                run_len = 1
        if run_len >= 5:
            score += run_len - 2

    # Rule 2: 2x2 same-color blocks
    for r in range(size - 1):
        row0 = modules[r]
        row1 = modules[r + 1]
        for c in range(size - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3

    # Rule 3: finder-like 1:1:3:1:1 patterns with 4 light modules on either side
    pat_a = (True, False, True, True, True, False, True, False, False, False, False)
    pat_b = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row_t = tuple(modules[r])
        for c in range(size - 10):
            window = row_t[c : c + 11]
            if window in (pat_a, pat_b):
                score += 40
    for c in range(size):
        col_t = tuple(modules[r][c] for r in range(size))
        for r in range(size - 10):
            window = col_t[r : r + 11]
            if window in (pat_a, pat_b):
                score += 40

    # Rule 4: balance of dark modules
    dark = sum(sum(1 for v in row if v) for row in modules)
    total = size * size
    deviation = abs(dark * 20 - total * 10) // total
    score += deviation * 10
    return score


def encode_qr(text: str, *, ec: str = "L") -> tuple[int, tuple[tuple[bool, ...], ...]]:
    """Encode UTF-8 text into an ISO/IEC 18004 QR matrix (version, rows of dark booleans)."""
    if ec not in _RS_BLOCKS:
        raise ValueError(f"unsupported error correction level: {ec}")
    payload = text.encode("utf-8")
    version = _choose_version(len(payload), ec, eci=_needs_utf8_eci(payload))
    codewords = _encode_codewords(payload, version, ec)
    base, function = _place_function_patterns(version)
    size = len(base)

    # Place data bits in standard upward/downward 2-column zigzag from bottom-right
    bit_idx = 0
    total_bits = len(codewords) * 8
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not function[r][c]:
                    dark = False
                    if bit_idx < total_bits:
                        dark = bool((codewords[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
                    base[r][c] = dark
        col -= 2
        upward = not upward

    # Try all 8 masks and pick the lowest penalty
    best_score = 10**9
    best_matrix: list[list[bool]] = base
    for mask in range(8):
        cand = [
            [(not base[r][c] if (not function[r][c] and _mask_bit(mask, r, c)) else base[r][c]) for c in range(size)]
            for r in range(size)
        ]
        _write_format_info(cand, ec, mask)
        score = _penalty(cand)
        if score < best_score:
            best_score = score
            best_matrix = cand

    return version, tuple(tuple(row) for row in best_matrix)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def render_qr_png(matrix: Sequence[Sequence[bool]], *, scale: int = 6, border: int = QUIET_ZONE) -> bytes:
    """Render a QR boolean matrix to an uncompressed-look 8-bit grayscale PNG with white quiet zone."""
    n = len(matrix)
    side = (n + 2 * border) * scale
    raw = bytearray()
    white_row = b"\x00" + b"\xff" * side
    for _ in range(border * scale):
        raw.extend(white_row)
    border_px = b"\xff" * (border * scale)
    black_mod = b"\x00" * scale
    white_mod = b"\xff" * scale
    for row in matrix:
        scanline = bytearray(b"\x00")
        scanline.extend(border_px)
        for dark in row:
            scanline.extend(black_mod if dark else white_mod)
        scanline.extend(border_px)
        for _ in range(scale):
            raw.extend(scanline)
    for _ in range(border * scale):
        raw.extend(white_row)

    ihdr = struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def render_qr_data_uri(matrix: Sequence[Sequence[bool]], *, scale: int = 6, border: int = QUIET_ZONE) -> str:
    """Return a data:image/png;base64,... URI suitable for QML Image.source."""
    encoded = base64.b64encode(render_qr_png(matrix, scale=scale, border=border)).decode("ascii")
    return f"data:image/png;base64,{encoded}"


@dataclass(frozen=True)
class QrReceipt:
    """Compact offline QR receipt payload and encoded matrix metadata."""

    payload: str
    truncated: bool
    total_lines: int
    included_lines: int
    version: int
    matrix: tuple[tuple[bool, ...], ...]

    @property
    def data_uri(self) -> str:
        # Target ~360-400px image so modules scale cleanly with zero anti-aliasing blur.
        modules_with_border = len(self.matrix) + 2 * QUIET_ZONE
        scale = max(4, 380 // modules_with_border)
        return render_qr_data_uri(self.matrix, scale=scale, border=QUIET_ZONE)


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _compact_item_line(line: ReceiptLine) -> str:
    name = " ".join(line.name.split())
    if len(name) > 28:
        name = f"{name[:27]}."
    if line.unit:
        return f"{name} {quantity_text(line.quantity)} {line.unit} {money(line.total_cents)}"
    return f"{name} x{quantity_text(line.quantity)} {money(line.total_cents)}"


def format_qr_receipt(
    shop: ShopProfile,
    *,
    number: int,
    when: str,
    lines: Sequence[ReceiptLine],
    total: int,
    payments: Sequence[tuple[str, int]],
    discounts: int = 0,
    tax_total: int = 0,
    rounding: int = 0,
    change: int = 0,
    max_bytes: int = MAX_QR_BYTES,
) -> QrReceipt:
    """Build a compact plain-text receipt payload within `max_bytes` and encode it as a QR code.

    Excludes clerk passcodes, internal database keys, and customer PII (invoice customer names/notes).
    """
    shop_name = shop.normalized().name or "Not Another POS"
    if len(shop_name) > 48:
        shop_name = shop_name[:48].rstrip()

    header = [shop_name, f"Receipt #{number}", when]
    footer: list[str] = []
    if discounts > 0:
        footer.append(f"Discount -{money(discounts)}")
    if tax_total:
        footer.append(f"Tax {money(tax_total)}")
    if rounding:
        footer.append(f"Rounding {money(rounding)}")
    footer.append(f"Total {money(total)}")
    if payments:
        paid_text = "Paid: " + ", ".join(f"{label} {money(amount)}" for label, amount in payments)
        if _utf8_len(paid_text) > 120:
            paid_text = f"Paid: {len(payments)} payments"
        footer.append(paid_text)
    if change:
        footer.append(f"Change {money(change)}")

    compact_lines = [_compact_item_line(line) for line in lines]
    total_lines = len(compact_lines)

    # Fast path: entire basket fits within the byte budget.
    full_payload = "\n".join([*header, *compact_lines, *footer])
    if _utf8_len(full_payload) <= max_bytes:
        version, matrix = encode_qr(full_payload, ec="L")
        return QrReceipt(
            payload=full_payload,
            truncated=False,
            total_lines=total_lines,
            included_lines=total_lines,
            version=version,
            matrix=matrix,
        )

    # Truncated path: keep header, totals, as many lines as fit, and an explicit omission note with line count.
    included: list[str] = []
    for i, item_line in enumerate(compact_lines):
        omitted = total_lines - (i + 1)
        note = (
            f"... +{omitted} more {'item' if omitted == 1 else 'items'} ({total_lines} lines total)"
            if omitted > 0
            else ""
        )
        candidate_parts = [*header, *included, item_line]
        if note:
            candidate_parts.append(note)
        candidate_parts.extend(footer)
        if _utf8_len("\n".join(candidate_parts)) <= max_bytes:
            included.append(item_line)
        else:
            break

    omitted = total_lines - len(included)
    omission_note = f"... +{omitted} more {'item' if omitted == 1 else 'items'} ({total_lines} lines total)"
    payload = "\n".join([*header, *included, omission_note, *footer])

    # Guard against extreme edge cases (e.g. very small custom max_bytes): drop included lines if needed.
    while included and _utf8_len(payload) > max_bytes:
        included.pop()
        omitted = total_lines - len(included)
        omission_note = f"... +{omitted} more {'item' if omitted == 1 else 'items'} ({total_lines} lines total)"
        payload = "\n".join([*header, *included, omission_note, *footer])

    version, matrix = encode_qr(payload, ec="L")
    return QrReceipt(
        payload=payload,
        truncated=True,
        total_lines=total_lines,
        included_lines=len(included),
        version=version,
        matrix=matrix,
    )
