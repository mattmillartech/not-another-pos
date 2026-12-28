"""Putting a backup back, proven: sell, back up, restore, and compare what was taken."""

from __future__ import annotations

import io
import shutil
from pathlib import Path
from typing import Any

import pytest
from trial import open_past_setup

from napos import demo
from napos.__main__ import main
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
    with pytest.raises(restore.RestoreError):
        restore.restore(copy, folder, never_asked)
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
