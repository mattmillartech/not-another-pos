"""Automatic backups: when one is taken, what is kept, and what the till says when it cannot."""

from __future__ import annotations

import concurrent.futures
import errno
import logging
import os
import re
import shutil
import stat
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple, Self, cast

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from trial import open_past_setup
from ui_helpers import admin

from napos.data import database, lock, permissions
from napos.data.database import check_copy
from napos.data.keys import read_key
from napos.domain.sale import Sale
from napos.services import backups
from napos.services.till import Till
from napos.ui import backing_up, importing
from napos.ui.controller import Controller, demo_till

START = datetime(2026, 3, 14, 10, 0).timestamp()
# rule20-cite: the pause trial.wait_for_passcode already takes between two rounds of Qt events
PUMP = 0.005


class _DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def sell(till: Till, number: int, product: str = "bread") -> None:
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    sale.add(till.products[product])
    sale.pay_exact("Cash", sale.due)
    till.complete(f"checkout-{number}", "Alex", sale)


def copies(folder: Path) -> list[Path]:
    return sorted(folder.glob("napos-*.db"))


def working(app: Controller) -> bool:
    """Whether a background backup job is still queued or running."""
    return bool(app._bg_callbacks)


@pytest.fixture
def till(tmp_path: Path) -> Iterator[Till]:
    opened, _ = open_past_setup(tmp_path / "till")
    yield opened
    opened.close()


# ----- the rules -----


def test_a_snapshot_is_due_after_the_interval_and_retried_sooner_after_a_failure() -> None:
    assert backups.due(None, None, START)
    assert not backups.due(START, None, START + backups.SNAPSHOT_EVERY - 1)
    assert backups.due(START, None, START + backups.SNAPSHOT_EVERY)
    assert not backups.due(None, START, START + backups.RETRY_EVERY - 1)
    assert backups.due(START, START, START + backups.RETRY_EVERY)
    assert backups.due(START, None, START - 60)  # the clock was put back


def test_overdue_without_a_folder_or_a_recent_good_backup() -> None:
    assert backups.overdue(None, START)
    assert not backups.overdue(START, START + backups.OVERDUE_AFTER - 1)
    assert backups.overdue(START, START + backups.OVERDUE_AFTER)
    assert backups.overdue(START, START - 3600)


def test_rotation_keeps_the_newest_and_the_last_of_each_day() -> None:
    first = datetime(2026, 1, 1, 9, 0)
    per_day = backups.KEEP_SNAPSHOTS // 2 + 1
    names = [
        backups.name_for((first + timedelta(days=day, minutes=10 * copy)).timestamp())
        for day in range(backups.KEEP_DAYS + 5)
        for copy in range(per_day)
    ]
    doomed = set(backups.doomed([*names, "napos-notes.db", "till.db", "sales.csv"], names[-1]))
    kept = [name for name in names if name not in doomed]
    assert not doomed - set(names)  # nothing the till did not name
    assert kept[-backups.KEEP_SNAPSHOTS :] == names[-backups.KEEP_SNAPSHOTS :]
    closing = names[per_day - 1 :: per_day]
    assert [name for name in closing if name in doomed] == closing[: -backups.KEEP_DAYS]
    older = [name for name in kept if name < names[-backups.KEEP_SNAPSHOTS]]
    assert set(older) <= set(closing)


def test_rotation_never_removes_the_copy_just_made_when_the_clock_is_behind() -> None:
    newer = [backups.name_for(START + 86400 * 40 + 60 * copy) for copy in range(backups.KEEP_SNAPSHOTS)]
    made = backups.name_for(START)
    days = [backups.name_for(START + 86400 * day) for day in range(1, backups.KEEP_DAYS + 1)]
    assert made not in backups.doomed([*newer, *days, made], made)


# ----- the copies -----


