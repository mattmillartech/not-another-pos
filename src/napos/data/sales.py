"""Persist sales, reversals, receipts, refunds, pending checkouts, and parked carts."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from ..domain.discount import Discount, code_in
from ..domain.invoices import WAYS
from ..domain.money import CASH_STEPS, CURRENCIES, DEFAULT_CURRENCY, active_currency, line_total, money, round_cash
from ..domain.receipt import ReceiptLine
from ..domain.refunds import (
    CARDS,
    GIFT_CARD,
    INVOICE,
    Choice,
    Method,
    MethodReturn,
    Plan,
    RefundBlocked,
    Refunded,
    SaleFilter,
    SoldLine,
    Tender,
    plan_refund,
)
from ..domain.refunds import CASH as CASH_KEY
from ..domain.sale import Line, ParkedCart, Payment, PendingCheckout, Product, Sale, part_of_a_piece
from ..domain.stored_value import KIND_GIFT_CARD, mask_code, validate_code
from .catalog import CatalogStore, _marked, _marks
from .customers import CustomerStore, customer_like_predicate
from .database import Connection, like_pattern, transaction
from .invoices import STANDING, InvoiceStore
from .staff import StaffStore
from .stored_value import StoredValueStore

_CURRENCY_SYMBOLS: tuple[str, ...] = tuple(sorted({spec.symbol for spec in CURRENCIES.values()}, key=len, reverse=True))


def _strip_currency_symbols(text: str) -> str:
    """Strip a leading or trailing supported currency symbol for numeric sale-total search."""
    result = text.strip()
    sign = ""
    if result.startswith("-"):
        sign = "-"
        result = result[1:].strip()
    for symbol in _CURRENCY_SYMBOLS:
        if result.startswith(symbol):
            result = result[len(symbol) :].strip()
            break
        if result.endswith(symbol):
            result = result[: -len(symbol)].strip()
            break
    return f"{sign}{result}".replace(",", "").strip()


# The columns that hold a line of an unfinished basket, in parked_line and in pending_line.
LINE_COLUMNS = (
    "product_key, name, price, category, weighed, unit, eligible, tax, custom, quantity,"
    " typed_weight, tax_points, tax_included, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by,"
    " discount_kind, discount_value, discount_label,"
    " tare_weight, tare_source, barcode, code, group_name, size_label, supplier, cost, note, gift_card_code, gift_card_action,"
    " pack_name, pack_size, pack_price, decimals"
)
# The cash a payment in another method gave back as change. It came out of the drawer.
CHANGE = "CASE WHEN p.gives_change THEN p.received - p.applied ELSE 0 END"
# A sale's cash rounding as its payments stand now: what it was rung up with, and what corrections changed.
ROUNDING = (
    "sale.rounding + (SELECT coalesce(sum(new_amount - old_amount), 0) FROM payment_correction WHERE sale_id = sale.id)"
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _saved_label(label: str) -> str:
    """A discount's label as a sale keeps it: without the code, which could be used again."""
    return "Discount code" if code_in(label) else label


class RefundChanged(ValueError):
    """The sale changed since the clerk saw the refund; show it again."""


@dataclass(frozen=True)
class Back:
    """One amount to give back other than cash or vouchers."""

    method: str  # for an invoice that has been paid, how it was
    amount: int
    payment: int  # which payment on the sale, counting from 0
    originally: int  # what that payment covered, so the clerk can tell two cards apart
    gift_card_code: str = ""  # card code when going back to a gift card or store credit


@dataclass(frozen=True)
class Handover:
    """What the clerk hands back or keys in for one refund."""

    cash: int  # already rounded
    other: tuple[Back, ...]  # card refunds (one per card), invoice reduction, gift value
    vouchers: int
    forfeited: int


@dataclass(frozen=True)
class Quote:
    """One way to make a refund, exactly as the clerk is shown and confirms it."""

    quantities: tuple[int, ...]
    choice: Choice
    handover: Handover
    currency_code: str = ""


@dataclass(frozen=True)
class ReceiptPayment:
    """One payment line reconstructed from a saved sale."""

    method: str
    applied: int
    received: int
    gives_change: bool
    customer: str = ""
    note: str = ""
    gift_card_code: str = ""


@dataclass(frozen=True)
class SavedReceipt:
    """All persisted fields needed to rebuild a receipt for a saved sale."""

    number: int
    at: str
    clerk: str
    total: int
    rounding: int
    discount: int
    tax_total: int
    lines: tuple[ReceiptLine, ...]
    payments: tuple[ReceiptPayment, ...]
    change: int
    corrected: bool = False  # the way it was paid has been put right since
    note: str = ""
    customer_name: str = ""  # snapshot of customer attached when the sale was saved
    tax_exempt: bool = False
    tax_exempt_reason: str = ""
    tax_exempt_ref: str = ""
    tax_exempt_by: str = ""
    currency_code: str = ""


@dataclass(frozen=True)
class SavedRefundReceipt:
    """All persisted fields needed to rebuild a refund receipt for a saved refund."""

    refund_id: int
    sale_number: int
    at: str
    clerk: str
    reason: str
    total: int
    tax_total: int
    lines: tuple[ReceiptLine, ...]
    handover: Handover
    voucher_method: str = ""
    voucher_denomination: int = 0
    voucher_amount: int = 0  # what the vouchers settled, which can be less than their face value
    currency_code: str = ""


@dataclass(frozen=True)
class InvoiceWay:
    """What the standing invoice payments made in one way came to."""

    way: str
    left: int  # of what it settled, not given back yet
    paid: int  # what was taken, after cash rounding


@dataclass(frozen=True)
class SaleListContext:
    """Bounded summary context for one row on the Sales & refunds list."""

    items: tuple[tuple[str, int, str, int], ...] = ()  # (name, quantity, unit, gross_weight)
    methods: tuple[str, ...] = ()
    customer: str = ""


@dataclass(frozen=True)
class PastSale:
    lines: list[SoldLine]
    names: list[str]
    keys: list[str]
    tenders: list[Tender]
    refunds: list[Refunded]
    rounding: int
    units: list[str] = field(default_factory=list)
    gross_weights: list[int] = field(default_factory=list)
    tare_weights: list[int] = field(default_factory=list)
    tare_sources: list[str] = field(default_factory=list)
    invoice_parts: tuple[InvoiceWay, ...] = ()  # its standing invoice payments by way, in the order they go back
    invoice_paid: int = 0  # total taken across standing invoice payments (after cash rounding)
    invoice_rounding: int = 0  # what cash rounding added to the cash among them, or took off
    invoice_unpaid: int = 0  # remaining unpaid balance on the invoice before this refund
    cash_step: int = 1  # what its cash was rounded to
    note: str = ""
    notes: list[str] = field(default_factory=list)
    decimals: list[bool] = field(default_factory=list)  # sold in amounts with decimals
    currency_code: str = ""

    def weighed(self, position: int) -> bool:
        """Whether the line was sold by weight. A line sold by piece can have a unit too, such as a bunch."""
        return self.gross_weights[position] > 0


def _invoice_parts(parts: dict[str, list[int]], given: dict[str, int]) -> tuple[InvoiceWay, ...]:
    """The ways an invoice was paid, cards first and cash last, each with what can still go back that way."""
    order = sorted(parts, key=lambda way: (way == CASH_KEY, way not in CARDS, WAYS.index(way)))
    left = {way: parts[way][0] - given.get(way, 0) for way in order}
    # Cash given instead of a card can come to more than was paid in cash. The rest of it was the others' money.
    over = -sum(min(amount, 0) for amount in left.values())
    over += sum(amount for way, amount in given.items() if way not in parts)
    for way in order:
        taken = max(0, min(left[way], over))
        left[way], over = max(left[way], 0) - taken, over - taken
    return tuple(InvoiceWay(way, left[way], parts[way][1]) for way in order)


@dataclass(frozen=True)
class _RefundContext:
    """A saved sale with what its earlier refunds did, read in one go."""

    past: PastSale
    line_tax: tuple[int, ...]
    tax_returned: tuple[int, ...]
    line_cost: tuple[int | None, ...]  # unit cost as sold; None if unknown
    restocked: tuple[int, ...]  # how much of each line has been put back into stock
    cash_before: int  # given back as cash, before rounding
    cards_before: int  # given back on a card, or the way a paid invoice was
    paid_before: int  # cash handed over, after rounding
    payment_codes: dict[int, str] = field(default_factory=dict)  # payment position -> gift card code
    line_codes: dict[int, str] = field(default_factory=dict)  # line position -> the card it loaded
    shop_currency: str = DEFAULT_CURRENCY


