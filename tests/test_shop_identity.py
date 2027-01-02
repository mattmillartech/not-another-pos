"""Regression tests for Issue #497: structured shop identity and reusable receipt/display fields."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import open_past_setup, wait_for_passcode
from ui_helpers import ScreenHarness

from napos.__main__ import till_for
from napos.devices import escpos
from napos.devices.base import PrinterReadiness
from napos.devices.printer import EscposPrinter, ReceiptPrinterSimulator
from napos.domain.branding import BrandingSettings
from napos.domain.config_bundle import (
    ConfigValidationError,
    parse_config_bundle,
    serialize_config_bundle,
)
from napos.domain.devices import DeviceSettings
from napos.domain.receipt import (
    ReceiptLine,
    format_gift_receipt,
    format_receipt,
    format_receipt_line,
    format_refund_receipt,
    sample_receipt,
)
from napos.domain.shop import IDENTITY_TOKENS, ShopProfile, resolve_identity_text
from napos.services.backups import snapshot
from napos.services.config_migration import (
    build_config_bundle,
    export_config,
    import_config,
    preview_config_import,
)
from napos.services.restore import restore
from napos.services.till import Till
from napos.ui.controller import Controller
from napos.ui.pictures import decode_logo
from napos.web.catalogue import Catalogue


class _MemoryTransport:
    """In-memory ESC/POS transport for simulated printer rendering without physical hardware."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        del deadline
        self.sent.append(data)

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        del deadline
        return PrinterReadiness("ready")

    def close(self) -> None:
        pass


def _synthetic_logo_png(width: int = 240, height: int = 90) -> bytes:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    for y in range(10, height - 10):
        for x in range(10, width - 10):
            image.setPixelColor(x, y, QColor(30, 80, 140, 255))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "PNG")
    return decode_logo(bytes(buf.data().data()))


def _decode_escpos_body_lines(payload: bytes) -> list[str]:
    """Extract the PC437 text lines from an ESC/POS receipt byte stream (no barcode/logo)."""
    assert payload.startswith(escpos.RESET + escpos.TABLE_437)
    assert payload.endswith(escpos.FEED_AND_CUT)
    body = payload[len(escpos.RESET + escpos.TABLE_437) : -len(escpos.FEED_AND_CUT)]
    barcode_idx = body.find(b"\n" + escpos.ALIGN_CENTER)
    if barcode_idx >= 0:
        body = body[:barcode_idx]
    return body.decode("cp437").splitlines()


def _type_lock(controller: Controller, code: str) -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _type_text(controller: Controller, text: str) -> None:
    controller.nameClear()
    for ch in text:
        if ch.isupper():
            controller.nameShift()
            controller.nameKey(ch.lower())
        else:
            controller.nameKey(ch)


# ----- 1. Domain: ShopProfile structured identity & safe token resolution -----


def test_shop_profile_structured_identity_validation_and_clerk_header_fallback() -> None:
    profile = ShopProfile(
        name="  North   Star Bakery  ",
        short_name="  North Star  ",
        phone="  (555)   019-2834 ",
        website="  northstar.example  ",
        address="  142 Maple St, Unit 2  ",
        social="  @northstarbake  ",
        receipt_header="  {address} \n  {phone} · {website}  ",
        receipt_footer="  Follow {social}  ",
        cash_step=5,
    )
    profile.check()
    clean = profile.normalized()
    assert clean.name == "North Star Bakery"
    assert clean.short_name == "North Star"
    assert clean.phone == "(555) 019-2834"
    assert clean.website == "northstar.example"
    assert clean.address == "142 Maple St, Unit 2"
    assert clean.social == "@northstarbake"
    assert clean.clerk_header_name == "North Star"

    fallback = replace(clean, short_name="")
    assert fallback.clerk_header_name == "North Star Bakery"

    for field in ("name", "short_name", "phone", "website", "address", "social", "receipt_footer"):
        with pytest.raises(ValueError, match="single line"):
            replace(clean, **{field: "Line 1\nLine 2"}).check()


