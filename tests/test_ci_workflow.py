"""Regression tests for GitHub Actions CI workflow security and merge gating."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
PYPROJECT = ROOT / "pyproject.toml"
PRE_COMMIT_CONFIG = ROOT / ".pre-commit-config.yaml"
AGENTS_MD = ROOT / "AGENTS.md"

USES_LINE_RE = re.compile(r"^(?P<indent>\s*)(?:-\s+)?uses:\s*(?P<value>.+?)\s*$")
PINNED_ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}(?:\s+#.*)?$")
JOB_KEY_RE = re.compile(r"^(?P<key>[A-Za-z0-9_-]+):\s*(?:#.*)?$")


def _strip_yaml_comment(value: str) -> str:
    return value.split("#", 1)[0].strip()


def _parse_workflow_concurrency(text: str) -> dict[str, str]:
    """Return key -> value pairs from a workflow's top-level `concurrency` block."""
    concurrency: dict[str, str] = {}
    in_concurrency = False
    concurrency_indent = 0

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if not in_concurrency:
            if indent == 0 and re.match(r"^concurrency:\s*(?:#.*)?$", raw_line):
                in_concurrency = True
                concurrency_indent = indent
            continue

        if indent <= concurrency_indent:
            break

        match = re.match(r"^(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)$", stripped)
        assert match, f"Expected key: value under concurrency:, got: {raw_line!r}"
        value = _strip_yaml_comment(match.group("value")).strip("\"'")
        concurrency[match.group("key")] = value

    return concurrency


def _parse_workflow_jobs(text: str) -> dict[str, list[str]]:
    """Return a mapping of job key -> raw body lines from a GitHub Actions workflow."""
    lines = text.splitlines()
    jobs: dict[str, list[str]] = {}
    in_jobs = False
    jobs_indent = 0
    job_indent: int | None = None
    current_job: str | None = None

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            if current_job is not None:
                jobs[current_job].append(raw_line)
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if not in_jobs:
            if re.match(r"^\s*jobs:\s*(?:#.*)?$", raw_line):
                in_jobs = True
                jobs_indent = indent
            continue

        if indent <= jobs_indent:
            break

        if job_indent is None:
            job_indent = indent

        if indent == job_indent:
            match = JOB_KEY_RE.match(stripped)
            assert match, f"Expected job key under jobs:, got: {raw_line!r}"
            current_job = match.group("key")
            jobs[current_job] = []
        elif current_job is not None:
            jobs[current_job].append(raw_line)

    return jobs


def _parse_job_needs(job_lines: list[str]) -> list[str]:
    """Extract the list of job keys declared in a job's `needs` field."""
    needs: list[str] = []
    in_needs = False
    needs_indent = 0

    for raw_line in job_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if in_needs:
            if indent <= needs_indent:
                break
            if stripped.startswith("- "):
                item = _strip_yaml_comment(stripped[2:]).strip("\"'")
                if item:
                    needs.append(item)
            continue

        match = re.match(r"^\s*needs:\s*(?P<value>.*)$", raw_line)
        if not match:
            continue

        value = _strip_yaml_comment(match.group("value"))
        if not value:
            in_needs = True
            needs_indent = indent
        elif value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            if inner:
                needs.extend(part.strip().strip("\"'") for part in inner.split(",") if part.strip())
            break
        else:
            needs.append(value.strip("\"'"))
            break

    return needs


def _missing_ci_gate_needs(workflow_text: str) -> list[str]:
    """Return sorted upstream CI job keys omitted from `ci-gate` `needs`."""
    jobs = _parse_workflow_jobs(workflow_text)
    assert "ci-gate" in jobs, "Expected a `ci-gate` job in .github/workflows/ci.yml"
    upstream_jobs = {job for job in jobs if job != "ci-gate"}
    gate_needs = set(_parse_job_needs(jobs["ci-gate"]))
    return sorted(upstream_jobs - gate_needs)


def _extract_ci_gate_python_script(job_lines: list[str]) -> str:
    """Extract the inline python3 heredoc script from the `ci-gate` job."""
    in_heredoc = False
    script_lines: list[str] = []
    for raw_line in job_lines:
        stripped = raw_line.strip()
        if not in_heredoc:
            if stripped == "python3 - <<'PY'":
                in_heredoc = True
            continue
        if stripped == "PY":
            break
        script_lines.append(raw_line)

    assert in_heredoc and script_lines, "Expected an inline python3 heredoc script in `ci-gate`"
    return textwrap.dedent("\n".join(script_lines)) + "\n"


