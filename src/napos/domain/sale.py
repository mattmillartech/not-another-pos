"""The sale in progress: lines, payments and what is still due."""

from __future__ import annotations

from dataclasses import dataclass, field

from .money import ONE, line_total, round_cash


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


@dataclass
class Line:
    product: Product
    quantity: int
    typed_weight: bool = False

    @property
    def total(self) -> int:
        return line_total(self.product.price, self.quantity)


@dataclass(frozen=True)
class Payment:
    method: str
    applied: int  # cents of the sale this payment covers
    received: int = 0  # cash handed over, or face value of vouchers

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
    lines: list[Line] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    rounding: int = 0  # cash rounding applied to this sale, may be negative

    @property
    def total(self) -> int:
        return sum(line.total for line in self.lines)

    @property
    def paid(self) -> int:
        return sum(payment.applied for payment in self.payments)

    @property
    def due(self) -> int:
        return self.total + self.rounding - self.paid

    @property
    def complete(self) -> bool:
        return bool(self.lines) and bool(self.payments) and self.due == 0

    @property
    def cash_due(self) -> int:
        return round_cash(self.due, self.cash_step)

    @property
    def voucher_due(self) -> int:
        """The most that vouchers may still cover: unpaid eligible goods only."""
        eligible = sum(line.total for line in self.lines if line.product.voucher_ok)
        used = sum(p.applied for p in self.payments if p.method == "Voucher")
        return max(min(eligible - used, self.due), 0)

    def _editable(self) -> None:
        if self.payments:
            raise ValueError("the basket is frozen once a payment is taken")

    def add(self, product: Product, quantity: int = ONE, typed_weight: bool = False) -> None:
        self._editable()
        if quantity <= 0:
            raise ValueError("quantity must be above zero")
        if not product.weighed:
            for line in self.lines:
                # A changed price applies to new lines only.
                if line.product.key == product.key and line.product.price == product.price:
                    line.quantity += quantity
                    return
        self.lines.append(Line(product, quantity, typed_weight))

    def set_quantity(self, index: int, quantity: int) -> None:
        self._editable()
        if quantity <= 0:
            raise ValueError("quantity must be above zero")
        self.lines[index].quantity = quantity

    def remove(self, index: int) -> None:
        self._editable()
        del self.lines[index]

    def in_basket(self, key: str) -> int:
        return sum(line.quantity for line in self.lines if line.product.key == key)

    def pay_cash(self, received: int) -> Payment:
        """Take cash. Less than the amount due pays part of the sale."""
        if received <= 0 or self.due <= 0:
            raise ValueError("nothing to take")
        owed = self.cash_due
        if received >= owed:
            self.rounding += owed - self.due
            payment = Payment("Cash", owed, received)
        else:
            payment = Payment("Cash", received, received)
        self.payments.append(payment)
        return payment

    def pay_exact(self, method: str, amount: int) -> Payment:
        """A card or invoice payment of `amount`, never more than is due."""
        if not 0 < amount <= self.due:
            raise ValueError("amount must be above zero and no more than the amount due")
        payment = Payment(method, amount, amount)
        self.payments.append(payment)
        return payment

    def pay_vouchers(self, face_value: int) -> Payment:
        applied = min(face_value, self.voucher_due)
        if face_value <= 0 or applied <= 0:
            raise ValueError("vouchers cannot cover anything on this sale")
        payment = Payment("Voucher", applied, face_value)
        self.payments.append(payment)
        return payment
