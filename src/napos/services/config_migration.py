"""Authenticated admin-only configuration export, preview/diff, and atomic import.

Distinct from full encrypted database backup/restore: exports and imports only
portable merchant/profile configuration, strictly excluding transactions, stock
movements, audit history, live balances, staff accounts/passcodes, keys,
certificates, and permission grants.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import logging
import os
import stat
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..data.database import transaction
from ..data.keys import sync_folder
from ..data.permissions import is_link, try_to_restrict
from ..data.reports import ReportStore
from ..data.store import Store
from ..devices.receipt_logo import dither_logo_for_receipt
from ..domain.branding import resolve_theme
from ..domain.config_bundle import (
    CONFIG_FILE_SUFFIX,
    CONFIG_SCHEMA,
    CONFIG_SCHEMA_VERSION,
    MAX_CONFIG_BUNDLE_BYTES,
    ConfigDiffItem,
    ConfigImportPreview,
    ConfigImportResult,
    ConfigValidationError,
    DevicePreferencesConfig,
    HardwareBindingsConfig,
    PreferencesConfig,
    ProfileConfigBundle,
    ReportLayoutConfig,
    parse_config_bundle,
    serialize_config_bundle,
)
from ..domain.devices import DeviceSettings
from ..domain.methods import MAX_ACTIVE, OtherMethod
from ..domain.money import cash_step_label, currency_spec, money, set_active_currency
from ..domain.tax import TaxSettings
from .till import SaveFailed, Till, writing

_EXPORT_STAMP = "%Y%m%d-%H%M%SZ"
_READ_CHUNK_BYTES = 64 * 1024
_FILE_ATTRIBUTE_REPARSE_POINT = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400))
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_RENAMEAT2_UNSUPPORTED_ERRNOS = frozenset({errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP})
_UNSUPPORTED_ATOMIC_PUBLISH_ERRNOS = frozenset(
    {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK}
)
_RENAMEAT2_FN: Any | None = None
_RENAMEAT2_LOADED = False
_UNSAFE_EXPORT_SUFFIXES = frozenset(
    {".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".wal", ".shm", ".key", ".pem", ".crt"}
)
_LOGO_MIRROR_PENDING_WARNING = (
    "Configuration committed to the database, but syncing the local logo file failed (mirror pending). "
    "Fix folder permissions and retry import or restart the till to sync the logo."
)


class AdminRequiredError(PermissionError):
    """Raised when an unauthenticated or non-admin caller invokes configuration migration."""


@dataclass(frozen=True)
class BundleFileFingerprint:
    """Integrity metadata for a selected bundle file on disk between preview and apply."""

    sha256: str
    size: int
    mtime_ns: int


def _safe_os_reason(error: OSError) -> str:
    """Return a user-safe I/O error reason without leaking host-specific file paths."""
    return error.strerror or "I/O error"


def require_admin(store: Store, actor: str) -> str:
    """Verify `actor` is an active administrator on `store`, returning the canonical admin name."""
    cleaned = actor.strip() if isinstance(actor, str) else ""
    if not cleaned:
        raise AdminRequiredError("An authenticated administrator session is required for configuration export/import.")
    for person in store.people():
        if person.name == cleaned and person.admin and person.active:
            return person.name
    raise AdminRequiredError("Only an active administrator may export or import configuration.")


def validate_embedded_assets(bundle: ProfileConfigBundle) -> None:
    """Validate any embedded binary assets (such as the merchant PNG logo) beyond header checks."""
    if bundle.branding.logo_png and dither_logo_for_receipt(bundle.branding.logo_png) is None:
        raise ConfigValidationError(
            "Embedded merchant logo PNG is corrupt, unsupported, or exceeds allowed dimensions."
        )


def default_export_filename(when: datetime | None = None, *, collision_index: int = 0) -> str:
    stamp = (when or datetime.now(UTC)).astimezone(UTC).strftime(_EXPORT_STAMP)
    suffix = f"-{collision_index}" if collision_index > 0 else ""
    return f"napos-config-{stamp}{suffix}{CONFIG_FILE_SUFFIX}"


def _is_reparse_or_link(path: Path, info: os.stat_result | None = None) -> bool:
    """Return True when `path` is a symlink, junction, or Windows reparse point."""
    if is_link(path):
        return True
    attrs = int(getattr(info, "st_file_attributes", 0)) if info is not None else 0
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _validate_explicit_export_target(target: Path) -> None:
    """Ensure an explicit export file path cannot replace a database or unrelated file."""
    lowered_name = target.name.casefold()
    lowered_suffix = target.suffix.casefold()
    if lowered_suffix in _UNSAFE_EXPORT_SUFFIXES or any(lowered_name.endswith(ext) for ext in _UNSAFE_EXPORT_SUFFIXES):
        raise ValueError("Configuration export file path cannot target a database, key, or certificate file.")
    if not lowered_name.endswith(".json"):
        raise ValueError("Configuration export file path must end with .json.")


def _resolve_export_destination(destination: Path) -> tuple[Path, Path | None]:
    """Validate `destination` without touching or creating any file at the target path.

    Returns `(folder, explicit_target)` where `explicit_target` is `None` for a folder destination.
    """
    if _is_reparse_or_link(destination):
        raise ValueError("Configuration export destination cannot be a symbolic link or junction.")
    if destination.is_dir():
        return destination, None

    target = destination
    _validate_explicit_export_target(target)
    if _is_reparse_or_link(target) or _is_reparse_or_link(target.parent):
        raise ValueError("Configuration export target cannot be a symbolic link or junction.")
    if not target.parent.is_dir():
        raise FileNotFoundError("Export folder does not exist.")
    return target.parent, target


def _get_linux_renameat2() -> Any | None:
    """Resolve glibc/libc `renameat2` on Linux, returning None if unavailable."""
    global _RENAMEAT2_FN, _RENAMEAT2_LOADED
    if not _RENAMEAT2_LOADED:
        _RENAMEAT2_LOADED = True
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            fn = getattr(libc, "renameat2", None)
        except OSError:
            fn = None
        if fn is not None:
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            fn.restype = ctypes.c_int
            _RENAMEAT2_FN = fn
    return _RENAMEAT2_FN


@dataclass(frozen=True)
class _StagedExportFile:
    """Identity metadata `(st_dev, st_ino)` for an exclusively created temporary export file."""

    path: Path
    st_dev: int
    st_ino: int
    size: int


def _path_matches_staged_identity(
    path: Path,
    staged: _StagedExportFile,
    *,
    require_exact_size: bool,
) -> bool:
    """Return True iff `path` is a regular non-link file matching `staged`'s `(st_dev, st_ino)`.

    Fails closed (returns False) whenever file identity cannot be determined (`st_ino == 0`),
    the path is a symlink/junction/reparse point or non-regular file, or `(st_dev, st_ino)`
    does not match the owned staged file created by `_stage_export_file`.
    """
    if staged.st_ino == 0:
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    if _is_reparse_or_link(path, info) or not stat.S_ISREG(info.st_mode):
        return False
    if info.st_ino == 0:
        return False
    if require_exact_size and info.st_size != staged.size:
        return False
    return (info.st_dev, info.st_ino) == (staged.st_dev, staged.st_ino)


def _ensure_staged_file_identity(staged: _StagedExportFile) -> None:
    """Fail closed if the staged temp pathname no longer refers to our owned staged file."""
    if not _path_matches_staged_identity(staged.path, staged, require_exact_size=True):
        raise OSError(errno.EIO, "staged export file changed unexpectedly before publication")


def _verify_published_target(target: Path, staged: _StagedExportFile) -> None:
    """Fail closed if `target` does not refer to our published staged file's `(st_dev, st_ino)`."""
    if not _path_matches_staged_identity(target, staged, require_exact_size=True):
        raise OSError(errno.EIO, "published export target changed unexpectedly")