def test_identity_token_resolution_literal_text_unset_omission_and_safety() -> None:
    full = ShopProfile(
        name="North Star Bakery",
        short_name="North Star",
        phone="(555) 019-2834",
        website="northstar.example",
        address="142 Maple St",
        social="@northstarbake",
    )

    # Literal text without supported tokens is preserved verbatim (including unknown braces).
    assert resolve_identity_text("Open Daily 8-5 {not_a_token}", full) == "Open Daily 8-5 {not_a_token}"
    assert resolve_identity_text("{{1+1}} <script>alert(1)</script>", full) == "{{1+1}} <script>alert(1)</script>"

    # Supported tokens resolve with surrounding literal text.
    assert resolve_identity_text("Call {phone} · {website}", full) == "Call (555) 019-2834 · northstar.example"
    assert resolve_identity_text("{address} | {social}", full) == "142 Maple St | @northstarbake"
    assert resolve_identity_text("{shop_name} ({short_name})", full) == "North Star Bakery (North Star)"

    # Optional unset fields collapse cleanly: no blank lines, no dangling separators, no unresolved tokens.
    partial = ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website="", address="", social="")
    assert resolve_identity_text("{address}", partial) == ""
    assert resolve_identity_text("Call {phone} · {website}", partial) == "Call (555) 019-2834"
    assert resolve_identity_text("{website} · Call {phone}", partial) == "Call (555) 019-2834"
    assert resolve_identity_text("Open 9-5 · {website} · {phone}", partial) == "Open 9-5 · (555) 019-2834"
    assert resolve_identity_text("Visit {website} today", partial) == ""
    assert resolve_identity_text("{address} | {social}", partial) == ""

    # Single-pass non-recursive substitution: a field containing another token stays literal.
    recursive_attempt = ShopProfile(name="Shop", phone="{website}", website="secret.example")
    assert resolve_identity_text("{phone}", recursive_attempt) == "{website}"

    # Receipts omit empty resolved header/footer lines and always use Full name as default shop name.
    receipt_profile = ShopProfile(
        name="North Star Bakery",
        short_name="NSB",
        phone="(555) 019-2834",
        website="",
        address="",
        social="",
        receipt_header="{address}\n{phone} · {website}",
        receipt_footer="Follow {social}",
    )
    item = format_receipt_line(ReceiptLine("Coffee", "", 1000, 0, 0, "", False, 275))
    lines = format_receipt(
        receipt_profile,
        number=12,
        clerk="Alex",
        when="2026-12-27 14:20",
        lines=[item],
        total=275,
        payments=(("Cash", 275, ""),),
    )
    assert lines[0] == "North Star Bakery"
    assert lines[1] == "(555) 019-2834"
    assert lines[2] == "Receipt #12  \u00b7  Alex"
    assert "" not in lines
    assert all("{" not in line and "}" not in line for line in lines)
    assert lines[-1] == "Cash  $2.75"  # unset footer omitted cleanly

    gift = format_gift_receipt(receipt_profile, number=12, clerk="Alex", when="2026-12-27 14:20", lines=["Coffee  x 1"])
    assert gift[0] == "North Star Bakery"
    assert gift[1] == "(555) 019-2834"
    assert "" not in gift

    refund = format_refund_receipt(
        receipt_profile,
        refund_id=3,
        sale_number=12,
        clerk="Alex",
        when="2026-12-27 14:25",
        lines=["Coffee  x 1  $2.75"],
        total=275,
        tenders=(("Cash", 275, ""),),
    )
    assert refund[0] == "North Star Bakery"
    assert refund[1] == "(555) 019-2834"
    assert "" not in refund


# ----- 2. Persistence, legacy upgrade, backup/restore, config export/import, web admin -----


