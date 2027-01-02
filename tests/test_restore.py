"""Putting a backup back, proven: sell, back up, restore, and compare what was taken."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from trial import open_past_setup

from napos import __main__ as command
from napos import demo
from napos.__main__ import main
from napos.data import keys
from napos.data.database import MIGRATIONS, backup
from napos.data.keys import inspect_key_protection, read_key, recovery_text
from napos.data.lock import TillInUse
from napos.domain.sale import Sale
from napos.services import restore
from napos.services.till import Till, open_trial


def sell(till: Till, number: int, *products: str, card: bool = False) -> None:
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    for product in products:
        sale.add(till.products[product])
    sale.pay_exact("Debit" if card else "Cash", sale.due)
    till.complete(f"checkout-{number}", "Alex", sale)


def totals(till: Till) -> dict[str, Any]:
    query = till.store.db.execute
    return {
        "sales": query("SELECT count(*), sum(total), sum(rounding) FROM sale").fetchone(),
        "lines": query("SELECT product_key, sum(quantity), sum(net) FROM sale_line GROUP BY 1 ORDER BY 1").fetchall(),
        "tenders": query("SELECT method, sum(applied) FROM payment GROUP BY 1 ORDER BY 1").fetchall(),
    }


def read_totals(folder: Path) -> dict[str, Any]:
    till, _ = open_past_setup(folder)
    try:
        return totals(till)
    finally:
        till.close()


def never_asked() -> str:
    raise AssertionError("the till has its key file")


@pytest.fixture
def shop(tmp_path: Path) -> tuple[Path, Path, bytes, dict[str, Any]]:
    """A till that sold, was backed up and then closed."""
    folder, copy = tmp_path / "till", tmp_path / "copy.db"
    till, _ = open_past_setup(folder)
    sell(till, 1, "bread", "coffee")
    sell(till, 2, "pie", card=True)
    taken = totals(till)
    key = read_key(folder / "till.key")
    backup(folder / "till.db", copy, key)
    till.close()
    return folder, copy, key, taken


def test_a_backup_restores_into_a_clean_folder_with_the_recovery_key(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    _, copy, key, taken = shop
    clean = tmp_path / "new machine"
    done = restore.restore(copy, clean, lambda: recovery_text(key))
    assert done.kept is None and done.sales == 2 and done.total == taken["sales"][1]
    assert dict(done.tenders) == dict(taken["tenders"])
    assert read_key(clean / "till.key") == key
    assert read_totals(clean) == taken
    assert not list(clean.glob("till.db.restore-*"))


def test_a_restore_over_a_leftover_log_replays_none_of_it(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    """The case startup cannot detect: the same backup put back again over a till started from it."""
    folder, copy, _, taken = shop
    restore.restore(copy, folder, never_asked)
    till, _ = open_past_setup(folder)
    sell(till, 3, "coffee")
    later = totals(till)
    crashed = tmp_path / "crashed"  # the files as a power cut would leave them, the sale still in the log
    crashed.mkdir()
    for name in ("till.db", "till.db-wal", "till.db-shm", "till.key"):
        shutil.copyfile(folder / name, crashed / name)
    till.close()
    assert (crashed / "till.db-wal").stat().st_size
    done = restore.restore(copy, crashed, never_asked)
    assert read_totals(crashed) == taken
    assert done.kept is not None and done.kept.parent == crashed
    assert {path.name for path in done.kept.iterdir()} == {"till.db", "till.db-wal", "till.db-shm"}
    shutil.copyfile(crashed / "till.key", done.kept / "till.key")
    assert read_totals(done.kept) == later  # nothing was lost


def test_an_open_till_is_not_restored_over(shop: tuple[Path, Path, bytes, dict[str, Any]]) -> None:
    folder, copy, _, _ = shop
    till, _ = open_past_setup(folder)
    sell(till, 3, "coffee")
    with pytest.raises(TillInUse):
        restore.restore(copy, folder, never_asked)
    assert totals(till)["sales"][0] == 3
    till.close()


@pytest.mark.parametrize("moved", [1, 2, 3])
def test_a_restore_cut_off_part_way_refuses_to_start_and_can_be_run_again(
    shop: tuple[Path, Path, bytes, dict[str, Any]], moved: int
) -> None:
    """A power cut between the renames, with nothing to undo them."""
    folder, copy, _, taken = shop
    for name in ("till.db-wal", "till.db-shm"):
        (folder / name).write_bytes(b"left by a crash")
    kept = folder / "replaced-cut-off"
    kept.mkdir()
    for name in ("till.db", "till.db-wal", "till.db-shm")[:moved]:
        (folder / name).rename(kept / name)
    with pytest.raises(FileNotFoundError):
        open_trial(folder, [], demo.TAX)
    assert not (folder / "till.db").exists()
    restore.restore(copy, folder, never_asked)
    assert read_totals(folder) == taken


def contents(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file() and path.name != "till.lock"}


@pytest.mark.parametrize("spoil", ["damaged", "other key", "newer", "broken links", "not finished", "empty", "itself"])
def test_a_bad_backup_leaves_the_till_as_it_was(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, spoil: str
) -> None:
    folder, copy, key, _ = shop
    if spoil == "damaged":
        data = bytearray(copy.read_bytes())
        data[len(data) // 2] ^= 0xFF
        copy.write_bytes(data)
    elif spoil == "other key":
        other = tmp_path / "other"
        till, _ = open_past_setup(other)
        copy.unlink()
        backup(other / "till.db", copy, read_key(other / "till.key"))
        till.close()
    elif spoil == "newer":
        from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

        db = sqlcipher.connect(str(copy))
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
        db.close()
    elif spoil == "broken links":
        from sqlcipher3 import dbapi2 as sqlcipher

        db = sqlcipher.connect(str(copy), isolation_level=None)
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("INSERT INTO invoice (sale_id, customer, note, amount) VALUES (999, 'No name', '', 100)")
        db.close()
    elif spoil == "not finished":
        copy.with_name("copy.db-wal").write_bytes(b"later sales")
    elif spoil == "empty":
        copy.write_bytes(b"")
    else:
        copy = folder / "till.db"
    before = contents(folder)
    # A backup the till's key does not open may be another till's: the recovery key is asked for.
    recovery = (lambda: recovery_text(bytes(32))) if spoil == "other key" else never_asked
    with pytest.raises(restore.RestoreError):
        restore.restore(copy, folder, recovery)
    assert contents(folder) == before
    assert not list(folder.glob("replaced-*"))


def test_a_wrong_recovery_key_writes_no_key(shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path) -> None:
    _, copy, _, _ = shop
    clean = tmp_path / "clean"
    with pytest.raises(restore.RestoreError):
        restore.restore(copy, clean, lambda: recovery_text(bytes(32)))
    with pytest.raises(restore.RestoreError):
        restore.restore(copy, clean, lambda: "1234")
    assert contents(clean) == {}


def test_the_command_restores_reading_the_key_from_its_input(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, copy, key, taken = shop
    clean = tmp_path / "clean"
    monkeypatch.setattr("sys.stdin", io.StringIO(recovery_text(key) + "\n"))
    assert main(["--restore", str(copy), "--trial", str(clean)]) == 0
    said = capsys.readouterr()
    assert "Restored 2 sales" in said.out and "Debit" in said.out
    assert key.hex() not in (said.out + said.err).lower().replace(" ", "")
    assert read_totals(clean) == taken
    assert main(["--restore", str(tmp_path / "missing.db"), "--trial", str(clean)]) == 1
    assert "missing.db" in capsys.readouterr().err


def test_restore_needs_a_folder_to_restore_into(tmp_path: Path) -> None:
    for arguments in (["--restore", "x.db"], ["--restore", "x.db", "--demo"]):
        with pytest.raises(SystemExit):
            main(arguments)


# ----- a new computer that already made a key of its own -----


def new_computer(tmp_path: Path) -> Path:
    """One where the till was started once before anybody thought of the backup."""
    folder = tmp_path / "new computer"
    till, _ = open_past_setup(folder)
    till.close()
    return folder


@pytest.mark.parametrize("state", ["started", "key only", "bad key"])
def test_the_recovery_key_is_asked_when_the_key_there_does_not_open_the_backup(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, state: str
) -> None:
    _, copy, key, taken = shop
    folder = new_computer(tmp_path)
    if state == "key only":
        (folder / "till.db").unlink()
    if state == "bad key":
        (folder / "till.key").write_bytes(b"cut short")
    old = (folder / "till.key").read_bytes()
    done = restore.restore(copy, folder, lambda: recovery_text(key))
    assert read_key(folder / "till.key") == key
    assert read_totals(folder) == taken
    assert done.kept is not None and (done.kept / "till.key").read_bytes() == old
    assert (done.kept / "till.db").exists() == (state != "key only")
    assert not list(folder.glob("*.restore-*"))


def test_the_recovery_key_is_asked_when_reading_the_key_file_raises_os_error(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, copy, key, taken = shop
    folder = new_computer(tmp_path)
    old = (folder / "till.key").read_bytes()

    def refuse(_path: Path) -> bytes:
        raise PermissionError("unsafe permissions")

    monkeypatch.setattr(restore, "read_key", refuse)
    done = restore.restore(copy, folder, lambda: recovery_text(key))
    assert read_key(folder / "till.key") == key
    assert read_totals(folder) == taken
    assert done.kept is not None and (done.kept / "till.key").read_bytes() == old


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks and file modes")
@pytest.mark.parametrize("state", ["symlink", "untightenable mode"])
def test_the_recovery_key_is_asked_for_symlink_or_untightenable_key_on_posix(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, copy, key, taken = shop
    folder = new_computer(tmp_path)
    key_file = folder / "till.key"
    if state == "symlink":
        other = tmp_path / "elsewhere.key"
        other.write_bytes(key_file.read_bytes())
        key_file.unlink()
        key_file.symlink_to(other)
    else:
        os.chmod(key_file, 0o644)

        def fail_fchmod(_handle: int, _mode: int) -> None:
            raise OSError("cannot change mode")

        monkeypatch.setattr(keys.os, "fchmod", fail_fchmod)

    done = restore.restore(copy, folder, lambda: recovery_text(key))
    assert not key_file.is_symlink()
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert read_key(key_file) == key
    assert read_totals(folder) == taken
    assert done.kept is not None
    kept_key = done.kept / "till.key"
    assert kept_key.is_symlink() if state == "symlink" else kept_key.exists()


# ----- what the restore reports -----


def refund(till: Till, number: int) -> None:
    quantities = [line.quantity for line in till.past_sale(number).lines]
    quote = till.quotes(number, quantities, False)[0]
    till.refund(f"refund-{number}", number, "Alex", "Changed mind", quote, frozenset(), False)


def test_the_figures_show_what_was_refunded_by_method(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, key, _ = shop
    till, _ = open_past_setup(folder)
    refund(till, 1)
    refund(till, 2)
    given = dict(till.day_totals().refunds_by_method)
    later = tmp_path / "later.db"
    backup(folder / "till.db", later, key)
    till.close()
    assert len(given) == 2
    done = restore.restore(later, folder, never_asked)
    assert dict(done.refunds) == given
    assert main(["--restore", str(later), "--trial", str(folder)]) == 0
    said = capsys.readouterr().out
    for way, cents in given.items():
        assert f"Refunded by {way}: ${cents / 100:,.2f}" in said


# ----- whose files they are -----


def test_a_till_folder_of_another_account_is_refused(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, copy, _, _ = shop
    before = sorted(path.name for path in folder.iterdir()), contents(folder)
    (folder / "till.lock").unlink()
    monkeypatch.setattr(restore, "_account", lambda: restore._owner(folder) + 1)
    with pytest.raises(restore.RestoreError, match="another account"):
        restore.restore(copy, folder, never_asked)
    assert not (folder / "till.lock").exists()  # nothing was made that the till could not open
    assert contents(folder) == before[1]


@pytest.mark.parametrize(("account", "refused"), [(0, True), (1000, False)])
def test_the_administrator_does_not_make_a_till_folder_inside_somebody_elses(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    account: int,
    refused: bool,
) -> None:
    _, copy, key, _ = shop
    folder = tmp_path / "new"
    monkeypatch.setattr(restore, "_account", lambda: account)
    monkeypatch.setattr(restore, "_owner", lambda path: 4242)
    if refused:
        with pytest.raises(restore.RestoreError, match="another account"):
            restore.restore(copy, folder, lambda: recovery_text(key))
        assert not folder.exists()
    else:
        assert restore.restore(copy, folder, lambda: recovery_text(key)).sales == 2


ME, SOMEBODY = "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-2002"


def as_windows(monkeypatch: pytest.MonkeyPatch, owner: str | None, is_admin: bool) -> None:
    from napos.data import permissions

    monkeypatch.setattr(restore, "_account", lambda: None)
    monkeypatch.setattr(restore, "windows_is_admin", lambda: is_admin)
    monkeypatch.setattr(permissions, "_windows_account", lambda: ME)
    monkeypatch.setattr(permissions, "windows_owner_sid", lambda path: owner)
    # The account above is made up, so a real Windows cannot grant it anything.
    monkeypatch.setattr(permissions, "_apply_windows_acl", lambda path, grant: None)


@pytest.mark.parametrize("is_admin", [False, True])
def test_a_windows_till_folder_of_another_person_is_refused(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, is_admin: bool
) -> None:
    folder, copy, _, _ = shop
    before = contents(folder)
    (folder / "till.lock").unlink()
    as_windows(monkeypatch, SOMEBODY, is_admin)
    with pytest.raises(restore.RestoreError, match="another account"):
        restore.restore(copy, folder, never_asked)
    assert not (folder / "till.lock").exists()
    assert contents(folder) == before


@pytest.mark.parametrize(("is_admin", "refused"), [(True, True), (False, False)])
def test_a_windows_administrator_does_not_make_a_till_folder_inside_somebody_elses(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_admin: bool,
    refused: bool,
) -> None:
    _, copy, key, _ = shop
    folder = tmp_path / "new"
    as_windows(monkeypatch, SOMEBODY, is_admin)
    if refused:
        with pytest.raises(restore.RestoreError, match="another account"):
            restore.restore(copy, folder, lambda: recovery_text(key))
        assert not folder.exists()
    else:
        assert restore.restore(copy, folder, lambda: recovery_text(key)).sales == 2


@pytest.mark.parametrize(
    "owner",
    [ME, "S-1-5-32-544", "S-1-5-18", "S-1-5-21-1-2-3-512", None],
    ids=["mine", "administrators", "system", "domain administrators", "a volume that records none"],
)
def test_a_windows_restore_goes_on_unless_another_person_plainly_owns_the_folder(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, owner: str | None
) -> None:
    folder, copy, _, _ = shop
    as_windows(monkeypatch, owner, is_admin=False)
    assert restore.restore(copy, folder, never_asked).sales == 2


def test_a_windows_restore_goes_on_where_the_owner_cannot_be_read(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.data import permissions

    folder, copy, _, _ = shop
    as_windows(monkeypatch, ME, is_admin=True)

    def unreadable(path: Path) -> str:
        raise OSError("could not read owner")

    monkeypatch.setattr(permissions, "windows_owner_sid", unreadable)
    assert restore.restore(copy, folder, never_asked).sales == 2


# ----- a check that could not be made -----


@pytest.mark.parametrize("code", [10, 266, 13])  # I/O, a failed read, and a full disk
def test_a_check_the_disk_stopped_is_not_called_a_damaged_backup(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    folder, copy, _, _ = shop
    before = contents(folder)

    def stopped(path: Path, key: bytes) -> tuple[int, int]:
        error = sqlcipher.OperationalError("disk I/O error")
        error.sqlite_errorcode = code  # as the driver sets it
        raise error

    monkeypatch.setattr(restore, "check_copy", stopped)
    with pytest.raises(restore.RestoreError, match="could not be checked: disk I/O error") as refused:
        restore.restore(copy, folder, never_asked)
    assert "it is damaged" not in str(refused.value) and "does not open" not in str(refused.value)
    assert contents(folder) == before


def test_only_files_a_restore_names_are_removed(shop: tuple[Path, Path, bytes, dict[str, Any]]) -> None:
    folder, copy, _, _ = shop
    theirs = [
        folder / name
        for name in ("till.db.restore-notes", "till.db.restore-0123abcd.bak", "till.key.restore-of-monday")
    ]
    for path in theirs:
        path.write_bytes(b"somebody's")
    restore.restore(copy, folder, never_asked)
    assert all(path.read_bytes() == b"somebody's" for path in theirs)


# ----- invoices paid later -----


def test_the_figures_show_invoices_paid_by_way(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, key, _ = shop
    till, _ = open_past_setup(folder)
    for at, way in enumerate(("Cash", "Debit"), start=10):
        sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
        sale.add(till.products["bread"])
        sale.pay_invoice(sale.due, "Maple Hall")
        number = till.complete(f"checkout-{at}", "Alex", sale)
        with till.store.db:
            till.store.db.execute(
                "INSERT INTO invoice_payment VALUES (NULL, ?, '2026-03-14T10:00:00+00:00', ?, ?, ?, ?, '', 'Alex',"
                " 'Alex', NULL)",
                (f"paid-{at}", number, way, sale.total, sale.total),
            )
    paid = dict(till.day_totals().invoices_by_way)
    later = tmp_path / "later.db"
    backup(folder / "till.db", later, key)
    till.close()
    assert len(paid) == 2
    assert main(["--restore", str(later), "--trial", str(folder)]) == 0
    said = capsys.readouterr().out
    for way, cents in paid.items():
        assert f"Invoices paid by {way}: ${cents / 100:,.2f}" in said


def test_a_backup_from_before_invoices_could_be_paid_restores(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
) -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    folder, copy, key, _ = shop
    db = sqlcipher.connect(str(copy), isolation_level=None)
    db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    db.execute("DROP TABLE invoice_payment")
    db.execute("PRAGMA user_version = 16")
    db.close()
    done = restore.restore(copy, folder, never_asked)
    assert done.invoices == () and done.sales == 2


def test_a_backup_without_a_column_the_figures_need_is_not_blamed_on_the_disk(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
) -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    folder, copy, key, _ = shop
    db = sqlcipher.connect(str(copy), isolation_level=None)
    db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    db.execute("ALTER TABLE payment RENAME COLUMN applied TO something_else")
    db.close()
    before = contents(folder)
    with pytest.raises(restore.RestoreError, match=r"cannot be restored.*no such column") as refused:
        restore.restore(copy, folder, never_asked)
    assert "disk" not in str(refused.value).replace(str(copy), "")
    assert contents(folder) == before


def test_the_figures_name_the_ways_of_paying(
    shop: tuple[Path, Path, bytes, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    folder, copy, key, _ = shop
    db = sqlcipher.connect(str(copy), isolation_level=None)
    db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    db.execute("INSERT INTO payment_method VALUES ('other-3fa91c22', 'Market token', 0, 0, 0, 0, 1)")
    db.execute("DROP TRIGGER payment_no_update")  # only to make up a sale paid that way
    db.execute("UPDATE payment SET method = 'other-3fa91c22' WHERE method = 'Debit'")
    db.execute("UPDATE payment SET method = 'other-gone' WHERE method = 'Cash'")
    db.close()
    assert main(["--restore", str(copy), "--trial", str(folder)]) == 0
    said = capsys.readouterr().out
    assert "Market token: $" in said and "other-3fa91c22" not in said
    assert "other-gone: $" in said  # nothing better to call it


@pytest.mark.parametrize("pressed", [EOFError, KeyboardInterrupt])
def test_leaving_the_recovery_key_prompt_is_not_a_crash(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pressed: type[BaseException],
) -> None:
    _, copy, _, _ = shop

    def stop(prompt: str) -> str:
        raise pressed

    monkeypatch.setattr(command, "in_terminal", lambda stream: True)
    monkeypatch.setattr(command.getpass, "getpass", stop)
    try:
        status = main(["--restore", str(copy), "--trial", str(tmp_path / "clean")])
    except KeyboardInterrupt:  # would stop the whole test run
        pytest.fail("the interrupt was not caught")
    assert status == 1
    assert "Nothing was restored. No recovery key was given." in capsys.readouterr().err
    assert contents(tmp_path / "clean") == {}


# ----- stopped anywhere -----

OLD = ("till.db", "till.db-wal", "till.db-shm", "till.key")


class Faults:
    """Count every change a restore makes under `folder`, and fail the one numbered `at`.

    With `after`, the change is made first and the failure follows it, as a Ctrl-C can.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        folder: Path,
        at: int,
        error: type[BaseException],
        after: bool = False,
    ) -> None:
        self.folder, self.at, self.error, self.after, self.count = folder, at, error, after, 0
        for how in ("rename", "replace", "mkdir", "unlink", "rmdir"):
            self.watch(monkeypatch, Path, how, under=True)
        self.watch(monkeypatch, os, "fsync")
        self.watch(monkeypatch, restore, "sync_folder")
        self.watch(monkeypatch, keys, "sync_folder")

    @property
    def fired(self) -> bool:
        return self.count > self.at

    def watch(self, monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, under: bool = False) -> None:
        real = getattr(owner, name)

        def call(*arguments: Any, **options: Any) -> Any:
            if not under or str(arguments[0]).startswith(str(self.folder)):
                number, self.count = self.count, self.count + 1
                if number == self.at:
                    if self.after:
                        real(*arguments, **options)
                    raise self.error("stopped here")
            return real(*arguments, **options)

        monkeypatch.setattr(owner, name, call)


