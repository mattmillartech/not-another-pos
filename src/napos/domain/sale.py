"""The sale in progress: lines, payments and what is still due."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import datetime

from .discount import AUTO, PERCENT_POINTS, STAFF, Discount, admin_discount_label, code_in, shares
from .methods import FREE_CHANGE, MAX_CHANGE
from .money import ONE, line_total, money, quantity_step, round_cash, shelf_total
from .payouts import NAME_LENGTH
from .promotions import AppliedPromotion, Promotion, evaluate_promotions
from .refunds import CARDS, CASH, INVOICE, Method, clash
from .scale import TARE_SOURCES
from .stored_value import GIFT_CARD, check_load_amount, check_redemption, mask_code, validate_code
from .tax import TaxSettings, tax_on

CUSTOM_LABEL = "Custom amount"
MAX_CUSTOM = 100_000  # cents: the most one custom amount may be
MAX_NOTE = 240  # characters: the most a line or sale note may be
MAX_PICTURE_BYTES = 64 * 1024  # enough for a 320-pixel catalogue picture
MAX_PACK_NAME = 12  # characters: it goes on a cart button
MAX_PACK_SIZE = 10_000  # pieces
NO_SUPPLIER = "No supplier"  # what a report calls the products that have none
CUSTOM_GROUP = "Custom amounts"  # and the lines that are not products


def pack_problem(name: str, size: int, price: int) -> str:
    """What is wrong with this as a pack, if anything. All three blank or zero means no pack."""
    if not (name or size or price):
        return ""
    if not name:
        return "A pack needs a name."
    if len(name) > MAX_PACK_NAME:
        return f"Use {MAX_PACK_NAME} letters or fewer for the pack name."
    if not 2 <= size <= MAX_PACK_SIZE:
        return f"A pack holds from 2 to {MAX_PACK_SIZE} pieces."
    if price <= 0:
        return "A pack needs a price above zero."
    return ""


def clean_note(note: str) -> str:
    """Normalize whitespace in a line or sale note and enforce the maximum length."""
    clean = " ".join(note.split())
    if len(clean) > MAX_NOTE:
        raise ValueError(f"Use {MAX_NOTE} characters or fewer.")
    return clean


def supplier_problem(name: str) -> str:
    """What is wrong with this as a supplier's name, if anything. Blank is fine: it means none."""
    if len(name) > NAME_LENGTH:
        return f"Use {NAME_LENGTH} letters or fewer."
    for reserved in (NO_SUPPLIER, CUSTOM_GROUP):
        if name.casefold() == reserved.casefold():
            return f"Reports use {reserved} for their own row. Choose another name."
    return ""


@dataclass(frozen=True)
class Product:
    key: str
    name: str
    price: int  # cents per unit
    category: str
    weighed: bool = False
    unit: str = ""
    stock: int | None = None  # thousandths; None means not counted
    eligible: frozenset[str] = frozenset()  # the methods for marked products that may pay for it
    tax: str = ""  # empty for the till's default, "none", or a rate key
    hidden: bool = False  # kept for past sales, but not offered on the sale screen
    tare: int = 0  # default container tare in thousandths of `unit`
    barcode: str = ""  # optional EAN/UPC/GTIN barcode
    code: str = ""  # optional short lookup code
    picture: bytes = b""  # a downscaled JPEG, for the catalogue only
    favourite: bool = False  # pinned to the Favourites tab on the sale screen
    favourite_order: int = 0  # position among pinned favourites; lower comes first
    group_name: str = ""  # optional parent group name for multi-size sell tiles
    size_label: str = ""  # optional size or variant label shown in the size picker and cart
    supplier: str = ""  # optional: where the shop got it
    low_stock_threshold: int | None = None  # thousandths; None disables low-stock alerts
    cost: int | None = None  # optional unit cost in cents; None means unset
    pack_name: str = ""  # a pack of pieces sold at its own price, such as "dozen"; empty for none
    pack_size: int = 0  # pieces in the pack; 0 for none
    pack_price: int = 0  # cents for one pack
    decimals: bool = False  # sold by the piece in amounts with up to two decimal places

    def __post_init__(self) -> None:
        if problem := pack_problem(self.pack_name, self.pack_size, self.pack_price):
            raise ValueError(problem)
        if self.weighed and (self.pack_size or self.decimals):
            raise ValueError("a weighed product has no pack and no decimal quantities")
        if self.pack_size and self.decimals:
            raise ValueError("a product has a pack or decimal quantities, not both")
        if len(self.picture) > MAX_PICTURE_BYTES:
            raise ValueError("the product picture is too large")
        if self.tare < 0:
            raise ValueError("tare weight cannot be negative")
        if self.tare > 0 and not self.weighed:
            raise ValueError("only weighed products can have a default tare weight")
        if self.low_stock_threshold is not None and self.low_stock_threshold < 0:
            raise ValueError("low stock threshold cannot be negative")
        if self.cost is not None and self.cost < 0:
            raise ValueError("unit cost cannot be negative")

    @property
    def is_low_stock(self) -> bool:
        """Whether this counted product is at or below its configured low-stock threshold."""
        return (
            self.stock is not None and self.low_stock_threshold is not None and self.stock <= self.low_stock_threshold
        )

    @property
    def display_name(self) -> str:
        """Product name with its size label when set and not already part of the name, as words of its own."""
        size = re.escape(self.size_label.casefold())
        if self.size_label and not re.search(rf"(?<![^\s(\[]){size}(?![^\s)\],])", self.name.casefold()):
            return f"{self.name} ({self.size_label})"
        return self.name

    def counted_like(self, weighed: bool, unit: str) -> bool:
        """Whether a quantity sold that way, by piece or by a unit of weight, can go against this product's count."""
        return self.weighed == weighed and (not weighed or self.unit == unit)