def test_shop_identity_persists_across_restart_backup_restore_and_legacy_upgrade(tmp_path: Path) -> None:
    folder = tmp_path / "till-a"
    till, recovery = open_past_setup(folder)
    rich = ShopProfile(
        name="North Star Bakery",
        short_name="North Star",
        phone="(555) 019-2834",
        website="northstar.example",
        address="142 Maple St",
        social="@northstarbake",
        receipt_header="{address}\n{phone} · {website}",
        receipt_footer="Follow {social}",
        cash_step=5,
    )
    try:
        till.set_shop_profile(rich)
        # Complete one historical sale before any later identity/legacy edits
        sale_ctrl = Controller(till)
        try:
            sale_ctrl.start("Alex")
            sale_ctrl.tap("coffee")
            sale_ctrl.go("pay")
            sale_ctrl.quickCash(0)
            sale_ctrl.acceptCash()
            assert sale_ctrl.view["screen"] == "saved"
            saved_num = int(sale_ctrl.view["saved"]["receipt"])
        finally:
            sale_ctrl.close()
        saved_before = till.store.sale_receipt(saved_num)

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        assert till.backups is not None
        snapshot(till.backups.database, till.backups._key, backup_dir, 1_700_000_000.0)
    finally:
        till.close()

    # Restart preserves all structured identity fields and historical sale snapshot
    reopened = till_for(["--trial", str(folder)])
    try:
        assert reopened.shop_profile == rich
        assert reopened.store.sale_receipt(saved_num) == saved_before

        # Simulate legacy upgrade: remove new shop.* keys and keep literal free-text header/footer
        reopened.store.db.execute(
            "DELETE FROM setting WHERE name IN "
            "('shop.short_name', 'shop.phone', 'shop.website', 'shop.address', 'shop.social')"
        )
        reopened.store.db.execute(
            "INSERT OR REPLACE INTO setting VALUES ('shop.receipt_header', '99 Old Rd\n(555) 010-9999')"
        )
        reopened.store.db.execute(
            "INSERT OR REPLACE INTO setting VALUES ('shop.receipt_footer', 'Visit oldshop.example')"
        )
        reopened.store.db.commit()

        legacy = reopened.store.shop_profile()
        assert legacy.name == "North Star Bakery"
        assert legacy.receipt_header == "99 Old Rd\n(555) 010-9999"
        assert legacy.receipt_footer == "Visit oldshop.example"
        # Must NOT guess or parse contact values out of free-text headers/footers
        assert legacy.short_name == ""
        assert legacy.phone == ""
        assert legacy.website == ""
        assert legacy.address == ""
        assert legacy.social == ""
        assert legacy.clerk_header_name == "North Star Bakery"
    finally:
        reopened.close()

    # Backup/restore into a clean folder restores all structured identity fields intact
    backup_file = next(backup_dir.glob("napos-*.db"))
    restored_dir = tmp_path / "till-restored"
    restore(backup_file, restored_dir, lambda: " ".join(recovery))
    restored = till_for(["--trial", str(restored_dir)])
    try:
        assert restored.shop_profile == rich
    finally:
        restored.close()


def test_config_bundle_multi_till_sync_legacy_import_and_path_safety(tmp_path: Path) -> None:
    src, _ = open_past_setup(tmp_path / "till-src")
    dst, _ = open_past_setup(tmp_path / "till-dst")
    try:
        rich = ShopProfile(
            name="Harbourside Roasters",
            short_name="Harbour",
            phone="(555) 014-8820",
            website="https://harbour.example",
            address="88 Wharf Lane",
            social="instagram.com/harbourroast",
            receipt_header="{address}\n{phone} · {website}",
            receipt_footer="Tag {social}",
            cash_step=10,
        )
        src.set_shop_profile(rich)

        # Export portable config bundle & verify diff + apply to second till
        bundle_path = tmp_path / "merchant.napos-config.json"
        _, written = export_config(src, actor="Admin", destination=bundle_path, exported_at="2026-12-27T14:00:00+00:00")
        assert written is not None
        parsed = parse_config_bundle(written.read_bytes())
        assert parsed.shop == rich

        preview = preview_config_import(dst, parsed, actor="Admin")
        changed_fields = {item.field for item in preview.changes}
        for key in ("shop.short_name", "shop.phone", "shop.website", "shop.address", "shop.social"):
            assert key in changed_fields

        import_config(dst, parsed, actor="Admin")
        assert dst.shop_profile == rich
        assert dst.store.shop_profile() == rich

        # Legacy v1 bundle (omitting new identity keys) remains valid and loads cleanly
        legacy_raw = json.loads(serialize_config_bundle(build_config_bundle(src.store)))
        for key in ("short_name", "phone", "website", "address", "social"):
            legacy_raw["config"]["shop"].pop(key, None)
        legacy_parsed = parse_config_bundle(json.dumps(legacy_raw))
        assert legacy_parsed.shop.name == "Harbourside Roasters"
        assert legacy_parsed.shop.short_name == ""
        assert legacy_parsed.shop.phone == ""
        assert legacy_parsed.shop.website == ""
        assert legacy_parsed.shop.address == ""
        assert legacy_parsed.shop.social == ""

        # Reject path traversal / host paths in new structured identity fields
        bad_raw = json.loads(serialize_config_bundle(build_config_bundle(src.store)))
        bad_raw["config"]["shop"]["website"] = r"..\..\secret.txt"
        with pytest.raises(ConfigValidationError, match="path traversal"):
            parse_config_bundle(json.dumps(bad_raw))
    finally:
        src.close()
        dst.close()


