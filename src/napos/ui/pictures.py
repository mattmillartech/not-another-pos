"""Discover catalogue pictures and decode small, portable copies off the UI thread."""

from __future__ import annotations

import hashlib
import os
import stat
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from itertools import islice
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, QStandardPaths, Qt
from PySide6.QtGui import QImage, QImageReader, QImageWriter, QPainter
from PySide6.QtQuick import QQuickImageProvider

from ..devices.receipt_logo import MAX_LOGO_HEIGHT, MAX_LOGO_PIXELS, MAX_LOGO_WIDTH
from ..domain.branding import MAX_STORED_LOGO_BYTES, logo_token
from ..domain.sale import MAX_PICTURE_BYTES
from .drives import removable_roots

SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
FORMATS = (b"jpeg", b"png", b"webp")
LOGO_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
LOGO_FORMATS = (b"png", b"jpeg", b"webp")
MAX_LOGO_FILE_BYTES = 5 * 1024 * 1024  # bounded encoded merchant logo input file size
MAX_FILE_BYTES = 12 * 1024 * 1024  # input encoded bytes, including metadata
MAX_PIXELS = 16_000_000  # cap decoded memory before asking the codec to read
PICTURE_EDGE = 320  # longest stored side in pixels
JPEG_QUALITY = 78  # keeps tile details within the catalogue byte budget
SCAN_DEPTH = 3  # levels below each Pictures folder or removable volume
SCAN_ENTRIES = 512  # directory entries visited per root, including non-images
MAX_ROOTS = 8  # Pictures plus a bounded number of volumes
MAX_CANDIDATES = 48  # newest candidates to decode per search
PICTURES_PER_PAGE = 12  # four columns by three rows in the picker
PICTURE_PROVIDER = "pictures"
PICTURE_CACHE_LIMIT = 128


def _picture_token(picture: bytes, revision: str = "") -> str:
    return quote(revision, safe="") if revision else hashlib.blake2b(picture, digest_size=8).hexdigest()


def product_picture_url(key: str, picture: bytes, revision: str = "") -> str:
    if not picture:
        return ""
    return f"image://{PICTURE_PROVIDER}/product/{quote(key, safe='')}/{_picture_token(picture, revision)}"


def proposal_picture_url(proposal_id: str, picture: bytes, revision: str = "") -> str:
    if not picture:
        return ""
    return f"image://{PICTURE_PROVIDER}/proposal/{quote(proposal_id, safe='')}/{_picture_token(picture, revision)}"


def picker_picture_url(batch_id: int, index: int, picture: bytes) -> str:
    if not picture:
        return ""
    return f"image://{PICTURE_PROVIDER}/picker/{batch_id}/{index}"


def logo_picture_url(logo_png: bytes) -> str:
    if not logo_png:
        return ""
    return f"image://{PICTURE_PROVIDER}/logo/{logo_token(logo_png)}"


def receipt_logo_preview_url(logo_png: bytes, columns: int) -> str:
    if not logo_png:
        return ""
    return f"image://{PICTURE_PROVIDER}/receipt_logo/{columns}/{logo_token(logo_png)}"


def logo_picker_url(batch_id: int, index: int, logo_png: bytes) -> str:
    if not logo_png:
        return ""
    return f"image://{PICTURE_PROVIDER}/logo_picker/{batch_id}/{index}"


class PictureProvider(QQuickImageProvider):
    """Serve catalogue, picker, and proposal JPEG bytes to QML via image://pictures/ URLs."""

    def __init__(self, resolve: Callable[[str], bytes], *, max_entries: int = PICTURE_CACHE_LIMIT) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._resolve = resolve
        self._max_entries = max(1, max_entries)
        self._cache: OrderedDict[str, QImage] = OrderedDict()
        self._lock = threading.Lock()

    def requestImage(self, id: str, size: QSize, requestedSize: QSize, /) -> QImage:
        with self._lock:
            cached = self._cache.get(id)
            if cached is not None:
                self._cache.move_to_end(id)
                image = cached
            else:
                image = QImage()
        if image.isNull():
            raw = self._resolve(id)
            if not raw:
                return QImage()
            decoded = QImage.fromData(raw)
            if decoded.isNull():
                return QImage()
            with self._lock:
                self._cache[id] = decoded
                self._cache.move_to_end(id)
                while len(self._cache) > self._max_entries:
                    self._cache.popitem(last=False)
            image = decoded
        if requestedSize.isValid() and (requestedSize.width() > 0 or requestedSize.height() > 0):
            width = requestedSize.width() if requestedSize.width() > 0 else image.width()
            height = requestedSize.height() if requestedSize.height() > 0 else image.height()
            return image.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return image


