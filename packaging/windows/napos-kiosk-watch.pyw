"""Supervise the packaged Windows kiosk till and restart it after a crash."""

from __future__ import annotations

import subprocess
import sys
import time

RESTART_DELAY_SECONDS = 3.0


def supervise(
    args: list[str],
    *,
    executable: str | None = None,
    delay: float = RESTART_DELAY_SECONDS,
) -> int:
    """Run `executable -I -m napos <args>` until it exits cleanly with code 0."""
    command = [sys.executable if executable is None else executable, "-I", "-m", "napos", *args]
    while True:
        completed = subprocess.run(command, check=False)
        if completed.returncode == 0:
            return 0
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1:]))