def test_a_copy_reads_back_with_the_key_and_the_key_is_never_copied(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    sell(till, 1)
    folder = backups.prepare(tmp_path, till.backups.till_folder, "abc123")
    assert folder == tmp_path / "napos-backups-abc123"
    till.backups.chosen(folder, START)
    till.backups.job(START)()
    (copy,) = folder.iterdir()
    assert copy.name == backups.name_for(START)
    assert check_copy(copy, read_key(tmp_path / "till" / "till.key"))[0] > 0
    assert (tmp_path / "till" / "till.key").read_bytes() not in copy.read_bytes()


def test_a_copy_taken_while_selling_is_one_moment_of_the_ledger(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    for number in range(150):
        sell(till, number)
    till.backups.chosen(backups.prepare(tmp_path, till.backups.till_folder, "abc123"), START)
    jobs = [till.backups.job(START + turn) for turn in range(5)]
    failures: list[BaseException] = []

    def copy_often() -> None:
        try:
            for job in jobs:
                job()
        except BaseException as error:  # noqa: BLE001
            failures.append(error)

    worker = threading.Thread(target=copy_often, daemon=True)
    worker.start()
    number = 1000
    while worker.is_alive() and number < 3000:  # the till goes on selling for as long as the copies take
        sell(till, number)
        number += 1
    worker.join()  # rule20-signal: the thread exits when its five copies are done; its errors are collected
    assert not failures and number > 1000
    key = read_key(tmp_path / "till" / "till.key")
    assert till.backups.folder is not None
    for copy in copies(till.backups.folder):
        db = sqlcipher.connect(str(copy))
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        unmatched = db.execute(
            "SELECT count(*) FROM sale WHERE total <>"
            " (SELECT coalesce(sum(applied), 0) FROM payment WHERE sale_id = sale.id)"
            " OR id NOT IN (SELECT sale_id FROM sale_line)"
        ).fetchone()[0]
        db.close()
        assert unmatched == 0


def test_a_drive_that_is_not_there_is_an_error_and_is_not_made_again(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    till.backups.chosen(folder, START)
    shutil.rmtree(folder)
    with pytest.raises(backups.NotConnected, match="not connected"):
        till.backups.job(START)()
    assert not folder.exists()


def test_the_tills_own_folder_is_refused(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    for folder in (tmp_path / "till", tmp_path / "till" / "agent"):
        folder.mkdir(exist_ok=True)
        with pytest.raises(ValueError, match="other than the till's own"):
            backups.prepare(folder, till.backups.till_folder, "abc123")


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_a_linked_backup_subfolder_is_refused(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    subfolder = usb / "napos-backups-abc123"

    outside = tmp_path / "outside"
    outside.mkdir()
    os.chmod(outside, 0o755)
    subfolder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.prepare(usb, till.backups.till_folder, "abc123")
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755

    subfolder.unlink()
    subfolder.symlink_to(till.backups.till_folder, target_is_directory=True)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.prepare(usb, till.backups.till_folder, "abc123")

    subfolder.unlink()
    subfolder.symlink_to(tmp_path / "missing-target", target_is_directory=True)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.prepare(usb, till.backups.till_folder, "abc123")


def test_a_junction_backup_subfolder_is_refused(till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    subfolder = usb / "napos-backups-abc123"
    subfolder.mkdir()
    if os.name != "nt":
        os.chmod(subfolder, 0o755)
    resolved_subfolder = subfolder.resolve()
    monkeypatch.setattr(Path, "is_junction", lambda self: self == resolved_subfolder)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.prepare(usb, till.backups.till_folder, "abc123")
    if os.name != "nt":
        assert stat.S_IMODE(subfolder.stat().st_mode) == 0o755


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_snapshot_refuses_a_symlinked_backup_folder(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    outside = tmp_path / "outside"
    outside.mkdir()
    left = outside / f"{backups.name_for(START - 7200)}.partial-0123abcd"
    left.write_bytes(b"keep")

    shutil.rmtree(folder)
    folder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert left.exists()
    assert copies(outside) == []

    folder.unlink()
    folder.symlink_to(tmp_path / "missing-target", target_is_directory=True)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.snapshot(till.backups.database, key, folder, START)


def test_snapshot_refuses_a_junction_backup_folder(till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")
    left = folder / f"{backups.name_for(START - 7200)}.partial-0123abcd"
    left.write_bytes(b"keep")

    monkeypatch.setattr(Path, "is_junction", lambda self: self == folder)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert left.exists()
    assert copies(folder) == []


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_snapshot_barrier_swap_folder_before_clear_partials(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    outside = tmp_path / "outside"
    outside.mkdir()
    outside_partial = outside / f"{backups.name_for(START - 7200)}.partial-0123abcd"
    outside_partial.write_bytes(b"keep-partial")
    outside_old = outside / backups.name_for(START - 86400 * 60)
    outside_old.write_bytes(b"keep-old")

    real_clear = backups.clear_partials

    def barrier_clear(target: Path, pattern: str) -> None:
        if target == folder:
            folder.rename(tmp_path / "folder-moved")
            folder.symlink_to(outside, target_is_directory=True)
        real_clear(target, pattern)

    monkeypatch.setattr(backups, "clear_partials", barrier_clear)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert outside_partial.read_bytes() == b"keep-partial"
    assert outside_old.read_bytes() == b"keep-old"
    assert copies(outside) == [outside_old]


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_snapshot_barrier_swap_folder_before_deliver(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / backups.name_for(START - 86400 * 60)
    sentinel.write_bytes(b"keep")

    real_export = database._export

    def barrier_export(source: str, local: Path, export_key: bytes) -> tuple[int, int]:
        result = real_export(source, local, export_key)
        folder.rename(tmp_path / "folder-moved")
        folder.symlink_to(outside, target_is_directory=True)
        return result

    monkeypatch.setattr(database, "_export", barrier_export)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert sentinel.read_bytes() == b"keep"
    assert list(outside.iterdir()) == [sentinel]


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_snapshot_barrier_swap_partial_to_symlink_before_check_and_replace(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    outside_target = tmp_path / "outside.db"
    outside_target.write_bytes(b"do-not-clobber")

    real_check = database.check_copy
    readback_paths: list[Path] = []
    swapped = False

    def barrier_check(path: Path, check_key: bytes) -> tuple[int, int]:
        nonlocal swapped
        readback_paths.append(path)
        result = real_check(path, check_key)
        partials = list(folder.glob("*.partial-*"))
        if partials and not swapped:
            swapped = True
            partial = partials[0]
            partial.unlink()
            partial.symlink_to(outside_target)
        return result

    monkeypatch.setattr(database, "check_copy", barrier_check)
    with pytest.raises(OSError, match=r"not a regular file|changed while writing"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert swapped
    if os.name != "nt":
        assert all(not p.parent.name.startswith("napos-readback-") for p in readback_paths)
    assert outside_target.read_bytes() == b"do-not-clobber"
    assert copies(folder) == []


def test_deliver_failed_exclusive_create_leaves_preexisting_partial_untouched(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    folder = tmp_path / "usb"
    folder.mkdir()
    local = tmp_path / "local.db"
    local.write_bytes(b"synthetic-export")
    destination = folder / "backup.db"
    key = read_key(till.backups.till_folder / "till.key")

    monkeypatch.setattr(database.secrets, "token_hex", lambda _n: "deadbeef")
    candidate = folder / "backup.db.partial-deadbeef"
    candidate.write_bytes(b"preexisting-partial")

    with pytest.raises(FileExistsError):
        database._deliver(local, destination, key, (1, 0))
    assert candidate.exists()
    assert candidate.read_bytes() == b"preexisting-partial"
    assert not destination.exists()

    def denied_open(self: Any, name: str) -> tuple[int, Any]:
        raise PermissionError(errno.EACCES, "Permission denied", name)

    monkeypatch.setattr(permissions.PinnedDirectory, "open_new_file", denied_open)
    with pytest.raises(PermissionError):
        database._deliver(local, destination, key, (1, 0))
    assert candidate.exists()
    assert candidate.read_bytes() == b"preexisting-partial"
    assert not destination.exists()


def test_deliver_local_open_failure_closes_acquired_fd_without_leaking(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    folder = tmp_path / "usb"
    folder.mkdir()
    local = tmp_path / "local.db"
    local.write_bytes(b"synthetic-export")
    destination = folder / "backup.db"
    key = read_key(till.backups.till_folder / "till.key")

    acquired_fds: list[int] = []
    created_names: list[str] = []
    real_open_new_file = permissions.PinnedDirectory.open_new_file

    def spy_open_new_file(self: permissions.PinnedDirectory, name: str) -> tuple[int, permissions.FileIdentity]:
        fd, identity = real_open_new_file(self, name)
        acquired_fds.append(fd)
        created_names.append(name)
        return fd, identity

    real_path_open = Path.open

    def failing_local_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == local:
            raise OSError(errno.EIO, "simulated local read failure")
        return real_path_open(self, *args, **kwargs)

    monkeypatch.setattr(permissions.PinnedDirectory, "open_new_file", spy_open_new_file)
    monkeypatch.setattr(Path, "open", failing_local_open)

    with pytest.raises(OSError, match="simulated local read failure"):
        database._deliver(local, destination, key, (1, 0))

    assert len(acquired_fds) == 1
    with pytest.raises(OSError) as bad_fd:
        os.fstat(acquired_fds[0])
    assert bad_fd.value.errno == errno.EBADF
    assert not (folder / created_names[0]).exists()
    assert not destination.exists()


def test_deliver_post_replace_identity_mismatch_fails_closed(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    earlier_time = START - backups.SNAPSHOT_EVERY
    backups.snapshot(till.backups.database, key, folder, earlier_time)
    earlier = folder / backups.name_for(earlier_time)
    earlier_bytes = earlier.read_bytes()
    assert check_copy(earlier, key)[1] == 1

    sell(till, 2)
    real_promote = permissions.PinnedDirectory._promote_exclusive
    swapped = False

    def swapped_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal swapped
        real_promote(self, src_name, dst_name)
        if not swapped:
            swapped = True
            # Corrupt the writer-owned destination in-place (same FileIdentity, changed metadata)
            # so post-replace verification fails and unlinks the damaged owned entry.
            with (self.folder / dst_name).open("r+b") as handle:
                handle.seek(0)
                handle.truncate(15)
                handle.write(b"corrupted-owned")
                handle.flush()

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", swapped_promote)
    with pytest.raises(OSError, match="changed while writing"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert swapped
    # Final-path state: no unverified final-named copy or stray partial may remain for rotation or recovery.
    assert not (folder / backups.name_for(START)).exists()
    assert list(folder.glob("*.partial-*")) == []
    # Previous-good-copy state: the earlier verified backup remains intact and recoverable.
    assert copies(folder) == [earlier]
    assert earlier.read_bytes() == earlier_bytes
    assert check_copy(earlier, key)[1] == 1


@pytest.mark.parametrize("allow_hardlinks", [True, False])
def test_deliver_post_replace_mismatch_restores_existing_verified_destination(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_hardlinks: bool
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    if not allow_hardlinks:

        def no_hardlinks(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.ENOTSUP, "hard links unsupported on synthetic filesystem")

        monkeypatch.setattr(os, "link", no_hardlinks)

    real_replace = permissions.PinnedDirectory.replace
    swapped = False

    def swapped_publish_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal swapped
        real_replace(self, src_name, dst_name)
        if dst_name == destination.name and not swapped:
            swapped = True
            # Corrupt the writer-owned destination in-place so rollback owns dst_name and restores previous_bytes.
            with (self.folder / dst_name).open("r+b") as handle:
                handle.seek(0)
                handle.truncate(25)
                handle.write(b"unverified-synthetic-copy")
                handle.flush()

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", swapped_publish_replace)
    with pytest.raises(OSError, match="changed while writing"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert swapped
    # Final-path and previous-good-copy state: previous verified backup is restored, not destroyed or unverified.
    assert destination.exists()
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert copies(folder) == [destination]
    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize("allow_hardlinks", [True, False])
def test_failed_rollback_survives_clear_partials_and_recovers_before_cleanup(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_hardlinks: bool
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    if not allow_hardlinks:

        def no_hardlinks(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.ENOTSUP, "hard links unsupported on synthetic filesystem")

        monkeypatch.setattr(os, "link", no_hardlinks)

    corrupted_bytes = bytearray(previous_bytes)
    corrupted_bytes[-1] ^= 0xFF
    corrupted_payload = bytes(corrupted_bytes)

    real_replace = permissions.PinnedDirectory.replace
    real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target
    replace_calls = 0

    def failing_publish(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replace_calls
        if dst_name != destination.name:
            real_replace(self, src_name, dst_name)
            return
        replace_calls += 1
        real_replace(self, src_name, dst_name)
        with (self.folder / dst_name).open("r+b") as handle:
            handle.seek(0)
            handle.truncate(len(corrupted_payload))
            handle.write(corrupted_payload)
            handle.flush()

    def failing_rollback(
        self: permissions.PinnedDirectory,
        src_name: str,
        dst_name: str,
        expected_dst_id: permissions.FileIdentity,
        expected_dst_metadata: permissions.FileMetadata | None,
        expected_src_id: permissions.FileIdentity,
    ) -> None:
        nonlocal replace_calls
        replace_calls += 1
        raise OSError(errno.EIO, "transient rollback failure")

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", failing_publish)
    monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", failing_rollback)
    with pytest.raises(OSError, match="changed while writing"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert replace_calls == 2
    assert destination.read_bytes() == corrupted_payload
    assert list(folder.glob("*.partial-*")) == []
    rollbacks = list(folder.glob("*.rollback-*"))
    assert len(rollbacks) == 1
    assert rollbacks[0].read_bytes() == previous_bytes
    assert check_copy(rollbacks[0], key)[1] == 1

    # Disposable cleanup must never delete an unrecovered rollback copy.
    database.clear_partials(folder, backups._NAME.pattern)
    assert rollbacks[0].exists()

    # Restore normal replace; even if the next snapshot fails later during delivery,
    # recovery runs before cleanup and restores the last good copy.
    monkeypatch.setattr(permissions.PinnedDirectory, "replace", real_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", real_replace_corrupt)
    real_deliver = database._deliver
    fail_once = True

    def fail_next_deliver(local: Path, dst: Path, k: bytes, expected: tuple[int, int]) -> None:
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise OSError(errno.ENOSPC, "No space left on device")
        real_deliver(local, dst, k, expected)

    monkeypatch.setattr(database, "_deliver", fail_next_deliver)
    later_time = START + backups.SNAPSHOT_EVERY
    with pytest.raises(OSError, match="No space"):
        backups.snapshot(till.backups.database, key, folder, later_time)

    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.rollback-*")) == []
    assert list(folder.glob("*.partial-*")) == []

    # Subsequent snapshot succeeds normally alongside the recovered backup.
    backups.snapshot(till.backups.database, key, folder, later_time)
    later = folder / backups.name_for(later_time)
    assert check_copy(destination, key)[1] == 1
    assert check_copy(later, key)[1] == 2
    assert list(folder.glob("*.rollback-*")) == []
    assert list(folder.glob("*.partial-*")) == []


@pytest.mark.parametrize("fault", ["wrong_key", "transient_oserror", "transient_sqlcipher_error"])
def test_recover_rollbacks_preserves_candidate_on_inconclusive_verification(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    rollback = folder / f"{destination.name}.rollback-12345678"
    destination.replace(rollback)
    assert not destination.exists()

    if fault == "wrong_key":
        wrong_key = bytes(byte ^ 0xFF for byte in key)
        database.recover_rollbacks(folder, re.escape(destination.name), wrong_key)
    elif fault == "transient_oserror":
        real_check = database.check_copy

        def io_fault(path: Path, check_key: bytes) -> tuple[int, int]:
            raise OSError(errno.EIO, "transient read error")

        monkeypatch.setattr(database, "check_copy", io_fault)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        monkeypatch.setattr(database, "check_copy", real_check)
    else:
        real_check = database.check_copy

        def sqlcipher_fault(path: Path, check_key: bytes) -> tuple[int, int]:
            raise sqlcipher.OperationalError("disk I/O error")

        monkeypatch.setattr(database, "check_copy", sqlcipher_fault)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        monkeypatch.setattr(database, "check_copy", real_check)

    # Inconclusive verification must never delete the rollback candidate.
    assert rollback.exists()
    assert rollback.read_bytes() == previous_bytes
    assert not destination.exists()

    # Once the right key is provided / transient fault clears, recovery restores the backup.
    database.recover_rollbacks(folder, re.escape(destination.name), key)
    assert destination.exists()
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.rollback-*")) == []


def test_recover_rollbacks_removes_definitively_corrupt_candidate(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    rollback = folder / f"{destination.name}.rollback-deadbeef"
    destination.replace(rollback)

    def corrupt_check(path: Path, check_key: bytes) -> tuple[int, int]:
        raise RuntimeError("the backup does not read back")

    monkeypatch.setattr(database, "check_copy", corrupt_check)
    database.recover_rollbacks(folder, re.escape(destination.name), key)
    assert not destination.exists()
    assert not rollback.exists()


@pytest.mark.parametrize("fault", ["transient_oserror", "transient_sqlcipher_error", "wrong_key"])
def test_recover_rollbacks_preserves_newer_destination_on_inconclusive_destination_check(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    older_rollback = folder / f"{destination.name}.rollback-11111111"
    older_rollback.write_bytes(older_bytes)

    # Ensure deterministic mtime ordering: older_rollback < destination.
    os.utime(older_rollback, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(destination, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_check_copy = database.check_copy

    def faulty_destination_check(path: Path, check_key: bytes) -> tuple[int, int]:
        if path.name == destination.name:
            if fault == "transient_oserror":
                raise OSError(errno.EIO, "transient destination read error")
            if fault == "transient_sqlcipher_error":
                raise sqlcipher.OperationalError("disk I/O error")
            raise database.WrongKey("destination could not be decrypted")
        return real_check_copy(path, check_key)

    monkeypatch.setattr(database, "check_copy", faulty_destination_check)
    database.recover_rollbacks(folder, re.escape(destination.name), key)

    # Inconclusive destination check must preserve BOTH the newer destination and the older rollback.
    monkeypatch.setattr(database, "check_copy", real_check_copy)
    assert destination.exists()
    assert destination.read_bytes() == newer_bytes
    assert check_copy(destination, key)[1] == 2
    assert older_rollback.exists()
    assert older_rollback.read_bytes() == older_bytes

    # Once the transient fault clears, destination stays intact and obsolete older rollback is cleaned up.
    database.recover_rollbacks(folder, re.escape(destination.name), key)
    assert destination.exists()
    assert destination.read_bytes() == newer_bytes
    assert check_copy(destination, key)[1] == 2
    assert not older_rollback.exists()


@pytest.mark.parametrize("second_pass_state", ["still_inconclusive", "becomes_valid", "becomes_corrupt"])
def test_recover_rollbacks_preserves_unresolved_newer_candidate_across_two_passes(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_pass_state: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    # Destination is missing; two rollback candidates exist: rb_newer (2 sales) and rb_older (1 sale).
    destination.unlink()
    rb_older = folder / f"{destination.name}.rollback-00000001"
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(newer_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_check_copy = database.check_copy

    # Pass 1: rb_newer is inconclusive; recovery skips it and restores rb_older.
    def pass1_check(path: Path, check_key: bytes) -> tuple[int, int]:
        if path.name == rb_newer.name:
            raise sqlcipher.OperationalError("transient read error on newer rollback")
        return real_check_copy(path, check_key)

    monkeypatch.setattr(database, "check_copy", pass1_check)
    database.recover_rollbacks(folder, re.escape(destination.name), key)

    monkeypatch.setattr(database, "check_copy", real_check_copy)
    assert destination.exists()
    assert destination.read_bytes() == older_bytes
    assert check_copy(destination, key)[1] == 1
    assert not rb_older.exists()
    assert rb_newer.exists()
    assert rb_newer.read_bytes() == newer_bytes

    # Pass 2: destination is now VALID; check how the valid-destination branch treats rb_newer.
    if second_pass_state == "still_inconclusive":

        def pass2_inconclusive(path: Path, check_key: bytes) -> tuple[int, int]:
            if path.name == rb_newer.name:
                raise OSError(errno.EIO, "still unreadable")
            return real_check_copy(path, check_key)

        monkeypatch.setattr(database, "check_copy", pass2_inconclusive)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        monkeypatch.setattr(database, "check_copy", real_check_copy)
        assert destination.read_bytes() == older_bytes
        assert rb_newer.exists()
        assert rb_newer.read_bytes() == newer_bytes
    elif second_pass_state == "becomes_valid":
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        assert destination.read_bytes() == older_bytes
        assert rb_newer.exists()
        assert rb_newer.read_bytes() == newer_bytes
        assert check_copy(rb_newer, key)[1] == 2
    else:

        def pass2_corrupt(path: Path, check_key: bytes) -> tuple[int, int]:
            if path.name == rb_newer.name:
                raise RuntimeError("the backup does not read back")
            return real_check_copy(path, check_key)

        monkeypatch.setattr(database, "check_copy", pass2_corrupt)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        monkeypatch.setattr(database, "check_copy", real_check_copy)
        assert destination.read_bytes() == older_bytes
        assert not rb_newer.exists()


def test_backup_no_replace_rejects_overwrite_when_recovery_recreates_destination(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    destination = folder / backups.name_for(START)
    database.backup(till.store.db, destination, key, replace=False)
    recovered_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    # Simulate a missing destination whose last verified copy lives in a rollback file.
    rollback = folder / f"{destination.name}.rollback-abcdef01"
    destination.replace(rollback)
    assert not destination.exists()

    sell(till, 2)
    with pytest.raises(FileExistsError):
        database.backup(till.store.db, destination, key, replace=False)

    assert destination.exists()
    assert destination.read_bytes() == recovered_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX mkfifo")
def test_verified_readback_and_recover_rollbacks_reject_fifo_without_blocking(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    destination = folder / backups.name_for(START)
    fifo_rollback = folder / f"{destination.name}.rollback-11223344"
    os.mkfifo(fifo_rollback)

    def run_bounded(action: Any) -> OSError | None:
        outcome: list[OSError | None] = []

        def worker() -> None:
            try:
                action()
            except OSError as exc:
                outcome.append(exc)
            else:
                outcome.append(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join(timeout=2.0)
        assert not thread.is_alive(), "operation blocked on FIFO"
        return outcome[0]

    # 1. Direct verified_readback on a FIFO must reject non-regular files without blocking.
    def probe_rollback_fifo() -> None:
        with permissions.pin_directory(folder) as pinned, pinned.verified_readback(fifo_rollback.name):
            pass

    err = run_bounded(probe_rollback_fifo)
    assert isinstance(err, OSError)
    assert "not a regular file" in str(err)

    # 2. recover_rollbacks with a rollback-named FIFO must not block or delete the FIFO.
    assert run_bounded(lambda: database.recover_rollbacks(folder, re.escape(destination.name), key)) is None
    assert stat.S_ISFIFO(os.lstat(fifo_rollback).st_mode)
    assert not destination.exists()

    # 3. A FIFO matching the destination name must also be rejected without blocking.
    os.mkfifo(destination)

    def probe_destination_fifo() -> None:
        with permissions.pin_directory(folder) as pinned, pinned.verified_readback(destination.name):
            pass

    err = run_bounded(probe_destination_fifo)
    assert isinstance(err, OSError)
    assert "not a regular file" in str(err)
    assert run_bounded(lambda: database.recover_rollbacks(folder, re.escape(destination.name), key)) is None
    assert stat.S_ISFIFO(os.lstat(destination).st_mode)
    assert stat.S_ISFIFO(os.lstat(fifo_rollback).st_mode)


@pytest.mark.parametrize("enough_room", [False, True])
def test_no_hardlink_low_space_replacement_accounts_for_rollback_without_sacrificing_history(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enough_room: bool
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    trial = tmp_path / "trial"
    usb.mkdir()
    trial.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    prev_size = destination.stat().st_size
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    backups.snapshot(till.backups.database, key, trial, START)
    export_size = (trial / backups.name_for(START)).stat().st_size

    def no_hardlinks(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOTSUP, "hard links unsupported on synthetic filesystem")

    monkeypatch.setattr(os, "link", no_hardlinks)

    free_initial = export_size + prev_size // 4
    shortfall = export_size + prev_size - free_initial
    chunk = (shortfall // 2 + 1024) if enough_room else (shortfall // 4)
    old_names = older(folder, 3000, 2000, 1000)
    for name in old_names:
        (folder / name).write_bytes(bytes(chunk))

    def used_bytes() -> int:
        with os.scandir(folder) as entries:
            return sum(entry.stat().st_size for entry in entries if entry.is_file())

    capacity = used_bytes() + free_initial
    real_disk_usage = shutil.disk_usage
    real_copyfileobj = shutil.copyfileobj
    real_deliver = database._deliver
    real_make_room = backups._make_room
    deliver_calls = 0
    make_room_sizes: list[int] = []
    in_deliver = False

    def limited_disk_usage(path: Any) -> Any:
        if Path(path) == folder:
            used = used_bytes()
            return _DiskUsage(capacity, used, max(0, capacity - used))
        return real_disk_usage(path)

    def limited_copyfileobj(fsrc: Any, fdst: Any, *args: Any, **kwargs: Any) -> None:
        if in_deliver:
            incoming_size = os.fstat(fsrc.fileno()).st_size
            if max(0, capacity - used_bytes()) < incoming_size:
                raise OSError(errno.ENOSPC, "No space left on device")
        real_copyfileobj(fsrc, fdst, *args, **kwargs)

    def tracked_deliver(local: Path, dst: Path, k: bytes, expected: tuple[int, int]) -> None:
        nonlocal deliver_calls, in_deliver
        deliver_calls += 1
        in_deliver = True
        try:
            real_deliver(local, dst, k, expected)
        finally:
            in_deliver = False

    def tracked_make_room(made: Path, size: int) -> bool:
        make_room_sizes.append(size)
        return real_make_room(made, size)

    monkeypatch.setattr(shutil, "disk_usage", limited_disk_usage)
    monkeypatch.setattr(shutil, "copyfileobj", limited_copyfileobj)
    monkeypatch.setattr(database, "_deliver", tracked_deliver)
    monkeypatch.setattr(backups, "_make_room", tracked_make_room)

    if not enough_room:
        with pytest.raises(OSError, match="No space"):
            backups.snapshot(till.backups.database, key, folder, START)
        assert make_room_sizes == [export_size + prev_size]
        assert deliver_calls == 1
        # All older snapshots and the previous verified destination remain untouched.
        assert [path.name for path in copies(folder)] == [*old_names, destination.name]
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1
    else:
        backups.snapshot(till.backups.database, key, folder, START)
        assert make_room_sizes == [export_size + prev_size]
        assert deliver_calls == 2
        # Only the two oldest snapshots were evicted in one pass; the third older snapshot stays.
        assert [path.name for path in copies(folder)] == [old_names[2], destination.name]
        assert check_copy(destination, key)[1] == 2

    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []


def test_recover_rollbacks_holds_readback_handle_and_preserves_foreign_target_on_swap(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    destination.unlink()
    rb_older = folder / f"{destination.name}.rollback-00000001"
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(newer_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    readback_open_during_replace: list[bool] = []
    seen_bound_readback: list[bool] = []
    real_check_copy = database.check_copy
    real_bound_readback = permissions.PinnedDirectory.bound_readback
    real_promote = permissions.PinnedDirectory._promote_exclusive
    active_readback_fd: list[int | None] = [None]

    @contextmanager
    def spy_bound_readback(
        self: permissions.PinnedDirectory, fd: int, name: str, expected: permissions.FileIdentity
    ) -> Iterator[Path]:
        active_readback_fd[0] = fd
        with real_bound_readback(self, fd, name, expected) as snapshot:
            yield snapshot

    def spy_check_copy(path: Path, check_key: bytes) -> tuple[int, int]:
        if (
            path.parent != folder
            and path.parent != Path("/proc/self/fd")
            and path.parent.name.startswith("napos-readback-")
        ):
            seen_bound_readback.append(True)
        return real_check_copy(path, check_key)

    def swap_before_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        if active_readback_fd[0] is not None:
            try:
                os.fstat(active_readback_fd[0])
                readback_open_during_replace.append(True)
            except OSError:
                readback_open_during_replace.append(False)
        # Swap the candidate entry to a different inode right before rename.
        swapped = self.folder / f"{src_name}.swapped"
        swapped.write_bytes(b"foreign identity payload")
        swapped.replace(self.folder / src_name)
        real_promote(self, src_name, dst_name)

    monkeypatch.setattr(permissions.PinnedDirectory, "bound_readback", spy_bound_readback)
    monkeypatch.setattr(database, "check_copy", spy_check_copy)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", swap_before_promote)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    # On POSIX, readback used a private fd-bound snapshot (not /proc/self/fd/) and kept the verified fd open across replace.
    if os.name != "nt":
        assert seen_bound_readback == [True]
        assert readback_open_during_replace == [True]

    # When destination's identity no longer belongs to the recovery operation, recovery must
    # preserve destination instead of unlinking it, and stop without deleting older rollbacks.
    assert destination.exists()
    assert destination.read_bytes() == b"foreign identity payload"
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes
    assert check_copy(rb_older, key)[1] == 1


@pytest.mark.parametrize("mode", ["obsolete_valid", "corrupt_with_valid_dest", "corrupt_with_missing_dest"])
def test_rollback_cleanup_revalidates_identity_and_preserves_replaced_entry(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    rollback = folder / f"{destination.name}.rollback-11111111"
    rollback.write_bytes(older_bytes)
    os.utime(rollback, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(destination, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    if mode == "corrupt_with_missing_dest":
        destination.unlink()

    replacement_payload = b"replacement entry placed during race"
    real_check_copy = database.check_copy
    real_unlink_verified = permissions.PinnedDirectory.unlink_verified
    swapped = False

    def race_check_copy(path: Path, check_key: bytes) -> tuple[int, int]:
        is_rb = rollback.exists() and path.name == rollback.name
        if is_rb and mode != "obsolete_valid":
            raise RuntimeError("the backup does not read back")
        return real_check_copy(path, check_key)

    def race_unlink_verified(
        self: permissions.PinnedDirectory,
        name: str,
        expected: permissions.FileIdentity,
        *,
        expected_metadata: permissions.FileMetadata | None = None,
        check_ctime: bool = True,
        missing_ok: bool = False,
    ) -> bool:
        nonlocal swapped
        if name == rollback.name and not swapped:
            # Swap rollback to a brand-new inode right before verified unlink (after Windows closes the
            # read-only readback handle, so Windows sharing semantics permit the rename).
            replacement = folder / "race.tmp"
            replacement.write_bytes(replacement_payload)
            replacement.replace(rollback)
            swapped = True
        return real_unlink_verified(
            self,
            name,
            expected,
            expected_metadata=expected_metadata,
            check_ctime=check_ctime,
            missing_ok=missing_ok,
        )

    monkeypatch.setattr(database, "check_copy", race_check_copy)
    monkeypatch.setattr(permissions.PinnedDirectory, "unlink_verified", race_unlink_verified)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert swapped
    # The replacement entry must NOT be deleted when its identity differs from the verified rollback.
    assert rollback.exists()
    assert rollback.read_bytes() == replacement_payload
    if mode != "corrupt_with_missing_dest":
        assert destination.read_bytes() == newer_bytes


@pytest.mark.parametrize(
    "mode",
    [
        "obsolete_immediate",
        "obsolete_deferred",
        "corrupt_immediate",
        "corrupt_deferred",
        "missing_dest_corrupt_deferred",
    ],
)
def test_rollback_cleanup_preserves_candidate_modified_in_place_before_unlink(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    rollback = folder / f"{destination.name}.rollback-11111111"
    rollback.write_bytes(older_bytes)
    os.utime(rollback, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(destination, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    if mode == "missing_dest_corrupt_deferred":
        destination.unlink()

    before_stat = os.lstat(rollback)
    rewritten_payload = b"in-place rewrite preserving inode before unlink"
    rewritten = False

    def rewrite_in_place() -> None:
        nonlocal rewritten
        if rewritten:
            return
        with rollback.open("r+b") as handle:
            handle.seek(0)
            handle.truncate(0)
            handle.write(rewritten_payload)
            handle.flush()
        rewritten = True

    real_check_copy = database.check_copy
    real_dest_unchanged = database._destination_state_unchanged
    real_unlink_rollback = database._unlink_verified_rollback

    if mode.endswith("_deferred"):
        monkeypatch.setattr(permissions.PinnedDirectory, "keeps_open_across_replace", property(lambda _self: False))

    if mode.startswith("corrupt_") or mode == "missing_dest_corrupt_deferred":

        def race_check_copy(path: Path, check_key: bytes) -> tuple[int, int]:
            is_rb = rollback.exists() and path.name == rollback.name
            if is_rb:
                raise RuntimeError("the backup does not read back")
            return real_check_copy(path, check_key)

        monkeypatch.setattr(database, "check_copy", race_check_copy)

    if mode == "missing_dest_corrupt_deferred":

        def race_unlink_rollback(*args: Any, **kwargs: Any) -> bool:
            rewrite_in_place()
            return real_unlink_rollback(*args, **kwargs)

        monkeypatch.setattr(database, "_unlink_verified_rollback", race_unlink_rollback)
    else:
        dest_rechecks = 0

        def race_dest_unchanged(
            pinned: permissions.PinnedDirectory,
            target: str,
            target_check: database._BackupCheckResult,
            dir_path: Path,
            log: logging.Logger,
        ) -> bool:
            nonlocal dest_rechecks
            result = real_dest_unchanged(pinned, target, target_check, dir_path, log)
            dest_rechecks += 1
            # First call is the post-sync check before entering _cleanup_obsolete_rollbacks;
            # second call runs immediately before _unlink_verified_rollback.
            if dest_rechecks == 2:
                rewrite_in_place()
            return result

        monkeypatch.setattr(database, "_destination_state_unchanged", race_dest_unchanged)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert rewritten
    assert rollback.exists()
    after_stat = os.lstat(rollback)
    assert (after_stat.st_dev, after_stat.st_ino) == (before_stat.st_dev, before_stat.st_ino)
    assert rollback.read_bytes() == rewritten_payload
    if mode != "missing_dest_corrupt_deferred":
        assert destination.read_bytes() == newer_bytes


def test_recover_rollbacks_retains_verified_destination_on_sync_failure(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    destination.unlink()
    rb_older = folder / f"{destination.name}.rollback-00000001"
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(newer_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    sync_calls = 0

    def failing_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal sync_calls
        sync_calls += 1
        raise OSError(errno.EIO, "directory fsync failed")

    monkeypatch.setattr(permissions.PinnedDirectory, "sync", failing_sync)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert sync_calls == 1
    # Verified destination must be retained despite directory sync failure, and older rollback preserved
    # until durability succeeds on a later pass.
    assert destination.exists()
    assert destination.read_bytes() == newer_bytes
    assert check_copy(destination, key)[1] == 2
    assert not rb_newer.exists()
    assert rb_older.exists()


@pytest.mark.parametrize("mode", ["appeared_from_missing", "replaced_corrupt_dest", "modified_corrupt_dest_in_place"])
def test_recover_rollbacks_stops_when_destination_appears_or_changes_before_replace(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    rollback = folder / f"{destination.name}.rollback-11111111"
    rollback.write_bytes(older_bytes)

    if mode == "appeared_from_missing":
        destination.unlink()
    else:
        corrupted = bytearray(older_bytes)
        corrupted[-1] ^= 0xFF
        destination.write_bytes(bytes(corrupted))
        os.utime(destination, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

    real_check_copy = database.check_copy
    mutated = False

    def publish_concurrent_destination(path: Path, check_key: bytes) -> tuple[int, int]:
        nonlocal mutated
        result = real_check_copy(path, check_key)
        is_rb = rollback.exists() and path.name == rollback.name
        if is_rb and not mutated:
            mutated = True
            if mode == "modified_corrupt_dest_in_place":
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.write(newer_bytes)
                    handle.truncate()
                os.utime(destination, ns=(1_700_000_020_000_000_000, 1_700_000_020_000_000_000))
            else:
                published = folder / "concurrent.tmp"
                published.write_bytes(newer_bytes)
                published.replace(destination)
        return result

    monkeypatch.setattr(database, "check_copy", publish_concurrent_destination)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert mutated
    # Recovery must stop without overwriting the destination that appeared or changed in between.
    assert destination.exists()
    assert destination.read_bytes() == newer_bytes
    assert check_copy(destination, key)[1] == 2
    assert rollback.exists()
    assert rollback.read_bytes() == older_bytes


@pytest.mark.parametrize("mode", ["swapped_before_replace", "swapped_after_replace", "sync_error_after_verify"])
def test_rollback_failed_publish_revalidates_before_replace_handles_post_replace_mismatch_and_sync_error(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target
    real_sync = permissions.PinnedDirectory.sync
    replace_calls = 0
    sync_failed = False

    def racing_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replace_calls
        replace_calls += 1
        real_replace(self, src_name, dst_name)
        if replace_calls == 1:
            # Corrupt the writer-owned published destination in-place so publish_verified triggers _rollback_failed_publish.
            with (self.folder / dst_name).open("r+b") as handle:
                handle.seek(0)
                handle.truncate(24)
                handle.write(b"unverified published byt")
                handle.flush()
            if mode == "swapped_before_replace":
                # Swap the staged rollback entry before _rollback_failed_publish runs.
                rb = next(self.folder.glob("*.rollback-*"))
                tampered_rb = self.folder / f"{rb.name}.tampered"
                tampered_rb.write_bytes(b"tampered rollback before replace")
                tampered_rb.replace(rb)

    def racing_rollback_replace(
        self: permissions.PinnedDirectory,
        src_name: str,
        dst_name: str,
        expected_dst_id: permissions.FileIdentity,
        expected_dst_metadata: permissions.FileMetadata | None,
        expected_src_id: permissions.FileIdentity,
    ) -> None:
        nonlocal replace_calls
        replace_calls += 1
        real_replace_corrupt(self, src_name, dst_name, expected_dst_id, expected_dst_metadata, expected_src_id)
        if mode == "swapped_after_replace":
            # Swap destination to a foreign entry right after rollback replace so post-replace verify_file fails.
            tampered_dst = self.folder / f"{dst_name}.post-tampered"
            tampered_dst.write_bytes(b"tampered destination after rollback replace")
            tampered_dst.replace(self.folder / dst_name)

    def racing_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal sync_failed
        if mode == "sync_error_after_verify" and replace_calls == 2 and not sync_failed:
            sync_failed = True
            raise OSError(errno.EIO, "rollback directory sync failed")
        real_sync(self)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", racing_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", racing_rollback_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", racing_sync)

    with pytest.raises(OSError, match="changed while writing"):
        backups.snapshot(till.backups.database, key, folder, START)

    if mode == "swapped_before_replace":
        # Pre-replace identity check must prevent replacing dst_name with the swapped rollback,
        # and must unlink the writer's own damaged dst_name.
        assert replace_calls == 1
        assert not destination.exists()
    elif mode == "swapped_after_replace":
        # Post-replace identity mismatch where destination now belongs to a foreign entry must preserve it.
        assert replace_calls == 2
        assert destination.exists()
        assert destination.read_bytes() == b"tampered destination after rollback replace"
    else:
        # Durability failure after verified rollback restore must retain the verified previous backup.
        assert replace_calls == 2
        assert sync_failed
        assert destination.exists()
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1


@pytest.mark.parametrize("error_kind", ["transient_io", "sharing_violation"])
def test_rollback_failed_publish_preserves_restored_copy_on_inconclusive_verify(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_kind: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target
    real_verify_file = permissions.PinnedDirectory.verify_file
    replace_calls = 0
    injected = False

    def racing_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replace_calls
        real_replace(self, src_name, dst_name)
        if dst_name == destination.name:
            replace_calls += 1
            if replace_calls == 1:
                with (self.folder / dst_name).open("r+b") as handle:
                    handle.seek(0)
                    handle.truncate(24)
                    handle.write(b"unverified published byt")
                    handle.flush()

    def racing_rollback_replace(
        self: permissions.PinnedDirectory,
        src_name: str,
        dst_name: str,
        expected_dst_id: permissions.FileIdentity,
        expected_dst_metadata: permissions.FileMetadata | None,
        expected_src_id: permissions.FileIdentity,
    ) -> None:
        nonlocal replace_calls
        replace_calls += 1
        real_replace_corrupt(self, src_name, dst_name, expected_dst_id, expected_dst_metadata, expected_src_id)

    def inconclusive_rollback_verify(
        self: permissions.PinnedDirectory, name: str, expected: permissions.FileIdentity
    ) -> None:
        nonlocal injected
        if replace_calls == 2 and name == destination.name and not injected:
            injected = True
            if error_kind == "transient_io":
                raise OSError(errno.EIO, "transient I/O error during post-replace check")
            raise PermissionError(errno.EACCES, "transient sharing violation during post-replace check")
        real_verify_file(self, name, expected)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", racing_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", racing_rollback_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "verify_file", inconclusive_rollback_verify)

    with pytest.raises(OSError, match="changed while writing"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert replace_calls == 2
    assert injected
    # Because the rollback already replaced destination and consumed its rollback name, an
    # inconclusive post-replace verification error must preserve the restored copy, not unlink it.
    assert destination.exists()
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1


@pytest.mark.parametrize("error_kind", ["transient_io", "sharing_violation"])
def test_recover_rollbacks_preserves_restored_copy_on_inconclusive_post_replace_verify(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_kind: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    destination.unlink()
    rb_older = folder / f"{destination.name}.rollback-00000001"
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(newer_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_verify_file = permissions.PinnedDirectory.verify_file
    replaced_target = False
    injected = False

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_target
        real_promote(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_target = True

    def inconclusive_post_replace_verify(
        self: permissions.PinnedDirectory, name: str, expected: permissions.FileIdentity
    ) -> None:
        nonlocal injected
        if replaced_target and name == destination.name and not injected:
            injected = True
            if error_kind == "transient_io":
                raise OSError(errno.EIO, "transient I/O error during recovery post-replace check")
            raise PermissionError(errno.EACCES, "transient sharing violation during recovery post-replace check")
        real_verify_file(self, name, expected)

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "verify_file", inconclusive_post_replace_verify)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert replaced_target
    assert injected
    # Restored copy must be preserved on inconclusive verification, and older rollback retained.
    assert destination.exists()
    assert destination.read_bytes() == newer_bytes
    assert check_copy(destination, key)[1] == 2
    assert not rb_newer.exists()
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes


@pytest.mark.parametrize("mode", ["disappeared", "replaced", "modified_in_place", "post_restore_disappeared"])
def test_valid_destination_cleanup_revalidates_destination_before_deleting_rollback(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    rb_older = folder / f"{destination.name}.rollback-11111111"
    rb_older.write_bytes(older_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(destination, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    if mode == "post_restore_disappeared":
        destination.unlink()
        rb_newer = folder / f"{destination.name}.rollback-22222222"
        rb_newer.write_bytes(newer_bytes)
        os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_check_copy = database.check_copy
    mutated = False

    def mutate_destination_during_cleanup_check(path: Path, check_key: bytes) -> tuple[int, int]:
        nonlocal mutated
        result = real_check_copy(path, check_key)
        is_rb_older = rb_older.exists() and path.name == rb_older.name
        if is_rb_older and not mutated:
            mutated = True
            if mode in ("disappeared", "post_restore_disappeared"):
                destination.unlink()
            elif mode == "replaced":
                replacement = folder / "replaced.tmp"
                replacement.write_bytes(b"corrupted replacement")
                replacement.replace(destination)
            else:
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.write(b"mutated-in-place")
                    handle.truncate()
                os.utime(destination, ns=(1_700_000_030_000_000_000, 1_700_000_030_000_000_000))
        return result

    monkeypatch.setattr(database, "check_copy", mutate_destination_during_cleanup_check)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert mutated
    # Cleanup must revalidate the destination before deletion and preserve the recoverable rollback.
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes
    assert check_copy(rb_older, key)[1] == 1


def test_no_hardlink_rollback_stages_as_partial_and_promotes_after_sync(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()

    def no_hardlinks(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOTSUP, "hard links unsupported on synthetic filesystem")

    monkeypatch.setattr(os, "link", no_hardlinks)

    # 1. Verify rollback copy is staged under .partial-* during fsync and only promoted exclusively to .rollback-* after.
    sell(till, 2)
    real_fsync = os.fsync
    real_promote = permissions.PinnedDirectory._promote_exclusive
    saw_partial_before_rollback_promote = False
    promoted_rollback_names: list[tuple[str, str]] = []

    def spy_fsync(fd: int) -> None:
        nonlocal saw_partial_before_rollback_promote
        real_fsync(fd)
        partials = list(folder.glob(f"{destination.name}.partial-*"))
        rollbacks = list(folder.glob(f"{destination.name}.rollback-*"))
        # During rollback staging fsync, both the new backup partial and the rollback staging
        # partial exist, while no .rollback-* entry exists yet.
        if len(partials) == 2 and not rollbacks:
            saw_partial_before_rollback_promote = True

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        if ".rollback-" in dst_name:
            assert ".partial-" in src_name
            promoted_rollback_names.append((src_name, dst_name))
        real_promote(self, src_name, dst_name)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)

    backups.snapshot(till.backups.database, key, folder, START)

    assert saw_partial_before_rollback_promote
    assert len(promoted_rollback_names) == 1
    assert check_copy(destination, key)[1] == 2
    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []

    # 2. If staging is interrupted mid-copy before promotion, no incomplete .rollback-* is created.
    sell(till, 3)
    prev_v2_bytes = destination.read_bytes()
    monkeypatch.setattr(os, "fsync", real_fsync)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", real_promote)
    real_copyfileobj = shutil.copyfileobj
    copy_calls = 0

    def interrupt_rollback_copy(fsrc: Any, fdst: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal copy_calls
        copy_calls += 1
        if copy_calls == 2:
            # Write partial bytes then simulate an I/O interruption during rollback staging.
            fdst.write(b"truncated-rollback")
            raise OSError(errno.EIO, "interrupted during rollback copy")
        real_copyfileobj(fsrc, fdst, *args, **kwargs)

    monkeypatch.setattr(shutil, "copyfileobj", interrupt_rollback_copy)

    with pytest.raises(OSError, match="interrupted during rollback copy"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert copy_calls == 2
    assert list(folder.glob("*.rollback-*")) == []
    assert list(folder.glob("*.partial-*")) == []
    assert destination.read_bytes() == prev_v2_bytes
    assert check_copy(destination, key)[1] == 2
    assert previous_bytes != prev_v2_bytes


@pytest.mark.skipif(os.name == "nt", reason="POSIX held readback fd allows concurrent in-place writes")
@pytest.mark.parametrize("mode", ["rewrite_after_valid_read", "rewrite_causing_corrupt_read"])
def test_verify_pinned_backup_treats_concurrent_in_place_rewrite_as_inconclusive(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)

    rb_older = folder / f"{destination.name}.rollback-11111111"
    rb_older.write_bytes(older_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(destination, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_check_copy = database.check_copy
    rewrote = False

    def racing_check_copy(path: Path, check_key: bytes) -> tuple[int, int]:
        nonlocal rewrote
        is_dest = destination.exists() and path.name == destination.name
        if mode == "rewrite_after_valid_read":
            result = real_check_copy(path, check_key)
            if is_dest and not rewrote:
                rewrote = True
                # Concurrent in-place write on POSIX after content validation: same inode, mutated bytes & metadata.
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.write(b"corrupted-in-place-after-readback")
                    handle.truncate()
                os.utime(destination, ns=(1_700_000_020_000_000_000, 1_700_000_020_000_000_000))
            return result
        if is_dest and not rewrote:
            rewrote = True
            with destination.open("r+b") as handle:
                handle.seek(0)
                handle.write(b"corrupted-in-place-during-readback")
                handle.truncate()
            os.utime(destination, ns=(1_700_000_020_000_000_000, 1_700_000_020_000_000_000))
            raise RuntimeError("corrupted mid-read by concurrent writer")
        return real_check_copy(path, check_key)

    monkeypatch.setattr(database, "check_copy", racing_check_copy)

    with permissions.pin_directory(folder) as pinned:
        check_result = database._verify_pinned_backup(pinned, destination.name, key)
    assert rewrote
    assert check_result.status is database._BackupCheckStatus.INCONCLUSIVE

    # Restore valid destination bytes and verify recover_rollbacks preserves the good rollback
    # instead of accepting the concurrently rewritten destination and deleting the rollback.
    database.backup(till.backups.database, destination, key, replace=True)
    os.utime(destination, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))
    rewrote = False
    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert rewrote
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes
    monkeypatch.setattr(database, "check_copy", real_check_copy)
    assert check_copy(rb_older, key)[1] == 1


@pytest.mark.parametrize("mode", ["normal_order", "replacement_sync_fails", "cleanup_sync_fails"])
def test_publish_verified_syncs_replacement_before_removing_rollback_and_retains_on_sync_failure(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    real_sync = permissions.PinnedDirectory.sync
    real_unlink_verified = permissions.PinnedDirectory.unlink_verified
    replaced_dst = False
    post_replace_syncs = 0
    events: list[tuple[str, Any]] = []

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dst
        real_replace(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_dst = True

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal post_replace_syncs
        if replaced_dst:
            post_replace_syncs += 1
            rollbacks = sorted(p.name for p in self.folder.glob(f"{destination.name}.rollback-*"))
            events.append(("sync", rollbacks))
            if mode == "replacement_sync_fails" and post_replace_syncs == 1:
                raise OSError(errno.EIO, "replacement directory sync failed")
            if mode == "cleanup_sync_fails" and post_replace_syncs == 2:
                raise OSError(errno.EIO, "cleanup directory sync failed")
        real_sync(self)

    def spy_unlink_verified(
        self: permissions.PinnedDirectory,
        name: str,
        expected: permissions.FileIdentity,
        **kwargs: Any,
    ) -> bool:
        if replaced_dst:
            events.append(("unlink_verified", name))
        return real_unlink_verified(self, name, expected, **kwargs)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)
    monkeypatch.setattr(permissions.PinnedDirectory, "unlink_verified", spy_unlink_verified)

    if mode == "normal_order":
        backups.snapshot(till.backups.database, key, folder, START)
        assert len(events) == 3
        assert events[0][0] == "sync" and len(events[0][1]) == 1
        rb_name = events[0][1][0]
        assert events[1] == ("unlink_verified", rb_name)
        assert events[2] == ("sync", [])
        assert check_copy(destination, key)[1] == 2
        assert list(folder.glob("*.rollback-*")) == []
        assert list(folder.glob("*.partial-*")) == []
    elif mode == "replacement_sync_fails":
        with pytest.raises(OSError, match="replacement directory sync failed"):
            backups.snapshot(till.backups.database, key, folder, START)
        assert len(events) == 1
        assert events[0][0] == "sync" and len(events[0][1]) == 1
        rb_name = events[0][1][0]
        # Replacement sync failed: rollback must remain intact on disk for recovery.
        rb_path = folder / rb_name
        assert rb_path.exists()
        assert rb_path.read_bytes() == previous_bytes
        assert check_copy(rb_path, key)[1] == 1
        assert check_copy(destination, key)[1] == 2
    else:
        with pytest.raises(OSError, match="cleanup directory sync failed"):
            backups.snapshot(till.backups.database, key, folder, START)
        assert len(events) == 3
        assert events[0][0] == "sync" and len(events[0][1]) == 1
        rb_name = events[0][1][0]
        assert events[1] == ("unlink_verified", rb_name)
        assert events[2] == ("sync", [])
        assert not (folder / rb_name).exists()
        assert check_copy(destination, key)[1] == 2


@pytest.mark.parametrize("mode", ["swapped_after_sync", "swapped_before_replace_failure", "unestablished_identity"])
def test_publish_verified_cleanup_revalidates_rollback_identity_and_preserves_changed_or_unestablished(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    real_sync = permissions.PinnedDirectory.sync
    real_stage = permissions.PinnedDirectory._stage_rollback_copy
    replaced_dst = False
    swapped_rb: list[Path] = []

    if mode == "swapped_after_sync":

        def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
            nonlocal replaced_dst
            real_replace(self, src_name, dst_name)
            if dst_name == destination.name:
                replaced_dst = True

        def swap_during_replacement_sync(self: permissions.PinnedDirectory) -> None:
            real_sync(self)
            if replaced_dst and not swapped_rb:
                rb = next(self.folder.glob(f"{destination.name}.rollback-*"))
                replacement = self.folder / f"{rb.name}.replacement"
                replacement.write_bytes(b"swapped rollback content after sync")
                replacement.replace(rb)
                swapped_rb.append(rb)

        monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)
        monkeypatch.setattr(permissions.PinnedDirectory, "sync", swap_during_replacement_sync)

        backups.snapshot(till.backups.database, key, folder, START)
        assert len(swapped_rb) == 1
        assert swapped_rb[0].exists()
        assert swapped_rb[0].read_bytes() == b"swapped rollback content after sync"
        assert check_copy(destination, key)[1] == 2
    elif mode == "swapped_before_replace_failure":

        def swap_and_fail_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
            if dst_name == destination.name:
                rb = next(self.folder.glob(f"{destination.name}.rollback-*"))
                replacement = self.folder / f"{rb.name}.replacement"
                replacement.write_bytes(b"swapped rollback content before replace failure")
                replacement.replace(rb)
                swapped_rb.append(rb)
                raise OSError(errno.EIO, "replace failed after rollback swap")
            real_replace(self, src_name, dst_name)

        monkeypatch.setattr(permissions.PinnedDirectory, "replace", swap_and_fail_replace)

        with pytest.raises(OSError, match="replace failed after rollback swap"):
            backups.snapshot(till.backups.database, key, folder, START)
        assert len(swapped_rb) == 1
        assert swapped_rb[0].exists()
        assert swapped_rb[0].read_bytes() == b"swapped rollback content before replace failure"
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1
    else:

        def stage_without_identity(
            self: permissions.PinnedDirectory, dst_name: str, dst_id: permissions.FileIdentity
        ) -> tuple[str, Any]:
            rb_name, _ = real_stage(self, dst_name, dst_id)
            swapped_rb.append(self.folder / rb_name)
            return rb_name, None

        monkeypatch.setattr(permissions.PinnedDirectory, "_stage_rollback_copy", stage_without_identity)

        backups.snapshot(till.backups.database, key, folder, START)
        assert len(swapped_rb) == 1
        assert swapped_rb[0].exists()
        assert swapped_rb[0].read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 2


@pytest.mark.parametrize("mode", ["during_check_copy", "after_check_copy_before_replace", "during_replace"])
def test_deliver_rejects_in_place_partial_rewrite_preserving_inode(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "during_check_copy" and sys.platform == "win32":
        pytest.skip("Windows FILE_SHARE_READ already blocks concurrent in-place writes during check_copy")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_check_copy = database.check_copy
    real_stage = permissions.PinnedDirectory._stage_rollback_copy
    real_replace = permissions.PinnedDirectory.replace
    mutated = False

    def mutate_in_place(path: Path) -> None:
        nonlocal mutated
        before = os.lstat(path)
        with path.open("r+b") as handle:
            handle.seek(0)
            handle.truncate(16)
            handle.write(b"corrupt-in-place")
            handle.flush()
        after = os.lstat(path)
        assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
        mutated = True

    if mode == "during_check_copy":

        def mutate_after_check_copy(path: Path, k: bytes) -> tuple[int, int]:
            result = real_check_copy(path, k)
            partials = list(folder.glob(f"{destination.name}.partial-*"))
            if partials and not mutated:
                mutate_in_place(partials[0])
            return result

        monkeypatch.setattr(database, "check_copy", mutate_after_check_copy)
    elif mode == "after_check_copy_before_replace":

        def mutate_during_stage(
            self: permissions.PinnedDirectory, dst_name: str, dst_id: permissions.FileIdentity
        ) -> tuple[str, permissions.FileIdentity]:
            result = real_stage(self, dst_name, dst_id)
            partials = [p for p in self.folder.glob(f"{destination.name}.partial-*") if p.is_file()]
            if partials and not mutated:
                mutate_in_place(partials[0])
            return result

        monkeypatch.setattr(permissions.PinnedDirectory, "_stage_rollback_copy", mutate_during_stage)
    else:

        def mutate_during_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
            if dst_name == destination.name and not mutated:
                mutate_in_place(self.folder / src_name)
            real_replace(self, src_name, dst_name)

        monkeypatch.setattr(permissions.PinnedDirectory, "replace", mutate_during_replace)

    with pytest.raises(OSError, match=r"changed (during verification|while writing)"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert mutated
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize("mode", ["sync_fails_retains_rollback", "destination_changes_during_sync"])
def test_recover_rollbacks_requires_sync_before_deleting_rollback_for_valid_destination(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    # Fail replacement directory sync so publication leaves a valid destination plus a rollback copy.
    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    real_sync = permissions.PinnedDirectory.sync
    real_unlink_verified = permissions.PinnedDirectory.unlink_verified
    replaced_dst = False

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dst
        real_replace(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_dst = True

    def fail_replacement_sync(self: permissions.PinnedDirectory) -> None:
        if replaced_dst:
            raise OSError(errno.EIO, "replacement directory sync failed")
        real_sync(self)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", fail_replacement_sync)
    with pytest.raises(OSError, match="replacement directory sync failed"):
        backups.snapshot(till.backups.database, key, folder, START)

    rollbacks = list(folder.glob(f"{destination.name}.rollback-*"))
    assert len(rollbacks) == 1
    rb_path = rollbacks[0]
    assert rb_path.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 2

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", real_replace)
    events: list[str] = []

    def tracked_unlink_verified(
        self: permissions.PinnedDirectory,
        name: str,
        expected: permissions.FileIdentity,
        **kwargs: Any,
    ) -> bool:
        events.append(f"unlink:{name}")
        return real_unlink_verified(self, name, expected, **kwargs)

    monkeypatch.setattr(permissions.PinnedDirectory, "unlink_verified", tracked_unlink_verified)

    if mode == "sync_fails_retains_rollback":

        def fail_recovery_sync(self: permissions.PinnedDirectory) -> None:
            events.append("sync_fail")
            raise OSError(errno.EIO, "recovery directory sync failed")

        monkeypatch.setattr(permissions.PinnedDirectory, "sync", fail_recovery_sync)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        assert events == ["sync_fail"]
        assert rb_path.exists()
        assert rb_path.read_bytes() == previous_bytes

        # Once directory sync succeeds, recovery establishes durability first and then removes the rollback.
        events.clear()

        def ok_recovery_sync(self: permissions.PinnedDirectory) -> None:
            events.append("sync_ok")
            real_sync(self)

        monkeypatch.setattr(permissions.PinnedDirectory, "sync", ok_recovery_sync)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        assert events == ["sync_ok", f"unlink:{rb_path.name}", "sync_ok"]
        assert not rb_path.exists()
        assert check_copy(destination, key)[1] == 2
    else:

        def remove_dest_during_sync(self: permissions.PinnedDirectory) -> None:
            events.append("sync_ok")
            real_sync(self)
            destination.unlink()

        monkeypatch.setattr(permissions.PinnedDirectory, "sync", remove_dest_during_sync)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        assert events == ["sync_ok"]
        assert rb_path.exists()
        assert rb_path.read_bytes() == previous_bytes


@pytest.mark.parametrize("mode", ["disappeared_during_sync", "modified_in_place_during_sync", "uncertain_recheck"])
def test_publish_verified_revalidates_destination_after_sync_and_preserves_rollback(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    real_sync = permissions.PinnedDirectory.sync
    real_verify_file = permissions.PinnedDirectory.verify_file
    real_unlink_verified = permissions.PinnedDirectory.unlink_verified
    replaced_dst = False
    synced_after_replace = False
    unlink_calls: list[str] = []

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dst
        real_replace(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_dst = True

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal synced_after_replace
        real_sync(self)
        if replaced_dst and not synced_after_replace:
            synced_after_replace = True
            if mode == "disappeared_during_sync":
                destination.unlink()
            elif mode == "modified_in_place_during_sync":
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.truncate(16)
                    handle.write(b"changed-in-sync!")
                    handle.flush()

    def spy_verify_file(self: permissions.PinnedDirectory, name: str, expected: permissions.FileIdentity) -> None:
        if mode == "uncertain_recheck" and synced_after_replace and name == destination.name:
            raise OSError(errno.EIO, "transient recheck error after sync")
        real_verify_file(self, name, expected)

    def spy_unlink_verified(
        self: permissions.PinnedDirectory,
        name: str,
        expected: permissions.FileIdentity,
        **kwargs: Any,
    ) -> bool:
        if replaced_dst:
            unlink_calls.append(name)
        return real_unlink_verified(self, name, expected, **kwargs)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)
    monkeypatch.setattr(permissions.PinnedDirectory, "verify_file", spy_verify_file)
    monkeypatch.setattr(permissions.PinnedDirectory, "unlink_verified", spy_unlink_verified)

    with pytest.raises(OSError):
        backups.snapshot(till.backups.database, key, folder, START)

    assert synced_after_replace
    rollbacks = list(folder.glob(f"{destination.name}.rollback-*"))
    if mode == "modified_in_place_during_sync":
        # Confirmed post-sync mismatch restores the verified previous backup over the damaged file
        # (via atomic RENAME_EXCHANGE + verified unlink of the displaced damaged destination).
        assert rollbacks == []
        assert destination.exists()
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1
    else:
        assert unlink_calls == []
        assert len(rollbacks) == 1
        assert rollbacks[0].read_bytes() == previous_bytes
        assert check_copy(rollbacks[0], key)[1] == 1
        if mode == "disappeared_during_sync":
            # Recovery can now restore the preserved rollback over the missing destination.
            monkeypatch.setattr(permissions.PinnedDirectory, "sync", real_sync)
            monkeypatch.setattr(permissions.PinnedDirectory, "verify_file", real_verify_file)
            monkeypatch.setattr(permissions.PinnedDirectory, "unlink_verified", real_unlink_verified)
            database.recover_rollbacks(folder, re.escape(destination.name), key)
            assert destination.read_bytes() == previous_bytes
            assert check_copy(destination, key)[1] == 1
        elif mode == "uncertain_recheck":
            assert check_copy(destination, key)[1] == 2


@pytest.mark.parametrize("mode", ["disappeared_during_sync", "modified_in_place_during_sync", "uncertain_recheck"])
def test_publish_verified_revalidates_new_destination_after_sync(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    earlier = folder / backups.name_for(START)
    earlier_bytes = earlier.read_bytes()
    assert check_copy(earlier, key)[1] == 1

    sell(till, 2)
    newer_at = START + 300
    destination = folder / backups.name_for(newer_at)
    assert not destination.exists()

    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_sync = permissions.PinnedDirectory.sync
    real_verify_file = permissions.PinnedDirectory.verify_file
    replaced_dst = False
    synced_after_replace = False

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dst
        real_promote(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_dst = True

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal synced_after_replace
        real_sync(self)
        if replaced_dst and not synced_after_replace:
            synced_after_replace = True
            if mode == "disappeared_during_sync":
                destination.unlink()
            elif mode == "modified_in_place_during_sync":
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.truncate(16)
                    handle.write(b"changed-in-sync!")
                    handle.flush()

    def spy_verify_file(self: permissions.PinnedDirectory, name: str, expected: permissions.FileIdentity) -> None:
        if mode == "uncertain_recheck" and synced_after_replace and name == destination.name:
            raise OSError(errno.EIO, "transient recheck error after sync on new file")
        real_verify_file(self, name, expected)

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)
    monkeypatch.setattr(permissions.PinnedDirectory, "verify_file", spy_verify_file)

    with pytest.raises(OSError):
        backups.snapshot(till.backups.database, key, folder, newer_at)

    assert synced_after_replace
    assert earlier.read_bytes() == earlier_bytes
    assert check_copy(earlier, key)[1] == 1
    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []
    if mode == "modified_in_place_during_sync":
        # Confirmed post-sync mismatch removes the damaged final-named file so rotation cannot pick it.
        assert not destination.exists()
    elif mode == "uncertain_recheck":
        # Inconclusive I/O preserves the verified newly published backup.
        assert destination.exists()
        assert check_copy(destination, key)[1] == 2
    elif mode == "disappeared_during_sync":
        assert not destination.exists()


@pytest.mark.parametrize("mode", ["normal_order", "staging_sync_fails"])
def test_hardlink_rollback_staging_syncs_before_replace_and_aborts_on_sync_failure(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    real_try_hardlink = permissions.PinnedDirectory._try_hardlink
    real_sync = permissions.PinnedDirectory.sync
    real_replace = permissions.PinnedDirectory.replace
    events: list[tuple[str, bool]] = []
    linked = False
    replaced_dst = False
    failed_once = False

    def spy_try_hardlink(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        nonlocal linked
        ok = real_try_hardlink(self, src_name, dst_name)
        if ok and src_name == destination.name and ".rollback-" in dst_name:
            linked = True
            events.append(("hardlink", True))
        return ok

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal failed_once
        if linked and not replaced_dst:
            has_rollback = bool(list(self.folder.glob(f"{destination.name}.rollback-*")))
            events.append(("pre_replace_sync", has_rollback))
            if mode == "staging_sync_fails" and not failed_once:
                failed_once = True
                raise OSError(errno.EIO, "hardlink staging sync failed")
        real_sync(self)

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dst
        if dst_name == destination.name:
            replaced_dst = True
            events.append(("replace", True))
        real_replace(self, src_name, dst_name)

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", spy_try_hardlink)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)
    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)

    if mode == "normal_order":
        backups.snapshot(till.backups.database, key, folder, START)
        assert linked
        assert events[:3] == [("hardlink", True), ("pre_replace_sync", True), ("replace", True)]
        assert check_copy(destination, key)[1] == 2
        assert list(folder.glob("*.rollback-*")) == []
        assert list(folder.glob("*.partial-*")) == []
    else:
        with pytest.raises(OSError, match="hardlink staging sync failed"):
            backups.snapshot(till.backups.database, key, folder, START)
        assert linked
        assert not replaced_dst
        assert events[0] == ("hardlink", True)
        assert events[1] == ("pre_replace_sync", True)
        assert ("replace", True) not in events
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1
        assert list(folder.glob("*.rollback-*")) == []
        assert list(folder.glob("*.partial-*")) == []


@pytest.mark.parametrize(
    "mode",
    ["replaced_existing", "disappeared_existing", "modified_in_place_copy_fallback", "appeared_new_destination"],
)
def test_publish_verified_rechecks_destination_before_replace(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "modified_in_place_copy_fallback" and sys.platform == "win32":
        pytest.skip("Windows st_ctime_ns is creation time rather than POSIX inode change time")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    previous_bytes = b""
    if mode != "appeared_new_destination":
        backups.snapshot(till.backups.database, key, folder, START)
        previous_bytes = (folder / backups.name_for(START)).read_bytes()
    destination = folder / backups.name_for(START)

    sell(till, 2)
    real_stage = permissions.PinnedDirectory._stage_rollback_copy
    real_probe = permissions.PinnedDirectory._probe_existing_regular_file
    real_replace = permissions.PinnedDirectory.replace
    replace_called_for_dst = False
    intervened = False
    intervening_bytes = b""

    if mode == "modified_in_place_copy_fallback":

        def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
            self._hardlinks_unsupported = True
            return False

        monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)

    if mode == "appeared_new_destination":

        def appear_after_probe(self: permissions.PinnedDirectory, name: str) -> permissions.FileIdentity | None:
            nonlocal intervened, intervening_bytes
            result = real_probe(self, name)
            if name == destination.name and result is None and not intervened:
                intervening_bytes = b"newly appeared destination before replace"
                destination.write_bytes(intervening_bytes)
                intervened = True
            return result

        monkeypatch.setattr(permissions.PinnedDirectory, "_probe_existing_regular_file", appear_after_probe)
    else:

        def intervene_during_stage(
            self: permissions.PinnedDirectory, dst_name: str, dst_id: permissions.FileIdentity
        ) -> tuple[str, permissions.FileIdentity]:
            nonlocal intervened, intervening_bytes
            result = real_stage(self, dst_name, dst_id)
            if dst_name == destination.name and not intervened:
                if mode == "replaced_existing":
                    intervening_bytes = b"intervening newer destination file"
                    replacement = folder / "intervening.tmp"
                    replacement.write_bytes(intervening_bytes)
                    replacement.replace(destination)
                elif mode == "disappeared_existing":
                    destination.unlink()
                elif mode == "modified_in_place_copy_fallback":
                    before = os.lstat(destination)
                    raw = bytearray(destination.read_bytes())
                    raw[0] ^= 0xFF
                    intervening_bytes = bytes(raw)
                    with destination.open("r+b") as handle:
                        handle.seek(0)
                        handle.write(intervening_bytes)
                        handle.flush()
                    os.utime(destination, ns=(before.st_atime_ns, before.st_mtime_ns))
                    after = os.lstat(destination)
                    assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
                        before.st_dev,
                        before.st_ino,
                        before.st_size,
                        before.st_mtime_ns,
                    )
                    assert after.st_ctime_ns != before.st_ctime_ns
                intervened = True
            return result

        monkeypatch.setattr(permissions.PinnedDirectory, "_stage_rollback_copy", intervene_during_stage)

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replace_called_for_dst
        if dst_name == destination.name:
            replace_called_for_dst = True
        real_replace(self, src_name, dst_name)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)

    with pytest.raises(OSError):
        backups.snapshot(till.backups.database, key, folder, START)

    assert intervened
    assert not replace_called_for_dst
    assert list(folder.glob("*.partial-*")) == []
    if mode == "appeared_new_destination":
        assert destination.read_bytes() == intervening_bytes
        assert list(folder.glob("*.rollback-*")) == []
    else:
        # Original destination was no longer confirmed intact, so the staged rollback must be preserved.
        rollbacks = list(folder.glob("*.rollback-*"))
        assert len(rollbacks) == 1
        assert rollbacks[0].read_bytes() == previous_bytes
        assert check_copy(rollbacks[0], key)[1] == 1
        if mode == "disappeared_existing":
            assert not destination.exists()
            database.recover_rollbacks(folder, re.escape(destination.name), key)
            assert destination.exists()
            assert destination.read_bytes() == previous_bytes
            assert check_copy(destination, key)[1] == 1
            assert list(folder.glob("*.rollback-*")) == []
        else:
            assert destination.read_bytes() == intervening_bytes


def test_hardlink_staging_preserves_rollback_when_destination_disappears_during_sync(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()

    sell(till, 2)
    real_sync = permissions.PinnedDirectory.sync
    removed_during_sync = False

    def unlink_dst_during_staging_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal removed_during_sync
        real_sync(self)
        if not removed_during_sync and list(self.folder.glob(f"{destination.name}.rollback-*")):
            destination.unlink()
            removed_during_sync = True

    monkeypatch.setattr(permissions.PinnedDirectory, "sync", unlink_dst_during_staging_sync)

    with pytest.raises(OSError):
        backups.snapshot(till.backups.database, key, folder, START)

    assert removed_during_sync
    assert not destination.exists()
    rollbacks = list(folder.glob(f"{destination.name}.rollback-*"))
    assert len(rollbacks) == 1
    assert rollbacks[0].read_bytes() == previous_bytes
    assert check_copy(rollbacks[0], key)[1] == 1

    monkeypatch.setattr(permissions.PinnedDirectory, "sync", real_sync)
    database.recover_rollbacks(folder, re.escape(destination.name), key)
    assert destination.exists()
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize(
    "mode",
    [
        "mtime_finalized_on_writer_close",
        "swapped_at_writer_close_boundary",
        "modified_after_readonly_readback_before_replace",
    ],
)
def test_deliver_windows_writer_close_timestamp_finalization_boundary(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()

    sell(till, 2)
    monkeypatch.setattr(permissions.PinnedDirectory, "keeps_open_across_replace", property(lambda _self: False))

    real_fdopen = os.fdopen
    real_verified_readback = permissions.PinnedDirectory.verified_readback
    real_publish = permissions.PinnedDirectory.publish_verified
    writer_closed = False
    readback_saw_closed_writer = False
    boundary_triggered = False

    class _CloseBoundaryFile:
        def __init__(self, wrapped: Any, partial_path: Path) -> None:
            self._wrapped = wrapped
            self._partial_path = partial_path

        def __getattr__(self, attr: str) -> Any:
            return getattr(self._wrapped, attr)

        def __enter__(self) -> Self:
            self._wrapped.__enter__()
            return self

        def __exit__(self, exc_type: object, exc: object, tb: object) -> Any:
            nonlocal writer_closed, boundary_triggered
            result = self._wrapped.__exit__(exc_type, exc, tb)
            writer_closed = True
            if self._partial_path.exists() and not boundary_triggered:
                if mode == "mtime_finalized_on_writer_close":
                    st = os.lstat(self._partial_path)
                    os.utime(self._partial_path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
                    boundary_triggered = True
                elif mode == "swapped_at_writer_close_boundary":
                    replacement = folder / "swapped-partial.tmp"
                    replacement.write_bytes(self._partial_path.read_bytes())
                    replacement.replace(self._partial_path)
                    boundary_triggered = True
            return result

    def wrapped_fdopen(fd: int, file_mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        fh = real_fdopen(fd, file_mode, *args, **kwargs)
        if file_mode == "r+b":
            partials = list(folder.glob(f"{destination.name}.partial-*"))
            if len(partials) == 1:
                return _CloseBoundaryFile(fh, partials[0])
        return fh

    @contextmanager
    def spy_verified_readback(
        self: permissions.PinnedDirectory, name: str
    ) -> Iterator[tuple[Path, permissions.FileIdentity]]:
        nonlocal readback_saw_closed_writer
        if name.startswith(f"{destination.name}.partial-"):
            readback_saw_closed_writer = writer_closed
        with real_verified_readback(self, name) as result:
            yield result

    def mutate_before_publish(
        self: permissions.PinnedDirectory,
        src_name: str,
        dst_name: str,
        expected: permissions.FileIdentity,
        *,
        expected_metadata: permissions.FileMetadata | None = None,
    ) -> None:
        nonlocal boundary_triggered
        if mode == "modified_after_readonly_readback_before_replace" and not boundary_triggered:
            target = self.folder / src_name
            with target.open("r+b") as handle:
                handle.seek(0)
                handle.truncate(16)
                handle.write(b"post-close-tampr")
                handle.flush()
            boundary_triggered = True
        real_publish(self, src_name, dst_name, expected, expected_metadata=expected_metadata)

    monkeypatch.setattr(os, "fdopen", wrapped_fdopen)
    monkeypatch.setattr(permissions.PinnedDirectory, "verified_readback", spy_verified_readback)
    monkeypatch.setattr(permissions.PinnedDirectory, "publish_verified", mutate_before_publish)

    if mode == "mtime_finalized_on_writer_close":
        backups.snapshot(till.backups.database, key, folder, START)
        assert writer_closed
        assert boundary_triggered
        assert readback_saw_closed_writer
        assert check_copy(destination, key)[1] == 2
        assert list(folder.glob("*.partial-*")) == []
        assert list(folder.glob("*.rollback-*")) == []
    else:
        with pytest.raises(OSError):
            backups.snapshot(till.backups.database, key, folder, START)
        assert writer_closed
        assert boundary_triggered
        assert readback_saw_closed_writer
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1
        assert list(folder.glob("*.partial-*")) == []
        assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize(
    "mode",
    [
        "hardlink_in_place_tamper_before_restore",
        "copy_fallback_in_place_tamper_preserving_size_and_mtime_before_restore",
        "hardlink_legitimate_restore_succeeds_despite_link_and_rename_ctime_change",
        "post_replace_in_place_tamper_during_restore",
    ],
)
def test_rollback_failed_publish_revalidates_rollback_metadata(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "copy_fallback_in_place_tamper_preserving_size_and_mtime_before_restore" and sys.platform == "win32":
        pytest.skip("Windows st_ctime_ns is creation time rather than POSIX inode change time")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()

    if mode == "copy_fallback_in_place_tamper_preserving_size_and_mtime_before_restore":

        def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
            self._hardlinks_unsupported = True
            return False

        monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)

    sell(till, 2)
    real_replace = permissions.PinnedDirectory.replace
    triggered_publish_fail = False
    tampered_rollback = False
    replace_calls = 0

    def intercept_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal triggered_publish_fail, tampered_rollback, replace_calls
        if dst_name == destination.name:
            replace_calls += 1
            if replace_calls == 1:
                real_replace(self, src_name, dst_name)
                # Corrupt writer-owned destination in-place so _rollback_failed_publish runs on owned entry.
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.truncate(24)
                    handle.write(b"corrupt published destin")
                    handle.flush()
                triggered_publish_fail = True
                rollbacks = list(self.folder.glob(f"{destination.name}.rollback-*"))
                assert len(rollbacks) == 1
                rb = rollbacks[0]
                if mode == "hardlink_in_place_tamper_before_restore":
                    before = os.lstat(rb)
                    with rb.open("r+b") as handle:
                        handle.seek(0)
                        handle.truncate(16)
                        handle.write(b"tampered-rb-data")
                        handle.flush()
                    after = os.lstat(rb)
                    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
                    tampered_rollback = True
                elif mode == "copy_fallback_in_place_tamper_preserving_size_and_mtime_before_restore":
                    before = os.lstat(rb)
                    raw = bytearray(rb.read_bytes())
                    raw[0] ^= 0xFF
                    with rb.open("r+b") as handle:
                        handle.seek(0)
                        handle.write(raw)
                        handle.flush()
                    os.utime(rb, ns=(before.st_atime_ns, before.st_mtime_ns))
                    after = os.lstat(rb)
                    assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
                        before.st_dev,
                        before.st_ino,
                        before.st_size,
                        before.st_mtime_ns,
                    )
                    assert after.st_ctime_ns != before.st_ctime_ns
                    tampered_rollback = True
                return
        real_replace(self, src_name, dst_name)

    real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target

    def intercept_rollback_replace(
        self: permissions.PinnedDirectory,
        src_name: str,
        dst_name: str,
        expected_dst_id: permissions.FileIdentity,
        expected_dst_metadata: permissions.FileMetadata | None,
        expected_src_id: permissions.FileIdentity,
    ) -> None:
        nonlocal replace_calls, tampered_rollback
        replace_calls += 1
        real_replace_corrupt(self, src_name, dst_name, expected_dst_id, expected_dst_metadata, expected_src_id)
        if mode == "post_replace_in_place_tamper_during_restore":
            before = os.lstat(destination)
            with destination.open("r+b") as handle:
                handle.seek(0)
                handle.truncate(16)
                handle.write(b"tampered-restord")
                handle.flush()
            after = os.lstat(destination)
            assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
            tampered_rollback = True

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", intercept_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", intercept_rollback_replace)

    with pytest.raises(permissions.FileIdentityMismatchError):
        backups.snapshot(till.backups.database, key, folder, START)

    assert triggered_publish_fail
    if mode == "hardlink_legitimate_restore_succeeds_despite_link_and_rename_ctime_change":
        assert replace_calls == 2
        assert destination.exists()
        assert destination.read_bytes() == previous_bytes
        assert check_copy(destination, key)[1] == 1
        assert list(folder.glob("*.rollback-*")) == []
    else:
        assert tampered_rollback
        assert not destination.exists()


def test_copy_fallback_promotion_preserves_existing_rollback_on_name_collision(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)

    # Plant an existing unresolved rollback entry whose random token will collide on the first attempt.
    existing_rollback = folder / f"{destination.name}.rollback-deadbeef"
    existing_sentinel = b"existing unresolved rollback must never be overwritten"
    existing_rollback.write_bytes(existing_sentinel)

    def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        self._hardlinks_unsupported = True
        return False

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)
    # Keep the planted rollback intact across snapshot's initial recovery pass so publish_verified faces the collision.
    monkeypatch.setattr(database, "recover_rollbacks", lambda *_args, **_kwargs: None)

    tokens = iter(["deadbeef", "cafebabe"])
    real_token_hex = permissions.secrets.token_hex
    real_promote_staging = permissions.PinnedDirectory._promote_staging_to_rollback
    promoted_names: list[str] = []
    real_promote = permissions.PinnedDirectory._promote_exclusive
    in_promote_staging = False

    def colliding_token_hex(nbytes: int | None = None) -> str:
        if in_promote_staging:
            try:
                return next(tokens)
            except StopIteration:
                pass
        return real_token_hex(nbytes)

    def wrap_promote_staging(self: permissions.PinnedDirectory, staging_name: str, dst_name: str) -> str:
        nonlocal in_promote_staging
        in_promote_staging = True
        try:
            return real_promote_staging(self, staging_name, dst_name)
        finally:
            in_promote_staging = False

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        promoted_names.append(dst_name)
        real_promote(self, src_name, dst_name)

    monkeypatch.setattr(permissions.secrets, "token_hex", colliding_token_hex)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_staging_to_rollback", wrap_promote_staging)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)

    sell(till, 2)
    backups.snapshot(till.backups.database, key, folder, START)

    assert f"{destination.name}.rollback-deadbeef" in promoted_names
    assert f"{destination.name}.rollback-cafebabe" in promoted_names
    assert existing_rollback.exists()
    assert existing_rollback.read_bytes() == existing_sentinel
    assert check_copy(destination, key)[1] == 2
    assert list(folder.glob("*.partial-*")) == []
    assert [p.name for p in folder.glob("*.rollback-*")] == [existing_rollback.name]


def test_recover_rollbacks_cleanup_detects_in_place_rewrite_preserving_size_and_mtime(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("Windows st_ctime_ns is creation time rather than POSIX inode change time")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    backups.snapshot(till.backups.database, key, folder, START)
    newer_bytes = destination.read_bytes()
    destination.unlink()

    rb_older = folder / f"{destination.name}.rollback-11111111"
    rb_newer = folder / f"{destination.name}.rollback-22222222"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(newer_bytes)
    base_ns = 1_700_000_000_000_000_000
    os.utime(rb_older, ns=(base_ns, base_ns))
    os.utime(rb_newer, ns=(base_ns + 10_000_000_000, base_ns + 10_000_000_000))

    real_check_copy = database.check_copy
    rewrote_restored = False

    def rewrite_restored_before_cleanup(path: Path, k: bytes) -> tuple[int, int]:
        nonlocal rewrote_restored
        result = real_check_copy(path, k)
        # Once rb_newer has been restored to destination, rewrite destination in-place preserving size & mtime
        # while rb_older is being checked for cleanup.
        if destination.exists() and not rb_newer.exists() and not rewrote_restored:
            before = os.lstat(destination)
            raw = bytearray(destination.read_bytes())
            raw[0] ^= 0xFF
            with destination.open("r+b") as handle:
                handle.seek(0)
                handle.write(raw)
                handle.flush()
            os.utime(destination, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = os.lstat(destination)
            assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            )
            assert after.st_ctime_ns != before.st_ctime_ns
            rewrote_restored = True
        return result

    monkeypatch.setattr(database, "check_copy", rewrite_restored_before_cleanup)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert rewrote_restored
    assert not rb_newer.exists()
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes
    assert real_check_copy(rb_older, key)[1] == 1


def test_rollback_cleanup_preserves_entry_when_identity_cannot_be_established(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    rollback = folder / f"{destination.name}.rollback-22222222"
    rollback.write_bytes(destination.read_bytes())

    # Direct fault control: _unlink_verified_rollback with expected_id=None must preserve the entry.
    with permissions.pin_directory(folder) as pinned:
        removed = database._unlink_verified_rollback(
            pinned, folder, rollback.name, None, logging.getLogger(__name__), "an obsolete"
        )
    assert not removed
    assert rollback.exists()

    # Zero-inode fault during verified_readback must preserve the rollback entry in recover_rollbacks.
    real_fstat = os.fstat
    rb_ino = os.lstat(rollback).st_ino

    def zero_inode_for_rollback(fd: int) -> os.stat_result:
        info = real_fstat(fd)
        if info.st_ino == rb_ino:
            return os.stat_result((info[0], 0, *info[2:]))
        return info

    if os.name != "nt":
        monkeypatch.setattr(os, "fstat", zero_inode_for_rollback)
        database.recover_rollbacks(folder, re.escape(destination.name), key)
        assert rollback.exists()


@pytest.mark.parametrize("enough_unlinked_room", [False, True])
def test_make_room_accounts_for_hardlinked_rollback_under_low_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enough_unlinked_room: bool
) -> None:
    names = older(tmp_path, 3000, 2000, 1000)
    hardlinked_old = tmp_path / names[0]
    unlinked_old = tmp_path / names[1]
    newest_kept = tmp_path / names[2]
    hardlinked_old.write_bytes(bytes(10_000))
    unlinked_old.write_bytes(bytes(4_000 if enough_unlinked_room else 1_500))
    newest_kept.write_bytes(bytes(1_000))

    preserved_rollback = tmp_path / f"{hardlinked_old.name}.rollback-abcdef01"
    try:
        os.link(hardlinked_old, preserved_rollback)
    except OSError as error:
        if error.errno in permissions._HARDLINK_UNSUPPORTED_ERRNOS:
            pytest.skip("filesystem does not support hard links")
        raise

    assert os.lstat(hardlinked_old).st_nlink == 2
    assert os.lstat(unlinked_old).st_nlink == 1

    # Need 3_000 bytes with 0 free. Unlinking hardlinked_old would free 0 bytes because
    # preserved_rollback shares its inode.
    full_drive = _DiskUsage(20_000, 20_000, 0)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: full_drive)

    made = tmp_path / backups.name_for(START)
    result = backups._make_room(made, 3_000)

    if not enough_unlinked_room:
        # True reclaimable space is 1_500 < 3_000; must return False and preserve all history.
        assert result is False
        assert hardlinked_old.exists()
        assert preserved_rollback.exists()
        assert unlinked_old.exists()
        assert newest_kept.exists()
    else:
        # True reclaimable space is 4_000 >= 3_000 from unlinked_old alone; must skip
        # hardlinked_old (0 freed bytes) and evict only unlinked_old.
        assert result is True
        assert hardlinked_old.exists()
        assert preserved_rollback.exists()
        assert not unlinked_old.exists()
        assert newest_kept.exists()


def test_make_room_skips_snapshot_that_becomes_hardlinked_before_unlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = older(tmp_path, 2000, 1000)
    candidate = tmp_path / names[0]
    newest_kept = tmp_path / names[1]
    candidate.write_bytes(bytes(5_000))
    newest_kept.write_bytes(bytes(1_000))
    preserved_rollback = tmp_path / f"{candidate.name}.rollback-99999999"

    full_drive = _DiskUsage(10_000, 10_000, 0)
    disk_calls = 0

    def racing_disk_usage(_path: Any) -> _DiskUsage:
        nonlocal disk_calls
        disk_calls += 1
        # After initial measurement (disk_calls == 1) and before unlink re-stat, add a hard link.
        if disk_calls == 2 and not preserved_rollback.exists():
            os.link(candidate, preserved_rollback)
        return full_drive

    try:
        # Probe hardlink support first.
        probe = tmp_path / "probe.link"
        os.link(newest_kept, probe)
        probe.unlink()
    except OSError as error:
        if error.errno in permissions._HARDLINK_UNSUPPORTED_ERRNOS:
            pytest.skip("filesystem does not support hard links")
        raise

    monkeypatch.setattr(shutil, "disk_usage", racing_disk_usage)

    assert backups._make_room(tmp_path / backups.name_for(START), 3_000) is False
    assert candidate.exists()
    assert preserved_rollback.exists()
    assert newest_kept.exists()


def test_deliver_fails_closed_before_publication_on_unsupported_platform(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    previous_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    monkeypatch.setattr(permissions, "_supports_posix_dir_fd", lambda: False)
    monkeypatch.setattr(sys, "platform", "unsupported-synthetic-os")
    replace_calls: list[tuple[str, str]] = []
    real_replace = permissions.PinnedDirectory.replace

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        replace_calls.append((src_name, dst_name))
        real_replace(self, src_name, dst_name)

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)

    next_time = START + backups.SNAPSHOT_EVERY
    with pytest.raises(OSError, match="cannot publish backup transactionally"):
        backups.snapshot(till.backups.database, key, folder, next_time)
    assert not (folder / backups.name_for(next_time)).exists()
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.partial-*")) == []

    with pytest.raises(OSError, match="cannot publish backup transactionally"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert destination.read_bytes() == previous_bytes
    assert check_copy(destination, key)[1] == 1
    assert copies(folder) == [destination]
    assert list(folder.glob("*.partial-*")) == []
    assert replace_calls == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX fstat st_ino test")
def test_pinned_directory_fails_closed_when_inode_is_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "usb"
    folder.mkdir()
    with permissions.pin_directory(folder) as pinned:
        real_fstat = os.fstat
        opened_fds: list[int] = []

        def zero_ino_fstat(fd: int) -> Any:
            real = real_fstat(fd)
            opened_fds.append(fd)
            return SimpleNamespace(st_mode=real.st_mode, st_dev=real.st_dev, st_ino=0)

        monkeypatch.setattr(os, "fstat", zero_ino_fstat)
        with pytest.raises(OSError, match="no verifiable file identity"):
            pinned.open_new_file("zero-ino.partial-00000000")

        monkeypatch.undo()
        assert len(opened_fds) == 1
        with pytest.raises(OSError) as bad_fd:
            os.fstat(opened_fds[0])
        assert bad_fd.value.errno == errno.EBADF
        assert not (folder / "zero-ino.partial-00000000").exists()

        sample = folder / "sample.db"
        sample.write_bytes(b"ok")
        with pytest.raises(OSError, match="no verifiable file identity"):
            pinned.verify_file("sample.db", permissions.FileIdentity(posix=(1, 0)))


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_snapshot_barrier_swap_folder_before_rotation(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")
    monkeypatch.setattr(backups, "KEEP_SNAPSHOTS", 1)
    monkeypatch.setattr(backups, "KEEP_DAYS", 1)

    outside = tmp_path / "outside"
    outside.mkdir()
    outside_old = outside / backups.name_for(START - 86400 * 60)
    outside_old.write_bytes(b"keep-old")

    real_backup = backups.backup

    def barrier_backup(*arguments: Any, **options: Any) -> None:
        real_backup(*arguments, **options)
        folder.rename(tmp_path / "folder-moved")
        folder.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(backups, "backup", barrier_backup)
    with pytest.raises(ValueError, match="cannot be a link"):
        backups.snapshot(till.backups.database, key, folder, START)
    assert outside_old.read_bytes() == b"keep-old"


def test_a_half_copy_left_by_a_power_cut_is_removed(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    folder = backups.prepare(tmp_path, till.backups.till_folder, "abc123")
    till.backups.chosen(folder, START)
    left = folder / f"{backups.name_for(START - 7200)}.partial-0123abcd"
    left.write_bytes(b"half")
    till.backups.job(START)()
    assert not left.exists() and len(copies(folder)) == 1


# ----- the screens -----


class Screens:
    def __init__(self, till: Till) -> None:
        self.clock = START
        self.app = Controller(till)
        self.app.now = lambda: self.clock

    @property
    def view(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.app.view)

    def settle(self) -> None:
        # rule20-signal: ends when the result is in; fails if the worker thread has exited without delivering one
        while self.app.backups.running:
            jobs, alive = self.app._bg_seq, working(self.app)
            QCoreApplication.processEvents()
            # With no worker alive, its result was already queued and has just been delivered. That ends
            # the backup, or its callback started the next job, as choosing a folder does for the first copy.
            delivered = not self.app.backups.running or self.app._bg_seq != jobs
            assert alive or delivered, "the backup thread ended with no result"
            time.sleep(PUMP)

    def tick(self, after: float = 0) -> None:
        self.clock += after
        self.app.backups.tick()
        self.settle()

    def choose(self, folder: Path) -> None:
        admin(self.app, "backups")
        self.app.backups.choose()
        self.app.backups.browse(str(folder))
        self.app.backups.useHere()
        self.settle()


@pytest.fixture
def screens(till: Till, qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[Screens]:
    assert qt_app
    # Closing gives a slow drive only so long. A busy test machine can be slower than that, so these
    # screens wait for the copy; the test of giving up sets its own limit.
    monkeypatch.setattr(backing_up, "CLOSE_WAIT", None)
    made = Screens(till)
    made.settle()
    yield made
    made.settle()
    made.app.close()


def test_the_demo_has_nothing_to_back_up_and_says_nothing() -> None:
    till = demo_till()
    app = Controller(till)
    assert till.backups is None and cast(dict[str, Any], app.view)["backupWarning"] == ""
    app.close()


def test_a_trial_warns_until_a_folder_is_chosen_and_a_copy_is_good(screens: Screens, tmp_path: Path) -> None:
    assert screens.view["backupWarning"] == "NO BACKUP SET UP"
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)
    assert screens.view["backupWarning"] == ""
    shown = screens.view["backups"]
    assert shown["lastGood"] == "14 Mar 2026, 10:00" and not shown["error"]
    assert len(copies(Path(shown["folder"]))) == 1


def test_copies_follow_the_interval(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    folder = Path(screens.view["backups"]["folder"])
    screens.tick(after=backups.SNAPSHOT_EVERY - 1)
    assert len(copies(folder)) == 1
    screens.tick(after=1)
    assert len(copies(folder)) == 2


def test_the_copy_is_made_off_the_screen_thread_and_selling_goes_on(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screens.choose(tmp_path)
    real, released = backups.backup, threading.Event()
    threads: list[threading.Thread] = []

    def slow(*arguments: Any, **options: Any) -> None:
        threads.append(threading.current_thread())
        released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        real(*arguments, **options)

    monkeypatch.setattr(backups, "backup", slow)
    screens.clock += backups.SNAPSHOT_EVERY
    try:
        screens.app.backups.tick()
        screens.app.backups.tick()  # one at a time
        sell(screens.app.till, 1)
        assert screens.app.backups.running
    finally:
        released.set()
    screens.settle()
    assert len(threads) == 1 and threads[0] is not threading.main_thread()


def test_a_disconnected_drive_shows_the_error_and_is_retried_when_it_is_back(screens: Screens, tmp_path: Path) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)
    folder = Path(screens.view["backups"]["folder"])
    away = tmp_path / "pulled-out"
    usb.rename(away)
    screens.tick(after=backups.SNAPSHOT_EVERY)
    assert "not connected" in screens.view["backups"]["error"]
    assert screens.view["backups"]["lastGood"] == "14 Mar 2026, 10:00"
    assert screens.view["backupWarning"] == ""  # the last good one is still recent
    screens.tick(after=backups.OVERDUE_AFTER)
    assert screens.view["backupWarning"] == "BACKUP OVERDUE"
    away.rename(usb)
    screens.tick(after=backups.RETRY_EVERY)
    assert screens.view["backupWarning"] == "" and not screens.view["backups"]["error"]
    assert len(copies(folder)) == 2


def test_the_folder_and_last_good_time_survive_a_restart(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    folder = screens.view["backups"]["folder"]
    screens.app.till.close()
    reopened, _ = open_past_setup(tmp_path / "till")
    assert reopened.backups is not None
    assert str(reopened.backups.folder) == folder and reopened.backups.last_good == START
    reopened.close()


def test_a_tick_leaves_the_message_alone(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    screens.app._emit("Something to read.")
    screens.tick(after=backups.SNAPSHOT_EVERY)
    assert screens.view["message"] == "Something to read."


def test_the_backup_screen_needs_the_admin_passcode(screens: Screens) -> None:
    screens.app.backups.choose()
    assert not screens.view["backups"]
    screens.app.go("backups")
    assert screens.view["lock"] and screens.view["screen"] != "backups"


# ----- a full drive -----


def full(kind: str) -> Exception:
    if kind == "system":
        return OSError(errno.ENOSPC, "No space left on device")
    return cast(Exception, sqlcipher.OperationalError("database or disk is full"))


def room_for(monkeypatch: pytest.MonkeyPatch, held: int, kind: str) -> None:
    """A stick that can take a new copy only while it holds fewer than `held`."""
    real = database._deliver

    def limited(local: Path, destination: Path, key: bytes, expected: tuple[int, int]) -> None:
        if len(copies(destination.parent)) >= held:
            raise full(kind)
        real(local, destination, key, expected)

    monkeypatch.setattr(database, "_deliver", limited)


def older(folder: Path, *ages: int) -> list[str]:
    """Copies from that many seconds before START, or after it where negative."""
    names = [backups.name_for(START - age) for age in ages]
    for name in names:
        (folder / name).write_bytes(b"an earlier copy")
    return names


def take(till: Till, folder: Path) -> None:
    assert till.backups is not None
    till.backups.chosen(folder, START)
    till.backups.job(START)()


@pytest.mark.parametrize("kind", ["system", "database"])
def test_a_full_drive_drops_the_oldest_copies_and_tries_again(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    sell(till, 1)
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 4000, 3000, 2000, 1000)
    room_for(monkeypatch, 3, kind)
    take(till, usb)
    assert [path.name for path in copies(usb)] == [*names[2:], backups.name_for(START)]


def test_a_drive_that_stays_full_keeps_the_newest_good_copy(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 3000, 2000, 1000, -500)  # the last one made while the clock was ahead
    (usb / "photo.jpg").write_bytes(b"not ours")
    room_for(monkeypatch, 0, "database")
    with pytest.raises(sqlcipher.OperationalError, match="full"):
        take(till, usb)
    assert [path.name for path in copies(usb)] == names[2:]
    assert (usb / "photo.jpg").exists()


def test_nothing_is_removed_when_removing_could_not_make_room(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other files have filled the drive, so dropping the history would gain nothing."""
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 3000, 2000, 1000)
    room_for(monkeypatch, 0, "system")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: _DiskUsage(10, 10, 0))
    with pytest.raises(OSError, match="No space"):
        take(till, usb)
    assert [path.name for path in copies(usb)] == names


@pytest.mark.parametrize("kind", ["system", "database"])
def test_a_full_drive_is_said_in_plain_words(kind: str) -> None:
    assert backups.problem(full(kind)) == "The backup drive is full."


def test_copies_dated_ahead_do_not_take_the_recent_places() -> None:
    """A clock that was once set ahead, and has been put right."""
    ahead = [backups.name_for(START + 86400 * 400 + 60 * copy) for copy in range(backups.KEEP_SNAPSHOTS)]
    days = [backups.name_for(START - 86400 * day) for day in range(backups.KEEP_DAYS + 3, 0, -1)]
    today = [backups.name_for(START - 60 * copy) for copy in range(backups.KEEP_SNAPSHOTS + 3, -1, -1)]
    doomed = set(backups.doomed([*ahead, *days, *today], today[-1]))
    assert not doomed & set(today[-backups.KEEP_SNAPSHOTS :])
    assert set(days[: -backups.KEEP_DAYS]) <= doomed
    assert not doomed & set(days[-(backups.KEEP_DAYS - 1) :])
    assert not doomed & set(ahead)  # they may be the good ones, if it is this clock that is wrong


# ----- closing the till -----


def held_back(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event, list[str]]:
    """The first copy from now signals `entered`, then waits until `released` is set."""
    real, released, entered = backups.backup, threading.Event(), threading.Event()
    guard = threading.Lock()
    started: list[str] = []

    def slow(source: Any, destination: Path, key: bytes, **options: Any) -> None:
        with guard:
            started.append(destination.name)
            first = len(started) == 1
        if first:
            entered.set()
            released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        real(source, destination, key, **options)

    monkeypatch.setattr(backups, "backup", slow)
    return released, entered, started


def sales_in(copy: Path, till: Till) -> int:
    assert till.backups is not None
    return check_copy(copy, read_key(till.backups.till_folder / "till.key"))[1]


def test_closing_the_till_takes_a_last_copy_once(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    folder = Path(screens.view["backups"]["folder"])
    till = screens.app.till
    sell(till, 1)
    screens.clock += 60
    screens.app.close()
    screens.clock += 60
    screens.app.close()
    assert len(copies(folder)) == 2
    assert sales_in(copies(folder)[-1], till) == 1
    assert till.store.setting("backup.last_good") == str(START + 60)


def test_closing_waits_for_a_copy_in_progress_and_takes_another(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screens.choose(tmp_path)
    folder = Path(screens.view["backups"]["folder"])
    released, entered, started = held_back(monkeypatch)
    screens.clock += backups.SNAPSHOT_EVERY
    later = threading.Timer(PUMP, released.set)  # rule20-signal: the event is also set in the finally block
    try:
        screens.app.backups.tick()
        assert entered.wait(timeout=5)
        sell(screens.app.till, 1)
        screens.clock += 60
        later.start()
        screens.app.close()
        assert len(started) == 2
        assert sales_in(copies(folder)[-1], screens.app.till) == 1
    finally:
        released.set()


@pytest.mark.parametrize("wait_for_entry", [False, True])
def test_closing_with_delayed_first_worker_negative_control(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait_for_entry: bool
) -> None:
    """Negative control for the pre-runner cancellation race on close().

    Under a delayed first backup worker:
    - Without waiting for `entered` (old sequence), `close()` cancels the queued periodic job before
      its worker enters `backups.backup`, leaving `len(started) == 1`.
    - Waiting for `entered` (corrected sequence) ensures the first copy is in progress before `close()`,
      so `close()` waits for it to finish and then takes the second copy with the new sale.
    """
    screens.choose(tmp_path)
    folder = Path(screens.view["backups"]["folder"])
    released, entered, started = held_back(monkeypatch)
    slow = backups.backup

    screens.clock += backups.SNAPSHOT_EVERY
    first_at_name = backups.name_for(screens.clock)
    second_at_name = backups.name_for(screens.clock + 60)

    first_finished = threading.Event()
    second_started_after_first_finished: list[bool] = []

    def observed_backup(source: Any, destination: Path, key: bytes, **options: Any) -> None:
        if destination.name == first_at_name:
            slow(source, destination, key, **options)
            first_finished.set()
        else:
            second_started_after_first_finished.append(first_finished.is_set())
            slow(source, destination, key, **options)

    monkeypatch.setattr(backups, "backup", observed_backup)

    first_worker_queued = threading.Event()
    allow_first_worker = threading.Event()
    close_submitted = threading.Event()
    close_waited_before_release: list[bool] = []
    release_thread: threading.Thread | None = None

    executor = screens.app._backup_executor
    real_submit = executor.submit
    submissions = 0

    def delayed_submit(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        nonlocal submissions, release_thread
        submissions += 1
        if submissions == 1:

            def delayed_first() -> Any:
                first_worker_queued.set()
                assert allow_first_worker.wait(timeout=5)
                return fn(*args, **kwargs)

            return real_submit(delayed_first)

        future = real_submit(fn, *args, **kwargs)
        if submissions == 2:
            close_submitted.set()
            if not wait_for_entry:
                # Old sequence: close() already set _closed and cancelled pending bg jobs
                # before the delayed first worker could enter runner(). Release it now.
                allow_first_worker.set()
                released.set()
            else:
                # Corrected sequence: prove close()'s future blocks while the first copy is
                # held on `released`, then release the first copy so both copies complete.
                def release_after_close_waits() -> None:
                    try:
                        future.result(timeout=PUMP)
                        close_waited_before_release.append(False)
                    except TimeoutError:
                        close_waited_before_release.append(
                            not future.done() and not first_finished.is_set() and len(started) == 1
                        )
                    finally:
                        released.set()

                release_thread = threading.Thread(target=release_after_close_waits, daemon=True)
                release_thread.start()
        return future

    monkeypatch.setattr(executor, "submit", delayed_submit)

    try:
        screens.app.backups.tick()
        assert first_worker_queued.wait(timeout=5)
        assert not entered.is_set()
        if wait_for_entry:
            assert not entered.wait(timeout=PUMP)
            allow_first_worker.set()
            assert entered.wait(timeout=5)
        sell(screens.app.till, 1)
        screens.clock += 60
        screens.app.close()
    finally:
        allow_first_worker.set()
        released.set()
        if release_thread is not None:
            release_thread.join(timeout=5)

    assert close_submitted.is_set()
    if not wait_for_entry:
        assert len(started) == 1
        assert started == [second_at_name]
        assert not first_finished.is_set()
        assert second_started_after_first_finished == [False]
    else:
        assert close_waited_before_release == [True]
        assert first_finished.is_set()
        assert second_started_after_first_finished == [True]
        assert started == [first_at_name, second_at_name]
        assert len(copies(folder)) == 3
        assert sales_in(folder / second_at_name, screens.app.till) == 1


def test_a_stuck_drive_does_not_keep_the_till_from_closing(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screens.choose(tmp_path)
    released, _, started = held_back(monkeypatch)
    monkeypatch.setattr(backing_up, "CLOSE_WAIT", PUMP)
    screens.clock += 60
    try:
        screens.app.close()
        assert len(started) <= 1 and not released.is_set()
        assert screens.app.till.store.setting("backup.last_good") == str(START)
    finally:
        released.set()


# ----- what the screens are told -----


@pytest.mark.parametrize("problem", ["", "That drive cannot be written."])
def test_a_folder_choice_is_given_up_on_leaving_the_screen(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    real, released = backups.prepare, threading.Event()

    def slow(*arguments: Any) -> Path:
        released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        if problem:
            raise OSError(problem)
        return real(*arguments)

    monkeypatch.setattr(backups, "prepare", slow)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(tmp_path))
    try:
        screens.app.backups.useHere()
        screens.app.go("admin")
        screens.app._emit("Something else.")
    finally:
        released.set()
    pump(screens, 0)
    assert screens.view["screen"] == "admin" and screens.view["message"] == "Something else."
    assert screens.app.till.backups is not None and screens.app.till.backups.folder is None
    screens.app.go("backups")
    shown = screens.view["backups"]
    assert not shown["error"] and not shown["choosing"] and not shown["busy"]


def test_retries_redraw_nothing_until_the_warning_changes(screens: Screens, tmp_path: Path) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)
    screens.app.go("admin")
    usb.rename(tmp_path / "pulled-out")
    assert screens.view["backupWarning"] == ""
    redraws: list[str] = []
    screens.app.changed.connect(lambda: redraws.append(screens.view["backupWarning"]))
    screens.tick(after=backups.SNAPSHOT_EVERY)
    screens.tick(after=backups.RETRY_EVERY)
    assert redraws == []
    screens.tick(after=backups.OVERDUE_AFTER)
    screens.tick(after=backups.RETRY_EVERY)
    screens.tick(after=backups.RETRY_EVERY)
    assert redraws == ["BACKUP OVERDUE"]


def test_a_redraw_for_something_else_does_not_swallow_the_overdue_warning(screens: Screens, tmp_path: Path) -> None:
    """Any binding may read the view again by itself, which tells the header nothing."""
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)
    screens.app.go("admin")
    screens.clock += backups.OVERDUE_AFTER
    assert screens.view["backupWarning"] == "BACKUP OVERDUE"
    redraws: list[str] = []
    screens.app.changed.connect(lambda: redraws.append(screens.view["backupWarning"]))
    usb.rename(tmp_path / "pulled-out")
    screens.tick()
    assert redraws == ["BACKUP OVERDUE"]


def test_a_running_till_is_copied_without_its_log_being_checked(till: Till, tmp_path: Path) -> None:
    sell(till, 1)
    assert (tmp_path / "till" / "till.db-wal").stat().st_size
    usb = tmp_path / "usb"
    usb.mkdir()
    take(till, usb)
    (copy,) = copies(usb)
    assert sales_in(copy, till) == 1
    assert not [path for path in (tmp_path / "till").iterdir() if ".check-" in path.name]


# ----- a drive that hangs -----


def workers(app: Controller) -> int:
    return len(app._bg_callbacks)


def pump(screens: Screens, hung: int) -> None:
    """Deliver results until nothing is running but the `hung` workers that the test holds back."""
    while True:
        # rule20-signal: ends when the other workers have delivered their results; they do not wait on anything
        while workers(screens.app) > hung:
            QCoreApplication.processEvents()
            time.sleep(PUMP)
        jobs = screens.app._bg_seq
        QCoreApplication.processEvents()
        if screens.app._bg_seq == jobs and workers(screens.app) <= hung:
            return


def choose_past_a_hung_one(screens: Screens, folder: Path) -> None:
    admin(screens.app, "admin")
    screens.app.go("backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(folder))
    screens.app.backups.useHere()
    pump(screens, 1)


def test_a_copy_that_hangs_does_not_stop_copies_to_another_folder(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    screens.choose(first)
    released, entered, _ = held_back(monkeypatch)
    screens.clock += backups.SNAPSHOT_EVERY
    try:
        screens.app.backups.tick()
        assert entered.wait(timeout=5)
        screens.clock += 60
        choose_past_a_hung_one(screens, second)
        assert screens.app.till.backups is not None and screens.app.till.backups.folder is not None
        folder = screens.app.till.backups.folder
        assert folder.parent == second and len(copies(folder)) == 1
        assert not screens.view["backups"]["busy"]
        screens.clock += backups.SNAPSHOT_EVERY
        screens.app.backups.tick()
        pump(screens, 1)
        assert len(copies(folder)) == 2
    finally:
        released.set()
    pump(screens, 0)


def test_a_folder_that_never_answers_can_be_replaced_by_another(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    real, released = backups.prepare, threading.Event()

    def slow(chosen: Path, till_folder: Path, till_id: str) -> Path:
        if chosen == first:
            released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        return real(chosen, till_folder, till_id)

    monkeypatch.setattr(backups, "prepare", slow)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(first))
    try:
        screens.app.backups.useHere()
        screens.app.go("admin")
        choose_past_a_hung_one(screens, second)
        kept = screens.app.till.backups
        assert kept is not None and kept.folder is not None and kept.folder.parent == second
        assert len(copies(kept.folder)) == 1
    finally:
        released.set()
    pump(screens, 0)
    assert kept.folder.parent == second  # the old answer came too late to count


def test_a_folder_choice_is_given_up_when_the_screen_locks(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, released = backups.prepare, threading.Event()

    def slow(*arguments: Any) -> Path:
        released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        return real(*arguments)

    monkeypatch.setattr(backups, "prepare", slow)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(tmp_path))
    try:
        screens.app.backups.useHere()
        screens.app.idle()
    finally:
        released.set()
    pump(screens, 0)
    assert screens.view["lock"] and screens.view["message"] != "Backup folder chosen."
    assert screens.app.till.backups is not None and screens.app.till.backups.folder is None


def test_a_folder_that_does_not_answer_leaves_the_copies_to_the_old_one(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    screens.choose(first)
    assert screens.app.till.backups is not None and screens.app.till.backups.folder is not None
    folder = screens.app.till.backups.folder
    real, released = backups.prepare, threading.Event()

    def slow(*arguments: Any) -> Path:
        released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        return real(*arguments)

    monkeypatch.setattr(backups, "prepare", slow)
    screens.app.backups.choose()
    screens.app.backups.browse(str(second))
    try:
        screens.app.backups.useHere()
        screens.clock += backups.SNAPSHOT_EVERY
        screens.app.backups.tick()
        pump(screens, 1)
        assert len(copies(folder)) == 2
    finally:
        released.set()
    pump(screens, 0)


def test_a_slow_failure_is_not_retried_at_once(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screens.choose(tmp_path)
    tries: list[float] = []

    def slow_to_fail(*arguments: Any, **options: Any) -> None:
        tries.append(screens.clock)
        screens.clock += 5 * backups.RETRY_EVERY
        raise OSError("the drive stopped answering")

    monkeypatch.setattr(backups, "backup", slow_to_fail)
    screens.tick(after=backups.SNAPSHOT_EVERY)
    screens.tick(after=backups.RETRY_EVERY - 1)
    assert len(tries) == 1
    screens.tick(after=1)
    assert len(tries) == 2


# ----- what is saved -----


def test_a_new_folder_and_its_empty_record_are_saved_together(till: Till, tmp_path: Path) -> None:
    kept = till.backups
    assert kept is not None
    first, second = tmp_path / "first", tmp_path / "second"
    kept.chosen(first, START)
    till.store.put_setting("backup.last_good", repr(START))
    kept.last_good = START
    till.store.db.execute(
        "CREATE TEMP TRIGGER stopped BEFORE INSERT ON setting WHEN NEW.name = 'backup.last_good'"
        " BEGIN SELECT RAISE(ABORT, 'stopped here'); END"
    )
    with pytest.raises(sqlcipher.Error, match="stopped here"):
        kept.chosen(second, START)
    assert till.store.setting("backup.folder") == str(first)
    assert kept.folder == first and kept.last_good == START


@pytest.mark.parametrize("short", [1, 0])
def test_the_room_a_copy_needs_is_the_size_of_the_copy(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short: int
) -> None:
    for number in range(100):  # one row written over and over: a long log, and a database no bigger
        till.store.put_setting("backup.test", str(number))
    sell(till, 1)
    trial, usb = tmp_path / "trial", tmp_path / "usb"
    trial.mkdir()
    usb.mkdir()
    take(till, trial)
    size = copies(trial)[0].stat().st_size
    names = older(usb, 3000, 2000, 1000)
    freed = sum((usb / name).stat().st_size for name in names[:2])
    free = size - freed - short
    monkeypatch.setattr(shutil, "disk_usage", lambda path: _DiskUsage(free, 0, free))
    room_for(monkeypatch, 3, "system")
    if short:
        with pytest.raises(OSError, match="No space"):
            take(till, usb)
        assert [path.name for path in copies(usb)] == names
    else:
        take(till, usb)
        # Both go: the copy needs the room of both, and the first one's counts although the drive has not said so.
        assert [path.name for path in copies(usb)] == [*names[2:], backups.name_for(START)]


# ----- the export is made beside the database, and then copied -----


def test_the_database_is_not_being_read_while_the_drive_is_written(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sell(till, 1)
    real, blocked = shutil.copyfileobj, []

    def copying(incoming: Any, outgoing: Any, *arguments: Any) -> None:
        blocked.append(till.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
        real(incoming, outgoing, *arguments)

    monkeypatch.setattr(shutil, "copyfileobj", copying)
    take(till, tmp_path)
    assert blocked == [0]  # the log could be emptied, so a drive that hangs here holds nothing up
    assert not list((tmp_path / "till").glob("*.partial-*"))


def test_no_room_beside_the_database_costs_the_drive_nothing(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 3000, 2000, 1000)

    def no_room(*arguments: Any) -> None:
        raise full("database")

    monkeypatch.setattr(database, "_export", no_room)
    with pytest.raises(RuntimeError, match="no room") as failed:
        take(till, usb)
    assert backups.problem(failed.value) != "The backup drive is full."
    assert [path.name for path in copies(usb)] == names


def test_an_export_left_by_a_power_cut_is_removed_when_the_till_starts(tmp_path: Path) -> None:
    folder = tmp_path / "till"
    open_past_setup(folder)[0].close()
    left = folder / "till.db.export.partial-0123abcd"
    left.write_bytes(b"half a copy")
    open_past_setup(folder)[0].close()
    assert not left.exists()


# ----- a copy that cannot be removed -----


def stuck(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    real_path_unlink = Path.unlink
    real_os_unlink = os.unlink

    def path_unlink(path: Path, missing_ok: bool = False) -> None:
        if path.name in names:
            raise OSError(errno.EPERM, "Operation not permitted")
        real_path_unlink(path, missing_ok)

    def os_unlink(path: Any, *, dir_fd: int | None = None) -> None:
        if Path(path).name in names:
            raise OSError(errno.EPERM, "Operation not permitted")
        if dir_fd is not None:
            real_os_unlink(path, dir_fd=dir_fd)
        else:
            real_os_unlink(path)

    monkeypatch.setattr(Path, "unlink", path_unlink)
    monkeypatch.setattr(os, "unlink", os_unlink)


def test_one_copy_that_cannot_be_removed_does_not_stop_the_rotation(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    monkeypatch.setattr(backups, "KEEP_SNAPSHOTS", 1)
    monkeypatch.setattr(backups, "KEEP_DAYS", 1)
    names = older(usb, 3000, 2000, 1000)
    stuck(monkeypatch, names[0])
    take(till, usb)
    assert [path.name for path in copies(usb)] == [names[0], backups.name_for(START)]


def test_a_full_drive_gives_up_the_next_copy_when_the_oldest_will_not_go(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 4000, 3000, 2000, 1000)
    stuck(monkeypatch, names[0])
    room_for(monkeypatch, 4, "system")
    take(till, usb)
    assert [path.name for path in copies(usb)] == [names[0], *names[2:], backups.name_for(START)]


def test_one_half_copy_that_cannot_be_removed_does_not_keep_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = [tmp_path / f"copy.db.partial-{n}" for n in ("aaaaaaaa", "bbbbbbbb", "cccccccc")]
    for path in left:
        path.write_bytes(b"x")
    first = next(path for path in tmp_path.iterdir())
    stuck(monkeypatch, first.name)
    database.clear_partials(tmp_path, r"copy\.db")
    assert list(tmp_path.iterdir()) == [first]


# ----- the chooser -----


def test_redraws_do_not_look_at_the_drives_again_while_choosing(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[int] = []
    real = importing._usb_roots

    def look() -> Any:
        looked.append(1)
        return real()

    monkeypatch.setattr(importing, "_usb_roots", look)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    assert screens.view["backups"]["files"]["roots"]
    before = len(looked)
    for _ in range(3):
        screens.tick(after=backups.RETRY_EVERY)
        screens.app._emit()
        assert screens.view["backups"]["files"]["roots"]
    assert len(looked) == before
    screens.app.backups.browse(str(tmp_path))
    assert screens.view["backups"]["files"]["folder"] == str(tmp_path)
    assert len(looked) > before


def test_a_till_id_that_cannot_be_saved_is_said_on_the_chooser(screens: Screens, tmp_path: Path) -> None:
    screens.app.till.store.db.execute(
        "CREATE TEMP TRIGGER stopped BEFORE INSERT ON setting WHEN NEW.name = 'backup.till'"
        " BEGIN SELECT RAISE(ABORT, 'stopped here'); END"
    )
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(tmp_path))
    screens.app.backups.useHere()
    screens.settle()
    assert screens.view["backups"]["files"]["error"].startswith("Not saved")


# ----- the first copy to a folder -----


def test_the_first_copy_is_not_called_overdue_while_it_is_being_made(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    released, entered, _ = held_back(monkeypatch)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(tmp_path))
    try:
        screens.app.backups.useHere()
        # rule20-signal: ends when the first copy starts; fails if nothing is left running to start it
        while not entered.is_set():
            assert screens.app.backups.running, "the folder was never chosen"
            QCoreApplication.processEvents()
            time.sleep(PUMP)
        assert screens.view["backups"]["lastGood"] == "Never"
        assert screens.view["backupWarning"] == ""
        screens.clock += backups.OVERDUE_AFTER - 1
        screens.app.backups.tick()
        assert screens.view["backupWarning"] == ""
        screens.clock += 1
        screens.app.backups.tick()
        assert screens.view["backupWarning"] == "BACKUP OVERDUE"
    finally:
        released.set()
    pump(screens, 0)
    screens.tick()  # the first copy holds what there was two hours ago; the next one is taken at once
    assert screens.view["backupWarning"] == ""


def test_stopping_the_timers_stops_the_backup_timer(screens: Screens) -> None:
    assert screens.app.backups._backup_timer.isActive()
    screens.app.stop_timers()
    assert not screens.app.backups._backup_timer.isActive()


def test_a_copy_beside_the_database_takes_room_for_only_one(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As before an upgrade: the export itself takes the name."""
    sell(till, 1)
    assert till.backups is not None
    folder = till.backups.till_folder

    def second(*arguments: Any) -> None:
        raise AssertionError("a second copy was made")

    monkeypatch.setattr(shutil, "copyfileobj", second)
    database.backup(till.store.db, folder / "till.db.before-99-from-1", read_key(folder / "till.key"))
    assert sales_in(folder / "till.db.before-99-from-1", till) == 1
    assert not list(folder.glob("*.partial-*"))


def test_a_folder_with_no_copy_yet_is_overdue_two_hours_after_it_was_chosen(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    till.backups.chosen(tmp_path / "gone", START)
    for kept in (till.backups, backups.Backups(till.store, till.backups.database, b"")):  # and after a restart
        assert not kept.overdue(START + backups.OVERDUE_AFTER - 1)
        assert kept.overdue(START + backups.OVERDUE_AFTER)


def test_a_copy_that_will_not_go_is_not_counted_as_room(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 3000, 2000, 1000)
    (usb / names[0]).write_bytes(bytes(20_000_000))  # far more than a copy needs, and it will not go
    stuck(monkeypatch, names[0])
    room_for(monkeypatch, 0, "system")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: _DiskUsage(0, 0, 0))
    with pytest.raises(OSError, match="No space"):
        take(till, usb)
    assert [path.name for path in copies(usb)] == names


def test_the_newest_good_copy_is_not_given_up_even_where_that_would_make_room(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 2000, 1000)
    (usb / names[-1]).write_bytes(bytes(20_000_000))  # removing it, and only it, would be enough
    room_for(monkeypatch, 0, "system")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: _DiskUsage(0, 0, 0))
    with pytest.raises(OSError, match="No space"):
        take(till, usb)
    assert [path.name for path in copies(usb)] == names


def _capacity_limited(monkeypatch: pytest.MonkeyPatch, usb: Path, capacity: int) -> dict[str, int]:
    """Simulate a drive with `capacity` total bytes, tracking `_deliver` and `_make_room` `iterdir` calls."""
    counts = {"deliver": 0, "iterdir": 0}
    in_make_room = False

    def used_bytes() -> int:
        with os.scandir(usb) as entries:
            return sum(entry.stat().st_size for entry in entries if entry.is_file())

    real_disk_usage = shutil.disk_usage
    real_deliver = database._deliver
    real_iterdir = Path.iterdir
    real_listdir = os.listdir
    real_make_room = backups._make_room

    def limited_disk_usage(path: Any) -> Any:
        if Path(path) == usb:
            used = used_bytes()
            return _DiskUsage(capacity, used, max(0, capacity - used))
        return real_disk_usage(path)

    def limited_deliver(local: Path, destination: Path, key: bytes, expected: tuple[int, int]) -> None:
        counts["deliver"] += 1
        if max(0, capacity - used_bytes()) < local.stat().st_size:
            raise full("system")
        real_deliver(local, destination, key, expected)

    in_iterdir = False

    def tracked_iterdir(self: Path) -> Iterator[Path]:
        if in_make_room and self == usb:
            counts["iterdir"] += 1

            def _wrap() -> Iterator[Path]:
                nonlocal in_iterdir
                in_iterdir = True
                try:
                    yield from real_iterdir(self)
                finally:
                    in_iterdir = False

            return _wrap()
        return real_iterdir(self)

    def tracked_listdir(path: Any = ".") -> list[str]:
        if in_make_room and not in_iterdir:
            counts["iterdir"] += 1
        return real_listdir(path)

    def tracked_make_room(made: Path, size: int) -> bool:
        nonlocal in_make_room
        in_make_room = True
        try:
            return real_make_room(made, size)
        finally:
            in_make_room = False

    monkeypatch.setattr(shutil, "disk_usage", limited_disk_usage)
    monkeypatch.setattr(database, "_deliver", limited_deliver)
    monkeypatch.setattr(Path, "iterdir", tracked_iterdir)
    monkeypatch.setattr(os, "listdir", tracked_listdir)
    monkeypatch.setattr(backups, "_make_room", tracked_make_room)
    return counts


def test_a_full_drive_evicts_enough_copies_in_one_pass_before_retrying(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sell(till, 1)
    trial, usb = tmp_path / "trial", tmp_path / "usb"
    trial.mkdir()
    usb.mkdir()
    take(till, trial)
    size = copies(trial)[0].stat().st_size
    chunk = size // 3
    names = older(usb, 8000, 7000, 6000, 5000, 4000, 3000, 2000, 1000)
    for name in names:
        (usb / name).write_bytes(bytes(chunk))
    capacity = len(names) * chunk  # 0 free bytes initially; requires 4 evictions to fit `size`
    counts = _capacity_limited(monkeypatch, usb, capacity)

    take(till, usb)

    remaining = [path.name for path in copies(usb)]
    assert backups.name_for(START) in remaining
    assert sales_in(usb / backups.name_for(START), till) == 1
    evicted = [name for name in names if name not in remaining]
    assert len(evicted) >= 2
    assert counts["deliver"] <= 2
    assert counts["iterdir"] == 1


def test_mid_batch_unlink_failure_stops_early_without_deleting_extra_history(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    names = older(usb, 4000, 3000, 2000, 1000)
    (usb / names[0]).write_bytes(bytes(1_000))
    (usb / names[1]).write_bytes(bytes(20_000_000))  # large enough to fit, but cannot be removed
    (usb / names[2]).write_bytes(bytes(1_000))  # too small once names[1] fails
    (usb / names[3]).write_bytes(bytes(1_000))  # newest good copy, protected
    capacity = 20_003_000  # 0 free bytes initially
    stuck(monkeypatch, names[1])
    _capacity_limited(monkeypatch, usb, capacity)

    with pytest.raises(OSError, match="No space"):
        take(till, usb)

    # names[0] was removed before hitting the stuck file; names[2] and names[3] must be preserved.
    assert [path.name for path in copies(usb)] == names[1:]


def test_a_drive_slow_to_report_freed_room_does_not_lose_more_copies_than_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = older(tmp_path, 5000, 4000, 3000, 2000, 1000)
    for name in names:
        (tmp_path / name).write_bytes(bytes(1_000))
    full_drive = _DiskUsage(5_000, 5_000, 0)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: full_drive)  # says full whatever is removed

    assert backups._make_room(tmp_path / backups.name_for(START), 2_000)

    assert [path.name for path in copies(tmp_path)] == names[2:]


def test_a_drive_slow_to_report_freed_room_is_still_given_everything_a_large_copy_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = older(tmp_path, 5000, 4000, 3000, 2000, 1000)
    for name in names:
        (tmp_path / name).write_bytes(bytes(1_000))
    full_drive = _DiskUsage(5_000, 5_000, 0)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: full_drive)  # says full whatever is removed

    assert backups._make_room(tmp_path / backups.name_for(START), 4_000)

    assert [path.name for path in copies(tmp_path)] == names[4:]


def test_backup_choose_opens_at_existing_backup_folder_parent(screens: Screens, tmp_path: Path) -> None:
    other = tmp_path / "csv-imports"
    usb = tmp_path / "usb"
    other.mkdir()
    usb.mkdir()
    screens.app._importer.browse(other)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    assert Path(screens.view["backups"]["files"]["folder"]) == screens.app._importer.default_folder
    screens.app.backups.cancelChoose()

    screens.choose(usb)
    screens.app.backups.choose()
    assert Path(screens.view["backups"]["files"]["folder"]) == usb.resolve()
    screens.app.backups.cancelChoose()

    usb.rename(tmp_path / "usb-removed")
    screens.app.backups.choose()
    assert Path(screens.view["backups"]["files"]["folder"]) == screens.app._importer.default_folder


def test_backup_refresh_chooser_rescans_usb_roots_and_entries(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    roots: list[tuple[str, Path]] = []
    monkeypatch.setattr(importing, "_usb_roots", lambda: list(roots))
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(tmp_path))
    assert all(r["label"] != "USB: BACKUPS" for r in screens.view["backups"]["files"]["roots"])

    roots.append(("USB: BACKUPS", usb))
    new_dir = tmp_path / "newly-created"
    new_dir.mkdir()
    screens.app.backups.refreshChooser()
    files = screens.view["backups"]["files"]
    assert screens.view["backups"]["choosing"]
    assert any(r["label"] == "USB: BACKUPS" and r["path"] == str(usb) for r in files["roots"])
    assert any(e["name"] == "newly-created/" for e in files["entries"])


def test_backup_cancel_choose_while_busy_ignores_stale_callback(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, released = backups.prepare, threading.Event()

    def slow(*arguments: Any) -> Path:
        released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        return real(*arguments)

    monkeypatch.setattr(backups, "prepare", slow)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(tmp_path))
    try:
        screens.app.backups.useHere()
        assert screens.view["backups"]["files"]["busy"]
        screens.app.backups.cancelChoose()
        assert screens.view["screen"] == "backups"
        assert not screens.view["backups"]["choosing"]
        assert not screens.view["backups"]["busy"]
    finally:
        released.set()
    pump(screens, 0)
    assert screens.view["screen"] == "backups"
    assert screens.view["message"] != "Backup folder chosen."
    assert screens.app.till.backups is not None and screens.app.till.backups.folder is None


def test_manual_backup_now_emits_green_confirmation_and_ticks_stay_quiet(screens: Screens, tmp_path: Path) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)

    screens.app.backups.backupNow()
    screens.settle()
    assert screens.view["message"] == "Backup saved."
    assert screens.view["messageGood"] is True

    # Running a second manual backup in the same minute still emits confirmation.
    screens.app.backups.backupNow()
    screens.settle()
    assert screens.view["message"] == "Backup saved."
    assert screens.view["messageGood"] is True

    # Scheduled background tick on another screen must not call _emit or overwrite its message.
    screens.app.go("admin")
    screens.app._emit("Keep this message.")
    screens.tick(after=backups.SNAPSHOT_EVERY)
    assert screens.view["message"] == "Keep this message."


def test_failed_initial_backup_clears_stale_folder_chosen_message(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()

    def fail(*arguments: Any, **options: Any) -> None:
        raise OSError("drive disconnected")

    monkeypatch.setattr(backups, "backup", fail)
    admin(screens.app, "backups")
    screens.app.backups.choose()
    screens.app.backups.browse(str(usb))
    screens.app.backups.useHere()
    screens.settle()
    assert screens.view["backups"]["error"]
    assert screens.view["message"] == ""


def test_post_sync_confirmed_mismatch_does_not_let_full_drive_retry_evict_last_good_snapshot(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A confirmed post-sync mismatch on a new snapshot removes the damaged final-named file
    so a subsequent full-drive retry cannot treat it as newest and evict the actual last good snapshot."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    oldest = folder / backups.name_for(START)
    assert check_copy(oldest, key)[1] == 1

    sell(till, 2)
    last_good_at = START + 300
    backups.snapshot(till.backups.database, key, folder, last_good_at)
    last_good = folder / backups.name_for(last_good_at)
    last_good_bytes = last_good.read_bytes()
    assert check_copy(last_good, key)[1] == 2

    sell(till, 3)
    damaged_at = START + 600
    damaged_dest = folder / backups.name_for(damaged_at)
    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_sync = permissions.PinnedDirectory.sync
    replaced_damaged = False
    corrupted_in_sync = False

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_damaged
        real_promote(self, src_name, dst_name)
        if dst_name == damaged_dest.name:
            replaced_damaged = True

    def corrupt_during_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal corrupted_in_sync
        real_sync(self)
        if replaced_damaged and not corrupted_in_sync:
            corrupted_in_sync = True
            with damaged_dest.open("r+b") as handle:
                handle.seek(0)
                handle.truncate(16)
                handle.write(b"damaged-in-sync!")
                handle.flush()

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", corrupt_during_sync)

    with pytest.raises(permissions.FileIdentityMismatchError):
        backups.snapshot(till.backups.database, key, folder, damaged_at)

    assert corrupted_in_sync
    assert not damaged_dest.exists()
    assert last_good.exists()
    assert last_good.read_bytes() == last_good_bytes

    # A later full-drive retry must only see `oldest` as removable and keep `last_good` intact.
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", real_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", real_sync)
    retry_at = START + 900
    removable = backups._removable(folder, backups.name_for(retry_at))
    assert removable == [oldest]
    assert last_good not in removable


@pytest.mark.parametrize("mode", ["confirmed_mismatch", "inconclusive_io"])
def test_recover_rollbacks_post_sync_separates_confirmed_mismatch_from_inconclusive_io(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()

    destination.unlink()
    rb_older = folder / f"{destination.name}.rollback-00000001"
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(newer_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_sync = permissions.PinnedDirectory.sync
    real_verify_file = permissions.PinnedDirectory.verify_file
    promoted = False
    synced_after_promote = False

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal promoted
        real_promote(self, src_name, dst_name)
        if dst_name == destination.name:
            promoted = True

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal synced_after_promote
        real_sync(self)
        if promoted and not synced_after_promote:
            synced_after_promote = True
            if mode == "confirmed_mismatch":
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.truncate(16)
                    handle.write(b"corrupt-on-sync!")
                    handle.flush()

    def spy_verify_file(self: permissions.PinnedDirectory, name: str, expected: permissions.FileIdentity) -> None:
        if mode == "inconclusive_io" and synced_after_promote and name == destination.name:
            raise OSError(errno.EIO, "transient post-sync error")
        real_verify_file(self, name, expected)

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)
    monkeypatch.setattr(permissions.PinnedDirectory, "verify_file", spy_verify_file)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert promoted and synced_after_promote
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes
    if mode == "confirmed_mismatch":
        assert not destination.exists()
    else:
        assert destination.exists()
        assert destination.read_bytes() == newer_bytes
        assert check_copy(destination, key)[1] == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX renameat2 fallback behavior")
@pytest.mark.parametrize("mode", ["linkat_success", "linkat_collision", "no_renameat2_no_hardlinks_fails_closed"])
def test_promote_exclusive_without_renameat2_uses_atomic_link_or_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    folder = tmp_path / "backups"
    folder.mkdir()
    src = folder / "napos-20260101-000000Z.db.partial-11111111"
    dst = folder / "napos-20260101-000000Z.db.rollback-22222222"
    src.write_bytes(b"new-staged-rollback")
    if mode != "linkat_success":
        dst.write_bytes(b"existing-concurrent-entry")

    monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)

    def forbid_replace(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("os.replace must never be called as a fallback in _promote_exclusive")

    monkeypatch.setattr(os, "replace", forbid_replace)

    with permissions.pin_directory(folder) as pinned:
        if mode == "no_renameat2_no_hardlinks_fails_closed":
            pinned._hardlinks_unsupported = True
            with pytest.raises(OSError) as exc_info:
                pinned._promote_exclusive(src.name, dst.name)
            assert exc_info.value.errno == errno.ENOTSUP
            assert src.read_bytes() == b"new-staged-rollback"
            assert dst.read_bytes() == b"existing-concurrent-entry"
        elif mode == "linkat_collision":
            with pytest.raises(FileExistsError):
                pinned._promote_exclusive(src.name, dst.name)
            assert src.read_bytes() == b"new-staged-rollback"
            assert dst.read_bytes() == b"existing-concurrent-entry"
        else:
            pinned._promote_exclusive(src.name, dst.name)
            assert not src.exists()
            assert dst.read_bytes() == b"new-staged-rollback"


def test_recover_rollbacks_missing_destination_preserves_concurrent_destination_on_collision(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When recovering a missing destination, a concurrent creator racing before promotion
    must not be overwritten; both the concurrent destination and the rollback copy stay intact."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    concurrent_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    # Leave destination missing and stage the older backup as a rollback candidate.
    destination.unlink()
    rb = folder / f"{destination.name}.rollback-12345678"
    rb.write_bytes(older_bytes)

    real_promote = permissions.PinnedDirectory._promote_exclusive
    raced = False

    def create_concurrent_destination_before_promote(
        self: permissions.PinnedDirectory, src_name: str, dst_name: str
    ) -> None:
        nonlocal raced
        if dst_name == destination.name and not raced:
            raced = True
            # Concurrent process creates a brand-new verified destination after absence check.
            destination.write_bytes(concurrent_bytes)
        real_promote(self, src_name, dst_name)

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", create_concurrent_destination_before_promote)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert raced
    # Both the concurrent new destination and the older rollback must be preserved untouched.
    assert destination.exists()
    assert destination.read_bytes() == concurrent_bytes
    assert check_copy(destination, key)[1] == 2
    assert rb.exists()
    assert rb.read_bytes() == older_bytes
    assert check_copy(rb, key)[1] == 1


@pytest.mark.parametrize(
    "mode",
    [
        "post_replace_independent_valid_backup",
        "post_sync_independent_valid_backup",
        "post_replace_corrupt_dest_independent_valid_backup",
        "post_replace_in_place_corruption",
    ],
)
def test_recover_rollbacks_preserves_independently_replaced_destination_on_mismatch(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """After a post-replace or post-sync FileIdentityMismatchError, rollback recovery must
    preserve destination if its identity no longer belongs to recovery (e.g. another operation
    published a valid backup), while still removing a damaged file that retains recovery's identity."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    rollback_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    sell(till, 3)
    database.backup(till.backups.database, destination, key, replace=True)
    independent_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 3

    if mode == "post_replace_corrupt_dest_independent_valid_backup":
        # Corrupt the destination (passing decryption as CORRUPT rather than WrongKey by corrupting after header
        # or using a truncated valid-header copy) — simpler: keep valid SQLCipher page 1 and corrupt a later page.
        corrupt = bytearray(older_bytes)
        corrupt[-16:] = bytes(b ^ 0xFF for b in corrupt[-16:])
        destination.write_bytes(bytes(corrupt))
    else:
        destination.unlink()

    rb_older = folder / f"{destination.name}.rollback-00000001"
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_older.write_bytes(older_bytes)
    rb_newer.write_bytes(rollback_bytes)
    os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target
    real_sync = permissions.PinnedDirectory.sync
    injected = False
    promoted = False

    def publish_independent_backup() -> None:
        independent = folder / f"{destination.name}.independent"
        independent.write_bytes(independent_bytes)
        independent.replace(destination)

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal injected, promoted
        real_promote(self, src_name, dst_name)
        if dst_name == destination.name:
            promoted = True
            if mode == "post_replace_independent_valid_backup" and not injected:
                injected = True
                publish_independent_backup()
            elif mode == "post_replace_in_place_corruption" and not injected:
                injected = True
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.truncate(16)
                    handle.write(b"corrupt-in-place")
                    handle.flush()

    def spy_replace_corrupt(
        self: permissions.PinnedDirectory,
        src_name: str,
        dst_name: str,
        expected_dst_id: permissions.FileIdentity,
        expected_dst_metadata: permissions.FileMetadata,
        expected_src_id: permissions.FileIdentity,
    ) -> None:
        nonlocal injected, promoted
        real_replace_corrupt(self, src_name, dst_name, expected_dst_id, expected_dst_metadata, expected_src_id)
        if dst_name == destination.name:
            promoted = True
            if mode == "post_replace_corrupt_dest_independent_valid_backup" and not injected:
                injected = True
                publish_independent_backup()

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal injected
        real_sync(self)
        if mode == "post_sync_independent_valid_backup" and promoted and not injected:
            injected = True
            publish_independent_backup()

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", spy_replace_corrupt)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert promoted and injected
    assert rb_older.exists()
    assert rb_older.read_bytes() == older_bytes
    assert check_copy(rb_older, key)[1] == 1

    if mode == "post_replace_in_place_corruption":
        # The damaged file still belonged to the recovery operation (same FileIdentity), so it is removed.
        assert not destination.exists()
    else:
        # The independently published valid backup has a different FileIdentity and must be preserved intact.
        assert destination.exists()
        assert destination.read_bytes() == independent_bytes
        assert check_copy(destination, key)[1] == 3


@pytest.mark.parametrize(
    "mode",
    [
        "post_replace_with_rollback",
        "post_sync_with_rollback",
        "post_replace_new_dest",
        "post_sync_new_dest",
    ],
)
def test_publish_verified_preserves_foreign_destination_on_post_replace_and_post_sync_mismatch(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """If another operation independently publishes a newer backup at destination before post-replace
    or post-sync verification, _rollback_failed_publish must preserve that newer destination untouched
    rather than overwriting it with the old rollback or unlinking it."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    # Build a synthetic independent valid backup (3 sales) to simulate another writer winning the race.
    sell(till, 1)
    earlier_bytes_path = tmp_path / "v1.db"
    database.backup(till.backups.database, earlier_bytes_path, key)
    v1_bytes = earlier_bytes_path.read_bytes()

    sell(till, 2)
    sell(till, 3)
    independent_path = tmp_path / "independent_v3.db"
    database.backup(till.backups.database, independent_path, key)
    independent_bytes = independent_path.read_bytes()
    assert check_copy(independent_path, key)[1] == 3

    destination = folder / backups.name_for(START)
    with_rollback = mode.endswith("_with_rollback")
    if with_rollback:
        destination.write_bytes(v1_bytes)
        assert check_copy(destination, key)[1] == 1

    real_replace = permissions.PinnedDirectory.replace
    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_sync = permissions.PinnedDirectory.sync
    replaced_dest = False
    injected = False

    def publish_foreign_backup() -> None:
        foreign = folder / "foreign-writer.tmp"
        foreign.write_bytes(independent_bytes)
        foreign.replace(destination)

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dest, injected
        real_replace(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_dest = True
            if mode.startswith("post_replace_") and not injected:
                injected = True
                publish_foreign_backup()

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_dest, injected
        real_promote(self, src_name, dst_name)
        if dst_name == destination.name:
            replaced_dest = True
            if mode.startswith("post_replace_") and not injected:
                injected = True
                publish_foreign_backup()

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal injected
        real_sync(self)
        if mode.startswith("post_sync_") and replaced_dest and not injected:
            injected = True
            publish_foreign_backup()

    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)

    with pytest.raises(permissions.FileIdentityMismatchError):
        backups.snapshot(till.backups.database, key, folder, START)

    assert replaced_dest and injected
    # The independently published valid backup must be preserved intact (never overwritten or unlinked).
    assert destination.exists()
    assert destination.read_bytes() == independent_bytes
    assert check_copy(destination, key)[1] == 3
    if with_rollback:
        rollbacks = list(folder.glob(f"{destination.name}.rollback-*"))
        assert len(rollbacks) == 1
        assert rollbacks[0].read_bytes() == v1_bytes


@pytest.mark.skipif(os.name == "nt", reason="POSIX fd-bound readback against pathname substitution")
def test_bound_readback_reads_pinned_fd_despite_pathname_substitution(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLCipher resolves `/proc/self/fd/<fd>` back to the ordinary pathname; `bound_readback` must
    read directly from the opened file descriptor so pathname substitution before `check_copy` cannot
    feed a substituted database into verification."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    good_v1 = tmp_path / "good_v1.db"
    database.backup(till.backups.database, good_v1, key)
    v1_bytes = good_v1.read_bytes()
    assert check_copy(good_v1, key)[1] == 1

    sell(till, 2)
    good_v2 = tmp_path / "good_v2.db"
    database.backup(till.backups.database, good_v2, key)
    v2_bytes = good_v2.read_bytes()
    assert check_copy(good_v2, key)[1] == 2

    # Plant a corrupt file at `target` and open its fd; immediately replace `target` at its pathname
    # with a valid database (`v2_bytes`). Reading through `bound_readback` must read the pinned fd's
    # bytes (corrupt) and NOT the substituted pathname (`v2_bytes`).
    target = folder / backups.name_for(START)
    corrupt_v1 = bytearray(v1_bytes)
    corrupt_v1[-1] ^= 0xFF
    target.write_bytes(bytes(corrupt_v1))

    with permissions.pin_directory(folder) as pinned:
        fd = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=pinned._fd)
        try:
            info = os.fstat(fd)
            file_id = permissions.FileIdentity(posix=(info.st_dev, info.st_ino))
            with pinned.bound_readback(fd, target.name, file_id) as snapshot:
                # Substitute the pathname AFTER bound_readback captured the pinned fd and BEFORE check_copy.
                substituted = folder / "substituted.tmp"
                substituted.write_bytes(v2_bytes)
                substituted.replace(target)
                # SQLCipher check_copy on `snapshot` must read the pinned fd's corrupt bytes, not `v2_bytes`.
                assert snapshot.parent != folder
                assert snapshot.parent != Path("/proc/self/fd")
                with pytest.raises(RuntimeError, match="does not read back"):
                    database.check_copy(snapshot, key)
        finally:
            os.close(fd)

    # End-to-end negative control: substituting a rollback candidate's pathname during readback in
    # `recover_rollbacks` must fail closed instead of restoring the substituted file.
    target.unlink()
    rb = folder / f"{target.name}.rollback-11111111"
    rb.write_bytes(bytes(corrupt_v1))
    real_check_copy = database.check_copy
    substituted_during_check = False

    def swap_before_check(path: Path, check_key: bytes) -> tuple[int, int]:
        nonlocal substituted_during_check
        if path.name == rb.name and not substituted_during_check:
            substituted_during_check = True
            swap = folder / "swap.tmp"
            swap.write_bytes(v2_bytes)
            swap.replace(rb)
        return real_check_copy(path, check_key)

    monkeypatch.setattr(database, "check_copy", swap_before_check)
    database.recover_rollbacks(folder, re.escape(target.name), key)

    assert substituted_during_check
    assert not target.exists()
    # The substituted file at `rb` has a different FileIdentity and is preserved untouched.
    assert rb.exists()
    assert rb.read_bytes() == v2_bytes


@pytest.mark.skipif(os.name == "nt", reason="POSIX no-RENAME_NOREPLACE / no-hardlinks fail-closed path")
def test_no_renameat2_no_hardlinks_backup_replacement_fails_closed_preserving_existing_files(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On POSIX filesystems supporting neither RENAME_NOREPLACE nor hard links, replacing an
    existing backup must fail closed with ENOTSUP instead of falling back to lstat+os.replace,
    preserving the existing backup and any pre-existing rollback entry untouched."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    assert check_copy(destination, key)[1] == 1

    existing_rollback = folder / f"{destination.name}.rollback-deadbeef"
    existing_sentinel = b"preexisting-fat-rollback-must-not-be-overwritten"
    existing_rollback.write_bytes(existing_sentinel)

    # Simulate a POSIX mount with neither renameat2(RENAME_NOREPLACE) nor hard links.
    monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)

    def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        self._hardlinks_unsupported = True
        return False

    def forbid_replace(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("os.replace must never be called when atomic no-replace promotion is unavailable")

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)
    monkeypatch.setattr(database, "recover_rollbacks", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(os, "replace", forbid_replace)

    sell(till, 2)
    with pytest.raises(OSError) as exc_info:
        backups.snapshot(till.backups.database, key, folder, START)
    assert exc_info.value.errno == errno.ENOTSUP

    assert check_copy(destination, key)[1] == 1
    assert existing_rollback.exists()
    assert existing_rollback.read_bytes() == existing_sentinel
    assert list(folder.glob("*.partial-*")) == []
    assert [p.name for p in folder.glob("*.rollback-*")] == [existing_rollback.name]


@pytest.mark.skipif(os.name == "nt", reason="POSIX local temporary readback snapshot ENOSPC handling")
@pytest.mark.parametrize("stage", ["tmpdir", "snapshot_write", "check_copy_disk_full"])
def test_bound_readback_local_enospc_does_not_evict_destination_backups(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """If local temporary storage runs out of space while creating or reading a POSIX bound
    readback snapshot, `backup()` must not invoke `make_room()` or evict historical backups on
    the destination drive, and `backups.problem()` must not report the backup drive as full."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    sell(till, 2)
    backups.snapshot(till.backups.database, key, folder, START + 60)
    sell(till, 3)
    backups.snapshot(till.backups.database, key, folder, START + 120)

    before_files = {p.name: p.read_bytes() for p in sorted(folder.glob("napos-*.db"))}
    assert len(before_files) == 3

    # Plant a valid rollback file so `verified_readback()` -> `bound_readback()` runs during recovery,
    # and also exercise `bound_readback()` directly.
    target = folder / backups.name_for(START)
    rb = folder / f"{target.name}.rollback-11111111"
    rb.write_bytes(target.read_bytes())

    make_room_calls: list[int] = []
    real_make_room = backups._make_room

    def spy_make_room(made: Path, size: int) -> bool:
        make_room_calls.append(size)
        return real_make_room(made, size)

    monkeypatch.setattr(backups, "_make_room", spy_make_room)

    if stage == "tmpdir":
        real_tempdir = permissions.tempfile.TemporaryDirectory

        def enospc_tempdir(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("prefix") == "napos-readback-":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_tempdir(*args, **kwargs)

        monkeypatch.setattr(permissions.tempfile, "TemporaryDirectory", enospc_tempdir)
    elif stage == "snapshot_write":
        real_os_open = permissions.os.open

        def enospc_snapshot_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            if isinstance(path, Path) and path.parent.name.startswith("napos-readback-"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_os_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(permissions.os, "open", enospc_snapshot_open)
    else:
        real_check_copy = database.check_copy

        def disk_full_readback_check(path: Path, check_key: bytes) -> tuple[int, int]:
            if path.parent.name.startswith("napos-readback-"):
                raise sqlcipher.OperationalError("database or disk is full")
            return real_check_copy(path, check_key)

        monkeypatch.setattr(database, "check_copy", disk_full_readback_check)

    # Direct bound_readback / _check_readback_copy must surface LocalReadbackSpaceError (not destination-full).
    with permissions.pin_directory(folder) as pinned:
        if stage in ("tmpdir", "snapshot_write"):
            with pytest.raises(permissions.LocalReadbackSpaceError) as exc_info, pinned.verified_readback(target.name):
                pass
        else:
            with (
                pytest.raises(permissions.LocalReadbackSpaceError) as exc_info,
                pinned.verified_readback(target.name) as (readback_path, _),
            ):
                database._check_readback_copy(readback_path, key, target)

    assert not database.is_full(exc_info.value)
    assert backups.problem(exc_info.value) != "The backup drive is full."

    # During snapshot() recovery, local readback ENOSPC is treated as inconclusive, preserves the
    # rollback and all historical backups, and never calls make_room().
    sell(till, 4)
    backups.snapshot(till.backups.database, key, folder, START + 180)
    assert make_room_calls == []
    assert rb.exists()
    for name, content in before_files.items():
        assert (folder / name).read_bytes() == content
    assert list(folder.glob("*.partial-*")) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX bound_readback source metadata binding")
@pytest.mark.parametrize("mode", ["verify_target_valid", "recover_candidate", "cleanup_obsolete"])
def test_recovery_binds_bound_readback_snapshot_metadata_against_pre_baseline_rewrite(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """An in-place rewrite occurring after `bound_readback()` captures its snapshot bytes and
    before the recovery caller checks path metadata must not validate old bytes against new
    metadata."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    v1_path = tmp_path / "v1.db"
    database.backup(till.backups.database, v1_path, key)
    v1_bytes = v1_path.read_bytes()
    assert check_copy(v1_path, key)[1] == 1

    sell(till, 2)
    v2_path = tmp_path / "v2.db"
    database.backup(till.backups.database, v2_path, key)
    v2_bytes = v2_path.read_bytes()
    assert check_copy(v2_path, key)[1] == 2

    corrupt_bytes = bytearray(v1_bytes)
    corrupt_bytes[-1] ^= 0xFF
    corrupt_payload = bytes(corrupt_bytes) + b"\x00" * 17

    target = folder / backups.name_for(START)
    rb = folder / f"{target.name}.rollback-11111111"

    if mode == "verify_target_valid":
        target.write_bytes(v1_bytes)
        rb.write_bytes(v1_bytes)
        os.utime(rb, ns=(target.stat().st_atime_ns, target.stat().st_mtime_ns - 1_000_000_000))
        rewrite_name = target.name
        rewrite_payload = corrupt_payload
    elif mode == "recover_candidate":
        rb.write_bytes(v1_bytes)
        rewrite_name = rb.name
        rewrite_payload = corrupt_payload
    else:
        target.write_bytes(v2_bytes)
        rb.write_bytes(v1_bytes)
        os.utime(rb, ns=(target.stat().st_atime_ns, target.stat().st_mtime_ns - 1_000_000_000))
        rewrite_name = rb.name
        rewrite_payload = v2_bytes + b"\x00" * 17

    rewritten = False
    real_bound_readback = permissions.PinnedDirectory.bound_readback

    @contextmanager
    def rewrite_after_snapshot(
        self: permissions.PinnedDirectory, fd: int, name: str, expected: permissions.FileIdentity
    ) -> Iterator[Path]:
        nonlocal rewritten
        with real_bound_readback(self, fd, name, expected) as snapshot:
            if name == rewrite_name and not rewritten:
                rewritten = True
                # In-place rewrite preserving (st_dev, st_ino) right after snapshot capture
                # and before the caller's baseline / check_copy runs.
                with (self.folder / name).open("r+b") as handle:
                    handle.seek(0)
                    handle.write(rewrite_payload)
                    handle.truncate()
                    handle.flush()
            yield snapshot

    monkeypatch.setattr(permissions.PinnedDirectory, "bound_readback", rewrite_after_snapshot)
    database.recover_rollbacks(folder, re.escape(target.name), key)

    assert rewritten
    if mode == "verify_target_valid":
        # Target must be treated as INCONCLUSIVE (not VALID), so the rollback is preserved.
        assert rb.exists()
        assert rb.read_bytes() == v1_bytes
        assert target.exists()
        assert target.read_bytes() == corrupt_payload
    elif mode == "recover_candidate":
        # Rewritten candidate must not be restored to missing target and must be preserved.
        assert not target.exists()
        assert rb.exists()
        assert rb.read_bytes() == corrupt_payload
    else:
        # Obsolete cleanup must not unlink the candidate rewritten after snapshot capture.
        assert target.exists()
        assert check_copy(target, key)[1] == 2
        assert rb.exists()
        assert rb.read_bytes() == rewrite_payload


@pytest.mark.skipif(os.name == "nt", reason="POSIX no-RENAME_NOREPLACE / no-hardlinks fail-closed recovery path")
@pytest.mark.parametrize("mode", ["absent_target", "foreign_target_injected_after_stat"])
def test_missing_target_recovery_fails_closed_on_no_renameat2_no_hardlinks_mount_preserving_entries(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """When neither `renameat2(RENAME_NOREPLACE)` nor hard links are supported, missing-target
    rollback recovery must fail closed without falling back to `lstat`+`os.replace`, preserving
    both any concurrently created foreign destination and the rollback candidate."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    v1_path = tmp_path / "v1.db"
    database.backup(till.backups.database, v1_path, key)
    v1_bytes = v1_path.read_bytes()

    sell(till, 2)
    v2_path = tmp_path / "v2.db"
    database.backup(till.backups.database, v2_path, key)
    v2_bytes = v2_path.read_bytes()

    target = folder / backups.name_for(START)
    rb = folder / f"{target.name}.rollback-22222222"
    rb.write_bytes(v1_bytes)

    # Simulate a POSIX mount with neither renameat2(RENAME_NOREPLACE) nor hard links.
    monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)

    def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        self._hardlinks_unsupported = True
        return False

    def forbid_replace(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("os.replace must never be called when atomic no-replace promotion is unavailable")

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)
    monkeypatch.setattr(os, "replace", forbid_replace)

    injected = False
    if mode == "foreign_target_injected_after_stat":
        real_promote_exclusive = permissions.PinnedDirectory._promote_exclusive

        def inject_foreign_target_during_promote(
            self: permissions.PinnedDirectory, src_name: str, dst_name: str
        ) -> None:
            nonlocal injected
            if dst_name == target.name and not injected:
                injected = True
                target.write_bytes(v2_bytes)
            real_promote_exclusive(self, src_name, dst_name)

        monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", inject_foreign_target_during_promote)

    database.recover_rollbacks(folder, re.escape(target.name), key)

    assert rb.exists()
    assert check_copy(rb, key)[1] == 1
    if mode == "foreign_target_injected_after_stat":
        assert injected
        assert target.exists()
        assert check_copy(target, key)[1] == 2
    else:
        assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX no-RENAME_NOREPLACE / no-hardlinks fail-closed rollback path")
def test_rollback_failed_publish_dst_missing_fails_closed_without_replace_on_enotsup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When `_rollback_failed_publish` sees `dst_name` missing and no atomic no-replace primitive
    is available, it must fail closed without calling `os.replace`, preserving both any concurrently
    created foreign destination and the staged rollback."""
    folder = tmp_path / "backups"
    folder.mkdir()
    dst = folder / "napos-20260101-000000Z.db"
    rb = folder / f"{dst.name}.rollback-33333333"
    rb.write_bytes(b"older-verified-rollback")
    foreign_bytes = b"concurrent-foreign-destination"

    monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)

    def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        self._hardlinks_unsupported = True
        return False

    def forbid_replace(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("os.replace must never be called when atomic no-replace promotion is unavailable")

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)
    monkeypatch.setattr(os, "replace", forbid_replace)

    with permissions.pin_directory(folder) as pinned:
        rb_info = pinned.lstat(rb.name)
        rb_id = permissions.FileIdentity(posix=(rb_info.st_dev, rb_info.st_ino))
        rb_meta = permissions.FileMetadata(
            size=rb_info.st_size,
            mtime_ns=rb_info.st_mtime_ns,
            ctime_ns=rb_info.st_ctime_ns,
        )
        # Missing destination triggers the `dst_missing` branch in `_rollback_failed_publish`.
        fake_expected_id = permissions.FileIdentity(posix=(rb_info.st_dev, rb_info.st_ino + 1))

        real_promote_exclusive = permissions.PinnedDirectory._promote_exclusive
        injected = False

        def inject_foreign_target(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
            nonlocal injected
            if dst_name == dst.name and not injected:
                injected = True
                dst.write_bytes(foreign_bytes)
            real_promote_exclusive(self, src_name, dst_name)

        monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", inject_foreign_target)

        pinned._rollback_failed_publish(
            dst.name,
            rb.name,
            rb_id,
            OSError("simulated post-replace failure"),
            expected_id=fake_expected_id,
            rollback_metadata=rb_meta,
            rollback_is_hardlink=False,
        )

    assert injected
    assert dst.read_bytes() == foreign_bytes
    assert rb.read_bytes() == b"older-verified-rollback"


@pytest.mark.parametrize("failure_mode", ["damaged_log", "till_in_use"])
def test_closed_till_source_validation_runs_before_destination_recovery_and_cleanup(
    till: Till, tmp_path: Path, failure_mode: str
) -> None:
    """When `database.backup()` refuses a closed till during source validation (`DamagedLog`
    or `TillInUse`), it must not modify destination `.rollback-*` or `.partial-*` files first."""
    assert till.backups is not None
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    good_backup = tmp_path / "good.db"
    database.backup(till.backups.database, good_backup, key)
    good_bytes = good_backup.read_bytes()

    closed_dir = tmp_path / "closed_till"
    closed_dir.mkdir()
    closed_db = closed_dir / "till.db"

    usb = tmp_path / "usb"
    usb.mkdir()
    dest_folder = usb / "dest"
    dest_folder.mkdir()
    destination = dest_folder / "manual.db"
    rb = dest_folder / f"{destination.name}.rollback-deadbeef"
    partial = dest_folder / f"{destination.name}.partial-cafebabe"
    partial_sentinel = b"preexisting-partial-must-remain-untouched"
    rb.write_bytes(good_bytes)
    partial.write_bytes(partial_sentinel)

    if failure_mode == "damaged_log":
        damaged = bytearray(good_bytes)
        damaged[3 * 4096 + 100] ^= 0xFF
        closed_db.write_bytes(bytes(damaged))
        closed_db.with_name(f"{closed_db.name}-wal").write_bytes(b"\x00" * 4096)
        with pytest.raises(database.DamagedLog, match="Nothing was changed"):
            database.backup(closed_db, destination, key, replace=True)
    else:
        closed_db.write_bytes(good_bytes)
        holder = lock.FolderLock(closed_dir)
        try:
            with pytest.raises(lock.TillInUse):
                database.backup(closed_db, destination, key, replace=True)
        finally:
            holder.release()

    assert not destination.exists()
    assert rb.exists()
    assert rb.read_bytes() == good_bytes
    assert partial.exists()
    assert partial.read_bytes() == partial_sentinel


@pytest.mark.parametrize("mode", ["concurrent_creation", "enotsup_no_atomic_primitive"])
def test_publish_verified_missing_destination_uses_atomic_no_replace_or_fails_closed(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """When `dst_name` is initially absent, `publish_verified` must use atomic no-replace promotion
    (`_promote_exclusive`) and never call `os.replace`, preserving any concurrently created destination
    and failing closed with `ENOTSUP` when no atomic no-replace primitive is available."""
    if mode == "enotsup_no_atomic_primitive" and os.name == "nt":
        pytest.skip("POSIX no-RENAME_NOREPLACE / no-hardlinks fail-closed path")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    destination = folder / backups.name_for(START)
    assert not destination.exists()

    def forbid_replace(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("os.replace must never be called when publishing a missing destination")

    monkeypatch.setattr(os, "replace", forbid_replace)

    if mode == "concurrent_creation":
        foreign_bytes = b"concurrent-writer-destination-must-not-be-overwritten"
        real_promote = permissions.PinnedDirectory._promote_exclusive
        injected = False

        def inject_concurrent_destination(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
            nonlocal injected
            if dst_name == destination.name and not injected:
                injected = True
                destination.write_bytes(foreign_bytes)
            real_promote(self, src_name, dst_name)

        monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", inject_concurrent_destination)

        with pytest.raises(FileExistsError):
            backups.snapshot(till.backups.database, key, folder, START)

        assert injected
        assert destination.read_bytes() == foreign_bytes
    else:
        monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)

        def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
            self._hardlinks_unsupported = True
            return False

        monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)

        with pytest.raises(OSError) as exc_info:
            backups.snapshot(till.backups.database, key, folder, START)

        assert exc_info.value.errno == errno.ENOTSUP
        assert not destination.exists()

    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize("stage", ["modified_during_promotion", "modified_during_sync"])
def test_stage_rollback_copy_fallback_rejects_in_place_modification_across_promotion_and_sync(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """In the rollback copy fallback, an in-place modification during promotion or before directory
    sync finishes must be rejected against the completed copy's pre-promotion/post-promotion metadata
    baseline rather than becoming the accepted rollback baseline."""
    if stage == "modified_during_sync" and sys.platform == "win32":
        pytest.skip("Windows st_ctime_ns is creation time rather than POSIX inode change time")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    original_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)

    def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        self._hardlinks_unsupported = True
        return False

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)

    real_promote_staging = permissions.PinnedDirectory._promote_staging_to_rollback
    real_sync = permissions.PinnedDirectory.sync
    real_replace = permissions.PinnedDirectory.replace
    staged_rb_name: str | None = None
    tampered = False
    replace_called_for_dst = False

    def spy_promote_staging(self: permissions.PinnedDirectory, staging_name: str, dst_name: str) -> str:
        nonlocal staged_rb_name, tampered
        rb_name = real_promote_staging(self, staging_name, dst_name)
        staged_rb_name = rb_name
        if stage == "modified_during_promotion" and dst_name == destination.name and not tampered:
            tampered = True
            rb_path = self.folder / rb_name
            with rb_path.open("r+b") as handle:
                handle.seek(0)
                handle.truncate(16)
                handle.write(b"tampered-in-prom")
                handle.flush()
        return rb_name

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal tampered
        real_sync(self)
        if stage == "modified_during_sync" and staged_rb_name is not None and not tampered:
            tampered = True
            rb_path = self.folder / staged_rb_name
            before = os.lstat(rb_path)
            raw = bytearray(rb_path.read_bytes())
            raw[0] ^= 0xFF
            with rb_path.open("r+b") as handle:
                handle.seek(0)
                handle.write(raw)
                handle.flush()
            # Restore size and mtime_ns while leaving st_ctime_ns changed to verify ctime checking across sync.
            os.utime(rb_path, ns=(before.st_atime_ns, before.st_mtime_ns))

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replace_called_for_dst
        if dst_name == destination.name:
            replace_called_for_dst = True
        real_replace(self, src_name, dst_name)

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_staging_to_rollback", spy_promote_staging)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)
    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)

    with pytest.raises(permissions.FileIdentityMismatchError):
        backups.snapshot(till.backups.database, key, folder, START)

    assert tampered
    assert not replace_called_for_dst
    assert destination.read_bytes() == original_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize("stall_phase", ["recover_rollbacks", "clear_partials"])
def test_closed_till_backup_releases_source_lock_before_stalled_destination_recovery_and_cleanup(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stall_phase: str
) -> None:
    """Closed-till `database.backup()` must release the source folder lock once export finishes so a
    stalled destination during rollback recovery or partial cleanup cannot block reopening the till."""
    assert till.backups is not None
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    good_backup = tmp_path / "good.db"
    database.backup(till.backups.database, good_backup, key)
    good_bytes = good_backup.read_bytes()

    closed_dir = tmp_path / "closed_till"
    closed_dir.mkdir()
    closed_db = closed_dir / "till.db"
    closed_db.write_bytes(good_bytes)

    usb = tmp_path / "usb"
    usb.mkdir()
    dest_folder = usb / "dest"
    dest_folder.mkdir()
    destination = dest_folder / "manual.db"
    stale_partial = dest_folder / f"{destination.name}.partial-cafebabe"
    stale_partial.write_bytes(b"stale-partial")

    entered_dest = threading.Event()
    release_dest = threading.Event()

    if stall_phase == "recover_rollbacks":
        real_recover = database.recover_rollbacks

        def stalled_recover(folder: Path, name: str, backup_key: bytes) -> None:
            entered_dest.set()
            assert release_dest.wait(timeout=5)
            real_recover(folder, name, backup_key)

        monkeypatch.setattr(database, "recover_rollbacks", stalled_recover)
    else:
        real_clear = database.clear_partials

        def stalled_clear(folder: Path, name: str) -> None:
            entered_dest.set()
            assert release_dest.wait(timeout=5)
            real_clear(folder, name)

        monkeypatch.setattr(database, "clear_partials", stalled_clear)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(database.backup, closed_db, destination, key, replace=True)
        try:
            assert entered_dest.wait(timeout=5), f"backup did not enter stalled {stall_phase}"
            # Source folder lock must already be released so the till can be reopened immediately.
            reopen_lock = lock.FolderLock(closed_dir)
            reopen_lock.release()
        finally:
            release_dest.set()
        future.result(timeout=10)

    assert destination.exists()
    assert check_copy(destination, key)[1] == 1
    assert not stale_partial.exists()

    # Also verify beside=True backup succeeds without deleting its own local export file.
    beside_dest = closed_dir / "till.db.before-2-from-1"
    beside_stale_partial = closed_dir / f"{beside_dest.name}.partial-11111111"
    beside_stale_partial.write_bytes(b"old-beside-partial")
    database.backup(closed_db, beside_dest, key, replace=True)
    assert beside_dest.exists()
    assert check_copy(beside_dest, key)[1] == 1
    assert not beside_stale_partial.exists()


@pytest.mark.parametrize(
    "mode",
    [
        "linux_rename_exchange_swaps_back",
        "enotsup_fails_closed",
        "windows_changed_before_disposition_open",
        "windows_appeared_after_disposition_delete",
    ],
)
def test_recover_rollbacks_corrupt_target_preserves_competing_publication_racing_before_replace(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """A competing publication arriving between recovery's corrupt-destination check and replacement
    must never be overwritten by the older rollback."""
    import ctypes

    if mode in ("linux_rename_exchange_swaps_back", "enotsup_fails_closed") and sys.platform == "win32":
        pytest.skip("Linux renameat2(RENAME_EXCHANGE) path is POSIX-only")

    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    competing_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    # Corrupt destination (preserving page 1 so SQLCipher reports CORRUPT, not WrongKey) and stage older rollback.
    corrupt = bytearray(older_bytes)
    corrupt[-16:] = bytes(b ^ 0xFF for b in corrupt[-16:])
    destination.write_bytes(bytes(corrupt))
    rb = folder / f"{destination.name}.rollback-12345678"
    rb.write_bytes(older_bytes)

    if mode == "linux_rename_exchange_swaps_back":
        real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target
        raced = False

        def publish_before_exchange(
            self: permissions.PinnedDirectory,
            src_name: str,
            dst_name: str,
            expected_dst_id: permissions.FileIdentity,
            expected_dst_metadata: permissions.FileMetadata,
            expected_src_id: permissions.FileIdentity,
        ) -> None:
            nonlocal raced
            if dst_name == destination.name and not raced:
                raced = True
                # Competing publisher atomically replaces the corrupt destination AFTER _destination_state_unchanged.
                competing = folder / "competing.tmp"
                competing.write_bytes(competing_bytes)
                competing.replace(destination)
            real_replace_corrupt(self, src_name, dst_name, expected_dst_id, expected_dst_metadata, expected_src_id)

        monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", publish_before_exchange)
        database.recover_rollbacks(folder, re.escape(destination.name), key)

        assert raced
        # Competing valid publication must be swapped back and preserved intact alongside the older rollback.
        assert destination.exists()
        assert destination.read_bytes() == competing_bytes
        assert check_copy(destination, key)[1] == 2
        assert rb.exists()
        assert rb.read_bytes() == older_bytes
        assert check_copy(rb, key)[1] == 1
        return

    if mode == "enotsup_fails_closed":
        replace_called = False
        real_replace = permissions.PinnedDirectory.replace

        def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
            nonlocal replace_called
            if dst_name == destination.name:
                replace_called = True
            real_replace(self, src_name, dst_name)

        monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)
        monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)
        database.recover_rollbacks(folder, re.escape(destination.name), key)

        assert not replace_called
        assert destination.exists()
        assert destination.read_bytes() == bytes(corrupt)
        assert rb.exists()
        assert rb.read_bytes() == older_bytes
        return

    # Mocked Windows FileDispositionInfo + _promote_exclusive paths.
    dir_final = r"\\?\C:\shop\usb"
    dst_info = os.lstat(destination)
    expected_dst_id = permissions.FileIdentity(windows=(7, 0, 200))
    expected_src_id = permissions.FileIdentity(windows=(7, 0, 201))
    expected_dst_meta = permissions.FileMetadata(
        size=dst_info.st_size,
        mtime_ns=dst_info.st_mtime_ns,
        ctime_ns=dst_info.st_ctime_ns,
    )
    ft_ticks = (dst_info.st_mtime_ns // 100) + permissions._WINDOWS_EPOCH_DIFF_100NS
    disposition_calls: list[int] = []
    closed_handles: list[int] = []
    handle_paths: dict[int, Path] = {}
    marked_delete: set[int] = set()
    next_handle = 100

    class _FakeWinKernel32:
        def __init__(self) -> None:
            def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
                nonlocal next_handle
                next_handle += 1
                handle_paths[next_handle] = Path(path)
                return next_handle

            def get_file_type(handle: int) -> int:
                return permissions._FILE_TYPE_DISK

            def get_file_info(handle: int, info_ptr: Any) -> int:
                info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
                target_path = handle_paths[handle]
                info.dwVolumeSerialNumber = 7
                info.nFileIndexHigh = 0
                if target_path == folder:
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_DIRECTORY
                    info.nFileIndexLow = 101
                else:
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_NORMAL
                    if mode == "windows_changed_before_disposition_open":
                        # Competing publication replaced destination before CreateFileW opened it.
                        info.nFileIndexLow = 999
                        info.nFileSizeLow = len(competing_bytes)
                    else:
                        info.nFileIndexLow = 200
                        info.nFileSizeLow = dst_info.st_size
                    info.ftLastWriteTime.dwLowDateTime = ft_ticks & 0xFFFFFFFF
                    info.ftLastWriteTime.dwHighDateTime = (ft_ticks >> 32) & 0xFFFFFFFF
                return 1

            def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
                target_path = handle_paths[handle]
                text = dir_final if target_path == folder else f"{dir_final}\\{target_path.name}"
                buf.value = text
                return len(text)

            def set_file_info(handle: int, info_class: int, info_ptr: Any, size: int) -> int:
                disposition_calls.append(info_class)
                assert info_class == permissions._FILE_DISPOSITION_INFO
                marked_delete.add(handle)
                return 1

            def close_handle(handle: int) -> int:
                closed_handles.append(handle)
                if handle in marked_delete:
                    handle_paths[handle].unlink(missing_ok=True)
                return 1

            self.CreateFileW = create_file
            self.GetFileType = get_file_type
            self.GetFileInformationByHandle = get_file_info
            self.GetFinalPathNameByHandleW = get_final_path
            self.SetFileInformationByHandle = set_file_info
            self.CloseHandle = close_handle

    pinned = object.__new__(permissions.PinnedDirectory)
    pinned.folder = folder
    pinned._fd = None
    pinned._win_handle = 101
    pinned._kernel32 = _FakeWinKernel32()
    pinned._posix_id = None
    pinned._win_id = (7, 0, 101)
    pinned._win_final = dir_final
    pinned._hardlinks_unsupported = True
    pinned._last_staged_hardlink_ctime_ns = None
    pinned._last_staged_rollback_metadata = None
    pinned._last_staged_rollback_is_hardlink = False
    pinned._last_readback_metadata = None

    promote_called = False

    def spy_win_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal promote_called
        promote_called = True
        if mode == "windows_appeared_after_disposition_delete":
            # Competing publication appeared right after corrupt target was deleted on handle close.
            destination.write_bytes(competing_bytes)
            raise FileExistsError(errno.EEXIST, str(destination))
        raise AssertionError("_promote_exclusive should not be called when target already changed")

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_win_promote)

    if mode == "windows_changed_before_disposition_open":
        destination.write_bytes(competing_bytes)
        with pytest.raises(FileExistsError):
            pinned._replace_verified_corrupt_target(
                rb.name, destination.name, expected_dst_id, expected_dst_meta, expected_src_id
            )
        assert disposition_calls == []
        assert not promote_called
    else:
        with pytest.raises(FileExistsError):
            pinned._replace_verified_corrupt_target(
                rb.name, destination.name, expected_dst_id, expected_dst_meta, expected_src_id
            )
        assert disposition_calls == [permissions._FILE_DISPOSITION_INFO]
        assert promote_called

    assert destination.read_bytes() == competing_bytes
    assert rb.read_bytes() == older_bytes
    assert len(closed_handles) >= 2


def test_stage_rollback_copy_fallback_rejects_silent_write_corruption_before_promotion(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the copy-fallback rollback path, silent destination write corruption after fsync must be
    caught by reading back against the original before promotion or destination replacement."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    original_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 1

    sell(till, 2)

    def no_hardlinks(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> bool:
        self._hardlinks_unsupported = True
        return False

    monkeypatch.setattr(permissions.PinnedDirectory, "_try_hardlink", no_hardlinks)

    real_fsync = os.fsync
    real_promote_staging = permissions.PinnedDirectory._promote_staging_to_rollback
    real_replace = permissions.PinnedDirectory.replace
    corrupted_staging = False
    promoted_rollback = False
    replaced_destination = False

    def corrupt_after_staging_fsync(fd: int) -> None:
        nonlocal corrupted_staging
        real_fsync(fd)
        if corrupted_staging:
            return
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != len(original_bytes):
            return
        # Read and corrupt through the already-open descriptor rather than reopening by path:
        # on Windows `open_new_file` opens `.partial-*` with `FILE_SHARE_READ` only (no write sharing),
        # so opening a second `"r+b"` handle raises `PermissionError` (`[Errno 13] Permission denied`).
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            remaining = len(original_bytes)
            while remaining > 0:
                chunk = os.read(fd, remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            if b"".join(chunks) == original_bytes:
                os.lseek(fd, 0, os.SEEK_SET)
                written = os.write(fd, bytes([original_bytes[0] ^ 0xFF]))
                assert written == 1
                real_fsync(fd)
                corrupted_staging = True
        finally:
            os.lseek(fd, pos, os.SEEK_SET)

    def spy_promote_staging(self: permissions.PinnedDirectory, staging_name: str, dst_name: str) -> str:
        nonlocal promoted_rollback
        promoted_rollback = True
        return real_promote_staging(self, staging_name, dst_name)

    def spy_replace(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal replaced_destination
        if dst_name == destination.name:
            replaced_destination = True
        real_replace(self, src_name, dst_name)

    monkeypatch.setattr(os, "fsync", corrupt_after_staging_fsync)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_staging_to_rollback", spy_promote_staging)
    monkeypatch.setattr(permissions.PinnedDirectory, "replace", spy_replace)

    with pytest.raises(OSError, match="did not match"):
        backups.snapshot(till.backups.database, key, folder, START)

    assert corrupted_staging
    assert not promoted_rollback
    assert not replaced_destination
    assert destination.read_bytes() == original_bytes
    assert check_copy(destination, key)[1] == 1
    assert list(folder.glob("*.partial-*")) == []
    assert list(folder.glob("*.rollback-*")) == []


@pytest.mark.parametrize(
    "mode",
    [
        "valid_fat_id_change",
        "tampered_content_with_id_change",
        "volume_mismatch_with_id_change",
    ],
)
def test_stage_rollback_copy_fallback_windows_fat_file_id_change_on_promotion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """On Windows FAT, renaming `.partial-*` to the longer `.rollback-*` name may change the
    synthesized file index; valid promotions must verify content/metadata/volume and adopt the new
    FileIdentity, while tampered promotions or volume mismatches must fail closed."""
    import ctypes

    folder = tmp_path / "fat_usb"
    folder.mkdir()
    dst_name = "napos-20260101-120000Z.db"
    dst_path = folder / dst_name
    original_bytes = b"valid-encrypted-backup-payload-" * 128
    dst_path.write_bytes(original_bytes)

    dir_final = r"\\?\E:\napos-backups"
    next_handle = 100
    handle_paths: dict[int, Path] = {}
    file_ids: dict[str, tuple[int, int, int]] = {
        dst_name: (42, 0, 500),
    }
    closed_handles: list[int] = []

    class _FakeFatKernel32:
        def __init__(self) -> None:
            def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
                nonlocal next_handle
                next_handle += 1
                p = Path(path)
                handle_paths[next_handle] = p
                if p != folder and p.name not in file_ids:
                    file_ids[p.name] = (42, 0, 600 + len(file_ids))
                return next_handle

            def get_file_type(handle: int) -> int:
                return permissions._FILE_TYPE_DISK

            def get_file_info(handle: int, info_ptr: Any) -> int:
                info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
                p = handle_paths[handle]
                if p == folder:
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_DIRECTORY
                    info.dwVolumeSerialNumber = 42
                    info.nFileIndexHigh = 0
                    info.nFileIndexLow = 101
                else:
                    vol, hi, lo = file_ids[p.name]
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_NORMAL
                    info.dwVolumeSerialNumber = vol
                    info.nFileIndexHigh = hi
                    info.nFileIndexLow = lo
                    if p.exists():
                        st = os.lstat(p)
                        info.nFileSizeHigh = (st.st_size >> 32) & 0xFFFFFFFF
                        info.nFileSizeLow = st.st_size & 0xFFFFFFFF
                return 1

            def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
                p = handle_paths[handle]
                text = dir_final if p == folder else f"{dir_final}\\{p.name}"
                buf.value = text
                return len(text)

            marked_delete: set[int] = set()

            def set_file_info(handle: int, info_class: int, buf: Any, size: int) -> int:
                if info_class == permissions._FILE_DISPOSITION_INFO:
                    marked_delete.add(handle)
                return 1

            def close_handle(handle: int) -> int:
                closed_handles.append(handle)
                if handle in marked_delete:
                    handle_paths[handle].unlink(missing_ok=True)
                return 1

            self.CreateFileW = create_file
            self.GetFileType = get_file_type
            self.GetFileInformationByHandle = get_file_info
            self.GetFinalPathNameByHandleW = get_final_path
            self.SetFileInformationByHandle = set_file_info
            self.CloseHandle = close_handle

    fake_k32 = _FakeFatKernel32()
    pinned = object.__new__(permissions.PinnedDirectory)
    pinned.folder = folder
    pinned._fd = None
    pinned._win_handle = 101
    pinned._kernel32 = fake_k32
    pinned._posix_id = None
    pinned._win_id = (42, 0, 101)
    pinned._win_final = dir_final
    pinned._hardlinks_unsupported = True
    pinned._last_staged_hardlink_ctime_ns = None
    pinned._last_staged_rollback_metadata = None
    pinned._last_staged_rollback_is_hardlink = False
    pinned._last_readback_metadata = None

    def fake_open_osfhandle(handle: int, flags: int) -> int:
        return os.open(handle_paths[handle], os.O_RDONLY | getattr(os, "O_BINARY", 0))

    def fake_open_new_file(self: permissions.PinnedDirectory, name: str) -> tuple[int, permissions.FileIdentity]:
        path = self.folder / name
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        win_id = (42, 0, 700)
        file_ids[name] = win_id
        return fd, permissions.FileIdentity(windows=win_id)

    def fake_promote_exclusive(self: permissions.PinnedDirectory, src_name: str, dst_entry: str) -> None:
        (self.folder / src_name).rename(self.folder / dst_entry)
        # Simulate Windows FAT changing the synthesized file index on rename to the longer `.rollback-*` name.
        if mode == "volume_mismatch_with_id_change":
            file_ids[dst_entry] = (99, 0, 888)
        else:
            file_ids[dst_entry] = (42, 0, 888)
        if mode == "tampered_content_with_id_change":
            rb_path = self.folder / dst_entry
            before = os.lstat(rb_path)
            tampered = bytearray(rb_path.read_bytes())
            tampered[0] ^= 0xFF
            rb_path.write_bytes(bytes(tampered))
            # Preserve size and mtime_ns so only the SHA-256 content verification catches the tampering.
            os.utime(rb_path, ns=(before.st_atime_ns, before.st_mtime_ns))

    monkeypatch.setattr(permissions, "_WINDOWS_OPEN_OSFHANDLE", fake_open_osfhandle)
    monkeypatch.setattr(permissions.PinnedDirectory, "open_new_file", fake_open_new_file)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", fake_promote_exclusive)

    dst_id = permissions.FileIdentity(windows=(42, 0, 500))
    if mode == "valid_fat_id_change":
        rb_name, rb_id = pinned._stage_rollback_copy(dst_name, dst_id)
        assert rb_id == permissions.FileIdentity(windows=(42, 0, 888))
        assert (folder / rb_name).read_bytes() == original_bytes
        # Cleanup with the adopted post-promotion FileIdentity removes the rollback cleanly (no orphan).
        assert pinned._cleanup_staged_rollback(rb_name, rb_id, expected_metadata=pinned._last_staged_rollback_metadata)
        assert not (folder / rb_name).exists()
    else:
        with pytest.raises(permissions.FileIdentityMismatchError):
            pinned._stage_rollback_copy(dst_name, dst_id)
    assert dst_path.read_bytes() == original_bytes


@pytest.mark.skipif(os.name == "nt", reason="POSIX zero-extra-copy streaming fd readback")
def test_deliver_posix_readback_creates_no_extra_local_copy_and_catches_corruption(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POSIX `_deliver()` must verify the destination fd by streaming SHA-256 without creating
    an extra full copy in local temporary storage while `local` exists, and still reject silent
    destination corruption before publication."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    tempdir_calls: list[str] = []
    real_tempdir = permissions.tempfile.TemporaryDirectory

    def spy_tempdir(*args: Any, **kwargs: Any) -> Any:
        prefix = str(kwargs.get("prefix", ""))
        if prefix.startswith("napos-readback-"):
            tempdir_calls.append(prefix)
        return real_tempdir(*args, **kwargs)

    monkeypatch.setattr(permissions.tempfile, "TemporaryDirectory", spy_tempdir)

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    assert check_copy(destination, key)[1] == 1
    assert tempdir_calls == []

    # Inject silent single-byte corruption on the destination fd right after fsync (preserving size/mtime/ctime via pread).
    real_pread = os.pread
    corrupted = False

    def corrupt_once(fd: int, n: int, offset: int) -> bytes:
        nonlocal corrupted
        data = real_pread(fd, n, offset)
        if data and not corrupted:
            corrupted = True
            mutated = bytearray(data)
            mutated[0] ^= 0xFF
            return bytes(mutated)
        return data

    monkeypatch.setattr(os, "pread", corrupt_once)
    sell(till, 2)
    with pytest.raises(RuntimeError, match="does not read back"):
        backups.snapshot(till.backups.database, key, folder, START + 60)

    assert corrupted
    assert tempdir_calls == []
    assert not (folder / backups.name_for(START + 60)).exists()
    assert list(folder.glob("*.partial-*")) == []


def test_stage_rollback_copy_fallback_windows_rehashes_after_close_before_promotion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows no-hardlink fallback, bytes modified in-place after the writer handle closes
    must be caught by post-close read-only rehashing before promoting `.partial-*` to `.rollback-*`."""
    import ctypes

    folder = tmp_path / "win_usb"
    folder.mkdir()
    dst_name = "napos-20260101-120000Z.db"
    dst_path = folder / dst_name
    original_bytes = b"good-backup-before-post-close-tamper-" * 64
    dst_path.write_bytes(original_bytes)

    dir_final = r"\\?\E:\napos-backups"
    next_handle = 200
    handle_paths: dict[int, Path] = {}
    file_ids: dict[str, tuple[int, int, int]] = {dst_name: (7, 0, 500)}
    readback_shares: list[int] = []

    class _FakeWinKernel32:
        def __init__(self) -> None:
            def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
                nonlocal next_handle
                next_handle += 1
                p = Path(path)
                handle_paths[next_handle] = p
                if access == permissions._GENERIC_READ and p.name.startswith(f"{dst_name}.partial-"):
                    readback_shares.append(share)
                if p != folder and p.name not in file_ids:
                    file_ids[p.name] = (7, 0, 600 + len(file_ids))
                return next_handle

            def get_file_type(handle: int) -> int:
                return permissions._FILE_TYPE_DISK

            def get_file_info(handle: int, info_ptr: Any) -> int:
                info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
                p = handle_paths[handle]
                if p == folder:
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_DIRECTORY
                    info.dwVolumeSerialNumber = 7
                    info.nFileIndexHigh = 0
                    info.nFileIndexLow = 101
                else:
                    vol, hi, lo = file_ids[p.name]
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_NORMAL
                    info.dwVolumeSerialNumber = vol
                    info.nFileIndexHigh = hi
                    info.nFileIndexLow = lo
                    if p.exists():
                        st = os.lstat(p)
                        info.nFileSizeHigh = (st.st_size >> 32) & 0xFFFFFFFF
                        info.nFileSizeLow = st.st_size & 0xFFFFFFFF
                return 1

            def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
                p = handle_paths[handle]
                text = dir_final if p == folder else f"{dir_final}\\{p.name}"
                buf.value = text
                return len(text)

            marked_delete: set[int] = set()

            def set_file_info(handle: int, info_class: int, buf: Any, size: int) -> int:
                if info_class == permissions._FILE_DISPOSITION_INFO:
                    marked_delete.add(handle)
                return 1

            def close_handle(handle: int) -> int:
                if handle in marked_delete:
                    handle_paths[handle].unlink(missing_ok=True)
                return 1

            self.CreateFileW = create_file
            self.GetFileType = get_file_type
            self.GetFileInformationByHandle = get_file_info
            self.GetFinalPathNameByHandleW = get_final_path
            self.SetFileInformationByHandle = set_file_info
            self.CloseHandle = close_handle

    fake_k32 = _FakeWinKernel32()
    pinned = object.__new__(permissions.PinnedDirectory)
    pinned.folder = folder
    pinned._fd = None
    pinned._win_handle = 101
    pinned._kernel32 = fake_k32
    pinned._posix_id = None
    pinned._win_id = (7, 0, 101)
    pinned._win_final = dir_final
    pinned._hardlinks_unsupported = True
    pinned._last_staged_hardlink_ctime_ns = None
    pinned._last_staged_rollback_metadata = None
    pinned._last_staged_rollback_is_hardlink = False
    pinned._last_readback_metadata = None

    def fake_open_osfhandle(handle: int, flags: int) -> int:
        return os.open(handle_paths[handle], os.O_RDONLY | getattr(os, "O_BINARY", 0))

    def fake_open_new_file(self: permissions.PinnedDirectory, name: str) -> tuple[int, permissions.FileIdentity]:
        path = self.folder / name
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        win_id = (7, 0, 700)
        file_ids[name] = win_id
        return fd, permissions.FileIdentity(windows=win_id)

    real_utime = os.utime
    tampered_after_close = False

    def tamper_during_post_close_utime(path: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal tampered_after_close
        real_utime(path, *args, **kwargs)
        p = Path(path) if isinstance(path, (str, Path)) else None
        if p is not None and p.parent == folder and ".partial-" in p.name and not tampered_after_close:
            tampered_after_close = True
            before = os.lstat(p)
            raw = bytearray(p.read_bytes())
            raw[-1] ^= 0xFF
            with p.open("r+b") as handle:
                handle.seek(0)
                handle.write(raw)
                handle.flush()
            # Preserve size and mtime_ns so only post-close rehashing catches the post-close write.
            real_utime(p, ns=(before.st_atime_ns, before.st_mtime_ns))

    promoted_calls: list[str] = []

    def forbid_promote(self: permissions.PinnedDirectory, src_name: str, dst_entry: str) -> None:
        promoted_calls.append(dst_entry)
        raise AssertionError("tampered post-close staging file must never be promoted")

    monkeypatch.setattr(permissions, "_WINDOWS_OPEN_OSFHANDLE", fake_open_osfhandle)
    monkeypatch.setattr(permissions.PinnedDirectory, "open_new_file", fake_open_new_file)
    monkeypatch.setattr(os, "utime", tamper_during_post_close_utime)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", forbid_promote)

    dst_id = permissions.FileIdentity(windows=(7, 0, 500))
    with pytest.raises(OSError, match="did not match"):
        pinned._stage_rollback_copy(dst_name, dst_id)

    assert tampered_after_close
    assert readback_shares == [permissions._FILE_SHARE_READ]
    assert promoted_calls == []
    assert list(folder.glob("*.rollback-*")) == []
    assert list(folder.glob("*.partial-*")) == []
    assert dst_path.read_bytes() == original_bytes


@pytest.mark.parametrize(
    "mode",
    ["linux_rename_exchange", "linux_enotsup_fail_closed", "windows_disposition_and_promote_exclusive"],
)
def test_rollback_failed_publish_preserves_concurrent_publication_before_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """`_rollback_failed_publish()` must never overwrite a good concurrent publication that arrives
    after ownership verification and before rollback replacement."""
    if mode.startswith("linux_") and os.name == "nt":
        pytest.skip("Linux renameat2 RENAME_EXCHANGE test")

    folder = tmp_path / "usb"
    folder.mkdir()
    dst_name = "napos-20260101-120000Z.db"
    rb_name = f"{dst_name}.rollback-12345678"
    dst_path = folder / dst_name
    rb_path = folder / rb_name

    old_rollback_bytes = b"previous-verified-rollback-payload"
    failed_publish_bytes = b"failed-publication-owned-by-writer"
    concurrent_good_bytes = b"good-concurrent-publication-must-survive"
    rb_path.write_bytes(old_rollback_bytes)
    dst_path.write_bytes(failed_publish_bytes)

    if mode.startswith("linux_"):
        with permissions.pin_directory(folder) as pinned:
            dst_stat = pinned.lstat(dst_name)
            rb_stat = pinned.lstat(rb_name)
            expected_id = permissions.FileIdentity(posix=(dst_stat.st_dev, dst_stat.st_ino))
            rollback_id = permissions.FileIdentity(posix=(rb_stat.st_dev, rb_stat.st_ino))
            rollback_meta = permissions.FileMetadata(
                size=rb_stat.st_size, mtime_ns=rb_stat.st_mtime_ns, ctime_ns=rb_stat.st_ctime_ns
            )

            real_replace_corrupt = permissions.PinnedDirectory._replace_verified_corrupt_target
            injected = False

            def race_before_exchange(
                self: permissions.PinnedDirectory,
                src_entry: str,
                dst_entry: str,
                exp_dst_id: permissions.FileIdentity,
                exp_dst_meta: permissions.FileMetadata | None,
                exp_src_id: permissions.FileIdentity,
            ) -> None:
                nonlocal injected
                if not injected:
                    injected = True
                    # A good concurrent publication replaces dst_name right after pre-checks and
                    # right before rollback replacement runs.
                    competing = folder / "concurrent.tmp"
                    competing.write_bytes(concurrent_good_bytes)
                    competing.replace(dst_path)
                real_replace_corrupt(self, src_entry, dst_entry, exp_dst_id, exp_dst_meta, exp_src_id)

            monkeypatch.setattr(permissions.PinnedDirectory, "_replace_verified_corrupt_target", race_before_exchange)
            if mode == "linux_enotsup_fail_closed":
                monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)

            pinned._rollback_failed_publish(
                dst_name,
                rb_name,
                rollback_id,
                permissions.FileIdentityMismatchError("injected post-replace mismatch"),
                expected_id=expected_id,
                rollback_metadata=rollback_meta,
            )

        assert injected
        assert dst_path.read_bytes() == concurrent_good_bytes
        assert rb_path.read_bytes() == old_rollback_bytes
    else:
        import ctypes

        dir_final = r"\\?\E:\napos-backups"
        next_handle = 300
        handle_paths: dict[int, Path] = {}
        file_ids: dict[str, tuple[int, int, int]] = {
            dst_name: (9, 0, 500),
            rb_name: (9, 0, 600),
        }
        disposition_calls: list[Path] = []
        swapped = False

        class _FakeWinRollbackKernel32:
            def __init__(self) -> None:
                def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
                    nonlocal next_handle, swapped
                    next_handle += 1
                    p = Path(path)
                    handle_paths[next_handle] = p
                    # Simulate a concurrent publication replacing dst_name right when rollback opens dst_name for DELETE.
                    if (access & permissions._DELETE) and p == dst_path and not swapped:
                        swapped = True
                        dst_path.write_bytes(concurrent_good_bytes)
                        file_ids[dst_name] = (9, 0, 999)
                    return next_handle

                def get_file_type(handle: int) -> int:
                    return permissions._FILE_TYPE_DISK

                def get_file_info(handle: int, info_ptr: Any) -> int:
                    info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
                    p = handle_paths[handle]
                    if p == folder:
                        info.dwFileAttributes = permissions._FILE_ATTRIBUTE_DIRECTORY
                        info.dwVolumeSerialNumber = 9
                        info.nFileIndexHigh = 0
                        info.nFileIndexLow = 101
                    else:
                        vol, hi, lo = file_ids[p.name]
                        info.dwFileAttributes = permissions._FILE_ATTRIBUTE_NORMAL
                        info.dwVolumeSerialNumber = vol
                        info.nFileIndexHigh = hi
                        info.nFileIndexLow = lo
                        if p.exists():
                            st = os.lstat(p)
                            info.nFileSizeHigh = (st.st_size >> 32) & 0xFFFFFFFF
                            info.nFileSizeLow = st.st_size & 0xFFFFFFFF
                    return 1

                def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
                    p = handle_paths[handle]
                    text = dir_final if p == folder else f"{dir_final}\\{p.name}"
                    buf.value = text
                    return len(text)

                def set_file_info(handle: int, info_class: int, buf: Any, size: int) -> int:
                    disposition_calls.append(handle_paths[handle])
                    return 1

                def close_handle(handle: int) -> int:
                    return 1

                self.CreateFileW = create_file
                self.GetFileType = get_file_type
                self.GetFileInformationByHandle = get_file_info
                self.GetFinalPathNameByHandleW = get_final_path
                self.SetFileInformationByHandle = set_file_info
                self.CloseHandle = close_handle

        fake_k32 = _FakeWinRollbackKernel32()
        pinned = object.__new__(permissions.PinnedDirectory)
        pinned.folder = folder
        pinned._fd = None
        pinned._win_handle = 101
        pinned._kernel32 = fake_k32
        pinned._posix_id = None
        pinned._win_id = (9, 0, 101)
        pinned._win_final = dir_final
        pinned._hardlinks_unsupported = True
        pinned._last_staged_hardlink_ctime_ns = None
        pinned._last_staged_rollback_metadata = None
        pinned._last_staged_rollback_is_hardlink = False
        pinned._last_readback_metadata = None

        rb_stat = os.lstat(rb_path)
        pinned._rollback_failed_publish(
            dst_name,
            rb_name,
            permissions.FileIdentity(windows=(9, 0, 600)),
            permissions.FileIdentityMismatchError("injected post-replace mismatch"),
            expected_id=permissions.FileIdentity(windows=(9, 0, 500)),
            rollback_metadata=permissions.FileMetadata(
                size=rb_stat.st_size, mtime_ns=rb_stat.st_mtime_ns, ctime_ns=rb_stat.st_ctime_ns
            ),
        )

        assert swapped
        assert disposition_calls == []
        assert dst_path.read_bytes() == concurrent_good_bytes
        assert rb_path.read_bytes() == old_rollback_bytes


@pytest.mark.parametrize("mode", ["linux_quarantine_restore", "windows_handle_disposition"])
def test_unlink_verified_preserves_concurrent_replacement_between_check_and_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """`unlink_verified()` must not delete a different entry that replaces `name` between identity
    verification and deletion."""
    if mode == "linux_quarantine_restore" and os.name == "nt":
        pytest.skip("Linux renameat2 quarantine-and-restore test")

    folder = tmp_path / "usb"
    folder.mkdir()
    target_name = "napos-20260101-120000Z.db.rollback-abcdef01"
    target_path = folder / target_name
    original_bytes = b"original-obsolete-rollback"
    replacement_bytes = b"fresh-replacement-must-not-be-deleted"
    target_path.write_bytes(original_bytes)

    if mode == "linux_quarantine_restore":
        with permissions.pin_directory(folder) as pinned:
            orig_stat = pinned.lstat(target_name)
            orig_id = permissions.FileIdentity(posix=(orig_stat.st_dev, orig_stat.st_ino))
            orig_meta = permissions.FileMetadata(
                size=orig_stat.st_size, mtime_ns=orig_stat.st_mtime_ns, ctime_ns=orig_stat.st_ctime_ns
            )

            real_renameat2 = permissions._linux_renameat2()
            assert real_renameat2 is not None
            replaced = False

            def racing_renameat2(olddirfd: int, oldpath: bytes, newdirfd: int, newpath: bytes, flags: int) -> int:
                nonlocal replaced
                if not replaced and oldpath == os.fsencode(target_name):
                    replaced = True
                    # Replace target_name right after pre-check and right before quarantine rename.
                    swap = folder / "replacement.tmp"
                    swap.write_bytes(replacement_bytes)
                    swap.replace(target_path)
                return int(real_renameat2(olddirfd, oldpath, newdirfd, newpath, flags))

            monkeypatch.setattr(permissions, "_linux_renameat2", lambda: racing_renameat2)
            with pytest.raises(permissions.FileIdentityMismatchError):
                pinned.unlink_verified(target_name, orig_id, expected_metadata=orig_meta)

        assert replaced
        assert target_path.exists()
        assert target_path.read_bytes() == replacement_bytes
        assert list(folder.glob("*.napos-rm-*")) == []
        assert list(folder.glob(".napos-rm-*")) == []
    else:
        import ctypes

        dir_final = r"\\?\E:\napos-backups"
        next_handle = 400
        handle_paths: dict[int, Path] = {}
        file_ids: dict[str, tuple[int, int, int]] = {target_name: (11, 0, 500)}
        opened_access_and_share: list[tuple[int, int]] = []
        disposition_handles: list[int] = []

        class _FakeWinUnlinkKernel32:
            def __init__(self) -> None:
                def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
                    nonlocal next_handle
                    next_handle += 1
                    p = Path(path)
                    handle_paths[next_handle] = p
                    if p == target_path:
                        opened_access_and_share.append((access, share))
                    return next_handle

                def get_file_type(handle: int) -> int:
                    return permissions._FILE_TYPE_DISK

                def get_file_info(handle: int, info_ptr: Any) -> int:
                    info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
                    p = handle_paths[handle]
                    if p == folder:
                        info.dwFileAttributes = permissions._FILE_ATTRIBUTE_DIRECTORY
                        info.dwVolumeSerialNumber = 11
                        info.nFileIndexHigh = 0
                        info.nFileIndexLow = 101
                    else:
                        vol, hi, lo = file_ids[p.name]
                        info.dwFileAttributes = permissions._FILE_ATTRIBUTE_NORMAL
                        info.dwVolumeSerialNumber = vol
                        info.nFileIndexHigh = hi
                        info.nFileIndexLow = lo
                        if p.exists():
                            st = os.lstat(p)
                            info.nFileSizeHigh = (st.st_size >> 32) & 0xFFFFFFFF
                            info.nFileSizeLow = st.st_size & 0xFFFFFFFF
                    return 1

                def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
                    p = handle_paths[handle]
                    text = dir_final if p == folder else f"{dir_final}\\{p.name}"
                    buf.value = text
                    return len(text)

                marked_delete: set[int] = set()

                def set_file_info(handle: int, info_class: int, buf: Any, size: int) -> int:
                    if info_class == permissions._FILE_DISPOSITION_INFO:
                        marked_delete.add(handle)
                        disposition_handles.append(handle)
                    return 1

                def close_handle(handle: int) -> int:
                    if handle in marked_delete:
                        handle_paths[handle].unlink(missing_ok=True)
                    return 1

                self.CreateFileW = create_file
                self.GetFileType = get_file_type
                self.GetFileInformationByHandle = get_file_info
                self.GetFinalPathNameByHandleW = get_final_path
                self.SetFileInformationByHandle = set_file_info
                self.CloseHandle = close_handle

        fake_k32 = _FakeWinUnlinkKernel32()
        pinned = object.__new__(permissions.PinnedDirectory)
        pinned.folder = folder
        pinned._fd = None
        pinned._win_handle = 101
        pinned._kernel32 = fake_k32
        pinned._posix_id = None
        pinned._win_id = (11, 0, 101)
        pinned._win_final = dir_final
        pinned._hardlinks_unsupported = True
        pinned._last_staged_hardlink_ctime_ns = None
        pinned._last_staged_rollback_metadata = None
        pinned._last_staged_rollback_is_hardlink = False
        pinned._last_readback_metadata = None

        # When identity on the DELETE handle mismatches (replacement occurred), FileDispositionInfo is never called.
        file_ids[target_name] = (11, 0, 999)
        target_path.write_bytes(replacement_bytes)
        with pytest.raises(permissions.FileIdentityMismatchError):
            pinned.unlink_verified(target_name, permissions.FileIdentity(windows=(11, 0, 500)))
        assert opened_access_and_share == [
            (permissions._DELETE | permissions._FILE_READ_ATTRIBUTES, permissions._FILE_SHARE_READ)
        ]
        assert disposition_handles == []
        assert target_path.read_bytes() == replacement_bytes

        # When identity and metadata match on the DELETE handle, that exact handle is marked for deletion.
        st = os.lstat(target_path)
        meta = permissions.FileMetadata(size=st.st_size, mtime_ns=st.st_mtime_ns, ctime_ns=st.st_ctime_ns)
        assert pinned.unlink_verified(
            target_name,
            permissions.FileIdentity(windows=(11, 0, 999)),
            expected_metadata=meta,
        )
        assert len(disposition_handles) == 1
        assert not target_path.exists()


@pytest.mark.parametrize("has_prior_backup", [False, True])
def test_publish_verified_preserves_destination_and_rollback_on_inconclusive_first_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_prior_backup: bool
) -> None:
    """An inconclusive transient error during the first post-rename metadata verification must
    preserve the newly published destination (and any staged rollback) instead of rolling back
    or deleting an intact newly published destination."""
    folder = tmp_path / "usb"
    folder.mkdir()
    dst_name = "napos-20260101-120000Z.db"
    prior_bytes = b"prior-verified-backup-" * 32
    new_bytes = b"newly-published-verified-backup-" * 32
    if has_prior_backup:
        (folder / dst_name).write_bytes(prior_bytes)

    src_name = f"{dst_name}.partial-abcd1234"
    with permissions.pin_directory(folder) as pinned:
        fd, expected_id = pinned.open_new_file(src_name)
        with os.fdopen(fd, "r+b") as handle:
            handle.write(new_bytes)
            handle.flush()
            os.fsync(handle.fileno())
            if not pinned.keeps_open_across_replace:
                handle.close()
                st = pinned.lstat(src_name)
            else:
                st = os.fstat(handle.fileno())
            expected_meta = permissions.FileMetadata(size=st.st_size, mtime_ns=st.st_mtime_ns, ctime_ns=st.st_ctime_ns)

            real_verify = permissions.PinnedDirectory._verify_file_metadata
            real_rollback = permissions.PinnedDirectory._rollback_failed_publish
            rollback_calls = 0
            injected = False

            def spy_rollback(self: permissions.PinnedDirectory, *args: Any, **kwargs: Any) -> None:
                nonlocal rollback_calls
                rollback_calls += 1
                real_rollback(self, *args, **kwargs)

            def flaky_verify(
                self: permissions.PinnedDirectory,
                name: str,
                expected: permissions.FileIdentity,
                expected_metadata: permissions.FileMetadata | None,
                *,
                check_ctime: bool,
            ) -> os.stat_result:
                nonlocal injected
                if (
                    not injected
                    and name == dst_name
                    and expected == expected_id
                    and expected_metadata == expected_meta
                    and not check_ctime
                ):
                    injected = True
                    raise OSError(errno.EIO, "transient I/O error during post-rename metadata check")
                return real_verify(self, name, expected, expected_metadata, check_ctime=check_ctime)

            monkeypatch.setattr(permissions.PinnedDirectory, "_rollback_failed_publish", spy_rollback)
            monkeypatch.setattr(permissions.PinnedDirectory, "_verify_file_metadata", flaky_verify)

            with pytest.raises(OSError) as exc_info:
                pinned.publish_verified(src_name, dst_name, expected_id, expected_metadata=expected_meta)
            assert exc_info.value.errno == errno.EIO

    assert injected is True
    assert rollback_calls == 0
    assert (folder / dst_name).exists()
    assert (folder / dst_name).read_bytes() == new_bytes
    rollbacks = list(folder.glob(f"{dst_name}.rollback-*"))
    if has_prior_backup:
        assert len(rollbacks) == 1
        assert rollbacks[0].read_bytes() == prior_bytes
    else:
        assert rollbacks == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX no-hardlink rollback pre/post-hash metadata binding")
def test_stage_rollback_copy_posix_rejects_in_place_mutation_during_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On POSIX no-hardlink fallback, in-place modification to bytes already read during
    staged rollback hashing must be rejected by pre/post-hash fstat metadata binding."""
    import hashlib

    folder = tmp_path / "usb"
    folder.mkdir()
    dst_name = "napos-20260101-120000Z.db"
    dst_path = folder / dst_name
    # > 1 MiB so rb_file.read(1024 * 1024) spans two chunks.
    dst_path.write_bytes(b"A" * (1024 * 1024) + b"B" * 4096)

    with permissions.pin_directory(folder) as pinned:
        pinned._hardlinks_unsupported = True
        dst_st = os.lstat(dst_path)
        dst_id = permissions.FileIdentity(posix=(dst_st.st_dev, dst_st.st_ino))

        real_sha256 = hashlib.sha256
        hash_index = 0
        mutated = False

        class _MutatingHash:
            def __init__(self, inner: Any, mutate_on_first_chunk: bool) -> None:
                self._inner = inner
                self._mutate = mutate_on_first_chunk

            def update(self, data: bytes | bytearray | memoryview) -> None:
                nonlocal mutated
                self._inner.update(data)
                if self._mutate and not mutated:
                    mutated = True
                    partials = list(folder.glob(f"{dst_name}.partial-*"))
                    assert len(partials) == 1
                    # Mutate byte 0 (already read in chunk 1) in-place and bump mtime so
                    # the running digest still matches src_digest while metadata changes.
                    partial = partials[0]
                    with partial.open("r+b") as tamper:
                        tamper.seek(0)
                        tamper.write(b"Z")
                        tamper.flush()
                    st = os.lstat(partial)
                    os.utime(partial, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

            def digest(self) -> bytes:
                return bytes(self._inner.digest())

        def intercept_sha256() -> Any:
            nonlocal hash_index
            hash_index += 1
            # 1st sha256 is _HashingWriter during copy; 2nd sha256 is the readback hash.
            return _MutatingHash(real_sha256(), mutate_on_first_chunk=(hash_index == 2))

        monkeypatch.setattr(permissions.hashlib, "sha256", intercept_sha256)

        with pytest.raises(OSError, match="changed during readback"):
            pinned._stage_rollback_copy(dst_name, dst_id)

    assert mutated is True
    assert list(folder.glob(f"{dst_name}.rollback-*")) == []


def test_stage_rollback_copy_windows_binds_copy_to_verified_source_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows no-hardlink fallback, `_stage_rollback_copy` must read from the exact verified
    read-only source handle (via `open_osfhandle`) rather than reopening `dst_name` by name."""
    import ctypes

    folder = tmp_path / "win_usb"
    folder.mkdir()
    dst_name = "napos-20260101-120000Z.db"
    dst_path = folder / dst_name
    original_bytes = b"verified-source-handle-bytes-" * 64
    swapped_bytes = b"ATTACKER-SWAPPED-SOURCE-BYTE-" * 64
    assert len(original_bytes) == len(swapped_bytes)
    orig_backing = tmp_path / "orig_backing.bin"
    orig_backing.write_bytes(original_bytes)
    dst_path.write_bytes(original_bytes)

    dir_final = r"\\?\E:\napos-backups"
    next_handle = 300
    handle_paths: dict[int, Path] = {}
    handle_fds: dict[int, int] = {}
    file_ids: dict[str, tuple[int, int, int]] = {dst_name: (9, 0, 500)}
    source_readonly_shares: list[int] = []
    osfhandle_calls: list[int] = []
    swapped_after_open = False

    class _FakeWinSourceKernel32:
        def __init__(self) -> None:
            def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
                nonlocal next_handle, swapped_after_open
                next_handle += 1
                p = Path(path)
                handle_paths[next_handle] = p
                if access == permissions._GENERIC_READ and p.name == dst_name:
                    source_readonly_shares.append(share)
                    # Bind the verified source handle to a separate backing descriptor with the
                    # original bytes so replacing dst_path works on Windows without WinError 5.
                    handle_fds[next_handle] = os.open(orig_backing, os.O_RDONLY | getattr(os, "O_BINARY", 0))
                    if not swapped_after_open:
                        swapped_after_open = True
                        tmp_swap = folder / "swapped.tmp"
                        tmp_swap.write_bytes(swapped_bytes)
                        os.replace(tmp_swap, p)
                if p != folder and p.name not in file_ids:
                    file_ids[p.name] = (9, 0, 600 + len(file_ids))
                return next_handle

            def get_file_type(handle: int) -> int:
                return permissions._FILE_TYPE_DISK

            def get_file_info(handle: int, info_ptr: Any) -> int:
                info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
                p = handle_paths[handle]
                if p == folder:
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_DIRECTORY
                    info.dwVolumeSerialNumber = 9
                    info.nFileIndexHigh = 0
                    info.nFileIndexLow = 101
                else:
                    vol, hi, lo = file_ids[p.name]
                    info.dwFileAttributes = permissions._FILE_ATTRIBUTE_NORMAL
                    info.dwVolumeSerialNumber = vol
                    info.nFileIndexHigh = hi
                    info.nFileIndexLow = lo
                    if p.exists():
                        st = os.lstat(p)
                        info.nFileSizeHigh = (st.st_size >> 32) & 0xFFFFFFFF
                        info.nFileSizeLow = st.st_size & 0xFFFFFFFF
                return 1

            def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
                p = handle_paths[handle]
                text = dir_final if p == folder else f"{dir_final}\\{p.name}"
                buf.value = text
                return len(text)

            def set_file_info(handle: int, info_class: int, buf: Any, size: int) -> int:
                return 1

            def close_handle(handle: int) -> int:
                fd = handle_fds.pop(handle, None)
                if fd is not None:
                    os.close(fd)
                return 1

            self.CreateFileW = create_file
            self.GetFileType = get_file_type
            self.GetFileInformationByHandle = get_file_info
            self.GetFinalPathNameByHandleW = get_final_path
            self.SetFileInformationByHandle = set_file_info
            self.CloseHandle = close_handle

    fake_k32 = _FakeWinSourceKernel32()
    pinned = object.__new__(permissions.PinnedDirectory)
    pinned.folder = folder
    pinned._fd = None
    pinned._win_handle = 101
    pinned._kernel32 = fake_k32
    pinned._posix_id = None
    pinned._win_id = (9, 0, 101)
    pinned._win_final = dir_final
    pinned._hardlinks_unsupported = True
    pinned._last_staged_hardlink_ctime_ns = None
    pinned._last_staged_rollback_metadata = None
    pinned._last_staged_rollback_is_hardlink = False
    pinned._last_readback_metadata = None

    def fake_open_osfhandle(handle: int, flags: int) -> int:
        osfhandle_calls.append(handle)
        return handle_fds.pop(handle)

    def fake_open_new_file(self: permissions.PinnedDirectory, name: str) -> tuple[int, permissions.FileIdentity]:
        path = self.folder / name
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        win_id = (9, 0, 700)
        file_ids[name] = win_id
        return fd, permissions.FileIdentity(windows=win_id)

    def fake_promote_exclusive(self: permissions.PinnedDirectory, src_name: str, dst: str) -> None:
        os.rename(self.folder / src_name, self.folder / dst)
        file_ids[dst] = file_ids.pop(src_name)

    real_path_open = Path.open
    reopened_dst_by_name = False

    def spy_path_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal reopened_dst_by_name
        if self == dst_path:
            reopened_dst_by_name = True
        return real_path_open(self, *args, **kwargs)

    monkeypatch.setattr(permissions, "_WINDOWS_OPEN_OSFHANDLE", fake_open_osfhandle)
    monkeypatch.setattr(permissions.PinnedDirectory, "open_new_file", fake_open_new_file)
    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", fake_promote_exclusive)
    monkeypatch.setattr(Path, "open", spy_path_open)

    rb_name, _rb_id = pinned._stage_rollback_copy(dst_name, permissions.FileIdentity(windows=(9, 0, 500)))

    assert source_readonly_shares == [permissions._FILE_SHARE_READ]
    assert len(osfhandle_calls) == 1
    assert reopened_dst_by_name is False
    # Even though dst_name was swapped on disk after handle open, the rollback copy received
    # the exact bytes from the verified source handle, not the swapped path.
    assert (folder / rb_name).read_bytes() == original_bytes
    assert dst_path.read_bytes() == swapped_bytes


@pytest.mark.skipif(os.name == "nt", reason="POSIX unlink_verified fail-closed without renameat2")
@pytest.mark.parametrize("mode", ["no_renameat2", "enotsup"])
def test_unlink_verified_posix_fails_closed_when_renameat2_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """When POSIX `renameat2(RENAME_NOREPLACE)` quarantine is unavailable, `unlink_verified()`
    must fail closed with `ENOTSUP` instead of falling back to name-based `unlink()`."""
    import ctypes

    folder = tmp_path / "usb"
    folder.mkdir()
    target_name = "napos-20260101-120000Z.db.rollback-deadbeef"
    target_path = folder / target_name
    payload = b"preserve-when-verified-unlink-unavailable"
    target_path.write_bytes(payload)

    if mode == "no_renameat2":
        monkeypatch.setattr(permissions, "_linux_renameat2", lambda: None)
    else:

        def fake_renameat2(*_args: Any) -> int:
            ctypes.set_errno(errno.ENOTSUP)
            return -1

        monkeypatch.setattr(permissions, "_linux_renameat2", lambda: fake_renameat2)

    with permissions.pin_directory(folder) as pinned:
        st = os.lstat(target_path)
        target_id = permissions.FileIdentity(posix=(st.st_dev, st.st_ino))
        with pytest.raises(OSError) as exc_info:
            pinned.unlink_verified(target_name, target_id)
        assert exc_info.value.errno == errno.ENOTSUP

    assert target_path.exists()
    assert target_path.read_bytes() == payload


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions-only chmod alters ctime")
@pytest.mark.parametrize(
    "mode",
    [
        "chmod_only_single_rollback",
        "chmod_only_with_older_rollback",
        "in_place_corruption_same_size_and_mtime",
    ],
)
def test_recover_rollbacks_post_sync_preserves_valid_backup_after_metadata_only_change(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """A POSIX metadata-only change (e.g. `chmod` altering `ctime`) after directory sync must not
    delete a valid restored backup, whereas same-size/same-mtime in-place byte corruption must
    still be caught by content revalidation and removed."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    destination.unlink()
    rb_newer = folder / f"{destination.name}.rollback-00000002"
    rb_newer.write_bytes(newer_bytes)
    os.utime(rb_newer, ns=(1_700_000_010_000_000_000, 1_700_000_010_000_000_000))

    rb_older: Path | None = None
    if mode != "chmod_only_single_rollback":
        rb_older = folder / f"{destination.name}.rollback-00000001"
        rb_older.write_bytes(older_bytes)
        os.utime(rb_older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

    real_promote = permissions.PinnedDirectory._promote_exclusive
    real_sync = permissions.PinnedDirectory.sync
    promoted = False
    mutated = False
    ctime_before_mutation: int | None = None

    def spy_promote(self: permissions.PinnedDirectory, src_name: str, dst_name: str) -> None:
        nonlocal promoted
        real_promote(self, src_name, dst_name)
        if dst_name == destination.name:
            promoted = True

    def spy_sync(self: permissions.PinnedDirectory) -> None:
        nonlocal mutated, ctime_before_mutation
        real_sync(self)
        if promoted and not mutated:
            mutated = True
            st_before = os.lstat(destination)
            ctime_before_mutation = st_before.st_ctime_ns
            if mode == "in_place_corruption_same_size_and_mtime":
                # Corrupt bytes in place while preserving size and mtime_ns (only ctime_ns changes).
                corrupt = bytearray(newer_bytes)
                corrupt[-32:] = bytes(b ^ 0xFF for b in corrupt[-32:])
                with destination.open("r+b") as handle:
                    handle.seek(0)
                    handle.write(corrupt)
                    handle.flush()
                os.utime(destination, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
            else:
                # Permissions-only change alters st_ctime_ns without touching backup bytes.
                new_mode = 0o640 if (stat.S_IMODE(st_before.st_mode) != 0o640) else 0o600
                os.chmod(destination, new_mode)
                # Ensure ctime_ns advances even on coarse-grained filesystems.
                if os.lstat(destination).st_ctime_ns == ctime_before_mutation:
                    time.sleep(0.01)
                    os.chmod(destination, 0o600 if new_mode == 0o640 else 0o640)

    monkeypatch.setattr(permissions.PinnedDirectory, "_promote_exclusive", spy_promote)
    monkeypatch.setattr(permissions.PinnedDirectory, "sync", spy_sync)

    database.recover_rollbacks(folder, re.escape(destination.name), key)

    assert promoted and mutated
    if mode == "in_place_corruption_same_size_and_mtime":
        assert not destination.exists()
        assert rb_older is not None and rb_older.exists()
        assert check_copy(rb_older, key)[1] == 1
    else:
        assert destination.exists()
        assert destination.read_bytes() == newer_bytes
        assert check_copy(destination, key)[1] == 2
        assert not rb_newer.exists()
        if rb_older is not None:
            assert not rb_older.exists()


@pytest.mark.skipif(os.name == "nt", reason="Linux renameat2 quarantine reconciliation")
@pytest.mark.parametrize(
    "mode",
    [
        "obsolete_rollback_reclaimed",
        "displaced_valid_target_recovered",
        "corrupt_quarantine_reclaimed",
        "quarantine_name_does_not_nest",
    ],
)
def test_unlink_verified_interrupted_quarantine_reconciles_on_next_run(
    till: Till, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Interrupted POSIX `unlink_verified()` quarantines preserve provenance (`{base}.napos-rm-*`)
    so subsequent `recover_rollbacks()` / `backups.snapshot()` runs safely reclaim obsolete or
    corrupt orphans and restore displaced valid backups without nesting quarantine suffixes."""
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    key = read_key(till.backups.till_folder / "till.key")

    sell(till, 1)
    backups.snapshot(till.backups.database, key, folder, START)
    destination = folder / backups.name_for(START)
    older_bytes = destination.read_bytes()

    sell(till, 2)
    database.backup(till.backups.database, destination, key, replace=True)
    newer_bytes = destination.read_bytes()
    assert check_copy(destination, key)[1] == 2

    class _SimulatedCrash(RuntimeError):
        pass

    def simulate_crash_after_quarantine(entry_name: str) -> list[Path]:
        real_unlink = permissions.PinnedDirectory.unlink

        def crashing_unlink(
            self: permissions.PinnedDirectory, name: str, *, missing_ok: bool = False, verify: bool = True
        ) -> None:
            if ".napos-rm-" in name:
                raise _SimulatedCrash("simulated power loss after renameat2 quarantine")
            real_unlink(self, name, missing_ok=missing_ok, verify=verify)

        monkeypatch.setattr(permissions.PinnedDirectory, "unlink", crashing_unlink)
        try:
            with permissions.pin_directory(folder) as pinned:
                st = pinned.lstat(entry_name)
                entry_id = permissions.FileIdentity(posix=(st.st_dev, st.st_ino))
                with pytest.raises(_SimulatedCrash):
                    pinned.unlink_verified(entry_name, entry_id)
        finally:
            monkeypatch.setattr(permissions.PinnedDirectory, "unlink", real_unlink)
        return sorted(folder.glob("*.napos-rm-*"))

    if mode == "obsolete_rollback_reclaimed":
        rb = folder / f"{destination.name}.rollback-11111111"
        rb.write_bytes(older_bytes)
        os.utime(rb, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        quarantined = simulate_crash_after_quarantine(rb.name)
        assert len(quarantined) == 1
        assert quarantined[0].name.startswith(f"{rb.name}.napos-rm-")
        assert not rb.exists()

        # Next snapshot reconciles and reclaims the interrupted quarantine.
        backups.snapshot(till.backups.database, key, folder, START + backups.SNAPSHOT_EVERY)
        assert list(folder.glob("*.napos-rm-*")) == []
        assert list(folder.glob(".napos-rm-*")) == []
        assert destination.exists()
        assert check_copy(destination, key)[1] == 2

    elif mode == "displaced_valid_target_recovered":
        quarantined = simulate_crash_after_quarantine(destination.name)
        assert len(quarantined) == 1
        assert quarantined[0].name.startswith(f"{destination.name}.napos-rm-")
        assert not destination.exists()

        # Next recovery run recognizes provenance, verifies content, and restores the valid backup.
        database.recover_rollbacks(folder, backups._NAME.pattern, key)
        assert list(folder.glob("*.napos-rm-*")) == []
        assert destination.exists()
        assert destination.read_bytes() == newer_bytes
        assert check_copy(destination, key)[1] == 2

    elif mode == "corrupt_quarantine_reclaimed":
        corrupt = bytearray(older_bytes)
        corrupt[-32:] = bytes(b ^ 0xFF for b in corrupt[-32:])
        rb = folder / f"{destination.name}.rollback-22222222"
        rb.write_bytes(bytes(corrupt))
        quarantined = simulate_crash_after_quarantine(rb.name)
        assert len(quarantined) == 1
        assert quarantined[0].name.startswith(f"{rb.name}.napos-rm-")

        database.recover_rollbacks(folder, backups._NAME.pattern, key)
        assert list(folder.glob("*.napos-rm-*")) == []
        assert destination.exists()
        assert check_copy(destination, key)[1] == 2

    else:
        existing_q = folder / f"{destination.name}.rollback-33333333.napos-rm-aaaa1111"
        existing_q.write_bytes(older_bytes)
        os.utime(existing_q, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        quarantined = simulate_crash_after_quarantine(existing_q.name)
        assert len(quarantined) == 1
        assert quarantined[0].name.count(".napos-rm-") == 1
        assert quarantined[0].name.startswith(f"{destination.name}.rollback-33333333.napos-rm-")

        database.recover_rollbacks(folder, backups._NAME.pattern, key)
        assert list(folder.glob("*.napos-rm-*")) == []
        assert destination.exists()
        assert check_copy(destination, key)[1] == 2
