"""Regression tests for bundled UI and receipt-preview monospace fonts."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from napos.ui import window as ui_window

QML_DIR = Path(ui_window.__file__).resolve().parent / "qml"

_SUBPROCESS_SCRIPT = """
from PySide6.QtGui import QFont, QFontInfo, QFontMetrics, QGuiApplication

from napos.ui.window import MONO_FONT_FAMILY, use_bundled_font

app = QGuiApplication([])
default_family = use_bundled_font()
assert default_family == "Inter", f"expected Inter default font, got {default_family!r}"
assert app.font().family() == "Inter", f"expected QGuiApplication font Inter, got {app.font().family()!r}"

mono = QFont(MONO_FONT_FAMILY)
mono.setPixelSize(15)
info = QFontInfo(mono)
assert info.family() == MONO_FONT_FAMILY, f"expected {MONO_FONT_FAMILY!r}, resolved {info.family()!r}"
assert info.fixedPitch() is True, f"expected fixedPitch=True for {info.family()!r}"

metrics = QFontMetrics(mono)
narrow = metrics.horizontalAdvance("iiii")
wide = metrics.horizontalAdvance("WWWW")
assert narrow > 0 and narrow == wide, f"expected equal advance for iiii ({narrow}) and WWWW ({wide})"

receipt_lines = (
    "Bread loaf  \\u00d7 1                      $6.50",
    "Receipt #104  \\u00b7  Alex     2026-12-27 14:20",
    "i" * 42,
    "W" * 42,
)
assert all(len(line) == 42 for line in receipt_lines)
widths = [metrics.horizontalAdvance(line) for line in receipt_lines]
assert len(set(widths)) == 1, f"expected identical 42-column line widths at 15px, got {widths}"
"""


def test_bundled_monospace_font_is_fixed_pitch_with_empty_fontconfig(tmp_path: Path) -> None:
    empty_fontconfig = tmp_path / "empty-fonts.conf"
    empty_fontconfig.write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n<fontconfig></fontconfig>\n',
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "FONTCONFIG_FILE": str(empty_fontconfig),
    }
    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_use_bundled_font_raises_when_monospace_font_fails_to_load(
    qt_app: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app is not None
    calls: list[str] = []

    def fake_add_font(path: str) -> int:
        calls.append(Path(path).name)
        if Path(path).name == "JetBrainsMono-Regular.ttf":
            return -1
        return 0

    monkeypatch.setattr(ui_window.QFontDatabase, "addApplicationFont", fake_add_font)
    monkeypatch.setattr(ui_window.QFontDatabase, "applicationFontFamilies", lambda _n: ["Inter"])

    with pytest.raises(RuntimeError, match=r"JetBrainsMono-Regular\.ttf"):
        ui_window.use_bundled_font()
    assert calls == ["Inter-Regular.otf", "Inter-Bold.otf", "JetBrainsMono-Regular.ttf"]


def test_receipt_preview_qml_uses_theme_mono_font_and_ships_licenses() -> None:
    theme_text = (QML_DIR / "Theme.qml").read_text(encoding="utf-8")
    assert f'readonly property string monoFont: "{ui_window.MONO_FONT_FAMILY}"' in theme_text

    for name in (
        "BarcodePreview.qml",
        "BrandingScreen.qml",
        "ReceiptPreviewModal.qml",
        "ShopScreen.qml",
    ):
        qml_text = (QML_DIR / name).read_text(encoding="utf-8")
        assert "font.family: Theme.monoFont" in qml_text

    for qml_file in sorted(QML_DIR.rglob("*.qml")):
        qml_text = qml_file.read_text(encoding="utf-8")
        assert "Theme.receiptFamily" not in qml_text, f"{qml_file.name} still references Theme.receiptFamily"
        assert 'font.family: "monospace"' not in qml_text, f'{qml_file.name} still uses font.family: "monospace"'
        assert "font.family: 'monospace'" not in qml_text, f"{qml_file.name} still uses font.family: 'monospace'"

    assert (ui_window.FONTS / "LICENSE.txt").is_file()
    assert (ui_window.FONTS / "OFL-JetBrainsMono.txt").is_file()
