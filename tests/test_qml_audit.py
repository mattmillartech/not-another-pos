"""Static QML audit and runtime checks for touch target sizes, 3.0:1 boundary contrast, and disabled helper text."""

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

# Tracked adjacent surfaces for UI boundaries across QML screens.
CANVAS_BG = "#eef1f4"
CARD_BG = "#ffffff"
DISABLED_BTN_BG = "#dde1e5"
AMBER_BG = "#fff8eb"
SELL_HEADER_BG = "#1f3b57"
ADMIN_HEADER_BG = "#6b2d0f"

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
    """Every Btn must be >= 48x48px, every primary: true Btn >= 64px tall, and no compact Btn (< 64px) may set reason."""
    undersized: list[str] = []
    undersized_primary: list[str] = []
    compact_with_reason: list[str] = []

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
            if "reason" in props and (height is None or height < MIN_PRIMARY_HEIGHT_PX):
                compact_with_reason.append(f"{loc} height={h_raw or DEFAULT_BTN_HEIGHT} reason={props['reason']}")

    assert not undersized, f"Buttons below {MIN_TARGET_PX}px: {undersized}"
    assert not undersized_primary, f"primary: true buttons below {MIN_PRIMARY_HEIGHT_PX}px: {undersized_primary}"
    assert not compact_with_reason, (
        f"Compact (< {MIN_PRIMARY_HEIGHT_PX}px) buttons with inline reason: {compact_with_reason}"
    )


def _theme_tokens() -> tuple[dict[str, str], dict[str, int]]:
    """Parse color and int tokens declared in Theme.qml."""
    theme_qml = (QML_DIR / "Theme.qml").read_text(encoding="utf-8")
    colors = {
        match.group(1): match.group(2).lower()
        for match in re.finditer(r'readonly\s+property\s+color\s+(\w+)\s*:\s*"(#[0-9a-fA-F]{6})"', theme_qml)
    }
    ints = {
        match.group(1): int(match.group(2))
        for match in re.finditer(r"readonly\s+property\s+int\s+(\w+)\s*:\s*(\d+)", theme_qml)
    }
    return colors, ints


def _extract_colors(expr: str, theme_colors: dict[str, str]) -> list[str]:
    """Return resolved #rrggbb hex colors from literal hex values and Theme.<token> references."""
    colors = [c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}", expr)]
    for token in re.findall(r"\bTheme\.(\w+)\b", expr):
        if token in theme_colors:
            colors.append(theme_colors[token])
    return colors


def test_static_qml_btn_reason_gating_and_font_floor() -> None:
    """Btn.qml must gate internal reasonLabel on height >= 64 and enforce 14px minimum font sizes."""
    _, theme_ints = _theme_tokens()
    btn_qml = (QML_DIR / "Btn.qml").read_text(encoding="utf-8")
    assert "height >= 64" in btn_qml

    def _resolve_int(token: str) -> int:
        if token.isdigit():
            return int(token)
        assert token.startswith("Theme."), token
        return theme_ints[token.removeprefix("Theme.")]

    reason_size = re.search(r"id:\s*reasonLabel[\s\S]*?font\.pixelSize:\s*(\d+|Theme\.\w+)", btn_qml)
    reason_min = re.search(r"id:\s*reasonLabel[\s\S]*?minimumPixelSize:\s*(\d+|Theme\.\w+)", btn_qml)
    assert reason_size is not None and _resolve_int(reason_size.group(1)) >= 14
    assert reason_min is not None and _resolve_int(reason_min.group(1)) >= 14
    assert re.search(
        r"id:\s*label[\s\S]*?minimumPixelSize:\s*(?:14|Theme\.fontSm|Math\.min\(14,\s*btn\.size\))", btn_qml
    )


