"""Versioned, portable merchant/profile configuration bundle schema and validation.

Pure Python rules: no Qt imports, no filesystem I/O, and no database access.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from .branding import DEFAULT_THEME_KEY, MAX_STORED_LOGO_BYTES, BrandingSettings, canonical_theme_key, valid_theme_key
from .devices import PAPER_COLUMNS, SCALE_SPEEDS, DeviceSettings
from .discount import PERCENT_POINTS
from .invoices import DEFAULT_TERM, TERM_DAYS
from .methods import MAX_FACE, NAME_LENGTH, OtherMethod
from .money import DEFAULT_CURRENCY, currency_spec
from .reports import COLUMNS, GROUPS, PERIODS, REPORTS, Layout
from .scale import WeighSettings
from .shop import (
    LEGACY_MAX_HEADER_TEXT_LEN,
    LEGACY_MAX_SHOP_TEXT_LEN,
    SHOP_FIELD_MAX_LENGTHS,
    ShopProfile,
)
from .tax import TaxRate, TaxSettings

CONFIG_SCHEMA = "napos.profile_config"
CONFIG_SCHEMA_VERSION = 1
CURRENCY_PRECISION = 2  # integer minor units (cents)
MAX_CONFIG_BUNDLE_BYTES = 2 * 1024 * 1024  # 2 MiB hard cap for offline till safety
CONFIG_FILE_SUFFIX = ".napos-config.json"

VALID_WEIGH_UNITS: tuple[str, ...] = ("kg", "lb", "g", "oz")
MAX_SHOP_TEXT_LEN = LEGACY_MAX_SHOP_TEXT_LEN
MAX_HEADER_TEXT_LEN = LEGACY_MAX_HEADER_TEXT_LEN
MAX_DEVICE_HINT_LEN = 160
MAX_PAYOUT_LIMIT_CENTS = 100_000_000
MAX_TAX_RATES = 16
MAX_PAYMENT_METHODS = 32
MAX_REPORT_LAYOUTS = 64
MAX_LAYOUT_NAME_LEN = 64
MAX_TAX_KEY_LEN = 32
MAX_TAX_NAME_LEN = 48
MAX_METHOD_KEY_LEN = 48

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SQLITE_MAGIC = b"SQLite format 3\x00"
_TAX_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_METHOD_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,47}$")
_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:[\\/]")

_TOP_LEVEL_KEYS = frozenset({"schema", "schema_version", "exported_at", "config"})
_CONFIG_SECTION_KEYS = frozenset(
    {
        "shop",
        "branding",
        "preferences",
        "device_preferences",
        "hardware_bindings",
        "tax",
        "payment_methods",
        "report_layouts",
    }
)
_SHOP_KEYS = frozenset(
    {
        "name",
        "short_name",
        "phone",
        "website",
        "address",
        "social",
        "receipt_header",
        "receipt_footer",
        "cash_step",
        "currency_code",
        "currency_precision",
    }
)
_BRANDING_KEYS = frozenset({"theme", "receipt_logo", "header_logo", "logo_png_base64"})
_PREFERENCES_KEYS = frozenset(
    {
        "manual_weight_admin",
        "manual_tare_admin",
        "weigh_unit",
        "custom_amount_passcode",
        "drawer_passcode",
        "staff_discount_limit",
        "invoice_default_terms",
        "clerk_payout_limit",
        "clerk_daily_limit",
    }
)
_DEVICE_PREF_KEYS = frozenset({"paper_columns", "scale_baud"})
_HARDWARE_BINDING_KEYS = frozenset({"printer", "drawer", "scale_port"})
_TAX_KEYS = frozenset({"enabled", "included", "default", "rates"})
_TAX_RATE_KEYS = frozenset({"key", "name", "points"})
_PAYMENT_METHOD_KEYS = frozenset({"key", "name", "face", "restricted", "same_form", "change", "active"})
_REPORT_LAYOUT_KEYS = frozenset({"name", "report", "group", "columns", "period", "first_day", "last_day"})

# Keys that must never appear anywhere in a configuration-only bundle.
FORBIDDEN_BUNDLE_KEYS = frozenset(
    {
        "passcode",
        "passcodes",
        "passcode_hash",
        "password",
        "passwords",
        "password_hash",
        "secret",
        "secrets",
        "token",
        "tokens",
        "key_bytes",
        "till_key",
        "till.key",
        "recovery_key",
        "private_key",
        "certificate",
        "certificates",
        "cert",
        "certs",
        "tls",
        "tls_cert",
        "mtls",
        "mtls_cert",
        "client_cert",
        "client_key",
        "ca_cert",
        "access",
        "access_json",
        "access.json",
        "administrators",
        "people",
        "staff",
        "person",
        "discount_codes",
        "discount_code",
        "codes_tries",
        "clerk_own",
        "sales",
        "sale",
        "sale_line",
        "receipts",
        "refunds",
        "refund",
        "payments",
        "payment",
        "payment_correction",
        "payment_reversal",
        "stock_movements",
        "stock_movement",
        "audit",
        "catalog_audit",
        "drawer_count",
        "day_close",
        "cash_drawer_event",
        "parked_cart",
        "pending_checkout",
        "payouts_ledger",
        "payout",
        "invoices",
        "invoice",
        "stored_value",
        "stored_value_card",
        "stored_value_entry",
        "products",
        "product",
        "catalogue"[:-2],
        "catalogue",
        "customers",
        "customer",
        "backup",
        "backups",
        "backup_folder",
        "backup.folder",
        "backup_path",
        "backup_paths",
        "backup_till",
        "setup_done",
        "recovery_confirmed",
    }
)


class ConfigValidationError(ValueError):
    """Raised when a configuration bundle fails schema, safety, or asset validation."""


@dataclass(frozen=True)
class PreferencesConfig:
    """Non-secret business and UI preferences persisted on the till."""

    manual_weight_admin: bool = False
    manual_tare_admin: bool = False
    weigh_unit: str = "kg"
    custom_amount_passcode: bool = True
    drawer_passcode: bool = True
    staff_discount_limit: int = 0
    invoice_default_terms: str = DEFAULT_TERM
    clerk_payout_limit: int = 0
    clerk_daily_limit: int = 0

    @property
    def weigh_settings(self) -> WeighSettings:
        return WeighSettings(
            manual_weight_admin=self.manual_weight_admin,
            manual_tare_admin=self.manual_tare_admin,
            unit=self.weigh_unit,
        )


@dataclass(frozen=True)
class DevicePreferencesConfig:
    """Portable non-binding device preferences (receipt width and serial scale speed)."""

    paper_columns: int = PAPER_COLUMNS[0]
    scale_baud: int = SCALE_SPEEDS[0]


@dataclass(frozen=True)
class HardwareBindingsConfig:
    """Host-specific hardware bindings from the source till; require explicit target review/rebind."""

    printer: str = ""
    drawer: bool = False
    scale_port: str = ""

    @property
    def has_any(self) -> bool:
        return bool(self.printer or self.drawer or self.scale_port)


@dataclass(frozen=True)
class ReportLayoutConfig:
    """One portable saved report layout."""

    name: str
    report: str
    group: str
    columns: tuple[str, ...]
    period: str
    first_day: str = ""
    last_day: str = ""

    def to_layout(self, layout_id: int = 0) -> Layout:
        return Layout(
            report=self.report,
            group=self.group,
            columns=self.columns,
            period=self.period,
            first=date.fromisoformat(self.first_day) if self.first_day else None,
            last=date.fromisoformat(self.last_day) if self.last_day else None,
            name=self.name,
            id=layout_id,
        )


@dataclass(frozen=True)
class ProfileConfigBundle:
    """Versioned, portable merchant/profile configuration bundle."""

    schema: str
    schema_version: int
    exported_at: str
    shop: ShopProfile
    currency_precision: int
    branding: BrandingSettings
    preferences: PreferencesConfig
    device_preferences: DevicePreferencesConfig
    hardware_bindings: HardwareBindingsConfig
    tax: TaxSettings
    payment_methods: tuple[OtherMethod, ...]
    report_layouts: tuple[ReportLayoutConfig, ...]


@dataclass(frozen=True)
class ConfigDiffItem:
    """One field-level preview row shown before confirming a configuration import."""

    section: str
    field: str
    label: str
    current_value: str
    incoming_value: str
    status: str  # "change" | "preserved" | "hardware_review"
    note: str = ""


@dataclass(frozen=True)
class ConfigImportPreview:
    """Read-only diff and policy summary before applying a configuration bundle."""

    schema_version: int
    exported_at: str
    changes: tuple[ConfigDiffItem, ...]
    preserved: tuple[ConfigDiffItem, ...]
    hardware_review: tuple[ConfigDiffItem, ...]
    unchanged_count: int
    warnings: tuple[str, ...]
    blocking_errors: tuple[str, ...]
    target_fingerprint: str = ""

    @property
    def can_apply(self) -> bool:
        return not self.blocking_errors

    @property
    def all_items(self) -> tuple[ConfigDiffItem, ...]:
        return (*self.changes, *self.preserved, *self.hardware_review)


@dataclass(frozen=True)
class ConfigImportResult:
    """Outcome summary after a configuration import commits to the database."""

    applied_changes: int
    preserved_count: int
    hardware_review_count: int
    warnings: tuple[str, ...]
    logo_mirrored: bool
    logo_mirror_pending: bool = False


def _reject_json_constant(token: str) -> Any:
    raise ConfigValidationError(f"Unsupported JSON number constant: {token!r}.")


def _check_forbidden_keys(obj: Any, path: str = "") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                raise ConfigValidationError("Configuration bundle keys must be strings.")
            lowered = key.casefold()
            if lowered in FORBIDDEN_BUNDLE_KEYS:
                location = f"{path}.{key}" if path else key
                raise ConfigValidationError(
                    f"Configuration bundle contains forbidden or secret-bearing field {location!r}."
                )
            _check_forbidden_keys(value, f"{path}.{key}" if path else key)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _check_forbidden_keys(item, f"{path}[{idx}]")


def _require_mapping(value: Any, name: str, allowed: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ConfigValidationError(f"Section {name!r} must be a JSON object.")
    unknown = set(value) - allowed
    if unknown:
        raise ConfigValidationError(f"Unknown field(s) in {name!r}: {', '.join(sorted(unknown))}.")
    return value


def _require_str(
    mapping: Mapping[str, Any], key: str, *, section: str, max_len: int, allow_newlines: bool = False
) -> str:
    if key not in mapping:
        raise ConfigValidationError(f"Missing required field '{section}.{key}'.")
    value = mapping[key]
    if not isinstance(value, str):
        raise ConfigValidationError(f"Field '{section}.{key}' must be a string.")
    if len(value) > max_len:
        raise ConfigValidationError(f"Field '{section}.{key}' exceeds maximum length ({max_len}).")
    if "\x00" in value:
        raise ConfigValidationError(f"Field '{section}.{key}' contains a NUL byte.")
    for ch in value:
        code = ord(ch)
        if code < 32 and not (allow_newlines and ch in ("\n", "\r")):
            raise ConfigValidationError(f"Field '{section}.{key}' contains unsupported control characters.")
    return value


def _require_bool(mapping: Mapping[str, Any], key: str, *, section: str) -> bool:
    if key not in mapping:
        raise ConfigValidationError(f"Missing required field '{section}.{key}'.")
    value = mapping[key]
    if type(value) is not bool:
        raise ConfigValidationError(f"Field '{section}.{key}' must be a boolean.")
    return value


def _require_int(mapping: Mapping[str, Any], key: str, *, section: str, minimum: int, maximum: int) -> int:
    if key not in mapping:
        raise ConfigValidationError(f"Missing required field '{section}.{key}'.")
    value = mapping[key]
    if type(value) is not int:
        raise ConfigValidationError(f"Field '{section}.{key}' must be an integer.")
    if not minimum <= value <= maximum:
        raise ConfigValidationError(f"Field '{section}.{key}' must be between {minimum} and {maximum}.")
    return value


def _reject_path_traversal_or_host_path(value: str, field_name: str) -> None:
    if ".." in value.replace("\\", "/").split("/"):
        raise ConfigValidationError(f"Field '{field_name}' must not contain path traversal segments.")
    if value.startswith(("/", "\\")) or _WINDOWS_DRIVE_PATTERN.match(value):
        raise ConfigValidationError(f"Field '{field_name}' must not contain a host-specific file path.")


def serialize_config_bundle(bundle: ProfileConfigBundle) -> str:
    """Serialize a validated ProfileConfigBundle to canonical portable JSON."""
    bundle.shop.check()
    bundle.branding.check()
    clean_shop = bundle.shop.normalized()
    spec = currency_spec(clean_shop.currency_code)
    if bundle.currency_precision != spec.decimals:
        raise ConfigValidationError(
            f"Incompatible currency_precision {bundle.currency_precision} for {spec.code}: "
            f"expected {spec.decimals} decimal places."
        )
    clean_branding = bundle.branding.normalized()
    encoded_logo = base64.b64encode(clean_branding.logo_png).decode("ascii") if clean_branding.logo_png else ""
    payload: dict[str, Any] = {
        "schema": bundle.schema,
        "schema_version": bundle.schema_version,
        "exported_at": bundle.exported_at,
        "config": {
            "shop": {
                "name": clean_shop.name,
                "short_name": clean_shop.short_name,
                "phone": clean_shop.phone,
                "website": clean_shop.website,
                "address": clean_shop.address,
                "social": clean_shop.social,
                "receipt_header": clean_shop.receipt_header,
                "receipt_footer": clean_shop.receipt_footer,
                "cash_step": clean_shop.cash_step,
                "currency_code": clean_shop.currency_code,
                "currency_precision": bundle.currency_precision,
            },
            "branding": {
                "theme": clean_branding.theme,
                "receipt_logo": clean_branding.receipt_logo,
                "header_logo": clean_branding.header_logo,
                "logo_png_base64": encoded_logo,
            },
            "preferences": {
                "manual_weight_admin": bundle.preferences.manual_weight_admin,
                "manual_tare_admin": bundle.preferences.manual_tare_admin,
                "weigh_unit": bundle.preferences.weigh_unit,
                "custom_amount_passcode": bundle.preferences.custom_amount_passcode,
                "drawer_passcode": bundle.preferences.drawer_passcode,
                "staff_discount_limit": bundle.preferences.staff_discount_limit,
                "invoice_default_terms": bundle.preferences.invoice_default_terms,
                "clerk_payout_limit": bundle.preferences.clerk_payout_limit,
                "clerk_daily_limit": bundle.preferences.clerk_daily_limit,
            },
            "device_preferences": {
                "paper_columns": bundle.device_preferences.paper_columns,
                "scale_baud": bundle.device_preferences.scale_baud,
            },
            "hardware_bindings": {
                "printer": bundle.hardware_bindings.printer,
                "drawer": bundle.hardware_bindings.drawer,
                "scale_port": bundle.hardware_bindings.scale_port,
            },
            "tax": {
                "enabled": bundle.tax.enabled,
                "included": bundle.tax.included,
                "default": bundle.tax.default,
                "rates": [{"key": rate.key, "name": rate.name, "points": rate.points} for rate in bundle.tax.rates],
            },
            "payment_methods": [
                {
                    "key": method.key,
                    "name": method.name,
                    "face": method.face,
                    "restricted": method.restricted,
                    "same_form": method.same_form,
                    "change": method.change,
                    "active": method.active,
                }
                for method in bundle.payment_methods
            ],
            "report_layouts": [
                {
                    "name": layout.name,
                    "report": layout.report,
                    "group": layout.group,
                    "columns": list(layout.columns),
                    "period": layout.period,
                    "first_day": layout.first_day,
                    "last_day": layout.last_day,
                }
                for layout in bundle.report_layouts
            ],
        },
    }
    return json.dumps(payload, indent=2, sort_keys=False, ensure_ascii=False) + "\n"


def parse_config_bundle(raw: bytes | str) -> ProfileConfigBundle:
    """Strictly parse and validate a configuration bundle from bytes or JSON text."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_CONFIG_BUNDLE_BYTES:
            raise ConfigValidationError(
                f"Configuration bundle exceeds maximum size ({MAX_CONFIG_BUNDLE_BYTES // (1024 * 1024)} MiB)."
            )
        if raw.startswith(_SQLITE_MAGIC):
            raise ConfigValidationError(
                "This file is a database, not a configuration bundle. Use --restore for full encrypted backups."
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ConfigValidationError(
                "Configuration bundle is not valid UTF-8 JSON. Do not import a database or encrypted backup here."
            ) from error
    else:
        encoded_size = len(raw.encode("utf-8"))
        if encoded_size > MAX_CONFIG_BUNDLE_BYTES:
            raise ConfigValidationError(
                f"Configuration bundle exceeds maximum size ({MAX_CONFIG_BUNDLE_BYTES // (1024 * 1024)} MiB)."
            )
        text = raw

    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as error:
        raise ConfigValidationError(f"Configuration bundle is not valid JSON: {error.msg}.") from error

    if not isinstance(parsed, dict):
        raise ConfigValidationError("Configuration bundle root must be a JSON object.")

    _check_forbidden_keys(parsed)
    root = _require_mapping(parsed, "root", _TOP_LEVEL_KEYS)

    schema = _require_str(root, "schema", section="root", max_len=64)
    if schema != CONFIG_SCHEMA:
        raise ConfigValidationError(f"Unsupported configuration bundle schema: {schema!r}.")

    schema_version = _require_int(root, "schema_version", section="root", minimum=1, maximum=999)
    if schema_version != CONFIG_SCHEMA_VERSION:
        raise ConfigValidationError(
            f"Unsupported configuration bundle version {schema_version}. Expected version {CONFIG_SCHEMA_VERSION}."
        )

    exported_at = _require_str(root, "exported_at", section="root", max_len=64)
    try:
        datetime.fromisoformat(exported_at)
    except ValueError as error:
        raise ConfigValidationError(f"Invalid exported_at timestamp: {exported_at!r}.") from error

    if "config" not in root:
        raise ConfigValidationError("Missing required 'config' section.")
    config = _require_mapping(root["config"], "config", _CONFIG_SECTION_KEYS)

    # 1. Shop & receipt profile
    if "shop" not in config:
        raise ConfigValidationError("Missing required 'config.shop' section.")
    shop_raw = _require_mapping(config["shop"], "config.shop", _SHOP_KEYS)
    shop_name = _require_str(shop_raw, "name", section="config.shop", max_len=SHOP_FIELD_MAX_LENGTHS["name"])
    _reject_path_traversal_or_host_path(shop_name, "config.shop.name")
    identity_fields: dict[str, str] = {}
    for field_key in ("short_name", "phone", "website", "address", "social"):
        if field_key in shop_raw:
            field_val = _require_str(
                shop_raw, field_key, section="config.shop", max_len=SHOP_FIELD_MAX_LENGTHS[field_key]
            )
            _reject_path_traversal_or_host_path(field_val.strip(), f"config.shop.{field_key}")
            identity_fields[field_key] = field_val
        else:
            identity_fields[field_key] = ""
    receipt_header = _require_str(
        shop_raw, "receipt_header", section="config.shop", max_len=MAX_HEADER_TEXT_LEN, allow_newlines=True
    )
    for line in receipt_header.splitlines():
        _reject_path_traversal_or_host_path(line.strip(), "config.shop.receipt_header")
    receipt_footer = _require_str(
        shop_raw, "receipt_footer", section="config.shop", max_len=SHOP_FIELD_MAX_LENGTHS["receipt_footer"]
    )
    _reject_path_traversal_or_host_path(receipt_footer.strip(), "config.shop.receipt_footer")
    if "currency_code" in shop_raw:
        raw_currency = _require_str(shop_raw, "currency_code", section="config.shop", max_len=8)
        try:
            spec = currency_spec(raw_currency)
        except ValueError as error:
            raise ConfigValidationError(f"Unsupported currency_code {raw_currency!r}.") from error
    else:
        spec = currency_spec(DEFAULT_CURRENCY)
    cash_step = _require_int(shop_raw, "cash_step", section="config.shop", minimum=1, maximum=100)
    if cash_step not in spec.cash_steps:
        raise ConfigValidationError(f"Unsupported cash_step {cash_step} for {spec.code}. Allowed: {spec.cash_steps}.")
    currency_precision = _require_int(shop_raw, "currency_precision", section="config.shop", minimum=0, maximum=6)
    if currency_precision != spec.decimals:
        raise ConfigValidationError(
            f"Incompatible currency_precision {currency_precision} for {spec.code}: "
            f"expected {spec.decimals} decimal places."
        )
    shop = ShopProfile(
        name=shop_name,
        short_name=identity_fields["short_name"],
        phone=identity_fields["phone"],
        website=identity_fields["website"],
        address=identity_fields["address"],
        social=identity_fields["social"],
        receipt_header=receipt_header,
        receipt_footer=receipt_footer,
        cash_step=cash_step,
        currency_code=spec.code,
    )
    try:
        shop.check()
        shop = shop.normalized()
        shop.check()
    except ValueError as error:
        raise ConfigValidationError(f"Invalid shop profile: {error}") from error

    # 2. Branding & theme
    if "branding" not in config:
        raise ConfigValidationError("Missing required 'config.branding' section.")
    branding_raw = _require_mapping(config["branding"], "config.branding", _BRANDING_KEYS)
    theme_raw = _require_str(branding_raw, "theme", section="config.branding", max_len=64)
    if not valid_theme_key(theme_raw):
        raise ConfigValidationError(f"Unknown theme preset: {theme_raw!r}.")
    theme = canonical_theme_key(theme_raw)
    receipt_logo = _require_bool(branding_raw, "receipt_logo", section="config.branding")
    header_logo = (
        _require_bool(branding_raw, "header_logo", section="config.branding")
        if "header_logo" in branding_raw
        else False
    )
    logo_b64 = _require_str(
        branding_raw,
        "logo_png_base64",
        section="config.branding",
        max_len=(MAX_STORED_LOGO_BYTES * 4) // 3 + 16,
    )
    _reject_path_traversal_or_host_path(logo_b64, "config.branding.logo_png_base64")
    logo_png = b""
    if logo_b64:
        try:
            decoded = base64.b64decode(logo_b64.encode("ascii"), validate=True)
        except (ValueError, binascii.Error, UnicodeEncodeError) as error:
            raise ConfigValidationError("Invalid base64 encoding in 'config.branding.logo_png_base64'.") from error
        if len(decoded) > MAX_STORED_LOGO_BYTES:
            raise ConfigValidationError("Embedded merchant logo exceeds maximum allowed size (512 KiB).")
        if not decoded.startswith(_PNG_SIGNATURE):
            raise ConfigValidationError("Embedded merchant logo must be a valid PNG image.")
        logo_png = decoded
    branding = BrandingSettings(
        theme=theme,
        logo_png=logo_png,
        receipt_logo=receipt_logo,
        header_logo=header_logo,
    ).normalized()
    try:
        branding.check()
    except (TypeError, ValueError) as error:
        raise ConfigValidationError(f"Invalid branding settings: {error}") from error

    # 3. Business & UI preferences
    if "preferences" not in config:
        raise ConfigValidationError("Missing required 'config.preferences' section.")
    pref_raw = _require_mapping(config["preferences"], "config.preferences", _PREFERENCES_KEYS)
    weigh_unit = _require_str(pref_raw, "weigh_unit", section="config.preferences", max_len=8)
    if weigh_unit not in VALID_WEIGH_UNITS:
        raise ConfigValidationError(f"Unsupported weigh_unit {weigh_unit!r}. Allowed: {VALID_WEIGH_UNITS}.")
    invoice_terms = _require_str(pref_raw, "invoice_default_terms", section="config.preferences", max_len=32)
    if invoice_terms not in TERM_DAYS:
        raise ConfigValidationError(f"Unsupported invoice_default_terms {invoice_terms!r}.")
    preferences = PreferencesConfig(
        manual_weight_admin=_require_bool(pref_raw, "manual_weight_admin", section="config.preferences"),
        manual_tare_admin=_require_bool(pref_raw, "manual_tare_admin", section="config.preferences"),
        weigh_unit=weigh_unit,
        custom_amount_passcode=_require_bool(pref_raw, "custom_amount_passcode", section="config.preferences"),
        drawer_passcode=_require_bool(pref_raw, "drawer_passcode", section="config.preferences"),
        staff_discount_limit=_require_int(
            pref_raw, "staff_discount_limit", section="config.preferences", minimum=0, maximum=PERCENT_POINTS
        ),
        invoice_default_terms=invoice_terms,
        clerk_payout_limit=_require_int(
            pref_raw, "clerk_payout_limit", section="config.preferences", minimum=0, maximum=MAX_PAYOUT_LIMIT_CENTS
        ),
        clerk_daily_limit=_require_int(
            pref_raw, "clerk_daily_limit", section="config.preferences", minimum=0, maximum=MAX_PAYOUT_LIMIT_CENTS
        ),
    )

    # 4. Portable device preferences
    if "device_preferences" not in config:
        raise ConfigValidationError("Missing required 'config.device_preferences' section.")
    dev_pref_raw = _require_mapping(config["device_preferences"], "config.device_preferences", _DEVICE_PREF_KEYS)
    paper_columns = _require_int(
        dev_pref_raw, "paper_columns", section="config.device_preferences", minimum=1, maximum=128
    )
    if paper_columns not in PAPER_COLUMNS:
        raise ConfigValidationError(f"Unsupported paper_columns {paper_columns}. Allowed: {PAPER_COLUMNS}.")
    scale_baud = _require_int(
        dev_pref_raw, "scale_baud", section="config.device_preferences", minimum=300, maximum=115200
    )
    if scale_baud not in SCALE_SPEEDS:
        raise ConfigValidationError(f"Unsupported scale_baud {scale_baud}. Allowed: {SCALE_SPEEDS}.")
    device_preferences = DevicePreferencesConfig(paper_columns=paper_columns, scale_baud=scale_baud)

    # 5. Hardware-dependent bindings (review/rebind hints only; never auto-activated)
    hw_raw_obj = config.get("hardware_bindings")
    if hw_raw_obj is None:
        hardware_bindings = HardwareBindingsConfig()
    else:
        hw_raw = _require_mapping(hw_raw_obj, "config.hardware_bindings", _HARDWARE_BINDING_KEYS)
        printer_hint = _require_str(hw_raw, "printer", section="config.hardware_bindings", max_len=MAX_DEVICE_HINT_LEN)
        drawer_hint = _require_bool(hw_raw, "drawer", section="config.hardware_bindings")
        scale_port_hint = _require_str(
            hw_raw, "scale_port", section="config.hardware_bindings", max_len=MAX_DEVICE_HINT_LEN
        )
        if ".." in printer_hint.replace("\\", "/").split("/") or ".." in scale_port_hint.replace("\\", "/").split("/"):
            raise ConfigValidationError("Hardware binding hints must not contain path traversal segments.")
        for hw_field, hw_val in (
            ("config.hardware_bindings.printer", printer_hint.strip()),
            ("config.hardware_bindings.scale_port", scale_port_hint.strip()),
        ):
            if _WINDOWS_DRIVE_PATTERN.match(hw_val) or hw_val.startswith("\\\\"):
                raise ConfigValidationError(f"Field '{hw_field}' must not contain a host-specific file path.")
        hardware_bindings = HardwareBindingsConfig(
            printer=printer_hint.strip(),
            drawer=drawer_hint,
            scale_port=scale_port_hint.strip(),
        )

    # 6. Tax configuration (subject to target ownership policy)
    if "tax" not in config:
        raise ConfigValidationError("Missing required 'config.tax' section.")
    tax_raw = _require_mapping(config["tax"], "config.tax", _TAX_KEYS)
    tax_enabled = _require_bool(tax_raw, "enabled", section="config.tax")
    tax_included = _require_bool(tax_raw, "included", section="config.tax")
    tax_default = _require_str(tax_raw, "default", section="config.tax", max_len=MAX_TAX_KEY_LEN)
    rates_obj = tax_raw.get("rates")
    if not isinstance(rates_obj, list):
        raise ConfigValidationError("Field 'config.tax.rates' must be a list.")
    if len(rates_obj) > MAX_TAX_RATES:
        raise ConfigValidationError(f"Too many tax rates (max {MAX_TAX_RATES}).")
    tax_rates: list[TaxRate] = []
    seen_tax_keys: set[str] = set()
    for idx, rate_obj in enumerate(rates_obj):
        rate_map = _require_mapping(rate_obj, f"config.tax.rates[{idx}]", _TAX_RATE_KEYS)
        key = _require_str(rate_map, "key", section=f"config.tax.rates[{idx}]", max_len=MAX_TAX_KEY_LEN)
        if not _TAX_KEY_PATTERN.fullmatch(key) or key == "none":
            raise ConfigValidationError(f"Invalid tax rate key: {key!r}.")
        if key in seen_tax_keys:
            raise ConfigValidationError(f"Duplicate tax rate key: {key!r}.")
        seen_tax_keys.add(key)
        name = _require_str(rate_map, "name", section=f"config.tax.rates[{idx}]", max_len=MAX_TAX_NAME_LEN).strip()
        if not name:
            raise ConfigValidationError(f"Tax rate {key!r} must have a non-empty name.")
        _reject_path_traversal_or_host_path(name, f"config.tax.rates[{idx}].name")
        points = _require_int(rate_map, "points", section=f"config.tax.rates[{idx}]", minimum=0, maximum=PERCENT_POINTS)
        tax_rates.append(TaxRate(key=key, name=name, points=points))
    if tax_default and tax_default not in seen_tax_keys:
        raise ConfigValidationError(f"Default tax rate {tax_default!r} is not in 'config.tax.rates'.")
    tax = TaxSettings(enabled=tax_enabled, included=tax_included, rates=tuple(tax_rates), default=tax_default)

    # 7. Custom payment methods (add-only non-destructive ownership policy)
    methods_obj = config.get("payment_methods", [])
    if not isinstance(methods_obj, list):
        raise ConfigValidationError("Field 'config.payment_methods' must be a list.")
    if len(methods_obj) > MAX_PAYMENT_METHODS:
        raise ConfigValidationError(f"Too many custom payment methods (max {MAX_PAYMENT_METHODS}).")
    payment_methods: list[OtherMethod] = []
    seen_method_keys: set[str] = set()
    seen_method_names: set[str] = set()
    for idx, method_obj in enumerate(methods_obj):
        m_map = _require_mapping(method_obj, f"config.payment_methods[{idx}]", _PAYMENT_METHOD_KEYS)
        m_key = _require_str(m_map, "key", section=f"config.payment_methods[{idx}]", max_len=MAX_METHOD_KEY_LEN).strip()
        if not _METHOD_KEY_PATTERN.fullmatch(m_key):
            raise ConfigValidationError(f"Invalid payment method key: {m_key!r}.")
        if m_key in seen_method_keys:
            raise ConfigValidationError(f"Duplicate payment method key: {m_key!r}.")
        seen_method_keys.add(m_key)
        m_name = _require_str(m_map, "name", section=f"config.payment_methods[{idx}]", max_len=NAME_LENGTH).strip()
        _reject_path_traversal_or_host_path(m_name, f"config.payment_methods[{idx}].name")
        if m_name.casefold() in seen_method_names:
            raise ConfigValidationError(f"Duplicate payment method name: {m_name!r}.")
        seen_method_names.add(m_name.casefold())
        method = OtherMethod(
            key=m_key,
            name=m_name,
            face=_require_int(m_map, "face", section=f"config.payment_methods[{idx}]", minimum=0, maximum=MAX_FACE),
            restricted=_require_bool(m_map, "restricted", section=f"config.payment_methods[{idx}]"),
            same_form=_require_bool(m_map, "same_form", section=f"config.payment_methods[{idx}]"),
            change=_require_bool(m_map, "change", section=f"config.payment_methods[{idx}]"),
            active=_require_bool(m_map, "active", section=f"config.payment_methods[{idx}]"),
        )
        try:
            method.check()
        except ValueError as error:
            raise ConfigValidationError(f"Invalid payment method {m_key!r}: {error}") from error
        payment_methods.append(method)

    # 8. Saved report layouts
    layouts_obj = config.get("report_layouts", [])
    if not isinstance(layouts_obj, list):
        raise ConfigValidationError("Field 'config.report_layouts' must be a list.")
    if len(layouts_obj) > MAX_REPORT_LAYOUTS:
        raise ConfigValidationError(f"Too many saved report layouts (max {MAX_REPORT_LAYOUTS}).")
    report_layouts: list[ReportLayoutConfig] = []
    seen_layout_names: set[str] = set()
    for idx, layout_obj in enumerate(layouts_obj):
        l_map = _require_mapping(layout_obj, f"config.report_layouts[{idx}]", _REPORT_LAYOUT_KEYS)
        l_name = _require_str(
            l_map, "name", section=f"config.report_layouts[{idx}]", max_len=MAX_LAYOUT_NAME_LEN
        ).strip()
        if not l_name:
            raise ConfigValidationError(f"Report layout at index {idx} must have a non-empty name.")
        _reject_path_traversal_or_host_path(l_name, f"config.report_layouts[{idx}].name")
        if l_name.casefold() in seen_layout_names:
            raise ConfigValidationError(f"Duplicate report layout name: {l_name!r}.")
        seen_layout_names.add(l_name.casefold())
        l_report = _require_str(l_map, "report", section=f"config.report_layouts[{idx}]", max_len=32)
        if l_report not in REPORTS:
            raise ConfigValidationError(f"Unsupported report type {l_report!r} in layout {l_name!r}.")
        l_group = _require_str(l_map, "group", section=f"config.report_layouts[{idx}]", max_len=32)
        if l_group not in GROUPS[l_report]:
            raise ConfigValidationError(f"Unsupported grouping {l_group!r} for report {l_report!r}.")
        l_period = _require_str(l_map, "period", section=f"config.report_layouts[{idx}]", max_len=32)
        if l_period not in PERIODS:
            raise ConfigValidationError(f"Unsupported report period {l_period!r} in layout {l_name!r}.")
        cols_obj = l_map.get("columns")
        if not isinstance(cols_obj, list) or not all(isinstance(c, str) for c in cols_obj):
            raise ConfigValidationError(f"Field 'config.report_layouts[{idx}].columns' must be a list of strings.")
        for col in cols_obj:
            if col not in COLUMNS:
                raise ConfigValidationError(f"Unsupported report column {col!r} in layout {l_name!r}.")
        first_day = _require_str(l_map, "first_day", section=f"config.report_layouts[{idx}]", max_len=16)
        last_day = _require_str(l_map, "last_day", section=f"config.report_layouts[{idx}]", max_len=16)
        first_parsed = _parse_optional_iso_date(first_day, f"config.report_layouts[{idx}].first_day")
        last_parsed = _parse_optional_iso_date(last_day, f"config.report_layouts[{idx}].last_day")
        if first_parsed and last_parsed and last_parsed < first_parsed:
            raise ConfigValidationError(f"Report layout {l_name!r} has last_day before first_day.")
        report_layouts.append(
            ReportLayoutConfig(
                name=l_name,
                report=l_report,
                group=l_group,
                columns=tuple(cols_obj),
                period=l_period,
                first_day=first_day,
                last_day=last_day,
            )
        )

    return ProfileConfigBundle(
        schema=schema,
        schema_version=schema_version,
        exported_at=exported_at,
        shop=shop,
        currency_precision=currency_precision,
        branding=branding,
        preferences=preferences,
        device_preferences=device_preferences,
        hardware_bindings=hardware_bindings,
        tax=tax,
        payment_methods=tuple(payment_methods),
        report_layouts=tuple(report_layouts),
    )


def _parse_optional_iso_date(value: str, field_name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ConfigValidationError(f"Invalid ISO date in '{field_name}': {value!r}.") from error


def default_device_settings() -> DeviceSettings:
    return DeviceSettings()


def default_branding_settings() -> BrandingSettings:
    return BrandingSettings(theme=DEFAULT_THEME_KEY)
