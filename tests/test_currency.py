"""Currency presets, formatting, precision locking, ESC/POS encoding, and UI flow tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from trial import wait_for_passcode

from napos import demo
from napos.__main__ import till_for
from napos.devices import escpos
from napos.domain.money import (
    CURRENCIES,
    DEFAULT_CURRENCY,
    active_currency,
    cash_step_label,
    currency_spec,
    denomination_text,
    format_entry,
    money,
    parse_decimal,
    set_active_currency,
)
from napos.domain.receipt import ReceiptLine, format_receipt, format_receipt_line, sample_receipt
from napos.domain.sale import Product
from napos.domain.shop import ShopProfile
from napos.services.day_close import denomination_lines, denomination_total, denominations_for
from napos.services.till import Till, open_trial
from napos.ui.controller import Controller


def _type_setup_code(controller: Controller, code: str) -> None:
    for digit in code:
        controller.setupKey(digit)
    controller.setupOk()
    wait_for_passcode(controller)


def _type_lock(controller: Controller, code: str) -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


# ----- Domain: CURRENCIES registry, formatting, parsing, denominations -----


def test_all_ten_currency_presets_defined_and_valid() -> None:
    expected = {"USD", "CAD", "EUR", "GBP", "AUD", "NZD", "JPY", "CHF", "MXN", "SEK"}
    assert set(CURRENCIES.keys()) == expected
    assert len(CURRENCIES) == 10
    for code, spec in CURRENCIES.items():
        assert spec.code == code
        assert spec.decimals in (0, 2)
        assert len(spec.quick_cash) == 5
        assert len(spec.gift_card_quick) == 4
        assert len(spec.denominations) >= 10
        assert spec.cash_steps == (1, 5, 10)
        assert currency_spec(code.lower()) is spec

    with pytest.raises(ValueError, match="unsupported currency"):
        currency_spec("ZZZ")


def test_money_formatting_for_prefix_suffix_and_zero_decimal_currencies() -> None:
    assert money(0, "USD") == "$0.00"
    assert money(1250, "USD") == "$12.50"
    assert money(-1250, "USD") == "-$12.50"
    assert money(123456, "USD") == "$1,234.56"

    assert money(1250, "EUR") == "€12.50"
    assert money(-350, "EUR") == "-€3.50"
    assert money(1250, "GBP") == "£12.50"
    assert money(1250, "CHF") == "CHF 12.50"
    assert money(-1250, "CHF") == "-CHF 12.50"
    assert money(1250, "SEK") == "12.50 kr"
    assert money(-1250, "SEK") == "-12.50 kr"

    assert money(0, "JPY") == "¥0"
    assert money(1250, "JPY") == "¥1,250"
    assert money(-500, "JPY") == "-¥500"

    # Active currency is used when currency argument is omitted.
    set_active_currency("EUR")
    assert active_currency().code == "EUR"
    assert money(999) == "€9.99"
    assert format_entry("12.5") == "€12.5"
    assert format_entry("") == "€0"

    set_active_currency("SEK")
    assert format_entry("45") == "45 kr"

    set_active_currency("JPY")
    assert money(1500) == "¥1,500"
    assert format_entry("500") == "¥500"


def test_parse_decimal_respects_zero_decimal_and_active_currency() -> None:
    set_active_currency("USD")
    assert parse_decimal("12.50") == 1250
    assert parse_decimal("12") == 1200

    set_active_currency("JPY")
    assert parse_decimal("1250") == 1250
    assert parse_decimal("0") == 0
    with pytest.raises(ValueError, match="decimal"):
        parse_decimal("12.5")
    with pytest.raises(ValueError, match="decimal"):
        parse_decimal("12.")
    # Explicit places=2 still parses percentages even under JPY.
    assert parse_decimal("8.25", 2) == 825


def test_cash_step_labels_and_denominations_per_currency() -> None:
    assert cash_step_label(1, "USD") == "Off (1¢)"
    assert cash_step_label(5, "USD") == "5¢"
    assert cash_step_label(10, "USD") == "10¢"

    assert cash_step_label(1, "GBP") == "Off (1p)"
    assert cash_step_label(5, "GBP") == "5p"

    assert cash_step_label(1, "JPY") == "Off (¥1)"
    assert cash_step_label(5, "JPY") == "¥5"
    assert cash_step_label(10, "JPY") == "¥10"

    assert cash_step_label(1, "SEK") == "Off (1 öre)"
    assert cash_step_label(5, "CHF") == "5 Rp"

    assert denomination_text(2000, "EUR") == "€20"
    assert denomination_text(50, "EUR") == "50c"
    assert denomination_text(50, "GBP") == "50p"
    assert denomination_text(1000, "JPY") == "¥1,000"
    assert denomination_text(500, "SEK") == "5 kr"

    set_active_currency("EUR")
    assert denominations_for() == CURRENCIES["EUR"].denominations
    assert denomination_total({2000: 2, 50: 3}) == 4150
    assert denomination_lines({2000: 2, 50: 3}) == [("€20", 2, 4000), ("50c", 3, 150)]

    set_active_currency("JPY")
    assert denomination_total({1000: 3, 500: 1}) == 3500
    assert denomination_lines({1000: 3, 500: 1}) == [("¥1,000", 3, 3000), ("¥500", 1, 500)]


# ----- ESC/POS alignment & codepage encoding -----


def test_escpos_layout_right_aligns_all_currency_presets() -> None:
    for code, spec in CURRENCIES.items():
        amount = money(1250, code)
        for text in (f"Coffee  {amount}", f"Total  {amount}"):
            laid = escpos.lay_out(text, 32, encoding=spec.escpos_codepage)
            assert len(laid) == 1
            assert len(laid[0]) == 32
            assert laid[0].startswith(("Coffee ", "Total "))
            assert not laid[0].endswith(" ")
        # Separator lines using middot must not be treated as amounts.
        header = escpos.lay_out("Receipt #42  ·  Alex", 32, encoding=spec.escpos_codepage)
        assert header == ["Receipt #42  ·  Alex"]


def test_escpos_receipt_selects_codepage_and_never_emits_question_mark() -> None:
    eur_lines = sample_receipt(ShopProfile(name="Café", currency_code="EUR", cash_step=1))
    eur_bytes = escpos.receipt(eur_lines, 32, currency="EUR")
    assert eur_bytes.startswith(escpos.RESET + escpos.TABLE_858)
    assert b"\xd5" in eur_bytes  # PC858 Euro sign
    assert b"?" not in eur_bytes

    gbp_lines = sample_receipt(ShopProfile(name="Tea Shop", currency_code="GBP", cash_step=1))
    gbp_bytes = escpos.receipt(gbp_lines, 32, currency="GBP")
    assert gbp_bytes.startswith(escpos.RESET + escpos.TABLE_858)
    assert b"\x9c" in gbp_bytes  # PC858/CP437 Pound sign
    assert b"?" not in gbp_bytes

    jpy_lines = sample_receipt(ShopProfile(name="Ramen", currency_code="JPY", cash_step=1))
    jpy_bytes = escpos.receipt(jpy_lines, 32, currency="JPY")
    assert jpy_bytes.startswith(escpos.RESET + escpos.TABLE_437)
    assert b"\x9d" in jpy_bytes  # CP437 Yen sign
    assert b"?" not in jpy_bytes

    # Fallback when encoding a glyph absent from CP437 (e.g. € on CP437) emits ASCII, never '?'.
    assert escpos.plain("Total  €12.50", encoding="cp437") == "Total  EUR 12.50"

    usd_lines = sample_receipt(ShopProfile(name="Bakery", currency_code="USD", cash_step=1))
    usd_bytes = escpos.receipt(usd_lines, 32, currency="USD")
    assert usd_bytes.startswith(escpos.RESET + escpos.TABLE_437)
    assert b"$" in usd_bytes


def test_format_receipt_uses_shop_currency() -> None:
    shop = ShopProfile(name="Boulangerie", currency_code="EUR", cash_step=1)
    item = format_receipt_line(ReceiptLine("Croissant", "", 1000, 0, 0, "", False, 350), currency="EUR")
    lines = format_receipt(
        shop,
        number=7,
        clerk="Marie",
        when="2026-12-27 10:00",
        lines=[item],
        total=350,
        payments=(("Cash", 500, ""),),
        change=150,
    )
    assert "Croissant  × 1  €3.50" in lines
    assert "Total  €3.50" in lines
    assert "Cash  €5.00" in lines
    assert "Change  €1.50" in lines


# ----- Persistence, legacy default, and precision lock -----


def test_legacy_database_without_shop_currency_defaults_to_usd(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.complete_setup("4821", shop=ShopProfile(name="Legacy Shop", cash_step=1))
    # Simulate an older till database that has no shop.currency row.
    till.store.db.execute("DELETE FROM setting WHERE name = 'shop.currency'")
    till.store.db.commit()
    till.close()

    reopened = till_for(["--trial", str(tmp_path)])
    assert isinstance(reopened, Till)
    assert reopened.shop_profile.currency_code == DEFAULT_CURRENCY
    assert active_currency().code == "USD"
    reopened.close()


def test_precision_lock_allows_same_decimal_switch_and_blocks_cross_decimal_after_product(tmp_path: Path) -> None:
    till = open_trial(tmp_path, [], demo.TAX, demo.people())
    till.complete_setup("4821", shop=ShopProfile(name="Shop", currency_code="USD", cash_step=1))
    assert not till.currency_precision_locked

    # Before any products or sales exist, switching 2-decimal <-> 0-decimal is allowed.
    till.set_shop_profile(ShopProfile(name="Shop", currency_code="JPY", cash_step=1))
    assert till.shop_profile.currency_code == "JPY"
    till.set_shop_profile(ShopProfile(name="Shop", currency_code="USD", cash_step=1))
    assert till.shop_profile.currency_code == "USD"

    # Once a product exists, precision is locked.
    till.put_product(Product(key="coffee", name="Coffee", price=350, category="Drinks"))
    assert till.currency_precision_locked

    # Same-decimal switch (USD -> EUR) is still allowed.
    till.set_shop_profile(ShopProfile(name="Shop", currency_code="EUR", cash_step=1))
    assert till.shop_profile.currency_code == "EUR"

    # Cross-decimal switch (EUR -> JPY) is rejected.
    with pytest.raises(ValueError, match="decimal places"):
        till.set_shop_profile(ShopProfile(name="Shop", currency_code="JPY", cash_step=1))
    assert till.shop_profile.currency_code == "EUR"
    till.close()


# ----- UI Flows: SetupScreen, ShopScreen, PayScreen, CloseScreen, 0-decimal JPY -----


def test_first_run_setup_currency_propagates_to_sell_pay_and_close(tmp_path: Path) -> None:
    till = open_trial(tmp_path, [], demo.TAX, demo.people())
    controller = Controller(till)
    assert controller.view["screen"] == "setup"
    assert controller.view["setup"]["currencyCode"] == "USD"

    # Pick EUR during setup via the currency picker modal.
    controller.openCurrencyPicker()
    assert controller.view["setup"]["currencyPicker"]["open"]
    controller.chooseCurrency("EUR")
    assert not controller.view["setup"]["currencyPicker"]["open"]
    assert controller.view["setup"]["currencyCode"] == "EUR"
    assert controller.view["setup"]["currencySummary"] == "EUR (€) · Euro · 2 decimals"
    step_labels = [s["label"] for s in controller.view["setup"]["cashSteps"]]
    assert step_labels == ["Off (1c)", "5c", "10c"]

    controller.setupToggleConfirm()
    _type_setup_code(controller, "4821")
    _type_setup_code(controller, "4821")
    assert controller.view["screen"] == "start"
    assert controller.view["currency"]["code"] == "EUR"
    assert controller.view["currency"]["zero"] == "€0.00"
    assert [q["label"] for q in controller.view["currency"]["quickCash"]] == ["€5", "€10", "€20", "€50", "€100"]

    # Sign in and verify custom amount, pay screen, and close denominations use EUR.
    controller.start("Alex")
    assert controller.view["screen"] == "sell"
    controller.openCustomAmount()
    _type_lock(controller, "4821")
    controller.key("4")
    controller.key(".")
    controller.key("5")
    controller.key("0")
    assert controller.view["currency"]["entry"] == "€4.50"
    controller.acceptCustomAmount()
    controller.go("pay")
    assert controller.view["pay"]["due"] == "€4.50"
    controller.quickCash(500)
    assert controller.view["pay"]["received"] == "€5.00"
    assert controller.view["pay"]["change"] == "€0.50"
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    assert controller.view["saved"]["change"] == "€0.50"

    # Close screen denominations use EUR bills and coins.
    controller.newSale()
    controller.go("close")
    if controller.view["lock"].get("title"):
        _type_lock(controller, "4821")
    controller.setCloseMode("denominations")
    labels = [d["label"] for d in controller.view["close"]["denominations"]]
    assert "€20" in labels
    assert "50c" in labels
    till.close()


def test_shop_screen_currency_switching_and_jpy_zero_decimal_keypad(tmp_path: Path) -> None:
    till = open_trial(tmp_path, [], demo.TAX, demo.people())
    till.complete_setup("4821", shop=ShopProfile(name="Tokyo Tea", currency_code="JPY", cash_step=1))
    controller = Controller(till)
    controller.start("Alex")

    assert controller.view["currency"]["code"] == "JPY"
    assert not controller.view["currency"]["allowDecimal"]
    assert controller.view["currency"]["zero"] == "¥0"
    assert [q["label"] for q in controller.view["currency"]["quickCash"]] == [
        "¥1,000",
        "¥2,000",
        "¥5,000",
        "¥10,000",
        "¥20,000",
    ]

    # Typing '.' on a money keypad under JPY is ignored.
    controller.openCustomAmount()
    _type_lock(controller, "4821")
    controller.key("5")
    controller.key("0")
    controller.key(".")
    controller.key("0")
    assert controller.view["entry"] == "500"
    assert controller.view["currency"]["entry"] == "¥500"
    controller.acceptCustomAmount()
    assert controller.view["total"] == "¥500"

    # Complete sale so precision lock engages.
    controller.go("pay")
    controller.quickCash(1000)
    assert controller.view["pay"]["change"] == "¥500"
    controller.acceptCash()

    # Open Shop & receipts screen (admin-gated) and verify precision lock blocks EUR (2-decimal).
    controller.go("shop")
    _type_lock(controller, "4821")
    assert controller.view["screen"] == "shop"
    shop_view = controller.view["shopSettings"]
    assert shop_view["currencyCode"] == "JPY"
    assert shop_view["currencyPrecisionLocked"]
    assert "¥" in shop_view["preview"]

    controller.chooseCurrency("EUR")
    assert controller.view["shopSettings"]["currencyCode"] == "JPY"
    assert "decimal" in controller.view["message"].lower()
    till.close()
