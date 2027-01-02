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
import ctypes
import errno
import json
import logging
import os
import stat
import struct
import sys
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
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
from napos.services import config_migration as config_migration_mod
from napos.services.config_migration import (
    AdminRequiredError,
    export_config,
    import_config,
    load_config_bundle,
    preview_config_import,
    write_config_bundle,
)
from napos.services.till import Till, open_demo, open_trial
from napos.ui import configuring as configuring_mod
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
    desired_tax = TaxSettings(
        enabled=True,
        included=True,
        rates=(TaxRate("std", "Standard", 800),),
        default="std",
    )
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_tax(desired_tax)
        bundle, _ = export_config(src, actor="Owner")
    finally:
        src.close()

    dst = _open_clean_trial(tmp_path / "dst", with_products=False)
    try:
        preview = preview_config_import(dst, bundle, actor="Owner")
        assert any(item.field == "tax" for item in preview.changes)
        result = import_config(dst, bundle, actor="Owner")
        assert result.applied_changes >= 1
        assert dst.tax == desired_tax
    finally:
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
    try:
        src.set_shop_profile(ShopProfile(name="Updated Shop", cash_step=10))
        src.set_branding(BrandingSettings(theme="harbour_slate", logo_png=_synthetic_png(), receipt_logo=True))
        src.set_invoice_default_terms("net_30")
        bundle, _ = export_config(src, actor="Owner")
    finally:
        src.close()

    dst = _open_clean_trial(tmp_path / "dst", with_products=False)
    try:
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
        assert result.logo_mirror_pending is False
        assert till.branding.theme == "harbour_slate"
    finally:
        till.close()


def test_stale_async_callbacks_ignored_on_cancel_reorder_and_session_transition(tmp_path: Path) -> None:
    """Canceled, reordered, or cross-session async callbacks must not mutate busy/preview/mode."""
    src_a = _open_clean_trial(tmp_path / "src_a", with_products=False)
    try:
        src_a.set_shop_profile(ShopProfile(name="Shop Alpha", cash_step=5))
        _, path_a = export_config(src_a, actor="Owner", destination=tmp_path / "bundle_a.napos-config.json")
    finally:
        src_a.close()

    src_b = _open_clean_trial(tmp_path / "src_b", with_products=False)
    try:
        src_b.set_shop_profile(ShopProfile(name="Shop Beta", cash_step=10))
        _, path_b = export_config(src_b, actor="Owner", destination=tmp_path / "bundle_b.napos-config.json")
        assert path_a is not None and path_b is not None
    finally:
        src_b.close()

    till, _ = open_past_setup(tmp_path / "target")
    till.store.put_people([Person("Manager", admin=True, passcode=till.people[demo.ADMIN].passcode, active=True)])
    till.people = {p.name: p for p in till.store.people()}
    controller = Controller(till=till)
    queued: list[tuple[Any, Any]] = []

    def fake_run_off_thread(work: Any, on_done: Any, **_kwargs: Any) -> None:
        queued.append((work, on_done))

    try:
        controller._importer.default_folder = tmp_path
        admin(controller, "settings")
        controller.go("config")
        controller.config._host.run_off_thread = fake_run_off_thread  # type: ignore[method-assign]

        # 1. Start import A, cancel, start import B, complete A before B -> A must not clear B's busy or replace it
        controller.config.startImport()
        controller.config.selectImportFile(str(path_a))
        assert len(queued) == 1
        assert controller.config._busy is True

        controller.config.cancelFlow()
        assert controller.config._mode == "home"
        assert controller.config._busy is False

        controller.config.startImport()
        controller.config.selectImportFile(str(path_b))
        assert len(queued) == 2
        assert controller.config._busy is True

        work_a, done_a = queued[0]
        done_a(work_a(), None)  # Stale completion of A!
        assert controller.config._busy is True
        assert controller.config._mode == "import_pick"
        assert controller.config._preview is None

        work_b, done_b = queued[1]
        done_b(work_b(), None)  # Current completion of B!
        assert controller.config._busy is False
        assert controller.config._mode == "preview"
        assert controller.config._bundle is not None
        assert controller.config._bundle.shop.name == "Shop Beta"

        # 2. Cancel while busy without starting another flow -> stale callback must not resurrect preview
        queued.clear()
        controller.config.cancelFlow()
        controller.config.startImport()
        controller.config.selectImportFile(str(path_a))
        controller.config.cancelFlow()
        work_c, done_c = queued.pop()
        done_c(work_c(), None)
        assert controller.config._mode == "home"
        assert controller.config._busy is False
        assert controller.config._preview is None

        # 3. Lock and re-authenticate as a different admin -> stale callback from previous session ignored
        controller.config.startImport()
        controller.config.selectImportFile(str(path_a))
        work_prev, done_prev = queued.pop()
        controller.idle()
        assert controller._elevated is False
        # Re-authenticate as Manager and return to config import_pick
        controller._elevated = True
        controller._admin_actor = "Manager"
        controller._screen = "config"
        controller.config.startImport()
        assert controller.config._mode == "import_pick"
        done_prev(work_prev(), None)
        assert controller.config._mode == "import_pick"
        assert controller.config._preview is None

        # 4. Stale export callback after cancel + startImport must not clear import's busy flag
        controller.config.cancelFlow()
        controller.config.startExport()
        controller.config.exportHere()
        work_exp, done_exp = queued.pop()
        controller.config.cancelFlow()
        controller.config.startImport()
        controller.config.selectImportFile(str(path_b))
        assert controller.config._busy is True
        done_exp(work_exp(), None)
        assert controller.config._busy is True
        assert controller.config._mode == "import_pick"
    finally:
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        till.close()


def test_stale_preview_requires_reconfirmation_when_target_changes(tmp_path: Path) -> None:
    """If target config changes between preview and apply, apply refreshes preview and requires re-confirmation."""
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_shop_profile(ShopProfile(name="Harbour Bakery", cash_step=5))
        bundle, bundle_path = export_config(src, actor="Owner", destination=tmp_path / "bundle.napos-config.json")
        assert bundle_path is not None
    finally:
        src.close()

    till, _ = open_past_setup(tmp_path / "target")
    controller = Controller(till=till)
    try:
        controller._importer.default_folder = tmp_path
        admin(controller, "settings")
        controller.go("config")
        controller.config.startImport()
        controller.config.selectImportFile(str(bundle_path))
        wait_for_background(controller)
        assert controller.config._mode == "preview"
        assert controller.config._preview is not None
        stale_fp = controller.config._preview.target_fingerprint

        # Mutate target config before operator confirms apply
        till.set_shop_profile(ShopProfile(name="Midway Edit", cash_step=10))

        # Service-level fingerprint guard rejects stale fingerprint
        with pytest.raises(ConfigValidationError, match="changed since preview"):
            import_config(till, bundle, actor=demo.ADMIN, expected_target_fingerprint=stale_fp)

        # UI applyImport refreshes preview and refuses to apply on first tap
        controller.config.applyImport()
        assert till.shop_profile.name == "Midway Edit"
        assert controller.config._mode == "preview"
        assert "changed since preview" in controller._message.lower()
        assert cast(dict[str, Any], controller.view)["messageGood"] is False
        assert controller.config._preview is not None
        assert controller.config._preview.target_fingerprint != stale_fp

        # Second tap confirms the refreshed preview and applies cleanly
        controller.config.applyImport()
        assert till.shop_profile.name == "Harbour Bakery"
        assert till.shop_profile.cash_step == 5
        assert cast(dict[str, Any], controller.view)["messageGood"] is True
    finally:
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        till.close()


