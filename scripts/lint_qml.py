"""Check all screens against Qt and the local singleton declarations."""

from pathlib import Path
from subprocess import run

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "src" / "napos" / "ui" / "qml"
    # Existing delegates use implicit outer scope. Keep all other warning classes enabled.
    result = run(
        [
            "pyside6-qmllint",
            "-W",
            "0",
            "--unqualified",
            "disable",
            "-i",
            str(root / "qmldir"),
            *map(str, sorted(root.glob("*.qml"))),
        ],
        check=False,
    )
    raise SystemExit(result.returncode)
