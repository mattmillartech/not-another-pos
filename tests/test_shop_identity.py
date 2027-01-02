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
from napos.domain.shop import (
    IDENTITY_TOKENS,
    LEGACY_MAX_HEADER_TEXT_LEN,
    LEGACY_MAX_SHOP_TEXT_LEN,
    MAX_IDENTITY_FIELD_LEN,
    MAX_RECEIPT_LINE_LEN,
    MAX_SHOP_NAME_LEN,
    SHOP_FIELD_MAX_LENGTHS,
    ShopProfile,
    resolve_identity_text,
)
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
from napos.ui.state import Naming
from napos.web.catalogue import Catalogue, CatalogueError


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
        for bad_char in ("\x00", "\x1b", "\t", "\x07", "\x7f", "\x85"):
            with pytest.raises(ValueError, match="control characters"):
                replace(clean, **{field: f"abc{bad_char}def"}).check()

    # Receipt header allows newlines but rejects other control characters consistently with bundle parsing
    replace(clean, receipt_header="Line 1\nLine 2").check()
    for bad_char in ("\x00", "\x1b", "\t", "\x07", "\x7f", "\x85"):
        with pytest.raises(ValueError, match="control characters"):
            replace(clean, receipt_header=f"Line 1{bad_char}\nLine 2").check()

    # Centralized length limits enforced directly by ShopProfile.check()
    for field, limit in SHOP_FIELD_MAX_LENGTHS.items():
        replace(clean, **{field: "x" * limit}).check()
        with pytest.raises(ValueError, match=f"at most {limit}"):
            replace(clean, **{field: "x" * (limit + 1)}).check()
    replace(
        clean, receipt_header=("x" * LEGACY_MAX_SHOP_TEXT_LEN) + "\n" + ("y" * (LEGACY_MAX_SHOP_TEXT_LEN - 1))
    ).check()
    with pytest.raises(ValueError, match=f"at most {LEGACY_MAX_HEADER_TEXT_LEN}"):
        replace(clean, receipt_header="x" * (LEGACY_MAX_HEADER_TEXT_LEN + 1)).check()


