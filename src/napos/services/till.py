"""What the screens act on: the catalogue, tax settings and finished sales.

`Till` keeps everything in memory, for the demo. `SavedTill` keeps it in the
encrypted database.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import connect
from ..data.keys import create_key, read_key, recovery_text
from ..data.store import Store
from ..domain.money import ONE
from ..domain.refunds import Method
from ..domain.sale import Product, Sale
from ..domain.tax import TaxSettings

DATABASE = "till.db"
KEY = "till.key"


class SaveFailed(Exception):
    """Nothing was written. The message says why."""


@contextmanager
def _writing() -> Iterator[None]:
    try:
        yield
    except (sqlcipher.Error, OSError, ValueError) as error:
        raise SaveFailed(str(error)) from error


class Till:
    saves = False

    def __init__(self, products: Iterable[Product], tax: TaxSettings, methods: dict[str, Method]) -> None:
        self.products = {product.key: product for product in products}
        self.tax = tax
        self.methods = methods
        self._receipt = 1000

    def complete(self, checkout: str, clerk: str, sale: Sale) -> int:
        """Record a paid sale and return its receipt number."""
        for line in sale.lines:
            product = self.products[line.product.key]
            if product.stock is not None:
                self.products[product.key] = replace(product, stock=product.stock - line.quantity)
        self._receipt += 1
        return self._receipt

    def put_product(self, product: Product) -> None:
        self.products[product.key] = product

    def receive(self, key: str, units: int) -> None:
        product = self.products[key]
        if product.stock is not None:
            self.products[key] = replace(product, stock=product.stock + units * ONE)

    def set_tax(self, settings: TaxSettings) -> None:
        self.tax = settings


class SavedTill(Till):
    saves = True

    def __init__(self, store: Store, methods: dict[str, Method]) -> None:
        super().__init__(store.products(), store.tax_settings(), methods)
        self.store = store

    def _reload(self) -> None:
        self.products = {product.key: product for product in self.store.products()}

    def complete(self, checkout: str, clerk: str, sale: Sale) -> int:
        with _writing():
            number = self.store.save_sale(checkout, clerk, sale)
            self._reload()
        return number

    def put_product(self, product: Product) -> None:
        with _writing():
            self.store.put_product(product)
            self._reload()

    def receive(self, key: str, units: int) -> None:
        if self.products[key].stock is not None:
            with _writing():
                self.store.move_stock(key, "received", units * ONE)
                self._reload()

    def set_tax(self, settings: TaxSettings) -> None:
        with _writing():
            self.store.put_tax_settings(settings)
        self.tax = settings


def open_trial(
    folder: Path, products: Iterable[Product], tax: TaxSettings, methods: dict[str, Method]
) -> tuple[SavedTill, str | None]:
    """Open the trial database in `folder`, filling a new one with sample products.

    Also returns the recovery key when this call made the key, so that it can be
    shown once.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_file, database = folder / KEY, folder / DATABASE
    recovery = None
    if key_file.exists():
        key = read_key(key_file)
    elif database.exists():
        raise FileNotFoundError(f"{database} has no key file beside it; restore {KEY} from the recovery key")
    else:
        key = create_key(key_file)
        recovery = recovery_text(key)
    store = Store(connect(database, key))
    if not store.products():
        store.put_tax_settings(tax)
        for product in products:
            store.put_product(product)
            if product.stock:
                store.move_stock(product.key, "received", product.stock)
    return SavedTill(store, methods), recovery
