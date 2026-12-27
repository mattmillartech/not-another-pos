"""A trial till for tests."""

from pathlib import Path

from napos import demo
from napos.devices import DrawerDevice
from napos.services.till import Till, open_trial


def open_past_setup(folder: Path, drawer: DrawerDevice | None = None) -> tuple[Till, list[str]]:
    """Open the trial in `folder` past its setup screen, but with no passcode chosen, which the screens never allow.

    Also returns the recovery key, if the setup screen would have shown it.
    """
    till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS, demo.people(), drawer=drawer)
    shown = [till.recovery_key] if till.needs_setup else []
    if shown:
        till.store.finish_setup(till.admins()[0])
        till.recovery_key = ""
    return till, shown
