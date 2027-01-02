import ast
import errno
import logging
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from random import Random
from threading import Thread
from typing import Any

import pytest
from sqlcipher3 import dbapi2 as sqlcipher

from napos.data import database, keys, lock, permissions
from napos.data.database import (
    BUSY_TIMEOUT_MS,
    JOURNAL_SIZE_LIMIT,
    MAX_PRE_MIGRATION_BACKUPS,
    MIGRATIONS,
    DamagedDatabase,
    DamagedLog,
    StaleLog,
    UncheckedLog,
    WrongKey,
    backup,
    check_copy,
    connect,
    maintain_database,
    open_encrypted,
)
from napos.data.keys import create_key, key_from_recovery, read_key, recovery_text, restore_key, validate_key, write_key
from napos.data.lock import FolderLock, TillInUse
from napos.data.permissions import restrict_dir, restrict_file, try_to_restrict
from napos.data.store import (
    MAX_DRAWER_CASH,
    Back,
    CashDrawerEvent,
    DrawerCount,
    Handover,
    LedgerPosition,
    RefundChanged,
    Store,
)
from napos.devices import CashDrawer, DeviceStatus
from napos.domain.access import Person
from napos.domain.discount import Discount
from napos.domain.refunds import Method
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxRate, TaxSettings
from napos.services import till as till_service
from napos.services.access import hash_passcode
from napos.services.day_close import DayCloseService
from napos.services.till import SaveFailed, Till, open_trial

VOUCHER = Method("Voucher", denomination=500, restricted=True, same_form=True)
METHODS = {VOUCHER.key: VOUCHER}
EVEN = (frozenset({"Voucher"}), frozenset[str]())
BREAD = Product("bread", "Bread", 650, "Food", stock=0, eligible=frozenset({"Voucher"}))
SOAP = Product("soap", "Soap", 599, "Gifts")


@pytest.fixture
def key(tmp_path: Path) -> bytes:
    return create_key(tmp_path / "till.key")


@pytest.fixture
def store(tmp_path: Path, key: bytes) -> Store:
    result = Store(connect(tmp_path / "till.db", key))
    result.put_product(BREAD)
    result.put_product(SOAP)
    result.move_stock("bread", "received", 8000)
    return result


def refund(store: Store, request: str, number: int, quantities: list[int], **options: object) -> Handover:
    restock = options.pop("restock", frozenset())
    quote = store.quotes(number, quantities, **options)[0]  # type: ignore[arg-type]
    return store.save_refund(request, number, "Alex", "returned", quote, restock=restock, **options)  # type: ignore[arg-type]


def paid_sale() -> Sale:
    sale = Sale(cash_step=5, methods=METHODS)
    sale.add(BREAD, 2000)
    sale.add(SOAP)
    sale.pay_other("Voucher", 500)
    sale.pay_cash(2000)
    return sale


