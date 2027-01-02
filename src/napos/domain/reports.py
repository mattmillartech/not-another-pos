"""Sales, voucher and payout reports: which days, how lines are grouped, and what they add up to.

Plain rules, no storage. Every amount is whole cents, and nothing is shared out or estimated: a report
adds up exactly to what the day close counted, or says that it does not.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple

from .catalog_csv import sanitize_csv_cell
from .money import line_total, money, quantity_text
from .payouts import CASH as FROM_DRAWER
from .payouts import PayeeTotal, Payout, Period, period
from .refunds import CARDS, CASH, GIFT_CARD, INVOICE
from .sale import CUSTOM_GROUP, CUSTOM_LABEL, NO_SUPPLIER
from .stocktake import StocktakeSession, StocktakeSummary, format_qty, format_signed_money, format_signed_qty
from .stored_value import StoredValueSummary
from .tax import tax_on

SALES, VOUCHERS, PAYOUTS, CLOSES, STOCKTAKES = "sales", "vouchers", "payouts", "closes", "stocktakes"
REPORTS = (SALES, VOUCHERS, PAYOUTS)

SINCE_CLOSE, DATES = "close", "dates"
PERIODS = {
    "today": "Today",
    "yesterday": "Yesterday",
    "week": "This week",
    "last_week": "Last week",
    "month": "This month",
    "last_month": "Last month",
    SINCE_CLOSE: "Since last close",
    DATES: "Choose dates",
}
_CALENDAR = {
    "today": ("day", 0),
    "yesterday": ("day", 1),
    "week": ("week", 0),
    "last_week": ("week", 1),
    "month": ("month", 0),
    "last_month": ("month", 1),
}

BY_METHOD = "method"
GROUPS = {
    SALES: {
        "product": "Product",
        "category": "Category",
        "supplier": "Supplier",
        BY_METHOD: "Way of paying",
        "day": "Day",
        "hour": "Hour",
        "clerk": "Clerk",
    },
    VOUCHERS: {"payment": "Every payment"},
    PAYOUTS: {"payee": "Payee", "payout": "Every payout"},
}
COLUMNS = {
    "quantity": "Quantity",
    "gross": "Gross",
    "discounts": "Discounts",
    "refunds": "Refunds",
    "net": "Net",
    "tax": "Tax",
    "total": "Total",
    "cogs": "COGS",
    "gross_profit": "Gross profit",
    "margin": "Margin %",
}
DEFAULT_COLUMNS = ("quantity", "gross", "discounts", "refunds", "net", "tax", "total")
COST_COLUMNS = ("cogs", "gross_profit", "margin")
# By way of paying there is only the money: a sale paid two ways has no discount or tax of its own for each.
METHOD_COLUMNS = {"quantity": "Payments", "gross": "Taken", "refunds": "Given back", "net": "Kept"}
NO_CATEGORY = "No category"


# ----- which days -----


def dates(first: date, last: date) -> Period:
    """Whole days that the owner picked."""
    if last < first:
        raise ValueError("the last day is before the first")
    if first == last:
        return period("day", first)
    start = f"{first:%b} {first.day}" + (f", {first.year}" if first.year != last.year else "")
    return Period(first, last, f"{start} to {last:%b} {last.day}, {last.year}")


def calendar_period(name: str, today: date) -> Period:
    unit, back = _CALENDAR[name]
    return period(unit, today, back)


def step_month(day: date, by: int) -> date:
    """The day `by` months away. From the 31st it lands on the last day of a shorter month."""
    months = day.year * 12 + day.month - 1 + by
    following = date((months + 1) // 12, (months + 1) % 12 + 1, 1)
    return date(months // 12, months % 12 + 1, min(day.day, (following - timedelta(days=1)).day))


# ----- a layout -----


@dataclass(frozen=True)
class Layout:
    """What a report shows. One the owner has saved has a name."""

    report: str = SALES
    group: str = "product"
    columns: tuple[str, ...] = DEFAULT_COLUMNS
    period: str = "today"
    first: date | None = None  # only for picked dates
    last: date | None = None
    name: str = ""
    id: int = 0

    def __post_init__(self) -> None:
        if self.report not in REPORTS or self.group not in GROUPS[self.report] or self.period not in PERIODS:
            raise ValueError("that is not a report this till can make")
        if any(column not in COLUMNS for column in self.columns):
            raise ValueError("that is not a column this till has")
        if self.period == DATES and (self.first is None or self.last is None or self.last < self.first):
            raise ValueError("picked dates need a first day and a last day after it")


def columns_for(group: str) -> dict[str, str]:
    """The columns that a sales report with these rows can show, and their titles."""
    return METHOD_COLUMNS if group == BY_METHOD else COLUMNS


# ----- what was sold and came back -----


class Entry(NamedTuple):
    """One line sold, or one that came back. All but `tax` is before tax, also where prices include it."""

    day: date
    clerk: str
    key: str  # the product, empty for a custom amount
    name: str
    category: str
    unit: str  # the unit of weight, empty for goods sold by the piece
    typed: bool  # the weight was typed, not read from the scale
    quantity: int  # below zero when it came back
    gross: int
    discounts: int
    refunds: int
    tax: int  # below zero when it came back
    supplier: str = ""  # as it was when sold; empty for none
    cogs: int | None = None  # exact line cost in cents; None when unit cost was unset; below zero when returned
    hour: int = 0  # local hour of the day, 0..23
    tax_exempt: bool = False  # marked tax-exempt at checkout

    @property
    def net(self) -> int:
        return self.gross - self.discounts - self.refunds

    @property
    def total(self) -> int:
        return self.net + self.tax


def sold(
    day: date,
    clerk: str,
    key: str,
    name: str,
    category: str,
    unit: str,
    typed: bool,
    quantity: int,
    shelf: int,
    paid: int,
    tax: int,
    points: int,
    included: bool,
    supplier: str = "",
    cost: int | None = None,
    hour: int = 0,
    tax_exempt: bool = False,
) -> Entry:
    """A line as sold. `shelf` is its price before any discount; `paid` is what the customer owed for it.

    The discount is the rest, so gross less discounts plus tax is always exactly `paid`.
    """
    gross = shelf - tax_on(shelf, points, True) if included else shelf
    discounts = gross - (paid - tax)
    line_cogs = None if cost is None else line_total(cost, quantity)
    return Entry(
        day,
        clerk,
        key,
        name,
        category,
        unit,
        typed,
        quantity,
        gross,
        discounts,
        0,
        tax,
        supplier,
        line_cogs,
        hour,
        tax_exempt,
    )


def returned(
    day: date,
    clerk: str,
    key: str,
    name: str,
    category: str,
    unit: str,
    typed: bool,
    quantity: int,
    amount: int,
    tax: int,
    supplier: str = "",
    cost_back: int | None = None,
    hour: int = 0,
    tax_exempt: bool = False,
) -> Entry:
    """Goods that came back, on the day and under the clerk of the refund. `amount` includes the tax.

    `cost_back` is the cost they bring back: nothing for goods not put back into stock, whose cost stays with
    the sale, and None when the cost is unknown.
    """
    line_cogs = None if cost_back is None else -cost_back
    return Entry(
        day,
        clerk,
        key,
        name,
        category,
        unit,
        typed,
        -quantity,
        0,
        0,
        amount - tax,
        -tax,
        supplier,
        line_cogs,
        hour,
        tax_exempt,
    )


# ----- what was paid -----


@dataclass(frozen=True)
class Way:
    """What one way of paying took and gave back, after cash rounding and change, as the day close counts it."""

    method: str
    payments: int
    taken: int
    back: int
    corrected: int = 0  # gained or lost by payments put right in the period, of sales made in it or before

    @property
    def kept(self) -> int:
        return self.taken - self.back + self.corrected


@dataclass(frozen=True)
class Corrected:
    """One correction of the way a sale was paid, as a report lists it."""

    sale: int
    sold: datetime
    at: datetime
    old_method: str
    old_amount: int
    new_method: str
    new_amount: int
    reason: str
    clerk: str
    authorised_by: str


@dataclass(frozen=True)
class Payments:
    """The money side of a period, for the goods side to be checked against."""

    ways: tuple[Way, ...] = ()
    sales: int = 0  # what the sales came to, tax included
    sale_rounding: int = 0  # added to them by rounding cash; may be below zero
    refunds: int = 0  # what the goods that came back were worth, tax included
    settled: int = 0  # what the refunds say they settled, before rounding: the same, unless something is wrong
    forfeited: int = 0  # voucher value customers gave up on refunds
    reversals: int = 0  # payments taken and reversed before their sale was finished
    reversed: int = 0  # and their amount. It is in no total: the money went back
    invoices: tuple[tuple[str, int], ...] = ()  # invoices paid, by how, less what was undone. The sales are in
    # the totals of the day they were made, so this is in none
    corrections: tuple[Corrected, ...] = ()  # payments put right in the period; the sales are not counted again
    gift_cards_sold: int = 0  # gift cards issued & reloaded in the period (liability, not merchandise revenue)
    stored_value: StoredValueSummary = field(default_factory=StoredValueSummary)

    @property
    def corrected(self) -> int:
        """What corrections added to the money in all: only cash is rounded, so not always nothing."""
        return sum(way.corrected for way in self.ways)

    @property
    def taken(self) -> int:
        return sum(way.taken for way in self.ways)

    @property
    def back(self) -> int:
        return sum(way.back for way in self.ways)

    @property
    def rounding(self) -> int:
        """Cash rounding kept, less what was given away by it, on sales and refunds together."""
        return self.sale_rounding + self.corrected + self.refunds - self.forfeited - self.back


@dataclass(frozen=True)
class Check:
    """How the goods sold add up to the money kept."""

    goods: int
    rounding: int
    forfeited: int
    kept: int
    missing: int  # zero, unless the records do not agree with each other
    corrected_any: bool = False
    gift_cards_sold: int = 0

    def lines(self) -> list[tuple[str, int]]:
        found = [("Total of the goods, tax included", self.goods)]
        if self.gift_cards_sold:
            found.append(("Gift cards issued & reloaded (liability)", self.gift_cards_sold))
        found.append(("Cash rounding", self.rounding))
        if self.forfeited:
            found.append(("Voucher value given up on refunds", self.forfeited))
        if self.missing:
            found.append(("Does not add up", self.missing))
        return [
            *found,
            ("Taken less given back, as corrected" if self.corrected_any else "Taken less given back", self.kept),
        ]


def _invoice_lines(paid: Payments) -> list[tuple[str, int]]:
    """What came in for invoices, apart from the sales: each of those is in the report of its own day."""
    return [(f"Invoice money, {way.lower()}", amount) for way, amount in paid.invoices]


def _stored_value_lines(paid: Payments) -> list[tuple[str, int]]:
    """Stored-value liability activity and outstanding balance, kept apart from merchandise revenue."""
    sv = paid.stored_value
    if not sv.any_activity:
        return []
    lines: list[tuple[str, int]] = []
    if sv.issued:
        lines.append(("Gift cards issued", sv.issued))
    if sv.reloaded:
        lines.append(("Gift cards reloaded", sv.reloaded))
    if sv.refund_credited:
        lines.append(("Store credit issued on refunds", sv.refund_credited))
    if sv.refunded:
        lines.append(("Gift card sales refunded", sv.refunded))
    if sv.net_redeemed:
        lines.append(("Gift cards redeemed", sv.net_redeemed))
    if sv.adjusted:
        lines.append(("Gift card adjustments", sv.adjusted))
    lines.append(("Outstanding gift card liability", sv.outstanding))
    return lines


def reconcile(entries: Iterable[Entry], paid: Payments) -> Check:
    """Add the goods up to the money, and say how far apart they are when the records disagree."""
    goods = sum(entry.total for entry in entries)
    kept = paid.taken - paid.back + paid.corrected
    missing = (
        (paid.sales + paid.sale_rounding - paid.taken)
        or (paid.settled - paid.refunds)
        or (paid.sales - paid.gift_cards_sold - paid.refunds - goods)
    )
    return Check(goods, paid.rounding, paid.forfeited, kept, missing, bool(paid.corrections), paid.gift_cards_sold)


def in_order(ways: Iterable[Way]) -> tuple[Way, ...]:
    """Cash first, then cards, then gift card, then the methods the shop defined, then invoices."""
    known = (CASH, *CARDS, GIFT_CARD)

    def place(way: Way) -> tuple[int, str]:
        last = len(known) + (way.method == INVOICE)
        return (known.index(way.method) if way.method in known else last, way.method)

    return tuple(sorted((way for way in ways if way.payments or way.taken or way.back or way.corrected), key=place))


# ----- a finished table -----

Quantities = Mapping[str, int]  # thousandths by unit of weight; an empty unit is pieces


@dataclass(frozen=True)
class Column:
    title: str
    kind: str = "text"  # "text", "money", "count", "number", "quantity", "date" or "time"
    place: str = "cell"  # on screen: a "cell", "below" the first one, or only in the "file"


@dataclass(frozen=True)
class Table:
    """A report ready to show or export. The first column names the row."""

    title: str
    columns: tuple[Column, ...]
    rows: tuple[tuple[Any, ...], ...]
    total: tuple[Any, ...]
    lines: tuple[tuple[str, int], ...] = ()  # what follows the total, each with an amount
    notes: tuple[str, ...] = ()
    problem: str = ""  # why it must not be relied on
    detail: tuple[tuple[Any, ...], ...] = ()  # listed only in a file, under its own heading row


@dataclass
class _Sums:
    label: Any = ""
    quantity: dict[str, int] = field(default_factory=dict)
    typed: dict[str, int] = field(default_factory=dict)
    scale: dict[str, int] = field(default_factory=dict)
    gross: int = 0
    discounts: int = 0
    refunds: int = 0
    tax: int = 0
    costed_lines: int = 0
    uncosted_lines: int = 0
    costed_net: int = 0
    uncosted_net: int = 0
    cogs_total: int = 0
    tax_exempt: int = 0
    has_tax_exempt: bool = False

    def add(self, entry: Entry) -> None:
        unit = entry.unit
        self.quantity[unit] = self.quantity.get(unit, 0) + entry.quantity
        if unit:
            how = self.typed if entry.typed else self.scale
            how[unit] = how.get(unit, 0) + entry.quantity
        self.gross += entry.gross
        self.discounts += entry.discounts
        self.refunds += entry.refunds
        self.tax += entry.tax
        if entry.cogs is None:
            self.uncosted_lines += 1
            self.uncosted_net += entry.net
        else:
            self.costed_lines += 1
            self.costed_net += entry.net
            self.cogs_total += entry.cogs
        if entry.tax_exempt:
            self.tax_exempt += entry.net
            self.has_tax_exempt = True

    @property
    def net(self) -> int:
        return self.gross - self.discounts - self.refunds

    @property
    def total(self) -> int:
        return self.net + self.tax

    @property
    def cogs(self) -> int | None:
        return self.cogs_total if self.costed_lines else None

    @property
    def gross_profit(self) -> int | None:
        return self.costed_net - self.cogs_total if self.costed_lines else None

    @property
    def margin(self) -> int | None:
        """Gross margin on costed net sales in tenths of a percent, using exact integer arithmetic."""
        if not self.costed_lines or self.costed_net <= 0:
            return None
        profit = self.costed_net - self.cogs_total
        sign = -1 if profit < 0 else 1
        return sign * ((abs(profit) * 1000 + self.costed_net // 2) // self.costed_net)


def custom_name(label: str) -> str:
    """How a custom amount is named in a report, so that it is never taken for a product."""
    return CUSTOM_LABEL if label.casefold() == CUSTOM_LABEL.casefold() else f"{CUSTOM_LABEL}: {label}"


def _grouping(group: str) -> Callable[[Entry], tuple[Any, Any]]:
    """What puts lines in one row, and what the row is called."""

    def product(entry: Entry) -> tuple[Any, Any]:
        if not entry.key:
            name = custom_name(entry.name)
            return ("", name.casefold(), ""), name
        # One sold by weight and later by the piece has two rows: their quantities do not add up.
        return (entry.key, "", entry.unit), entry.name

    def category(entry: Entry) -> tuple[Any, Any]:
        if not entry.key:
            return (True, ""), CUSTOM_GROUP
        return (False, entry.category), entry.category or NO_CATEGORY

    def supplier(entry: Entry) -> tuple[Any, Any]:
        if not entry.key:  # not a product, so it is not said to be one without a supplier
            return (True, False, ""), CUSTOM_GROUP
        # Spellings that differ only in capitals are one supplier.
        return (False, bool(entry.supplier), entry.supplier.casefold()), entry.supplier or NO_SUPPLIER

    rules: dict[str, Callable[[Entry], tuple[Any, Any]]] = {
        "product": product,
        "category": category,
        "supplier": supplier,
        "day": lambda entry: (entry.day, entry.day),
        "hour": lambda entry: (entry.hour, f"{entry.hour:02d}:00 - {entry.hour + 1:02d}:00"),
        "clerk": lambda entry: (entry.clerk, entry.clerk),
    }
    return rules[group]


def sales_table(
    group: str,
    columns: Sequence[str],
    entries: Sequence[Entry],
    paid: Payments,
    method_name: Callable[[str], str] = str,
) -> Table:
    """The sales report. Entries are sales, oldest first, then refunds: a row is named as its latest sale has it."""
    check = reconcile(entries, paid)
    notes = []
    if paid.reversals:
        some = "1 payment" if paid.reversals == 1 else f"{paid.reversals} payments"
        notes.append(f"{some} of {money(paid.reversed)} reversed before the sale was finished: in no total.")
    if paid.invoices:
        notes.append("Invoice money came in for sales that are in the report of their own day: in no total.")
    if paid.corrections:
        some = "1 payment correction" if len(paid.corrections) == 1 else f"{len(paid.corrections)} payment corrections"
        notes.append(f"Ways of paying include {some} made in this period. Export the report to see each.")
    problem = (
        f"The saved records differ from each other by {money(check.missing)}. Do not use this report."
        if check.missing
        else ""
    )
    title = f"Sales by {GROUPS[SALES][group].lower()}"
    offered = columns_for(group)
    wanted = [column for column in offered if column in columns] or list(offered)
    detail = _correction_rows(paid.corrections, method_name)
    has_exempt = any(entry.tax_exempt for entry in entries)
    exempt_lines = (
        (("Tax-exempt sales", sum(entry.net for entry in entries if entry.tax_exempt)),) if has_exempt else ()
    )
    if group == BY_METHOD:
        ways = in_order(paid.ways)
        whole_way = (sum(way.payments for way in ways), paid.taken, paid.back, check.kept)
        places = [list(offered).index(column) for column in wanted]

        figures = [Column(offered[c], "count" if c == "quantity" else "money") for c in wanted]
        # Shown whenever there is one, whatever columns are chosen, and beside what is kept.
        before = wanted.index("net") if "net" in wanted else len(wanted)
        if paid.corrections:
            figures.insert(before, Column("Corrected", "money"))

        def chosen(name: str, amounts: tuple[int, ...], corrected: int) -> tuple[Any, ...]:
            cells = [amounts[place] for place in places]
            if paid.corrections:
                cells.insert(before, corrected)
            return (name, *cells)

        return Table(
            title,
            (Column("Way of paying"), *figures),
            tuple(chosen(method_name(w.method), (w.payments, w.taken, w.back, w.kept), w.corrected) for w in ways),
            chosen("Total", whole_way, paid.corrected),
            (*check.lines(), *exempt_lines, *_invoice_lines(paid), *_stored_value_lines(paid)),
            tuple(notes),
            problem,
            detail,
        )

    group_of = _grouping(group)
    found: dict[Any, _Sums] = {}
    whole = _Sums("Total")
    for entry in entries:
        key, label = group_of(entry)
        if key not in found:
            found[key] = _Sums()
        if entry.quantity > 0 or not found[key].label:  # a refund of an old sale does not bring back an old name
            found[key].label = label
        found[key].add(entry)
        whole.add(entry)
    in_a_row = sorted(
        found.values(), key=lambda s: s.label.isoformat() if isinstance(s.label, date) else s.label.casefold()
    )

    def _column_kind(col: str) -> str:
        if col == "quantity":
            return "quantity"
        if col in ("cogs", "gross_profit"):
            return "optional_money"
        if col == "margin":
            return "percent"
        return "money"

    heads: tuple[Column, ...] = (
        Column(GROUPS[SALES][group], "date" if group == "day" else "text"),
        *(Column(COLUMNS[c], _column_kind(c)) for c in wanted),
    )
    if whole.typed or whole.scale:  # always said, whatever columns are chosen
        heads += (Column("Typed weight", "quantity", "below"), Column("Scale weight", "quantity", "below"))
    if whole.has_tax_exempt:
        heads += (Column("Tax-exempt", "money", "below"),)

    def cells(sums: _Sums) -> tuple[Any, ...]:
        weights = (sums.typed, sums.scale) if whole.typed or whole.scale else ()
        exempt = (sums.tax_exempt if sums.has_tax_exempt else None,) if whole.has_tax_exempt else ()
        return (sums.label, *(getattr(sums, column) for column in wanted), *weights, *exempt)

    cost_lines: list[tuple[str, int]] = []
    if any(col in COST_COLUMNS for col in wanted) and whole.uncosted_lines:
        some = "1 line has" if whole.uncosted_lines == 1 else f"{whole.uncosted_lines} lines have"
        notes.append(
            f"{some} no unit cost and {'is' if whole.uncosted_lines == 1 else 'are'} excluded from COGS, Gross profit and Margin %."
        )
        cost_lines = [("Costed net sales", whole.costed_net), ("Uncosted net sales", whole.uncosted_net)]

    ways_kept = [(f"Of that, {method_name(way.method)}", way.kept) for way in in_order(paid.ways)]
    return Table(
        title,
        heads,
        tuple(cells(sums) for sums in in_a_row),
        cells(whole),
        (*cost_lines, *check.lines(), *exempt_lines, *ways_kept, *_invoice_lines(paid), *_stored_value_lines(paid)),
        tuple(notes),
        problem,
        detail,
    )


def _correction_rows(
    corrections: Sequence[Corrected], method_name: Callable[[str], str]
) -> tuple[tuple[Any, ...], ...]:
    """Each correction in full for a file, under a heading row; nothing without one."""
    if not corrections:
        return ()
    heads = ("Correction of sale", "Sold", "Corrected", "Was", "Was amount", "Now", "Now amount", "Reason",
             "Made by", "Allowed by")  # fmt: skip
    return (
        heads,
        *(
            (c.sale, c.sold, c.at, method_name(c.old_method), c.old_amount, method_name(c.new_method), c.new_amount,
             c.reason, c.clerk, c.authorised_by)
            for c in corrections
        ),
    )  # fmt: skip


# ----- vouchers to claim -----


@dataclass(frozen=True)
class VoucherEntry:
    """Vouchers taken for one payment, or given back with one refund (all below zero)."""

    at: datetime
    receipt: int
    method: str
    clerk: str
    vouchers: int
    each: int  # face value of one; 0 for a method that pays any amount
    face: int
    used: int  # what they paid for, and any change given for them; the rest was given up
    back: bool = False

    @property
    def unused(self) -> int:
        return self.face - self.used


_VOUCHER_HEADS = (
    Column("When", "time"), Column("Receipt", "count"), Column("Vouchers", "count"), Column("Each", "money"),
    Column("Face value", "money"), Column("Used", "money"), Column("Unused", "money"),
    Column("Kind", place="below"), Column("Entry", place="below"), Column("Clerk", place="below"),
)  # fmt: skip


def voucher_rows(
    entries: Sequence[VoucherEntry], method_name: Callable[[str], str] = str
) -> tuple[tuple[Any, ...], ...]:
    """Format voucher entries into display/export table rows."""
    return tuple(
        (e.at, e.receipt, e.vouchers, e.each or None, e.face, e.used, e.unused, method_name(e.method),
         "Given back" if e.back else "Taken", e.clerk)
        for e in entries
    )  # fmt: skip


def voucher_table_from_summary(
    entries: Sequence[VoucherEntry],
    vouchers: int,
    face: int,
    used: int,
    kinds: Sequence[tuple[str, int, int, int]],
    method_name: Callable[[str], str] = str,
) -> Table:
    """Build a voucher claim table from SQL summary totals and a page (or full list) of entries."""
    rows = voucher_rows(entries, method_name)
    total = ("Total to claim", None, vouchers, None, face, used, face - used, None, None, None)
    lines = tuple(
        (f"{method_name(method)}, {count} \u00d7 {money(each)}" if each else method_name(method), kind_face)
        for method, each, count, kind_face in kinds
    )
    return Table("Voucher claim sheet", _VOUCHER_HEADS, rows, total, lines)


def voucher_table(entries: Sequence[VoucherEntry], method_name: Callable[[str], str] = str) -> Table:
    """What to claim: each voucher payment, less the vouchers handed back."""
    kinds: dict[tuple[str, int], tuple[int, int]] = {}
    vouchers = face = used = 0
    for e in entries:
        vouchers += e.vouchers
        face += e.face
        used += e.used
        count, kind_face = kinds.get((e.method, e.each), (0, 0))
        kinds[e.method, e.each] = (count + e.vouchers, kind_face + e.face)
    ordered_kinds = tuple(
        (method, each, count, kind_face) for (method, each), (count, kind_face) in sorted(kinds.items())
    )
    return voucher_table_from_summary(entries, vouchers, face, used, ordered_kinds, method_name)


# ----- payouts -----


@dataclass(slots=True)
class _PayeeSums:
    payee: str
    kind: str
    cash: int = 0
    other: int = 0


_PAYEE_HEADS = (
    Column("Payee"), Column("Kind", place="below"), Column("Cash drawer", "money"),
    Column("Other", "money"), Column("Paid", "money"),
)  # fmt: skip

_PAYOUT_HEADS = (
    Column("Payee"), Column("Number", "count"), Column("When", "time"), Column("Cash drawer", "money"),
    Column("Other", "money"), Column("Kind", place="below"), Column("Rate", "money", "file"),
    Column("Unit", place="file"), Column("Quantity", "number", "file"),
    Column("Before rounding", "money", "file"), Column("Note", place="below"), Column("Clerk", place="file"),
    Column("Allowed by", place="file"), Column("Reverses number", "count", "file"),
)  # fmt: skip


def _payout_rounding_lines(cash: int, other: int, rounding: int) -> tuple[tuple[str, int], ...]:
    return (("Before cash rounding", cash + other - rounding), ("Cash rounding", rounding)) if rounding else ()


def payout_by_payee_rows(payees: Sequence[PayeeTotal]) -> tuple[tuple[Any, ...], ...]:
    """Format per-payee totals into display/export table rows."""
    return tuple((s.payee, s.kind, s.cash, s.other, s.paid) for s in payees)


def payout_by_payee_table(payees: Sequence[PayeeTotal], cash: int, other: int, rounding: int) -> Table:
    """Build a Payouts by payee table from SQL summary totals and a page (or full list) of payees."""
    return Table(
        "Payouts by payee",
        _PAYEE_HEADS,
        payout_by_payee_rows(payees),
        ("Total", None, cash, other, cash + other),
        _payout_rounding_lines(cash, other, rounding),
    )


def every_payout_rows(payouts: Sequence[Payout], at: Callable[[str], datetime]) -> tuple[tuple[Any, ...], ...]:
    """Format individual payouts into display/export table rows."""
    return tuple(
        (p.payee, p.id, at(p.at), p.paid if p.source == FROM_DRAWER else None,
         None if p.source == FROM_DRAWER else p.paid, p.kind, p.rate, p.unit,
         -p.quantity if p.reverses and p.quantity else p.quantity, p.amount, p.note, p.clerk,
         p.authorised_by, p.reverses)
        for p in payouts
    )  # fmt: skip


def every_payout_table(
    payouts: Sequence[Payout], cash: int, other: int, rounding: int, at: Callable[[str], datetime]
) -> Table:
    """Build an Every payout table from SQL summary totals and a page (or full list) of payouts."""
    blank = (None,) * 4
    total = ("Total", None, None, cash, other, *blank, cash + other - rounding, *blank)
    return Table(
        "Every payout",
        _PAYOUT_HEADS,
        every_payout_rows(payouts, at),
        total,
        _payout_rounding_lines(cash, other, rounding),
    )


def payout_table(group: str, payouts: Sequence[Payout], at: Callable[[str], datetime]) -> Table:
    """What was paid out, less what was reversed, in the period each entry was made."""
    if group == "payee":
        cash = 0
        other = 0
        rounding = 0
        by_payee: dict[int, _PayeeSums] = {}
        for p in payouts:
            rounding += p.rounding
            entry = by_payee.get(p.payee_id)
            if entry is None:
                entry = _PayeeSums(p.payee, p.kind)
                by_payee[p.payee_id] = entry
            else:
                entry.payee = p.payee
                entry.kind = p.kind
            if p.source == FROM_DRAWER:
                cash += p.paid
                entry.cash += p.paid
            else:
                other += p.paid
                entry.other += p.paid
        ordered = [PayeeTotal(s.payee, s.kind, s.cash, s.other) for s in by_payee.values()]
        ordered.sort(key=lambda total: (total.payee.casefold(), total.kind.casefold()))
        return payout_by_payee_table(ordered, cash, other, rounding)
    cash = sum(p.paid for p in payouts if p.source == FROM_DRAWER)
    other = sum(p.paid for p in payouts if p.source != FROM_DRAWER)
    rounding = sum(p.rounding for p in payouts)
    return every_payout_table(payouts, cash, other, rounding, at)


def closes_table(
    records: Sequence[tuple[int, str, str, int, int, int, int, int, int, int, int, int, int]],
    at: Callable[[str], datetime],
) -> Table:
    """Historical day closes, newest first, for the Day closes tab and CSV export.

    Each tuple is:
    (id, at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops, payouts, invoice_cash, expected,
    counted, cash_corrections).
    """
    heads = (
        Column("Date", "time"),
        Column("Admin"),
        Column("Expected", "money"),
        Column("Counted", "money"),
        Column("Over / short", "variance"),
        Column("Opening float", "money", "file"),
        Column("Cash sales", "money", "file"),
        Column("Invoices paid in cash", "money", "file"),
        Column("Float top-ups", "money", "file"),
        Column("Cash refunds", "money", "file"),
        Column("Cash payouts", "money", "file"),
        Column("Cash drops", "money", "file"),
        Column("Cash corrections", "money", "file"),
    )
    entries = tuple(
        (
            at(when),
            admin,
            expected,
            counted,
            counted - expected,
            opening_float,
            cash_sales,
            invoice_cash,
            top_ups,
            cash_refunds,
            payouts,
            drops,
            cash_corrections,
        )
        for (
            _id,
            when,
            admin,
            opening_float,
            cash_sales,
            cash_refunds,
            top_ups,
            drops,
            payouts,
            invoice_cash,
            expected,
            counted,
            cash_corrections,
        ) in records
    )
    net_variance = sum(counted - expected for *_, expected, counted, _corrections in records)
    count_label = f"{len(records)} close" if len(records) == 1 else f"{len(records)} closes"
    total = (
        f"Total ({count_label})",
        None,
        None,
        None,
        net_variance,
        None,
        sum(row[4] for row in records),
        sum(row[9] for row in records),
        sum(row[6] for row in records),
        sum(row[5] for row in records),
        sum(row[8] for row in records),
        sum(row[7] for row in records),
        sum(row[12] for row in records),
    )
    return Table("Day closes", heads, entries, total)


def stocktakes_table(
    sessions: Sequence[StocktakeSummary],
    at: Callable[[str], datetime],
) -> Table:
    """Completed stocktake sessions, newest first, for the Stocktakes tab and CSV export."""
    heads = (
        Column("Date", "time"),
        Column("Session"),
        Column("Scope"),
        Column("Admin"),
        Column("Reason"),
        Column("Counted", "count"),
        Column("Changed", "count"),
        Column("Cost impact", "money"),
    )
    entries = tuple(
        (
            at(s.committed_at),
            f"#{s.id}",
            s.scope_label,
            s.committed_by or s.started_by,
            s.reason,
            f"{s.counted_lines} / {s.total_lines}",
            s.changed_lines,
            s.net_cost_impact,
        )
        for s in sessions
    )
    count_label = f"{len(sessions)} stocktake" if len(sessions) == 1 else f"{len(sessions)} stocktakes"
    total_changed = sum(s.changed_lines for s in sessions)
    total_cost = sum(s.net_cost_impact for s in sessions)
    missing_cost = sum(s.missing_cost_lines for s in sessions)
    notes: list[str] = []
    if missing_cost:
        notes.append(
            f"{missing_cost} adjusted item{'s' if missing_cost != 1 else ''} had no unit cost and "
            f"{'are' if missing_cost != 1 else 'is'} excluded from cost impact."
        )
    total = (
        f"Total ({count_label})",
        None,
        None,
        None,
        None,
        None,
        total_changed,
        total_cost,
    )
    return Table("Stocktakes", heads, entries, total, notes=tuple(notes))


def stocktake_detail_table(
    session: StocktakeSession,
    at: Callable[[str], datetime],
) -> Table:
    """Line-by-line variance report for one completed stocktake session."""
    heads = (
        Column("Product"),
        Column("Category", "text", "file"),
        Column("Supplier", "text", "file"),
        Column("Expected"),
        Column("Counted"),
        Column("Variance"),
        Column("Unit cost", "optional_money", "file"),
        Column("Cost impact", "optional_money"),
    )
    rows: list[tuple[Any, ...]] = []
    changed_count = 0
    total_cost = 0
    missing_cost = 0
    uncounted_count = 0
    net_by_unit: dict[str, int] = {}

    for line in session.lines:
        expected_qty = line.committed_expected_qty if line.committed_expected_qty is not None else line.snapshot_qty
        if line.counted_qty is None:
            uncounted_count += 1
            rows.append(
                (
                    line.product_name,
                    line.category,
                    line.supplier,
                    format_qty(expected_qty, line.unit),
                    "\u2014",
                    "\u2014",
                    line.unit_cost,
                    None,
                )
            )
            continue
        variance_qty = line.variance_qty if line.variance_qty is not None else (line.counted_qty - expected_qty)
        if variance_qty != 0:
            changed_count += 1
            net_by_unit[line.unit] = net_by_unit.get(line.unit, 0) + variance_qty
            if line.cost_impact is None:
                missing_cost += 1
            else:
                total_cost += line.cost_impact
        rows.append(
            (
                line.product_name,
                line.category,
                line.supplier,
                format_qty(expected_qty, line.unit),
                format_qty(line.counted_qty, line.unit),
                format_signed_qty(variance_qty, line.unit),
                line.unit_cost,
                line.cost_impact,
            )
        )

    net_parts = [format_signed_qty(net_by_unit[u], u) for u in sorted(net_by_unit) if net_by_unit[u]]
    net_variance_text = " + ".join(net_parts) or "0"
    notes: list[str] = []
    if session.committed_at:
        when = at(session.committed_at)
        by = f" by {session.committed_by}" if session.committed_by else ""
        notes.append(f"Committed {when:%b} {when.day}, {when.year}, {when:%H:%M}{by} ({session.reason}).")
    if uncounted_count:
        notes.append(f"{uncounted_count} uncounted item{'s' if uncounted_count != 1 else ''} left unchanged.")
    if missing_cost:
        notes.append(
            f"{missing_cost} changed item{'s' if missing_cost != 1 else ''} had no unit cost and "
            f"{'are' if missing_cost != 1 else 'is'} excluded from cost impact."
        )

    total = (
        f"Total ({changed_count} changed)",
        None,
        None,
        None,
        None,
        net_variance_text,
        None,
        total_cost,
    )
    lines = (("Net cost impact", total_cost),)
    title = f"Stocktake #{session.id} \u2014 {session.scope_label}"
    return Table(title, heads, tuple(rows), total, lines=lines, notes=tuple(notes))


def format_stocktake_cost(cents: int) -> str:
    return format_signed_money(cents)


# ----- on the screen, and in a file -----


def _amount(cents: int) -> str:
    whole, part = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole}.{part:02d}"


def quantities_text(quantities: Quantities) -> str:
    """Pieces first, then each unit of weight: 12 + 3.5 kg."""
    parts = [f"{quantity_text(quantities[unit])} {unit}".strip() for unit in sorted(quantities) if quantities[unit]]
    return " + ".join(parts) or "0"


def _percent_text(tenths: int) -> str:
    sign = "-" if tenths < 0 else ""
    whole, part = divmod(abs(tenths), 10)
    return f"{sign}{whole}.{part}%"


def shown(value: Any, kind: str) -> str:
    """A cell as the screen shows it."""
    if value is None:
        return "\u2014" if kind in ("optional_money", "percent") else ""
    if isinstance(value, datetime):
        return f"{value:%b} {value.day}, {value:%H:%M}"
    if isinstance(value, date):
        return f"{value:%a}, {value:%b} {value.day}, {value.year}"
    if kind in ("money", "optional_money"):
        return money(value)
    if kind == "percent":
        return _percent_text(value)
    if kind == "variance":
        return money(abs(value)) + (" over" if value > 0 else " short" if value < 0 else "")
    if kind == "quantity" and not isinstance(value, str):
        return quantities_text(value)
    return quantity_text(value) if kind == "number" else str(value)


def _written(value: Any, kind: str) -> str:
    """A cell as a file has it: numbers bare, so that a spreadsheet can add them, and text made safe."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return f"{value:%Y-%m-%d %H:%M}"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return sanitize_csv_cell(value)
    if kind in ("money", "optional_money", "variance"):
        return _amount(value)
    if kind == "percent":
        return _percent_text(value)
    return quantity_text(value) if kind == "number" else str(value)