def part_of_a_piece(quantity: int, weighed: bool, decimals: bool = False) -> bool:
    """Whether this quantity, in thousandths, is finer than the product is sold in."""
    return quantity % quantity_step(weighed, decimals) != 0


def _count_problem(decimals: bool) -> str:
    if decimals:
        return "that item is counted to two decimal places at most"
    return "an item sold by the piece is counted in whole numbers"


@dataclass(frozen=True)
class StockMovement:
    """One recorded stock change with the product's running balance immediately after it."""

    id: int
    product_key: str
    at: str
    kind: str  # "received", "sold", "returned", "corrected", or "thrown out"
    quantity: int  # signed delta in thousandths
    balance: int  # running balance after this movement, in thousandths
    sale_id: int | None = None
    note: str = ""


def scanned(products: Iterable[Product], text: str) -> Product | None:
    """The product with this barcode or short code, hidden ones included.

    Scanners send a UPC-A code with or without a leading zero, so a retail barcode
    also matches one that differs only in those, if just one product does.
    """
    found = list(products)
    for product in found:
        if text and text == product.barcode:
            return product

    def padded(code: str) -> str:
        return code.zfill(14) if code.isascii() and code.isdigit() and 12 <= len(code) <= 14 else ""

    if wanted := padded(text):
        same = [product for product in found if padded(product.barcode) == wanted]
        if same:
            return same[0] if len(same) == 1 else None
    return next((product for product in found if text and text == product.code), None)


def _as_sold(product: Product) -> Product:
    """The product without what a sale line does not depend on."""
    return replace(
        product,
        stock=None,
        low_stock_threshold=None,
        hidden=False,
        barcode="",
        code="",
        picture=b"",
        favourite=False,
        favourite_order=0,
        group_name="",
    )


LINE_DISCOUNT_KINDS = ("", "amount", "percent", "override")


@dataclass
class Line:
    product: Product
    quantity: int  # billed quantity; for weighed lines this is the net weight
    typed_weight: bool = False
    tax_points: int = 0  # the rate when the line was added
    tax_included: bool = False
    tax_exempt: bool = False
    tax_exempt_reason: str = ""
    tax_exempt_ref: str = ""
    tax_exempt_by: str = ""
    off: int = 0  # its share of a discount on the sale
    custom: bool = False  # a one-off amount, not a catalogue product
    discount_kind: str = ""  # "", "amount", "percent", or "override"
    discount_value: int = 0  # cents off, hundredths of a percent, or override unit price in cents
    discount_cents: int = 0  # computed line adjustment in cents (may be negative if override > shelf)
    discount_label: str = ""  # the code, staff member or admin that allowed the line discount

    tare_weight: int = 0  # thousandths, already taken off `quantity`
    tare_source: str = ""  # "", "preset", "scale", or "manual"
    note: str = ""  # optional free-text note for this line
    gift_card_code: str = ""  # tracked gift card code for issue/reload lines
    gift_card_action: str = ""  # "", "issue", or "reload"

    @property
    def is_gift_card(self) -> bool:
        return bool(self.gift_card_code)

    def __post_init__(self) -> None:
        if self.tare_weight < 0:
            raise ValueError("tare weight cannot be negative")
        if self.tare_source not in TARE_SOURCES:
            raise ValueError(f"unknown tare source: {self.tare_source!r}")
        if not self.product.weighed and (self.tare_weight or self.tare_source):
            raise ValueError("non-weighed lines cannot have a tare weight")
        if self.gift_card_code:
            if self.gift_card_action not in ("issue", "reload"):
                raise ValueError(f"unknown gift card action: {self.gift_card_action!r}")
            if self.tax_points or self.tax_included:
                raise ValueError("gift cards are not taxed at purchase")
            if self.product.weighed or self.quantity != ONE:
                raise ValueError("gift card lines must be a single non-weighed item")
            if self.discount_kind:
                raise ValueError("gift card lines cannot be discounted")
        elif self.gift_card_action:
            raise ValueError("gift card action requires a card code")
        self.recompute_discount()

    @property
    def gross_weight(self) -> int:
        """Goods and container together; 0 for a line not sold by weight."""
        return self.quantity + self.tare_weight if self.product.weighed else 0

    def recompute_discount(self) -> None:
        """Validate line discount settings and recompute `discount_cents` in integer cents."""
        if self.discount_kind not in LINE_DISCOUNT_KINDS:
            raise ValueError(f"unknown line discount kind: {self.discount_kind!r}")
        if self.discount_kind == "":
            if self.discount_value != 0:
                raise ValueError("discount value must be zero when no line discount is set")
            self.discount_cents = 0
        elif self.discount_kind == "amount":
            if self.discount_value <= 0:
                raise ValueError("line discount amount must be above zero")
            self.discount_cents = min(self.discount_value, self.shelf_total)
        elif self.discount_kind == "percent":
            if not 0 < self.discount_value <= 10000:
                raise ValueError("line discount percentage must be above zero and at most 100")
            # Staff may give at most the exact allowance, even on a fractional cent.
            rounding = 0 if self.discount_label.startswith(STAFF) else PERCENT_POINTS // 2
            self.discount_cents = (self.shelf_total * self.discount_value + rounding) // PERCENT_POINTS
        elif self.discount_kind == "override":
            if self.discount_value < 0:
                raise ValueError("override price cannot be negative")
            if self.custom and self.discount_value > MAX_CUSTOM:
                raise ValueError("that is more than one custom amount may be")
            self.discount_cents = self.shelf_total - line_total(self.discount_value, self.quantity)

    @property
    def shelf_total(self) -> int:
        p = self.product
        return shelf_total(p.price, self.quantity, p.pack_size, p.pack_price)

    @property
    def subtotal(self) -> int:
        """Shelf price times quantity, less any line discount or price override."""
        return self.shelf_total - self.discount_cents

    @property
    def total(self) -> int:
        """Line subtotal, less its share of any whole-sale discount."""
        return self.subtotal - self.off

    @property
    def tax(self) -> int:
        if self.tax_exempt:
            return 0
        return tax_on(self.total, self.tax_points, self.tax_included)

    @property
    def gross(self) -> int:
        """What the customer pays for this line."""
        if self.tax_exempt:
            return self.total - tax_on(self.total, self.tax_points, True) if self.tax_included else self.total
        return self.total if self.tax_included else self.total + self.tax


