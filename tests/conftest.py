"""Destroy what each test leaves behind before the next one starts.

The screen tests build hundreds of windows in one process. A window left for Python's
collector is destroyed wherever and whenever the collector runs, which crashed Qt when that
was in the middle of a later test, or on a thread checking a passcode: its timers stayed
behind. So the collector only runs here, between tests, on the main thread.
The app itself makes one window and keeps it.
"""

import gc
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _collect_leftovers() -> Iterator[None]:
    gc.disable()
    yield
    gc.collect()
    gc.enable()
