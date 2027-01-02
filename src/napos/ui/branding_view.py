"""Pure view-model builder for Admin > Settings > Theme & branding."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .. import demo
from ..domain.branding import DEFAULT_THEME_KEY, THEME_PRESETS, BrandingSettings, resolve_theme
from .pictures import PICTURES_PER_PAGE, logo_picker_url, logo_picture_url, receipt_logo_preview_url


def build_branding_view(
    *,
    branding: BrandingSettings,
    active_key: str,
    preview_theme: str | None,
    columns: int,
    shop_name: str,
    header_shop_name: str = "",
    header_lines: Sequence[str],
    clerk_name: str,
    picker_open: bool,
    picker_busy: bool,
    picker_error: str,
    picker_page: int,
    picker_batch_id: int,
    picker_choices: Sequence[tuple[str, bytes]],
) -> dict[str, Any]:
    """Build the QML view dict for BrandingScreen.qml."""
    previewing = preview_theme is not None and preview_theme != branding.theme
    start = picker_page * PICTURES_PER_PAGE
    pages = max(1, (len(picker_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE)
    resolved_shop = shop_name or demo.SHOP
    resolved_header_shop = header_shop_name or resolved_shop
    header_preview = [resolved_shop, *header_lines]
    return {
        "savedTheme": branding.theme,
        "activeTheme": active_key,
        "savedThemeName": resolve_theme(branding.theme).name,
        "activeThemeName": resolve_theme(active_key).name,
        "previewing": previewing,
        "isDefault": branding.theme == DEFAULT_THEME_KEY and not previewing,
        "presets": [
            {
                "key": preset.key,
                "name": preset.name,
                "description": preset.description,
                "swatches": list(preset.swatches),
                "saved": preset.key == branding.theme,
                "active": preset.key == active_key,
            }
            for preset in THEME_PRESETS
        ],
        "hasLogo": branding.has_logo,
        "logoSource": logo_picture_url(branding.logo_png),
        "headerLogo": branding.header_logo,
        "shopName": resolved_shop,
        "headerShopName": resolved_header_shop,
        "clerkName": clerk_name,
        "receiptLogo": branding.receipt_logo,
        "receiptLogoSource": (receipt_logo_preview_url(branding.logo_png, columns) if branding.has_logo else ""),
        "receiptColumns": columns,
        "headerPreview": "\n".join(line for line in header_preview if line),
        "pickerOpen": picker_open,
        "picker": {
            "busy": picker_busy,
            "error": picker_error,
            "page": picker_page,
            "pages": pages,
            "choices": [
                {
                    "name": name,
                    "source": logo_picker_url(picker_batch_id, index, data),
                    "index": index,
                }
                for index, (name, data) in enumerate(picker_choices[start : start + PICTURES_PER_PAGE], start)
            ],
        },
    }
