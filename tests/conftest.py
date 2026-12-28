"""Destroy what each test leaves behind before the next one starts.

The screen tests build hundreds of windows in one process. A window left for Python's
collector is destroyed at whatever later moment the collector runs, which crashed Qt.
The app itself makes one window and keeps it.
"""

import gc
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _collect_leftovers() -> Iterator[None]:
    yield
    gc.collect()
