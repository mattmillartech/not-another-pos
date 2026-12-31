"""Make every picture in docs/screens again, by working the real screens.

    uv run --locked python scripts/screenshots.py [FOLDER]

Only the made-up demo products are used, in the demo or in a trial that is thrown away.
The recovery key in the setup picture is made up too, and opens nothing. Nothing appears
on the display: Qt draws offscreen, in software. Pictures that no scene makes any more
are removed from the folder.
"""

from __future__ import annotations

import base64
import gc
import os
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

if __name__ == "__main__":  # before Qt is loaded
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_QUICK_BACKEND"] = "software"
    os.environ["QT_SCALE_FACTOR"] = "1"

from PySide6.QtCore import QCoreApplication, Qt, QThread, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtQuick import QQuickView

from napos import demo
from napos.__main__ import controller_for
from napos.agent.server import Connector
from napos.data.keys import recovery_text
from napos.devices import KeyboardScanner, PrinterReadiness
from napos.devices.hardware import Devices, Hardware
from napos.devices.printer import EscposPrinter
from napos.domain.devices import DeviceSettings
from napos.domain.scale import ScaleReading, scale_time
from napos.services.till import Till, open_trial
from napos.ui import controller as controller_module
from napos.ui import importing
from napos.ui.controller import Controller
from napos.ui.window import make_view

SCREENS = Path(__file__).resolve().parent.parent / "docs" / "screens"
MADE_UP_KEY = recovery_text(bytes(range(0, 256, 8)))
OPENED = datetime(2026, 3, 14, 10, 30)  # the same clock in every picture, wherever they are made
CSV = """key,name,price,category,stock
coffee,Coffee,2.95,Drinks,
scone,Cheese scone,3.25,Food,12
honey,Honey jar,12.00,Food,9
apron,Canvas apron,24.00,Gifts,4
"""


class MadeUpScale:
    """A scale that always reads the same, so the picture does not depend on what is plugged in."""

    connected = True

    def read(self) -> ScaleReading:
        return ScaleReading(350, "lb", True, scale_time())

    def close(self) -> None:
        pass


class MadeUpHardware(Hardware):
    """The same printer and port whatever computer the pictures are made on. Nothing is printed or opened."""

    def printers(self) -> list[str]:
        return ["Receipt printer"]

    def ports(self) -> list[str]:
        return ["COM3"]

    def open(self, settings: DeviceSettings) -> Devices:
        printer = EscposPrinter(Nowhere(), settings.columns) if settings.printer else None
        scale = MadeUpScale() if settings.scale_port else None
        return Devices(printer, None, scale)  # type: ignore[arg-type]


class Nowhere:
    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        pass

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        return PrinterReadiness("ready")


class Shop:
    """The till's window, worked as a clerk would, with a camera."""

    def __init__(self, folder: Path, till: Till | None = None) -> None:
        self.folder = folder
        self.app: Controller = controller_for(till, MadeUpHardware() if till else None)
        self.app.now = OPENED.timestamp
        self.app.till.store.clock = lambda: OPENED.astimezone().isoformat()
        self.view: QQuickView = make_view(self.app)
        self.view.show()
        self._scan_at = 1000

    def close(self) -> None:
        self.view.setSource(QUrl())
        self.view.close()
        self.app.close()
        self.app.till.close()

    def wait(self, done: Callable[[], bool] = lambda: True) -> None:
        """Let the screen catch up, and wait for work away from it."""
        for _ in range(500):
            for _ in range(5):
                QCoreApplication.processEvents()
            if done():
                return
            QThread.msleep(10)
        raise RuntimeError("the till did not finish")

    def picture(self, name: str) -> None:
        self.wait()
        image = self.view.grabWindow()
        if (image.width(), image.height()) != (1024, 768) or not image.save(str(self.folder / f"{name}.png")):
            raise RuntimeError(f"{name} could not be saved")

    def type(self, text: str) -> None:
        for pressed in text:
            self.app.key(pressed)

    def write(self, text: str) -> None:
        for letter in text:
            self.app.nameKey(letter)

    def scan(self, code: str) -> None:
        scanner = self.app.scanner
        assert isinstance(scanner, KeyboardScanner)
        self._scan_at += 1000
        for number, letter in enumerate(code + "\r"):
            scanner.key(letter, self._scan_at + number)

    def passcode(self) -> None:
        for digit in demo.ADMIN_PASSCODE:
            self.app.lockKey(digit)
        self.app.lockOk()
        self.wait(lambda: not (self.app._lock and self.app._lock.busy))

    @property
    def state(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.app.view)

    def admin(self, screen: str = "admin") -> None:
        self.app.go(screen)
        if self.state["lock"]:
            self.passcode()

    def weigh(self, key: str, weight: str) -> None:
        self.app.tap(key)
        self.app.useManualWeight()
        self.type(weight)
        self.app.acceptEntry()

    def pay_cash(self, cents: int = 0) -> None:
        self.app.go("pay")
        self.app.quickCash(cents)
        self.app.acceptCash()
        self.wait(lambda: not self.state["saved"].get("printing"))


