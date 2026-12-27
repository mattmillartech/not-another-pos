"""The sale in progress: lines, payments and what is still due."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .discount import Discount, shares
from .money import ONE, line_total, round_cash
from .refunds import CARDS, CASH, INVOICE, Method
from .scale import TARE_SOURCES
from .tax import TaxSettings, tax_on


@dataclass(frozen=True)
class Product:
    key: str
    name: str
    price: int  # cents per unit
    category: str
    weighed: bool = False
    unit: str = ""
    stock: int | None = None  # thousandths; None means not counted
    voucher_ok: bool = False
    tax: str = ""  # empty for the till's default, "none", or a rate key
    hidden: bool = False  # kept for past sales, but not offered on the sale screen
    tare: int = 0  # default container tare in thousandths of `unit`

    def __post_init__(self) -> None:
        if self.tare < 0:
            raise ValueError("tare weight cannot be negative")
        if self.tare > 0 and not self.weighed:
            raise ValueError("only weighed products can have a default tare weight")


@dataclass
class Line:
    product: Product
    quantity: int  # billed quantity; for weighed lines this is the net weight
    typed_weight: bool = False
    tax_points: int = 0  # the rate when the line was added
    tax_included: bool = False
    off: int = 0  # its share of a discount on the sale
    gross_weight: int = 0  # thousandths; for weighed lines equals quantity + tare_weight
    tare_weight: int = 0  # thousandths
    tare_source: str = ""  # "", "preset", "scale", or "manual"

    def __post_init__(self) -> None:
        if self.tare_weight < 0:
            raise ValueError("tare weight cannot be negative")
        if self.tare_source not in TARE_SOURCES:
            raise ValueError(f"unknown tare source: {self.tare_source!r}")
        if self.product.weighed:
            if self.gross_weight == 0:
                self.gross_weight = self.quantity + self.tare_weight
            elif self.gross_weight != self.quantity + self.tare_weight:
                raise ValueError("gross weight must equal net weight plus tare weight")
        elif self.tare_weight or self.gross_weight or self.tare_source:
            raise ValueError("non-weighed lines cannot have tare or gross weight")

    @property
    def shelf_total(self) -> int:
        return line_total(self.product.price, self.quantity)

    @property
    def total(self) -> int:
        """Shelf price times quantity, less its share of any discount."""
        return self.shelf_total - self.off

    @property
    def tax(self) -> int:
        return tax_on(self.total, self.tax_points, self.tax_included)

    @property
    def gross(self) -> int:
        """What the customer pays for this line."""
        return self.total if self.tax_included else self.total + self.tax


@dataclass(frozen=True)
class Payment:
    method: str
    applied: int  # cents of the sale this payment covers
    received: int = 0  # cash handed over, or face value of vouchers
    rules: Method | None = None  # the method's rules when the payment was taken

    @property
    def change(self) -> int:
        return self.received - self.applied if self.method == "Cash" else 0

    @property
    def unused(self) -> int:
        """Voucher value given up, because vouchers give no change."""
        return 0 if self.method == "Cash" else max(self.received - self.applied, 0)


@dataclass
class Sale:
    cash_step: int = 1
    tax: TaxSettings = field(default_factory=TaxSettings)
    lines: list[Line] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    rounding: int = 0  # cash rounding applied to this sale, may be negative
    pending: Payment | None = None  # a card payment whose outcome is not known yet
    methods: dict[str, Method] = field(default_factory=dict)  # the till's configured methods
    discount: Discount | None = None

    @property
    def shelf_total(self) -> int:
        return sum(line.shelf_total for line in self.lines)

    @property
    def discount_total(self) -> int:
        return self.discount.off(self.shelf_total) if self.discount else 0

    def priced(self) -> list[Line]:
        """The lines as they will be charged, each with its share of the discount."""
        offs = shares(self.discount_total, [line.shelf_total for line in self.lines])
        return [replace(line, off=off) for line, off in zip(self.lines, offs)]

    @property
    def total(self) -> int:
        return sum(line.gross for line in self.priced())

    @property
    def tax_total(self) -> int:
        return sum(line.tax for line in self.priced())

    def set_discount(self, discount: Discount | None) -> None:
        self._editable()
        self.discount = discount

    @property
    def paid(self) -> int:
        return sum(payment.applied for payment in self.payments)

    @property
    def due(self) -> int:
        return self.total + self.rounding - self.paid

    @property
    def complete(self) -> bool:
        paid_up = bool(self.payments) or self.total == 0  # a sale discounted to nothing needs no payment
        return bool(self.lines) and paid_up and self.due == 0 and self.pending is None

    @property
    def frozen(self) -> bool:
        """No changes to the basket once money has been taken or may have been."""
        return bool(self.payments) or self.pending is not None

    @property
    def cash_due(self) -> int:
        return round_cash(self.due, self.cash_step)

    @property
    def voucher_due(self) -> int:
        """The most that vouchers may still cover: unpaid eligible goods only."""
        eligible = sum(line.gross for line in self.priced() if line.product.voucher_ok)
        used = sum(p.applied for p in self.payments if p.rules and p.rules.restricted)
        return max(min(eligible - used, self.due), 0)

    def _editable(self) -> None:
        if self.frozen:
            raise ValueError("the basket is frozen once a payment is taken or pending")

    def rules_for(self, method: str) -> Method:
        """The method's rules, checked before any money is taken."""
        if method in self.methods:
            return self.methods[method]
        if method in (CASH, INVOICE, *CARDS):
            return Method(method)
        raise ValueError(f"payment method {method!r} is not set up")

    def _exact(self, method: str, amount: int) -> Payment:
        """A payment of an exact amount, checked against the method's limits."""
        if not 0 < amount <= self.due:
            raise ValueError("amount must be above zero and no more than the amount due")
        rules = self.rules_for(method)
        if rules.denomination:
            raise ValueError("vouchers are taken whole, not as an amount")
        if rules.restricted and amount > self.voucher_due:
            raise ValueError("that method pays only for marked products")
        return Payment(method, amount, amount, rules)

    def _no_pending(self) -> None:
        if self.pending is not None:
            raise ValueError("settle the pending card payment first")

    def add(
        self,
        product: Product,
        quantity: int = ONE,
        typed_weight: bool = False,
        tare_weight: int = 0,
        tare_source: str = "",
    ) -> None:
        self._editable()
        if quantity <= 0:
            raise ValueError("quantity must be above zero")
        if tare_weight < 0:
            raise ValueError("tare weight cannot be negative")
        if tare_weight > 0 and not product.weighed:
            raise ValueError("only weighed products can have a tare weight")
        if tare_weight > 0 and not tare_source:
            raise ValueError("a non-zero tare weight needs a tare source")
        source = tare_source if tare_weight > 0 else ""
        rate = self.tax.rate_for(product.tax)
        gross_weight = quantity + tare_weight if product.weighed else 0
        new = Line(
            product,
            quantity,
            typed_weight,
            rate.points if rate else 0,
            bool(rate) and self.tax.included,
            gross_weight=gross_weight,
            tare_weight=tare_weight,
            tare_source=source,
        )
        if not product.weighed:
            for line in self.lines:
                # A change to the product or its tax applies to new lines only.
                same = replace(line.product, stock=None) == replace(product, stock=None)
                if same and (line.tax_points, line.tax_included) == (new.tax_points, new.tax_included):
                    line.quantity += quantity
                    return
        self.lines.append(new)

    def add_weighed(
        self,
        product: Product,
        gross_weight: int,
        tare_weight: int = 0,
        tare_source: str = "",
        typed_weight: bool = False,
    ) -> None:
        """Add a weighed item billed strictly on net weight (gross minus tare)."""
        if not product.weighed:
            raise ValueError("product is not sold by weight")
        if gross_weight <= 0:
            raise ValueError("gross weight must be above zero")
        if tare_weight < 0:
            raise ValueError("tare weight cannot be negative")
        net = gross_weight - tare_weight
        if net <= 0:
            raise ValueError("net weight must be above zero")
        self.add(product, net, typed_weight=typed_weight, tare_weight=tare_weight, tare_source=tare_source)

    def set_quantity(
        self,
        index: int,
        quantity: int,
        *,
        tare_weight: int | None = None,
        tare_source: str | None = None,
        typed_weight: bool | None = None,
    ) -> None:
        self._editable()
        if quantity <= 0:
            raise ValueError("quantity must be above zero")
        line = self.lines[index]
        if line.product.weighed:
            new_tare = line.tare_weight if tare_weight is None else tare_weight
            if new_tare < 0:
                raise ValueError("tare weight cannot be negative")
            new_source = line.tare_source if tare_source is None else tare_source
            if new_tare > 0 and not new_source:
                raise ValueError("a non-zero tare weight needs a tare source")
            if new_source not in TARE_SOURCES:
                raise ValueError(f"unknown tare source: {new_source!r}")
            line.quantity = quantity
            line.tare_weight = new_tare
            line.tare_source = new_source if new_tare > 0 else ""
            line.gross_weight = quantity + new_tare
            if typed_weight is not None:
                line.typed_weight = typed_weight
        else:
            line.quantity = quantity

    def remove(self, index: int) -> None:
        self._editable()
        del self.lines[index]

    def in_basket(self, key: str) -> int:
        return sum(line.quantity for line in self.lines if line.product.key == key)

    def pay_cash(self, received: int) -> Payment:
        """Take cash. Less than the amount due pays part of the sale.

        The amount must be one that can be paid in coins. A balance too small for
        any coin rounds to nothing, and is settled by taking 0.
        """
        self._no_pending()
        owed = self.cash_due
        if self.due <= 0 or received % self.cash_step or received < 0 or (received == 0 and owed > 0):
            raise ValueError("not an amount of cash that can be taken")
        rules = self.rules_for(CASH)
        if received >= owed:
            self.rounding += owed - self.due
            payment = Payment(CASH, owed, received, rules)
        else:
            payment = Payment(CASH, received, received, rules)
        self.payments.append(payment)
        return payment

    def pay_exact(self, method: str, amount: int) -> Payment:
        """A card or invoice payment of `amount`, never more than is due."""
        self._no_pending()
        payment = self._exact(method, amount)
        self.payments.append(payment)
        return payment

    def start_card(self, method: str, amount: int) -> None:
        """Note a card payment before the amount goes into the terminal."""
        self._no_pending()
        self.pending = self._exact(method, amount)

    def settle_card(self, approved: bool) -> None:
        if self.pending is None:
            raise ValueError("no card payment is pending")
        if approved:
            self.payments.append(self.pending)
        self.pending = None

    def pay_vouchers(self, face_value: int) -> Payment:
        self._no_pending()
        rules = self.rules_for("Voucher")
        if not rules.denomination or face_value % rules.denomination:
            raise ValueError("vouchers are taken whole")
        applied = min(face_value, self.voucher_due)
        if face_value <= 0 or applied <= 0:
            raise ValueError("vouchers cannot cover anything on this sale")
        payment = Payment("Voucher", applied, face_value, rules)
        self.payments.append(payment)
        return payment