def _iter_step_blocks(lines: list[str]) -> list[list[tuple[int, str]]]:
    """Return step blocks from a GitHub Actions workflow as lists of (line_number, line)."""
    steps: list[list[tuple[int, str]]] = []
    in_steps = False
    steps_indent = 0
    current_step: list[tuple[int, str]] | None = None
    step_indent = 0

    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            if current_step is not None:
                current_step.append((line_no, raw_line))
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if in_steps and indent <= steps_indent:
            if current_step is not None:
                steps.append(current_step)
                current_step = None
            in_steps = False

        if re.match(r"^\s*steps:\s*(?:#.*)?$", raw_line):
            in_steps = True
            steps_indent = indent
            continue

        if in_steps:
            if stripped.startswith("- ") and (current_step is None or indent <= step_indent):
                if current_step is not None:
                    steps.append(current_step)
                current_step = [(line_no, raw_line)]
                step_indent = indent
            elif current_step is not None:
                current_step.append((line_no, raw_line))

    if current_step is not None:
        steps.append(current_step)

    return steps


def test_ci_workflow_pins_all_external_actions_to_full_commit_sha() -> None:
    lines = CI_WORKFLOW.read_text(encoding="utf-8").splitlines()
    external_uses: list[tuple[int, str]] = []

    for line_no, line in enumerate(lines, start=1):
        if line.lstrip().startswith("#"):
            continue
        match = USES_LINE_RE.match(line)
        if not match:
            continue
        value = match.group("value")
        if value.startswith(("./", "docker://")):
            continue
        external_uses.append((line_no, value))

    assert external_uses, "Expected at least one external `uses:` reference in .github/workflows/ci.yml"

    unpinned = [(line_no, value) for line_no, value in external_uses if not PINNED_ACTION_RE.match(value)]
    assert not unpinned, f"Unpinned external GitHub Actions references found: {unpinned}"


def test_ci_workflow_disables_checkout_credential_persistence() -> None:
    lines = CI_WORKFLOW.read_text(encoding="utf-8").splitlines()
    checkout_steps = 0
    missing_disable: list[int] = []

    for step in _iter_step_blocks(lines):
        checkout_line_no: int | None = None
        for line_no, line in step:
            match = USES_LINE_RE.match(line)
            if match and match.group("value").startswith("actions/checkout@"):
                checkout_line_no = line_no
                break

        if checkout_line_no is None:
            continue

        checkout_steps += 1
        in_with = False
        with_indent = 0
        has_persist_false = False

        for _, line in step:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            if in_with and indent <= with_indent:
                in_with = False
            if re.match(r"^\s*with:\s*(?:#.*)?$", line):
                in_with = True
                with_indent = indent
                continue
            if in_with and re.match(r"^\s*persist-credentials:\s*false\s*(?:#.*)?$", line):
                has_persist_false = True
                break

        if not has_persist_false:
            missing_disable.append(checkout_line_no)

    assert checkout_steps > 0, "Expected at least one actions/checkout step in .github/workflows/ci.yml"
    assert not missing_disable, (
        f"actions/checkout steps missing `with: persist-credentials: false` at lines: {missing_disable}"
    )


def test_ci_gate_covers_every_ci_job() -> None:
    workflow_text = CI_WORKFLOW.read_text(encoding="utf-8")
    jobs = _parse_workflow_jobs(workflow_text)
    assert "ci-gate" in jobs, "Expected a `ci-gate` job in .github/workflows/ci.yml"

    upstream_jobs = {job for job in jobs if job != "ci-gate"}
    gate_needs_list = _parse_job_needs(jobs["ci-gate"])
    gate_needs = set(gate_needs_list)

    missing = _missing_ci_gate_needs(workflow_text)
    assert not missing, f"CI jobs missing from `ci-gate` `needs`: {missing}"

    unknown = sorted(gate_needs - upstream_jobs)
    assert not unknown, f"Unknown or self-referential jobs listed in `ci-gate` `needs`: {unknown}"
    assert len(gate_needs_list) == len(gate_needs), f"Duplicate entries in `ci-gate` `needs`: {gate_needs_list}"


def test_ci_gate_missing_job_detector_catches_unwired_job() -> None:
    sample_workflow = textwrap.dedent(
        """\
        name: CI
        jobs:
          test:
            runs-on: ubuntu-24.04
          arch:
            runs-on: ubuntu-24.04
          new-distro:
            runs-on: ubuntu-24.04
          ci-gate:
            if: always()
            needs:
              - test
              - arch
            runs-on: ubuntu-24.04
        """
    )
    assert _missing_ci_gate_needs(sample_workflow) == ["new-distro"]


