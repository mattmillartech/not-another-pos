"""Which hardware this till is set up to use. Nothing here touches the hardware."""

from __future__ import annotations

from dataclasses import dataclass

PAPER_COLUMNS = (48, 32)  # characters across 80 mm and 58 mm receipt paper in the printer's normal font
SCALE_SPEEDS = (9600, 2400, 4800, 19200)  # baud rates serial scales offer, the commonest first


@dataclass(frozen=True)
class DeviceSettings:
    """Empty means the till has no such device."""

    printer: str = ""  # the printer's name in Windows, or its device file, such as /dev/usb/lp0
    columns: int = PAPER_COLUMNS[0]
    drawer: bool = False  # a cash drawer plugged into that printer
    scale_port: str = ""  # such as COM2 or /dev/ttyS1
    scale_baud: int = SCALE_SPEEDS[0]