class SaleStore:
    """Persistence for sales, reversals, receipts, refunds, pending checkouts, and parked carts."""

    def __init__(
        self,
        connection: Connection,
        clock: Callable[[], str] = _now,
        *,
        catalog: CatalogStore,
        staff: StaffStore,
        stored_value: StoredValueStore,
        customers: CustomerStore,
        invoices: InvoiceStore,
    ) -> None:
        self.db = connection
        self.clock = clock
        self.catalog = catalog
        self.staff = staff
        self.stored_value = stored_value
        self.customers = customers
        self.invoices = invoices
        self._has_currency_tables = (
            self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sale_currency'").fetchone()
            is not None
        )
        self._has_line_product_snapshot = (
            self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sale_line_product_snapshot'"
            ).fetchone()
            is not None
        )

    def _check_staff_discounts(self, sale: Sale) -> None:
        limit = self.staff.staff_discount_limit_for_labels(sale.staff_discount_labels())
        if not sale.staff_discounts_fit(limit):
            raise ValueError("Staff discounts exceed the current limit.")

    def _sale_currency(self, sale_id: int) -> str:
        if not self._has_currency_tables:
            return ""
        row = self.db.execute("SELECT currency FROM sale_currency WHERE sale_id = ?", (sale_id,)).fetchone()
        return str(row[0]).strip().upper() if row and row[0] else ""

    # ----- sales -----

    def save_sale(self, checkout: str, clerk: str, sale: Sale, parked_id: int | None = None) -> int:
        """Save a completed sale once and return its receipt number.

        The parked cart it was resumed from, if any, and what was kept of it as
        an unfinished checkout go in the same step.

        Saving the same checkout again returns the first receipt number and
        writes nothing.
        """
        if not sale.complete:
            raise ValueError("the sale is not paid")
        with transaction(self.db):
            if parked_id is not None:
                self.db.execute("DELETE FROM parked_cart WHERE id = ?", (parked_id,))
            self._drop_pending(checkout)
            found = self.db.execute("SELECT id FROM sale WHERE checkout = ?", (checkout,)).fetchone()
            if found:
                return int(found[0])
            self._check_staff_discounts(sale)
            discount_label = _saved_label(sale.discount.label) if sale.discount and sale.discount_total else ""
            customer_id = sale.customer_id
            customer_name = " ".join(sale.customer_name.split())
            inv_payment = sale.invoice
            if inv_payment is not None:
                inv_name = " ".join(inv_payment.customer.split())
                inv_cid = inv_payment.customer_id
                if inv_cid is None and inv_name:
                    inv_cid = self.customers.ensure_invoice_customer(inv_name).id
                if customer_id is None:
                    customer_id = inv_cid
                if not customer_name:
                    customer_name = inv_name
            else:
                inv_cid = None
            number = self.db.execute(
                "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step, note,"
                " customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, sale.total, sale.rounding, sale.discount_total, discount_label,
                 sale.cash_step, sale.note, customer_id, customer_name,
                 sale.tax_exempt, sale.tax_exempt_reason, sale.tax_exempt_ref, sale.tax_exempt_by),
            ).lastrowid  # fmt: skip
            if self._has_currency_tables:
                self.db.execute(
                    "INSERT INTO sale_currency (sale_id, currency)"
                    " VALUES (?, coalesce(nullif(trim((SELECT value FROM setting WHERE name = 'shop.currency')), ''), ?))",
                    (number, DEFAULT_CURRENCY),
                )
            for position, line in enumerate(sale.priced()):
                p = line.product
                self.db.execute(
                    "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                    " typed_weight, eligible, tax_points, tax, tax_included, tax_exempt,"
                    " tax_exempt_reason, tax_exempt_ref, tax_exempt_by, discount,"
                    " discount_kind, discount_value, discount_cents, discount_label,"
                    " gross_weight, tare_weight, tare_source, category, supplier, cost, note, gift_card_code, gift_card_action,"
                    " pack_name, pack_size, pack_price, decimals)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?)",
                    (number, position, p.key, p.display_name, p.price, p.unit, line.quantity, line.gross,
                     line.typed_weight, _marks(p.eligible), line.tax_points, line.tax, line.tax_included,
                     line.tax_exempt, line.tax_exempt_reason, line.tax_exempt_ref, line.tax_exempt_by,
                     line.off, line.discount_kind, line.discount_value, line.discount_cents,
                     _saved_label(line.discount_label), line.gross_weight, line.tare_weight, line.tare_source,
                     "" if line.custom else p.category, "" if line.custom else p.supplier,
                     None if line.custom else p.cost, line.note,
                     line.gift_card_code, line.gift_card_action,
                     p.pack_name, p.pack_size, p.pack_price, p.decimals),
                )  # fmt: skip
                if self._has_line_product_snapshot:
                    self.db.execute(
                        "INSERT INTO sale_line_product_snapshot (sale_id, position, code, barcode) VALUES (?, ?, ?, ?)",
                        (number, position, "" if line.custom else p.code, "" if line.custom else p.barcode),
                    )
                if line.is_gift_card:
                    gc_req = f"sale:{number}:line:{position}"
                    if line.gift_card_action == "reload":
                        self.stored_value.reload(
                            request=gc_req,
                            code=line.gift_card_code,
                            amount=line.gross,
                            clerk=clerk,
                            sale_id=int(number),
                            note=p.display_name,
                        )
                    else:
                        self.stored_value.issue(
                            request=gc_req,
                            code=line.gift_card_code,
                            amount=line.gross,
                            clerk=clerk,
                            kind=KIND_GIFT_CARD,
                            sale_id=int(number),
                            note=p.display_name,
                        )
                elif self.catalog._moves(p.key, p.weighed, p.unit):
                    self.catalog._movement(p.key, "sold", -line.quantity, number)
            for position, payment in enumerate(sale.payments):
                method = payment.rules
                if method is None:  # every payment taken by Sale carries its rules
                    raise ValueError("a payment has no method rules")
                count = payment.received // method.denomination if method.denomination else 0
                self.db.execute(
                    "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
                    " restricted, same_form, gives_change, gift_card_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, method.key, payment.applied, payment.received, count,
                     method.denomination, method.restricted, method.same_form, method.change,
                     payment.gift_card_code),
                )  # fmt: skip
                if payment.method == INVOICE:
                    self.invoices.create(
                        int(number),
                        payment.customer,
                        payment.note,
                        payment.applied,
                        payment.due_at,
                        inv_cid,
                    )
            self._hold_gift_cards(checkout, clerk, sale, int(number))
        return int(number)

    def _checkout_of(self, number: int) -> str:
        return str(self.db.execute("SELECT checkout FROM sale WHERE id = ?", (number,)).fetchone()[0])

    def _hold_gift_cards(self, checkout: str, clerk: str, sale: Sale, sale_id: int | None = None) -> None:
        """Make the ledger hold what this checkout redeems, however often it is saved or was reversed."""
        wanted: dict[str, int] = {}
        for payment in sale.payments:
            if payment.method == GIFT_CARD:
                wanted[payment.gift_card_code] = wanted.get(payment.gift_card_code, 0) + payment.applied
        for code, amount in wanted.items():
            if (more := amount - self.stored_value.held(checkout, code)) > 0:
                self.stored_value.redeem(
                    request=f"checkout:{checkout}:gc:{uuid4().hex}",
                    code=code,
                    amount=more,
                    clerk=clerk,
                    checkout=checkout,
                    sale_id=sale_id,
                )

    def gift_code_held(self, code: str, parked_id: int | None = None, checkout: str = "") -> bool:
        """Whether a basket other than this one (`parked_id`, `checkout`) is selling or reloading this card."""
        row = self.db.execute(
            "SELECT 1 FROM parked_line WHERE gift_card_code = ? AND parked_id IS NOT ?"
            " UNION ALL SELECT 1 FROM pending_line WHERE gift_card_code = ? AND checkout <> ?",
            (code, parked_id, code, checkout),
        ).fetchone()
        return row is not None

    def _check_gift_codes(self, sale: Sale, parked_id: int | None, checkout: str) -> None:
        for line in sale.lines:
            if line.is_gift_card and self.gift_code_held(line.gift_card_code, parked_id, checkout):
                raise ValueError(f"Card {line.gift_card_code} is in a held basket. Finish or discard that one first.")

    def save_reversal(self, request: str, checkout: str, clerk: str, authorised_by: str, sale: Sale) -> None:
        """Record every payment on an unfinished sale as reversed, all or none.

        Written before the payments leave the basket. The checkout is no longer kept
        for a restart from the same step on. Repeating a request writes nothing.
        """
        if not authorised_by:
            raise ValueError("a reversal needs an admin's approval")
        if not sale.reversible:
            raise ValueError("there are no payments to reverse")
        with transaction(self.db):
            saved = self.db.execute(
                "SELECT position, checkout, clerk, method, amount, received, authorised_by, gift_card_code"
                " FROM payment_reversal WHERE request = ? ORDER BY position",
                (request,),
            ).fetchall()
            if saved:
                expected = [
                    (
                        index,
                        checkout,
                        clerk,
                        payment.method,
                        payment.applied,
                        payment.received,
                        authorised_by,
                        payment.gift_card_code,
                    )
                    for index, payment in enumerate(sale.payments)
                ]
                if saved != expected:
                    raise ValueError("Request already used for a different payment reversal.")
                return
            if self.db.execute("SELECT 1 FROM sale WHERE checkout = ?", (checkout,)).fetchone():
                raise ValueError("this sale is already saved; refund it instead")
            self._drop_pending(checkout)
            at = self.clock()
            for position, payment in enumerate(sale.payments):
                self.db.execute(
                    "INSERT INTO payment_reversal"
                    " (request, position, checkout, at, clerk, method, amount, received, authorised_by,"
                    " gift_card_code)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (request, position, checkout, at, clerk, payment.method, payment.applied, payment.received,
                     authorised_by, payment.gift_card_code),
                )  # fmt: skip
            for code in {p.gift_card_code for p in sale.payments if p.method == GIFT_CARD}:
                if held := self.stored_value.held(checkout, code):
                    self.stored_value.reverse(
                        request=f"reversal:{request}:{code}",
                        code=code,
                        amount=held,
                        clerk=clerk,
                        authorised_by=authorised_by,
                        checkout=checkout,
                        at=at,
                    )

    def _sales_where(
        self,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
        filters: SaleFilter | None = None,
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if bounds is not None:
            clauses.append("CAST(strftime('%s', s.at) AS INTEGER) >= ? AND CAST(strftime('%s', s.at) AS INTEGER) < ?")
            params.extend(bounds)
        if filters is not None:
            if filters.start_ts is not None:
                clauses.append("CAST(strftime('%s', s.at) AS INTEGER) >= ?")
                params.append(filters.start_ts)
            if filters.end_ts is not None:
                clauses.append("CAST(strftime('%s', s.at) AS INTEGER) < ?")
                params.append(filters.end_ts)
            if filters.time_from:
                clauses.append("strftime('%H:%M', s.at, 'localtime') >= ?")
                params.append(filters.time_from)
            if filters.time_to:
                clauses.append("strftime('%H:%M', s.at, 'localtime') <= ?")
                params.append(filters.time_to)
            item_clean = filters.item_query.strip()
            if item_clean:
                item_pattern = like_pattern(item_clean)
                if self._has_line_product_snapshot:
                    clauses.append(
                        "EXISTS ("
                        "SELECT 1 FROM sale_line l"
                        " LEFT JOIN sale_line_product_snapshot snap"
                        " ON snap.sale_id = l.sale_id AND snap.position = l.position"
                        " WHERE l.sale_id = s.id AND ("
                        "l.name LIKE ? ESCAPE '\\'"
                        " OR l.product_key LIKE ? ESCAPE '\\'"
                        " OR l.gift_card_code LIKE ? ESCAPE '\\'"
                        " OR (snap.code IS NOT NULL AND snap.code LIKE ? ESCAPE '\\')"
                        " OR (snap.barcode IS NOT NULL AND snap.barcode LIKE ? ESCAPE '\\')"
                        "))"
                    )
                    params.extend([item_pattern, item_pattern, item_pattern, item_pattern, item_pattern])
                else:
                    clauses.append(
                        "EXISTS ("
                        "SELECT 1 FROM sale_line l"
                        " WHERE l.sale_id = s.id AND ("
                        "l.name LIKE ? ESCAPE '\\'"
                        " OR l.product_key LIKE ? ESCAPE '\\'"
                        " OR l.gift_card_code LIKE ? ESCAPE '\\'"
                        "))"
                    )
                    params.extend([item_pattern, item_pattern, item_pattern])
            clerk_clean = filters.clerk.strip()
            if clerk_clean:
                clauses.append("s.clerk = ? COLLATE NOCASE")
                params.append(clerk_clean)
            customer_clean = filters.customer.strip()
            if customer_clean:
                cust_pattern = like_pattern(customer_clean)
                cust_clause, cust_params = customer_like_predicate(customer_clean, alias="c")
                clauses.append(
                    "("
                    "s.customer_name LIKE ? ESCAPE '\\'"
                    f" OR EXISTS (SELECT 1 FROM customer c WHERE c.id = s.customer_id AND {cust_clause})"
                    " OR EXISTS (SELECT 1 FROM invoice v WHERE v.sale_id = s.id AND v.customer LIKE ? ESCAPE '\\')"
                    ")"
                )
                params.extend([cust_pattern, *cust_params, cust_pattern])
            method_clean = filters.payment_method.strip()
            if method_clean:
                clauses.append("EXISTS (SELECT 1 FROM standing_payment p WHERE p.sale_id = s.id AND p.method = ?)")
                params.append(method_clean)
            if filters.amount_min is not None:
                clauses.append("s.total >= ?")
                params.append(filters.amount_min)
            if filters.amount_max is not None:
                clauses.append("s.total <= ?")
                params.append(filters.amount_max)
        cleaned = query.strip()
        if cleaned:
            pattern = like_pattern(cleaned)
            customer_clause, customer_params = customer_like_predicate(cleaned, alias="c")
            or_parts = [
                "s.clerk LIKE ? ESCAPE '\\'",
                "CAST(s.id AS TEXT) LIKE ? ESCAPE '\\'",
                "s.customer_name LIKE ? ESCAPE '\\'",
                f"EXISTS (SELECT 1 FROM customer c WHERE c.id = s.customer_id AND {customer_clause})",
                "EXISTS (SELECT 1 FROM invoice v WHERE v.sale_id = s.id AND v.customer LIKE ? ESCAPE '\\')",
                "EXISTS (SELECT 1 FROM sale_line l WHERE l.sale_id = s.id AND l.name LIKE ? ESCAPE '\\')",
                "EXISTS (SELECT 1 FROM standing_payment p WHERE p.sale_id = s.id AND p.method LIKE ? ESCAPE '\\')",
            ]
            params.extend([pattern, pattern, pattern, *customer_params, pattern, pattern, pattern])
            if method_keys:
                marks = ", ".join("?" for _ in method_keys)
                or_parts.append(
                    f"EXISTS (SELECT 1 FROM standing_payment p WHERE p.sale_id = s.id AND p.method IN ({marks}))"
                )
                params.extend(method_keys)
            spec = active_currency()
            amount_text = _strip_currency_symbols(cleaned)
            if amount_text and any(ch.isdigit() for ch in amount_text):
                if spec.decimals == 0:
                    or_parts.append("CAST(s.total AS TEXT) LIKE ? ESCAPE '\\'")
                else:
                    or_parts.append("printf('%.2f', s.total / 100.0) LIKE ? ESCAPE '\\'")
                params.append(like_pattern(amount_text))
            clauses.append("(" + " OR ".join(or_parts) + ")")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def sale_count(
        self,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
        filters: SaleFilter | None = None,
    ) -> int:
        where, params = self._sales_where(bounds, query, method_keys, filters)
        return int(self.db.execute(f"SELECT count(*) FROM sale s{where}", params).fetchone()[0])

    def took_cash(self, number: int) -> bool:
        """Whether cash was handed over for this saved sale, or given as change."""
        found = self.db.execute(
            f"SELECT 1 FROM payment p WHERE p.sale_id = ? AND ((p.method = 'Cash' AND p.received > 0) OR {CHANGE} > 0)",
            (number,),
        ).fetchone()
        return found is not None

    def recent_sales(
        self,
        limit: int,
        offset: int = 0,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
        filters: SaleFilter | None = None,
    ) -> list[tuple[int, str, str, int, int, bool, str]]:
        """Newest first: receipt number, time, clerk, total, refund count, whether it was corrected, and currency code."""
        where, params = self._sales_where(bounds, query, method_keys, filters)
        if self._has_currency_tables:
            rows = self.db.execute(
                "SELECT s.id, s.at, s.clerk, s.total,"
                " (SELECT count(*) FROM refund r WHERE r.sale_id = s.id),"
                " EXISTS (SELECT 1 FROM payment_correction c WHERE c.sale_id = s.id),"
                " coalesce(sc.currency, '')"
                f" FROM sale s LEFT JOIN sale_currency sc ON sc.sale_id = s.id{where}"
                " ORDER BY s.id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            return [
                (
                    int(n),
                    at,
                    clerk,
                    int(total),
                    int(refunds),
                    bool(corrected),
                    str(currency or "").strip().upper(),
                )
                for n, at, clerk, total, refunds, corrected, currency in rows
            ]
        rows = self.db.execute(
            "SELECT s.id, s.at, s.clerk, s.total,"
            " (SELECT count(*) FROM refund r WHERE r.sale_id = s.id),"
            " EXISTS (SELECT 1 FROM payment_correction c WHERE c.sale_id = s.id)"
            f" FROM sale s{where} ORDER BY s.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [
            (int(n), at, clerk, int(total), int(refunds), bool(corrected), "")
            for n, at, clerk, total, refunds, corrected in rows
        ]

    def sale_list_context(self, sale_ids: Sequence[int]) -> dict[int, SaleListContext]:
        """Bounded item, standing payment method, and customer summary for a single page of sales."""
        ids = tuple(dict.fromkeys(int(n) for n in sale_ids))
        if not ids:
            return {}
        marks = ", ".join("?" for _ in ids)
        items_by_sale: dict[int, list[tuple[str, int, str, int]]] = {sid: [] for sid in ids}
        for sale_id, name, quantity, unit, gross_weight in self.db.execute(
            f"SELECT sale_id, name, quantity, unit, gross_weight FROM sale_line"
            f" WHERE sale_id IN ({marks}) ORDER BY sale_id, position",
            ids,
        ).fetchall():
            items_by_sale[int(sale_id)].append((str(name), int(quantity), str(unit), int(gross_weight)))
        methods_by_sale: dict[int, list[str]] = {sid: [] for sid in ids}
        for sale_id, method in self.db.execute(
            f"SELECT sale_id, method FROM standing_payment WHERE sale_id IN ({marks}) ORDER BY sale_id, position",
            ids,
        ).fetchall():
            sid = int(sale_id)
            m = str(method)
            if m and m not in methods_by_sale[sid]:
                methods_by_sale[sid].append(m)
        customers_by_sale: dict[int, str] = {}
        for sale_id, customer in self.db.execute(
            "SELECT s.id, coalesce(nullif(s.customer_name, ''),"
            " (SELECT v.customer FROM invoice v WHERE v.sale_id = s.id LIMIT 1), '')"
            f" FROM sale s WHERE s.id IN ({marks})",
            ids,
        ).fetchall():
            customers_by_sale[int(sale_id)] = str(customer)
        return {
            sid: SaleListContext(
                items=tuple(items_by_sale[sid]),
                methods=tuple(methods_by_sale[sid]),
                customer=customers_by_sale.get(sid, ""),
            )
            for sid in ids
        }

    def historical_sale_clerks(self) -> tuple[str, ...]:
        """Distinct historical clerk attributions recorded on saved sales, sorted case-insensitively."""
        rows = self.db.execute(
            "SELECT DISTINCT clerk FROM sale WHERE clerk <> '' ORDER BY clerk COLLATE NOCASE"
        ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def historical_sale_methods(self) -> tuple[str, ...]:
        """Distinct standing payment method keys recorded on saved sales."""
        rows = self.db.execute(
            "SELECT DISTINCT method FROM standing_payment WHERE method <> '' ORDER BY method COLLATE NOCASE"
        ).fetchall()
        return tuple(str(row[0]) for row in rows)

    # ----- receipts -----

    def sale_receipt(self, number: int) -> SavedReceipt:
        """Load all persisted fields needed to rebuild a receipt for `number`."""
        sale = self.db.execute(
            f"SELECT id, at, clerk, total, {ROUNDING}, discount, note, customer_name,"
            " tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by FROM sale WHERE id = ?",
            (number,),
        ).fetchone()
        if not sale:
            raise KeyError(number)
        tx_currency = self._sale_currency(number)
        money_currency = tx_currency or None
        line_rows = self.db.execute(
            "SELECT name, unit, quantity, net, typed_weight, tax, discount_cents,"
            " gross_weight, tare_weight, tare_source, note, tax_exempt, tax_exempt_reason, tax_exempt_ref, gift_card_code,"
            " pack_name, pack_size FROM sale_line WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        whole_exempt = bool(sale[8])
        lines = tuple(
            ReceiptLine(
                name=name,
                unit=unit if int(gross_weight) > 0 else "",
                quantity=int(quantity),
                gross_weight=int(gross_weight),
                tare_weight=int(tare_weight),
                tare_source=tare_source,
                typed_weight=bool(typed_weight),
                total_cents=int(net),
                note=note,
                tax_exempt=bool(line_tax_exempt) and not whole_exempt,
                tax_exempt_reason=line_exempt_reason if bool(line_tax_exempt) and not whole_exempt else "",
                tax_exempt_ref=line_exempt_ref if bool(line_tax_exempt) and not whole_exempt else "",
                detail=(
                    f"Card {mask_code(gc_code)}  \u00b7  Balance {money(self.stored_value.balance_after(gc_code, sale_id=number), money_currency)}"
                    if gc_code
                    else ""
                ),
                pack_name=pack_name,
                pack_size=int(pack_size),
            )
            for (
                name,
                unit,
                quantity,
                net,
                typed_weight,
                _tax,
                _disc,
                gross_weight,
                tare_weight,
                tare_source,
                note,
                line_tax_exempt,
                line_exempt_reason,
                line_exempt_ref,
                gc_code,
                pack_name,
                pack_size,
            ) in line_rows
        )
        tax_total = sum(int(row[5]) for row in line_rows)
        discount = int(sale[5]) + sum(int(row[6]) for row in line_rows)
        invoice_row = self.db.execute("SELECT customer, note FROM invoice WHERE sale_id = ?", (number,)).fetchone()
        inv_customer = invoice_row[0] if invoice_row else ""
        inv_note = invoice_row[1] if invoice_row else ""
        pay_rows = self.db.execute(
            "SELECT method, applied, received, gives_change, gift_card_code"
            " FROM standing_payment WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        corrected = self.db.execute("SELECT 1 FROM payment_correction WHERE sale_id = ?", (number,)).fetchone()
        payments = tuple(
            ReceiptPayment(
                method=method,
                applied=int(applied),
                received=int(received),
                gives_change=bool(gives_change),
                customer=inv_customer if method == INVOICE else "",
                note=(
                    inv_note
                    if method == INVOICE
                    else (
                        f"Card {mask_code(gc_code)}  \u00b7  Remaining {money(self.stored_value.balance_after(gc_code, sale_id=number, checkout=self._checkout_of(number)), money_currency)}"
                        if method == GIFT_CARD and gc_code
                        else ""
                    )
                ),
                gift_card_code=gc_code if method == GIFT_CARD else "",
            )
            for method, applied, received, gives_change, gc_code in pay_rows
        )
        change = sum(max(p.received - p.applied, 0) for p in payments if p.gives_change or p.method == CASH_KEY)
        return SavedReceipt(
            number=int(sale[0]),
            at=sale[1],
            clerk=sale[2],
            total=int(sale[3]),
            rounding=int(sale[4]),
            discount=discount,
            tax_total=tax_total,
            lines=lines,
            payments=payments,
            change=change,
            corrected=corrected is not None,
            note=sale[6],
            customer_name=str(sale[7]),
            tax_exempt=bool(sale[8]),
            tax_exempt_reason=sale[9],
            tax_exempt_ref=sale[10],
            tax_exempt_by=sale[11],
            currency_code=tx_currency,
        )

    def refund_id_for_request(self, request: str) -> int | None:
        """Return the saved refund ID for `request`, or None if it has not been saved."""
        row = self.db.execute("SELECT id FROM refund WHERE request = ?", (request,)).fetchone()
        return int(row[0]) if row else None

    def sale_refund_ids(self, number: int) -> tuple[int, ...]:
        """Saved refund IDs for sale `number`, newest first."""
        rows = self.db.execute("SELECT id FROM refund WHERE sale_id = ? ORDER BY id DESC", (number,)).fetchall()
        return tuple(int(row[0]) for row in rows)

    def refund_receipt(self, refund_id: int) -> SavedRefundReceipt:
        """Load all persisted fields needed to rebuild a refund receipt for `refund_id`."""
        row = self.db.execute(
            "SELECT id, sale_id, at, clerk, reason, handover FROM refund WHERE id = ?",
            (refund_id,),
        ).fetchone()
        if not row:
            raise KeyError(refund_id)
        sale_number = int(row[1])
        line_rows = self.db.execute(
            "SELECT s.name, s.unit, s.gross_weight, l.quantity, l.amount, l.tax"
            " FROM refund_line l"
            " JOIN sale_line s ON s.sale_id = ? AND s.position = l.position"
            " WHERE l.refund_id = ?"
            " ORDER BY l.position",
            (sale_number, refund_id),
        ).fetchall()
        lines = tuple(
            ReceiptLine(
                name=name,
                unit=unit if int(gross_weight) > 0 else "",
                quantity=int(quantity),
                gross_weight=int(quantity) if int(gross_weight) > 0 else 0,
                tare_weight=0,
                tare_source="",
                typed_weight=False,
                total_cents=int(amount),
            )
            for name, unit, gross_weight, quantity, amount, _tax in line_rows
        )
        total = sum(int(line_row[4]) for line_row in line_rows)
        tax_total = sum(int(line_row[5]) for line_row in line_rows)
        handover = _handover_from(row[5])
        voucher_method = ""
        voucher_denomination = 0
        voucher_amount = 0
        if handover.vouchers:
            method_row = self.db.execute(
                "SELECT method FROM refund_method WHERE refund_id = ? AND vouchers > 0 LIMIT 1",
                (refund_id,),
            ).fetchone()
            if method_row:
                voucher_method = str(method_row[0])
                denom_row = self.db.execute(
                    "SELECT denomination FROM standing_payment WHERE sale_id = ? AND method = ? AND denomination > 0 LIMIT 1",
                    (sale_number, voucher_method),
                ).fetchone()
                if denom_row:
                    voucher_denomination = int(denom_row[0])
            settled = self.db.execute(
                "SELECT coalesce(sum(amount), 0) FROM refund_method WHERE refund_id = ? AND vouchers > 0",
                (refund_id,),
            ).fetchone()
            voucher_amount = int(settled[0])
        cur_row = (
            self.db.execute("SELECT currency FROM refund_currency WHERE refund_id = ?", (refund_id,)).fetchone()
            if self._has_currency_tables
            else None
        )
        tx_currency = str(cur_row[0]).strip().upper() if cur_row and cur_row[0] else self._sale_currency(sale_number)
        return SavedRefundReceipt(
            refund_id=int(row[0]),
            sale_number=sale_number,
            at=str(row[2]),
            clerk=str(row[3]),
            reason=str(row[4]),
            total=total,
            tax_total=tax_total,
            lines=lines,
            handover=handover,
            voucher_method=voucher_method,
            voucher_denomination=voucher_denomination,
            voucher_amount=voucher_amount,
            currency_code=tx_currency,
        )

    # ----- refunds -----

    def _load_past_sale(self, number: int) -> _RefundContext:
        if self._has_currency_tables:
            sale = self.db.execute(
                f"SELECT {ROUNDING}, sale.cash_step, sale.note, coalesce(sc.currency, ''),"
                " coalesce(nullif(trim((SELECT value FROM setting WHERE name = 'shop.currency')), ''), ?)"
                " FROM sale LEFT JOIN sale_currency sc ON sc.sale_id = sale.id WHERE sale.id = ?",
                (DEFAULT_CURRENCY, number),
            ).fetchone()
        else:
            row = self.db.execute(
                f"SELECT {ROUNDING}, cash_step, note,"
                " coalesce(nullif(trim((SELECT value FROM setting WHERE name = 'shop.currency')), ''), ?)"
                " FROM sale WHERE id = ?",
                (DEFAULT_CURRENCY, number),
            ).fetchone()
            sale = (row[0], row[1], row[2], "", row[3]) if row else None
        if not sale:
            raise KeyError(number)
        sale_currency = str(sale[3] or "").strip().upper()
        shop_currency = str(sale[4] or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
        rows = self.db.execute(
            "SELECT position, product_key, name, net, quantity, eligible, unit, gross_weight, tare_weight,"
            " tare_source, tax, cost, note, gift_card_code, price, discount_kind, pack_size, pack_price, decimals"
            " FROM sale_line WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tender_rows = self.db.execute(
            "SELECT method, applied, vouchers, denomination, restricted, same_form, gives_change, position,"
            " gift_card_code FROM standing_payment WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tenders = [
            Tender(Method(key, denomination, bool(restricted), bool(same), bool(change)), applied, vouchers, position)
            for key, applied, vouchers, denomination, restricted, same, change, position, _gc_code in tender_rows
        ]
        invoice_parts: dict[str, list[int]] = {}  # by way: what it settled, and what was taken
        invoice_unpaid = 0
        payment_codes = {int(position): str(gc_code) for *_, position, gc_code in tender_rows if gc_code}
        if any(tender.method.key == INVOICE for tender in tenders):
            for way, settled, paid in self.db.execute(
                "SELECT i.way, sum(i.amount), sum(i.paid) FROM invoice_payment i"
                f" WHERE i.invoice_id = ? AND {STANDING} GROUP BY i.way",
                (number,),
            ):
                invoice_parts[str(way)] = [int(settled), int(paid)]
            inv_row = self.db.execute("SELECT amount FROM invoice WHERE sale_id = ?", (number,)).fetchone()
            inv_returned = self.db.execute(
                "SELECT coalesce(sum(m.amount), 0) FROM refund r JOIN refund_method m ON m.refund_id = r.id"
                " WHERE r.sale_id = ? AND m.given_by = ?",
                (number, INVOICE),
            ).fetchone()
            if inv_row:
                invoice_settled = sum(settled for settled, _ in invoice_parts.values())
                invoice_unpaid = max(int(inv_row[0]) - int(inv_returned[0]) - invoice_settled, 0)
        returned_by_pos = {
            int(position): (int(returned), int(amount), int(tax), int(restocked))
            for position, returned, amount, tax, restocked in self.db.execute(
                "SELECT l.position, coalesce(sum(l.quantity), 0), coalesce(sum(l.amount), 0), coalesce(sum(l.tax), 0),"
                " coalesce(sum(CASE WHEN l.restocked THEN l.quantity END), 0)"
                " FROM refund r JOIN refund_line l ON l.refund_id = r.id"
                " WHERE r.sale_id = ? GROUP BY l.position",
                (number,),
            ).fetchall()
        }
        lines = []
        line_tax = []
        tax_returned = []
        line_cost = []
        restocked_before = []
        for row in rows:
            position, _, _, net, quantity, eligible, _, _, _, _, tax, cost, _, _, price, kind, size, pack_price, _ = row
            returned, amount, already_tax, restocked = returned_by_pos.get(position, (0, 0, 0, 0))
            line_cost.append(cost)
            restocked_before.append(restocked)
            if kind == "override":
                size = pack_price = 0  # a price set by hand goes evenly with the quantity
            lines.append(SoldLine(net, quantity, _marked(eligible), returned, amount, price, size, pack_price))
            line_tax.append(int(tax))
            tax_returned.append(already_tax)
        by_refund: dict[int, dict[int, list[MethodReturn]]] = {}
        cash_before = cards_before = paid_before = 0
        invoice_given: dict[str, int] = {}  # invoice money given back already, by how
        for refund_id, money_paid, method, held, amount_back, vouchers, forfeited, given_by, payment in self.db.execute(
            "SELECT r.id, r.money_paid, m.method, m.held, m.amount, m.vouchers, m.forfeited, m.given_by, m.payment"
            " FROM refund r LEFT JOIN refund_method m ON m.refund_id = r.id"
            " WHERE r.sale_id = ? ORDER BY r.id, m.rowid",
            (number,),
        ).fetchall():
            if refund_id not in by_refund:
                by_refund[refund_id] = {0: [], 1: []}
                paid_before += int(money_paid)
            if method is not None:
                by_refund[refund_id][held].append(MethodReturn(method, amount_back, vouchers, forfeited, payment))
                if held == 0 and given_by == CASH_KEY:
                    cash_before += int(amount_back)
                elif held == 0 and given_by != INVOICE:
                    cards_before += int(amount_back)
                if held == 0 and method == INVOICE and given_by != INVOICE:
                    invoice_given[given_by] = invoice_given.get(given_by, 0) + int(amount_back)
        refunds = [Refunded(tuple(parts[0]), tuple(parts[1])) for parts in by_refund.values()]
        past = PastSale(
            lines,
            [r[2] for r in rows],
            [r[1] for r in rows],
            tenders,
            refunds,
            sale[0],
            units=[r[6] for r in rows],
            gross_weights=[int(r[7]) for r in rows],
            tare_weights=[int(r[8]) for r in rows],
            tare_sources=[r[9] for r in rows],
            invoice_parts=_invoice_parts(invoice_parts, invoice_given),
            invoice_paid=sum(paid for _, paid in invoice_parts.values()),
            invoice_rounding=invoice_parts.get(CASH_KEY, [0, 0])[1] - invoice_parts.get(CASH_KEY, [0, 0])[0],
            invoice_unpaid=invoice_unpaid,
            cash_step=sale[1],
            note=sale[2],
            notes=[r[12] for r in rows],
            decimals=[bool(r[18]) for r in rows],
            currency_code=sale_currency,
        )
        return _RefundContext(
            past,
            tuple(line_tax),
            tuple(tax_returned),
            tuple(line_cost),
            tuple(restocked_before),
            cash_before,
            cards_before,
            paid_before,
            payment_codes,
            {position: str(r[13]) for position, r in enumerate(rows) if r[13]},
            shop_currency,
        )

    def past_sale(self, number: int) -> PastSale:
        return self._load_past_sale(number).past

    @staticmethod
    def _tax_back(tax: int, already: int, line: SoldLine, quantity: int, amount: int) -> int:
        """Tax reversed with this return, cumulatively so a full return reverses every cent.

        On a line charged the pack rate it goes with the money given back, `amount` this time, and not with the
        pieces, which may come back for nothing.
        """
        after = line.returned + quantity
        if line.packed and after != line.quantity:
            back = line.returned_amount + amount
            return int((tax * back * 2 + line.net) // (line.net * 2) - already) if line.net else 0
        return int((tax * after * 2 + line.quantity) // (line.quantity * 2) - already)

    @staticmethod
    def _cost_back(cost: int | None, before: int, quantity: int, restocked: bool) -> int | None:
        """The cost, in cents, that comes back with this much of a sale line. None if its cost is unknown.

        Only goods put back into stock bring their cost back. It is worked out on all of the line put back so
        far (`before` and these), less what came back before, so that part returns never leave a cent behind.
        """
        if cost is None:
            return None
        if not restocked:
            return 0
        return line_total(cost, before + quantity) - line_total(cost, before)

    def plan(self, number: int, quantities: list[int]) -> Plan:
        past = self.past_sale(number)
        return plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)

    def _check_gift_lines(self, context: _RefundContext, quantities: Sequence[int]) -> None:
        for position, code in context.line_codes.items():
            if position < len(quantities) and quantities[position]:
                loaded, left = context.past.lines[position].net, self.stored_value.balance(code)
                if left < loaded:
                    raise ValueError(
                        f"Gift card {code} has been used: only {money(left)} of {money(loaded)} is left,"
                        " so it cannot be refunded."
                    )

    @staticmethod
    def _has_stored_value_credit(handover: Handover) -> bool:
        return any(back.method == GIFT_CARD and back.amount > 0 for back in handover.other)

    @staticmethod
    def _check_refund_currency(context: _RefundContext, handover: Handover) -> None:
        """Block cash or stored-value refund credits when the sale currency differs from the active shop currency."""
        past = context.past
        current_currency = context.shop_currency
        if not past.currency_code or past.currency_code == current_currency:
            return
        if handover.cash > 0:
            raise RefundBlocked(
                f"This sale was paid in {past.currency_code}, so it cannot be refunded in cash"
                f" while the till is in {current_currency}."
            )
        if SaleStore._has_stored_value_credit(handover):
            raise RefundBlocked(
                f"This sale was paid in {past.currency_code}, so it cannot be refunded to store credit"
                f" or a gift card while the till is in {current_currency}."
            )

    def quotes(
        self,
        number: int,
        quantities: list[int],
        cash_instead_of_card: bool = False,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> list[Quote]:
        """What would be handed back, for the review screen. The usual way first."""
        context = self._load_past_sale(number)
        past = context.past
        plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
        code = validate_code(store_credit_code) if to_store_credit and store_credit_code.strip() else ""
        self._check_gift_lines(context, quantities)
        built = [
            Quote(
                tuple(quantities),
                choice,
                self._hand(context, choice, quantities, cash_instead_of_card, to_store_credit, code),
                past.currency_code,
            )
            for choice in plan.choices
        ]
        current_currency = context.shop_currency
        if past.currency_code and past.currency_code != current_currency:
            compatible = [
                quote
                for quote in built
                if quote.handover.cash == 0 and not self._has_stored_value_credit(quote.handover)
            ]
            if not compatible:
                has_cash = any(quote.handover.cash > 0 for quote in built)
                has_stored_value = any(self._has_stored_value_credit(quote.handover) for quote in built)
                if has_stored_value and not has_cash:
                    raise RefundBlocked(
                        f"This sale was paid in {past.currency_code}, so it cannot be refunded to store credit"
                        f" or a gift card while the till is in {current_currency}."
                    )
                if has_stored_value and has_cash:
                    raise RefundBlocked(
                        f"This sale was paid in {past.currency_code}, so it cannot be refunded in cash,"
                        f" store credit, or a gift card while the till is in {current_currency}."
                    )
                raise RefundBlocked(
                    f"This sale was paid in {past.currency_code}, so it cannot be refunded in cash"
                    f" while the till is in {current_currency}."
                )
            return compatible
        return built

    @staticmethod
    def _given_by(method: str, cash_instead_of_card: bool) -> str:
        """How money paid in this method goes back: on the card it came from, or else in cash."""
        if method == GIFT_CARD:
            return GIFT_CARD  # never paid out in cash
        if method not in CARDS:
            return CASH_KEY
        return CASH_KEY if cash_instead_of_card else method

    @staticmethod
    def _taken(context: _RefundContext) -> int:
        """The money taken for the sale. An invoice still owed, or a method given back in its own form, is not money."""
        paid = sum(t.applied for t in context.past.tenders if t.method.key != INVOICE and not t.method.held)
        return paid + context.past.invoice_paid

    @staticmethod
    def _money_allocations(
        context: _RefundContext, choice: Choice, cash_instead_of_card: bool, to_store_credit: bool = False
    ) -> list[tuple[MethodReturn, str, int]]:
        """Split each refund money_part into (part, given_by, amount).

        A return first reduces what is still owed on an invoice (`INVOICE`). Only what is beyond that
        is given back: the way each standing payment came in, and no more that way than it settled.
        """
        allocations: list[tuple[MethodReturn, str, int]] = []
        for part in choice.money_parts:
            if part.key != INVOICE:
                via = GIFT_CARD if to_store_credit else SaleStore._given_by(part.key, cash_instead_of_card)
                allocations.append((part, via, part.amount))
                continue
            past = context.past
            if not past.invoice_parts:
                allocations.append((part, INVOICE, part.amount))
                continue
            rest = part.amount
            by_way: dict[str, int] = {}
            for via, can in ((INVOICE, past.invoice_unpaid), *((one.way, one.left) for one in past.invoice_parts)):
                take = max(0, min(can, rest))
                if take:
                    if via != INVOICE:
                        via = GIFT_CARD if to_store_credit else CASH_KEY if cash_instead_of_card else via
                    by_way[via] = by_way.get(via, 0) + take
                    rest -= take
            if rest:
                over = GIFT_CARD if to_store_credit else CASH_KEY
                by_way[over] = by_way.get(over, 0) + rest
            allocations += [(part, via, amount) for via, amount in by_way.items()]
        return allocations

    def _to_cards(
        self,
        context: _RefundContext,
        choice: Choice,
        quantities: list[int],
        cash_instead_of_card: bool,
        to_store_credit: bool = False,
    ) -> dict[tuple[str, int, str], int]:
        """What goes back on each card payment, or each way an invoice was paid, by the method key,
        the payment's position on the sale, and the way.

        Card money given as cash before may have been rounded up. That came out of what was
        taken too, so a card gets no more than is left of it.
        """
        left = max(self._taken(context) - context.cards_before - context.paid_before, 0)
        amounts: dict[tuple[str, int, str], int] = {}
        for part, via, part_amount in self._money_allocations(context, choice, cash_instead_of_card, to_store_credit):
            if via not in (CASH_KEY, INVOICE):
                given = min(part_amount, left)
                amounts[part.key, part.payment, via] = amounts.get((part.key, part.payment, via), 0) + given
                left -= given
        # A fully returned cash-paid invoice can have collected more than its
        # principal. Credit the remaining rounding even if an earlier return
        # exhausted the invoice portion of a mixed sale.
        if (
            to_store_credit
            and 0
            < left
            <= context.past.invoice_rounding + context.past.rounding + context.cash_before - context.paid_before
            and self._all_returned(context, quantities)
        ):
            invoice = next((t for t in context.past.tenders if t.method.key == INVOICE), None)
            if invoice is not None:
                key = (INVOICE, invoice.payment, GIFT_CARD)
                amounts[key] = amounts.get(key, 0) + left
        return amounts

    @staticmethod
    def _all_returned(context: _RefundContext, quantities: list[int]) -> bool:
        return all(line.returned + q == line.quantity for line, q in zip(context.past.lines, quantities, strict=True))

    def _hand(
        self,
        context: _RefundContext,
        choice: Choice,
        quantities: list[int],
        cash_instead_of_card: bool,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> Handover:
        tenders = context.past.tenders
        cash_step = context.past.cash_step  # the sale's own rounding, whatever the till's is now

        def back(method: str, amount: int, payment: int, via: str = "") -> Back:
            if method == INVOICE and via != INVOICE:
                return Back(
                    via, amount, payment, next(one.paid for one in context.past.invoice_parts if one.way == via)
                )
            mine = [(tender.payment, tender.applied) for tender in tenders if tender.method.key == method]
            position = payment if method in (*CARDS, GIFT_CARD) else mine[0][0]
            originally = sum(applied for p, applied in mine if method not in (*CARDS, GIFT_CARD) or p == position)
            gc_code = context.payment_codes.get(position, "") if method == GIFT_CARD else ""
            return Back(method, amount, position, originally, gc_code)

        allocations = self._money_allocations(context, choice, cash_instead_of_card, to_store_credit)
        cash_now = sum(part_amount for _, via, part_amount in allocations if via == CASH_KEY)
        to_cards = self._to_cards(context, choice, quantities, cash_instead_of_card, to_store_credit)
        other: list[Back] = []
        if to_store_credit:
            other = [back(part.key, amount, part.payment, via) for part, via, amount in allocations if via == INVOICE]
            if credit_total := sum(to_cards.values()):
                other.append(Back(GIFT_CARD, credit_total, -1, 0, store_credit_code))
        else:
            other = [
                back(part.key, amount, part.payment, via)
                for part, via, part_amount in allocations
                if via != CASH_KEY
                and (amount := part_amount if via == INVOICE else to_cards.get((part.key, part.payment, via), 0))
            ]
        # The most cash this sale may give back in all: the money taken for it that has not gone back on
        # a card, rounded down to a coin.
        on_cards = context.cards_before + sum(to_cards.values())
        most = (self._taken(context) - on_cards) // cash_step * cash_step
        other += [back(part.key, part.amount, 0) for part in choice.methods if part.amount and not part.vouchers]
        # Rounded on the running total for the sale, less what has already been handed over.
        cash = 0
        if cash_now:
            cash = max(0, min(round_cash(context.cash_before + cash_now, cash_step), most) - context.paid_before)
        # Each cash payment of an invoice was rounded on its own, which the sale's one rounding says nothing
        # about. With everything back, what is left of the money taken goes back.
        if (
            not to_store_credit
            and (cash_now > 0 or context.cash_before > 0)
            and self._all_returned(context, quantities)
            and any(one.way == CASH_KEY for one in context.past.invoice_parts)
        ):
            left = self._taken(context) - on_cards - context.paid_before
            if abs(left - cash) < abs(context.past.invoice_rounding) + max(CASH_STEPS):
                # Cash actually collected is returnable even when smaller coins
                # became available after invoicing. Only conversion of a noncash
                # tender can introduce coins that were never taken.
                # Use lifetime totals: partial returns can consume an invoice's
                # cash principal first even when the clerk selected card conversion.
                collected_cash = sum(one.paid for one in context.past.invoice_parts if one.way == CASH_KEY)
                collected_cash += sum(t.applied for t in context.past.tenders if t.method.key == CASH_KEY)
                converted = max(self._taken(context) - on_cards - collected_cash, 0)
                cash = max(left - converted % cash_step, 0)
        return Handover(cash, tuple(other), choice.vouchers, choice.forfeited)

    def save_refund(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        confirmed: Quote,
        restock: frozenset[int] = frozenset(),
        cash_instead_of_card: bool = False,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> Handover:
        """Save the refund the clerk confirmed and return what was handed back.

        The quote is worked out again inside the write. If it is no longer the
        same, nothing is saved. Repeating a request writes nothing.
        """
        if not reason.strip():
            raise ValueError("a refund needs a reason")
        quantities = list(confirmed.quantities)
        code = validate_code(store_credit_code) if to_store_credit and store_credit_code.strip() else ""
        with transaction(self.db):
            found = self.db.execute(
                "SELECT id, sale_id, money, money_paid, handover FROM refund WHERE request = ?", (request,)
            ).fetchone()
            if found:
                stored_id, stored_sale_id, stored_money, stored_money_paid, stored_handover_text = found
                stored_handover = _handover_from(stored_handover_text)
                expected_money = confirmed.choice.money - confirmed.choice.rounding
                stored_lines = [
                    (int(pos), int(qty))
                    for pos, qty in self.db.execute(
                        "SELECT position, quantity FROM refund_line WHERE refund_id = ? ORDER BY position",
                        (stored_id,),
                    ).fetchall()
                ]
                expected_lines = [(pos, qty) for pos, qty in enumerate(quantities) if qty]
                if (
                    stored_sale_id != number
                    or stored_money != expected_money
                    or stored_money_paid != confirmed.handover.cash
                    or stored_handover != confirmed.handover
                    or stored_lines != expected_lines
                ):
                    raise ValueError("that request already recorded something else")
                return stored_handover
            if not any(quantities):
                raise ValueError("nothing is being returned")
            context = self._load_past_sale(number)
            past = context.past
            sold = [line.quantity for line in past.lines]
            if len(quantities) != len(sold) or any(not 0 <= q <= s for q, s in zip(quantities, sold, strict=True)):
                raise ValueError("those quantities are not on this sale")
            for position, (quantity, line) in enumerate(zip(quantities, past.lines, strict=True)):
                whole = not part_of_a_piece(quantity, past.weighed(position), past.decimals[position])
                if not whole and quantity != line.quantity - line.returned:
                    # What was left of a part piece could be reviewed, so it has changed since.
                    raise RefundChanged(
                        "an item sold by the piece comes back in whole numbers, unless it is all that is left;"
                        " look at the refund again"
                    )
            try:
                plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
            except ValueError as error:  # it could be quoted before, so something has changed since
                raise RefundChanged("this sale has changed; look at the refund again") from error
            if confirmed.choice not in plan.choices:
                raise RefundChanged("this sale has changed; look at the refund again")
            if confirmed.currency_code and past.currency_code and confirmed.currency_code != past.currency_code:
                raise RefundChanged("this sale has changed; look at the refund again")
            handover = self._hand(context, confirmed.choice, quantities, cash_instead_of_card, to_store_credit, code)
            if handover != confirmed.handover:
                raise RefundChanged("the amounts have changed; look at the refund again")
            self._check_refund_currency(context, handover)
            for back in handover.other:
                if back.method == GIFT_CARD and back.amount > 0 and not back.gift_card_code:
                    raise ValueError("A store credit code is required.")
                if back.method == GIFT_CARD and to_store_credit and self.gift_code_held(back.gift_card_code):
                    raise ValueError(f"Card {back.gift_card_code} is in a held basket. Use another code.")
            self._check_gift_lines(context, quantities)

            refund_id = self.db.execute(
                "INSERT INTO refund (request, sale_id, at, clerk, reason, money, money_paid, handover)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                # The money and the held methods together come to the value of the goods.
                (request, number, self.clock(), clerk, reason,
                 confirmed.choice.money - confirmed.choice.rounding, handover.cash,
                 _handover_text(handover)),
            ).lastrowid  # fmt: skip
            if self._has_currency_tables:
                self.db.execute(
                    "INSERT INTO refund_currency (refund_id, currency)"
                    " VALUES (?, coalesce("
                    "(SELECT currency FROM sale_currency WHERE sale_id = ?),"
                    " nullif(trim((SELECT value FROM setting WHERE name = 'shop.currency')), ''),"
                    " ?))",
                    (refund_id, number, DEFAULT_CURRENCY),
                )
            for position, (quantity, amount) in enumerate(zip(quantities, plan.line_amounts, strict=True)):
                if not quantity:
                    continue
                tax = self._tax_back(
                    context.line_tax[position],
                    context.tax_returned[position],
                    past.lines[position],
                    quantity,
                    amount,
                )
                key = past.keys[position]
                restocked = position in restock and self.catalog._moves(
                    key, past.weighed(position), past.units[position]
                )
                cost_back = self._cost_back(
                    context.line_cost[position], context.restocked[position], quantity, restocked
                )
                self.db.execute(
                    "INSERT INTO refund_line (refund_id, position, quantity, amount, tax, restocked, cost_back)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, position, quantity, amount, tax, restocked, cost_back),
                )
                if restocked:
                    self.catalog._movement(key, "returned", quantity, number)
                if card := context.line_codes.get(position):
                    self.stored_value.refund_debit(
                        request=f"refund:{refund_id}:line:{position}",
                        code=card,
                        amount=amount,
                        clerk=clerk,
                        refund_id=int(refund_id),
                    )
            to_cards = self._to_cards(context, confirmed.choice, quantities, cash_instead_of_card, to_store_credit)
            rows = [(part, 1, part.key, part.amount) for part in confirmed.choice.methods]
            rows += [
                (part, 0, via, part_amount)
                for part, via, part_amount in self._money_allocations(
                    context, confirmed.choice, cash_instead_of_card, to_store_credit
                )
            ]
            if to_store_credit:
                # Rounding may be all that remains of an earlier invoice tender.
                allocated = {(part.key, part.payment, via) for part, held, via, _ in rows if not held}
                for (method, payment, via), value in to_cards.items():
                    if (method, payment, via) not in allocated:
                        rows.append((MethodReturn(method, value, payment=payment), 0, via, value))
            for part, held, by, part_amount in rows:
                as_paid = held or by in (CASH_KEY, INVOICE)
                amount = part_amount if as_paid else to_cards.get((part.key, part.payment, by), 0)
                gc_code = ""
                if not held and by == GIFT_CARD:
                    gc_code = code if to_store_credit else context.payment_codes.get(part.payment, "")
                self.db.execute(
                    "INSERT INTO refund_method"
                    " (refund_id, method, held, amount, vouchers, forfeited, given_by, payment, gift_card_code)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, part.key, held, amount, part.vouchers, part.forfeited, by, part.payment, gc_code),
                )
            for idx, back in enumerate(handover.other):
                if back.method == GIFT_CARD and back.amount > 0:
                    self.stored_value.refund_credit(
                        request=f"refund:{refund_id}:gc:{idx}",
                        code=back.gift_card_code,
                        amount=back.amount,
                        clerk=clerk,
                        refund_id=int(refund_id),
                        note=reason,
                    )
        return handover

    # ----- the lines of an unfinished basket, parked or part paid -----

    def _put_lines(self, table: str, owner: str, owned_by: int | str, lines: Iterable[Line]) -> None:
        for position, line in enumerate(lines):
            p = line.product
            values = (
                p.key, p.name, p.price, p.category, p.weighed, p.unit,
                _marks(p.eligible), p.tax, line.custom, line.quantity, line.typed_weight, line.tax_points,
                line.tax_included, line.tax_exempt, line.tax_exempt_reason, line.tax_exempt_ref, line.tax_exempt_by,
                line.discount_kind, line.discount_value, line.discount_label,
                line.tare_weight, line.tare_source, p.barcode, p.code, p.group_name, p.size_label,
                p.supplier, None if line.custom else p.cost, line.note, line.gift_card_code, line.gift_card_action,
                p.pack_name, p.pack_size, p.pack_price, p.decimals,
            )  # fmt: skip
            self.db.execute(
                f"INSERT INTO {table} ({owner}, position, {LINE_COLUMNS})"
                f" VALUES (?, ?, {', '.join('?' for _ in values)})",
                (owned_by, position, *values),
            )

    def _lines(self, table: str, owner: str, owned_by: int | str) -> list[Line]:
        return [
            Line(
                Product(
                    key, name, price, category, bool(weighed), unit, eligible=_marked(eligible), tax=tax,
                    barcode=barcode, code=code, group_name=group, size_label=size, supplier=supplier, cost=cost,
                    pack_name=pack_name, pack_size=pack_size, pack_price=pack_price, decimals=bool(decimals),
                ),
                quantity,
                bool(typed),
                tax_points,
                bool(tax_included),
                bool(tax_exempt),
                exempt_reason,
                exempt_ref,
                exempt_by,
                custom=bool(custom),
                discount_kind=kind,
                discount_value=value,
                discount_label=by,
                tare_weight=tare,
                tare_source=source,
                note=note,
                gift_card_code=gc_code,
                gift_card_action=gc_action,
            )
            for key, name, price, category, weighed, unit, eligible, tax, custom, quantity, typed, tax_points,
            tax_included, tax_exempt, exempt_reason, exempt_ref, exempt_by, kind, value, by, tare, source, barcode,
            code, group, size, supplier, cost, note, gc_code,
            gc_action, pack_name, pack_size, pack_price, decimals in self.db.execute(
                f"SELECT {LINE_COLUMNS} FROM {table} WHERE {owner} = ? ORDER BY position",
                (owned_by,),
            ).fetchall()
        ]  # fmt: skip

    # ----- checkouts that have taken money -----

    def save_pending(self, checkout: str, clerk: str, sale: Sale, parked_id: int | None = None) -> None:
        """Keep a checkout with taken or pending payments as it is now, so a restart finds it.

        One whose only payment was declined has nothing left to keep, and goes.
        A checkout that is already saved as a sale is never kept beside it.
        """
        with transaction(self.db):
            self._check_gift_codes(sale, parked_id, checkout)
            if self.db.execute("SELECT 1 FROM sale WHERE checkout = ?", (checkout,)).fetchone():
                self._drop_pending(checkout)
                return
            if (
                not sale.payments
                and self.db.execute(
                    "SELECT 1 FROM pending_payment WHERE checkout = ? AND settled", (checkout,)
                ).fetchone()
            ):
                raise ValueError("this checkout has payments; reverse them first")
            self._drop_pending(checkout)
            if not sale.frozen:
                return
            self._check_staff_discounts(sale)
            off = sale.discount
            self.db.execute(
                "INSERT INTO pending_checkout (checkout, at, clerk, parked_id, total, rounding, cash_step,"
                " discount_label, discount_points, discount_amount, note, customer_id, customer_name,"
                " tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, parked_id, sale.total if sale.expected is None else sale.expected,
                 sale.rounding, sale.cash_step, off.label if off else "", off.points if off else 0,
                 off.amount if off else 0, sale.note, sale.customer_id, sale.customer_name,
                 sale.tax_exempt, sale.tax_exempt_reason, sale.tax_exempt_ref, sale.tax_exempt_by),
            )  # fmt: skip
            self._put_lines("pending_line", "checkout", checkout, sale.lines)
            payments = [(payment, True) for payment in sale.payments]
            if sale.pending:
                payments.append((sale.pending, False))
            for position, (payment, settled) in enumerate(payments):
                method = payment.rules
                if method is None:  # every payment taken by Sale carries its rules
                    raise ValueError("a payment has no method rules")
                self.db.execute(
                    "INSERT INTO pending_payment (checkout, position, method, applied, received, denomination,"
                    " restricted, same_form, settled, gives_change, customer, note, due_at, customer_id, gift_card_code)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (checkout, position, method.key, payment.applied, payment.received,
                     method.denomination, method.restricted, method.same_form, settled, method.change,
                     payment.customer, payment.note, payment.due_at, payment.customer_id,
                     payment.gift_card_code),
                )  # fmt: skip
            self._hold_gift_cards(checkout, clerk, sale)

    def _drop_pending(self, checkout: str) -> None:
        self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))

    def pending_checkouts(self) -> list[PendingCheckout]:
        """Checkouts that never finished, oldest first, each with the total it was saved with."""
        found = []
        for (
            checkout,
            clerk,
            parked_id,
            total,
            rounding,
            step,
            label,
            points,
            amount,
            note,
            customer_id,
            customer_name,
            tax_exempt,
            tax_exempt_reason,
            tax_exempt_ref,
            tax_exempt_by,
        ) in self.db.execute(
            "SELECT checkout, clerk, parked_id, total, rounding, cash_step, discount_label, discount_points,"
            " discount_amount, note, customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by"
            " FROM pending_checkout ORDER BY at, rowid"
        ).fetchall():
            sale = Sale(
                cash_step=step,
                lines=self._lines("pending_line", "checkout", checkout),
                rounding=rounding,
                discount=Discount(label, points, amount) if points or amount else None,
                expected=total,
                note=note,
                customer_id=int(customer_id) if customer_id is not None else None,
                customer_name=str(customer_name),
                tax_exempt=bool(tax_exempt),
                tax_exempt_reason=tax_exempt_reason,
                tax_exempt_ref=tax_exempt_ref,
                tax_exempt_by=tax_exempt_by,
            )
            for (
                method,
                applied,
                received,
                settled,
                customer,
                note,
                due_at,
                cid,
                gc_code,
                denomination,
                *flags,
            ) in self.db.execute(
                "SELECT method, applied, received, settled, customer, note, due_at, customer_id, gift_card_code, denomination,"
                " restricted,"
                " same_form, gives_change FROM pending_payment WHERE checkout = ? ORDER BY position",
                (checkout,),
            ).fetchall():
                rules = Method(method, denomination, *map(bool, flags))
                payment = Payment(method, applied, received, rules, customer, note, due_at, cid, gc_code)
                if settled:
                    sale.payments.append(payment)
                else:
                    sale.pending = payment
            found.append(PendingCheckout(checkout, clerk, sale, parked_id))
        return found

    # ----- parked carts -----

    def _parked(self, parked_id: int) -> ParkedCart:
        row = self.db.execute(
            "SELECT at, clerk, note, checkout, resumed, discount_label, discount_points, discount_amount, sale_note,"
            " customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by"
            " FROM parked_cart WHERE id = ?",
            (parked_id,),
        ).fetchone()
        if not row:
            raise ValueError("that parked basket is no longer there")
        (
            at, clerk, note, checkout, resumed, label, points, amount, sale_note, customer_id, customer_name,
            tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by,
        ) = row  # fmt: skip
        lines = tuple(self._lines("parked_line", "parked_id", parked_id))
        discount = Discount(label, points, amount) if points or amount else None
        return ParkedCart(
            parked_id,
            at,
            clerk,
            lines,
            discount,
            note,
            checkout,
            bool(resumed),
            sale_note,
            int(customer_id) if customer_id is not None else None,
            str(customer_name),
            bool(tax_exempt),
            tax_exempt_reason,
            tax_exempt_ref,
            tax_exempt_by,
        )

    def park_cart(self, clerk: str, sale: Sale, checkout: str, parked_id: int | None = None) -> ParkedCart:
        """Set an unpaid basket aside. `parked_id` is the one it was resumed from, if any."""
        if not sale.lines:
            raise ValueError("cannot park an empty basket")
        if not sale.can_park:
            raise ValueError("cannot park a basket once a payment is taken or pending")
        with transaction(self.db):
            self._check_gift_codes(sale, parked_id, checkout)
            off = sale.discount
            values = (
                self.clock(), clerk, off.label if off else "", off.points if off else 0,
                off.amount if off else 0, sale.customer_id, sale.customer_name,
                sale.tax_exempt, sale.tax_exempt_reason, sale.tax_exempt_ref, sale.tax_exempt_by,
            )  # fmt: skip
            if parked_id is None:
                parked_id = int(
                    self.db.execute(
                        "INSERT INTO parked_cart (at, clerk, discount_label, discount_points, discount_amount,"
                        " customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by,"
                        " checkout, sale_note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (*values, checkout, sale.note),
                    ).lastrowid
                )
            else:
                changed = self.db.execute(
                    "UPDATE parked_cart SET at = ?, clerk = ?, discount_label = ?, discount_points = ?,"
                    " discount_amount = ?, customer_id = ?, customer_name = ?, tax_exempt = ?, tax_exempt_reason = ?,"
                    " tax_exempt_ref = ?, tax_exempt_by = ?, sale_note = ?, resumed = 0 WHERE id = ?",
                    (*values, sale.note, parked_id),
                ).rowcount
                if not changed:
                    raise ValueError("that parked basket is no longer there")
                self.db.execute("DELETE FROM parked_line WHERE parked_id = ?", (parked_id,))
            self._put_lines("parked_line", "parked_id", parked_id, sale.lines)
            return self._parked(parked_id)

    def resume_cart(
        self, parked_id: int, current: tuple[str, Sale, str, int | None] | None = None
    ) -> tuple[ParkedCart, ParkedCart | None]:
        """Mark a parked cart as resumed, parking the basket now on screen in the same step.

        `current` is what `park_cart` takes for that basket. Both happen or neither.
        """
        with transaction(self.db):
            held = None
            if current:
                clerk, sale, checkout, current_id = current
                held = self.park_cart(clerk, sale, checkout, current_id)
            cart = self._parked(parked_id)
            self.db.execute("UPDATE parked_cart SET resumed = 1 WHERE id = ?", (parked_id,))
        return cart, held

    def parked_carts(self) -> list[ParkedCart]:
        """Every parked cart, newest first, with any that was resumed and never finished."""
        rows = self.db.execute("SELECT id FROM parked_cart ORDER BY at DESC, id DESC").fetchall()
        return [self._parked(parked_id) for (parked_id,) in rows]

    def discard_parked_cart(self, parked_id: int) -> None:
        """Remove a parked basket without touching sales, payments, or stock."""
        with transaction(self.db):
            self.db.execute("DELETE FROM parked_cart WHERE id = ?", (parked_id,))

    def update_parked_note(self, parked_id: int, note: str) -> None:
        with transaction(self.db):
            self.db.execute("UPDATE parked_cart SET note = ? WHERE id = ?", (note, parked_id))


def _handover_text(handover: Handover) -> str:
    other = [
        [b.method, b.amount, b.payment, b.originally, b.gift_card_code]
        if b.gift_card_code
        else [b.method, b.amount, b.payment, b.originally]
        for b in handover.other
    ]
    return json.dumps([handover.cash, other, handover.vouchers, handover.forfeited])


def _handover_from(text: str) -> Handover:
    cash, other, vouchers, forfeited = json.loads(text)
    return Handover(cash, tuple(Back(*entry) for entry in other), vouchers, forfeited)
