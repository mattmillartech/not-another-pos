"""Shared UI controller helpers for screen and trial tests."""

from typing import Any, cast

from trial import wait_for_passcode

from napos.ui.controller import Controller


def enter(controller: Controller, code: str = "1234") -> None:
    """Type a passcode on the lock keypad and confirm it."""
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def admin(controller: Controller, screen: str = "admin") -> None:
    """Open an admin screen, giving the passcode (or choosing it) when asked."""
    controller.go(screen)
    while cast(dict[str, Any], controller.view)["lock"]:
        enter(controller)


def type_keys(controller: Controller, text: str) -> None:
    """Send each character of ``text`` through ``controller.key``."""
    for pressed in text:
        controller.key(pressed)


def sell(controller: Controller, *keys: str, new_sale: bool = False) -> None:
    """Tap products, pay exact cash, and optionally start a new sale."""
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    if new_sale:
        controller.newSale()
