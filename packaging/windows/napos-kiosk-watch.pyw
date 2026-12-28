"""Supervise the packaged Windows kiosk till and restart it after a crash."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time

RESTART_DELAY_SECONDS = 3.0
# 0 is the till closed by hand. 3 is `napos` saying it could not start (its folder is already open or
# its key file is missing), after showing why in a window: starting it again would only show that
# window over and over. Every other code is a crash, 1 included, which Task Manager's End task gives.
FINAL_EXITS = (0, 3)
QUICK_RUN_SECONDS = 60.0  # a till that ends sooner than this after starting never got to trading
MAX_QUICK_RUNS = 5  # in a row; the default start limit burst of systemd


def give_up() -> None:
    if sys.platform == "win32":
        message = "The till keeps stopping as it starts. Restart the computer, or install it again."
        ctypes.windll.user32.MessageBoxW(None, message, "Not Another POS", 0x10)  # MB_ICONERROR


def supervise(
    args: list[str],
    *,
    executable: str | None = None,
    delay: float = RESTART_DELAY_SECONDS,
) -> int:
    """Run `executable -I -m napos <args>`, again after each crash. Returns the last exit code."""
    command = [sys.executable if executable is None else executable, "-I", "-m", "napos", *args]
    quick = 0
    while True:
        started = time.monotonic()
        completed = subprocess.run(command, check=False)
        if completed.returncode in FINAL_EXITS:
            return completed.returncode
        quick = quick + 1 if time.monotonic() - started < QUICK_RUN_SECONDS else 0
        if quick >= MAX_QUICK_RUNS:
            give_up()
            return completed.returncode
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1:]))
