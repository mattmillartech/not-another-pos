"""Tests for Issue #473: portable merchant/profile configuration export and import.

Uses strictly generic invented names and synthetic assets. Covers:
- Full round-trip from a customized synthetic trial profile to a fresh target profile
  with pre-existing CSV-migrated catalog/products/prices/tax.
- Strict exclusion of sales, stock movements, audit history, live balances/drawer
  counts, staff accounts/passcodes, discount codes, backup paths, keys, and secrets.
- Restart persistence (including mirrored `<till_folder>/branding/logo.png`) and idempotency.
- Ownership/conflict policies (tax preserved when products/sales exist, currency
  precision lock, add-only payment methods, pending checkout guard).
- Validation, rejection of malformed/corrupt/oversized/secret-bearing/incompatible-version
  and database (.db) files, and all-or-nothing atomicity on failure.
- Hardware safety (bindings require explicit review/rebind; zero print/drawer/payment
  side effects during export, preview, or import).
- Authenticated admin boundary enforcement at both service and UI/QML controller levels.
"""

from __future__ import annotations

import base64
import json
import struct
import zlib
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import open_past_setup, wait_for_background
from ui_helpers import admin

from napos import demo
from napos.data.reports import ReportStore
from napos.data.store import DrawerCount, LedgerPosition
from napos.devices.drawer import CashDrawerSimulator
from napos.devices.printer import ReceiptPrinterSimulator
from napos.domain.access import Person
from napos.domain.branding import BrandingSettings
from napos.domain.catalog_csv import auto_map_headers, parse_csv_bytes, validate_import
from napos.domain.config_bundle import (
    CONFIG_SCHEMA,
    CONFIG_SCHEMA_VERSION,
    CURRENCY_PRECISION,
    MAX_CONFIG_BUNDLE_BYTES,
    ConfigValidationError,
    parse_config_bundle,
    serialize_config_bundle,
)
from napos.domain.devices import DeviceSettings
from napos.domain.discount import Discount
from napos.domain.methods import OtherMethod
from napos.domain.reports import DEFAULT_COLUMNS, Layout
from napos.domain.sale import Sale
from napos.domain.scale import WeighSettings
from napos.domain.shop import ShopProfile
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.config_migration import (
    AdminRequiredError,
    export_config,
    import_config,
    load_config_bundle,
    preview_config_import,
)
from napos.services.till import Till, open_demo, open_trial
from napos.ui.controller import ADMIN_SCREENS, Controller
from napos.ui.window import make_view


