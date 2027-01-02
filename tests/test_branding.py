"""Tests for configurable themes, merchant branding, local logos, and receipt header dithering (Issue #432)."""

from __future__ import annotations

import struct
import zlib
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QRect, Qt, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import open_past_setup
from ui_helpers import ScreenHarness, admin

from napos.__main__ import till_for
from napos.devices import escpos
from napos.devices.base import DeviceError, DeviceStatus
from napos.devices.printer import EscposPrinter, ReceiptPrinterSimulator
from napos.devices.receipt_logo import (
    MAX_LOGO_HEIGHT,
    MAX_LOGO_WIDTH,
    dither_logo_for_receipt,
    monochrome_preview_png,
    paper_dots_for_columns,
)
from napos.domain.branding import (
    DEFAULT_THEME_KEY,
    THEME_BY_KEY,
    THEME_PRESETS,
    BrandingSettings,
    resolve_theme,
)
from napos.services.backups import snapshot
from napos.services.restore import restore
from napos.ui.controller import ADMIN_SCREENS, Controller
from napos.ui.pictures import MAX_LOGO_FILE_BYTES, PICTURE_PROVIDER, PictureProvider, decode_logo, read_logo
from napos.ui.window import CUSTOMER_QML, make_view


def _relative_luminance(hex_color: str) -> float:
    raw = hex_color.lstrip("#")
    assert len(raw) == 6, hex_color
    channels = [int(raw[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast_ratio(first: str, second: str) -> float:
    l1, l2 = _relative_luminance(first), _relative_luminance(second)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _synthetic_logo_png(width: int = 320, height: int = 120, *, transparent: bool = True) -> bytes:
    """Create a generic geometric test logo PNG in memory (no merchant identity)."""
    fmt = QImage.Format.Format_ARGB32 if transparent else QImage.Format.Format_RGB32
    image = QImage(width, height, fmt)
    image.fill(Qt.GlobalColor.transparent if transparent else Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#7d1c3d"))
    painter.drawRoundedRect(QRect(12, 12, width // 3, height - 24), 14, 14)
    painter.setBrush(QColor("#1b6b3a"))
    painter.drawEllipse(QRect(width // 2, 18, height - 36, height - 36))
    painter.setBrush(QColor("#22191c"))
    painter.drawRect(QRect(width - width // 4, height // 3, width // 5, height // 3))
    painter.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "PNG")
    return bytes(buf.data().data())


def _synthetic_logo_jpeg(width: int = 240, height: int = 120) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.fillRect(QRect(20, 20, width - 40, height - 40), QColor("#1f3b57"))
    painter.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "JPEG")
    return bytes(buf.data().data())


def _png_header_only_bomb(width: int, height: int) -> bytes:
    """Minimal syntactically valid PNG advertising huge dimensions without allocating huge RAM."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data))
    idat_data = zlib.compress(b"\x00")
    idat = struct.pack(">I", len(idat_data)) + b"IDAT" + idat_data + struct.pack(">I", zlib.crc32(b"IDAT" + idat_data))
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND"))
    return b"\x89PNG\r\n\x1a\n" + ihdr + idat + iend


class _RecordingTransport:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        self.sent.append(data)

    def close(self) -> None:
        pass


class _UncertainTimeoutTransport:
    """Transport that records every write attempt and raises timeout (uncertain printer output)."""

    def __init__(self) -> None:
        self.attempts: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        self.attempts.append(data)
        raise DeviceError("Printer timed out waiting for acknowledgement.", code="timeout")

    def close(self) -> None:
        pass


def _deterministic_stripe_png() -> bytes:
    """16x4 synthetic PNG: left 8px solid black, right 8px transparent (composites to white)."""
    image = QImage(16, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.fillRect(QRect(0, 0, 8, 4), QColor("#000000"))
    painter.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "PNG")
    return bytes(buf.data().data())


class _LegacyPrinterNoLogo:
    """Printer implementation whose print_receipt does not accept a `logo` keyword argument."""

    def __init__(self) -> None:
        self.printed: list[tuple[str, ...]] = []

    @property
    def connected(self) -> bool:
        return True

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="Legacy", connected=True, simulated=True)

    def print_receipt(self, lines: tuple[str, ...], *, reprint: bool = False) -> None:
        self.printed.append(tuple(lines))


def _wait_until(predicate: Any, timeout_ms: int = 2000) -> None:
    deadline = 0
    while not predicate() and deadline < timeout_ms:
        QTest.qWait(20)
        deadline += 20
    assert predicate()


# ----- 1. Curated Presets & WCAG Accessibility -----


def test_curated_presets_include_default_and_berry_hut() -> None:
    keys = [preset.key for preset in THEME_PRESETS]
    assert keys[0] == DEFAULT_THEME_KEY
    assert "berry_hut" in THEME_BY_KEY
    assert THEME_BY_KEY["berry_hut"].name == "Berry Hut"
    assert len(THEME_PRESETS) >= 3
    assert resolve_theme("unknown_theme").key == DEFAULT_THEME_KEY
    # Earlier builds stored this palette as crimson_leaf. Loading that key keeps Berry Hut.
    assert resolve_theme("crimson_leaf").name == "Berry Hut"
    assert resolve_theme("crimson_leaf").key == "berry_hut"
    assert BrandingSettings(theme="crimson_leaf").normalized().theme == "berry_hut"


def test_berry_hut_is_distinct_strawberry_red_and_leaf_green() -> None:
    tokens = THEME_BY_KEY["berry_hut"].tokens
    red = QColor(tokens["selected"])
    green = QColor(tokens["adminHeader"])
    canvas = QColor(tokens["canvasBg"])
    assert red.red() >= 150 and red.red() >= 2 * max(red.green(), red.blue())
    assert green.green() >= 1.4 * max(green.red(), green.blue())
    assert canvas.green() >= max(canvas.red(), canvas.blue()) + 5
    # The warning copy must remain legible on both colored header bars.
    for key in ("selected", "adminHeader"):
        assert _contrast_ratio(tokens["bannerHighlight"], tokens[key]) >= 4.5


@pytest.mark.parametrize("preset", THEME_PRESETS, ids=lambda p: p.key)
def test_every_theme_preset_meets_wcag_text_and_boundary_contrast(preset: Any) -> None:
    tokens = preset.tokens
    text_pairs = [
        ("textPrimary", "surface"),
        ("textPrimary", "surfacePressed"),
        ("textPrimary", "surfaceSelected"),
        ("textPrimary", "surfaceSelectedPressed"),
        ("textPrimary", "canvasBg"),
        ("textMuted", "surface"),
        ("textMuted", "canvasBg"),
        ("textOnDark", "primary"),
        ("textOnDark", "primaryPressed"),
        ("textOnDark", "selected"),
        ("textOnDark", "selectedPressed"),
        ("textOnDark", "adminHeader"),
        ("textOnDark", "danger"),
        ("textOnDark", "dangerPressed"),
        ("danger", "surface"),
        ("danger", "dangerSurfacePressed"),
        ("danger", "dangerSurface"),
        ("textDisabled", "surfaceDisabled"),
        ("warningText", "warningSurface"),
        ("warningText", "warningSurfacePressed"),
        ("successText", "successSurface"),
    ]
    for fg, bg in text_pairs:
        assert _contrast_ratio(tokens[fg], tokens[bg]) >= 4.5, (preset.key, fg, bg)

    boundary_tokens = [
        "border",
        "primaryEdge",
        "selectedEdge",
        "dangerEdge",
        "danger",
        "warningBorder",
        "successBorder",
    ]
    for token in boundary_tokens:
        for surface in ("canvasBg", "surface"):
            assert _contrast_ratio(tokens[token], tokens[surface]) >= 3.0, (preset.key, token, surface)

    # Distinct semantic roles
    assert tokens["primary"] != tokens["selected"]
    assert tokens["selected"] != tokens["danger"]
    assert tokens["primary"] != tokens["danger"]
    assert tokens["surfaceDisabled"] != tokens["surface"]


# ----- 2. Theme Preview, Save, Cancel, Revert & Reset -----


def test_theme_preview_save_cancel_leave_and_reset_without_printing() -> None:
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    try:
        assert "branding" in ADMIN_SCREENS
        app.start("Alex")
        admin(app, "branding")

        assert app.till.branding.theme == DEFAULT_THEME_KEY
        assert app.theme["selected"] == THEME_BY_KEY[DEFAULT_THEME_KEY].tokens["selected"]

        # Preview Berry Hut without persisting
        app.previewTheme("berry_hut")
        assert app.till.branding.theme == DEFAULT_THEME_KEY
        assert app.view["branding"]["previewing"] is True
        assert app.theme["selected"] == THEME_BY_KEY["berry_hut"].tokens["selected"]

        # Cancel preview reverts live theme
        app.cancelThemePreview()
        assert app.view["branding"]["previewing"] is False
        assert app.theme["selected"] == THEME_BY_KEY[DEFAULT_THEME_KEY].tokens["selected"]

        # Preview and leave screen reverts unsaved preview
        app.previewTheme("harbour_slate")
        assert app.theme["selected"] == THEME_BY_KEY["harbour_slate"].tokens["selected"]
        app.go("settings")
        assert app.theme["selected"] == THEME_BY_KEY[DEFAULT_THEME_KEY].tokens["selected"]

        # Preview and save persists
        app.go("branding")
        app.previewTheme("berry_hut")
        app.saveTheme()
        assert app.till.branding.theme == "berry_hut"
        assert app.view["branding"]["previewing"] is False
        assert app.theme["selected"] == THEME_BY_KEY["berry_hut"].tokens["selected"]

        # Reset to default persists Classic NAPOS
        app.resetTheme()
        assert app.till.branding.theme == DEFAULT_THEME_KEY
        assert app.theme["selected"] == THEME_BY_KEY[DEFAULT_THEME_KEY].tokens["selected"]

        # Never triggers surprise printing
        assert printer.printed == []
    finally:
        app.close()


def test_branding_view_is_empty_when_idle_locked() -> None:
    app = Controller()
    try:
        app.start("Alex")
        admin(app, "branding")
        app.previewTheme("berry_hut")
        assert app.view["branding"] != {}
        assert app.theme["selected"] == THEME_BY_KEY["berry_hut"].tokens["selected"]

        app.idle()
        app._screen = "branding"
        assert app.view["branding"] == {}
        # Unsaved preview is cleared on idle lock
        assert app.theme["selected"] == THEME_BY_KEY[DEFAULT_THEME_KEY].tokens["selected"]
    finally:
        app.close()


# ----- 3. Logo Validation, Transparency, Aspect Ratio, Import/Replace/Remove -----


def test_logo_decode_preserves_alpha_and_aspect_ratio_and_rejects_invalid(tmp_path: Path) -> None:
    # Transparent PNG wider than MAX_LOGO_WIDTH scales down preserving 4:1 aspect ratio and alpha
    wide_png = _synthetic_logo_png(1200, 300, transparent=True)
    normalized = decode_logo(wide_png)
    decoded = QImage.fromData(normalized)
    assert not decoded.isNull()
    assert decoded.width() <= MAX_LOGO_WIDTH
    assert decoded.height() <= MAX_LOGO_HEIGHT
    assert abs((decoded.width() / decoded.height()) - 4.0) < 0.05
    assert decoded.hasAlphaChannel()
    assert decoded.pixelColor(0, 0).alpha() == 0

    # JPEG input is accepted and normalized to PNG
    jpeg_bytes = _synthetic_logo_jpeg(240, 120)
    jpeg_norm = decode_logo(jpeg_bytes)
    assert jpeg_norm.startswith(b"\x89PNG\r\n\x1a\n")

    # Invalid/corrupt/oversized/bomb inputs are rejected cleanly
    with pytest.raises(ValueError, match="empty or too large"):
        decode_logo(b"")
    with pytest.raises(ValueError, match="empty or too large"):
        decode_logo(b"x" * (MAX_LOGO_FILE_BYTES + 1))
    with pytest.raises(ValueError, match="supported"):
        decode_logo(b"not an image at all")
    with pytest.raises(ValueError, match="dimensions"):
        decode_logo(_png_header_only_bomb(10000, 10000))

    bad_ext = tmp_path / "logo.txt"
    bad_ext.write_bytes(wide_png)
    with pytest.raises(ValueError, match="PNG, JPEG or WebP"):
        read_logo(bad_ext)

    corrupt_png = tmp_path / "corrupt.png"
    corrupt_png.write_bytes(b"\x89PNG\r\n\x1a\ncorrupt-payload")
    with pytest.raises(ValueError):
        read_logo(corrupt_png)


def test_logo_import_replace_remove_and_invalid_handling_in_controller(tmp_path: Path) -> None:
    printer = ReceiptPrinterSimulator()
    till, _ = open_past_setup(tmp_path / "till")
    app = Controller(till, printer=printer)
    try:
        app.start("Alex")
        admin(app, "branding")

        logo_a = tmp_path / "logo-a.png"
        logo_b = tmp_path / "logo-b.jpg"
        bad_file = tmp_path / "corrupt.png"
        logo_a.write_bytes(_synthetic_logo_png(280, 100, transparent=True))
        logo_b.write_bytes(_synthetic_logo_jpeg(200, 100))
        bad_file.write_bytes(b"definitely-not-a-png")

        assert app.view["branding"]["hasLogo"] is False
        assert app.view["branding"]["receiptLogo"] is False

        # Toggling receipt logo with no logo fails cleanly
        app.toggleReceiptLogo()
        assert app.till.branding.receipt_logo is False
        assert "Add a merchant logo" in app.view["message"]

        # Import valid logo
        app.import_logo_file(str(logo_a))
        assert app.till.branding.has_logo is True
        first_hash = app.till.branding.logo_hash
        assert till.branding_logo_path is not None
        assert till.branding_logo_path.is_file()
        assert till.branding_logo_path.read_bytes() == app.till.branding.logo_png

        # Enable receipt logo
        app.toggleReceiptLogo()
        assert app.till.branding.receipt_logo is True

        # Corrupt file leaves existing logo untouched
        app.import_logo_file(str(bad_file))
        assert app.till.branding.logo_hash == first_hash
        assert app.till.branding.receipt_logo is True

        # Replace logo with JPEG
        app.import_logo_file(str(logo_b))
        assert app.till.branding.has_logo is True
        assert app.till.branding.logo_hash != first_hash
        assert till.branding_logo_path.read_bytes() == app.till.branding.logo_png

        # Remove logo clears DB, local file, and receipt toggle
        app.removeLogo()
        assert app.till.branding.has_logo is False
        assert app.till.branding.receipt_logo is False
        assert not till.branding_logo_path.exists()

        # Never triggered any printing
        assert printer.printed == []
    finally:
        app.close()
        till.close()


# ----- 4. Receipt Monochrome Dithering, ESC/POS Encoding & Fallback -----


@pytest.mark.parametrize("columns", [32, 48])
def test_receipt_dithering_and_escpos_exact_bytes_at_supported_widths(columns: int) -> None:
    # 1. Pixel-exact deterministic 16x4 PNG -> exact MSB-first bit-packed raster bytes (0xFF 0x00 per row)
    stripe_png = _deterministic_stripe_png()
    stripe_bitmap = dither_logo_for_receipt(stripe_png, columns=columns)
    assert stripe_bitmap is not None
    assert stripe_bitmap.width == 16
    assert stripe_bitmap.height == 4
    assert stripe_bitmap.width_bytes == 2
    assert stripe_bitmap.data == b"\xff\x00" * 4

    lines = ("Example Market", "Receipt #104  ·  Alex", "Bread loaf  x 1  $6.50", "Total  $6.50")
    expected_rows = [row for line in lines for row in escpos.lay_out(line, columns)]
    expected_body = "".join(row + "\n" for row in expected_rows).encode("cp437")
    expected_tail = escpos.code128("R-104")
    expected_text_only = escpos.RESET + escpos.TABLE_437 + expected_body + expected_tail + escpos.FEED_AND_CUT

    # Text-only default emits exact text bytes with zero GS v 0 raster prefix
    without_logo = escpos.receipt(lines, columns, barcode="R-104")
    assert without_logo == expected_text_only
    assert b"\x1dv0\x00" not in without_logo

    # Deterministic opt-in raster logo emits exact GS v 0 header + packed bitmap + text + barcode + cut
    expected_stripe_head = (
        escpos.ALIGN_CENTER + b"\x1dv0\x00" + struct.pack("<HH", 2, 4) + (b"\xff\x00" * 4) + b"\n" + escpos.ALIGN_LEFT
    )
    assert escpos.receipt(lines, columns, barcode="R-104", logo=stripe_png) == (
        escpos.RESET + escpos.TABLE_437 + expected_stripe_head + expected_body + expected_tail + escpos.FEED_AND_CUT
    )

    # 2. Larger synthetic color+alpha logo scales to fit paper width and emits exact GS v 0 framing
    logo_png = _synthetic_logo_png(500, 180, transparent=True)
    bitmap = dither_logo_for_receipt(logo_png, columns=columns)
    assert bitmap is not None
    assert bitmap.width <= paper_dots_for_columns(columns)
    assert bitmap.height <= 144
    assert len(bitmap.data) == bitmap.width_bytes * bitmap.height
    assert any(byte != 0 for byte in bitmap.data)

    preview = monochrome_preview_png(logo_png, columns=columns)
    preview_img = QImage.fromData(preview)
    assert not preview_img.isNull()
    assert preview_img.width() == bitmap.width
    assert preview_img.height() == bitmap.height

    expected_raster_head = (
        escpos.ALIGN_CENTER
        + b"\x1dv0\x00"
        + struct.pack("<HH", bitmap.width_bytes, bitmap.height)
        + bitmap.data
        + b"\n"
        + escpos.ALIGN_LEFT
    )
    with_logo = escpos.receipt(lines, columns, barcode="R-104", logo=logo_png)
    assert with_logo == (
        escpos.RESET + escpos.TABLE_437 + expected_raster_head + expected_body + expected_tail + escpos.FEED_AND_CUT
    )

    # 3. Absent, corrupt, or bomb logo falls back to exact text-only bytes
    assert escpos.receipt(lines, columns, barcode="R-104", logo=b"") == expected_text_only
    assert escpos.receipt(lines, columns, barcode="R-104", logo=b"not-valid-png") == expected_text_only
    assert escpos.receipt(lines, columns, barcode="R-104", logo=_png_header_only_bomb(10000, 10000)) == (
        expected_text_only
    )


@pytest.mark.parametrize("columns", [32, 48])
def test_escpos_printer_opt_in_default_and_unsupported_fallback_exact_bytes(columns: int) -> None:
    stripe_png = _deterministic_stripe_png()
    lines = ("Example Market", "Receipt #1", "Total  $9.25")
    expected_text_only = escpos.receipt(lines, columns, barcode="R-1")
    expected_with_logo = escpos.receipt(lines, columns, barcode="R-1", logo=stripe_png)
    assert expected_with_logo != expected_text_only

    # Direct EscposPrinter: text-only when logo omitted, exact raster+text when opt-in logo passed
    transport = _RecordingTransport()
    printer = EscposPrinter(transport, columns)
    printer.print_receipt(lines, barcode="R-1")
    printer.print_receipt(lines, barcode="R-1", logo=stripe_png)
    assert transport.sent == [expected_text_only, expected_with_logo]

    # Unsupported EscposPrinter configuration (supports_raster_logo=False) stays strictly text-only
    unsupported_transport = _RecordingTransport()
    unsupported_printer = EscposPrinter(unsupported_transport, columns, supports_raster_logo=False)
    unsupported_printer.print_receipt(lines, barcode="R-1", logo=stripe_png)
    assert unsupported_transport.sent == [expected_text_only]

    # End-to-end via Controller: uploading a logo keeps receipt output text-only until explicitly opted in
    ctrl_transport = _RecordingTransport()
    ctrl_printer = EscposPrinter(ctrl_transport, columns)
    app = Controller(printer=ctrl_printer)
    try:
        app.till.set_devices(replace(app.till.devices, columns=columns))
        app.till.set_branding(BrandingSettings(theme="berry_hut", logo_png=stripe_png, receipt_logo=False))
        app.start("Alex")
        admin(app, "shop")
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        assert len(ctrl_transport.sent) == 1
        assert b"\x1dv0\x00" not in ctrl_transport.sent[0]

        # Opting in via BrandingScreen never triggers a surprise print
        admin(app, "branding")
        app.toggleReceiptLogo()
        assert app.till.branding.receipt_logo is True
        assert len(ctrl_transport.sent) == 1

        # Next explicit print includes exact raster prefix + identical text body
        admin(app, "shop")
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        assert len(ctrl_transport.sent) == 2
        expected_raster = (
            escpos.ALIGN_CENTER
            + b"\x1dv0\x00"
            + struct.pack("<HH", 2, 4)
            + (b"\xff\x00" * 4)
            + b"\n"
            + escpos.ALIGN_LEFT
        )
        assert ctrl_transport.sent[1] == (
            escpos.RESET
            + escpos.TABLE_437
            + expected_raster
            + ctrl_transport.sent[0][len(escpos.RESET + escpos.TABLE_437) :]
        )
    finally:
        app.close()


def test_uncertain_printer_output_never_triggers_automatic_second_print(tmp_path: Path) -> None:
    stripe_png = _deterministic_stripe_png()
    timeout_transport = _UncertainTimeoutTransport()
    printer = EscposPrinter(timeout_transport, 48)
    app = Controller(printer=printer)
    try:
        app.till.set_branding(BrandingSettings(theme="berry_hut", logo_png=stripe_png, receipt_logo=True))
        app.start("Alex")
        admin(app, "shop")
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        # Exactly one send attempt — never an automatic second/fallback print after uncertain output
        assert len(timeout_transport.attempts) == 1
        assert b"\x1dv0\x00" in timeout_transport.attempts[0]
        assert "check the printer" in app.view["message"].lower()

        # Changing branding settings with a real EscposPrinter never triggers any surprise print
        logo_file = tmp_path / "logo.png"
        logo_file.write_bytes(stripe_png)
        admin(app, "branding")
        app.previewTheme("harbour_slate")
        app.cancelThemePreview()
        app.previewTheme("meadow_earth")
        app.saveTheme()
        app.import_logo_file(str(logo_file))
        app.toggleReceiptLogo()
        app.removeLogo()
        app.resetTheme()
        assert len(timeout_transport.attempts) == 1
    finally:
        app.close()


def test_legacy_printer_without_logo_param_prints_cleanly() -> None:
    logo_png = _synthetic_logo_png(240, 90, transparent=True)
    legacy = _LegacyPrinterNoLogo()
    app = Controller(printer=legacy)  # type: ignore[arg-type]
    try:
        app.till.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_png, receipt_logo=True))
        app.start("Alex")
        admin(app, "shop")
        assert app.view["shopSettings"]["receiptLogoSource"].startswith("image://pictures/receipt_logo/")
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        assert len(legacy.printed) == 1
        assert any("Total" in line for line in legacy.printed[0])
    finally:
        app.close()


def test_test_receipt_and_simulator_respect_receipt_logo_toggle() -> None:
    logo_png = _synthetic_logo_png(240, 90, transparent=True)
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    app.now = lambda: 1_700_000_000.0
    try:
        app.till.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_png, receipt_logo=False))
        app.start("Alex")
        admin(app, "shop")
        assert app.view["shopSettings"]["receiptLogoSource"] == ""
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        assert len(printer.printed) == 1
        assert printer.printed[-1].logo == b""

        app.till.set_branding(replace(app.till.branding, receipt_logo=True))
        app._emit()
        assert app.view["shopSettings"]["receiptLogoSource"].startswith("image://pictures/receipt_logo/")
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        assert len(printer.printed) == 2
        assert printer.printed[-1].logo == logo_png
        # Text lines and barcode are identical regardless of logo
        assert printer.printed[0].lines == printer.printed[1].lines
        assert printer.printed[0].barcode == printer.printed[1].barcode
    finally:
        app.close()


# ----- 5. Shared Design Tokens Across Clerk + Customer Display & 1024x768 Screen Fit -----


def test_theme_and_logo_propagate_to_clerk_and_customer_displays(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    assert qt_app
    logo_a_path = tmp_path / "logo-a.png"
    logo_b_path = tmp_path / "logo-b.jpg"
    logo_a_path.write_bytes(_synthetic_logo_png(240, 90, transparent=True))
    logo_b_path.write_bytes(_synthetic_logo_jpeg(200, 100))

    app = Controller()
    clerk_view = make_view(app)
    customer_view = QQuickView()
    customer_view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    customer_view.engine().addImageProvider(PICTURE_PROVIDER, PictureProvider(app.picture_bytes))
    customer_view.setInitialProperties({"app": app})
    customer_view.setSource(QUrl.fromLocalFile(str(CUSTOMER_QML)))
    assert customer_view.status() == QQuickView.Status.Ready
    # Clerk and customer windows MUST use separate QML engines (and thus separate Theme singletons)
    assert clerk_view.engine() is not customer_view.engine()
    customer_view.resize(1024, 768)
    clerk_view.show()
    customer_view.show()

    def _assert_both_windows_theme(theme_key: str) -> None:
        tokens = THEME_BY_KEY[theme_key].tokens
        clerk_canvas = clerk_view.rootObject().findChild(QQuickItem, "clerkCanvas")
        customer_canvas = customer_view.rootObject().findChild(QQuickItem, "customerCanvas")
        customer_header = customer_view.rootObject().findChild(QQuickItem, "customerHeaderBar")
        assert clerk_canvas is not None
        assert customer_canvas is not None
        assert customer_header is not None
        assert clerk_view.rootObject().property("color").name() == tokens["windowBg"]
        assert customer_view.rootObject().property("color").name() == tokens["windowBg"]
        assert clerk_canvas.property("color").name() == tokens["canvasBg"]
        assert customer_canvas.property("color").name() == tokens["canvasBg"]
        assert customer_header.property("color").name() == tokens["selected"]

    try:
        app.start("Alex")
        admin(app, "branding")
        QTest.qWait(50)

        _assert_both_windows_theme("default")

        # 1. Live theme preview updates BOTH separate QML engines immediately
        app.previewTheme("berry_hut")
        QTest.qWait(50)
        _assert_both_windows_theme("berry_hut")

        # 2. Canceling preview reverts BOTH windows consistently
        app.cancelThemePreview()
        QTest.qWait(50)
        _assert_both_windows_theme("default")

        # 3. Preview + save persists and updates BOTH windows consistently
        app.previewTheme("harbour_slate")
        QTest.qWait(50)
        _assert_both_windows_theme("harbour_slate")
        app.saveTheme()
        QTest.qWait(50)
        _assert_both_windows_theme("harbour_slate")

        # 4. Importing a logo updates BOTH clerk preview and customer display consistently
        clerk_logo = clerk_view.rootObject().findChild(QQuickItem, "brandingLogoPreview")
        customer_logo = customer_view.rootObject().findChild(QQuickItem, "customerBrandLogo")
        assert clerk_logo is not None
        assert customer_logo is not None
        assert clerk_logo.property("source").toString() == ""
        assert customer_logo.property("source").toString() == ""

        app.import_logo_file(str(logo_a_path))
        QTest.qWait(50)
        first_src = clerk_logo.property("source").toString()
        assert first_src.startswith("image://pictures/logo/")
        assert customer_logo.property("source").toString() == first_src
        assert app.customer["logoSource"] == first_src
        assert clerk_logo.isVisible()
        assert customer_logo.isVisible()
        _wait_until(
            lambda: (
                clerk_logo.property("implicitWidth") == 240
                and customer_logo.property("implicitWidth") == 240
                and clerk_logo.property("implicitHeight") == 90
                and customer_logo.property("implicitHeight") == 90
            )
        )

        # 5. Replacing the logo updates BOTH windows to the new content-hashed URL
        app.import_logo_file(str(logo_b_path))
        QTest.qWait(50)
        second_src = clerk_logo.property("source").toString()
        assert second_src.startswith("image://pictures/logo/")
        assert second_src != first_src
        assert customer_logo.property("source").toString() == second_src
        _wait_until(
            lambda: (
                clerk_logo.property("implicitWidth") == 200
                and customer_logo.property("implicitWidth") == 200
                and clerk_logo.property("implicitHeight") == 100
                and customer_logo.property("implicitHeight") == 100
            )
        )

        # 6. Removing the logo clears and hides BOTH windows cleanly
        app.removeLogo()
        QTest.qWait(50)
        assert clerk_logo.property("source").toString() == ""
        assert customer_logo.property("source").toString() == ""
        assert not clerk_logo.isVisible()
        assert not customer_logo.isVisible()

        # 7. Resetting theme propagates back to Classic NAPOS on BOTH windows
        app.resetTheme()
        QTest.qWait(50)
        _assert_both_windows_theme("default")
    finally:
        customer_view.setSource(QUrl())
        customer_view.close()
        clerk_view.setSource(QUrl())
        clerk_view.close()
        app.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_branding_screen_and_settings_fit_at_1024x768(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    assert qt_app
    shop = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        shop.admin("settings")
        shop.read("Shop & branding")
        shop.clear()

        shop.tap("Shop & branding")
        assert shop.app.view["screen"] == "shop"
        shop.read("Theme & branding")
        shop.clear()

        shop.tap("Theme & branding")
        assert shop.app.view["screen"] == "branding"
        shop.read("Theme & branding")
        shop.read("Classic NAPOS")
        shop.read("Berry Hut")
        shop.read("No logo configured")
        shop.clear()

        shop.app.previewTheme("berry_hut")
        shop.app.saveTheme()
        shop.app.till.set_branding(
            replace(shop.app.till.branding, logo_png=_synthetic_logo_png(280, 100), receipt_logo=True)
        )
        shop.app._emit()
        shop.read("Replace logo")
        shop.read("Show logo in clerk header: off")
        shop.read("Include logo on receipt header: on")
        shop.clear()

        shop.tap("Show logo in clerk header: off")
        assert shop.app.till.branding.header_logo is True
        shop.read("Show logo in clerk header: on")
        preview_logo = shop.view.rootObject().findChild(QQuickItem, "brandingClerkHeaderLogoPreview")
        assert preview_logo is not None and preview_logo.isVisible()
        shop.clear()
    finally:
        shop.close()


# ----- 6. Persistence Across Restart, Backup/Restore Round-Trip, and Till Isolation -----


def test_branding_persists_across_restart_and_backup_restore_and_is_isolated(tmp_path: Path) -> None:
    logo_a = decode_logo(_synthetic_logo_png(260, 100, transparent=True))
    logo_b = decode_logo(_synthetic_logo_jpeg(220, 110))

    # Till A: Berry Hut + logo_a + receipt_logo=True
    folder_a = tmp_path / "till-a"
    till_a, recovery_a = open_past_setup(folder_a)
    try:
        till_a.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_a, receipt_logo=True))
        assert till_a.branding_logo_path is not None
        assert till_a.branding_logo_path.read_bytes() == logo_a

        # Make a backup snapshot before closing
        backup_dir = tmp_path / "usb-backups"
        backup_dir.mkdir()
        assert till_a.backups is not None
        snapshot(till_a.backups.database, till_a.backups._key, backup_dir, 1_700_000_000.0)
    finally:
        till_a.close()

    # Restart Till A: branding persists
    reopened_a = till_for(["--trial", str(folder_a)])
    try:
        assert reopened_a.branding == BrandingSettings(theme="berry_hut", logo_png=logo_a, receipt_logo=True)
        assert reopened_a.branding_logo_path is not None
        assert reopened_a.branding_logo_path.read_bytes() == logo_a
    finally:
        reopened_a.close()

    # Till B in separate folder is completely isolated
    folder_b = tmp_path / "till-b"
    till_b, _ = open_past_setup(folder_b)
    try:
        assert till_b.branding == BrandingSettings(theme=DEFAULT_THEME_KEY, logo_png=b"", receipt_logo=False)
        till_b.set_branding(BrandingSettings(theme="harbour_slate", logo_png=logo_b, receipt_logo=False))
        assert till_b.branding.theme == "harbour_slate"
        assert till_b.branding.logo_png == logo_b
    finally:
        till_b.close()

    # Restore Till A's backup into a brand-new folder C
    backup_file = next(backup_dir.glob("napos-*.db"))
    folder_c = tmp_path / "till-restored"
    restore(backup_file, folder_c, lambda: " ".join(recovery_a))
    restored = till_for(["--trial", str(folder_c)])
    try:
        assert restored.branding == BrandingSettings(theme="berry_hut", logo_png=logo_a, receipt_logo=True)
        assert restored.branding_logo_path is not None
        assert restored.branding_logo_path.read_bytes() == logo_a
    finally:
        restored.close()


# ----- 7. Clerk Header Merchant Logo (Issue #491) -----


def test_header_logo_toggle_independence_authorization_and_removal(tmp_path: Path) -> None:
    """Header logo toggle is independent of receipt toggle, admin-gated, and clears on logo removal."""
    printer = ReceiptPrinterSimulator()
    till, _ = open_past_setup(tmp_path / "till")
    app = Controller(till, printer=printer)
    try:
        logo_path = tmp_path / "brand-logo.png"
        logo_path.write_bytes(_synthetic_logo_png(280, 100, transparent=True))

        # Non-elevated clerk on sell screen cannot mutate header_logo
        app.start("Alex")
        assert app.till.branding.header_logo is False
        app.toggleHeaderLogo()
        assert app.till.branding.header_logo is False

        # Admin on branding screen without a logo gets a clear message
        admin(app, "branding")
        app.toggleHeaderLogo()
        assert app.till.branding.header_logo is False
        assert "Add a merchant logo" in app.view["message"]

        # Import logo: header_logo defaults to off, customer display already gets logoSource
        app.import_logo_file(str(logo_path))
        assert app.till.branding.has_logo is True
        assert app.till.branding.header_logo is False
        assert app.till.branding.receipt_logo is False
        assert app.sell["headerLogoSource"] == ""
        assert app.customer["logoSource"].startswith("image://pictures/logo/")

        # Enable header logo independently of receipt logo
        app.toggleHeaderLogo()
        assert app.till.branding.header_logo is True
        assert app.till.branding.receipt_logo is False
        assert app.sell["headerLogoSource"].startswith("image://pictures/logo/")
        assert app.customer["logoSource"].startswith("image://pictures/logo/")

        # Toggling receipt logo on and off does not affect header logo
        app.toggleReceiptLogo()
        assert app.till.branding.receipt_logo is True
        assert app.till.branding.header_logo is True
        app.toggleReceiptLogo()
        assert app.till.branding.receipt_logo is False
        assert app.till.branding.header_logo is True

        # Leaving admin (non-elevated) blocks direct slot calls
        app.go("sell")
        assert app.view["screen"] == "sell"
        app.toggleHeaderLogo()
        assert app.till.branding.header_logo is True

        # Removing the logo clears both toggles and falls back to text
        admin(app, "branding")
        app.removeLogo()
        assert app.till.branding.has_logo is False
        assert app.till.branding.header_logo is False
        assert app.till.branding.receipt_logo is False
        assert app.sell["headerLogoSource"] == ""
        assert app.customer["logoSource"] == ""
        assert printer.printed == []
    finally:
        app.close()
        till.close()


def test_header_logo_persists_across_restart_backup_restore_and_legacy_db(tmp_path: Path) -> None:
    """header_logo persists independently across restart and backup/restore; missing DB key defaults off."""
    logo_a = decode_logo(_synthetic_logo_png(260, 100, transparent=True))
    folder_a = tmp_path / "till-header-a"
    till_a, recovery_a = open_past_setup(folder_a)
    try:
        till_a.set_branding(BrandingSettings(theme="berry_hut", logo_png=logo_a, receipt_logo=False, header_logo=True))
        backup_dir = tmp_path / "usb-backups"
        backup_dir.mkdir()
        assert till_a.backups is not None
        snapshot(till_a.backups.database, till_a.backups._key, backup_dir, 1_700_000_000.0)
    finally:
        till_a.close()

    # Restart preserves header_logo=True while receipt_logo remains False
    reopened = till_for(["--trial", str(folder_a)])
    try:
        assert reopened.branding == BrandingSettings(
            theme="berry_hut", logo_png=logo_a, receipt_logo=False, header_logo=True
        )
        # Simulate legacy DB missing branding.header_logo row -> defaults safely to False
        reopened.store.db.execute("DELETE FROM setting WHERE name = 'branding.header_logo'")
        reopened.store.db.commit()
        legacy = reopened.store.branding()
        assert legacy.has_logo is True
        assert legacy.header_logo is False
        assert legacy.receipt_logo is False
    finally:
        reopened.close()

    # Backup/restore into a fresh folder preserves header_logo=True
    backup_file = next(backup_dir.glob("napos-*.db"))
    folder_c = tmp_path / "till-header-restored"
    restore(backup_file, folder_c, lambda: " ".join(recovery_a))
    restored = till_for(["--trial", str(folder_c)])
    try:
        assert restored.branding == BrandingSettings(
            theme="berry_hut", logo_png=logo_a, receipt_logo=False, header_logo=True
        )
    finally:
        restored.close()


def test_header_logo_corrupt_image_and_disable_fall_back_to_business_name_in_qml(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    """Header shows logo + accessible clerk identity when valid, and falls back to text on disable/corrupt image."""
    assert qt_app
    shop = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        root = shop.view.rootObject()
        assert root is not None
        valid_logo = decode_logo(_synthetic_logo_png(280, 100, transparent=True))
        shop.app.till.set_branding(
            BrandingSettings(theme="berry_hut", logo_png=valid_logo, receipt_logo=False, header_logo=True)
        )
        shop.app._emit()
        QTest.qWait(50)

        brand_row = root.findChild(QQuickItem, "headerBrandRow")
        logo_frame = root.findChild(QQuickItem, "headerBrandLogoFrame")
        logo_img = root.findChild(QQuickItem, "headerBrandLogo")
        clerk_label = root.findChild(QQuickItem, "headerClerkName")
        title_label = root.findChild(QQuickItem, "headerTitleText")
        assert brand_row is not None and brand_row.isVisible()
        assert logo_frame is not None and logo_frame.isVisible()
        assert logo_img is not None and float(logo_img.property("paintedWidth")) > 0
        assert float(logo_img.property("paintedHeight")) > 0
        assert clerk_label is not None and clerk_label.isVisible()
        assert clerk_label.property("text") == "Alex"
        assert title_label is not None and not title_label.isVisible()

        # Corrupt PNG bytes stored in branding -> QML Image fails to decode and Header falls back to text
        corrupt_png = b"\x89PNG\r\n\x1a\ncorrupt-image-bytes"
        shop.app.till.branding = BrandingSettings(
            theme="berry_hut", logo_png=corrupt_png, receipt_logo=False, header_logo=True
        )
        shop.app._emit()
        QTest.qWait(50)
        assert not brand_row.isVisible()
        assert title_label.isVisible()
        assert "Alex" in str(title_label.property("text"))
        assert any("Failed to get image from provider" in msg for msg in qt_messages)
        qt_messages[:] = [msg for msg in qt_messages if "Failed to get image from provider" not in msg]

        # Valid logo again, then disabling header_logo -> falls back cleanly to business name text
        shop.app.till.set_branding(
            BrandingSettings(theme="berry_hut", logo_png=valid_logo, receipt_logo=False, header_logo=False)
        )
        shop.app._emit()
        QTest.qWait(50)
        assert not brand_row.isVisible()
        assert title_label.isVisible()
    finally:
        shop.close()
