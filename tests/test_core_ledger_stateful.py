"""Stateful Hypothesis tests for persisted core ledger operations.

Exercises interleaved sales (cash, card, gift card, and split tenders), mid-sequence
cash rounding step changes, partial and full refunds (with restocking and cash, card,
or store-credit destinations), and all stored-value card lifecycle operations against
an in-memory SQLCipher Store.

Scope and oracle boundary:
This suite verifies persistence parity—that persisted SQLCipher rows, triggers, stock
movements, stored-value summaries, receipt identity sets, idempotent retries, and
single-day totals faithfully mirror committed operations. `Sale.priced()`, the
production refund plan (`Store.plan()`), and the refund `Handover` (`Store.quotes()` /
`Store.save_refund()`) are treated as the inputs/oracle for persistence parity, not an
independent proof of pricing or refund arithmetic (which are covered separately by
domain unit and property tests).

Invoices, payment corrections, stock payouts, and multi-day close_day transitions are
intentionally out of scope for this focused phase; helper types and store setup are
structured so later phases can extend them cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    Bundle,
    MultipleResults,
    RuleBasedStateMachine,
    initialize,
    invariant,
    multiple,
    precondition,
    rule,
)

from napos.data.database import connect
from napos.data.store import Store
from napos.domain.money import DEFAULT_CURRENCY, ONE, currency_spec
from napos.domain.refunds import CARDS, CASH, GIFT_CARD
from napos.domain.sale import Product, Sale
from napos.domain.stored_value import (
    KIND_GIFT_CARD,
    KIND_STORE_CREDIT,
    MAX_LOAD,
    StoredValueSummary,
    validate_code,
)
from napos.domain.tax import TaxRate, TaxSettings

CLERK = "Alex"
ADMIN = "Sam"
TEST_KEY = b"\x37" * 32

SEEDED_TAX = TaxSettings(
    enabled=True,
    included=False,
    rates=(TaxRate("std", "Sales tax", 1000),),
    default="std",
)

SEEDED_PRODUCTS: tuple[Product, ...] = (
    Product("apple", "Apple", 333, "Produce", stock=50 * ONE, tax="none"),
    Product("mug", "Ceramic Mug", 507, "Goods", stock=50 * ONE, tax=""),
    Product("jar", "Honey Jar", 1299, "Pantry", stock=50 * ONE, tax=""),
    Product("loaf", "Country Loaf", 250, "Bakery", stock=50 * ONE, tax="none"),
)

PRODUCT_KEYS: tuple[str, ...] = tuple(product.key for product in SEEDED_PRODUCTS)
PRODUCT_BY_KEY: dict[str, Product] = {product.key: product for product in SEEDED_PRODUCTS}


class DeterministicClock:
    """Monotonic UTC clock for reproducible ledger timestamps."""

    def __init__(self, start: datetime | None = None) -> None:
        self._current = start or datetime(2026, 1, 15, 9, 0, 0, tzinfo=UTC)

    def __call__(self) -> str:
        stamp = self._current.isoformat(timespec="seconds")
        self._current += timedelta(seconds=1)
        return stamp


def make_in_memory_store(
    products: tuple[Product, ...] = SEEDED_PRODUCTS,
    tax: TaxSettings = SEEDED_TAX,
) -> tuple[Store, DeterministicClock]:
    """Create an initialized in-memory SQLCipher Store with a deterministic clock."""
    clock = DeterministicClock()
    store = Store(connect(Path(":memory:"), TEST_KEY), clock=clock)
    store.initialise(products, tax)
    return store, clock


@dataclass
class ShadowSaleLine:
    """Shadow state for one persisted sale line."""

    position: int
    product_key: str
    quantity: int  # thousandths
    net: int  # cents
    tax: int  # cents
    gift_card_code: str = ""
    returned_qty: int = 0
    returned_amount: int = 0
    returned_tax: int = 0

    @property
    def remaining_qty(self) -> int:
        return self.quantity - self.returned_qty

    @property
    def remaining_pieces(self) -> int:
        return self.remaining_qty // ONE


@dataclass
class ShadowRefund:
    """Shadow identity record for one persisted refund."""

    refund_id: int
    request: str
    sale_id: int


@dataclass
class ShadowSale:
    """Shadow state for one persisted sale and its cumulative refunds."""

    sale_id: int
    checkout: str
    cash_step: int
    sale: Sale
    lines: list[ShadowSaleLine]
    collected: int  # net money collected across all tenders (sum of payment.applied)
    refunded_cash: int = 0
    refunded_other: int = 0

    @property
    def refunded_total(self) -> int:
        return self.refunded_cash + self.refunded_other

    @property
    def has_returnable(self) -> bool:
        return any(line.remaining_pieces > 0 for line in self.lines)


@dataclass
class ShadowLedger:
    """Python shadow model of expected persisted state for single-day ledger operations.

    Uses `Sale.priced()`, the production refund plan (`Store.plan()`), and refund
    `Handover` values as inputs/oracle for persistence parity rather than an
    independent proof of pricing or refund arithmetic.
    """

    cash_step: int = 1
    stock: dict[str, int] = field(default_factory=dict)
    card_balances: dict[str, int] = field(default_factory=dict)
    card_kinds: dict[str, str] = field(default_factory=dict)
    completed_redemptions: dict[tuple[int, str, str], int] = field(default_factory=dict)
    unfinished_holds: dict[tuple[str, str], int] = field(default_factory=dict)
    sales: dict[int, ShadowSale] = field(default_factory=dict)
    refunds: dict[int, ShadowRefund] = field(default_factory=dict)
    sales_by_method: dict[str, int] = field(default_factory=dict)
    refunds_by_method: dict[str, int] = field(default_factory=dict)
    sv_issued: int = 0
    sv_reloaded: int = 0
    sv_refund_credited: int = 0
    sv_redeemed: int = 0
    sv_reversed: int = 0
    sv_adjusted: int = 0
    sv_refunded: int = 0
    sale_tax_total: int = 0
    refund_tax_total: int = 0
    last_sale_id: int = 0
    last_refund_id: int = 0

    @classmethod
    def from_products(cls, products: tuple[Product, ...] = SEEDED_PRODUCTS) -> ShadowLedger:
        return cls(stock={product.key: int(product.stock) for product in products if product.stock is not None})

    @property
    def total_liability(self) -> int:
        return sum(self.card_balances.values())

    @property
    def expected_sv_summary(self) -> StoredValueSummary:
        return StoredValueSummary(
            issued=self.sv_issued,
            reloaded=self.sv_reloaded,
            refund_credited=self.sv_refund_credited,
            redeemed=self.sv_redeemed,
            reversed_amount=self.sv_reversed,
            adjusted=self.sv_adjusted,
            outstanding=self.total_liability,
            refunded=self.sv_refunded,
        )

    @property
    def expected_tax_net(self) -> int:
        return self.sale_tax_total - self.refund_tax_total

    def record_card_issue(self, code: str, amount: int, kind: str = KIND_GIFT_CARD) -> None:
        normalized = validate_code(code)
        self.card_balances[normalized] = amount
        self.card_kinds[normalized] = kind
        self.sv_issued += amount

    def record_card_reload(self, code: str, amount: int) -> None:
        normalized = validate_code(code)
        self.card_balances[normalized] += amount
        self.sv_reloaded += amount

    def record_card_redeem(
        self,
        code: str,
        amount: int,
        *,
        sale_id: int | None = None,
        checkout: str = "",
        unfinished_checkout: str = "",
    ) -> None:
        normalized = validate_code(code)
        self.card_balances[normalized] -= amount
        self.sv_redeemed += amount
        if sale_id is not None:
            assert checkout and not unfinished_checkout
            completed_key = (sale_id, checkout, normalized)
            self.completed_redemptions[completed_key] = self.completed_redemptions.get(completed_key, 0) + amount
        elif unfinished_checkout:
            assert not checkout
            hold_key = (unfinished_checkout, normalized)
            self.unfinished_holds[hold_key] = self.unfinished_holds.get(hold_key, 0) + amount

    def record_card_reverse(self, code: str, amount: int, *, unfinished_checkout: str) -> None:
        normalized = validate_code(code)
        key = (unfinished_checkout, normalized)
        held = self.unfinished_holds[key]
        assert 0 < amount <= held
        self.card_balances[normalized] += amount
        self.sv_reversed += amount
        remaining = held - amount
        if remaining > 0:
            self.unfinished_holds[key] = remaining
        else:
            self.unfinished_holds.pop(key)

    def record_card_refund_credit(self, code: str, amount: int) -> None:
        normalized = validate_code(code)
        if normalized not in self.card_balances:
            self.card_balances[normalized] = 0
            self.card_kinds[normalized] = KIND_STORE_CREDIT
        self.card_balances[normalized] += amount
        self.sv_refund_credited += amount

    def record_card_refund_debit(self, code: str, amount: int) -> None:
        normalized = validate_code(code)
        self.card_balances[normalized] -= amount
        self.sv_refunded += amount

    def record_card_adjust(self, code: str, delta: int) -> None:
        normalized = validate_code(code)
        self.card_balances[normalized] += delta
        self.sv_adjusted += delta


def _tax_back_for_piece_line(line: ShadowSaleLine, quantity: int) -> int:
    """Cumulative half-up tax reversal matching SaleStore._tax_back for non-packed lines."""
    after = line.returned_qty + quantity
    return int((line.tax * after * 2 + line.quantity) // (line.quantity * 2) - line.returned_tax)


def _settle_cash(sale: Sale, extra_steps: int) -> None:
    """Pay the remaining balance on `sale` in cash, honoring its cash_step."""
    owed = sale.cash_due
    if owed == 0:
        sale.pay_cash(0)
    else:
        sale.pay_cash(owed + extra_steps * sale.cash_step)


_product_items_st = st.lists(
    st.tuples(st.sampled_from(PRODUCT_KEYS), st.integers(min_value=1, max_value=4)),
    min_size=1,
    max_size=3,
)


class CoreLedgerStateMachine(RuleBasedStateMachine):
    """Stateful persistence-parity checks for sales, refunds, cash rounding, and stored value.

    `Sale.priced()`, `Store.plan()`, and `Handover` serve as the inputs/oracle for
    verifying SQLCipher persistence parity rather than proving pricing or refund math.
    """

    sales = Bundle("sales")
    refunds = Bundle("refunds")

    def __init__(self) -> None:
        super().__init__()
        self.store, self.clock = make_in_memory_store()
        self.shadow = ShadowLedger.from_products(SEEDED_PRODUCTS)
        self._seq = 0

    def teardown(self) -> None:
        self.store.db.close()

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:04d}"

    def _next_card_code(self, prefix: str = "GC") -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:04d}-{(self._seq * 17) % 10000:04d}"

    def _sv_entry_count(self) -> int:
        row = self.store.db.execute("SELECT count(*) FROM stored_value_entry").fetchone()
        return int(row[0])

    def _ledger_row_counts(self) -> dict[str, int]:
        tables = (
            "sale",
            "sale_line",
            "payment",
            "payment_reversal",
            "refund",
            "refund_line",
            "refund_method",
            "stock_movement",
            "stored_value_card",
            "stored_value_entry",
        )
        return {table: int(self.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]) for table in tables}

    def _new_sale(self) -> Sale:
        return Sale(cash_step=self.store.cash_step(), tax=SEEDED_TAX)

    def _commit_sale(self, sale: Sale) -> int:
        """Persist `sale`, verify idempotent retry row counts, and mirror into `self.shadow`."""
        assert sale.cash_step == self.shadow.cash_step
        checkout = self._next_id("chk")
        # Sale.priced() is the persistence-parity input/oracle for expected sale_line rows.
        priced = sale.priced()
        counts_before = self._ledger_row_counts()

        sale_id = self.store.save_sale(checkout, CLERK, sale)
        counts_after_first = self._ledger_row_counts()

        # Idempotent retry with the same checkout must return the same receipt ID and write no rows.
        retry_id = self.store.save_sale(checkout, CLERK, sale)
        assert retry_id == sale_id
        assert self._ledger_row_counts() == counts_after_first

        shadow_lines: list[ShadowSaleLine] = []
        expected_stock_movements = 0
        for position, line in enumerate(priced):
            shadow_lines.append(
                ShadowSaleLine(
                    position=position,
                    product_key=line.product.key,
                    quantity=line.quantity,
                    net=line.gross,
                    tax=line.tax,
                    gift_card_code=line.gift_card_code,
                )
            )
            self.shadow.sale_tax_total += line.tax
            if line.is_gift_card:
                if line.gift_card_action == "reload":
                    self.shadow.record_card_reload(line.gift_card_code, line.gross)
                else:
                    self.shadow.record_card_issue(line.gift_card_code, line.gross, KIND_GIFT_CARD)
            elif line.product.key in self.shadow.stock:
                self.shadow.stock[line.product.key] -= line.quantity
                expected_stock_movements += 1

        collected = 0
        for payment in sale.payments:
            self.shadow.sales_by_method[payment.method] = (
                self.shadow.sales_by_method.get(payment.method, 0) + payment.applied
            )
            collected += payment.applied
            if payment.method == GIFT_CARD:
                # Completed-sale redemptions are associated with the saved sale (not unfinished holds).
                self.shadow.record_card_redeem(
                    payment.gift_card_code, payment.applied, sale_id=sale_id, checkout=checkout
                )

        self.shadow.sales[sale_id] = ShadowSale(
            sale_id=sale_id,
            checkout=checkout,
            cash_step=sale.cash_step,
            sale=sale,
            lines=shadow_lines,
            collected=collected,
        )
        self.shadow.last_sale_id = max(self.shadow.last_sale_id, sale_id)

        # Verify persisted row counts across all core ledger tables match the shadow exactly.
        expected_new_entries = sum(1 for line in priced if line.is_gift_card) + len(
            {p.gift_card_code for p in sale.payments if p.method == GIFT_CARD}
        )
        assert counts_after_first["sale"] == counts_before["sale"] + 1 == len(self.shadow.sales)
        assert counts_after_first["sale_line"] == counts_before["sale_line"] + len(priced)
        assert counts_after_first["payment"] == counts_before["payment"] + len(sale.payments)
        assert counts_after_first["stock_movement"] == counts_before["stock_movement"] + expected_stock_movements
        assert counts_after_first["stored_value_entry"] == counts_before["stored_value_entry"] + expected_new_entries
        assert counts_after_first["refund"] == counts_before["refund"] == len(self.shadow.refunds)
        assert counts_after_first["refund_line"] == counts_before["refund_line"]
        assert counts_after_first["refund_method"] == counts_before["refund_method"]
        return sale_id

    # ----- initialization -----

    @initialize(amount=st.integers(min_value=500, max_value=10_000))
    def seed_initial_card(self, amount: int) -> None:
        """Seed one initial gift card so card-funded sales and lifecycle rules are enabled immediately."""
        code = self._next_card_code("GC")
        request = self._next_id("sv-init")
        bal = self.store.stored_value.issue(request=request, code=code, amount=amount, clerk=CLERK, kind=KIND_GIFT_CARD)
        assert bal == amount
        self.shadow.record_card_issue(code, amount, KIND_GIFT_CARD)

    # ----- cash rounding rules -----

    @rule(step=st.sampled_from(currency_spec(DEFAULT_CURRENCY).cash_steps))
    def set_cash_step(self, step: int) -> None:
        self.store.put_cash_step(step)
        assert self.store.cash_step() == step
        self.shadow.cash_step = step

    # ----- sale rules -----

    @rule(
        target=sales,
        items=_product_items_st,
        tender_mode=st.sampled_from(("cash", "debit", "credit", "split_card_cash", "split_cards")),
        split_pct=st.integers(min_value=10, max_value=85),
        extra_cash_steps=st.integers(min_value=0, max_value=4),
    )
    def save_product_sale(
        self,
        items: list[tuple[str, int]],
        tender_mode: str,
        split_pct: int,
        extra_cash_steps: int,
    ) -> int:
        sale = self._new_sale()
        for key, pieces in items:
            sale.add(PRODUCT_BY_KEY[key], pieces * ONE)

        total = sale.total
        if tender_mode == "cash":
            _settle_cash(sale, extra_cash_steps)
        elif tender_mode == "debit":
            sale.pay_exact("Debit", total)
        elif tender_mode == "credit":
            sale.pay_exact("Credit", total)
        elif tender_mode == "split_card_cash":
            card_part = max(1, min(total - 1, total * split_pct // 100)) if total > 1 else 0
            if card_part > 0:
                sale.pay_exact("Debit", card_part)
            _settle_cash(sale, extra_cash_steps)
        else:
            first_part = max(1, min(total - 1, total * split_pct // 100)) if total > 1 else total
            sale.pay_exact("Debit", first_part)
            if sale.due > 0:
                sale.pay_exact("Credit", sale.due)

        return self._commit_sale(sale)

    def _save_gift_card_funded_sale(
        self,
        code: str,
        items: list[tuple[str, int]],
        redeem_pct: int,
        remainder_mode: str,
        extra_cash_steps: int,
    ) -> int:
        balance = self.shadow.card_balances[code]
        assert balance > 0

        sale = self._new_sale()
        for key, pieces in items:
            sale.add(PRODUCT_BY_KEY[key], pieces * ONE)

        cap = min(balance, sale.total)
        redeem_amount = max(1, cap * redeem_pct // 100)
        sale.pay_gift_card(code, redeem_amount, balance)

        if sale.due > 0:
            if remainder_mode == "cash":
                _settle_cash(sale, extra_cash_steps)
            else:
                sale.pay_exact(remainder_mode, sale.due)

        return self._commit_sale(sale)

    @precondition(lambda self: any(bal > 0 for bal in self.shadow.card_balances.values()))
    @rule(
        target=sales,
        data=st.data(),
        items=_product_items_st,
        redeem_pct=st.integers(min_value=20, max_value=100),
        remainder_mode=st.sampled_from(("cash", "Debit", "Credit")),
        extra_cash_steps=st.integers(min_value=0, max_value=3),
    )
    def save_gift_card_funded_sale(
        self,
        data: st.DataObject,
        items: list[tuple[str, int]],
        redeem_pct: int,
        remainder_mode: str,
        extra_cash_steps: int,
    ) -> int:
        funded = [code for code, bal in self.shadow.card_balances.items() if bal > 0]
        code = data.draw(st.sampled_from(funded))
        return self._save_gift_card_funded_sale(code, items, redeem_pct, remainder_mode, extra_cash_steps)

    @rule(
        target=sales,
        amount=st.integers(min_value=100, max_value=10_000),
        with_product=st.booleans(),
        product_key=st.sampled_from(PRODUCT_KEYS),
        tender_mode=st.sampled_from(("cash", "Debit", "Credit")),
        extra_cash_steps=st.integers(min_value=0, max_value=2),
    )
    def save_sale_issuing_gift_card(
        self,
        amount: int,
        with_product: bool,
        product_key: str,
        tender_mode: str,
        extra_cash_steps: int,
    ) -> int:
        code = self._next_card_code("GC")
        sale = self._new_sale()
        sale.add_gift_card(amount, code, reload=False)
        if with_product:
            sale.add(PRODUCT_BY_KEY[product_key], ONE)

        if tender_mode == "cash":
            _settle_cash(sale, extra_cash_steps)
        else:
            sale.pay_exact(tender_mode, sale.total)

        return self._commit_sale(sale)

    def _save_sale_reloading_gift_card(self, code: str, amount: int, tender_mode: str) -> int:
        sale = self._new_sale()
        sale.add_gift_card(amount, code, reload=True)
        if tender_mode == "cash":
            _settle_cash(sale, 0)
        else:
            sale.pay_exact(tender_mode, sale.total)
        return self._commit_sale(sale)

    @precondition(lambda self: bool(self.shadow.card_balances))
    @rule(
        target=sales,
        data=st.data(),
        amount=st.integers(min_value=100, max_value=5_000),
        tender_mode=st.sampled_from(("cash", "Debit", "Credit")),
    )
    def save_sale_reloading_gift_card(
        self,
        data: st.DataObject,
        amount: int,
        tender_mode: str,
    ) -> int:
        code = data.draw(st.sampled_from(list(self.shadow.card_balances)))
        return self._save_sale_reloading_gift_card(code, amount, tender_mode)

    # ----- refund rules -----

    @rule(
        target=refunds,
        sale_id=sales,
        fraction_pct=st.integers(min_value=1, max_value=100),
        full_refund=st.booleans(),
        restock_mask=st.integers(min_value=0, max_value=15),
        destination=st.sampled_from(("original", "cash_instead_of_card", "store_credit_new", "store_credit_existing")),
    )
    def refund_sale(
        self,
        sale_id: int,
        fraction_pct: int,
        full_refund: bool,
        restock_mask: int,
        destination: str,
    ) -> MultipleResults[int]:
        shadow_sale = self.shadow.sales[sale_id]
        if not shadow_sale.has_returnable:
            return multiple()

        quantities: list[int] = []
        restock: set[int] = set()
        for idx, line in enumerate(shadow_sale.lines):
            rem = line.remaining_pieces
            if rem <= 0:
                quantities.append(0)
                continue
            pieces = rem if full_refund else max(1, (rem * fraction_pct + 99) // 100)
            quantities.append(pieces * ONE)
            if (restock_mask >> idx) & 1:
                restock.add(idx)

        if not any(quantities):
            return multiple()

        cash_instead_of_card = destination == "cash_instead_of_card"
        to_store_credit = destination in ("store_credit_new", "store_credit_existing")
        if destination == "store_credit_existing" and self.shadow.card_balances:
            existing_codes = list(self.shadow.card_balances)
            store_credit_code = existing_codes[sale_id % len(existing_codes)]
        elif to_store_credit:
            store_credit_code = self._next_card_code("SC")
        else:
            store_credit_code = ""

        # If any returned line loaded a gift card whose current balance is below the loaded amount,
        # quotes() must refuse the refund without modifying persisted state.
        blocked_gift_line = any(
            qty > 0 and line.gift_card_code and self.shadow.card_balances.get(line.gift_card_code, 0) < line.net
            for qty, line in zip(quantities, shadow_sale.lines, strict=True)
        )
        if blocked_gift_line:
            with pytest.raises(ValueError, match="has been used"):
                self.store.quotes(
                    sale_id,
                    quantities,
                    cash_instead_of_card=cash_instead_of_card,
                    to_store_credit=to_store_credit,
                    store_credit_code=store_credit_code,
                )
            return multiple()

        quotes = self.store.quotes(
            sale_id,
            quantities,
            cash_instead_of_card=cash_instead_of_card,
            to_store_credit=to_store_credit,
            store_credit_code=store_credit_code,
        )
        assert quotes
        chosen = quotes[0]

        request = self._next_id("ref")
        counts_before = self._ledger_row_counts()
        # Production refund plan and handover serve as inputs/oracle for persistence parity.
        plan = self.store.plan(sale_id, quantities)

        handover = self.store.save_refund(
            request,
            sale_id,
            CLERK,
            "Customer return",
            chosen,
            restock=frozenset(restock),
            cash_instead_of_card=cash_instead_of_card,
            to_store_credit=to_store_credit,
            store_credit_code=store_credit_code,
        )
        assert handover == chosen.handover
        counts_after_first = self._ledger_row_counts()

        # Idempotent retry with the same request must return the exact same handover and write no rows.
        retry_handover = self.store.save_refund(
            request,
            sale_id,
            CLERK,
            "Customer return",
            chosen,
            restock=frozenset(restock),
            cash_instead_of_card=cash_instead_of_card,
            to_store_credit=to_store_credit,
            store_credit_code=store_credit_code,
        )
        assert retry_handover == handover
        assert self._ledger_row_counts() == counts_after_first

        refund_id = self.store.refund_id_for_request(request)
        assert refund_id is not None

        # Mirror line returns, tax reversals, stock restocking, and gift-card line debits.
        expected_sv_entries = 0
        expected_refund_lines = 0
        expected_restock_movements = 0
        for idx, (qty, amount) in enumerate(zip(quantities, plan.line_amounts, strict=True)):
            if not qty:
                continue
            expected_refund_lines += 1
            line = shadow_sale.lines[idx]
            tax_back = _tax_back_for_piece_line(line, qty)
            line.returned_qty += qty
            line.returned_amount += amount
            line.returned_tax += tax_back
            self.shadow.refund_tax_total += tax_back

            if idx in restock and line.product_key in self.shadow.stock:
                self.shadow.stock[line.product_key] += qty
                expected_restock_movements += 1
            if line.gift_card_code:
                self.shadow.record_card_refund_debit(line.gift_card_code, amount)
                expected_sv_entries += 1

        # Mirror refund payout methods and store-credit / gift-card credits.
        if handover.cash > 0:
            shadow_sale.refunded_cash += handover.cash
            self.shadow.refunds_by_method[CASH] = self.shadow.refunds_by_method.get(CASH, 0) + handover.cash

        for back in handover.other:
            if back.amount <= 0:
                continue
            shadow_sale.refunded_other += back.amount
            self.shadow.refunds_by_method[back.method] = self.shadow.refunds_by_method.get(back.method, 0) + back.amount
            if back.method == GIFT_CARD:
                self.shadow.record_card_refund_credit(back.gift_card_code, back.amount)
                expected_sv_entries += 1

        self.shadow.refunds[refund_id] = ShadowRefund(refund_id=refund_id, request=request, sale_id=sale_id)
        self.shadow.last_refund_id = max(self.shadow.last_refund_id, refund_id)

        assert counts_after_first["refund"] == counts_before["refund"] + 1 == len(self.shadow.refunds)
        assert counts_after_first["refund_line"] == counts_before["refund_line"] + expected_refund_lines
        assert counts_after_first["stock_movement"] == counts_before["stock_movement"] + expected_restock_movements
        assert counts_after_first["stored_value_entry"] == counts_before["stored_value_entry"] + expected_sv_entries
        assert counts_after_first["sale"] == counts_before["sale"] == len(self.shadow.sales)
        assert counts_after_first["sale_line"] == counts_before["sale_line"]
        assert counts_after_first["payment"] == counts_before["payment"]
        return multiple(refund_id)

    # ----- stored-value lifecycle rules + idempotent retry checks -----

    @rule(
        amount=st.integers(min_value=1, max_value=20_000),
        card_kind=st.sampled_from((KIND_GIFT_CARD, KIND_STORE_CREDIT)),
    )
    def sv_issue(self, amount: int, card_kind: str) -> None:
        code = self._next_card_code("GC" if card_kind == KIND_GIFT_CARD else "SC")
        request = self._next_id("sv-issue")
        entries_before = self._sv_entry_count()

        bal = self.store.stored_value.issue(request=request, code=code, amount=amount, clerk=CLERK, kind=card_kind)
        assert bal == amount
        assert self._sv_entry_count() == entries_before + 1

        # Idempotent retry
        retry_bal = self.store.stored_value.issue(
            request=request, code=code, amount=amount, clerk=CLERK, kind=card_kind
        )
        assert retry_bal == bal
        assert self._sv_entry_count() == entries_before + 1

        # Conflicting retry on same request must fail without adding entries
        with pytest.raises(ValueError, match="different card operation"):
            self.store.stored_value.issue(
                request=request,
                code=code,
                amount=amount + 1 if amount < MAX_LOAD else amount - 1,
                clerk=CLERK,
                kind=card_kind,
            )
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_issue(code, amount, card_kind)

    @precondition(lambda self: bool(self.shadow.card_balances))
    @rule(data=st.data(), amount=st.integers(min_value=1, max_value=10_000))
    def sv_reload(self, data: st.DataObject, amount: int) -> None:
        code = data.draw(st.sampled_from(list(self.shadow.card_balances)))
        request = self._next_id("sv-reload")
        entries_before = self._sv_entry_count()
        expected = self.shadow.card_balances[code] + amount

        bal = self.store.stored_value.reload(request=request, code=code, amount=amount, clerk=CLERK)
        assert bal == expected
        assert self._sv_entry_count() == entries_before + 1

        # Idempotent retry
        retry_bal = self.store.stored_value.reload(request=request, code=code, amount=amount, clerk=CLERK)
        assert retry_bal == expected
        assert self._sv_entry_count() == entries_before + 1

        # Conflicting retry
        with pytest.raises(ValueError, match="different card operation"):
            self.store.stored_value.reload(
                request=request,
                code=code,
                amount=amount + 1 if amount < MAX_LOAD else amount - 1,
                clerk=CLERK,
            )
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_reload(code, amount)

    def _sv_redeem_unfinished(self, code: str, pct: int) -> str:
        """Redeem from `code` as an unfinished checkout hold and return the checkout token."""
        balance = self.shadow.card_balances[code]
        entries_before = self._sv_entry_count()

        # Over-redemption must always be rejected without modifying the ledger.
        with pytest.raises(ValueError, match="exceeds the card balance"):
            self.store.stored_value.redeem(
                request=self._next_id("sv-over"),
                code=code,
                amount=balance + 1,
                clerk=CLERK,
            )
        assert self._sv_entry_count() == entries_before

        if balance <= 0:
            return ""

        amount = max(1, balance * pct // 100)
        request = self._next_id("sv-redeem")
        checkout = self._next_id("sv-chk")
        expected = balance - amount

        bal = self.store.stored_value.redeem(request=request, code=code, amount=amount, clerk=CLERK, checkout=checkout)
        assert bal == expected
        assert self._sv_entry_count() == entries_before + 1

        # Idempotent retry
        retry_bal = self.store.stored_value.redeem(
            request=request, code=code, amount=amount, clerk=CLERK, checkout=checkout
        )
        assert retry_bal == expected
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_redeem(code, amount, unfinished_checkout=checkout)
        assert self.store.stored_value.held(checkout, code) == self.shadow.unfinished_holds[(checkout, code)]
        return checkout

    @precondition(lambda self: bool(self.shadow.card_balances))
    @rule(data=st.data(), pct=st.integers(min_value=1, max_value=100))
    def sv_redeem(self, data: st.DataObject, pct: int) -> None:
        code = data.draw(st.sampled_from(list(self.shadow.card_balances)))
        self._sv_redeem_unfinished(code, pct)

    def _sv_reverse_unfinished(self, checkout: str, code: str, pct: int) -> None:
        """Reverse part or all of an outstanding unfinished-checkout hold."""
        held = self.shadow.unfinished_holds[(checkout, code)]
        assert self.store.stored_value.held(checkout, code) == held > 0

        rev_amount = max(1, held * pct // 100)
        request = self._next_id("sv-rev")
        entries_before = self._sv_entry_count()
        expected = self.shadow.card_balances[code] + rev_amount

        # Non-positive reversal amounts must be rejected without modifying the ledger.
        with pytest.raises(ValueError, match="above zero"):
            self.store.stored_value.reverse(
                request=self._next_id("sv-rev-zero"),
                code=code,
                amount=0,
                clerk=CLERK,
                authorised_by=ADMIN,
                checkout=checkout,
            )
        assert self._sv_entry_count() == entries_before

        bal = self.store.stored_value.reverse(
            request=request,
            code=code,
            amount=rev_amount,
            clerk=CLERK,
            authorised_by=ADMIN,
            checkout=checkout,
        )
        assert bal == expected
        assert self._sv_entry_count() == entries_before + 1
        assert self.store.stored_value.held(checkout, code) == held - rev_amount

        # Idempotent retry
        retry_bal = self.store.stored_value.reverse(
            request=request,
            code=code,
            amount=rev_amount,
            clerk=CLERK,
            authorised_by=ADMIN,
            checkout=checkout,
        )
        assert retry_bal == expected
        assert self._sv_entry_count() == entries_before + 1

        # Conflicting retry
        with pytest.raises(ValueError, match="different card operation"):
            self.store.stored_value.reverse(
                request=request,
                code=code,
                amount=rev_amount + 1,
                clerk=CLERK,
                authorised_by=ADMIN,
                checkout=checkout,
            )
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_reverse(code, rev_amount, unfinished_checkout=checkout)

    @precondition(lambda self: bool(self.shadow.unfinished_holds))
    @rule(data=st.data(), pct=st.integers(min_value=1, max_value=100))
    def sv_reverse(self, data: st.DataObject, pct: int) -> None:
        checkout, code = data.draw(st.sampled_from(list(self.shadow.unfinished_holds)))
        self._sv_reverse_unfinished(checkout, code, pct)

    @rule(sale_id=sales)
    def reject_reversal_of_completed_sale(self, sale_id: int) -> None:
        """Completed sales must not be reversed through Store.save_reversal()."""
        shadow_sale = self.shadow.sales[sale_id]
        counts_before = self._ledger_row_counts()

        # A completed Sale is not reversible.
        with pytest.raises(ValueError, match="no payments to reverse"):
            self.store.save_reversal(
                self._next_id("bad-rev-done"), shadow_sale.checkout, CLERK, ADMIN, shadow_sale.sale
            )

        # Even with a part-paid Sale reusing a completed sale's checkout token, save_reversal must refuse.
        part_paid = self._new_sale()
        part_paid.add(PRODUCT_BY_KEY["jar"], ONE)
        part_paid.pay_exact("Debit", 100)
        assert part_paid.reversible
        with pytest.raises(ValueError, match="already saved; refund it instead"):
            self.store.save_reversal(self._next_id("bad-rev-chk"), shadow_sale.checkout, CLERK, ADMIN, part_paid)

        # Missing admin approval must also be rejected.
        with pytest.raises(ValueError, match="admin's approval"):
            self.store.save_reversal(self._next_id("bad-rev-auth"), shadow_sale.checkout, CLERK, "", part_paid)

        assert self._ledger_row_counts() == counts_before

    @precondition(lambda self: bool(self.shadow.card_balances))
    @rule(
        data=st.data(),
        positive=st.booleans(),
        magnitude=st.integers(min_value=1, max_value=5_000),
    )
    def sv_adjust(self, data: st.DataObject, positive: bool, magnitude: int) -> None:
        code = data.draw(st.sampled_from(list(self.shadow.card_balances)))
        balance = self.shadow.card_balances[code]
        entries_before = self._sv_entry_count()

        # Negative adjustment below zero must be rejected without modifying the ledger.
        if balance < MAX_LOAD:
            with pytest.raises(ValueError, match="below \\$0\\.00"):
                self.store.stored_value.adjust(
                    self._next_id("sv-adj-bad"),
                    code,
                    -(balance + 1),
                    CLERK,
                    ADMIN,
                    "Over-deduction check",
                )
            assert self._sv_entry_count() == entries_before

        delta = min(magnitude, MAX_LOAD) if positive or balance == 0 else -min(magnitude, balance)

        request = self._next_id("sv-adj")
        reason = "Balance correction"
        entry = self.store.stored_value.adjust(request, code, delta, CLERK, ADMIN, reason)
        assert entry.amount == delta
        assert self._sv_entry_count() == entries_before + 1

        # Idempotent retry returns the same entry without adding rows.
        retry_entry = self.store.stored_value.adjust(request, code, delta, CLERK, ADMIN, reason)
        assert retry_entry == entry
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_adjust(code, delta)

    @rule(
        refund_id=refunds,
        amount=st.integers(min_value=1, max_value=5_000),
        use_new_card=st.booleans(),
    )
    def sv_refund_credit(self, refund_id: int, amount: int, use_new_card: bool) -> None:
        existing_codes = list(self.shadow.card_balances)
        if use_new_card or not existing_codes:
            code = self._next_card_code("SC")
        else:
            code = existing_codes[refund_id % len(existing_codes)]

        request = self._next_id("sv-ref-cred")
        entries_before = self._sv_entry_count()
        expected = self.shadow.card_balances.get(code, 0) + amount

        bal = self.store.stored_value.refund_credit(
            request=request,
            code=code,
            amount=amount,
            clerk=CLERK,
            refund_id=refund_id,
            note="Manual store credit",
        )
        assert bal == expected
        assert self._sv_entry_count() == entries_before + 1

        # Idempotent retry
        retry_bal = self.store.stored_value.refund_credit(
            request=request,
            code=code,
            amount=amount,
            clerk=CLERK,
            refund_id=refund_id,
            note="Manual store credit",
        )
        assert retry_bal == expected
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_refund_credit(code, amount)

    @precondition(lambda self: any(bal > 0 for bal in self.shadow.card_balances.values()))
    @rule(
        refund_id=refunds,
        data=st.data(),
        pct=st.integers(min_value=1, max_value=100),
    )
    def sv_refund_debit(self, refund_id: int, data: st.DataObject, pct: int) -> None:
        funded = [code for code, bal in self.shadow.card_balances.items() if bal > 0]
        code = data.draw(st.sampled_from(funded))
        balance = self.shadow.card_balances[code]

        amount = max(1, balance * pct // 100)
        request = self._next_id("sv-ref-deb")
        entries_before = self._sv_entry_count()

        self.store.stored_value.refund_debit(
            request=request,
            code=code,
            amount=amount,
            clerk=CLERK,
            refund_id=refund_id,
        )
        assert self._sv_entry_count() == entries_before + 1

        # Idempotent retry
        self.store.stored_value.refund_debit(
            request=request,
            code=code,
            amount=amount,
            clerk=CLERK,
            refund_id=refund_id,
        )
        assert self._sv_entry_count() == entries_before + 1

        self.shadow.record_card_refund_debit(code, amount)

    # ----- invariants checked after every step -----

    @invariant()
    def check_stored_value_trigger_parity(self) -> None:
        db = self.store.db
        ledger_total, ledger_last_id = db.execute(
            "SELECT coalesce(sum(amount), 0), coalesce(max(id), 0) FROM stored_value_entry"
        ).fetchone()
        summary_total, summary_last_id = db.execute(
            "SELECT total_liability, last_entry_id FROM stored_value_totals WHERE id = 1"
        ).fetchone()

        assert (int(summary_total), int(summary_last_id)) == (int(ledger_total), int(ledger_last_id))
        assert self.store.stored_value.total_liability() == int(ledger_total) == self.shadow.total_liability

        ledger_balances = {
            str(code): int(bal)
            for code, bal in db.execute(
                "SELECT code, coalesce(sum(amount), 0) FROM stored_value_entry GROUP BY code"
            ).fetchall()
        }
        trigger_balances = {
            str(code): int(bal) for code, bal in db.execute("SELECT code, balance FROM stored_value_balance").fetchall()
        }
        assert trigger_balances == ledger_balances == self.shadow.card_balances
        assert all(bal >= 0 for bal in trigger_balances.values())

        persisted_kinds = {
            str(code): str(kind) for code, kind in db.execute("SELECT code, kind FROM stored_value_card").fetchall()
        }
        assert persisted_kinds == self.shadow.card_kinds

        # Persisted completed-sale redemptions must match (sale_id, checkout, code) -> amount and link to the saved sale.
        persisted_completed_redemptions = {
            (int(sale_id), str(checkout), str(code)): int(redeemed)
            for sale_id, checkout, code, redeemed in db.execute(
                "SELECT sale_id, checkout, code, coalesce(-sum(amount), 0)"
                " FROM stored_value_entry"
                " WHERE kind = 'redeem' AND sale_id IS NOT NULL"
                " GROUP BY sale_id, checkout, code"
            ).fetchall()
        }
        assert persisted_completed_redemptions == self.shadow.completed_redemptions
        assert (
            int(
                db.execute(
                    "SELECT count(*) FROM stored_value_entry WHERE kind = 'reversal' AND sale_id IS NOT NULL"
                ).fetchone()[0]
            )
            == 0
        )
        for (sale_id, checkout, code), redeemed in self.shadow.completed_redemptions.items():
            assert checkout
            assert redeemed > 0
            assert self.shadow.sales[sale_id].checkout == checkout
            assert self.store.stored_value.held(checkout, code) == redeemed
            assert (
                db.execute("SELECT 1 FROM sale WHERE id = ? AND checkout = ?", (sale_id, checkout)).fetchone()
                is not None
            )

        # Persisted unfinished holds (sale_id IS NULL) must match shadow.unfinished_holds, held(), and never belong to a sale.
        persisted_unfinished_holds = {
            (str(checkout), str(code)): int(held)
            for checkout, code, held in db.execute(
                "SELECT checkout, code, coalesce(-sum(amount), 0)"
                " FROM stored_value_entry"
                " WHERE kind IN ('redeem', 'reversal') AND sale_id IS NULL"
                " GROUP BY checkout, code"
                " HAVING coalesce(-sum(amount), 0) <> 0"
            ).fetchall()
        }
        assert persisted_unfinished_holds == self.shadow.unfinished_holds
        for (checkout, code), held in self.shadow.unfinished_holds.items():
            assert checkout
            assert held > 0
            assert self.store.stored_value.held(checkout, code) == held
            assert db.execute("SELECT 1 FROM sale WHERE checkout = ?", (checkout,)).fetchone() is None

    @invariant()
    def check_stock_conservation(self) -> None:
        products_by_key = {product.key: product for product in self.store.products()}
        for key, expected_stock in self.shadow.stock.items():
            movement_sum = int(
                self.store.db.execute(
                    "SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
                    (key,),
                ).fetchone()[0]
            )
            assert movement_sum == expected_stock
            assert self.store.stock(key) == expected_stock
            assert products_by_key[key].stock == expected_stock

    @invariant()
    def check_refund_bounds(self) -> None:
        db = self.store.db

        # Complete persisted sale (id, checkout, cash_step) and refund identity sets must match the shadow exactly.
        persisted_sales = {
            (int(sale_id), str(checkout), int(cash_step))
            for sale_id, checkout, cash_step in db.execute("SELECT id, checkout, cash_step FROM sale").fetchall()
        }
        expected_sales = {(sale.sale_id, sale.checkout, sale.cash_step) for sale in self.shadow.sales.values()}
        assert persisted_sales == expected_sales

        persisted_refunds = {
            (int(refund_id), str(request), int(sale_id))
            for refund_id, request, sale_id in db.execute("SELECT id, request, sale_id FROM refund").fetchall()
        }
        expected_refunds = {(ref.refund_id, ref.request, ref.sale_id) for ref in self.shadow.refunds.values()}
        assert persisted_refunds == expected_refunds

        total_sale_lines = int(db.execute("SELECT count(*) FROM sale_line").fetchone()[0])
        assert total_sale_lines == sum(len(sale.lines) for sale in self.shadow.sales.values())

        for sale_id, shadow_sale in self.shadow.sales.items():
            sold_rows = db.execute(
                "SELECT position, product_key, quantity, net, tax, gift_card_code"
                " FROM sale_line WHERE sale_id = ? ORDER BY position",
                (sale_id,),
            ).fetchall()
            refunded_by_pos = {
                int(pos): (int(qty), int(amt), int(tax))
                for pos, qty, amt, tax in db.execute(
                    "SELECT l.position, coalesce(sum(l.quantity), 0), coalesce(sum(l.amount), 0),"
                    " coalesce(sum(l.tax), 0)"
                    " FROM refund r JOIN refund_line l ON l.refund_id = r.id"
                    " WHERE r.sale_id = ? GROUP BY l.position",
                    (sale_id,),
                ).fetchall()
            }
            assert len(sold_rows) == len(shadow_sale.lines)
            assert set(refunded_by_pos) <= {line.position for line in shadow_sale.lines}
            for (pos, product_key, sold_qty, sold_net, sold_tax, gift_card_code), shadow_line in zip(
                sold_rows, shadow_sale.lines, strict=True
            ):
                assert (
                    int(pos),
                    str(product_key),
                    int(sold_qty),
                    int(sold_net),
                    int(sold_tax),
                    str(gift_card_code),
                ) == (
                    shadow_line.position,
                    shadow_line.product_key,
                    shadow_line.quantity,
                    shadow_line.net,
                    shadow_line.tax,
                    shadow_line.gift_card_code,
                )
                ref_qty, ref_amt, ref_tax = refunded_by_pos.get(shadow_line.position, (0, 0, 0))
                assert 0 <= ref_qty <= shadow_line.quantity
                assert 0 <= ref_amt <= shadow_line.net
                assert 0 <= ref_tax <= shadow_line.tax
                assert ref_qty == shadow_line.returned_qty
                assert ref_amt == shadow_line.returned_amount
                assert ref_tax == shadow_line.returned_tax

            net_collected = int(
                db.execute("SELECT coalesce(sum(applied), 0) FROM payment WHERE sale_id = ?", (sale_id,)).fetchone()[0]
            )
            assert net_collected == shadow_sale.collected

            cash_refunded = int(
                db.execute("SELECT coalesce(sum(money_paid), 0) FROM refund WHERE sale_id = ?", (sale_id,)).fetchone()[
                    0
                ]
            )
            other_refunded = int(
                db.execute(
                    "SELECT coalesce(sum(m.amount), 0)"
                    " FROM refund r JOIN refund_method m ON m.refund_id = r.id"
                    " WHERE r.sale_id = ? AND (m.held OR m.given_by <> ?)",
                    (sale_id, CASH),
                ).fetchone()[0]
            )
            assert cash_refunded == shadow_sale.refunded_cash
            assert other_refunded == shadow_sale.refunded_other
            assert 0 <= cash_refunded + other_refunded <= net_collected

    @invariant()
    def check_day_totals_parity(self) -> None:
        totals = self.store.day_totals()
        expected_sales = dict(self.shadow.sales_by_method)
        expected_refunds = {method: amount for method, amount in self.shadow.refunds_by_method.items() if amount > 0}
        expected_last_sv = int(
            self.store.db.execute("SELECT coalesce(max(id), 0) FROM stored_value_entry").fetchone()[0]
        )

        assert dict(totals.sales_by_method) == expected_sales
        assert totals.cash_sales == expected_sales.get(CASH, 0)
        assert dict(totals.refunds_by_method) == expected_refunds
        assert totals.cash_refunds == expected_refunds.get(CASH, 0)
        assert totals.stored_value == self.shadow.expected_sv_summary
        assert totals.tax_net == self.shadow.expected_tax_net
        assert totals.last_sale == self.shadow.last_sale_id
        assert totals.last_refund == self.shadow.last_refund_id
        assert totals.last_stored_value_entry == expected_last_sv

        # Sanity check: all payment methods used are within the focused core tender set.
        assert set(expected_sales) <= {CASH, *CARDS, GIFT_CARD}


TestCoreLedgerStateful = CoreLedgerStateMachine.TestCase
TestCoreLedgerStateful.settings = settings(stateful_step_count=20)


def test_empty_store_satisfies_all_invariants() -> None:
    """Verify all core ledger invariants hold on a freshly initialized store before any operations."""
    machine = CoreLedgerStateMachine()
    try:
        machine.check_stored_value_trigger_parity()
        machine.check_stock_conservation()
        machine.check_refund_bounds()
        machine.check_day_totals_parity()
    finally:
        machine.teardown()


@pytest.mark.parametrize(
    ("column", "delta"),
    [
        ("position", 1),
        ("quantity", ONE),
        ("net", 1),
        ("tax", 1),
    ],
)
def test_negative_control_corrupted_sale_line_trips_invariant(column: str, delta: int) -> None:
    """Deterministic negative control: mutating any persisted sale_line field trips check_refund_bounds."""
    machine = CoreLedgerStateMachine()
    try:
        sale_id = machine.save_product_sale([("mug", 2)], "cash", 50, 0)
        assert isinstance(sale_id, int)
        machine.check_refund_bounds()

        # Drop the append-only guard on the test DB to simulate a persistence bug in sale_line.
        # Temporarily suspend foreign_keys strictly around the synthetic corruption UPDATE so
        # dependent companion snapshot rows (FOREIGN KEY (sale_id, position)) do not block
        # injecting the corrupted sale_line.position tested by check_refund_bounds().
        machine.store.db.execute("DROP TRIGGER sale_line_no_update")
        machine.store.db.execute("PRAGMA foreign_keys = OFF")
        try:
            machine.store.db.execute(
                f"UPDATE sale_line SET {column} = {column} + ? WHERE sale_id = ? AND position = 0",
                (delta, sale_id),
            )
            machine.store.db.commit()
        finally:
            machine.store.db.execute("PRAGMA foreign_keys = ON")

        with pytest.raises(AssertionError):
            machine.check_refund_bounds()
    finally:
        machine.teardown()


@pytest.mark.parametrize(
    ("column", "corrupted_value"),
    [
        ("product_key", "apple"),
        ("gift_card_code", "GC-9999-0000"),
        ("gift_card_code", ""),
    ],
)
def test_negative_control_corrupted_sale_line_identity_trips_invariant(column: str, corrupted_value: str) -> None:
    """Deterministic negative control: mutating persisted sale_line identities trips check_refund_bounds."""
    machine = CoreLedgerStateMachine()
    try:
        if column == "product_key":
            sale_id = machine.save_product_sale([("mug", 2)], "cash", 50, 0)
        else:
            sale_id = machine.save_sale_issuing_gift_card(2000, False, "apple", "cash", 0)
        assert isinstance(sale_id, int)
        machine.check_refund_bounds()

        # Drop the append-only guard on the test DB to simulate a persisted identity bug in sale_line.
        machine.store.db.execute("DROP TRIGGER sale_line_no_update")
        machine.store.db.execute(
            f"UPDATE sale_line SET {column} = ? WHERE sale_id = ? AND position = 0",
            (corrupted_value, sale_id),
        )
        machine.store.db.commit()

        with pytest.raises(AssertionError):
            machine.check_refund_bounds()
    finally:
        machine.teardown()


def test_negative_control_extra_sale_receipt_trips_invariant() -> None:
    """Deterministic negative control: an unshadowed extra sale row trips check_refund_bounds."""
    machine = CoreLedgerStateMachine()
    try:
        machine.save_product_sale([("apple", 1)], "cash", 50, 0)
        machine.check_refund_bounds()

        # Persist an extra sale directly to the store without recording it in the shadow model.
        extra_sale = machine._new_sale()
        extra_sale.add(PRODUCT_BY_KEY["loaf"], ONE)
        _settle_cash(extra_sale, 0)
        machine.store.save_sale("chk-extra-unshadowed", CLERK, extra_sale)

        with pytest.raises(AssertionError):
            machine.check_refund_bounds()
    finally:
        machine.teardown()


def test_negative_control_extra_refund_receipt_trips_invariant() -> None:
    """Deterministic negative control: an unshadowed extra refund row trips check_refund_bounds."""
    machine = CoreLedgerStateMachine()
    try:
        sale_id = machine.save_product_sale([("mug", 2)], "cash", 50, 0)
        assert isinstance(sale_id, int)
        machine.check_refund_bounds()

        # Persist an extra refund directly to the store without recording it in the shadow model.
        quotes = machine.store.quotes(sale_id, [ONE])
        assert quotes
        machine.store.save_refund("ref-extra-unshadowed", sale_id, CLERK, "Extra return", quotes[0])

        with pytest.raises(AssertionError):
            machine.check_refund_bounds()
    finally:
        machine.teardown()


def test_negative_control_corrupted_sale_cash_step_trips_invariant() -> None:
    """Deterministic negative control: mutating persisted sale.cash_step trips check_refund_bounds."""
    machine = CoreLedgerStateMachine()
    try:
        machine.set_cash_step(5)
        sale_id = machine.save_product_sale([("mug", 2)], "cash", 50, 0)
        assert isinstance(sale_id, int)
        machine.check_refund_bounds()

        machine.store.db.execute("DROP TRIGGER sale_no_update")
        machine.store.db.execute("UPDATE sale SET cash_step = ? WHERE id = ?", (10, sale_id))
        machine.store.db.commit()

        with pytest.raises(AssertionError):
            machine.check_refund_bounds()
    finally:
        machine.teardown()


def test_negative_control_corrupted_card_kind_trips_invariant() -> None:
    """Deterministic negative control: persisting a store credit as a gift card trips check_stored_value_trigger_parity."""
    machine = CoreLedgerStateMachine()
    try:
        sale_id = machine.save_product_sale([("mug", 2)], "cash", 50, 0)
        assert isinstance(sale_id, int)
        refund_result = machine.refund_sale(sale_id, 100, True, 0, "store_credit_new")
        assert len(refund_result.values) == 1
        assert len(machine.shadow.card_kinds) == 1
        sc_code = next(iter(machine.shadow.card_kinds))
        assert machine.shadow.card_kinds[sc_code] == KIND_STORE_CREDIT
        machine.check_stored_value_trigger_parity()

        # Drop the append-only guard on the test DB to simulate a store-credit-as-gift-card regression
        # while keeping balances identical.
        machine.store.db.execute("DROP TRIGGER stored_value_card_no_update")
        machine.store.db.execute("UPDATE stored_value_card SET kind = ? WHERE code = ?", (KIND_GIFT_CARD, sc_code))
        machine.store.db.commit()

        with pytest.raises(AssertionError):
            machine.check_stored_value_trigger_parity()
    finally:
        machine.teardown()


@pytest.mark.parametrize(
    "corruption",
    [
        "completed_drop_sale_id",
        "completed_drop_checkout",
        "completed_drop_both",
        "unfinished_attach_sale_id",
    ],
)
def test_negative_control_corrupted_redemption_association_trips_invariant(corruption: str) -> None:
    """Deterministic negative control: corrupting completed vs unfinished redemption associations trips parity."""
    machine = CoreLedgerStateMachine()
    try:
        machine.seed_initial_card(5000)
        code = next(iter(machine.shadow.card_balances))

        if corruption.startswith("completed_"):
            sale_id = machine._save_gift_card_funded_sale(code, [("mug", 1)], 100, "cash", 0)
            machine.check_stored_value_trigger_parity()

            # Drop the append-only guard to simulate dropping the completed sale/checkout association
            # while leaving card balances and totals identical.
            machine.store.db.execute("DROP TRIGGER stored_value_entry_no_update")
            if corruption == "completed_drop_sale_id":
                machine.store.db.execute(
                    "UPDATE stored_value_entry SET sale_id = NULL WHERE kind = 'redeem' AND sale_id = ?",
                    (sale_id,),
                )
            elif corruption == "completed_drop_checkout":
                machine.store.db.execute(
                    "UPDATE stored_value_entry SET checkout = '' WHERE kind = 'redeem' AND sale_id = ?",
                    (sale_id,),
                )
            else:
                machine.store.db.execute(
                    "UPDATE stored_value_entry SET sale_id = NULL, checkout = '' WHERE kind = 'redeem' AND sale_id = ?",
                    (sale_id,),
                )
            machine.store.db.commit()
        else:
            product_sale_id = machine.save_product_sale([("mug", 1)], "cash", 50, 0)
            assert isinstance(product_sale_id, int)
            unfinished_chk = machine._sv_redeem_unfinished(code, 50)
            assert unfinished_chk
            machine.check_stored_value_trigger_parity()

            # Simulate an unfinished hold falsely associated with a completed sale while balances stay identical.
            machine.store.db.execute("DROP TRIGGER stored_value_entry_no_update")
            machine.store.db.execute(
                "UPDATE stored_value_entry SET sale_id = ? WHERE kind = 'redeem' AND checkout = ?",
                (product_sale_id, unfinished_chk),
            )
            machine.store.db.commit()

        with pytest.raises(AssertionError):
            machine.check_stored_value_trigger_parity()
    finally:
        machine.teardown()


def test_sale_issued_gift_card_and_refund_credit_lifecycle() -> None:
    """Verify sale-issued gift cards and refund-created store credits are exercised through redemption and refunds."""
    machine = CoreLedgerStateMachine()
    try:
        # 1. Issue a gift card via a sale; its code enters shadow.card_balances for later rules.
        gc_sale_id = machine.save_sale_issuing_gift_card(2000, False, "apple", "cash", 0)
        assert isinstance(gc_sale_id, int)
        assert len(machine.shadow.card_balances) == 1
        gc_code = next(iter(machine.shadow.card_balances))
        assert machine.shadow.card_balances[gc_code] == 2000

        # 2. Redeem part of the sale-issued gift card in a subsequent sale.
        redemption_sale_id = machine._save_gift_card_funded_sale(gc_code, [("apple", 2)], 50, "cash", 0)
        assert machine.shadow.card_balances[gc_code] < 2000

        # 3. Attempting to refund the original gift-card-issuing sale while balance < loaded must be blocked.
        blocked_result = machine.refund_sale(gc_sale_id, 100, True, 0, "original")
        assert not blocked_result.values
        assert machine.shadow.sales[gc_sale_id].has_returnable

        # 4. Reload the card back above its issued amount, then refund the original gift-card-issuing sale.
        machine._save_sale_reloading_gift_card(gc_code, 2000, "Debit")
        gc_refund_result = machine.refund_sale(gc_sale_id, 100, True, 0, "original")
        assert len(gc_refund_result.values) == 1
        assert not machine.shadow.sales[gc_sale_id].has_returnable

        # 5. Refund the product sale to a brand-new store credit card, then redeem that store credit in a new sale.
        known_before = set(machine.shadow.card_balances)
        credit_refund_result = machine.refund_sale(redemption_sale_id, 100, True, 1, "store_credit_new")
        assert len(credit_refund_result.values) == 1
        new_credit_codes = set(machine.shadow.card_balances) - known_before
        assert len(new_credit_codes) == 1
        sc_code = next(iter(new_credit_codes))
        assert machine.shadow.card_balances[sc_code] > 0

        machine._save_gift_card_funded_sale(sc_code, [("loaf", 1)], 100, "cash", 0)

        machine.check_stored_value_trigger_parity()
        machine.check_stock_conservation()
        machine.check_refund_bounds()
        machine.check_day_totals_parity()
    finally:
        machine.teardown()


def test_unfinished_checkout_reversal_and_completed_sale_rejection() -> None:
    """Verify unfinished-checkout holds reverse cleanly while completed sales cannot be reversed."""
    machine = CoreLedgerStateMachine()
    try:
        machine.seed_initial_card(5000)
        code = next(iter(machine.shadow.card_balances))

        # 1. Completed gift-card sale persists its redemption linked to (sale_id, checkout),
        # does NOT create an unfinished hold, and cannot be reversed.
        bal_before_sale = machine.shadow.card_balances[code]
        completed_sale_id = machine._save_gift_card_funded_sale(code, [("mug", 1)], 100, "cash", 0)
        completed_sale = machine.shadow.sales[completed_sale_id]
        redeemed_on_sale = bal_before_sale - machine.shadow.card_balances[code]
        assert redeemed_on_sale > 0
        persisted_completed_rows = machine.store.db.execute(
            "SELECT sale_id, checkout, code, amount FROM stored_value_entry WHERE kind = 'redeem' AND sale_id = ?",
            (completed_sale_id,),
        ).fetchall()
        assert persisted_completed_rows == [(completed_sale_id, completed_sale.checkout, code, -redeemed_on_sale)]
        assert machine.store.stored_value.held(completed_sale.checkout, code) == redeemed_on_sale
        assert not machine.shadow.unfinished_holds
        machine.check_stored_value_trigger_parity()
        machine.reject_reversal_of_completed_sale(completed_sale_id)

        # 2. Unfinished checkout hold via sv_redeem persists with sale_id IS NULL and reverses cleanly.
        bal_before_hold = machine.shadow.card_balances[code]
        unfinished_chk = machine._sv_redeem_unfinished(code, 50)
        assert unfinished_chk
        assert (unfinished_chk, code) in machine.shadow.unfinished_holds
        persisted_unfinished_rows = machine.store.db.execute(
            "SELECT sale_id, checkout, code, amount FROM stored_value_entry WHERE kind = 'redeem' AND checkout = ?",
            (unfinished_chk,),
        ).fetchall()
        assert persisted_unfinished_rows == [
            (None, unfinished_chk, code, -machine.shadow.unfinished_holds[(unfinished_chk, code)])
        ]
        machine.check_stored_value_trigger_parity()
        machine._sv_reverse_unfinished(unfinished_chk, code, 100)
        assert not machine.shadow.unfinished_holds
        assert machine.shadow.card_balances[code] == bal_before_hold
        machine.check_stored_value_trigger_parity()

        # 3. Full public pending-checkout -> save_reversal path persists an unfinished hold (sale_id IS NULL)
        # and restores gift-card balance idempotently on reversal.
        pending_chk = machine._next_id("pend-chk")
        pending_sale = machine._new_sale()
        pending_sale.add(PRODUCT_BY_KEY["jar"], ONE)
        hold_amount = min(500, machine.shadow.card_balances[code])
        pending_sale.pay_gift_card(code, hold_amount, machine.shadow.card_balances[code])
        assert pending_sale.reversible
        machine.store.save_pending(pending_chk, CLERK, pending_sale)
        machine.shadow.record_card_redeem(code, hold_amount, unfinished_checkout=pending_chk)
        assert machine.store.stored_value.held(pending_chk, code) == hold_amount
        assert machine.store.stored_value.balance(code) == bal_before_hold - hold_amount
        machine.check_stored_value_trigger_parity()

        rev_req = machine._next_id("pend-rev")
        machine.store.save_reversal(rev_req, pending_chk, CLERK, ADMIN, pending_sale)
        machine.store.save_reversal(rev_req, pending_chk, CLERK, ADMIN, pending_sale)
        machine.shadow.record_card_reverse(code, hold_amount, unfinished_checkout=pending_chk)
        assert machine.store.stored_value.held(pending_chk, code) == 0
        assert machine.store.stored_value.balance(code) == bal_before_hold

        machine.check_stored_value_trigger_parity()
        machine.check_stock_conservation()
        machine.check_refund_bounds()
        machine.check_day_totals_parity()
    finally:
        machine.teardown()
