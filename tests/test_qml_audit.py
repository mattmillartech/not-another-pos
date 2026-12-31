"""Static QML audit of touch target sizes and of the contrast of control borders."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import open_past_setup
from ui_helpers import admin

from napos.ui.controller import Controller
from napos.ui.window import make_view

QML_DIR = Path(__file__).resolve().parent.parent / "src" / "napos" / "ui" / "qml"
DEFAULT_BTN_HEIGHT = 56
DEFAULT_BTN_WIDTH = 120
MIN_TARGET_PX = 48
MIN_PRIMARY_HEIGHT_PX = 64
MIN_BOUNDARY_CONTRAST = 3.0

# What controls lie on.
CANVAS_BG = "#eef1f4"
CARD_BG = "#ffffff"

MESSAGES: list[str] = []


def _relative_luminance(hex_color: str) -> float:
    raw = hex_color.lstrip("#")
    assert len(raw) == 6, hex_color
    channels = [int(raw[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast_ratio(first: str, second: str) -> float:
    l1, l2 = _relative_luminance(first), _relative_luminance(second)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _iter_btn_blocks(text: str) -> list[tuple[int, str]]:
    """Return (1-based line number, top-level block text) for each Btn { ... } declaration."""
    blocks: list[tuple[int, str]] = []
    pos = 0
    while pos < len(text):
        match = re.search(r"\bBtn\s*\{", text[pos:])
        if not match:
            break
        start = pos + match.start()
        brace = pos + match.end() - 1
        depth = 0
        idx = brace
        while idx < len(text):
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            idx += 1
        line_no = text[:start].count("\n") + 1
        blocks.append((line_no, text[start : idx + 1]))
        pos = brace + 1
    return blocks


def _top_level_props(block: str) -> dict[str, str]:
    """Extract simple property assignments at depth 1 inside a QML block."""
    body = block[block.index("{") + 1 : block.rindex("}")]
    # Strip nested brace blocks (e.g. onTapped: { ... }) so only Btn's own properties remain.
    cleaned: list[str] = []
    depth = 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif depth == 0:
            cleaned.append(ch)
    flat = "".join(cleaned)
    props: dict[str, str] = {}
    for match in re.finditer(r"(?:^|[;\n])\s*(width|height|primary|reason)\s*:\s*([^;\n]+)", flat):
        props[match.group(1)] = match.group(2).strip()
    return props


def _local_int_props(text: str) -> dict[str, int]:
    """Parse local integer property declarations (e.g. `readonly property int footerHeight: 72`)."""
    return {
        match.group(1): int(match.group(2))
        for match in re.finditer(r"(?:readonly\s+)?property\s+int\s+(\w+)\s*:\s*(\d+)", text)
    }


def _resolve_dim(raw: str | None, default: int, local_ints: dict[str, int]) -> int | None:
    if raw is None:
        return default
    if raw.isdigit():
        return int(raw)
    name = raw.rsplit(".", 1)[-1]
    if re.fullmatch(r"\w+", name) and name in local_ints:
        return local_ints[name]
    return None


def test_static_qml_btn_target_sizes_and_primary_heights() -> None:
    """Every Btn must be >= 48x48px, every primary: true Btn >= 64px tall."""
    undersized: list[str] = []
    undersized_primary: list[str] = []

    for path in sorted(QML_DIR.glob("*.qml")):
        text = path.read_text(encoding="utf-8")
        local_ints = _local_int_props(text)
        for line_no, block in _iter_btn_blocks(text):
            props = _top_level_props(block)
            h_raw = props.get("height")
            w_raw = props.get("width")
            height = _resolve_dim(h_raw, DEFAULT_BTN_HEIGHT, local_ints)
            width = _resolve_dim(w_raw, DEFAULT_BTN_WIDTH, local_ints)
            loc = f"{path.name}:{line_no}"

            if height is not None and height < MIN_TARGET_PX:
                undersized.append(f"{loc} height={height}")
            if width is not None and width < MIN_TARGET_PX:
                undersized.append(f"{loc} width={width}")
            if props.get("primary") == "true" and (height is None or height < MIN_PRIMARY_HEIGHT_PX):
                undersized_primary.append(f"{loc} height={h_raw or DEFAULT_BTN_HEIGHT}")

    assert not undersized, f"Buttons below {MIN_TARGET_PX}px: {undersized}"
    assert not undersized_primary, f"primary: true buttons below {MIN_PRIMARY_HEIGHT_PX}px: {undersized_primary}"


def _theme_tokens() -> tuple[dict[str, str], dict[str, int]]:
    """Parse color and int tokens declared in Theme.qml."""
    theme_qml = (QML_DIR / "Theme.qml").read_text(encoding="utf-8")
    colors = {
        match.group(1): match.group(2).lower()
        for match in re.finditer(r'(?:readonly\s+)?property\s+color\s+(\w+)\s*:\s*"(#[0-9a-fA-F]{6})"', theme_qml)
    }
    ints = {
        match.group(1): int(match.group(2))
        for match in re.finditer(r"readonly\s+property\s+int\s+(\w+)\s*:\s*(\d+)", theme_qml)
    }
    return colors, ints


@pytest.mark.parametrize(
    "token", ["border", "primaryEdge", "selectedEdge", "dangerEdge", "danger", "warningBorder", "successBorder"]
)
def test_the_border_colours_that_mark_a_control_or_an_alert_stand_out(token: str) -> None:
    """WCAG 1.4.11 asks 3:1 between a boundary and what it lies on."""
    colors, _ = _theme_tokens()
    for surface in (CANVAS_BG, CARD_BG):
        assert _contrast_ratio(colors[token], surface) >= MIN_BOUNDARY_CONTRAST, (token, surface)


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


def _walk(item: QQuickItem) -> list[QQuickItem]:
    found = [item]
    for child in item.childItems():
        found.extend(_walk(child))
    return found


def _visible_labels(view: QQuickView) -> list[tuple[str, QRectF, int]]:
    QTest.qWait(50)
    out: list[tuple[str, QRectF, int]] = []
    for item in _walk(view.rootObject()):
        if not item.isVisible():
            continue
        if item.metaObject().className().startswith(("QQuickText", "Label_")) and item.property("text"):
            wide, high = item.property("contentWidth"), item.property("contentHeight")
            across, down, size = (
                QQmlExpression(qmlContext(item), item, name).evaluate()[0]
                for name in ("effectiveHorizontalAlignment", "verticalAlignment", "fontInfo.pixelSize")
            )
            left = {2: 1.0, 4: 0.5}.get(across, 0.0) * (item.width() - wide)
            top = {64: 1.0, 128: 0.5}.get(down, 0.0) * (item.height() - high)
            rect = item.mapRectToScene(QRectF(left, top, wide, high))
            out.append((item.property("text"), rect, size))
    return out


def _assert_no_overlap(items: list[tuple[str, QRectF, int]]) -> None:
    for i, (text_a, rect_a, _) in enumerate(items):
        assert QRectF(0, 0, 1024, 768).contains(rect_a), (text_a, rect_a)
        for text_b, rect_b, _ in items[i + 1 :]:
            shared = rect_a.intersected(rect_b)
            assert shared.width() <= 1 or shared.height() <= 4, (text_a, rect_a, text_b, rect_b)


def test_runtime_header_backup_pill_fits_with_banner_on_sell_and_admin(app: QGuiApplication, tmp_path: Path) -> None:
    """Backup warning pill with vertical padding fits inside the 56px header alongside TRIAL banner on Sell and Admin."""
    till, _ = open_past_setup(tmp_path / "till")
    controller = Controller(till)
    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    try:
        controller.start("Alex")
        assert controller.view["banner"] != ""
        assert controller.view["backupWarning"] == "NO BACKUP SET UP"
        for screen_name in ("sell", "admin"):
            if screen_name == "admin":
                admin(controller, "admin")
            labels = _visible_labels(view)
            header_labels = [(t, r, s) for t, r, s in labels if r.top() < 56]
            assert any(t == "NO BACKUP SET UP" for t, _, _ in header_labels), header_labels
            for text, rect, size in header_labels:
                assert rect.top() >= 0 and rect.bottom() <= 56, (screen_name, text, rect)
                assert size >= 14, (screen_name, text, size)
            _assert_no_overlap(header_labels)
    finally:
        view.setSource(QUrl())
        view.close()
        controller.close()
        till.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def test_the_product_marking_panel_has_full_size_targets(app: QGuiApplication) -> None:
    controller = Controller()
    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    try:
        controller.start("Alex")
        admin(controller, "methods")
        controller.methods.methodPick("Voucher")
        controller.methods.methodOpenMarking()
        _assert_no_overlap(_visible_labels(view))
        buttons = [
            item
            for item in _walk(view.rootObject())
            if item.isVisible() and item.metaObject().className().startswith("Btn_")
        ]
        done = [item for item in buttons if item.property("text") == "Done"]
        assert len(done) == 1 and done[0].height() >= MIN_PRIMARY_HEIGHT_PX
        small = [(b.property("text"), b.height()) for b in buttons if b.height() < MIN_TARGET_PX]
        assert not small
    finally:
        view.setSource(QUrl())
        view.close()
        controller.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def test_lint_qml_finds_core_metatypes_on_linux_and_windows_layouts(tmp_path: Path) -> None:
    import importlib.util

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "lint_qml.py"
    spec = importlib.util.spec_from_file_location("lint_qml", script_path)
    assert spec is not None and spec.loader is not None
    lint_qml = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint_qml)

    # Installed environment resolves cleanly.
    assert lint_qml.find_core_metatypes().is_file()

    # Linux/macOS wheel layout: PySide6/Qt/metatypes/qt6core_metatypes.json
    linux_pkg = tmp_path / "linux_pyside"
    linux_meta = linux_pkg / "Qt" / "metatypes" / "qt6core_metatypes.json"
    linux_meta.parent.mkdir(parents=True)
    linux_meta.write_text("[]", encoding="utf-8")
    assert lint_qml.find_core_metatypes(arch_data_path=tmp_path / "missing", pyside_dir=linux_pkg) == linux_meta

    # Windows wheel layout: PySide6/metatypes/qt6core_relwithdebinfo_metatypes.json (no Qt/ subdir)
    win_pkg = tmp_path / "win_pyside"
    win_meta = win_pkg / "metatypes" / "qt6core_relwithdebinfo_metatypes.json"
    win_meta.parent.mkdir(parents=True)
    win_meta.write_text("[]", encoding="utf-8")
    assert lint_qml.find_core_metatypes(arch_data_path=win_pkg, pyside_dir=win_pkg) == win_meta
    assert lint_qml.find_core_metatypes(arch_data_path=tmp_path / "missing", pyside_dir=win_pkg) == win_meta

    with pytest.raises(FileNotFoundError):
        lint_qml.find_core_metatypes(arch_data_path=tmp_path / "none1", pyside_dir=tmp_path / "none2")