def test_dynamic_token_updates_empty_clear_and_fallback(tmp_path: Path) -> None:
    """Editing or clearing identity fields dynamically updates receipts, previews, and fallbacks."""
    till, _ = open_past_setup(tmp_path / "till-dynamic")
    try:
        base = ShopProfile(
            name="North Star Bakery",
            short_name="North Star",
            phone="(555) 010-0001",
            website="v1.example",
            address="100 First Ave",
            social="@nsb_v1",
            receipt_header="{address}\n{phone} · {website}",
            receipt_footer="Follow {social}",
            cash_step=1,
        )
        till.set_shop_profile(base)
        ctrl = Controller(till)
        try:
            ctrl.start("Alex")
            ctrl.go("shop")
            _type_lock(ctrl, "1234")
            preview_v1 = ctrl.shop.build_view()["preview"]
            assert "100 First Ave" in preview_v1
            assert "(555) 010-0001 · v1.example" in preview_v1
            assert "Follow @nsb_v1" in preview_v1
            assert ctrl.shop.build_view()["clerkHeaderName"] == "North Star"

            # Dynamic update to structured fields updates resolved receipt & preview without editing templates
            till.set_shop_profile(
                replace(
                    base,
                    short_name="NSB",
                    phone="(555) 010-0002",
                    website="v2.example",
                    social="@nsb_v2",
                )
            )
            preview_v2 = ctrl.shop.build_view()["preview"]
            assert "(555) 010-0002 · v2.example" in preview_v2
            assert "Follow @nsb_v2" in preview_v2
            assert "(555) 010-0001" not in preview_v2
            assert ctrl.shop.build_view()["clerkHeaderName"] == "NSB"

            # Clearing all optional identity fields removes resolved header/footer lines and restores fallback
            till.set_shop_profile(
                replace(
                    till.shop_profile,
                    short_name="",
                    phone="",
                    website="",
                    address="",
                    social="",
                )
            )
            assert till.shop_profile.resolved_header_lines == ()
            assert till.shop_profile.resolved_footer == ""
            assert till.shop_profile.clerk_header_name == "North Star Bakery"
            preview_cleared = ctrl.shop.build_view()["preview"]
            assert "North Star Bakery" in preview_cleared
            assert "{" not in preview_cleared and "}" not in preview_cleared
            assert "" not in preview_cleared.splitlines()
            assert ctrl.shop.build_view()["clerkHeaderName"] == "North Star Bakery"

            # Fallback when both short_name and name are empty
            till.set_shop_profile(replace(till.shop_profile, name=""))
            assert till.shop_profile.clerk_header_name == ""
            assert ctrl.shop.build_view()["clerkHeaderName"] == "Not Another POS"
        finally:
            ctrl.close()
    finally:
        till.close()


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

    # Mixed set + unset tokens without explicit separators drop dangling optional labels/wrappers
    # while preserving independent literal/thank-you text.
    assert resolve_identity_text("Tel: {phone} Web: {website}", partial) == "Tel: (555) 019-2834"
    assert resolve_identity_text("{shop_name} ({short_name})", partial) == "North Star Bakery"
    assert resolve_identity_text("Call {phone} or visit {website}", partial) == "Call (555) 019-2834"
    assert resolve_identity_text("Tel: {phone} Web: {website} Thanks!", partial) == "Tel: (555) 019-2834 Thanks!"
    assert (
        resolve_identity_text("Thanks for shopping! Tel: {phone} Web: {website}", partial)
        == "Thanks for shopping! Tel: (555) 019-2834"
    )
    assert resolve_identity_text("Thanks for shopping! Web: {website}", partial) == "Thanks for shopping!"
    assert resolve_identity_text("Thank you for visiting. Follow {social}", partial) == "Thank you for visiting."
    assert resolve_identity_text("Thanks for shopping Web: {website}", partial) == "Thanks for shopping"
    assert resolve_identity_text("Visit {website}. Thank you!", partial) == "Thank you!"

    web_only = ShopProfile(name="North Star Bakery", phone="", website="northstar.example", social="@northstarbake")
    assert resolve_identity_text("Tel: {phone} Web: {website}", web_only) == "Web: northstar.example"
    assert resolve_identity_text("Call {phone} or visit {website}", web_only) == "visit northstar.example"
    # Preserved literal prefix before an unset first token must not leave an orphan conjunction (or/and/&),
    # while both token orders and preceding set segments keep needed conjunctions intact.
    assert (
        resolve_identity_text(
            "Thanks for shopping Call: {phone} or Web: {website}",
            ShopProfile(name="North Star Bakery", phone="", website="example.com"),
        )
        == "Thanks for shopping Web: example.com"
    )
    assert (
        resolve_identity_text(
            "Thanks for shopping Call: {phone} or Web: {website}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website=""),
        )
        == "Thanks for shopping Call: (555) 019-2834"
    )
    assert (
        resolve_identity_text(
            "Thanks for shopping Web: {website} or Call: {phone}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website=""),
        )
        == "Thanks for shopping Call: (555) 019-2834"
    )
    assert (
        resolve_identity_text(
            "Thanks for shopping Call: {phone} and Web: {website}",
            ShopProfile(name="North Star Bakery", phone="", website="example.com"),
        )
        == "Thanks for shopping Web: example.com"
    )
    assert (
        resolve_identity_text(
            "Thanks for shopping Call: {phone} & Web: {website}",
            ShopProfile(name="North Star Bakery", phone="", website="example.com"),
        )
        == "Thanks for shopping Web: example.com"
    )
    assert (
        resolve_identity_text(
            "Call: {phone} or Web: {website} or Social: {social}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website="", social="@northstarbake"),
        )
        == "Call: (555) 019-2834 or Social: @northstarbake"
    )
    assert (
        resolve_identity_text(
            "Thanks for shopping Call: {phone} or Web: {website} or Social: {social}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website="", social="@northstarbake"),
        )
        == "Thanks for shopping Call: (555) 019-2834 or Social: @northstarbake"
    )
    assert (
        resolve_identity_text(
            "Call: {phone} and Web: {website} & Social: {social}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website="", social="@northstarbake"),
        )
        == "Call: (555) 019-2834 & Social: @northstarbake"
    )
    assert (
        resolve_identity_text(
            "Visit {shop_name} · Call: {phone} or Web: {website}",
            ShopProfile(name="North Star Bakery", phone="", website="example.com"),
        )
        == "Visit North Star Bakery · Web: example.com"
    )
    assert (
        resolve_identity_text(
            "Visit {shop_name} · Call: {phone} or Web: {website}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website="example.com"),
        )
        == "Visit North Star Bakery · Call: (555) 019-2834 or Web: example.com"
    )
    assert (
        resolve_identity_text(
            "{shop_name} Call: {phone} or Web: {website}",
            ShopProfile(name="North Star Bakery", phone="", website="example.com"),
        )
        == "North Star Bakery Web: example.com"
    )
    assert (
        resolve_identity_text(
            "Phone: {phone}  Web: {website}  IG: {social}",
            ShopProfile(name="North Star Bakery", phone="(555) 019-2834", website="", social="@northstarbake"),
        )
        == "Phone: (555) 019-2834 IG: @northstarbake"
    )

    # Entirely unset cases (with and without labels) collapse cleanly while keeping independent thank-you text.
    empty_opt = ShopProfile(name="North Star Bakery")
    assert resolve_identity_text("Tel: {phone} Web: {website}", empty_opt) == ""
    assert resolve_identity_text("Call {phone} or visit {website}", empty_opt) == ""
    assert resolve_identity_text("Tel. {phone}", empty_opt) == ""
    assert resolve_identity_text("Phone number: {phone}", empty_opt) == ""
    assert (
        resolve_identity_text("Thanks for shopping! Tel: {phone} Web: {website}", empty_opt) == "Thanks for shopping!"
    )
    assert resolve_identity_text("Open daily Tel: {phone} Web: {website}", empty_opt) == "Open daily"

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


