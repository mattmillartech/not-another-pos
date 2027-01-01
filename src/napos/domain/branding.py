"""Curated theme presets, shared design tokens, and merchant branding settings."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

DEFAULT_THEME_KEY = "default"
MAX_STORED_LOGO_BYTES = 512 * 1024  # normalized PNG stored in settings and local branding directory


@dataclass(frozen=True)
class ThemePreset:
    """One curated, accessible palette mapped to Theme.qml color tokens."""

    key: str
    name: str
    description: str
    swatches: tuple[str, str, str, str]
    tokens: dict[str, str]


_BASE_STATUS_AND_SCRIMS: dict[str, str] = {
    "danger": "#a3261b",
    "dangerPressed": "#871f16",
    "dangerEdge": "#6f1912",
    "dangerSurface": "#fdf0ee",
    "dangerSurfacePressed": "#fbe9e7",
    "dangerBorder": "#f5c2be",
    "warningSurface": "#fff8eb",
    "warningSurfacePressed": "#fde7c4",
    "warningBanner": "#fff3cd",
    "warningBorder": "#b35900",
    "warningText": "#8a4b08",
    "successSurface": "#edf7ed",
    "successBorder": "#2e7d32",
    "successText": "#1f5c24",
    "bannerHighlight": "#ffd76a",
    "textOnDark": "#ffffff",
    "scrimModal": "#99000000",
    "scrimBusy": "#66000000",
}


THEME_PRESETS: tuple[ThemePreset, ...] = (
    ThemePreset(
        key="default",
        name="Classic NAPOS",
        description="Default slate and forest green palette.",
        swatches=("#1f3b57", "#14633f", "#6b2d0f", "#eef1f4"),
        tokens={
            **_BASE_STATUS_AND_SCRIMS,
            "windowBg": "#20262c",
            "canvasBg": "#eef1f4",
            "surface": "#ffffff",
            "surfaceMuted": "#f4f6f8",
            "surfacePressed": "#dbe2e9",
            "surfaceDisabled": "#dde1e5",
            "surfaceSelected": "#dce6ef",
            "surfaceSelectedPressed": "#c9d8e6",
            "surfaceRowAlt": "#e6eaee",
            "primary": "#14633f",
            "primaryPressed": "#0f4e32",
            "primaryEdge": "#0b3d27",
            "selected": "#1f3b57",
            "selectedPressed": "#162b40",
            "selectedEdge": "#12273b",
            "adminHeader": "#6b2d0f",
            "disabledBorder": "#8b949e",
            "textPrimary": "#16202a",
            "textSecondary": "#374151",
            "textMuted": "#4a545e",
            "textSubtle": "#5b6670",
            "textDisabled": "#4f5862",
            "border": "#6b7580",
            "borderSubtle": "#c3cad1",
            "divider": "#d8dee4",
        },
    ),
    ThemePreset(
        key="berry_hut",
        name="Berry Hut",
        description="A generic berry red, fresh green, and warm neutral palette. No merchant logo is bundled.",
        swatches=("#7d1c3d", "#1b6b3a", "#4e182b", "#f4efea"),
        tokens={
            **_BASE_STATUS_AND_SCRIMS,
            "windowBg": "#291b20",
            "canvasBg": "#f4efea",
            "surface": "#ffffff",
            "surfaceMuted": "#f8f5f1",
            "surfacePressed": "#e8dfd8",
            "surfaceDisabled": "#e4ded9",
            "surfaceSelected": "#f2dfe6",
            "surfaceSelectedPressed": "#e6cad4",
            "surfaceRowAlt": "#ede6df",
            "primary": "#1b6b3a",
            "primaryPressed": "#14542d",
            "primaryEdge": "#0e3f21",
            "selected": "#7d1c3d",
            "selectedPressed": "#631530",
            "selectedEdge": "#4c0f24",
            "adminHeader": "#4e182b",
            "danger": "#b32400",
            "dangerPressed": "#8f1d00",
            "dangerEdge": "#6e1600",
            "disabledBorder": "#8f857e",
            "textPrimary": "#22191c",
            "textSecondary": "#3f3337",
            "textMuted": "#57494e",
            "textSubtle": "#63555a",
            "textDisabled": "#574d50",
            "border": "#726468",
            "borderSubtle": "#cfc4be",
            "divider": "#e0d7d1",
        },
    ),
    ThemePreset(
        key="harbour_slate",
        name="Harbour Slate",
        description="Deep coastal blue, crisp mist canvas, and indigo admin bar.",
        swatches=("#1b3554", "#155785", "#3c2a63", "#edf2f7"),
        tokens={
            **_BASE_STATUS_AND_SCRIMS,
            "windowBg": "#1b2430",
            "canvasBg": "#edf2f7",
            "surface": "#ffffff",
            "surfaceMuted": "#f3f7fa",
            "surfacePressed": "#d7e3ee",
            "surfaceDisabled": "#dce3ea",
            "surfaceSelected": "#d9e7f4",
            "surfaceSelectedPressed": "#c5daed",
            "surfaceRowAlt": "#e3ebf2",
            "primary": "#155785",
            "primaryPressed": "#104469",
            "primaryEdge": "#0c3552",
            "selected": "#1b3554",
            "selectedPressed": "#13273f",
            "selectedEdge": "#0d1d30",
            "adminHeader": "#3c2a63",
            "disabledBorder": "#8894a1",
            "textPrimary": "#13202e",
            "textSecondary": "#334354",
            "textMuted": "#475769",
            "textSubtle": "#556678",
            "textDisabled": "#4c5a69",
            "border": "#657485",
            "borderSubtle": "#c1cdd9",
            "divider": "#d5dfe8",
        },
    ),
    ThemePreset(
        key="meadow_earth",
        name="Meadow Earth",
        description="Warm espresso, pine green, and soft linen neutrals.",
        swatches=("#4a3525", "#245e36", "#7a3318", "#f3f1eb"),
        tokens={
            **_BASE_STATUS_AND_SCRIMS,
            "windowBg": "#24201b",
            "canvasBg": "#f3f1eb",
            "surface": "#ffffff",
            "surfaceMuted": "#f7f5f0",
            "surfacePressed": "#e5e0d5",
            "surfaceDisabled": "#e2dfd7",
            "surfaceSelected": "#ebe2d5",
            "surfaceSelectedPressed": "#ddd0be",
            "surfaceRowAlt": "#eae6dc",
            "primary": "#245e36",
            "primaryPressed": "#1b4a2a",
            "primaryEdge": "#13381f",
            "selected": "#4a3525",
            "selectedPressed": "#38271b",
            "selectedEdge": "#2a1d14",
            "adminHeader": "#7a3318",
            "disabledBorder": "#8c867a",
            "textPrimary": "#1f1c18",
            "textSecondary": "#3d3730",
            "textMuted": "#544d44",
            "textSubtle": "#61594f",
            "textDisabled": "#544e46",
            "border": "#6e675d",
            "borderSubtle": "#ccc6ba",
            "divider": "#ded9ce",
        },
    ),
)

THEME_BY_KEY: dict[str, ThemePreset] = {preset.key: preset for preset in THEME_PRESETS}
# Earlier builds of this branch stored the same palette under crimson_leaf.
_THEME_ALIASES = {"crimson_leaf": "berry_hut"}


def canonical_theme_key(key: object) -> str:
    """Map a stored or selected key onto a curated preset, or Classic NAPOS."""
    text = key.strip() if isinstance(key, str) else ""
    text = _THEME_ALIASES.get(text, text)
    return text if text in THEME_BY_KEY else DEFAULT_THEME_KEY


def valid_theme_key(key: str) -> bool:
    """Return True when `key` identifies one of the curated theme presets."""
    text = key.strip() if isinstance(key, str) else ""
    return text in THEME_BY_KEY or text in _THEME_ALIASES


def resolve_theme(key: str) -> ThemePreset:
    """Return the matching theme preset, falling back safely to Classic NAPOS."""
    return THEME_BY_KEY[canonical_theme_key(key)]


def logo_token(logo_png: bytes) -> str:
    """Short content hash for cache-busting merchant logo image URLs."""
    return hashlib.blake2b(logo_png, digest_size=8).hexdigest() if logo_png else ""


@dataclass(frozen=True)
class BrandingSettings:
    """Persisted theme selection and optional local merchant logo configuration."""

    theme: str = DEFAULT_THEME_KEY
    logo_png: bytes = b""
    receipt_logo: bool = False
    header_logo: bool = False

    @property
    def has_logo(self) -> bool:
        return bool(self.logo_png)

    @property
    def logo_hash(self) -> str:
        return logo_token(self.logo_png)

    def normalized(self) -> BrandingSettings:
        """Return a copy with unknown theme keys defaulted and logo toggles cleared when no logo exists."""
        theme = canonical_theme_key(self.theme)
        logo = bytes(self.logo_png) if self.logo_png else b""
        return BrandingSettings(
            theme=theme,
            logo_png=logo,
            receipt_logo=bool(self.receipt_logo) and bool(logo),
            header_logo=bool(self.header_logo) and bool(logo),
        )

    def check(self) -> None:
        if not isinstance(self.theme, str) or not valid_theme_key(self.theme):
            raise ValueError(f"unknown theme preset: {self.theme!r}")
        if not isinstance(self.logo_png, (bytes, bytearray)):
            raise TypeError("logo must be PNG bytes")
        if len(self.logo_png) > MAX_STORED_LOGO_BYTES:
            raise ValueError("logo is too large to store")
        if self.logo_png and not bytes(self.logo_png).startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("stored logo must be a valid PNG")
