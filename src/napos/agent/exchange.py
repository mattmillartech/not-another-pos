"""The only filesystem surface shared with the connector."""

from __future__ import annotations

import errno
import json
import os
import stat
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from .protocol import MAX_CATALOG_BYTES, MAX_PENDING, MAX_PROPOSAL, Proposal, ProposalSummary

type Stamp = tuple[int, int, int, int, int]
type CachedProposals = dict[Path, tuple[Stamp, Proposal]]
type CachedSummaries = dict[Path, tuple[Stamp, ProposalSummary]]

CATALOG = "catalog.json"
ACCESS = "access.json"
REQUEST = "request.json"
RESULTS = "results.json"
LOCK = "exchange.lock"
CONTROL_FILES = (ACCESS, CATALOG, REQUEST, RESULTS)
FILE_MODE = 0o640  # read access for a provisioned shared group
LOCK_MODE = 0o660  # the shared group must be able to lock
PRIVATE_DIR = 0o700  # default when no cross-account access was provisioned
WINDOWS_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
# The longest the till waits for another process when it closes. The Windows C runtime
# gives its own waiting lock the same bound (_locking with _LK_LOCK: ten attempts, one
# second apart), far longer than one connector call needs to read or write its files.
LOCK_WAIT = 10.0
LOCK_RETRY = 0.05  # seconds between attempts


class ExchangeBusy(ValueError):
    """Another process holds the lock."""


