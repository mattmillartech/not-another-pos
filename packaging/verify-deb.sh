#!/usr/bin/env bash
# Verify an installed not-another-pos Ubuntu 24.04 .deb under /opt/napos,
# including launcher paths, Qt XCB library resolution, and SQLCipher encryption checks.
set -euo pipefail

INSTALL_PREFIX="/opt/napos"
VENV_PYTHON="$INSTALL_PREFIX/.venv/bin/python3"
NAPOS_BIN="$INSTALL_PREFIX/bin/napos"
USR_NAPOS_BIN="/usr/bin/napos"

for required in "$VENV_PYTHON" "$NAPOS_BIN" "$USR_NAPOS_BIN"; do
    if [ ! -x "$required" ]; then
        echo "Expected packaged executable not found: $required" >&2
        exit 1
    fi
done

# Confirm the packaged entry-point shebang points to /opt/napos/.venv and not a temp staging dir.
SHEBANG="$(head -n 1 "$INSTALL_PREFIX/.venv/bin/napos")"
case "$SHEBANG" in
    "#!$INSTALL_PREFIX/.venv/bin/python"*)
        ;;
    *)
        echo "Unexpected shebang in $INSTALL_PREFIX/.venv/bin/napos: $SHEBANG" >&2
        exit 1
        ;;
esac

# Confirm runtime data files do not exist inside /opt/napos.
if find "$INSTALL_PREFIX" \( -name "till.db" -o -name "till.key" -o -name "till.lock" \) | grep -q .; then
    echo "Unexpected runtime data files found under $INSTALL_PREFIX" >&2
    exit 1
fi

# Verify CLI launcher responds cleanly without network access.
"$NAPOS_BIN" --help >/dev/null
"$USR_NAPOS_BIN" --help >/dev/null

# Verify Qt XCB platform plugin shared library dependencies are satisfied on this host.
PLUGIN="$("$VENV_PYTHON" -c "from pathlib import Path; from PySide6.QtCore import QLibraryInfo; print(Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath)) / 'platforms' / 'libqxcb.so')")"
test -f "$PLUGIN"
LDD_OUT="$(ldd "$PLUGIN")"
printf '%s\n' "$LDD_OUT"
case "$LDD_OUT" in
    *"not found"*)
        echo "Missing shared library dependencies for $PLUGIN" >&2
        exit 1
        ;;
esac

# Verify packaged SQLCipher driver against a temporary encrypted fixture outside /opt/napos.
WORK_DIR="$(mktemp -d)"
cleanup() {
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

"$VENV_PYTHON" - "$WORK_DIR" <<'PY'
from pathlib import Path
import secrets
import sqlite3
import sys

from sqlcipher3 import dbapi2 as sqlcipher

from napos.data.database import WrongKey, connect

work_dir = Path(sys.argv[1])
assert not str(work_dir.resolve()).startswith("/opt/napos"), "Test fixture must live outside /opt/napos"

db_path = work_dir / "till.db"
right_key = secrets.token_bytes(32)
wrong_key = secrets.token_bytes(32)
while wrong_key == right_key:
    wrong_key = secrets.token_bytes(32)

# 1. Verify SQLCipher reports a non-empty cipher_version and creates/reads an encrypted fixture.
conn = connect(db_path, right_key)
try:
    cipher_row = conn.execute("PRAGMA cipher_version").fetchone()
    assert cipher_row and cipher_row[0], f"Missing SQLCipher version: {cipher_row!r}"
    cipher_version = str(cipher_row[0])
    conn.execute(
        "INSERT INTO setting (name, value) VALUES (?, ?)",
        ("smoke_test", "ok"),
    )
finally:
    conn.close()

# 2. Reopen with the right key and confirm the fixture schema and row are readable.
conn = connect(db_path, right_key)
try:
    row = conn.execute("SELECT value FROM setting WHERE name = ?", ("smoke_test",)).fetchone()
    assert row == ("ok",), f"Unexpected fixture row: {row!r}"
finally:
    conn.close()

# 3. Verify opening with a wrong key is rejected by napos.data.database.connect and raw sqlcipher3.
try:
    bad_conn = connect(db_path, wrong_key)
except WrongKey:
    pass
else:
    bad_conn.close()
    raise AssertionError("Expected WrongKey when opening encrypted fixture with wrong key")

raw_conn = sqlcipher.connect(str(db_path), isolation_level=None)
try:
    raw_conn.execute(f"PRAGMA key = \"x'{wrong_key.hex()}'\"")
    try:
        raw_conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlcipher.DatabaseError:
        pass
    else:
        raise AssertionError("Expected sqlcipher3 DatabaseError on schema read with wrong key")
finally:
    raw_conn.close()

# 4. Verify plain stdlib sqlite3 rejects schema reads on the encrypted fixture.
plain_conn = sqlite3.connect(str(db_path))
try:
    try:
        plain_conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError:
        pass
    else:
        raise AssertionError("Expected plain sqlite3 DatabaseError on encrypted fixture")
finally:
    plain_conn.close()

print(f"Packaged SQLCipher verification passed (cipher_version={cipher_version})")
PY
