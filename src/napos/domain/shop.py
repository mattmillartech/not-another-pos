"""Shop identity, receipt text, explicit identity field tokens, and regional cash rounding settings."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .money import CASH_STEPS

MAX_HEADER_LINES = 2


@dataclass(frozen=True)
class IdentityToken:
    """One explicitly supported shop identity placeholder for receipt text."""

    key: str
    token: str
    label: str
    description: str


IDENTITY_TOKENS: tuple[IdentityToken, ...] = (
    IdentityToken("name", "{shop_name}", "Full name", "Default shop name on receipts"),
    IdentityToken("short_name", "{short_name}", "Short name", "Compact name for clerk header"),
    IdentityToken("phone", "{phone}", "Phone", "Shop phone number"),
    IdentityToken("website", "{website}", "Website", "Shop website URL"),
    IdentityToken("address", "{address}", "Address", "Street or mailing address"),
    IdentityToken("social", "{social}", "Social", "Social handle or profile URL"),
)

_TOKEN_TO_KEY: dict[str, str] = {entry.token: entry.key for entry in IDENTITY_TOKENS}
_SUPPORTED_TOKEN_RE = re.compile("|".join(re.escape(entry.token) for entry in IDENTITY_TOKENS))
_SEGMENT_SEPARATOR_RE = re.compile(r"(\s+[·|/\u2014-]\s+|,\s+)")


def has_control_char(value: str, *, allow_newlines: bool = False) -> bool:
    """Return True if value contains C0/DEL/C1 control characters (optionally allowing CR/LF)."""
    for ch in value:
        code = ord(ch)
        if allow_newlines and ch in ("\n", "\r"):
            continue
        if code < 32 or code == 127 or 0x80 <= code <= 0x9F:
            return True
    return False


def resolve_identity_text(template: str, profile: ShopProfile) -> str:
    """Resolve explicit supported identity tokens in a single receipt line.

    - Literal text without supported tokens is preserved verbatim.
    - Supported tokens are substituted in a single pass (never recursively).
    - When a separator-delimited segment references optional token(s) that are all unset,
      that segment and its adjacent separator are omitted cleanly (no blank lines,
      dangling separators, or unresolved tokens).
    """
    if not template or not _SUPPORTED_TOKEN_RE.search(template):
        return template

    clean = profile.normalized()
    values: dict[str, str] = {
        "{shop_name}": clean.name,
        "{short_name}": clean.short_name,
        "{phone}": clean.phone,
        "{website}": clean.website,
        "{address}": clean.address,
        "{social}": clean.social,
    }

    parts = _SEGMENT_SEPARATOR_RE.split(template)
    # parts alternates: [seg0, sep1, seg1, sep2, seg2, ...]
    surviving: list[tuple[str, str]] = []
    for idx in range(0, len(parts), 2):
        segment = parts[idx]
        leading_sep = parts[idx - 1] if idx > 0 else ""
        matches = list(_SUPPORTED_TOKEN_RE.finditer(segment))
        if not matches:
            kept = " ".join(segment.split())
            if kept:
                surviving.append((leading_sep, kept))
            continue

        any_value = any(bool(values[match.group(0)]) for match in matches)
        if not any_value:
            continue

        replaced = _SUPPORTED_TOKEN_RE.sub(lambda m: values[m.group(0)], segment)
        kept = " ".join(replaced.split())
        if kept:
            surviving.append((leading_sep, kept))

    if not surviving:
        return ""

    out: list[str] = [surviving[0][1]]
    for leading_sep, text in surviving[1:]:
        out.append(leading_sep or " \u00b7 ")
        out.append(text)
    return "".join(out)


@dataclass(frozen=True)
class ShopProfile:
    """The shop's structured identity, receipt header/footer text, and cash rounding rule."""

    name: str = ""
    receipt_header: str = ""
    receipt_footer: str = ""
    cash_step: int = 1
    short_name: str = ""
    phone: str = ""
    website: str = ""
    address: str = ""
    social: str = ""

    @property
    def clerk_header_name(self) -> str:
        """Compact name for the clerk SellScreen header, falling back to full name."""
        short = " ".join(self.short_name.split())
        return short or " ".join(self.name.split())

    @property
    def header_lines(self) -> tuple[str, ...]:
        """Non-empty raw plain-text header lines, in order."""
        return tuple(clean for raw in self.receipt_header.splitlines() if (clean := " ".join(raw.split())))

    @property
    def resolved_header_lines(self) -> tuple[str, ...]:
        """Non-empty resolved receipt header lines with explicit identity tokens substituted."""
        resolved: list[str] = []
        for line in self.header_lines:
            rendered = resolve_identity_text(line, self)
            if rendered:
                resolved.append(rendered)
        return tuple(resolved)

    @property
    def resolved_footer(self) -> str:
        """Resolved receipt footer with explicit identity tokens substituted (empty if unset)."""
        footer = " ".join(self.receipt_footer.split())
        if not footer:
            return ""
        return resolve_identity_text(footer, self)

    def identity_value(self, key: str) -> str:
        """Return the normalized value for a supported identity token key."""
        if key not in _TOKEN_TO_KEY.values():
            return ""
        return " ".join(str(getattr(self, key, "")).split())

    def normalized(self) -> ShopProfile:
        """Return a copy with whitespace cleaned and empty header lines omitted."""
        lines = self.header_lines
        return ShopProfile(
            name=" ".join(self.name.split()),
            receipt_header="\n".join(lines),
            receipt_footer=" ".join(self.receipt_footer.split()),
            cash_step=self.cash_step,
            short_name=" ".join(self.short_name.split()),
            phone=" ".join(self.phone.split()),
            website=" ".join(self.website.split()),
            address=" ".join(self.address.split()),
            social=" ".join(self.social.split()),
        )

    def check(self) -> None:
        if isinstance(self.cash_step, bool) or self.cash_step not in CASH_STEPS:
            raise ValueError(f"cash rounding step must be one of {CASH_STEPS}")
        for label, value in (
            ("shop name", self.name),
            ("short name", self.short_name),
            ("phone", self.phone),
            ("website", self.website),
            ("address", self.address),
            ("social", self.social),
            ("receipt footer", self.receipt_footer),
        ):
            if "\n" in value or "\r" in value:
                raise ValueError(f"{label} must be a single line")
            if has_control_char(value):
                raise ValueError(f"{label} contains unsupported control characters")
        if has_control_char(self.receipt_header, allow_newlines=True):
            raise ValueError("receipt header contains unsupported control characters")
        if len(self.header_lines) > MAX_HEADER_LINES:
            raise ValueError(f"receipt header can have at most {MAX_HEADER_LINES} lines")
