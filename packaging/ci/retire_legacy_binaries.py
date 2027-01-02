"""Guarded retirement CLI for legacy pre-BSL (0.0.1 / GPL-3.0-or-later) binary releases and CI artifacts.

Defaults to dry-run mode and fails closed if any protected corresponding-source
release (such as ``third-party-source-qt-6.12.1``), corresponding-source archive,
or ``0.0.2+`` / ``BUSL-1.1`` artifact would be deleted.

Usage:
    python packaging/ci/retire_legacy_binaries.py --inventory inventory.json
    python packaging/ci/retire_legacy_binaries.py --inventory inventory.json \
        --execute --bsl-qualified-run-id 123456789 --repo mattmillartech/not-another-pos
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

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
_POSITIVE_INT_RE = re.compile(r"^[1-9]\d*$")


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


def _is_bsl_or_newer(version: str | None, license_expr: str | None) -> bool:
    if license_expr and license_expr.strip().upper() == APPLICATION_LICENSE.upper():
        return True
    if version:
        parsed = _parse_semver(version)
        bsl_min = _parse_semver(APPLICATION_VERSION)
        if parsed is not None and bsl_min is not None and parsed >= bsl_min:
            return True
    return False


def is_retirable_legacy_artifact(artifact: Mapping[str, Any]) -> bool:
    """Return True only for legacy pre-BSL (0.0.1 / GPL) binary installer artifacts."""
    if artifact.get("protected"):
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
    if any(name == prefix or name.startswith(f"{prefix}-") for prefix in _LEGACY_BINARY_ARTIFACT_PREFIXES):
        return True
    return version == "0.0.1" and (license_expr is None or "GPL" in license_expr.upper())


def plan_legacy_binary_retirement(
    inventory: Mapping[str, Any],
    *,
    min_retention_years: int = WRITTEN_OFFER_VALIDITY_YEARS,
) -> dict[str, Any]:
    """Validate *inventory* and build a fail-closed retirement plan.

    Raises ``RuntimeError`` if any protected corresponding-source release,
    corresponding-source asset, or ``0.0.2+`` / ``BUSL-1.1`` item is marked for
    retirement, or if ``min_retention_years`` is below the 3-year LGPLv3 floor.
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
        requested_retire = bool(item.get("retire", False))
        protected_tag = is_protected_corresponding_source_release(tag)
        protected_assets = [name for name in asset_names if is_protected_corresponding_source_asset(name)]
        is_bsl = _is_bsl_or_newer(version, license_expr)

        if requested_retire:
            explicit_retire_tags.append(tag)
            if protected_tag:
                # Delegate directly to check_installed.assert_release_retirement_safe for canonical guard error.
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
            releases_to_retire.append(
                {
                    "id": item.get("id"),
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
        requested_retire = bool(item.get("retire", False))
        retirable = is_retirable_legacy_artifact(item)

        if requested_retire and not retirable:
            raise RuntimeError(
                f"Retention guard blocked retirement of protected or non-legacy artifact {name!r} "
                f"(id={item.get('id')!r}, version={item.get('version')!r}, license={item.get('license')!r})."
            )

        if requested_retire or (item.get("retire") is None and retirable):
            artifacts_to_retire.append(
                {
                    "id": item.get("id"),
                    "name": name,
                    "workflow_run_id": item.get("workflow_run_id"),
                    "version": item.get("version"),
                    "license": item.get("license"),
                }
            )
        else:
            reason = (
                "protected_corresponding_source_asset"
                if is_protected_corresponding_source_asset(name)
                else "current_bsl_or_protected_artifact"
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
        "application_version": APPLICATION_VERSION,
        "application_license": APPLICATION_LICENSE,
        "protected_release_tag": CORRESPONDING_SOURCE_RELEASE_TAG,
        "minimum_retention_years": min_retention_years,
        "releases_to_retire": releases_to_retire,
        "preserved_releases": preserved_releases,
        "artifacts_to_retire": artifacts_to_retire,
        "preserved_artifacts": preserved_artifacts,
    }


def _github_api_delete(url: str, token: str) -> None:
    req = urllib.request.Request(
        url,
        method="DELETE",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "napos-legacy-binary-retirement-guard",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"GitHub API DELETE {url} returned unexpected status {response.status}")


def execute_retirement_plan(
    plan: Mapping[str, Any],
    *,
    execute: bool = False,
    bsl_qualified_run_id: str | None = None,
    repo: str | None = None,
    delete_release: Callable[[dict[str, Any]], None] | None = None,
    delete_artifact: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute *plan* when ``execute=True``; otherwise return a dry-run audit report."""
    min_years = int(plan.get("minimum_retention_years", 0))
    if min_years < WRITTEN_OFFER_VALIDITY_YEARS:
        raise RuntimeError(
            f"Retention guard requires minimum_retention_years >= {WRITTEN_OFFER_VALIDITY_YEARS}; got {min_years}."
        )

    releases_to_retire: list[dict[str, Any]] = list(plan.get("releases_to_retire", []))
    artifacts_to_retire: list[dict[str, Any]] = list(plan.get("artifacts_to_retire", []))

    # Re-verify release and asset protection immediately before any action.
    assert_release_retirement_safe([str(r.get("tag", "")) for r in releases_to_retire])
    for rel in releases_to_retire:
        for asset_name in rel.get("assets", []):
            if is_protected_corresponding_source_asset(str(asset_name)):
                raise RuntimeError(
                    f"Retention guard blocked deletion of release {rel.get('tag')!r} with protected asset {asset_name!r}."
                )
    for art in artifacts_to_retire:
        if is_protected_corresponding_source_asset(str(art.get("name", ""))):
            raise RuntimeError(f"Retention guard blocked deletion of protected artifact {art.get('name')!r}.")

    if not execute:
        return {
            **plan,
            "mode": "dry-run",
            "executed": False,
            "bsl_qualified_run_id": bsl_qualified_run_id,
            "deleted_releases": [],
            "deleted_artifacts": [],
        }

    qualified_id = (bsl_qualified_run_id or "").strip()
    if not _POSITIVE_INT_RE.match(qualified_id):
        raise RuntimeError(
            "Refusing to execute legacy binary retirement without a valid numeric --bsl-qualified-run-id "
            "referencing a green 0.0.2 / BUSL-1.1 workflow run."
        )

    if delete_release is None or delete_artifact is None:
        if not repo or "/" not in repo:
            raise RuntimeError("--repo OWNER/REPO is required when --execute uses the GitHub API.")
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("GITHUB_TOKEN must be set when --execute uses the GitHub API.")
        if delete_release is None:

            def _default_delete_release(entry: dict[str, Any]) -> None:
                release_id = entry.get("id")
                if release_id is None:
                    raise RuntimeError(f"Release {entry.get('tag')!r} is missing numeric 'id'.")
                _github_api_delete(f"https://api.github.com/repos/{repo}/releases/{release_id}", token)

            delete_release = _default_delete_release
        if delete_artifact is None:

            def _default_delete_artifact(entry: dict[str, Any]) -> None:
                artifact_id = entry.get("id")
                if artifact_id is None:
                    raise RuntimeError(f"Artifact {entry.get('name')!r} is missing numeric 'id'.")
                _github_api_delete(f"https://api.github.com/repos/{repo}/actions/artifacts/{artifact_id}", token)

            delete_artifact = _default_delete_artifact

    deleted_releases: list[str] = []
    for rel in releases_to_retire:
        delete_release(rel)
        deleted_releases.append(str(rel["tag"]))

    deleted_artifacts: list[dict[str, Any]] = []
    for art in artifacts_to_retire:
        delete_artifact(art)
        deleted_artifacts.append({"id": art.get("id"), "name": art.get("name")})

    return {
        **plan,
        "mode": "execute",
        "executed": True,
        "bsl_qualified_run_id": qualified_id,
        "deleted_releases": deleted_releases,
        "deleted_artifacts": deleted_artifacts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Guarded retirement CLI for legacy pre-BSL (0.0.1 / GPL) binary releases and CI artifacts. "
            "Defaults to dry-run and fails closed on protected corresponding-source releases/assets."
        )
    )
    parser.add_argument("--inventory", required=True, type=Path, help="Path to JSON inventory of releases/artifacts")
    parser.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Execute deletions (requires --bsl-qualified-run-id, --repo, and GITHUB_TOKEN). Defaults to dry-run.",
    )
    parser.add_argument(
        "--bsl-qualified-run-id",
        default=None,
        help="Numeric GitHub Actions workflow run ID of a green 0.0.2 / BUSL-1.1 build qualifying retirement.",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="GitHub repository in OWNER/REPO format (required with --execute).",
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