def _directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & WINDOWS_REPARSE:
        raise ValueError("Exchange directories must be real directories.")


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    def _open_regular(path: Path, writable: bool) -> int:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        create.restype = wintypes.HANDLE
        read_access, write_access = 0x80000000, 0x40000000  # GENERIC_READ, GENERIC_WRITE
        share_all = 7  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
        open_existing = 3  # OPEN_EXISTING
        no_reparse = 0x00200000  # FILE_FLAG_OPEN_REPARSE_POINT
        handle = create(
            str(path),
            read_access | (write_access if writable else 0),
            share_all,
            None,
            open_existing,
            no_reparse,
            None,
        )
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        close = kernel.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        info = kernel.GetFileInformationByHandleEx
        info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        attrs = (wintypes.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
        tag_info = 9  # FileAttributeTagInfo
        try:
            if not info(handle, tag_info, ctypes.byref(attrs), ctypes.sizeof(attrs)):
                raise ctypes.WinError(ctypes.get_last_error())
            if attrs[0] & WINDOWS_REPARSE:
                raise ValueError("Exchange files cannot be reparse points.")
            return msvcrt.open_osfhandle(
                handle, os.O_BINARY | os.O_NOINHERIT | (os.O_RDWR if writable else os.O_RDONLY)
            )
        except BaseException:
            close(handle)
            raise

    _BUSY = (errno.EACCES, errno.EDEADLK)  # another process holds the lock

    def _try_lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _open_regular(path: Path, writable: bool) -> int:
        return os.open(path, (os.O_RDWR if writable else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK)

    _BUSY = (errno.EAGAIN, errno.EWOULDBLOCK)  # another process holds the lock

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _lock(fd: int, wait: float) -> None:
    """Take the lock, trying for at most `wait` seconds."""
    deadline = time.monotonic() + wait
    while True:
        try:
            _try_lock(fd)
            return
        except OSError as error:
            if error.errno not in _BUSY or time.monotonic() >= deadline:
                raise
        time.sleep(LOCK_RETRY)


def _check_file(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Exchange files must be regular files with one link.")
    return info


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field.")
    return result


def _invalid_constant(value: str) -> object:
    raise ValueError(f"Invalid JSON constant: {value}")


def _stamp(info: os.stat_result, *, listed: bool = False) -> Stamp:
    # For a file it may not open, Windows answers lstat from the directory listing, which has
    # no link count. That is not a planted link: opening the file then says what is wrong.
    links = (0, 1) if listed else (1,)
    attributes = getattr(info, "st_file_attributes", 0)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink not in links or attributes & WINDOWS_REPARSE:
        raise ValueError("Exchange files must be regular files with one link.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_json(path: Path, limit: int) -> object:
    data, _ = _read_json(path, limit)
    return data


def _read_json(path: Path, limit: int) -> tuple[object, Stamp]:
    fd = _open_regular(path, False)
    try:
        # Before fdopen: it refuses a directory and leaves the descriptor open.
        stamp = _stamp(os.fstat(fd))
        stream = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        if stamp[2] > limit:
            raise ValueError("Exchange record is too large.")
        data = stream.read(limit + 1)
        if stamp != _stamp(os.fstat(stream.fileno())):
            raise ValueError("Exchange record changed while it was read.")
    if len(data) > limit:
        raise ValueError("Exchange record is too large.")
    try:
        return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant), stamp
    except (ValueError, RecursionError) as error:
        raise ValueError("Malformed exchange record.") from error


def write_json(path: Path, data: object, limit: int) -> None:
    encoded = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")
    if len(encoded) > limit:
        raise ValueError("Exchange record is too large.")
    temp = _staging(path)
    _remove(temp)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(temp, flags, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as stream:
            if sys.platform != "win32":
                os.fchmod(stream.fileno(), FILE_MODE)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _staging(path: Path) -> Path:
    return path.with_name(f".{path.name}.writing")


def _unlink(path: Path) -> None:
    # A directory planted at a slot is never traversed or removed.
    if not stat.S_ISDIR(path.lstat().st_mode):
        path.unlink()


def _remove(path: Path) -> None:
    with suppress(FileNotFoundError):
        _unlink(path)


class Exchange:
    def __init__(self, folder: Path) -> None:
        # A system may put a link above the folder (a moved home or data directory), so those
        # are followed once, here. The folder itself and everything in it must not be a link.
        path = Path(os.path.abspath(folder))
        try:
            parent = path.parent.resolve()
        except (OSError, RuntimeError):  # before Python 3.13 a loop of links raises here
            parent = path.parent  # left as it is, for _parents() to refuse
        self.folder = parent / path.name
        self.inbox = self.folder / "inbox"

    def _parents(self) -> None:
        # Administrators must keep ancestors outside the agent's write permissions.
        for directory in reversed(self.folder.parents):
            _directory(directory)

    def initialise(self) -> None:
        self._parents()
        self.folder.mkdir(mode=PRIVATE_DIR, exist_ok=True)
        _directory(self.folder)
        if not self.initialised() and any(
            path.exists() or path.is_symlink() for path in (self.folder / name for name in CONTROL_FILES)
        ):
            raise ValueError("Choose a dedicated exchange directory. Existing files would be overwritten.")
        self.inbox.mkdir(mode=PRIVATE_DIR, exist_ok=True)
        _directory(self.inbox)
        try:
            fd = os.open(self.folder / LOCK, os.O_CREAT | os.O_EXCL | os.O_RDWR, LOCK_MODE)
        except FileExistsError:
            return
        with os.fdopen(fd, "wb") as stream:
            if sys.platform != "win32":
                os.fchmod(stream.fileno(), LOCK_MODE)
            stream.write(b"\0")

    def initialised(self) -> bool:
        try:
            self._parents()
            _directory(self.folder)
            info = (self.folder / LOCK).lstat()
        except FileNotFoundError:
            return False
        _stamp(info, listed=True)
        return True

    def active(self) -> bool:
        self._parents()
        try:
            _directory(self.folder)
            _stamp((self.folder / ACCESS).lstat(), listed=True)
        except FileNotFoundError:
            return False
        return True

    @contextmanager
    def locked(self, *, inbox: bool = True, wait: float = 0) -> Iterator[None]:
        self._parents()
        _directory(self.folder)
        if inbox:
            _directory(self.inbox)
        fd = _open_regular(self.folder / LOCK, True)
        try:
            _check_file(fd)
            try:
                _lock(fd, wait)
            except OSError as error:
                if error.errno not in _BUSY:
                    raise
                raise ExchangeBusy("The exchange is busy. Try again.") from error
            yield
        finally:
            os.close(fd)

    def read(self, name: str) -> object:
        return read_json(self.folder / name, MAX_CATALOG_BYTES)

    def write(self, name: str, value: object) -> None:
        write_json(self.folder / name, value, MAX_CATALOG_BYTES)

    def revoke(self) -> None:
        """Stop new tool calls even when an in-flight call still holds the lock."""
        self._parents()
        _directory(self.folder)
        (self.folder / ACCESS).unlink(missing_ok=True)

    def clear(self) -> None:
        for name in CONTROL_FILES:
            path = self.folder / name
            path.unlink(missing_ok=True)
            _remove(_staging(path))
        _directory(self.inbox)
        for path in self.slots():
            _remove(path)
            _remove(_staging(path))

    def slots(self) -> Iterator[Path]:
        for slot in range(MAX_PENDING):
            yield self.inbox / f"proposal-{slot}.json"

    def _scan_pending[T: (Proposal, ProposalSummary)](
        self,
        epoch: str,
        parse: Callable[[object], T],
        *,
        cache: dict[Path, tuple[Stamp, T]] | None = None,
        problems: list[str] | None = None,
        remove_invalid: bool = False,
    ) -> dict[Path, T]:
        proposals: dict[Path, T] = {}
        seen: set[str] = set()
        for path in self.slots():
            invalid = False
            try:
                # Anything planted that is not a plain file fails here, without being opened.
                current = _stamp(path.lstat(), listed=True)
                cached = cache.get(path) if cache is not None else None
                if cached and current == cached[0]:
                    item = cached[1]
                else:
                    raw, stamp = _read_json(path, MAX_PROPOSAL)
                    item = parse(raw)
                    if cache is not None:
                        cache[path] = stamp, item
                if item.epoch != epoch or item.id in seen:
                    raise ValueError("Expired or duplicate proposal.")
            except FileNotFoundError:
                pass
            except ValueError:
                invalid = True
            except OSError as error:
                if error.errno == errno.ELOOP:  # replaced by a link after the check
                    invalid = True
                elif problems is not None:
                    problems.append(f"A proposal could not be read: {error.strerror}.")
            else:
                seen.add(item.id)
                proposals[path] = item
                continue
            if cache is not None:
                cache.pop(path, None)
            if remove_invalid and invalid:
                try:
                    _remove(path)
                except OSError as error:
                    if problems is not None:
                        problems.append(f"A proposal could not be removed: {error.strerror}.")
        return proposals

    def pending(
        self, epoch: str, *, cache: CachedProposals | None = None, problems: list[str] | None = None
    ) -> dict[Path, Proposal]:
        """Read the fixed slots. The optional display cache is never used for decisions.

        With a cache, invalid entries are removed. A file the system will not let us read
        stays where it is, and why is added to `problems`.
        """
        return self._scan_pending(
            epoch, Proposal.parse, cache=cache, problems=problems, remove_invalid=cache is not None
        )

    def pending_summaries(self, epoch: str, *, cache: CachedSummaries | None = None) -> dict[Path, ProposalSummary]:
        """Read lightweight proposal metadata without decoding images or removing invalid slots."""
        return self._scan_pending(epoch, Proposal.parse_summary, cache=cache, remove_invalid=False)

    def submit(self, proposal: Proposal) -> tuple[Path, Stamp]:
        for path in self.slots():
            try:
                path.lstat()
            except FileNotFoundError:
                write_json(path, proposal.json(), MAX_PROPOSAL)
                return path, _stamp(path.lstat(), listed=True)
        raise ValueError("The queue is full. Ask the till administrator to review it.")
