"""Verify cached QQuickImageProvider picture serving, off-screen gating, and sell-tap performance."""

from __future__ import annotations

import base64
import gc
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QObject, QSize
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest

from napos.agent.server import Connector
from napos.domain.sale import Product
from napos.services.agent import AgentDesk
from napos.ui.agent_review import AgentReview
from napos.ui.controller import Controller
from napos.ui.pictures import (
    PICTURE_URL_PREFIX,
    PictureCache,
    PictureProvider,
    decode_picture,
    picture_source,
)
from napos.ui.window import make_view

QML_DIR = Path(__file__).resolve().parents[1] / "src" / "napos" / "ui" / "qml"
PICTURE_QML_FILES = ("SellScreen.qml", "PicturePicker.qml", "AdminScreen.qml", "AgentScreen.qml")


def _make_jpeg(seed: int, width: int = 320, height: int = 240, *, noisy: bool = False) -> bytes:
    """Create a valid JPEG in memory. When noisy=True, produce a ~25-40 KiB realistic photo."""
    image = QImage(width, height, QImage.Format.Format_RGB32)
    if noisy:
        # Deterministic high-frequency pattern so JPEG size resembles real product photos (~30-35 KiB).
        val = (seed * 2654435761 + 17) & 0xFFFFFFFF
        for y in range(height):
            for x in range(0, width, 4):
                val = (val * 1664525 + 1013904223) & 0xFFFFFFFF
                color = QColor((val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF)
                image.setPixelColor(x, y, color)
                if x + 1 < width:
                    image.setPixelColor(x + 1, y, color)
                if x + 2 < width:
                    image.setPixelColor(x + 2, y, color)
                if x + 3 < width:
                    image.setPixelColor(x + 3, y, color)
    else:
        image.fill(QColor((seed * 53) % 256, (seed * 97) % 256, (seed * 151) % 256))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "JPG", 78)
    return bytes(buf.data().data())


def _find_images(root: QObject) -> list[QQuickItem]:
    found: list[QQuickItem] = []

    def walk(node: QObject) -> None:
        if isinstance(node, QQuickItem):
            if node.metaObject().className().startswith("QQuickImage"):
                found.append(node)
            for child in node.childItems():
                walk(child)

    walk(root)
    return found


def _wait_images_ready(
    view: QQuickView, expected_prefix: str = PICTURE_URL_PREFIX, timeout_ms: int = 3000
) -> list[QQuickItem]:
    deadline = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < deadline:
        QGuiApplication.processEvents()
        root = view.rootObject()
        if root is not None:
            imgs = [
                img
                for img in _find_images(root)
                if img.isVisible() and str(img.property("source").toString()).startswith(expected_prefix)
            ]
            if imgs and all(img.property("implicitWidth") > 0 and img.property("implicitHeight") > 0 for img in imgs):
                return imgs
        QTest.qWait(10)
    raise AssertionError("Timed out waiting for async QML Image elements to reach Ready status")


def _unlock_admin(controller: Controller, timeout_ms: int = 5000) -> None:
    _app = QGuiApplication.instance() or QGuiApplication([])
    controller.go("admin")
    for digit in "1234":
        controller.lockKey(digit)
    controller.lockOk()
    deadline = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < deadline:
        QGuiApplication.processEvents()
        if controller.view["screen"] == "admin":
            return
        QTest.qWait(10)
    raise AssertionError("Timed out waiting for admin unlock")


def test_picture_source_returns_short_content_hashed_url_and_empty_for_empty_bytes() -> None:
    assert picture_source(b"") == ""
    jpeg_a = _make_jpeg(1, 64, 64)
    jpeg_b = _make_jpeg(2, 64, 64)
    url_a1 = picture_source(jpeg_a)
    url_a2 = picture_source(jpeg_a)
    url_b = picture_source(jpeg_b)
    assert url_a1.startswith(PICTURE_URL_PREFIX)
    assert len(url_a1) < 100
    assert url_a1 == url_a2
    assert url_a1 != url_b


