"""Pure-Python unit tests for catalog CSV import, auto-mapping, validation, and export."""

from __future__ import annotations

import sys

import pytest

from napos.domain.catalog_csv import (
    MAX_CSV_BYTES,
    auto_map_headers,
    export_catalog_csv,
    export_errors_csv,
    parse_csv_bytes,
    sanitize_csv_cell,
    starter_template_csv,
    validate_import,
)
from napos.domain.sale import Product

EXISTING = {
    "bread": Product("bread", "Bread loaf", 650, "Food", stock=8000, voucher_ok=True, barcode="111", code="B1"),
    "cheese": Product("cheese", "Cheese", 1899, "By weight", weighed=True, unit="kg", tax="reduced"),
}
TAX_KEYS = ("standard", "reduced")


def test_catalog_csv_does_not_import_qt() -> None:
    assert "PySide6" not in sys.modules or "PySide6" not in str(
        getattr(sys.modules["napos.domain.catalog_csv"], "__dict__", {})
    )


def test_starter_template_round_trips_with_zero_errors() -> None:
    raw = starter_template_csv().encode("utf-8")
    parsed = parse_csv_bytes(raw)
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "native"
    result = validate_import(parsed, mapping, {}, TAX_KEYS, mode="upsert")
    assert result.can_commit
    assert not result.errors
    assert len(result.new_products) == 4
    assert result.updated_products == ()
    assert result.unchanged_count == 0


def test_catalog_export_is_symmetrical_with_import() -> None:
    products = list(EXISTING.values())
    exported = export_catalog_csv(products).encode("utf-8")
    parsed = parse_csv_bytes(exported)
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "native"
    result = validate_import(parsed, mapping, EXISTING, TAX_KEYS, mode="upsert")
    assert not result.errors
    assert result.new_products == ()
    assert result.updated_products == ()
    assert result.unchanged_count == len(products)
    assert not result.can_commit


def test_square_pos_preset_auto_maps_and_validates() -> None:
    csv_text = (
        "Token,Item Name,Variation Name,SKU,Category,GTIN,Price,Unit,Current Quantity Main Shop,Archived\n"
        "SQ1,Oat Milk,Regular,oat-milk,Drinks,5012345678900,$4.50,Each,12,N\n"
        "SQ2,Farm Apples,Regular,apples,By weight,,3.99,kg,15.5,N\n"
        "SQ3,Bread loaf,Regular,bread,Food,111,7.00,Each,8,N\n"
        "SQ4,Old Mug,Regular,old-mug,Gifts,,12.00,Each,,Y\n"
    )
    parsed = parse_csv_bytes(csv_text.encode("utf-8"))
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "square"
    assert mapping["key"] == "SKU"
    assert mapping["name"] == "Item Name"
    assert mapping["price"] == "Price"
    assert mapping["stock"] == "Current Quantity Main Shop"
    assert mapping["barcode"] == "GTIN"
    assert mapping["hidden"] == "Archived"

    result = validate_import(parsed, mapping, EXISTING, TAX_KEYS, mode="upsert")
    assert result.can_commit
    assert not result.errors
    assert len(result.new_products) == 3
    assert len(result.updated_products) == 1

    by_key = {p.key: p for p in result.commit_products}
    assert by_key["oat-milk"].price == 450
    assert by_key["oat-milk"].stock == 12000
    assert by_key["oat-milk"].barcode == "5012345678900"
    assert by_key["apples"].weighed is True
    assert by_key["apples"].unit == "kg"
    assert by_key["apples"].stock == 15500
    assert by_key["bread"].price == 700
    assert by_key["old-mug"].hidden is True
    assert by_key["old-mug"].stock is None


def test_shopify_pos_preset_auto_maps_and_validates() -> None:
    csv_text = (
        "Handle,Title,Type,Variant SKU,Variant Inventory Qty,Variant Price,Variant Taxable,Variant Barcode,Variant Weight Unit,Status\n"
        "honey-jar,Wildflower Honey,Food,honey-01,20,12.50,FALSE,0987654321098,g,active\n"
        "tea-tin,Earl Grey Tin,Gifts,tea-01,,9.99,TRUE,,g,archived\n"
    )
    parsed = parse_csv_bytes(csv_text.encode("utf-8"))
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "shopify"
    assert mapping["key"] == "Variant SKU"
    assert mapping["name"] == "Title"
    assert mapping["price"] == "Variant Price"
    assert mapping["tax"] == "Variant Taxable"
    assert mapping["hidden"] == "Status"

    result = validate_import(parsed, mapping, EXISTING, TAX_KEYS, mode="upsert")
    assert result.can_commit
    assert not result.errors
    by_key = {p.key: p for p in result.new_products}
    assert by_key["honey-01"].price == 1250
    assert by_key["honey-01"].stock == 20000
    assert by_key["honey-01"].tax == "none"
    assert by_key["honey-01"].weighed is False  # Shopify Variant Weight Unit is shipping weight
    assert by_key["honey-01"].hidden is False
    assert by_key["tea-01"].tax == ""
    assert by_key["tea-01"].hidden is True
    assert by_key["tea-01"].stock is None