def _synthetic_png(width: int = 32, height: int = 16) -> bytes:
    """Create a valid pure-Python generic synthetic geometric RGBA PNG."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type 0
        for x in range(width):
            if (x + y) % 4 == 0:
                rows.extend((30, 90, 60, 255))
            else:
                rows.extend((245, 240, 235, 255))
    idat = zlib.compress(bytes(rows))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _open_clean_trial(folder: Path, *, with_products: bool = False) -> Till:
    """Open a fresh trial till on disk past first-run setup."""
    products = demo.PRODUCTS if with_products else ()
    tax = demo.TAX if with_products else TaxSettings()
    people = [
        Person("Owner", admin=True, passcode=""),
        Person("Alex", admin=False, passcode=""),
    ]
    till = open_trial(folder, products, tax, people)
    if till.needs_setup:
        till.complete_setup("1234")
    return till


def _customize_synthetic_trial(till: Till, logo_png: bytes, backup_dir: Path) -> None:
    """Populate a synthetic trial profile with custom config AND trial transactional data."""
    till.set_shop_profile(
        ShopProfile(
            name="Meadow Craft Market",
            receipt_header="100 Elm Way\nOpen Daily 9-5",
            receipt_footer="Thank you for visiting!",
            cash_step=5,
        )
    )
    till.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_png, receipt_logo=True))
    till.set_weigh(WeighSettings(manual_weight_admin=True, manual_tare_admin=True, unit="lb"))
    till.set_custom_passcode(False)
    till.set_drawer_passcode(False, "1234", 1.0)
    till.set_staff_discount_limit(1500)
    till.set_invoice_default_terms("net_15")
    till.set_clerk_payout_limit(2500)
    till.set_clerk_daily_limit(10000)
    till.set_own_clerk_limits("Alex", (1200, 4000))  # staff-bound override; must be excluded
    till.set_devices(
        DeviceSettings(
            printer="Simulated Thermal 80",
            columns=32,
            drawer=True,
            scale_port="/dev/ttyUSB0",
            scale_baud=19200,
        )
    )
    till.set_tax(
        TaxSettings(
            enabled=True,
            included=True,
            rates=(TaxRate("trial_gst", "Trial GST", 500),),
            default="trial_gst",
        )
    )
    till.put_method(
        OtherMethod(
            key="market_token",
            name="Market Token",
            face=500,
            restricted=False,
            same_form=True,
            change=False,
            active=True,
        )
    )
    ReportStore(till.store).put_layout(
        Layout(
            report="sales",
            group="category",
            columns=DEFAULT_COLUMNS,
            period="week",
            name="Weekly Category Summary",
        )
    )

    # Synthetic trial operational/sensitive records that MUST NOT appear in config export:
    till.store.put_discount_code("777", Discount("code:777", 1000, 0))
    till.store.put_setting("backup.folder", str(backup_dir))
    till.store.put_drawer_count(
        DrawerCount(
            counted=15000,
            position=LedgerPosition("", 0, 0, 0, 0, 0),
        )
    )
    # Record a trial sale, stock movement, and catalog audit entry
    bread = till.products["bread"]
    sale = Sale(tax=till.tax, cash_step=till.cash_step)
    sale.add(bread)
    sale.pay_cash(sale.due)
    till.store.save_sale("trial-checkout-1", "Alex", sale)
    till.store.receive("bread", 5000, "Trial delivery")
    till.store.put_product(replace(bread, price=bread.price + 25), actor="Owner")


def test_full_round_trip_trial_to_fresh_production_with_migrated_catalog(tmp_path: Path) -> None:
    """Prove the full Issue #473 round-trip with restart persistence and idempotency."""
    logo_png = _synthetic_png(48, 24)
    trial_dir = tmp_path / "trial_profile"
    prod_dir = tmp_path / "prod_profile"
    export_dir = tmp_path / "usb_transfer"
    export_dir.mkdir()

    # 1. Customize synthetic trial profile (with sales, stock, audit, secrets, hardware bindings)
    trial_till = _open_clean_trial(trial_dir, with_products=True)
    try:
        _customize_synthetic_trial(trial_till, logo_png, tmp_path / "fake_backups")
        assert trial_till.store.sale_count() == 1
        assert trial_till.store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0] > 0
        assert trial_till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0] > 0

        # 2. Export config bundle as authenticated admin
        bundle, written_path = export_config(trial_till, actor="Owner", destination=export_dir)
        assert written_path is not None and written_path.is_file()
    finally:
        trial_till.close()

    # Verify exported JSON contains no transactional, secret, or host-backup data
    raw_text = written_path.read_text(encoding="utf-8")
    raw_json = json.loads(raw_text)
    assert raw_json["schema"] == CONFIG_SCHEMA
    assert raw_json["schema_version"] == CONFIG_SCHEMA_VERSION
    assert raw_json["config"]["shop"]["currency_precision"] == CURRENCY_PRECISION
    for forbidden_needle in (
        "trial-checkout-1",
        "Trial delivery",
        "777",
        "fake_backups",
        "argon2",
        "15000",
        "1200",
    ):
        assert forbidden_needle not in raw_text

    # 3. Initialize a fresh target profile and import representative synthetic business data via CSV
    prod_printer = ReceiptPrinterSimulator()
    prod_drawer = CashDrawerSimulator()
    prod_till = _open_clean_trial(prod_dir, with_products=False)
    prod_till.use_drawer(prod_drawer)
    try:
        prod_tax = TaxSettings(
            enabled=True,
            included=False,
            rates=(TaxRate("prod_vat", "Production VAT", 1000),),
            default="prod_vat",
        )
        prod_till.set_tax(prod_tax)

        csv_text = (
            "key,name,price,category,tax,stock\n"
            "oak_mug,Oak Mug,14.50,Homeware,prod_vat,20\n"
            "linen_tote,Linen Tote,22.00,Bags,prod_vat,15\n"
        )
        parsed = parse_csv_bytes(csv_text.encode("utf-8"))
        _, mapping = auto_map_headers(parsed.headers)
        dry_run = validate_import(parsed, mapping, {}, ("prod_vat",), mode="upsert")
        assert dry_run.can_commit
        prod_till.import_products(dry_run.commit_products, dry_run.stock_counts)
        assert set(prod_till.products) == {"oak_mug", "linen_tote"}
        assert prod_till.store.sale_count() == 0

        # 4. Load bundle, preview diff, and verify ownership + hardware review policies
        loaded = load_config_bundle(written_path)
        assert loaded == bundle
        preview = preview_config_import(prod_till, loaded, actor="Owner")
        assert preview.can_apply
        assert any(item.field == "branding.theme" for item in preview.changes)
        assert any(item.field == "branding.logo_png" for item in preview.changes)
        assert any(item.field == "shop.name" for item in preview.changes)
        # Tax must be preserved because migrated products + tax already exist on target
        assert any(item.field == "tax" and item.status == "preserved" for item in preview.preserved)
        assert not any(item.field == "tax" for item in preview.changes)
        # Hardware bindings must be surfaced for review/rebind and NOT auto-enabled
        hw_fields = {item.field for item in preview.hardware_review}
        assert hw_fields == {"device.printer", "device.drawer", "device.scale_port"}
        assert not any(item.field in hw_fields for item in preview.changes)

        # Zero hardware side effects during preview
        assert prod_printer.printed == []
        assert prod_drawer.pulses == 0

        # 5. Apply config import atomically
        result = import_config(prod_till, loaded, actor="Owner")
        assert result.applied_changes == len(preview.changes)
        assert result.preserved_count == 1
        assert result.hardware_review_count == 3
        assert result.logo_mirrored is True

        # Verify zero hardware side effects during import
        assert prod_printer.printed == []
        assert prod_drawer.pulses == 0

        # Verify final config matches intended selections
        assert prod_till.shop_profile == ShopProfile(
            name="Meadow Craft Market",
            receipt_header="100 Elm Way\nOpen Daily 9-5",
            receipt_footer="Thank you for visiting!",
            cash_step=5,
        )
        assert prod_till.branding == BrandingSettings(theme="berry_hut", logo_png=logo_png, receipt_logo=True)
        assert prod_till.weigh == WeighSettings(manual_weight_admin=True, manual_tare_admin=True, unit="lb")
        assert prod_till.custom_passcode is False
        assert prod_till.drawer_passcode is False
        assert prod_till.staff_discount_limit == 1500
        assert prod_till.invoice_default_terms == "net_15"
        assert prod_till.clerk_payout_limit == 2500
        assert prod_till.clerk_daily_limit == 10000
        assert prod_till.own_clerk_limits("Alex") is None
        # Portable device preferences applied; hardware bindings NOT silently activated!
        assert prod_till.devices == DeviceSettings(
            printer="",
            columns=32,
            drawer=False,
            scale_port="",
            scale_baud=19200,
        )
        # Custom payment method & report layout imported
        assert "market_token" in prod_till.others
        assert prod_till.others["market_token"].name == "Market Token"
        layouts = ReportStore(prod_till.store).layouts()
        assert [layout.name for layout in layouts] == ["Weekly Category Summary"]

        # Migrated business data & target tax untouched
        assert set(prod_till.store.products()) == {
            prod_till.products["oak_mug"],
            prod_till.products["linen_tote"],
        }
        assert prod_till.products["oak_mug"].price == 1450
        assert prod_till.products["linen_tote"].price == 2200
        assert prod_till.tax == prod_tax

        # Trial operational/secret records NOT restored
        assert prod_till.store.sale_count() == 0
        assert prod_till.store.drawer_count() is None
        assert prod_till.store.discount_codes() == {}
        assert prod_till.store.setting("backup.folder") == ""

        # Mirrored branding logo exists on disk
        logo_file = prod_dir / "branding" / "logo.png"
        assert logo_file.is_file()
        assert logo_file.read_bytes() == logo_png

        # 6. Repeated import is idempotent
        second_preview = preview_config_import(prod_till, loaded, actor="Owner")
        assert second_preview.changes == ()
        second_result = import_config(prod_till, loaded, actor="Owner")
        assert second_result.applied_changes == 0
    finally:
        prod_till.close()

    # 7. Restart persistence: reopen target till from disk and verify everything persisted
    reopened = open_trial(prod_dir, (), TaxSettings(), ())
    try:
        assert reopened.shop_profile.name == "Meadow Craft Market"
        assert reopened.shop_profile.cash_step == 5
        assert reopened.branding.theme == "berry_hut"
        assert reopened.branding.logo_png == logo_png
        assert reopened.branding.receipt_logo is True
        assert reopened.weigh.unit == "lb"
        assert reopened.staff_discount_limit == 1500
        assert reopened.invoice_default_terms == "net_15"
        assert reopened.devices == DeviceSettings(printer="", columns=32, drawer=False, scale_port="", scale_baud=19200)
        assert reopened.tax.rates[0].key == "prod_vat"
        assert (prod_dir / "branding" / "logo.png").read_bytes() == logo_png
    finally:
        reopened.close()


