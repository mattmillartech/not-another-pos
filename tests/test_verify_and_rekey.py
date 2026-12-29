"""Tests for offline backup verification (--verify-backup) and crash-safe key rotation (--rekey)."""

from __future__ import annotations

import io
import os
import shutil
import stat
from pathlib import Path
from typing import Any

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from trial import open_past_setup

from napos import __main__ as command
from napos import demo
from napos.__main__ import LaunchOptions, main, parse_args
from napos.data import keys
from napos.data.database import MIGRATIONS, WrongKey, _export, backup, check_copy
from napos.data.keys import key_from_recovery, read_key, recovery_text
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


def refund(till: Till, number: int) -> None:
    quantities = [line.quantity for line in till.past_sale(number).lines]
    quote = till.quotes(number, quantities, False)[0]
    till.refund(f"refund-{number}", number, "Alex", "Changed mind", quote, frozenset(), False)


def totals(till: Till) -> dict[str, Any]:
    query = till.store.db.execute
    return {
        "sales": query("SELECT count(*), sum(total), sum(rounding) FROM sale").fetchone(),
        "lines": query("SELECT product_key, sum(quantity), sum(net) FROM sale_line GROUP BY 1 ORDER BY 1").fetchall(),
        "tenders": query("SELECT method, sum(applied) FROM payment GROUP BY 1 ORDER BY 1").fetchall(),
        "version": query("PRAGMA user_version").fetchone()[0],
    }


def read_totals(folder: Path) -> dict[str, Any]:
    till, _ = open_past_setup(folder)
    try:
        return totals(till)
    finally:
        till.close()


def contents(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file() and path.name != "till.lock"}


@pytest.fixture
def shop(tmp_path: Path) -> tuple[Path, Path, bytes, dict[str, Any]]:
    """A till with sales, a refund, and an invoice payment, backed up and closed."""
    folder, copy = tmp_path / "till", tmp_path / "backups" / "copy.db"
    copy.parent.mkdir(parents=True)
    till, _ = open_past_setup(folder)
    sell(till, 1, "bread", "coffee")
    sell(till, 2, "pie", card=True)
    refund(till, 2)
    inv_sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    inv_sale.add(till.products["bread"])
    inv_sale.pay_invoice(inv_sale.due, "Maple Hall")
    inv_number = till.complete("checkout-3", "Alex", inv_sale)
    with till.store.db:
        till.store.db.execute(
            "INSERT INTO invoice_payment VALUES (NULL, 'paid-3', '2026-03-14T10:00:00+00:00', ?, 'Cash', ?, ?, '',"
            " 'Alex', 'Alex', NULL)",
            (inv_number, inv_sale.total, inv_sale.total),
        )
    taken = totals(till)
    key = read_key(folder / "till.key")
    backup(folder / "till.db", copy, key)
    till.close()
    return folder, copy, key, taken


# ----- CLI argument parsing -----


def test_parse_args_verify_backup_and_rekey(tmp_path: Path) -> None:
    backup_file = tmp_path / "backup.db"
    key_file = tmp_path / "till.key"
    till_dir = tmp_path / "till"

    assert parse_args(["--verify-backup", str(backup_file)]) == LaunchOptions(
        mode="trial", verify_backup=backup_file, key_file=None
    )
    assert parse_args(["--verify-backup", str(backup_file), "--key", str(key_file)]) == LaunchOptions(
        mode="trial", verify_backup=backup_file, key_file=key_file
    )
    assert parse_args(["--rekey", str(till_dir)]) == LaunchOptions(mode="trial", rekey=till_dir)


