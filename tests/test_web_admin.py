"""The web editor only commits a reviewed batch against the same catalogue."""

from dataclasses import replace

import pytest

from napos import demo
from napos.ui.controller import demo_till
from napos.web.catalogue import Catalogue


@pytest.fixture
def editor():
    till = demo_till()
    try:
        yield Catalogue(till, demo.ADMIN)
    finally:
        till.close()


def batch(editor):
    view = editor.snapshot()
    product = next(row for row in view["products"] if row["key"] == "bread")
    return {
        "shop": "Example Shop",
        "footer": "Thank you",
        "previous": [view["shop"], view["footer"]],
        "products": [dict(product, cents=787)],
    }


def test_review_and_single_use_confirmation(editor) -> None:
    original = editor.till.products["bread"]
    review = editor.review(batch(editor))
    assert editor.till.products["bread"] == original
    assert len(review["summary"]) == 3
    editor.approve(review["token"])
    assert editor.till.products["bread"].price == 787
    assert editor.till.store.shop_profile().name == "Example Shop"
    with pytest.raises(ValueError):
        editor.approve(review["token"])


def test_stale_catalogue_and_disabled_admin(editor) -> None:
    review = editor.review(batch(editor))
    editor.till.put_product(replace(editor.till.products["bread"], price=112))
    with pytest.raises(ValueError):
        editor.approve(review["token"])
    assert editor.till.products["bread"].price == 112
    editor.administrator = "Alex"
    with pytest.raises(ValueError):
        editor.snapshot()


def test_failed_settings_save_rolls_back_product_and_audit(editor, monkeypatch) -> None:
    store = editor.till.store
    original = store.products()
    review = editor.review(batch(editor))
    before = store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()

    def fail(profile):
        raise OSError

    monkeypatch.setattr(store, "put_shop_profile", fail)
    with pytest.raises(OSError):
        editor.approve(review["token"])
    assert store.products() == original
    assert store.db.execute("SELECT count(*) FROM catalog_audit").fetchone() == before
    assert editor.till.products["bread"].price != 787


def test_products_sharing_a_name_are_identified_by_size_and_key(editor) -> None:
    products = editor.till.products
    products["bread"] = replace(products["bread"], name="Loaf", size_label="Large")
    products["coffee"] = replace(products["coffee"], name="Loaf", size_label="Small")
    request = batch(editor)
    assert request["products"][0]["variant"] == "Large"
    changes = editor.review(request)["summary"]
    assert any("bread" in change and "Size Large" in change for change in changes)


def test_exact_variant_rename_and_duplicate_keys(editor) -> None:
    old = replace(editor.till.products["bread"], name="Loaf", size_label="Large")
    editor.till.products["bread"] = old
    request = batch(editor)
    row = request["products"][0]
    row.update(name="Loaf (Large)", cents=old.price)
    assert any("'Loaf' " in line and "'Loaf (Large)' " in line for line in editor.review(request)["summary"])
    request["products"].insert(0, dict(row, name="Loaf"))
    with pytest.raises(ValueError, match="repeated"):
        editor.review(request)


def test_keep_established_shop_name(editor) -> None:
    editor.till.shop_profile = replace(editor.till.shop_profile, name="Test")
    with pytest.raises(ValueError):
        editor.review(dict(batch(editor), shop="  "))


def test_rename_zero_priced_product(editor) -> None:
    editor.till.products["bread"] = replace(editor.till.products["bread"], price=0)
    request = batch(editor)
    request["products"][0].update(cents=0, name="Free sample")
    assert editor.review(request)["token"]


@pytest.mark.parametrize("field", ["name", "shop", "footer"])
def test_web_names_follow_till_editor_limits(editor, field):
    proposal = batch(editor)
    row = proposal["products"][0] if field == "name" else proposal
    row[field] = "x" * 41
    with pytest.raises(ValueError):
        editor.review(proposal)
    row[field] = "x" * 40
    assert editor.review(proposal)["token"]


def test_price_only_edit_preserves_long_imported_name(editor):
    product = replace(editor.till.products["bread"], name="X" * 45)
    editor.till.put_product(product)
    review = editor.review(batch(editor))
    editor.approve(review["token"])
    assert editor.till.products["bread"].name == product.name


def test_weighed_price_review_uses_till_unit(editor) -> None:
    product = next(p for p in editor.till.products.values() if p.weighed and not p.hidden)
    row = next(r for r in editor.snapshot()["products"] if r["key"] == product.key)
    assert row["unit"] == product.unit
    request = batch(editor)
    request["products"] = [dict(row, cents=product.price + 1, unit="wrong")]
    review = editor.review(request)
    assert " ".join(review["summary"]).count(f"per {product.unit}") == 2


def test_rename_preserves_large_imported_price(editor) -> None:
    from napos.web.catalogue import MAX_PRICE

    products = editor.till.products
    products["bread"] = replace(products["bread"], price=MAX_PRICE + 1)
    request = batch(editor)
    row = request["products"][0]
    row.update(name="Large loaf", cents=MAX_PRICE + 1)
    assert editor.review(request)["token"]
    row.update(cents=MAX_PRICE + 2)
    with pytest.raises(ValueError, match="price"):
        editor.review(request)


def test_approved_batch_invalidates_previous_basket_undo(app) -> None:
    from concurrent.futures import Future

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos import demo
    from napos.ui.controller import Controller
    from napos.web.server import Portal

    controller = Controller()
    try:
        portal = Portal(controller, demo.ADMIN)
        draft = portal.catalogue.review(batch(portal.catalogue))
        controller._undo = ([], {})
        reply = Future()
        portal.requests.put(("/approve", {"token": draft["token"]}, reply))
        portal.dispatch()
        assert reply.result()["saved"]
        assert controller._undo is None
    finally:
        controller.close()


def test_review_distinguishes_pack_from_unit_price(editor) -> None:
    products = editor.till.products
    products["bread"] = replace(products["bread"], pack_name="Box", pack_size=6, pack_price=250)
    request = batch(editor)
    assert request["products"][0]["packSize"] == 6
    assert "6 for 250¢" in " ".join(editor.review(request)["summary"])
