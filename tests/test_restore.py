"""Putting a backup back, proven: sell, back up, restore, and compare what was taken."""

from __future__ import annotations

import errno
import io
import shutil
from pathlib import Path
from typing import Any

import pytest
from trial import open_past_setup

from napos import __main__ as command
from napos import demo
from napos.__main__ import main
from napos.data import keys
from napos.data.database import MIGRATIONS, backup
from napos.data.keys import read_key, recovery_text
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


@pytest.mark.parametrize("spoil", ["damaged", "other key", "newer", "not finished", "empty", "itself"])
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


def test_a_failure_part_way_puts_the_files_back(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, copy, _, _ = shop
    (folder / "till.db-wal").write_bytes(b"")
    before = contents(folder)
    real = Path.rename

    def fail(path: Path, target: Path) -> Path:
        if path.name == "till.db-wal" and path.parent == folder:
            raise OSError("the disk is failing")
        return real(path, target)

    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError, match="failing"):
        restore.restore(copy, folder, never_asked)
    assert contents(folder) == before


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


def fail_the_rename_into_place(monkeypatch: pytest.MonkeyPatch, folder: Path, error: BaseException) -> None:
    for how in ("rename", "replace"):
        real = getattr(Path, how)

        def fail(path: Path, target: Path, real: Any = real) -> Any:
            if path.name.startswith("till.db.restore-") and Path(target) == folder / "till.db":
                raise error
            return real(path, target)

        monkeypatch.setattr(Path, how, fail)


