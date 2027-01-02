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

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from .money import ONE, parse_decimal, shelf_total

CASH = "Cash"
INVOICE = "Invoice"  # money not yet received: until it is paid, a return reduces what is owed
CARDS = ("Debit", "Credit")  # given back on the card; anything else of this kind is given back as cash
GIFT_CARD = "Gift card"  # tracked stored-value card or store credit


def store_credit_eligible(choice: Choice, *, invoice_paid: bool = False) -> int:
    """How much of `choice` may be refunded as store credit without overriding restricted voucher rules.

    Held methods (restricted voucher programmes and same-form methods) remain in `choice.methods` and
    are never overridden. Unpaid invoices still reduce what the customer owes rather than issuing credit.
    """
    return sum(part.amount for part in choice.money_parts if part.key != INVOICE or invoice_paid)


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
    price: int = 0  # the shelf price of one piece, needed for a line with a pack
    pack_size: int = 0  # 0 for no pack, and for a line whose price was set by hand
    pack_price: int = 0

    @property
    def packed(self) -> bool:
        """Whether the pack rate was charged, so that what was paid does not go evenly with the pieces."""
        return bool(self.pack_size) and self.quantity >= self.pack_size * ONE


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
    """Value of returning `quantity` more of a line, so that a full return is exact.

    A line charged the pack rate gives back what was paid, less the same share of it that the shelf price of the
    pieces kept is of the shelf price of all of them. Keeping fewer than a pack can cost more than was paid,
    and then nothing comes back until enough more is returned.
    """
    if quantity < 0 or line.returned + quantity > line.quantity:
        raise ValueError("cannot return more than was sold")
    if not quantity:
        return 0
    after = line.returned + quantity
    if after == line.quantity:
        return line.net - line.returned_amount
    if line.packed:
        sold = shelf_total(line.price, line.quantity, line.pack_size, line.pack_price)
        kept = shelf_total(line.price, line.quantity - after, line.pack_size, line.pack_price)
        value = line.net - (line.net * kept * 2 + sold) // (sold * 2) if sold else 0
        return max(0, value - line.returned_amount)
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

    # Money that can still be given back. Each card, gift card, and invoice payment is kept apart.
    paid: dict[tuple[str, int], int] = {}

    def slot(key: str, payment: int) -> tuple[str, int]:
        return (key, payment if key in (*CARDS, INVOICE, GIFT_CARD) else 0)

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
    # Older refunds pooled every gift card under payment zero. Apply only its
    # excess to later cards, after reserving all explicitly positioned returns.
    pooled = max(0, -paid.get((GIFT_CARD, 0), 0))
    if pooled:
        paid[GIFT_CARD, 0] = 0
        for found in sorted(paid):
            if found[0] == GIFT_CARD:
                used = min(pooled, max(0, paid[found]))
                paid[found] -= used
                pooled -= used
        if pooled:
            raise RefundBlocked("past gift card returns exceed the original payments")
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


_TIME_24H = re.compile(r"^(\d{1,2}):(\d{2})$")
_AMOUNT_TEXT = re.compile(r"^\d+(?:\.\d{0,2})?$")
MAX_FILTER_AMOUNT = 100_000_000  # $1,000,000.00 in cents
MIN_FILTER_DATE = date(1970, 1, 2)  # safe non-negative local timestamp in all timezones (Linux & Windows)
MAX_FILTER_DATE = date(9999, 12, 30)  # end + 1 day stays within date.max


@dataclass(frozen=True)
class SaleFilter:
    """Structured, combinable (AND) filter criteria for receiptless sales lookup."""

    start_ts: int | None = None
    end_ts: int | None = None
    time_from: str = ""
    time_to: str = ""
    item_query: str = ""
    clerk: str = ""
    customer: str = ""
    payment_method: str = ""
    amount_min: int | None = None
    amount_max: int | None = None

    @property
    def active(self) -> bool:
        return any(
            (
                self.start_ts is not None,
                self.end_ts is not None,
                bool(self.time_from),
                bool(self.time_to),
                bool(self.item_query.strip()),
                bool(self.clerk.strip()),
                bool(self.customer.strip()),
                bool(self.payment_method.strip()),
                self.amount_min is not None,
                self.amount_max is not None,
            )
        )


