"""Pure-Python unit tests for catalog CSV import, auto-mapping, validation, and export."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace

import pytest

from napos.domain.catalog_csv import (
    MAX_CSV_BYTES,
    auto_map_headers,
    export_catalog_csv,
    export_errors_csv,
    parse_csv_bytes,
    plain_csv_cell,
    sanitize_csv_cell,
    starter_template_csv,
    validate_import,
)
from napos.domain.sale import Product

EXISTING = {
    "bread": Product(
        "bread", "Bread loaf", 650, "Food", stock=8000, eligible=frozenset({"Voucher"}), barcode="111", code="B1"
    ),
    "cheese": Product("cheese", "Cheese", 1899, "By weight", weighed=True, unit="kg", tax="reduced"),
}
TAX_KEYS = ("standard", "reduced")


def test_catalog_csv_does_not_import_qt() -> None:
    # In an interpreter of its own: this one has had Qt loaded by other tests.
    code = "import sys, napos.domain.catalog_csv; sys.exit('PySide6' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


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

    for text in ("=CMD|' /C calc'!A0", "+1+1", "-2+3", "@SUM(A1:A2)", "'quoted", "'=1"):
        assert sanitize_csv_cell(text) == "'" + text
        assert plain_csv_cell(sanitize_csv_cell(text)) == text
    for text in ("", "Bread", "Jam 5'", "2-pack"):
        assert sanitize_csv_cell(text) == plain_csv_cell(text) == text

    evil = Product("=k1", "+Formula Pie", 500, "@Food", barcode="-123", code="=C1")
    exported = export_catalog_csv([evil])
    for line in exported.splitlines()[1:]:
        for cell in line.split(","):
            assert not cell.startswith(("=", "+", "-", "@"))

    back = parse_csv_bytes(exported.encode())
    again = validate_import(back, auto_map_headers(back.headers)[1], {"=k1": evil}, TAX_KEYS)
    assert again.unchanged_count == 1 and not again.errors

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
        lines.append(
            f"item-{i:03d},Product {i},{1 + (i % 20)}.{(i * 7) % 100:02d},Food,false,,{i % 50},false,,false,900000{i:06d},C{i}"
        )
    parsed = parse_csv_bytes("\n".join(lines).encode("utf-8"))
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "native"
    result = validate_import(parsed, mapping, {}, TAX_KEYS, mode="upsert")
    assert result.can_commit
    assert len(result.new_products) == 500
    assert not result.errors


def dry_run(text: str, existing: dict[str, Product] | None = None, **options):
    parsed = parse_csv_bytes(text.encode("utf-8"))
    mapping = auto_map_headers(parsed.headers)[1] | options.pop("mapping", {})
    return validate_import(parsed, mapping, EXISTING if existing is None else existing, TAX_KEYS, **options)


HAM = Product(
    "ham", "Ham", 2000, "By weight", weighed=True, unit="kg", stock=5000, eligible=frozenset({"Voucher"}), tax="reduced",
    hidden=True, tare=120, barcode="222", code="H1",
)  # fmt: skip


def test_a_partial_file_changes_only_its_own_columns() -> None:
    result = dry_run("key,name,price\nham,Smoked ham,21.00\n", {"ham": HAM})
    assert result.updated_products == (replace(HAM, name="Smoked ham", price=2100),)
    assert result.stock_counts == {}
    assert result.preview_rows[0].detail == "Update · price $20.00 -> $21.00, renamed from Ham"


def test_an_ignored_column_changes_nothing() -> None:
    text = "key,name,price,barcode,stock\nham,Ham,20.00,999,1\n"
    assert dry_run(text, {"ham": HAM}, mapping={"barcode": "", "stock": ""}).unchanged_count == 1


def test_blank_cells_keep_what_has_no_blank_value() -> None:
    text = "key,name,price,category,weighed,unit,stock,voucher_ok,hidden,tare\nham,Ham,20.00,,,,,,,\n"
    assert dry_run(text, {"ham": HAM}).unchanged_count == 1
    cleared = dry_run("key,name,price,tax,barcode,code\nham,Ham,20.00,,,\n", {"ham": HAM})
    assert cleared.updated_products == (replace(HAM, tax="", barcode="", code=""),)
    assert cleared.preview_rows[0].detail == "Update · tax reduced -> default, barcode 222 -> none, code H1 -> none"


def test_a_file_can_change_how_a_product_is_sold_unless_it_is_counted() -> None:
    text = "key,name,price,weighed\nham,Ham,20.00,false\n"
    assert "Count stock off" in dry_run(text, {"ham": HAM}).errors[0].fix
    pieces = dry_run(text, {"ham": replace(HAM, stock=None)}).updated_products[0]
    assert (pieces.weighed, pieces.unit, pieces.tare) == (False, "", 0)
    assert dry_run("key,name,price,tare\nbread,Bread loaf,6.50,0.1\n").errors[0].column == "tare"


def test_a_stock_column_corrects_a_counted_product() -> None:
    text = "key,name,price,stock\nbread,Bread loaf,6.50,12\ncheese,Cheese,18.99,1.5\n"
    result = dry_run(text)
    assert result.stock_counts == {"bread": 12000}  # cheese was not counted, so its count is an opening one
    assert result.preview_rows[0].detail == "Update · stock 8 -> 12"
    assert dry_run("key,name,price,stock\nbread,Bread loaf,6.50,1.5\n").errors[0].column == "stock"


def test_a_count_below_zero_goes_out_and_back_unchanged() -> None:
    oversold = {"bread": replace(EXISTING["bread"], stock=-2000)}
    text = export_catalog_csv(oversold.values())
    assert dry_run(text, oversold).unchanged_count == 1
    assert dry_run(text).errors[0].column == "stock"


def test_fractional_stock_exemption_requires_unchanged_stock() -> None:
    twine = Product("twine", "Twine", 400, "Hardware", decimals=True, stock=1500)
    existing = {"twine": twine}

    rejected = dry_run("key,name,price,decimals,stock\ntwine,Twine,4.00,no,2.555\n", existing)
    assert not rejected.can_commit
    assert [(e.row, e.column) for e in rejected.errors] == [(2, "stock")]
    assert "whole number" in rejected.errors[0].message

    same = dry_run("key,name,price,decimals,stock\ntwine,Twine,4.00,no,1.5\n", existing)
    assert same.can_commit and not same.errors
    assert same.updated_products == (replace(twine, decimals=False),)
    assert same.stock_counts == {}

    whole = dry_run("key,name,price,decimals,stock\ntwine,Twine,4.00,no,2\n", existing)
    assert whole.can_commit and not whole.errors
    assert whole.updated_products == (replace(twine, decimals=False, stock=2000),)
    assert whole.stock_counts == {"twine": 2000}

    blank = dry_run("key,name,price,decimals,stock\ntwine,Twine,4.00,no,\n", existing)
    assert blank.can_commit and not blank.errors
    assert blank.updated_products == (replace(twine, decimals=False),)
    assert blank.stock_counts == {}

    cord = Product("cord", "Cord", 500, "Hardware", decimals=True, stock=1255)
    cord_existing = {"cord": cord}
    too_fine = dry_run("key,name,price,decimals,stock\ncord,Cord,5.00,yes,2.345\n", cord_existing)
    assert not too_fine.can_commit
    assert [(e.row, e.column) for e in too_fine.errors] == [(2, "stock")]
    assert "too many decimal places" in too_fine.errors[0].message

    unchanged_cord = dry_run("key,name,price,decimals,stock\ncord,Cord,5.00,yes,1.255\n", cord_existing)
    assert not unchanged_cord.errors and unchanged_cord.unchanged_count == 1


def test_a_row_with_too_many_cells_is_an_error() -> None:
    result = dry_run("key,name,price\nboat,Boat,1,234.50\nbun,Bun,1.00\n")
    assert [(e.row, e.column) for e in result.errors] == [(2, "row")]
    assert "4 cells" in result.errors[0].message and not result.can_commit
    assert dry_run("key,name,price\nboat,Boat,99999999999999999999\n").errors[0].column == "price"


def test_blank_lines_do_not_shift_the_row_numbers() -> None:
    result = dry_run("key,name,price\n\n,,\nbun,Bun,1.00\n\nbad,Bad,-1\n")
    assert [row.row for row in result.preview_rows] == [4, 6]
    assert result.errors[0].row == 6


def test_a_quote_left_open_is_refused() -> None:
    with pytest.raises(ValueError, match="cannot be read near line"):
        parse_csv_bytes(b'key,name,price\na,"Apple,1.00\nb,Bun,2.00\n')


def test_two_products_cannot_share_a_barcode_or_code() -> None:
    result = dry_run("key,name,price,barcode,code\na,A,1,111,\nb,B,1,333,Z\nc,C,1,333,Z\nd,D,1,,\ne,E,1,,\n")
    assert [(e.row, e.column) for e in result.errors] == [(2, "barcode"), (4, "barcode"), (4, "code")]
    assert "Bread loaf" in result.errors[0].message and "row 3" in result.errors[1].message
    # A barcode may move from one product to another in the same file.
    assert dry_run("key,name,price,barcode\na,A,1,111\nbread,Bread loaf,6.50,444\n").can_commit


@pytest.mark.parametrize("mangled", ["5.01235E+12", "5E+12", "5.01235e12"])
def test_a_barcode_a_spreadsheet_has_spoiled_is_refused(mangled: str) -> None:
    result = dry_run(f"key,name,price,barcode\na,A,1,{mangled}\n")
    assert result.errors[0].column == "barcode" and "lost digits" in result.errors[0].message


SHOPIFY = (
    "Handle,Title,Type,Option1 Name,Option1 Value,Variant SKU,Variant Price,Variant Taxable,Variant Barcode,"
    "Image Src,Status\n"
)


def test_shopify_variants_take_what_only_the_first_row_says() -> None:
    result = dry_run(
        SHOPIFY + "tee,Farm Tee,Gifts,Size,Small,,20.00,true,'0501,a.png,archived\n"
        "tee,,,,Large,tee-l,22.00,true,,b.png,\n"
        "tee,,,,,,,,,c.png,\n"
        "mug,Mug,Gifts,Title,Default Title,,9.00,true,,,active\n",
        {},
    )
    assert not result.errors and result.skipped == 1
    assert [(p.key, p.name, p.group_name, p.size_label, p.category, p.hidden) for p in result.new_products] == [
        ("tee-small", "Farm Tee", "Farm Tee", "Small", "Gifts", True),
        ("tee-l", "Farm Tee", "Farm Tee", "Large", "Gifts", True),
        ("mug", "Mug", "", "", "Gifts", False),
    ]
    assert result.new_products[0].barcode == "0501"
    # A title with no price is a mistake, not a picture.
    assert dry_run(SHOPIFY + "cup,Cup,,,,,,,,,active\n", {}).errors[0].column == "price"


def test_shopify_taxable_does_not_replace_a_chosen_rate() -> None:
    text = SHOPIFY + "x,Cheese,By weight,,,cheese,18.99,true,,,active\n"
    assert dry_run(text).unchanged_count == 1


def test_square_rows_get_their_variation_and_fall_back_to_the_token() -> None:
    result = dry_run(
        "Token,Item Name,Variation Name,SKU,Price\n"
        "T1,Coffee,Regular,,2.50\nT2,Coffee,Large,cof-l,3.50\nT3,Scone,Regular,scone,3.00\n",
        {},
    )
    assert [(p.key, p.name, p.group_name, p.size_label) for p in result.new_products] == [
        ("T1", "Coffee", "Coffee", "Regular"),
        ("cof-l", "Coffee", "Coffee", "Large"),
        ("scone", "Scone", "", ""),
    ]


def test_mapping_a_column_by_hand_keeps_the_rules_of_the_file() -> None:
    text = SHOPIFY + "tee,Farm Tee,Gifts,Size,Small,,20.00,true,,,active\ntee,,,,Large,,22.00,true,,,\n"
    result = dry_run(text, {}, mapping={"category": ""}, source="shopify")
    assert [p.key for p in result.new_products] == ["tee-small", "tee-large"]


def test_favourites_is_refused_as_a_category() -> None:
    result = dry_run("key,name,price,category\nk1,Item,5.00,FAVOURITES\n", {})
    assert not result.can_commit


def test_jpy_zero_decimal_csv_round_trip_and_validation_hints() -> None:
    from napos.domain.money import set_active_currency

    set_active_currency("JPY")
    try:
        item = Product(
            "ramen",
            "Ramen bowl",
            500,
            "Food",
            cost=250,
            pack_name="Tray",
            pack_size=6,
            pack_price=2800,
        )
        exported = export_catalog_csv([item])
        parsed = parse_csv_bytes(exported.encode("utf-8"))
        assert parsed.rows[0]["price"] == "500"
        assert parsed.rows[0]["cost"] == "250"
        assert parsed.rows[0]["pack_price"] == "2800"

        # Round-trip into an empty catalogue and into an existing catalogue.
        added = dry_run(exported, {})
        assert not added.errors
        assert len(added.new_products) == 1
        assert added.new_products[0].price == 500
        assert added.new_products[0].cost == 250
        assert added.new_products[0].pack_price == 2800

        reimported = dry_run(exported, {item.key: item})
        assert not reimported.errors
        assert reimported.unchanged_count == 1

        # Decimal inputs are rejected under JPY with whole-number hints (not "at most two decimal places").
        bad_csv = "key,name,price,cost,pack_name,pack_size,pack_price\nramen,Ramen bowl,5.00,2.50,Tray,6,28.00\n"
        bad = dry_run(bad_csv, {})
        assert not bad.can_commit
        by_col = {err.column: err for err in bad.errors}
        assert {"price", "cost", "pack_price"} <= set(by_col)
        for col in ("price", "cost", "pack_price"):
            assert "two decimal places" not in by_col[col].fix
            assert "whole" in by_col[col].fix.lower()
    finally:
        set_active_currency("USD")


@pytest.mark.parametrize("code", ["USD", "EUR", "GBP"])
def test_two_decimal_currencies_csv_round_trip(code: str) -> None:
    from napos.domain.money import set_active_currency

    set_active_currency(code)
    try:
        item = Product("loaf", "Country loaf", 650, "Food", cost=325, pack_name="Box", pack_size=4, pack_price=2400)
        exported = export_catalog_csv([item])
        parsed = parse_csv_bytes(exported.encode("utf-8"))
        assert parsed.rows[0]["price"] == "6.50"
        assert parsed.rows[0]["cost"] == "3.25"
        assert parsed.rows[0]["pack_price"] == "24.00"

        reimported = dry_run(exported, {item.key: item})
        assert not reimported.errors
        assert reimported.unchanged_count == 1

        bad = dry_run("key,name,price\nloaf,Country loaf,6.505\n", {})
        assert bad.errors
        assert "at most two decimal places" in bad.errors[0].fix
    finally:
        set_active_currency("USD")
