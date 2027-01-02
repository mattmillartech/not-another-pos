"""Focused tests for QQuickImageProvider, scoped domain signals, view caching, and composed sub-controllers."""

from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQuick import QQuickView
from ui_helpers import admin

from napos import demo
from napos.agent.sdk import Connector
from napos.devices.hardware import Devices, Hardware
from napos.domain.devices import DeviceSettings
from napos.domain.sale import Payment, Product, Sale
from napos.services.till import open_trial
from napos.ui.backing_up import BackupController
from napos.ui.controller import Controller, demo_till
from napos.ui.paying import PayingController
from napos.ui.pictures import PICTURE_PROVIDER, PictureProvider, decode_picture
from napos.ui.staff import StaffController
from napos.ui.state import Naming, SellPanel
from napos.ui.window import CUSTOMER_QML, make_view
from napos.ui.workers import DaemonPool


def _jpeg_bytes(color: Qt.GlobalColor = Qt.GlobalColor.blue) -> bytes:
    image = QImage(160, 120, QImage.Format.Format_RGB32)
    image.fill(color)
    from PySide6.QtCore import QBuffer, QIODevice

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "PNG")
    return decode_picture(bytes(buf.data().data()))


def _contains_base64_jpeg(value: Any) -> bool:
    if isinstance(value, str):
        return "data:image/jpeg;base64," in value
    if isinstance(value, dict):
        return any(_contains_base64_jpeg(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_base64_jpeg(v) for v in value)
    return False


def test_picture_provider_serves_and_caches_product_picker_and_proposal_images(tmp_path: Path) -> None:
    QGuiApplication.instance() or QGuiApplication([])
    jpeg = _jpeg_bytes(Qt.GlobalColor.red)
    other_jpeg = _jpeg_bytes(Qt.GlobalColor.green)

    till = demo_till()
    till.agent_dir = tmp_path / "agent"
    try:
        bread = replace(till.products["bread"], picture=jpeg)
        till.put_product(bread)

        controller = Controller(till)
        try:
            controller.start("Alex")
            # Product tiles and sell property use image:// URLs and zero base64 strings.
            sell_view = controller.sell
            bread_tile = next(t for t in sell_view["tiles"] if t["key"] == "bread")
            url = bread_tile["picture"]
            assert url.startswith(f"image://{PICTURE_PROVIDER}/product/bread/")
            assert not _contains_base64_jpeg(controller.view)
            assert not _contains_base64_jpeg(sell_view)

            # TillView registers the QQuickImageProvider on its QML engine.
            view = make_view(controller)
            try:
                provider = view.engine().imageProvider(PICTURE_PROVIDER)
                assert isinstance(provider, PictureProvider)
            finally:
                view.close()

            # PictureProvider decodes JPEG bytes and caches the QImage by id.
            calls: list[str] = []

            def spy_resolve(image_id: str) -> bytes:
                calls.append(image_id)
                return controller.picture_bytes(image_id)

            cached_provider = PictureProvider(spy_resolve, max_entries=8)
            image_id = url.removeprefix(f"image://{PICTURE_PROVIDER}/")
            first = cached_provider.requestImage(image_id, QSize(), QSize())
            second = cached_provider.requestImage(image_id, QSize(), QSize(64, 64))
            assert not first.isNull()
            assert second.width() <= 64 and second.height() <= 64
            assert calls == [image_id]  # decoded once, served from cache on second call

            # Admin view uses image:// URL and updates revision token when picture changes.
            admin(controller)
            controller.pick("bread")
            admin_url_1 = controller.view["admin"]["picture"]
            assert admin_url_1 == url
            assert not _contains_base64_jpeg(controller.view)

            till.put_product(replace(till.products["bread"], picture=other_jpeg))
            admin_url_2 = controller.view["admin"]["picture"]
            assert admin_url_2.startswith(f"image://{PICTURE_PROVIDER}/product/bread/")
            assert admin_url_2 != admin_url_1

            # Proposal previews use image:// URLs and resolve through controller.picture_bytes.
            assert controller._agent is not None
            controller.go("agent")
            controller.toggleAgent()
            controller.askAgentPictures()
            connector = Connector(till.agent_dir)  # type: ignore[arg-type]
            req_id = str(connector.get_request()["id"])
            connector.propose(
                "picture",
                "coffee",
                "Fresh photo",
                {"image_base64": base64.b64encode(other_jpeg).decode("ascii")},
                request_id=req_id,
            )
            controller.pollAgent()
            controller.go("agent")
            agent_view = controller.view["agent"]
            assert not _contains_base64_jpeg(agent_view)
            proposed_url = agent_view["item"]["proposed"]
            assert proposed_url.startswith(f"image://{PICTURE_PROVIDER}/proposal/")
            prop_id = proposed_url.removeprefix(f"image://{PICTURE_PROVIDER}/")
            prop_image = cached_provider.requestImage(prop_id, QSize(), QSize())
            assert not prop_image.isNull()
        finally:
            controller.close()
    finally:
        till.close()


def test_controller_view_calls_shown_once_and_skips_admin_off_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    QGuiApplication.instance() or QGuiApplication([])
    till = demo_till()
    try:
        controller = Controller(till)
        try:
            controller.start("Alex")
            shown_calls = 0
            admin_calls = 0
            real_shown = controller._shown
            real_admin = controller._admin_view

            def spy_shown(
                visible_groups: dict[str, list[Product]] | None = None,
                categories: list[str] | None = None,
            ) -> list[list[Product]]:
                nonlocal shown_calls
                shown_calls += 1
                return real_shown(visible_groups, categories)

            def spy_admin() -> dict[str, Any]:
                nonlocal admin_calls
                admin_calls += 1
                return real_admin()

            monkeypatch.setattr(controller, "_shown", spy_shown)
            monkeypatch.setattr(controller, "_admin_view", spy_admin)

            view = controller.view
            assert shown_calls == 1
            assert admin_calls == 0
            assert view["admin"] == {}

            # Navigating to admin builds _admin_view().
            admin(controller)
            shown_calls = 0
            admin_calls = 0
            view = controller.view
            assert shown_calls == 1
            assert admin_calls == 1
            assert view["admin"]["key"] != ""
        finally:
            controller.close()
    finally:
        till.close()


def test_scoped_signals_do_not_rebuild_navigation_or_admin_on_cart_edits(monkeypatch: pytest.MonkeyPatch) -> None:
    QGuiApplication.instance() or QGuiApplication([])
    till = demo_till()
    try:
        controller = Controller(till)
        try:
            controller.start("Alex")
            nav_emits: list[int] = []
            sell_emits: list[int] = []
            cart_emits: list[int] = []
            admin_emits: list[int] = []
            admin_builds = 0
            real_admin = controller._admin_view

            def spy_admin() -> dict[str, Any]:
                nonlocal admin_builds
                admin_builds += 1
                return real_admin()

            monkeypatch.setattr(controller, "_admin_view", spy_admin)
            controller.navigationChanged.connect(lambda: nav_emits.append(1))
            controller.sellChanged.connect(lambda: sell_emits.append(1))
            controller.cartChanged.connect(lambda: cart_emits.append(1))
            controller.adminChanged.connect(lambda: admin_emits.append(1))

            controller.tap("bread")
            controller.step(0, 1)
            controller.remove(0)
            controller.undo()

            assert len(cart_emits) == 4
            assert len(sell_emits) == 4
            assert nav_emits == []
            assert admin_emits == []
            assert admin_builds == 0

            # Pure cart pagination only emits cartChanged, not sellChanged or navigationChanged.
            sell_emits.clear()
            cart_emits.clear()
            controller.turnCart(-1)
            assert len(cart_emits) == 1
            assert sell_emits == []
            assert nav_emits == []
            assert admin_emits == []

            # Screen switch DOES emit navigationChanged.
            controller.go("pay")
            assert len(nav_emits) == 1
            assert controller.navigation["screen"] == "pay"
        finally:
            controller.close()
    finally:
        till.close()


class FakeShellHost:
    """Minimal ShellHost fake for testing composed QObject sub-controllers standalone."""

    def __init__(self, till: Any, *, screen: str = "sell", elevated: bool = True, clerk: str = "Alex") -> None:
        self._till = till
        self._screen = screen
        self._elevated = elevated
        self._clerk = clerk
        self.timestamp = 1_700_000_000.0
        self.messages: list[str] = []
        self.named: list[Naming] = []
        self.admin_prompts: list[tuple[str, str, Any, Any]] = []

    @property
    def till(self) -> Any:
        return self._till

    def now(self) -> float:
        return self.timestamp

    def monotonic(self) -> float:
        return self.timestamp

    def screen(self) -> str:
        return self._screen

    def elevated(self) -> bool:
        return self._elevated

    def refund_allowed(self) -> bool:
        return self._elevated

    def admin_actor(self) -> str:
        return self._clerk if self._elevated else ""

    def clerk(self) -> str:
        return self._clerk

    def emit(self, message: str = "") -> None:
        self.messages.append(message)

    def open_naming(
        self,
        purpose: str,
        text: str = "",
        *,
        title: str = "",
        hint: str = "",
        done: Any = None,
    ) -> None:
        self.named.append(Naming(purpose, text, title=title, hint=hint, done=done))

    def ask_admin(self, then: str, message: str = "", act: Any = None, record: Any = None) -> None:
        self.admin_prompts.append((then, message, act, record))

    def run_action(
        self,
        screen: str,
        act: Any,
        *,
        allow: bool = True,
        save_prefix: str = "Not saved: ",
        before: Any = None,
        after: Any = None,
    ) -> None:
        if not self._elevated or self._screen != screen or not allow:
            return
        if before is not None:
            before()
        try:
            problem = act() or ""
        except ValueError as error:
            problem = str(error)
        finally:
            if after is not None:
                after()
        self.emit(problem)

    def run_off_thread(self, work: Any, on_done: Any, *, executor: Any = None, cancel: Any = None) -> None:
        on_done(work(), None)


def test_wave1_subcontrollers_are_composed_qobjects_without_controller_host(tmp_path: Path) -> None:
    QGuiApplication.instance() or QGuiApplication([])

    # Verify none of the Wave 1 sub-controllers are base classes of Controller.
    assert Controller.__bases__ == (QObject,)
    for cls in (BackupController, StaffController, PayingController):
        assert issubclass(cls, QObject)
        assert not issubclass(Controller, cls)

    # 1. StaffController works standalone with ShellHost.
    till = demo_till()
    try:
        host = FakeShellHost(till, screen="staff")
        renamed_owners: list[tuple[str, str]] = []
        staff = StaffController(
            host,
            pending_owner=lambda: "",
            rename_owner=lambda old, new: renamed_owners.append((old, new)),
        )
        staff.add()
        assert len(host.named) == 1 and host.named[0].done is not None
        assert host.named[0].done("Jordan") == ""
        staff.pick("Jordan")
        assert staff.view["one"]["name"] == "Jordan"
        staff.toggleActive()
        assert staff.view["one"]["active"] is False
    finally:
        till.close()

    # 2. BackupController works standalone with ShellHost.
    trial_dir = tmp_path / "trial"
    trial = open_trial(trial_dir, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        host = FakeShellHost(trial, screen="backups")
        changes: list[int] = []
        pool = DaemonPool(max_workers=1, thread_name_prefix="test")
        backup = BackupController(
            host,
            clear_good_message=lambda: None,
            default_folder=lambda: tmp_path,
            notify_changed=lambda: changes.append(1),
            backup_executor=lambda: pool,
            bg_executor=lambda: pool,
            rotate_backup_executor=lambda: None,
        )
        backup.choose()
        assert backup.view["choosing"] is True
        backup.cancelChoose()
        assert backup.view["choosing"] is False
        pool.shutdown(wait=True, cancel_futures=True)
    finally:
        trial.close()

    # 3. PayingController works standalone with ShellHost + narrow PayingSession fake.
    till2 = demo_till()
    try:
        sale = Sale(cash_step=till2.cash_step, tax=till2.tax, methods=till2.methods)
        sale.add(till2.products["bread"], 1000)
        host = FakeShellHost(till2, screen="pay")

        class FakeSession:
            def __init__(self) -> None:
                self.sale = sale
                self.pay_mode = "others"
                self.entry = ""
                self.staged_card = ""
                self.reversing = False
                self.unsaved: int | None = None
                self.finished_change: list[int] = []

            def note_drawer_activity(self) -> None:
                pass

            def split_amount(self) -> int:
                return self.sale.due

            def typed_cents(self) -> int | None:
                return None

            def gc_guess(self, code: str) -> str:
                return ""

            def pay_step(self, change: Any) -> str:
                result = change()
                assert isinstance(result, Payment) or result is None
                return ""

            def finish_or_stay(self, change: int) -> None:
                self.finished_change.append(change)

        session = FakeSession()
        paying = PayingController(host, session)
        paying.stageCard("Debit")
        assert session.staged_card == "Debit"
        paying.startCard()
        assert session.pay_mode == "card"
        assert sale.pending is not None and sale.pending.method == "Debit"
    finally:
        till2.close()


def test_controller_does_not_expose_removed_wave1_delegates() -> None:
    removed_delegates = (
        # BackupController delegates (11)
        "backup_running",
        "_backup_timer",
        "tickBackups",
        "backupChoose",
        "backupRefreshChooser",
        "backupBrowse",
        "backupUp",
        "backupFolderTurn",
        "backupCancelChoose",
        "backupUseHere",
        "backupNow",
        # StaffController delegates (5)
        "staffTurn",
        "staffPick",
        "staffAdd",
        "staffRename",
        "staffToggleActive",
        # PayingController delegates (20)
        "stageCard",
        "cancelCard",
        "startCard",
        "takeException",
        "payOther",
        "voucherStep",
        "acceptOther",
        "payGiftCard",
        "giftCardPayEnterCode",
        "giftCardPayLookup",
        "redeemGiftCard",
        "payInvoice",
        "invoiceTerm",
        "invoiceCustomer",
        "invoiceCustomersTurn",
        "invoiceFilterCustomers",
        "invoiceClearFilter",
        "invoiceTypeCustomer",
        "invoiceTypeNote",
        "acceptInvoice",
    )
    assert len(removed_delegates) == 36
    for prop in ("backups", "staff", "paying"):
        assert hasattr(Controller, prop), f"Controller must keep constant Qt property {prop!r}"
    leaked = [name for name in removed_delegates if hasattr(Controller, name)]
    assert leaked == [], f"Controller still exposes removed Wave-1 delegates: {leaked}"


def test_scoped_properties_match_controller_view_for_all_shared_keys() -> None:
    QGuiApplication.instance() or QGuiApplication([])
    till = demo_till()
    try:
        controller = Controller(till)
        try:

            def assert_parity() -> None:
                full = controller.view
                for name, scoped in (
                    ("navigation", controller.navigation),
                    ("status", controller.status),
                    ("cart", controller.cart),
                    ("sell", controller.sell),
                ):
                    for key, value in scoped.items():
                        assert key in full, f"{name}.{key} missing from Controller.view"
                        if name == "cart" and key == "taxSettings":
                            # Cart only carries the minimal tax flag; view carries full tax settings.
                            assert value == {"enabled": full["taxSettings"]["enabled"]}
                        else:
                            assert value == full[key], f"{name}.{key} diverged from Controller.view"
                assert controller.admin == full["admin"]
                if full["screen"] == "admin":
                    assert controller.admin["entry"] == full["entry"]
                    assert controller.admin["adminNotice"] == full["adminNotice"]
                if full["screen"] == "pay":
                    assert controller.pay == {**full["pay"], "clerk": full["clerk"]}
                else:
                    assert controller.pay == {}

            # Start screen
            assert_parity()

            # Active sale with cart items, discount, and note
            controller.start("Alex")
            controller.tap("bread")
            controller.tap("coffee")
            controller.step(0, 1)
            assert_parity()

            # Pay screen
            controller.go("pay")
            assert_parity()

            # Admin Products screen (including numeric entry state)
            admin(controller)
            assert_parity()
            controller.editPrice()
            controller.key("5")
            assert_parity()
        finally:
            controller.close()
    finally:
        till.close()


def test_controller_shell_architecture_guardrails() -> None:
    """Enforce composed QObject sub-controller boundaries and ratcheted Controller size."""
    import napos.ui.state as state_module

    QGuiApplication.instance() or QGuiApplication([])

    # 1. Controller inherits solely from QObject — zero mixin base classes.
    assert Controller.__bases__ == (QObject,)

    # 2. Legacy ControllerHost mixin protocol is permanently removed; ShellHost is the contract.
    assert not hasattr(state_module, "ControllerHost")
    assert hasattr(state_module, "ShellHost")

    # 3. Ratcheted line-count ceiling on src/napos/ui/controller.py (originally 8,391 lines;
    #    upstream later added bulk product edit, selling-workflow, Caps Lock, gift receipt, _dispatch_print,
    #    themes/merchant branding, admin-home product barcode prompt, refund barcode feedback,
    #    per-employee allowances, and automatic promotions sub-controller wiring; allowance and
    #    promotion controls themselves live in ui/staff.py and ui/promotions.py).
    controller_path = Path(__file__).resolve().parent.parent / "src" / "napos" / "ui" / "controller.py"
    line_count = len(controller_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= 8450, f"controller.py grew to {line_count} lines (ceiling: 8450)"

    # 4. Every composed sub-controller exposed on Controller is a QObject and absent from Controller.__mro__.
    expected_subcontrollers = (
        "backups",
        "config",
        "staff",
        "paying",
        "corrections",
        "methods",
        "invoices",
        "reports",
        "customers",
        "payouts",
        "picker",
        "giftCards",
        "agent",
        "importing",
        "taxSettings",
        "shop",
        "devices",
        "refunds",
        "closing",
        "setup",
        "promotions",
    )
    till = demo_till()
    try:
        controller = Controller(till)
        try:
            mro = set(Controller.__mro__)
            for prop_name in expected_subcontrollers:
                sub = getattr(controller, prop_name)
                assert isinstance(sub, QObject), f"Controller.{prop_name} must be a QObject"
                assert type(sub) not in mro, f"{type(sub).__name__} must not be in Controller.__mro__"
        finally:
            controller.close()
    finally:
        till.close()


def test_pay_and_admin_hot_taps_avoid_monolithic_view_and_unrelated_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    till = demo_till()

    class _FakeHardware(Hardware):
        def printers(self) -> list[str]:
            return []

        def ports(self) -> list[str]:
            return []

        def open(self, settings: DeviceSettings) -> Devices:
            return Devices(None, None, None)

    try:
        controller = Controller(till, hardware=_FakeHardware())
        till_view = make_view(controller)
        cust_view = QQuickView()
        cust_view.setInitialProperties({"app": controller})
        cust_view.setSource(QUrl.fromLocalFile(str(CUSTOMER_QML)))
        assert cust_view.status() == QQuickView.Status.Ready
        try:
            view_calls = 0
            sell_view_calls = 0
            customer_evals = 0
            pay_emits = 0
            customer_emits = 0
            weighing_emits = 0

            real_unfinished = controller._unfinished_view
            real_sell_view = controller._sell_view

            def spy_unfinished() -> dict[str, Any]:
                nonlocal view_calls
                view_calls += 1
                return real_unfinished()

            def spy_sell_view() -> dict[str, Any]:
                nonlocal sell_view_calls
                sell_view_calls += 1
                return real_sell_view()

            def reset_counts() -> None:
                nonlocal view_calls, sell_view_calls, customer_evals, pay_emits, customer_emits, weighing_emits
                view_calls = 0
                sell_view_calls = 0
                customer_evals = 0
                pay_emits = 0
                customer_emits = 0
                weighing_emits = 0

            def inc_customer_eval() -> None:
                nonlocal customer_evals
                customer_evals += 1

            def inc_pay() -> None:
                nonlocal pay_emits
                pay_emits += 1

            def inc_customer() -> None:
                nonlocal customer_emits
                customer_emits += 1

            def inc_weighing() -> None:
                nonlocal weighing_emits
                weighing_emits += 1

            monkeypatch.setattr(controller, "_unfinished_view", spy_unfinished)
            monkeypatch.setattr(controller, "_sell_view", spy_sell_view)
            cust_root = cust_view.rootObject()
            assert cust_root is not None
            cust_root.cChanged.connect(inc_customer_eval)
            controller.payChanged.connect(inc_pay)
            controller.customerChanged.connect(inc_customer)
            controller.cartChanged.connect(lambda: controller.customer)
            controller.weighingChanged.connect(inc_weighing)

            # 1. Start sale -> customerChanged fires once.
            controller.start("Alex")
            app.processEvents()
            reset_counts()
            controller.tap("bread")
            app.processEvents()
            assert customer_emits == 1
            assert customer_evals >= 1
            assert weighing_emits == 0

            # 2. PayScreen keypad digit -> 0 Controller.view, 0 _sell_view, 0 customerChanged, 0 weighingChanged.
            controller.go("pay")
            app.processEvents()
            reset_counts()
            controller.key("5")
            app.processEvents()
            assert view_calls == 0
            assert sell_view_calls == 0
            assert customer_emits == 0
            assert customer_evals == 0
            assert weighing_emits == 0
            assert pay_emits == 1

            # 3. Partial payment and finishing to "saved" DO emit customerChanged.
            reset_counts()
            controller.quickCash(100)
            controller.acceptCash()
            app.processEvents()
            assert customer_emits == 1
            reset_counts()
            controller.quickCash(0)
            controller.acceptCash()
            app.processEvents()
            assert controller.navigation["screen"] == "saved"
            assert customer_emits == 1
            assert controller.customer["mode"] == "done"

            # 4. AdminScreen.pick -> 0 Controller.view, 0 _sell_view, 0 customerChanged/evals, 0 weighingChanged.
            controller.newSale()
            admin(controller)
            app.processEvents()
            reset_counts()
            controller.pick("coffee")
            app.processEvents()
            assert view_calls == 0
            assert sell_view_calls == 0
            assert customer_evals == 0
            assert customer_emits == 0
            assert weighing_emits == 0
            assert pay_emits == 0

            # 5. Weighing lifecycle and Devices screen DO emit weighingChanged.
            controller.go("sell")
            app.processEvents()
            reset_counts()
            controller.tap("cheese")
            app.processEvents()
            assert weighing_emits == 1
            reset_counts()
            controller.key("1")
            app.processEvents()
            assert weighing_emits == 1
            reset_counts()
            controller.cancelEntry()
            app.processEvents()
            assert weighing_emits == 1
            reset_counts()
            controller.tap("bread")
            app.processEvents()
            assert weighing_emits == 0

            reset_counts()
            admin(controller, "devices")
            app.processEvents()
            assert controller.navigation["screen"] == "devices"
            assert weighing_emits >= 1
            reset_counts()
            controller.go("admin_home")
            app.processEvents()
            assert weighing_emits == 1

            # 6. Shop name change emits customerChanged.
            reset_counts()
            till.set_shop_profile(replace(till.shop_profile, name="Corner Bakery"))
            controller._emit()
            app.processEvents()
            assert customer_emits == 1
            assert controller.customer["shop"] == "Corner Bakery"
        finally:
            cust_view.setSource(QUrl())
            cust_view.close()
            till_view.close()
            controller.close()
    finally:
        till.close()


def test_sell_view_scan_count_caching_and_uncounted_tap_signals(monkeypatch) -> None:
    QGuiApplication.instance() or QGuiApplication([])

    class CountingProducts(dict[str, Product]):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.values_calls = 0

        def values(self) -> Any:
            self.values_calls += 1
            return super().values()

    till = demo_till()
    try:
        products: list[Product] = []
        for idx in range(40):
            category = f"Category {idx % 10}"
            products.append(
                Product(
                    key=f"uncounted-{idx:02d}",
                    name=f"Uncounted {idx:02d}",
                    price=300 + idx,
                    category=category,
                    stock=None,
                    favourite=(idx < 20),
                    favourite_order=idx if idx < 20 else 0,
                )
            )
        products.append(
            Product(
                key="counted-item",
                name="Counted Loaf",
                price=450,
                category="Category 0",
                stock=5000,
                favourite=True,
                favourite_order=21,
            )
        )
        counting = CountingProducts({p.key: p for p in products})
        till.products = counting

        controller = Controller(till)
        try:
            controller.start("Alex")
            sell_emits: list[int] = []
            cart_emits: list[int] = []
            controller.sellChanged.connect(lambda: sell_emits.append(1))
            controller.cartChanged.connect(lambda: cart_emits.append(1))

            # 1) Single _sell_view() call with 10 categories performs at most 2 products.values() scans.
            counting.values_calls = 0
            built = controller._sell_view()
            assert counting.values_calls == 2
            assert built["moreCategories"] != ""

            # 2) Duplicate Controller.sell reads reuse the cache with zero extra scans.
            counting.values_calls = 0
            first_sell = controller.sell
            assert counting.values_calls == 0
            second_sell = controller.sell
            assert counting.values_calls == 0
            assert second_sell is first_sell

            # External changed signal invalidates the sell cache before _sync_scoped_signals().
            sell_emits.clear()
            counting.values_calls = 0
            controller.changed.emit()
            assert len(sell_emits) == 1
            refreshed_sell = controller.sell
            assert counting.values_calls == 2
            assert refreshed_sell is not first_sell

            # 3) Uncounted product tap on clean grid emits cartChanged without sellChanged (0 scans).
            sell_emits.clear()
            cart_emits.clear()
            counting.values_calls = 0
            controller.tap("uncounted-00")
            assert len(cart_emits) == 1
            assert sell_emits == []
            assert counting.values_calls == 0

            # 4) Counted product tap still emits sellChanged so remaining stock updates.
            sell_emits.clear()
            cart_emits.clear()
            controller.tap("counted-item")
            assert len(cart_emits) == 1
            assert len(sell_emits) == 1

            # 5) Search-clearing uncounted tap still emits sellChanged.
            controller._search_for("Uncounted 01")
            controller._emit()
            sell_emits.clear()
            cart_emits.clear()
            controller.tap("uncounted-01")
            assert len(cart_emits) == 1
            assert len(sell_emits) == 1
            assert controller.sell["search"] == ""

            # 6) Non-zero page uncounted tap still emits sellChanged when resetting to page 0.
            controller.turnPage(1)
            assert controller.sell["page"] == 1
            sell_emits.clear()
            cart_emits.clear()
            controller.tap("uncounted-02")
            assert len(cart_emits) == 1
            assert len(sell_emits) == 1
            assert controller.sell["page"] == 0

            # 7) Custom-panel-closing uncounted tap still emits sellChanged.
            till.set_custom_passcode(False)
            controller.openCustomAmount()
            assert controller.sell["activePanel"] == "custom"
            sell_emits.clear()
            cart_emits.clear()
            controller.tap("uncounted-03")
            assert len(cart_emits) == 1
            assert len(sell_emits) == 1
            assert controller.sell["activePanel"] == "grid"

            # 8) Clearing an existing status message on an uncounted tap still emits sellChanged.
            controller.tap("missing-product-key")
            assert controller.sell["message"] != ""
            sell_emits.clear()
            cart_emits.clear()
            controller.tap("uncounted-04")
            assert len(cart_emits) == 1
            assert len(sell_emits) == 1
            assert controller.sell["message"] == ""

            sell_emits.clear()
            monkeypatch.setattr(controller, "_scanner_problem", lambda: "Scanner disconnected")
            controller.tap("uncounted-05")
            assert len(sell_emits) == 1
            assert controller.sell["scannerProblem"] == "Scanner disconnected"
            monkeypatch.setattr(controller, "_scanner_problem", lambda: "")
            assert controller.sell["scannerProblem"] == ""
            before = controller.sell
            controller._line_shown = "old reading"
            controller.refreshScale()
            assert controller.sell is not before
        finally:
            controller.close()
    finally:
        till.close()


def test_extracted_subcontrollers_work_standalone_with_fake_shell_host(tmp_path: Path) -> None:
    """Extracted Wave 2-4 sub-controllers run cleanly against FakeShellHost without Controller."""
    from napos.ui.customers import CustomerController
    from napos.ui.devices_ctrl import DevicesController
    from napos.ui.setup_ctrl import SetupController
    from napos.ui.shop_ctrl import ShopController
    from napos.ui.tax_ctrl import TaxController

    QGuiApplication.instance() or QGuiApplication([])

    till = demo_till()
    try:
        sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)

        # 1. TaxController standalone
        tax_host = FakeShellHost(till, screen="tax")
        entry = [""]

        def _save(write: Any) -> bool:
            write()
            return True

        tax_ctrl = TaxController(
            tax_host,
            sale=lambda: sale,
            get_entry=lambda: entry[0],
            set_entry=lambda v: entry.__setitem__(0, v),
            typed_cents=lambda: None,
            clear_new_code=lambda: None,
            save=_save,
        )
        was_enabled = till.tax.enabled
        tax_ctrl.toggleTax()
        assert till.tax.enabled is (not was_enabled)
        assert tax_ctrl.view["enabled"] is (not was_enabled)

        # 2. ShopController standalone
        shop_host = FakeShellHost(till, screen="shop")
        applied: list[int] = []
        shop_ctrl = ShopController(
            shop_host,
            seller=lambda: "Alex",
            printer=lambda: None,
            get_test_print=lambda: None,
            set_test_print=lambda _v: None,
            printer_gate=lambda: None,  # type: ignore[arg-type,return-value]
            send_receipt=lambda *_a, **_kw: None,
            apply_cash_step=lambda: applied.append(1),
        )
        shop_ctrl.setCashStep(10)
        assert till.shop_profile.cash_step == 10
        assert applied == [1]
        assert shop_ctrl.view["cashStep"] == 10

        # 3. CustomerController standalone
        cust_host = FakeShellHost(till, screen="customers")
        cust_ctrl = CustomerController(
            cust_host,
            sale=lambda: sale,
            get_sell_panel=lambda: SellPanel.GRID,
            set_sell_panel=lambda _p: None,
            open_sale_from_customers=lambda _n: None,
        )
        cust_ctrl.customerNew()
        assert len(cust_host.named) == 1 and cust_host.named[0].done is not None
        assert cust_host.named[0].done("Morgan Lee") == ""
        assert cust_ctrl.view["one"]["name"] == "Morgan Lee"

        # 4. DevicesController standalone
        dev_host = FakeShellHost(till, screen="devices")
        reopened_printers: list[int] = []
        reopened_scales: list[int] = []
        dev_ctrl = DevicesController(
            dev_host,
            hardware=lambda: None,
            printer=lambda: None,
            reopen_printer=lambda _s: reopened_printers.append(1),
            reopen_scale=lambda _s: reopened_scales.append(1),
            save=_save,
            get_message=lambda: "",
            get_test_print=lambda: None,
            set_test_print=lambda _v: None,
            printer_gate=lambda: None,  # type: ignore[arg-type,return-value]
            send_receipt=lambda *_a, **_kw: None,
        )
        was_drawer = till.devices.drawer
        dev_ctrl.toggleDrawerPluggedIn()
        assert till.devices.drawer is (not was_drawer)
        assert reopened_printers == [1]
        assert reopened_scales == []
        was_unit = till.weigh.unit
        dev_ctrl.toggleWeightUnit()
        assert dev_ctrl.view["unit"] != was_unit
    finally:
        till.close()

    # 5. SetupController standalone on a fresh trial needing setup
    trial = open_trial(tmp_path / "setup_trial", demo.PRODUCTS, demo.TAX, demo.people())
    try:
        setup_host = FakeShellHost(trial, screen="setup", elevated=False, clerk="")
        pool = DaemonPool(max_workers=1, thread_name_prefix="setup-test")
        try:
            screens: list[str] = []
            setup_ctrl = SetupController(
                setup_host,
                passcode_executor=lambda: pool,
                clear_locked_monotonic=lambda: None,
                apply_cash_step=lambda: None,
                set_screen=screens.append,
            )
            setup_ctrl.setupToggleConfirm()
            setup_ctrl.setupCashStep(5)
            setup_ctrl.setupKey("1")
            setup_ctrl.setupKey("2")
            assert setup_ctrl.view["confirmed"] is True
            assert setup_ctrl.view["cashStep"] == 5
            assert setup_ctrl.view["canSubmit"] is True
            setup_ctrl.setupBack()
            assert setup_ctrl.entry == "1"
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    finally:
        trial.close()
