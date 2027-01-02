"""The bytes an ESC/POS receipt printer takes, and the cash drawer plugged into it. No input or output here."""

from __future__ import annotations

import re
import textwrap
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..domain.money import CURRENCIES, CurrencySpec, currency_spec
from .base import PrinterReadiness
from .receipt_logo import MonochromeBitmap, dither_logo_for_receipt

DLE = b"\x10"
EOT = b"\x04"
ESC = b"\x1b"
GS = b"\x1d"
RESET = ESC + b"@"
TABLE_437 = ESC + b"t\x00"  # code table 0 is PC437 on every ESC/POS printer, so cp437 text matches it
TABLE_858 = ESC + b"t\x13"  # code table 19 is PC858 (CP850 + Euro sign at 0xD5, Pound at 0x9C)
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

# ESC/POS real-time status transmission commands (DLE EOT n).
STATUS_PRINTER = DLE + EOT + b"\x01"
STATUS_OFFLINE = DLE + EOT + b"\x02"
STATUS_ERROR = DLE + EOT + b"\x03"
STATUS_PAPER = DLE + EOT + b"\x04"
STATUS_QUERIES = (STATUS_PRINTER, STATUS_OFFLINE, STATUS_ERROR, STATUS_PAPER)

# Fixed framing bits present in every valid DLE EOT response byte (bit 0=0, bit 1=1, bit 4=1, bit 7=0).
_STATUS_FIXED_MASK = 0x93
_STATUS_FIXED_VALUE = 0x12


@dataclass(frozen=True)
class RealtimeStatus:
    """Decoded ESC/POS DLE EOT 1..4 status bits.

    Fields for unreceived query bytes remain ``None``. ``drawer_open`` is only
    populated when ``drawer_sensor_open_high`` explicitly specifies the sensor
    polarity; raw pin 3 level is always exposed as ``drawer_pin_high``.
    """

    offline: bool = False
    drawer_pin_high: bool | None = None
    drawer_open: bool | None = None
    cover_open: bool | None = None
    paper_end: bool | None = None
    paper_near_end: bool | None = None
    error: bool | None = None
    complete: bool = False


def is_valid_status_byte(byte: int) -> bool:
    """Return True when `byte` has the fixed framing bits of an ESC/POS DLE EOT response."""
    return (byte & _STATUS_FIXED_MASK) == _STATUS_FIXED_VALUE


def parse_printer_status(byte: int) -> tuple[bool, bool]:
    """Decode DLE EOT 1 (printer status) into (offline, drawer_pin_high)."""
    return bool(byte & 0x08), bool(byte & 0x04)


def parse_offline_status(byte: int) -> tuple[bool, bool, bool]:
    """Decode DLE EOT 2 (offline cause) into (cover_open, paper_end, error)."""
    return bool(byte & 0x04), bool(byte & 0x20), bool(byte & 0x40)


def parse_error_status(byte: int) -> bool:
    """Decode DLE EOT 3 (error cause) into True if any error bit is set."""
    return bool(byte & 0x6C)


def parse_paper_status(byte: int) -> tuple[bool, bool]:
    """Decode DLE EOT 4 (continuous paper sensor) into (paper_end, paper_near_end)."""
    return (byte & 0x60) == 0x60, (byte & 0x0C) == 0x0C


def parse_realtime_status(
    printer_byte: int,
    offline_byte: int | None = None,
    error_byte: int | None = None,
    paper_byte: int | None = None,
    *,
    drawer_sensor_open_high: bool | None = None,
) -> RealtimeStatus:
    """Combine DLE EOT 1..4 response bytes into a structured RealtimeStatus."""
    offline, drawer_pin_high = parse_printer_status(printer_byte)
    drawer_open: bool | None = None
    if drawer_sensor_open_high is not None:
        drawer_open = drawer_pin_high if drawer_sensor_open_high else not drawer_pin_high

    cover_open: bool | None = None
    paper_end: bool | None = None
    paper_near_end: bool | None = None
    error: bool | None = None
    if offline_byte is not None:
        cover_open, offline_paper_end, offline_error = parse_offline_status(offline_byte)
        paper_end = offline_paper_end
        error = offline_error
    if error_byte is not None:
        error_flag = parse_error_status(error_byte)
        error = error_flag if error is None else (error or error_flag)
    if paper_byte is not None:
        sensor_paper_end, paper_near_end = parse_paper_status(paper_byte)
        paper_end = sensor_paper_end if paper_end is None else (paper_end or sensor_paper_end)
    complete = offline_byte is not None and error_byte is not None and paper_byte is not None
    return RealtimeStatus(
        offline=offline,
        drawer_pin_high=drawer_pin_high,
        drawer_open=drawer_open,
        cover_open=cover_open,
        paper_end=paper_end,
        paper_near_end=paper_near_end,
        error=error,
        complete=complete,
    )


def readiness_from_escpos(
    printer_byte: int,
    offline_byte: int | None = None,
    error_byte: int | None = None,
    paper_byte: int | None = None,
    *,
    drawer_sensor_open_high: bool | None = None,
) -> PrinterReadiness:
    """Convert DLE EOT 1..4 response bytes into a PrinterReadiness.

    Known faults in any received byte are preserved immediately. Affirmative
    ``ready`` requires all four DLE EOT bytes; partial responses without a fault
    return ``unknown`` instead of fabricating readiness.
    """
    status = parse_realtime_status(
        printer_byte,
        offline_byte,
        error_byte,
        paper_byte,
        drawer_sensor_open_high=drawer_sensor_open_high,
    )
    if status.cover_open:
        return PrinterReadiness("cover_open", "The printer cover is open.", drawer_open=status.drawer_open)
    if status.paper_end:
        return PrinterReadiness("paper_out", "The printer is out of paper.", drawer_open=status.drawer_open)
    if status.error:
        return PrinterReadiness("offline", "The printer reported a hardware error.", drawer_open=status.drawer_open)
    if status.offline:
        return PrinterReadiness("offline", "The printer is offline.", drawer_open=status.drawer_open)
    if not status.complete:
        return PrinterReadiness("unknown", drawer_open=status.drawer_open)
    return PrinterReadiness("ready", drawer_open=status.drawer_open)