def test_ci_gate_job_configuration_is_lightweight_and_always_runs() -> None:
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))
    gate_lines = jobs["ci-gate"]
    gate_body = "\n".join(gate_lines)

    assert any(re.match(r"^\s*if:\s*always\(\)\s*(?:#.*)?$", line) for line in gate_lines)
    assert any(re.match(r"^\s*runs-on:\s*ubuntu-24\.04\s*(?:#.*)?$", line) for line in gate_lines)

    timeout_matches = [
        int(match.group("minutes"))
        for line in gate_lines
        if (match := re.match(r"^\s*timeout-minutes:\s*(?P<minutes>\d+)\s*(?:#.*)?$", line))
    ]
    assert len(timeout_matches) == 1 and 1 <= timeout_matches[0] <= 10

    assert "actions/checkout" not in gate_body
    assert "uv sync" not in gate_body
    assert not any(re.match(r"^\s*container:", line) for line in gate_lines)


@pytest.mark.parametrize(
    ("results", "should_pass"),
    [
        ({"test": "success", "arch": "success", "install-windows": "success"}, True),
        ({"test": "success", "package-deb": "skipped", "install-deb": "skipped"}, True),
        ({"test": "success", "package-windows": "failure", "install-windows": "skipped"}, False),
        ({"test": "success", "arch": "failure"}, False),
        ({"test": "success", "fedora": "cancelled"}, False),
        ({"test": "success", "install-rpm": "timed_out"}, False),
        ({}, False),
    ],
)
def test_ci_gate_script_enforces_upstream_results(results: dict[str, str], should_pass: bool) -> None:
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))
    script = _extract_ci_gate_python_script(jobs["ci-gate"])
    payload = {job: {"result": result} for job, result in results.items()}

    proc = subprocess.run(
        [sys.executable, "-"],
        input=script,
        text=True,
        capture_output=True,
        env={**os.environ, "NEEDS_JSON": json.dumps(payload)},
        check=False,
    )

    if should_pass:
        assert proc.returncode == 0, f"Expected exit 0, got {proc.returncode}: {proc.stderr}"
    else:
        assert proc.returncode != 0, f"Expected non-zero exit for {results}, stdout={proc.stdout!r}"


def test_ci_workflow_limits_upload_artifact_retention_and_compression() -> None:
    lines = CI_WORKFLOW.read_text(encoding="utf-8").splitlines()
    upload_steps = 0
    invalid_retention: list[int] = []
    missing_zero_compression: list[int] = []

    for step in _iter_step_blocks(lines):
        upload_line_no: int | None = None
        for line_no, line in step:
            match = USES_LINE_RE.match(line)
            if match and match.group("value").startswith("actions/upload-artifact@"):
                upload_line_no = line_no
                break

        if upload_line_no is None:
            continue

        upload_steps += 1
        in_with = False
        with_indent = 0
        retention_days: int | None = None
        has_zero_compression = False

        for _, line in step:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            if in_with and indent <= with_indent:
                in_with = False
            if re.match(r"^\s*with:\s*(?:#.*)?$", line):
                in_with = True
                with_indent = indent
                continue
            if not in_with:
                continue

            retention_match = re.match(r"^\s*retention-days:\s*(\d+)\s*(?:#.*)?$", line)
            if retention_match:
                retention_days = int(retention_match.group(1))
            if re.match(r"^\s*compression-level:\s*0\s*(?:#.*)?$", line):
                has_zero_compression = True

        if retention_days is None or not (1 <= retention_days <= 7):
            invalid_retention.append(upload_line_no)
        if not has_zero_compression:
            missing_zero_compression.append(upload_line_no)

    assert upload_steps > 0, "Expected at least one actions/upload-artifact step in .github/workflows/ci.yml"
    assert not invalid_retention, (
        f"actions/upload-artifact steps missing small positive `with: retention-days` at lines: {invalid_retention}"
    )
    assert not missing_zero_compression, (
        f"actions/upload-artifact steps missing `with: compression-level: 0` at lines: {missing_zero_compression}"
    )


