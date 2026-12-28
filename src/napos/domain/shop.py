"""Shop identity, receipt text, and regional cash rounding settings."""

from __future__ import annotations

from dataclasses import dataclass

from .money import CASH_STEPS

MAX_HEADER_LINES = 2

RECEIPT_ASK = "ask"
RECEIPT_AUTO_PRINT = "auto_print"
RECEIPT_AUTO_QR = "auto_qr"
RECEIPT_NONE = "none"
RECEIPT_MODES = (RECEIPT_ASK, RECEIPT_AUTO_PRINT, RECEIPT_AUTO_QR, RECEIPT_NONE)


@dataclass(frozen=True)
class ShopProfile:
    """The shop's identity, receipt header/footer text, cash rounding, and default receipt mode."""

    name: str = ""
    receipt_header: str = ""
    receipt_footer: str = ""
    cash_step: int = 1
    receipt_mode: str = RECEIPT_AUTO_PRINT

    @property
    def header_lines(self) -> tuple[str, ...]:
        """Non-empty plain-text header lines, in order."""
        return tuple(clean for raw in self.receipt_header.splitlines() if (clean := " ".join(raw.split())))

    def normalized(self) -> ShopProfile:
        """Return a copy with whitespace cleaned and empty header lines omitted."""
        lines = self.header_lines
        return ShopProfile(
            name=" ".join(self.name.split()),
            receipt_header="\n".join(lines),
            receipt_footer=" ".join(self.receipt_footer.split()),
            cash_step=self.cash_step,
            receipt_mode=self.receipt_mode,
        )

    def check(self) -> None:
        if isinstance(self.cash_step, bool) or self.cash_step not in CASH_STEPS:
            raise ValueError(f"cash rounding step must be one of {CASH_STEPS}")
        if self.receipt_mode not in RECEIPT_MODES:
            raise ValueError(f"receipt mode must be one of {RECEIPT_MODES}")
        if "\n" in self.name or "\r" in self.name:
            raise ValueError("shop name must be a single line")
        if "\n" in self.receipt_footer or "\r" in self.receipt_footer:
            raise ValueError("receipt footer must be a single line")
        if len(self.header_lines) > MAX_HEADER_LINES:
            raise ValueError(f"receipt header can have at most {MAX_HEADER_LINES} lines")