def export_csv(table: Table, about: Sequence[tuple[str, str]] = ()) -> str:
    """The whole report as CSV: headings, rows and the total first, then what it adds up to and what it is.

    Quantities get a column for each unit, since pieces and kilograms do not add up.
    """
    records = [*table.rows, table.total]
    units = [
        sorted({unit for record in records for unit in record[at]}) if column.kind == "quantity" else []
        for at, column in enumerate(table.columns)
    ]
    heads: list[str] = []
    for column, found in zip(table.columns, units, strict=True):
        if column.kind != "quantity":
            heads.append(column.title)
        elif set(found) <= {""}:
            heads.append(column.title)
            found[:] = [""]
        else:
            heads += [f"{column.title} ({unit or 'pieces'})" for unit in found]

    def cells(record: Sequence[Any]) -> list[str]:
        out: list[str] = []
        for value, column, found in zip(record, table.columns, units, strict=True):
            if found:
                out += [quantity_text(value[unit]) if unit in value else "" for unit in found]
            else:
                out.append(_written(value, column.kind))
        return out

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([sanitize_csv_cell(head) for head in heads])
    writer.writerows(cells(record) for record in records)
    writer.writerow([])
    writer.writerows([sanitize_csv_cell(label), _amount(cents)] for label, cents in table.lines)
    notes = [note for note in (*table.notes, table.problem) if note]
    writer.writerows([sanitize_csv_cell(note)] for note in notes)
    if table.detail:
        writer.writerow([])
        for record in table.detail:
            # The only numbers that are not money are the sale's.
            writer.writerow(
                [
                    _written(value, "money" if at and isinstance(value, int) else "count")
                    for at, value in enumerate(record)
                ]
            )
    writer.writerows([sanitize_csv_cell(label), sanitize_csv_cell(text)] for label, text in about)
    return buffer.getvalue()