def test_fresh_empty_target_applies_tax_from_bundle(tmp_path: Path) -> None:
    """When a fresh target has no products, sales, or tax rates, bundle tax settings apply."""
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    dst = _open_clean_trial(tmp_path / "dst", with_products=False)
    try:
        desired_tax = TaxSettings(
            enabled=True,
            included=True,
            rates=(TaxRate("std", "Standard", 800),),
            default="std",
        )
        src.set_tax(desired_tax)
        bundle, _ = export_config(src, actor="Owner")
        preview = preview_config_import(dst, bundle, actor="Owner")
        assert any(item.field == "tax" for item in preview.changes)
        result = import_config(dst, bundle, actor="Owner")
        assert result.applied_changes >= 1
        assert dst.tax == desired_tax
    finally:
        src.close()
        dst.close()


def test_admin_boundary_enforced_at_service_and_ui_levels(tmp_path: Path) -> None:
    """Unauthenticated, unknown, inactive, and clerk callers are rejected at service and UI levels."""
    till = _open_clean_trial(tmp_path / "till", with_products=False)
    try:
        till.store.put_people([Person("InactiveAdmin", admin=True, passcode="", active=False)])
        bundle, bundle_path = export_config(till, actor="Owner", destination=tmp_path)
        assert bundle_path is not None

        for bad_actor in ("", "   ", "Alex", "Ghost", "InactiveAdmin"):
            with pytest.raises(AdminRequiredError):
                export_config(till, actor=bad_actor)
            with pytest.raises(AdminRequiredError):
                preview_config_import(till, bundle, actor=bad_actor)
            with pytest.raises(AdminRequiredError):
                import_config(till, bundle, actor=bad_actor)
    finally:
        till.close()

    # UI Controller level: clerk session cannot access config screen or invoke slots
    controller = Controller()
    try:
        assert "config" in ADMIN_SCREENS
        controller.start("Alex")
        assert controller._elevated is False
        controller.go("config")
        # Redirected to admin passcode lock, not allowed directly onto config screen
        assert controller._screen != "config"
        assert controller._lock is not None
        assert controller.config.view == {}

        # Direct slot invocations while unauthenticated/non-elevated do nothing
        controller.config.startExport()
        controller.config.startImport()
        controller.config.exportHere()
        controller.config.applyImport()
        assert controller.config.view == {}
    finally:
        controller._idle.stop()
        controller._poll.stop()
        controller.close()


