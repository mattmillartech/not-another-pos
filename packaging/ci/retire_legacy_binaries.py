"""Dry-run-only retirement planner for legacy pre-BSL (0.0.1 / GPL-3.0-or-later) binary releases and CI artifacts.

Strictly dry-run-only: ``--execute`` and ``execute=True`` unconditionally fail closed
until a separate audited post-cutover main-push qualification and safe deletion proof
is completed. Also fails closed during planning if any protected corresponding-source
release (such as ``third-party-source-qt-6.12.1``), corresponding-source archive,
``0.0.2+`` / ``BUSL-1.1`` artifact, or unverified/unknown-version item is marked for
retirement.

Operational scope notes:
- CI package artifacts use 7-day retention (``retention-days: 7``) and are ephemeral
  CI/PR test artifacts distinct from authorized official distributions.
- Initially there are no public NAPOS application release tags (only the protected
  source-only ``third-party-source-qt-6.12.1`` release).
- Adding ``verify-release-gate`` to new commits validates new runs and does not prevent
  reruns of historical pre-0.0.2 workflow runs from executing their old committed YAML.
- Live deletion execution is intentionally disabled in this helper; no GitHub API
  mutations can be performed.

Usage:
    python packaging/ci/retire_legacy_binaries.py --inventory inventory.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

APPROVED_LEGACY_VERSION = "0.0.1"
APPROVED_LEGACY_LICENSES: frozenset[str] = frozenset({"GPL-3.0-or-later"})
APPROVED_LEGACY_RELEASE_TAGS: frozenset[str] = frozenset({"v0.0.1", "0.0.1"})
_LEGACY_BINARY_ARTIFACT_PREFIXES: tuple[str, ...] = (
    "package-deb",
    "package-arch",
    "package-rpm",
    "package-windows",
    "not-another-pos-0.0.1",
    "napos-0.0.1",
)
_PROTECTED_SOURCE_ASSET_PREFIXES: tuple[str, ...] = (
    "qt-everywhere-src-",
    "pyside-setup-everywhere-src-",
    "third-party-source-",
)
_PROTECTED_ARTIFACT_SUBSTRINGS: tuple[str, ...] = (
    "corresponding-source",
    "third-party-source",
    "vendor-sha256sums",
    "sbom",
    "compliance",
    "setup-logs",
)
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _load_check_installed() -> ModuleType:
    """Load the sibling ``packaging/ci/check_installed.py`` compliance module."""
    module_path = Path(__file__).resolve().with_name("check_installed.py")
    spec = importlib.util.spec_from_file_location("napos_check_installed_guard", str(module_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load compliance guard module from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_COMPLIANCE = _load_check_installed()
APPLICATION_VERSION: str = str(_COMPLIANCE.APPLICATION_VERSION)
APPLICATION_LICENSE: str = str(_COMPLIANCE.APPLICATION_LICENSE)
CORRESPONDING_SOURCE_RELEASE_TAG: str = str(_COMPLIANCE.CORRESPONDING_SOURCE_RELEASE_TAG)
CORRESPONDING_SOURCE_CHECKSUMS_FILENAME: str = str(_COMPLIANCE.CORRESPONDING_SOURCE_CHECKSUMS_FILENAME)
CORRESPONDING_SOURCE_ARCHIVES: Mapping[str, Mapping[str, Any]] = _COMPLIANCE.CORRESPONDING_SOURCE_ARCHIVES
WRITTEN_OFFER_VALIDITY_YEARS: int = int(_COMPLIANCE.WRITTEN_OFFER_VALIDITY_YEARS)


def is_protected_corresponding_source_release(tag: str) -> bool:
    """Delegate to ``check_installed.is_protected_corresponding_source_release``."""
    return bool(_COMPLIANCE.is_protected_corresponding_source_release(tag))


def assert_release_retirement_safe(tags_to_retire: Iterable[str]) -> list[str]:
    """Delegate to ``check_installed.assert_release_retirement_safe``."""
    result: list[str] = _COMPLIANCE.assert_release_retirement_safe(tags_to_retire)
    return result


def is_protected_corresponding_source_asset(asset_name: str) -> bool:
    """Return True if *asset_name* is a protected LGPL/GPL corresponding-source asset."""
    normalized = asset_name.strip()
    if not normalized:
        return False
    lower = normalized.lower()
    if normalized in CORRESPONDING_SOURCE_ARCHIVES or normalized == CORRESPONDING_SOURCE_CHECKSUMS_FILENAME:
        return True
    if any(lower.startswith(prefix) for prefix in _PROTECTED_SOURCE_ASSET_PREFIXES):
        return True
    return any(token in lower for token in _PROTECTED_ARTIFACT_SUBSTRINGS)


def _parse_semver(version: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.match(version.strip().lstrip("v"))
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_bsl_or_newer(version: str | None, license_expr: str | None) -> bool:
    if license_expr and license_expr.strip().upper() == APPLICATION_LICENSE.upper():
        return True
    if version:
        parsed = _parse_semver(version)
        bsl_min = _parse_semver(APPLICATION_VERSION)
        if parsed is not None and bsl_min is not None and parsed >= bsl_min:
            return True
    return False


def _is_approved_legacy_metadata(version: str | None, license_expr: str | None) -> bool:
    """Return True only when both exact version and license explicitly match the approved legacy 0.0.1 GPL line."""
    return (
        version is not None
        and version.strip() == APPROVED_LEGACY_VERSION
        and license_expr is not None
        and license_expr.strip() in APPROVED_LEGACY_LICENSES
    )


def is_retirable_legacy_artifact(artifact: Mapping[str, Any]) -> bool:
    """Return True only for explicitly identified legacy 0.0.1 / GPL-3.0-or-later binary artifacts.

    Never infers legacy status from a generic package artifact name or missing metadata.
    """
    if artifact.get("protected"):
        return False
    if not _is_positive_int(artifact.get("id")):
        return False
    if not _is_positive_int(artifact.get("workflow_run_id")):
        return False
    name = str(artifact.get("name", "")).strip()
    if not name or is_protected_corresponding_source_asset(name):
        return False
    release_tag = str(artifact.get("release_tag", "")).strip()
    if release_tag and is_protected_corresponding_source_release(release_tag):
        return False
    version = str(artifact.get("version", "")).strip() or None
    license_expr = str(artifact.get("license", "")).strip() or None
    if _is_bsl_or_newer(version, license_expr):
        return False
    if not _is_approved_legacy_metadata(version, license_expr):
        return False
    return any(name == prefix or name.startswith(f"{prefix}-") for prefix in _LEGACY_BINARY_ARTIFACT_PREFIXES)


def plan_legacy_binary_retirement(
    inventory: Mapping[str, Any],
    *,
    min_retention_years: int = WRITTEN_OFFER_VALIDITY_YEARS,
) -> dict[str, Any]:
    """Validate *inventory* and build a fail-closed retirement plan.

    Raises ``RuntimeError`` if any protected corresponding-source release,
    corresponding-source asset, ``0.0.2+`` / ``BUSL-1.1`` item, or unknown/unapproved
    version/license item is marked ``retire: true``, or if ``min_retention_years``
    is below the 3-year LGPLv3 floor. Items without explicit ``retire: true`` are
    always preserved and never auto-scheduled for deletion.
    """
    if min_retention_years < WRITTEN_OFFER_VALIDITY_YEARS:
        raise RuntimeError(
            f"Retention guard requires min_retention_years >= {WRITTEN_OFFER_VALIDITY_YEARS}; got {min_retention_years}."
        )

    raw_releases = inventory.get("releases", [])
    raw_artifacts = inventory.get("artifacts", [])
    if not isinstance(raw_releases, list) or not isinstance(raw_artifacts, list):
        raise TypeError("Inventory 'releases' and 'artifacts' must be JSON lists.")

    releases_to_retire: list[dict[str, Any]] = []
    preserved_releases: list[dict[str, Any]] = []
    explicit_retire_tags: list[str] = []

    for item in raw_releases:
        if not isinstance(item, Mapping):
            raise TypeError("Each release entry in inventory must be a JSON object.")
        tag = str(item.get("tag", "")).strip()
        if not tag:
            raise RuntimeError("Release entry is missing required 'tag' field.")
        assets = item.get("assets", [])
        if not isinstance(assets, list):
            raise TypeError(f"Release {tag!r} has non-list 'assets' field.")
        asset_names = [str(asset.get("name", "") if isinstance(asset, Mapping) else asset).strip() for asset in assets]
        version = str(item.get("version", "")).strip() or None
        license_expr = str(item.get("license", "")).strip() or None
        requested_retire = item.get("retire") is True
        protected_tag = is_protected_corresponding_source_release(tag)
        protected_assets = [name for name in asset_names if is_protected_corresponding_source_asset(name)]
        is_bsl = _is_bsl_or_newer(version, license_expr)
        approved_legacy = _is_approved_legacy_metadata(version, license_expr) and tag in APPROVED_LEGACY_RELEASE_TAGS

        if requested_retire:
            explicit_retire_tags.append(tag)
            if protected_tag:
                assert_release_retirement_safe([tag])
            if protected_assets:
                raise RuntimeError(
                    f"Retention guard blocked retirement of release {tag!r}: contains protected corresponding-source "
                    f"asset(s): {', '.join(sorted(protected_assets))}."
                )
            if is_bsl or item.get("protected"):
                raise RuntimeError(
                    f"Retirement guard blocked retirement of non-legacy release {tag!r} "
                    f"(version={version!r}, license={license_expr!r})."
                )
            if not _is_positive_int(item.get("id")):
                raise RuntimeError(f"Retirement guard blocked release {tag!r}: missing valid positive integer 'id'.")
            if not approved_legacy:
                raise RuntimeError(
                    f"Retirement guard blocked release {tag!r}: explicit approved legacy version "
                    f"({APPROVED_LEGACY_VERSION!r}), license ({sorted(APPROVED_LEGACY_LICENSES)!r}), and tag "
                    f"({sorted(APPROVED_LEGACY_RELEASE_TAGS)!r}) are required; got version={version!r}, "
                    f"license={license_expr!r}."
                )
            releases_to_retire.append(
                {
                    "id": item["id"],
                    "tag": tag,
                    "version": version,
                    "license": license_expr,
                    "assets": asset_names,
                }
            )
        else:
            reason = (
                "protected_corresponding_source_release"
                if protected_tag
                else "contains_protected_corresponding_source_assets"
                if protected_assets
                else "current_bsl_or_newer_release"
                if is_bsl
                else "not_marked_for_retirement"
            )
            preserved_releases.append(
                {
                    "id": item.get("id"),
                    "tag": tag,
                    "reason": reason,
                }
            )

    # Final fail-closed release tag guard across all scheduled retirements.
    assert_release_retirement_safe(explicit_retire_tags)
    assert_release_retirement_safe([entry["tag"] for entry in releases_to_retire])

    artifacts_to_retire: list[dict[str, Any]] = []
    preserved_artifacts: list[dict[str, Any]] = []

    for item in raw_artifacts:
        if not isinstance(item, Mapping):
            raise TypeError("Each artifact entry in inventory must be a JSON object.")
        name = str(item.get("name", "")).strip()
        if not name:
            raise RuntimeError("Artifact entry is missing required 'name' field.")
        requested_retire = item.get("retire") is True
        retirable = is_retirable_legacy_artifact(item)

        if requested_retire and not retirable:
            raise RuntimeError(
                f"Retention guard blocked retirement of protected, unknown-version, or non-legacy artifact {name!r} "
                f"(id={item.get('id')!r}, workflow_run_id={item.get('workflow_run_id')!r}, "
                f"version={item.get('version')!r}, license={item.get('license')!r})."
            )

        if requested_retire:
            artifacts_to_retire.append(
                {
                    "id": item["id"],
                    "name": name,
                    "workflow_run_id": item["workflow_run_id"],
                    "version": item["version"],
                    "license": item["license"],
                }
            )
        else:
            reason = (
                "protected_corresponding_source_asset"
                if is_protected_corresponding_source_asset(name)
                else "current_bsl_or_unverified_artifact"
                if not retirable
                else "not_marked_for_retirement"
            )
            preserved_artifacts.append(
                {
                    "id": item.get("id"),
                    "name": name,
                    "reason": reason,
                }
            )

    return {
        "policy": "retire_legacy_pre_bsl_binaries_only",
        "approved_legacy_version": APPROVED_LEGACY_VERSION,
        "approved_legacy_licenses": sorted(APPROVED_LEGACY_LICENSES),
        "application_version": APPLICATION_VERSION,
        "application_license": APPLICATION_LICENSE,
        "protected_release_tag": CORRESPONDING_SOURCE_RELEASE_TAG,
        "minimum_retention_years": min_retention_years,
        "releases_to_retire": releases_to_retire,
        "preserved_releases": preserved_releases,
        "artifacts_to_retire": artifacts_to_retire,
        "preserved_artifacts": preserved_artifacts,
    }


def execute_retirement_plan(
    plan: Mapping[str, Any],
    *,
    execute: bool = False,
    bsl_qualified_run_id: str | None = None,
    repo: str | None = None,
) -> dict[str, Any]:
    """Validate *plan* and return a dry-run audit report; unconditionally refuse ``execute=True``."""
    min_years = int(plan.get("minimum_retention_years", 0))
    if min_years < WRITTEN_OFFER_VALIDITY_YEARS:
        raise RuntimeError(
            f"Retention guard requires minimum_retention_years >= {WRITTEN_OFFER_VALIDITY_YEARS}; got {min_years}."
        )

    releases_to_retire: list[dict[str, Any]] = list(plan.get("releases_to_retire", []))
    artifacts_to_retire: list[dict[str, Any]] = list(plan.get("artifacts_to_retire", []))

    # Re-verify release and asset protection immediately before producing any report.
    assert_release_retirement_safe([str(r.get("tag", "")) for r in releases_to_retire])
    for rel in releases_to_retire:
        if (
            not _is_approved_legacy_metadata(
                str(rel.get("version", "")).strip() or None,
                str(rel.get("license", "")).strip() or None,
            )
            or str(rel.get("tag", "")).strip() not in APPROVED_LEGACY_RELEASE_TAGS
        ):
            raise RuntimeError(f"Retirement guard blocked unapproved/non-legacy release entry: {rel!r}")
        for asset_name in rel.get("assets", []):
            if is_protected_corresponding_source_asset(str(asset_name)):
                raise RuntimeError(
                    f"Retention guard blocked deletion of release {rel.get('tag')!r} with protected asset {asset_name!r}."
                )
    for art in artifacts_to_retire:
        if not is_retirable_legacy_artifact(art):
            raise RuntimeError(f"Retention guard blocked unapproved/protected artifact entry: {art!r}")

    if execute:
        raise RuntimeError(
            "Live deletion execution (--execute) is disabled: retire_legacy_binaries.py is strictly dry-run-only "
            "until a separate audited post-cutover main-push qualification and safe deletion proof is completed."
        )

    return {
        **plan,
        "mode": "dry-run",
        "executed": False,
        "bsl_qualified_run_id": bsl_qualified_run_id,
        "repo": repo,
        "deleted_releases": [],
        "deleted_artifacts": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Dry-run-only retirement planner for legacy pre-BSL (0.0.1 / GPL-3.0-or-later) binary releases and CI "
            "artifacts. Fails closed on protected corresponding-source releases/assets, unverified targets, or --execute."
        )
    )
    parser.add_argument("--inventory", required=True, type=Path, help="Path to JSON inventory of releases/artifacts")
    parser.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Disabled (always fails closed): live deletions require a separate audited post-cutover tool.",
    )
    parser.add_argument(
        "--bsl-qualified-run-id",
        default=None,
        help="Optional recorded run ID for dry-run audit reports (does not authorize live execution).",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="Optional GitHub repository in OWNER/REPO format recorded in dry-run audit reports.",
    )
    parser.add_argument(
        "--min-retention-years",
        type=int,
        default=WRITTEN_OFFER_VALIDITY_YEARS,
        help=f"Minimum retention period in years for corresponding-source releases (must be >= {WRITTEN_OFFER_VALIDITY_YEARS}).",
    )
    parser.add_argument("--output", type=Path, default=None, help="Optional file path to write JSON audit report.")
    args = parser.parse_args(argv)

    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    if not isinstance(inventory, Mapping):
        raise TypeError("Inventory JSON root must be an object.")

    plan = plan_legacy_binary_retirement(inventory, min_retention_years=args.min_retention_years)
    report = execute_retirement_plan(
        plan,
        execute=bool(args.execute),
        bsl_qualified_run_id=args.bsl_qualified_run_id,
        repo=args.repo,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