def test_a_failure_after_the_key_was_changed_puts_the_old_key_back(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, copy, key, _ = shop
    folder = new_computer(tmp_path)
    before = contents(folder)
    fail_the_rename_into_place(monkeypatch, folder, OSError("the disk is failing"))
    with pytest.raises(OSError, match="failing"):
        restore.restore(copy, folder, lambda: recovery_text(key))
    assert contents(folder) == before
    assert not list(folder.glob("replaced-*"))


def test_a_cut_after_the_key_was_changed_refuses_to_start_and_can_be_run_again(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, copy, key, taken = shop
    folder = new_computer(tmp_path)
    with monkeypatch.context() as cut:
        fail_the_rename_into_place(cut, folder, KeyboardInterrupt())
        cut.setattr(restore, "_put_back", lambda *arguments: None)  # a power cut undoes nothing
        with pytest.raises(KeyboardInterrupt):
            restore.restore(copy, folder, lambda: recovery_text(key))
    assert read_key(folder / "till.key") == key  # never without one, which would start a new ledger
    with pytest.raises(FileNotFoundError):
        open_trial(folder, [], demo.TAX)
    restore.restore(copy, folder, never_asked)
    assert read_totals(folder) == taken


# ----- failures late in a restore -----


def test_a_failure_once_the_backup_is_in_place_says_that_it_is(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, copy, _, taken = shop
    real = restore.sync_folder

    def fail(path: Path) -> None:
        if path == folder and (folder / "till.db").exists():
            raise OSError("the disk did not answer")
        real(path)

    with monkeypatch.context() as failing:
        failing.setattr(restore, "sync_folder", fail)
        assert main(["--restore", str(copy), "--trial", str(folder)]) == 1
    said = capsys.readouterr()
    (kept,) = folder.glob("replaced-*")
    assert "Nothing was restored" not in said.err
    assert "is in place" in said.err and kept.name in said.err and "did not answer" in said.err
    assert read_totals(folder) == taken


def test_a_cleanup_that_fails_does_not_undo_the_report(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, copy, _, _ = shop
    real = Path.unlink

    def fail(path: Path, missing_ok: bool = False) -> None:
        if ".restore-" in path.name and (folder / "till.db").exists() and list(folder.glob("replaced-*")):
            raise OSError("read-only file system")
        real(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", fail)
    assert restore.restore(copy, folder, never_asked).sales == 2


@pytest.mark.parametrize("at", ["moving aside", "into place"])
def test_files_that_cannot_be_put_back_are_reported(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    at: str,
) -> None:
    folder, copy, _, _ = shop
    (folder / "till.db-wal").write_bytes(b"")
    real = Path.rename

    def fail(path: Path, target: Path) -> Path:
        aside = at == "moving aside" and path == folder / "till.db-wal"
        place = at == "into place" and ".restore-" in path.name and Path(target) == folder / "till.db"
        back = path.name == "till.db" and path.parent != folder and Path(target) == folder / "till.db"
        if aside or place or back:
            raise OSError("the disk is failing")
        return real(path, target)

    monkeypatch.setattr(Path, "rename", fail)
    assert main(["--restore", str(copy), "--trial", str(folder)]) == 1
    said = capsys.readouterr().err
    (kept,) = folder.glob("replaced-*")
    assert (kept / "till.db").exists()
    assert "Nothing was restored" not in said
    assert "could not be put back" in said and kept.name in said


def test_files_left_by_a_restore_that_was_cut_off_are_removed_under_the_lock(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
) -> None:
    folder, copy, _, taken = shop
    stale = [
        folder / name
        for name in ("till.db.restore-0123abcd", "till.db.restore-0123abcd-wal", "till.key.restore-0123abcd")
    ]
    for path in stale:
        path.write_bytes(b"half a copy")
    till, _ = open_past_setup(folder)
    with pytest.raises(TillInUse):
        restore.restore(copy, folder, never_asked)
    assert all(path.exists() for path in stale)  # they may be another restore's, so not without the lock
    till.close()
    restore.restore(copy, folder, never_asked)
    assert not any(path.exists() for path in stale)
    assert read_totals(folder) == taken


def test_a_leftover_chosen_as_the_backup_is_not_removed_first(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
) -> None:
    folder, copy, _, taken = shop
    left = folder / "till.db.restore-0123abcd"
    shutil.copyfile(copy, left)
    restore.restore(left, folder, never_asked)
    assert read_totals(folder) == taken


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


# ----- a restore that fails leaves no key behind -----


@pytest.mark.parametrize("there", ["a database", "nothing"])
def test_a_failed_restore_takes_back_the_key_it_wrote(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, there: str
) -> None:
    folder, copy, key, _ = shop
    if there == "a database":
        (folder / "till.key").unlink()
    else:
        folder = tmp_path / "clean"
        folder.mkdir()
    before = contents(folder)
    fail_the_rename_into_place(monkeypatch, folder, OSError("the disk is failing"))
    with pytest.raises(OSError, match="failing"):
        restore.restore(copy, folder, lambda: recovery_text(key))
    assert contents(folder) == before


@pytest.mark.parametrize("cut", ["moving the log", "into place", "putting back", "writing the key"])
def test_a_till_folder_without_its_key_never_loses_its_database(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    """With neither a key nor a database, the next start would begin a new ledger."""
    folder, copy, key, taken = shop
    (folder / "till.key").unlink()
    (folder / "till.db-wal").write_bytes(b"left by a crash")
    with monkeypatch.context() as stopping:
        for how in ("rename", "replace"):
            real = getattr(Path, how)

            def fail(path: Path, target: Path, real: Any = real) -> Any:
                log = path == folder / "till.db-wal"
                place = path.name.startswith("till.db.restore-") and Path(target) == folder / "till.db"
                back = path.name == "till.db-wal" and Path(target) == folder / "till.db-wal"
                key_in = Path(target) == folder / "till.key"
                if (cut == "moving the log" and log) or (cut in ("into place", "putting back") and place):
                    raise KeyboardInterrupt
                if (cut == "putting back" and back) or (cut == "writing the key" and key_in):
                    raise KeyboardInterrupt
                return real(path, target)

            stopping.setattr(Path, how, fail)
        with pytest.raises(KeyboardInterrupt):
            restore.restore(copy, folder, lambda: recovery_text(key))
    assert (folder / "till.db").stat().st_size
    with pytest.raises(FileNotFoundError):
        open_trial(folder, [], demo.TAX)
    restore.restore(copy, folder, lambda: recovery_text(key))
    assert read_totals(folder) == taken


def test_a_key_that_cannot_be_written_leaves_the_backup_in_place_and_says_so(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, copy, key, taken = shop
    (folder / "till.key").unlink()
    old = (folder / "till.db").read_bytes()
    real = Path.rename

    def fail(path: Path, target: Path) -> Path:
        if Path(target) == folder / "till.key":
            raise OSError("the disk is failing")
        return real(path, target)

    with monkeypatch.context() as failing:
        failing.setattr(Path, "rename", fail)
        done = restore.restore(copy, folder, lambda: recovery_text(key))
    assert "till.key could not be written" in done.unconfirmed and "again" in done.unconfirmed
    assert done.kept is not None and (done.kept / "till.db").read_bytes() == old
    restore.restore(copy, folder, lambda: recovery_text(key))
    assert read_totals(folder) == taken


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


def test_a_key_that_was_written_but_not_confirmed_is_taken_back(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, copy, key, _ = shop
    folder = tmp_path / "clean"
    folder.mkdir()
    real = keys.sync_folder

    def fail(path: Path) -> None:
        if path == folder and list(folder.glob("till.key*")):
            raise OSError("the disk did not answer")
        real(path)

    monkeypatch.setattr(keys, "sync_folder", fail)
    with pytest.raises(OSError, match="did not answer"):
        restore.restore(copy, folder, lambda: recovery_text(key))
    assert contents(folder) == {}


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
    with pytest.raises(restore.RestoreError, match="cannot be restored.*no such column") as refused:
        restore.restore(copy, folder, never_asked)
    assert "disk" not in str(refused.value).replace(str(copy), "")
    assert contents(folder) == before


def test_a_key_link_that_leads_nowhere_is_left_alone(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    folder, copy, key, _ = shop
    (folder / "till.key").unlink()
    (folder / "till.key").symlink_to(tmp_path / "on a drive that is not plugged in")
    with pytest.raises(restore.RestoreError, match="link"):
        restore.restore(copy, folder, lambda: recovery_text(key))
    assert (folder / "till.key").is_symlink()


def test_a_database_that_cannot_be_copied_aside_leaves_nothing_behind(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, copy, key, _ = shop
    (folder / "till.key").unlink()
    before = contents(folder)
    real = shutil.copyfileobj

    def no_room(incoming: Any, outgoing: Any, *arguments: Any) -> None:
        if any(folder.glob("replaced-*/till.db")):
            outgoing.write(incoming.read(100))
            raise OSError(errno.ENOSPC, "No space left on device")
        real(incoming, outgoing, *arguments)

    monkeypatch.setattr(shutil, "copyfileobj", no_room)
    with pytest.raises(OSError, match="No space"):
        restore.restore(copy, folder, lambda: recovery_text(key))
    assert contents(folder) == before
    assert not list(folder.glob("replaced-*"))


def test_the_figures_name_the_ways_of_paying(
    shop: tuple[Path, Path, bytes, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    folder, copy, key, _ = shop
    db = sqlcipher.connect(str(copy), isolation_level=None)
    db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    db.execute("INSERT INTO payment_method VALUES ('other-3fa91c22', 'Market token', 0, 0, 0, 0, 1)")
    db.execute("UPDATE payment SET method = 'other-3fa91c22' WHERE method = 'Debit'")
    db.execute("UPDATE payment SET method = 'other-gone' WHERE method = 'Cash'")
    db.close()
    assert main(["--restore", str(copy), "--trial", str(folder)]) == 0
    said = capsys.readouterr().out
    assert "Market token: $" in said and "other-3fa91c22" not in said
    assert "other-gone: $" in said  # nothing better to call it


@pytest.mark.parametrize("key_put_back_by_hand", [False, True])
def test_a_till_without_its_key_does_not_open_after_a_restore_was_cut_off(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, key_put_back_by_hand: bool
) -> None:
    """Its log is aside by then, and the sales in it would be left out."""
    folder, copy, key, taken = shop
    (folder / "till.key").unlink()
    (folder / "till.db-wal").write_bytes(b"sales not yet in the database")
    with monkeypatch.context() as cut:
        fail_the_rename_into_place(cut, folder, KeyboardInterrupt())
        cut.setattr(restore, "_put_back", lambda *arguments: None)  # a power cut undoes nothing
        with pytest.raises(KeyboardInterrupt):
            restore.restore(copy, folder, lambda: recovery_text(key))
    assert not (folder / "till.db-wal").exists() and (folder / "till.db").exists()
    if key_put_back_by_hand:  # what startup would otherwise ask for
        (folder / "till.key").write_bytes(key)
    with pytest.raises(FileNotFoundError, match="restore .* did not finish"):
        open_trial(folder, [], demo.TAX)
    restore.restore(copy, folder, lambda: recovery_text(key))
    assert read_totals(folder) == taken


def test_a_restore_that_fails_leaves_the_till_free_to_open(
    shop: tuple[Path, Path, bytes, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, copy, key, _ = shop
    (folder / "till.key").unlink()
    before = contents(folder)
    with monkeypatch.context() as failing:
        fail_the_rename_into_place(failing, folder, OSError("the disk is failing"))
        with pytest.raises(OSError, match="failing"):
            restore.restore(copy, folder, lambda: recovery_text(key))
    assert contents(folder) == before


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