def starting_point(state: str, tmp_path: Path, shop_folder: Path) -> Path:
    """The folder a restore is run on."""
    start = tmp_path / "start"
    if state == "empty":
        start.mkdir()
    elif state == "another key":
        new_computer(tmp_path).rename(start)
    else:  # a till that stopped with sales still in its log
        running, _ = open_past_setup(shop_folder)
        sell(running, 3, "coffee")
        start.mkdir()
        for name in OLD:
            shutil.copyfile(shop_folder / name, start / name)
        running.close()
        assert (start / "till.db-wal").stat().st_size
        if state == "no key":
            (start / "till.key").unlink()
    return start


def opened(folder: Path, scratch: Path) -> dict[str, Any]:
    """What a till started on a copy of `folder` holds, leaving `folder` as it is."""
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(folder, scratch)
    return read_totals(scratch)


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
@pytest.mark.parametrize("state", ["same key", "another key", "no key", "empty"])
def test_a_restore_stopped_anywhere_changes_nothing_or_is_finished_by_running_it_again(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    error: type[BaseException],
    after: bool,
) -> None:
    shop_folder, copy, key, taken = shop
    start = starting_point(state, tmp_path, shop_folder)
    before = contents(start)
    starts = state in ("same key", "another key")  # a till could be started on it beforehand
    was = opened(start, tmp_path / "scratch") if starts else None
    old = {name: data for name, data in before.items() if name in OLD}
    if state == "same key":
        del old["till.key"]  # the key stays where it is
    stopped_after_the_commit = stopped_before_it = 0
    for at in range(200):
        folder = tmp_path / f"run-{at}"
        shutil.copytree(start, folder)
        raised: BaseException | None = None
        with monkeypatch.context() as patch:
            faults = Faults(patch, folder, at, error, after)
            try:
                restore.restore(copy, folder, lambda: recovery_text(key))
            except (OSError, KeyboardInterrupt, restore.RestoreError, restore.Unfinished, restore.Finished) as caught:
                raised = caught
        if not faults.fired:
            assert raised is None and read_totals(folder) == taken
            break
        assert raised is not None, f"the failure at {at} was swallowed"
        if not (folder / "till.restoring").exists() and contents(folder) != before:
            # Stopped after the last step: it must be said to be done.
            assert isinstance(raised, restore.Finished), (at, raised)
            assert "restore is finished" in str(raised)
            assert read_totals(folder) == taken, at
        elif not (folder / "till.restoring").exists():
            stopped_before_it += 1
            assert contents(folder) == before, at
            if starts:
                assert opened(folder, tmp_path / "scratch") == was, at
        else:
            stopped_after_the_commit += 1
            assert isinstance(raised, restore.Unfinished), at
            assert "not finished" in str(raised) and "Do not move or delete" in str(raised)
            with pytest.raises(FileNotFoundError, match="did not finish"):
                open_trial(folder, [], demo.TAX)
            done = restore.restore(tmp_path / "unplugged", folder, never_asked)  # the backup is not needed now
            assert done.resumed and read_totals(folder) == taken, at
            assert read_key(folder / "till.key") == key
            asides = list(folder.glob("replaced-*"))
            assert len(asides) == (1 if old else 0), (at, asides)
            if old:
                assert done.kept in (None, asides[0])
                assert all((asides[0] / name).read_bytes() == data for name, data in old.items()), at
            assert not (folder / "till.restoring").exists()
        shutil.rmtree(folder)
    else:
        pytest.fail("the restore never ran to its end")
    assert stopped_before_it and stopped_after_the_commit