def test_identity_token_resolution_conjunction_spacing_adjacency_and_punctuation() -> None:
    """Dropped labeled tokens before stripped conjunctions preserve separating space without breaking adjacency or punctuation."""
    phone_only = ShopProfile(name="North Star Bakery", phone="555-1234", website="", address="", short_name="")
    web_only = ShopProfile(name="North Star Bakery", phone="", website="example.com", address="", short_name="")
    both_set = ShopProfile(
        name="North Star Bakery",
        short_name="NSB",
        phone="555-1234",
        website="example.com",
        address="",
    )
    all_unset = ShopProfile(name="North Star Bakery", phone="", website="", address="", short_name="")

    # All three conjunctions (or, and, &) with independent word prefix + dropped labeled token + unlabeled token
    for conj in ("or", "and", "&"):
        prefixed = f"Thanks for shopping Web: {{website}} {conj} {{phone}}"
        assert resolve_identity_text(prefixed, phone_only) == "Thanks for shopping 555-1234"
        assert resolve_identity_text(prefixed, web_only) == "Thanks for shopping Web: example.com"
        assert resolve_identity_text(prefixed, both_set) == f"Thanks for shopping Web: example.com {conj} 555-1234"
        assert resolve_identity_text(prefixed, all_unset) == "Thanks for shopping"

        # Preceding emitted token + dropped labeled token + stripped conjunction
        shop_prefixed = f"{{shop_name}} Web: {{website}} {conj} {{phone}}"
        assert resolve_identity_text(shop_prefixed, phone_only) == "North Star Bakery 555-1234"
        assert resolve_identity_text(shop_prefixed, both_set) == f"North Star Bakery Web: example.com {conj} 555-1234"

        # Unset prefix without independent words and standalone conjoined tokens
        labeled = f"Web: {{website}} {conj} {{phone}}"
        assert resolve_identity_text(labeled, phone_only) == "555-1234"
        assert resolve_identity_text(labeled, web_only) == "Web: example.com"
        assert resolve_identity_text(labeled, both_set) == f"Web: example.com {conj} 555-1234"
        assert resolve_identity_text(labeled, all_unset) == ""

        standalone = f"{{website}} {conj} {{phone}}"
        assert resolve_identity_text(standalone, phone_only) == "555-1234"
        assert resolve_identity_text(standalone, web_only) == "example.com"
        assert resolve_identity_text(standalone, both_set) == f"example.com {conj} 555-1234"
        assert resolve_identity_text(standalone, all_unset) == ""

    # Case-insensitive conjunctions and chained dropped tokens before unlabeled token
    assert (
        resolve_identity_text("Thanks for shopping Web: {website} OR {phone}", phone_only)
        == "Thanks for shopping 555-1234"
    )
    assert (
        resolve_identity_text("Thanks for shopping Web: {website} or {address} and {phone}", phone_only)
        == "Thanks for shopping 555-1234"
    )
    assert resolve_identity_text("Visit {website} or {phone}", phone_only) == "555-1234"
    assert resolve_identity_text("{phone}", phone_only) == "555-1234"
    assert resolve_identity_text("{phone}", all_unset) == ""

    # Intended adjacency is retained when no space/conjunction separated tokens
    assert resolve_identity_text("{shop_name}{website}{phone}", phone_only) == "North Star Bakery555-1234"
    assert resolve_identity_text("{shop_name}{website}{phone}", both_set) == "North Star Bakeryexample.com555-1234"
    assert resolve_identity_text("{shop_name}({short_name}){phone}", phone_only) == "North Star Bakery555-1234"
    assert resolve_identity_text("{shop_name}-{phone} {website}", phone_only) == "North Star Bakery-555-1234"
    assert (
        resolve_identity_text(
            "{shop_name}({short_name}) {website}",
            ShopProfile(name="North Star Bakery", short_name="NSB", website=""),
        )
        == "North Star Bakery(NSB)"
    )

    # Literal punctuation attaches cleanly without stray spaces while preserving opening wrappers
    assert (
        resolve_identity_text("Thanks for shopping Web: {website} or {phone}!", phone_only)
        == "Thanks for shopping 555-1234!"
    )
    assert (
        resolve_identity_text("Thanks for shopping Web: {website} or ({phone})", phone_only)
        == "Thanks for shopping (555-1234)"
    )
    assert resolve_identity_text("Call {phone} or {website}!", phone_only) == "Call 555-1234!"
    assert resolve_identity_text("{shop_name} ({short_name})!", phone_only) == "North Star Bakery!"
    assert resolve_identity_text("{shop_name} ({short_name}): {phone}", phone_only) == "North Star Bakery: 555-1234"
    assert resolve_identity_text("{shop_name}: {phone} {website}", phone_only) == "North Star Bakery: 555-1234"
    assert resolve_identity_text("Thanks for shopping! Web: {website} or {phone}", phone_only) == (
        "Thanks for shopping! 555-1234"
    )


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
        ctrl_render = Controller(till)
        try:
            rendered_before = ctrl_render._receipt_for_saved(saved_before)
            gift_before = ctrl_render._gift_receipt_for_saved(saved_before)
        finally:
            ctrl_render.close()
        assert rendered_before[0] == "North Star Bakery"
        assert "142 Maple St" in rendered_before
        assert "(555) 019-2834 · northstar.example" in rendered_before
        assert "Follow @northstarbake" in rendered_before

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        assert till.backups is not None
        snapshot(till.backups.database, till.backups._key, backup_dir, 1_700_000_000.0)

        # Edit structured identity after sale: historical sale accounting stays intact and rebuilt receipt resolves cleanly
        edited_profile = replace(
            rich,
            short_name="NSB",
            phone="(555) 019-7777",
            website="newstar.example",
            social="",
        )
        till.set_shop_profile(edited_profile)
        saved_after_edit = till.store.sale_receipt(saved_num)
        assert saved_after_edit == saved_before
        ctrl_after_edit = Controller(till)
        try:
            rendered_after_edit = ctrl_after_edit._receipt_for_saved(saved_after_edit)
            gift_after_edit = ctrl_after_edit._gift_receipt_for_saved(saved_after_edit)
        finally:
            ctrl_after_edit.close()
        assert rendered_after_edit[0] == "North Star Bakery"
        assert "142 Maple St" in rendered_after_edit
        assert "(555) 019-7777 · newstar.example" in rendered_after_edit
        assert "(555) 019-2834" not in "\n".join(rendered_after_edit)
        assert "@northstarbake" not in "\n".join(rendered_after_edit)
        assert "" not in rendered_after_edit
        assert all("{" not in line and "}" not in line for line in rendered_after_edit)
        assert "(555) 019-7777 · newstar.example" in gift_after_edit
        assert "" not in gift_after_edit

        # Restore original rich profile before restart assertion below
        till.set_shop_profile(rich)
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

    # Backup/restore into a clean folder restores all structured identity fields and historical receipt rendering intact
    backup_file = next(backup_dir.glob("napos-*.db"))
    restored_dir = tmp_path / "till-restored"
    restore(backup_file, restored_dir, lambda: " ".join(recovery))
    restored = till_for(["--trial", str(restored_dir)])
    try:
        assert restored.shop_profile == rich
        restored_saved = restored.store.sale_receipt(saved_num)
        assert restored_saved == saved_before
        ctrl_restored = Controller(restored)
        try:
            assert ctrl_restored._receipt_for_saved(restored_saved) == rendered_before
            assert ctrl_restored._gift_receipt_for_saved(restored_saved) == gift_before
        finally:
            ctrl_restored.close()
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

        # Replaying the exact same bundle import is idempotent (zero changes)
        replay_preview = preview_config_import(dst, parsed, actor="Admin")
        assert replay_preview.changes == ()
        replay_result = import_config(dst, parsed, actor="Admin")
        assert replay_result.applied_changes == 0
        assert dst.shop_profile == rich

        # Legacy v1 bundle (omitting new identity keys) remains valid, migrates cleanly, and replays idempotently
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

        legacy_dst, _ = open_past_setup(tmp_path / "till-legacy-dst")
        try:
            import_config(legacy_dst, legacy_parsed, actor="Admin")
            assert legacy_dst.shop_profile.name == "Harbourside Roasters"
            assert legacy_dst.shop_profile.short_name == ""
            assert legacy_dst.shop_profile.phone == ""
            assert preview_config_import(legacy_dst, legacy_parsed, actor="Admin").changes == ()
            assert import_config(legacy_dst, legacy_parsed, actor="Admin").applied_changes == 0

            # Valid legacy v1 bundle with pre-PR 160-char shop.name/receipt_footer and 320-char receipt_header
            # restores safely without silent truncation and remains editable on unrelated fields.
            legacy_long_name = "N" * LEGACY_MAX_SHOP_TEXT_LEN
            legacy_long_footer = "F" * LEGACY_MAX_SHOP_TEXT_LEN
            legacy_long_header = ("H" * LEGACY_MAX_SHOP_TEXT_LEN) + "\n" + ("J" * (LEGACY_MAX_SHOP_TEXT_LEN - 1))
            assert len(legacy_long_header) == LEGACY_MAX_HEADER_TEXT_LEN
            legacy_long_raw = json.loads(serialize_config_bundle(build_config_bundle(src.store)))
            for key in ("short_name", "phone", "website", "address", "social"):
                legacy_long_raw["config"]["shop"].pop(key, None)
            legacy_long_raw["config"]["shop"]["name"] = legacy_long_name
            legacy_long_raw["config"]["shop"]["receipt_footer"] = legacy_long_footer
            legacy_long_raw["config"]["shop"]["receipt_header"] = legacy_long_header
            legacy_long_parsed = parse_config_bundle(json.dumps(legacy_long_raw))
            assert legacy_long_parsed.shop.name == legacy_long_name
            assert legacy_long_parsed.shop.receipt_footer == legacy_long_footer
            assert legacy_long_parsed.shop.receipt_header == legacy_long_header

            import_config(legacy_dst, legacy_long_parsed, actor="Admin")
            assert legacy_dst.shop_profile.name == legacy_long_name
            assert legacy_dst.shop_profile.receipt_footer == legacy_long_footer
            assert legacy_dst.shop_profile.receipt_header == legacy_long_header
            assert import_config(legacy_dst, legacy_long_parsed, actor="Admin").applied_changes == 0

            # Editing an unrelated structured field preserves the restored legacy lengths intact.
            legacy_dst.set_shop_profile(replace(legacy_dst.shop_profile, phone="(555) 019-2834"))
            assert legacy_dst.shop_profile.name == legacy_long_name
            assert legacy_dst.shop_profile.receipt_footer == legacy_long_footer
            assert legacy_dst.shop_profile.phone == "(555) 019-2834"
        finally:
            legacy_dst.close()

        # Max-length boundary and control character rejection in bundle parsing using centralized limits
        for key in ("name", "short_name", "phone", "website", "address", "social", "receipt_footer"):
            limit = SHOP_FIELD_MAX_LENGTHS[key]
            at_limit_raw = json.loads(serialize_config_bundle(build_config_bundle(src.store)))
            at_limit_raw["config"]["shop"][key] = "x" * limit
            at_limit_parsed = parse_config_bundle(json.dumps(at_limit_raw))
            assert getattr(at_limit_parsed.shop, key) == "x" * limit

            over_limit_raw = json.loads(serialize_config_bundle(build_config_bundle(src.store)))
            over_limit_raw["config"]["shop"][key] = "x" * (limit + 1)
            with pytest.raises(ConfigValidationError, match="maximum length"):
                parse_config_bundle(json.dumps(over_limit_raw))

            for bad_char in ("\x00", "\x1b", "\t", "\x07", "\x7f"):
                ctrl_raw = json.loads(serialize_config_bundle(build_config_bundle(src.store)))
                ctrl_raw["config"]["shop"][key] = f"val{bad_char}ue"
                with pytest.raises(ConfigValidationError):
                    parse_config_bundle(json.dumps(ctrl_raw))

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

        def _full_previous(view: dict[str, object]) -> list[object]:
            return [
                view["shop"],
                view["shortName"],
                view["phone"],
                view["website"],
                view["address"],
                view["social"],
                view["footer"],
            ]

        def _full_previous_dict(view: dict[str, object]) -> dict[str, object]:
            return {
                "shop": view["shop"],
                "shortName": view["shortName"],
                "phone": view["phone"],
                "website": view["website"],
                "address": view["address"],
                "social": view["social"],
                "footer": view["footer"],
            }

        # Legacy web payload (without new identity keys) preserves existing structured identity fields,
        # even if another admin concurrently updated an unrelated structured identity field.
        till.set_shop_profile(replace(till.shop_profile, phone="(555) 010-5678"))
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
        assert till.shop_profile.phone == "(555) 010-5678"
        assert till.shop_profile.address == "10 Main St"

        # Submitting any structured identity field with a legacy 2-element previous MUST fail as stale_revision
        snap2 = editor.snapshot()
        with pytest.raises(CatalogueError) as stale_short_prev:
            editor.review(
                {
                    "shop": snap2["shop"],
                    "phone": "(555) 019-9999",
                    "footer": snap2["footer"],
                    "previous": [snap2["shop"], snap2["footer"]],
                    "products": [],
                }
            )
        assert stale_short_prev.value.code == "stale_revision"

        # Stale concurrent edit to ANY of the 5 structured identity fields is rejected (list & dict previous)
        for field_name, new_value in (
            ("short_name", "Concurrent Short"),
            ("phone", "(555) 019-1111"),
            ("website", "concurrent.example"),
            ("address", "99 Concurrent Way"),
            ("social", "@concurrent"),
        ):
            stale_snap = editor.snapshot()
            till.set_shop_profile(replace(till.shop_profile, **{field_name: new_value}))
            for prev_payload in (_full_previous(stale_snap), _full_previous_dict(stale_snap)):
                with pytest.raises(CatalogueError) as stale_err:
                    editor.review(
                        {
                            "shop": stale_snap["shop"],
                            "shortName": "Stale Overwrite",
                            "phone": "(555) 000-0000",
                            "website": "stale.example",
                            "address": "1 Stale Rd",
                            "social": "@stale",
                            "footer": stale_snap["footer"],
                            "previous": prev_payload,
                            "products": [],
                        }
                    )
                assert stale_err.value.code == "stale_revision"
            # Even an unrelated shop-name edit with full previous detects concurrent identity drift
            with pytest.raises(CatalogueError) as stale_unrelated:
                editor.review(
                    {
                        "shop": "Renamed Shop",
                        "footer": stale_snap["footer"],
                        "previous": _full_previous(stale_snap),
                        "products": [],
                    }
                )
            assert stale_unrelated.value.code == "stale_revision"

        # Authenticated admin with fresh full previous can update structured identity fields (list & dict)
        snap3 = editor.snapshot()
        updated_req = {
            "shop": snap3["shop"],
            "shortName": "CMkt",
            "phone": "(555) 019-9999",
            "website": "market.example",
            "address": "20 Oak Ave",
            "social": "@cornermkt",
            "footer": snap3["footer"],
            "previous": _full_previous(snap3),
            "products": [],
        }
        reviewed2 = editor.review(updated_req)
        editor.approve(reviewed2["token"])
        assert till.shop_profile.short_name == "CMkt"
        assert till.shop_profile.phone == "(555) 019-9999"
        assert till.shop_profile.website == "market.example"
        assert till.shop_profile.address == "20 Oak Ave"
        assert till.shop_profile.social == "@cornermkt"

        # Concurrent identity edit between review() and approve() is rejected on approve()
        snap4 = editor.snapshot()
        reviewed3 = editor.review(
            {
                "shop": snap4["shop"],
                "phone": "(555) 019-8888",
                "footer": snap4["footer"],
                "previous": _full_previous_dict(snap4),
                "products": [],
            }
        )
        till.set_shop_profile(replace(till.shop_profile, address="21 Oak Ave"))
        with pytest.raises(CatalogueError) as approve_stale:
            editor.approve(reviewed3["token"])
        assert approve_stale.value.code == "stale_revision"
        assert till.shop_profile.phone == "(555) 019-9999"
        assert till.shop_profile.address == "21 Oak Ave"

        # Empty/clear and exact centralized max-length succeed; over-max-length and control chars fail
        snap5 = editor.snapshot()
        at_short_max = "s" * MAX_SHOP_NAME_LEN
        at_identity_max = "a" * MAX_IDENTITY_FIELD_LEN
        reviewed4 = editor.review(
            {
                "shop": snap5["shop"],
                "shortName": at_short_max,
                "phone": "",
                "website": at_identity_max,
                "address": "",
                "social": "",
                "footer": snap5["footer"],
                "previous": _full_previous_dict(snap5),
                "products": [],
            }
        )
        editor.approve(reviewed4["token"])
        assert till.shop_profile.short_name == at_short_max
        assert till.shop_profile.phone == ""
        assert till.shop_profile.website == at_identity_max

        snap5b = editor.snapshot()
        reviewed4b = editor.review(
            {
                "shop": snap5b["shop"],
                "shortName": "",
                "footer": snap5b["footer"],
                "previous": _full_previous_dict(snap5b),
                "products": [],
            }
        )
        editor.approve(reviewed4b["token"])
        assert till.shop_profile.short_name == ""
        assert till.shop_profile.clerk_header_name == "Corner Market"

        snap6 = editor.snapshot()
        for key, attr in (
            ("shortName", "short_name"),
            ("phone", "phone"),
            ("website", "website"),
            ("address", "address"),
            ("social", "social"),
        ):
            limit = SHOP_FIELD_MAX_LENGTHS[attr]
            with pytest.raises(CatalogueError) as too_long:
                editor.review(
                    {
                        "shop": snap6["shop"],
                        key: "z" * (limit + 1),
                        "footer": snap6["footer"],
                        "previous": _full_previous_dict(snap6),
                        "products": [],
                    }
                )
            assert too_long.value.code == "invalid_input"

            for bad_char in ("\x00", "\x1b", "\t", "\x07", "\x7f", "\n", "\r"):
                with pytest.raises(CatalogueError) as bad_ctrl:
                    editor.review(
                        {
                            "shop": snap6["shop"],
                            key: f"bad{bad_char}val",
                            "footer": snap6["footer"],
                            "previous": _full_previous_dict(snap6),
                            "products": [],
                        }
                    )
                assert bad_ctrl.value.code == "invalid_input"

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

        # Switch back to Receipts & branding and open Receipt header with explicit field picker
        harness.tap("Receipts & branding")
        QTest.qWait(50)
        harness.clear()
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


