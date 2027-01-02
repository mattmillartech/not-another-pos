"""Currency presets, formatting, precision locking, ESC/POS encoding, and UI flow tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from trial import wait_for_passcode

from napos import demo
from napos.__main__ import till_for
from napos.data.store import DRAWER_COUNT_SETTING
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
        assert spec.cash_steps[0] == 1
        assert min(spec.denominations) in spec.cash_steps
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
    assert cash_step_label(50, "SEK") == "50 öre"
    assert cash_step_label(100, "SEK") == "1 kr"
    assert cash_step_label(1, "MXN") == "Off (1¢)"
    assert cash_step_label(50, "MXN") == "50¢"
    assert cash_step_label(100, "MXN") == "MX$1"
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


def test_escpos_gift_receipt_lines_not_right_aligned_across_currencies() -> None:
    """Gift receipt quantity/weight lines must stay left-aligned while monetary lines right-align."""
    gift_lines = (
        "Bread loaf  \u00d7 2",
        "Bread loaf  \u00d7 2 (1 dozen)",
        "Apples  1.500 kg",
        "Loose tea  500 g",
        "Apples  1.5 kg \u00b7 Typed",
        "Tax-exempt  Resale (EX-77)",
    )
    for code in ("USD", "EUR", "GBP", "JPY"):
        spec = currency_spec(code)
        for line in gift_lines:
            laid = escpos.lay_out(line, 40, encoding=spec.escpos_codepage)
            assert laid == [escpos.plain(line, encoding=spec.escpos_codepage)], (code, line, laid)
            assert len(laid[0]) < 40, (code, line, laid)

        # Genuine monetary lines still right-align cleanly to column 40.
        for label, amount in (
            ("Total", money(1250, spec)),
            ("Cash", money(2000, spec)),
            ("Cash rounding", money(-5, spec)),
            ("Card  Sales " + money(1250, spec), "Ref " + money(0, spec)),
            ("Difference", f"{money(50, spec)} over"),
        ):
            laid = escpos.lay_out(f"{label}  {amount}", 40, encoding=spec.escpos_codepage)
            assert laid[-1].endswith(escpos.plain(amount, encoding=spec.escpos_codepage))
            assert len(laid[-1]) == 40


def test_worker_thread_receipt_print_uses_captured_currency(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutating global active currency after dispatch must not alter an in-flight ESC/POS print job."""
    import threading

    from PySide6.QtTest import QTest

    from napos.devices.printer import EscposPrinter

    assert qt_app
    entered = threading.Event()
    release = threading.Event()
    sent: list[bytes] = []

    class SinkTransport:
        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            sent.append(data)

    real_receipt = escpos.receipt

    def gated_receipt(*args: object, **kwargs: object) -> bytes:
        entered.set()
        assert release.wait(timeout=5.0)
        return real_receipt(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(escpos, "receipt", gated_receipt)

    printer = EscposPrinter(SinkTransport(), 42)
    controller = Controller(printer=printer)
    try:
        controller.till.set_shop_profile(ShopProfile(name="Euro Cafe", currency_code="EUR"))
        assert active_currency().code == "EUR"

        # Capture EUR on the main thread when dispatching _print_receipt.
        controller._print_receipt(
            printer,
            controller._printer_gate(),
            ("Euro Cafe", f"Total  {money(1250, 'EUR')}"),
            "42",
            reprint=False,
        )
        assert entered.wait(timeout=3.0)

        # Flip global active currency to USD BEFORE escpos.receipt() executes on the worker thread.
        set_active_currency("USD")
        assert active_currency().code == "USD"
        release.set()

        elapsed = 0
        while not sent and elapsed < 3000:
            QTest.qWait(20)
            elapsed += 20
        assert len(sent) == 1
        # Must have encoded with EUR's PC858 table and Euro sign (0xD5), not USD's PC437.
        assert sent[0].startswith(escpos.RESET + escpos.TABLE_858)
        assert "\u20ac12.50".encode("cp858") in sent[0]
    finally:
        release.set()
        controller.close()


def test_currency_switch_reconciles_persisted_drawer_count(qt_app: QGuiApplication, tmp_path: Path) -> None:
    """Switching currency clears persisted open-day drawer_count and resets denomination maps cleanly."""
    assert qt_app
    till = open_trial(tmp_path / "till", [], demo.TAX, demo.people())
    till.complete_setup("4821", shop=ShopProfile(name="Corner Shop", currency_code="USD"))
    controller = Controller(till)
    try:
        # Unlock and save a USD denomination count including 25c quarters.
        controller.go("close")
        _type_lock(controller, "4821")
        assert controller.view["screen"] == "close"
        controller.setCloseMode("denominations")
        controller.stepDenomination(10000, 1)
        controller.stepDenomination(25, 4)
        controller.saveCount()

        saved_before = till.drawer_count()
        assert saved_before is not None
        assert saved_before.counted == 10100
        assert saved_before.denominations == {10000: 1, 25: 4}

        # Switch currency from USD -> EUR in Shop & receipts.
        controller.go("shop")
        controller.chooseCurrency("EUR")
        assert till.shop_profile.currency_code == "EUR"

        # Persisted drawer_count and in-memory day_close/denomination state are reconciled.
        assert till.drawer_count() is None
        assert controller._day_close.counted is None
        assert controller._day_close.denominations is None
        assert tuple(controller._close_denominations) == denominations_for("EUR")
        assert 25 not in controller._close_denominations
        assert all(qty == 0 for qty in controller._close_denominations.values())
        assert controller._closing_ctrl.close_saved_counts == controller._close_denominations

        # Restarting a fresh Controller against the same database sees no stale USD count.
        restarted = Controller(till)
        try:
            assert restarted._day_close.counted is None
            assert restarted._day_close.denominations is None
            assert tuple(restarted._close_denominations) == denominations_for("EUR")
            assert all(qty == 0 for qty in restarted._close_denominations.values())
        finally:
            restarted.close()
    finally:
        controller.close()
        till.close()


def test_currency_switch_and_drawer_count_clear_are_atomic_across_failure_and_reopen(
    qt_app: QGuiApplication, tmp_path: Path
) -> None:
    """A failure during drawer-count invalidation rolls back the currency change so disk state stays consistent."""
    assert qt_app
    till_dir = tmp_path / "till"
    till = open_trial(till_dir, [], demo.TAX, demo.people())
    till.complete_setup("4821", shop=ShopProfile(name="Corner Shop", currency_code="USD"))
    controller = Controller(till)
    try:
        # Save an open-day USD drawer count including 25c quarters.
        controller.go("close")
        _type_lock(controller, "4821")
        assert controller.view["screen"] == "close"
        controller.setCloseMode("denominations")
        controller.stepDenomination(10000, 1)
        controller.stepDenomination(25, 4)
        controller.saveCount()

        saved_before = till.drawer_count()
        assert saved_before is not None
        assert saved_before.counted == 10100
        assert saved_before.denominations == {10000: 1, 25: 4}

        # Non-currency shop edits preserve the persisted drawer count.
        controller.go("shop")
        assert controller._save_shop_profile(ShopProfile(name="Corner Market", currency_code="USD")) == ""
        assert till.shop_profile.name == "Corner Market"
        assert till.drawer_count() == saved_before

        # Deterministically abort the drawer-count DELETE after shop.currency = 'EUR' has run inside the transaction.
        till.store.db.execute(
            f"""
            CREATE TEMP TRIGGER fail_drawer_count_delete
            BEFORE DELETE ON setting
            WHEN OLD.name = '{DRAWER_COUNT_SETTING}'
            BEGIN
                SELECT RAISE(ABORT, 'simulated drawer count delete failure');
            END
            """
        )

        controller.chooseCurrency("EUR")

        # Failure rolls back the entire transaction: old currency and old drawer count remain intact.
        assert "Not saved:" in controller.view["message"]
        assert till.shop_profile.currency_code == "USD"
        assert active_currency().code == "USD"
        assert till.store.shop_profile().currency_code == "USD"
        assert till.drawer_count() == saved_before
        assert controller._day_close.counted == 10100
        assert controller._day_close.denominations == {10000: 1, 25: 4}
        assert tuple(controller._close_denominations) == denominations_for("USD")
    finally:
        controller.close()
        till.close()

    # Reopen the encrypted till from disk after the failed switch: consistent USD + USD drawer count.
    reopened = open_trial(till_dir, [], demo.TAX, demo.people())
    reopened_controller = Controller(reopened)
    try:
        assert reopened.shop_profile.currency_code == "USD"
        assert active_currency().code == "USD"
        reopened_count = reopened.drawer_count()
        assert reopened_count == saved_before
        assert reopened_controller._day_close.counted == 10100
        assert reopened_controller._day_close.denominations == {10000: 1, 25: 4}

        # Now perform the currency switch without the fault: currency update and drawer-count clear commit atomically.
        reopened_controller.go("shop")
        _type_lock(reopened_controller, "4821")
        assert reopened_controller.view["screen"] == "shop"
        reopened_controller.chooseCurrency("EUR")
        assert reopened_controller.view["message"] == ""
        assert reopened.shop_profile.currency_code == "EUR"
        assert active_currency().code == "EUR"
        assert reopened.drawer_count() is None
        assert reopened_controller._day_close.counted is None
        assert reopened_controller._day_close.denominations is None
        assert tuple(reopened_controller._close_denominations) == denominations_for("EUR")
    finally:
        reopened_controller.close()
        reopened.close()

    # Reopen from disk again: EUR and cleared drawer count both survived reopen cleanly.
    final_till = open_trial(till_dir, [], demo.TAX, demo.people())
    final_controller = Controller(final_till)
    try:
        assert final_till.shop_profile.currency_code == "EUR"
        assert active_currency().code == "EUR"
        assert final_till.drawer_count() is None
        assert final_controller._day_close.counted is None
        assert final_controller._day_close.denominations is None
        assert tuple(final_controller._close_denominations) == denominations_for("EUR")
        assert all(qty == 0 for qty in final_controller._close_denominations.values())
    finally:
        final_controller.close()
        final_till.close()


def test_historical_sale_and_refund_receipts_preserve_transaction_currency_across_switch(tmp_path: Path) -> None:
    """Reprinting a USD sale or refund after switching to EUR keeps USD formatting and codepage."""
    from napos.domain.sale import ONE, Sale
    from napos.ui.devices import build_saved_receipt

    till_dir = tmp_path / "hist_currency"
    till = open_trial(till_dir, [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Harbor Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 650, "Bakery")
        till.put_product(loaf)

        # Record a USD sale and partial refund.
        sale1 = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale1.add(loaf, 2 * ONE)
        sale1.pay_cash(1500)
        sale1_id = till.complete("chk-usd-1", "Alex", sale1)

        quote1 = till.store.quotes(sale1_id, [ONE])[0]
        till.store.save_refund("ref-usd-1", sale1_id, "Alex", "damaged", quote1)
        refund1_id = till.store.sale_refund_ids(sale1_id)[0]

        saved_sale1 = till.sale_receipt(sale1_id)
        saved_refund1 = till.refund_receipt(refund1_id)
        assert saved_sale1.currency_code == "USD"
        assert saved_refund1.currency_code == "USD"

        # Reconcile and close the USD day at zero before switching to EUR.
        till.store.save_drawer_event("drop-usd-1", "cash_drop", 650, "Alex", "end of day drop", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)

        # Switch shop currency from USD to EUR (same 2-decimal precision).
        till.set_shop_profile(ShopProfile(name="Harbor Shop", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        # Historical USD sale and refund receipts must still render in USD, not EUR.
        reprinted_sale1 = build_saved_receipt(
            till.shop_profile,
            till.sale_receipt(sale1_id),
            method_name=controller._method_name,
            trial=False,
        )
        sale1_text = "\n".join(reprinted_sale1)
        assert "$13.00" in sale1_text
        assert "$15.00" in sale1_text
        assert "€" not in sale1_text

        reprinted_refund1 = controller._refund_receipt_for_saved(till.refund_receipt(refund1_id))
        refund1_text = "\n".join(reprinted_refund1)
        assert "$6.50" in refund1_text
        assert "€" not in refund1_text

        # A new sale and refund after the switch record and render in EUR.
        sale2 = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale2.add(loaf, ONE)
        sale2.pay_cash(1000)
        sale2_id = till.complete("chk-eur-2", "Alex", sale2)

        quote2 = till.store.quotes(sale2_id, [ONE])[0]
        till.store.save_refund("ref-eur-2", sale2_id, "Alex", "returned", quote2)
        refund2_id = till.store.sale_refund_ids(sale2_id)[0]

        saved_sale2 = till.sale_receipt(sale2_id)
        saved_refund2 = till.refund_receipt(refund2_id)
        assert saved_sale2.currency_code == "EUR"
        assert saved_refund2.currency_code == "EUR"

        sale2_text = "\n".join(
            build_saved_receipt(till.shop_profile, saved_sale2, method_name=controller._method_name, trial=False)
        )
        assert "€6.50" in sale2_text
        assert "$" not in sale2_text

        refund2_text = "\n".join(controller._refund_receipt_for_saved(saved_refund2))
        assert "€6.50" in refund2_text
        assert "$" not in refund2_text
    finally:
        controller.close()
        till.close()


def test_migration_49_backfills_legacy_sale_and_refund_currency_and_enforces_immutability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrading from pre-migration-49 backfills USD on legacy rows and protects currency tables from mutation."""
    from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

    from napos.data import database
    from napos.data.database import MIGRATIONS, connect
    from napos.data.store import Store
    from napos.domain.sale import ONE, Sale

    key = bytes(range(32))
    db_path = tmp_path / "legacy.db"
    version_48 = next(i for i, sql in enumerate(MIGRATIONS) if "CREATE TABLE sale_currency" in sql)

    # Create a pre-migration-49 database with a legacy sale and refund (no shop.currency setting).
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:version_48])
        db = connect(db_path, key)
        try:
            store = Store(db)
            soap = Product("soap", "Soap", 500, "Goods")
            store.put_product(soap)
            sale = Sale()
            sale.add(soap, ONE)
            sale.pay_cash(500)
            sale_id = store.save_sale("legacy-1", "Alex", sale)
            quote = store.quotes(sale_id, [ONE])[0]
            store.save_refund("legacy-ref-1", sale_id, "Alex", "damaged", quote)
            refund_id = store.sale_refund_ids(sale_id)[0]
        finally:
            db.close()

    # Reopen with latest migrations: legacy sale/refund inherit USD and are immutable.
    upgraded = connect(db_path, key)
    try:
        store = Store(upgraded)
        assert store.sale_receipt(sale_id).currency_code == "USD"
        assert store.refund_receipt(refund_id).currency_code == "USD"

        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE sale_currency SET currency = 'EUR'")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("DELETE FROM sale_currency")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("INSERT OR REPLACE INTO sale_currency (sale_id, currency) VALUES (?, 'EUR')", (sale_id,))

        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE refund_currency SET currency = 'EUR'")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("DELETE FROM refund_currency")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute(
                "INSERT OR REPLACE INTO refund_currency (refund_id, currency) VALUES (?, 'EUR')", (refund_id,)
            )
    finally:
        upgraded.close()


def test_precision_lock_blocks_switch_when_cash_movement_payout_or_day_close_exists(tmp_path: Path) -> None:
    """Decimal precision changes are locked once cash movements, payouts, or day closes exist — not only sales/products."""
    from napos.data.payouts import PayoutStore
    from napos.domain.payouts import Order, Payee, PayeeKind

    # 1. Cash drawer movement (float_top_up) locks precision; zero-amount no_sale does not.
    till_cash = open_trial(tmp_path / "cash_move", [], demo.TAX, demo.people())
    try:
        till_cash.complete_setup("4821", shop=ShopProfile(name="Shop", currency_code="USD", cash_step=1))
        assert till_cash.currency_precision_locked is False

        till_cash.store.save_drawer_event("ns-1", "no_sale", 0, "Alex", "check tray", "Alex")
        assert till_cash.currency_precision_locked is False

        till_cash.store.save_drawer_event("top-1", "float_top_up", 5000, "Alex", "opening change", "Alex")
        assert till_cash.currency_precision_locked is True
        with pytest.raises(ValueError, match="locked"):
            till_cash.set_shop_profile(ShopProfile(name="Shop", currency_code="JPY", cash_step=1))
        # Drop the cash and close the day at zero so a same-precision switch is allowed.
        till_cash.store.save_drawer_event("drop-1", "cash_drop", 5000, "Alex", "close out", "Alex")
        till_cash.store.close_day("Admin", till_cash.store.day_totals(), 0, 0)
        till_cash.set_shop_profile(ShopProfile(name="Shop", currency_code="EUR", cash_step=1))
        assert till_cash.shop_profile.currency_code == "EUR"
    finally:
        till_cash.close()

    # 2. Payout locks precision even with zero products/sales.
    till_payout = open_trial(tmp_path / "payout_only", [], demo.TAX, demo.people())
    try:
        till_payout.complete_setup("4821", shop=ShopProfile(name="Shop", currency_code="USD", cash_step=1))
        assert till_payout.currency_precision_locked is False
        payouts = PayoutStore(till_payout.store)
        kind_id = payouts.put_kind(PayeeKind(0, "Supplier", False))
        payee_id = payouts.put_payee(Payee(0, kind_id, "Local Farm"))
        order = Order(
            payee_id=payee_id,
            rate=None,
            unit="",
            quantity=None,
            amount=1500,
            source="cash",
            note="supplies",
            receipts=(),
            received=(),
        )
        payouts.save("pay-lock-1", order, 1500, "Alex", "Admin")
        assert till_payout.currency_precision_locked is True
        with pytest.raises(ValueError, match="locked"):
            till_payout.set_shop_profile(ShopProfile(name="Shop", currency_code="JPY", cash_step=1))
    finally:
        till_payout.close()

    # 3. Day close (persisted opening float for next day) locks precision even with zero products/sales.
    till_close = open_trial(tmp_path / "day_close_only", [], demo.TAX, demo.people())
    try:
        till_close.complete_setup("4821", shop=ShopProfile(name="Shop", currency_code="USD", cash_step=1))
        assert till_close.currency_precision_locked is False
        day = till_close.store.day_totals()
        till_close.store.close_day("Admin", day, 0, 10000)
        assert till_close.currency_precision_locked is True
        with pytest.raises(ValueError, match="locked"):
            till_close.set_shop_profile(ShopProfile(name="Shop", currency_code="JPY", cash_step=1))
    finally:
        till_close.close()


def test_save_pack_in_jpy_preserves_whole_unit_entry_and_allows_resave(tmp_path: Path) -> None:
    """Saving a pack in JPY keeps the pack price formatted as whole yen (not '28.00') so editor stays clean."""
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app is not None

    till = open_trial(tmp_path / "jpy_pack", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Kyoto Tea", currency_code="JPY", cash_step=1))
        till.put_product(Product("tea", "Green Tea", 500, "Drinks"))
        controller.go("admin")
        _type_lock(controller, "4821")
        controller.pick("tea")
        controller.editSelling()

        controller._pack_name = "Case"
        controller.pickPackField("size")
        controller._entry = "6"
        controller.pickPackField("price")
        controller._entry = "2800"
        controller.savePack()

        assert till.products["tea"].pack_name == "Case"
        assert till.products["tea"].pack_size == 6
        assert till.products["tea"].pack_price == 2800
        assert controller._pack_price == "2800"
        assert controller._entry == "2800"
        assert controller._pack_dirty(till.products["tea"]) is False

        # Saving again succeeds cleanly without rejecting a decimal string.
        controller.savePack()
        assert controller._pack_price == "2800"
        assert "Saved: 6 a Case for ¥2,800" in controller._pack_notice
    finally:
        controller.close()
        till.close()


def test_sek_and_mxn_cash_rounding_steps_persist_and_validate(tmp_path: Path) -> None:
    """SEK (100-unit min denom) and MXN (50-unit min denom) support, validate, and persist matching rounding steps."""
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app is not None

    assert CURRENCIES["SEK"].cash_steps == (1, 50, 100)
    assert CURRENCIES["MXN"].cash_steps == (1, 50, 100)

    # Validation rejects steps outside the currency's supported cash_steps.
    with pytest.raises(ValueError, match="cash rounding step"):
        ShopProfile(name="Shop", currency_code="USD", cash_step=50).check()
    with pytest.raises(ValueError, match="cash rounding step"):
        ShopProfile(name="Shop", currency_code="SEK", cash_step=5).check()

    # SEK 1 kr (100 öre) rounding persists across reopen and works in ShopController.
    sek_dir = tmp_path / "sek_step"
    till = open_trial(sek_dir, [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Fika", currency_code="SEK", cash_step=100))
        assert till.shop_profile.cash_step == 100
        controller.go("shop")
        _type_lock(controller, "4821")
        # Invalid step for SEK (e.g. 5) is ignored.
        controller.setCashStep(5)
        assert till.shop_profile.cash_step == 100
        # Valid step for SEK (50) is saved.
        controller.setCashStep(50)
        assert till.shop_profile.cash_step == 50
        controller.setCashStep(100)
        assert till.shop_profile.cash_step == 100
    finally:
        controller.close()
        till.close()

    reopened = open_trial(sek_dir, [], demo.TAX, demo.people())
    try:
        assert reopened.shop_profile.currency_code == "SEK"
        assert reopened.shop_profile.cash_step == 100
    finally:
        reopened.close()

    # MXN 50¢ rounding persists across reopen.
    mxn_dir = tmp_path / "mxn_step"
    mxn_till = open_trial(mxn_dir, [], demo.TAX, demo.people())
    try:
        mxn_till.complete_setup("4821", shop=ShopProfile(name="Tienda", currency_code="MXN", cash_step=50))
        assert mxn_till.shop_profile.cash_step == 50
    finally:
        mxn_till.close()

    mxn_reopened = open_trial(mxn_dir, [], demo.TAX, demo.people())
    try:
        assert mxn_reopened.shop_profile.currency_code == "MXN"
        assert mxn_reopened.shop_profile.cash_step == 50
    finally:
        mxn_reopened.close()


# ----- Follow-up review regressions (findings 1-7) -----


def test_precision_change_blocked_while_active_sale_has_monetary_amounts(tmp_path: Path) -> None:
    """Finding 1: Precision switches are blocked while an unsaved active sale holds monetary amounts."""
    till = open_trial(tmp_path / "active_sale_lock", [], demo.TAX, demo.people())
    till.complete_setup("4821", shop=ShopProfile(name="Fresh Shop", currency_code="USD", cash_step=1))
    controller = Controller(till)
    try:
        controller.start("Alex")
        assert not till.currency_precision_locked

        # Ring up an unsaved custom amount ($5.00).
        controller.openCustomAmount()
        _type_lock(controller, "4821")
        for d in "5.00":
            controller.key(d)
        controller.acceptCustomAmount()
        assert controller.view["total"] == "$5.00"

        # Open Shop & receipts: precision switch to JPY must be blocked and reflected in the picker.
        controller.go("shop")
        if controller.view["lock"].get("title"):
            _type_lock(controller, "4821")
        shop_view = controller.view["shopSettings"]
        assert shop_view["currencyPrecisionLocked"] is True
        controller.openCurrencyPicker()
        picker = controller.view["shopSettings"]["currencyPicker"]
        assert picker["locked"] is True
        assert "active sale" in picker["lockNote"].lower()
        jpy_opt = next(opt for opt in picker["choices"] if opt["code"] == "JPY")
        assert jpy_opt["enabled"] is False

        controller.chooseCurrency("JPY")
        assert till.shop_profile.currency_code == "USD"
        assert "active sale" in controller.view["message"].lower()

        # Clear the unsaved sale; precision switch to JPY is now allowed.
        controller.go("sell")
        controller.newSale()
        assert controller.view["total"] == "$0.00"
        controller.go("shop")
        if controller.view["lock"].get("title"):
            _type_lock(controller, "4821")
        assert controller.view["shopSettings"]["currencyPrecisionLocked"] is False
        controller.chooseCurrency("JPY")
        assert till.shop_profile.currency_code == "JPY"
        assert active_currency().code == "JPY"
    finally:
        controller.close()
        till.close()


def test_precision_lock_includes_configured_clerk_payout_limits(tmp_path: Path) -> None:
    """Finding 2: Non-zero shared or individual clerk payout limits lock currency precision."""
    till = open_trial(tmp_path / "payout_limits_lock", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Limits Shop", currency_code="USD", cash_step=1))
        assert till.currency_precision_locked is False

        # Zero limits do not lock precision.
        till.store.put_settings({"payouts.clerk_limit": "0", "payouts.clerk_daily": "0", "payouts.clerk_own": "{}"})
        assert till.currency_precision_locked is False

        # Shared per-payout limit locks precision.
        till.store.put_setting("payouts.clerk_limit", "2500")
        assert till.currency_precision_locked is True
        with pytest.raises(ValueError, match="locked"):
            till.set_shop_profile(ShopProfile(name="Limits Shop", currency_code="JPY", cash_step=1))

        # Shared daily limit locks precision.
        till.store.put_settings({"payouts.clerk_limit": "0", "payouts.clerk_daily": "5000"})
        assert till.currency_precision_locked is True

        # Per-clerk override limit locks precision.
        till.store.put_settings(
            {
                "payouts.clerk_daily": "0",
                "payouts.clerk_own": '{"Alex": [1000, 0]}',
            }
        )
        assert till.currency_precision_locked is True

        # Clearing per-clerk override to zero unlocks precision again.
        till.store.put_setting("payouts.clerk_own", '{"Alex": [0, 0]}')
        assert till.currency_precision_locked is False
        till.set_shop_profile(ShopProfile(name="Limits Shop", currency_code="JPY", cash_step=1))
        assert till.shop_profile.currency_code == "JPY"
    finally:
        till.close()


def test_refund_desk_preserves_original_sale_currency_across_currency_switch(tmp_path: Path) -> None:
    """Finding 3: Refund quote, review, confirmation, and completion keep the original sale's currency."""
    from napos.domain.sale import ONE, Sale
    from napos.services.refunds import RefundDesk

    till = open_trial(tmp_path / "refund_currency", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Harbor Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 650, "Bakery")
        till.put_product(loaf)

        # Complete a USD card sale, close the day at 0, and switch shop currency to EUR.
        sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale.add(loaf, 2 * ONE)
        sale.pay_exact("Credit", 1300)
        sale_id = till.complete("chk-ref-usd-1", "Alex", sale)

        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        till.set_shop_profile(ShopProfile(name="Harbor Shop", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        # RefundDesk must quote, review, and complete the USD card sale in USD, not EUR.
        desk = RefundDesk(till)
        assert desk.open(sale_id) == ""
        sale_view = desk.view()
        assert sale_view["mode"] == "sale"
        assert sale_view["rows"][0]["amount"] == "$0.00"
        assert "€" not in str(sale_view)

        desk.set(0, ONE)
        desk.set_reason("damaged")
        assert desk.review() == ""
        review_view = desk.view()
        assert review_view["mode"] == "review"
        assert "$13.00" in review_view["paid"]
        assert review_view["keep"] == "$6.50"
        assert "$6.50" in str(review_view["gives"])
        assert "€" not in str(review_view)

        quote = till.store.quotes(sale_id, [ONE])[0]
        assert quote.currency_code == "USD"

        assert desk.confirm("Alex") == ""
        done_view = desk.view()
        assert done_view["mode"] == "done"
        assert "$6.50" in str(done_view["gives"])
        assert "€" not in str(done_view)

        # Refunding a historical USD card sale must not pollute the EUR day's totals.
        from napos.services.day_close import DayCloseService

        eur_day = till.day_totals()
        assert DayCloseService(till).summary().expected == 0
        assert eur_day.cash_refunds == 0
        assert eur_day.refunds_by_method == ()

        refund_id = till.store.sale_refund_ids(sale_id)[0]
        saved_refund = till.refund_receipt(refund_id)
        assert saved_refund.currency_code == "USD"
        receipt_text = "\n".join(controller._refund_receipt_for_saved(saved_refund))
        assert "$6.50" in receipt_text
        assert "€" not in receipt_text
    finally:
        controller.close()
        till.close()


def test_same_precision_currency_switch_blocked_during_unreconciled_open_day(tmp_path: Path) -> None:
    """Finding 4: Same-precision currency switches require a closed day with zero carried float."""
    from napos.domain.sale import ONE, Sale

    till = open_trial(tmp_path / "open_day_switch", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Bridge Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 500, "Bakery")
        till.put_product(loaf)

        # Record a USD sale -> open day has ledger activity.
        sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale.add(loaf, ONE)
        sale.pay_cash(500)
        till.complete("chk-open-1", "Alex", sale)

        assert till.currency_switch_blocked_reason != ""
        with pytest.raises(ValueError, match="Close the day"):
            till.set_shop_profile(ShopProfile(name="Bridge Shop", currency_code="EUR", cash_step=1))

        # UI reflects the block in ShopScreen and CurrencyPicker.
        controller.go("shop")
        _type_lock(controller, "4821")
        controller.openCurrencyPicker()
        picker = controller.view["shopSettings"]["currencyPicker"]
        eur_opt = next(opt for opt in picker["choices"] if opt["code"] == "EUR")
        assert eur_opt["enabled"] is False
        assert picker["lockNote"] != ""
        controller.chooseCurrency("EUR")
        assert till.shop_profile.currency_code == "USD"
        assert "Close the day" in controller.view["message"]

        # Closing the day with a non-zero carried float still blocks switching.
        till.store.close_day("Admin", till.store.day_totals(), 500, 500)
        assert till.currency_switch_blocked_reason != ""
        with pytest.raises(ValueError, match="Close the day"):
            till.set_shop_profile(ShopProfile(name="Bridge Shop", currency_code="EUR", cash_step=1))

        # Dropping the float and closing at zero unblocks the same-precision switch.
        till.store.save_drawer_event("drop-float-1", "cash_drop", 500, "Alex", "clear float", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert till.currency_switch_blocked_reason == ""
        till.set_shop_profile(ShopProfile(name="Bridge Shop", currency_code="EUR", cash_step=1))
        assert till.shop_profile.currency_code == "EUR"
    finally:
        controller.close()
        till.close()


def test_historical_z_report_and_close_history_preserve_day_close_currency_and_migration_50(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 5: Migration 50 backfills immutable day_close_currency; Z-reports and history keep close currency."""
    from datetime import UTC, datetime

    from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

    from napos.data import database
    from napos.data.database import MIGRATIONS, connect
    from napos.data.reports import ReportStore
    from napos.data.store import Store
    from napos.domain.sale import ONE, Sale
    from napos.services.day_close import DayCloseService
    from napos.services.reports import CLOSES, ReportDesk

    # Part A: Pre-migration-50 database backfills USD and enforces immutability on day_close_currency.
    key = bytes(range(32))
    legacy_path = tmp_path / "legacy_close.db"
    version_49 = next(i for i, sql in enumerate(MIGRATIONS) if "CREATE TABLE day_close_currency" in sql)
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:version_49])
        db = connect(legacy_path, key)
        try:
            legacy_store = Store(db)
            legacy_store.close_day("Admin", legacy_store.day_totals(), 0, 0)
        finally:
            db.close()

    upgraded = connect(legacy_path, key)
    try:
        rstore = ReportStore(Store(upgraded))
        history = rstore.close_history()
        assert len(history) == 1
        assert history[0].currency_code == "USD"
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE day_close_currency SET currency = 'EUR'")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("DELETE FROM day_close_currency")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute(
                "INSERT OR REPLACE INTO day_close_currency (close_id, currency) VALUES (?, 'EUR')",
                (history[0].id,),
            )
    finally:
        upgraded.close()

    # Part B: Closing a USD day then switching to EUR keeps USD on Z-report, close history, and print dispatch.
    till = open_trial(tmp_path / "z_report_currency", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Harbor Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 800, "Bakery")
        till.put_product(loaf)

        sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale.add(loaf, ONE)
        sale.pay_cash(800)
        till.complete("chk-z-1", "Alex", sale)
        till.store.save_drawer_event("drop-z-1", "cash_drop", 800, "Alex", "end of day", "Alex")

        day_service = DayCloseService(till)
        summary = day_service.summary()
        closed = till.store.close_day("Admin", summary.totals, 0, 0)
        assert closed.currency_code == "USD"

        till.set_shop_profile(ShopProfile(name="Harbor Shop", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        # Reports close history formats the USD close in USD.
        reports = ReportDesk(till, lambda: datetime.now(UTC))
        reports.choose_report(CLOSES)
        closes_view = reports._closes_view()["rows"]
        assert len(closes_view) == 1
        assert closes_view[0]["expected"] == "$0.00"
        assert closes_view[0]["counted"] == "$0.00"
        assert "€" not in str(closes_view[0])

        # Opening the historical Z-report via ClosingController formats in USD and tracks print currency.
        controller.go("reports")
        _type_lock(controller, "4821")
        close_id = ReportStore(till.store).close_history()[0].id
        controller._closing_ctrl.open_close_history(close_id)
        done_view = controller.view["closeDone"]
        assert done_view["expected"] == "$0.00"
        assert "$8.00" in str(done_view["byMethod"])
        assert "€" not in str(done_view)
        assert controller._closing_ctrl.last_z_report_currency == "USD"

        # Historical Z-report lines and ESC/POS bytes use the recorded USD currency (CP437 '$', not EUR).
        z_lines = controller._closing_ctrl.last_z_report
        z_text = "\n".join(z_lines)
        assert "$8.00" in z_text
        assert "€" not in z_text
        z_bytes = escpos.receipt(z_lines, 32, currency=controller._closing_ctrl.last_z_report_currency)
        assert z_bytes.startswith(escpos.RESET + escpos.TABLE_437)
        assert b"$" in z_bytes
    finally:
        controller.close()
        till.close()


def test_single_open_till_per_process_protects_active_currency(tmp_path: Path) -> None:
    """Finding 6: Constructing a second open Till raises RuntimeError without mutating active_currency()."""
    till1 = open_trial(tmp_path / "till_one", [], demo.TAX, demo.people())
    try:
        till1.complete_setup("4821", shop=ShopProfile(name="Shop One", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        with pytest.raises(RuntimeError, match="only one open Till instance"):
            open_trial(tmp_path / "till_two", [], demo.TAX, demo.people())

        # Active currency for till1 must remain untouched.
        assert active_currency().code == "EUR"
    finally:
        till1.close()

    # Closing till1 allows opening till2 cleanly.
    till2 = open_trial(tmp_path / "till_two_after", [], demo.TAX, demo.people())
    try:
        till2.complete_setup("4821", shop=ShopProfile(name="Shop Two", currency_code="JPY", cash_step=1))
        assert active_currency().code == "JPY"
    finally:
        till2.close()


def test_eur_denominations_include_two_cent_coin() -> None:
    """Finding 7: EUR denominations include all 13 circulating coins/notes including the 2c coin."""
    from napos.domain.money import denomination_text

    eur = CURRENCIES["EUR"]
    assert len(eur.denominations) == 13
    assert 2 in eur.denominations
    assert eur.denominations[-3:] == (5, 2, 1)
    assert denomination_text(2, "EUR") == "2c"


def test_historical_cash_refund_blocked_and_day_totals_isolated_across_currency_switch(tmp_path: Path) -> None:
    """Historical foreign-currency cash refunds are blocked and day_totals() never mixes refund currencies."""
    from napos.domain.refunds import RefundBlocked
    from napos.domain.sale import ONE, Sale
    from napos.services.refunds import RefundDesk

    till = open_trial(tmp_path / "refund_drawer_isolation", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Drawer Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 650, "Bakery")
        till.put_product(loaf)

        # Record a USD cash sale and a USD card sale, drop cash, close at 0, and switch to EUR.
        cash_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        cash_sale.add(loaf, ONE)
        cash_sale.pay_cash(1000)
        usd_cash_sale_id = till.complete("chk-usd-cash", "Alex", cash_sale)

        card_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        card_sale.add(loaf, ONE)
        card_sale.pay_exact("Credit", 650)
        usd_card_sale_id = till.complete("chk-usd-card", "Alex", card_sale)

        # Capture a pre-switch cash quote to verify save_refund() also blocks stale cross-currency quotes.
        stale_cash_quote = till.store.quotes(usd_cash_sale_id, [ONE])[0]

        till.store.save_drawer_event("drop-usd-1", "cash_drop", 650, "Alex", "end of day", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        till.set_shop_profile(ShopProfile(name="Drawer Shop", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        # 1. Quoting or saving a cash refund for the historical USD cash sale is blocked.
        with pytest.raises(RefundBlocked, match=r"paid in USD.*refunded in cash.*EUR"):
            till.store.quotes(usd_cash_sale_id, [ONE])
        with pytest.raises(RefundBlocked, match=r"paid in USD.*refunded in cash.*EUR"):
            till.store.save_refund("ref-usd-cash-blocked", usd_cash_sale_id, "Alex", "damaged", stale_cash_quote)

        # RefundDesk surfaces the block as a problem and prevents review/confirm.
        desk = RefundDesk(till)
        assert desk.open(usd_cash_sale_id) == ""
        desk.set(0, ONE)
        desk.set_reason("damaged")
        view = desk.view()
        assert "USD" in view["problem"] and "EUR" in view["problem"]
        assert view["ready"] is False

        # 2. Converting a historical USD card refund to cash ("Card money as cash") is also blocked.
        with pytest.raises(RefundBlocked, match=r"paid in USD.*refunded in cash.*EUR"):
            till.store.quotes(usd_card_sale_id, [ONE], cash_instead_of_card=True)

        # 3. Record a EUR cash sale (€10.00) and refund the historical USD card sale back to card.
        eur_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        eur_sale.add(Product("cake", "Cake", 1000, "Bakery"), ONE)
        eur_sale.pay_cash(1000)
        till.complete("chk-eur-cash", "Alex", eur_sale)

        usd_card_quote = till.store.quotes(usd_card_sale_id, [ONE])[0]
        till.store.save_refund("ref-usd-card-ok", usd_card_sale_id, "Alex", "damaged", usd_card_quote)

        from napos.services.day_close import DayCloseService

        day = till.store.day_totals()
        assert DayCloseService(till).summary().expected == 1000
        assert day.cash_refunds == 0
        assert day.refunds_by_method == ()

        # 4. Defense-in-depth: even if a foreign-currency cash refund row exists in the DB after the last close,
        # Store.day_totals() excludes it from EUR drawer expected cash, refunds_by_method, and tax_net.
        with till.store.db:
            foreign_ref_id = till.store.db.execute(
                "INSERT INTO refund (request, sale_id, at, clerk, reason, money, money_paid, handover)"
                " VALUES ('direct-usd-cash', ?, '2027-01-01T12:00:00+00:00', 'Alex', 'test', 650, 650, '{}')",
                (usd_cash_sale_id,),
            ).lastrowid
            till.store.db.execute(
                "INSERT INTO refund_currency (refund_id, currency) VALUES (?, 'USD')",
                (foreign_ref_id,),
            )
            till.store.db.execute(
                "INSERT INTO refund_line (refund_id, position, quantity, amount, tax, restocked, cost_back)"
                " VALUES (?, 0, 1000, 650, 50, 0, NULL)",
                (foreign_ref_id,),
            )
        day_after_foreign = till.store.day_totals()
        till._day_stale = True
        assert DayCloseService(till).summary().expected == 1000
        assert day_after_foreign.cash_refunds == 0
        assert day_after_foreign.refunds_by_method == ()
        assert day_after_foreign.tax_net == day.tax_net
    finally:
        till.close()


def test_historical_sale_amount_search_matches_supported_currency_symbols_after_switch(tmp_path: Path) -> None:
    """Historical sale amount search normalizes supported currency symbols after switching currencies."""
    from napos.domain.sale import ONE, Sale

    till = open_trial(tmp_path / "historical_amount_search", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Euro Shop", currency_code="EUR", cash_step=1))
        tart = Product("tart", "Apple Tart", 650, "Bakery")
        pie = Product("pie", "Berry Pie", 1250, "Bakery")
        till.put_product(tart)
        till.put_product(pie)

        # Complete a EUR sale (€6.50), close the day at 0, and switch to GBP (£).
        eur_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        eur_sale.add(tart, ONE)
        eur_sale.pay_exact("Credit", 650)
        eur_sale_id = till.complete("chk-eur-search", "Alex", eur_sale)

        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        till.set_shop_profile(ShopProfile(name="Euro Shop", currency_code="GBP", cash_step=1))
        assert active_currency().code == "GBP"

        # Complete a GBP sale (£12.50).
        gbp_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        gbp_sale.add(pie, ONE)
        gbp_sale.pay_exact("Credit", 1250)
        gbp_sale_id = till.complete("chk-gbp-search", "Alex", gbp_sale)

        # Searching with the historical EUR symbol (€6.50) while active currency is GBP finds the EUR sale.
        for query in ("€6.50", "€ 6.50", "$6.50", "6.50 kr", "CHF 6.50", "CA$6.50", "MX$6.50", "6.50"):
            assert till.sale_count(query=query) == 1, f"expected 1 match for {query!r}"
            rows = till.recent_sales(10, 0, query=query)
            assert [row[0] for row in rows] == [eur_sale_id], f"unexpected rows for {query!r}"

        # Searching with the active GBP symbol (£12.50) finds the GBP sale.
        assert till.sale_count(query="£12.50") == 1
        assert [row[0] for row in till.recent_sales(10, 0, query="£12.50")] == [gbp_sale_id]
    finally:
        till.close()


def test_currency_switch_blocked_while_stored_value_balances_remain(tmp_path: Path) -> None:
    """Currency switches are blocked while any gift-card or store-credit balance remains, even after a zero-balance close."""
    from napos.domain.stored_value import KIND_STORE_CREDIT

    till = open_trial(tmp_path / "sv_switch_guard", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Bridge Shop", currency_code="USD", cash_step=1))

        # Issue a $25.00 USD gift card and close the day at zero drawer balance.
        till.store.stored_value.issue(request="sv-issue-1", code="GC-100001", amount=2500, clerk="Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)

        assert "gift-card and store-credit balances" in till.currency_switch_blocked_reason
        with pytest.raises(ValueError, match="gift-card and store-credit balances"):
            till.set_shop_profile(ShopProfile(name="Bridge Shop", currency_code="EUR", cash_step=1))

        # Non-currency shop profile edits remain allowed while balances exist.
        till.set_shop_profile(ShopProfile(name="Bridge Shop Updated", currency_code="USD", cash_step=1))
        assert till.shop_profile.name == "Bridge Shop Updated"

        # ShopScreen & CurrencyPicker disable other currencies and display the guard reason.
        controller.go("shop")
        _type_lock(controller, "4821")
        controller.openCurrencyPicker()
        picker = controller.view["shopSettings"]["currencyPicker"]
        eur_opt = next(opt for opt in picker["choices"] if opt["code"] == "EUR")
        assert eur_opt["enabled"] is False
        assert "gift-card and store-credit balances" in picker["lockNote"]
        controller.chooseCurrency("EUR")
        assert till.shop_profile.currency_code == "USD"
        assert "gift-card and store-credit balances" in controller.view["message"]

        # Partial redemption ($10.00 redeemed -> $15.00 remaining) still blocks after closing at zero.
        till.store.stored_value.redeem(
            request="sv-redeem-1", code="GC-100001", amount=1000, clerk="Alex", checkout="chk-sv-1"
        )
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert till.currency_switch_blocked_reason != ""
        with pytest.raises(ValueError, match="gift-card and store-credit balances"):
            till.set_shop_profile(ShopProfile(name="Bridge Shop Updated", currency_code="EUR", cash_step=1))

        # Store credit also blocks after the gift card is fully redeemed.
        till.store.stored_value.issue(
            request="sv-sc-1", code="SC-200001", amount=1000, clerk="Alex", kind=KIND_STORE_CREDIT
        )
        till.store.stored_value.redeem(
            request="sv-redeem-2", code="GC-100001", amount=1500, clerk="Alex", checkout="chk-sv-2"
        )
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert till.store.stored_value.balance("GC-100001") == 0
        assert till.store.stored_value.balance("SC-200001") == 1000
        assert "gift-card and store-credit balances" in till.currency_switch_blocked_reason

        # Clearing the remaining store credit to zero and closing at zero unblocks the switch.
        till.store.stored_value.adjust(
            request="sv-adj-1",
            code="SC-200001",
            delta=-1000,
            clerk="Alex",
            authorised_by="Admin",
            reason="settled before currency change",
        )
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert till.currency_switch_blocked_reason == ""
        till.set_shop_profile(ShopProfile(name="Bridge Shop Updated", currency_code="EUR", cash_step=1))
        assert till.shop_profile.currency_code == "EUR"
    finally:
        controller.close()
        till.close()


def test_currency_switch_blocked_while_unpaid_invoices_remain(tmp_path: Path) -> None:
    """Currency switches are blocked while any unpaid invoice remains, even after a zero-balance close."""
    from napos.domain.sale import ONE, Sale

    till = open_trial(tmp_path / "invoice_switch_guard", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Invoice Shop", currency_code="USD", cash_step=1))
        crate = Product("crate", "Apple Crate", 2000, "Produce")
        till.put_product(crate)

        # Record a $20.00 USD invoice sale and close the day at zero drawer balance.
        sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale.add(crate, ONE)
        sale.pay_invoice(2000, "North Market")
        invoice_id = till.complete("chk-inv-1", "Alex", sale)
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)

        assert "unpaid invoices" in till.currency_switch_blocked_reason
        with pytest.raises(ValueError, match="unpaid invoices"):
            till.set_shop_profile(ShopProfile(name="Invoice Shop", currency_code="EUR", cash_step=1))

        # Non-currency shop profile edits remain allowed while invoices are unpaid.
        till.set_shop_profile(ShopProfile(name="Invoice Shop Renamed", currency_code="USD", cash_step=1))
        assert till.shop_profile.name == "Invoice Shop Renamed"

        # ShopScreen & CurrencyPicker disable other currencies and display the guard reason.
        controller.go("shop")
        _type_lock(controller, "4821")
        controller.openCurrencyPicker()
        picker = controller.view["shopSettings"]["currencyPicker"]
        eur_opt = next(opt for opt in picker["choices"] if opt["code"] == "EUR")
        assert eur_opt["enabled"] is False
        assert "unpaid invoices" in picker["lockNote"]
        controller.chooseCurrency("EUR")
        assert till.shop_profile.currency_code == "USD"
        assert "unpaid invoices" in controller.view["message"]

        # Partial payment ($5.00 cash) + cash drop + zero close still blocks ($15.00 owed).
        till.store.invoices.mark_paid("inv-pay-1", invoice_id, "Cash", 2000, 500, "part 1", "Alex", "Admin", amount=500)
        till.store.save_drawer_event("drop-inv-1", "cash_drop", 500, "Alex", "drop cash", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert "unpaid invoices" in till.currency_switch_blocked_reason

        # Paying the remaining $15.00 + cash drop + zero close unblocks switching.
        till.store.invoices.mark_paid(
            "inv-pay-2", invoice_id, "Cash", 1500, 1500, "final", "Alex", "Admin", amount=1500
        )
        till.store.save_drawer_event("drop-inv-2", "cash_drop", 1500, "Alex", "drop cash", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert till.currency_switch_blocked_reason == ""

        # Reversing a standing payment puts the invoice back into unpaid status and blocks again.
        till.store.invoices.undo_paid("inv-undo-1", invoice_id, "bounced", "Alex", "Admin")
        till.store.save_drawer_event("topup-inv-1", "float_top_up", 1500, "Alex", "offset reversal", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert "unpaid invoices" in till.currency_switch_blocked_reason

        # Re-settling by non-cash method and closing at zero unblocks the currency switch.
        till.store.invoices.mark_paid(
            "inv-pay-3", invoice_id, "Credit", 1500, 1500, "card", "Alex", "Admin", amount=1500
        )
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        assert till.currency_switch_blocked_reason == ""
        till.set_shop_profile(ShopProfile(name="Invoice Shop Renamed", currency_code="EUR", cash_step=1))
        assert till.shop_profile.currency_code == "EUR"
    finally:
        controller.close()
        till.close()


def test_foreign_currency_stored_value_refunds_blocked_in_quote_and_save_paths(tmp_path: Path) -> None:
    """Foreign-currency refunds must not issue store credit or credit existing gift cards across currency switches."""
    from napos.domain.refunds import RefundBlocked
    from napos.domain.sale import ONE, Sale
    from napos.services.refunds import RefundDesk

    till = open_trial(tmp_path / "foreign_sv_refund_guard", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Harbor Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 1000, "Bakery")
        till.put_product(loaf)

        # 1) Historical USD cash sale.
        cash_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        cash_sale.add(loaf, ONE)
        cash_sale.pay_cash(1000)
        cash_sale_id = till.complete("chk-sv-cash-1", "Alex", cash_sale)

        # 2) Historical USD credit-card sale.
        card_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        card_sale.add(loaf, ONE)
        card_sale.pay_exact("Credit", 1000)
        card_sale_id = till.complete("chk-sv-card-1", "Alex", card_sale)

        # 3) Historical USD gift-card sale (card balance cleared to 0 by spending it).
        till.store.stored_value.issue(request="sv-hist-1", code="GC-HIST-1001", amount=1000, clerk="Alex")
        gc_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        gc_sale.add(loaf, ONE)
        gc_sale.pay_gift_card("GC-HIST-1001", 1000, 1000)
        gc_sale_id = till.complete("chk-sv-gc-1", "Alex", gc_sale)
        assert till.store.stored_value.balance("GC-HIST-1001") == 0

        # Pre-compute quotes in USD so save_refund() defense-in-depth is exercised directly after switching.
        pre_quote_new_sc = till.store.quotes(
            cash_sale_id, [ONE], to_store_credit=True, store_credit_code="SC-NEW-9901"
        )[0]
        pre_quote_existing_eur_sc = till.store.quotes(
            card_sale_id, [ONE], to_store_credit=True, store_credit_code="GC-EUR-1001"
        )[0]
        pre_quote_existing_gc = till.store.quotes(gc_sale_id, [ONE])[0]

        # Clear drawer, close day at 0, and switch shop currency to EUR.
        till.store.save_drawer_event("drop-sv-guard-1", "cash_drop", 1000, "Alex", "end of day", "Alex")
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        till.set_shop_profile(ShopProfile(name="Harbor Shop", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        # Issue an active EUR gift card to verify existing cards cannot be credited from a USD refund.
        till.store.stored_value.issue(request="sv-eur-1", code="GC-EUR-1001", amount=500, clerk="Alex")
        assert till.store.stored_value.balance("GC-EUR-1001") == 500

        # Quote path rejects new store credit, reloading an existing card, and returning to the original gift card.
        with pytest.raises(RefundBlocked, match=r"paid in USD.*store credit.*EUR"):
            till.store.quotes(cash_sale_id, [ONE], to_store_credit=True, store_credit_code="SC-NEW-9901")
        with pytest.raises(RefundBlocked, match=r"paid in USD.*store credit.*EUR"):
            till.store.quotes(card_sale_id, [ONE], to_store_credit=True, store_credit_code="GC-EUR-1001")
        with pytest.raises(RefundBlocked, match=r"paid in USD.*store credit.*EUR"):
            till.store.quotes(gc_sale_id, [ONE])

        # Save path rejects all three even when handed valid pre-switch quotes, leaving stored value untouched.
        with pytest.raises(RefundBlocked, match=r"paid in USD.*store credit.*EUR"):
            till.store.save_refund(
                "ref-sv-new-sc",
                cash_sale_id,
                "Alex",
                "damaged",
                pre_quote_new_sc,
                to_store_credit=True,
                store_credit_code="SC-NEW-9901",
            )
        assert till.gift_card_summary("SC-NEW-9901") is None

        with pytest.raises(RefundBlocked, match=r"paid in USD.*store credit.*EUR"):
            till.store.save_refund(
                "ref-sv-existing-eur",
                card_sale_id,
                "Alex",
                "damaged",
                pre_quote_existing_eur_sc,
                to_store_credit=True,
                store_credit_code="GC-EUR-1001",
            )
        assert till.store.stored_value.balance("GC-EUR-1001") == 500

        with pytest.raises(RefundBlocked, match=r"paid in USD.*store credit.*EUR"):
            till.store.save_refund("ref-sv-existing-gc", gc_sale_id, "Alex", "damaged", pre_quote_existing_gc)
        assert till.store.stored_value.balance("GC-HIST-1001") == 0

        # RefundDesk hides store-credit eligibility and reports a problem if toggled or returning a gift-card sale.
        desk = RefundDesk(till)
        assert desk.open(card_sale_id) == ""
        desk.set(0, ONE)
        assert not desk.view()["storeCreditEligible"]
        desk.toggle_store_credit()
        toggled_view = desk.view()
        assert toggled_view["ready"] is False
        assert "USD" in toggled_view["problem"] and "EUR" in toggled_view["problem"]

        assert desk.open(gc_sale_id) == ""
        desk.set(0, ONE)
        gc_view = desk.view()
        assert gc_view["ready"] is False
        assert "USD" in gc_view["problem"] and "EUR" in gc_view["problem"]
    finally:
        till.close()


def test_closed_day_reconstruction_matches_original_close_with_foreign_currency_refund(tmp_path: Path) -> None:
    """Reconstructing a closed EUR day excludes foreign-currency card refunds just like the original close."""
    import copy

    from napos.data.reports import ReportStore
    from napos.domain.sale import ONE, Sale
    from napos.services.refunds import RefundDesk

    till = open_trial(tmp_path / "z_report_reconstruct_currency", [], demo.TAX, demo.people())
    controller = Controller(till)
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Harbor Shop", currency_code="USD", cash_step=1))
        loaf = Product("loaf", "Bread Loaf", 650, "Bakery")
        till.put_product(loaf)

        # Day 1 (USD): $13.00 credit-card sale, closed at 0, then switch to EUR.
        usd_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        usd_sale.add(loaf, 2 * ONE)
        usd_sale.pay_exact("Credit", 1300)
        usd_sale_id = till.complete("chk-rec-usd-1", "Alex", usd_sale)
        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        till.set_shop_profile(ShopProfile(name="Harbor Shop", currency_code="EUR", cash_step=1))

        # Day 2 (EUR): €6.50 cash sale + historical $6.50 USD card refund + €6.50 cash drop.
        eur_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        eur_sale.add(loaf, ONE)
        eur_sale.pay_cash(650)
        till.complete("chk-rec-eur-1", "Alex", eur_sale)

        desk = RefundDesk(till)
        assert desk.open(usd_sale_id) == ""
        desk.set(0, ONE)
        desk.set_reason("damaged")
        assert desk.review() == ""
        assert desk.confirm("Alex") == ""

        till.store.save_drawer_event("drop-rec-eur-1", "cash_drop", 650, "Alex", "end of day", "Alex")

        # Close Day 2 through the real CloseController flow and capture the original close view & Z-report.
        controller.go("close")
        _type_lock(controller, "4821")
        controller.key("0")
        controller.saveCount()
        controller.finishDay()
        assert controller.view["screen"] == "close_done"

        original_done = copy.deepcopy(controller.view["closeDone"])
        original_z = list(controller._closing_ctrl.last_z_report)
        assert original_done["totalSales"] == "€6.50"
        assert original_done["totalRefunds"] == "€0.00"
        assert [row["method"] for row in original_done["byMethod"]] == ["Cash"]
        assert not any("Credit" in line for line in original_z)

        # Reconstruct Day 2 from Close History and verify identical breakdown and totals.
        rstore = ReportStore(till.store)
        close_id_2 = rstore.close_history()[0].id
        reach = rstore.close_reach(close_id_2)
        payments = rstore.payments(reach, currency_code="EUR")
        assert all(way.back == 0 for way in payments.ways)
        assert payments.refunds == 0
        assert payments.settled == 0

        assert controller._closing_ctrl.open_close_history(close_id_2) == ""
        assert controller.view["screen"] == "close_done"
        reconstructed_done = copy.deepcopy(controller.view["closeDone"])
        reconstructed_z = list(controller._closing_ctrl.last_z_report)

        assert reconstructed_done["byMethod"] == original_done["byMethod"]
        assert reconstructed_done["totalSales"] == original_done["totalSales"]
        assert reconstructed_done["totalRefunds"] == original_done["totalRefunds"]
        assert reconstructed_done["expected"] == original_done["expected"]
        assert reconstructed_done["counted"] == original_done["counted"]
        assert [line for line in reconstructed_z if line.strip() != "REPRINT"] == original_z
    finally:
        controller.close()
        till.close()


def test_refund_list_and_search_results_use_recorded_sale_currency_after_switch(tmp_path: Path) -> None:
    """Historical sale search results and refund list format each sale in its recorded currency after a USD-to-EUR switch."""
    from napos.domain.sale import ONE, Sale
    from napos.services.refunds import RefundDesk

    till = open_trial(tmp_path / "refund_list_currency", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Corner Bakery", currency_code="USD", cash_step=1))
        tart = Product("tart", "Apple Tart", 650, "Bakery")
        pie = Product("pie", "Berry Pie", 1250, "Bakery")
        till.put_product(tart)
        till.put_product(pie)

        # Complete a $6.50 USD sale, close the day at zero drawer balance, and switch to EUR.
        usd_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        usd_sale.add(tart, ONE)
        usd_sale.pay_exact("Credit", 650)
        usd_sale_id = till.complete("chk-list-usd-1", "Alex", usd_sale)

        till.store.close_day("Admin", till.store.day_totals(), 0, 0)
        till.set_shop_profile(ShopProfile(name="Corner Bakery", currency_code="EUR", cash_step=1))
        assert active_currency().code == "EUR"

        # Complete a €12.50 EUR sale in the new currency.
        eur_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        eur_sale.add(pie, ONE)
        eur_sale.pay_exact("Credit", 1250)
        eur_sale_id = till.complete("chk-list-eur-1", "Alex", eur_sale)

        # recent_sales carries each sale's recorded currency.
        by_id = {row[0]: row for row in till.recent_sales(10, 0)}
        assert by_id[usd_sale_id][6] == "USD"
        assert by_id[eur_sale_id][6] == "EUR"

        # Unfiltered refund list shows dollars for the USD sale and euros for the EUR sale.
        desk = RefundDesk(till)
        list_view = desk.view()
        assert list_view["mode"] == "list"
        totals = {row["number"]: row["total"] for row in list_view["sales"]}
        assert totals[usd_sale_id] == "$6.50"
        assert totals[eur_sale_id] == "€12.50"

        # Search results for the historical USD sale show dollars in the list, matching its detail view.
        for query in ("$6.50", "Apple Tart"):
            desk.set_query(query)
            search_view = desk.view()
            assert len(search_view["sales"]) == 1
            assert search_view["sales"][0]["number"] == usd_sale_id
            assert search_view["sales"][0]["total"] == "$6.50"

        assert desk.open(usd_sale_id) == ""
        detail_view = desk.view()
        assert detail_view["mode"] == "sale"
        assert "$6.50" in detail_view["paid"]
        assert "€" not in detail_view["paid"]
    finally:
        till.close()


def test_parked_cart_blocks_currency_switch_until_cleared(tmp_path: Path) -> None:
    """A held parked cart blocks currency switching until completed or discarded."""
    from napos.domain.sale import ONE, Sale

    till = open_trial(tmp_path / "parked_cart_block", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Corner Shop", currency_code="USD", cash_step=1))
        mug = Product("mug", "Ceramic Mug", 1200, "Goods")
        till.put_product(mug)

        assert till.currency_switch_blocked_reason == ""

        sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        sale.add(mug, ONE)
        parked = till.park("Alex", sale, "chk-parked-cur-1")

        assert "parked" in till.currency_switch_blocked_reason.casefold()
        with pytest.raises(ValueError, match="parked"):
            till.set_shop_profile(ShopProfile(name="Corner Shop", currency_code="EUR", cash_step=1))
        assert till.shop_profile.currency_code == "USD"
        assert active_currency().code == "USD"

        till.discard_parked(parked.id)
        assert till.currency_switch_blocked_reason == ""
        till.set_shop_profile(ShopProfile(name="Corner Shop", currency_code="EUR", cash_step=1))
        assert till.shop_profile.currency_code == "EUR"
        assert active_currency().code == "EUR"
    finally:
        till.close()
        set_active_currency("USD")


def test_report_closes_footer_handles_mixed_currency_closes(tmp_path: Path) -> None:
    """ReportCloses does not sum raw minor units across mixed-currency closes in its footer totalDifference."""
    from napos.domain.reports import CLOSES
    from napos.services.reports import ReportDesk

    till = open_trial(tmp_path / "mixed_closes_footer", [], demo.TAX, demo.people())
    try:
        till.complete_setup("4821", shop=ShopProfile(name="Harbor Cafe", currency_code="USD", cash_step=1))

        # Day 1 in USD: $1.00 short variance with 0 counted so currency switch is allowed.
        till.store.close_day("Admin", till.store.day_totals(), 100, 0)

        # Switch USD -> EUR and record an EUR close with €2.50 short variance (€5.00 cash sale, €2.50 counted).
        from napos.domain.sale import ONE, Sale

        till.set_shop_profile(ShopProfile(name="Harbor Cafe", currency_code="EUR", cash_step=1))
        cookie = Product("cookie", "Cookie", 500, "Bakery")
        till.put_product(cookie)
        eur_sale = Sale(cash_step=1, tax=till.tax, methods=till.methods)
        eur_sale.add(cookie, ONE)
        eur_sale.pay_cash(500)
        till.complete("chk-eur-close-1", "Alex", eur_sale)
        till.store.close_day("Admin", till.store.day_totals(), 500, 250)

        from datetime import datetime

        reports = ReportDesk(till, lambda: datetime(2027, 1, 1, 12, 0))
        reports.choose_report(CLOSES)
        view = reports.view()
        assert view["mode"] == "closes"
        diffs = [row["difference"] for row in view["rows"]]
        assert "€2.50 short" in diffs
        assert "$1.00 short" in diffs
        assert view["totalDifference"] == "Mixed currencies"
        assert view["hasTotalVariance"] is False
    finally:
        till.close()
        set_active_currency("USD")
