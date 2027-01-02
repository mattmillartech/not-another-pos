"""Destroy what each test leaves behind before the next one starts.

The screen tests build hundreds of windows in one process. A window left for Python's
collector is destroyed wherever and whenever the collector runs, which crashed Qt when that
was in the middle of a later test, or on a thread checking a passcode: its timers stayed
behind. So the collector only runs here, between tests, on the main thread.
The app itself makes one window and keeps it.
"""

from __future__ import annotations

import gc
import os
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest
from hypothesis import settings

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

settings.register_profile(
    "ci",
    max_examples=50,
    deadline=None,
    derandomize=True,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

if TYPE_CHECKING:
    from PySide6.QtGui import QGuiApplication


@pytest.fixture(autouse=True)
def _collect_leftovers() -> Iterator[None]:
    gc.disable()
    yield
    gc.collect()
    gc.enable()


@pytest.fixture(autouse=True)
def _reset_currency() -> Iterator[None]:
    from napos.domain.money import DEFAULT_CURRENCY, set_active_currency
    from napos.services import till as till_mod

    set_active_currency(DEFAULT_CURRENCY)
    yield
    active = till_mod._active_till() if till_mod._active_till is not None else None
    if active is not None:
        active._release_active_till()
    set_active_currency(DEFAULT_CURRENCY)


@pytest.fixture(scope="session")
def qt_app() -> QGuiApplication:
    from PySide6.QtGui import QGuiApplication

    from napos.ui.window import use_bundled_font

    instance = QGuiApplication.instance()
    if not isinstance(instance, QGuiApplication):
        instance = QGuiApplication([])
    use_bundled_font()
    return instance


@pytest.fixture(scope="session")
def app(qt_app: QGuiApplication) -> QGuiApplication:
    return qt_app


_IGNORABLE_QT_MESSAGE_PREFIXES = ("QFontDatabase: Cannot find font directory",)


def _is_ignorable_qt_message(text: str) -> bool:
    return text.startswith(_IGNORABLE_QT_MESSAGE_PREFIXES)


@pytest.fixture
def qt_messages() -> Iterator[list[str]]:
    from PySide6.QtCore import qInstallMessageHandler

    messages: list[str] = []

    def _record(kind: object, context: object, text: str) -> None:
        if not _is_ignorable_qt_message(text):
            messages.append(text)

    before = qInstallMessageHandler(_record)
    try:
        yield messages
    finally:
        qInstallMessageHandler(before)