def _cleanup_owned_staged_file(staged: _StagedExportFile) -> None:
    """Unlink `staged.path` only if `lstat` confirms it still matches our owned `(st_dev, st_ino)`.

    Note: standard unprivileged POSIX/Windows APIs do not provide an atomic
    unlink-if-inode-matches syscall, so cleanup relies on bounded `lstat` identity
    verification immediately prior to `unlink`.
    """
    if staged.st_ino == 0:
        logging.getLogger(__name__).warning(
            "Skipping cleanup of staged configuration export path because file identity could not be verified."
        )
        return
    try:
        info = staged.path.lstat()
    except FileNotFoundError:
        return
    except OSError as error:
        logging.getLogger(__name__).warning(
            "Could not stat staged configuration export temp file before cleanup (%s, errno=%s): %s",
            type(error).__name__,
            error.errno,
            error,
        )
        return
    if not _path_matches_staged_identity(staged.path, staged, require_exact_size=False):
        logging.getLogger(__name__).warning(
            "Skipping cleanup of staged configuration export path because file identity changed (dev=%s, ino=%s).",
            info.st_dev,
            info.st_ino,
        )
        return
    try:
        staged.path.unlink(missing_ok=True)
    except OSError as error:
        logging.getLogger(__name__).warning(
            "Could not remove staged configuration export temp file (%s, errno=%s): %s",
            type(error).__name__,
            error.errno,
            error,
        )


def _link_and_unlink_noreplace(staged: _StagedExportFile, target: Path) -> None:
    """Atomically publish `staged` to `target` via hard-link + identity-checked unlink without clobbering `target`."""
    _ensure_staged_file_identity(staged)
    try:
        os.link(staged.path, target)
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno in _UNSUPPORTED_ATOMIC_PUBLISH_ERRNOS:
            raise OSError(
                errno.EOPNOTSUPP,
                "Destination filesystem does not support atomic non-overwriting file publication",
            ) from error
        raise
    _cleanup_owned_staged_file(staged)


def _publish_staged_file(staged: _StagedExportFile, target: Path) -> None:
    """Atomically publish `staged` to `target` without overwriting or deleting any existing file at `target`."""
    _ensure_staged_file_identity(staged)
    if sys.platform == "win32":
        # On Windows, os.rename calls MoveFileExW(src, dst, 0) without MOVEFILE_REPLACE_EXISTING,
        # failing atomically with FileExistsError if target already exists.
        os.rename(staged.path, target)
        return
    if sys.platform == "linux":
        renameat2 = _get_linux_renameat2()
        if renameat2 is not None:
            ctypes.set_errno(0)
            rc = int(renameat2(_AT_FDCWD, os.fsencode(staged.path), _AT_FDCWD, os.fsencode(target), _RENAME_NOREPLACE))
            if rc == 0:
                return
            err = ctypes.get_errno()
            if err == errno.EEXIST:
                raise FileExistsError(err, os.strerror(err))
            if err not in _RENAMEAT2_UNSUPPORTED_ERRNOS:
                raise OSError(err, os.strerror(err))
    _link_and_unlink_noreplace(staged, target)


def _stage_export_file(folder: Path, content: bytes) -> _StagedExportFile:
    """Create, restrict, write, and fsync an exclusively owned temporary export file in `folder`.

    Captures `(st_dev, st_ino)` via `os.fstat(fd)` at creation and fails closed if the
    destination filesystem does not provide verifiable file identity (`st_ino == 0`).
    """
    staged = folder / f".napos-config-{uuid4().hex[:12]}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | int(getattr(os, "O_BINARY", 0))
    fd = os.open(staged, flags, 0o600)
    staged_ref: _StagedExportFile | None = None
    try:
        with os.fdopen(fd, "wb") as handle:
            initial_stat = os.fstat(handle.fileno())
            staged_ref = _StagedExportFile(
                path=staged,
                st_dev=initial_stat.st_dev,
                st_ino=initial_stat.st_ino,
                size=0,
            )
            if initial_stat.st_ino == 0:
                raise OSError(errno.EIO, "unable to verify staged export file identity on destination filesystem")
            fchmod = getattr(os, "fchmod", None)
            if os.name != "nt" and callable(fchmod):
                try:
                    fchmod(handle.fileno(), 0o600)
                except OSError as error:
                    logging.getLogger(__name__).warning("could not restrict permissions on %s: %s", staged, error)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            final_stat = os.fstat(handle.fileno())
            if final_stat.st_ino == 0 or (final_stat.st_dev, final_stat.st_ino) != (
                initial_stat.st_dev,
                initial_stat.st_ino,
            ):
                raise OSError(errno.EIO, "unable to verify staged export file identity on destination filesystem")
            staged_ref = _StagedExportFile(
                path=staged,
                st_dev=final_stat.st_dev,
                st_ino=final_stat.st_ino,
                size=len(content),
            )
        if os.name == "nt":
            _ensure_staged_file_identity(staged_ref)
            try_to_restrict(staged)
            _ensure_staged_file_identity(staged_ref)
    except BaseException:
        if staged_ref is not None:
            _cleanup_owned_staged_file(staged_ref)
        raise
    return staged_ref