def test_web_admin_exposes_updates_and_preserves_structured_shop_identity(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path / "till-web")
    try:
        till.set_shop_profile(
            ShopProfile(
                name="Corner Goods",
                short_name="Corner",
                phone="(555) 010-1234",
                website="corner.example",
                address="10 Main St",
                social="@cornergoods",
                receipt_footer="Thanks!",
                cash_step=1,
            )
        )
        editor = Catalogue(till, "Admin")
        snap = editor.snapshot()
        assert snap["shortName"] == "Corner"
        assert snap["phone"] == "(555) 010-1234"
        assert snap["website"] == "corner.example"
        assert snap["address"] == "10 Main St"
        assert snap["social"] == "@cornergoods"

        # Legacy web payload (without new identity keys) preserves existing structured identity fields
        legacy_req = {
            "shop": "Corner Market",
            "footer": "Thank you!",
            "previous": [snap["shop"], snap["footer"]],
            "products": [],
        }
        reviewed = editor.review(legacy_req)
        editor.approve(reviewed["token"])
        assert till.shop_profile.name == "Corner Market"
        assert till.shop_profile.short_name == "Corner"
        assert till.shop_profile.phone == "(555) 010-1234"
        assert till.shop_profile.address == "10 Main St"

        # Authenticated admin can update structured identity fields too
        snap2 = editor.snapshot()
        updated_req = {
            "shop": snap2["shop"],
            "shortName": "CMkt",
            "phone": "(555) 019-9999",
            "website": "market.example",
            "address": "20 Oak Ave",
            "social": "@cornermkt",
            "footer": snap2["footer"],
            "previous": [snap2["shop"], snap2["footer"]],
            "products": [],
        }
        reviewed2 = editor.review(updated_req)
        editor.approve(reviewed2["token"])
        assert till.shop_profile.short_name == "CMkt"
        assert till.shop_profile.phone == "(555) 019-9999"
        assert till.shop_profile.social == "@cornermkt"

        # Non-admin clerk is rejected
        with pytest.raises(ValueError):
            editor.snapshot(administrator="Alex")
    finally:
        till.close()


# ----- 3. Parity tests: live preview vs actual ESC/POS rendering on 58mm (32 cols) & 80mm (48 cols) -----


@pytest.mark.parametrize("columns", [32, 48])
def test_live_preview_matches_escpos_and_simulated_printer_on_narrow_widths(tmp_path: Path, columns: int) -> None:
    """Live preview matches ESC/POS wrapped/escaped output in both no-printer and simulated-printer modes."""
    till = till_for(["--trial", str(tmp_path / f"till-{columns}")])
    assert isinstance(till, Till)
    till.complete_setup("1234")
    try:
        till.set_devices(DeviceSettings(columns=columns))
        till.set_shop_profile(
            ShopProfile(
                name="Harbourside Artisan Bakery & Coffee House",
                short_name="Harbour",
                phone="(555) 014-2890",
                website="harbourside-bakery.example",
                address="1420 Harbourfront Promenade, Suite 4B",
                social="",  # unset optional field must never print blank lines or unresolved tokens
                receipt_header="{address}\n{phone} · {website} · {social}",
                receipt_footer="Returns within 14 days — Call {phone} · <b>Thanks</b>",
                cash_step=5,
            )
        )

        # 1. No-printer preview mode
        ctrl_no_printer = Controller(till, printer=None)
        ctrl_no_printer.now = lambda: datetime(2026, 12, 27, 14, 20).timestamp()
        try:
            ctrl_no_printer.start("Alex")
            ctrl_no_printer.go("shop")
            _type_lock(ctrl_no_printer, "1234")
            no_printer_view = ctrl_no_printer.view["shopSettings"]
            assert no_printer_view["hasPrinter"] is False
            assert no_printer_view["paperColumns"] == columns
            preview_lines = no_printer_view["preview"].splitlines()
            assert all(len(line) <= columns for line in preview_lines)
            assert "{social}" not in no_printer_view["preview"]
            assert "" not in preview_lines
            # Literal HTML-like text stays literal plain text (no stripping/execution)
            assert "<b>Thanks</b>" in no_printer_view["preview"]
        finally:
            ctrl_no_printer.close()

        # 2. Simulated ESC/POS printer rendering (in-memory transport, never physical print)
        transport = _MemoryTransport()
        escpos_printer = EscposPrinter(transport, columns=columns)
        logical_lines = sample_receipt(till.shop_profile, when="2026-12-27 14:20", clerk="Alex")
        escpos_printer.print_receipt(logical_lines)
        assert len(transport.sent) == 1
        printed_escpos_lines = _decode_escpos_body_lines(transport.sent[0])
        assert preview_lines == printed_escpos_lines

        # 3. ReceiptPrinterSimulator rendering matches logical lines passed by ShopController
        sim_printer = ReceiptPrinterSimulator()
        ctrl_sim = Controller(till, printer=sim_printer)
        ctrl_sim.now = lambda: datetime(2026, 12, 27, 14, 20).timestamp()
        try:
            ctrl_sim.start("Alex")
            ctrl_sim.go("shop")
            _type_lock(ctrl_sim, "1234")
            sim_view = ctrl_sim.view["shopSettings"]
            assert sim_view["hasPrinter"] is True
            assert sim_view["preview"].splitlines() == printed_escpos_lines
            sim_printer.print_receipt(ctrl_sim.shop._shop_preview_lines())
            assert escpos.render_receipt_lines(sim_printer.printed[0].lines, columns) == tuple(printed_escpos_lines)
        finally:
            ctrl_sim.close()
    finally:
        till.close()


