"""Discover catalogue pictures and decode small, portable copies off the UI thread."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import stat
import sys
import threading
from collections import OrderedDict
from collections.abc import Iterable
from ctypes import wintypes
from dataclasses import dataclass
from itertools import islice
from pathlib import Path, PureWindowsPath
from struct import Struct

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, QStandardPaths, Qt
from PySide6.QtGui import QImage, QImageReader, QImageWriter, QPainter
from PySide6.QtQml import QQmlImageProviderBase
from PySide6.QtQuick import QQuickImageProvider

from ..domain.sale import MAX_PICTURE_BYTES

PICTURE_PROVIDER = "pictures"
PICTURE_URL_PREFIX = f"image://{PICTURE_PROVIDER}/"
PICTURE_CACHE_MAX_BYTES = 32 * 1024 * 1024  # bounded memory cap for cached raw/decoded pictures
SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
FORMATS = (b"jpeg", b"png", b"webp")
MAX_FILE_BYTES = 12 * 1024 * 1024  # input encoded bytes, including metadata
MAX_PIXELS = 16_000_000  # cap decoded memory before asking the codec to read
PICTURE_EDGE = 320  # longest stored side in pixels
JPEG_QUALITY = 78  # keeps tile details within the catalogue byte budget
SCAN_DEPTH = 3  # levels below each Pictures folder or removable volume
SCAN_ENTRIES = 512  # directory entries visited per root, including non-images
MAX_ROOTS = 8  # Pictures plus a bounded number of volumes
MAX_CANDIDATES = 48  # newest candidates to decode per search
PICTURES_PER_PAGE = 12  # four columns by three rows in the picker
DRIVE_REMOVABLE = 2  # Win32 GetDriveTypeW return values
DRIVE_FIXED = 3
FILE_SHARE_READ_WRITE = 0x0003  # Win32 FILE_SHARE_READ | FILE_SHARE_WRITE
OPEN_EXISTING = 3  # Win32 CreateFileW disposition for a volume
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400  # winioctl.h
STORAGE_DEVICE_QUERY = bytes(12)  # aligned STORAGE_PROPERTY_QUERY, DeviceProperty and PropertyStandardQuery are zero
DEVICE_BUS_TYPE = Struct("<28xI")  # BusType follows the first 28 bytes of STORAGE_DEVICE_DESCRIPTOR
BUS_TYPE_USB = 7  # winioctl.h STORAGE_BUS_TYPE
MAX_STORAGE_DESCRIPTOR_BYTES = 4096  # fixed buffer for one local volume query, including optional properties
WINDOWS_MAX_PATH = 260  # Win32 MAX_PATH, enough for the system Windows directory


@dataclass
class _PictureEntry:
    raw: bytes
    image: QImage | None
    byte_size: int
    object_ids: list[int]


class PictureCache:
    """Thread-safe, memory-bounded LRU cache mapping content hashes to decoded QImages."""

    def __init__(self, max_bytes: int = PICTURE_CACHE_MAX_BYTES, provider_name: str = PICTURE_PROVIDER) -> None:
        self._max_bytes = max(1, max_bytes)
        self._provider_name = provider_name
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _PictureEntry] = OrderedDict()
        self._by_id: dict[int, tuple[bytes, str]] = {}
        self._total_bytes = 0

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._by_id.clear()
            self._total_bytes = 0

    def _drop_entry_locked(self, digest: str, entry: _PictureEntry) -> None:
        self._total_bytes -= entry.byte_size
        for obj_id in entry.object_ids:
            existing = self._by_id.get(obj_id)
            if existing is not None and existing[1] == digest:
                del self._by_id[obj_id]

    def _evict_locked(self, keep: str | None = None) -> None:
        while self._total_bytes > self._max_bytes and self._entries:
            oldest_key = next(iter(self._entries))
            if oldest_key == keep and len(self._entries) == 1:
                break
            if oldest_key == keep:
                self._entries.move_to_end(oldest_key)
                continue
            evicted_key, evicted = self._entries.popitem(last=False)
            self._drop_entry_locked(evicted_key, evicted)

    def register(self, picture: bytes) -> str:
        if not picture:
            return ""
        obj_id = id(picture)
        with self._lock:
            hit = self._by_id.get(obj_id)
            if hit is not None and hit[0] is picture and hit[1] in self._entries:
                digest = hit[1]
                self._entries.move_to_end(digest)
                return f"image://{self._provider_name}/{digest}"

        digest = hashlib.sha256(picture).hexdigest()
        with self._lock:
            entry = self._entries.get(digest)
            if entry is not None:
                self._entries.move_to_end(digest)
                if obj_id not in entry.object_ids:
                    entry.object_ids.append(obj_id)
                self._by_id[obj_id] = (picture, digest)
            else:
                size = len(picture)
                self._entries[digest] = _PictureEntry(raw=picture, image=None, byte_size=size, object_ids=[obj_id])
                self._by_id[obj_id] = (picture, digest)
                self._total_bytes += size
                self._evict_locked(keep=digest)
        return f"image://{self._provider_name}/{digest}"

    def image(self, digest: str, requested_size: QSize | None = None) -> QImage:
        with self._lock:
            entry = self._entries.get(digest)
            if entry is None:
                return QImage()
            self._entries.move_to_end(digest)
            cached = entry.image
            raw = entry.raw if cached is None else b""

        if cached is None:
            decoded = QImage.fromData(raw)
            if decoded.isNull():
                return QImage()
            with self._lock:
                entry = self._entries.get(digest)
                if entry is not None and entry.image is None:
                    decoded_bytes = decoded.sizeInBytes() + len(entry.raw)
                    if decoded_bytes <= self._max_bytes:
                        self._total_bytes += decoded_bytes - entry.byte_size
                        entry.image = decoded
                        entry.byte_size = decoded_bytes
                        self._entries.move_to_end(digest)
                        self._evict_locked(keep=digest)
                    else:
                        del self._entries[digest]
                        self._drop_entry_locked(digest, entry)
            cached = decoded

        if requested_size is not None and requested_size.width() > 0 and requested_size.height() > 0:
            return cached.scaled(
                requested_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return cached


class PictureProvider(QQuickImageProvider):
    """Serve content-hashed catalogue pictures from an in-memory PictureCache."""

    def __init__(self, cache: PictureCache) -> None:
        super().__init__(QQmlImageProviderBase.ImageType.Image)
        self._cache = cache

    def requestImage(self, id: str, size: QSize, requestedSize: QSize) -> QImage:
        image = self._cache.image(id, requestedSize)
        if not image.isNull():
            size.setWidth(image.width())
            size.setHeight(image.height())
        return image


_PICTURE_CACHE = PictureCache()


def picture_provider() -> PictureProvider:
    return PictureProvider(_PICTURE_CACHE)


def picture_source(picture: bytes) -> str:
    return _PICTURE_CACHE.register(picture)


def _windows_usb_volume(kernel: ctypes.CDLL, drive: str) -> bool:
    open_volume = kernel.CreateFileW
    open_volume.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    open_volume.restype = wintypes.HANDLE
    query = kernel.DeviceIoControl
    query.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    )
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    handle = open_volume(f"\\\\.\\{drive}", 0, FILE_SHARE_READ_WRITE, None, OPEN_EXISTING, 0, None)
    if handle is None or handle == INVALID_HANDLE_VALUE:
        return False
    try:
        descriptor = ctypes.create_string_buffer(MAX_STORAGE_DESCRIPTOR_BYTES)
        returned = wintypes.DWORD()
        ok = query(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            STORAGE_DEVICE_QUERY,
            len(STORAGE_DEVICE_QUERY),
            descriptor,
            len(descriptor),
            ctypes.byref(returned),
            None,
        )
        if not ok or returned.value < DEVICE_BUS_TYPE.size:
            return False
        return bool(DEVICE_BUS_TYPE.unpack_from(descriptor.raw)[0] == BUS_TYPE_USB)
    finally:
        close(handle)


def _windows_removable_roots(kernel: ctypes.CDLL, drives: Iterable[str]) -> Iterable[Path]:
    directory = ctypes.create_unicode_buffer(WINDOWS_MAX_PATH)
    written = kernel.GetSystemWindowsDirectoryW(directory, len(directory))
    if not 0 < written < len(directory):
        return
    system_drive = PureWindowsPath(directory.value).drive.casefold()
    if not system_drive:
        return
    for root in drives:  # os.listdrives lists at most the Windows drive letters
        drive = PureWindowsPath(root).drive
        if drive.casefold() == system_drive:
            continue
        drive_type = kernel.GetDriveTypeW(root)
        if drive_type == DRIVE_REMOVABLE or (drive_type == DRIVE_FIXED and _windows_usb_volume(kernel, drive)):
            yield Path(root)


def _removable_roots() -> Iterable[Path]:
    if sys.platform == "win32":
        from ctypes import windll

        yield from _windows_removable_roots(windll.kernel32, os.listdrives())
        return

    # Linux desktop automounters use /media or /run/media. Consult the mount list
    # rather than walking those directories or probing every device.
    try:
        with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="surrogateescape") as mounts:
            for line in mounts:
                mount_info, filesystem = line.split(" - ", 1)
                if not filesystem.split()[1].startswith("/dev/"):
                    continue
                mount = mount_info.split()[4]
                target = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), mount))
                automounted = target.is_relative_to("/media") or target.is_relative_to("/run/media")
                if automounted or target.parent == Path("/mnt"):
                    yield target
    except OSError:
        return


def picture_roots() -> Iterable[Path]:
    pictures = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
    if pictures:
        yield Path(pictures)
    yield from _removable_roots()


def read_picture(path: Path) -> bytes:
    """Decode one bounded regular image file and return a metadata-free JPEG."""
    try:
        info = path.stat()
        if path.suffix.casefold() not in SUFFIXES or not stat.S_ISREG(info.st_mode):
            raise ValueError("Choose a JPEG, PNG or WebP file.")
        if not 0 < info.st_size <= MAX_FILE_BYTES:
            raise ValueError("The picture file is empty or too large.")
        with path.open("rb") as file:
            data = file.read(MAX_FILE_BYTES + 1)
    except OSError as error:
        raise ValueError("Cannot read the picture file.") from error
    return decode_picture(data)


def decode_picture(data: bytes) -> bytes:
    """Decode bounded JPEG, PNG or WebP bytes into a metadata-free catalogue JPEG."""
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("The picture file is empty or too large.")
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    size = reader.size()
    if bytes(reader.format().data()) not in FORMATS or not size.isValid():
        raise ValueError("The picture is not a supported image.")
    if size.width() * size.height() > MAX_PIXELS:
        raise ValueError("The picture has too many pixels.")
    image = reader.read()
    if image.isNull():
        raise ValueError("The picture could not be decoded.")
    if max(image.width(), image.height()) > PICTURE_EDGE:
        image = image.scaled(
            PICTURE_EDGE,
            PICTURE_EDGE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    # A fresh pixel surface drops file-supplied EXIF and text metadata.
    clean = QImage(image.size(), QImage.Format.Format_RGB32)
    clean.fill(Qt.GlobalColor.white)
    if clean.isNull():
        raise ValueError("The resized picture could not be allocated.")
    painter = QPainter(clean)
    painter.drawImage(0, 0, image)
    painter.end()
    output = QBuffer()
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(output, QByteArray(b"jpeg"))
    writer.setQuality(JPEG_QUALITY)
    if not writer.write(clean):
        raise ValueError("The picture could not be saved.")
    encoded = bytes(output.data().data())
    if len(encoded) > MAX_PICTURE_BYTES:
        raise ValueError("The resized picture is too large.")
    return encoded


def read_csv_picture(folder: Path, raw: str) -> bytes:
    """Read a picture beside its CSV or in a descendant folder."""
    path = Path(raw)
    if path.anchor or ".." in path.parts:
        raise ValueError("Use a relative picture file inside the CSV folder.")
    try:
        root = folder.resolve(strict=True)
        resolved = (root / path).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError("Cannot find the picture file.") from error
    if not resolved.is_relative_to(root):
        raise ValueError("The picture file is outside the CSV folder.")
    return read_picture(resolved)


def _candidates(root: Path) -> Iterable[tuple[int, Path]]:
    remaining = SCAN_ENTRIES
    folders = [(root, 0)]
    while folders and remaining:
        folder, depth = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in islice(entries, remaining):
                    remaining -= 1
                    if entry.name.startswith("."):
                        continue
                    try:
                        if (
                            depth < SCAN_DEPTH
                            and entry.is_dir(follow_symlinks=False)
                            and not os.path.isjunction(entry.path)
                        ):
                            folders.append((Path(entry.path), depth + 1))
                        elif Path(entry.name).suffix.casefold() in SUFFIXES and entry.is_file(follow_symlinks=False):
                            info = entry.stat(follow_symlinks=False)
                            if 0 < info.st_size <= MAX_FILE_BYTES:
                                yield info.st_mtime_ns, Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


def find_pictures(roots: Iterable[Path]) -> list[tuple[str, bytes]]:
    chosen = dict.fromkeys(islice(roots, MAX_ROOTS))
    dated = [item for root in chosen for item in _candidates(root)]
    dated.sort(key=lambda item: (-item[0], str(item[1])))
    pictures: list[tuple[str, bytes]] = []
    for _, path in dated[:MAX_CANDIDATES]:
        try:
            pictures.append((path.name, read_picture(path)))
        except ValueError:
            continue
    return pictures