@pytest.mark.parametrize(
    "arguments",
    [
        ["--verify-backup", "b.db", "--demo"],
        ["--verify-backup", "b.db", "--trial", "/tmp/till"],
        ["--verify-backup", "b.db", "--fullscreen"],
        ["--verify-backup", "b.db", "--agent-dir", "/tmp/agent"],
        ["--verify-backup", "b.db", "--restore", "other.db"],
        ["--verify-backup", "b.db", "--rekey", "/tmp/till"],
        ["--verify-backup", "b.db", "--sample-payouts"],
        ["--verify-backup", "b.db", "--web-admin", "/tmp/web"],
        ["--rekey", "/tmp/till", "--demo"],
        ["--rekey", "/tmp/till", "--trial", "/tmp/till"],
        ["--rekey", "/tmp/till", "--fullscreen"],
        ["--rekey", "/tmp/till", "--agent-dir", "/tmp/agent"],
        ["--rekey", "/tmp/till", "--restore", "b.db"],
        ["--rekey", "/tmp/till", "--sample-payouts"],
        ["--rekey", "/tmp/till", "--key", "till.key"],
        ["--rekey", "/tmp/till", "--web-admin", "/tmp/web"],
        ["--demo", "--key", "till.key"],
        ["--trial", "/tmp/till", "--key", "till.key"],
        ["--restore", "b.db", "--trial", "/tmp/till", "--key", "till.key"],
    ],
)
def test_parse_args_rejects_invalid_verify_and_rekey_combinations(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        parse_args(arguments)
    assert exc.value.code == 2


# ----- --verify-backup -----


def test_verify_backup_with_key_file_is_strictly_readonly_and_prints_figures(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, copy, key, taken = shop
    key_file = folder / "till.key"
    backup_stat_before = copy.stat()
    backup_bytes_before = copy.read_bytes()
    backup_dir_before = sorted(p.name for p in copy.parent.iterdir())
    till_dir_before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir() if p.is_file()}

    if os.name != "nt":
        os.chmod(copy, 0o400)
        os.chmod(copy.parent, 0o500)
    try:
        status = main(["--verify-backup", str(copy), "--key", str(key_file)])
    finally:
        if os.name != "nt":
            os.chmod(copy.parent, 0o700)
            os.chmod(copy, 0o600)

    assert status == 0
    out = capsys.readouterr()
    assert f"Verified {taken['sales'][0]} sales" in out.out
    assert "(UTC)." in out.out
    assert "Cash:" in out.out
    assert "Debit:" in out.out
    assert "Refunded by Debit:" in out.out
    assert "Invoices paid by Cash:" in out.out
    assert key.hex() not in (out.out + out.err).lower().replace(" ", "")

    # Verify zero writes to backup, its parent directory, and the till directory
    assert copy.read_bytes() == backup_bytes_before
    assert copy.stat().st_mtime_ns == backup_stat_before.st_mtime_ns
    assert sorted(p.name for p in copy.parent.iterdir()) == backup_dir_before
    till_dir_after = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir() if p.is_file()}
    assert till_dir_after == till_dir_before


