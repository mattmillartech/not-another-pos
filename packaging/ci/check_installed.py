"""Check an installed till with its own Python and libraries, not a checkout.

    check_installed.py PREFIX driver     the packaged driver and screens
    check_installed.py PREFIX till DIR   the database the installed program made in DIR

PREFIX is where the package put its Python code. Every check raises on failure.
"""

from __future__ import annotations

import importlib.util
import secrets
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

import PySide6
import sqlcipher3  # type: ignore[import-untyped]
from sqlcipher3 import dbapi2 as sqlcipher

import napos
from napos.data.database import connect
from napos.data.keys import read_key


def require(condition: object, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}")


def require_installed(prefix: Path) -> None:
    for module in (napos, sqlcipher3, PySide6):
        where = Path(str(module.__file__)).resolve()
        require(where.is_relative_to(prefix.resolve()), f"{module.__name__} came from {where}, not {prefix}")
    print(f"ok: napos, sqlcipher3 and PySide6 come from {prefix}")


def require_compiled(prefix: Path) -> None:
    """What the till has loaded was compiled by the package, so no start compiles it again."""
    for module in list(sys.modules.values()):
        source = Path(str(getattr(module, "__file__", None)))
        if source.suffix != ".py" or not source.is_relative_to(prefix):
            continue
        compiled = Path(importlib.util.cache_from_source(str(source)))
        require(compiled.is_file(), f"no bytecode was packaged for {source}")
        if sys.platform == "win32":
            # 1 marks bytecode that is used without looking at its source's time.
            flags = int.from_bytes(compiled.read_bytes()[4:8], "little")
            require(flags == 1, f"the bytecode for {source} depends on the file's time")
    print("ok: what was loaded had been compiled by the package")


def schema_tables(connection: Any) -> int:
    return int(connection.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0])


def require_rejected(library: Any, path: Path, key: bytes | None, label: str) -> None:
    connection = library.connect(str(path))
    try:
        if key is not None:
            connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        try:
            schema_tables(connection)
        except library.DatabaseError as error:
            # Any other error, such as a missing or locked file, proves nothing.
            require("file is not a database" in str(error), f"{label}: unexpected error: {error}")
        else:
            require(False, f"{label} could read the schema")
    finally:
        connection.close()
    print(f"ok: {label} is rejected")


def check_database(path: Path, key: bytes) -> None:
    """The right key reads it; a wrong key and plain SQLite do not."""
    require(path.is_file(), f"there is no database at {path}")
    connection = sqlcipher.connect(str(path))
    try:
        connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        row = connection.execute("PRAGMA cipher_version").fetchone()
        require(row and row[0], "no cipher version")
        print(f"ok: cipher version {row[0]}")
        require(schema_tables(connection) > 0, "the right key found no tables")
        print("ok: the right key opens the database")
    finally:
        connection.close()
    require_rejected(sqlcipher, path, secrets.token_bytes(32), "a wrong key")
    require_rejected(sqlite3, path, None, "plain SQLite")


def check_driver() -> None:
    with tempfile.TemporaryDirectory() as folder:
        path, key = Path(folder) / "fixture.db", secrets.token_bytes(32)
        connection = connect(path, key)
        connection.execute("INSERT INTO setting (name, value) VALUES ('package_check', 'invented')")
        connection.close()
        check_database(path, key)
        reopened = connect(path, key)
        row = reopened.execute("SELECT value FROM setting WHERE name = 'package_check'").fetchone()
        reopened.close()
        require(row == ("invented",), "the fixture row did not come back")
        print("ok: the fixture row reads back")


def check_screens() -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication

    from napos.ui.controller import Controller
    from napos.ui.window import make_view

    app = QGuiApplication(sys.argv[:1])
    view = make_view(Controller(), mode="demo")  # raises with the QML errors if a screen will not load
    view.setSource(QUrl())
    del view, app
    print("ok: the installed screens load")


def main(arguments: list[str]) -> None:
    prefix, mode = Path(arguments[0]), arguments[1]
    require_installed(prefix)
    if mode == "driver":
        check_driver()
        check_screens()
        require_compiled(prefix)
    elif mode == "till":
        folder = Path(arguments[2])
        check_database(folder / "till.db", read_key(folder / "till.key"))
    else:
        require(False, f"unknown mode {mode}")


if __name__ == "__main__":
    main(sys.argv[1:])
