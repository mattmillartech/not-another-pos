"""Serial scale readings, validation, tare sources, and a deterministic simulator.

All weights are integer thousandths of the named unit (e.g. 0.025 kg is 25).
Nothing here imports Qt.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol


def scale_time() -> float:
    """Elapsed seconds including suspend on platforms with a boot clock."""
    if sys.platform == "linux" and hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


TARE_NONE = ""
TARE_PRESET = "preset"
TARE_SCALE = "scale"
TARE_MANUAL = "manual"
TARE_SOURCES = (TARE_NONE, TARE_PRESET, TARE_SCALE, TARE_MANUAL)

MAX_READING_AGE = 5.0  # seconds before a scale reading is considered stale

# Exact nanograms per unit. Integer ratios preserve the definition of the pound and ounce.
_WEIGHT_NANOGRAMS = {"kg": 1_000_000_000_000, "lb": 453_592_370_000, "g": 1_000_000_000, "oz": 28_349_523_125}


def tare_source_label(source: str) -> str:
    """Plain label for a tare source shown on screen and receipts."""
    return {
        TARE_NONE: "None",
        TARE_PRESET: "Preset",
        TARE_SCALE: "Scale",
        TARE_MANUAL: "Manual",
    }.get(source, source.title() if source else "None")


@dataclass(frozen=True)
class ScaleReading:
    """One reading from a serial scale."""

    weight: int  # thousandths of `unit`
    unit: str
    stable: bool
    at: float  # timestamp in seconds from the same clock as `now`
    overloaded: bool = False


@dataclass(frozen=True)
class WeighSettings:
    """Till-wide settings for manual weight and tare entry when a scale is connected."""

    manual_weight_admin: bool = False
    manual_tare_admin: bool = False
    unit: str = "kg"  # what a newly weighed product is priced per


def check_reading(
    reading: ScaleReading | None,
    expected_unit: str,
    now: float,
    max_age: float = MAX_READING_AGE,
) -> tuple[int | None, str]:
    """Validate freshness, stability and positivity, then convert to the pricing unit.

    Returns `(weight, "")` when usable, or `(None, plain_explanation)` when refused.
    """
    if reading is None:
        return None, "No reading from the scale."
    age = now - reading.at
    if age < 0 or age > max_age:
        return None, "Scale reading is stale."
    if reading.overloaded:
        return None, "Too heavy for the scale."
    if not reading.stable:
        return None, "Wait for the scale to settle."
    source = _WEIGHT_NANOGRAMS.get(reading.unit.lower())
    target = _WEIGHT_NANOGRAMS.get(expected_unit.lower() if expected_unit else reading.unit.lower())
    if source is None or target is None:
        return None, "Unsupported weight unit."
    if reading.weight <= 0:
        return None, "Place item on the scale."
    # Both values are thousandths of their unit. Round exactly once, halves up.
    weight = (2 * reading.weight * source + target) // (2 * target)
    if weight <= 0:
        return None, "Place item on the scale."
    return weight, ""


class Scale(Protocol):
    """Interface for a connected scale or simulator."""

    @property
    def connected(self) -> bool: ...

    def read(self) -> ScaleReading | None:
        """The latest reading, at once. This is called on the screen thread, so it never waits for the port."""


class ScaleSimulator:
    """In-memory serial scale simulator for tests and training."""

    def __init__(self, connected: bool = True, clock: Callable[[], float] = scale_time, live: bool = False) -> None:
        self._connected = connected
        self._clock = clock
        self._live = live
        self._reading: ScaleReading | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        if not connected:
            self._reading = None

    def set_reading(
        self,
        weight: int,
        unit: str = "kg",
        stable: bool = True,
        at: float | None = None,
    ) -> None:
        self._reading = ScaleReading(weight=weight, unit=unit, stable=stable, at=self._clock() if at is None else at)

    def clear(self) -> None:
        self._reading = None

    def read(self) -> ScaleReading | None:
        if not self._connected or self._reading is None:
            return None
        return replace(self._reading, at=self._clock()) if self._live else self._reading