# What the till's own text uses and PC437/PC858 lacks or a font draws badly.
PLAIN = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\u2019": "'", "\u2018": "'", "\u00d7": "x"})

# Safe ASCII ISO-code fallbacks for currency glyphs when the active codepage lacks them.
CURRENCY_FALLBACKS: dict[str, str] = {
    "\u20ac": "EUR ",
    "\u00a3": "GBP ",
    "\u00a5": "JPY ",
}

CODEPAGE_TABLES: dict[str, bytes] = {
    "cp437": TABLE_437,
    "cp858": TABLE_858,
}

_PREFIX_TOKENS = sorted(
    {
        *(spec.symbol for spec in CURRENCIES.values() if spec.placement == "prefix"),
        *(spec.escpos_fallback.strip() for spec in CURRENCIES.values()),
        *(token.strip() for token in CURRENCY_FALLBACKS.values()),
        *CURRENCIES.keys(),
    },
    key=len,
    reverse=True,
)
_SUFFIX_TOKENS = sorted(
    {
        *(spec.symbol for spec in CURRENCIES.values() if spec.placement == "suffix"),
        *(spec.escpos_fallback.strip() for spec in CURRENCIES.values() if spec.placement == "suffix"),
        *(spec.code for spec in CURRENCIES.values() if spec.placement == "suffix"),
    },
    key=len,
    reverse=True,
)
_NUMBER_RE = r"\d[\d,]*(?:\.\d+)?"
_PREFIX_RE = "|".join(re.escape(token) for token in _PREFIX_TOKENS)
_SUFFIX_RE = "|".join(re.escape(token) for token in _SUFFIX_TOKENS)
_AMOUNT_RE = re.compile(
    rf"^(?:Ref\s+)?[+-]?(?:(?:{_PREFIX_RE})\s*{_NUMBER_RE}|{_NUMBER_RE}\s*(?:{_SUFFIX_RE}))(?:\s+(?:over|short))?$"
)


def plain(
    text: str,
    *,
    encoding: str = "cp437",
    fallbacks: Mapping[str, str] | None = None,
) -> str:
    """`text` with every character the printer's table lacks replaced by the nearest it has."""
    glyph_fallbacks = CURRENCY_FALLBACKS if fallbacks is None else fallbacks
    out = []
    for char in text.translate(PLAIN):
        if not char.isprintable():
            continue  # a control character in a product name must not become a printer command
        try:
            char.encode(encoding)
        except UnicodeEncodeError:
            if char in glyph_fallbacks:
                char = glyph_fallbacks[char]
            else:
                bare = unicodedata.normalize("NFKD", char).encode("ascii", "ignore").decode()
                char = bare or "?"
        out.append(char)
    return "".join(out)


def _looks_like_amount(left: str, amount: str) -> bool:
    """Whether the right-hand segment after '  ' is a monetary figure to right-align."""
    stripped_left = left.rstrip()
    if not stripped_left or not amount:
        return False
    if stripped_left.endswith("\u00b7"):
        return False
    return _AMOUNT_RE.fullmatch(amount.strip()) is not None


def lay_out(
    line: str,
    columns: int,
    *,
    encoding: str = "cp437",
    fallbacks: Mapping[str, str] | None = None,
) -> list[str]:
    """Fit one receipt line to the paper, with an amount after the last two spaces set against the right edge."""
    text = plain(line, encoding=encoding, fallbacks=fallbacks)
    left, gap, amount = text.rpartition("  ")
    if not gap or not _looks_like_amount(left, amount) or len(amount) >= columns:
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


def render_receipt_lines(
    lines: Sequence[str],
    columns: int,
    *,
    currency: CurrencySpec | str | None = None,
) -> tuple[str, ...]:
    """Return the exact wrapped, codepage-sanitized lines that ESC/POS prints for `columns`."""
    spec = currency_spec(currency)
    encoding = spec.escpos_codepage if spec.escpos_codepage in CODEPAGE_TABLES else "cp437"
    fallbacks = {**CURRENCY_FALLBACKS, spec.symbol: spec.escpos_fallback}
    return tuple(row for line in lines for row in lay_out(line, columns, encoding=encoding, fallbacks=fallbacks))


def receipt(
    lines: Sequence[str],
    columns: int,
    *,
    currency: CurrencySpec | str | None = None,
    barcode: str = "",
    logo: bytes = b"",
) -> bytes:
    spec = currency_spec(currency)
    encoding = spec.escpos_codepage if spec.escpos_codepage in CODEPAGE_TABLES else "cp437"
    table = CODEPAGE_TABLES[encoding]
    head = b""
    if logo:
        bitmap = dither_logo_for_receipt(logo, columns=columns)
        if bitmap is not None:
            head = raster_image(bitmap)
    rows = render_receipt_lines(lines, columns, currency=spec)
    body = "".join(row + "\n" for row in rows).encode(encoding)
    tail = code128(barcode) if barcode else b""
    return RESET + table + head + body + tail + FEED_AND_CUT