def _sanitize_export_os_error(error: OSError) -> OSError:
    """Log raw OS export failure locally and return a user-safe OSError without host OS paths."""
    logging.getLogger(__name__).warning(
        "Configuration export failed (%s, errno=%s): %s",
        type(error).__name__,
        error.errno,
        error,
    )
    if isinstance(error, PermissionError):
        return PermissionError(f"Could not save configuration file: {_safe_os_reason(error)}.")
    if isinstance(error, FileNotFoundError):
        return FileNotFoundError("Export folder does not exist.")
    if isinstance(error, FileExistsError):
        return FileExistsError("Export file already exists and will not be overwritten.")
    if error.errno in _UNSUPPORTED_ATOMIC_PUBLISH_ERRNOS:
        return OSError(
            "Could not save configuration file: destination filesystem does not support atomic non-overwriting export."
        )
    return OSError(f"Could not save configuration file: {_safe_os_reason(error)}.")


def build_config_bundle(store: Store, *, exported_at: str | None = None) -> ProfileConfigBundle:
    """Build a portable ProfileConfigBundle from all supported configurable settings in `store`."""
    shop = store.shop_profile()
    branding = store.branding()
    weigh = store.weigh_settings()
    devices = store.device_settings()
    tax = store.tax_settings()
    methods = tuple(store.methods())
    layouts = tuple(
        ReportLayoutConfig(
            name=layout.name,
            report=layout.report,
            group=layout.group,
            columns=tuple(layout.columns),
            period=layout.period,
            first_day=layout.first.isoformat() if layout.first else "",
            last_day=layout.last.isoformat() if layout.last else "",
        )
        for layout in ReportStore(store).layouts()
    )
    preferences = PreferencesConfig(
        manual_weight_admin=weigh.manual_weight_admin,
        manual_tare_admin=weigh.manual_tare_admin,
        weigh_unit=weigh.unit,
        custom_amount_passcode=store.custom_amount_passcode(),
        drawer_passcode=store.drawer_passcode(),
        staff_discount_limit=store.staff_discount_limit(),
        invoice_default_terms=store.invoice_default_terms(),
        clerk_payout_limit=int(store.setting("payouts.clerk_limit") or 0),
        clerk_daily_limit=int(store.setting("payouts.clerk_daily") or 0),
    )
    device_preferences = DevicePreferencesConfig(
        paper_columns=devices.columns,
        scale_baud=devices.scale_baud,
    )
    hardware_bindings = HardwareBindingsConfig(
        printer=devices.printer,
        drawer=devices.drawer,
        scale_port=devices.scale_port,
    )
    stamp = exported_at or datetime.now(UTC).isoformat(timespec="seconds")
    return ProfileConfigBundle(
        schema=CONFIG_SCHEMA,
        schema_version=CONFIG_SCHEMA_VERSION,
        exported_at=stamp,
        shop=shop,
        currency_precision=currency_spec(shop.currency_code).decimals,
        branding=branding,
        preferences=preferences,
        device_preferences=device_preferences,
        hardware_bindings=hardware_bindings,
        tax=tax,
        payment_methods=methods,
        report_layouts=layouts,
    )


def write_config_bundle(bundle: ProfileConfigBundle, destination: Path) -> Path:
    """Write a serialized configuration bundle atomically without overwriting existing files."""
    validate_embedded_assets(bundle)
    content = serialize_config_bundle(bundle).encode("utf-8")
    if len(content) > MAX_CONFIG_BUNDLE_BYTES:
        raise ConfigValidationError("Serialized configuration bundle exceeds maximum allowed size.")

    staged: _StagedExportFile | None = None
    published = False
    target: Path | None = None
    try:
        folder, explicit_target = _resolve_export_destination(destination)
        staged = _stage_export_file(folder, content)

        if explicit_target is not None:
            if _is_reparse_or_link(explicit_target):
                raise ValueError("Configuration export target cannot be a symbolic link or junction.")
            _ensure_staged_file_identity(staged)
            try:
                _publish_staged_file(staged, explicit_target)
            except FileExistsError as error:
                raise FileExistsError(
                    f"Export file already exists and will not be overwritten: {explicit_target.name}"
                ) from error
            target = explicit_target
            published = True
        else:
            now = datetime.now(UTC)
            for index in range(1000):
                candidate = folder / default_export_filename(now, collision_index=0 if index == 0 else index + 1)
                _ensure_staged_file_identity(staged)
                try:
                    _publish_staged_file(staged, candidate)
                except FileExistsError:
                    continue
                target = candidate
                published = True
                break
            if not published:
                for _ in range(16):
                    fallback = (
                        folder / f"napos-config-{now.strftime(_EXPORT_STAMP)}-{uuid4().hex[:8]}{CONFIG_FILE_SUFFIX}"
                    )
                    _ensure_staged_file_identity(staged)
                    try:
                        _publish_staged_file(staged, fallback)
                    except FileExistsError:
                        continue
                    target = fallback
                    published = True
                    break
            if not published or target is None:
                raise FileExistsError("Could not allocate a unique export filename without overwriting existing files.")

        _verify_published_target(target, staged)
        sync_folder(folder)
        return target
    except BaseException as error:
        if staged is not None and not published:
            _cleanup_owned_staged_file(staged)
        if isinstance(error, OSError):
            if (
                isinstance(error, (FileExistsError, FileNotFoundError))
                and error.errno is None
                and error.filename is None
                and error.filename2 is None
            ):
                raise
            raise _sanitize_export_os_error(error) from error
        raise