def parse_filter_date(text: str) -> date | None:
    """Parse a local calendar date in YYYY-MM-DD format, or None when blank."""
    cleaned = text.strip()
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError as error:
        raise ValueError("Use YYYY-MM-DD for dates (for example, 2026-06-15).") from error


def parse_filter_time(text: str) -> str:
    """Parse a 24-hour local time (H:MM or HH:MM) and return canonical HH:MM, or '' when blank."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    match = _TIME_24H.fullmatch(cleaned)
    if not match:
        raise ValueError("Use 24-hour HH:MM time (for example, 09:30 or 17:45).")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("Time must be between 00:00 and 23:59.")
    return f"{hour:02d}:{minute:02d}"


def parse_filter_amount(text: str) -> int | None:
    """Parse a non-negative dollar amount into integer cents, or None when blank."""
    cleaned = text.strip()
    if not cleaned:
        return None
    cleaned = cleaned.replace("$", "").replace(",", "").strip()
    if cleaned.startswith("-"):
        raise ValueError("Amount cannot be negative.")
    if not _AMOUNT_TEXT.fullmatch(cleaned):
        raise ValueError("Enter a valid amount with up to two decimal places (for example, 12.50).")
    cents = parse_decimal(cleaned, 2)
    if cents > MAX_FILTER_AMOUNT:
        raise ValueError("Amount is too large.")
    return cents


def validate_date_range(date_from: str, date_to: str) -> tuple[str, str]:
    """Validate optional YYYY-MM-DD start/end dates and reject reversed or unrepresentable ranges."""
    start = parse_filter_date(date_from)
    end = parse_filter_date(date_to)
    if start is not None and end is not None and start > end:
        raise ValueError("Start date must be on or before end date.")
    start_iso = start.isoformat() if start else ""
    end_iso = end.isoformat() if end else ""
    local_date_bounds(start_iso, end_iso)
    return start_iso, end_iso


def validate_time_range(time_from: str, time_to: str) -> tuple[str, str]:
    """Validate optional 24-hour HH:MM start/end times and reject reversed ranges."""
    start = parse_filter_time(time_from)
    end = parse_filter_time(time_to)
    if start and end and start > end:
        raise ValueError("Start time must be on or before end time.")
    return start, end


def validate_amount_range(amount_min: int | None, amount_max: int | None) -> tuple[int | None, int | None]:
    """Validate optional integer-cent min/max amounts and reject reversed ranges."""
    if amount_min is not None and amount_min < 0:
        raise ValueError("Amount cannot be negative.")
    if amount_max is not None and amount_max < 0:
        raise ValueError("Amount cannot be negative.")
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise ValueError("Minimum amount must be less than or equal to maximum amount.")
    return amount_min, amount_max


def local_date_bounds(date_from: str, date_to: str) -> tuple[int | None, int | None]:
    """Convert validated local YYYY-MM-DD bounds to inclusive start / exclusive end epoch seconds."""
    start = parse_filter_date(date_from)
    end = parse_filter_date(date_to)
    if start is not None and end is not None and start > end:
        raise ValueError("Start date must be on or before end date.")
    if (start is not None and (start < MIN_FILTER_DATE or start > MAX_FILTER_DATE)) or (
        end is not None and (end < MIN_FILTER_DATE or end > MAX_FILTER_DATE)
    ):
        raise ValueError("Date is outside the supported range.")
    midnight = datetime.min.time()
    try:
        start_ts = int(datetime.combine(start, midnight).timestamp()) if start is not None else None
        end_ts = int(datetime.combine(end + timedelta(days=1), midnight).timestamp()) if end is not None else None
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("Date is outside the supported range.") from error
    return start_ts, end_ts
