"""Guarded retirement CLI for legacy pre-BSL (0.0.1 / GPL-3.0-or-later) binary releases and CI artifacts.

Defaults to dry-run mode and fails closed if any protected corresponding-source
release (such as ``third-party-source-qt-6.12.1``), corresponding-source archive,
``0.0.2+`` / ``BUSL-1.1`` artifact, or unverified/unknown-version item would be deleted.

Operational scope notes:
- CI package artifacts use 7-day retention (``retention-days: 7``) and are ephemeral
  CI/PR test artifacts distinct from authorized official distributions.
- Initially there are no public NAPOS application release tags (only the protected
  source-only ``third-party-source-qt-6.12.1`` release).
- Adding ``verify-release-gate`` to new commits validates new runs and does not prevent
  reruns of historical pre-0.0.2 workflow runs from executing their old committed YAML.
- Execution requires live GitHub API verification of the qualifying ``0.0.2`` / ``BUSL-1.1``
  ``main`` run (commit metadata + all required 4-platform CI jobs) and re-fetches every
  target release/artifact ID and its commit ``pyproject.toml`` immediately before mutation.

Usage:
    python packaging/ci/retire_legacy_binaries.py --inventory inventory.json
    python packaging/ci/retire_legacy_binaries.py --inventory inventory.json \\
        --execute --bsl-qualified-run-id 123456789 --repo mattmillartech/not-another-pos
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import re
import sys
import tomllib
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

APPROVED_LEGACY_VERSION = "0.0.1"
APPROVED_LEGACY_LICENSES: frozenset[str] = frozenset({"GPL-3.0-or-later"})
APPROVED_LEGACY_RELEASE_TAGS: frozenset[str] = frozenset({"v0.0.1", "0.0.1"})
REQUIRED_QUALIFIED_JOBS: frozenset[str] = frozenset(
    {
        "test (ubuntu-24.04)",
        "test (windows-2025)",
        "test (arch)",
        "test (fedora)",
        "package (deb)",
        "install (deb)",
        "package (arch)",
        "install (arch)",
        "package (rpm)",
        "install (rpm)",
        "package (windows)",
        "install (windows)",
        "ci-gate",
    }
)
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
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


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


def _github_api_get(url: str, token: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "napos-legacy-binary-retirement-guard",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError(f"GitHub API GET {url} returned unexpected status {response.status}")
        payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise TypeError(f"GitHub API GET {url} returned non-object JSON payload")
        return payload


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


def _fetch_commit_project_metadata(
    github_get: Callable[[str], Mapping[str, Any]],
    repo: str,
    ref: str,
) -> tuple[str, str]:
    """Fetch ``pyproject.toml`` at *ref* from GitHub Contents API and return ``(version, license)``."""
    quoted_ref = urllib.parse.quote(ref, safe="")
    url = f"https://api.github.com/repos/{repo}/contents/pyproject.toml?ref={quoted_ref}"
    payload = github_get(url)
    raw_content = payload.get("content")
    if not isinstance(raw_content, str) or not raw_content.strip():
        raise RuntimeError(f"Unable to read pyproject.toml content at ref {ref!r} from {url}")
    encoding = str(payload.get("encoding", "")).strip().lower()
    decoded = base64.b64decode(raw_content.encode("ascii")).decode("utf-8") if encoding == "base64" else raw_content
    pyproject = tomllib.loads(decoded)
    project = pyproject.get("project", {})
    if not isinstance(project, Mapping):
        raise TypeError(f"Malformed pyproject.toml at ref {ref!r}: missing [project] table")
    version = str(project.get("version", "")).strip()
    pkg_license = str(project.get("license", "")).strip()
    if not version or not pkg_license:
        raise RuntimeError(
            f"Incomplete pyproject.toml metadata at ref {ref!r}: version={version!r}, license={pkg_license!r}"
        )
    return version, pkg_license


def _verify_bsl_qualified_run_live(
    github_get: Callable[[str], Mapping[str, Any]],
    repo: str,
    qualified_id: str,
) -> dict[str, Any]:
    """Verify live on GitHub that *qualified_id* is a green 0.0.2+ / BUSL-1.1 main run with all required jobs."""
    run_url = f"https://api.github.com/repos/{repo}/actions/runs/{qualified_id}"
    run = github_get(run_url)
    if str(run.get("id", "")) != qualified_id:
        raise RuntimeError(
            f"Live run identity mismatch for --bsl-qualified-run-id {qualified_id!r}: got id={run.get('id')!r}"
        )
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise RuntimeError(
            f"BSL-qualified run {qualified_id} is not green (status={run.get('status')!r}, "
            f"conclusion={run.get('conclusion')!r})"
        )
    if run.get("head_branch") != "main":
        raise RuntimeError(
            f"BSL-qualified run {qualified_id} must be on 'main', got head_branch={run.get('head_branch')!r}"
        )
    head_sha = str(run.get("head_sha", "")).strip()
    if not _GIT_SHA_RE.match(head_sha):
        raise RuntimeError(f"BSL-qualified run {qualified_id} has invalid head_sha={head_sha!r}")

    run_version, run_license = _fetch_commit_project_metadata(github_get, repo, head_sha)
    parsed_ver = _parse_semver(run_version)
    min_bsl_ver = _parse_semver(APPLICATION_VERSION)
    if parsed_ver is None or min_bsl_ver is None or parsed_ver < min_bsl_ver or run_license != APPLICATION_LICENSE:
        raise RuntimeError(
            f"BSL-qualified run {qualified_id} (head_sha={head_sha}) is not {APPLICATION_VERSION}+ / "
            f"{APPLICATION_LICENSE}: got version={run_version!r}, license={run_license!r}"
        )

    jobs_url = f"https://api.github.com/repos/{repo}/actions/runs/{qualified_id}/jobs?per_page=100"
    jobs_payload = github_get(jobs_url)
    raw_jobs = jobs_payload.get("jobs")
    if not isinstance(raw_jobs, list):
        raise TypeError(f"Live jobs response for run {qualified_id} is missing 'jobs' list")
    jobs_by_name: dict[str, Mapping[str, Any]] = {}
    for job in raw_jobs:
        if isinstance(job, Mapping) and isinstance(job.get("name"), str):
            jobs_by_name[job["name"]] = job

    missing_jobs = sorted(REQUIRED_QUALIFIED_JOBS - jobs_by_name.keys())
    if missing_jobs:
        raise RuntimeError(f"BSL-qualified run {qualified_id} is missing required CI job(s): {missing_jobs}")
    failed_jobs = sorted(
        name
        for name in REQUIRED_QUALIFIED_JOBS
        if jobs_by_name[name].get("status") != "completed" or jobs_by_name[name].get("conclusion") != "success"
    )
    if failed_jobs:
        raise RuntimeError(f"BSL-qualified run {qualified_id} has non-green required CI job(s): {failed_jobs}")

    return {
        "id": qualified_id,
        "head_branch": "main",
        "head_sha": head_sha,
        "version": run_version,
        "license": run_license,
        "verified_jobs": len(REQUIRED_QUALIFIED_JOBS),
    }


def _verify_live_release_before_delete(
    github_get: Callable[[str], Mapping[str, Any]],
    repo: str,
    planned: Mapping[str, Any],
) -> None:
    """Re-fetch a release by ID immediately before deletion and fail closed on any drift or protection trigger."""
    release_id = planned.get("id")
    planned_tag = str(planned.get("tag", "")).strip()
    if not _is_positive_int(release_id) or not planned_tag:
        raise RuntimeError(f"Planned release entry is missing valid id/tag: {planned!r}")

    live = github_get(f"https://api.github.com/repos/{repo}/releases/{release_id}")
    if live.get("id") != release_id:
        raise RuntimeError(f"Live release ID mismatch: expected {release_id!r}, got {live.get('id')!r}")
    live_tag = str(live.get("tag_name", "")).strip()
    if live_tag != planned_tag:
        raise RuntimeError(
            f"Stale/spoofed release inventory for id={release_id}: planned tag={planned_tag!r}, live tag={live_tag!r}"
        )
    assert_release_retirement_safe([live_tag])
    if live_tag not in APPROVED_LEGACY_RELEASE_TAGS:
        raise RuntimeError(f"Live release {live_tag!r} (id={release_id}) is not an approved legacy release tag")

    live_assets_raw = live.get("assets", [])
    if not isinstance(live_assets_raw, list):
        raise TypeError(f"Live release {live_tag!r} (id={release_id}) has malformed assets list")
    live_asset_names = [
        str(asset.get("name", "") if isinstance(asset, Mapping) else asset).strip() for asset in live_assets_raw
    ]
    for asset_name in live_asset_names:
        if is_protected_corresponding_source_asset(asset_name):
            raise RuntimeError(
                f"Live retention guard blocked deletion of release {live_tag!r} (id={release_id}): "
                f"contains protected corresponding-source asset {asset_name!r}"
            )
    planned_assets = sorted(str(a).strip() for a in planned.get("assets", []))
    if sorted(live_asset_names) != planned_assets:
        raise RuntimeError(
            f"Stale release inventory for {live_tag!r} (id={release_id}): planned assets={planned_assets}, "
            f"live assets={sorted(live_asset_names)}"
        )

    commit_ref = str(live.get("target_commitish", "")).strip() or live_tag
    live_version, live_license = _fetch_commit_project_metadata(github_get, repo, commit_ref)
    if not _is_approved_legacy_metadata(live_version, live_license):
        raise RuntimeError(
            f"Live release {live_tag!r} (id={release_id}, ref={commit_ref!r}) is not approved legacy "
            f"{APPROVED_LEGACY_VERSION} / GPL-3.0-or-later: got version={live_version!r}, license={live_license!r}"
        )


def _verify_live_artifact_before_delete(
    github_get: Callable[[str], Mapping[str, Any]],
    repo: str,
    planned: Mapping[str, Any],
    qualified_run_id: int,
) -> None:
    """Re-fetch an artifact by ID immediately before deletion and verify live run/commit metadata."""
    artifact_id = planned.get("id")
    planned_name = str(planned.get("name", "")).strip()
    planned_run_id = planned.get("workflow_run_id")
    if not _is_positive_int(artifact_id) or not planned_name or not _is_positive_int(planned_run_id):
        raise RuntimeError(f"Planned artifact entry is missing valid id/name/workflow_run_id: {planned!r}")

    live = github_get(f"https://api.github.com/repos/{repo}/actions/artifacts/{artifact_id}")
    if live.get("id") != artifact_id:
        raise RuntimeError(f"Live artifact ID mismatch: expected {artifact_id!r}, got {live.get('id')!r}")
    live_name = str(live.get("name", "")).strip()
    if live_name != planned_name:
        raise RuntimeError(
            f"Stale/spoofed artifact inventory for id={artifact_id}: planned name={planned_name!r}, live name={live_name!r}"
        )
    if live.get("expired") is True:
        raise RuntimeError(f"Live artifact {live_name!r} (id={artifact_id}) is already expired")
    if is_protected_corresponding_source_asset(live_name):
        raise RuntimeError(
            f"Live retention guard blocked deletion of protected artifact {live_name!r} (id={artifact_id})"
        )

    live_run = live.get("workflow_run")
    if not isinstance(live_run, Mapping):
        raise TypeError(f"Live artifact {live_name!r} (id={artifact_id}) is missing workflow_run provenance")
    live_run_id = live_run.get("id")
    if live_run_id != planned_run_id:
        raise RuntimeError(
            f"Stale/spoofed artifact workflow_run_id for id={artifact_id}: planned={planned_run_id!r}, live={live_run_id!r}"
        )
    if live_run_id == qualified_run_id:
        raise RuntimeError(
            f"Retention guard blocked deletion of artifact {live_name!r} (id={artifact_id}) belonging to "
            f"BSL-qualified run {qualified_run_id}"
        )
    head_sha = str(live_run.get("head_sha", "")).strip()
    if not _GIT_SHA_RE.match(head_sha):
        raise RuntimeError(
            f"Live artifact {live_name!r} (id={artifact_id}) workflow_run is missing a valid 40-char head_sha: {head_sha!r}"
        )

    live_version, live_license = _fetch_commit_project_metadata(github_get, repo, head_sha)
    if not _is_approved_legacy_metadata(live_version, live_license):
        raise RuntimeError(
            f"Live artifact {live_name!r} (id={artifact_id}, head_sha={head_sha}) is not approved legacy "
            f"{APPROVED_LEGACY_VERSION} / GPL-3.0-or-later: got version={live_version!r}, license={live_license!r}"
        )


def execute_retirement_plan(
    plan: Mapping[str, Any],
    *,
    execute: bool = False,
    bsl_qualified_run_id: str | None = None,
    repo: str | None = None,
    github_get: Callable[[str], Mapping[str, Any]] | None = None,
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
    if not repo or "/" not in repo:
        raise RuntimeError("--repo OWNER/REPO is required when --execute is enabled.")

    needs_default_api = github_get is None or delete_release is None or delete_artifact is None
    token = ""
    if needs_default_api:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("GITHUB_TOKEN must be set when --execute uses the GitHub API.")

    live_get: Callable[[str], Mapping[str, Any]]
    if github_get is not None:
        live_get = github_get
    else:

        def _default_get(url: str) -> Mapping[str, Any]:
            return _github_api_get(url, token)

        live_get = _default_get

    if delete_release is None:

        def _default_delete_release(entry: dict[str, Any]) -> None:
            release_id = entry.get("id")
            if not _is_positive_int(release_id):
                raise RuntimeError(f"Release {entry.get('tag')!r} is missing valid positive integer 'id'.")
            _github_api_delete(f"https://api.github.com/repos/{repo}/releases/{release_id}", token)

        delete_release = _default_delete_release

    if delete_artifact is None:

        def _default_delete_artifact(entry: dict[str, Any]) -> None:
            artifact_id = entry.get("id")
            if not _is_positive_int(artifact_id):
                raise RuntimeError(f"Artifact {entry.get('name')!r} is missing valid positive integer 'id'.")
            _github_api_delete(f"https://api.github.com/repos/{repo}/actions/artifacts/{artifact_id}", token)

        delete_artifact = _default_delete_artifact

    # Authoritative live verification of the qualifying 0.0.2 / BUSL-1.1 run before any mutation.
    qualified_run_evidence = _verify_bsl_qualified_run_live(live_get, repo, qualified_id)
    qualified_run_int = int(qualified_id)

    deleted_releases: list[str] = []
    for rel in releases_to_retire:
        _verify_live_release_before_delete(live_get, repo, rel)
        delete_release(rel)
        deleted_releases.append(str(rel["tag"]))

    deleted_artifacts: list[dict[str, Any]] = []
    for art in artifacts_to_retire:
        _verify_live_artifact_before_delete(live_get, repo, art, qualified_run_int)
        delete_artifact(art)
        deleted_artifacts.append({"id": art.get("id"), "name": art.get("name")})

    return {
        **plan,
        "mode": "execute",
        "executed": True,
        "bsl_qualified_run_id": qualified_id,
        "bsl_qualified_run_evidence": qualified_run_evidence,
        "deleted_releases": deleted_releases,
        "deleted_artifacts": deleted_artifacts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Guarded retirement CLI for legacy pre-BSL (0.0.1 / GPL-3.0-or-later) binary releases and CI artifacts. "
            "Defaults to dry-run and fails closed on protected corresponding-source releases/assets or unverified targets."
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
        help="Numeric GitHub Actions workflow run ID of a green 0.0.2 / BUSL-1.1 main build qualifying retirement.",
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