def test_logo_sidecar_failures_reported_and_recovered_on_retry_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Denied logo write/replace/unlink must report mirror-pending and recover on retry/restart without duplicate audit."""
    logo_old = _synthetic_png(24, 12)
    logo_new = _synthetic_png(48, 24)
    src_with_logo = _open_clean_trial(tmp_path / "src_logo", with_products=False)
    try:
        src_with_logo.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_new, receipt_logo=True))
        bundle_with_logo, path_with_logo = export_config(
            src_with_logo, actor="Owner", destination=tmp_path / "with_logo.napos-config.json"
        )
        assert path_with_logo is not None
    finally:
        src_with_logo.close()

    src_no_logo = _open_clean_trial(tmp_path / "src_nologo", with_products=False)
    try:
        src_no_logo.set_branding(BrandingSettings(theme="meadow_earth", logo_png=b"", receipt_logo=False))
        bundle_no_logo, _ = export_config(src_no_logo, actor="Owner")
    finally:
        src_no_logo.close()

    # Case 1: Denied write on fresh target (no existing logo.png) + UI reports non-Good pending status
    fresh_dir = tmp_path / "fresh_target"
    fresh_till, _ = open_past_setup(fresh_dir)
    controller = Controller(till=fresh_till)
    real_write_bytes = Path.write_bytes
    try:
        controller._importer.default_folder = tmp_path
        admin(controller, "settings")
        controller.go("config")
        controller.config.startImport()
        controller.config.selectImportFile(str(path_with_logo))
        wait_for_background(controller)

        def deny_logo_write(self: Path, data: bytes) -> int:
            if ".logo-" in self.name:
                raise PermissionError("denied logo temp write")
            return real_write_bytes(self, data)

        monkeypatch.setattr(Path, "write_bytes", deny_logo_write)
        controller.config.applyImport()
        assert fresh_till.branding.logo_png == logo_new
        assert not (fresh_dir / "branding" / "logo.png").exists()
        assert cast(dict[str, Any], controller.view)["messageGood"] is False
        assert "logo sync is pending" in controller._message.lower()
    finally:
        monkeypatch.setattr(Path, "write_bytes", real_write_bytes)
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        fresh_till.close()

    # Case 2: Denied replace over an existing stale PNG -> logo_mirrored MUST be False, retry recovers without duplicate audit
    replace_dir = tmp_path / "replace_target"
    replace_till = _open_clean_trial(replace_dir, with_products=False)
    real_replace = Path.replace
    try:
        replace_till.set_branding(BrandingSettings(theme="default", logo_png=logo_old, receipt_logo=True))
        logo_file = replace_dir / "branding" / "logo.png"
        assert logo_file.read_bytes() == logo_old

        def deny_logo_replace(self: Path, target: Path) -> Path:
            if target == logo_file:
                raise PermissionError("denied logo replace")
            return real_replace(self, target)

        monkeypatch.setattr(Path, "replace", deny_logo_replace)
        res_fail = import_config(replace_till, bundle_with_logo, actor="Owner")
        assert replace_till.branding.logo_png == logo_new
        assert logo_file.read_bytes() == logo_old  # stale PNG still on disk
        assert res_fail.logo_mirrored is False
        assert res_fail.logo_mirror_pending is True
        assert any("mirror pending" in w.lower() for w in res_fail.warnings)
        audit_count_after_commit = replace_till.store.db.execute(
            "SELECT count(*) FROM catalog_audit WHERE kind = 'config import'"
        ).fetchone()[0]
        assert audit_count_after_commit == 1

        # Restore permissions and retry import: sidecar syncs with zero duplicate audit/DB writes
        monkeypatch.setattr(Path, "replace", real_replace)
        res_retry = import_config(replace_till, bundle_with_logo, actor="Owner")
        assert res_retry.applied_changes == 0
        assert res_retry.logo_mirrored is True
        assert res_retry.logo_mirror_pending is False
        assert logo_file.read_bytes() == logo_new
        audit_count_after_retry = replace_till.store.db.execute(
            "SELECT count(*) FROM catalog_audit WHERE kind = 'config import'"
        ).fetchone()[0]
        assert audit_count_after_retry == 1
    finally:
        monkeypatch.setattr(Path, "replace", real_replace)
        replace_till.close()

    # Case 3: Denied unlink when clearing logo -> pending reported; restart reconciles without duplicate audit
    unlink_dir = tmp_path / "unlink_target"
    unlink_till = _open_clean_trial(unlink_dir, with_products=False)
    real_unlink = Path.unlink
    try:
        unlink_till.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_old, receipt_logo=True))
        stale_logo = unlink_dir / "branding" / "logo.png"
        assert stale_logo.read_bytes() == logo_old

        def deny_logo_unlink(self: Path, missing_ok: bool = False) -> None:
            if self == stale_logo:
                raise PermissionError("denied logo unlink")
            real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", deny_logo_unlink)
        res_unlink_fail = import_config(unlink_till, bundle_no_logo, actor="Owner")
        assert unlink_till.branding.logo_png == b""
        assert stale_logo.exists()
        assert res_unlink_fail.logo_mirrored is False
        assert res_unlink_fail.logo_mirror_pending is True
        audit_before_restart = unlink_till.store.db.execute(
            "SELECT count(*) FROM catalog_audit WHERE kind = 'config import'"
        ).fetchone()[0]
        assert audit_before_restart == 1
    finally:
        monkeypatch.setattr(Path, "unlink", real_unlink)
        unlink_till.close()

    restarted = open_trial(unlink_dir, (), TaxSettings(), ())
    try:
        assert restarted.branding.logo_png == b""
        assert not (unlink_dir / "branding" / "logo.png").exists()
        audit_after_restart = restarted.store.db.execute(
            "SELECT count(*) FROM catalog_audit WHERE kind = 'config import'"
        ).fetchone()[0]
        assert audit_after_restart == 1
    finally:
        restarted.close()


def test_bounded_read_rejects_growth_after_stat_and_symlink_reparse_swaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """load_config_bundle enforces cap+1 bounded read after stat and rejects symlink/reparse swaps."""
    # 1. File grows past cap after lstat/fstat report a small size
    growing = tmp_path / "growing.napos-config.json"
    growing.write_bytes(b"{" + b" " * (MAX_CONFIG_BUNDLE_BYTES + 16384) + b"}")

    real_lstat = Path.lstat
    real_fstat = os.fstat

    def fake_small_lstat(self: Path) -> Any:
        st = real_lstat(self)
        if self == growing:
            return SimpleNamespace(st_mode=st.st_mode, st_size=128, st_ino=st.st_ino, st_dev=st.st_dev)
        return st

    def fake_small_fstat(fd: int) -> Any:
        st = real_fstat(fd)
        return SimpleNamespace(st_mode=st.st_mode, st_size=128, st_ino=st.st_ino, st_dev=st.st_dev)

    monkeypatch.setattr(Path, "lstat", fake_small_lstat)
    monkeypatch.setattr(os, "fstat", fake_small_fstat)
    with pytest.raises(ConfigValidationError, match="maximum size"):
        load_config_bundle(growing)
    monkeypatch.setattr(Path, "lstat", real_lstat)
    monkeypatch.setattr(os, "fstat", real_fstat)

    # 2. Direct symlink rejected
    real_bundle_file = tmp_path / "real.napos-config.json"
    real_bundle_file.write_text("{}", encoding="utf-8")
    link_path = tmp_path / "link.napos-config.json"
    try:
        link_path.symlink_to(real_bundle_file)
    except OSError:
        pytest.skip("symlinks unavailable on this platform")
    with pytest.raises(ConfigValidationError, match="symbolic link"):
        load_config_bundle(link_path)

    # 3. Symlink swapped in between lstat and os.open rejected (O_NOFOLLOW / ELOOP)
    swap_path = tmp_path / "swap.napos-config.json"
    swap_path.write_text("{}", encoding="utf-8")
    real_os_open = os.open

    def swap_to_symlink_before_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if Path(path) == swap_path:
            swap_path.unlink()
            swap_path.symlink_to(real_bundle_file)
        return real_os_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_to_symlink_before_open)
    with pytest.raises(ConfigValidationError, match="symbolic link"):
        load_config_bundle(swap_path)
    monkeypatch.setattr(os, "open", real_os_open)

    # 3b. Same symlink swap when O_NOFOLLOW is unavailable (Windows fallback path)
    swap_win_path = tmp_path / "swap_win.napos-config.json"
    swap_win_path.write_text("{}", encoding="utf-8")

    def swap_win_before_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if Path(path) == swap_win_path:
            swap_win_path.unlink()
            swap_win_path.symlink_to(real_bundle_file)
        return real_os_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "O_NOFOLLOW", 0, raising=False)
    monkeypatch.setattr(os, "open", swap_win_before_open)
    with pytest.raises(ConfigValidationError, match="symbolic link"):
        load_config_bundle(swap_win_path)
    monkeypatch.setattr(os, "open", real_os_open)
    monkeypatch.undo()

    # 4. Windows reparse-point attribute rejected cross-platform
    reparse_file = tmp_path / "reparse.napos-config.json"
    reparse_file.write_text("{}", encoding="utf-8")

    def fake_reparse_lstat(self: Path) -> Any:
        st = real_lstat(self)
        if self == reparse_file:
            return SimpleNamespace(
                st_mode=st.st_mode,
                st_size=st.st_size,
                st_ino=st.st_ino,
                st_dev=st.st_dev,
                st_file_attributes=0x0400,
            )
        return st

    monkeypatch.setattr(Path, "lstat", fake_reparse_lstat)
    with pytest.raises(ConfigValidationError, match="symbolic link"):
        load_config_bundle(reparse_file)
    monkeypatch.setattr(Path, "lstat", real_lstat)


def test_export_protects_existing_files_databases_and_disambiguates_same_second_collisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Export refuses databases/existing files and never overwrites on same-second collisions."""
    till = _open_clean_trial(tmp_path / "till", with_products=False)
    try:
        bundle, _ = export_config(till, actor="Owner")
        db_file = tmp_path / "till" / "till.db"
        db_before = db_file.read_bytes()

        # Refuses .db and non-.json targets without modifying them
        with pytest.raises(ValueError, match="database"):
            write_config_bundle(bundle, db_file)
        assert db_file.read_bytes() == db_before

        with pytest.raises(ValueError, match=r"\.json"):
            write_config_bundle(bundle, tmp_path / "notes.txt")

        # Refuses overwriting an existing .json file
        existing_json = tmp_path / "existing.napos-config.json"
        existing_json.write_text('{"keep": true}', encoding="utf-8")
        with pytest.raises(FileExistsError, match="already exists"):
            write_config_bundle(bundle, existing_json)
        assert existing_json.read_text(encoding="utf-8") == '{"keep": true}'

        # Same-second exports to the same folder produce distinct files without overwrite
        export_dir = tmp_path / "exports"
        export_dir.mkdir()
        fixed_now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        monkeypatch.setattr(config_migration_mod, "datetime", _FrozenDateTime)
        first = write_config_bundle(bundle, export_dir)
        second = write_config_bundle(bundle, export_dir)
        assert first != second
        assert first.name == "napos-config-20261231-120000Z.napos-config.json"
        assert second.name == "napos-config-20261231-120000Z-2.napos-config.json"
        assert first.is_file() and second.is_file()
    finally:
        till.close()