@pytest.mark.parametrize(
    ("mutator", "expected_match"),
    [
        (lambda d: d.update({"schema": "other.app"}), "Unsupported configuration bundle schema"),
        (lambda d: d.update({"schema_version": 2}), "Unsupported configuration bundle version"),
        (lambda d: d.update({"schema_version": 0}), "between 1 and 999"),
        (lambda d: d.update({"unknown_root": 1}), "Unknown field"),
        (lambda d: d["config"]["shop"].update({"currency_precision": 3}), "Incompatible currency_precision"),
        (lambda d: d["config"]["shop"].update({"cash_step": 25}), "Unsupported cash_step"),
        (lambda d: d["config"]["branding"].update({"theme": "not_a_theme"}), "Unknown theme preset"),
        (
            lambda d: d["config"]["branding"].update({"logo_png_base64": "../secret.png"}),
            "path traversal",
        ),
        (
            lambda d: d["config"]["branding"].update({"logo_png_base64": "/etc/passwd"}),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["branding"].update({"logo_png_base64": base64.b64encode(b"not-a-png").decode()}),
            "valid PNG",
        ),
        (lambda d: d["config"].update({"passcode": "1234"}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"sales": []}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"recovery_key": "deadbeef"}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"access_json": {}}), "forbidden or secret-bearing"),
        (lambda d: d["config"]["hardware_bindings"].update({"printer": "../../etc/lp0"}), "path traversal"),
    ],
)
def test_invalid_malformed_secret_and_incompatible_bundles_rejected_without_mutating_target(
    tmp_path: Path, mutator: Any, expected_match: str
) -> None:
    """Every rejected bundle leaves the target till completely unchanged."""
    till = _open_clean_trial(tmp_path / "target", with_products=False)
    try:
        before_shop = till.shop_profile
        before_branding = till.branding
        bundle, _ = export_config(till, actor="Owner")
        payload = json.loads(serialize_config_bundle(bundle))
        mutator(payload)
        bad_file = tmp_path / "bad.napos-config.json"
        bad_file.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ConfigValidationError, match=expected_match):
            load_config_bundle(bad_file)

        assert till.shop_profile == before_shop
        assert till.branding == before_branding
    finally:
        till.close()


