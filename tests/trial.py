"""A trial till for tests."""

from dataclasses import replace
from pathlib import Path

from napos import demo
from napos.devices import DrawerDevice
from napos.services.till import Till, open_trial


def add_demo_voucher(till: Till) -> None:
    """Set up the demo's voucher and mark its products, as an owner would in Settings and Products."""
    till.put_method(demo.VOUCHER)
    for product in demo.PRODUCTS:
        if product.eligible and product.key in till.products:
            till.put_product(replace(till.products[product.key], eligible=product.eligible))


def open_past_setup(folder: Path, drawer: DrawerDevice | None = None) -> tuple[Till, list[str]]:
    """Open the trial in `folder` past its setup screen, but with no passcode chosen, which the screens never allow.

    A new one gets the demo's voucher. Also returns the recovery key, if the setup screen would have shown it.
    """
    till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.people(), drawer=drawer)
    shown = [till.recovery_key] if till.needs_setup else []
    if shown:
        till.store.finish_setup(till.admins()[0])
        till.recovery_key = ""
        add_demo_voucher(till)
    return till, shown
