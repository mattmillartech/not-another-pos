"""The bytes an ESC/POS receipt printer takes, and the cash drawer plugged into it. No input or output here."""

from __future__ import annotations

import textwrap
import unicodedata
from collections.abc import Sequence

ESC = b"\x1b"
GS = b"\x1d"
RESET = ESC + b"@"
TABLE_437 = ESC + b"t\x00"  # code table 0 is PC437 on every ESC/POS printer, so cp437 text matches it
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


def receipt(lines: Sequence[str], columns: int) -> bytes:
    rows = [row for line in lines for row in lay_out(line, columns)]
    return RESET + TABLE_437 + "".join(row + "\n" for row in rows).encode("cp437") + FEED_AND_CUT
