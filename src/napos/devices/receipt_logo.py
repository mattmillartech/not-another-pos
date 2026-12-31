"""Pure-Python PNG decoding, monochrome dithering, and preview encoding for thermal receipt logos."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

from ..domain.branding import MAX_STORED_LOGO_BYTES

MAX_LOGO_PIXELS = 16_000_000  # cap decoded memory before decompressing image data
MAX_LOGO_WIDTH = 576  # matches 80 mm thermal paper dot width (203 dpi)
MAX_LOGO_HEIGHT = 288  # keeps header logos crisp without dominating receipts or screens
DEFAULT_RECEIPT_MAX_HEIGHT = 144  # ~18 mm at 203 dpi so the header stays compact

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_VALID_BIT_DEPTHS: dict[int, frozenset[int]] = {
    0: frozenset({1, 2, 4, 8, 16}),  # grayscale
    2: frozenset({8, 16}),  # RGB
    3: frozenset({1, 2, 4, 8}),  # indexed palette
    4: frozenset({8, 16}),  # grayscale + alpha
    6: frozenset({8, 16}),  # RGBA
}
_CHANNELS_FOR_COLOR_TYPE: dict[int, int] = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


@dataclass(frozen=True)
class MonochromeBitmap:
    """1-bit packed MSB-first raster bitmap (1 = black dot, 0 = white dot)."""

    width: int
    height: int
    data: bytes

    @property
    def width_bytes(self) -> int:
        return (self.width + 7) // 8


def paper_dots_for_columns(columns: int) -> int:
    """Printable dot width for standard 12-dot Font A ESC/POS thermal paper (32->384, 48->576)."""
    if columns <= 32:
        return 384
    if columns >= 48:
        return 576
    return max(192, min(576, columns * 12))


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_scanline(filter_type: int, raw: bytes, prev: bytearray, bpp: int) -> bytearray | None:
    row_len = len(raw)
    out = bytearray(row_len)
    if filter_type == 0:
        out[:] = raw
    elif filter_type == 1:
        for i in range(row_len):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (raw[i] + left) & 0xFF
    elif filter_type == 2:
        for i in range(row_len):
            out[i] = (raw[i] + prev[i]) & 0xFF
    elif filter_type == 3:
        for i in range(row_len):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (raw[i] + ((left + prev[i]) >> 1)) & 0xFF
    elif filter_type == 4:
        for i in range(row_len):
            left = out[i - bpp] if i >= bpp else 0
            up = prev[i]
            up_left = prev[i - bpp] if i >= bpp else 0
            out[i] = (raw[i] + _paeth(left, up, up_left)) & 0xFF
    else:
        return None
    return out


def _packed_sample(row: bytearray, x: int, bit_depth: int) -> int:
    if bit_depth == 8:
        return row[x]
    pixels_per_byte = 8 // bit_depth
    byte = row[x // pixels_per_byte]
    shift = 8 - bit_depth * ((x % pixels_per_byte) + 1)
    return (byte >> shift) & ((1 << bit_depth) - 1)


def _scanline_to_luminance(
    row: bytearray,
    *,
    width: int,
    bit_depth: int,
    color_type: int,
    palette: bytes,
    trns: bytes,
) -> list[float] | None:
    """Convert one unfiltered PNG scanline into 0..255 luminance composited over white paper."""
    out = [255.0] * width
    if color_type == 6:  # RGBA
        step = 4 if bit_depth == 8 else 8
        stride = 1 if bit_depth == 8 else 2
        for x in range(width):
            off = x * step
            r = row[off]
            g = row[off + stride]
            b = row[off + 2 * stride]
            a = row[off + 3 * stride]
            gray = 0.299 * r + 0.587 * g + 0.114 * b
            out[x] = (gray * a + 255.0 * (255 - a)) / 255.0
        return out
    if color_type == 2:  # RGB
        step = 3 if bit_depth == 8 else 6
        stride = 1 if bit_depth == 8 else 2
        trns_rgb: tuple[int, int, int] | None = None
        if len(trns) == 6:
            trns_rgb = struct.unpack(">HHH", trns)
        for x in range(width):
            off = x * step
            if trns_rgb is not None:
                if bit_depth == 8:
                    if (row[off], row[off + 1], row[off + 2]) == trns_rgb:
                        continue
                else:
                    if struct.unpack_from(">HHH", row, off) == trns_rgb:
                        continue
            r = row[off]
            g = row[off + stride]
            b = row[off + 2 * stride]
            out[x] = 0.299 * r + 0.587 * g + 0.114 * b
        return out
    if color_type == 4:  # Grayscale + Alpha
        step = 2 if bit_depth == 8 else 4
        stride = 1 if bit_depth == 8 else 2
        for x in range(width):
            off = x * step
            g = row[off]
            a = row[off + stride]
            out[x] = (g * a + 255.0 * (255 - a)) / 255.0
        return out
    if color_type == 0:  # Grayscale
        trns_gray: int | None = struct.unpack(">H", trns)[0] if len(trns) == 2 else None
        if bit_depth == 16:
            for x in range(width):
                sample = struct.unpack_from(">H", row, x * 2)[0]
                if trns_gray is not None and sample == trns_gray:
                    continue
                out[x] = float(row[x * 2])
            return out
        scale = 255.0 / ((1 << bit_depth) - 1)
        for x in range(width):
            sample = _packed_sample(row, x, bit_depth)
            if trns_gray is not None and sample == trns_gray:
                continue
            out[x] = sample * scale
        return out
    if color_type == 3:  # Indexed palette
        palette_len = len(palette) // 3
        if palette_len == 0:
            return None
        for x in range(width):
            idx = _packed_sample(row, x, bit_depth)
            if idx >= palette_len:
                return None
            p = idx * 3
            r, g, b = palette[p], palette[p + 1], palette[p + 2]
            a = trns[idx] if idx < len(trns) else 255
            gray = 0.299 * r + 0.587 * g + 0.114 * b
            out[x] = (gray * a + 255.0 * (255 - a)) / 255.0
        return out
    return None


def _decode_png_luminance(logo_png: bytes) -> tuple[int, int, list[list[float]]] | None:
    """Decode a bounded non-interlaced PNG into float luminance rows composited onto white."""
    if not logo_png.startswith(_PNG_SIGNATURE):
        return None
    pos = len(_PNG_SIGNATURE)
    total = len(logo_png)
    width = height = bit_depth = color_type = 0
    saw_ihdr = False
    palette = b""
    trns = b""
    idat_chunks: list[bytes] = []

    while pos + 12 <= total:
        length, chunk_type = struct.unpack_from(">I4s", logo_png, pos)
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > total:
            return None
        chunk_data = logo_png[data_start:data_end]
        pos = data_end + 4
        if chunk_type == b"IHDR":
            if saw_ihdr or length != 13:
                return None
            width, height, bit_depth, color_type, compression, filter_method, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
            if compression != 0 or filter_method != 0 or interlace != 0:
                return None
            if width <= 0 or height <= 0 or width * height > MAX_LOGO_PIXELS:
                return None
            if bit_depth not in _VALID_BIT_DEPTHS.get(color_type, frozenset()):
                return None
            saw_ihdr = True
        elif not saw_ihdr:
            return None
        elif chunk_type == b"PLTE":
            if length == 0 or length % 3 != 0:
                return None
            palette = chunk_data
        elif chunk_type == b"tRNS":
            trns = chunk_data
        elif chunk_type == b"IDAT":
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            break

    if not saw_ihdr or not idat_chunks:
        return None
    if color_type == 3 and not palette:
        return None

    channels = _CHANNELS_FOR_COLOR_TYPE[color_type]
    row_bytes = (width * channels * bit_depth + 7) // 8
    bpp = max(1, (channels * bit_depth + 7) // 8)
    expected_raw = (row_bytes + 1) * height

    try:
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(b"".join(idat_chunks), expected_raw + 1)
    except zlib.error:
        return None
    if decompressor.unconsumed_tail or len(raw) != expected_raw:
        return None

    rows: list[list[float]] = []
    prev = bytearray(row_bytes)
    stride = row_bytes + 1
    for y in range(height):
        start = y * stride
        filter_type = raw[start]
        unfiltered = _unfilter_scanline(filter_type, raw[start + 1 : start + stride], prev, bpp)
        if unfiltered is None:
            return None
        lum_row = _scanline_to_luminance(
            unfiltered,
            width=width,
            bit_depth=bit_depth,
            color_type=color_type,
            palette=palette,
            trns=trns,
        )
        if lum_row is None:
            return None
        rows.append(lum_row)
        prev = unfiltered
    return width, height, rows


def _scale_luminance(
    rows: list[list[float]],
    width: int,
    height: int,
    max_width: int,
    max_height: int,
) -> tuple[int, int, list[list[float]]]:
    """Scale luminance rows down preserving aspect ratio using box-average resampling."""
    if width <= max_width and height <= max_height:
        return width, height, rows
    scale = min(max_width / width, max_height / height)
    new_w = max(1, min(max_width, round(width * scale)))
    new_h = max(1, min(max_height, round(height * scale)))
    scaled: list[list[float]] = []
    for oy in range(new_h):
        y0 = (oy * height) // new_h
        y1 = max(y0 + 1, ((oy + 1) * height) // new_h)
        out_row: list[float] = []
        for ox in range(new_w):
            x0 = (ox * width) // new_w
            x1 = max(x0 + 1, ((ox + 1) * width) // new_w)
            acc = 0.0
            for sy in range(y0, y1):
                src_row = rows[sy]
                for sx in range(x0, x1):
                    acc += src_row[sx]
            out_row.append(acc / ((y1 - y0) * (x1 - x0)))
        scaled.append(out_row)
    return new_w, new_h, scaled


def dither_logo_for_receipt(
    logo_png: bytes,
    *,
    columns: int = 48,
    max_height: int = DEFAULT_RECEIPT_MAX_HEIGHT,
) -> MonochromeBitmap | None:
    """Scale and Floyd-Steinberg dither `logo_png` for thermal receipt paper, or None if invalid/absent."""
    if not logo_png or len(logo_png) > MAX_STORED_LOGO_BYTES:
        return None
    decoded = _decode_png_luminance(logo_png)
    if decoded is None:
        return None
    src_w, src_h, src_rows = decoded

    max_width = paper_dots_for_columns(columns)
    target_height = max(16, min(max_height, 256))
    width, height, rows = _scale_luminance(src_rows, src_w, src_h, max_width, target_height)

    width_bytes = (width + 7) // 8
    raster = bytearray(width_bytes * height)
    for y in range(height):
        row = rows[y]
        next_row = rows[y + 1] if y + 1 < height else None
        row_offset = y * width_bytes
        for x in range(width):
            old = row[x]
            is_black = old < 128.0
            new = 0.0 if is_black else 255.0
            if is_black:
                raster[row_offset + (x >> 3)] |= 0x80 >> (x & 7)
            error = old - new
            if error:
                if x + 1 < width:
                    row[x + 1] += error * (7.0 / 16.0)
                if next_row is not None:
                    if x > 0:
                        next_row[x - 1] += error * (3.0 / 16.0)
                    next_row[x] += error * (5.0 / 16.0)
                    if x + 1 < width:
                        next_row[x + 1] += error * (1.0 / 16.0)

    return MonochromeBitmap(width=width, height=height, data=bytes(raster))


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def monochrome_preview_png(
    logo_png: bytes,
    *,
    columns: int = 48,
    max_height: int = DEFAULT_RECEIPT_MAX_HEIGHT,
) -> bytes:
    """Render the exact monochrome thermal bitmap as a black-on-white PNG for on-screen receipt preview."""
    bitmap = dither_logo_for_receipt(logo_png, columns=columns, max_height=max_height)
    if bitmap is None:
        return b""
    width_bytes = bitmap.width_bytes
    raw = bytearray()
    for y in range(bitmap.height):
        raw.append(0)  # PNG filter type 0 (None)
        row_offset = y * width_bytes
        for x in range(bitmap.width):
            is_black = bool(bitmap.data[row_offset + (x >> 3)] & (0x80 >> (x & 7)))
            raw.append(0 if is_black else 255)
    ihdr = struct.pack(">IIBBBBB", bitmap.width, bitmap.height, 8, 0, 0, 0, 0)
    idat = zlib.compress(bytes(raw))
    return _PNG_SIGNATURE + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")