def test_naming_insert_token_max_length_refusal_and_error(tmp_path: Path) -> None:
    """Naming.insert_token refuses insertion past max_length and sets an explicit error message."""
    tokens = tuple({"key": entry.key, "token": entry.token, "label": entry.label} for entry in IDENTITY_TOKENS)

    # Exact fit succeeds and clears any previous message
    naming = Naming(
        purpose="shop_profile",
        text="Call",
        max_length=len("Call {phone}"),
        message="Previous error",
        tokens=tokens,
    )
    assert naming.insert_token("{phone}", default_limit=40) is True
    assert naming.text == "Call {phone}"
    assert naming.message == ""

    # Exceeding explicit max_length refuses insertion, preserves text/cursor, and surfaces limit error
    cursor_before = naming.cursor
    assert naming.insert_token("{website}", default_limit=40) is False
    assert naming.text == "Call {phone}"
    assert naming.cursor == cursor_before
    assert naming.message == f"Line is limited to {len('Call {phone}')} characters."

    # Fallback to default_limit when max_length == 0
    default_naming = Naming(purpose="shop_profile", text="a" * 10, max_length=0, tokens=tokens)
    assert default_naming.insert_token("{website}", default_limit=15) is False
    assert default_naming.text == "a" * 10
    assert default_naming.message == "Line is limited to 15 characters."

    # Controller.nameInsert surfaces the same max-length refusal on receipt header editing
    till = till_for(["--trial", str(tmp_path / "till-token-limit")])
    assert isinstance(till, Till)
    till.complete_setup(
        "1234",
        shop=ShopProfile(
            name="North Star Bakery",
            receipt_header="x" * (MAX_RECEIPT_LINE_LEN - 2),
            cash_step=1,
        ),
    )
    try:
        ctrl = Controller(till)
        try:
            ctrl.start("Alex")
            ctrl.go("shop")
            _type_lock(ctrl, "1234")
            ctrl.shop.editReceiptHeader(0)
            before_text = ctrl.view["naming"]["text"]
            assert len(before_text) == MAX_RECEIPT_LINE_LEN - 2
            ctrl.nameInsert("{website}")
            assert ctrl.view["naming"]["text"] == before_text
            assert ctrl.view["naming"]["message"] == f"Line is limited to {MAX_RECEIPT_LINE_LEN} characters."
        finally:
            ctrl.close()
    finally:
        till.close()