def test_validation_catches_invalid_prices_precision_names_duplicates_and_tax() -> None:
    csv_text = (
        "key,name,price,category,weighed,unit,stock,voucher_ok,tax\n"
        "neg,Bad Negative,-5.00,Food,false,,1,false,\n"
        "prec,Too Precise,1.234,Food,false,,1,false,\n"
        "noname,,3.00,Food,false,,1,false,\n"
        "dup,First Dup,2.00,Food,false,,1,false,\n"
        "dup,Second Dup,2.50,Food,false,,1,false,\n"
        "badtax,Unknown Tax,4.00,Food,false,,1,false,luxury\n"
        "badstock,Bad Stock,4.00,Food,false,,1.2345,false,\n"
        "badbool,Bad Bool,4.00,Food,maybe,,1,false,\n"
    )
    parsed = parse_csv_bytes(csv_text.encode("utf-8"))
    _, mapping = auto_map_headers(parsed.headers)
    result = validate_import(parsed, mapping, EXISTING, TAX_KEYS, mode="upsert")

    assert not result.can_commit
    by_row = {(e.row, e.column): e for e in result.errors}
    assert (2, "price") in by_row and "Negative" in by_row[(2, "price")].message
    assert (3, "price") in by_row and "decimal" in by_row[(3, "price")].message
    assert (4, "name") in by_row
    assert (6, "key") in by_row and "Duplicate" in by_row[(6, "key")].message
    assert (7, "tax") in by_row and "luxury" in by_row[(7, "tax")].message
    assert (8, "stock") in by_row and "decimal" in by_row[(8, "stock")].message
    assert (9, "weighed") in by_row


def test_add_only_mode_rejects_existing_keys() -> None:
    csv_text = "key,name,price\nbread,Bread loaf,7.00\nmuffin,Blueberry Muffin,3.50\n"
    parsed = parse_csv_bytes(csv_text.encode("utf-8"))
    _, mapping = auto_map_headers(parsed.headers)

    add_only = validate_import(parsed, mapping, EXISTING, TAX_KEYS, mode="add_only")
    assert not add_only.can_commit
    assert len(add_only.errors) == 1
    assert add_only.errors[0].row == 2 and add_only.errors[0].column == "key"

    upsert = validate_import(parsed, mapping, EXISTING, TAX_KEYS, mode="upsert")
    assert upsert.can_commit
    assert len(upsert.new_products) == 1 and len(upsert.updated_products) == 1


def test_file_size_limit_and_formula_injection_sanitization() -> None:
    with pytest.raises(ValueError, match="too large"):
        parse_csv_bytes(b"a" * (MAX_CSV_BYTES + 1))

    with pytest.raises(ValueError, match="UTF-8"):
        parse_csv_bytes(b"\xff\xfe\x00\x00")

    assert sanitize_csv_cell("=CMD|' /C calc'!A0") == "CMD|' /C calc'!A0"
    assert sanitize_csv_cell("+1+1") == "1+1"
    assert sanitize_csv_cell("-2+3") == "2+3"
    assert sanitize_csv_cell("@SUM(A1:A2)") == "SUM(A1:A2)"

    evil = Product("=k1", "+Formula Pie", 500, "@Food", barcode="-123", code="=C1")
    exported = export_catalog_csv([evil])
    for line in exported.splitlines()[1:]:
        for cell in line.split(","):
            assert not cell.startswith(("=", "+", "-", "@"))

    parsed = parse_csv_bytes(b"key,name,price,tax\nk1,Item,5.00,=BADTAX\n")
    _, mapping = auto_map_headers(parsed.headers)
    dry = validate_import(parsed, mapping, {}, TAX_KEYS)
    err_csv = export_errors_csv(dry.errors)
    for line in err_csv.splitlines()[1:]:
        for cell in line.split(","):
            assert not cell.startswith(("=", "+", "-", "@"))


def test_500_row_catalog_import_parses_and_validates() -> None:
    lines = ["key,name,price,category,weighed,unit,stock,voucher_ok,tax,hidden,barcode,code"]
    for i in range(500):
        lines.append(f"item-{i:03d},Product {i},{1 + (i % 20)}.{(i * 7) % 100:02d},Food,false,,{i % 50},false,,false,900000{i:06d},C{i}")
    parsed = parse_csv_bytes("\n".join(lines).encode("utf-8"))
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "native"
    result = validate_import(parsed, mapping, {}, TAX_KEYS, mode="upsert")
    assert result.can_commit
    assert len(result.new_products) == 500
    assert not result.errors