def test_ci_workflow_concurrency_retains_distinct_main_pushes() -> None:
    concurrency = _parse_workflow_concurrency(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert "group" in concurrency, "Expected top-level `concurrency.group` in .github/workflows/ci.yml"
    assert "cancel-in-progress" in concurrency, (
        "Expected top-level `concurrency.cancel-in-progress` in .github/workflows/ci.yml"
    )

    group = concurrency["group"]
    assert "github.ref" in group, f"Expected `concurrency.group` to key on `github.ref`, got: {group!r}"
    assert group == "${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.ref || github.sha }}"
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def _extract_mypy_targets(command: str) -> list[str]:
    """Return positional target paths passed to `mypy` in a shell command."""
    tokens = shlex.split(command)
    mypy_index = tokens.index("mypy")
    return [token for token in tokens[mypy_index + 1 :] if not token.startswith("-")]


def _ci_mypy_targets() -> list[str]:
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))
    test_lines = jobs["test"]
    commands = [
        match.group("cmd")
        for line in test_lines
        if (match := re.match(r"^\s*(?:-\s+)?run:\s*(?P<cmd>.*\bmypy\b.+?)\s*$", line))
    ]
    assert len(commands) == 1, f"Expected exactly one mypy command in CI test job, found: {commands}"
    return _extract_mypy_targets(commands[0])


def _pre_commit_mypy_targets() -> list[str]:
    lines = PRE_COMMIT_CONFIG.read_text(encoding="utf-8").splitlines()
    entries = [
        match.group("cmd") for line in lines if (match := re.match(r"^\s*entry:\s*(?P<cmd>.*\bmypy\b.+?)\s*$", line))
    ]
    assert len(entries) == 1, f"Expected exactly one mypy entry in .pre-commit-config.yaml, found: {entries}"
    return _extract_mypy_targets(entries[0])


def _agents_md_mypy_target_lists() -> list[list[str]]:
    text = AGENTS_MD.read_text(encoding="utf-8")
    commands = [match.group(0) for match in re.finditer(r"uv run --locked --extra agent mypy\s+[^`\n]+", text)]
    assert len(commands) >= 2, f"Expected at least two mypy commands in AGENTS.md, found: {commands}"
    return [_extract_mypy_targets(command) for command in commands]


def test_ruff_config_includes_pyw_files() -> None:
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    ruff_config = pyproject.get("tool", {}).get("ruff", {})
    included_patterns = [
        *ruff_config.get("include", []),
        *ruff_config.get("extend-include", []),
    ]
    assert "*.pyw" in included_patterns, (
        f"Expected [tool.ruff] in pyproject.toml to include '*.pyw', got: {included_patterns}"
    )


def test_mypy_targets_match_across_ci_pre_commit_and_agents_md() -> None:
    ci_targets = _ci_mypy_targets()
    pre_commit_targets = _pre_commit_mypy_targets()
    agents_target_lists = _agents_md_mypy_target_lists()

    assert pre_commit_targets == ci_targets, (
        f"Mypy targets in .pre-commit-config.yaml ({pre_commit_targets}) "
        f"do not match .github/workflows/ci.yml ({ci_targets})"
    )
    for targets in agents_target_lists:
        assert targets == ci_targets, (
            f"Mypy targets in AGENTS.md ({targets}) do not match .github/workflows/ci.yml ({ci_targets})"
        )

    packaging_python_files = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "packaging").rglob("*")
        if path.is_file() and path.suffix in {".py", ".pyw"}
    )
    assert packaging_python_files, "Expected at least one .py or .pyw file under packaging/"

    uncovered = [
        rel_path
        for rel_path in packaging_python_files
        if rel_path not in ci_targets
        and (
            rel_path.endswith(".pyw") or not any(rel_path.startswith(f"{target.rstrip('/')}/") for target in ci_targets)
        )
    ]
    assert not uncovered, f"Packaging Python files missing from mypy targets ({ci_targets}): {uncovered}"


PACKAGE_ARTIFACT_GLOBS = {
    "package-deb": "build/packages/*.deb",
    "package-arch": "build/packages/*.pkg.tar.*",
    "package-rpm": "build/packages/*.rpm",
    "package-windows": "build/packages/*.exe",
}

INSTALL_JOBS = ("install-deb", "install-arch", "install-rpm", "install-windows")


def _parse_permissions_block(lines: list[str], *, expected_indent: int | None = None) -> dict[str, str]:
    """Return key -> value pairs from a `permissions:` mapping block."""
    permissions: dict[str, str] = {}
    in_permissions = False
    permissions_indent = 0

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if not in_permissions:
            if (expected_indent is None or indent == expected_indent) and re.match(
                r"^\s*permissions:\s*(?:#.*)?$", raw_line
            ):
                in_permissions = True
                permissions_indent = indent
            continue

        if indent <= permissions_indent:
            break

        match = re.match(r"^(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)$", stripped)
        assert match, f"Expected key: value under permissions:, got: {raw_line!r}"
        permissions[match.group("key")] = _strip_yaml_comment(match.group("value")).strip("\"'")

    return permissions