def test_crash_boundaries_preserve_transactions_and_db_logo_consistency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove DB, disk logo, and pre-existing sales/refunds/stock/audit/catalog stay consistent at each crash boundary."""
    logo_old = _synthetic_png(24, 12)
    logo_new = _synthetic_png(48, 24)
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_shop_profile(ShopProfile(name="North Star Goods", cash_step=10))
        src.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_new, receipt_logo=True))
        src.set_invoice_default_terms("net_30")
        bundle, _ = export_config(src, actor="Owner")
    finally:
        src.close()

    dst_dir = tmp_path / "dst"
    dst = _open_clean_trial(dst_dir, with_products=True)
    try:
        # Seed pre-existing branding logo, catalog/prices/tax, sale, refund, stock movement, and audit rows on target
        dst.set_branding(BrandingSettings(theme="default", logo_png=logo_old, receipt_logo=True))
        logo_file = dst_dir / "branding" / "logo.png"
        assert logo_file.read_bytes() == logo_old

        bread = dst.products["bread"]
        sale = Sale(tax=dst.tax, cash_step=dst.cash_step)
        sale.add(bread)
        sale.pay_cash(sale.due)
        sale_number = dst.store.save_sale("pre-existing-sale-1", "Alex", sale)
        quote = dst.store.quotes(sale_number, [1000])[0]
        dst.store.save_refund("pre-existing-refund-1", sale_number, "Alex", "Changed mind", quote)
        dst.store.receive("bread", 3000, "Pre-existing delivery")
        dst.store.put_product(replace(bread, price=bread.price + 50), actor="Owner")

        def snapshot_business_tables() -> dict[str, list[tuple[Any, ...]]]:
            db = dst.store.db
            return {
                "sale": db.execute("SELECT * FROM sale ORDER BY rowid").fetchall(),
                "sale_line": db.execute("SELECT * FROM sale_line ORDER BY rowid").fetchall(),
                "refund": db.execute("SELECT * FROM refund ORDER BY rowid").fetchall(),
                "stock_movement": db.execute("SELECT * FROM stock_movement ORDER BY rowid").fetchall(),
                "catalog_audit_non_import": db.execute(
                    "SELECT * FROM catalog_audit WHERE kind != 'config import' ORDER BY rowid"
                ).fetchall(),
                "product": db.execute("SELECT * FROM product ORDER BY rowid").fetchall(),
                "tax_rate": db.execute("SELECT * FROM tax_rate ORDER BY rowid").fetchall(),
            }

        baseline_tables = snapshot_business_tables()
        assert len(baseline_tables["sale"]) == 1
        assert len(baseline_tables["refund"]) == 1
        assert len(baseline_tables["stock_movement"]) > 0
        assert len(baseline_tables["catalog_audit_non_import"]) > 0
        before_shop = dst.store.shop_profile()
        before_branding = dst.store.branding()

        # Boundary 1: Failure BEFORE DB commit (stale fingerprint + corrupt asset)
        with pytest.raises(ConfigValidationError, match="changed since preview"):
            import_config(dst, bundle, actor="Owner", expected_target_fingerprint="0" * 64)
        corrupt_bundle = replace(
            bundle,
            branding=BrandingSettings(theme="berry_hut", logo_png=b"\x89PNG\r\n\x1a\nbad", receipt_logo=True),
        )
        with pytest.raises(ConfigValidationError, match="corrupt"):
            import_config(dst, corrupt_bundle, actor="Owner")
        assert dst.store.shop_profile() == before_shop
        assert dst.store.branding() == before_branding
        assert logo_file.read_bytes() == logo_old
        assert list((dst_dir / "branding").glob("*.tmp")) == []
        assert snapshot_business_tables() == baseline_tables

        # Boundary 2: Failure DURING SQLite commit (after all statements executed in transaction)
        from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

        orig_db = dst.store.db

        class _FailCommitDB:
            def __getattr__(self, name: str) -> Any:
                return getattr(orig_db, name)

            def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
                if sql.strip().upper() == "COMMIT":
                    raise sqlcipher.OperationalError("simulated commit I/O error")
                return orig_db.execute(sql, *args, **kwargs)

        dst.store.db = cast(Any, _FailCommitDB())
        try:
            with pytest.raises(config_migration_mod.SaveFailed):
                import_config(dst, bundle, actor="Owner")
        finally:
            dst.store.db = orig_db

        assert dst.store.shop_profile() == before_shop
        assert dst.store.branding() == before_branding
        assert dst.branding == before_branding
        assert logo_file.read_bytes() == logo_old
        assert list((dst_dir / "branding").glob("*.tmp")) == []
        assert snapshot_business_tables() == baseline_tables

        # Boundary 3: Failure DURING logo staging fsync -> zero orphaned temps, no torn logo, explicit pending warning
        real_fsync = os.fsync
        fsync_calls = 0

        def fail_logo_fsync(fd: int) -> None:
            nonlocal fsync_calls
            fsync_calls += 1
            raise OSError("simulated fsync failure")

        monkeypatch.setattr(os, "fsync", fail_logo_fsync)
        try:
            res_fsync_fail = import_config(dst, bundle, actor="Owner")
        finally:
            monkeypatch.setattr(os, "fsync", real_fsync)

        assert fsync_calls >= 1
        assert res_fsync_fail.logo_mirrored is False
        assert res_fsync_fail.logo_mirror_pending is True
        assert any("mirror pending" in w.lower() for w in res_fsync_fail.warnings)
        # No torn/partial logo.png and no orphaned temp files left behind
        assert logo_file.read_bytes() == logo_old
        assert list((dst_dir / "branding").glob("*.tmp")) == []
        assert snapshot_business_tables() == baseline_tables

        # Retry after fsync recovers reconciles disk logo to DB without duplicating audit rows or touching business data
        res_recovered = import_config(dst, bundle, actor="Owner")
        assert res_recovered.applied_changes == 0
        assert res_recovered.logo_mirrored is True
        assert res_recovered.logo_mirror_pending is False
        assert logo_file.read_bytes() == logo_new
        assert list((dst_dir / "branding").glob("*.tmp")) == []
        assert snapshot_business_tables() == baseline_tables
        audit_imports = dst.store.db.execute(
            "SELECT count(*) FROM catalog_audit WHERE kind = 'config import'"
        ).fetchone()[0]
        assert audit_imports == 1
    finally:
        dst.close()


def test_no_secret_or_host_path_leakage_in_export_preview_and_errors(tmp_path: Path) -> None:
    """Exported JSON, preview outputs, and error messages never leak secrets, keys, certs, or host OS paths."""
    till_dir = tmp_path / "synthetic_secret_till"
    backup_dir = tmp_path / "host_backup_vault"
    backup_dir.mkdir()
    till = _open_clean_trial(till_dir, with_products=False)
    try:
        # Place synthetic secret/cert artifacts in the till folder
        fake_cert_marker = "SYNTHETIC-TLS-CERT-DATA-DO-NOT-EXPORT"
        (till_dir / "tls.crt").write_text(fake_cert_marker, encoding="utf-8")
        (till_dir / "mtls.key").write_text("SYNTHETIC-MTLS-KEY-SECRET", encoding="utf-8")
        (till_dir / "access.json").write_text('{"secret_grant": "SYNTHETIC-ACCESS-GRANT"}', encoding="utf-8")
        till.store.put_setting("backup.folder", str(backup_dir))
        till.store.put_discount_code("999", Discount("code:999", 500, 0))
        till.set_shop_profile(ShopProfile(name="Cedar Lane Bakery", cash_step=5))
        till.set_branding(BrandingSettings(theme="meadow_earth", logo_png=_synthetic_png(), receipt_logo=True))

        key_hex = (till_dir / "till.key").read_bytes().hex() if (till_dir / "till.key").is_file() else ""
        owner_hash = till.people["Owner"].passcode

        bundle, exported_path = export_config(till, actor="Owner", destination=tmp_path)
        assert exported_path is not None
        exported_text = exported_path.read_text(encoding="utf-8")
    finally:
        till.close()

    # Preview output against a clean target must also be free of secrets/host paths
    target_till = _open_clean_trial(tmp_path / "clean_target", with_products=False)
    try:
        preview = preview_config_import(target_till, bundle, actor="Owner")
        preview_text = json.dumps(
            {
                "changes": [(i.section, i.field, i.current_value, i.incoming_value, i.note) for i in preview.changes],
                "preserved": [
                    (i.section, i.field, i.current_value, i.incoming_value, i.note) for i in preview.preserved
                ],
                "hardware": [
                    (i.section, i.field, i.current_value, i.incoming_value, i.note) for i in preview.hardware_review
                ],
                "warnings": list(preview.warnings),
                "errors": list(preview.blocking_errors),
            }
        )
    finally:
        target_till.close()

    secret_needles = [
        str(tmp_path),
        str(till_dir),
        str(backup_dir),
        "host_backup_vault",
        "synthetic_secret_till",
        fake_cert_marker,
        "SYNTHETIC-MTLS-KEY-SECRET",
        "SYNTHETIC-ACCESS-GRANT",
        "till.key",
        "access.json",
        "argon2",
        "code:999",
    ]
    if key_hex:
        secret_needles.append(key_hex)
    if owner_hash:
        secret_needles.append(owner_hash)

    for needle in secret_needles:
        assert needle not in exported_text
        assert needle not in preview_text

    # Error messages from missing read/export paths must not leak host-specific absolute OS paths
    missing_bundle = tmp_path / "nonexistent_dir_secret_name" / "missing.napos-config.json"
    with pytest.raises(ConfigValidationError) as read_exc:
        load_config_bundle(missing_bundle)
    assert str(tmp_path) not in str(read_exc.value)
    assert "nonexistent_dir_secret_name" not in str(read_exc.value)

    missing_export = tmp_path / "nonexistent_export_host_dir" / "out.napos-config.json"
    with pytest.raises(FileNotFoundError) as write_exc:
        write_config_bundle(bundle, missing_export)
    assert str(tmp_path) not in str(write_exc.value)
    assert "nonexistent_export_host_dir" not in str(write_exc.value)

    existing_export = tmp_path / "already_here.napos-config.json"
    existing_export.write_text("{}", encoding="utf-8")
    with pytest.raises(FileExistsError) as exists_exc:
        write_config_bundle(bundle, existing_export)
    assert str(tmp_path) not in str(exists_exc.value)


@pytest.mark.parametrize(
    ("mutator", "expected_match"),
    [
        (lambda d: d["config"].update({"till.key": "00" * 32}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"access.json": {"admin": True}}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"passcode_hash": "$argon2id$v=19"}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"tls_cert": "PEM"}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"mtls_cert": "PEM"}), "forbidden or secret-bearing"),
        (lambda d: d["config"].update({"backup_path": "/mnt/usb"}), "forbidden or secret-bearing"),
        (lambda d: d["config"]["shop"].update({"name": "/etc/passwd"}), "host-specific file path"),
        (lambda d: d["config"]["shop"].update({"name": r"C:\Users\owner\till.key"}), "host-specific file path"),
        (
            lambda d: d["config"]["shop"].update({"receipt_header": r"\\fileserver\share\header"}),
            "host-specific file path",
        ),
        (lambda d: d["config"]["shop"].update({"receipt_footer": r"..\..\secret.txt"}), "path traversal"),
        (
            lambda d: d["config"]["branding"].update({"logo_png_base64": r"C:\Users\shop\logo.png"}),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["branding"].update({"logo_png_base64": r"\\server\share\logo.png"}),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["hardware_bindings"].update({"printer": r"C:\Windows\System32\spool"}),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["hardware_bindings"].update({"scale_port": r"\\server\com1"}),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["tax"]["rates"].append({"key": "bad", "name": r"C:\tax.db", "points": 500}),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["payment_methods"].append(
                {
                    "key": "bad_m",
                    "name": "/var/pay",
                    "face": 0,
                    "restricted": False,
                    "same_form": False,
                    "change": False,
                    "active": True,
                }
            ),
            "host-specific file path",
        ),
        (
            lambda d: d["config"]["report_layouts"].append(
                {
                    "name": "../escape",
                    "report": "sales",
                    "group": "day",
                    "columns": list(DEFAULT_COLUMNS),
                    "period": "week",
                    "first_day": "",
                    "last_day": "",
                }
            ),
            "path traversal",
        ),
    ],
)
def test_cross_platform_host_paths_and_secret_keys_rejected_without_mutation(
    tmp_path: Path, mutator: Any, expected_match: str
) -> None:
    """POSIX/Windows host paths, UNC paths, traversal segments, and secret keys are rejected cleanly."""
    till = _open_clean_trial(tmp_path / "target", with_products=False)
    try:
        before_shop = till.shop_profile
        before_branding = till.branding
        bundle, _ = export_config(till, actor="Owner")
        payload = json.loads(serialize_config_bundle(bundle))
        mutator(payload)
        bad_file = tmp_path / "adversarial.napos-config.json"
        bad_file.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ConfigValidationError, match=expected_match):
            load_config_bundle(bad_file)

        assert till.shop_profile == before_shop
        assert till.branding == before_branding
    finally:
        till.close()


def test_portable_logo_mirror_path_is_cross_platform(tmp_path: Path) -> None:
    """Portable embedded PNG logo imports cleanly and mirrors to relative `branding/logo.png`."""
    logo_png = _synthetic_png(36, 18)
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_branding(BrandingSettings(theme="harbour_slate", logo_png=logo_png, receipt_logo=True))
        _, bundle_path = export_config(src, actor="Owner", destination=tmp_path / "portable.napos-config.json")
        assert bundle_path is not None
    finally:
        src.close()

    dst_dir = tmp_path / "dst"
    dst = _open_clean_trial(dst_dir, with_products=False)
    try:
        loaded = load_config_bundle(bundle_path)
        result = import_config(dst, loaded, actor="Owner")
        assert result.logo_mirrored is True
        assert result.logo_mirror_pending is False
        assert dst.branding_logo_path is not None
        assert dst.branding_logo_path.relative_to(dst_dir).as_posix() == "branding/logo.png"
        assert dst.branding_logo_path.read_bytes() == logo_png
    finally:
        dst.close()


def test_stale_preview_invalidation_on_catalog_tax_file_and_navigation_changes(tmp_path: Path) -> None:
    """Stale previews are rejected when target catalog/tax, bundle file on disk, or screen state changes."""
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_shop_profile(ShopProfile(name="Pinecone Market", cash_step=5))
        src.set_tax(TaxSettings(enabled=True, included=False, rates=(TaxRate("gst", "GST", 500),), default="gst"))
        bundle, bundle_path = export_config(src, actor="Owner", destination=tmp_path / "bundle.napos-config.json")
        assert bundle_path is not None
    finally:
        src.close()

    till, _ = open_past_setup(tmp_path / "target")
    controller = Controller(till=till)
    try:
        controller._importer.default_folder = tmp_path
        admin(controller, "settings")
        controller.go("config")

        # (a1) Target catalog changes between preview and apply (even when target already has products)
        controller.config.startImport()
        controller.config.selectImportFile(str(bundle_path))
        wait_for_background(controller)
        assert controller.config._mode == "preview"
        assert controller.config._preview is not None
        fp_before_catalog = controller.config._preview.target_fingerprint

        bread = till.products["bread"]
        till.store.put_product(replace(bread, price=bread.price + 100), actor=demo.ADMIN)

        with pytest.raises(ConfigValidationError, match="changed since preview"):
            import_config(till, bundle, actor=demo.ADMIN, expected_target_fingerprint=fp_before_catalog)

        controller.config.applyImport()
        assert till.shop_profile.name != "Pinecone Market"
        assert controller.config._mode == "preview"
        assert "changed since preview" in controller._message.lower()
        assert controller.config._preview is not None
        fp_after_catalog = controller.config._preview.target_fingerprint
        assert fp_after_catalog != fp_before_catalog

        # (a2) Target tax state changes between preview and apply
        till.set_tax(TaxSettings(enabled=True, included=True, rates=(TaxRate("vat", "VAT", 1200),), default="vat"))
        with pytest.raises(ConfigValidationError, match="changed since preview"):
            import_config(till, bundle, actor=demo.ADMIN, expected_target_fingerprint=fp_after_catalog)
        controller.config.applyImport()
        assert till.shop_profile.name != "Pinecone Market"
        assert controller.config._mode == "preview"
        assert "changed since preview" in controller._message.lower()

        # (b1) Bundle file contents/hash modified on disk between preview and apply
        mutated_bundle_path = tmp_path / "mutable.napos-config.json"
        mutated_bundle_path.write_text(bundle_path.read_text(encoding="utf-8"), encoding="utf-8")
        controller.config.startImport()
        controller.config.selectImportFile(str(mutated_bundle_path))
        wait_for_background(controller)
        assert controller.config._mode == "preview"

        mutated_payload = json.loads(mutated_bundle_path.read_text(encoding="utf-8"))
        mutated_payload["config"]["shop"]["name"] = "Tampered Market"
        mutated_bundle_path.write_text(json.dumps(mutated_payload), encoding="utf-8")

        controller.config.applyImport()
        assert till.shop_profile.name not in ("Pinecone Market", "Tampered Market")
        assert controller.config._mode == "home"
        assert "changed on disk since preview" in controller._message.lower()
        assert cast(dict[str, Any], controller.view)["messageGood"] is False

        # (b2) Bundle file mtime changed on disk (same contents) between preview and apply
        controller.config.startImport()
        controller.config.selectImportFile(str(mutated_bundle_path))
        wait_for_background(controller)
        assert controller.config._mode == "preview"
        st = mutated_bundle_path.stat()
        os.utime(mutated_bundle_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

        controller.config.applyImport()
        assert till.shop_profile.name != "Tampered Market"
        assert controller.config._mode == "home"
        assert "changed on disk since preview" in controller._message.lower()

        # (b3) Bundle file deleted from disk between preview and apply
        controller.config.startImport()
        controller.config.selectImportFile(str(mutated_bundle_path))
        wait_for_background(controller)
        assert controller.config._mode == "preview"
        mutated_bundle_path.unlink()

        controller.config.applyImport()
        assert till.shop_profile.name != "Tampered Market"
        assert controller.config._mode == "home"
        assert "no longer available on disk" in controller._message.lower()

        # (c) Screen/navigation state changes between preview and apply
        controller.config.startImport()
        controller.config.selectImportFile(str(bundle_path))
        wait_for_background(controller)
        assert controller.config._mode == "preview"

        controller.go("settings")
        assert controller._screen == "settings"
        assert controller.config._mode == "home"
        assert controller.config._preview is None
        controller.config.applyImport()
        assert till.shop_profile.name != "Pinecone Market"
    finally:
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        till.close()


def test_admin_expiry_deactivation_and_demotion_block_apply_without_mutation(tmp_path: Path) -> None:
    """Idle lockout, admin deactivation, and admin demotion between preview and apply block apply cleanly."""
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_shop_profile(ShopProfile(name="Maple Corner Store", cash_step=10))
        bundle, bundle_path = export_config(src, actor="Owner", destination=tmp_path / "bundle.napos-config.json")
        assert bundle_path is not None
    finally:
        src.close()

    # 1. UI idle lockout between preview and apply
    till_idle, _ = open_past_setup(tmp_path / "target_idle")
    ctrl_idle = Controller(till=till_idle)
    try:
        ctrl_idle._importer.default_folder = tmp_path
        admin(ctrl_idle, "settings")
        ctrl_idle.go("config")
        ctrl_idle.config.startImport()
        ctrl_idle.config.selectImportFile(str(bundle_path))
        wait_for_background(ctrl_idle)
        assert ctrl_idle.config._mode == "preview"

        before_shop = till_idle.shop_profile
        ctrl_idle.idle()
        assert ctrl_idle._elevated is False
        assert ctrl_idle.config._preview is None
        ctrl_idle.config.applyImport()
        assert till_idle.shop_profile == before_shop
        assert till_idle.store.shop_profile() == before_shop
    finally:
        ctrl_idle._idle.stop()
        ctrl_idle._poll.stop()
        ctrl_idle.close()
        till_idle.close()

    # 2. Admin deactivated between preview and apply (service + UI layers)
    till_deact, _ = open_past_setup(tmp_path / "target_deact")
    till_deact.store.put_people(
        [Person("BackupAdmin", admin=True, passcode=till_deact.people[demo.ADMIN].passcode, active=True)]
    )
    till_deact.people = {p.name: p for p in till_deact.store.people()}
    ctrl_deact = Controller(till=till_deact)
    try:
        ctrl_deact._importer.default_folder = tmp_path
        admin(ctrl_deact, "settings")
        ctrl_deact.go("config")
        ctrl_deact.config.startImport()
        ctrl_deact.config.selectImportFile(str(bundle_path))
        wait_for_background(ctrl_deact)
        assert ctrl_deact.config._mode == "preview"

        before_shop = till_deact.shop_profile
        # Deactivate the signed-in admin in the store
        deactivated = replace(till_deact.people[demo.ADMIN], active=False)
        till_deact.store.put_people([deactivated])

        with pytest.raises(AdminRequiredError):
            import_config(till_deact, bundle, actor=demo.ADMIN)

        ctrl_deact.config.applyImport()
        assert till_deact.shop_profile == before_shop
        assert till_deact.store.shop_profile() == before_shop
        assert ctrl_deact.config._mode == "home"
        assert ctrl_deact.config._preview is None
        assert "administrator" in ctrl_deact._message.lower()
    finally:
        ctrl_deact._idle.stop()
        ctrl_deact._poll.stop()
        ctrl_deact.close()
        till_deact.close()

    # 3. Admin demoted to non-admin clerk between preview and apply (service + UI layers)
    till_demote, _ = open_past_setup(tmp_path / "target_demote")
    till_demote.store.put_people(
        [Person("BackupAdmin", admin=True, passcode=till_demote.people[demo.ADMIN].passcode, active=True)]
    )
    till_demote.people = {p.name: p for p in till_demote.store.people()}
    ctrl_demote = Controller(till=till_demote)
    try:
        ctrl_demote._importer.default_folder = tmp_path
        admin(ctrl_demote, "settings")
        ctrl_demote.go("config")
        ctrl_demote.config.startImport()
        ctrl_demote.config.selectImportFile(str(bundle_path))
        wait_for_background(ctrl_demote)
        assert ctrl_demote.config._mode == "preview"

        before_shop = till_demote.shop_profile
        demoted = replace(till_demote.people[demo.ADMIN], admin=False)
        till_demote.store.put_people([demoted])

        with pytest.raises(AdminRequiredError):
            import_config(till_demote, bundle, actor=demo.ADMIN)

        ctrl_demote.config.applyImport()
        assert till_demote.shop_profile == before_shop
        assert till_demote.store.shop_profile() == before_shop
        assert ctrl_demote.config._mode == "home"
        assert ctrl_demote.config._preview is None
        assert "administrator" in ctrl_demote._message.lower()
    finally:
        ctrl_demote._idle.stop()
        ctrl_demote._poll.stop()
        ctrl_demote.close()
        till_demote.close()


def test_export_atomic_publish_races_preserve_unrelated_files_and_clean_only_owned_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Deterministic pre-publish races never clobber or delete unrelated files and clean only owned temps."""
    till = _open_clean_trial(tmp_path / "till", with_products=False)
    try:
        bundle, _ = export_config(till, actor="Owner")
        real_publish = config_migration_mod._publish_staged_file

        # Race (a1): explicit target populated by another writer immediately before atomic publish
        explicit_dir = tmp_path / "race_explicit"
        explicit_dir.mkdir()
        explicit_target = explicit_dir / "merchant.napos-config.json"
        unrelated_bytes = b'{"unrelated": "keep-explicit"}'
        injected_a1 = False

        def race_create_before_explicit(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            nonlocal injected_a1
            if not injected_a1:
                injected_a1 = True
                target.write_bytes(unrelated_bytes)
            real_publish(staged, target)

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", race_create_before_explicit)
        with pytest.raises(FileExistsError, match="already exists") as exc_a1:
            write_config_bundle(bundle, explicit_target)
        assert str(tmp_path) not in str(exc_a1.value)
        assert explicit_target.read_bytes() == unrelated_bytes
        assert list(explicit_dir.glob("*.tmp")) == []

        # Race (a2): folder export candidate #1 populated right before publish -> advances to -2 without clobbering
        folder_dir = tmp_path / "race_folder"
        folder_dir.mkdir()
        fixed_now = datetime(2026, 12, 31, 13, 30, 0, tzinfo=UTC)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        monkeypatch.setattr(config_migration_mod, "datetime", _FrozenDateTime)
        candidate_1 = folder_dir / "napos-config-20261231-133000Z.napos-config.json"
        unrelated_folder_bytes = b'{"unrelated": "keep-folder-slot"}'
        injected_a2 = False

        def race_create_before_folder_publish(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            nonlocal injected_a2
            if not injected_a2 and target == candidate_1:
                injected_a2 = True
                target.write_bytes(unrelated_folder_bytes)
            real_publish(staged, target)

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", race_create_before_folder_publish)
        published = write_config_bundle(bundle, folder_dir)
        assert published.name == "napos-config-20261231-133000Z-2.napos-config.json"
        assert candidate_1.read_bytes() == unrelated_folder_bytes
        assert load_config_bundle(published).shop == bundle.shop
        assert list(folder_dir.glob("*.tmp")) == []

        # Race (b): another writer creates unrelated JSON at target AND publish raises PermissionError with full path
        denied_dir = tmp_path / "race_denied_secret_dir"
        denied_dir.mkdir()
        denied_target = denied_dir / "export.napos-config.json"
        unrelated_denied_bytes = b'{"unrelated": "must-not-be-unlinked"}'

        def race_unrelated_and_deny(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            target.write_bytes(unrelated_denied_bytes)
            raise PermissionError(errno.EACCES, "Permission denied", str(target))

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", race_unrelated_and_deny)
        with (
            caplog.at_level(logging.WARNING, logger="napos.services.config_migration"),
            pytest.raises(PermissionError) as exc_b,
        ):
            write_config_bundle(bundle, denied_target)

        assert "Permission denied" in str(exc_b.value)
        assert str(tmp_path) not in str(exc_b.value)
        assert "race_denied_secret_dir" not in str(exc_b.value)
        assert denied_target.read_bytes() == unrelated_denied_bytes
        assert list(denied_dir.glob("*.tmp")) == []
        assert any("Configuration export failed" in rec.message for rec in caplog.records)

        # Fallback & fail-closed behavior when filesystem lacks RENAME_NOREPLACE / hard-link support
        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", real_publish)
        if sys.platform == "linux":

            def unsupported_renameat2(*_args: Any) -> int:
                ctypes.set_errno(errno.EOPNOTSUPP)
                return -1

            monkeypatch.setattr(config_migration_mod, "_get_linux_renameat2", lambda: unsupported_renameat2)
            fallback_dir = tmp_path / "link_fallback"
            fallback_dir.mkdir()
            fallback_target = fallback_dir / "via-link.napos-config.json"
            written_via_link = write_config_bundle(bundle, fallback_target)
            assert written_via_link == fallback_target
            assert load_config_bundle(written_via_link).shop == bundle.shop
            assert list(fallback_dir.glob("*.tmp")) == []

            # Hard-link fallback also refuses to overwrite an existing file
            with pytest.raises(FileExistsError, match="already exists"):
                write_config_bundle(bundle, fallback_target)
            assert list(fallback_dir.glob("*.tmp")) == []

            # When both renameat2 and os.link are unsupported, export fails closed without clobbering or leaking temps
            def fail_link(_src: Any, _dst: Any) -> None:
                raise OSError(errno.EOPNOTSUPP, "Operation not supported", str(fallback_dir))

            monkeypatch.setattr(os, "link", fail_link)
            existing_guard = fallback_dir / "existing_guard.napos-config.json"
            existing_guard.write_bytes(b'{"keep": 1}')
            with pytest.raises(OSError, match="atomic non-overwriting export") as exc_unsup:
                write_config_bundle(bundle, fallback_dir / "new-unsupported.napos-config.json")
            assert str(tmp_path) not in str(exc_unsup.value)
            assert existing_guard.read_bytes() == b'{"keep": 1}'
            assert not (fallback_dir / "new-unsupported.napos-config.json").exists()
            assert list(fallback_dir.glob("*.tmp")) == []
    finally:
        till.close()


def test_concurrent_exports_never_clobber_or_leave_temp_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Concurrent same-second folder exports and explicit-target exports never overwrite or leak temp files."""
    till = _open_clean_trial(tmp_path / "till", with_products=False)
    try:
        bundle, _ = export_config(till, actor="Owner")
        fixed_now = datetime(2026, 12, 31, 14, 0, 0, tzinfo=UTC)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        monkeypatch.setattr(config_migration_mod, "datetime", _FrozenDateTime)

        # 1. 8 concurrent folder exports in the same second all succeed with distinct valid files
        folder_dir = tmp_path / "concurrent_folder"
        folder_dir.mkdir()
        worker_count = 8
        barrier = threading.Barrier(worker_count)

        def export_to_folder() -> Path:
            barrier.wait(timeout=5.0)
            return write_config_bundle(bundle, folder_dir)

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(export_to_folder) for _ in range(worker_count)]
            results = [f.result(timeout=10.0) for f in futures]

        assert len(results) == worker_count
        assert len(set(results)) == worker_count
        for path in results:
            assert path.is_file()
            assert load_config_bundle(path).shop == bundle.shop
        assert list(folder_dir.glob("*.tmp")) == []

        # 2. 6 concurrent exports to the SAME explicit target: exactly one wins, others get FileExistsError
        explicit_dir = tmp_path / "concurrent_explicit"
        explicit_dir.mkdir()
        shared_target = explicit_dir / "shared.napos-config.json"
        contenders = 6
        barrier2 = threading.Barrier(contenders)

        def export_to_shared() -> Path | FileExistsError:
            barrier2.wait(timeout=5.0)
            try:
                return write_config_bundle(bundle, shared_target)
            except FileExistsError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=contenders) as pool:
            futures2 = [pool.submit(export_to_shared) for _ in range(contenders)]
            outcomes = [f.result(timeout=10.0) for f in futures2]

        winners = [o for o in outcomes if isinstance(o, Path)]
        exists_errors = [o for o in outcomes if isinstance(o, FileExistsError)]
        assert winners == [shared_target]
        assert len(exists_errors) == contenders - 1
        assert load_config_bundle(shared_target).shop == bundle.shop
        assert list(explicit_dir.glob("*.tmp")) == []
    finally:
        till.close()


def test_export_ui_sanitizes_permission_error_without_exposing_host_path(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Denied export publish errors are sanitized at both service and UI boundaries without exposing host paths."""
    _ = qt_app
    till, _ = open_past_setup(tmp_path / "till")
    export_dir = tmp_path / "private_host_export_folder"
    export_dir.mkdir()
    controller = Controller(till=till)
    try:
        controller._importer.default_folder = export_dir
        admin(controller, "settings")
        controller.go("config")
        controller.config.startExport()
        assert controller.config._picker is not None

        # 1. Service-layer denied publish carrying absolute target path
        def deny_publish(_staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", deny_publish)
        with caplog.at_level(logging.WARNING, logger="napos.services.config_migration"):
            controller.config.exportHere()
            wait_for_background(controller)

        assert controller.config._picker is not None
        assert "Permission denied" in controller._message
        assert "Permission denied" in controller.config._picker.error
        assert str(tmp_path) not in controller._message
        assert str(tmp_path) not in controller.config._picker.error
        assert "private_host_export_folder" not in controller._message
        assert "private_host_export_folder" not in controller.config._picker.error
        assert list(export_dir.glob("*.tmp")) == []
        assert any("Configuration export failed" in rec.message for rec in caplog.records)

        # 2. UI-boundary defense-in-depth if an unsanitized OSError ever escapes write_config_bundle
        def raw_denied_write(_bundle: Any, dest: Path) -> Path:
            raise PermissionError(errno.EACCES, "Permission denied", str(dest / "raw_secret_path.json"))

        monkeypatch.setattr(configuring_mod, "write_config_bundle", raw_denied_write)
        with caplog.at_level(logging.WARNING, logger="napos.ui.configuring"):
            controller.config.exportHere()
            wait_for_background(controller)

        assert controller.config._picker is not None
        assert "Permission denied" in controller._message
        assert str(tmp_path) not in controller._message
        assert "raw_secret_path" not in controller._message
        assert "private_host_export_folder" not in controller._message
        assert str(tmp_path) not in controller.config._picker.error
        assert "raw_secret_path" not in controller.config._picker.error
        assert any("Configuration UI I/O error" in rec.message for rec in caplog.records)
    finally:
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        till.close()


def test_export_ownership_guards_prevent_post_publish_target_chmod_and_substituted_temp_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Identity checks prevent post-publish target mutation/false success and never delete substituted temp files."""
    till = _open_clean_trial(tmp_path / "till", with_products=False)
    try:
        bundle, _ = export_config(till, actor="Owner")
        real_publish = config_migration_mod._publish_staged_file
        real_stage = config_migration_mod._stage_export_file

        # 1. Post-publish target swap: publish real export, rename it away, place unrelated 0644 JSON at target.
        # write_config_bundle must fail closed, never chmod the unrelated file to 0600, and never report success.
        post_swap_dir = tmp_path / "post_publish_swap"
        post_swap_dir.mkdir()
        target_path = post_swap_dir / "merchant.napos-config.json"
        moved_export = post_swap_dir / "moved-real-export.json"
        unrelated_target_bytes = b'{"unrelated": "post-publish-target-must-stay-0644"}'

        def swap_target_after_publish(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            real_publish(staged, target)
            target.rename(moved_export)
            target.write_bytes(unrelated_target_bytes)
            if os.name != "nt":
                os.chmod(target, 0o644)

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", swap_target_after_publish)
        with pytest.raises(OSError, match="published export target changed unexpectedly") as exc_post:
            write_config_bundle(bundle, target_path)

        assert str(tmp_path) not in str(exc_post.value)
        assert target_path.read_bytes() == unrelated_target_bytes
        if os.name != "nt":
            assert stat.S_IMODE(target_path.lstat().st_mode) == 0o644
            assert stat.S_IMODE(moved_export.lstat().st_mode) == 0o600
        assert load_config_bundle(moved_export).shop == bundle.shop
        assert list(post_swap_dir.glob("*.tmp")) == []

        # 2a. Pre-publish temp replacement during publish + injected PermissionError:
        # cleanup must NOT delete the unrelated replacement at the temp pathname.
        temp_swap_dir = tmp_path / "temp_swap_on_deny"
        temp_swap_dir.mkdir()
        denied_target = temp_swap_dir / "denied.napos-config.json"
        original_stage_aside = temp_swap_dir / "original-stage-aside.tmp"
        unrelated_temp_bytes = b'{"unrelated": "substituted-temp-must-survive"}'
        captured_temp_path: list[Path] = []

        def replace_temp_and_deny(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            captured_temp_path.append(staged.path)
            staged.path.rename(original_stage_aside)
            staged.path.write_bytes(unrelated_temp_bytes)
            raise PermissionError(errno.EACCES, "Permission denied", str(target))

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", replace_temp_and_deny)
        with (
            caplog.at_level(logging.WARNING, logger="napos.services.config_migration"),
            pytest.raises(PermissionError, match="Permission denied") as exc_deny,
        ):
            write_config_bundle(bundle, denied_target)

        assert str(tmp_path) not in str(exc_deny.value)
        assert len(captured_temp_path) == 1
        substituted_temp = captured_temp_path[0]
        unrelated_replacement_survived = (
            substituted_temp.exists() and substituted_temp.read_bytes() == unrelated_temp_bytes
        )
        original_stage_survived = original_stage_aside.exists()
        assert unrelated_replacement_survived is True
        assert original_stage_survived is True
        assert not denied_target.exists()
        assert any("Skipping cleanup of staged configuration export path" in rec.message for rec in caplog.records)

        # 2b. Pre-publish temp replacement immediately after staging (before _publish_staged_file runs):
        # write_config_bundle must fail closed without publishing the substituted temp or deleting it.
        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", real_publish)
        pre_swap_dir = tmp_path / "pre_publish_temp_swap"
        pre_swap_dir.mkdir()
        pre_swap_target = pre_swap_dir / "never-created.napos-config.json"
        pre_original_aside = pre_swap_dir / "pre-original-aside.tmp"
        pre_unrelated_bytes = b'{"unrelated": "must-not-be-published-or-deleted"}'
        pre_captured_temp: list[Path] = []

        def stage_then_swap(folder: Path, content: bytes) -> config_migration_mod._StagedExportFile:
            staged_ref = real_stage(folder, content)
            pre_captured_temp.append(staged_ref.path)
            staged_ref.path.rename(pre_original_aside)
            staged_ref.path.write_bytes(pre_unrelated_bytes)
            return staged_ref

        monkeypatch.setattr(config_migration_mod, "_stage_export_file", stage_then_swap)
        with pytest.raises(OSError, match="staged export file changed unexpectedly before publication") as exc_pre:
            write_config_bundle(bundle, pre_swap_target)

        assert str(tmp_path) not in str(exc_pre.value)
        assert not pre_swap_target.exists()
        assert len(pre_captured_temp) == 1
        assert pre_captured_temp[0].read_bytes() == pre_unrelated_bytes
        assert pre_original_aside.exists()

        # 3. Filesystem without verifiable file identity (st_ino == 0) must fail closed
        # and never unlink an unverifiable path or publish an unverified file.
        no_ino_dir = tmp_path / "no_inode_fail_closed"
        no_ino_dir.mkdir()
        unverifiable_file = no_ino_dir / "unverifiable.tmp"
        unverifiable_bytes = b'{"unverifiable": true}'
        unverifiable_file.write_bytes(unverifiable_bytes)
        unknown_ref = config_migration_mod._StagedExportFile(
            path=unverifiable_file,
            st_dev=0,
            st_ino=0,
            size=len(unverifiable_bytes),
        )
        assert not config_migration_mod._path_matches_staged_identity(
            unverifiable_file, unknown_ref, require_exact_size=True
        )
        config_migration_mod._cleanup_owned_staged_file(unknown_ref)
        assert unverifiable_file.exists()
        assert unverifiable_file.read_bytes() == unverifiable_bytes

        # Also verify _stage_export_file / write_config_bundle fail closed when fstat reports st_ino == 0.
        monkeypatch.setattr(config_migration_mod, "_stage_export_file", real_stage)
        real_fstat = os.fstat

        def zero_inode_fstat(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            return os.stat_result((st.st_mode, 0, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, st.st_size, 0, 0, 0))

        monkeypatch.setattr(config_migration_mod.os, "fstat", zero_inode_fstat)
        zero_ino_target = no_ino_dir / "zero-inode.napos-config.json"
        with pytest.raises(OSError, match="unable to verify staged export file identity") as exc_zero:
            write_config_bundle(bundle, zero_ino_target)
        assert str(tmp_path) not in str(exc_zero.value)
        assert not zero_ino_target.exists()
    finally:
        till.close()


def test_export_hardlink_fallback_rejects_staged_substitution_before_internal_lstat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forced hard-link fallback checks the original fstat identity and never publishes or deletes a substitute."""
    till = _open_clean_trial(tmp_path / "till", with_products=False)
    try:
        bundle, _ = export_config(till, actor="Owner")
        real_publish = config_migration_mod._publish_staged_file
        real_link_and_unlink = config_migration_mod._link_and_unlink_noreplace

        # Force the hard-link fallback path (simulating Linux without renameat2).
        monkeypatch.setattr(config_migration_mod, "_get_linux_renameat2", lambda: None)

        # Case 1: Substitute staged pathname immediately before real _publish_staged_file runs.
        fallback_pub_dir = tmp_path / "fallback_publish_swap"
        fallback_pub_dir.mkdir()
        fallback_pub_target = fallback_pub_dir / "export-pub.napos-config.json"
        pub_original_aside = fallback_pub_dir / "original-stage-pub.tmp"
        pub_substitute_bytes = b'{"unrelated": "fallback-publish-substitute"}'
        pub_captured_temp: list[Path] = []

        def swap_before_real_publish(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            pub_captured_temp.append(staged.path)
            staged.path.rename(pub_original_aside)
            staged.path.write_bytes(pub_substitute_bytes)
            real_publish(staged, target)

        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", swap_before_real_publish)
        with pytest.raises(OSError, match="staged export file changed unexpectedly before publication") as exc_pub:
            write_config_bundle(bundle, fallback_pub_target)

        assert str(tmp_path) not in str(exc_pub.value)
        assert not fallback_pub_target.exists()
        assert len(pub_captured_temp) == 1
        assert pub_captured_temp[0].exists()
        assert pub_captured_temp[0].read_bytes() == pub_substitute_bytes
        assert pub_original_aside.exists()

        # Case 2: Substitute staged pathname immediately before _link_and_unlink_noreplace's internal lstat.
        # On POSIX (including Linux with renameat2 disabled), this exercises _link_and_unlink_noreplace directly
        # through write_config_bundle; on Windows, invoke _link_and_unlink_noreplace directly with a staged file.
        monkeypatch.setattr(config_migration_mod, "_publish_staged_file", real_publish)
        fallback_link_dir = tmp_path / "fallback_link_swap"
        fallback_link_dir.mkdir()
        fallback_link_target = fallback_link_dir / "export-link.napos-config.json"
        link_original_aside = fallback_link_dir / "original-stage-link.tmp"
        link_substitute_bytes = b'{"unrelated": "fallback-link-substitute"}'
        link_captured_temp: list[Path] = []

        def swap_before_link_lstat(staged: config_migration_mod._StagedExportFile, target: Path) -> None:
            link_captured_temp.append(staged.path)
            staged.path.rename(link_original_aside)
            staged.path.write_bytes(link_substitute_bytes)
            real_link_and_unlink(staged, target)

        if sys.platform != "win32":
            monkeypatch.setattr(config_migration_mod, "_link_and_unlink_noreplace", swap_before_link_lstat)
            with pytest.raises(OSError, match="staged export file changed unexpectedly before publication") as exc_link:
                write_config_bundle(bundle, fallback_link_target)
            assert str(tmp_path) not in str(exc_link.value)
        else:
            staged_ref = config_migration_mod._stage_export_file(fallback_link_dir, b'{"staged": true}')
            with pytest.raises(OSError, match="staged export file changed unexpectedly before publication"):
                swap_before_link_lstat(staged_ref, fallback_link_target)

        assert not fallback_link_target.exists()
        assert len(link_captured_temp) == 1
        assert link_captured_temp[0].exists()
        assert link_captured_temp[0].read_bytes() == link_substitute_bytes
        assert link_original_aside.exists()
    finally:
        till.close()


def test_config_bundle_currency_round_trips_and_legacy_v1_compat(tmp_path: Path) -> None:
    """Export/load/preview/import preserve JPY, EUR, MXN(50), and SEK(100) currencies and stay compatible with legacy v1 bundles."""
    from napos.domain.money import active_currency, set_active_currency

    cases = [
        ("JPY", 1, 0, 5000, "Off (¥1)", "¥5,000"),
        ("EUR", 5, 2, 2500, "Nearest 5c", "€25.00"),
        ("MXN", 50, 2, 15000, "Nearest 50¢", "MX$150.00"),
        ("SEK", 100, 2, 20000, "Nearest 1 kr", "200.00 kr"),
    ]
    for idx, (code, step, expected_precision, payout_limit, expected_step_text, expected_limit_text) in enumerate(
        cases
    ):
        src = _open_clean_trial(tmp_path / f"src_{code}_{idx}", with_products=False)
        try:
            src.set_shop_profile(ShopProfile(name=f"Shop {code}", currency_code=code, cash_step=step))
            src.set_clerk_payout_limit(payout_limit)
            export_path = tmp_path / f"bundle_{code}.napos-config.json"
            bundle, written = export_config(src, actor="Owner", destination=export_path)
            assert written == export_path
            assert bundle.shop.currency_code == code
            assert bundle.shop.cash_step == step
            assert bundle.currency_precision == expected_precision

            raw_json = json.loads(export_path.read_text(encoding="utf-8"))
            assert raw_json["config"]["shop"]["currency_code"] == code
            assert raw_json["config"]["shop"]["currency_precision"] == expected_precision
            assert raw_json["config"]["shop"]["cash_step"] == step
        finally:
            src.close()

        loaded = load_config_bundle(export_path)
        assert loaded.shop.currency_code == code
        assert loaded.shop.cash_step == step
        assert loaded.currency_precision == expected_precision

        dst = _open_clean_trial(tmp_path / f"dst_{code}_{idx}", with_products=False)
        try:
            assert dst.shop_profile.currency_code == "USD"
            assert active_currency().code == "USD"
            preview = preview_config_import(dst, loaded, actor="Owner")
            assert preview.can_apply
            by_field = {item.field: item for item in preview.changes}
            assert "shop.currency" in by_field
            assert by_field["shop.currency"].current_value == "USD ($)"
            assert by_field["shop.currency"].incoming_value.startswith(f"{code} (")
            if step != 1:
                assert by_field["cash.step"].incoming_value == expected_step_text
            assert by_field["payouts.clerk_limit"].incoming_value == expected_limit_text

            import_config(dst, loaded, actor="Owner", expected_target_fingerprint=preview.target_fingerprint)
            assert dst.shop_profile.currency_code == code
            assert dst.shop_profile.cash_step == step
            assert active_currency().code == code
        finally:
            dst.close()

        # Verify restart persistence on the imported till.
        reopened = _open_clean_trial(tmp_path / f"dst_{code}_{idx}", with_products=False)
        try:
            assert reopened.shop_profile.currency_code == code
            assert reopened.shop_profile.cash_step == step
            assert active_currency().code == code
        finally:
            reopened.close()

    # Legacy v1 bundle omitting currency_code loads as USD with 2 decimals.
    legacy_raw = json.loads((tmp_path / "bundle_EUR.napos-config.json").read_text(encoding="utf-8"))
    del legacy_raw["config"]["shop"]["currency_code"]
    legacy_raw["config"]["shop"]["cash_step"] = 5
    legacy_raw["config"]["shop"]["currency_precision"] = 2
    legacy_bundle = parse_config_bundle(json.dumps(legacy_raw))
    assert legacy_bundle.shop.currency_code == "USD"
    assert legacy_bundle.currency_precision == 2

    # Invalid currency_code, mismatched precision, and invalid cash_step for the currency are rejected.
    bad_code = json.loads(json.dumps(legacy_raw))
    bad_code["config"]["shop"]["currency_code"] = "ZZZ"
    with pytest.raises(ConfigValidationError, match="Unsupported currency_code"):
        parse_config_bundle(json.dumps(bad_code))

    bad_jpy_precision = json.loads((tmp_path / "bundle_JPY.napos-config.json").read_text(encoding="utf-8"))
    bad_jpy_precision["config"]["shop"]["currency_precision"] = 2
    with pytest.raises(ConfigValidationError, match="Incompatible currency_precision"):
        parse_config_bundle(json.dumps(bad_jpy_precision))

    bad_usd_step = json.loads(json.dumps(legacy_raw))
    bad_usd_step["config"]["shop"]["currency_code"] = "USD"
    bad_usd_step["config"]["shop"]["cash_step"] = 50
    with pytest.raises(ConfigValidationError, match="Unsupported cash_step"):
        parse_config_bundle(json.dumps(bad_usd_step))

    bad_sek_step = json.loads((tmp_path / "bundle_SEK.napos-config.json").read_text(encoding="utf-8"))
    bad_sek_step["config"]["shop"]["cash_step"] = 5
    with pytest.raises(ConfigValidationError, match="Unsupported cash_step"):
        parse_config_bundle(json.dumps(bad_sek_step))

    set_active_currency("USD")


def test_config_import_enforces_currency_precision_lock_and_open_day_guards(tmp_path: Path) -> None:
    """Config import blocks 0<->2 decimal switches when precision-locked and blocks same-precision switches during open-day/parked-cart state."""
    from napos.domain.money import active_currency, set_active_currency
    from napos.domain.sale import ONE, Product

    # Prepare a USD bundle and an EUR bundle.
    usd_src = _open_clean_trial(tmp_path / "usd_src", with_products=False)
    try:
        usd_src.set_shop_profile(ShopProfile(name="USD Shop", currency_code="USD", cash_step=1))
        usd_bundle, _ = export_config(usd_src, actor="Owner")
    finally:
        usd_src.close()

    eur_src = _open_clean_trial(tmp_path / "eur_src", with_products=False)
    try:
        eur_src.set_shop_profile(ShopProfile(name="EUR Shop", currency_code="EUR", cash_step=5))
        eur_bundle, _ = export_config(eur_src, actor="Owner")
    finally:
        eur_src.close()

    # 1) Precision-locked JPY target till must block importing a USD bundle.
    jpy_target = _open_clean_trial(tmp_path / "jpy_target", with_products=False)
    try:
        jpy_target.set_shop_profile(ShopProfile(name="Tokyo Cafe", currency_code="JPY", cash_step=1))
        jpy_target.put_product(Product("matcha", "Matcha", 500, "Drinks"))
        assert jpy_target.currency_precision_locked is True

        preview = preview_config_import(jpy_target, usd_bundle, actor="Owner")
        assert not preview.can_apply
        assert any("0-decimal and 2-decimal" in err for err in preview.blocking_errors)
        with pytest.raises(ConfigValidationError, match="0-decimal and 2-decimal"):
            import_config(jpy_target, usd_bundle, actor="Owner")

        assert jpy_target.shop_profile.currency_code == "JPY"
        assert jpy_target.store.shop_profile().currency_code == "JPY"
        assert active_currency().code == "JPY"
        assert jpy_target.products["matcha"].price == 500
    finally:
        jpy_target.close()

    # 2) Same-precision USD -> EUR import must be blocked when a parked cart or open-day sale exists.
    usd_target = _open_clean_trial(tmp_path / "usd_target", with_products=False)
    try:
        coffee = Product("coffee", "Coffee", 450, "Drinks")
        usd_target.put_product(coffee)

        # Held parked cart blocks USD -> EUR import.
        sale = Sale(cash_step=1, tax=usd_target.tax, methods=usd_target.methods)
        sale.add(coffee, ONE)
        parked = usd_target.park("Alex", sale, "chk-parked-1")

        parked_preview = preview_config_import(usd_target, eur_bundle, actor="Owner")
        assert not parked_preview.can_apply
        assert any("parked" in err.casefold() for err in parked_preview.blocking_errors)
        with pytest.raises(ConfigValidationError, match="parked"):
            import_config(usd_target, eur_bundle, actor="Owner")
        assert usd_target.shop_profile.currency_code == "USD"
        assert active_currency().code == "USD"

        # Clear parked cart, complete a sale (open-day activity) -> still blocked.
        usd_target.discard_parked(parked.id)
        sale.pay_exact("Credit", 450)
        usd_target.complete("chk-open-1", "Alex", sale)

        open_preview = preview_config_import(usd_target, eur_bundle, actor="Owner")
        assert not open_preview.can_apply
        assert any("Close the day" in err for err in open_preview.blocking_errors)
        with pytest.raises(ConfigValidationError, match="Close the day"):
            import_config(usd_target, eur_bundle, actor="Owner")
        assert usd_target.shop_profile.currency_code == "USD"

        # Close day with zero drawer balance -> same-precision USD -> EUR import now succeeds.
        usd_target.store.close_day("Owner", usd_target.store.day_totals(), 0, 0)
        ready_preview = preview_config_import(usd_target, eur_bundle, actor="Owner")
        assert ready_preview.can_apply
        import_config(
            usd_target, eur_bundle, actor="Owner", expected_target_fingerprint=ready_preview.target_fingerprint
        )
        assert usd_target.shop_profile.currency_code == "EUR"
        assert active_currency().code == "EUR"
    finally:
        usd_target.close()
        set_active_currency("USD")


def test_config_controller_import_reconciles_close_denominations_on_currency_change(tmp_path: Path) -> None:
    """Applying a config bundle with a new currency via ConfigController reconciles close denominations and active currency."""
    from napos.domain.money import active_currency, set_active_currency
    from napos.services.day_close import denominations_for

    eur_src = _open_clean_trial(tmp_path / "eur_ui_src", with_products=False)
    try:
        eur_src.set_shop_profile(ShopProfile(name="Euro Bistro", currency_code="EUR", cash_step=5))
        bundle_path = tmp_path / "euro-bistro.napos-config.json"
        export_config(eur_src, actor="Owner", destination=bundle_path)
    finally:
        eur_src.close()

    till = _open_clean_trial(tmp_path / "usd_ui_target", with_products=False)
    controller = Controller(till)
    try:
        assert till.shop_profile.currency_code == "USD"
        assert active_currency().code == "USD"
        assert list(controller._closing_ctrl.close_denominations.keys()) == list(denominations_for("USD"))
        controller._closing_ctrl.close_denominations[25] = 4  # USD quarter count

        controller._importer.default_folder = tmp_path
        admin(controller, "settings")
        controller.go("config")
        controller.config.startImport()
        controller.config.selectImportFile(str(bundle_path))
        wait_for_background(controller)
        assert controller.config.view["mode"] == "preview"
        assert controller.config.view["preview"]["canApply"] is True

        controller.config.applyImport()
        assert till.shop_profile.currency_code == "EUR"
        assert active_currency().code == "EUR"
        assert list(controller._closing_ctrl.close_denominations.keys()) == list(denominations_for("EUR"))
        assert all(qty == 0 for qty in controller._closing_ctrl.close_denominations.values())
        assert controller._closing_ctrl.day_close.counted is None
    finally:
        controller._idle.stop()
        controller._poll.stop()
        controller.close()
        till.close()
        set_active_currency("USD")


def test_config_bundle_header_logo_round_trip_and_legacy_default(tmp_path: Path) -> None:
    """header_logo round-trips independently of receipt_logo, and legacy bundles without it default to False."""
    logo_png = _synthetic_png(48, 24)
    src = _open_clean_trial(tmp_path / "src", with_products=False)
    try:
        src.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_png, receipt_logo=False, header_logo=True))
        bundle, bundle_path = export_config(src, actor="Owner", destination=tmp_path / "header-logo.napos-config.json")
        assert bundle_path is not None
        raw = json.loads(bundle_path.read_text(encoding="utf-8"))
        assert raw["config"]["branding"]["header_logo"] is True
        assert raw["config"]["branding"]["receipt_logo"] is False
    finally:
        src.close()

    dst_dir = tmp_path / "dst"
    dst = _open_clean_trial(dst_dir, with_products=False)
    try:
        loaded = load_config_bundle(bundle_path)
        preview = preview_config_import(dst, loaded, actor="Owner")
        header_diff = [item for item in preview.changes if item.field == "branding.header_logo"]
        assert len(header_diff) == 1
        assert header_diff[0].current_value == "No"
        assert header_diff[0].incoming_value == "Yes"

        import_config(dst, loaded, actor="Owner", expected_target_fingerprint=preview.target_fingerprint)
        assert dst.branding == BrandingSettings(
            theme="berry_hut", logo_png=logo_png, receipt_logo=False, header_logo=True
        )

        # Legacy v1 bundle missing `config.branding.header_logo` parses cleanly and defaults to False
        legacy_payload = json.loads(serialize_config_bundle(bundle))
        del legacy_payload["config"]["branding"]["header_logo"]
        legacy_bundle = parse_config_bundle(json.dumps(legacy_payload))
        assert legacy_bundle.branding.has_logo is True
        assert legacy_bundle.branding.header_logo is False
        assert legacy_bundle.branding.receipt_logo is False

        # Non-boolean header_logo is rejected
        bad_payload = json.loads(serialize_config_bundle(bundle))
        bad_payload["config"]["branding"]["header_logo"] = "yes"
        with pytest.raises(ConfigValidationError, match="header_logo"):
            parse_config_bundle(json.dumps(bad_payload))
    finally:
        dst.close()