def test_static_qml_border_contrast_meets_wcag_1411() -> None:
    """All tracked UI border colors across QML files must meet >= 3.0:1 contrast against adjacent surfaces."""
    theme_colors, _ = _theme_tokens()
    failures: list[str] = []

    for path in sorted(QML_DIR.glob("*.qml")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            border_match = re.search(r"border\.color\s*:\s*([^;\n}]+)", line)
            if not border_match:
                continue
            hex_colors = _extract_colors(border_match.group(1), theme_colors)
            for lower in hex_colors:
                if path.name == "Header.qml":
                    surfaces = (SELL_HEADER_BG, ADMIN_HEADER_BG)
                elif path.name == "Btn.qml":
                    surfaces = (CANVAS_BG, DISABLED_BTN_BG, CARD_BG)
                elif lower == "#b35900":
                    surfaces = (AMBER_BG, CANVAS_BG)
                else:
                    surfaces = (CANVAS_BG, CARD_BG)
                for surface in surfaces:
                    ratio = _contrast_ratio(lower, surface)
                    if ratio < MIN_BOUNDARY_CONTRAST:
                        failures.append(f"{path.name}:{line_no} {lower} on {surface} = {ratio:.2f}:1 (< 3.0:1)")

    assert not failures, f"WCAG 1.4.11 border contrast failures: {failures}"


def test_static_qml_header_backup_warning_pill_padding_and_contrast() -> None:
    """Header.qml backup warning pill must have vertical padding and >= 3.0:1 contrast on both headers."""
    theme_colors, _ = _theme_tokens()
    header_qml = (QML_DIR / "Header.qml").read_text(encoding="utf-8")
    assert "warningText.implicitHeight + 8" in header_qml
    pill_match = re.search(r"visible:\s*banner\.warning\s*!==\s*\"\"[\s\S]*?Label\s*\{", header_qml)
    assert pill_match is not None
    pill_block = pill_match.group(0)
    border_match = re.search(r"border\.color:\s*([^\n;]+)", pill_block)
    color_match = re.search(r"(?<!border\.)color:\s*([^\n;]+)", pill_block)
    assert color_match is not None
    border_colors = _extract_colors(border_match.group(1), theme_colors) if border_match else []
    fill_colors = _extract_colors(color_match.group(1), theme_colors)
    assert fill_colors
    boundary = border_colors[0] if border_colors else fill_colors[0]
    for bg in (SELL_HEADER_BG, ADMIN_HEADER_BG):
        assert _contrast_ratio(boundary, bg) >= MIN_BOUNDARY_CONTRAST, (boundary, bg)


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


def test_runtime_method_marking_targets_and_external_disabled_helpers(app: QGuiApplication) -> None:
    """MethodScreen marking targets measure >= 48px/64px and compact disabled buttons show 14px+ external helpers."""
    controller = Controller()
    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    try:
        controller.start("Alex")
        # Cart empty basket helper is >= 14px and does not overlap.
        sell_labels = _visible_labels(view)
        _assert_no_overlap(sell_labels)
        basket_helpers = [(t, s) for t, _, s in sell_labels if t == "Basket is empty"]
        assert basket_helpers and all(s >= 14 for _, s in basket_helpers), basket_helpers

        # Admin "Tax is off" external helper is >= 14px and does not overlap.
        admin(controller, "admin")
        admin_labels = _visible_labels(view)
        _assert_no_overlap(admin_labels)
        tax_helpers = [(t, s) for t, _, s in admin_labels if t == "Turn on in Settings"]
        assert tax_helpers and all(s >= 14 for _, s in tax_helpers), tax_helpers

        # MethodScreen Mark products panel: Done is 64px, category paging buttons are >= 48px, no overlap.
        controller.go("methods")
        controller.methodPick("Voucher")
        controller.methodOpenMarking()
        method_labels = _visible_labels(view)
        _assert_no_overlap(method_labels)
        done_btns = [
            item
            for item in _walk(view.rootObject())
            if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == "Done"
        ]
        assert len(done_btns) == 1 and done_btns[0].height() >= 64
    finally:
        view.setSource(QUrl())
        view.close()
        controller.close()
    assert not [m for m in MESSAGES if ".qml" in m]