def test_picture_cache_decodes_once_and_evicts_under_memory_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    jpeg_1 = _make_jpeg(10, 64, 64)
    jpeg_2 = _make_jpeg(20, 64, 64)
    jpeg_3 = _make_jpeg(30, 64, 64)
    one_entry_bytes = QImage.fromData(jpeg_1).sizeInBytes() + max(len(jpeg_1), len(jpeg_2), len(jpeg_3))
    # Allow at most two decoded images in the cache.
    cache = PictureCache(max_bytes=one_entry_bytes * 2 + 1024)

    decode_calls = 0
    real_from_data = QImage.fromData

    def counting_from_data(*args: Any, **kwargs: Any) -> QImage:
        nonlocal decode_calls
        decode_calls += 1
        return real_from_data(*args, **kwargs)

    monkeypatch.setattr(QImage, "fromData", staticmethod(counting_from_data))

    url_1 = cache.register(jpeg_1)
    url_2 = cache.register(jpeg_2)
    digest_1 = url_1.removeprefix(PICTURE_URL_PREFIX)
    digest_2 = url_2.removeprefix(PICTURE_URL_PREFIX)

    provider = PictureProvider(cache)
    size = QSize()
    img_1a = provider.requestImage(digest_1, size, QSize())
    assert not img_1a.isNull()
    assert (size.width(), size.height()) == (64, 64)
    assert decode_calls == 1

    # Second request for the same digest hits the decoded cache without re-decoding.
    img_1b = provider.requestImage(digest_1, size, QSize(32, 32))
    assert not img_1b.isNull()
    assert (img_1b.width(), img_1b.height()) == (32, 32)
    assert decode_calls == 1

    # Decode second image; both fit within the cap.
    img_2 = provider.requestImage(digest_2, size, QSize())
    assert not img_2.isNull()
    assert decode_calls == 2
    assert cache.total_bytes <= one_entry_bytes * 2 + 1024

    # Register and decode a third image; oldest (digest_1) is evicted to stay under the cap.
    url_3 = cache.register(jpeg_3)
    digest_3 = url_3.removeprefix(PICTURE_URL_PREFIX)
    img_3 = provider.requestImage(digest_3, size, QSize())
    assert not img_3.isNull()
    assert cache.total_bytes <= one_entry_bytes * 2 + 1024
    assert len(cache) == 2
    assert cache.image(digest_1).isNull()


def test_picture_cache_is_thread_safe_under_concurrent_register_and_decode() -> None:
    jpegs = [_make_jpeg(i, 48, 48) for i in range(12)]
    cache = PictureCache()

    def worker(idx: int) -> bool:
        data = jpegs[idx % len(jpegs)]
        url = cache.register(data)
        digest = url.removeprefix(PICTURE_URL_PREFIX)
        img = cache.image(digest)
        return not img.isNull() and img.width() == 48 and img.height() == 48

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(60)))
    assert all(results)


def test_controller_view_emits_short_urls_and_gates_admin_pictures_off_screen() -> None:
    jpegs = [_make_jpeg(i, 320, 240) for i in range(16)]
    products = [
        Product(
            key=f"item-{i:02d}",
            name=f"Item {i:02d}",
            price=250 + i * 10,
            category="Food",
            favourite=True,
            picture=jpegs[i],
        )
        for i in range(16)
    ]
    controller = Controller()
    controller.till.products = {p.key: p for p in products}
    controller.start("Alex")
    # Pre-populate picker choices as if the manager visited the picker earlier.
    controller._picture_choices = [(f"pick-{i}.jpg", jpegs[i]) for i in range(12)]

    # On the sell screen, tiles have short image:// URLs (< 4 KiB total) and admin pictures are gated.
    sell_view = controller.view
    assert sell_view["screen"] == "sell"
    tiles = sell_view["tiles"]
    assert len(tiles) == 16
    assert all(tile["picture"].startswith(PICTURE_URL_PREFIX) for tile in tiles)
    total_url_bytes = sum(len(tile["picture"].encode("utf-8")) for tile in tiles)
    assert total_url_bytes < 4096
    assert "data:image/jpeg;base64," not in json.dumps(sell_view)

    # Admin picture and picker sources must be empty off-screen while non-picture admin fields remain intact.
    assert sell_view["admin"]["picture"] == ""
    assert sell_view["admin"]["key"] == "item-00"
    assert sell_view["admin"]["name"] == "Item 00"
    assert all(choice["source"] == "" for choice in sell_view["admin"]["pictures"]["choices"])

    # On the admin screen, admin preview and picker sources emit image:// URLs.
    _unlock_admin(controller)
    admin_view = controller.view
    assert admin_view["screen"] == "admin"
    assert admin_view["admin"]["picture"].startswith(PICTURE_URL_PREFIX)
    assert all(choice["source"].startswith(PICTURE_URL_PREFIX) for choice in admin_view["admin"]["pictures"]["choices"])
    assert "data:image/jpeg;base64," not in json.dumps(admin_view)


def test_agent_review_emits_content_hashed_image_urls(tmp_path: Path) -> None:
    current_jpeg = decode_picture(_make_jpeg(1, 120, 120))
    proposed_jpeg = _make_jpeg(2, 120, 120)
    till = Controller().till
    exchange = tmp_path / "agent"
    desk = AgentDesk(till, exchange)
    desk.enable()
    desk.ask()
    connector = Connector(exchange)
    connector.propose(
        "picture",
        "pie",
        "Updated pie photo",
        {"image_base64": base64.b64encode(proposed_jpeg).decode("ascii")},
        request_id=str(connector.get_request()["id"]),
    )
    desk.refresh()
    review = AgentReview(desk=desk)
    view = review.view()
    item = view["item"]
    assert item["current"] == ""
    assert item["proposed"].startswith(PICTURE_URL_PREFIX)
    assert "data:image/jpeg;base64," not in json.dumps(view)

    # When the product also has a current picture, current emits a distinct content-hashed image:// URL.
    till.products["pie"] = replace(till.products["pie"], picture=current_jpeg)
    view_with_current = review.view()
    item_with_current = view_with_current["item"]
    assert item_with_current["current"].startswith(PICTURE_URL_PREFIX)
    assert item_with_current["current"] != item["proposed"]
    assert "data:image/jpeg;base64," not in json.dumps(view_with_current)


