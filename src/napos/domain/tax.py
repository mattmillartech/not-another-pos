"""Sales tax, set for the whole till and per item.

The till has an on/off switch, a list of rates, a default rate and whether shelf
prices already include tax. Each product uses the default, no tax, or one rate.
Rates are in hundredths of a percent, so 7.25% is 725.
"""

from __future__ import annotations

from dataclasses import dataclass

NO_TAX = "none"


@dataclass(frozen=True)
class TaxRate:
    key: str
    name: str
    points: int


@dataclass(frozen=True)
class TaxSettings:
    enabled: bool = False
    included: bool = False  # shelf prices already contain the tax
    rates: tuple[TaxRate, ...] = ()
    default: str = ""  # a rate key; empty means no tax unless an item names a rate

    def rate_for(self, choice: str) -> TaxRate | None:
        """The rate for a product set to `choice`: empty for the default, "none", or a rate key."""
        key = choice or self.default
        if not self.enabled or not key or key == NO_TAX:
            return None
        for rate in self.rates:
            if rate.key == key:
                return rate
        raise KeyError(f"no tax rate called {key!r}")


def tax_on(amount: int, points: int, included: bool) -> int:
    """Tax in `amount` cents (when included) or to add to it, halves up."""
    if amount < 0 or points < 0:
        raise ValueError("tax needs a non-negative amount and rate")
    if included:
        divisor = 10000 + points
        return amount - (amount * 10000 * 2 + divisor) // (divisor * 2)
    return (amount * points + 5000) // 10000
