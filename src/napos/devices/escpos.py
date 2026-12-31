"""The bytes an ESC/POS receipt printer takes, and the cash drawer plugged into it. No input or output here."""

from __future__ import annotations

import textwrap
import unicodedata
from collections.abc import Sequence

from .receipt_logo import MonochromeBitmap, dither_logo_for_receipt

ESC = b"\x1b"
GS = b"\x1d"
RESET = ESC + b"@"
TABLE_437 = ESC + b"t\x00"  # code table 0 is PC437 on every ESC/POS printer, so cp437 text matches it
ALIGN_LEFT = ESC + b"a\x00"
ALIGN_CENTER = ESC + b"a\x01"
BARCODE_HEIGHT = GS + b"h\x3c"  # 60 dots (~7.5 mm at 203 dpi): compact and reliably scanned
BARCODE_WIDTH = GS + b"w\x02"  # 2 dots/module: fits both 58 mm (384 dots) and 80 mm (576 dots) paper
BARCODE_HRI_BELOW = GS + b"H\x02"  # print human-readable code underneath the bars
CODE128 = 73  # GS k Function B symbology identifier for Code 128
FEED_AND_CUT = GS + b"V\x42\x00"  # feed to the cutter and leave the paper hanging by a point
DRAWER_PIN = 0  # pin 2 of the drawer socket, which single drawers use
PULSE_ON = 25  # units of 2 ms: a 50 ms pulse, the value in Epson's ESC p examples
PULSE_OFF = 250  # units of 2 ms: the pause before another pulse may follow
KICK_DRAWER = ESC + b"p" + bytes((DRAWER_PIN, PULSE_ON, PULSE_OFF))

# What the till's own text uses and PC437 lacks or a font draws badly.
PLAIN = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\u2019": "'", "\u2018": "'", "\u00d7": "x"})


def plain(text: str) -> str:
    """`text` with every character the printer's table lacks replaced by the nearest it has."""
    out = []
    for char in text.translate(PLAIN):
        if not char.isprintable():
            continue  # a control character in a product name must not become a printer command
        try:
            char.encode("cp437")
        except UnicodeEncodeError:
            bare = unicodedata.normalize("NFKD", char).encode("ascii", "ignore").decode()
            char = bare or "?"
        out.append(char)
    return "".join(out)


def lay_out(line: str, columns: int) -> list[str]:
    """Fit one receipt line to the paper, with an amount after the last two spaces set against the right edge."""
    text = plain(line)
    left, gap, amount = text.rpartition("  ")
    if not gap or "$" not in amount or len(amount) >= columns:
        return textwrap.wrap(text, columns) or [""]
    rows = textwrap.wrap(left.rstrip(), columns) or [""]
    if len(rows[-1]) + 1 + len(amount) <= columns:
        rows[-1] = rows[-1] + amount.rjust(columns - len(rows[-1]))
    else:
        rows.append(amount.rjust(columns))
    return rows


def code128(data: str) -> bytes:
    """Centered ESC/POS Code 128 (Code Set B) barcode commands for printable ASCII `data`."""
    cleaned = "".join(ch for ch in data.strip() if 0x20 <= ord(ch) <= 0x7E)
    if not cleaned:
        return b""
    escaped = cleaned.replace("{", "{{")
    payload = b"{B" + escaped.encode("ascii")
    if len(payload) > 255:
        return b""
    return (
        b"\n"
        + ALIGN_CENTER
        + BARCODE_HEIGHT
        + BARCODE_WIDTH
        + BARCODE_HRI_BELOW
        + GS
        + b"k"
        + bytes((CODE128, len(payload)))
        + payload
        + b"\n"
        + ALIGN_LEFT
    )


def raster_image(bitmap: MonochromeBitmap) -> bytes:
    """Centered ESC/POS GS v 0 raster bit-image command for a 1-bit monochrome bitmap."""
    width_bytes = bitmap.width_bytes
    height = bitmap.height
    if width_bytes <= 0 or height <= 0 or len(bitmap.data) != width_bytes * height:
        return b""
    if width_bytes > 0xFFFF or height > 0xFFFF:
        return b""
    header = GS + b"v0" + bytes((0, width_bytes & 0xFF, width_bytes >> 8, height & 0xFF, height >> 8))
    return ALIGN_CENTER + header + bitmap.data + b"\n" + ALIGN_LEFT


def receipt(lines: Sequence[str], columns: int, *, barcode: str = "", logo: bytes = b"") -> bytes:
    head = b""
    if logo:
        bitmap = dither_logo_for_receipt(logo, columns=columns)
        if bitmap is not None:
            head = raster_image(bitmap)
    rows = [row for line in lines for row in lay_out(line, columns)]
    body = "".join(row + "\n" for row in rows).encode("cp437")
    tail = code128(barcode) if barcode else b""
    return RESET + TABLE_437 + head + body + tail + FEED_AND_CUT