def test_all_four_qml_screens_use_async_cached_images() -> None:
    image_block = re.compile(r"Image\s*\{([^}]*)\}", re.DOTALL)
    for filename in PICTURE_QML_FILES:
        content = (QML_DIR / filename).read_text(encoding="utf-8")
        blocks = image_block.findall(content)
        assert blocks, f"Expected an Image element in {filename}"
        for block in blocks:
            assert "asynchronous: true" in block, f"{filename} Image must set asynchronous: true"
            assert "cache: true" in block, f"{filename} Image must set cache: true"
            assert "Image.PreserveAspectFit" in block, f"{filename} Image must preserve aspect ratio"


def test_changing_product_picture_updates_admin_and_sell_qml_images() -> None:
    _app = QGuiApplication.instance() or QGuiApplication([])
    jpeg_a = decode_picture(_make_jpeg(101, 160, 120))
    jpeg_b = decode_picture(_make_jpeg(202, 160, 120))
    product = Product(key="cup", name="Paper cup", price=200, category="Drinks", favourite=True, picture=jpeg_a)
    controller = Controller()
    controller.till.products = {"cup": product}
    view = make_view(controller)
    try:
        view.show()
        controller.start("Alex")
        QTest.qWait(50)

        # Sell screen loads picture A asynchronously.
        sell_imgs = _wait_images_ready(view)
        url_a = str(sell_imgs[0].property("source").toString())
        assert url_a == picture_source(jpeg_a)

        # Admin screen shows picture A, then updates immediately when replaced with picture B.
        _unlock_admin(controller)
        admin_imgs = _wait_images_ready(view)
        assert str(admin_imgs[0].property("source").toString()) == url_a

        controller.till.products["cup"] = replace(controller.till.products["cup"], picture=jpeg_b)
        controller.changed.emit()
        url_b = picture_source(jpeg_b)
        assert url_b != url_a
        admin_imgs_after = _wait_images_ready(view, expected_prefix=url_b)
        assert str(admin_imgs_after[0].property("source").toString()) == url_b

        # Returning to sell screen shows picture B.
        controller.go("sell")
        sell_imgs_after = _wait_images_ready(view, expected_prefix=url_b)
        assert str(sell_imgs_after[0].property("source").toString()) == url_b
    finally:
        view.close()
        del view
        gc.collect()


def test_sell_tap_reuses_cached_pictures_without_redecoding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression check: 16 pictured tiles stay under 4 KiB, emit no base64, and never re-decode on tap."""
    _app = QGuiApplication.instance() or QGuiApplication([])
    jpegs = [_make_jpeg(i, 320, 240, noisy=True) for i in range(16)]
    products = [
        Product(
            key=f"item-{i:02d}",
            name=f"Item {i:02d}",
            price=200 + i * 10,
            category="Food",
            favourite=True,
            picture=jpegs[i],
        )
        for i in range(16)
    ]
    controller = Controller()
    controller.till.products = {p.key: p for p in products}
    view = make_view(controller)
    try:
        view.show()
        controller.start("Alex")
        QGuiApplication.processEvents()
        _wait_images_ready(view)

        # After initial load, tapping 15 times must not trigger any JPEG re-decoding or provider misses.
        decode_calls = 0
        request_calls = 0
        real_from_data = QImage.fromData
        real_request = PictureProvider.requestImage

        def counting_from_data(*args: Any, **kwargs: Any) -> QImage:
            nonlocal decode_calls
            decode_calls += 1
            return real_from_data(*args, **kwargs)

        def counting_request(self: PictureProvider, id: str, size: QSize, requestedSize: QSize) -> QImage:
            nonlocal request_calls
            request_calls += 1
            return real_request(self, id, size, requestedSize)

        monkeypatch.setattr(QImage, "fromData", staticmethod(counting_from_data))
        monkeypatch.setattr(PictureProvider, "requestImage", counting_request)

        for i in range(15):
            controller.tap(f"item-{i % 16:02d}")
            QGuiApplication.processEvents()

        view_payload = controller.view
        url_bytes = sum(len(tile["picture"].encode("utf-8")) for tile in view_payload["tiles"])
        assert 0 < url_bytes < 4096
        assert "data:image/jpeg;base64," not in json.dumps(view_payload)
        assert decode_calls == 0
        assert request_calls == 0
    finally:
        view.close()
        del view
        gc.collect()
