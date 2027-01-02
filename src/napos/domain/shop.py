"""Shop identity, receipt text, explicit identity field tokens, and regional cash rounding settings."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .money import DEFAULT_CURRENCY, currency_spec

MAX_HEADER_LINES = 2
MAX_SHOP_NAME_LEN = 80
MAX_IDENTITY_FIELD_LEN = 120
MAX_RECEIPT_LINE_LEN = 120
MAX_RECEIPT_HEADER_LEN = MAX_RECEIPT_LINE_LEN * MAX_HEADER_LINES + (MAX_HEADER_LINES - 1)
LEGACY_MAX_SHOP_TEXT_LEN = 160
LEGACY_MAX_HEADER_TEXT_LEN = 320

SHOP_FIELD_MAX_LENGTHS: dict[str, int] = {
    "name": LEGACY_MAX_SHOP_TEXT_LEN,
    "short_name": MAX_SHOP_NAME_LEN,
    "phone": MAX_IDENTITY_FIELD_LEN,
    "website": MAX_IDENTITY_FIELD_LEN,
    "address": MAX_IDENTITY_FIELD_LEN,
    "social": MAX_IDENTITY_FIELD_LEN,
    "receipt_footer": LEGACY_MAX_SHOP_TEXT_LEN,
}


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
_SENTENCE_BOUNDARY_RE = re.compile(r"([.!?])(\s+)")
_COLON_LABEL_SUFFIX_RE = re.compile(r"(?:^|\s)[A-Za-z][A-Za-z0-9./&'-]*:\s*$")
_LEADING_CONJUNCTION_RE = re.compile(r"^\s*(?:or|and|&)\s+", re.IGNORECASE)
_ATTACH_LEFT_PUNCT = ".,;:!?)]"


def _split_sentences(segment: str) -> list[str]:
    """Split a segment into sentence clauses without breaking short label abbreviations like 'Tel.'."""
    clauses: list[str] = []
    start = 0
    for match in _SENTENCE_BOUNDARY_RE.finditer(segment):
        punct = match.group(1)
        end = match.end(1)
        candidate = segment[start:end].strip()
        if punct in ("!", "?") or len(candidate.split()) >= 2:
            if candidate:
                clauses.append(candidate)
            start = match.end()
    tail = segment[start:].strip()
    if tail:
        clauses.append(tail)
    return clauses or [segment]


def has_control_char(value: str, *, allow_newlines: bool = False) -> bool:
    """Return True if value contains C0/DEL/C1 control characters (optionally allowing CR/LF)."""
    for ch in value:
        code = ord(ch)
        if allow_newlines and ch in ("\n", "\r"):
            continue
        if code < 32 or code == 127 or 0x80 <= code <= 0x9F:
            return True
    return False


def _extract_independent_prefix(prefix: str) -> str:
    """Keep independent literal text preceding a short colon label (e.g. 'Thanks for shopping Web: ')."""
    match = _COLON_LABEL_SUFFIX_RE.search(prefix)
    if not match:
        return ""
    before = " ".join(prefix[: match.start()].split())
    # Preserve multi-word independent literal/thank-you phrases while dropping standalone labels like "Phone number:".
    if len(before.split()) >= 2:
        return before
    return ""


def _resolve_clause(clause: str, values: dict[str, str]) -> str:
    """Resolve one sentence/clause within a segment, dropping unset tokens and their labels."""
    matches = list(_SUPPORTED_TOKEN_RE.finditer(clause))
    if not matches:
        return " ".join(clause.split())

    resolved_vals = [values[match.group(0)] for match in matches]
    if not any(resolved_vals):
        return _extract_independent_prefix(clause[: matches[0].start()])

    if all(resolved_vals):
        replaced = _SUPPORTED_TOKEN_RE.sub(lambda m: values[m.group(0)], clause)
        return " ".join(replaced.split())

    gaps: list[str] = [clause[: matches[0].start()]]
    for idx in range(1, len(matches)):
        gaps.append(clause[matches[idx - 1].end() : matches[idx].start()])
    gaps.append(clause[matches[-1].end() :])

    out: list[str] = []
    has_emitted_token = False
    prev_dropped = False
    dropped_joined_prev = False
    dropped_had_leading_space = False
    pending_close = ""

    for idx, val in enumerate(resolved_vals):
        gap = gaps[idx]
        if pending_close:
            stripped_l = gap.lstrip()
            if stripped_l.startswith(pending_close):
                gap = stripped_l[len(pending_close) :]
            pending_close = ""

        if val:
            stripped_conjunction = False
            if prev_dropped and not dropped_joined_prev:
                new_gap = _LEADING_CONJUNCTION_RE.sub("", gap)
                if new_gap != gap:
                    stripped_conjunction = True
                    gap = new_gap
            if out and prev_dropped and not out[-1].endswith(" "):
                if gap:
                    if not gap[0].isspace() and gap[0] not in _ATTACH_LEFT_PUNCT:
                        out.append(" ")
                elif stripped_conjunction or dropped_had_leading_space:
                    out.append(" ")
            out.append(gap)
            out.append(val)
            has_emitted_token = True
            prev_dropped = False
            dropped_joined_prev = False
            dropped_had_leading_space = False
        else:
            if not prev_dropped:
                if has_emitted_token and gap and gap[0] in (")", "]"):
                    out.append(gap[0])
                    gap = gap[1:]
                dropped_joined_prev = has_emitted_token and bool(_LEADING_CONJUNCTION_RE.match(gap))
                dropped_had_leading_space = bool(gap) and gap[0].isspace()
            if idx == 0:
                independent = _extract_independent_prefix(gap)
                if independent:
                    out.append(independent)
                    dropped_had_leading_space = True
            stripped_r = gap.rstrip()
            if stripped_r.endswith("("):
                pending_close = ")"
            elif stripped_r.endswith("["):
                pending_close = "]"
            prev_dropped = True

    tail = gaps[-1]
    if pending_close:
        stripped_l = tail.lstrip()
        if stripped_l.startswith(pending_close):
            tail = stripped_l[len(pending_close) :]
    if tail.strip():
        if (
            out
            and prev_dropped
            and not tail[0].isspace()
            and tail[0] not in _ATTACH_LEFT_PUNCT
            and not out[-1].endswith(" ")
            and dropped_had_leading_space
        ):
            out.append(" ")
        out.append(tail)

    return " ".join("".join(out).split())


def resolve_identity_text(template: str, profile: ShopProfile) -> str:
    """Resolve explicit supported identity tokens in a single receipt line.

    - Literal text without supported tokens is preserved verbatim.
    - Supported tokens are substituted in a single pass (never recursively).
    - When a segment or clause references optional token(s) that are unset, the
      absent optional field, its adjacent label/wrapper, and any dangling separator
      are omitted cleanly while preserving independent literal/thank-you text.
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
        if not _SUPPORTED_TOKEN_RE.search(segment):
            kept = " ".join(segment.split())
            if kept:
                surviving.append((leading_sep, kept))
            continue

        clauses = _split_sentences(segment)
        resolved_clauses = [piece for clause in clauses if (piece := _resolve_clause(clause, values))]
        kept = " ".join(resolved_clauses)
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
    """The shop's structured identity, receipt header/footer text, cash rounding rule, and currency."""

    name: str = ""
    receipt_header: str = ""
    receipt_footer: str = ""
    cash_step: int = 1
    currency_code: str = DEFAULT_CURRENCY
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
        code = self.currency_code.strip().upper() or DEFAULT_CURRENCY
        return ShopProfile(
            name=" ".join(self.name.split()),
            receipt_header="\n".join(lines),
            receipt_footer=" ".join(self.receipt_footer.split()),
            cash_step=self.cash_step,
            currency_code=code,
            short_name=" ".join(self.short_name.split()),
            phone=" ".join(self.phone.split()),
            website=" ".join(self.website.split()),
            address=" ".join(self.address.split()),
            social=" ".join(self.social.split()),
        )

    def check(self) -> None:
        spec = currency_spec(self.currency_code)
        if isinstance(self.cash_step, bool) or self.cash_step not in spec.cash_steps:
            raise ValueError(f"cash rounding step must be one of {spec.cash_steps}")
        for field_key, label, value in (
            ("name", "shop name", self.name),
            ("short_name", "short name", self.short_name),
            ("phone", "phone", self.phone),
            ("website", "website", self.website),
            ("address", "address", self.address),
            ("social", "social", self.social),
            ("receipt_footer", "receipt footer", self.receipt_footer),
        ):
            if "\n" in value or "\r" in value:
                raise ValueError(f"{label} must be a single line")
            if has_control_char(value):
                raise ValueError(f"{label} contains unsupported control characters")
            limit = SHOP_FIELD_MAX_LENGTHS[field_key]
            if len(value) > limit:
                raise ValueError(f"{label} must be at most {limit} characters")
        if has_control_char(self.receipt_header, allow_newlines=True):
            raise ValueError("receipt header contains unsupported control characters")
        if len(self.receipt_header) > LEGACY_MAX_HEADER_TEXT_LEN:
            raise ValueError(f"receipt header must be at most {LEGACY_MAX_HEADER_TEXT_LEN} characters")
        lines = self.header_lines
        if len(lines) > MAX_HEADER_LINES:
            raise ValueError(f"receipt header can have at most {MAX_HEADER_LINES} lines")