def test_corrupt_png_oversized_and_database_file_rejected(tmp_path: Path) -> None:
    """Corrupt PNG, oversized bundle, and SQLCipher/SQLite .db files are rejected cleanly."""
    till = _open_clean_trial(tmp_path / "target", with_products=False)
    try:
        # 1. Attempting to import a till.db file directly
        with pytest.raises(ConfigValidationError, match="--restore"):
            load_config_bundle(tmp_path / "target" / "till.db")

        # 2. Attempting to import a plain SQLite header renamed to .json
        fake_db = tmp_path / "renamed_db.json"
        fake_db.write_bytes(b"SQLite format 3\x00" + b"\x00" * 128)
        with pytest.raises(ConfigValidationError, match="--restore"):
            load_config_bundle(fake_db)

        # 3. Corrupt PNG bytes with valid PNG magic header
        bundle, _ = export_config(till, actor="Owner")
        payload = json.loads(serialize_config_bundle(bundle))
        corrupt_png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\xff" * 20
        payload["config"]["branding"]["logo_png_base64"] = base64.b64encode(corrupt_png).decode("ascii")
        corrupt_file = tmp_path / "corrupt_logo.napos-config.json"
        corrupt_file.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ConfigValidationError, match="corrupt"):
            load_config_bundle(corrupt_file)

        # 4. Oversized file (> 2 MiB)
        oversized = tmp_path / "huge.napos-config.json"
        oversized.write_bytes(b"{" + b" " * (MAX_CONFIG_BUNDLE_BYTES + 16) + b"}")
        with pytest.raises(ConfigValidationError, match="maximum size"):
            load_config_bundle(oversized)

        # 5. NaN / Infinity JSON constant rejected
        with pytest.raises(ConfigValidationError, match="JSON"):
            parse_config_bundle('{"schema": "napos.profile_config", "schema_version": NaN}')
    finally:
        till.close()