def test_name_screen_reused_across_prompts_updates_token_list_reactively(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    """Reusing the same NameScreen instance for different prompts updates tokenList and picker visibility."""
    assert qt_app
    till = till_for(["--trial", str(tmp_path / "till-namescreen-reuse")])
    assert isinstance(till, Till)
    till.complete_setup(
        "1234",
        shop=ShopProfile(name="North Star Bakery", phone="(555) 019-2834", social="", cash_step=1),
    )
    harness = ScreenHarness(till=till, messages=qt_messages, start_clerk="Alex")
    try:
        app = harness.app
        app.go("shop")
        _type_lock(app, "1234")
        QTest.qWait(50)

        def _token_buttons(row: QQuickItem) -> dict[str, QQuickItem]:
            return {
                child.objectName(): child
                for child in row.childItems()
                if child.objectName().startswith("fieldTokenBtn_")
            }

        # 1. Open NameScreen with identity tokens (receipt header)
        app.shop.editReceiptHeader(0)
        QTest.qWait(50)
        root = harness.view.rootObject()
        assert root is not None
        name_screen = root.findChild(QQuickItem, "nameScreen")
        picker_row = root.findChild(QQuickItem, "identityFieldPickerRow")
        assert name_screen is not None and picker_row is not None
        assert picker_row.isVisible()
        assert len(name_screen.property("tokenList")) == len(IDENTITY_TOKENS)
        buttons_initial = _token_buttons(picker_row)
        assert "fieldTokenBtn_social" in buttons_initial
        assert str(buttons_initial["fieldTokenBtn_social"].property("note")) == "Optional"
        assert str(buttons_initial["fieldTokenBtn_phone"].property("note")) == "Set"

        # 2. Reuse the EXACT same NameScreen instance for a prompt WITHOUT tokens (Shop name)
        app.shop.editShopName()
        QTest.qWait(50)
        reused_screen = root.findChild(QQuickItem, "nameScreen")
        assert reused_screen is name_screen
        assert not picker_row.isVisible()
        assert len(name_screen.property("tokenList")) == 0
        assert _token_buttons(picker_row) == {}

        # 3. Reuse the EXACT same NameScreen instance again with an updated token list (social now set)
        till.set_shop_profile(replace(till.shop_profile, social="@nsb"))
        app.shop.editReceiptFooter()
        QTest.qWait(50)
        assert root.findChild(QQuickItem, "nameScreen") is name_screen
        assert picker_row.isVisible()
        assert len(name_screen.property("tokenList")) == len(IDENTITY_TOKENS)
        buttons_updated = _token_buttons(picker_row)
        assert "fieldTokenBtn_social" in buttons_updated
        assert buttons_updated["fieldTokenBtn_social"].isVisible()
        assert str(buttons_updated["fieldTokenBtn_social"].property("note")) == "Set"
        app.nameCancel()
        QTest.qWait(50)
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
