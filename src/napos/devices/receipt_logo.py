"""Safe merchant logo decoding, normalization, and monochrome dithering for thermal receipts."""

from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path

from ..domain.branding import MAX_STORED_LOGO_BYTES

LOGO_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
LOGO_FORMATS = (b"png", b"jpeg", b"webp")
MAX_LOGO_FILE_BYTES = 5 * 1024 * 1024  # bounded encoded input file size
MAX_LOGO_PIXELS = 16_000_000  # cap decoded memory before asking Qt to read
MAX_LOGO_WIDTH = 576  # matches 80 mm thermal paper dot width (203 dpi)
MAX_LOGO_HEIGHT = 288  # keeps header logos crisp without dominating receipts or screens
DEFAULT_RECEIPT_MAX_HEIGHT = 144  # ~18 mm at 203 dpi so the header stays compact


@dataclass(frozen=True)
class MonochromeBitmap:
    """1-bit packed MSB-first raster bitmap (1 = black dot, 0 = white dot)."""

    width: int
    height: int
    data: bytes

    @property
    def width_bytes(self) -> int:
        return (self.width + 7) // 8


def paper_dots_for_columns(columns: int) -> int:
    """Printable dot width for standard 12-dot Font A ESC/POS thermal paper (32->384, 48->576)."""
    if columns <= 32:
        return 384
    if columns >= 48:
        return 576
    return max(192, min(576, columns * 12))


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
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage, QImageReader, QImageWriter, QPainter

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


def dither_logo_for_receipt(
    logo_png: bytes,
    *,
    columns: int = 48,
    max_height: int = DEFAULT_RECEIPT_MAX_HEIGHT,
) -> MonochromeBitmap | None:
    """Scale and Floyd-Steinberg dither `logo_png` for thermal receipt paper, or None if invalid/absent."""
    if not logo_png or len(logo_png) > MAX_STORED_LOGO_BYTES:
        return None
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage, QImageReader, QPainter

    buffer = QBuffer()
    buffer.setData(QByteArray(logo_png))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setDecideFormatFromContent(True)
    size = reader.size()
    if bytes(reader.format().data()) not in LOGO_FORMATS or not size.isValid():
        return None
    if size.width() <= 0 or size.height() <= 0 or size.width() * size.height() > MAX_LOGO_PIXELS:
        return None
    source = reader.read()
    if source.isNull():
        return None

    max_width = paper_dots_for_columns(columns)
    target_height = max(16, min(max_height, 256))
    if source.width() > max_width or source.height() > target_height:
        source = source.scaled(
            max_width,
            target_height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    width, height = source.width(), source.height()
    if width <= 0 or height <= 0:
        return None

    # Composite transparent pixels onto white thermal paper before converting to grayscale.
    flattened = QImage(width, height, QImage.Format.Format_RGB32)
    flattened.fill(Qt.GlobalColor.white)
    painter = QPainter(flattened)
    painter.drawImage(0, 0, source)
    painter.end()

    gray_img = flattened.convertToFormat(QImage.Format.Format_Grayscale8)
    stride = gray_img.bytesPerLine()
    raw_view = gray_img.constBits()
    # Copy pixel luminance into mutable float rows for Floyd-Steinberg error diffusion.
    rows: list[list[float]] = [[float(raw_view[y * stride + x]) for x in range(width)] for y in range(height)]

    width_bytes = (width + 7) // 8
    raster = bytearray(width_bytes * height)
    for y in range(height):
        row = rows[y]
        next_row = rows[y + 1] if y + 1 < height else None
        row_offset = y * width_bytes
        for x in range(width):
            old = row[x]
            is_black = old < 128.0
            new = 0.0 if is_black else 255.0
            if is_black:
                raster[row_offset + (x >> 3)] |= 0x80 >> (x & 7)
            error = old - new
            if error:
                if x + 1 < width:
                    row[x + 1] += error * (7.0 / 16.0)
                if next_row is not None:
                    if x > 0:
                        next_row[x - 1] += error * (3.0 / 16.0)
                    next_row[x] += error * (5.0 / 16.0)
                    if x + 1 < width:
                        next_row[x + 1] += error * (1.0 / 16.0)

    return MonochromeBitmap(width=width, height=height, data=bytes(raster))


def monochrome_preview_png(
    logo_png: bytes,
    *,
    columns: int = 48,
    max_height: int = DEFAULT_RECEIPT_MAX_HEIGHT,
) -> bytes:
    """Render the exact monochrome thermal bitmap as a black-on-white PNG for on-screen receipt preview."""
    bitmap = dither_logo_for_receipt(logo_png, columns=columns, max_height=max_height)
    if bitmap is None:
        return b""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage, QImageWriter

    image = QImage(bitmap.width, bitmap.height, QImage.Format.Format_Grayscale8)
    image.fill(Qt.GlobalColor.white)
    width_bytes = bitmap.width_bytes
    for y in range(bitmap.height):
        row_offset = y * width_bytes
        for x in range(bitmap.width):
            if bitmap.data[row_offset + (x >> 3)] & (0x80 >> (x & 7)):
                image.setPixel(x, y, 0xFF000000)
    output = QBuffer()
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(output, QByteArray(b"png"))
    if not writer.write(image):
        return b""
    return bytes(output.data().data())