def picture_roots() -> Iterable[Path]:
    pictures = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
    if pictures:
        yield Path(pictures)
    yield from removable_roots()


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


def read_logo(path: Path) -> bytes:
    """Validate and decode one bounded local logo file into a metadata-free transparent PNG."""
    try:
        info = path.stat()
        if path.suffix.casefold() not in LOGO_SUFFIXES or not stat.S_ISREG(info.st_mode):
            raise ValueError("Choose a PNG, JPEG or WebP logo file.")
        if not 0 < info.st_size <= MAX_LOGO_FILE_BYTES:
            raise ValueError("The logo file is empty or too large (max 5 MB).")
        with path.open("rb") as handle:
            raw = handle.read(MAX_LOGO_FILE_BYTES + 1)
    except OSError as error:
        raise ValueError("Cannot read the logo file.") from error
    return decode_logo(raw)


def decode_logo(data: bytes) -> bytes:
    """Validate image bytes by content and return a bounded, aspect-preserving, metadata-free PNG."""
    if not data or len(data) > MAX_LOGO_FILE_BYTES:
        raise ValueError("The logo file is empty or too large (max 5 MB).")
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    size = reader.size()
    if bytes(reader.format().data()) not in LOGO_FORMATS or not size.isValid():
        raise ValueError("The logo is not a supported PNG, JPEG or WebP image.")
    if size.width() <= 0 or size.height() <= 0 or size.width() * size.height() > MAX_LOGO_PIXELS:
        raise ValueError("The logo dimensions are invalid or too large.")
    image = reader.read()
    if image.isNull():
        raise ValueError("The logo image could not be decoded.")
    if image.width() > MAX_LOGO_WIDTH or image.height() > MAX_LOGO_HEIGHT:
        image = image.scaled(
            MAX_LOGO_WIDTH,
            MAX_LOGO_HEIGHT,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    # Render onto a fresh transparent ARGB32 surface to strip EXIF/text metadata while preserving alpha.
    clean = QImage(image.size(), QImage.Format.Format_ARGB32)
    clean.fill(Qt.GlobalColor.transparent)
    if clean.isNull():
        raise ValueError("The logo image could not be prepared.")
    painter = QPainter(clean)
    painter.drawImage(0, 0, image)
    painter.end()
    output = QBuffer()
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(output, QByteArray(b"png"))
    if not writer.write(clean):
        raise ValueError("The logo image could not be encoded.")
    encoded = bytes(output.data().data())
    if len(encoded) > MAX_STORED_LOGO_BYTES:
        raise ValueError("The logo image is too large after resizing.")
    return encoded


def read_csv_picture(folder: Path, raw: str) -> bytes:
    """Read a picture beside its CSV or in a descendant folder."""
    win_path = PureWindowsPath(raw)
    posix_path = PurePosixPath(raw)
    if win_path.anchor or posix_path.anchor or ".." in win_path.parts or ".." in posix_path.parts:
        raise ValueError("Use a relative picture file inside the CSV folder.")
    try:
        root = folder.resolve(strict=True)
        resolved = root.joinpath(*win_path.parts).resolve(strict=True)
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


def find_logos(roots: Iterable[Path]) -> list[tuple[str, bytes]]:
    """Find candidate merchant logo images while preserving transparent PNG alpha."""
    chosen = dict.fromkeys(islice(roots, MAX_ROOTS))
    dated = [item for root in chosen for item in _candidates(root)]
    dated.sort(key=lambda item: (-item[0], str(item[1])))
    logos: list[tuple[str, bytes]] = []
    for _, path in dated[:MAX_CANDIDATES]:
        try:
            logos.append((path.name, read_logo(path)))
        except ValueError:
            continue
    return logos
