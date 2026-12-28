"""Supervise the packaged Windows kiosk till and restart it after a crash."""

from __future__ import annotations

import subprocess
import sys
import time

RESTART_DELAY_SECONDS = 3.0
# 0 is the till closed by hand. 1 is taken to mean that the till could not start, and is not
# tried again: `napos` exits with it when its folder is already open or its key file is missing,
# after saying so in a window, and starting it again would only show that window over and over.
# Python also exits with 1 for other errors nothing caught, and those are not retried either.
FINAL_EXITS = (0, 1)


def supervise(
    args: list[str],
    *,
    executable: str | None = None,
    delay: float = RESTART_DELAY_SECONDS,
) -> int:
    """Run `executable -I -m napos <args>`, again after each crash. Returns the last exit code."""
    command = [sys.executable if executable is None else executable, "-I", "-m", "napos", *args]
    while True:
        completed = subprocess.run(command, check=False)
        if completed.returncode in FINAL_EXITS:
            return completed.returncode
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1:]))
