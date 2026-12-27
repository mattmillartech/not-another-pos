"""Shared device status and error types.

Nothing in `napos.devices` imports Qt so device logic can be tested in plain Python.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic


class DeviceError(Exception):
    """A hardware or simulator failure with a short machine code and plain-English message.

    Error messages must never include raw device input, secrets, or sale contents.
    """

    def __init__(self, message: str, *, code: str = "device_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class DeviceStatus:
    """Connection status for a peripheral or simulator.

    The screens ask for it as they draw, so a driver answers at once from what it
    already knows, and never raises.
    """

    name: str
    connected: bool
    message: str = ""
    simulated: bool = False  # nothing real prints or opens, and the screens say so


class Patience:
    """Calls one device, but gives up waiting for it after `seconds`.

    A port can hang for as long as a cable is loose. The call goes on in its own
    thread, and until it ends no other is started, so nothing piles up to open a
    drawer or print later on.
    """

    def __init__(self, name: str, seconds: float) -> None:
        self._name = name
        self._seconds = seconds
        self._running: threading.Thread | None = None
        self._one_at_a_time = threading.Lock()

    def call(self, work: Callable[[], None], *, deadline: float | None = None) -> None:
        limit = monotonic() + self._seconds
        deadline = limit if deadline is None else min(limit, deadline)
        if not self._one_at_a_time.acquire(timeout=max(0.0, deadline - monotonic())):
            raise DeviceError(f"The {self._name} is still not answering.", code="busy")
        try:
            self._call(work, deadline)
        finally:
            self._one_at_a_time.release()

    def _call(self, work: Callable[[], None], deadline: float) -> None:
        if self._running is not None:
            self._running.join(max(0.0, deadline - monotonic()))
            if self._running.is_alive():
                raise DeviceError(f"The {self._name} is still not answering.", code="busy")
        if monotonic() >= deadline:
            raise DeviceError(f"The {self._name} is still not answering.", code="busy")
        failed: list[Exception] = []

        def run() -> None:
            try:
                if monotonic() >= deadline:
                    raise DeviceError(f"The {self._name} did not answer.", code="timeout")
                work()
            except Exception as error:  # noqa: BLE001 - handed to the caller below
                failed.append(error)

        self._running = threading.Thread(target=run, daemon=True)
        self._running.start()
        self._running.join(max(0.0, deadline - monotonic()))
        if self._running.is_alive():
            raise DeviceError(f"The {self._name} did not answer.", code="timeout")
        if failed:
            raise failed[0]


class _SimulatedDevice:
    """Shared connection state for in-memory device simulators."""

    def __init__(self, connected: bool = True, name: str = "") -> None:
        self._connected = connected
        self._name = name

    @property
    def connected(self) -> bool:
        return self._connected

    @connected.setter
    def connected(self, value: bool) -> None:
        self._connected = value

    def set_connected(self, connected: bool) -> None:
        self._connected = connected
