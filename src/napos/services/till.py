"""What the screens act on: the catalogue, tax settings and finished sales.

`Till` keeps everything in memory, for the demo. `SavedTill` keeps it in the
encrypted database.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import connect
from ..data.keys import create_key, read_key, recovery_text
from ..data.store import Store
from ..domain.access import Person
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

    def __init__(
        self,
        products: Iterable[Product],
        tax: TaxSettings,
        methods: dict[str, Method],
        people: Iterable[Person] = (),
    ) -> None:
        self.people = {person.name: person for person in people}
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

    def admins(self) -> list[Person]:
        return [person for person in self.people.values() if person.admin]

    def clerks(self) -> list[str]:
        return [person.name for person in self.people.values() if not person.admin]

    def keep(self, people: Iterable[Person]) -> None:
        """Save changes to these people."""
        for person in people:
            self.people[person.name] = person


class SavedTill(Till):
    saves = True

    def __init__(self, store: Store, methods: dict[str, Method]) -> None:
        super().__init__(store.products(), store.tax_settings(), methods, store.people())
        self.store = store

    def _reload(self) -> None:
        """Read the products again after a write.

        A failure here is not a failed write: the change is saved, and saying
        otherwise would have the clerk enter it twice.
        """
        try:
            self.products = {product.key: product for product in self.store.products()}
        except sqlcipher.Error:
            logging.getLogger(__name__).exception("saved, but the products could not be read again")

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

    def keep(self, people: Iterable[Person]) -> None:
        changed = list(people)
        with _writing():
            self.store.put_people(changed)
        super().keep(changed)


def open_trial(
    folder: Path,
    products: Iterable[Product],
    tax: TaxSettings,
    methods: dict[str, Method],
    show_recovery: Callable[[str], None],
    people: Iterable[Person] = (),
) -> SavedTill:
    """Open the trial database in `folder`, filling a new one with sample products.

    `show_recovery` is given the recovery key before anything is filled, and
    again on each start until the first setup has finished.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_file, database = folder / KEY, folder / DATABASE
    if key_file.exists():
        if not database.exists():
            # Never start a second, empty ledger beside an old key.
            raise FileNotFoundError(f"{database} is missing. Restore it, or remove {KEY} to start a new trial.")
        key = read_key(key_file)
    elif database.exists():
        raise FileNotFoundError(f"{database} has no key file beside it. Restore {KEY} from the recovery key.")
    else:
        key = create_key(key_file)
        database.touch(mode=0o600)
    store = Store(connect(database, key))
    if not store.initialised():
        show_recovery(recovery_text(key))
        store.initialise(products, tax)
    if not store.people():  # also a database from before there were passcodes
        store.put_people(people)
    return SavedTill(store, methods)