def _step_text(step: list[tuple[int, str]]) -> str:
    return "\n".join(line for _, line in step)


def test_ci_workflow_scopes_attestation_permissions_to_package_jobs() -> None:
    workflow_text = CI_WORKFLOW.read_text(encoding="utf-8")
    top_permissions = _parse_permissions_block(workflow_text.splitlines(), expected_indent=0)
    assert top_permissions == {"contents": "read"}, (
        f"Expected top-level permissions to stay {{'contents': 'read'}}, got: {top_permissions}"
    )

    jobs = _parse_workflow_jobs(workflow_text)
    for job_name, job_lines in jobs.items():
        job_permissions = _parse_permissions_block(job_lines)
        if job_name in PACKAGE_ARTIFACT_GLOBS:
            assert job_permissions == {
                "contents": "read",
                "id-token": "write",
                "attestations": "write",
            }, f"Unexpected permissions on {job_name}: {job_permissions}"
        else:
            assert "id-token" not in job_permissions and "attestations" not in job_permissions, (
                f"Non-packaging job {job_name!r} must not grant attestation permissions: {job_permissions}"
            )


def test_ci_package_jobs_generate_and_upload_sha256sums_and_attest_main() -> None:
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))

    for job_name, artifact_glob in PACKAGE_ARTIFACT_GLOBS.items():
        assert job_name in jobs, f"Expected job {job_name!r} in .github/workflows/ci.yml"
        steps = _iter_step_blocks(jobs[job_name])

        checksum_idx: int | None = None
        attest_idx: int | None = None
        upload_idx: int | None = None

        for idx, step in enumerate(steps):
            text = _step_text(step)
            if "SHA256SUMS" in text and ("sha256sum" in text or "Get-FileHash" in text):
                checksum_idx = idx
            if "actions/attest-build-provenance@" in text:
                attest_idx = idx
                assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in text, (
                    f"{job_name} attestation step must be gated to push on refs/heads/main"
                )
                assert f"subject-path: {artifact_glob}" in text, (
                    f"{job_name} attestation step must set subject-path to {artifact_glob!r}"
                )
            if "actions/upload-artifact@" in text:
                upload_idx = idx
                assert artifact_glob in text, f"{job_name} upload step must include {artifact_glob!r}"
                assert "build/packages/SHA256SUMS" in text, (
                    f"{job_name} upload step must include 'build/packages/SHA256SUMS'"
                )

        assert checksum_idx is not None, f"{job_name} is missing a SHA256SUMS generation step"
        assert attest_idx is not None, f"{job_name} is missing an actions/attest-build-provenance step"
        assert upload_idx is not None, f"{job_name} is missing an actions/upload-artifact step"
        assert checksum_idx < upload_idx, f"{job_name} must generate SHA256SUMS before uploading artifacts"


def test_ci_install_jobs_verify_sha256sums_before_installing() -> None:
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))

    for job_name in INSTALL_JOBS:
        assert job_name in jobs, f"Expected job {job_name!r} in .github/workflows/ci.yml"
        steps = _iter_step_blocks(jobs[job_name])

        download_idx: int | None = None
        verify_idx: int | None = None
        install_idx: int | None = None

        for idx, step in enumerate(steps):
            text = _step_text(step)
            if "actions/download-artifact@" in text:
                download_idx = idx
            elif "SHA256SUMS" in text and ("sha256sum --" in text or "Get-FileHash" in text):
                if "Get-FileHash" in text:
                    assert "$files.Count -ne 1" in text and "$name -cne $files[0].Name" in text
                else:
                    assert 'test "$actual" = "$(cat SHA256SUMS)"' in text
                verify_idx = idx
            elif any(
                marker in text for marker in ("apt-get install", "pacman -U", "dnf install", "verify-windows.ps1")
            ):
                install_idx = idx

        assert download_idx is not None, f"{job_name} is missing an actions/download-artifact step"
        assert verify_idx is not None, f"{job_name} is missing a SHA256SUMS verification step"
        assert install_idx is not None, f"{job_name} is missing an install step"
        assert download_idx < verify_idx < install_idx, (
            f"{job_name} must verify SHA256SUMS after downloading and before installing "
            f"(download={download_idx}, verify={verify_idx}, install={install_idx})"
        )
