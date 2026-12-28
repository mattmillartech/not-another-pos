"""A trial till for tests."""

import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QCoreApplication

from napos import demo
from napos.devices import CashDrawer
from napos.services.till import Till, open_trial
from napos.ui.controller import Controller


def wait_for_passcode(controller: Controller, timeout: float = 5.0) -> None:
    """Process Qt events until any pending off-thread passcode job finishes."""
    deadline = time.monotonic() + timeout
    while controller._setup_busy or (controller._lock is not None and controller._lock.busy):
        assert time.monotonic() < deadline, "off-thread passcode job did not finish in time"
        QCoreApplication.processEvents()
        time.sleep(0.005)


def wait_for_agent(controller: Controller, timeout: float = 5.0) -> None:
    """Process Qt events until any pending off-thread agent poll, action, or preview decode finishes."""
    deadline = time.monotonic() + timeout
    while (
        controller._agent_busy
        or controller._agent_poll_in_flight
        or (controller._agent is not None and controller._agent.decoding)
    ):
        assert time.monotonic() < deadline, "off-thread agent job did not finish in time"
        QCoreApplication.processEvents()
        time.sleep(0.005)


def add_demo_voucher(till: Till) -> None:
    """Set up the demo's voucher and mark its products, as an owner would in Settings and Products."""
    till.put_method(demo.VOUCHER)
    for product in demo.PRODUCTS:
        if product.eligible and product.key in till.products:
            till.put_product(replace(till.products[product.key], eligible=product.eligible))


def open_past_setup(folder: Path, drawer: CashDrawer | None = None) -> tuple[Till, list[str]]:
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
