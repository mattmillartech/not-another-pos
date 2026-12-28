"""What to give back when goods come back.

The rules, in the order they bind:

1. A method that pays only for marked products can never be left paying for
   more than the marked products the customer keeps.
2. The goods kept are never left underpaid.
3. Money goes back first; vouchers go back whole.

A method that is restricted, or must be refunded in its own form, is "held".
One programme of fixed-value vouchers, and one method for marked products, can
be held on a sale; see `clash`.

Money is tracked by the method that paid it: an invoice is reduced first, then
cards, then cash, so cash never leaves the drawer for money not received. An
invoice paid since gives back the way it was paid, which the caller sees to.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

CASH = "Cash"
INVOICE = "Invoice"  # money not yet received: until it is paid, a return reduces what is owed
CARDS = ("Debit", "Credit")  # given back on the card; anything else of this kind is given back as cash
EXCHANGE_CREDIT = "Exchange"  # internal credit offsetting a return against a replacement sale


@dataclass(frozen=True)
class Method:
    key: str
    denomination: int = 0  # face value of one voucher; 0 means any amount
    restricted: bool = False  # pays only for marked products
    same_form: bool = False  # refunded only in this method
    change: bool = False  # what it is worth beyond the amount due is given back in cash

    @property
    def held(self) -> bool:
        return self.restricted or self.same_form


def clash(methods: Iterable[Method]) -> bool:
    """Whether these cannot pay for one sale together, because no refund of it could keep every rule."""
    held = {method for method in methods if method.held}
    return sum(method.denomination > 0 for method in held) > 1 or sum(method.restricted for method in held) > 1


@dataclass(frozen=True)
class SoldLine:
    net: int  # cents paid for the line, after discounts
    quantity: int  # thousandths
    eligible: frozenset[str] = frozenset()  # restricted methods that could pay for it
    returned: int = 0
    returned_amount: int = 0


@dataclass(frozen=True)
class Tender:
    """What one method covered on the original sale."""

    method: Method
    applied: int
    vouchers: int = 0
    payment: int = 0  # which payment on the sale, so two cards are not treated as one


@dataclass(frozen=True)
class MethodReturn:
    key: str
    amount: int  # cents of the sale this settles
    vouchers: int = 0
    forfeited: int = 0  # cents the customer chose to give up
    payment: int = 0  # for card money or an invoice, the payment it goes back to


@dataclass(frozen=True)
class Refunded:
    """A refund already made against the sale."""

    money_parts: tuple[MethodReturn, ...] = ()  # money given back, by the payment it came from
    methods: tuple[MethodReturn, ...] = ()  # held methods

    @property
    def money(self) -> int:
        return sum(part.amount for part in self.money_parts)


@dataclass(frozen=True)
class Choice:
    money: int  # cents to give back as money, before cash rounding
    methods: tuple[MethodReturn, ...] = ()
    money_parts: tuple[MethodReturn, ...] = ()
    # Cash rounding of the sale that goes back, or stays, through a held method that gave change: what
    # `methods` hand back beyond the value of the goods they settle.
    rounding: int = 0

    @property
    def vouchers(self) -> int:
        return sum(part.vouchers for part in self.methods)

    @property
    def forfeited(self) -> int:
        return sum(part.forfeited for part in self.methods)


@dataclass(frozen=True)
class Plan:
    amount: int  # value of the goods coming back
    line_amounts: tuple[int, ...]
    choices: tuple[Choice, ...]  # the usual one first; a second only if it gives more money


class RefundBlocked(ValueError):
    """The refund needs a person to sort it out."""


def line_refund(line: SoldLine, quantity: int) -> int:
    """Value of returning `quantity` more of a line, so that a full return is exact."""
    if quantity < 0 or line.returned + quantity > line.quantity:
        raise ValueError("cannot return more than was sold")
    if not quantity:
        return 0
    after = line.returned + quantity
    if after == line.quantity:
        return line.net - line.returned_amount
    value = (line.net * after * 2 + line.quantity) // (line.quantity * 2)  # halves up
    return value - line.returned_amount


def plan_refund(
    lines: Sequence[SoldLine],
    tenders: Sequence[Tender],
    quantities: Sequence[int],
    past: Sequence[Refunded] = (),
    rounding: int = 0,
) -> Plan:
    """Work out what to give back for `quantities` of each line.

    `rounding` is the cash rounding on the original sale: cash is counted at its
    unrounded value here, and the money given back is rounded by the caller. It was
    made by the last payment, in cash or by giving change in cash. A held method that
    made it gets back what it really paid: no more at any time, and all of it once
    everything is back.
    """
    if len(quantities) != len(lines):
        raise ValueError("one quantity per line")
    rounded: Method | None = None  # a held method whose change made the rounding
    held_rounding = 0
    if rounding and tenders and tenders[-1].method.change:
        if tenders[-1].method.held:
            rounded, held_rounding = tenders[-1].method, rounding
        tenders = [*tenders[:-1], replace(tenders[-1], applied=tenders[-1].applied - rounding)]
        rounding = 0
    amounts = tuple(line_refund(line, quantity) for line, quantity in zip(lines, quantities, strict=True))
    amount = sum(amounts)
    kept_goods = sum(line.net - line.returned_amount - back for line, back in zip(lines, amounts, strict=True))

    # Money that can still be given back. Each card payment is kept apart, and so is an invoice.
    paid: dict[tuple[str, int], int] = {}

    def slot(key: str, payment: int) -> tuple[str, int]:
        return (key, payment if key in (*CARDS, INVOICE) else 0)

    for tender in tenders:
        if not tender.method.held:
            found = slot(tender.method.key, tender.payment)
            paid[found] = paid.get(found, 0) + tender.applied
    if rounding:
        paid[(CASH, 0)] = paid.get((CASH, 0), 0) - rounding
    for refund in past:
        for part in refund.money_parts:
            found = slot(part.key, part.payment)
            paid[found] = paid.get(found, 0) - part.amount
    # Invoice first, then cards, then everything that is handed back as cash.
    order = sorted(paid, key=lambda s: (0 if s[0] == INVOICE else 1 if s[0] in CARDS else 2, s[0] == CASH, s[1]))
    money_left = sum(max(0, paid[found]) for found in order)

    def by_method(money: int) -> tuple[MethodReturn, ...]:
        parts = []
        for found in order:
            take = max(0, min(paid[found], money))
            money -= take
            if take:
                parts.append(MethodReturn(found[0], take, payment=found[1]))
        return tuple(parts)

    held: list[tuple[Method, int, int, int]] = []  # method, still applied, must return, vouchers left
    for method in dict.fromkeys(t.method for t in tenders if t.method.held):
        mine = [t for t in tenders if t.method == method]
        returned = [part for refund in past for part in refund.methods if part.key == method.key]
        left = max(0, sum(t.applied for t in mine) - sum(p.amount + p.forfeited for p in returned))
        if method.restricted:
            may_keep = sum(
                line.net - line.returned_amount - back
                for line, back in zip(lines, amounts, strict=True)
                if method.key in line.eligible
            )
        else:
            may_keep = kept_goods
        if method == rounded:
            # What it really paid may run out a few cents before the goods do.
            left = min(left, sum(line.net - line.returned_amount for line in lines))
        vouchers = sum(t.vouchers for t in mine) - sum(p.vouchers for p in returned)
        held.append((method, left, max(0, left - may_keep), vouchers))

    def as_paid(choice: Choice) -> Choice:
        """Turn the value the rounding method settles into what it gets back."""
        if rounded is None:
            return choice
        paid_with_it = sum(t.applied for t in tenders if t.method == rounded) + held_rounding
        given = sum(p.amount + p.forfeited for refund in past for p in refund.methods if p.key == rounded.key)
        planned = sum(p.amount for p in choice.methods if p.key == rounded.key)
        everything = all(line.returned + q == line.quantity for line, q in zip(lines, quantities, strict=True))
        back = max(0, min(planned + held_rounding if everything else planned, paid_with_it - given))
        parts = tuple(p for p in choice.methods if p.key != rounded.key)
        if back:
            parts = (*parts, MethodReturn(rounded.key, back))
        return replace(choice, methods=parts, rounding=back - planned)

    programmes = [entry for entry in held if entry[0].denomination]
    if clash(entry[0] for entry in held):
        raise RefundBlocked("more than one voucher or marked-products method on one sale")

    others = [entry for entry in held if not entry[0].denomination]  # any amount, such as a gift card
    others_left = sum(left for _, left, _, _ in others)
    others_must = sum(must for _, _, must, _ in others)

    def split(voucher_side: int) -> tuple[int, int]:
        """Money and any-amount value to give back beside `voucher_side` cents."""
        money = max(0, min(money_left, amount - voucher_side - others_must))
        other = min(others_left, max(others_must, amount - voucher_side - money))
        return money, other

    def shares(total: int) -> list[MethodReturn]:
        """Give each any-amount method what it must have, then the rest in order."""
        spare = total - others_must
        parts = []
        for method, left, must, _ in others:
            extra = max(0, min(spare, left - must))
            spare -= extra
            if must + extra:
                parts.append(MethodReturn(method.key, must + extra))
        return parts

    if not programmes:
        money, other = split(0)
        if money + other != amount:
            raise RefundBlocked("the payments on this sale cannot cover the refund")
        return Plan(amount, amounts, (as_paid(Choice(money, tuple(shares(other)), by_method(money))),))

    method, left, must, vouchers = programmes[0]
    face = method.denomination
    need = max(must, amount - others_left - money_left, 0)
    up = min(-(-need // face), vouchers)
    down = min(need // face, vouchers)

    def make(count: int) -> tuple[Choice, bool]:
        value = count * face
        money, other = split(min(max(value, must), left))
        side = amount - money - other  # what the vouchers settle, or the customer gives up
        if side > left:
            raise RefundBlocked("the payments on this sale cannot cover the refund")
        settled = min(value, side)
        parts = shares(other)
        if count or side:
            parts.append(MethodReturn(method.key, settled, count, side - settled))
        still_paid = (vouchers - count) * face + (money_left - money) + (others_left - other)
        return Choice(money, tuple(parts), by_method(money)), still_paid < kept_goods

    more, underpays = make(up)
    fewer, _ = make(down)
    if underpays:
        choices: tuple[Choice, ...] = (fewer,)
    elif up != down and fewer.money > more.money:
        # One voucher fewer is offered only when it puts more money in the customer's hand.
        choices = (more, fewer)
    else:
        choices = (more,)
    return Plan(amount, amounts, tuple(as_paid(choice) for choice in choices))


def split_exchange_choice(choice: Choice, credit_offset: int) -> tuple[Choice, Choice]:
    """Split a refund `Choice` into `(net_choice, credit_choice)` for an exchange.

    `net_choice` is the remaining net difference handed back immediately when the
    replacement costs less than the returned goods (following `plan_refund`'s priority:
    invoices, then cards, then cash, then held methods). `credit_choice` holds the
    exact original tenders from `choice` that fund `credit_offset` on the replacement
    sale, so returning the replacement later refunds those real tenders rather than an
    internal exchange method.
    """
    if credit_offset <= 0:
        return choice, Choice(0)
    return_total = choice.money - choice.rounding + sum(p.amount + p.forfeited for p in choice.methods)
    net_back = return_total - credit_offset
    if net_back <= 0:
        return Choice(0), choice

    remaining = net_back
    net_money_parts: list[MethodReturn] = []
    credit_money_parts: list[MethodReturn] = []
    for part in choice.money_parts:
        take = min(part.amount, remaining)
        if take > 0:
            net_money_parts.append(MethodReturn(part.key, take, payment=part.payment))
            remaining -= take
        left = part.amount - take
        if left > 0:
            credit_money_parts.append(MethodReturn(part.key, left, payment=part.payment))

    net_methods: list[MethodReturn] = []
    credit_methods: list[MethodReturn] = []
    for part in choice.methods:
        if remaining > 0:
            if part.vouchers:
                raise RefundBlocked("cannot split a fixed-value voucher on a partial net exchange refund")
            take = min(part.amount, remaining)
            if take > 0:
                net_methods.append(MethodReturn(part.key, take, payment=part.payment))
                remaining -= take
            left = part.amount - take
            if left > 0:
                credit_methods.append(MethodReturn(part.key, left, payment=part.payment))
        else:
            credit_methods.append(part)

    if remaining > 0:
        raise RefundBlocked("the original payments cannot cover the net exchange refund")
    net_choice = Choice(sum(p.amount for p in net_money_parts), tuple(net_methods), tuple(net_money_parts))
    credit_choice = Choice(sum(p.amount for p in credit_money_parts), tuple(credit_methods), tuple(credit_money_parts))
    return net_choice, credit_choice


def net_refund_choice(choice: Choice, credit_offset: int) -> Choice:
    """Reduce a refund `Choice` by `credit_offset` cents settled internally as exchange credit."""
    return split_exchange_choice(choice, credit_offset)[0]
