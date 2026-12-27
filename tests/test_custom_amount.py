"""Domain and storage tests for one-off custom amount sale lines."""

from __future__ import annotations

from pathlib import Path

import pytest

from napos.data.database import connect
from napos.data.keys import create_key
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.money import ONE, parse_decimal
from napos.domain.refunds import Method, SoldLine, Tender, plan_refund
from napos.domain.sale import CUSTOM_LABEL, MAX_CUSTOM, Product, Sale
from napos.domain.tax import NO_TAX, TaxRate, TaxSettings

VOUCHER = Method("Voucher", denomination=500, restricted=True, same_form=True)
METHODS = {VOUCHER.key: VOUCHER}
BREAD = Product("bread", "Bread", 650, "Food", stock=0, eligible=frozenset({"Voucher"}))
STANDARD = TaxRate("standard", "Standard", 1000)  # 10%
REDUCED = TaxRate("reduced", "Reduced", 500)  # 5%


def test_custom_amount_requires_positive_whole_cents() -> None:
    sale = Sale()
    for bad in (0, -1, -500):
        with pytest.raises(ValueError):
            sale.add_custom(bad)
    with pytest.raises(ValueError, match="more than"):
        sale.add_custom(MAX_CUSTOM + 1)
    assert sale.lines == [] and sale.add_custom(MAX_CUSTOM).gross == 100_000
    for bad_text in ("", "0.001", "1.234", "-2.00"):
        with pytest.raises(ValueError):
            parse_decimal(bad_text, 2)


def test_custom_amount_line_defaults_and_invariants() -> None:
    sale = Sale()
    first = sale.add_custom(1250)
    second = sale.add_custom(1250, "   ")
    named = sale.add_custom(750, "  Delivery   fee ")

    assert len(sale.lines) == 3  # custom lines never merge with each other
    assert first.product.name == CUSTOM_LABEL
    assert second.product.name == CUSTOM_LABEL
    assert named.product.name == "Delivery fee"
    for line in (first, second, named):
        assert line.custom
        assert line.product.key == ""
        assert line.product.unit == "each"
        assert line.quantity == ONE
        assert line.product.stock is None
        assert not line.product.eligible
        assert not line.typed_weight
    assert sale.in_basket("") == 0


def test_custom_amount_tax_modes_and_override() -> None:
    added = TaxSettings(enabled=True, included=False, rates=(STANDARD, REDUCED), default="standard")
    sale_added = Sale(tax=added)
    taxed = sale_added.add_custom(1000, "Service")  # default 10% added
    untaxed = sale_added.add_custom(1000, "Deposit", tax=NO_TAX)
    assert (taxed.tax_points, taxed.tax_included, taxed.tax, taxed.gross) == (1000, False, 100, 1100)
    assert (untaxed.tax_points, untaxed.tax_included, untaxed.tax, untaxed.gross) == (0, False, 0, 1000)
    assert (sale_added.tax_total, sale_added.total) == (100, 2100)

    included = TaxSettings(enabled=True, included=True, rates=(STANDARD, REDUCED), default="standard")
    sale_inc = Sale(tax=included)
    inc_line = sale_inc.add_custom(1100, "Misc")
    inc_none = sale_inc.add_custom(500, "Stamps", tax=NO_TAX)
    assert (inc_line.tax_points, inc_line.tax_included, inc_line.tax, inc_line.gross) == (1000, True, 100, 1100)
    assert (inc_none.tax_points, inc_none.tax_included, inc_none.tax, inc_none.gross) == (0, False, 0, 500)
    assert (sale_inc.tax_total, sale_inc.total) == (100, 1600)


def test_custom_amount_shares_proportional_sale_discounts() -> None:
    added = TaxSettings(enabled=True, included=False, rates=(STANDARD,), default="standard")
    sale = Sale(tax=added)
    sale.add(BREAD)  # 650
    sale.add_custom(350, "Gift wrap")  # 350 -> shelf total 1000
    sale.set_discount(Discount("10% off", points=1000))  # 100 off -> 65 and 35
    priced = sale.priced()
    assert [line.off for line in priced] == [65, 35]
    assert [line.total for line in priced] == [585, 315]
    assert [line.tax for line in priced] == [59, 32]
    assert sale.total == 585 + 59 + 315 + 32


def test_custom_amount_is_excluded_from_restricted_vouchers() -> None:
    sale = Sale(cash_step=5, methods=METHODS)
    sale.add_custom(1000, "Labour")
    assert sale.due_for("Voucher") == 0
    with pytest.raises(ValueError):
        sale.pay_other("Voucher", 500)

    sale.add(BREAD)  # 650 eligible
    assert sale.due_for("Voucher") == 650
    payment = sale.pay_other("Voucher", 1000)
    assert (payment.applied, payment.unused) == (650, 350)
    assert sale.due == 1000


def test_custom_amount_full_refund_in_domain() -> None:
    lines = [
        SoldLine(net=650, quantity=ONE, eligible=frozenset({"Voucher"})),
        SoldLine(net=1100, quantity=ONE, eligible=frozenset()),  # custom line: not eligible
    ]
    tenders = [
        Tender(VOUCHER, applied=500, vouchers=1, payment=0),
        Tender(Method("Cash"), applied=1250, payment=1),
    ]
    plan = plan_refund(lines, tenders, [0, ONE])
    assert plan.amount == 1100
    assert plan.line_amounts == (0, 1100)
    assert plan.choices[0].money == 1100
    assert plan.choices[0].vouchers == 0


def test_store_persists_custom_amount_and_full_refund_without_stock(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    store = Store(connect(tmp_path / "till.db", key))
    tax = TaxSettings(enabled=True, included=False, rates=(STANDARD,), default="standard")
    store.initialise([BREAD], tax)
    store.move_stock("bread", "received", 5000)

    sale = Sale(cash_step=1, tax=tax, methods=METHODS)
    sale.add(BREAD)  # 650 + 65 tax = 715
    sale.add_custom(1000, "Delivery")  # 1000 + 100 tax = 1100
    sale.pay_cash(2000)
    receipt = store.save_sale("c-custom", "Alex", sale)

    rows = store.db.execute(
        "SELECT product_key, name, price, unit, quantity, net, eligible, tax_points, tax, tax_included"
        " FROM sale_line WHERE sale_id = ? ORDER BY position",
        (receipt,),
    ).fetchall()
    assert rows[1] == ("", "Delivery", 1000, "each", ONE, 1100, "", 1000, 100, 0)
    assert store.stock("bread") == 4000
    assert store.db.execute("SELECT count(*) FROM stock_movement WHERE product_key = ''").fetchone()[0] == 0

    quote = store.quotes(receipt, [0, ONE], cash_step=1)[0]
    handover = store.save_refund("r-custom", receipt, "Alex", "Rang up wrong", quote, restock=frozenset({1}))
    assert handover.cash == 1100
    refund_tax = store.db.execute("SELECT tax FROM refund_line WHERE position = 1").fetchone()[0]
    assert refund_tax == 100
    assert store.db.execute("SELECT count(*) FROM stock_movement WHERE product_key = ''").fetchone()[0] == 0


def test_store_persists_custom_amount_passcode_setting(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    db_path = tmp_path / "till.db"
    store = Store(connect(db_path, key))
    assert store.custom_amount_passcode()  # on until the owner switches it off
    store.put_custom_amount_passcode(False)
    assert not store.custom_amount_passcode()
    store.db.close()

    reopened = Store(connect(db_path, key))
    assert not reopened.custom_amount_passcode()
    reopened.put_custom_amount_passcode(True)
    assert reopened.custom_amount_passcode()
    reopened.db.close()