# ----- 4. Real offscreen 1024x768 Qt/QML UI tests -----


def test_shop_identity_ui_field_picker_and_admin_auth_at_1024x768(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    """Test ShopScreen identity tab, NameScreen explicit field picker, and admin-only guards at 1024x768."""
    assert qt_app
    till = till_for(["--trial", str(tmp_path / "till-ui")])
    assert isinstance(till, Till)
    till.complete_setup("1234", shop=ShopProfile(name="North Star Bakery", cash_step=1))
    harness = ScreenHarness(till=till, messages=qt_messages, start_clerk="Alex")
    try:
        app = harness.app
        # Unauthenticated / non-elevated calls on SellScreen must be rejected silently
        assert app.view["screen"] == "sell"
        app.shop.setSection("identity")
        app.shop.editShortName()
        app.shop.editPhone()
        app.shop.editWebsite()
        app.shop.editAddress()
        app.shop.editSocial()
        app.shop.editReceiptHeader(0)
        app.shop.editReceiptFooter()
        assert app.view["naming"] == {}
        assert till.shop_profile.short_name == ""

        # Authenticate as admin and open Shop & receipts
        app.go("shop")
        _type_lock(app, "1234")
        QTest.qWait(50)
        assert app.view["screen"] == "shop"
        harness.clear()

        # Switch to Shop identity tab and verify all 6 structured fields fit cleanly at 1024x768
        harness.tap("Shop identity")
        QTest.qWait(50)
        assert app.shop.view["section"] == "identity"
        for expected in ("Full name", "Short name", "Phone", "Website", "Address", "Social"):
            harness.read(expected)
        harness.clear()

        # Edit Short name, Phone, and Website via touch keyboard
        app.shop.editShortName()
        _type_text(app, "North Star")
        app.nameOk()
        app.shop.editPhone()
        _type_text(app, "(555) 019-2834")
        app.nameOk()
        app.shop.editWebsite()
        _type_text(app, "northstar.example")
        app.nameOk()
        QTest.qWait(50)
        assert till.shop_profile.short_name == "North Star"
        assert till.shop_profile.phone == "(555) 019-2834"
        assert till.shop_profile.website == "northstar.example"
        harness.clear()

        # Switch back to Receipts & terms and open Receipt header with explicit field picker
        harness.tap("Receipts & terms")
        QTest.qWait(50)
        app.shop.editReceiptHeader(0)
        QTest.qWait(50)

        root = harness.view.rootObject()
        assert root is not None
        picker_row = root.findChild(QQuickItem, "identityFieldPickerRow")
        assert picker_row is not None and picker_row.isVisible()
        picker_rect = picker_row.mapRectToScene(QRectF(0, 0, picker_row.width(), picker_row.height()))
        assert picker_rect.left() >= 0 and picker_rect.right() <= 1024 and picker_rect.bottom() <= 246
        btn_rects: dict[str, QRectF] = {}
        for entry in IDENTITY_TOKENS:
            btn = harness.button(entry.label)
            assert btn.isVisible()
            rect = btn.mapRectToScene(QRectF(0, 0, btn.width(), btn.height()))
            assert rect.width() >= 48 and rect.height() >= 48
            assert rect.left() >= 0 and rect.right() <= 1024
            assert not any(rect.intersects(prev) for prev in btn_rects.values())
            btn_rects[entry.label] = rect

        # Reject arbitrary non-allowlisted tokens; insert supported tokens via real touch taps on picker chips
        app.nameInsert("{evil_script}")
        assert app.view["naming"]["text"] == ""
        for chip_label in ("Phone", "Website", "Social"):
            QTest.mouseClick(
                harness.view,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                btn_rects[chip_label].center().toPoint(),
            )
            QTest.qWait(30)
        assert app.view["naming"]["text"] == "{phone} \u00b7 {website} \u00b7 {social}"
        app.nameOk()
        QTest.qWait(50)

        # Live preview resolves set fields and omits unset {social} without dangling separator
        preview = app.shop.view["preview"]
        assert "North Star Bakery" in preview
        assert "(555) 019-2834 \u00b7 northstar.example" in preview
        assert "{social}" not in preview
        assert "{phone}" not in preview
        harness.clear()
    finally:
        harness.close()
        till.close()


@pytest.mark.parametrize("enable_logo", [False, True])
def test_clerk_header_short_name_and_long_fallback_at_1024x768(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path, enable_logo: bool
) -> None:
    """Clerk SellScreen header uses Short name with Full name fallback and coordinates cleanly with #491 logo."""
    assert qt_app
    till, _ = open_past_setup(tmp_path / f"till-header-{enable_logo}")
    long_clerk = "Bartholomew Featherstonehaugh"
    till.add_clerk(long_clerk)
    till.set_clerk_can_refund(long_clerk, True)
    till.set_clerk_payout_limit(5000)
    logo = _synthetic_logo_png()
    till.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo, receipt_logo=False, header_logo=enable_logo))

    # Case 1: Short name set -> clerk header uses Short name, receipt keeps Full name
    till.set_shop_profile(
        ShopProfile(
            name="Worshipful Company of Harbourside Bakers & Roasters",
            short_name="Harbour Bake",
        )
    )
    harness = ScreenHarness(till=till, messages=qt_messages, start_clerk=long_clerk)
    try:
        QTest.qWait(50)
        assert harness.app.sell["shop"] == "Harbour Bake"
        assert sample_receipt(till.shop_profile)[0] == "Worshipful Company of Harbourside Bakers & Roasters"

        root = harness.view.rootObject()
        assert root is not None
        title_item = root.findChild(QQuickItem, "headerTitleText")
        clerk_item = root.findChild(QQuickItem, "headerClerkName")
        assert title_item is not None and clerk_item is not None

        if enable_logo:
            assert clerk_item.isVisible()
            assert str(clerk_item.property("text")) == long_clerk
        else:
            assert title_item.isVisible()
            assert "Harbour Bake" in str(title_item.property("text"))
            assert long_clerk in str(title_item.property("text"))

        # Verify zero overlap or clipping in header at 1024x768
        header_words = [w for w in harness.words() if w.at.top() < 56]
        for idx, one in enumerate(header_words):
            assert one.at.left() >= 0 and one.at.right() <= 1024 and one.at.bottom() <= 56
            assert not any(one.at.intersects(other.at) for other in header_words[idx + 1 :])

        # Case 2: Missing Short name -> falls back to Full name cleanly with zero overlap
        till.set_shop_profile(replace(till.shop_profile, short_name=""))
        harness.app._emit()
        QTest.qWait(50)
        assert harness.app.sell["shop"] == "Worshipful Company of Harbourside Bakers & Roasters"
        if not enable_logo:
            assert title_item.isVisible()
            title_rect = title_item.mapRectToScene(QRectF(0, 0, title_item.width(), title_item.height()))
            assert title_rect.left() >= 0 and title_rect.right() <= 1024 and title_rect.bottom() <= 56
        else:
            assert clerk_item.isVisible()
            clerk_rect = clerk_item.mapRectToScene(QRectF(0, 0, clerk_item.width(), clerk_item.height()))
            assert clerk_rect.left() >= 0 and clerk_rect.right() <= 1024 and clerk_rect.bottom() <= 56
    finally:
        harness.close()
        till.close()