@contextmanager
def demo_shop(folder: Path) -> Iterator[Shop]:
    shop = Shop(folder)
    try:
        yield shop
    finally:
        shop.close()


@contextmanager
def trial_shop(folder: Path, data: Path) -> Iterator[Shop]:
    till = open_trial(data, demo.PRODUCTS, demo.TAX, demo.people())
    if till.needs_setup:
        till.recovery_key = MADE_UP_KEY  # the real one, even of a trial that is thrown away, is never drawn
    shop = Shop(folder, till)
    try:
        yield shop
    finally:
        shop.close()


def setting_up_and_unfinished(folder: Path) -> None:
    with tempfile.TemporaryDirectory() as data:
        with trial_shop(folder, Path(data)) as shop:
            app = shop.app
            app._setup_ctrl.setupToggleConfirm()
            app._setup_ctrl.setupKey("1")
            app._setup_ctrl.setupKey("2")
            shop.picture("01-setup")
            app._setup_ctrl.setupBack()
            app._setup_ctrl.setupBack()
            for _ in range(2):
                for digit in demo.ADMIN_PASSCODE:
                    app._setup_ctrl.setupKey(digit)
                app._setup_ctrl.setupOk()
            shop.wait(lambda: not app._setup_busy)
            app.start("Alex")
            for key in ("bread", "pie", "coffee"):
                app.tap(key)
            app.go("pay")
            app.quickCash(500)
            app.acceptCash()
            app.payMode("others")
            shop.type("12")
            app.paying.startCard()  # and the power goes
        with trial_shop(folder, Path(data)) as shop:
            shop.picture("39-unfinished-checkout")


def devices(folder: Path) -> None:
    with tempfile.TemporaryDirectory() as data, trial_shop(folder, Path(data)) as shop:
        app = shop.app
        app._setup_ctrl.setupToggleConfirm()
        for _ in range(2):
            for digit in demo.ADMIN_PASSCODE:
                app._setup_ctrl.setupKey(digit)
            app._setup_ctrl.setupOk()
        shop.wait(lambda: not app._setup_busy)
        app.start("Alex")
        shop.admin("settings")
        app.go("devices")
        shop.wait(lambda: app._device_scan is None)
        app._devices_ctrl.nextPrinter()
        app._devices_ctrl.toggleDrawerPluggedIn()
        app._devices_ctrl.nextScalePort()
        app._devices_ctrl.toggleWeightUnit()
        shop.picture("70-devices")

        kept = app.till.backups
        assert kept is not None
        app._backups.stop_timer()  # nothing is written: the folder and the times are made up
        kept.folder = Path("/media/till/BACKUPS/napos-backups-3f9a2c")
        kept.last_good = OPENED.timestamp()
        app.go("backups")
        shop.picture("76-backups")
        kept.last_good = OPENED.timestamp() - 3 * 3600
        kept.error = "The backup drive is not connected."
        app.changed.emit()
        shop.picture("77-backup-overdue")


