"""Shared device status and error types.

Nothing in `napos.devices` imports Qt so device logic can be tested in plain Python.
"""

from __future__ import annotations

from dataclasses import dataclass


class DeviceError(Exception):
    """A hardware or simulator failure with a short machine code and plain-English message.

    Error messages must never include raw device input, secrets, or sale contents.
    """

    def __init__(self, message: str, *, code: str = "device_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class DeviceStatus:
    """Connection status for a peripheral or simulator."""

    name: str
    connected: bool
    message: str = ""