def test_files_left_by_a_restore_that_never_committed_are_cleared_under_the_lock(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
) -> None:
    folder, copy, _, taken = shop
    part = folder / "till.restoring.part"
    part.mkdir()
    (part / "till.db").write_bytes(b"half a copy")
    till, _ = open_past_setup(folder)  # it never committed, so the till opens
    with pytest.raises(TillInUse):
        restore.restore(copy, folder, never_asked)
    assert (part / "till.db").exists()
    till.close()
    with pytest.raises(restore.RestoreError, match="restore's own"):
        restore.restore(part / "till.db", folder, never_asked)
    restore.restore(copy, folder, never_asked)
    assert not part.exists() and read_totals(folder) == taken


@pytest.mark.skipif(os.name == "nt", reason="making a link needs a privilege on Windows")
def test_a_key_link_that_leads_nowhere_is_moved_aside_not_removed(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    folder, copy, key, taken = shop
    (folder / "till.key").unlink()
    (folder / "till.key").symlink_to(tmp_path / "on a drive that is not plugged in")
    done = restore.restore(copy, folder, lambda: recovery_text(key))
    assert done.kept is not None and (done.kept / "till.key").is_symlink()
    assert read_totals(folder) == taken


def stop_at(target: Path) -> Callable[[Path, Path], Path]:
    """A rename that is interrupted on its way to `target`."""
    real = Path.rename

    def rename(path: Path, to: Path) -> Path:
        if Path(to) == target:
            raise KeyboardInterrupt
        return real(path, to)

    return rename


def test_the_command_finishes_an_earlier_restore_first_and_says_so(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, copy, _, taken = shop
    with monkeypatch.context() as patch:
        real = Path.rename

        def stop(path: Path, target: Path) -> Path:
            if Path(target) == folder / "till.db":
                raise KeyboardInterrupt
            return real(path, target)

        patch.setattr(Path, "rename", stop)
        try:
            status = main(["--restore", str(copy), "--trial", str(folder)])
        except KeyboardInterrupt:  # would stop the whole test run
            pytest.fail("the interrupt was not caught")
        assert status == 1
    said = capsys.readouterr().err
    assert "not finished" in said and "Nothing was restored" not in said
    assert main(["--restore", str(copy), "--trial", str(folder)]) == 0
    assert "had not finished" in capsys.readouterr().out
    assert read_totals(folder) == taken


@pytest.mark.parametrize("at", ["checking what was put back", "after the last step"])
def test_the_command_never_says_nothing_was_restored_once_something_was(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    at: str,
) -> None:
    folder, copy, _, taken = shop
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", stop_at(folder / "till.db"))
        try:
            main(["--restore", str(copy), "--trial", str(folder)])
        except KeyboardInterrupt:
            pytest.fail("the interrupt was not caught")
    capsys.readouterr()

    def stop(*arguments: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        if at == "checking what was put back":
            patch.setattr(restore, "_checked", stop)
        else:
            real = Path.rmdir

            def removed(path: Path) -> None:
                real(path)
                stop()

            patch.setattr(Path, "rmdir", removed)
        try:
            status = main(["--restore", str(copy), "--trial", str(folder)])
        except KeyboardInterrupt:
            pytest.fail("the interrupt was not caught")
    said = capsys.readouterr()
    assert status == 1 and "Nothing was restored" not in said.err and "restore is finished" in said.err
    assert read_totals(folder) == taken


def test_a_finishing_run_that_cannot_name_the_old_files_still_says_to_keep_them(
    shop: tuple[Path, Path, bytes, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    folder, copy, _, _ = shop
    (folder / "till.restoring").mkdir()  # stopped between removing its note and removing it
    assert main(["--restore", str(copy), "--trial", str(folder)]) == 0
    assert "replaced-" in capsys.readouterr().out


def test_a_restore_to_a_drive_that_is_not_there_says_so(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, copy, _, _ = shop
    monkeypatch.setattr(Path, "exists", lambda path, **kwargs: False)  # as for Q:\\till where there is no Q:
    with pytest.raises(restore.RestoreError, match="no drive"):
        restore.restore(copy, tmp_path / "till", never_asked)


def test_figures_reads_readonly_backup_and_fails_cleanly_when_missing(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

    _, copy, key, taken = shop
    before = copy.read_bytes()
    if os.name != "nt":
        os.chmod(copy, 0o400)
    try:
        sales, total, _, tenders, _, _ = restore._figures(copy, key)
        assert sales == 2 and total == taken["sales"][1]
        assert dict(tenders) == dict(taken["tenders"])
        assert copy.read_bytes() == before
        assert not copy.with_name(f"{copy.name}-wal").exists()
        assert not copy.with_name(f"{copy.name}-shm").exists()
    finally:
        if os.name != "nt":
            os.chmod(copy, 0o600)

    missing = tmp_path / "missing.db"
    with pytest.raises(sqlcipher.OperationalError):
        restore._figures(missing, key)
    assert not missing.exists()


def test_verify_backup_isolated(shop, monkeypatch, capsys) -> None:
    folder, copy, key, _ = shop
    before = {p: p.read_bytes() for p in folder.parent.rglob("*") if p.is_file()}
    for supplied, status in ((key, 0), (bytes(32), 1)):
        phrase = recovery_text(supplied)
        monkeypatch.setattr(command.sys, "stdin", io.StringIO(phrase + "\n"))
        assert main(["--verify-backup", str(copy)]) == status
        output = capsys.readouterr()
        assert phrase not in output.out + output.err
        if status == 0:
            assert "Sales recorded: 2" in output.out
    assert before == {p: p.read_bytes() for p in folder.parent.rglob("*") if p.is_file()}


def test_rotate_only_after_confirmation_and_keep_previous_files(shop) -> None:
    folder, copy, key, taken = shop
    with pytest.raises(restore.RestoreError):
        restore.rotate_key(folder, lambda _: recovery_text(key))
    assert read_key(folder / "till.key") == key
    staged = folder / restore.PREPARING
    assert not staged.exists()
    staged.mkdir()
    impostor = staged / "till.db"
    impostor.mkdir()
    with pytest.raises(restore.RestoreError, match="Unexpected files"):
        restore.rotate_key(folder, lambda _: pytest.fail("Unexpected key prompt"))
    assert impostor.is_dir()
    impostor.rmdir()
    for suffix in ("", "-wal", "-shm", "-journal"):
        (staged / ("till.db" + suffix)).write_bytes(b"interrupted rotation")
    from napos.data.database import open_encrypted

    db = open_encrypted(folder / "till.db", key)
    try:
        for name in ("backup.last_good", "backup.folder", "backup.chosen_at", "backup.till"):
            db.execute("INSERT OR REPLACE INTO setting VALUES (?, '123')", (name,))
    finally:
        db.close()
    kept = restore.rotate_key(folder, lambda text: text)
    db = open_encrypted(folder / "till.db", read_key(folder / "till.key"))
    try:
        for name in ("backup.last_good", "backup.folder", "backup.chosen_at", "backup.till"):
            assert db.execute("SELECT value FROM setting WHERE name=?", (name,)).fetchone() == ("",)
    finally:
        db.close()
    assert not staged.exists()
    assert kept and read_key(kept / "till.key") == key
    assert read_key(folder / "till.key") != key
    assert read_totals(folder) == taken
    assert restore.verify_backup(copy, lambda: recovery_text(key)) == 2


def test_key_change_refuses_redirected_terminal(shop, monkeypatch, capsys) -> None:
    folder, _, key, _ = shop
    monkeypatch.setattr(command.sys, "stdin", io.StringIO(""))
    assert main(["--rotate-key", str(folder)]) == 1
    assert "private terminal" in capsys.readouterr().err
    assert read_key(folder / "till.key") == key


def test_health_reports_counts_without_files_or_secrets(shop, capsys) -> None:
    folder, _, key, _ = shop
    logs = folder / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "napos.log").write_text(
        "2026-01-01T01:00:00.123Z INFO napos start\ncontinued ERROR ignored\n2026-01-01T01:00:00.123Z ERROR napos "
        + recovery_text(key)
    )
    (logs / "crash.log").write_text("private trace")
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    assert main(["--health", str(folder)]) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload == {
        "status": "ok",
        "log_counts": {"WARNING": 0, "ERROR": 1, "CRITICAL": 0},
        "key_protection": inspect_key_protection(folder / "till.key"),
    }
    assert payload["key_protection"] in ("dpapi", "systemd-creds", "raw", "legacy-raw")
    assert before == {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_health_never_initializes_an_absent_till(tmp_path) -> None:
    missing = tmp_path / "missing"
    assert main(["--health", str(missing)]) == 1
    assert not missing.exists()


def test_health_rejects_missing_till_schema(shop, capsys) -> None:
    from napos.data.database import open_encrypted

    folder, _, key, _ = shop
    path = folder / "till.db"
    path.unlink()
    db = open_encrypted(path, key)
    try:
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
    finally:
        db.close()
    assert main(["--health", str(folder)]) == 1
    assert "incomplete till schema" in capsys.readouterr().out


def test_health_rejects_missing_setting_primary_key(shop, capsys) -> None:
    from napos.data.database import open_encrypted

    folder, _, key, _ = shop
    db = open_encrypted(folder / "till.db", key)
    try:
        db.execute("DROP TABLE setting")
        db.execute("CREATE TABLE setting(name TEXT, value TEXT NOT NULL)")
    finally:
        db.close()
    assert main(["--health", str(folder)]) == 1
    assert "incomplete till schema" in capsys.readouterr().out


@pytest.mark.parametrize("report_error", [False, True])
def test_rotation_interruption_after_rename_reports_pending_restore(shop, monkeypatch, report_error) -> None:
    folder, _, _, taken = shop
    rename = Path.rename

    def interrupt(path, target):
        result = rename(path, target)
        if target == folder / restore.RESTORING:
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        with pytest.raises(restore.Unfinished, match="Run napos --resume"):
            restore.rotate_key(folder, lambda text: text)
    assert (folder / restore.RESTORING).is_dir()
    with pytest.raises(restore.Unfinished, match="Run napos --resume"):
        restore.rotate_key(folder, lambda text: text)
    staged_key = folder / restore.RESTORING / "till.key"
    marker = staged_key.parent / "replaced"
    original = marker.read_bytes()
    marker.write_bytes(b"damaged")
    with pytest.raises(restore.Unfinished, match="Invalid maintenance note"):
        restore.resume_pending(folder)
    assert staged_key.is_file()
    marker.write_bytes(original)
    for name in ("unexpected", "till.db-wal", "till.db-journal"):
        extra = staged_key.parent / name
        extra.write_bytes(b"unexpected")
        with pytest.raises(restore.Unfinished, match="Unexpected"):
            restore.resume_pending(folder)
        assert staged_key.is_file()
        extra.unlink()
    held = staged_key.rename(folder / "held.key")
    with pytest.raises(restore.Unfinished):
        restore.resume_pending(folder)
    assert (folder / restore.RESTORING / "till.db").is_file()
    held.rename(staged_key)
    with monkeypatch.context() as patch:
        patch.setattr(restore, "has_till_schema", lambda *args: False)
        with pytest.raises(restore.Unfinished, match="schema"):
            restore.resume_pending(folder)
    assert staged_key.is_file()
    if report_error:
        with monkeypatch.context() as patch:
            patch.setattr(restore, "_checked", lambda *args: (_ for _ in ()).throw(OSError("read failed")))
            with pytest.raises(restore.Finished, match=r"Keep the new recovery key.*replaced-rotation"):
                restore.resume_pending(folder)
    else:
        assert restore.resume_pending(folder).rotated
    assert main(["--resume", str(folder)]) == 1
    assert read_totals(folder) == taken


def test_backup_verification_refuses_missing_settings_table(shop) -> None:
    from napos.data.database import open_encrypted

    _, copy, key, _ = shop
    db = open_encrypted(copy, key)
    try:
        db.execute("DROP TABLE setting")
    finally:
        db.close()
    with pytest.raises(restore.RestoreError, match="schema"):
        restore.verify_backup(copy, lambda: recovery_text(key))


def test_backup_verification_refuses_version_behind_schema(shop) -> None:
    from napos.data.database import open_encrypted

    _, copy, key, _ = shop
    db = open_encrypted(copy, key)
    try:
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS) - 1}")
    finally:
        db.close()
    with pytest.raises(restore.RestoreError, match="schema"):
        restore.verify_backup(copy, lambda: recovery_text(key))


def test_rotation_refuses_missing_settings_before_confirmation(shop) -> None:
    from napos.data.database import open_encrypted

    folder, _, key, _ = shop
    db = open_encrypted(folder / "till.db", key)
    try:
        db.execute("DROP TABLE setting")
    finally:
        db.close()
    with pytest.raises(restore.RestoreError, match="schema"):
        restore.rotate_key(folder, lambda _: pytest.fail("Unexpected key change"))


def test_backup_rechecks_journal_after_recovery_prompt(shop) -> None:
    _, copy, key, _ = shop

    def prompt() -> str:
        copy.with_name(copy.name + "-journal").touch()
        return recovery_text(key)

    with pytest.raises(restore.RestoreError, match="standalone"):
        restore.verify_backup(copy, prompt)


def test_backup_checks_application_objects_with_similar_sqlite_prefix(shop) -> None:
    from napos.data.database import open_encrypted

    _, copy, key, _ = shop
    db = open_encrypted(copy, key)
    try:
        db.execute("CREATE TABLE sqliteCustom(id INTEGER)")
    finally:
        db.close()
    with pytest.raises(restore.RestoreError, match="schema"):
        restore.verify_backup(copy, lambda: recovery_text(key))


def test_health_skips_logs_while_till_is_in_use(shop, monkeypatch, capsys) -> None:
    from napos.data.lock import FolderLock
    from napos.services import health

    folder, _, _, _ = shop
    monkeypatch.setattr(health, "log_counts", lambda _: pytest.fail("Read an active log"))
    lock = FolderLock(folder)
    try:
        assert main(["--health", str(folder)]) == 1
        assert '"log_counts": null' in capsys.readouterr().out
    finally:
        lock.release()


def test_rotation_leaves_unrelated_directory_untouched(tmp_path) -> None:
    with pytest.raises(restore.RestoreError, match="existing till"):
        restore.rotate_key(tmp_path, lambda _: pytest.fail("Unexpected key prompt"))
    assert not list(tmp_path.iterdir())


def test_unavailable_health_logs_are_distinct_from_empty_logs(tmp_path: Path) -> None:
    from napos.services.health import log_counts

    assert log_counts(tmp_path) is None
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "napos.log").touch()
    assert log_counts(tmp_path) == {"WARNING": 0, "ERROR": 0, "CRITICAL": 0}


def test_rotation_refuses_invalid_pending_marker(tmp_path: Path) -> None:
    marker = tmp_path / restore.RESTORING
    marker.write_bytes(b"unexpected")
    with pytest.raises(restore.RestoreError, match="Invalid pending"):
        restore.rotate_key(tmp_path, lambda _: pytest.fail("Unexpected key prompt"))
    assert marker.read_bytes() == b"unexpected"


def test_verify_rejects_disposable_backup_before_key_prompt(tmp_path: Path) -> None:
    partial = tmp_path / "till.db.partial-1234abcd"
    partial.touch()
    with pytest.raises(restore.RestoreError, match="finished backup"):
        restore.verify_backup(partial, lambda: pytest.fail("Unexpected key prompt"))


def test_verify_rejects_modified_source(shop, monkeypatch) -> None:
    from napos.services import restore

    _, backup, key, _ = shop
    copy = restore.shutil.copyfileobj

    def modify(source, target):
        copy(source, target)
        with backup.open("ab") as changed:
            changed.write(b"changed")

    monkeypatch.setattr(restore.shutil, "copyfileobj", modify)
    with pytest.raises(restore.RestoreError, match="changed"):
        restore.verify_backup(backup, lambda: recovery_text(key))


def test_health_rejects_source_changed_during_copy(shop, monkeypatch) -> None:
    from napos.services.health import check_health

    folder, _, _, _ = shop
    copy = restore.shutil.copyfileobj

    def modify(source, target):
        copy(source, target)
        with (folder / restore.DATABASE).open("ab") as changed:
            changed.write(b"changed")

    monkeypatch.setattr(restore.shutil, "copyfileobj", modify)
    assert check_health(folder) == (
        "database or key check failed",
        None,
        inspect_key_protection(folder / "till.key"),
    )


def test_rotation_reports_committed_switch_on_unlock_error(shop, monkeypatch) -> None:
    folder, _, old, _ = shop
    release = restore.FolderLock.release

    def fail(lock):
        release(lock)
        raise OSError("unlock failed")

    monkeypatch.setattr(restore.FolderLock, "release", fail)
    with pytest.raises(restore.Finished, match="Keep the new recovery key"):
        restore.rotate_key(folder, lambda text: text)
    assert read_key(folder / "till.key") != old


@pytest.mark.parametrize("working", [restore.PREPARING, restore.RESTORING])
def test_verification_rejects_restore_working_files_before_prompt(shop, working) -> None:
    folder, backup, _, _ = shop
    staged = folder / working / restore.DATABASE
    staged.parent.mkdir()
    staged.write_bytes(backup.read_bytes())
    with pytest.raises(restore.RestoreError, match="working directories"):
        restore.verify_backup(staged, lambda: pytest.fail("Unexpected key prompt"))


def test_rotation_refuses_replacement_during_confirmation(shop) -> None:
    folder, backup, old, _ = shop
    database = folder / restore.DATABASE

    def confirm(text):
        backup.replace(database)
        return text

    with pytest.raises(restore.RestoreError, match="changed"):
        restore.rotate_key(folder, confirm)
    assert read_key(folder / "till.key") == old
    assert not (folder / restore.RESTORING).exists()


@pytest.mark.parametrize("name", [restore.KEY, "unexpected"])
def test_rotation_rejects_changes_to_staging_during_confirmation(shop, name) -> None:
    folder, _, old, _ = shop

    def change(text):
        (folder / restore.PREPARING / name).write_bytes(old)
        return text

    with pytest.raises(restore.RestoreError):
        restore.rotate_key(folder, change)
    if name == "unexpected":
        assert (folder / restore.PREPARING / name).read_bytes() == old
    assert read_key(folder / "till.key") == old
    assert not (folder / restore.RESTORING).exists()


def test_rotation_does_not_create_lock_in_restore_directory(shop) -> None:
    folder, backup, key, _ = shop
    part = folder / restore.RESTORING
    part.mkdir()
    (part / restore.DATABASE).write_bytes(backup.read_bytes())
    (part / restore.KEY).write_bytes(key)
    with pytest.raises(restore.RestoreError, match="working directories"):
        restore.rotate_key(part, lambda _: pytest.fail("Unexpected key prompt"))
    assert not (part / "till.lock").exists()


@pytest.mark.parametrize("missing", [False, True])
def test_verify_refuses_working_database_before_prompt(shop, missing) -> None:
    folder, _, _, _ = shop
    if missing:
        (folder / "till.lock").touch()
        (folder / "till.key").unlink()
    with pytest.raises(restore.RestoreError, match="independent backup"):
        restore.verify_backup(folder / "till.db", lambda: pytest.fail("unexpected prompt"))


@pytest.mark.parametrize("name", ["backup.last_good", "backup.chosen_at"])
@pytest.mark.parametrize("value", ["invalid", "1e100", "nan"])
def test_health_rejects_invalid_backup_time(shop, name, value) -> None:
    from napos.data.database import open_encrypted

    folder, _, key, _ = shop
    db = open_encrypted(folder / "till.db", key)
    try:
        db.execute("INSERT OR REPLACE INTO setting(name, value) VALUES (?, ?)", (name, value))
        db.commit()
    finally:
        db.close()
    assert main(["--health", str(folder)]) == 1
    backup = folder / "snapshot.db"
    shutil.copyfile(folder / "till.db", backup)
    with pytest.raises(restore.RestoreError, match="timestamp"):
        restore.verify_backup(backup, lambda: recovery_text(key))


@pytest.mark.parametrize("closed", [False, True])
def test_recovery_input_without_console(monkeypatch, closed) -> None:
    from io import StringIO

    stream = StringIO()
    stream.close()
    monkeypatch.setattr(command.sys, "stdin", stream if closed else None)
    with pytest.raises(restore.RestoreError, match="input"):
        command.ask_recovery_key()


def test_rotation_reports_new_key_when_final_cleanup_is_interrupted(shop, monkeypatch) -> None:
    folder, _, _, taken = shop
    finish = restore._finish

    def interrupted(path):
        finish(path)
        raise KeyboardInterrupt

    monkeypatch.setattr(restore, "_finish", interrupted)
    with pytest.raises(restore.Finished, match="Keep the new recovery key"):
        restore.rotate_key(folder, lambda text: text)
    assert read_totals(folder) == taken


def test_copy_verification_uses_consistent_file_identity(tmp_path: Path) -> None:
    source = tmp_path / "source.db"
    source.write_bytes(b"sample")
    opened = restore._copy_private(source, tmp_path / "staged.db")
    restore._require_unchanged(source, opened)
    replacement = tmp_path / "replacement.db"
    replacement.write_bytes(b"sample")
    replacement.replace(source)
    with pytest.raises(restore.RestoreError, match="changed"):
        restore._require_unchanged(source, opened)