def test_key_file_is_private_and_never_overwritten(tmp_path: Path, key: bytes) -> None:
    path = tmp_path / "till.key"
    if os.name != "nt":  # Windows has no file modes; the folder's permissions decide who reads it
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_key(path) == key == key_from_recovery(recovery_text(key))
    with pytest.raises(FileExistsError):
        create_key(path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
@pytest.mark.parametrize("mode", [0o644, 0o640])
def test_read_key_tightens_owned_group_or_world_accessible_posix_modes(tmp_path: Path, key: bytes, mode: int) -> None:
    path = tmp_path / "till.key"
    os.chmod(path, mode)
    assert read_key(path) == key
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
@pytest.mark.parametrize("mode", [0o644, 0o640])
def test_read_key_refuses_unsafe_posix_modes_when_tightening_fails(
    tmp_path: Path, key: bytes, mode: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.key"
    os.chmod(path, mode)

    def fail_fchmod(_handle: int, _mode: int) -> None:
        raise OSError(errno.EPERM, "operation not permitted")

    monkeypatch.setattr(keys.os, "fchmod", fail_fchmod)
    with pytest.raises(PermissionError, match="0600"):
        read_key(path)
    assert stat.S_IMODE(path.stat().st_mode) == mode

    monkeypatch.setattr(keys.os, "fchmod", lambda _handle, _mode: None)
    with pytest.raises(PermissionError, match="0600"):
        read_key(path)
    assert stat.S_IMODE(path.stat().st_mode) == mode


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
def test_read_key_refuses_unsafe_posix_modes_when_not_owned_by_current_user(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.key"
    os.chmod(path, 0o644)
    called: list[tuple[int, int]] = []
    monkeypatch.setattr(keys.os, "geteuid", lambda: path.stat().st_uid + 1)
    monkeypatch.setattr(keys.os, "fchmod", lambda handle, mode: called.append((handle, mode)))
    with pytest.raises(PermissionError, match="0600"):
        read_key(path)
    assert called == []
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_read_key_rejects_symlinks_on_posix_and_simulated_windows(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "till.key"
    link = tmp_path / "link.key"
    link.symlink_to(target)

    with pytest.raises(OSError) as posix_error:
        read_key(link)
    assert posix_error.value.errno == errno.ELOOP

    monkeypatch.setattr(keys.os, "name", "nt")
    with pytest.raises(OSError, match="is a link"):
        read_key(link)


def test_read_key_accepts_regular_file_on_simulated_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_key = bytes(range(keys.LENGTH))
    for name, content in (("legacy.key", raw_key), ("raw.key", keys.pack_envelope("raw", raw_key))):
        path = tmp_path / name
        path.write_bytes(content)
        if os.name != "nt":
            os.chmod(path, 0o644)
        monkeypatch.setattr(keys.os, "name", "nt")
        assert read_key(path) == raw_key


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory open and mkfifo semantics")
def test_read_key_rejects_non_regular_files(tmp_path: Path) -> None:
    folder = tmp_path / "keydir"
    folder.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="not a regular file"):
        read_key(folder)

    fifo = tmp_path / "key.fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(ValueError, match="not a regular file"):
        read_key(fifo)


@pytest.mark.parametrize("payload", [b"", b"short", b"x" * (keys.LENGTH - 1), b"x" * (keys.LENGTH + 1)])
def test_read_key_rejects_wrong_length_files(tmp_path: Path, key: bytes, payload: bytes) -> None:
    path = tmp_path / "till.key"
    path.write_bytes(payload)
    with pytest.raises(ValueError, match="not a database key"):
        read_key(path)


INVALID_KEYS: list[Any] = [
    b"",
    b"short",
    b"x" * (keys.LENGTH - 1),
    b"x" * (keys.LENGTH + 1),
    bytearray(b"x" * keys.LENGTH),
    "x" * keys.LENGTH,
    None,
]


def test_validate_key_accepts_32_byte_bytes(key: bytes) -> None:
    assert validate_key(key) == key


@pytest.mark.parametrize("bad_key", INVALID_KEYS)
def test_write_key_rejects_invalid_keys_without_creating_file(tmp_path: Path, bad_key: Any) -> None:
    path = tmp_path / "bad.key"
    with pytest.raises(ValueError, match="32 bytes"):
        write_key(path, bad_key)
    assert not path.exists()


@pytest.mark.parametrize("bad_key", INVALID_KEYS)
def test_open_encrypted_rejects_invalid_keys_without_creating_file(tmp_path: Path, bad_key: Any) -> None:
    path = tmp_path / "bad.db"
    with pytest.raises(ValueError, match="32 bytes"):
        open_encrypted(path, bad_key)
    assert not path.exists()


@pytest.mark.parametrize("bad_key", INVALID_KEYS)
def test_connect_rejects_invalid_keys_without_creating_file(tmp_path: Path, bad_key: Any) -> None:
    path = tmp_path / "bad.db"
    with pytest.raises(ValueError, match="32 bytes"):
        connect(path, bad_key)
    assert not path.exists()


@pytest.mark.parametrize("bad_key", INVALID_KEYS)
def test_export_rejects_invalid_keys_without_creating_file(tmp_path: Path, key: bytes, bad_key: Any) -> None:
    source = tmp_path / "source.db"
    conn = connect(source, key)
    conn.close()
    local = tmp_path / "export.db"
    with pytest.raises(ValueError, match="32 bytes"):
        database._export(str(source), local, bad_key)
    assert not local.exists()


def test_the_file_on_disk_is_encrypted(tmp_path: Path, store: Store, key: bytes) -> None:
    # Ciphertext is random-looking: short words such as Bread or Alex can appear
    # by chance. Store long, distinct synthetic markers instead (negligible collision risk).
    product_marker = "TEST-ENCRYPTION-PRODUCT-6df50176f89f4b399f12d6a052fc9391"
    clerk_marker = "TEST-ENCRYPTION-CLERK-c3f9aa18f6c54c96a1fbd534e19f043b"
    store.put_product(replace(BREAD, name=product_marker))
    store.save_sale("c1", clerk_marker, paid_sale())
    store.db.close()
    path = tmp_path / "till.db"
    raw = path.read_bytes()
    assert not raw.startswith(b"SQLite format 3")
    assert product_marker.encode() not in raw and clerk_marker.encode() not in raw
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(path).execute("SELECT * FROM sale")
    with pytest.raises(WrongKey):
        connect(path, bytes(32))

    # Positive control: the correct key reads the markers, so absence from the
    # raw file proves more than a missing record or an unreadable database.
    reopened = open_encrypted(path, key, mode="ro")
    try:
        assert reopened.execute("SELECT name FROM product WHERE key = ?", (BREAD.key,)).fetchone() == (product_marker,)
        assert reopened.execute("SELECT clerk FROM sale WHERE checkout = ?", ("c1",)).fetchone() == (clerk_marker,)
    finally:
        reopened.close()


def test_a_sale_is_saved_once_with_its_stock(store: Store) -> None:
    first = store.save_sale("c1", "Alex", paid_sale())
    again = store.save_sale("c1", "Alex", paid_sale())
    assert first == again
    assert store.stock("bread") == 6000
    assert store.db.execute("SELECT count(*) FROM payment").fetchone()[0] == 2
    assert [p.stock for p in store.products()] == [6000, None]


def test_a_failed_save_writes_nothing(store: Store) -> None:
    store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON payment BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(Exception, match="disk"):
        store.save_sale("c1", "Alex", paid_sale())
    assert store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 0
    assert store.stock("bread") == 8000


def test_an_unpaid_sale_is_not_saved(store: Store) -> None:
    sale = Sale()
    sale.add(SOAP)
    with pytest.raises(ValueError):
        store.save_sale("c1", "Alex", sale)


def test_refund_restocks_only_when_asked_and_cannot_be_repeated(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    shown = store.quotes(number, [1000, 0])[0]
    paid = store.save_refund("r1", number, "Alex", "returned", shown)
    assert store.save_refund("r1", number, "Alex", "returned", shown) == paid
    assert store.stock("bread") == 6000
    refund(store, "r2", number, [1000, 0], restock=frozenset({0}))
    assert store.stock("bread") == 7000
    with pytest.raises(ValueError):
        refund(store, "r3", number, [1000, 0])
    with pytest.raises(ValueError):
        store.save_refund("r4", number, "Alex", " ", store.quotes(number, [0, 1000])[0])


def test_returning_everything_gives_everything_back(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    back = refund(store, "r1", number, [2000, 1000])
    assert (back.cash, back.vouchers, back.other) == (1400, 1, ())  # 18.99 less one 5.00 voucher, rounded


def test_backup_from_missing_path_does_not_create_a_database(tmp_path: Path, key: bytes) -> None:
    source = tmp_path / "till.db"
    destination = tmp_path / "backup.db"
    with pytest.raises(sqlcipher.OperationalError, match="unable to open database file"):
        backup(source, destination, key)
    assert not source.exists()
    assert not destination.exists()


def test_backup_leaves_the_wal_of_an_empty_source_alone(tmp_path: Path, key: bytes) -> None:
    source = tmp_path / "till.db"
    source.touch()
    wal = tmp_path / "till.db-wal"
    wal.write_bytes(b"unrecovered data")
    destination = tmp_path / "backup.db"

    with pytest.raises(FileNotFoundError, match="is empty"):
        backup(source, destination, key)
    assert source.stat().st_size == 0
    assert wal.read_bytes() == b"unrecovered data"
    assert not destination.exists()


def test_backup_reads_back_with_its_schema_version(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    backup_path = tmp_path / "copy.db"
    backup(store.db, backup_path, key)
    if os.name != "nt":
        assert stat.S_IMODE(backup_path.stat().st_mode) == 0o600
    copy = connect(backup_path, key)
    assert copy.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
    assert copy.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    with pytest.raises(FileExistsError):
        backup(store.db, backup_path, key)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
def test_restrict_helpers_set_posix_modes(tmp_path: Path) -> None:
    folder = tmp_path / "trial"
    folder.mkdir()
    os.chmod(folder, 0o755)
    file = folder / "secret.bin"
    file.write_bytes(b"data")
    os.chmod(file, 0o644)

    restrict_dir(folder)
    restrict_file(file)

    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(file.stat().st_mode) == 0o600


@pytest.fixture
def windows_tools(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[str]]]:
    """Stands in for whoami and icacls, on every system. Lists the icacls calls."""
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert kwargs.get("check") is True and kwargs.get("timeout") and "text" not in kwargs
        assert "System32" in command[0]  # never whatever has that name in the current folder
        if command[0].endswith("whoami.exe"):
            return subprocess.CompletedProcess(command, 0, b'"shop\\zo\x89","S-1-5-21-1-2-3-1001"\r\n', b"")
        calls.append(command[1:])
        return subprocess.CompletedProcess(command, 0, b"processed file: Zo\x89", b"")

    permissions._windows_account.cache_clear()
    monkeypatch.setattr(permissions.os, "name", "nt")
    monkeypatch.setattr(permissions.subprocess, "run", run)
    yield calls
    permissions._windows_account.cache_clear()


def test_windows_permissions_go_by_account_number_and_keep_administrators(
    tmp_path: Path, windows_tools: list[list[str]]
) -> None:
    folder = tmp_path / "trial"
    file = folder / "till.key"
    restrict_dir(folder)
    restrict_file(file)
    who = ("*S-1-5-21-1-2-3-1001", "*S-1-5-18", "*S-1-5-32-544")
    others = ["/remove:g", "*S-1-1-0", "*S-1-5-11", "*S-1-5-32-545"]
    assert windows_tools == [
        [str(folder), "/inheritance:r", "/grant:r", *(f"{account}:(OI)(CI)(F)" for account in who)],
        [str(folder), *others],
        [str(file), "/inheritance:r", "/grant:r", *(f"{account}:(F)" for account in who)],
        [str(file), *others],
    ]


@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(1, "icacls", stderr=b"not supported on FAT32 \x89"),
        subprocess.TimeoutExpired("icacls", 30),
        FileNotFoundError("icacls"),
    ],
)
def test_a_windows_permission_failure_is_one_kind_of_error(
    tmp_path: Path, windows_tools: list[list[str]], monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(permissions.subprocess, "run", fail)
    with pytest.raises(OSError, match="could not restrict permissions"):
        restrict_file(tmp_path / "till.key")
    try_to_restrict(tmp_path / "till.db")  # only logged


@pytest.mark.skipif(os.name != "nt", reason="needs the real icacls")
def test_a_file_restricted_on_windows_can_still_be_used(tmp_path: Path) -> None:
    folder = tmp_path / "Zo\u00eb's till"
    folder.mkdir()
    restrict_dir(folder)
    file = folder / "secret.bin"
    file.write_bytes(b"one")
    restrict_file(file)
    file.write_bytes(b"two")
    assert file.read_bytes() == b"two"
    file.unlink()


def test_windows_owner_sid_converts_sid_and_frees_both_buffers(tmp_path: Path) -> None:
    import ctypes
    from unittest.mock import MagicMock

    sid_buffer = ctypes.create_unicode_buffer("S-1-5-21-1-2-3-1001")
    sid_addr = ctypes.addressof(sid_buffer)
    descriptor_addr = 0x123456
    owner_addr = 0x123460
    freed: list[int | None] = []

    advapi32 = MagicMock()
    kernel32 = MagicMock()

    def get_info(
        path: str,
        obj_type: int,
        sec_info: int,
        owner_out: object,
        group_out: object,
        dacl_out: object,
        sacl_out: object,
        desc_out: object,
    ) -> int:
        assert path == str(tmp_path)
        assert obj_type == 1 and sec_info == 1
        ctypes.cast(owner_out, ctypes.POINTER(ctypes.c_void_p)).contents.value = owner_addr
        ctypes.cast(desc_out, ctypes.POINTER(ctypes.c_void_p)).contents.value = descriptor_addr
        return 0

    def to_string(sid: object, out: object) -> int:
        assert isinstance(sid, ctypes.c_void_p) and sid.value == owner_addr
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)).contents.value = sid_addr
        return 1

    def local_free(ptr: ctypes.c_void_p) -> None:
        freed.append(ptr.value)

    advapi32.GetNamedSecurityInfoW.side_effect = get_info
    advapi32.ConvertSidToStringSidW.side_effect = to_string
    kernel32.LocalFree.side_effect = local_free

    assert permissions._windows_owner_sid(advapi32, kernel32, tmp_path) == "S-1-5-21-1-2-3-1001"
    assert freed == [sid_addr, descriptor_addr]


@pytest.mark.parametrize("status", [1, 50])
def test_windows_owner_sid_returns_none_on_unsupported_volume(tmp_path: Path, status: int) -> None:
    from unittest.mock import MagicMock

    advapi32 = MagicMock()
    kernel32 = MagicMock()
    advapi32.GetNamedSecurityInfoW.return_value = status
    assert permissions._windows_owner_sid(advapi32, kernel32, tmp_path) is None
    kernel32.LocalFree.assert_not_called()


def test_windows_owner_sid_raises_on_other_errors(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    advapi32 = MagicMock()
    kernel32 = MagicMock()
    advapi32.GetNamedSecurityInfoW.return_value = 5  # ERROR_ACCESS_DENIED
    with pytest.raises(OSError, match="error 5"):
        permissions._windows_owner_sid(advapi32, kernel32, tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="needs the real Win32 security API")
def test_windows_owner_sid_reads_real_sid(tmp_path: Path) -> None:
    sid = permissions.windows_owner_sid(tmp_path)
    assert sid is not None and sid.startswith("S-1-")


@pytest.mark.skipif(os.name != "nt", reason="needs the real icacls")
def test_what_was_granted_to_everybody_is_taken_away_on_windows(tmp_path: Path) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    file = folder / "secret.bin"
    file.write_bytes(b"data")
    permissions._run("icacls.exe", str(folder), "/grant", "*S-1-1-0:(OI)(CI)(R)", "*S-1-5-32-545:(OI)(CI)(R)")
    permissions._run("icacls.exe", str(file), "/grant", "*S-1-1-0:(R)", "*S-1-5-32-545:(R)")

    restrict_dir(folder)
    restrict_file(file)

    for path in (folder, file):
        saved = tmp_path / f"{path.name}.acl"
        permissions._run("icacls.exe", str(path), "/save", str(saved))
        listed = saved.read_text(encoding="utf-16-le")  # icacls writes no byte order mark
        assert ";WD)" not in listed and ";BU)" not in listed
    assert file.read_bytes() == b"data"


def test_a_grant_to_everybody_that_cannot_be_removed_does_not_stop_the_till(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def run(tool: str, *arguments: str) -> str:
        if "/remove:g" in arguments:
            raise OSError("icacls failed")
        return ""

    monkeypatch.setattr(permissions, "_run", run)
    monkeypatch.setattr(permissions, "_windows_account", lambda: "S-1-5-21-1-2-3-1001")
    permissions._apply_windows_acl(tmp_path, "(F)")
    assert "may still have access" in caplog.text


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_a_link_is_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "somebody.txt"
    target.write_text("x")
    os.chmod(target, 0o644)
    link = tmp_path / "till.key"
    link.symlink_to(target)
    with pytest.raises(OSError, match="is a link"):
        restrict_file(link)
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_a_directory_link_is_not_followed(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    target = tmp_path / "somebody"
    target.mkdir()
    os.chmod(target, 0o755)
    link = tmp_path / "till-link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(OSError, match="is a link"):
        restrict_dir(link)
    assert stat.S_IMODE(target.stat().st_mode) == 0o755

    with caplog.at_level("WARNING"):
        try_to_restrict(link)
    assert "is a link" in caplog.text
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


def test_a_junction_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "junction-target"
    target.mkdir()
    if os.name != "nt":
        os.chmod(target, 0o755)
    monkeypatch.setattr(Path, "is_junction", lambda self: self == target)
    with pytest.raises(OSError, match="is a link"):
        restrict_dir(target)
    with caplog.at_level("WARNING"):
        try_to_restrict(target)
    assert "is a link" in caplog.text
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o755


def refuse(path: Path) -> None:
    raise OSError("this disk cannot hold permissions")


def test_a_key_that_cannot_be_made_private_is_not_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keys, "restrict_file", refuse)
    with pytest.raises(OSError):
        create_key(tmp_path / "till.key")
    assert not (tmp_path / "till.key").exists()


def test_restore_key_restricts_before_writing_and_reopens_database(
    tmp_path: Path, store: Store, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    store.db.close()
    key_path = tmp_path / "till.key"
    recovery = recovery_text(key)
    key_path.unlink()

    sizes_at_restrict: list[int] = []
    real_restrict = keys.restrict_file

    def track_restrict(path: Path) -> None:
        sizes_at_restrict.append(path.stat().st_size)
        real_restrict(path)

    monkeypatch.setattr(keys, "restrict_file", track_restrict)

    restored = restore_key(key_path, recovery)

    assert restored == key
    assert sizes_at_restrict == [0]
    assert read_key(key_path) == key
    if os.name != "nt":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600

    reopened = connect(tmp_path / "till.db", read_key(key_path))
    try:
        assert reopened.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
    finally:
        reopened.close()


def test_restore_key_applies_windows_acls_before_writing(tmp_path: Path, windows_tools: list[list[str]]) -> None:
    key = bytes(range(32))
    key_path = tmp_path / "till.key"

    restored = restore_key(key_path, recovery_text(key))

    assert restored == key
    assert read_key(key_path) == key
    who = ("*S-1-5-21-1-2-3-1001", "*S-1-5-18", "*S-1-5-32-544")
    assert windows_tools == [
        [str(key_path), "/inheritance:r", "/grant:r", *(f"{account}:(F)" for account in who)],
        [str(key_path), "/remove:g", "*S-1-1-0", "*S-1-5-11", "*S-1-5-32-545"],
    ]


def test_restore_key_refuses_to_overwrite_existing_file(tmp_path: Path, key: bytes) -> None:
    key_path = tmp_path / "till.key"
    other = bytes(range(32))
    with pytest.raises(FileExistsError):
        restore_key(key_path, recovery_text(other))
    assert read_key(key_path) == key


def test_restore_key_unlinks_file_when_restrict_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key_path = tmp_path / "till.key"
    monkeypatch.setattr(keys, "restrict_file", refuse)
    with pytest.raises(OSError):
        restore_key(key_path, recovery_text(bytes(range(32))))
    assert not key_path.exists()


@pytest.mark.parametrize("bad_text", ["", "not-hex", "AA BB CC", "00" * 31, "00" * 33])
def test_restore_key_rejects_invalid_recovery_text(tmp_path: Path, bad_text: str) -> None:
    key_path = tmp_path / "till.key"
    with pytest.raises(ValueError):
        restore_key(key_path, bad_text)
    assert not key_path.exists()


def test_a_backup_to_a_disk_without_permissions_is_still_made(
    tmp_path: Path, store: Store, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(permissions, "restrict_file", refuse)
    backup(store.db, tmp_path / "copy.db", key)
    connect(tmp_path / "copy.db", key).close()


def test_backup_fsyncs_before_rename_and_syncs_parent_folder(
    tmp_path: Path, store: Store, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.data import database

    destination = tmp_path / "copy.db"
    events: list[tuple[str, object]] = []
    real_fsync = os.fsync
    real_replace = Path.replace
    real_sync_folder = database.sync_folder

    def track_fsync(fd: int) -> None:
        events.append(("fsync", fd))
        real_fsync(fd)

    def track_replace(self: Path, target: Path) -> Path:
        if target == destination:
            events.append(("replace", target))
        return real_replace(self, target)

    def track_sync_folder(folder: Path) -> None:
        events.append(("sync_folder", folder))
        real_sync_folder(folder)

    monkeypatch.setattr(os, "fsync", track_fsync)
    monkeypatch.setattr(Path, "replace", track_replace)
    monkeypatch.setattr(database, "sync_folder", track_sync_folder)

    backup(store.db, destination, key)

    replace_index = events.index(("replace", destination))
    sync_folder_index = events.index(("sync_folder", destination.parent))
    assert any(kind == "fsync" for kind, _ in events[:replace_index])
    assert sync_folder_index > replace_index
    if os.name != "nt":
        assert any(kind == "fsync" for kind, _ in events[sync_folder_index + 1 :])


@pytest.mark.skipif(os.name == "nt", reason="folders are not synced on Windows")
def test_a_folder_that_cannot_be_synced_does_not_fail_a_finished_backup(
    tmp_path: Path, store: Store, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.fsync

    def fsync(handle: int) -> None:
        if stat.S_ISDIR(os.fstat(handle).st_mode):
            raise OSError(errno.EINVAL, "Invalid argument")
        real(handle)

    monkeypatch.setattr(os, "fsync", fsync)
    backup(store.db, tmp_path / "copy.db", key)
    connect(tmp_path / "copy.db", key).close()


def test_backup_rejects_foreign_key_violations(tmp_path: Path, store: Store, key: bytes) -> None:
    store.db.execute("PRAGMA foreign_keys = OFF")
    store.db.execute(
        "INSERT INTO stock_movement (product_key, at, kind, quantity)"
        " VALUES ('no-such-product', '2026-01-01T00:00:00+00:00', 'received', 1000)"
    )
    store.db.execute("PRAGMA foreign_keys = ON")
    destination = tmp_path / "broken.db"
    with pytest.raises(RuntimeError, match="foreign key"):
        backup(store.db, destination, key)
    assert not destination.exists()
    assert not list(tmp_path.glob("*.partial-*"))


def test_tax_settings_are_kept_and_a_full_return_reverses_every_cent(store: Store) -> None:
    settings = TaxSettings(True, False, (TaxRate("standard", "Standard", 725),), "standard")
    store.put_tax_settings(settings)
    assert store.tax_settings() == settings
    sale = Sale(tax=settings)
    sale.add(SOAP, 3000)  # 17.97 plus 1.30 tax
    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("t1", "Alex", sale)
    for request in ("r1", "r2", "r3"):
        refund(store, request, number, [1000])
    assert store.db.execute("SELECT sum(amount), sum(tax) FROM refund_line").fetchone() == (1927, 130)


def test_a_tax_rate_in_use_cannot_be_removed(store: Store) -> None:
    store.put_tax_settings(TaxSettings(True, False, (TaxRate("low", "Low", 500),), ""))
    store.put_product(replace(SOAP, tax="low"))
    with pytest.raises(ValueError):
        store.put_tax_settings(TaxSettings(True, False, (), ""))


def debit_sale(store: Store, price: int, count: int = 1) -> int:
    sale = Sale(cash_step=5)
    sale.add(replace(SOAP, price=price), count * 1000)
    sale.pay_exact("Debit", sale.total)
    return store.save_sale(f"d{price}-{count}", "Alex", sale)


def test_a_card_refund_is_not_rounded(store: Store) -> None:
    number = debit_sale(store, 597)
    back = refund(store, "r1", number, [1000])
    assert (back.cash, back.other) == (0, (Back("Debit", 597, 0, 597),))


def test_cash_instead_of_a_card_is_rounded(store: Store) -> None:
    number = debit_sale(store, 597)
    back = refund(store, "r1", number, [1000], cash_instead_of_card=True)
    assert (back.cash, back.other) == (595, ())


def test_returning_one_at_a_time_never_pays_out_more_than_was_taken(store: Store) -> None:
    sale = Sale(cash_step=5)
    sale.add(replace(SOAP, price=33), 4000)  # 1.32, taken as 1.30
    sale.pay_cash(130)
    number = store.save_sale("c1", "Alex", sale)
    paid = [refund(store, f"r{i}", number, [1000]).cash for i in range(4)]
    assert sum(paid) == 130 and all(amount in (30, 35) for amount in paid)


def test_a_refund_that_changed_since_it_was_shown_is_not_saved(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    shown = store.quotes(number, [1000, 0])[0]
    refund(store, "r1", number, [1000, 0])  # the voucher must now come back with the next loaf
    with pytest.raises(RefundChanged):
        store.save_refund("r2", number, "Alex", "returned", shown)
    assert store.db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1


def test_a_free_item_can_be_returned_to_stock(store: Store) -> None:
    sale = Sale()
    sale.add(replace(BREAD, price=0))
    sale.add(SOAP)
    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("c1", "Alex", sale)
    refund(store, "r1", number, [1000, 0], restock=frozenset({0}))
    assert store.stock("bread") == 8000


def test_a_product_cannot_name_a_missing_tax_rate(store: Store) -> None:
    with pytest.raises(ValueError):
        store.put_product(replace(SOAP, tax="gone"))


def test_a_locked_database_is_not_called_a_wrong_key(tmp_path: Path, store: Store, key: bytes) -> None:
    store.db.execute("PRAGMA locking_mode = EXCLUSIVE")
    store.db.execute("BEGIN EXCLUSIVE")
    with pytest.raises(sqlcipher.OperationalError, match="locked"):
        connect(tmp_path / "till.db", key)


def test_the_cash_shown_is_the_cash_handed_over(store: Store) -> None:
    sale = Sale(cash_step=5)
    sale.add(replace(SOAP, price=33), 4000)
    sale.pay_cash(130)
    number = store.save_sale("c1", "Alex", sale)
    for index in range(4):
        shown = store.quotes(number, [1000])[0]
        back = store.save_refund(f"r{index}", number, "Alex", "returned", shown)
        assert back == shown.handover
        assert store.save_refund(f"r{index}", number, "Alex", "returned", shown) == back


def test_goods_already_returned_by_someone_else_say_the_sale_changed(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    shown = store.quotes(number, [0, 1000])[0]
    refund(store, "r1", number, [0, 1000])
    with pytest.raises(RefundChanged):
        store.save_refund("r2", number, "Alex", "returned", shown)


def test_two_debit_cards_are_listed_separately(store: Store) -> None:
    sale = Sale()
    sale.add(replace(SOAP, price=1000))
    sale.pay_exact("Debit", 500)
    sale.pay_exact("Debit", 500)
    number = store.save_sale("c1", "Alex", sale)
    assert refund(store, "r1", number, [1000]).other == (Back("Debit", 500, 0, 500), Back("Debit", 500, 1, 500))


def test_the_till_keeps_saving_after_a_failed_backup(tmp_path: Path, store: Store, key: bytes) -> None:
    cursor = store.db.execute("SELECT key FROM product")
    cursor.fetchone()
    store.db.execute("BEGIN")
    backup(store.db, tmp_path / "during.db", key)
    store.db.execute("ROLLBACK")
    with pytest.raises(FileNotFoundError):
        backup(store.db, tmp_path / "no-such-folder" / "copy.db", key)
    store.put_product(SOAP)
    store.save_sale("c9", "Alex", paid_sale())
    backup(store.db, tmp_path / "after.db", key)
    assert not list(tmp_path.glob("*.partial-*"))


@pytest.mark.skipif(os.name == "nt", reason="Windows will not rename a database that is open")
def test_a_missing_database_is_not_backed_up_as_empty(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    backup(store.db, tmp_path / "copy.db", key)
    good = (tmp_path / "copy.db").read_bytes()
    (tmp_path / "till.db").rename(tmp_path / "moved.db")
    with pytest.raises(sqlcipher.OperationalError):
        backup(store.db, tmp_path / "copy.db", key, replace=True)
    assert (tmp_path / "copy.db").read_bytes() == good and not (tmp_path / "till.db").exists()


def test_products_can_be_loaded_by_key_and_uncounted_items_skip_stock(store: Store) -> None:
    honey = Product("honey", "Honey", 950, "Food", stock=3000)
    store.put_product(honey)
    # Turn bread off counting after it already has stock movements; its stock must read back as None.
    store.put_product(replace(BREAD, stock=None))

    assert [p.key for p in store.products()] == ["bread", "soap", "honey"]
    assert [p.stock for p in store.products()] == [None, None, 3000]
    assert store.products([]) == []

    subset = store.products(["honey", "bread", "honey", "missing"])
    assert [(p.key, p.stock) for p in subset] == [("bread", None), ("honey", 3000)]


def test_stock_queries_use_the_covering_index(store: Store) -> None:
    products_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.eligible,"
            " p.tax, p.hidden, CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END FROM product p ORDER BY p.rowid"
        ).fetchall()
    )
    filtered_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.eligible,"
            " p.tax, p.hidden, CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END FROM product p WHERE p.key IN (?) ORDER BY p.rowid",
            ("bread",),
        ).fetchall()
    )
    stock_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
            ("bread",),
        ).fetchall()
    )
    assert "USING COVERING INDEX stock_by_product" in products_plan
    assert "USING COVERING INDEX stock_by_product" in filtered_plan
    assert "USING COVERING INDEX stock_by_product" in stock_plan


def test_reversals_are_recorded_once_and_never_changed(tmp_path: Path, store: Store, key: bytes) -> None:
    sale = Sale(cash_step=5, methods=METHODS)
    sale.add(BREAD, 2000)
    sale.pay_other("Voucher", 500)
    sale.pay_exact("Debit", 300)
    with pytest.raises(ValueError):
        store.save_reversal("v1", "c1", "Alex", "", sale)
    for _ in range(2):
        store.save_reversal("v1", "c1", "Alex", "Admin", sale)
    rows = "SELECT request, position, checkout, clerk, method, amount, authorised_by FROM payment_reversal ORDER BY id"
    expected = [
        ("v1", 0, "c1", "Alex", "Voucher", 500, "Admin"),
        ("v1", 1, "c1", "Alex", "Debit", 300, "Admin"),
    ]
    backup(store.db, tmp_path / "copy.db", key)
    copy = connect(tmp_path / "copy.db", key)
    for db in (store.db, copy):  # a backup keeps the same guard
        for change in (
            "UPDATE payment_reversal SET amount = 0",
            "DELETE FROM payment_reversal",
            "INSERT OR REPLACE INTO payment_reversal SELECT * FROM payment_reversal",
        ):
            with pytest.raises(sqlcipher.DatabaseError, match="never"):
                db.execute(change)
        assert db.execute(rows).fetchall() == expected
    copy.close()


def test_a_saved_sale_is_refunded_not_reversed(store: Store) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    with pytest.raises(ValueError, match="no payments"):
        store.save_reversal("v1", "c1", "Alex", "Admin", paid_sale())
    part = Sale()
    part.add(SOAP)
    part.pay_cash(100)
    with pytest.raises(ValueError, match="refund"):
        store.save_reversal("v1", "c1", "Alex", "Admin", part)


def test_line_discounts_snapshot_in_sqlcipher_and_reverse_discounted_net_and_tax(store: Store) -> None:
    settings = TaxSettings(True, False, (TaxRate("standard", "Standard", 1000),), "standard")
    store.put_tax_settings(settings)
    sale = Sale(tax=settings, methods=METHODS)
    sale.add(BREAD, 2000)  # 13.00 shelf, eligible=frozenset({"Voucher"})
    sale.add(SOAP)  # 5.99 shelf
    sale.set_line_discount(0, "override", 500, "Admin")  # 10.00 subtotal + 1.00 tax = 11.00 gross
    sale.set_line_discount(1, "amount", 99, "Code 777")  # 5.00 subtotal + 0.50 tax = 5.50 gross
    sale.pay_other("Voucher", 500)
    sale.pay_exact("Debit", sale.due)
    number = store.save_sale("ld1", "Alex", sale)

    # Catalogue prices are untouched
    assert {p.key: p.price for p in store.products()} == {"bread": 650, "soap": 599}

    rows = store.db.execute(
        "SELECT price, net, tax, discount_kind, discount_value, discount_cents, discount_label FROM sale_line"
        " WHERE sale_id = ? ORDER BY position",
        (number,),
    ).fetchall()
    assert rows == [
        (650, 1100, 100, "override", 500, 300, "Admin"),
        (599, 550, 50, "amount", 99, 99, "Discount code"),  # the code is not kept
    ]

    # Partial then full return reverses exact discounted net and tax
    first = refund(store, "ldr1", number, [1000, 0])
    assert (first.vouchers, first.other) == (0, (Back("Debit", 550, 1, 1150),))
    second = refund(store, "ldr2", number, [1000, 1000])
    assert (second.vouchers, second.other) == (1, (Back("Debit", 600, 1, 1150),))
    assert store.db.execute("SELECT sum(amount), sum(tax) FROM refund_line").fetchone() == (1650, 150)


def event(
    store: Store, request: str, kind: str, cents: int, reason: str = "Safe drop", by: str = ""
) -> CashDrawerEvent:
    return store.save_drawer_event(request, kind, cents, "Alex", reason, by)[0]


def test_drawer_events_validate_amounts_and_reasons(store: Store) -> None:
    opened = event(store, "a", "no_sale", 0, "  Make   change  ", "Admin")
    assert (opened.kind, opened.amount, opened.clerk, opened.reason, opened.authorised_by) == (
        "no_sale", 0, "Alex", "Make change", "Admin"
    )  # fmt: skip
    assert event(store, "b", "float_top_up", 5000).amount == 5000
    assert event(store, "c", "cash_drop", MAX_DRAWER_CASH).amount == -MAX_DRAWER_CASH
    day = store.day_totals()
    assert (day.top_ups, day.drops, day.events) == (5000, MAX_DRAWER_CASH, 3)

    for kind, cents, reason, problem in (
        ("no_sale", 0, "   ", "reason"),
        ("no_sale", 100, "Mistake", "moves no money"),
        ("cash_drop", 0, "x", "positive"),
        ("float_top_up", -500, "x", "positive"),
        ("cash_drop", MAX_DRAWER_CASH + 1, "x", "more than"),
        ("cash_drop", 10**30, "x", "more than"),
        ("cash_drop", 12.5, "x", "whole cents"),
        ("cash_drop", True, "x", "whole cents"),
        ("payout", 500, "x", "unknown"),
    ):
        with pytest.raises(ValueError, match=problem):
            event(store, "bad", kind, cents, reason)  # type: ignore[arg-type]


def test_a_drawer_event_is_recorded_once_and_never_changed(store: Store) -> None:
    first, new = store.save_drawer_event("a", "cash_drop", 500, "Alex", "Safe drop", "Admin")
    again, repeated = store.save_drawer_event("a", "cash_drop", 500, "Alex", "Safe drop", "Admin")
    assert (new, repeated) == (True, False) and again == first
    with pytest.raises(ValueError, match="something else"):
        store.save_drawer_event("a", "cash_drop", 900, "Alex", "Safe drop", "Admin")
    columns = "(id, request, at, kind, amount, clerk, reason, authorised_by)"
    for statement in (
        "UPDATE cash_drawer_event SET amount = -1",
        "DELETE FROM cash_drawer_event",
        f"REPLACE INTO cash_drawer_event {columns} VALUES (1, 'z', '', 'no_sale', 0, 'x', 'y', '')",
        f"INSERT OR REPLACE INTO cash_drawer_event {columns} VALUES (9, 'a', '', 'no_sale', 0, 'x', 'y', '')",
    ):
        with pytest.raises(sqlcipher.DatabaseError, match="never"):
            store.db.execute(statement)
    assert store.db.execute("SELECT id, amount FROM cash_drawer_event").fetchall() == [(1, -500)]


def test_a_day_runs_from_one_close_to_the_next_whatever_the_clock_says(store: Store) -> None:
    store.clock = lambda: "2026-01-02T10:00:00+00:00"  # one second for everything
    event(store, "float", "float_top_up", 5000)
    sale = Sale(cash_step=5)
    sale.add(SOAP)
    sale.pay_cash(2000)  # 5.99 is 6.00 in cash, and 14.00 change
    first = store.save_sale("first", "Alex", sale)
    day = store.day_totals()
    assert (day.since, day.opening_float, day.cash_sales, day.top_ups, day.events) == ("", 0, 600, 5000, 1)

    closed = store.close_day("Admin", day, 5600, 5550)
    assert (closed.closed_by, closed.difference) == ("Admin", -50)
    day = store.day_totals()
    assert day.since == closed.at and day.opening_float == 5550  # what was counted is still in the drawer
    assert (day.sales_by_method, day.refunds_by_method, day.top_ups, day.drops, day.events) == ((), (), 0, 0, 0)

    # The same second as the close, then a clock set back: each is counted once, and in this day.
    store.save_sale("second", "Alex", paid_sale())
    store.clock = lambda: "2020-01-01T00:00:00+00:00"
    event(store, "drop", "cash_drop", 700)
    refund(store, "r", first, [1000])
    day = store.day_totals()
    assert day.sales_by_method == (("Voucher", 500), ("Cash", 1400)) and (day.cash_refunds, day.drops) == (600, 700)

    # Closing again at once closes an empty day and loses nothing.
    store.close_day("Admin", day, 0, 4000)
    store.close_day("Admin", store.day_totals(), 4000, 4000)
    assert store.day_totals().opening_float == 4000 and store.day_totals().sales_by_method == ()


def test_a_day_is_closed_only_as_it_was_shown_and_never_changed(store: Store) -> None:
    shown = store.day_totals()
    store.save_sale("c", "Alex", paid_sale())
    with pytest.raises(ValueError, match="count again"):
        store.close_day("Admin", shown, 0, 0)
    with pytest.raises(ValueError, match="negative"):
        store.close_day("Admin", store.day_totals(), 0, -1)
    with pytest.raises(ValueError, match="admin"):
        store.close_day("", store.day_totals(), 0, 0)
    part_paid = Sale(lines=paid_sale().lines)
    part_paid.pay_cash(100)
    store.save_pending("p", "Alex", part_paid)
    with pytest.raises(ValueError, match="not finished"):
        store.close_day("Admin", store.day_totals(), 0, 0)
    store.save_reversal("r", "p", "Alex", "Admin", part_paid)
    store.close_day("Admin", store.day_totals(), 0, 0)
    columns = "id, at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops, expected, counted"
    for statement in (
        "UPDATE day_close SET counted = 1",
        "DELETE FROM day_close",
        f"REPLACE INTO day_close ({columns}, last_sale, last_refund, last_event) VALUES (1, '', 'x'{', 0' * 10})",
    ):
        with pytest.raises(sqlcipher.DatabaseError, match="never"):
            store.db.execute(statement)


def test_the_day_shows_refunds_by_the_way_they_were_given_back(store: Store) -> None:
    sale = Sale(methods=METHODS)
    sale.add(BREAD)
    sale.add(SOAP)
    sale.pay_other("Voucher", 500)
    sale.start_card("Debit", 300)
    sale.settle_card(True)
    sale.pay_cash(sale.cash_due)
    number = store.save_sale("c", "Alex", sale)
    sold = dict(store.day_totals().sales_by_method)
    assert sold["Voucher"] == 500 and sold["Debit"] == 300 and sum(sold.values()) == sale.total
    refund(store, "r", number, [1000, 1000])
    day = store.day_totals()
    assert dict(day.refunds_by_method) == sold and day.cash_refunds == day.cash_sales


def drawer_till(store: Store, drawer: CashDrawer | None = None) -> Till:
    store.put_people([Person("Admin", admin=True, passcode=hash_passcode("4321")), Person("Alex")])
    return Till(store, drawer=drawer)


def test_the_till_checks_the_passcode_for_each_drawer_event(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    pulses: list[int] = []
    recorded: list[int] = []
    save = store.save_drawer_event

    def saving(*event: Any) -> tuple[CashDrawerEvent, bool]:
        saved = save(*event)
        recorded.append(store.day_totals().events)
        return saved

    class RecordingDrawer:
        @property
        def connected(self) -> bool:
            return True

        def status(self) -> DeviceStatus:
            return DeviceStatus("Cash drawer", connected=True, simulated=False)

        def open(self) -> None:
            pulses.append(len(recorded))

    monkeypatch.setattr(store, "save_drawer_event", saving)
    till = drawer_till(store, RecordingDrawer())
    assert till.drawer_passcode  # until the owner switches it off
    for code in ("", "0000"):
        saved, attempt, _ = till.record_drawer_event("a", "cash_drop", 1000, "Alex", "Safe drop", code, 100.0)
        assert saved is None and attempt.person is None
    with pytest.raises(ValueError, match="not a clerk"):
        till.record_drawer_event("a", "cash_drop", 1000, "Nobody", "Safe drop", "4321", 100.0)
    assert pulses == [] and store.day_totals().events == 0

    saved, _, problem = till.record_drawer_event("a", "cash_drop", 1000, "Alex", "Safe drop", "4321", 101.0)
    assert saved and (saved.amount, saved.authorised_by, problem) == (-1000, "Admin", "")
    assert pulses == [1]  # recorded before the drawer opened
    till.record_drawer_event("a", "cash_drop", 1000, "Alex", "Safe drop", "4321", 102.0)
    assert pulses == [1] and till.day_totals().drops == 1000  # a repeat neither records nor opens again

    # Switching the passcode off needs it too.
    assert till.set_drawer_passcode(False, "0000", 103.0)[0].person is None
    assert till.drawer_passcode and store.drawer_passcode()
    assert till.set_drawer_passcode(False, "4321", 104.0)[0].person
    assert not store.drawer_passcode()
    saved, _, _ = till.record_drawer_event("b", "no_sale", 0, "Alex", "Make change", "", 105.0)
    assert saved and saved.authorised_by == ""


def test_a_drawer_event_that_is_not_saved_opens_nothing_and_a_fault_keeps_the_record(store: Store) -> None:
    calls: list[str] = []

    class StuckDrawer:
        @property
        def connected(self) -> bool:
            return True

        def status(self) -> DeviceStatus:
            return DeviceStatus("Cash drawer", connected=True, simulated=False)

        def open(self) -> None:
            calls.append("pulse")
            raise OSError("cable unplugged")

    till = drawer_till(store, StuckDrawer())
    store.db.execute(
        "CREATE TRIGGER fail BEFORE INSERT ON cash_drawer_event BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    with pytest.raises(SaveFailed, match=r"The disk is full\."):
        till.record_drawer_event("a", "no_sale", 0, "Alex", "Check drawer", "4321", 1.0)
    assert calls == []
    store.db.execute("DROP TRIGGER fail")
    saved, _, problem = till.record_drawer_event("a", "no_sale", 0, "Alex", "Check drawer", "4321", 2.0)
    assert saved and "unplugged" in problem and calls == ["pulse"]
    assert store.day_totals().events == 1


def test_the_days_totals_are_read_only_after_a_write(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    till = drawer_till(store)
    reads: list[int] = []
    real = store.day_totals
    monkeypatch.setattr(store, "day_totals", lambda: reads.append(1) or real())
    for _ in range(20):
        till.day_totals()
    assert reads == []
    till.complete("c", "Alex", paid_sale())
    assert till.day_totals().cash_sales == till.day_totals().cash_sales > 0 and len(reads) == 1


def full_basket() -> Sale:
    """One of everything that a line can carry."""
    settings = TaxSettings(True, False, (TaxRate("std", "Standard", 1000),), "std")
    cheese = Product("cheese", "Cheese", 1899, "Food", weighed=True, unit="kg")
    sale = Sale(tax=settings, methods=METHODS)
    sale.add(BREAD, 2000)
    sale.set_line_discount(0, "percent", 1000, "Code 555")
    sale.add_weighed(cheese, 400, 50, "manual", typed_weight=True)
    sale.set_line_discount(1, "override", 1500, "Admin")
    sale.add_custom(450, "Delivery", "none")
    sale.set_line_discount(2, "amount", 100, "Admin")
    sale.set_discount(Discount("Code 777", amount=50))
    return sale


def test_a_parked_basket_keeps_everything_and_touches_no_ledger(store: Store) -> None:
    sale = full_basket()
    cart = store.park_cart("Alex", sale, "c1")
    assert cart == store.parked_carts()[0] and cart.checkout == "c1"
    assert [replace(line.product, stock=0) for line in cart.lines] == [
        replace(line.product, stock=0) for line in sale.lines
    ]
    assert [replace(line, product=BREAD, tare_weight=0, tare_source="") for line in cart.lines] == [
        replace(line, product=BREAD, tare_weight=0, tare_source="") for line in sale.lines
    ]
    assert (cart.lines[1].gross_weight, cart.lines[1].tare_weight, cart.lines[1].tare_source) == (400, 50, "manual")
    assert (cart.total, cart.sale.tax_total, cart.discount) == (sale.total, sale.tax_total, sale.discount)
    assert cart.item_count == 4  # two loaves, one weighed, one custom amount
    for table in ("sale", "payment"):
        assert store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert store.stock("bread") == 8000
    store.update_parked_note(cart.id, "Red hat")
    assert store.parked_carts()[0].note == "Red hat"
    store.discard_parked_cart(cart.id)
    assert store.parked_carts() == [] and store.db.execute("SELECT count(*) FROM parked_line").fetchone()[0] == 0
    assert store.save_sale("c9", "Alex", paid_sale()) == 1  # hold numbers use up no receipt numbers


def test_a_resumed_basket_stays_saved_until_its_sale_is(store: Store) -> None:
    first = store.park_cart("Alex", full_basket(), "c1")
    store.update_parked_note(first.id, "Red hat")
    cart, held = store.resume_cart(first.id)
    assert held is None and not cart.resumed
    assert [(c.id, c.resumed) for c in store.parked_carts()] == [(first.id, True)]

    # Held again it keeps its number and note, with the lines it has now.
    again = store.park_cart("Sam", paid := Sale(lines=[*cart.lines[:1]]), "c1", first.id)
    assert (again.id, again.note, again.clerk, len(again.lines), again.resumed) == (1, "Red hat", "Sam", 1, False)

    store.resume_cart(first.id)
    paid.pay_cash(paid.total)
    store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(sqlcipher.DatabaseError):
        store.save_sale("c1", "Sam", paid, first.id)
    assert len(store.parked_carts()) == 1
    store.db.execute("DROP TRIGGER fail")
    store.save_sale("c1", "Sam", paid, first.id)
    assert store.parked_carts() == []


def test_a_failed_resume_leaves_both_baskets_alone(store: Store) -> None:
    store.park_cart("Alex", full_basket(), "c1")
    store.db.execute(
        "CREATE TRIGGER fail BEFORE UPDATE OF resumed ON parked_cart BEGIN SELECT RAISE(ABORT, 'disk'); END"
    )
    with pytest.raises(sqlcipher.DatabaseError):
        store.resume_cart(1, ("Alex", full_basket(), "c2", None))
    with pytest.raises(ValueError, match="no longer there"):
        store.resume_cart(99, ("Alex", full_basket(), "c2", None))
    assert [cart.checkout for cart in store.parked_carts()] == ["c1"]


def test_empty_and_paid_baskets_cannot_be_parked(store: Store) -> None:
    with pytest.raises(ValueError, match="empty"):
        store.park_cart("Alex", Sale(), "c1")
    partial = Sale(methods=METHODS)
    partial.add(BREAD, 2000)
    partial.pay_other("Voucher", 500)
    pending = Sale(methods=METHODS)
    pending.add(BREAD)
    pending.start_card("Debit", 650)
    for sale in (partial, pending):
        with pytest.raises(ValueError, match="payment"):
            store.park_cart("Alex", sale, "c1")
    assert store.parked_carts() == []


def test_the_database_connection_belongs_to_one_thread(store: Store) -> None:
    problems: list[Exception] = []

    def use() -> None:
        try:
            store.parked_carts()
        except sqlcipher.ProgrammingError as error:
            problems.append(error)

    thread = Thread(target=use)
    thread.start()
    thread.join()
    assert problems


def test_another_clerk_needs_the_admin_for_what_an_admin_allowed(store: Store) -> None:
    till = drawer_till(store)
    till.put_code("555", Discount("Code 555", points=1000))
    till.put_code("777", Discount("Code 777", amount=50))
    till.park("Alex", full_basket(), "c1")
    assert not till.resume_needs_admin(1, "Alex") and till.resume_needs_admin(1, "Sam")
    for code in ("", "0000"):
        resumed, attempt, _ = till.resume(1, "Sam", None, code, 1.0)
        assert resumed is None and attempt.person is None and not store.parked_carts()[0].resumed
    till.put_code("555", Discount("Code 555", points=500))  # changed since
    till.put_code("777", None)  # and removed
    resumed, _, _ = till.resume(1, "Sam", None, "4321", 2.0)
    assert resumed and resumed.gone == ("Code 555 on Bread", "Code 777 on the sale")
    assert [line.discount_kind for line in resumed.cart.lines] == ["", "override", "amount"]
    assert resumed.cart.discount is None and till.parked == []


def test_import_products_commits_atomically_with_opening_stock_and_codes(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    before_lines = store.db.execute(
        "SELECT name, price FROM sale_line WHERE sale_id = ? ORDER BY position", (number,)
    ).fetchall()
    batch = [
        Product("muffin", "Muffin", 350, "Food", stock=15000, barcode="5001", code="M1"),
        replace(BREAD, price=700, barcode="5002", code="B1"),
        replace(SOAP, stock=4000, barcode="5003"),
    ]
    added, updated = store.import_products(batch, add_only=False)
    assert (added, updated) == (1, 2)
    by_key = {p.key: p for p in store.products()}
    assert by_key["muffin"].stock == 15000 and by_key["muffin"].barcode == "5001" and by_key["muffin"].code == "M1"
    assert by_key["bread"].price == 700 and by_key["bread"].barcode == "5002"
    assert by_key["soap"].stock == 4000
    # Past sale_line snapshots are never modified by catalog imports.
    after_lines = store.db.execute(
        "SELECT name, price FROM sale_line WHERE sale_id = ? ORDER BY position", (number,)
    ).fetchall()
    assert after_lines == before_lines


def test_failed_import_rolls_back_all_products_and_stock_movements(store: Store) -> None:
    before_products = store.products()
    before_moves = store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0]

    # Unknown tax rate on second row rolls back first row too.
    with pytest.raises(ValueError, match="no tax rate"):
        store.import_products(
            [
                Product("good", "Good item", 200, "Food", stock=10000),
                Product("bad", "Bad item", 300, "Food", tax="unknown-rate"),
            ]
        )
    assert store.products() == before_products
    assert store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0] == before_moves

    # add_only conflict on second row rolls back first row too.
    with pytest.raises(ValueError, match="already exists"):
        store.import_products(
            [
                Product("new-item", "New item", 250, "Food", stock=5000),
                replace(SOAP, price=999),
            ],
            add_only=True,
        )
    assert store.products() == before_products
    assert store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0] == before_moves


def test_an_import_corrects_stock_only_where_the_file_counts_it(store: Store) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    left = store.stock("bread")
    store.import_products([replace(BREAD, price=700)])  # its stock here is from before the sale
    assert store.stock("bread") == left
    store.import_products([replace(BREAD, stock=20000)], {"bread": 20000})
    assert store.stock("bread") == 20000
    last = store.db.execute("SELECT kind, quantity, note FROM stock_movement ORDER BY id DESC LIMIT 1").fetchone()
    assert last == ("corrected", 20000 - left, "CSV import")


def test_barcodes_are_unique_and_can_be_swapped_in_one_import(store: Store) -> None:
    store.import_products([replace(BREAD, barcode="1", code="A"), replace(SOAP, barcode="2", code="B")])
    store.import_products([replace(BREAD, barcode="2", code="B"), replace(SOAP, barcode="1", code="A")])
    assert {p.key: p.barcode for p in store.products(["bread", "soap"])} == {"bread": "2", "soap": "1"}
    with pytest.raises(sqlcipher.IntegrityError):
        store.put_product(replace(SOAP, barcode="2"))


def test_a_parked_basket_keeps_barcodes_and_still_joins_the_same_product(store: Store) -> None:
    coded = replace(SOAP, barcode="501", code="S1")
    store.put_product(coded)
    sale = Sale()
    sale.add(coded)
    parked = store.park_cart("Alex", sale, "c1")
    assert (parked.lines[0].product.barcode, parked.lines[0].product.code) == ("501", "S1")
    back = parked.sale
    back.add(replace(coded, barcode="502"))  # a new barcode is still the same thing at the same price
    assert [line.quantity for line in back.lines] == [2000]


def test_refund_queries_use_the_refund_indexes(store: Store) -> None:
    lines_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT l.position, coalesce(sum(l.quantity), 0), coalesce(sum(l.amount), 0),"
            " coalesce(sum(l.tax), 0) FROM refund r JOIN refund_line l ON l.refund_id = r.id"
            " WHERE r.sale_id = ? GROUP BY l.position",
            (1,),
        ).fetchall()
    )
    methods_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT r.id, r.money_paid, m.method, m.held, m.amount, m.vouchers, m.forfeited,"
            " m.given_by, m.payment FROM refund r LEFT JOIN refund_method m ON m.refund_id = r.id"
            " WHERE r.sale_id = ? ORDER BY r.id, m.rowid",
            (1,),
        ).fetchall()
    )
    assert "USING COVERING INDEX refund_by_sale" in lines_plan
    assert "SEARCH l USING INDEX" in lines_plan and "(refund_id=?)" in lines_plan
    assert "SCAN " not in lines_plan
    assert "USING INDEX refund_by_sale" in methods_plan
    assert "USING INDEX refund_method_by_refund" in methods_plan
    assert "SCAN " not in methods_plan


def test_refund_quoting_and_saving_use_constant_read_queries(store: Store) -> None:
    settings = TaxSettings(True, False, (TaxRate("std", "Standard", 725),), "std")
    store.put_tax_settings(settings)

    small_number = store.save_sale("q-small", "Alex", paid_sale())

    products = [Product(f"item-{i}", f"Item {i}", 333 + i * 11, "Goods", eligible=EVEN[i % 2]) for i in range(10)]
    for product in products:
        store.put_product(product)
    big = Sale(cash_step=5, methods=METHODS, tax=settings)
    for product in products:
        big.add(product, 2000)
    big.pay_other("Voucher", 500)
    big.pay_cash(((big.due + 100 + 4) // 5) * 5)
    big_number = store.save_sale("q-big", "Alex", big)
    for idx in range(3):
        refund(store, f"q-prior-{idx}", big_number, [1000 if i == idx else 0 for i in range(10)])

    def trace(fn: Callable[[], object]) -> list[str]:
        statements: list[str] = []
        store.db.set_trace_callback(statements.append)
        try:
            fn()
        finally:
            store.db.set_trace_callback(None)
        return statements

    small_quote_sql = trace(lambda: store.quotes(small_number, [1000, 0]))
    big_quote_sql = trace(lambda: store.quotes(big_number, [1000 if i in (3, 4, 5, 6) else 0 for i in range(10)]))
    assert len(small_quote_sql) == 5
    assert len(big_quote_sql) == 5

    one_line_quote = store.quotes(big_number, [1000 if i == 3 else 0 for i in range(10)])[0]
    save_one_sql = trace(lambda: store.save_refund("q-save-1", big_number, "Alex", "returned", one_line_quote))
    four_line_quote = store.quotes(big_number, [1000 if i in (4, 5, 6, 7) else 0 for i in range(10)])[0]
    save_four_sql = trace(lambda: store.save_refund("q-save-4", big_number, "Alex", "returned", four_line_quote))
    one_selects = [s for s in save_one_sql if s.lstrip().upper().startswith("SELECT")]
    four_selects = [s for s in save_four_sql if s.lstrip().upper().startswith("SELECT")]
    assert len(one_selects) == 6
    assert len(four_selects) == 6


def test_multi_method_prior_refund_does_not_double_count_paid_cash(store: Store) -> None:
    sale = Sale(cash_step=5, methods=METHODS)
    sale.add(replace(BREAD, price=333), 2000)  # 6.66 voucher-eligible
    sale.add(replace(SOAP, price=333), 2000)  # 6.66 not voucher-eligible -> 13.32 total
    sale.pay_other("Voucher", 500)  # 8.32 remaining, rounded to 8.30 cash
    sale.pay_cash(830)
    number = store.save_sale("mm-1", "Alex", sale)

    # First refund returns both loaves: must return 1 voucher + 1.66 cash (rounded to 1.65),
    # writing two refund_method rows for the same refund_id.
    first = refund(store, "mm-r1", number, [2000, 0])
    assert (first.vouchers, first.cash) == (1, 165)
    assert store.db.execute("SELECT count(*) FROM refund_method").fetchone()[0] == 2

    # Subsequent partial refunds of the two soaps must sum with the first to the exact 8.30 cash taken.
    second = refund(store, "mm-r2", number, [0, 1000])
    third = refund(store, "mm-r3", number, [0, 1000])
    assert first.cash + second.cash + third.cash == 830


def test_a_refund_never_gives_back_more_than_was_paid(store: Store) -> None:
    number = debit_sale(store, 501, 3)  # $15.03 on one card
    first = refund(store, "r1", number, [1000], cash_instead_of_card=True)
    second = refund(store, "r2", number, [2000])
    assert first.cash == 500 and [back.amount for back in second.other] == [1002]

    number = store.save_sale("c2", "Alex", card_sale(503, 502))
    first = refund(store, "r3", number, [1000, 0], cash_instead_of_card=True)
    second = refund(store, "r4", number, [0, 1000])
    assert first.cash == 505  # rounded up, so there is less left for the card
    assert [back.amount for back in second.other] == [500]
    refunds = dict(store.day_totals().refunds_by_method)
    assert refunds == {"Cash": 1005, "Debit": 1502}  # what the terminal was told, not the value of the goods


def card_sale(*prices: int, cards: int = 1, cash: bool = False) -> Sale:
    sale = Sale(cash_step=5)
    for number, price in enumerate(prices):
        sale.add(Product(f"p{number}", f"Item {number}", price, "Food"))
    share = sale.total // (cards + cash)
    for _ in range(cards - (not cash)):
        sale.pay_exact("Debit", share)
    if cash:
        sale.pay_cash(sale.cash_due)
    else:
        sale.pay_exact("Debit", sale.due)
    return sale


def test_no_order_of_refunds_gives_back_more_than_was_paid(store: Store) -> None:
    chance = Random(7)
    for trial in range(60):
        prices = [chance.randint(1, 400) for _ in range(3)]
        for number in range(3):
            store.put_product(Product(f"p{number}", f"Item {number}", 100, "Food"))
        sale = card_sale(*prices, cards=chance.randint(1, 2), cash=chance.random() < 0.5)
        paid = sum(payment.applied for payment in sale.payments)
        number = store.save_sale(f"any{trial}", "Alex", sale)
        given = 0
        for step, line in enumerate(chance.sample(range(3), 3)):
            back = refund(
                store,
                f"any{trial}-{step}",
                number,
                [1000 if at == line else 0 for at in range(3)],
                cash_instead_of_card=chance.random() < 0.5,
            )
            given += back.cash + sum(part.amount for part in back.other)
            assert all(part.amount > 0 for part in back.other)
            assert given <= paid, (trial, prices)
        assert paid - given < 10, (trial, prices)  # nor much less: only what a coin cannot give


def test_a_backup_in_progress_is_private_and_a_stale_one_is_removed(
    tmp_path: Path, store: Store, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.data import database

    stale = [tmp_path / f"copy.db.partial-0011aabb{end}" for end in ("", "-journal")]
    others = [tmp_path / "copy.db.partial-notes.txt", tmp_path / "another.db.partial-0011aabb"]
    for path in (*stale, *others):
        path.write_bytes(b"x")
    modes: list[int] = []
    real = database.sqlcipher.connect

    def spy(name: str, **options: object) -> object:
        modes.extend(stat.S_IMODE(p.stat().st_mode) for p in tmp_path.glob("copy.db.partial-????????"))
        return real(name, **options)

    monkeypatch.setattr(database.sqlcipher, "connect", spy)
    mask = os.umask(0o022)
    try:
        backup(store.db, tmp_path / "copy.db", key)
    finally:
        os.umask(mask)
    assert not any(path.exists() for path in stale) and all(path.exists() for path in others)
    assert modes and (os.name == "nt" or set(modes) == {0o600})


def test_copies_left_by_an_interrupted_upgrade_are_removed(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.data import database

    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:4])
        connect(tmp_path / "till.db", key).close()
    left = tmp_path / "till.db.before-9-from-4.partial-0011aabb"  # by the version before this one
    kept = tmp_path / "till.db.before-9-from-4"
    left.write_bytes(b"x")
    kept.write_bytes(b"x")
    connect(tmp_path / "till.db", key).close()
    assert not left.exists() and kept.exists()
    assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-4").exists()


def test_migration_20_adds_favourite_columns_and_round_trips(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.data import database

    path = tmp_path / "till.db"
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:19])
        db = connect(path, key)
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('bread', 'Bread', 650, 'Food')")
        db.close()

    upgraded = Store(connect(path, key))
    try:
        loaded = {p.key: p for p in upgraded.products()}
        assert loaded["bread"].favourite is False and loaded["bread"].favourite_order == 0
        upgraded.put_product(replace(loaded["bread"], favourite=True, favourite_order=3))
        reloaded = {p.key: p for p in upgraded.products()}
        assert reloaded["bread"].favourite is True and reloaded["bread"].favourite_order == 3
    finally:
        upgraded.db.close()


def test_drawer_count_persists_with_ledger_position_and_clears_atomically_on_close(store: Store) -> None:
    assert store.drawer_count() is None
    with pytest.raises(ValueError, match="negative"):
        store.put_drawer_count(DrawerCount(-1, LedgerPosition("", 0, 0, 0, 0, 0)))

    totals = store.day_totals()
    saved = DrawerCount(15000, totals.position)
    store.put_drawer_count(saved)
    assert store.drawer_count() == saved

    updated = DrawerCount(17500, LedgerPosition("2026-01-01T00:00:00+00:00", 1, 2, 3, 4, 5))
    store.put_drawer_count(updated)
    assert store.drawer_count() == updated

    # A failed close_day must not remove the persisted count.
    store.save_sale("c1", "Alex", paid_sale())
    with pytest.raises(ValueError, match="count again"):
        store.close_day("Admin", totals, 0, 17500)
    assert store.drawer_count() == updated

    # A successful close_day deletes the persisted count in the same transaction.
    current = store.day_totals()
    store.put_drawer_count(DrawerCount(17500, current.position))
    store.close_day("Admin", current, current.cash_sales, 17500)
    assert store.drawer_count() is None


def test_checkout_reversal_leaves_a_saved_drawer_count_stale(store: Store) -> None:
    original = store.day_totals()
    saved = DrawerCount(15000, original.position)
    store.put_drawer_count(saved)
    checkout = Sale()
    checkout.add(BREAD, 2000)
    checkout.pay_cash(500)
    store.save_pending("cash-attempt", "Alex", checkout)
    store.save_reversal("cash-reversal", "cash-attempt", "Alex", "Admin", checkout)

    assert store.drawer_count() == saved
    assert store.day_totals().position != saved.position
    with pytest.raises(ValueError, match="count again"):
        store.close_day("Admin", original, 0, saved.counted)


def test_staff_discount_labels_and_partial_refunds_keep_the_allocated_cents(store: Store) -> None:
    till = Till(store)
    sale = Sale()
    sale.add(BREAD, 2000)
    sale.set_line_discount(0, "percent", 700, "Staff: Alex")
    sale.set_discount(Discount("Staff: Alex", points=300))
    assert sale.total == 1173
    sale.pay_cash(sale.total)
    number = till.complete("staff", "Alex", sale)
    assert store.db.execute("SELECT discount, discount_label FROM sale").fetchone() == (36, "Staff: Alex")
    assert store.db.execute("SELECT discount_cents, discount_label FROM sale_line").fetchone() == (91, "Staff: Alex")
    first = refund(store, "staff-refund-1", number, [1000])
    second = refund(store, "staff-refund-2", number, [1000])
    assert first.cash + second.cash == 1173


def test_staff_limit_and_parked_discounts_survive_restart(tmp_path: Path, key: bytes, store: Store) -> None:
    till = Till(store)
    assert till.staff_discount_limit == 1000
    sale = Sale()
    sale.add(BREAD)
    sale.set_line_discount(0, "percent", 900, "Staff: Alex")
    cart = till.park("Alex", sale, "held-staff")
    till.set_staff_discount_limit(500)
    till.close()

    reopened = Till(Store(connect(tmp_path / "till.db", key)))
    assert reopened.staff_discount_limit == 500
    assert not reopened.resume_needs_admin(cart.id, "Sam")
    resumed, _, _ = reopened.resume(cart.id, "Sam")
    assert resumed is not None and resumed.staff_discounts_cleared and not resumed.gone
    assert resumed.cart.total == BREAD.price
    reopened.close()


def test_pending_checkout_keeps_its_staff_discount_after_restart(tmp_path: Path, key: bytes, store: Store) -> None:
    till = Till(store)
    sale = Sale()
    sale.add(BREAD)
    sale.set_discount(Discount("Staff: Alex", points=1000))
    sale.pay_cash(200)
    till.save_pending("staff-pending", "Alex", sale)
    with pytest.raises(SaveFailed, match="unfinished checkout"):
        till.set_staff_discount_limit(0)
    till.close()

    reopened = Till(Store(connect(tmp_path / "till.db", key)))
    restored = reopened.restore_pending().sale
    assert not restored.mismatch and restored.discount == sale.discount
    assert restored.due == 385
    restored.pay_cash(restored.due)
    assert reopened.complete("staff-pending", "Alex", restored) == 1
    reopened.set_staff_discount_limit(0)
    assert reopened.complete("staff-pending", "Alex", restored) == 1
    with pytest.raises(SaveFailed, match="Staff discounts exceed the current limit"):
        reopened.complete("different-checkout", "Alex", restored)
    reopened.close()


def test_save_sale_records_non_secret_discount_code_label(store: Store) -> None:
    code_sale = Sale(methods=METHODS)
    code_sale.add(BREAD)
    code_sale.set_discount(Discount("Code 555", points=1000))
    code_sale.pay_exact("Debit", code_sale.due)
    code_id = store.save_sale("code-label", "Alex", code_sale)

    admin_sale = Sale(methods=METHODS)
    admin_sale.add(BREAD)
    admin_sale.set_discount(Discount("Admin", points=1000))
    admin_sale.pay_exact("Debit", admin_sale.due)
    admin_id = store.save_sale("admin-label", "Alex", admin_sale)

    plain_sale = paid_sale()
    plain_id = store.save_sale("plain-label", "Alex", plain_sale)

    labels = dict(
        store.db.execute(
            "SELECT id, discount_label FROM sale WHERE id IN (?, ?, ?)", (code_id, admin_id, plain_id)
        ).fetchall()
    )
    assert labels == {code_id: "Discount code", admin_id: "Admin", plain_id: ""}


def till_stopped_mid_day(tmp_path: Path, key: bytes) -> tuple[Path, Path]:
    """A backup of one sale, and the files a till leaves when its power is cut after a second."""
    live = tmp_path / "live"
    live.mkdir()
    running = Store(connect(live / "till.db", key))
    running.put_product(BREAD)
    running.put_product(SOAP)
    running.save_sale("c1", "Alex", paid_sale())
    backup(running.db, tmp_path / "backup.db", key)
    running.save_sale("c2", "Alex", paid_sale())
    stopped = tmp_path / "stopped"
    stopped.mkdir()
    for name in ("till.db", "till.db-wal", "till.db-shm"):
        shutil.copyfile(live / name, stopped / name)
    running.db.close()
    return tmp_path / "backup.db", stopped


def sales_in(path: Path, key: bytes) -> int:
    db = connect(path, key)
    try:
        return int(db.execute("SELECT count(*) FROM sale").fetchone()[0])
    finally:
        db.close()


def test_the_log_a_power_cut_leaves_keeps_its_sales(tmp_path: Path, key: bytes) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    assert sales_in(stopped / "till.db", key) == 2
    assert not list(stopped.glob("*logcheck*"))


@pytest.mark.parametrize("how", ["open", "back up"])
def test_a_log_left_beside_a_restored_backup_changes_nothing(tmp_path: Path, key: bytes, how: str) -> None:
    restored, stopped = till_stopped_mid_day(tmp_path, key)
    database, log = stopped / "till.db", stopped / "till.db-wal"
    shutil.copyfile(restored, database)
    before = database.read_bytes(), log.read_bytes()

    with pytest.raises(StaleLog, match=r"Move till\.db-wal and till\.db-shm"):
        if how == "open":
            connect(database, key)
        else:
            backup(database, tmp_path / "again.db", key)
    assert (database.read_bytes(), log.read_bytes()) == before
    assert not list(stopped.glob("*logcheck*")) and not (tmp_path / "again.db").exists()

    log.rename(tmp_path / "kept-wal")
    (stopped / "till.db-shm").unlink()
    assert sales_in(database, key) == 1


def test_a_wrong_key_beside_a_log_is_still_a_wrong_key(tmp_path: Path, key: bytes) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    database, log = stopped / "till.db", stopped / "till.db-wal"
    before = database.read_bytes(), log.read_bytes()
    with pytest.raises(WrongKey):
        connect(database, secrets.token_bytes(32))
    assert (database.read_bytes(), log.read_bytes()) == before


@pytest.mark.parametrize("upgraded_from", [7, 29])
def test_pieces_with_a_unit_sold_before_tares_are_not_taken_for_weights(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch, upgraded_from: int
) -> None:
    path = tmp_path / "old.db"
    monkeypatch.setattr(database, "MIGRATIONS", MIGRATIONS[:7])
    old = connect(path, key)
    old.execute(
        "INSERT INTO product (key, name, price, category, weighed, unit) VALUES"
        " ('herbs', 'Herbs', 300, 'Food', 0, 'bunch'), ('cheese', 'Cheese', 1899, 'Food', 1, 'kg'),"
        " ('flour', 'Flour', 500, 'Food', 0, 'kg')"
    )
    old.execute(
        "INSERT INTO sale (checkout, at, clerk, total, rounding) VALUES ('c', '2026-03-11T12:00:00+00:00', 'Alex', 1, 0)"
    )
    lines = [
        ("herbs", "bunch", 2000, 0),
        ("cheese", "kg", 1000, 0),
        ("flour", "kg", 1000, 0),
        ("herbs", "bunch", 1000, 1),
    ]
    for position, (product, unit, quantity, typed) in enumerate(lines):
        old.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,"
            " voucher_ok, tax_points, tax, tax_included) VALUES (1, ?, ?, 'x', 1, ?, ?, 1, ?, 0, 0, 0, 0)",
            (position, product, unit, quantity, typed),
        )
    old.close()
    if upgraded_from > 7:
        monkeypatch.setattr(database, "MIGRATIONS", MIGRATIONS[:upgraded_from])
        connect(path, key).close()
    monkeypatch.setattr(database, "MIGRATIONS", MIGRATIONS)
    new = connect(path, key)
    weights = [row[0] for row in new.execute("SELECT gross_weight FROM sale_line ORDER BY position")]
    # A kilogram of anything, and a typed weight, stay as they are: they may have been weighed.
    assert weights == [0, 1000, 1000, 1000]
    new.close()


def log_without_page_one(tmp_path: Path, key: bytes) -> tuple[Path, Path]:
    """A backup, and the files left by a power cut after rows were changed in place: no page 1 in the log."""
    live = tmp_path / "live"
    live.mkdir()
    db = connect(live / "till.db", key)
    db.execute("CREATE TABLE filler(a INTEGER PRIMARY KEY, x TEXT)")
    for _ in range(60):
        db.execute("INSERT INTO filler (x) VALUES (?)", ("a" * 900,))
    db.close()
    backup(live / "till.db", tmp_path / "backup.db", key)
    db = connect(live / "till.db", key)
    db.execute("UPDATE filler SET x = ? WHERE a > 20", ("b" * 900,))
    stopped = tmp_path / "stopped"
    stopped.mkdir()
    for name in ("till.db", "till.db-wal", "till.db-shm"):
        shutil.copyfile(live / name, stopped / name)
    db.close()
    log = (stopped / "till.db-wal").read_bytes()
    assert 1 not in {int.from_bytes(log[at : at + 4], "big") for at in range(32, len(log), 4096 + 24)}
    return tmp_path / "backup.db", stopped


@pytest.mark.parametrize("damaged", [False, True])
def test_a_foreign_log_of_later_pages_is_refused(tmp_path: Path, key: bytes, damaged: bool) -> None:
    restored, stopped = log_without_page_one(tmp_path, key)
    database_file, log = stopped / "till.db", stopped / "till.db-wal"
    content = bytearray(restored.read_bytes())
    if damaged:  # so that neither the file with the log nor the file alone reads cleanly
        content[3 * 4096 + 100] ^= 0xFF
    database_file.write_bytes(content)
    before = database_file.read_bytes(), log.read_bytes()

    with pytest.raises((StaleLog, DamagedLog), match="Nothing was changed") as refused:
        connect(database_file, key)
    assert isinstance(refused.value, DamagedLog if damaged else StaleLog)
    assert "till.db-wal" in str(refused.value) and "keep" in str(refused.value).lower()
    if damaged:  # the sales may only be had from the two together
        assert "copy till.db, till.db-wal" in str(refused.value) and "delete nothing" in str(refused.value)
    assert (database_file.read_bytes(), log.read_bytes()) == before


@pytest.mark.parametrize(
    "failure",
    [OSError(errno.ENOSPC, "No space left on device"), sqlcipher.OperationalError("database or disk is full")],
)
@pytest.mark.parametrize("by", ["start", "backup"])
def test_a_log_that_cannot_be_checked_for_want_of_space_changes_nothing(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch, failure: Exception, by: str
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    database_file, log = stopped / "till.db", stopped / "till.db-wal"
    before = database_file.read_bytes(), log.read_bytes()

    def full(*_: object) -> None:
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfile", full)
        with pytest.raises(UncheckedLog, match="MB free") as refused:
            if by == "start":
                connect(database_file, key)
            else:
                backup(database_file, tmp_path / "copy.db", key)
    assert "nothing was changed" in str(refused.value) and "Do not delete till.db-wal" in str(refused.value)
    assert "try again" in str(refused.value)  # true of a start and of a backup alike
    assert "till was not opened" not in str(refused.value) and "start again" not in str(refused.value)
    assert (database_file.read_bytes(), log.read_bytes()) == before
    assert not list(stopped.glob("*logcheck*"))
    assert sales_in(database_file, key) == 2


def test_a_damaged_schema_page_beside_a_log_is_not_called_a_wrong_key(tmp_path: Path, key: bytes) -> None:
    live = tmp_path / "live"
    live.mkdir()
    db = connect(live / "till.db", key)
    for number in range(100):
        db.execute(f"CREATE TABLE filler_{number} (a, b, c, d, e, f, g, h)")
    db.close()
    content = (live / "till.db").read_bytes()
    db = connect(live / "till.db", key)
    db.execute("CREATE TABLE last (a)")  # something in the log
    log = (live / "till.db-wal").read_bytes()
    db.close()
    logged = {int.from_bytes(log[at : at + 4], "big") for at in range(32, len(log), 4096 + 24)}

    def schema_unreadable(path: Path) -> bool:
        reader = sqlcipher.connect(str(path))
        try:
            reader.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
            reader.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlcipher.DatabaseError as error:
            return "malformed" in str(error)
        finally:
            reader.close()
        return False

    probe = tmp_path / "probe.db"
    for page in range(2, len(content) // 4096 + 1):
        if page not in logged:
            damaged = bytearray(content)
            damaged[(page - 1) * 4096 + 100] ^= 0xFF
            probe.write_bytes(damaged)
            if schema_unreadable(probe):
                break
    else:
        pytest.fail("no schema page outside the log")
    stopped = tmp_path / "stopped"
    stopped.mkdir()
    (stopped / "till.db").write_bytes(damaged)
    (stopped / "till.db-wal").write_bytes(log)

    with pytest.raises(DamagedLog, match="Nothing was changed"):
        connect(stopped / "till.db", key)
    assert (stopped / "till.db").read_bytes() == damaged and (stopped / "till.db-wal").read_bytes() == log


@pytest.mark.parametrize("log_left", [True, False])
def test_copies_left_by_a_killed_check_are_removed(tmp_path: Path, key: bytes, log_left: bool) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    if not log_left:  # moved aside since, or written into the database
        connect(stopped / "till.db", key).close()
        assert not (stopped / "till.db-wal").exists()
    left = stopped / "till.db.napos-logcheck-ab12_xyz"
    left.mkdir()
    (left / "till.db").write_bytes(b"a whole copy")
    assert sales_in(stopped / "till.db", key) == 2
    assert not left.exists()


@pytest.mark.parametrize(
    ("folder", "inside"),
    [
        ("till.db.check-original", "till.db"),
        ("till.db.check-20261227", "till.db"),
        ("till.db.napos-logcheck-original", "notes.txt"),
        ("till.db.napos-logcheck-ab12_xyz", "till.db.of-monday"),
    ],
)
def test_a_folder_someone_made_beside_the_database_is_kept(
    tmp_path: Path, key: bytes, folder: str, inside: str
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    made = stopped / folder
    made.mkdir()
    (made / inside).write_bytes(b"put here by a person")
    assert sales_in(stopped / "till.db", key) == 2
    assert (made / inside).read_bytes() == b"put here by a person"


def test_a_copy_that_cannot_be_removed_does_not_stop_the_till(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    left = stopped / "till.db.napos-logcheck-ab12_xyz"
    left.mkdir()
    (left / "till.db").write_bytes(b"held open by something else")
    unlink = os.unlink

    def held(path: Any, *, dir_fd: int | None = None) -> None:
        if dir_fd is not None or ".napos-logcheck-" in str(path):
            raise PermissionError(errno.EACCES, "in use")
        unlink(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", held)
        assert sales_in(stopped / "till.db", key) == 2


def test_the_log_of_a_running_till_is_not_checked_when_it_is_backed_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "till"
    till = open_trial(folder, [BREAD], TaxSettings())
    key = read_key(folder / "till.key")

    def copied_while_written(path: Path, key: bytes, with_log: bool) -> str:
        return "damaged" if with_log else "ok"

    try:
        with monkeypatch.context() as patch:
            patch.setattr(database, "_read_copy", copied_while_written)
            backup(folder / "till.db", tmp_path / "copy.db", key)
    finally:
        till.close()
    assert (tmp_path / "copy.db").exists()


@pytest.mark.parametrize("opened_before", [False, True])
def test_a_backup_is_refused_while_the_holder_may_not_have_checked_the_log(
    tmp_path: Path, key: bytes, opened_before: bool
) -> None:
    restored, stopped = till_stopped_mid_day(tmp_path, key)
    database_file, log = stopped / "till.db", stopped / "till.db-wal"
    database_file.write_bytes(restored.read_bytes())
    if opened_before:  # the file a running till marks itself with stays behind
        (stopped / "till.open").touch()
    before = database_file.read_bytes(), log.read_bytes()

    holder = FolderLock(stopped)  # a till still starting, or another backup
    try:
        with pytest.raises(TillInUse, match=r"backup was not made.*again shortly"):
            backup(database_file, tmp_path / "copy.db", key)
    finally:
        holder.release()
    assert (database_file.read_bytes(), log.read_bytes()) == before
    assert not (tmp_path / "copy.db").exists()


def test_a_till_started_while_a_backup_checks_it_says_so(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    said: list[str] = []

    def start_a_till(path: Path, key: bytes, with_log: bool) -> str:
        with pytest.raises(TillInUse) as refused:
            open_trial(stopped, [BREAD], TaxSettings())
        said.append(str(refused.value))
        return "ok"

    with monkeypatch.context() as patch:
        patch.setattr(database, "_read_copy", start_a_till)
        backup(stopped / "till.db", tmp_path / "copy.db", key)
    assert "backup is checking" in said[0] and "again shortly" in said[0]
    assert "window" not in said[0]


def test_a_backup_of_a_folder_that_cannot_be_locked_says_the_log_is_unchecked(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    before = (stopped / "till.db").read_bytes(), (stopped / "till.db-wal").read_bytes()

    def unsupported(handle: int) -> None:
        raise OSError(errno.ENOLCK, "locks are not supported here")

    with monkeypatch.context() as patch:
        patch.setattr(lock, "_lock", unsupported)
        with pytest.raises(UncheckedLog, match="backup was not made") as refused:
            backup(stopped / "till.db", tmp_path / "copy.db", key)
    assert "till.db-wal" in str(refused.value) and "locks are not supported" in str(refused.value)
    assert ((stopped / "till.db").read_bytes(), (stopped / "till.db-wal").read_bytes()) == before
    assert not (tmp_path / "copy.db").exists()


@pytest.mark.parametrize("failure", [OSError(errno.ENOSPC, "No space left on device"), TillInUse("held")])
def test_a_till_that_cannot_mark_itself_open_still_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    folder = tmp_path / "till"

    def cannot(self: FolderLock, name: str) -> None:
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(FolderLock, "mark", cannot)
        till = open_trial(folder, [BREAD], TaxSettings())
    try:  # unmarked, so a backup cannot know the log was checked
        assert (folder / "till.db-wal").stat().st_size
        with pytest.raises(TillInUse, match="again shortly"):
            backup(folder / "till.db", tmp_path / "copy.db", read_key(folder / "till.key"))
    finally:
        till.close()


def test_a_till_does_not_say_it_is_open_before_it_has_checked_its_log(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    (stopped / "till.key").write_bytes(key)
    refused: list[bool] = []

    def back_up_meanwhile(path: Path, key: bytes, with_log: bool) -> str:
        with pytest.raises(TillInUse, match="again shortly"):
            backup(path, tmp_path / "copy.db", key)
        refused.append(True)
        return "ok"

    with monkeypatch.context() as patch:
        patch.setattr(database, "_read_copy", back_up_meanwhile)
        open_trial(stopped, [BREAD], TaxSettings()).close()
    assert refused


def test_a_closed_till_stays_held_until_the_backup_has_read_it(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    real, held = database._sales_in, []

    def while_reading(connection: Any) -> int:
        if not held:  # the first count is the export reader's
            try:
                FolderLock(stopped).release()
                held.append(False)
            except TillInUse:
                held.append(lock.marked(stopped, lock.CHECKING))
        return real(connection)

    monkeypatch.setattr(database, "_sales_in", while_reading)
    backup(stopped / "till.db", tmp_path / "copy.db", key)
    assert held == [True]
    FolderLock(stopped).release()


@pytest.mark.parametrize("where", ["asking", "marking"])
def test_a_backup_that_cannot_tell_who_holds_the_till_says_it_was_not_made(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)

    def held_on(*arguments: object) -> bool:
        raise TillInUse("A till is already open")

    holder = None
    if where == "asking":
        holder = FolderLock(stopped)
        monkeypatch.setattr(database, "marked", held_on)
    else:
        monkeypatch.setattr(FolderLock, "mark", held_on)
    try:
        with pytest.raises(TillInUse, match=r"backup was not made.*running.*close the till first"):
            backup(stopped / "till.db", tmp_path / "copy.db", key)
    finally:
        if holder is not None:
            holder.release()
    FolderLock(stopped).release()


def test_an_empty_log_needs_no_check(tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    restored, stopped = till_stopped_mid_day(tmp_path, key)
    (stopped / "till.db").write_bytes(restored.read_bytes())
    (stopped / "till.db-wal").write_bytes(b"")
    (stopped / "till.db-shm").unlink()

    def checked(path: Path, key: bytes) -> None:
        raise AssertionError("an empty log was checked")

    monkeypatch.setattr(database, "_check_log", checked)
    backup(stopped / "till.db", tmp_path / "copy.db", key)
    assert (tmp_path / "copy.db").exists()


@pytest.mark.parametrize("log", ["none", "empty"])
def test_a_closed_till_is_held_while_it_is_backed_up_with_or_without_a_log(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch, log: str
) -> None:
    folder = tmp_path / "till"
    open_trial(folder, [BREAD], TaxSettings()).close()
    (folder / "till.db-wal").unlink(missing_ok=True)
    if log == "empty":
        (folder / "till.db-wal").write_bytes(b"")
    real, refused = database._sales_in, []

    def while_reading(connection: Any) -> int:
        if not refused:
            with pytest.raises(TillInUse, match="backup is checking"):
                open_trial(folder, [BREAD], TaxSettings())
            refused.append(True)
        return real(connection)

    monkeypatch.setattr(database, "_sales_in", while_reading)
    backup(folder / "till.db", tmp_path / "copy.db", read_key(folder / "till.key"))
    assert refused


@pytest.mark.parametrize("why", ["stale", "no room"])
def test_a_backup_refused_for_its_log_says_none_was_written(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    restored, stopped = till_stopped_mid_day(tmp_path, key)
    if why == "stale":
        shutil.copyfile(restored, stopped / "till.db")
    else:

        def no_room(path: Path, key: bytes, with_log: bool) -> str:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(database, "_read_copy", no_room)
    with pytest.raises(StaleLog if why == "stale" else UncheckedLog, match="No backup was written"):
        backup(stopped / "till.db", tmp_path / "copy.db", key)


def test_one_leftover_that_cannot_be_read_does_not_keep_the_others(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, stopped = till_stopped_mid_day(tmp_path, key)
    left = [stopped / f"till.db{database.CHECK}{name}" for name in ("aaaaaaaa", "bbbbbbbb")]
    for folder in left:
        folder.mkdir()
    real, failed = Path.iterdir, []

    def unreadable(path: Path) -> Any:
        if path in left and not failed:
            failed.append(path)
            raise OSError(errno.EIO, "Input/output error")
        return real(path)

    monkeypatch.setattr(Path, "iterdir", unreadable)
    database._remove_old_checks(stopped / "till.db")
    assert [folder for folder in left if folder.exists()] == failed


def test_a_till_in_use_stays_said_when_its_mark_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "till"
    folder.mkdir()

    def broken(folder: Path, name: str) -> bool:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(till_service, "marked", broken)
    holder = FolderLock(folder)
    try:
        with pytest.raises(TillInUse, match="already open"):
            open_trial(folder, [BREAD], TaxSettings())
    finally:
        holder.release()


def test_an_export_left_over_is_removed_before_an_upgrade_makes_another(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "till"
    folder.mkdir()
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:4])
        connect(folder / "till.db", key).close()
    (folder / "till.key").write_bytes(key)
    left = folder / "till.db.export.partial-0123abcd"
    left.write_bytes(b"half a copy")
    real, there = database.backup, []

    def upgrading(*arguments: Any, **options: Any) -> None:
        there.append(left.exists())
        real(*arguments, **options)

    monkeypatch.setattr(database, "backup", upgrading)
    open_trial(folder, [BREAD], TaxSettings()).close()
    assert there and not there[0]


def test_a_closed_till_with_no_log_that_cannot_be_locked_is_not_told_of_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "till"
    open_trial(folder, [BREAD], TaxSettings()).close()
    (folder / "till.db-wal").unlink(missing_ok=True)

    def unsupported(handle: int) -> None:
        raise OSError(errno.ENOLCK, "locks are not supported here")

    monkeypatch.setattr(lock, "_lock", unsupported)
    with pytest.raises(UncheckedLog, match=r"backup was not made.*locks are not supported") as refused:
        backup(folder / "till.db", tmp_path / "copy.db", read_key(folder / "till.key"))
    assert "till.db-wal" not in str(refused.value)


def test_all_sqlcipher_connections_route_through_open_encrypted() -> None:
    """Static check: every sqlcipher.connect() in src/napos/ lives in open_encrypted()."""
    root = Path(__file__).resolve().parent.parent / "src" / "napos"
    raw_connect_sites: list[tuple[str, str | None]] = []
    helper_callers: set[tuple[str, str]] = set()

    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.walk(node):
                    if not isinstance(child, ast.Call):
                        continue
                    func = child.func
                    if (
                        isinstance(func, ast.Attribute)
                        and func.attr == "connect"
                        and isinstance(func.value, ast.Name)
                        and func.value.id == "sqlcipher"
                    ):
                        raw_connect_sites.append((rel, node.name))
                    if isinstance(func, ast.Name) and func.id == "open_encrypted":
                        helper_callers.add((rel, node.name))

    assert raw_connect_sites == [("data/database.py", "open_encrypted")] * len(raw_connect_sites)
    assert len(raw_connect_sites) >= 1
    assert helper_callers >= {
        ("data/database.py", "_read_copy"),
        ("data/database.py", "connect"),
        ("data/database.py", "check_copy"),
        ("data/database.py", "_export"),
        ("services/restore.py", "_figures"),
    }


def test_connect_sets_expected_pragmas_on_new_database(tmp_path: Path, key: bytes) -> None:
    db = connect(tmp_path / "till.db", key)
    try:
        assert db.execute("PRAGMA trusted_schema").fetchone()[0] == 0
        assert db.execute("PRAGMA temp_store").fetchone()[0] == 2  # MEMORY
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == BUSY_TIMEOUT_MS == 5000
        assert db.execute("PRAGMA journal_size_limit").fetchone()[0] == JOURNAL_SIZE_LIMIT == 67108864
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        db.close()


def test_connect_detects_corrupted_page_via_quick_check_without_wal(tmp_path: Path, key: bytes) -> None:
    path = tmp_path / "till.db"
    db = connect(path, key)
    db.execute("CREATE TABLE filler (id INTEGER PRIMARY KEY, body TEXT)")
    for _ in range(80):
        db.execute("INSERT INTO filler (body) VALUES (?)", ("x" * 900,))
    database.close_database(db)

    wal = path.with_name(f"{path.name}-wal")
    assert not wal.exists() or wal.stat().st_size == 0

    raw = bytearray(path.read_bytes())
    assert len(raw) >= 4 * 4096
    raw[2 * 4096 + 100] ^= 0xFF  # corrupt page 3 (non-header page so sqlite_master still decrypts)
    path.write_bytes(raw)

    with pytest.raises(DamagedDatabase, match="failed integrity check"):
        connect(path, key)


def test_connect_raises_damaged_database_when_quick_check_is_not_ok(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.db"
    database.close_database(connect(path, key))
    real_open = database.open_encrypted

    class QuickCheckFailProxy:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if sql == "PRAGMA quick_check":

                class FakeCursor:
                    def fetchall(self) -> list[tuple[str]]:
                        return [("row 1 missing from index idx_sale",)]

                return FakeCursor()
            return self._inner.execute(sql, *args, **kwargs)

        def close(self) -> None:
            self._inner.close()

    monkeypatch.setattr(
        database, "open_encrypted", lambda target, k, **kw: QuickCheckFailProxy(real_open(target, k, **kw))
    )
    with pytest.raises(DamagedDatabase, match="row 1 missing from index idx_sale"):
        connect(path, key)


def test_till_close_runs_optimize_and_truncates_wal(tmp_path: Path) -> None:
    folder = tmp_path / "till"
    till = open_trial(folder, [BREAD, SOAP], TaxSettings())
    till.store.move_stock("bread", "received", 8000)
    till.store.save_sale("c1", "Alex", paid_sale())

    wal = folder / "till.db-wal"
    assert wal.is_file() and wal.stat().st_size > 0

    seen_sql: list[str] = []
    wal_size_after_checkpoint: list[int] = []
    real_db = till.store.db

    class SpyConnection:
        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            seen_sql.append(sql)
            cursor = real_db.execute(sql, *args, **kwargs)
            if sql == "PRAGMA wal_checkpoint(TRUNCATE)" and wal.exists():
                wal_size_after_checkpoint.append(wal.stat().st_size)
            return cursor

        def close(self) -> None:
            real_db.close()

    till.store.db = SpyConnection()
    till.close()

    assert "PRAGMA optimize" in seen_sql
    assert "PRAGMA wal_checkpoint(TRUNCATE)" in seen_sql
    assert wal_size_after_checkpoint == [0]
    assert not wal.exists() or wal.stat().st_size == 0


def test_till_close_does_not_block_or_fail_when_reader_holds_wal_snapshot(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "till"
    till = open_trial(folder, [BREAD, SOAP], TaxSettings())
    key = read_key(folder / "till.key")
    till.store.move_stock("bread", "received", 8000)
    till.store.save_sale("c1", "Alex", paid_sale())

    # Hold an active read snapshot on a separate connection so TRUNCATE checkpoint cannot complete.
    reader = open_encrypted(folder / "till.db", key, mode="rw")
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM sale").fetchone()
        till.store.save_sale("c2", "Alex", paid_sale())
        with caplog.at_level(logging.WARNING, logger="napos.data.database"):
            till.close()
    finally:
        if reader.in_transaction:
            reader.execute("ROLLBACK")
        reader.close()

    assert any("WAL checkpoint did not complete" in record.message for record in caplog.records)
    # Folder lock was released cleanly despite the busy checkpoint.
    FolderLock(folder).release()


def test_connect_runs_startup_optimize_and_creates_sqlite_stat1(tmp_path: Path, key: bytes) -> None:
    db = connect(tmp_path / "till.db", key)
    try:
        row = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_stat1'").fetchone()
        assert row == ("sqlite_stat1",)
    finally:
        db.close()


def test_connect_falls_back_to_pragma_optimize_when_mask_fails(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_open = database.open_encrypted
    seen_sql: list[str] = []

    class OptimizeMaskFailProxy:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            seen_sql.append(sql)
            if sql == "PRAGMA optimize(0x10002)":
                raise sqlcipher.OperationalError("near '0x10002': syntax error")
            return self._inner.execute(sql, *args, **kwargs)

        def close(self) -> None:
            self._inner.close()

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    monkeypatch.setattr(
        database, "open_encrypted", lambda target, k, **kw: OptimizeMaskFailProxy(real_open(target, k, **kw))
    )
    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        db = connect(tmp_path / "till.db", key)
    try:
        assert "PRAGMA optimize(0x10002)" in seen_sql
        assert "PRAGMA optimize" in seen_sql
        assert any("PRAGMA optimize(0x10002) failed on connect" in record.message for record in caplog.records)
    finally:
        db.close()


def test_maintain_database_passive_checkpoint_is_safe_under_active_read_snapshot(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "till"
    till = open_trial(folder, [BREAD, SOAP], TaxSettings())
    key = read_key(folder / "till.key")
    till.store.move_stock("bread", "received", 8000)
    till.store.save_sale("c1", "Alex", paid_sale())

    reader = open_encrypted(folder / "till.db", key, mode="rw")
    try:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM sale").fetchone() == (1,)
        till.store.save_sale("c2", "Alex", paid_sale())

        with caplog.at_level(logging.WARNING, logger="napos.data.database"):
            maintain_database(till.store.db)

        assert any(
            "WAL checkpoint did not complete during database maintenance (busy=0," in record.message
            for record in caplog.records
        )
        assert till.store.db.execute("PRAGMA busy_timeout").fetchone() == (BUSY_TIMEOUT_MS,)
        assert reader.execute("SELECT count(*) FROM sale").fetchone() == (1,)
        assert till.store.db.execute("SELECT count(*) FROM sale").fetchone() == (2,)
    finally:
        if reader.in_transaction:
            reader.execute("ROLLBACK")
        reader.close()
        till.close()


def test_maintain_database_logs_warnings_on_busy_checkpoint_and_pragma_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BusyCheckpointConn:
        def execute(self, sql: str) -> Any:
            if sql == "PRAGMA wal_checkpoint(PASSIVE)":

                class FakeCursor:
                    def fetchone(self) -> tuple[int, int, int]:
                        return (1, 10, 4)

                return FakeCursor()
            return None

    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        maintain_database(BusyCheckpointConn())
    assert any(
        "WAL checkpoint did not complete during database maintenance (busy=1, log=10, checkpointed=4)" in record.message
        for record in caplog.records
    )

    caplog.clear()

    class PartialZeroBusyCheckpointConn:
        def execute(self, sql: str) -> Any:
            if sql == "PRAGMA wal_checkpoint(PASSIVE)":

                class FakeCursor:
                    def fetchone(self) -> tuple[int, int, int]:
                        return (0, 3, 2)

                return FakeCursor()
            return None

    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        maintain_database(PartialZeroBusyCheckpointConn())
    assert any(
        "WAL checkpoint did not complete during database maintenance (busy=0, log=3, checkpointed=2)" in record.message
        for record in caplog.records
    )

    caplog.clear()

    class CompleteCheckpointConn:
        def execute(self, sql: str) -> Any:
            if sql == "PRAGMA wal_checkpoint(PASSIVE)":

                class FakeCursor:
                    def fetchone(self) -> tuple[int, int, int]:
                        return (0, 3, 3)

                return FakeCursor()
            return None

    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        maintain_database(CompleteCheckpointConn())
    assert not caplog.records

    caplog.clear()
    attempted: list[str] = []

    class FailingMaintenanceConn:
        def execute(self, sql: str) -> Any:
            attempted.append(sql)
            raise sqlcipher.OperationalError(f"{sql} failed")

    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        maintain_database(FailingMaintenanceConn())
    assert attempted == ["PRAGMA optimize", "PRAGMA wal_checkpoint(PASSIVE)"]
    assert any("PRAGMA optimize failed during database maintenance" in record.message for record in caplog.records)
    assert any("WAL checkpoint failed during database maintenance" in record.message for record in caplog.records)


def test_connect_and_maintain_database_succeed_for_in_memory_db(key: bytes, caplog: pytest.LogCaptureFixture) -> None:
    db = connect(Path(":memory:"), key)
    try:
        with caplog.at_level(logging.WARNING, logger="napos.data.database"):
            maintain_database(db)
        assert not caplog.records
        assert db.execute("PRAGMA busy_timeout").fetchone() == (BUSY_TIMEOUT_MS,)
    finally:
        db.close()


def test_store_close_day_runs_maintenance_after_commit_and_is_non_fatal(
    tmp_path: Path, key: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    store = Store(connect(tmp_path / "till.db", key))
    store.put_product(BREAD)
    store.put_product(SOAP)
    store.move_stock("bread", "received", 8000)
    store.save_sale("c1", "Alex", paid_sale())

    real_db = store.db
    seen_maintenance: list[tuple[str, bool]] = []

    class SpyConnection:
        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if sql in ("PRAGMA optimize", "PRAGMA wal_checkpoint(PASSIVE)"):
                seen_maintenance.append((sql, bool(real_db.in_transaction)))
            return real_db.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(real_db, name)

    store.db = SpyConnection()
    totals = store.day_totals()
    expected = totals.opening_float + totals.cash_sales
    closed = store.close_day("Admin", totals, expected, expected)
    assert closed.closed_by == "Admin"
    assert seen_maintenance == [("PRAGMA optimize", False), ("PRAGMA wal_checkpoint(PASSIVE)", False)]
    assert real_db.execute("PRAGMA busy_timeout").fetchone() == (BUSY_TIMEOUT_MS,)

    # Maintenance failures must not fail or roll back a committed day close.
    store.save_sale("c2", "Alex", paid_sale())
    failing_sql: list[str] = []

    class FailingMaintenanceProxy:
        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if sql in ("PRAGMA optimize", "PRAGMA wal_checkpoint(PASSIVE)"):
                failing_sql.append(sql)
                raise sqlcipher.OperationalError("simulated maintenance failure")
            return real_db.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(real_db, name)

    store.db = FailingMaintenanceProxy()
    totals2 = store.day_totals()
    expected2 = totals2.opening_float + totals2.cash_sales
    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        closed2 = store.close_day("Admin", totals2, expected2, expected2)
    assert closed2.closed_by == "Admin"
    assert failing_sql == ["PRAGMA optimize", "PRAGMA wal_checkpoint(PASSIVE)"]
    assert real_db.execute("SELECT count(*) FROM day_close").fetchone() == (2,)
    assert any("PRAGMA optimize failed during database maintenance" in record.message for record in caplog.records)
    assert any("WAL checkpoint failed during database maintenance" in record.message for record in caplog.records)
    real_db.close()


def test_day_close_service_finish_runs_maintenance_non_fatally(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "till"
    till = open_trial(folder, [BREAD, SOAP], TaxSettings())
    try:
        day_close = DayCloseService(till)
        expected = day_close.summary().expected
        day_close.save_count(expected, activity=0)

        real_db = till.store.db
        attempted: list[str] = []

        class FailingMaintenanceProxy:
            def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
                if sql in ("PRAGMA optimize", "PRAGMA wal_checkpoint(PASSIVE)"):
                    attempted.append(sql)
                    raise sqlcipher.OperationalError("simulated maintenance failure")
                return real_db.execute(sql, *args, **kwargs)

            def close(self) -> None:
                real_db.close()

            def __getattr__(self, name: str) -> Any:
                return getattr(real_db, name)

        till.store.db = FailingMaintenanceProxy()
        with caplog.at_level(logging.WARNING, logger="napos.data.database"):
            closed = day_close.finish("Admin", activity=0, unfinished=False)

        assert closed.closed_by == "Admin"
        assert day_close.counted is None
        assert attempted == ["PRAGMA optimize", "PRAGMA wal_checkpoint(PASSIVE)"]
        assert real_db.execute("SELECT count(*) FROM day_close").fetchone() == (1,)
        assert real_db.execute("PRAGMA busy_timeout").fetchone() == (BUSY_TIMEOUT_MS,)
        assert any("PRAGMA optimize failed during database maintenance" in record.message for record in caplog.records)
        assert any("WAL checkpoint failed during database maintenance" in record.message for record in caplog.records)
        till.store.db = real_db
    finally:
        till.close()


def test_export_reads_metadata_and_rows_from_single_wal_snapshot(
    tmp_path: Path, store: Store, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    store.save_sale("c2", "Alex", paid_sale())

    db_path = tmp_path / "till.db"
    exported = tmp_path / "snapshot.db"
    real_sales_in = database._sales_in
    writer_error: list[BaseException] = []

    def write_concurrently_after_count(connection: Any) -> int:
        count = real_sales_in(connection)
        # Commit a new sale on the live till after _sales_in() but before sqlcipher_export('copy').
        done = threading.Event()

        def insert_extra_sale() -> None:
            try:
                other = open_encrypted(db_path, key, mode="rw")
                try:
                    other.execute(
                        "INSERT INTO sale (checkout, at, clerk, total, rounding)"
                        " VALUES ('c3', '2026-03-14T12:00:00+00:00', 'Alex', 650, 0)"
                    )
                finally:
                    other.close()
            except BaseException as error:  # noqa: BLE001
                writer_error.append(error)
            finally:
                done.set()

        thread = threading.Thread(target=insert_extra_sale, daemon=True)
        thread.start()
        assert done.wait(timeout=5.0)
        return count

    monkeypatch.setattr(database, "_sales_in", write_concurrently_after_count)
    version, sales = database._export(str(db_path), exported, key)

    assert not writer_error
    assert sales == 2
    assert store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 3
    assert check_copy(exported, key) == (version, sales)


def test_check_copy_reads_readonly_backup_and_fails_cleanly_when_missing(
    tmp_path: Path, store: Store, key: bytes
) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    copy = tmp_path / "copy.db"
    backup(store.db, copy, key)
    before = copy.read_bytes()

    if os.name != "nt":
        os.chmod(copy, 0o400)
    try:
        version, sales = check_copy(copy, key)
        assert version == len(MIGRATIONS) and sales == 1
        assert copy.read_bytes() == before
        assert not copy.with_name(f"{copy.name}-wal").exists()
        assert not copy.with_name(f"{copy.name}-shm").exists()
    finally:
        if os.name != "nt":
            os.chmod(copy, 0o600)

    missing = tmp_path / "missing.db"
    with pytest.raises(sqlcipher.OperationalError):
        check_copy(missing, key)
    assert not missing.exists()


def test_migration_foreign_key_violation_raises_damaged_database_and_preserves_backups(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.db"
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:4])
        connect(path, key).close()

    older_1 = tmp_path / "till.db.before-2-from-1"
    older_2 = tmp_path / "till.db.before-4-from-2"
    older_1.write_bytes(b"old-1")
    older_2.write_bytes(b"old-2")

    broken_migration = """
        PRAGMA defer_foreign_keys = ON;
        INSERT INTO sale_line
            (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,
             voucher_ok, tax_points, tax, tax_included)
        VALUES
            (999, 0, 'ghost', 'Ghost', 100, '', 1000, 100, 0, 0, 0, 0, 0),
            (999, 1, 'ghost', 'Ghost', 100, '', 1000, 100, 0, 0, 0, 0, 0);
        INSERT INTO payment
            (sale_id, position, method, applied, received, vouchers, denomination, restricted, same_form)
        VALUES (999, 0, 'Cash', 100, 100, 0, 0, 0, 0);
    """
    monkeypatch.setattr(database, "MIGRATIONS", (*MIGRATIONS[:4], broken_migration))

    with pytest.raises(
        DamagedDatabase, match=r"failed foreign key check after upgrade: payment \(1\), sale_line \(2\)"
    ):
        connect(path, key)

    # Failed upgrade must leave user_version unchanged and preserve all recovery snapshots.
    check = open_encrypted(path, key)
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 4
    finally:
        check.close()
    assert older_1.exists()
    assert older_2.exists()
    assert (tmp_path / "till.db.before-5-from-4").exists()


def test_upgrade_prunes_old_pre_migration_backups_and_ignores_non_regular_entries(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.db"
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:4])
        connect(path, key).close()

    oldest = tmp_path / "till.db.before-5-from-1"
    middle = tmp_path / "till.db.before-9-from-4"
    recent = tmp_path / "till.db.before-12-from-9"
    for timestamp, item in enumerate((oldest, middle, recent), start=100):
        item.write_bytes(b"snapshot")
        os.utime(item, (timestamp, timestamp))

    unrelated = tmp_path / "other.db.before-1-from-0"
    unrelated.write_bytes(b"other")
    matching_dir = tmp_path / "till.db.before-3-from-1"
    matching_dir.mkdir()

    symlink_target = tmp_path / "external-target.db"
    symlink_target.write_bytes(b"keep-me")
    matching_symlink = tmp_path / "till.db.before-2-from-1"
    has_symlink = False
    try:
        matching_symlink.symlink_to(symlink_target)
        has_symlink = True
    except OSError:
        has_symlink = False

    connect(path, key).close()

    newest = tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-4"
    assert MAX_PRE_MIGRATION_BACKUPS == 2
    assert newest.exists()
    assert recent.exists()
    assert not middle.exists()
    assert not oldest.exists()
    assert unrelated.exists()
    assert matching_dir.is_dir()
    if has_symlink:
        assert matching_symlink.is_symlink()
        assert symlink_target.exists()


def test_upgrade_preserves_pre_migration_backups_when_migration_sql_fails(
    tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.db"
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:4])
        connect(path, key).close()

    older_1 = tmp_path / "till.db.before-2-from-1"
    older_2 = tmp_path / "till.db.before-4-from-2"
    older_1.write_bytes(b"old-1")
    older_2.write_bytes(b"old-2")

    monkeypatch.setattr(database, "MIGRATIONS", (*MIGRATIONS[:4], "THIS IS NOT VALID SQL"))
    with pytest.raises(sqlcipher.OperationalError):
        connect(path, key)

    assert older_1.exists()
    assert older_2.exists()
    assert (tmp_path / "till.db.before-5-from-4").exists()


def test_prune_pre_migration_backups_logs_warning_and_continues_on_unlink_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "till.db"
    kept_1 = tmp_path / "till.db.before-20-from-15"
    kept_2 = tmp_path / "till.db.before-15-from-10"
    locked = tmp_path / "till.db.before-10-from-5"
    removable = tmp_path / "till.db.before-5-from-1"
    for timestamp, item in enumerate((kept_1, removable, locked, kept_2), start=100):
        item.write_bytes(b"snapshot")
        os.utime(item, (timestamp, timestamp))

    real_unlink = Path.unlink

    def flaky_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == locked:
            raise PermissionError("file is in use")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    with caplog.at_level(logging.WARNING, logger="napos.data.database"):
        database._prune_pre_migration_backups(path, kept_1)

    assert kept_1.exists()
    assert kept_2.exists()
    assert locked.exists()
    assert not removable.exists()
    assert any("old pre-migration backup could not be removed" in record.message for record in caplog.records)


def test_stock_mutations_enforce_whole_piece_decimal_and_weighed_steps(store: Store) -> None:
    twine = Product("twine", "Twine", 400, "Hardware", decimals=True, stock=0)
    cheese = Product("cheese", "Cheese", 1899, "Food", weighed=True, unit="kg", stock=0)
    store.put_product(twine)
    store.put_product(cheese)
    till = Till(store)

    # Whole-piece counted product rejects fractional mutations in Store (ValueError) and Till (SaveFailed).
    for kind, quantity in (("received", 500), ("thrown out", -250), ("corrected", 250)):
        with pytest.raises(ValueError, match="quantity"):
            store.move_stock("bread", kind, quantity, "fractional")
    with pytest.raises(ValueError, match="quantity"):
        store.receive("bread", 250, "delivery")
    with pytest.raises(ValueError, match="quantity"):
        store.correct_stock("bread", 5500, "recount")
    with pytest.raises(SaveFailed, match="quantity"):
        till.receive_stock("bread", 500, "delivery")
    with pytest.raises(SaveFailed, match="quantity"):
        till.correct_stock("bread", 5500, "recount")
    assert store.stock("bread") == 8000

    # Whole-piece quantities succeed.
    till.receive_stock("bread", 2000, "delivery")
    assert store.stock("bread") == 10000
    till.correct_stock("bread", 9000, "recount")
    assert store.stock("bread") == 9000

    # Two-decimal product rejects thousandths (step = 10) and allows hundredths.
    with pytest.raises(ValueError, match="quantity"):
        store.move_stock("twine", "received", 5, "too fine")
    with pytest.raises(ValueError, match="quantity"):
        store.receive("twine", 5, "too fine")
    with pytest.raises(SaveFailed, match="quantity"):
        till.correct_stock("twine", 15, "too fine")
    till.receive_stock("twine", 1500, "delivery")
    till.correct_stock("twine", 1250, "recount")
    assert store.stock("twine") == 1250

    # Weighed product allows thousandths (step = 1).
    till.receive_stock("cheese", 375, "delivery")
    till.correct_stock("cheese", 1255, "recount")
    assert store.stock("cheese") == 1255


def test_correct_stock_allows_bringing_legacy_fractional_stock_to_whole_number(store: Store) -> None:
    twine = Product("twine", "Twine", 400, "Hardware", decimals=True, stock=1500)
    store.put_product(twine)
    # Switch product to whole-piece while legacy 1.5 stock remains in stock_movement.
    store.put_product(replace(twine, decimals=False))
    assert store.stock("twine") == 1500

    till = Till(store)
    with pytest.raises(SaveFailed, match="quantity"):
        till.correct_stock("twine", 1500, "recount")
    with pytest.raises(ValueError, match="quantity"):
        store.correct_stock("twine", 2500, "recount")

    # Correcting to a whole number writes the fractional delta (+500) via _movement.
    till.correct_stock("twine", 2000, "round up to whole")
    assert store.stock("twine") == 2000
    movements, _ = store.stock_history("twine")
    assert movements[0].kind == "corrected"
    assert movements[0].quantity == 500


def test_uncounted_and_missing_products_are_no_ops_for_stock_correction_and_till_receive(store: Store) -> None:
    till = Till(store)

    # SOAP is an uncounted whole-piece product (stock=None).
    store.correct_stock("soap", 500, "recount")
    till.correct_stock("soap", 500, "recount")
    till.receive_stock("soap", 500, "delivery")
    assert store.stock("soap") == 0
    assert store.stock_history("soap")[1] == 0

    # Missing product key is handled safely as a no-op in correct_stock.
    store.correct_stock("no-such-product", 500, "recount")
    assert store.stock_history("no-such-product")[1] == 0
