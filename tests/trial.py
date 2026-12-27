"""A trial till for tests."""

from pathlib import Path

from napos import demo
from napos.services.till import Till, open_trial


def open_past_setup(folder: Path) -> tuple[Till, list[str]]:
    """Open the trial in `folder` with its first setup done, but no passcode chosen, as an older till may be.

    Also returns the recovery key, if the setup screen would have shown it.
    """
    till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS, demo.people())
    shown = [till.recovery_key] if till.needs_setup else []
    if shown:
        till.store.finish_setup(till.admins()[0])
        till.recovery_key = ""
    return till, shown
