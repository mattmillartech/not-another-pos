"""The pictures in docs/screens are the ones the script makes, so none is left behind by a change."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtGui import QGuiApplication, QImage

ROOT = Path(__file__).parent.parent


def test_every_picture_is_made_from_the_real_screens(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    spec = importlib.util.spec_from_file_location("screenshots", ROOT / "scripts" / "screenshots.py")
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    (tmp_path / "old.png").write_bytes(b"a picture of a screen that has gone")
    made = script.make(tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == made
    assert sorted(path.name for path in (ROOT / "docs" / "screens").iterdir()) == made
    first = QImage(str(tmp_path / made[0]))
    assert (first.width(), first.height()) == (1024, 768)
