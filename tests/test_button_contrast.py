"""Button text and outlines stay readable in every state (WCAG 1.4.3 and 1.4.11)."""

import re
from pathlib import Path

import pytest

THEME = (Path(__file__).parent.parent / "src" / "napos" / "ui" / "qml" / "Theme.qml").read_text()
COLOURS = dict(re.findall(r'property color (\w+): "#([0-9a-f]{6})"', THEME))


def _light(name: str) -> float:
    parts = (int(COLOURS[name][i : i + 2], 16) / 255 for i in (0, 2, 4))
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _ratio(one: str, other: str) -> float:
    high, low = sorted((_light(one), _light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize(
    ("text", "face"),
    [
        ("textPrimary", "surface"),
        ("textPrimary", "surfacePressed"),
        ("textOnDark", "primary"),
        ("textOnDark", "primaryPressed"),
        ("textOnDark", "selected"),
        ("textOnDark", "selectedPressed"),
        ("danger", "surface"),
        ("danger", "dangerSurfacePressed"),
        ("textOnDark", "danger"),
        ("textOnDark", "dangerPressed"),
        ("textDisabled", "surfaceDisabled"),
        ("textPrimary", "surfaceSelected"),
        ("textPrimary", "surfaceSelectedPressed"),
        ("warningText", "warningSurface"),
        ("warningText", "warningSurfacePressed"),
        ("danger", "dangerSurface"),
    ],
)
def test_button_text_contrast(text: str, face: str) -> None:
    assert _ratio(text, face) >= 4.5


def test_button_outline_stands_off_the_screen() -> None:
    assert _ratio("border", "canvasBg") >= 3


@pytest.mark.parametrize("surface", ["canvasBg", "surface", "warningSurface"])
def test_warning_border_stands_out_against_surfaces(surface: str) -> None:
    assert _ratio("warningBorder", surface) >= 3


@pytest.mark.parametrize("surface", ["canvasBg", "surface"])
def test_scrollbar_thumb_stands_out_against_surfaces(surface: str) -> None:
    assert _ratio("scrollbarThumb", surface) >= 3