@dataclass(frozen=True)
class Payment:
    method: str
    applied: int  # cents of the sale this payment covers
    received: int = 0  # cash handed over, or face value of vouchers
    rules: Method | None = None  # the method's rules when the payment was taken
    customer: str = ""  # who an invoice is for
    note: str = ""  # and what the clerk wrote on it
    due_at: str = ""  # ISO date YYYY-MM-DD when the invoice is due
    customer_id: int | None = None  # canonical customer directory ID for an invoice
    gift_card_code: str = ""  # tracked stored-value card code when method == GIFT_CARD

    @property
    def gives_change(self) -> bool:
        return self.method == CASH or (self.rules is not None and self.rules.change)

    @property
    def change(self) -> int:
        return self.received - self.applied if self.gives_change else 0

    @property
    def cash(self) -> int:
        """What it put into the drawer. Below zero when another method gave change in cash."""
        return self.applied if self.method == CASH else -self.change

    @property
    def unused(self) -> int:
        """Voucher value given up, because the vouchers give no change."""
        return 0 if self.gives_change else max(self.received - self.applied, 0)


@dataclass(frozen=True, slots=True)
class _PricingSnapshot:
    """Cached line pricing and totals for a Sale, invalidated on any pricing-affecting mutation."""

    lines: tuple[Line, ...]
    total: int
    tax_total: int
    tax_added: int
    tax_included: int
    discount_total: int
    inputs: tuple[object, ...]
    shares_fn: Callable[[int, Sequence[int]], list[int]]
    applied_promo: AppliedPromotion | None = None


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
    expected: int | None = None  # the total saved with a restored checkout, while its payments stand
    note: str = ""  # optional free-text note for the whole sale
    customer_id: int | None = None  # optional canonical customer attached to this sale
    customer_name: str = ""  # snapshot of attached customer's name
    tax_exempt: bool = False
    tax_exempt_reason: str = ""
    tax_exempt_ref: str = ""
    tax_exempt_by: str = ""
    promotions: tuple[Promotion, ...] = ()
    promo_clock: Callable[[], datetime] | None = field(default=None, repr=False, compare=False)
    _frozen_promo: AppliedPromotion | None = field(default=None, init=False, repr=False, compare=False)
    _pinned_promo_now: datetime | None = field(default=None, init=False, repr=False, compare=False)
    _snapshot: _PricingSnapshot | None = field(default=None, init=False, repr=False, compare=False)

    def __setattr__(self, name: str, value: object) -> None:
        # A basket owns its list, even after assigning another basket's lines.
        if name == "lines" and isinstance(value, list):
            value = value.copy()
        super().__setattr__(name, value)

    def _promo_now(self) -> datetime:
        return self.promo_clock() if self.promo_clock is not None else datetime.now()

    def _pricing_now(self) -> datetime | None:
        if self.discount is None and not self.frozen and self.promotions:
            return self._pinned_promo_now if self._pinned_promo_now is not None else self._promo_now()
        return None

    @contextmanager
    def pin_pricing_instant(self) -> Iterator[datetime | None]:
        """Capture one coherent promotion-clock instant across a pricing snapshot, first tender, or save."""
        if self.discount is not None or self.frozen or not self.promotions:
            yield None
            return
        if self._pinned_promo_now is not None:
            yield self._pinned_promo_now
            return
        when = self._promo_now()
        self._pinned_promo_now = when
        try:
            yield when
        finally:
            self._pinned_promo_now = None

    def _pricing_inputs(self, when: datetime | None = None) -> tuple[object, ...]:
        # Line fields are scalars or frozen values. Capture values, never references to mutable Lines.
        if self.discount is not None:
            promo_key: object = None
        elif self.frozen:
            promo_key = ("frozen", self._frozen_promo) if (self._frozen_promo is not None or self.promotions) else None
        elif self.promotions:
            captured = self._pricing_now() if when is None else when
            assert captured is not None
            promo_key = (
                "live",
                self.promotions,
                captured.year,
                captured.month,
                captured.day,
                captured.hour,
                captured.minute,
            )
        elif self._frozen_promo is not None:
            promo_key = ("snapshot", self._frozen_promo)
        else:
            promo_key = None
        return (
            self.discount,
            promo_key,
            self.tax_exempt,
            self.tax_exempt_reason,
            self.tax_exempt_ref,
            self.tax_exempt_by,
            tuple((id(line), *vars(line).values()) for line in self.lines),
        )

    def _cached_pricing(self, when: datetime | None) -> _PricingSnapshot | None:
        cached = self._snapshot
        if cached is not None and cached.shares_fn is shares and cached.inputs == self._pricing_inputs(when):
            return cached
        return None

    @property
    def _pricing_cache(self) -> _PricingSnapshot | None:
        return self._cached_pricing(self._pricing_now())

    def _invalidate_pricing(self) -> None:
        self._snapshot = None

    @property
    def shelf_total(self) -> int:
        return sum(line.shelf_total for line in self.lines)

    @property
    def subtotal(self) -> int:
        """Sum of line subtotals after per-line discounts and overrides, before whole-sale discount."""
        return sum(line.subtotal for line in self.lines)

    @property
    def discount_total(self) -> int:
        return self._pricing().discount_total

    @property
    def applied_promotion(self) -> AppliedPromotion | None:
        return self._pricing().applied_promo

    @property
    def auto_promo_label(self) -> str:
        applied = self.applied_promotion
        return applied.label if applied is not None else ""

    @property
    def frozen_promotion(self) -> AppliedPromotion | None:
        return self._frozen_promo

    def _freeze_promotion(self) -> None:
        """Freeze the currently applied automatic promotion when the first payment starts."""
        if not self.frozen:
            self._frozen_promo = self._pricing().applied_promo if self.discount is None else None

    def restore_frozen_promotion(self, promo: AppliedPromotion | None) -> None:
        """Restore a frozen automatic promotion from a persisted unfinished checkout."""
        self._frozen_promo = promo
        self._invalidate_pricing()

    def _staff_sale_shares(self) -> list[int]:
        """A staff percentage rounds down on each line, so a spare cent cannot exceed its allowance."""
        assert self.discount is not None
        return [
            0 if line.is_gift_card else line.subtotal * self.discount.points // PERCENT_POINTS for line in self.lines
        ]

    def _compute_pricing(self) -> _PricingSnapshot:
        when = self._pricing_now()
        applied_promo: AppliedPromotion | None = None
        if self.discount is None:
            if self.frozen:
                applied_promo = self._frozen_promo
            elif self.promotions:
                assert when is not None
                applied_promo = evaluate_promotions(self.lines, self.promotions, when)
            elif self._frozen_promo is not None:
                applied_promo = self._frozen_promo
            if applied_promo is not None and len(applied_promo.line_offs) == len(self.lines):
                offs: list[int] | None = list(applied_promo.line_offs)
                discount_total = applied_promo.discount_cents
            else:
                applied_promo = None
                discount_total = 0
                offs = None
        elif self.discount.label.startswith(STAFF):
            offs = self._staff_sale_shares()
            discount_total = sum(offs)
        else:
            totals = [0 if line.is_gift_card else line.subtotal for line in self.lines]
            discount_total = self.discount.off(sum(totals))
            offs = shares(discount_total, totals) if discount_total else None

        # Revalidate each line once on a cache miss, including its derived discount.
        if offs is None:
            offs = [0] * len(self.lines)
        priced_lines = tuple(
            replace(
                line,
                off=off,
                tax_exempt=line.tax_exempt or self.tax_exempt,
                tax_exempt_reason=line.tax_exempt_reason or (self.tax_exempt_reason if self.tax_exempt else ""),
                tax_exempt_ref=line.tax_exempt_ref or (self.tax_exempt_ref if self.tax_exempt else ""),
                tax_exempt_by=line.tax_exempt_by or (self.tax_exempt_by if self.tax_exempt else ""),
            )
            for line, off in zip(self.lines, offs, strict=True)
        )

        total = 0
        tax_total = 0
        tax_added = 0
        tax_included = 0
        for line in priced_lines:
            line_tax = line.tax
            total += line.gross
            tax_total += line_tax
            if line.tax_included:
                tax_included += line_tax
            else:
                tax_added += line_tax

        return _PricingSnapshot(
            lines=priced_lines,
            total=total,
            tax_total=tax_total,
            tax_added=tax_added,
            tax_included=tax_included,
            discount_total=discount_total,
            inputs=self._pricing_inputs(when),
            shares_fn=shares,
            applied_promo=applied_promo,
        )

    def _pricing(self) -> _PricingSnapshot:
        with self.pin_pricing_instant() as when:
            cached = self._cached_pricing(when)
            if cached is not None:
                return cached
            snapshot = self._compute_pricing()
            self._snapshot = snapshot
            return snapshot

    def priced(self) -> list[Line]:
        """The lines as they will be charged, each with its share of the whole-sale discount."""
        return [copy(line) for line in self._pricing().lines]

    @property
    def total(self) -> int:
        return self._pricing().total

    @property
    def tax_total(self) -> int:
        return self._pricing().tax_total

    @property
    def tax_added(self) -> int:
        return self._pricing().tax_added

    @property
    def tax_included(self) -> int:
        return self._pricing().tax_included

    def set_discount(self, discount: Discount | None) -> None:
        self._editable()
        self.discount = discount

    def set_note(self, note: str) -> None:
        """Set or clear the free-text note on the whole sale."""
        self._editable()
        self.note = clean_note(note)

    def set_line_note(self, index: int, note: str) -> None:
        """Set or clear the free-text note on `self.lines[index]`."""
        self._editable()
        clean = clean_note(note)
        self.lines[index] = replace(self.lines[index], note=clean)

    def set_customer(self, customer_id: int | None, customer_name: str = "") -> None:
        """Attach, change, or clear a customer on an editable basket."""
        self._editable()
        if customer_id is None:
            self.customer_id = None
            self.customer_name = ""
        else:
            self.customer_id = customer_id
            self.customer_name = " ".join(customer_name.split())

    def set_tax_exempt(self, exempt: bool, reason: str = "", ref: str = "", by: str = "") -> None:
        """Mark or unmark the whole sale as tax-exempt, recording the reason, certificate/ID, and actor."""
        self._editable()
        if exempt:
            self.tax_exempt = True
            self.tax_exempt_reason = " ".join(reason.split())
            self.tax_exempt_ref = " ".join(ref.split())
            self.tax_exempt_by = " ".join(by.split())
        else:
            self.tax_exempt = False
            self.tax_exempt_reason = ""
            self.tax_exempt_ref = ""
            self.tax_exempt_by = ""

    def set_line_tax_exempt(self, index: int, exempt: bool, reason: str = "", ref: str = "", by: str = "") -> None:
        """Mark or unmark a single line as tax-exempt, recording reason, certificate/ID, and actor."""
        self._editable()
        if exempt:
            self.lines[index] = replace(
                self.lines[index],
                tax_exempt=True,
                tax_exempt_reason=" ".join(reason.split()),
                tax_exempt_ref=" ".join(ref.split()),
                tax_exempt_by=" ".join(by.split()),
            )
        else:
            self.lines[index] = replace(
                self.lines[index],
                tax_exempt=False,
                tax_exempt_reason="",
                tax_exempt_ref="",
                tax_exempt_by="",
            )

    def set_line_discount(self, index: int, kind: str = "", value: int = 0, label: str = "") -> None:
        """Apply or clear a per-line discount or one-off price override on `self.lines[index]`."""
        self._editable()
        line = self.lines[index]
        if line.is_gift_card and kind:
            raise ValueError("gift card lines cannot be discounted")
        # Validate on a copy first so a bad input leaves the line untouched.
        updated = replace(line, discount_kind=kind, discount_value=value, discount_label=label)
        self.lines[index] = updated

    def staff_discount_labels(self) -> tuple[str, ...]:
        """The staff discount labels on this sale, each naming the clerk who gave it."""
        labels = [line.discount_label for line in self.lines if line.discount_label.startswith(STAFF)]
        if self.discount and self.discount.label.startswith(STAFF):
            labels.append(self.discount.label)
        return tuple(labels)

    def relabel_staff_discount(self, old_name: str, new_name: str) -> None:
        """Move this unsaved sale's staff discount attribution to a clerk's new name."""
        for line in self.lines:
            if line.discount_label == STAFF + old_name:
                line.discount_label = STAFF + new_name
        if self.discount and self.discount.label == STAFF + old_name:
            self.discount = replace(self.discount, label=STAFF + new_name)

    def staff_discounts_fit(self, limit: int) -> bool:
        """Check the entered percentages and the actual combined cents on every line."""
        whole = self.discount
        staff_whole = whole is not None and whole.label.startswith(STAFF)
        staff_lines = [line for line in self.lines if line.discount_label.startswith(STAFF)]
        if staff_whole and whole and not 0 < whole.points <= limit:
            return False
        if any(line.discount_kind != "percent" or not 0 < line.discount_value <= limit for line in staff_lines):
            return False
        if not (staff_whole or staff_lines):
            return True
        for line in self.priced():
            staff_off = line.discount_cents if line.discount_label.startswith(STAFF) else 0
            if staff_whole:
                staff_off += line.off
            if staff_off * PERCENT_POINTS > line.shelf_total * limit:
                return False
        return True

    def clear_excess_staff_discounts(self, limit: int) -> bool:
        """Remove staff adjustments if an unpaid basket no longer fits its allowance."""
        if self.frozen or self.staff_discounts_fit(limit):
            return False
        if self.discount and self.discount.label.startswith(STAFF):
            self.set_discount(None)
        for index, line in enumerate(self.lines):
            if line.discount_label.startswith(STAFF):
                self.set_line_discount(index)
        return True

    def amount_used(self, label: str, line: int | None = None) -> bool:
        """Whether a fixed amount allowed by `label` is already off this sale.

        The place about to be changed does not count: `line`, or the whole sale when None.
        """
        whole = self.discount
        if line is not None and whole and whole.amount and whole.label == label:
            return True
        return any(
            other.discount_kind == "amount" and other.discount_label == label
            for index, other in enumerate(self.lines)
            if index != line
        )

    @property
    def admin_allowed(self) -> bool:
        """Whether an admin, not a code, allowed any of its discounts."""
        labels = [line.discount_label for line in self.lines if line.discount_kind]
        if self.discount:
            labels.append(self.discount.label)
        return any(admin_discount_label(label) for label in labels)

    def allow_again(self, admin: str) -> None:
        """Put this admin's name to the line discounts and tax exemptions that an admin allowed."""
        if self.tax_exempt:
            self.tax_exempt_by = admin
        for index, line in enumerate(self.lines):
            changed_discount = line.discount_kind and admin_discount_label(line.discount_label)
            if changed_discount or line.tax_exempt:
                self.lines[index] = replace(
                    line,
                    discount_label=admin if changed_discount else line.discount_label,
                    tax_exempt_by=admin if line.tax_exempt else line.tax_exempt_by,
                )

    @property
    def paid(self) -> int:
        return sum(payment.applied for payment in self.payments)

    @property
    def due(self) -> int:
        return self.total + self.rounding - self.paid

    @property
    def complete(self) -> bool:
        with self.pin_pricing_instant():
            paid_up = bool(self.payments) or self.total == 0  # a sale discounted to nothing needs no payment
            return bool(self.lines) and paid_up and self.due == 0 and self.pending is None and not self.mismatch

    @property
    def mismatch(self) -> bool:
        """A restored checkout no longer adds up to what it did when money was taken for it.

        Either its total has moved, or its vouchers now cover more than the marked goods. The second can
        happen with the same total, when a discount is shared over the lines differently than it was then.
        """
        return self.expected is not None and (self.expected != self.total or bool(self.overpaid_by))

    def _eligible(self, method: str) -> int:
        """What the goods marked for this method come to."""
        return sum(line.gross for line in self.priced() if method in line.product.eligible)

    def _paid_by(self, method: str) -> int:
        return sum(p.applied for p in self.payments if p.method == method)

    @property
    def overpaid_by(self) -> str:
        """The method for marked products that has paid for something else, if there is one."""
        found = (p.method for p in self.payments if p.rules and p.rules.restricted)
        return next((method for method in found if self._paid_by(method) > self._eligible(method)), "")

    @property
    def frozen(self) -> bool:
        """No changes to the basket once money has been taken or may have been."""
        return bool(self.payments) or self.pending is not None

    @property
    def reversible(self) -> bool:
        """Payments may be reversed only on a sale that is part paid, with no card payment pending."""
        return bool(self.payments) and self.pending is None and not self.complete

    @property
    def can_park(self) -> bool:
        """Any non-empty, unpaid basket may be parked."""
        return bool(self.lines) and not self.frozen

    @property
    def cash_due(self) -> int:
        return round_cash(self.due, self.cash_step)

    @property
    def cash_taken(self) -> int:
        """What this sale has put into the drawer so far, less the change it gave."""
        return sum(payment.cash for payment in self.payments)

    @property
    def invoice(self) -> Payment | None:
        return next((payment for payment in self.payments if payment.method == INVOICE), None)

    def due_for(self, method: str) -> int:
        """The most that this method may still cover. One for marked products pays for nothing else."""
        due = self.due
        if self.rules_for(method).restricted:
            due = min(self._eligible(method) - self._paid_by(method), due)
        return max(due, 0)

    def vouchers_for(self, method: str) -> int:
        """How many vouchers cover all that this method may still pay for. Another would pay for nothing."""
        face = self.rules_for(method).denomination
        return -(-self.due_for(method) // face) if face else 0

    def refuses(self, method: str) -> str:
        """Why this method cannot pay for this sale beside what has paid already, or nothing when it can."""
        rules = self.rules_for(method)
        if rules.restricted and rules.change:
            return "Change would be cash for something other than marked products."
        paid = [payment.rules for payment in self.payments if payment.rules]
        if clash([*paid, rules]):
            return "Only one voucher programme can pay for a sale, and one method for marked products."
        return ""

    def _editable(self) -> None:
        if self.frozen:
            raise ValueError("the basket is frozen once a payment is taken or pending")

    def rules_for(self, method: str) -> Method:
        """The method's rules, checked before any money is taken.

        One that has paid for part of the sale keeps the rules it had then: a sale has one set for each method.
        """
        for payment in self.payments:
            if payment.method == method and payment.rules:
                return payment.rules
        if method in self.methods:
            return self.methods[method]
        if method in (CASH, INVOICE, GIFT_CARD, *CARDS):
            return Method(method)
        raise ValueError(f"payment method {method!r} is not set up")

    def _exact(self, method: str, amount: int) -> Payment:
        """A payment of an exact amount, checked against the method's limits."""
        if not 0 < amount <= self.due:
            raise ValueError("amount must be above zero and no more than the amount due")
        rules = self.rules_for(method)
        if rules.denomination:
            raise ValueError("vouchers are taken whole, not as an amount")
        if amount > self.due_for(method):
            raise ValueError("that method pays only for marked products")
        if problem := self.refuses(method):
            raise ValueError(problem)
        return Payment(method, amount, amount, rules)

    def _no_pending(self) -> None:
        if self.pending is not None:
            raise ValueError("settle the pending card payment first")

    def _can_take(self) -> None:
        self._no_pending()
        if self.mismatch:
            raise ValueError("this sale no longer adds up to its saved total")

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
        if part_of_a_piece(quantity, product.weighed, product.decimals):
            raise ValueError(_count_problem(product.decimals))
        if tare_weight < 0:
            raise ValueError("tare weight cannot be negative")
        if tare_weight > 0 and not product.weighed:
            raise ValueError("only weighed products can have a tare weight")
        if tare_weight > 0 and not tare_source:
            raise ValueError("a non-zero tare weight needs a tare source")
        source = tare_source if tare_weight > 0 else ""
        rate = self.tax.rate_for(product.tax)
        new = Line(
            replace(product, picture=b"") if product.picture else product,
            quantity,
            typed_weight,
            rate.points if rate else 0,
            bool(rate) and self.tax.included,
            tare_weight=tare_weight,
            tare_source=source,
        )
        if not product.weighed:
            for line in self.lines:
                if line.custom or line.is_gift_card:
                    continue
                # A change to the product, its tax, or a line discount applies to separate lines only.
                same = _as_sold(line.product) == _as_sold(product)
                if (
                    same
                    and (line.tax_points, line.tax_included, line.tax_exempt)
                    == (new.tax_points, new.tax_included, new.tax_exempt)
                    and (line.discount_kind, line.discount_value, line.discount_cents)
                    == (new.discount_kind, new.discount_value, new.discount_cents)
                    and line.note == new.note
                ):
                    line.quantity += quantity
                    self._invalidate_pricing()
                    return
        self.lines.append(new)

    def add_custom(self, amount: int, label: str = "", tax: str = "") -> Line:
        """Add a one-off custom amount line with no catalogue product, stock or voucher eligibility."""
        self._editable()
        if amount <= 0:
            raise ValueError("amount must be above zero")
        if amount > MAX_CUSTOM:
            raise ValueError("that is more than one custom amount may be")
        clean = " ".join(label.split()) or CUSTOM_LABEL
        rate = self.tax.rate_for(tax)
        product = Product(
            key="",
            name=clean,
            price=amount,
            category="",
            weighed=False,
            unit="each",
            stock=None,
            tax=tax,
        )
        line = Line(
            product,
            ONE,
            typed_weight=False,
            tax_points=rate.points if rate else 0,
            tax_included=bool(rate) and self.tax.included,
            custom=True,
        )
        self.lines.append(line)
        return line

    def add_gift_card(self, amount: int, code: str, *, reload: bool = False) -> Line:
        """Add a non-taxable gift card issue or reload line to the basket."""
        self._editable()
        check_load_amount(amount)
        normalized = validate_code(code)
        if any(line.gift_card_code == normalized for line in self.lines):
            raise ValueError(f"Gift card {normalized} is already in this basket.")
        action = "reload" if reload else "issue"
        name = f"Gift card reload {mask_code(normalized)}" if reload else f"Gift card {mask_code(normalized)}"
        product = Product(
            key="",
            name=name,
            price=amount,
            category="",
            weighed=False,
            unit="each",
            stock=None,
            tax="none",
        )
        line = Line(
            product,
            ONE,
            typed_weight=False,
            tax_points=0,
            tax_included=False,
            custom=False,
            gift_card_code=normalized,
            gift_card_action=action,
        )
        self.lines.append(line)
        return line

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
        if line.is_gift_card:
            raise ValueError("gift card quantity cannot be changed")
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
            if typed_weight is not None:
                line.typed_weight = typed_weight
        else:
            if part_of_a_piece(quantity, False, line.product.decimals):
                raise ValueError(_count_problem(line.product.decimals))
            line.quantity = quantity
        line.recompute_discount()
        self._invalidate_pricing()

    def remove(self, index: int) -> None:
        self._editable()
        del self.lines[index]

    def in_basket(self, key: str, like: Product | None = None) -> int:
        """How much of a product is in the basket; with `like`, only what is sold the way that product is."""
        if not key:
            return 0
        return sum(
            line.quantity
            for line in self.lines
            if not line.custom
            and line.product.key == key
            and (like is None or like.counted_like(line.product.weighed, line.product.unit))
        )

    def pay_cash(self, received: int) -> Payment:
        """Take cash. Less than the amount due pays part of the sale.

        The amount must be one that can be paid in coins. A balance too small for
        any coin rounds to nothing, and is settled by taking 0.
        """
        with self.pin_pricing_instant():
            self._can_take()
            owed = self.cash_due
            if self.due <= 0 or received % self.cash_step or received < 0 or (received == 0 and owed > 0):
                raise ValueError("not an amount of cash that can be taken")
            rules = self.rules_for(CASH)
            self._freeze_promotion()
            if received >= owed:
                self.rounding += owed - self.due
                payment = Payment(CASH, owed, received, rules)
            else:
                payment = Payment(CASH, received, received, rules)
            self.payments.append(payment)
            return payment

    def pay_exact(self, method: str, amount: int) -> Payment:
        """A payment of just this amount, such as on a card. An invoice also needs a customer."""
        if method == INVOICE:
            raise ValueError("an invoice needs a customer")
        with self.pin_pricing_instant():
            self._can_take()
            payment = self._exact(method, amount)
            self._freeze_promotion()
            self.payments.append(payment)
            return payment

    def start_card(self, method: str, amount: int) -> None:
        """Note a card payment before the amount goes into the terminal."""
        with self.pin_pricing_instant():
            self._can_take()
            payment = self._exact(method, amount)
            self._freeze_promotion()
            self.pending = payment

    def settle_card(self, approved: bool) -> None:
        if self.pending is None:
            raise ValueError("no card payment is pending")
        if approved:
            self.payments.append(self.pending)
        self.pending = None
        if not self.frozen:
            self.expected = None  # the basket can change again
            self._frozen_promo = None

    def pay_invoice(
        self, amount: int, customer: str, note: str = "", due_at: str = "", customer_id: int | None = None
    ) -> Payment:
        """Put `amount` on an invoice, for the customer to pay later. A sale has at most one."""
        with self.pin_pricing_instant():
            self._can_take()
            if not customer.strip():
                raise ValueError("an invoice needs a customer")
            if any(line.is_gift_card for line in self.lines):
                raise ValueError("a gift card cannot go on an invoice. Take payment for it now")
            if self.invoice:
                raise ValueError("this sale has an invoice already")
            clean_customer = " ".join(customer.split())
            payment = replace(
                self._exact(INVOICE, amount),
                customer=clean_customer,
                note=" ".join(note.split()),
                due_at=due_at.strip(),
                customer_id=customer_id,
            )
            self._freeze_promotion()
            self.payments.append(payment)
            if customer_id is not None or not self.customer_name:
                self.customer_id = customer_id
                self.customer_name = clean_customer
            return payment

    def pay_gift_card(self, code: str, amount: int, balance: int) -> Payment:
        """Redeem `amount` from a tracked gift card or store credit balance without forfeiting excess value."""
        with self.pin_pricing_instant():
            self._can_take()
            normalized = validate_code(code)
            applied = check_redemption(balance, amount, self.due)
            payment = Payment(GIFT_CARD, applied, applied, self.rules_for(GIFT_CARD), gift_card_code=normalized)
            self._freeze_promotion()
            self.payments.append(payment)
            return payment

    def offer(self, method: str, received: int) -> Payment:
        """What taking `received` in a method the owner set up would come to. Nothing is taken yet.

        Vouchers are taken whole, and no more of them than it takes to cover it. Beyond what the method may still cover, one that gives change gives the
        rest back in cash, rounded to a coin; vouchers that do not are worth no more; and any other
        amount is refused.
        """
        rules = self.rules_for(method)
        if rules.denomination and received % rules.denomination:
            raise ValueError("vouchers are taken whole")
        if problem := self.refuses(method):
            raise ValueError(problem)
        most = self.due_for(method)
        if received <= 0 or most <= 0:
            raise ValueError("that cannot cover anything on this sale")
        if rules.denomination and received // rules.denomination > self.vouchers_for(method):
            raise ValueError("that is more vouchers than it takes")
        if rules.change and received > most:
            coins = received // self.cash_step * self.cash_step  # never more change than was handed over
            change = min(round_cash(received - most, self.cash_step), coins)
            if change > MAX_CHANGE:
                raise ValueError(f"that would give more than {money(MAX_CHANGE)} in change")
            return Payment(method, received - change, received, rules)
        if received > most and not rules.denomination:
            raise ValueError("that method gives no change, so take no more than it may pay")
        return Payment(method, min(received, most), received, rules)

    def pay_other(self, method: str, received: int, admin: bool = False) -> Payment:
        """Take vouchers, or an amount, in a method the owner set up.

        `admin`: an admin has allowed it, which change above `FREE_CHANGE` needs. That is cash out of the
        drawer for something that is not cash, unlike the change for a note.
        """
        with self.pin_pricing_instant():
            self._can_take()
            payment = self.offer(method, received)
            if payment.change > FREE_CHANGE and not admin:
                raise ValueError(f"change above {money(FREE_CHANGE)} needs the admin passcode")
            most = self.due_for(method)
            if payment.rules and payment.rules.change and received > most:
                self.rounding += payment.applied - most  # only change given in cash is ever rounded
            self._freeze_promotion()
            self.payments.append(payment)
            return payment

    def reverse_payments(self) -> list[Payment]:
        """Take the payments off so the basket can be edited again.

        The till calls this once the reversal is recorded; see `Till.reverse_payments`.
        """
        self._no_pending()
        if not self.reversible:
            raise ValueError("no payments to reverse, or the sale is already paid in full")
        reversed_payments = list(self.payments)
        self.payments.clear()
        self.rounding = 0
        self.expected = None
        self._frozen_promo = None
        return reversed_payments


def item_count(lines: Iterable[Line]) -> int:
    """Units in a basket. A weighed line, one sold in decimal amounts, or part of a piece, counts as one."""
    return sum(
        1 if line.product.weighed or line.product.decimals or line.quantity % ONE else line.quantity // ONE
        for line in lines
    )


@dataclass(frozen=True)
class ParkedCart:
    """An unpaid basket set aside so the next customer can be served."""

    id: int
    at: str
    clerk: str
    lines: tuple[Line, ...]
    discount: Discount | None = None
    note: str = ""
    checkout: str = ""  # kept, so payments reversed before it was parked still belong to its sale
    resumed: bool = False  # it was on the sale screen, and its sale was never finished
    sale_note: str = ""  # printed note on the sale itself, separate from the private hold label `note`
    customer_id: int | None = None
    customer_name: str = ""
    tax_exempt: bool = False
    tax_exempt_reason: str = ""
    tax_exempt_ref: str = ""
    tax_exempt_by: str = ""
    auto_promo_label: str = ""
    auto_promo_cents: int = 0
    auto_promo_offs: tuple[int, ...] = ()

    @property
    def item_count(self) -> int:
        return item_count(self.lines)

    @property
    def sale(self) -> Sale:
        """The basket as it was priced, for its totals."""
        sale = Sale(
            lines=[replace(line) for line in self.lines],
            discount=self.discount,
            note=self.sale_note,
            customer_id=self.customer_id,
            customer_name=self.customer_name,
            tax_exempt=self.tax_exempt,
            tax_exempt_reason=self.tax_exempt_reason,
            tax_exempt_ref=self.tax_exempt_ref,
            tax_exempt_by=self.tax_exempt_by,
        )
        if self.discount is None and self.auto_promo_label and len(self.auto_promo_offs) == len(self.lines):
            sale.restore_frozen_promotion(
                AppliedPromotion(
                    0,
                    self.auto_promo_label.removeprefix(AUTO),
                    self.auto_promo_label,
                    self.auto_promo_cents,
                    self.auto_promo_offs,
                )
            )
        return sale

    @property
    def total(self) -> int:
        return self.sale.total

    def checked(self, codes: Mapping[str, Discount], admin: str = "") -> tuple[ParkedCart, list[str]]:
        """This basket without the discounts whose code has gone or changed since, and what was taken off.

        `admin` is who has just allowed the rest again, when that was needed.
        """
        gone: list[str] = []
        lines = []
        for line in self.lines:
            code = code_in(line.discount_label)
            if line.discount_kind and code:
                now = codes.get(code)
                still = ("percent", now.points) if now and now.points else ("amount", now.amount if now else 0)
                if now is None or (line.discount_kind, line.discount_value) != still:
                    gone.append(f"{line.discount_label} on {line.product.name}")
                    line = replace(line, discount_kind="", discount_value=0, discount_label="")
            elif line.discount_kind and admin and admin_discount_label(line.discount_label):
                line = replace(line, discount_label=admin)
            lines.append(line)
        discount = self.discount
        if discount and code_in(discount.label) and codes.get(code_in(discount.label)) != discount:
            gone.append(f"{discount.label} on the sale")
            discount = None
        return replace(self, lines=tuple(lines), discount=discount), gone


@dataclass(frozen=True)
class PendingCheckout:
    """A checkout that had taken money, or may have, when the till stopped."""

    checkout: str
    clerk: str
    sale: Sale
    parked_id: int | None = None  # the parked cart it was resumed from