def test_atomic_rollback_on_mid_transaction_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """If any write fails mid-import, the entire transaction rolls back leaving target unchanged."""
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    dst = _open_clean_trial(tmp_path / "dst", with_products=False)
    try:
        src.set_shop_profile(ShopProfile(name="Updated Shop", cash_step=10))
        src.set_branding(BrandingSettings(theme="harbour_slate", logo_png=_synthetic_png(), receipt_logo=True))
        src.set_invoice_default_terms("net_30")
        bundle, _ = export_config(src, actor="Owner")

        before_shop = dst.store.shop_profile()
        before_branding = dst.store.branding()
        before_terms = dst.store.invoice_default_terms()

        def boom(_term: str) -> None:
            raise ValueError("simulated disk write failure")

        monkeypatch.setattr(dst.store, "put_invoice_default_terms", boom)

        with pytest.raises(Exception, match="simulated disk write failure"):
            import_config(dst, bundle, actor="Owner")

        # Earlier writes in the same transaction (shop_profile, branding) must be rolled back!
        assert dst.store.shop_profile() == before_shop
        assert dst.store.branding() == before_branding
        assert dst.store.invoice_default_terms() == before_terms
        assert dst.shop_profile == before_shop
        assert dst.branding == before_branding
        assert not (tmp_path / "dst" / "branding" / "logo.png").exists()
    finally:
        src.close()
        dst.close()


def test_config_screen_qml_workflow_and_idle_lock(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    """Exercise ConfigScreen.qml offscreen at 1024x768 through export, preview, import, and lock."""
    assert qt_app
    till, _ = open_past_setup(tmp_path / "ui_trial")
    printer = ReceiptPrinterSimulator()
    controller = Controller(till=till, printer=printer)
    view = make_view(controller)
    view.show()
    try:
        controller._importer.default_folder = tmp_path
        admin(controller, "settings")
        assert controller._screen == "settings"
        controller.go("config")
        QTest.qWait(40)
        assert controller._screen == "config"
        cfg_view = cast(dict[str, Any], controller.view)["config"]
        assert cfg_view["mode"] == "home"

        # Customize source profile, export via ConfigController UI
        till.set_shop_profile(ShopProfile(name="Harbour Bakery", cash_step=5))
        till.set_branding(BrandingSettings(theme="meadow_earth", logo_png=_synthetic_png(), receipt_logo=True))
        controller.config.startExport()
        QTest.qWait(20)
        assert cast(dict[str, Any], controller.view)["config"]["mode"] == "export"
        controller.config.exportHere()
        wait_for_background(controller)
        QTest.qWait(20)
        exported_path = Path(cast(dict[str, Any], controller.view)["config"]["lastExportPath"])
        assert exported_path.is_file()

        # Reset till settings, then import via ConfigController preview -> confirm
        till.set_shop_profile(ShopProfile(name="Blank Till", cash_step=1))
        till.set_branding(BrandingSettings(theme="default", logo_png=b"", receipt_logo=False))
        controller.config.startImport()
        QTest.qWait(20)
        assert cast(dict[str, Any], controller.view)["config"]["mode"] == "import_pick"

        controller.config.selectImportFile(str(exported_path))
        wait_for_background(controller)
        QTest.qWait(40)
        preview_state = cast(dict[str, Any], controller.view)["config"]
        assert preview_state["mode"] == "preview"
        assert preview_state["preview"]["changesCount"] >= 3
        assert preview_state["preview"]["canApply"] is True

        controller.config.applyImport()
        QTest.qWait(40)
        assert till.shop_profile.name == "Harbour Bakery"
        assert till.shop_profile.cash_step == 5
        assert till.branding.theme == "meadow_earth"
        assert till.branding.receipt_logo is True
        assert printer.printed == []

        # Idle lock clears transient mode and hides config view
        controller.config.startImport()
        assert cast(dict[str, Any], controller.view)["config"]["mode"] == "import_pick"
        controller.idle()
        QTest.qWait(20)
        assert controller._elevated is False
        assert controller.config.view == {}
        assert not qt_messages
    finally:
        view.setSource(QUrl())
        view.close()
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        till.close()


def test_demo_till_supports_config_preview_and_import() -> None:
    """In-memory demo till supports config export/preview/import cleanly without disk logo mirror."""
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, demo.people())
    try:
        till.set_branding(BrandingSettings(theme="harbour_slate", logo_png=_synthetic_png(), receipt_logo=True))
        bundle, path = export_config(till, actor=demo.ADMIN)
        assert path is None
        till.set_branding(BrandingSettings(theme="default", logo_png=b"", receipt_logo=False))
        result = import_config(till, bundle, actor=demo.ADMIN)
        assert result.applied_changes >= 2
        assert result.logo_mirrored is False
        assert till.branding.theme == "harbour_slate"
    finally:
        till.close()