def test_verify_backup_with_stdin_recovery_key_succeeds(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, copy, key, taken = shop
    before_mtime = copy.stat().st_mtime_ns
    before_bytes = copy.read_bytes()
    monkeypatch.setattr("sys.stdin", io.StringIO(recovery_text(key) + "\n"))

    status = main(["--verify-backup", str(copy)])

    assert status == 0
    out = capsys.readouterr()
    assert f"Verified {taken['sales'][0]} sales" in out.out
    assert "Refunded by Debit:" in out.out
    assert "Invoices paid by Cash:" in out.out
    assert key.hex() not in (out.out + out.err).lower().replace(" ", "")
    assert copy.read_bytes() == before_bytes
    assert copy.stat().st_mtime_ns == before_mtime


@pytest.mark.parametrize("spoil", ["wrong key", "damaged", "broken links", "newer", "not finished", "empty", "missing"])
def test_verify_backup_rejects_bad_backups_and_wrong_keys(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spoil: str,
) -> None:
    folder, copy, key, _ = shop
    key_arg: list[str] = ["--key", str(folder / "till.key")]
    target = copy

    if spoil == "wrong key":
        key_arg = []
        monkeypatch.setattr("sys.stdin", io.StringIO(recovery_text(bytes(32)) + "\n"))
    elif spoil == "damaged":
        data = bytearray(copy.read_bytes())
        data[len(data) // 2] ^= 0xFF
        copy.write_bytes(data)
    elif spoil == "broken links":
        db = sqlcipher.connect(str(copy), isolation_level=None)
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("INSERT INTO invoice (sale_id, customer, note, amount) VALUES (999, 'No name', '', 100)")
        db.close()
    elif spoil == "newer":
        db = sqlcipher.connect(str(copy))
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
        db.close()
    elif spoil == "not finished":
        copy.with_name(f"{copy.name}-wal").write_bytes(b"later sales")
    elif spoil == "empty":
        copy.write_bytes(b"")
    elif spoil == "missing":
        target = tmp_path / "does-not-exist.db"

    status = main(["--verify-backup", str(target), *key_arg])
    err = capsys.readouterr().err
    assert status == 1
    assert "Backup verification failed." in err


def test_verify_backup_rejects_missing_key_file_and_aborted_prompt(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, copy, _, _ = shop
    assert main(["--verify-backup", str(copy), "--key", str(tmp_path / "missing.key")]) == 1
    assert "Could not read key file" in capsys.readouterr().err

    def abort(_prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(command, "in_terminal", lambda _stream: True)
    monkeypatch.setattr(command.getpass, "getpass", abort)
    assert main(["--verify-backup", str(copy)]) == 1
    assert "No recovery key was given." in capsys.readouterr().err


# ----- _export() with destination_key -----


def test_export_with_destination_key_reencrypts_and_preserves_user_version(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    folder, _, old_key, taken = shop
    new_key = os.urandom(32)
    dest = tmp_path / "reencrypted.db"

    version, sales = _export(str(folder / "till.db"), dest, old_key, destination_key=new_key)

    assert version == taken["version"]
    assert sales == taken["sales"][0]
    assert check_copy(dest, new_key) == (taken["version"], taken["sales"][0])
    with pytest.raises(WrongKey):
        check_copy(dest, old_key)


# ----- --rekey DIR -----


def test_rekey_rotates_key_and_database_preserves_data_and_prints_recovery_key(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, old_backup, old_key, taken = shop

    status = main(["--rekey", str(folder)])

    assert status == 0
    out = capsys.readouterr().out
    new_key = read_key(folder / "till.key")
    assert new_key != old_key
    assert len(new_key) == 32
    if os.name != "nt":
        assert stat.S_IMODE((folder / "till.key").stat().st_mode) == 0o600

    # Output contains reconciliation figures, new recovery key, and operator reminders
    assert f"Rotated key for {taken['sales'][0]} sales" in out
    assert f"New recovery key: {recovery_text(new_key)}" in out
    assert key_from_recovery(recovery_text(new_key)) == new_key
    assert "Older backups" in out
    assert "replaced-" in out

    # Rotated database rejects old key, accepts new key, and preserves all data and user_version
    with pytest.raises(WrongKey):
        check_copy(folder / "till.db", old_key)
    assert check_copy(folder / "till.db", new_key) == (taken["version"], taken["sales"][0])
    assert read_totals(folder) == taken

    # Old key and database were moved into replaced-*
    replaced = list(folder.glob("replaced-*"))
    assert len(replaced) == 1
    assert (replaced[0] / "till.key").read_bytes() == old_key
    assert (replaced[0] / "till.db").is_file()
    assert not (folder / "till.restoring").exists()
    assert not (folder / "till.restoring.part").exists()

    # Older backup still opens with the old key and not the new key
    assert check_copy(old_backup, old_key) == (taken["version"], taken["sales"][0])
    with pytest.raises(WrongKey):
        check_copy(old_backup, new_key)

    # Till opens and sells normally after rotation
    till, _ = open_past_setup(folder)
    try:
        sell(till, 4, "coffee")
        assert totals(till)["sales"][0] == taken["sales"][0] + 1
    finally:
        till.close()


def test_rekey_preserves_uncheckpointed_wal_sales(
    shop: tuple[Path, Path, bytes, dict[str, Any]], tmp_path: Path
) -> None:
    folder, _, old_key, _ = shop
    till, _ = open_past_setup(folder)
    sell(till, 4, "coffee")
    expected = totals(till)
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    for name in ("till.db", "till.db-wal", "till.db-shm", "till.key"):
        shutil.copyfile(folder / name, crashed / name)
    till.close()
    assert (crashed / "till.db-wal").stat().st_size > 0

    done = restore.rekey(crashed)

    new_key = read_key(crashed / "till.key")
    assert new_key != old_key
    assert done.recovery_key == recovery_text(new_key)
    assert read_totals(crashed) == expected
    assert done.kept is not None
    assert {"till.key", "till.db"}.issubset({p.name for p in done.kept.iterdir()})
    assert not (crashed / "till.db-wal").exists() and not (crashed / "till.db-shm").exists()
    assert read_totals(done.kept) == expected


def test_rekey_refuses_while_till_holds_folder_lock(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, _, old_key, taken = shop
    till, _ = open_past_setup(folder)
    try:
        before_key = (folder / "till.key").read_bytes()
        with pytest.raises(TillInUse):
            restore.rekey(folder)
        assert main(["--rekey", str(folder)]) == 1
        assert "Nothing was changed." in capsys.readouterr().err
        assert (folder / "till.key").read_bytes() == before_key == old_key
        assert not list(folder.glob("replaced-*"))
        assert totals(till) == taken
    finally:
        till.close()


def test_rekey_refuses_another_account_and_missing_files(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder, _, _, _ = shop
    before = contents(folder)
    (folder / "till.lock").unlink(missing_ok=True)
    monkeypatch.setattr(restore, "_account", lambda: restore._owner(folder) + 1)
    with pytest.raises(restore.RestoreError, match="another account"):
        restore.rekey(folder)
    assert not (folder / "till.lock").exists()
    assert contents(folder) == before

    monkeypatch.undo()
    with pytest.raises(restore.RestoreError, match="not a till folder"):
        restore.rekey(tmp_path / "nonexistent")
    assert not (tmp_path / "nonexistent").exists()

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(restore.RestoreError, match="missing or empty"):
        restore.rekey(empty_dir)


def test_rekey_crash_after_commit_blocks_startup_and_resumes_cleanly(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, _, old_key, taken = shop
    real_rename = Path.rename

    def crash_before_db_swap(path: Path, target: Path) -> Path:
        if Path(target) == folder / "till.db":
            raise OSError("simulated power loss")
        return real_rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", crash_before_db_swap)
        status = main(["--rekey", str(folder)])

    assert status == 1
    err = capsys.readouterr().err
    assert "not finished" in err and "Nothing was changed" not in err
    assert (folder / "till.restoring").is_dir()

    # Till refuses to start while till.restoring exists
    with pytest.raises(FileNotFoundError, match="did not finish"):
        open_trial(folder, [], demo.TAX)

    # Re-running --rekey finishes cleanly and prints the new recovery key
    assert main(["--rekey", str(folder)]) == 0
    out = capsys.readouterr().out
    new_key = read_key(folder / "till.key")
    assert new_key != old_key
    assert "had not finished" in out
    assert f"New recovery key: {recovery_text(new_key)}" in out
    assert not (folder / "till.restoring").exists()
    assert read_totals(folder) == taken
    with pytest.raises(WrongKey):
        check_copy(folder / "till.db", old_key)


class RekeyFaults:
    """Fail the `at`-th filesystem mutation under `folder` during rekey."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path, at: int, error: type[BaseException]) -> None:
        self.folder, self.at, self.error, self.count = folder, at, error, 0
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
                    raise self.error("stopped here")
            return real(*arguments, **options)

        monkeypatch.setattr(owner, name, call)


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_rekey_stopped_anywhere_changes_nothing_or_resumes_cleanly(
    shop: tuple[Path, Path, bytes, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    shop_folder, _, old_key, taken = shop
    before = contents(shop_folder)
    stopped_before = stopped_after = 0

    for at in range(100):
        folder = tmp_path / f"rekey-run-{at}"
        shutil.copytree(shop_folder, folder)
        raised: BaseException | None = None
        with monkeypatch.context() as patch:
            faults = RekeyFaults(patch, folder, at, error)
            try:
                restore.rekey(folder)
            except (OSError, KeyboardInterrupt, restore.RestoreError, restore.Unfinished, restore.Finished) as caught:
                raised = caught
        if not faults.fired:
            assert raised is None
            assert read_key(folder / "till.key") != old_key
            assert read_totals(folder) == taken
            break
        assert raised is not None, f"failure at {at} was swallowed"
        if not (folder / "till.restoring").exists() and contents(folder) != before:
            assert isinstance(raised, restore.Finished), (at, raised)
            assert read_key(folder / "till.key") != old_key
            assert read_totals(folder) == taken
        elif not (folder / "till.restoring").exists():
            stopped_before += 1
            assert contents(folder) == before, at
            assert read_key(folder / "till.key") == old_key
            assert read_totals(folder) == taken
        else:
            stopped_after += 1
            assert isinstance(raised, restore.Unfinished), (at, raised)
            with pytest.raises(FileNotFoundError, match="did not finish"):
                open_trial(folder, [], demo.TAX)
            resumed = restore.rekey(folder)
            new_key = read_key(folder / "till.key")
            assert resumed.resumed
            assert new_key != old_key
            assert resumed.recovery_key == recovery_text(new_key)
            assert read_totals(folder) == taken
            assert not (folder / "till.restoring").exists()
        shutil.rmtree(folder)
    else:
        pytest.fail("rekey never ran to completion")
    assert stopped_before and stopped_after