def export_config(
    till: Till,
    *,
    actor: str,
    destination: Path | None = None,
    exported_at: str | None = None,
) -> tuple[ProfileConfigBundle, Path | None]:
    """Export merchant/profile configuration as an authenticated admin.

    Never touches hardware, never triggers print or payment actions, and never
    includes transactions, stock, audit history, passcodes, keys, or secrets.
    """
    require_admin(till.store, actor)
    bundle = build_config_bundle(till.store, exported_at=exported_at)
    validate_embedded_assets(bundle)
    written = write_config_bundle(bundle, destination) if destination is not None else None
    return bundle, written


def _read_bounded_regular_file_with_stat(path: Path, max_bytes: int) -> tuple[bytes, os.stat_result]:
    """Securely open a regular non-link file and read at most `max_bytes + 1` bytes with its fstat info."""
    if is_link(path):
        raise ConfigValidationError("Configuration bundle cannot be a symbolic link or junction.")
    try:
        lstat_info = path.lstat()
    except OSError as error:
        raise ConfigValidationError(f"Could not read configuration file: {_safe_os_reason(error)}.") from error
    if _is_reparse_or_link(path, lstat_info):
        raise ConfigValidationError("Configuration bundle cannot be a symbolic link or junction.")
    if not stat.S_ISREG(lstat_info.st_mode):
        raise ConfigValidationError("Select a regular configuration bundle file.")
    if path.suffix.casefold() == ".db":
        raise ConfigValidationError(
            "This looks like a till database or backup (.db), not a configuration bundle. "
            "Use --restore for full encrypted backups."
        )
    if lstat_info.st_size > max_bytes:
        raise ConfigValidationError(f"Configuration bundle exceeds maximum size ({max_bytes // (1024 * 1024)} MiB).")

    nofollow_flag = int(getattr(os, "O_NOFOLLOW", 0))
    flags = os.O_RDONLY | int(getattr(os, "O_BINARY", 0)) | nofollow_flag | int(getattr(os, "O_NONBLOCK", 0))
    try:
        fd = os.open(path, flags)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ConfigValidationError("Configuration bundle cannot be a symbolic link or junction.") from error
        raise ConfigValidationError(f"Could not read configuration file: {_safe_os_reason(error)}.") from error

    try:
        with os.fdopen(fd, "rb") as handle:
            fd_info = os.fstat(handle.fileno())
            if not stat.S_ISREG(fd_info.st_mode):
                raise ConfigValidationError("Select a regular configuration bundle file.")
            if nofollow_flag == 0:
                try:
                    post_info = path.lstat()
                except OSError as error:
                    raise ConfigValidationError(
                        f"Could not verify configuration file: {_safe_os_reason(error)}."
                    ) from error
                if _is_reparse_or_link(path, post_info) or not stat.S_ISREG(post_info.st_mode):
                    raise ConfigValidationError("Configuration bundle cannot be a symbolic link or junction.")
                if (
                    post_info.st_ino != 0
                    and fd_info.st_ino != 0
                    and (post_info.st_ino, post_info.st_dev) != (fd_info.st_ino, fd_info.st_dev)
                ):
                    raise ConfigValidationError("Configuration bundle file changed while opening.")
            if (
                lstat_info.st_ino != 0
                and fd_info.st_ino != 0
                and (fd_info.st_ino, fd_info.st_dev) != (lstat_info.st_ino, lstat_info.st_dev)
            ):
                raise ConfigValidationError("Configuration bundle file changed while opening.")
            if fd_info.st_size > max_bytes:
                raise ConfigValidationError(
                    f"Configuration bundle exceeds maximum size ({max_bytes // (1024 * 1024)} MiB)."
                )
            remaining = max_bytes + 1
            chunks: list[bytes] = []
            while remaining > 0:
                chunk = handle.read(min(_READ_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            if len(raw) > max_bytes:
                raise ConfigValidationError(
                    f"Configuration bundle exceeds maximum size ({max_bytes // (1024 * 1024)} MiB)."
                )
            return raw, fd_info
    except ConfigValidationError:
        raise
    except OSError as error:
        raise ConfigValidationError(f"Could not read configuration file: {_safe_os_reason(error)}.") from error


def _read_bounded_regular_file(path: Path, max_bytes: int) -> bytes:
    """Securely open a regular non-link file and read at most `max_bytes + 1` bytes."""
    raw, _ = _read_bounded_regular_file_with_stat(path, max_bytes)
    return raw


def bundle_file_fingerprint(path: Path) -> BundleFileFingerprint:
    """Compute a bounded, symlink-safe content/stat fingerprint for a bundle file on disk."""
    raw, fd_info = _read_bounded_regular_file_with_stat(path, MAX_CONFIG_BUNDLE_BYTES)
    return BundleFileFingerprint(
        sha256=hashlib.sha256(raw).hexdigest(),
        size=len(raw),
        mtime_ns=fd_info.st_mtime_ns,
    )


def load_config_bundle_with_fingerprint(path: Path) -> tuple[ProfileConfigBundle, BundleFileFingerprint]:
    """Safely read, parse, validate, and fingerprint a configuration bundle from `path`."""
    raw, fd_info = _read_bounded_regular_file_with_stat(path, MAX_CONFIG_BUNDLE_BYTES)
    bundle = parse_config_bundle(raw)
    validate_embedded_assets(bundle)
    fingerprint = BundleFileFingerprint(
        sha256=hashlib.sha256(raw).hexdigest(),
        size=len(raw),
        mtime_ns=fd_info.st_mtime_ns,
    )
    return bundle, fingerprint


def load_config_bundle(path: Path) -> ProfileConfigBundle:
    """Safely read, parse, and validate a configuration bundle from `path`."""
    bundle, _ = load_config_bundle_with_fingerprint(path)
    return bundle


def target_config_fingerprint(store: Store) -> str:
    """Return a deterministic digest of target configuration, catalog, tax, and import-guard state."""
    canonical = serialize_config_bundle(build_config_bundle(store, exported_at="1970-01-01T00:00:00+00:00"))
    tax_owned, _ = _target_owns_tax(store)
    pending = _has_pending_checkout(store)
    precision_locked = store.has_sales_or_products()
    currency_block = store.open_day_currency_switch_block()
    catalog_state = json.dumps(
        sorted((p.key, p.name, p.price, p.category, p.tax) for p in store.products()),
        separators=(",", ":"),
    )
    payload = (
        f"{canonical}\n{int(tax_owned)}\n{int(pending)}\n{int(precision_locked)}\n{currency_block}\n{catalog_state}"
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def verify_local_logo_mirror(till: Till) -> tuple[bool, bool]:
    """Verify exact local logo sidecar contents or absence against canonical DB branding.

    Returns `(logo_mirrored, logo_mirror_pending)`.
    """
    logo_path = till.branding_logo_path
    if logo_path is None:
        return False, False
    if till.branding.has_logo:
        try:
            exact = (
                not _is_reparse_or_link(logo_path)
                and logo_path.is_file()
                and logo_path.read_bytes() == till.branding.logo_png
            )
        except OSError:
            exact = False
        return exact, not exact
    try:
        still_present = logo_path.exists() or logo_path.is_symlink()
    except OSError:
        still_present = True
    return False, still_present


def _target_owns_tax(store: Store) -> tuple[bool, str]:
    """Return `(owned, reason)` when target already has catalog/sales/tax data that must not be overwritten."""
    has_products = store.db.execute("SELECT 1 FROM product LIMIT 1").fetchone() is not None
    has_sales = store.db.execute("SELECT 1 FROM sale LIMIT 1").fetchone() is not None
    current_tax = store.tax_settings()
    if has_products or has_sales:
        return True, "Preserved because target till already has products or sales."
    if current_tax.enabled or current_tax.rates:
        return True, "Preserved because target till already has configured tax rates."
    return False, ""


def _has_pending_checkout(store: Store) -> bool:
    return store.db.execute("SELECT 1 FROM pending_checkout LIMIT 1").fetchone() is not None


def _fmt_bool(value: bool) -> str:
    return "Yes" if value else "No"


def _fmt_step(step: int, currency_code: str) -> str:
    label = cash_step_label(step, currency_code)
    return label if step == 1 else f"Nearest {label}"


def _fmt_percent(points: int) -> str:
    whole, frac = divmod(points, 100)
    return f"{whole}%" if frac == 0 else f"{whole}.{frac:02d}%"


def _fmt_tax(tax: TaxSettings) -> str:
    if not tax.enabled and not tax.rates:
        return "Off (no rates)"
    mode = "included" if tax.included else "added"
    status = "On" if tax.enabled else "Off"
    rates = ", ".join(f"{r.name} ({_fmt_percent(r.points)})" for r in tax.rates) or "no rates"
    return f"{status}, {mode}; {rates}"


def _fmt_logo(logo_png: bytes, logo_hash: str) -> str:
    if not logo_png:
        return "None"
    return f"PNG ({len(logo_png):,} bytes, #{logo_hash[:6]})"


def _plan_payment_methods(
    existing: list[OtherMethod], incoming: tuple[OtherMethod, ...]
) -> tuple[list[OtherMethod], list[ConfigDiffItem], int]:
    """Add-only policy for custom payment methods: never overwrite or delete target methods."""
    by_key = {m.key: m for m in existing}
    by_name = {m.name.casefold(): m for m in existing}
    active_count = sum(1 for m in existing if m.active)
    to_add: list[OtherMethod] = []
    preserved: list[ConfigDiffItem] = []
    unchanged = 0
    for method in incoming:
        if method.key in by_key:
            current = by_key[method.key]
            if current == method:
                unchanged += 1
            else:
                preserved.append(
                    ConfigDiffItem(
                        section="Payment methods",
                        field=f"payment_method.{method.key}",
                        label=f"Payment method '{method.name}'",
                        current_value=current.name,
                        incoming_value=method.name,
                        status="preserved",
                        note="Target payment method with this key is preserved.",
                    )
                )
            continue
        if method.name.casefold() in by_name:
            preserved.append(
                ConfigDiffItem(
                    section="Payment methods",
                    field=f"payment_method.{method.key}",
                    label=f"Payment method '{method.name}'",
                    current_value=by_name[method.name.casefold()].name,
                    incoming_value=method.name,
                    status="preserved",
                    note="Target already has a payment method with this name.",
                )
            )
            continue
        will_be_active = method.active and active_count < MAX_ACTIVE
        if will_be_active:
            active_count += 1
        to_add.append(
            OtherMethod(
                key=method.key,
                name=method.name,
                face=method.face,
                restricted=method.restricted,
                same_form=method.same_form,
                change=method.change,
                active=will_be_active,
            )
        )
    return to_add, preserved, unchanged


def preview_config_import(
    till: Till,
    bundle: ProfileConfigBundle,
    *,
    actor: str,
    apply_hardware_bindings: bool = False,
) -> ConfigImportPreview:
    """Compute a read-only diff and policy report before confirming a configuration import."""
    require_admin(till.store, actor)
    validate_embedded_assets(bundle)

    store = till.store
    changes: list[ConfigDiffItem] = []
    preserved: list[ConfigDiffItem] = []
    hardware_review: list[ConfigDiffItem] = []
    warnings: list[str] = []
    blocking_errors: list[str] = []
    unchanged = 0

    def compare(
        section: str, field: str, label: str, current: object, incoming: object, cur_txt: str, inc_txt: str
    ) -> None:
        nonlocal unchanged
        if current == incoming:
            unchanged += 1
        else:
            changes.append(
                ConfigDiffItem(
                    section=section,
                    field=field,
                    label=label,
                    current_value=cur_txt,
                    incoming_value=inc_txt,
                    status="change",
                )
            )

    # 1. Shop & receipt profile
    cur_shop = store.shop_profile()
    inc_shop = bundle.shop.normalized()
    cur_spec = currency_spec(cur_shop.currency_code)
    inc_spec = currency_spec(inc_shop.currency_code)
    if inc_spec.decimals != cur_spec.decimals and till.currency_precision_locked:
        blocking_errors.append(
            "Switching between 0-decimal and 2-decimal currencies is locked after products or monetary records exist. "
            "Start a new till database to change decimal places."
        )
    elif inc_spec.code != cur_spec.code and (reason := till.currency_switch_blocked_reason):
        blocking_errors.append(reason)
    compare(
        "Shop & receipts",
        "shop.name",
        "Shop name",
        cur_shop.name,
        inc_shop.name,
        cur_shop.name or "(empty)",
        inc_shop.name or "(empty)",
    )
    for field_key, field_label in (
        ("short_name", "Short name"),
        ("phone", "Phone"),
        ("website", "Website"),
        ("address", "Address"),
        ("social", "Social"),
    ):
        cur_val = getattr(cur_shop, field_key)
        inc_val = getattr(inc_shop, field_key)
        compare(
            "Shop & receipts",
            f"shop.{field_key}",
            field_label,
            cur_val,
            inc_val,
            cur_val or "(empty)",
            inc_val or "(empty)",
        )
    compare(
        "Shop & receipts",
        "shop.currency",
        "Currency",
        cur_spec.code,
        inc_spec.code,
        f"{cur_spec.code} ({cur_spec.symbol})",
        f"{inc_spec.code} ({inc_spec.symbol})",
    )
    compare(
        "Shop & receipts",
        "shop.receipt_header",
        "Receipt header",
        cur_shop.receipt_header,
        inc_shop.receipt_header,
        cur_shop.receipt_header.replace("\n", " / ") or "(empty)",
        inc_shop.receipt_header.replace("\n", " / ") or "(empty)",
    )
    compare(
        "Shop & receipts",
        "shop.receipt_footer",
        "Receipt footer",
        cur_shop.receipt_footer,
        inc_shop.receipt_footer,
        cur_shop.receipt_footer or "(empty)",
        inc_shop.receipt_footer or "(empty)",
    )
    compare(
        "Shop & receipts",
        "cash.step",
        "Cash rounding",
        cur_shop.cash_step,
        inc_shop.cash_step,
        _fmt_step(cur_shop.cash_step, cur_shop.currency_code),
        _fmt_step(inc_shop.cash_step, inc_shop.currency_code),
    )

    # 2. Branding & theme
    cur_brand = store.branding()
    inc_brand = bundle.branding.normalized()
    compare(
        "Theme & branding",
        "branding.theme",
        "Theme preset",
        cur_brand.theme,
        inc_brand.theme,
        resolve_theme(cur_brand.theme).name,
        resolve_theme(inc_brand.theme).name,
    )
    compare(
        "Theme & branding",
        "branding.logo_png",
        "Merchant logo",
        cur_brand.logo_png,
        inc_brand.logo_png,
        _fmt_logo(cur_brand.logo_png, cur_brand.logo_hash),
        _fmt_logo(inc_brand.logo_png, inc_brand.logo_hash),
    )
    compare(
        "Theme & branding",
        "branding.receipt_logo",
        "Receipt header logo",
        cur_brand.receipt_logo,
        inc_brand.receipt_logo,
        _fmt_bool(cur_brand.receipt_logo),
        _fmt_bool(inc_brand.receipt_logo),
    )
    compare(
        "Theme & branding",
        "branding.header_logo",
        "Clerk header logo",
        cur_brand.header_logo,
        inc_brand.header_logo,
        _fmt_bool(cur_brand.header_logo),
        _fmt_bool(inc_brand.header_logo),
    )

    # 3. Preferences
    cur_weigh = store.weigh_settings()
    inc_pref = bundle.preferences
    compare(
        "Preferences",
        "weigh.manual_weight_admin",
        "Manual weight needs admin",
        cur_weigh.manual_weight_admin,
        inc_pref.manual_weight_admin,
        _fmt_bool(cur_weigh.manual_weight_admin),
        _fmt_bool(inc_pref.manual_weight_admin),
    )
    compare(
        "Preferences",
        "weigh.manual_tare_admin",
        "Manual tare needs admin",
        cur_weigh.manual_tare_admin,
        inc_pref.manual_tare_admin,
        _fmt_bool(cur_weigh.manual_tare_admin),
        _fmt_bool(inc_pref.manual_tare_admin),
    )
    compare(
        "Preferences",
        "weigh.unit",
        "Default weight unit",
        cur_weigh.unit,
        inc_pref.weigh_unit,
        cur_weigh.unit,
        inc_pref.weigh_unit,
    )
    cur_custom_pin = store.custom_amount_passcode()
    compare(
        "Preferences",
        "custom_amount.passcode",
        "Custom amount passcode",
        cur_custom_pin,
        inc_pref.custom_amount_passcode,
        _fmt_bool(cur_custom_pin),
        _fmt_bool(inc_pref.custom_amount_passcode),
    )
    cur_drawer_pin = store.drawer_passcode()
    compare(
        "Preferences",
        "drawer.passcode",
        "Cash drawer passcode",
        cur_drawer_pin,
        inc_pref.drawer_passcode,
        _fmt_bool(cur_drawer_pin),
        _fmt_bool(inc_pref.drawer_passcode),
    )
    cur_staff_limit = store.staff_discount_limit()
    if cur_staff_limit != inc_pref.staff_discount_limit and _has_pending_checkout(store):
        blocking_errors.append("Finish or reverse the unfinished checkout before importing a new staff discount limit.")
    compare(
        "Preferences",
        "staff_discount.limit",
        "Staff discount limit",
        cur_staff_limit,
        inc_pref.staff_discount_limit,
        _fmt_percent(cur_staff_limit),
        _fmt_percent(inc_pref.staff_discount_limit),
    )
    cur_terms = store.invoice_default_terms()
    compare(
        "Preferences",
        "invoice.default_terms",
        "Default invoice terms",
        cur_terms,
        inc_pref.invoice_default_terms,
        cur_terms,
        inc_pref.invoice_default_terms,
    )
    cur_clerk_limit = int(store.setting("payouts.clerk_limit") or 0)
    compare(
        "Preferences",
        "payouts.clerk_limit",
        "Clerk payout limit",
        cur_clerk_limit,
        inc_pref.clerk_payout_limit,
        money(cur_clerk_limit, cur_shop.currency_code) if cur_clerk_limit else "Admins only",
        money(inc_pref.clerk_payout_limit, inc_shop.currency_code) if inc_pref.clerk_payout_limit else "Admins only",
    )
    cur_clerk_daily = int(store.setting("payouts.clerk_daily") or 0)
    compare(
        "Preferences",
        "payouts.clerk_daily",
        "Clerk daily payout cap",
        cur_clerk_daily,
        inc_pref.clerk_daily_limit,
        money(cur_clerk_daily, cur_shop.currency_code) if cur_clerk_daily else "No daily cap",
        money(inc_pref.clerk_daily_limit, inc_shop.currency_code) if inc_pref.clerk_daily_limit else "No daily cap",
    )

    # 4. Portable device preferences
    cur_dev = store.device_settings()
    inc_dev_pref = bundle.device_preferences
    compare(
        "Receipt & device preferences",
        "device.columns",
        "Receipt paper width",
        cur_dev.columns,
        inc_dev_pref.paper_columns,
        f"{cur_dev.columns} cols",
        f"{inc_dev_pref.paper_columns} cols",
    )
    compare(
        "Receipt & device preferences",
        "device.scale_baud",
        "Scale baud rate",
        cur_dev.scale_baud,
        inc_dev_pref.scale_baud,
        str(cur_dev.scale_baud),
        str(inc_dev_pref.scale_baud),
    )

    # 5. Hardware-dependent bindings (always surfaced for review/rebind; never silently activated)
    inc_hw = bundle.hardware_bindings
    hw_fields = (
        (
            "device.printer",
            "Printer binding",
            cur_dev.printer or "None",
            inc_hw.printer or "None",
            cur_dev.printer,
            inc_hw.printer,
        ),
        (
            "device.drawer",
            "Cash drawer on printer",
            _fmt_bool(cur_dev.drawer),
            _fmt_bool(inc_hw.drawer),
            cur_dev.drawer,
            inc_hw.drawer,
        ),
        (
            "device.scale_port",
            "Scale serial port",
            cur_dev.scale_port or "None",
            inc_hw.scale_port or "None",
            cur_dev.scale_port,
            inc_hw.scale_port,
        ),
    )
    for field, label, cur_txt, inc_txt, cur_val, inc_val in hw_fields:
        if cur_val == inc_val:
            unchanged += 1
        elif apply_hardware_bindings:
            changes.append(
                ConfigDiffItem(
                    section="Hardware bindings",
                    field=field,
                    label=label,
                    current_value=cur_txt,
                    incoming_value=inc_txt,
                    status="change",
                    note="Explicitly opted in; verify in Devices before trading.",
                )
            )
        else:
            hardware_review.append(
                ConfigDiffItem(
                    section="Hardware bindings",
                    field=field,
                    label=label,
                    current_value=cur_txt,
                    incoming_value=inc_txt,
                    status="hardware_review",
                    note="Not auto-enabled. Review and rebind under Settings > Printer, drawer and scale.",
                )
            )
    if hardware_review:
        warnings.append(
            "Hardware bindings (printer, cash drawer, scale port) are not auto-enabled. "
            "Review and rebind them in Settings > Printer, drawer and scale."
        )

    # 6. Tax configuration (target ownership policy)
    cur_tax = store.tax_settings()
    tax_owned, tax_reason = _target_owns_tax(store)
    if cur_tax == bundle.tax:
        unchanged += 1
    elif tax_owned:
        preserved.append(
            ConfigDiffItem(
                section="Sales tax",
                field="tax",
                label="Sales tax & rates",
                current_value=_fmt_tax(cur_tax),
                incoming_value=_fmt_tax(bundle.tax),
                status="preserved",
                note=tax_reason,
            )
        )
        warnings.append(f"Sales tax kept unchanged: {tax_reason}")
    else:
        changes.append(
            ConfigDiffItem(
                section="Sales tax",
                field="tax",
                label="Sales tax & rates",
                current_value=_fmt_tax(cur_tax),
                incoming_value=_fmt_tax(bundle.tax),
                status="change",
            )
        )

    # 7. Custom payment methods (add-only)
    methods_to_add, methods_preserved, methods_unchanged = _plan_payment_methods(
        store.methods(), bundle.payment_methods
    )
    unchanged += methods_unchanged
    preserved.extend(methods_preserved)
    for method in methods_to_add:
        changes.append(
            ConfigDiffItem(
                section="Payment methods",
                field=f"payment_method.{method.key}",
                label=f"Add payment method '{method.name}'",
                current_value="(not present)",
                incoming_value=f"{method.name} ({'active' if method.active else 'inactive'})",
                status="change",
            )
        )

    # 8. Saved report layouts (idempotent name-based upsert)
    existing_layouts = {layout.name.casefold(): layout for layout in ReportStore(store).layouts()}
    for incoming_layout in bundle.report_layouts:
        cur_layout = existing_layouts.get(incoming_layout.name.casefold())
        target_layout = incoming_layout.to_layout(cur_layout.id if cur_layout else 0)
        if cur_layout is not None and (
            cur_layout.name == target_layout.name
            and cur_layout.report == target_layout.report
            and cur_layout.group == target_layout.group
            and cur_layout.columns == target_layout.columns
            and cur_layout.period == target_layout.period
            and cur_layout.first == target_layout.first
            and cur_layout.last == target_layout.last
        ):
            unchanged += 1
        else:
            changes.append(
                ConfigDiffItem(
                    section="Report layouts",
                    field=f"report_layout.{incoming_layout.name}",
                    label=f"Report layout '{incoming_layout.name}'",
                    current_value=f"{cur_layout.report}/{cur_layout.group}" if cur_layout else "(not present)",
                    incoming_value=f"{incoming_layout.report}/{incoming_layout.group}",
                    status="change",
                )
            )

    return ConfigImportPreview(
        schema_version=bundle.schema_version,
        exported_at=bundle.exported_at,
        changes=tuple(changes),
        preserved=tuple(preserved),
        hardware_review=tuple(hardware_review),
        unchanged_count=unchanged,
        warnings=tuple(warnings),
        blocking_errors=tuple(blocking_errors),
        target_fingerprint=target_config_fingerprint(store),
    )


def import_config(
    till: Till,
    bundle: ProfileConfigBundle,
    *,
    actor: str,
    apply_hardware_bindings: bool = False,
    expected_target_fingerprint: str | None = None,
) -> ConfigImportResult:
    """Apply a validated configuration bundle as an authenticated admin.

    All database writes commit in a single SQLite transaction; any database
    failure rolls back completely and leaves both the database and in-memory
    `till` unchanged. The local `<till_folder>/branding/logo.png` sidecar is
    synced after the database commits and verified separately; if sidecar sync
    fails, `logo_mirror_pending` is reported True so retry or restart can
    reconcile it without duplicating database/audit effects.
    Hardware is never opened, printed to, pulsed, or queried.
    """
    admin_name = require_admin(till.store, actor)
    preview = preview_config_import(till, bundle, actor=admin_name, apply_hardware_bindings=apply_hardware_bindings)
    if expected_target_fingerprint is not None and preview.target_fingerprint != expected_target_fingerprint:
        raise ConfigValidationError(
            "Target configuration changed since preview. Refresh the preview and confirm again."
        )
    if preview.blocking_errors:
        raise ConfigValidationError("; ".join(preview.blocking_errors))

    store = till.store
    if preview.changes:
        cur_dev = store.device_settings()
        next_devices = DeviceSettings(
            printer=bundle.hardware_bindings.printer if apply_hardware_bindings else cur_dev.printer,
            columns=bundle.device_preferences.paper_columns,
            drawer=(
                bundle.hardware_bindings.drawer and bool(bundle.hardware_bindings.printer)
                if apply_hardware_bindings
                else cur_dev.drawer
            ),
            scale_port=bundle.hardware_bindings.scale_port if apply_hardware_bindings else cur_dev.scale_port,
            scale_baud=bundle.device_preferences.scale_baud,
        )
        tax_owned, _ = _target_owns_tax(store)
        methods_to_add, _, _ = _plan_payment_methods(store.methods(), bundle.payment_methods)
        report_store = ReportStore(store)
        existing_layouts = {layout.name.casefold(): layout for layout in report_store.layouts()}

        with writing(), transaction(store.db):
            store.put_shop_profile(bundle.shop)
            store.put_branding(bundle.branding)
            store.put_weigh_settings(bundle.preferences.weigh_settings)
            store.put_device_settings(next_devices)
            store.put_custom_amount_passcode(bundle.preferences.custom_amount_passcode)
            store.put_drawer_passcode(bundle.preferences.drawer_passcode)
            if store.staff_discount_limit() != bundle.preferences.staff_discount_limit:
                store.put_staff_discount_limit(bundle.preferences.staff_discount_limit)
            store.put_invoice_default_terms(bundle.preferences.invoice_default_terms)
            store.put_settings(
                {
                    "payouts.clerk_limit": str(bundle.preferences.clerk_payout_limit),
                    "payouts.clerk_daily": str(bundle.preferences.clerk_daily_limit),
                }
            )
            if not tax_owned and store.tax_settings() != bundle.tax:
                store.put_tax_settings(bundle.tax)
            for method in methods_to_add:
                store.put_method(method)
            for incoming_layout in bundle.report_layouts:
                cur_layout = existing_layouts.get(incoming_layout.name.casefold())
                target_layout = incoming_layout.to_layout(cur_layout.id if cur_layout else 0)
                if cur_layout is None or (
                    cur_layout.name != target_layout.name
                    or cur_layout.report != target_layout.report
                    or cur_layout.group != target_layout.group
                    or cur_layout.columns != target_layout.columns
                    or cur_layout.period != target_layout.period
                    or cur_layout.first != target_layout.first
                    or cur_layout.last != target_layout.last
                ):
                    report_store.put_layout(target_layout)
            summary = {
                "schema_version": bundle.schema_version,
                "applied_changes": len(preview.changes),
                "preserved": len(preview.preserved),
                "hardware_review": len(preview.hardware_review),
                "fields": [item.field for item in preview.changes],
            }
            store.db.execute(
                "INSERT INTO catalog_audit (at, actor, product_key, kind, decision, before, after)"
                " VALUES (?, ?, '', 'config import', 'approved', '{}', ?)",
                (store.clock(), admin_name, json.dumps(summary, sort_keys=True)),
            )

    # Refresh in-memory Till state from the canonical DB, then sync and verify local logo sidecar.
    till.shop_profile = store.shop_profile()
    set_active_currency(till.shop_profile.currency_code)
    till.branding = store.branding()
    till._sync_local_logo(till.branding.logo_png)
    till.weigh = store.weigh_settings()
    till.devices = store.device_settings()
    till.tax = store.tax_settings()
    till.others = {method.key: method for method in store.methods()}
    till.staff_discount_limit = store.staff_discount_limit()
    till.custom_passcode = store.custom_amount_passcode()
    till.drawer_passcode = store.drawer_passcode()
    till.clerk_payout_limit = int(store.setting("payouts.clerk_limit") or 0)
    till.clerk_daily_limit = int(store.setting("payouts.clerk_daily") or 0)

    logo_mirrored, logo_mirror_pending = verify_local_logo_mirror(till)
    warnings = list(preview.warnings)
    if logo_mirror_pending:
        warnings.append(_LOGO_MIRROR_PENDING_WARNING)
    return ConfigImportResult(
        applied_changes=len(preview.changes),
        preserved_count=len(preview.preserved),
        hardware_review_count=len(preview.hardware_review),
        warnings=tuple(warnings),
        logo_mirrored=logo_mirrored,
        logo_mirror_pending=logo_mirror_pending,
    )


__all__ = [
    "AdminRequiredError",
    "BundleFileFingerprint",
    "SaveFailed",
    "build_config_bundle",
    "bundle_file_fingerprint",
    "default_export_filename",
    "export_config",
    "import_config",
    "load_config_bundle",
    "load_config_bundle_with_fingerprint",
    "preview_config_import",
    "require_admin",
    "target_config_fingerprint",
    "validate_embedded_assets",
    "verify_local_logo_mirror",
    "write_config_bundle",
]