def agent_proposals(folder: Path) -> None:
    """Show a review using a generated fixture image and the real file exchange."""
    with tempfile.TemporaryDirectory() as data:
        root = Path(data)
        till = controller_module.demo_till()
        exchange = root / "exchange"
        till.agent_dir = exchange
        shop = Shop(folder, till)
        try:
            app = shop.app
            app.start("Alex")
            shop.admin("agent")
            app._agent_ctrl.toggleAgent()
            app._agent_ctrl.askAgentPictures()
            image = QImage(480, 360, QImage.Format.Format_RGB32)
            image.fill(QColor("#f4f1ea"))
            painter = QPainter(image)
            painter.setBrush(QColor("#b58b5b"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(100, 75, 280, 210)
            painter.end()
            path = root / "sample.png"
            if not image.save(str(path)):
                raise RuntimeError("Could not make the sample proposal picture")
            connector = Connector(exchange)
            connector.propose(
                "picture",
                "pie",
                "Sample picture for the catalogue.",
                {"image_base64": base64.b64encode(path.read_bytes()).decode("ascii")},
                request_id=str(connector.get_request()["id"]),
            )
            app._agent_ctrl.pollAgent()

            def preview_ready() -> bool:
                pixel = shop.view.grabWindow().pixelColor(390, 380)
                return pixel.isValid() and pixel.red() > pixel.blue() + 40  # the centre of the brown fixture

            shop.wait(preview_ready)
            shop.picture("75-agent-proposal")
        finally:
            shop.close()


def product_pictures(folder: Path) -> None:
    """Product pictures, made up here from plain shapes."""
    with tempfile.TemporaryDirectory() as data, demo_shop(folder) as shop:
        app = shop.app
        for number, colour in enumerate(("#c0392b", "#27ae60", "#f39c12", "#8e44ad", "#2980b9"), 1):
            image = QImage(480, 360, QImage.Format.Format_RGB32)
            image.fill(QColor("#f4f1ea"))
            painter = QPainter(image)
            painter.setBrush(QColor(colour))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(110, 50, 260, 260)
            painter.end()
            path = Path(data) / f"picture-{number}.png"
            image.save(str(path))
            os.utime(path, ns=(number * 10**9, number * 10**9))
        found = controller_module.picture_roots
        controller_module.picture_roots = lambda: [Path(data)]
        try:
            app.start("Alex")
            shop.admin()
            app.openPictures()
            shop.wait(lambda: bool(shop.state["admin"]["pictures"]["choices"]))
            shop.picture("72-picture-picker")
            app.choosePicture(0)
            shop.picture("73-product-with-picture")
            app.go("sell")
            shop.picture("74-sell-with-picture")
        finally:
            controller_module.picture_roots = found


def selling(folder: Path) -> None:
    with demo_shop(folder) as shop:
        app = shop.app
        shop.picture("02-start")
        app.start("Alex")
        app.tap("coffee")
        app.holdCart()
        app.editParkedNote(1)
        shop.write("back in five")
        app.nameOk()
        for key in ("bread", "bread", "pie"):
            app.tap(key)
        shop.weigh("cheese", "0.35")
        app.tap("jam")
        app.tap("coffee")
        shop.picture("03-sell")
        app.openSearch()
        shop.write("ho")
        shop.picture("04-search")
        app.nameOk()
        shop.picture("05-search-results")
        app.clearSearch()
        app.tap("nuts")
        app.useManualWeight()
        app.startTypeTare()
        shop.type("0.05")
        app.acceptTare()
        shop.type("0.3")
        shop.picture("06-weigh")
        app.cancelEntry()
        shop.scan("0009999")
        shop.picture("07-unknown-scan")
        app.dismissUnknownCode()
        app.openCustomAmount()
        shop.passcode()
        app.editCustomLabel()
        shop.write("gift wrap")
        app.nameOk()
        shop.type("4.50")
        shop.picture("08-custom-amount")
        app.cancelCustomAmount()
        app.typeQuantity(1)
        app.openLineDiscount()
        app.adminDiscount()
        shop.passcode()
        shop.type("20")
        shop.picture("09-line-discount")
        app.applyDiscount()
        app.openDiscount()
        shop.type("10")
        shop.picture("71-staff-discount")
        app.discountCode()
        shop.type(demo.DISCOUNT_CODE)
        shop.picture("10-sale-discount")
        app.applyCode()
        shop.picture("11-discounted")
        app.openDiscount()
        app.removeDiscount()
        app.holdCart()
        app.toggleParked()
        shop.picture("12-parked-baskets")
        app.closeParked()
        app._closing_ctrl.openDrawer("cash_drop")
        app._closing_ctrl.drawerReason("Safe drop")
        shop.type("200")
        shop.picture("13-cash-drawer")
        app._closing_ctrl.drawerCancel()


def paying(folder: Path) -> None:
    with demo_shop(folder) as shop:
        app = shop.app
        app.start("Alex")
        for key in ("bread", "jam", "pie", "coffee"):
            app.tap(key)
        app.go("pay")
        app.quickCash(5000)
        shop.picture("14-pay")
        app.paying.payOther("")
        app.paying.voucherStep(1)
        shop.picture("17-voucher")
        app.paying.acceptOther()
        app.payMode("others")
        shop.type("15")
        app.paying.stageCard("Debit")
        shop.picture("15-pay-split")
        app.paying.startCard()
        shop.picture("16-card-pending")
        app.cardResult("approved")
        app.startReverse()
        app.toggleVoided(1)
        shop.picture("18-reverse-payments")
        app.cancelReverse()
        app.quickCash(2000)
        app.acceptCash()
        shop.wait(lambda: not shop.state["saved"]["printing"])
        shop.picture("19-sale-saved")
        app.newSale()

        # Money goes back in every way it came.
        shop.admin("refund")
        app._refunds_ctrl.refundOpen(1)
        app._refunds_ctrl.refundLineAll(1)
        app._refunds_ctrl.refundLineAll(2)
        app._refunds_ctrl.refundReason("Changed their mind")
        shop.picture("30-refund")
        app._refunds_ctrl.refundRestock(1)
        app._refunds_ctrl.refundReview()
        shop.picture("31-refund-review")
        app._refunds_ctrl.refundConfirm()
        shop.picture("32-refund-done")
        app._refunds_ctrl.refundBack()
        app.go("sell")
        shop.weigh("cheese", "0.42")
        app.tap("lemonade")
        shop.pay_cash()
        app.newSale()
        shop.admin("refund")
        shop.picture("29-sales")

        app.go("close")
        expected = round(float(shop.state["close"]["expected"].replace("$", "").replace(",", "")) * 100)
        shop.type(f"{(expected - 125) / 100:.2f}")
        app._closing_ctrl.saveCount()
        shop.picture("33-close-day")
        app.go("sell")
        app.tap("coffee")
        shop.pay_cash()
        app.newSale()
        shop.admin("close")
        shop.picture("34-close-stale")


def other_ways(folder: Path) -> None:
    with demo_shop(folder) as shop:
        app = shop.app
        app.start("Alex")
        shop.admin("methods")
        app.methods.methodPick("Voucher")
        shop.picture("55-payment-methods")
        for name in ("gift certificate", "market token"):
            app.methods.methodAdd()
            shop.write(name)
            shop.picture("56-new-payment-method")
            app.nameOk()
            if name.startswith("gift"):
                app.methods.methodToggle("same_form")
                app.methods.methodToggle("change")
            else:
                app.methods.methodTypeFace()
                shop.type("2")
                shop.picture("57-voucher-value")
                app.methods.methodSaveFace()
                app.methods.methodToggle("restricted")
                app.methods.methodOpenMarking()
                app.methods.methodToggleProduct("jam")
                app.methods.methodCloseMarking()
            app.methods.methodToggle("active")
        shop.picture("58-payment-method-rules")
        app.go("admin")
        app.pick("bread")
        app.openMarks()
        app.markProduct(shop.state["admin"]["marks"][1]["key"])
        shop.picture("59-marked-products")
        app.go("sell")
        for customer, note, keys in (
            ("Example Hall", "", ("tea", "tea", "honey")),
            ("Made-up Bakery", "order 12", ("jam", "jam", "jam", "pie")),
            ("Sample School", "", ("candle", "juice", "juice")),
        ):
            for key in keys:
                app.tap(key)
            app.go("pay")
            app.payMode("others")
            app.paying.payInvoice()
            app.paying.invoiceTypeCustomer()
            for at, letter in enumerate(customer):
                if at and letter.isupper():  # the first one is a capital anyway
                    app.nameShift()
                app.nameKey(letter.lower())
            app.nameOk()
            if note:
                app.paying.invoiceTypeNote()
                shop.write(note)
                app.nameOk()
            if customer.startswith("Sample"):
                shop.picture("60-invoice")
            app.paying.acceptInvoice()
            shop.wait(lambda: not shop.state["saved"].get("printing"))
            shop.picture("61-invoice-saved")
            app.newSale()
        app.tap("pie")
        app.tap("bread")
        app.go("pay")
        app.payMode("others")
        app.paying.payOther("")
        shop.picture("62-other-ways-of-paying")
        app.paying.payOther(shop.state["pay"]["others"][1]["key"])
        shop.type("25")
        shop.picture("63-any-amount")
        app.payMode("others")
        app.paying.stageCard("Credit")
        app.paying.startCard()
        shop.picture("64-credit-exception")
        app.paying.takeException()
        app.cardResult("approved")
        shop.wait(lambda: not shop.state["saved"].get("printing"))
        app.newSale()
        shop.admin("invoices")
        app._invoices_ctrl.invoiceLook(2)
        shop.picture("65-invoices")
        app._invoices_ctrl.invoicePay()
        app._invoices_ctrl.invoiceWay("Cheque")
        app._invoices_ctrl.invoicePaymentNote()
        shop.write("number 104")
        app.nameOk()
        shop.picture("66-invoice-paid")
        app._invoices_ctrl.invoiceConfirm()
        shop.passcode()
        app._invoices_ctrl.invoiceDone()
        app._invoices_ctrl.invoiceLook(1)
        app._invoices_ctrl.invoicePay()
        app._invoices_ctrl.invoiceWay("Cash")
        app._invoices_ctrl.invoiceConfirm()
        shop.passcode()
        shop.picture("67-invoice-paid-in-cash")
        app._invoices_ctrl.invoiceDone()
        app._invoices_ctrl.invoicesTab("paid")
        app._invoices_ctrl.invoiceLook(2)
        shop.picture("68-invoices-paid")
        app.go("close")
        shop.picture("69-close-day-with-invoices")


def paying_out(folder: Path) -> None:
    with demo_shop(folder) as shop:
        app = shop.app

        def pay(kind: int, row: int, rate: int, typed: str, source: str = "cash") -> None:
            app._payouts_ctrl.payoutKind(shop.state["payouts"]["kinds"][kind]["id"])
            app._payouts_ctrl.payoutPayee(shop.state["payouts"]["payees"][row]["id"])
            app._payouts_ctrl.payoutRate(shop.state["payouts"]["rates"][rate]["id"] if rate >= 0 else 0)
            shop.type(typed)
            app._payouts_ctrl.payoutFrom(source)

        def confirm() -> None:
            app._payouts_ctrl.payoutReview()
            app._payouts_ctrl.payoutConfirm()
            shop.passcode()

        app.start("Alex")
        shop.admin("payouts")
        shop.picture("40-payout-payee")
        pay(1, 2, 0, "7.5")
        shop.picture("41-payout-amount")
        app._payouts_ctrl.payoutReview()
        shop.picture("42-payout-review")
        app._payouts_ctrl.payoutConfirm()
        shop.passcode()
        shop.picture("43-payout-done")
        app._payouts_ctrl.payoutDone()
        for kind, row, rate, typed, source in (
            (0, 0, 1, "23", "cash"),
            (0, 1, 1, "18.5", "cash"),
            (2, 0, 1, "2", "cash"),
            (1, 1, 0, "6.25", "other"),
        ):
            pay(kind, row, rate, typed, source)
            confirm()
            app._payouts_ctrl.payoutDone()
        pay(3, 0, -1, "96", "other")
        app._payouts_ctrl.payoutNote()
        shop.write("cheque 104")
        app.nameOk()
        app._payouts_ctrl.payoutStock()
        app._payouts_ctrl.payoutStockPick("honey")
        shop.type("12")
        app._payouts_ctrl.payoutStockSet()
        shop.picture("44-payout-stock")
        app._payouts_ctrl.payoutStockDone()
        confirm()
        app._payouts_ctrl.payoutDone()
        app._payouts_ctrl.payoutTab("history")
        app._payouts_ctrl.payoutLook(3)
        app._payouts_ctrl.payoutReverse()
        app._payouts_ctrl.payoutReason("Wrong amount")
        shop.picture("46-payout-reverse")
        app._payouts_ctrl.payoutConfirm()
        shop.passcode()
        app._payouts_ctrl.payoutDone()
        shop.picture("45-payout-history")
        app._payouts_ctrl.payoutTab("payees")
        app._payouts_ctrl.payoutPick(1)
        shop.picture("47-payees")
        app._payouts_ctrl.payoutTab("rates")
        app._payouts_ctrl.payoutPick(1)
        app._payouts_ctrl.payoutPrice()
        shop.type("18")
        shop.picture("48-payout-rate")


def administration(folder: Path) -> None:
    with demo_shop(folder) as shop, tempfile.TemporaryDirectory() as files:
        app = shop.app
        app.start("Alex")
        app.go("admin")
        shop.picture("20-passcode")
        shop.passcode()
        app.pick("bread")
        shop.picture("21-products")
        app.newProduct()
        shop.write("cheese scone")
        shop.picture("22-new-product")
        app.nameCancel()
        app.pick("coffee")
        app.editBarcode()
        shop.scan("0002001")
        shop.picture("23-barcode")
        app.nameCancel()
        app.pick("honey")
        app.startReceive()
        shop.type("24")
        shop.picture("25-receive-stock")
        app.pick("honey")
        app.startCorrection()
        app.setCorrectionReason("Damaged")
        shop.type("4")
        shop.picture("26-correct-count")
        app.pick("honey")
        app.go("sell")
        shop.scan("0002001")
        app.attachUnknownCode()
        shop.passcode()
        app.turnAdmin(1)
        app.pick("tea")
        shop.picture("24-code-for-product")
        app.cancelAttach()

        path = Path(files) / "new-products.csv"
        path.write_text(CSV, encoding="utf-8")
        app.set_import_folder(path.parent)
        app.go("import")
        app._import_ctrl.importSelectFile(str(path))
        shop.wait(lambda: not shop.state["importing"]["busy"])
        shop.picture("27-import-columns")
        app._import_ctrl.importRunPreview()
        shop.wait(lambda: not shop.state["importing"]["busy"])
        shop.picture("28-import-preview")

        app.go("settings")
        shop.picture("35-settings")
        app._tax_ctrl.toggleTax()
        shop.picture("36-tax-settings")
        app.go("admin")
        app.pick("candle")
        app.cycleTax()
        app.cycleTax()
        shop.picture("37-item-tax")
        app.go("sell")
        for key in ("candle", "tea", "soap"):
            app.tap(key)
        shop.picture("38-sale-with-tax")

        shop.admin()
        app.pick("bread")
        app._picker_ctrl.openPicker("category")
        shop.picture("78-category-picker")
        app._picker_ctrl.openPicker("groups")
        app._picker_ctrl.newChoice()
        shop.write("bakery")
        app.nameOk()
        for key in ("bread", "pie"):
            app._picker_ctrl.toggleMember(key)
        shop.picture("79-group-editor")
        app._picker_ctrl.closeGroup()
        app._picker_ctrl.closePicker()
        app._picker_ctrl.openPicker("filter_group")
        app._picker_ctrl.choose("Bakery")
        app.pick("bread")
        shop.picture("80-grouped-products")
        app.clearAdminFilters()
        app.go("sell")
        app.tap("__group__:Bakery")
        shop.picture("81-sell-group")


def reporting(folder: Path) -> None:
    with demo_shop(folder) as shop, tempfile.TemporaryDirectory() as files:
        app = shop.app
        app.start("Alex")
        shop.admin("settings")
        app._tax_ctrl.toggleTax()
        app.go("sell")
        for keys, vouchers in (
            (("bread", "jam", "pie"), 2),
            (("coffee", "lemonade", "candle"), 0),
            (("juice", "bread", "soap"), 1),
            (("honey", "bag"), 0),
        ):
            for key in keys:
                app.tap(key)
            shop.weigh("cheese" if vouchers else "nuts", "0.35")
            app.go("pay")
            if vouchers:
                app.paying.payOther("")
                for _ in range(vouchers - 1):
                    app.paying.voucherStep(1)
                app.paying.acceptOther()
                app.payMode("others")
                shop.type("10")
                app.paying.stageCard("Debit")
                app.paying.startCard()
                app.cardResult("approved")
                app.payMode("cash")
            app.quickCash(0)
            app.acceptCash()
            shop.wait(lambda: not shop.state["saved"].get("printing"))
            app.newSale()
        shop.admin("refund")
        app._refunds_ctrl.refundOpen(1)
        app._refunds_ctrl.refundLineAll(0)
        app._refunds_ctrl.refundReason("Damaged or spoiled")
        app._refunds_ctrl.refundReview()
        app._refunds_ctrl.refundConfirm()
        app._refunds_ctrl.refundBack()
        app.go("payouts")
        for kind, row, rate, typed in ((0, 0, 1, "23"), (1, 2, 0, "7.5")):
            app._payouts_ctrl.payoutKind(shop.state["payouts"]["kinds"][kind]["id"])
            app._payouts_ctrl.payoutPayee(shop.state["payouts"]["payees"][row]["id"])
            app._payouts_ctrl.payoutRate(shop.state["payouts"]["rates"][rate]["id"])
            shop.type(typed)
            app._payouts_ctrl.payoutReview()
            app._payouts_ctrl.payoutConfirm()
            shop.passcode()
            app._payouts_ctrl.payoutDone()

        def save(name: str) -> None:
            app._reports_ctrl.reportSaveAs()
            shop.write(name)
            app.nameOk()

        app.go("reports")
        app._reports_ctrl.reportGroup("method")
        app._reports_ctrl.reportPeriod("close")
        save("day sheet")
        app._reports_ctrl.reportShow()
        shop.picture("51-report-ways-of-paying")
        app._reports_ctrl.reportChange()
        app._reports_ctrl.reportGroup("product")
        app._reports_ctrl.reportPeriod("dates")
        app._reports_ctrl.reportOpenCalendar("first")
        app._reports_ctrl.reportPickDate((OPENED.date() - timedelta(days=13)).isoformat())
        save("two weeks by product")
        shop.picture("49-reports")
        app._reports_ctrl.reportShow()
        shop.picture("50-report-by-product")
        app.set_import_folder(Path(files))
        app._reports_ctrl.reportExport()
        assert app._saving_to
        app._saving_to.folder = Path("/media/till/USB stick")  # made up: the real one has another name every time
        app._emit()
        shop.picture("52-export-report")
        app._reports_ctrl.reportCancelExport()
        app._reports_ctrl.reportChange()
        app._reports_ctrl.reportTab("vouchers")
        app._reports_ctrl.reportShow()
        shop.picture("53-voucher-claim")
        app._reports_ctrl.reportChange()
        app._reports_ctrl.reportTab("payouts")
        app._reports_ctrl.reportGroup("payout")
        app._reports_ctrl.reportShow()
        shop.picture("54-payouts-report")


def make(folder: Path) -> list[str]:
    """Write every picture in the folder, remove any that is no longer made, and say which there are."""
    folder.mkdir(parents=True, exist_ok=True)
    drives, importing._usb_roots = importing._usb_roots, list  # not the disks of whoever makes them
    try:
        with tempfile.TemporaryDirectory() as new:
            for scenes in (
                setting_up_and_unfinished,
                devices,
                selling,
                product_pictures,
                agent_proposals,
                paying,
                administration,
                paying_out,
                reporting,
                other_ways,
            ):
                scenes(Path(new))
                gc.collect()  # a later scene's background thread must not destroy this one's window
            pictures = sorted(Path(new).glob("*.png"))
            for old in folder.glob("*.png"):
                if old.name not in {picture.name for picture in pictures}:
                    old.unlink()
            for picture in pictures:
                (folder / picture.name).write_bytes(picture.read_bytes())
    finally:
        importing._usb_roots = drives
    return [picture.name for picture in pictures]


if __name__ == "__main__":
    application = QGuiApplication(sys.argv[:1])
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else SCREENS
    print(f"{len(make(target))} pictures in {target}")
