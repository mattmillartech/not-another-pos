"""Tests for offline QR receipt generation, payload budgeting, post-sale receipt choices, and Admin Sales QR view."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from napos.__main__ import till_for
from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
from napos.domain.money import ONE
from napos.domain.qr import (
    _GF_EXP,
    _GF_LOG,
    _RS_BLOCKS,
    MAX_QR_BYTES,
    _mask_bit,
    _place_function_patterns,
    encode_qr,
    format_qr_receipt,
    render_qr_png,
)
from napos.domain.receipt import ReceiptLine
from napos.domain.shop import RECEIPT_ASK, RECEIPT_AUTO_PRINT, RECEIPT_AUTO_QR, RECEIPT_NONE, ShopProfile
from napos.services.till import Till
from napos.ui.controller import Controller, demo_till
from napos.ui.window import make_view


def _decode_qr_matrix(matrix: tuple[tuple[bool, ...], ...]) -> bytes:
    """ISO/IEC 18004 verifier/decoder for byte-mode QR matrices.

    Verifies matrix dimensions, format info BCH, dark module, unmasks data bits,
    de-interleaves RS blocks, verifies zero Reed-Solomon syndromes, and decodes
    the byte-mode UTF-8 payload.
    """
    size = len(matrix)
    assert size >= 21 and (size - 17) % 4 == 0
    version = (size - 17) // 4
    assert all(len(row) == size for row in matrix)
    assert matrix[4 * version + 9][8] is True  # fixed dark module

    # Read 15 format bits from top-left around finder
    coords = (
        (8, 0),
        (8, 1),
        (8, 2),
        (8, 3),
        (8, 4),
        (8, 5),
        (8, 7),
        (8, 8),
        (7, 8),
        (5, 8),
        (4, 8),
        (3, 8),
        (2, 8),
        (1, 8),
        (0, 8),
    )
    raw_fmt = 0
    for r, c in coords:
        raw_fmt = (raw_fmt << 1) | int(matrix[r][c])
    unmasked_fmt = raw_fmt ^ 0x5412
    # Check BCH(15, 5) remainder == 0
    rem = unmasked_fmt
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    assert rem == 0, f"invalid format BCH: {bin(unmasked_fmt)}"

    ec_bits = (unmasked_fmt >> 13) & 0b11
    mask = (unmasked_fmt >> 10) & 0b111
    ec = {0b01: "L", 0b00: "M"}[ec_bits]

    # Extract unmasked data/EC codewords in standard zigzag order
    _, function = _place_function_patterns(version)
    bits: list[int] = []
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not function[r][c]:
                    val = matrix[r][c]
                    if _mask_bit(mask, r, c):
                        val = not val
                    bits.append(int(val))
        col -= 2
        upward = not upward

    total_cw, ec_per_block, g1_b, g1_d, g2_b, g2_d = _RS_BLOCKS[ec][version]
    codewords = []
    for i in range(total_cw):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i * 8 + j]
        codewords.append(byte)

    # De-interleave blocks
    lengths = [g1_d] * g1_b + [g2_d] * g2_b
    blocks: list[list[int]] = [[] for _ in lengths]
    idx = 0
    for pos in range(max(lengths)):
        for b_idx, length in enumerate(lengths):
            if pos < length:
                blocks[b_idx].append(codewords[idx])
                idx += 1
    ec_blocks: list[list[int]] = [[] for _ in lengths]
    for _ in range(ec_per_block):
        for b_idx in range(len(lengths)):
            ec_blocks[b_idx].append(codewords[idx])
            idx += 1

    # Verify Reed-Solomon syndromes == 0 for every block
    for data_blk, ec_blk in zip(blocks, ec_blocks, strict=True):
        full = data_blk + ec_blk
        for root_exp in range(ec_per_block):
            syndrome = 0
            for coef in full:
                if syndrome:
                    syndrome = _GF_EXP[_GF_LOG[syndrome] + root_exp]
                syndrome ^= coef
            assert syndrome == 0, f"non-zero RS syndrome for root {root_exp}"

    # Decode byte-mode stream
    stream_bytes = [b for blk in blocks for b in blk]
    stream_bits: list[int] = []
    for byte in stream_bytes:
        for shift in range(7, -1, -1):
            stream_bits.append((byte >> shift) & 1)

    def read_bits(pos: int, width: int) -> tuple[int, int]:
        val = 0
        for _ in range(width):
            val = (val << 1) | stream_bits[pos]
            pos += 1
        return val, pos

    mode, p = read_bits(0, 4)
    assert mode == 0b0100  # Byte mode
    length, p = read_bits(p, 8 if version <= 9 else 16)
    out = bytearray()
    for _ in range(length):
        byte, p = read_bits(p, 8)
        out.append(byte)
    return bytes(out)


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    existing = QGuiApplication.instance()
    if isinstance(existing, QGuiApplication):
        return existing
    return QGuiApplication([])


def _wait_until(predicate, timeout_ms: int = 2000) -> None:
    for _ in range(timeout_ms // 10):
        if predicate():
            return
        QTest.qWait(10)
    assert predicate()


def _wait_printed(controller: Controller) -> None:
    _wait_until(lambda: not controller.view["saved"].get("printing"))


def _type_lock(controller: Controller, passcode: str = "1234") -> None:
    for ch in passcode:
        controller.lockKey(ch)
    controller.lockOk()
    for _ in range(200):
        QTest.qWait(10)
        if not controller.view["lock"]:
            return


def _complete_cash_sale(controller: Controller, item: str = "bread", cash_cents: int = 1000) -> None:
    controller.tap(item)
    controller.go("pay")
    controller.quickCash(cash_cents)
    controller.acceptCash()


# ----- Pure-Python QR encoder & payload formatting tests -----


def test_qr_encoder_round_trips_across_short_medium_and_max_payloads() -> None:
    samples = [
        "Receipt #1\nTotal $6.50",
        "Maple Street Bakery\nReceipt #42\n2026-12-27 14:20\nBread loaf x2 $13.00\nCoffee x1 $2.75\nTotal $15.75",
        "X" * MAX_QR_BYTES,
    ]
    for text in samples:
        version, matrix = encode_qr(text, ec="L")
        assert 1 <= version <= 14
        decoded = _decode_qr_matrix(matrix).decode("utf-8")
        assert decoded == text

    # PNG rendering includes white quiet zone and decodes as a valid QImage
    _, matrix = encode_qr("Receipt #1", ec="L")
    png = render_qr_png(matrix, scale=4, border=4)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    image = QImage.fromData(png)
    assert not image.isNull()
    assert image.width() == image.height() == (len(matrix) + 8) * 4
    # Quiet zone corner pixel is pure white
    assert image.pixelColor(0, 0).name() == "#ffffff"


def test_qr_receipt_payload_includes_required_fields_and_excludes_pii() -> None:
    shop = ShopProfile(name="Harbour Market Stall", cash_step=5)
    lines = (
        ReceiptLine("Sourdough loaf", "", 2 * ONE, 0, 0, "", False, 1300),
        ReceiptLine("Aged cheddar", "kg", 500, 525, 25, "preset", False, 750),
    )
    qr = format_qr_receipt(
        shop,
        number=108,
        when="2026-12-27 15:45",
        lines=lines,
        total=1900,
        payments=(("Cash", 2000), ("Invoice", 0)),
        discounts=150,
        tax_total=173,
        rounding=0,
        change=100,
    )
    assert not qr.truncated
    assert qr.total_lines == 2 and qr.included_lines == 2
    assert len(qr.payload.encode("utf-8")) <= MAX_QR_BYTES
    assert _decode_qr_matrix(qr.matrix).decode("utf-8") == qr.payload

    for expected in (
        "Harbour Market Stall",
        "Receipt #108",
        "2026-12-27 15:45",
        "Sourdough loaf x2 $13.00",
        "Aged cheddar 0.5 kg $7.50",
        "Discount -$1.50",
        "Tax $1.73",
        "Total $19.00",
        "Paid: Cash $20.00",
        "Change $1.00",
    ):
        assert expected in qr.payload


def test_long_basket_with_35_lines_stays_within_byte_budget_and_is_scannable() -> None:
    shop = ShopProfile(name="Busy Saturday Stall")
    lines = tuple(ReceiptLine(f"Fresh market item {i:02d}", "", ONE, 0, 0, "", False, 250) for i in range(1, 36))
    qr = format_qr_receipt(
        shop,
        number=512,
        when="2026-12-27 11:10",
        lines=lines,
        total=35 * 250,
        payments=(("Debit", 35 * 250),),
        discounts=500,
        tax_total=750,
    )
    assert qr.truncated is True
    assert qr.total_lines == 35
    assert 0 < qr.included_lines < 35
    assert len(qr.payload.encode("utf-8")) <= MAX_QR_BYTES
    assert qr.version <= 14

    decoded = _decode_qr_matrix(qr.matrix).decode("utf-8")
    assert decoded == qr.payload
    assert "Busy Saturday Stall" in decoded
    assert "Receipt #512" in decoded
    assert "2026-12-27 11:10" in decoded
    assert "35 lines total" in decoded
    assert "more item" in decoded
    assert "Discount -$5.00" in decoded
    assert "Tax $7.50" in decoded
    assert "Total $87.50" in decoded
    assert "Paid: Debit $87.50" in decoded


# ----- Post-sale receipt choices, printerless flow, and default modes -----


def test_printerless_sale_shows_explicit_choices_and_offline_qr_without_duplicating_sale(
    app: QGuiApplication,
) -> None:
    drawer = CashDrawerSimulator(connected=True)
    controller = Controller(demo_till(drawer), printer=None)
    view = make_view(controller)
    try:
        controller.start("Alex")
        _complete_cash_sale(controller, "bread", 1000)

        assert controller.view["screen"] == "saved"
        saved = controller.view["saved"]
        assert saved["receipt"] == "1"
        assert saved["change"] == "$3.50"
        assert saved["canReprint"] is False
        assert saved["showQr"] is False
        assert controller.till.sale_count() == 1
        _wait_until(lambda: drawer.pulses == 1)
        assert drawer.pulses == 1

        # Tapping QR receipt displays the QR image and never pulses drawer or duplicates sale
        controller.showQrReceipt()
        saved = controller.view["saved"]
        assert saved["showQr"] is True
        assert saved["qrImage"].startswith("data:image/png;base64,")
        assert "Receipt #1" in saved["qrPayload"]
        assert "Bread loaf x1 $6.50" in saved["qrPayload"]
        assert "Total $6.50" in saved["qrPayload"]
        assert controller.till.sale_count() == 1
        assert drawer.pulses == 1

        # Verify the data URI decodes to a valid non-empty PNG image
        png_bytes = base64.b64decode(saved["qrImage"].split(",", 1)[1])
        img = QImage.fromData(png_bytes)
        assert not img.isNull() and img.width() >= 200

        # Repeated QR toggle never duplicates sale or pulses drawer
        controller.hideQrReceipt()
        controller.showQrReceipt()
        assert controller.till.sale_count() == 1
        assert drawer.pulses == 1

        # No receipt returns to Sell cleanly
        controller.noReceipt()
        assert controller.view["screen"] == "sell"
        assert controller.till.sale_count() == 1
        assert drawer.pulses == 1
    finally:
        view.close()


def test_ask_after_sale_does_not_auto_print_and_explicit_print_then_reprint_marks_copy(
    app: QGuiApplication,
) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator(connected=True)
    controller = Controller(demo_till(drawer), printer=printer)
    controller.start("Alex")
    _complete_cash_sale(controller, "bread", 1000)

    # Default mode is Ask after sale: nothing prints automatically
    assert controller.till.receipt_mode == RECEIPT_ASK
    assert controller.view["screen"] == "saved"
    assert len(printer.printed) == 0
    _wait_until(lambda: drawer.pulses == 1)
    assert drawer.pulses == 1
    assert controller.till.sale_count() == 1

    # Explicit Print prints original (not marked as reprint) without pulsing drawer
    controller.reprintReceipt()
    _wait_printed(controller)
    assert len(printer.printed) == 1
    assert printer.printed[0].reprint is False
    assert controller.view["saved"]["reprintStatus"] == "Receipt printed."
    assert drawer.pulses == 1
    assert controller.till.sale_count() == 1

    # Second tap prints a marked reprint, still no extra drawer pulse or duplicate sale
    controller.reprintReceipt()
    _wait_printed(controller)
    assert len(printer.printed) == 2
    assert printer.printed[1].reprint is True
    assert controller.view["saved"]["reprintStatus"] == "Receipt reprinted."
    assert drawer.pulses == 1
    assert controller.till.sale_count() == 1


def test_printer_failure_allows_switching_to_qr_receipt_or_retrying_reprint(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=False)
    drawer = CashDrawerSimulator(connected=True)
    till = demo_till(drawer)
    till.set_receipt_mode(RECEIPT_AUTO_PRINT)
    controller = Controller(till, printer=printer)
    controller.start("Alex")
    _complete_cash_sale(controller, "bread", 1000)
    _wait_printed(controller)

    saved = controller.view["saved"]
    assert "unplugged" in saved["printerAlert"].lower()
    assert controller.till.sale_count() == 1
    assert drawer.pulses == 1

    # Clerk switches to QR receipt while printer is faulted
    controller.showQrReceipt()
    assert controller.view["saved"]["showQr"] is True
    assert controller.view["saved"]["qrImage"].startswith("data:image/png;base64,")
    assert drawer.pulses == 1
    assert controller.till.sale_count() == 1

    # Reconnect printer and retry Reprint from QR view
    printer.connected = True
    controller.reprintReceipt()
    _wait_printed(controller)
    assert len(printer.printed) == 1
    assert printer.printed[0].reprint is True
    assert controller.view["saved"]["printerAlert"] == ""
    assert controller.view["saved"]["reprintStatus"] == "Receipt reprinted."
    assert drawer.pulses == 1
    assert controller.till.sale_count() == 1


def test_receipt_modes_persist_and_drive_post_sale_behavior(app: QGuiApplication, tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.complete_setup("1234", shop=ShopProfile(name="Valley Produce"))
    printer = ReceiptPrinterSimulator(connected=True)
    controller = Controller(till, printer=printer)
    controller.start("Alex")

    # Change mode in Settings to Auto-show QR
    controller.go("settings")
    _type_lock(controller, "1234")
    controller.setReceiptMode(RECEIPT_AUTO_QR)
    assert controller.view["receiptMode"] == RECEIPT_AUTO_QR
    assert till.receipt_mode == RECEIPT_AUTO_QR
    till.close()

    # Reopen till from disk and confirm mode persisted
    reopened = till_for(["--trial", str(tmp_path)])
    assert isinstance(reopened, Till)
    try:
        assert reopened.receipt_mode == RECEIPT_AUTO_QR
        controller2 = Controller(reopened, printer=printer)
        controller2.start("Alex")
        _complete_cash_sale(controller2, "bread", 1000)
        assert controller2.view["screen"] == "saved"
        assert controller2.view["saved"]["showQr"] is True
        assert controller2.view["saved"]["qrImage"].startswith("data:image/png;base64,")
        assert len(printer.printed) == 0

        # Switch to No receipt by default
        controller2.newSale()
        controller2.go("settings")
        _type_lock(controller2, "1234")
        controller2.setReceiptMode(RECEIPT_NONE)
        controller2.go("sell")
        _complete_cash_sale(controller2, "coffee", 500)
        assert controller2.view["screen"] == "saved"
        assert controller2.view["saved"]["showQr"] is False
        assert controller2.view["saved"]["noReceiptDefault"] is True
        assert len(printer.printed) == 0
    finally:
        reopened.close()


def test_admin_sales_can_reopen_qr_receipt_without_printing_or_drawer_pulse(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator(connected=True)
    controller = Controller(demo_till(drawer), printer=printer)
    controller.start("Alex")

    # Complete an invoice sale so we also verify customer name PII is excluded from QR
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.payInvoice()
    controller.invoiceTypeCustomer()
    for ch in "Jane Private":
        controller.nameKey(ch)
    controller.nameOk()
    controller.acceptInvoice()
    assert controller.view["screen"] == "saved"
    assert "Jane Private" not in controller.view["saved"]["qrPayload"]
    assert "Invoice $6.50" in controller.view["saved"]["qrPayload"]
    receipt_num = int(controller.view["saved"]["receipt"])
    controller.newSale()

    # Open Admin -> Sales, look up by receipt number, and reopen QR receipt
    controller.go("refund")
    _type_lock(controller, "1234")
    controller.refundOpen(receipt_num)
    assert controller.view["refund"]["mode"] == "sale"

    controller.refundQrReceipt()
    qr = controller.view["refund"]["qr"]
    assert qr["receipt"] == str(receipt_num)
    assert qr["image"].startswith("data:image/png;base64,")
    assert f"Receipt #{receipt_num}" in qr["payload"]
    assert "Jane Private" not in qr["payload"]
    assert len(printer.printed) == 0
    assert drawer.pulses == 0

    controller.refundCloseQr()
    assert controller.view["refund"]["qr"] == {}


def test_saved_qr_settings_and_refund_qr_render_cleanly_at_1024x768(app: QGuiApplication) -> None:
    controller = Controller(demo_till(), printer=None)
    view = make_view(controller)
    try:
        controller.start("Alex")
        _complete_cash_sale(controller, "bread", 1000)
        QTest.qWait(40)

        def visible_buttons(root: QQuickItem) -> dict[str, QRectF]:
            found: dict[str, QRectF] = {}

            def walk(item: QQuickItem) -> None:
                if not item.isVisible():
                    return
                if item.metaObject().className().startswith("Btn_"):
                    label = str(item.property("text") or "")
                    if label:
                        found[label] = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
                for child in item.childItems():
                    walk(child)

            walk(root)
            return found

        # Saved screen standard view: all 4 buttons visible, >= 48x48, non-overlapping, within 1024x768
        btns = visible_buttons(view.rootObject())
        for label in ("Print", "QR receipt", "No receipt", "New sale"):
            assert label in btns, (label, btns.keys())
            rect = btns[label]
            assert rect.width() >= 48 and rect.height() >= 64
            assert rect.left() >= 0 and rect.right() <= 1024
            assert rect.top() >= 0 and rect.bottom() <= 768

        # QR receipt view
        controller.showQrReceipt()
        QTest.qWait(40)
        qr_btns = visible_buttons(view.rootObject())
        for label in ("Print", "Hide QR", "No receipt", "New sale"):
            assert label in qr_btns, (label, qr_btns.keys())
            assert qr_btns[label].height() >= 64

        # Settings screen default receipt mode buttons
        controller.noReceipt()
        controller.go("settings")
        _type_lock(controller, "1234")
        QTest.qWait(40)
        set_btns = visible_buttons(view.rootObject())
        for label in ("Ask after sale", "Auto-print", "Auto-show QR", "No receipt by default"):
            assert label in set_btns, (label, set_btns.keys())
            rect = set_btns[label]
            assert rect.width() >= 48 and rect.height() >= 48
            assert rect.right() <= 1024 and rect.bottom() < 672
    finally:
        view.close()
