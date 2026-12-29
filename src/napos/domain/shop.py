"""Shop identity, receipt text, and regional cash rounding settings."""

from __future__ import annotations

from dataclasses import dataclass

from .money import DEFAULT_CURRENCY, currency_spec

MAX_HEADER_LINES = 2


@dataclass(frozen=True)
class ShopProfile:
    """The shop's identity, receipt header/footer text, cash rounding rule, and currency."""

    name: str = ""
    receipt_header: str = ""
    receipt_footer: str = ""
    cash_step: int = 1
    currency_code: str = DEFAULT_CURRENCY

    @property
    def header_lines(self) -> tuple[str, ...]:
        """Non-empty plain-text header lines, in order."""
        return tuple(clean for raw in self.receipt_header.splitlines() if (clean := " ".join(raw.split())))

    def normalized(self) -> ShopProfile:
        """Return a copy with whitespace cleaned and empty header lines omitted."""
        lines = self.header_lines
        code = self.currency_code.strip().upper() or DEFAULT_CURRENCY
        return ShopProfile(
            name=" ".join(self.name.split()),
            receipt_header="\n".join(lines),
            receipt_footer=" ".join(self.receipt_footer.split()),
            cash_step=self.cash_step,
            currency_code=code,
        )

    def check(self) -> None:
        spec = currency_spec(self.currency_code)
        if isinstance(self.cash_step, bool) or self.cash_step not in spec.cash_steps:
            raise ValueError(f"cash rounding step must be one of {spec.cash_steps}")
        if "\n" in self.name or "\r" in self.name:
            raise ValueError("shop name must be a single line")
        if "\n" in self.receipt_footer or "\r" in self.receipt_footer:
            raise ValueError("receipt footer must be a single line")
        if len(self.header_lines) > MAX_HEADER_LINES:
            raise ValueError(f"receipt header can have at most {MAX_HEADER_LINES} lines")
