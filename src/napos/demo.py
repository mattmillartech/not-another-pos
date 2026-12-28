"""Made-up shop data for the demo. No real shop's products or people belong here."""

from __future__ import annotations

from dataclasses import replace

from .domain.access import Person
from .domain.methods import OtherMethod
from .domain.sale import Product
from .domain.tax import TaxRate, TaxSettings

SHOP = "Demo Stall"
CLERKS = ["Alex", "Sam", "Riley"]
ADMIN = "Admin"
ADMIN_PASSCODE = "1234"  # the demo only; a trial asks for its own
DISCOUNT_CODE = "555"  # the demo only: 10% off
CASH_STEP = 5
VOUCHER_NAME = "Town voucher"
VOUCHER_VALUE = 500
VOUCHER = OtherMethod("Voucher", VOUCHER_NAME, VOUCHER_VALUE, restricted=True, same_form=True)
METHODS = (VOUCHER,)  # the demo only: a trial has none until its owner adds one
VOUCHERS = frozenset({VOUCHER.key})  # what the products that it may pay for are marked with
# Off until switched on in Settings. The rates are made up.
TAX = TaxSettings(rates=(TaxRate("standard", "Standard", 1000), TaxRate("reduced", "Reduced", 500)), default="standard")

PRODUCTS = [
    Product("bread", "Bread loaf", 650, "Food", stock=8000, eligible=VOUCHERS),
    Product("pie", "Deep dish apple and blackcurrant family pie", 1650, "Food", stock=12000),
    Product("cookie", "Cookie", 175, "Food", stock=0),
    Product("sandwich", "Sandwich", 825, "Food"),
    Product("coffee", "Coffee", 275, "Drinks"),
    Product("lemonade", "Lemonade", 350, "Drinks"),
    Product("juice", "Juice bottle", 450, "Drinks", stock=24000, eligible=VOUCHERS),
    Product("honey", "Honey jar", 1200, "Food", stock=5000),
    Product("cheese", "Cheese", 1899, "By weight", weighed=True, unit="kg", eligible=VOUCHERS),
    Product("nuts", "Roasted nuts", 2450, "By weight", weighed=True, unit="kg"),
    Product("soap", "Soap bar", 599, "Gifts"),
    Product("candle", "Candle", 1399, "Gifts", stock=3000),
    Product("card", "Greeting card", 425, "Gifts"),
    Product("tea", "Tea tin", 999, "Gifts"),
    Product("jam", "Jam", 799, "Food", stock=17000, eligible=VOUCHERS),
    Product("bag", "Cloth bag", 350, "Gifts"),
]

# Invented barcodes, too short to be real ones, to try a scanner with.
PRODUCTS = [replace(product, barcode=f"0001{number:03d}") for number, product in enumerate(PRODUCTS, start=1)]

# Invented payees and rates to try payouts with. A trial starts with none: its owner sets them up.
PAYEES = {
    "Pickers": ["Ash", "Jules", "Wren"],
    "Staff": ["Alex", "Riley", "Sam"],
    "Labourers": ["Kit"],
    "Inventory": ["Example Honey", "Made-up Preserves"],
}
SUPPLIERS = "Inventory"  # the kind that brings stock
RATES = [("hour", 1725, None), ("quart", 125, "Pickers"), ("flat", 900, "Pickers"), ("load", 4000, "Labourers")]
# Invented past payouts to look at: payee, then a rate's unit and thousandths of it, or "" and cents.
PAYOUTS = [
    ("Riley", "hour", 7500),
    ("Sam", "hour", 6000),
    ("Ash", "quart", 42000),
    ("Jules", "flat", 3000),
    ("Wren", "quart", 36500),
    ("Example Honey", "", 14400),
    ("Made-up Preserves", "", 8650),
]


def people() -> list[Person]:
    """The made-up clerks and the admin, none with a passcode yet."""
    return [*(Person(name) for name in CLERKS), Person(ADMIN, admin=True)]
