"""Regression tests for GitHub Actions CI workflow security and merge gating."""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import tomllib
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
PYPROJECT = ROOT / "pyproject.toml"
PRE_COMMIT_CONFIG = ROOT / ".pre-commit-config.yaml"
AGENTS_MD = ROOT / "AGENTS.md"
README_MD = ROOT / "README.md"
DEBIAN_CONTROL = ROOT / "packaging" / "debian" / "control"
ARCH_PKGBUILD = ROOT / "packaging" / "arch" / "PKGBUILD"
FEDORA_SPEC = ROOT / "packaging" / "fedora" / "not-another-pos.spec"
VERIFY_WINDOWS_PS1 = ROOT / "packaging" / "ci" / "verify-windows.ps1"
INSTALL_RPM_SCRIPT = ROOT / "packaging" / "ci" / "install-rpm.sh"
VERIFY_LINUX_SCRIPT = ROOT / "packaging" / "ci" / "verify-linux.sh"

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
    commands = [match.group(0) for match in re.finditer(r"uv run --locked --all-extras mypy\s+[^`\n]+", text)]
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


def _extract_install_packages(command: str, *, manager: str) -> list[str]:
    """Return package names installed by an apt-get, pacman, or dnf shell command."""
    for part in command.split("&&"):
        tokens = shlex.split(part, comments=True)
        if manager not in tokens:
            continue
        start = tokens.index(manager) + 1
        rest = tokens[start:]
        if manager in {"apt-get", "dnf"}:
            if "install" not in rest:
                continue
            rest = rest[rest.index("install") + 1 :]
        elif manager == "pacman":
            if not any(token.startswith("-S") for token in rest):
                continue
        else:
            raise AssertionError(f"Unsupported package manager: {manager}")
        return [token for token in rest if not token.startswith("-")]
    raise AssertionError(f"Expected a `{manager}` install command in: {command!r}")


def _readme_linux_setup_packages() -> dict[str, list[str]]:
    """Parse the Ubuntu, Arch, and Fedora library install commands from README.md."""
    lines = README_MD.read_text(encoding="utf-8").splitlines()
    specs = (
        ("ubuntu", "apt-get"),
        ("arch", "pacman"),
        ("fedora", "dnf"),
    )
    packages: dict[str, list[str]] = {}
    for distro, manager in specs:
        matches = [line for line in lines if manager in line and "libxkbcommon" in line]
        assert len(matches) == 1, f"Expected one {distro} ({manager}) setup command in README.md, found: {matches}"
        packages[distro] = _extract_install_packages(matches[0], manager=manager)
    return packages


def _ci_display_library_packages() -> dict[str, list[str]]:
    """Parse the `Display libraries` steps from .github/workflows/ci.yml."""
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))
    specs = (
        ("ubuntu", "test", "apt-get", set()),
        ("arch", "arch", "pacman", {"git"}),
        ("fedora", "fedora", "dnf", {"git"}),
    )
    packages: dict[str, list[str]] = {}
    for distro, job_name, manager, ci_only in specs:
        assert job_name in jobs, f"Expected `{job_name}` job in .github/workflows/ci.yml"
        run_commands: list[str] = []
        for step in _iter_step_blocks(jobs[job_name]):
            if not any(re.match(r"^\s*-\s+name:\s*Display libraries\s*(?:#.*)?$", line) for _, line in step):
                continue
            for _, line in step:
                match = re.match(r"^\s*run:\s*(?P<cmd>.+?)\s*$", line)
                if match:
                    run_commands.append(match.group("cmd"))
                    break
        assert len(run_commands) == 1, (
            f"Expected one `Display libraries` run command in CI job `{job_name}`, found: {run_commands}"
        )
        extracted = _extract_install_packages(run_commands[0], manager=manager)
        packages[distro] = [pkg for pkg in extracted if pkg not in ci_only]
    return packages


def _debian_control_depends() -> set[str]:
    """Parse binary package runtime dependencies from packaging/debian/control."""
    lines = DEBIAN_CONTROL.read_text(encoding="utf-8").splitlines()
    raw_items: list[str] = []
    in_depends = False
    for line in lines:
        if not in_depends:
            if line.startswith("Depends:"):
                in_depends = True
                raw_items.append(line.split(":", 1)[1])
            continue
        if not line.startswith((" ", "\t")):
            break
        raw_items.append(line)
    assert raw_items, "Expected a Depends: field in packaging/debian/control"
    packages: set[str] = set()
    for entry in ",".join(raw_items).split(","):
        token = entry.strip()
        if not token or token.startswith("${"):
            continue
        packages.add(token.split()[0])
    return packages


def _arch_pkgbuild_depends() -> set[str]:
    """Parse top-level depends=(...) entries from packaging/arch/PKGBUILD."""
    text = ARCH_PKGBUILD.read_text(encoding="utf-8")
    match = re.search(r"(?ms)^depends=\((?P<body>.*?)\)", text)
    assert match, "Expected a top-level depends=(...) array in packaging/arch/PKGBUILD"
    packages: set[str] = set()
    for token in shlex.split(match.group("body"), comments=True):
        name = re.split(r"[<>=]", token, maxsplit=1)[0].strip()
        if name:
            packages.add(name)
    return packages


def _fedora_spec_requires() -> set[str]:
    """Parse Requires: entries from packaging/fedora/not-another-pos.spec."""
    packages: set[str] = set()
    for line in FEDORA_SPEC.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^Requires:\s*(?P<value>.+?)\s*$", line)
        if not match:
            continue
        packages.add(match.group("value").split()[0])
    assert packages, "Expected Requires: entries in packaging/fedora/not-another-pos.spec"
    return packages


def test_linux_setup_ci_and_manifests_stay_aligned() -> None:
    readme_packages = _readme_linux_setup_packages()
    ci_packages = _ci_display_library_packages()
    manifest_packages = {
        "ubuntu": _debian_control_depends(),
        "arch": _arch_pkgbuild_depends(),
        "fedora": _fedora_spec_requires(),
    }
    required_qt_runtime = {
        "ubuntu": {"libglib2.0-0t64", "libgssapi-krb5-2"},
        "arch": {"glib2", "krb5"},
        "fedora": {"glib2", "krb5-libs"},
    }

    for distro, required in required_qt_runtime.items():
        readme_list = readme_packages[distro]
        ci_list = ci_packages[distro]
        readme_set = set(readme_list)
        ci_set = set(ci_list)
        manifest_set = manifest_packages[distro]

        assert len(readme_list) == len(readme_set), f"Duplicate {distro} packages in README.md: {readme_list}"
        assert len(ci_list) == len(ci_set), f"Duplicate {distro} packages in .github/workflows/ci.yml: {ci_list}"
        assert readme_set == ci_set, (
            f"{distro} packages in README.md ({sorted(readme_set)}) "
            f"do not match .github/workflows/ci.yml ({sorted(ci_set)})"
        )
        assert required <= readme_set, (
            f"{distro} README.md missing required Qt6 runtime packages: {required - readme_set}"
        )
        assert required <= ci_set, f"{distro} CI step missing required Qt6 runtime packages: {required - ci_set}"
        assert required <= manifest_set, (
            f"{distro} packaging manifest missing required Qt6 runtime packages: {required - manifest_set}"
        )
        assert readme_set <= manifest_set, (
            f"{distro} setup packages missing from packaging manifest: {sorted(readme_set - manifest_set)}"
        )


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


def test_ci_workflow_scopes_attestation_permissions_to_main_pushes() -> None:
    workflow_text = CI_WORKFLOW.read_text(encoding="utf-8")
    top_permissions = _parse_permissions_block(workflow_text.splitlines(), expected_indent=0)
    assert top_permissions == {"contents": "read"}, (
        f"Expected top-level permissions to stay {{'contents': 'read'}}, got: {top_permissions}"
    )

    jobs = _parse_workflow_jobs(workflow_text)
    for job_name, job_lines in jobs.items():
        job_permissions = _parse_permissions_block(job_lines)
        if job_name.startswith("attest-"):
            assert "    if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in job_lines
            assert not any("actions/checkout@" in line or "run:" in line for line in job_lines)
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
        attest_job_name = job_name.replace("package-", "attest-")
        install_job_name = job_name.replace("package-", "install-")
        assert attest_job_name in jobs, f"Expected job {attest_job_name!r} in .github/workflows/ci.yml"
        attest_job_lines = jobs[attest_job_name]
        attest_needs = _parse_job_needs(attest_job_lines)
        assert set(attest_needs) == {job_name, install_job_name}, (
            f"{attest_job_name} must require both {job_name!r} and {install_job_name!r}, got: {attest_needs}"
        )
        attestation = "\n".join(attest_job_lines)
        assert f"name: {job_name}" in attestation
        assert "actions/attest-build-provenance@" in attestation
        assert f"subject-path: {artifact_glob}" in attestation
        upload_idx: int | None = None

        for idx, step in enumerate(steps):
            text = _step_text(step)
            if "SHA256SUMS" in text and ("sha256sum" in text or "Get-FileHash" in text):
                checksum_idx = idx
            if "actions/upload-artifact@" in text:
                upload_idx = idx
                assert artifact_glob in text, f"{job_name} upload step must include {artifact_glob!r}"
                assert "build/packages/SHA256SUMS" in text, (
                    f"{job_name} upload step must include 'build/packages/SHA256SUMS'"
                )

        assert checksum_idx is not None, f"{job_name} is missing a SHA256SUMS generation step"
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
                marker in text
                for marker in ("apt-get install", "pacman -U", "dnf install", "install-rpm.sh", "verify-windows.ps1")
            ):
                install_idx = idx

        assert download_idx is not None, f"{job_name} is missing an actions/download-artifact step"
        assert verify_idx is not None, f"{job_name} is missing a SHA256SUMS verification step"
        assert install_idx is not None, f"{job_name} is missing an install step"
        assert download_idx < verify_idx < install_idx, (
            f"{job_name} must verify SHA256SUMS after downloading and before installing "
            f"(download={download_idx}, verify={verify_idx}, install={install_idx})"
        )


def _parse_pre_commit_local_hook(hook_id: str) -> dict[str, str]:
    """Return key -> value fields for a hook under `repo: local` in `.pre-commit-config.yaml`."""
    lines = PRE_COMMIT_CONFIG.read_text(encoding="utf-8").splitlines()
    in_local_repo = False
    repo_indent = 0
    in_target_hook = False
    hook_indent = 0
    fields: dict[str, str] = {}

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if not in_local_repo:
            if re.match(r"^\s*-\s+repo:\s*local\s*(?:#.*)?$", raw_line):
                in_local_repo = True
                repo_indent = indent
            continue

        if indent <= repo_indent and stripped.startswith("- "):
            break

        if not in_target_hook:
            if re.match(rf"^\s*-\s+id:\s*{re.escape(hook_id)}\s*(?:#.*)?$", raw_line):
                in_target_hook = True
                hook_indent = indent
                fields["id"] = hook_id
            continue

        if indent <= hook_indent and stripped.startswith("- "):
            break

        match = re.match(r"^(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)$", stripped)
        if match:
            fields[match.group("key")] = _strip_yaml_comment(match.group("value")).strip("\"'")

    return fields


def test_actionlint_matches_across_ci_pre_commit_and_agents_md() -> None:
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    dev_deps = pyproject.get("dependency-groups", {}).get("dev", [])
    assert any(
        dep == "actionlint-py" or dep.startswith(("actionlint-py=", "actionlint-py>", "actionlint-py<"))
        for dep in dev_deps
    ), f"Expected `actionlint-py` in [dependency-groups].dev, got: {dev_deps}"

    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))
    test_steps = _iter_step_blocks(jobs["test"])

    shellcheck_indices: list[int] = []
    actionlint_steps: list[tuple[int, list[tuple[int, str]]]] = []
    for index, step in enumerate(test_steps):
        step_body = "\n".join(line for _, line in step)
        if "shellcheck" in step_body:
            shellcheck_indices.append(index)
        if any(re.match(r"^\s*(?:-\s+)?run:\s*uv run --locked actionlint\s*(?:#.*)?$", line) for _, line in step):
            actionlint_steps.append((index, step))

    assert len(shellcheck_indices) == 1, (
        f"Expected exactly one shellcheck step in CI test job, found: {shellcheck_indices}"
    )
    assert len(actionlint_steps) == 1, (
        f"Expected exactly one `uv run --locked actionlint` step in CI test job, found: {len(actionlint_steps)}"
    )

    actionlint_index, actionlint_step = actionlint_steps[0]
    assert actionlint_index > shellcheck_indices[0], (
        "Expected `actionlint` step in CI test job to run after `shellcheck` so shellcheck is on PATH"
    )
    assert any(re.match(r"^\s*if:\s*runner\.os == 'Linux'\s*(?:#.*)?$", line) for _, line in actionlint_step), (
        "Expected `actionlint` step in CI test job to declare `if: runner.os == 'Linux'`"
    )

    hook = _parse_pre_commit_local_hook("actionlint")
    assert hook, "Expected a local `actionlint` hook under `repo: local` in .pre-commit-config.yaml"
    assert hook.get("entry") == "uv run --locked actionlint"
    assert hook.get("language") == "system"
    assert hook.get("files") == r"^\.github/workflows/.*\.ya?ml$"
    assert hook.get("pass_filenames") == "false"

    agents_text = AGENTS_MD.read_text(encoding="utf-8")
    assert "uv run --locked actionlint" in agents_text, "Expected `uv run --locked actionlint` in AGENTS.md"


def _normalize_extra_name(name: str) -> str:
    """Normalize a Python extra name per PEP 503 / PEP 685."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_optional_extras() -> set[str]:
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    optional_deps = pyproject.get("project", {}).get("optional-dependencies", {})
    assert isinstance(optional_deps, dict) and optional_deps, (
        "Expected non-empty [project.optional-dependencies] in pyproject.toml"
    )
    return {_normalize_extra_name(extra) for extra in optional_deps}


_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_SHELL_CONTROL_PREFIXES = {"!", "if", "then", "elif", "else", "do"}
_ENV_FLAGS_WITH_ARG = {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}
_ENV_FLAGS_NO_ARG = {"-i", "--ignore-environment", "-0", "--null", "-v", "--debug", "-"}
_XVFB_FLAGS_WITH_ARG = {
    "-e",
    "--error-file",
    "-f",
    "--auth-file",
    "-n",
    "--server-num",
    "-p",
    "--xauth-protocol",
    "-s",
    "--server-args",
    "-w",
    "--wait",
}
_XVFB_FLAGS_NO_ARG = {"-a", "--auto-servernum", "-d", "--auto-display", "-l", "--listen-tcp"}
_SUDO_FLAGS_WITH_ARG = {"-u", "--user", "-g", "--group", "-C", "-D", "-p", "-r", "-t"}
_SUDO_FLAGS_NO_ARG = {"-E", "--preserve-env", "-H", "--set-home", "-n", "--non-interactive", "-s", "-i"}


def _is_uv_executable(token: str) -> bool:
    return re.split(r"[/\\]", token)[-1].lower() in {"uv", "uv.exe"}


def _find_uv_executable_index(tokens: list[str]) -> int | None:
    """Return the index of the `uv` executable after supported shell prefixes and env assignments."""
    idx = 0
    n = len(tokens)
    while idx < n:
        token = tokens[idx]
        if token in _SHELL_CONTROL_PREFIXES or _ENV_ASSIGNMENT_RE.match(token):
            idx += 1
            continue

        if token == "env":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in _ENV_FLAGS_WITH_ARG:
                    idx += 2
                    continue
                if arg in _ENV_FLAGS_NO_ARG or arg.startswith(("--unset=", "--chdir=", "--split-string=")):
                    idx += 1
                    continue
                if _ENV_ASSIGNMENT_RE.match(arg):
                    idx += 1
                    continue
                break
            continue

        if token == "command":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in {"-v", "-V"}:
                    return None
                if arg == "-p":
                    idx += 1
                    continue
                break
            continue

        if token == "exec":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg == "-a":
                    idx += 2
                    continue
                if arg in {"-c", "-l"}:
                    idx += 1
                    continue
                break
            continue

        if token == "time":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg == "-p":
                    idx += 1
                    continue
                break
            continue

        if token == "nohup":
            idx += 1
            if idx < n and tokens[idx] == "--":
                idx += 1
            continue

        if token == "nice":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in {"-n", "--adjustment"}:
                    idx += 2
                    continue
                if arg.startswith("--adjustment=") or re.fullmatch(r"-[0-9]+", arg):
                    idx += 1
                    continue
                break
            continue

        if token == "xvfb-run":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in _XVFB_FLAGS_WITH_ARG:
                    idx += 2
                    continue
                if arg in _XVFB_FLAGS_NO_ARG or arg.startswith(
                    ("--error-file=", "--auth-file=", "--server-num=", "--xauth-protocol=", "--server-args=", "--wait=")
                ):
                    idx += 1
                    continue
                break
            continue

        if token == "sudo":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in _SUDO_FLAGS_WITH_ARG:
                    idx += 2
                    continue
                if arg in _SUDO_FLAGS_NO_ARG or arg.startswith(("--user=", "--group=", "--preserve-env=")):
                    idx += 1
                    continue
                break
            continue

        return idx if _is_uv_executable(token) else None

    return None


_UV_GLOBAL_OPTIONS_WITH_ARG = {
    "--cache-dir",
    "--color",
    "--allow-insecure-host",
    "--directory",
    "--project",
    "--config-file",
    "--python-preference",
    "--python-fetch",
}

_UV_RUN_OPTIONS_WITH_ARG = {
    "--extra",
    "--no-extra",
    "--group",
    "--no-group",
    "--only-group",
    "--no-editable-package",
    "--env-file",
    "-w",
    "--with",
    "--with-editable",
    "--with-requirements",
    "--package",
    "--python-platform",
    "--index",
    "--default-index",
    "-i",
    "--index-url",
    "--extra-index-url",
    "-f",
    "--find-links",
    "--index-strategy",
    "--keyring-provider",
    "-P",
    "--upgrade-package",
    "--upgrade-group",
    "--resolution",
    "--prerelease",
    "--prerelease-package",
    "--fork-strategy",
    "--exclude-newer",
    "--exclude-newer-package",
    "--no-sources-package",
    "--reinstall-package",
    "--link-mode",
    "-C",
    "--config-setting",
    "--config-settings-package",
    "--no-build-isolation-package",
    "--no-build-package",
    "--no-binary-package",
    "--cache-dir",
    "--refresh-package",
    "-p",
    "--python",
    "--color",
    "--allow-insecure-host",
    "--directory",
    "--project",
    "--config-file",
}


def _split_uv_subcommand(tokens: list[str], uv_index: int) -> tuple[str, list[str]] | None:
    """Return `(subcommand, rest_tokens)` after skipping `uv` global options."""
    idx = uv_index + 1
    n = len(tokens)
    while idx < n:
        token = tokens[idx]
        if token in {"-h", "--help", "-V", "--version", "--"}:
            return None
        if not token.startswith("-") or token == "-":
            return token, tokens[idx + 1 :]
        if "=" not in token and token in _UV_GLOBAL_OPTIONS_WITH_ARG:
            if idx + 1 >= n:
                return None
            idx += 2
            continue
        idx += 1
    return None


def _split_uv_run_options_and_command(rest: list[str]) -> tuple[list[str], list[str]]:
    """Split tokens after `uv run` into `(uv_options, command_tokens)`."""
    uv_options: list[str] = []
    idx = 0
    n = len(rest)
    while idx < n:
        token = rest[idx]
        if token == "--":
            return uv_options, rest[idx + 1 :]
        if not token.startswith("-") or token == "-":
            return uv_options, rest[idx:]
        uv_options.append(token)
        if "=" not in token and token in _UV_RUN_OPTIONS_WITH_ARG and idx + 1 < n:
            uv_options.append(rest[idx + 1])
            idx += 2
            continue
        idx += 1
    return uv_options, []


_PYTEST_OPTIONS_WITH_ARG = {
    "-k",
    "-m",
    "-c",
    "-o",
    "-p",
    "-n",
    "--numprocesses",
    "--dist",
    "--rootdir",
    "--confcutdir",
    "--basetemp",
}


def _has_help_option(
    tokens: list[str],
    options_with_arg: set[str],
    *,
    include_version: bool = False,
) -> bool:
    """Return True if `tokens` contains `-h`/`--help` (or `-V`/`--version`) as an option before `--`."""
    help_flags = {"-h", "--help", "-V", "--version"} if include_version else {"-h", "--help"}
    idx = 0
    n = len(tokens)
    while idx < n:
        token = tokens[idx]
        if token == "--":
            return False
        if token in help_flags:
            return True
        if "=" not in token and token in options_with_arg:
            idx += 2
            continue
        idx += 1
    return False


def _command_kind_from_run_tokens(command_tokens: list[str]) -> str | None:
    """Return `'mypy'` or `'pytest'` if `command_tokens` directly invokes mypy or pytest."""
    if not command_tokens:
        return None
    exe = re.split(r"[/\\]", command_tokens[0])[-1].lower()
    if exe in {"mypy", "mypy.exe"}:
        if _has_help_option(command_tokens[1:], set(), include_version=True):
            return None
        return "mypy"
    if exe in {"pytest", "pytest.exe"}:
        if _has_help_option(command_tokens[1:], _PYTEST_OPTIONS_WITH_ARG, include_version=True):
            return None
        return "pytest"
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", exe):
        idx = 1
        while idx < len(command_tokens):
            token = command_tokens[idx]
            if token in {"-h", "--help", "-V", "--version"}:
                return None
            if token == "-m" and idx + 1 < len(command_tokens):
                mod = command_tokens[idx + 1]
                mod_args = command_tokens[idx + 2 :]
                if mod == "mypy":
                    return None if _has_help_option(mod_args, set(), include_version=True) else "mypy"
                if mod == "pytest":
                    return (
                        None if _has_help_option(mod_args, _PYTEST_OPTIONS_WITH_ARG, include_version=True) else "pytest"
                    )
                return None
            if token.startswith("-m") and len(token) > 2:
                mod = token[2:]
                mod_args = command_tokens[idx + 1 :]
                if mod == "mypy":
                    return None if _has_help_option(mod_args, set(), include_version=True) else "mypy"
                if mod == "pytest":
                    return (
                        None if _has_help_option(mod_args, _PYTEST_OPTIONS_WITH_ARG, include_version=True) else "pytest"
                    )
                return None
            if token in {"-W", "-X"}:
                idx += 2
                continue
            if token in {"-c", "--"} or not token.startswith("-"):
                return None
            idx += 1
    return None


def _missing_extras_from_uv_command(command: str, declared_extras: set[str]) -> list[str]:
    """Return declared extras not covered by a `uv sync` or `uv run` command."""
    tokens = shlex.split(command)
    uv_index = _find_uv_executable_index(tokens)
    assert uv_index is not None, f"Expected a `uv` command, got: {command!r}"
    parsed = _split_uv_subcommand(tokens, uv_index)
    assert parsed is not None, f"Expected a `uv` subcommand in: {command!r}"
    subcommand, rest = parsed
    assert subcommand in {"sync", "run"}, f"Unsupported `uv` subcommand {subcommand!r} in: {command!r}"

    if subcommand == "run":
        uv_options, _ = _split_uv_run_options_and_command(rest)
    else:
        uv_options = rest

    normalized_declared = {_normalize_extra_name(extra) for extra in declared_extras}
    all_extras = False
    explicit_extras: set[str] = set()
    excluded_extras: set[str] = set()
    idx = 0
    while idx < len(uv_options):
        token = uv_options[idx]
        if token == "--all-extras":
            all_extras = True
        elif token == "--no-all-extras":
            all_extras = False
        elif token == "--extra" and idx + 1 < len(uv_options):
            explicit_extras.add(_normalize_extra_name(uv_options[idx + 1]))
            idx += 2
            continue
        elif token.startswith("--extra="):
            explicit_extras.add(_normalize_extra_name(token.split("=", 1)[1]))
        elif token == "--no-extra" and idx + 1 < len(uv_options):
            excluded_extras.add(_normalize_extra_name(uv_options[idx + 1]))
            idx += 2
            continue
        elif token.startswith("--no-extra="):
            excluded_extras.add(_normalize_extra_name(token.split("=", 1)[1]))
        idx += 1

    covered = set(normalized_declared) if all_extras else explicit_extras
    return sorted(normalized_declared - (covered - excluded_extras))


def _uv_command_kind(command: str) -> str | None:
    """Return `'sync'`, `'mypy'`, or `'pytest'` if `command` is one of those uv invocations."""
    tokens = shlex.split(command)
    uv_index = _find_uv_executable_index(tokens)
    if uv_index is None:
        return None
    parsed = _split_uv_subcommand(tokens, uv_index)
    if parsed is None:
        return None
    subcommand, rest = parsed
    if subcommand == "sync":
        if _has_help_option(rest, _UV_RUN_OPTIONS_WITH_ARG, include_version=True):
            return None
        return "sync"
    if subcommand == "run":
        uv_options, command_tokens = _split_uv_run_options_and_command(rest)
        if _has_help_option(uv_options, _UV_RUN_OPTIONS_WITH_ARG, include_version=True):
            return None
        return _command_kind_from_run_tokens(command_tokens)
    return None


def _is_uv_sync_mypy_or_pytest_command(command: str) -> bool:
    return _uv_command_kind(command) is not None


def _fold_yaml_block(dedented_text: str) -> str:
    """Fold a dedented YAML folded block scalar (`>`), preserving blank-line and more-indented boundaries."""
    out: list[str] = []
    blank_count = 0
    prev_more_indented: bool | None = None

    for line in dedented_text.splitlines():
        if not line.strip():
            if prev_more_indented is not None:
                blank_count += 1
            continue

        more_indented = line[0] in {" ", "\t"}
        if prev_more_indented is not None:
            if prev_more_indented or more_indented:
                out.append("\n" * (blank_count + 1))
            elif blank_count > 0:
                out.append("\n" * blank_count)
            else:
                out.append(" ")
        out.append(line if more_indented else line.strip())
        blank_count = 0
        prev_more_indented = more_indented

    return "".join(out)


def _split_yaml_plain_comment(value: str) -> tuple[str, bool]:
    """Split a YAML plain-scalar line into `(content, had_comment)`."""
    if value.startswith("#"):
        return "", True
    match = re.search(r"[ \t]+#", value)
    if match:
        return value[: match.start()].rstrip(), True
    return value.strip(), False


def _find_yaml_quote_end(line: str, quote: str, start: int = 0) -> int | None:
    """Return the index of the closing quote in `line`, or None if the quoted scalar continues."""
    idx = start
    n = len(line)
    while idx < n:
        ch = line[idx]
        if quote == "'" and ch == "'":
            if idx + 1 < n and line[idx + 1] == "'":
                idx += 2
                continue
            return idx
        if quote == '"':
            if ch == "\\":
                idx += 2
                continue
            if ch == '"':
                return idx
        idx += 1
    return None


def _unescape_yaml_quoted(text: str, quote: str) -> str:
    if quote == "'":
        return text.replace("''", "'")
    out: list[str] = []
    idx = 0
    n = len(text)
    escapes = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
    while idx < n:
        if text[idx] == "\\" and idx + 1 < n:
            nxt = text[idx + 1]
            out.append(escapes.get(nxt, nxt))
            idx += 2
        else:
            out.append(text[idx])
            idx += 1
    return "".join(out)


def _has_trailing_unescaped_char(text: str, char: str) -> bool:
    count = 0
    for ch in reversed(text):
        if ch == char:
            count += 1
        else:
            break
    return count % 2 == 1


def _has_trailing_unescaped_backslash(text: str) -> bool:
    return _has_trailing_unescaped_char(text, "\\")


def _parse_yaml_quoted_scalar(first_line: str, job_lines: list[str], idx: int, key_indent: int) -> tuple[str, int]:
    """Parse a single-line or multiline YAML single- or double-quoted scalar."""
    quote = first_line[0]
    end = _find_yaml_quote_end(first_line, quote, start=1)
    if end is not None:
        return _unescape_yaml_quoted(first_line[1:end], quote), idx

    first_chunk = first_line[1:].rstrip(" \t")
    escaped_newline = quote == '"' and _has_trailing_unescaped_backslash(first_chunk)
    if escaped_newline:
        first_chunk = first_chunk[:-1]
    parts: list[str] = [first_chunk]
    blank_count = 0

    while idx < len(job_lines):
        candidate = job_lines[idx]
        if not candidate.strip():
            blank_count += 1
            idx += 1
            continue
        indent = len(candidate) - len(candidate.lstrip(" "))
        if indent <= key_indent:
            break
        stripped_leading = candidate.lstrip(" \t")
        end = _find_yaml_quote_end(stripped_leading, quote, start=0)
        chunk = stripped_leading[:end] if end is not None else stripped_leading.rstrip(" \t")
        if escaped_newline:
            pass
        elif blank_count > 0:
            parts.append("\n" * blank_count)
        else:
            parts.append(" ")
        next_escaped_newline = end is None and quote == '"' and _has_trailing_unescaped_backslash(chunk)
        if next_escaped_newline:
            chunk = chunk[:-1]
        parts.append(chunk)
        escaped_newline = next_escaped_newline
        blank_count = 0
        idx += 1
        if end is not None:
            break

    return _unescape_yaml_quoted("".join(parts), quote), idx


def _iter_job_run_scripts(job_lines: list[str]) -> list[str]:
    """Extract single-line and multiline YAML `run:` script bodies from a job."""
    scripts: list[str] = []
    idx = 0
    while idx < len(job_lines):
        line = job_lines[idx]
        match = re.match(r"^\s*(?:-\s+)?(?P<key>run):\s*(?P<value>.*)$", line)
        if not match:
            idx += 1
            continue

        key_indent = match.start("key")
        raw_after_colon = match.group("value").strip()
        idx += 1

        block_header, _ = _split_yaml_plain_comment(raw_after_colon)
        if re.fullmatch(r"[|>](?:[+-]\d?|\d[+-]?)?", block_header):
            block_lines: list[str] = []
            while idx < len(job_lines):
                candidate = job_lines[idx]
                if not candidate.strip():
                    block_lines.append("")
                    idx += 1
                    continue
                indent = len(candidate) - len(candidate.lstrip(" "))
                if indent <= key_indent:
                    break
                block_lines.append(candidate)
                idx += 1
            script = textwrap.dedent("\n".join(block_lines)).strip("\r\n")
            if block_header.startswith(">"):
                script = _fold_yaml_block(script)
            script = script.strip()
            if script:
                scripts.append(script)
            continue

        first_line = raw_after_colon
        if not first_line or first_line.startswith("#"):
            lookahead = idx
            while lookahead < len(job_lines):
                candidate = job_lines[lookahead]
                stripped = candidate.strip()
                if not stripped or stripped.startswith("#"):
                    lookahead += 1
                    continue
                indent = len(candidate) - len(candidate.lstrip(" "))
                if indent > key_indent:
                    first_line = stripped
                    idx = lookahead + 1
                break
            else:
                first_line = ""
            if not first_line or first_line.startswith("#"):
                continue

        if first_line[0] in {"'", '"'}:
            script, idx = _parse_yaml_quoted_scalar(first_line, job_lines, idx, key_indent)
            script = script.strip()
            if script:
                scripts.append(script)
            continue

        first_text, had_comment = _split_yaml_plain_comment(first_line)
        parts: list[str] = [first_text] if first_text else []
        if not had_comment:
            blank_count = 0
            while idx < len(job_lines):
                candidate = job_lines[idx]
                if not candidate.strip():
                    blank_count += 1
                    idx += 1
                    continue
                indent = len(candidate) - len(candidate.lstrip(" "))
                stripped_leading = candidate.lstrip(" ")
                if indent <= key_indent or stripped_leading.startswith("#"):
                    break
                line_text, line_had_comment = _split_yaml_plain_comment(stripped_leading)
                if line_text:
                    if parts:
                        parts.append("\n" * blank_count if blank_count > 0 else " ")
                    parts.append(line_text)
                blank_count = 0
                idx += 1
                if line_had_comment:
                    break
        script = "".join(parts).strip()
        if script:
            scripts.append(script)

    return scripts


def _split_shell_command_segments(line: str) -> list[str]:
    """Split a shell line on unquoted separators (`&&`, `||`, `;`, `|`, `&`), stopping at comments."""
    segments: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    idx = 0
    n = len(line)

    while idx < n:
        ch = line[idx]
        if in_single:
            if ch == "'":
                in_single = False
            current.append(ch)
            idx += 1
            continue

        if in_double:
            if ch == "\\" and idx + 1 < n:
                current.append(line[idx : idx + 2])
                idx += 2
                continue
            if ch == '"':
                in_double = False
            current.append(ch)
            idx += 1
            continue

        if ch == "\\" and idx + 1 < n:
            current.append(line[idx : idx + 2])
            idx += 2
            continue
        if ch == "'":
            in_single = True
            current.append(ch)
            idx += 1
            continue
        if ch == '"':
            in_double = True
            current.append(ch)
            idx += 1
            continue
        if ch == "#" and (idx == 0 or line[idx - 1] in " \t;&|()"):
            break

        if ch in {";", "|", "&"}:
            # Preserve redirection operators such as `2>&1`, `<&0`, and `&>/dev/null`.
            if ch == "&" and ((idx > 0 and line[idx - 1] in {">", "<"}) or (idx + 1 < n and line[idx + 1] == ">")):
                current.append(ch)
                idx += 1
                continue
            seg = "".join(current).strip()
            if seg:
                segments.append(seg)
            current = []
            if idx + 1 < n and line[idx : idx + 2] in {"&&", "||", "|&"}:
                idx += 2
            else:
                idx += 1
            continue

        current.append(ch)
        idx += 1

    seg = "".join(current).strip()
    if seg:
        segments.append(seg)
    return segments


def _extract_heredoc_specs(line: str) -> list[tuple[str, bool]]:
    """Return `(delimiter, strip_tabs)` specs for unquoted shell heredocs started on `line`."""
    specs: list[tuple[str, bool]] = []
    in_single = False
    in_double = False
    idx = 0
    n = len(line)

    while idx < n:
        ch = line[idx]
        if in_single:
            if ch == "'":
                in_single = False
            idx += 1
            continue

        if in_double:
            if ch == "\\" and idx + 1 < n:
                idx += 2
                continue
            if ch == '"':
                in_double = False
            idx += 1
            continue

        if ch == "\\" and idx + 1 < n:
            idx += 2
            continue
        if ch == "'":
            in_single = True
            idx += 1
            continue
        if ch == '"':
            in_double = True
            idx += 1
            continue
        if ch == "#" and (idx == 0 or line[idx - 1] in " \t;&|()"):
            break

        if ch == "<" and idx + 1 < n and line[idx + 1] == "<":
            if idx + 2 < n and line[idx + 2] == "<":
                # Bash here-string (`<<<`), not a multiline heredoc.
                idx += 3
                continue
            idx += 2
            strip_tabs = False
            if idx < n and line[idx] == "-":
                strip_tabs = True
                idx += 1
            while idx < n and line[idx] in " \t":
                idx += 1
            delim_chars: list[str] = []
            while idx < n and line[idx] not in " \t;&|<>()#":
                dch = line[idx]
                if dch == "'":
                    idx += 1
                    while idx < n and line[idx] != "'":
                        delim_chars.append(line[idx])
                        idx += 1
                    if idx < n:
                        idx += 1
                elif dch == '"':
                    idx += 1
                    while idx < n and line[idx] != '"':
                        if line[idx] == "\\" and idx + 1 < n:
                            delim_chars.append(line[idx + 1])
                            idx += 2
                        else:
                            delim_chars.append(line[idx])
                            idx += 1
                    if idx < n:
                        idx += 1
                elif dch == "\\" and idx + 1 < n:
                    delim_chars.append(line[idx + 1])
                    idx += 2
                else:
                    delim_chars.append(dch)
                    idx += 1
            delimiter = "".join(delim_chars)
            if delimiter:
                specs.append((delimiter, strip_tabs))
            continue

        idx += 1

    return specs


def _strip_shell_comment(line: str) -> str:
    """Strip an unquoted word-start `# ...` comment from a shell line."""
    in_single = False
    in_double = False
    idx = 0
    n = len(line)

    while idx < n:
        ch = line[idx]
        if in_single:
            if ch == "'":
                in_single = False
            idx += 1
            continue

        if in_double:
            if ch == "\\" and idx + 1 < n:
                idx += 2
                continue
            if ch == '"':
                in_double = False
            idx += 1
            continue

        if ch == "\\" and idx + 1 < n:
            idx += 2
            continue
        if ch == "'":
            in_single = True
            idx += 1
            continue
        if ch == '"':
            in_double = True
            idx += 1
            continue
        if ch == "#" and (idx == 0 or line[idx - 1] in " \t;&|()"):
            return line[:idx]
        idx += 1

    return line


def _iter_logical_shell_lines(script: str) -> list[str]:
    """Yield logical shell command lines, skipping heredoc bodies and joining line continuations."""
    lines = script.splitlines()
    logical_lines: list[str] = []
    pending_heredocs: list[tuple[str, bool]] = []
    idx = 0

    while idx < len(lines):
        raw_line = lines[idx]
        if pending_heredocs:
            delim, strip_tabs = pending_heredocs[0]
            candidate = raw_line.lstrip("\t") if strip_tabs else raw_line
            if candidate == delim:
                pending_heredocs.pop(0)
            idx += 1
            continue

        logical = _strip_shell_comment(raw_line)
        idx += 1
        while idx < len(lines) and (
            _has_trailing_unescaped_char(logical, "\\") or _has_trailing_unescaped_char(logical, "`")
        ):
            logical = _strip_shell_comment(logical[:-1] + " " + lines[idx].lstrip())
            idx += 1

        pending_heredocs.extend(_extract_heredoc_specs(logical))
        if logical.strip():
            logical_lines.append(logical)

    return logical_lines


def _extract_uv_commands_from_script(script: str) -> list[str]:
    """Extract `uv sync` and `uv run ... (mypy|pytest)` commands from a shell script."""
    commands: list[str] = []

    for raw_line in _iter_logical_shell_lines(script):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or not re.search(r"\buv\b", stripped):
            continue

        for raw_segment in _split_shell_command_segments(stripped):
            if not re.search(r"\buv\b", raw_segment):
                continue
            try:
                tokens = shlex.split(raw_segment, comments=False, posix=True)
            except ValueError:
                if re.search(r"\buv\b.*\b(?:sync|run)\b", raw_segment):
                    raise
                continue
            if not tokens:
                continue
            cmd = shlex.join(tokens)
            if _is_uv_sync_mypy_or_pytest_command(cmd):
                commands.append(cmd)

    return commands


def _extract_workflow_uv_commands(workflow_text: str) -> list[tuple[str, str]]:
    """Return `(job_name, command)` pairs for `uv sync`/`mypy`/`pytest` commands across a workflow."""
    jobs = _parse_workflow_jobs(workflow_text)
    ci_commands: list[tuple[str, str]] = []
    for job_name, job_lines in jobs.items():
        for script in _iter_job_run_scripts(job_lines):
            for cmd in _extract_uv_commands_from_script(script):
                ci_commands.append((job_name, cmd))
    return ci_commands


def test_missing_extras_detector_catches_partial_extras() -> None:
    declared = {"agent", "web"}
    assert _missing_extras_from_uv_command("uv sync --locked --all-extras", declared) == []
    assert _missing_extras_from_uv_command("uv run --locked --all-extras mypy src/napos", declared) == []
    assert _missing_extras_from_uv_command("uv run --locked --extra agent --extra=web pytest", declared) == []
    assert _missing_extras_from_uv_command("uv sync --locked --extra agent", declared) == ["web"]
    assert _missing_extras_from_uv_command("uv run --locked pytest -n auto", declared) == ["agent", "web"]
    assert _missing_extras_from_uv_command("uv sync --locked --all-extras --no-extra web", declared) == ["web"]
    assert _missing_extras_from_uv_command("uv sync --locked --all-extras --no-extra=web", declared) == ["web"]
    assert _missing_extras_from_uv_command("uv run --locked --no-extra web --all-extras pytest -n auto", declared) == [
        "web"
    ]
    assert _missing_extras_from_uv_command("uv run --locked --all-extras --no-extra=web mypy src/napos", declared) == [
        "web"
    ]
    assert _missing_extras_from_uv_command(
        "uv run --locked --extra agent --extra=web --no-extra web pytest", declared
    ) == ["web"]
    assert _missing_extras_from_uv_command("uv sync --locked --all-extras --no-all-extras", declared) == [
        "agent",
        "web",
    ]
    assert _missing_extras_from_uv_command("uv sync --locked --all-extras --no-extra WEB", declared) == ["web"]
    assert _missing_extras_from_uv_command("uv sync --locked --all-extras --no-extra=Web", declared) == ["web"]
    assert _missing_extras_from_uv_command("uv run --locked --extra AGENT --extra=Web pytest", declared) == []
    assert _missing_extras_from_uv_command(
        "uv sync --locked --all-extras --no-extra web_admin", {"agent", "web-admin"}
    ) == ["web-admin"]
    assert (
        _missing_extras_from_uv_command(
            "uv run --locked --extra agent.tools --extra=WEB_ADMIN pytest", {"Agent-Tools", "web.admin"}
        )
        == []
    )
    assert _missing_extras_from_uv_command("uv sync --locked --extra agent", {"Agent", "Web_Admin"}) == ["web-admin"]


def test_workflow_uv_scanner_catches_multiline_run_blocks() -> None:
    declared = {"agent", "web"}
    workflow = textwrap.dedent(
        """\
        jobs:
          test:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - name: Run tests in multiline block
                run: |
                  set -euo pipefail
                  # uv run --locked pytest -n auto
                  QT_QPA_PLATFORM=offscreen uv run --locked pytest -n auto
                env:
                  CI: "true"
              - name: Run mypy with excluded extra and line continuation
                run: |-
                  uv run --locked \\
                    --all-extras --no-extra=web \\
                    mypy src/napos
              - name: Folded scalar pytest
                run: >
                  uv run --locked
                  --extra agent
                  pytest -n auto
        """
    )

    commands = _extract_workflow_uv_commands(workflow)
    assert len(commands) == 4, f"Expected 4 uv commands (1 sync + 3 multiline run commands), got: {commands}"
    missing_by_cmd = [
        (job_name, cmd, _missing_extras_from_uv_command(cmd, declared))
        for job_name, cmd in commands
        if _missing_extras_from_uv_command(cmd, declared)
    ]
    assert missing_by_cmd == [
        ("test", "QT_QPA_PLATFORM=offscreen uv run --locked pytest -n auto", ["agent", "web"]),
        ("test", "uv run --locked --all-extras --no-extra=web mypy src/napos", ["web"]),
        ("test", "uv run --locked --extra agent pytest -n auto", ["web"]),
    ]


def _step_if_condition(step: list[tuple[int, str]]) -> str | None:
    """Return the step-level `if:` condition for a workflow step block, if present."""
    if not step:
        return None
    first_line = step[0][1]
    step_indent = len(first_line) - len(first_line.lstrip(" "))
    for _, line in step:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == step_indent:
            match = re.match(r"^\s*-\s+if:\s*(?P<cond>.+?)\s*$", line)
        elif indent == step_indent + 2:
            match = re.match(r"^\s*if:\s*(?P<cond>.+?)\s*$", line)
        else:
            match = None
        if match:
            return _strip_yaml_comment(match.group("cond"))
    return None


_ALL_PLATFORMS = {"linux", "macos", "windows"}


def _runner_platform(runner: str) -> str | None:
    """Classify a GitHub Actions runner label as `'windows'`, `'linux'`, or `'macos'`."""
    normalized = runner.strip().strip("\"'").lower()
    if normalized.startswith("windows"):
        return "windows"
    if normalized.startswith(("ubuntu", "linux")):
        return "linux"
    if normalized.startswith("macos"):
        return "macos"
    return None


def _expected_pytest_variant_for_platform(platform: str) -> str:
    """Map a concrete runner OS (`'windows'`, `'linux'`, `'macos'`) to its expected pytest variant."""
    return "windows" if platform == "windows" else "non-windows"


def _parse_yaml_inline_scalar(raw_value: str) -> str:
    """Parse a single-line YAML plain or quoted scalar value."""
    value = raw_value.strip()
    if not value:
        return ""
    if value[0] in {"'", '"'}:
        end = _find_yaml_quote_end(value, value[0], start=1)
        if end is not None:
            return _unescape_yaml_quoted(value[1:end], value[0])
    plain, _ = _split_yaml_plain_comment(value)
    return plain


def _split_yaml_flow_items(raw: str) -> list[str]:
    """Split a YAML flow sequence/mapping body on top-level commas outside quotes and braces."""
    items: list[str] = []
    current: list[str] = []
    depth = 0
    in_single = False
    in_double = False
    idx = 0
    n = len(raw)
    while idx < n:
        ch = raw[idx]
        if in_single:
            if ch == "'" and idx + 1 < n and raw[idx + 1] == "'":
                current.append("''")
                idx += 2
                continue
            if ch == "'":
                in_single = False
            current.append(ch)
            idx += 1
            continue
        if in_double:
            if ch == "\\" and idx + 1 < n:
                current.append(raw[idx : idx + 2])
                idx += 2
                continue
            if ch == '"':
                in_double = False
            current.append(ch)
            idx += 1
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            items.append("".join(current).strip())
            current = []
            idx += 1
            continue
        current.append(ch)
        idx += 1
    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return items


def _parse_yaml_flow_mapping(raw: str) -> dict[str, str]:
    """Parse a single-line YAML flow mapping such as `{ os: windows-2025, python: '3.12' }`."""
    text = raw.strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1].strip()
    result: dict[str, str] = {}
    for entry in _split_yaml_flow_items(text):
        match = re.match(r"^(?P<key>[A-Za-z0-9_-]+)\s*:\s*(?P<val>.+?)\s*$", entry)
        if match:
            result[match.group("key")] = _parse_yaml_inline_scalar(match.group("val"))
    return result


def _parse_matrix_mapping_list(
    header_lines: list[str],
    start_idx: int,
    parent_indent: int,
    inline_rest: str,
) -> tuple[list[dict[str, str]], int]:
    """Parse a `strategy.matrix.include` or `strategy.matrix.exclude` list of mappings."""
    items: list[dict[str, str]] = []
    if inline_rest.startswith("[") and inline_rest.endswith("]"):
        for raw_item in _split_yaml_flow_items(inline_rest[1:-1]):
            if raw_item.startswith("{") and raw_item.endswith("}"):
                parsed = _parse_yaml_flow_mapping(raw_item)
                if parsed:
                    items.append(parsed)
        return items, start_idx

    idx = start_idx
    n = len(header_lines)
    while idx < n:
        line = header_lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= parent_indent:
            break
        seq_match = re.match(r"^-\s*(?P<rest>.*)$", stripped)
        if seq_match:
            rest = _strip_yaml_comment(seq_match.group("rest"))
            current: dict[str, str] = {}
            if rest.startswith("{") and rest.endswith("}"):
                current.update(_parse_yaml_flow_mapping(rest))
            elif rest:
                kv = re.match(r"^(?P<key>[A-Za-z0-9_-]+)\s*:\s*(?P<val>.+?)\s*$", rest)
                if kv:
                    current[kv.group("key")] = _parse_yaml_inline_scalar(kv.group("val"))
            items.append(current)
            idx += 1
            continue
        kv = re.match(r"^(?P<key>[A-Za-z0-9_-]+)\s*:\s*(?P<val>.+?)\s*$", stripped)
        if kv and items:
            items[-1][kv.group("key")] = _parse_yaml_inline_scalar(kv.group("val"))
        idx += 1
    return items, idx


def _extract_matrix_key_values(header_lines: list[str], matrix_key: str) -> list[str]:
    """Extract effective runner values for `matrix.<matrix_key>` after applying `exclude` and `include`."""
    dimensions: dict[str, list[str]] = {}
    includes: list[dict[str, str]] = []
    excludes: list[dict[str, str]] = []
    idx = 0
    n = len(header_lines)
    while idx < n:
        line = header_lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if re.match(r"^matrix:\s*(?:#.*)?$", stripped):
            matrix_indent = len(line) - len(line.lstrip(" "))
            idx += 1
            while idx < n:
                mline = header_lines[idx]
                mstripped = mline.strip()
                if not mstripped or mstripped.startswith("#"):
                    idx += 1
                    continue
                mindent = len(mline) - len(mline.lstrip(" "))
                if mindent <= matrix_indent:
                    break

                inc_header = re.match(r"^include:\s*(?P<rest>.*)$", mstripped)
                if inc_header:
                    parsed_includes, idx = _parse_matrix_mapping_list(
                        header_lines,
                        idx + 1,
                        mindent,
                        _strip_yaml_comment(inc_header.group("rest")),
                    )
                    includes.extend(parsed_includes)
                    continue

                exc_header = re.match(r"^exclude:\s*(?P<rest>.*)$", mstripped)
                if exc_header:
                    parsed_excludes, idx = _parse_matrix_mapping_list(
                        header_lines,
                        idx + 1,
                        mindent,
                        _strip_yaml_comment(exc_header.group("rest")),
                    )
                    excludes.extend(parsed_excludes)
                    continue

                key_match = re.match(r"^(?P<key>[A-Za-z0-9_-]+):\s*(?P<rest>.*)$", mstripped)
                if key_match:
                    dim_key = key_match.group("key")
                    rest = _strip_yaml_comment(key_match.group("rest"))
                    dim_values: list[str] = []
                    idx += 1
                    if rest.startswith("[") and rest.endswith("]"):
                        dim_values.extend(
                            _parse_yaml_inline_scalar(item) for item in _split_yaml_flow_items(rest[1:-1]) if item
                        )
                    elif rest:
                        parsed = _parse_yaml_inline_scalar(rest)
                        if parsed:
                            dim_values.append(parsed)
                    else:
                        while idx < n:
                            item_line = header_lines[idx]
                            item_stripped = item_line.strip()
                            if not item_stripped or item_stripped.startswith("#"):
                                idx += 1
                                continue
                            item_indent = len(item_line) - len(item_line.lstrip(" "))
                            if item_indent <= mindent:
                                break
                            seq_match = re.match(r"^-\s+(?P<val>.+?)\s*$", item_stripped)
                            if seq_match:
                                parsed = _parse_yaml_inline_scalar(seq_match.group("val"))
                                if parsed:
                                    dim_values.append(parsed)
                            idx += 1
                    dimensions[dim_key] = dim_values
                    continue

                idx += 1
            break
        idx += 1

    combos: list[dict[str, str]] = []
    if dimensions:
        dim_keys = list(dimensions.keys())
        for combo_vals in itertools.product(*(dimensions[k] for k in dim_keys)):
            combo = dict(zip(dim_keys, combo_vals, strict=True))
            if any(exc and all(combo.get(k) == v for k, v in exc.items()) for exc in excludes):
                continue
            combos.append(combo)

    values = [combo[matrix_key] for combo in combos if matrix_key in combo]
    for inc in includes:
        if matrix_key in inc:
            values.append(inc[matrix_key])
    return values


def _job_if_condition(job_lines: list[str]) -> str | None:
    """Return the job-level `if:` condition from a job's header lines, if present."""
    header_lines: list[str] = []
    for raw_line in job_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^steps:\s*(?:#.*)?$", stripped):
            break
        header_lines.append(raw_line)
    if not header_lines:
        return None
    job_key_indent = min(len(line) - len(line.lstrip(" ")) for line in header_lines)
    for raw_line in header_lines:
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent != job_key_indent:
            continue
        match = re.match(r"^\s*if:\s*(?P<cond>.+?)\s*$", raw_line)
        if match:
            return _strip_yaml_comment(match.group("cond"))
    return None


def _job_platforms(job_lines: list[str]) -> set[str]:
    """Return the set of concrete runner OS platforms (`'linux'`, `'macos'`, `'windows'`) on which a job can execute."""
    header_lines: list[str] = []
    runs_on: str | None = None
    for raw_line in job_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^steps:\s*(?:#.*)?$", stripped):
            break
        header_lines.append(raw_line)
        runs_match = re.match(r"^runs-on:\s*(?P<value>.+?)\s*$", stripped)
        if runs_match:
            runs_on = _strip_yaml_comment(runs_match.group("value"))

    if not runs_on:
        return set()

    platforms: set[str]
    if "${{" not in runs_on:
        if runs_on.startswith("[") and runs_on.endswith("]"):
            items = [_parse_yaml_inline_scalar(item) for item in _split_yaml_flow_items(runs_on[1:-1]) if item]
            resolved = {_runner_platform(item) for item in items}
            known = {p for p in resolved if p is not None}
            platforms = known if known else set(_ALL_PLATFORMS)
        else:
            platform = _runner_platform(runs_on)
            platforms = {platform} if platform is not None else set(_ALL_PLATFORMS)
    else:
        matrix_ref = re.fullmatch(
            r"\$\{\{\s*matrix\.(?P<key>[A-Za-z_][A-Za-z0-9_-]*)\s*\}\}",
            runs_on.strip().strip("\"'"),
        )
        if matrix_ref:
            matrix_values = _extract_matrix_key_values(header_lines, matrix_ref.group("key"))
            if not matrix_values:
                return set()
            resolved = {_runner_platform(item) for item in matrix_values}
            platforms = {p for p in resolved if p is not None} if None not in resolved else set(_ALL_PLATFORMS)
        else:
            platforms = set(_ALL_PLATFORMS)

    job_if = _job_if_condition(job_lines)
    if job_if is not None:
        platforms = _step_target_platforms(job_if, platforms)
    return platforms


def _split_top_level_expr(expr: str, operator: str) -> list[str]:
    """Split a GitHub Actions expression on top-level `&&` or `||` outside quotes and parentheses."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    in_single = False
    in_double = False
    idx = 0
    n = len(expr)
    op_len = len(operator)

    while idx < n:
        ch = expr[idx]
        if in_single:
            if ch == "'" and idx + 1 < n and expr[idx + 1] == "'":
                current.append("''")
                idx += 2
                continue
            if ch == "'":
                in_single = False
            current.append(ch)
            idx += 1
            continue
        if in_double:
            if ch == "\\" and idx + 1 < n:
                current.append(expr[idx : idx + 2])
                idx += 2
                continue
            if ch == '"':
                in_double = False
            current.append(ch)
            idx += 1
            continue

        if ch == "'":
            in_single = True
            current.append(ch)
            idx += 1
            continue
        if ch == '"':
            in_double = True
            current.append(ch)
            idx += 1
            continue
        if ch == "(":
            depth += 1
            current.append(ch)
            idx += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            current.append(ch)
            idx += 1
            continue
        if depth == 0 and expr[idx : idx + op_len] == operator:
            parts.append("".join(current).strip())
            current = []
            idx += op_len
            continue
        current.append(ch)
        idx += 1

    parts.append("".join(current).strip())
    return parts


def _strip_outer_parens(expr: str) -> str:
    """Strip balanced outer parentheses from a GitHub Actions expression."""
    text = expr.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        in_single = False
        in_double = False
        matched_end = False
        for idx, ch in enumerate(text):
            if in_single:
                if ch == "'":
                    in_single = False
                continue
            if in_double:
                if ch == '"':
                    in_double = False
                continue
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    matched_end = idx == len(text) - 1
                    break
        if matched_end:
            text = text[1:-1].strip()
        else:
            break
    return text


def _match_runner_os_comparison(text: str) -> tuple[str, str] | None:
    """Return `(op, platform)` if `text` compares `runner.os` to `'windows'`, `'linux'`, or `'macos'`."""
    match = re.fullmatch(
        r"(?:runner\.os\s*(?P<op1>==|!=)\s*['\"](?P<os1>windows|linux|macos)['\"]"
        r"|['\"](?P<os2>windows|linux|macos)['\"]\s*(?P<op2>==|!=)\s*runner\.os)",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    op = match.group("op1") or match.group("op2")
    os_name = (match.group("os1") or match.group("os2") or "").lower()
    assert op is not None
    return op, os_name


def _eval_condition_platforms(expr: str, job_platforms: set[str]) -> set[str]:
    """Conservatively determine which platforms in `job_platforms` can satisfy `expr`."""
    text = _strip_outer_parens(expr)
    if not text:
        return set(job_platforms)

    or_branches = _split_top_level_expr(text, "||")
    if len(or_branches) > 1:
        union: set[str] = set()
        for branch in or_branches:
            union |= _eval_condition_platforms(branch, job_platforms)
        return union

    and_branches = _split_top_level_expr(text, "&&")
    if len(and_branches) > 1:
        intersection = set(job_platforms)
        for branch in and_branches:
            intersection &= _eval_condition_platforms(branch, job_platforms)
        return intersection

    if text.startswith("!"):
        inner = _strip_outer_parens(text[1:])
        if inner.lower() == "true":
            return set()
        if inner.lower() in {"false", "0", "''", '""', "null"}:
            return set(job_platforms)
        cmp_match = _match_runner_os_comparison(inner)
        if cmp_match is not None:
            op, os_name = cmp_match
            return job_platforms - {os_name} if op == "==" else job_platforms & {os_name}
        return set(job_platforms)

    if text.lower() in {"false", "0", "''", '""', "null"}:
        return set()

    cmp_match = _match_runner_os_comparison(text)
    if cmp_match is not None:
        op, os_name = cmp_match
        return job_platforms & {os_name} if op == "==" else job_platforms - {os_name}

    matrix_eq = re.fullmatch(
        r"(?:matrix\.os\s*==\s*['\"](?P<val1>[^'\"]+)['\"]|['\"](?P<val2>[^'\"]+)['\"]\s*==\s*matrix\.os)",
        text,
        flags=re.IGNORECASE,
    )
    if matrix_eq:
        runner_val = matrix_eq.group("val1") or matrix_eq.group("val2") or ""
        platform = _runner_platform(runner_val)
        if platform is not None:
            return job_platforms & {platform}

    starts_match = re.fullmatch(
        r"(?:startsWith|contains)\(\s*(?:matrix\.os|runner\.os)\s*,\s*['\"](?P<prefix>[^'\"]+)['\"]\s*\)",
        text,
        flags=re.IGNORECASE,
    )
    if starts_match:
        platform = _runner_platform(starts_match.group("prefix"))
        if platform is not None:
            return job_platforms & {platform}

    return set(job_platforms)


def _step_target_platforms(cond: str | None, job_platforms: set[str]) -> set[str]:
    """Return the platforms in `job_platforms` on which a step or job with condition `cond` can execute."""
    if cond is None:
        return set(job_platforms)
    expr = _parse_yaml_inline_scalar(cond).strip()
    if not expr:
        return set()
    if expr.startswith("${{") and expr.endswith("}}"):
        expr = expr[3:-2].strip()
    return _eval_condition_platforms(expr, job_platforms)


def _assert_ci_workflow_extras_coverage(workflow_text: str, declared_extras: set[str]) -> None:
    """Assert required reachable `uv` command types and full extras coverage across CI jobs."""
    jobs = _parse_workflow_jobs(workflow_text)
    ci_commands = _extract_workflow_uv_commands(workflow_text)

    expected_command_counts: dict[str, dict[str, int]] = {
        "test": {"sync": 1, "mypy": 1, "pytest": 2},
        "arch": {"sync": 1, "pytest": 1},
        "fedora": {"sync": 1, "pytest": 1},
    }

    required_test_platforms = {"linux", "windows"}
    test_job_platforms: set[str] = set()
    reachable_counts_by_job: dict[str, Counter[str]] = {}
    covered_test_platforms: set[str] = set()
    test_pytest_summary: dict[str, list[str]] = {}

    for job_name, job_lines in jobs.items():
        job_platforms = _job_platforms(job_lines)
        if job_name == "test":
            test_job_platforms = job_platforms
            assert required_test_platforms <= job_platforms, (
                "Expected CI job 'test' runner matrix to cover both Linux and Windows "
                f"({sorted(required_test_platforms)}), derived: {sorted(job_platforms)}"
            )

        reachable_counts: Counter[str] = Counter()
        for step in _iter_step_blocks(job_lines):
            step_scripts = _iter_job_run_scripts([line for _, line in step])
            step_commands = [cmd for script in step_scripts for cmd in _extract_uv_commands_from_script(script)]
            if not step_commands:
                continue
            cond = _step_if_condition(step)
            target_platforms = _step_target_platforms(cond, job_platforms)
            if target_platforms:
                for cmd in step_commands:
                    kind = _uv_command_kind(cmd)
                    if kind is not None:
                        reachable_counts[kind] += 1

            pytest_commands = [cmd for cmd in step_commands if _uv_command_kind(cmd) == "pytest"]
            if not pytest_commands:
                continue
            assert target_platforms, (
                f"CI job {job_name!r} platform-specific pytest step condition {cond!r} never executes on "
                f"job platforms {sorted(job_platforms)}"
            )
            for cmd in pytest_commands:
                variant = _pytest_variant_from_uv_command(cmd)
                if job_name == "test":
                    test_pytest_summary.setdefault(cond or "<unconditional>", []).append(variant or "<other>")
                target_variants = {_expected_pytest_variant_for_platform(p) for p in target_platforms}
                assert target_variants == {variant}, (
                    f"CI job {job_name!r} step (if: {cond or '<unconditional>'}) can execute on "
                    f"{sorted(target_platforms)}, so platform-specific pytest command {cmd!r} "
                    f"(variant={variant!r}) is not valid for all target platforms"
                )
                if job_name == "test":
                    covered_test_platforms |= target_platforms

        reachable_counts_by_job[job_name] = reachable_counts

    for job_name, expected_counts in expected_command_counts.items():
        assert job_name in jobs, f"Expected job {job_name!r} in CI workflow, found: {sorted(jobs)}"
        actual_counts = reachable_counts_by_job[job_name]
        for kind, expected_min in expected_counts.items():
            assert actual_counts[kind] >= expected_min, (
                f"Expected at least {expected_min} reachable `uv` {kind!r} command(s) in CI job {job_name!r}, "
                f"found {actual_counts[kind]} (counts={dict(actual_counts)})"
            )

    assert covered_test_platforms == test_job_platforms, (
        "Expected platform-specific pytest steps in CI job 'test' to cover all job platforms "
        f"({sorted(test_job_platforms)}), covered: {sorted(covered_test_platforms)} ({test_pytest_summary})"
    )

    for job_name, cmd in ci_commands:
        missing = _missing_extras_from_uv_command(cmd, declared_extras)
        assert not missing, (
            f"CI job {job_name!r} command {cmd!r} is missing declared optional extras: {missing} "
            "(pass `--all-extras` or every declared `--extra`)"
        )


def test_workflow_uv_scanner_catches_powershell_backtick_continuations() -> None:
    declared = {"agent", "web"}
    workflow = textwrap.dedent(
        """\
        jobs:
          test:
            runs-on: windows-2025
            steps:
              - run: uv sync --locked --all-extras
              - name: Run tests (Windows)
                if: runner.os == 'Windows'
                shell: pwsh
                run: |
                  $env:QT_QPA_PLATFORM = "offscreen"
                  uv run --locked --extra agent `
                    pytest -n 4 --dist loadscope
        """
    )

    for variant in (workflow, workflow.replace("\n", "\r\n")):
        commands = _extract_workflow_uv_commands(variant)
        assert commands == [
            ("test", "uv sync --locked --all-extras"),
            ("test", "uv run --locked --extra agent pytest -n 4 --dist loadscope"),
        ]
        assert _missing_extras_from_uv_command(commands[1][1], declared) == ["web"]


def test_ci_workflow_extras_guard_requires_expected_command_types_per_job() -> None:
    declared = {"agent", "web"}
    base_workflow = textwrap.dedent(
        """\
        jobs:
          test:
            strategy:
              matrix:
                os: [ubuntu-24.04, windows-2025]
            runs-on: ${{ matrix.os }}
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras mypy src/napos
              - name: Run tests
                if: runner.os != 'Windows'
                run: uv run --locked --all-extras pytest -n auto
              - name: Run tests (Windows)
                if: runner.os == 'Windows'
                run: uv run --locked --all-extras pytest -n 4 --dist loadscope
          arch:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras pytest -n auto
          fedora:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras pytest -n auto
        """
    )
    _assert_ci_workflow_extras_coverage(base_workflow, declared)

    test_matrix_without_windows = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04]\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_without_windows)["test"]) == {"linux"}
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_matrix_without_windows, declared)

    test_matrix_exclude_windows = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, windows-2025]\n        exclude:\n          - os: windows-2025\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_exclude_windows)["test"]) == {"linux"}
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_matrix_exclude_windows, declared)

    test_matrix_exclude_windows_flow = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, windows-2025]\n        exclude: [{ os: windows-2025 }]\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_exclude_windows_flow)["test"]) == {"linux"}
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_matrix_exclude_windows_flow, declared)

    test_matrix_partial_multidim_exclude = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, windows-2025]\n"
        '        python: ["3.12", "3.15"]\n'
        "        exclude:\n"
        "          - os: windows-2025\n"
        '            python: "3.12"\n',
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_partial_multidim_exclude)["test"]) == {"linux", "windows"}
    _assert_ci_workflow_extras_coverage(test_matrix_partial_multidim_exclude, declared)

    test_matrix_full_multidim_exclude = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, windows-2025]\n"
        '        python: ["3.12", "3.15"]\n'
        "        exclude:\n"
        "          - os: windows-2025\n"
        '            python: "3.12"\n'
        "          - os: windows-2025\n"
        '            python: "3.15"\n',
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_full_multidim_exclude)["test"]) == {"linux"}
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_matrix_full_multidim_exclude, declared)

    test_matrix_exclude_readded_by_include = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, windows-2025]\n"
        "        exclude:\n"
        "          - os: windows-2025\n"
        "        include:\n"
        "          - os: windows-2025\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_exclude_readded_by_include)["test"]) == {"linux", "windows"}
    _assert_ci_workflow_extras_coverage(test_matrix_exclude_readded_by_include, declared)

    test_macos_only_pytest_on_ubuntu_matrix = base_workflow.replace(
        "        if: runner.os != 'Windows'\n",
        "        if: runner.os == 'macOS'\n",
    )
    with pytest.raises(AssertionError, match="never executes"):
        _assert_ci_workflow_extras_coverage(test_macos_only_pytest_on_ubuntu_matrix, declared)

    test_macos_only_sync_on_ubuntu_matrix = base_workflow.replace(
        "      - run: uv sync --locked --all-extras\n",
        "      - if: runner.os == 'macOS'\n        run: uv sync --locked --all-extras\n",
        1,
    )
    with pytest.raises(AssertionError, match="sync"):
        _assert_ci_workflow_extras_coverage(test_macos_only_sync_on_ubuntu_matrix, declared)

    arch_macos_only_sync = base_workflow.replace(
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n",
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - if: runner.os == 'macOS'\n        run: uv sync --locked --all-extras\n",
    )
    with pytest.raises(AssertionError, match="arch"):
        _assert_ci_workflow_extras_coverage(arch_macos_only_sync, declared)

    test_matrix_with_macos_and_linux_only_pytest = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, macos-15, windows-2025]\n",
    ).replace(
        "        if: runner.os != 'Windows'\n",
        "        if: runner.os == 'Linux'\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_with_macos_and_linux_only_pytest)["test"]) == {
        "linux",
        "macos",
        "windows",
    }
    with pytest.raises(AssertionError, match="cover all job platforms"):
        _assert_ci_workflow_extras_coverage(test_matrix_with_macos_and_linux_only_pytest, declared)

    test_matrix_with_macos_and_non_windows_pytest = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [ubuntu-24.04, macos-15, windows-2025]\n",
    )
    _assert_ci_workflow_extras_coverage(test_matrix_with_macos_and_non_windows_pytest, declared)

    test_job_if_false = base_workflow.replace(
        "  test:\n    strategy:\n",
        "  test:\n    if: false\n    strategy:\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_job_if_false)["test"]) == set()
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_job_if_false, declared)

    arch_job_if_false = base_workflow.replace(
        "  arch:\n    runs-on: ubuntu-24.04\n",
        "  arch:\n    if: false\n    runs-on: ubuntu-24.04\n",
    )
    assert _job_platforms(_parse_workflow_jobs(arch_job_if_false)["arch"]) == set()
    with pytest.raises(AssertionError, match="arch"):
        _assert_ci_workflow_extras_coverage(arch_job_if_false, declared)

    fedora_job_if_expr_false = base_workflow.replace(
        "  fedora:\n    runs-on: ubuntu-24.04\n",
        '  fedora:\n    if: "${{ false }}"\n    runs-on: ubuntu-24.04\n',
    )
    assert _job_platforms(_parse_workflow_jobs(fedora_job_if_expr_false)["fedora"]) == set()
    with pytest.raises(AssertionError, match="fedora"):
        _assert_ci_workflow_extras_coverage(fedora_job_if_expr_false, declared)

    test_sync_help_only = base_workflow.replace(
        "      - run: uv sync --locked --all-extras\n",
        "      - run: uv sync --locked --all-extras --help\n",
        1,
    )
    with pytest.raises(AssertionError, match="sync"):
        _assert_ci_workflow_extras_coverage(test_sync_help_only, declared)

    test_run_help_only = base_workflow.replace(
        "      - run: uv run --locked --all-extras mypy src/napos\n",
        "      - run: uv run --locked --all-extras --help mypy src/napos\n",
    )
    with pytest.raises(AssertionError, match="mypy"):
        _assert_ci_workflow_extras_coverage(test_run_help_only, declared)

    test_pytest_help_only = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n auto\n",
        "        run: uv run --locked --all-extras pytest --help -n auto\n",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_ci_workflow_extras_coverage(test_pytest_help_only, declared)

    test_matrix_without_linux = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os: [windows-2025]\n",
    )
    assert _job_platforms(_parse_workflow_jobs(test_matrix_without_linux)["test"]) == {"windows"}
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_matrix_without_linux, declared)

    test_without_matrix = base_workflow.replace(
        "    strategy:\n      matrix:\n        os: [ubuntu-24.04, windows-2025]\n    runs-on: ${{ matrix.os }}\n",
        "    runs-on: ubuntu-24.04\n",
    )
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_without_matrix, declared)

    test_block_sequence_matrix = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os:\n          - ubuntu-24.04\n          - windows-2025\n",
    )
    _assert_ci_workflow_extras_coverage(test_block_sequence_matrix, declared)

    test_block_sequence_matrix_without_windows = base_workflow.replace(
        "        os: [ubuntu-24.04, windows-2025]\n",
        "        os:\n          - ubuntu-24.04\n",
    )
    with pytest.raises(AssertionError, match="runner matrix"):
        _assert_ci_workflow_extras_coverage(test_block_sequence_matrix_without_windows, declared)

    test_sync_if_false = base_workflow.replace(
        "      - run: uv sync --locked --all-extras\n",
        "      - if: false\n        run: uv sync --locked --all-extras\n",
        1,
    )
    with pytest.raises(AssertionError, match="sync"):
        _assert_ci_workflow_extras_coverage(test_sync_if_false, declared)

    test_mypy_if_false = base_workflow.replace(
        "      - run: uv run --locked --all-extras mypy src/napos\n",
        "      - if: ${{ false }}\n        run: uv run --locked --all-extras mypy src/napos\n",
    )
    with pytest.raises(AssertionError, match="mypy"):
        _assert_ci_workflow_extras_coverage(test_mypy_if_false, declared)

    arch_sync_if_not_true = base_workflow.replace(
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n",
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - if: !true\n        run: uv sync --locked --all-extras\n",
    )
    with pytest.raises(AssertionError, match="arch"):
        _assert_ci_workflow_extras_coverage(arch_sync_if_not_true, declared)

    fedora_sync_unreachable_windows = base_workflow.replace(
        "  fedora:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n",
        "  fedora:\n    runs-on: ubuntu-24.04\n    steps:\n      - if: runner.os == 'Windows'\n        run: uv sync --locked --all-extras\n",
    )
    with pytest.raises(AssertionError, match="fedora"):
        _assert_ci_workflow_extras_coverage(fedora_sync_unreachable_windows, declared)

    arch_without_pytest = base_workflow.replace(
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n      - run: uv run --locked --all-extras pytest -n auto\n",
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n",
    )
    with pytest.raises(AssertionError, match="arch"):
        _assert_ci_workflow_extras_coverage(arch_without_pytest, declared)

    fedora_without_pytest = base_workflow.replace(
        "  fedora:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n      - run: uv run --locked --all-extras pytest -n auto\n",
        "  fedora:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n",
    )
    with pytest.raises(AssertionError, match="fedora"):
        _assert_ci_workflow_extras_coverage(fedora_without_pytest, declared)

    test_without_windows_pytest = base_workflow.replace(
        "      - name: Run tests (Windows)\n        if: runner.os == 'Windows'\n        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_ci_workflow_extras_coverage(test_without_windows_pytest, declared)

    test_duplicate_non_windows_pytest = base_workflow.replace(
        "if: runner.os == 'Windows'",
        "if: runner.os != 'Windows'",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_duplicate_non_windows_pytest, declared)

    test_without_mypy = base_workflow.replace(
        "      - run: uv run --locked --all-extras mypy src/napos\n",
        "",
    )
    with pytest.raises(AssertionError, match="mypy"):
        _assert_ci_workflow_extras_coverage(test_without_mypy, declared)

    test_echoed_windows_pytest = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: echo uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_ci_workflow_extras_coverage(test_echoed_windows_pytest, declared)

    test_uv_run_echo_pytest = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras echo pytest -n 4 --dist loadscope\n",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_ci_workflow_extras_coverage(test_uv_run_echo_pytest, declared)

    test_windows_using_auto = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_windows_using_auto, declared)

    test_swapped_platform_args = base_workflow.replace(
        "        if: runner.os != 'Windows'\n        run: uv run --locked --all-extras pytest -n auto\n",
        "        if: runner.os != 'Windows'\n        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
    ).replace(
        "        if: runner.os == 'Windows'\n        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        if: runner.os == 'Windows'\n        run: uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_swapped_platform_args, declared)

    test_windows_missing_dist = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_windows_missing_dist, declared)

    test_non_windows_missing_auto = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n auto\n",
        "        run: uv run --locked --all-extras pytest\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_non_windows_missing_auto, declared)

    test_windows_extra_auto_command = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: |\n          uv run --locked --all-extras pytest -n 4 --dist loadscope\n          uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_windows_extra_auto_command, declared)

    test_windows_conflicting_repeated_workers = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_windows_conflicting_repeated_workers, declared)

    test_windows_conflicting_repeated_dist = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope --dist worksteal\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_windows_conflicting_repeated_dist, declared)

    test_non_windows_heredoc_pytest = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n auto\n",
        "        run: |\n          cat <<'EOF'\n          uv run --locked --all-extras pytest -n auto\n          EOF\n",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_ci_workflow_extras_coverage(test_non_windows_heredoc_pytest, declared)

    test_global_option_extra_missing = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n auto\n",
        "        run: |\n          uv run --locked --all-extras pytest -n auto\n          uv --quiet run --locked --extra agent pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['web'\]"):
        _assert_ci_workflow_extras_coverage(test_global_option_extra_missing, declared)

    test_extra_unconditional_auto_step = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra unconditional pytest\n"
        "        run: uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_extra_unconditional_auto_step, declared)

    test_extra_unconditional_windows_step = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra unconditional Windows-style pytest\n"
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_extra_unconditional_windows_step, declared)

    test_extra_event_conditioned_auto_step = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra PR-only pytest without OS guard\n"
        "        if: github.event_name == 'pull_request'\n"
        "        run: uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_extra_event_conditioned_auto_step, declared)

    test_extra_or_both_os_step = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra both-OS pytest\n"
        "        if: runner.os == 'Linux' || runner.os == 'Windows'\n"
        "        run: uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_extra_or_both_os_step, declared)

    test_extra_windows_and_pr_with_auto = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra Windows PR pytest with auto\n"
        "        if: runner.os == 'Windows' && github.event_name == 'pull_request'\n"
        "        run: uv run --locked --all-extras pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_extra_windows_and_pr_with_auto, declared)

    test_extra_linux_only_with_windows_flags = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra Linux pytest with Windows flags\n"
        "        if: runner.os == 'Linux'\n"
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(test_extra_linux_only_with_windows_flags, declared)

    test_extra_valid_compound_os_steps = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n"
        "      - name: Extra Linux PR pytest\n"
        "        if: runner.os == 'Linux' && github.event_name == 'pull_request'\n"
        "        run: uv run --locked --all-extras pytest -n auto\n"
        "      - name: Extra Windows PR pytest\n"
        "        if: ${{ runner.os == 'Windows' && github.event_name == 'pull_request' }}\n"
        "        run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
    )
    _assert_ci_workflow_extras_coverage(test_extra_valid_compound_os_steps, declared)

    arch_with_windows_flags = base_workflow.replace(
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n      - run: uv run --locked --all-extras pytest -n auto\n",
        "  arch:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: uv sync --locked --all-extras\n      - run: uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_ci_workflow_extras_coverage(arch_with_windows_flags, declared)

    test_comment_trailing_backslash_before_partial_pytest = base_workflow.replace(
        "        run: uv run --locked --all-extras pytest -n auto\n",
        "        run: |\n"
        "          uv run --locked --all-extras pytest -n auto\n"
        "          # comment ending with backslash \\\n"
        "          uv run --locked --extra agent pytest -n auto\n",
    )
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['web'\]"):
        _assert_ci_workflow_extras_coverage(test_comment_trailing_backslash_before_partial_pytest, declared)


def test_workflow_uv_scanner_requires_uv_as_executable() -> None:
    non_uv_commands = [
        "echo uv run --locked --all-extras pytest -n auto",
        "echo ';' uv run --locked --all-extras pytest -n auto",
        'echo ";" uv run --locked --all-extras pytest -n auto',
        r"echo \; uv run --locked --all-extras pytest -n auto",
        "echo '&&' uv run --locked --all-extras pytest -n auto",
        'echo "||" uv run --locked --all-extras pytest -n auto',
        "echo '|' uv run --locked --all-extras pytest -n auto",
        "echo '&' uv run --locked --all-extras pytest -n auto",
        "echo foo # ; uv run --locked --all-extras pytest -n auto",
        "printf '%s\\n' uv run --locked --all-extras pytest -n auto",
        "command -v uv run --locked --all-extras pytest -n auto",
        "env echo uv run --locked --all-extras pytest -n auto",
        "grep 'uv sync --locked --all-extras' .github/workflows/ci.yml",
        "uv run --locked --all-extras echo pytest",
        "uv run --locked --all-extras -- echo pytest -n auto",
        "uv run --locked --all-extras echo mypy src/napos",
        "uv run --locked --extra pytest echo hello",
        "uv run --locked --all-extras python scripts/lint_qml.py pytest",
        "uv run --locked --all-extras python -c 'print(\"pytest\")'",
    ]
    for cmd in non_uv_commands:
        assert _uv_command_kind(cmd) is None, f"Expected non-target command to be ignored: {cmd!r}"
        assert _extract_uv_commands_from_script(cmd) == [], f"Expected no uv commands extracted from: {cmd!r}"

    chained_after_quoted_separators = [
        ("echo ';'; uv run --locked --all-extras pytest -n auto", "uv run --locked --all-extras pytest -n auto"),
        (
            'echo "a\\"b;c" && uv run --locked --all-extras pytest -n auto',
            "uv run --locked --all-extras pytest -n auto",
        ),
        ('echo "#" && uv run --locked --all-extras pytest -n auto', "uv run --locked --all-extras pytest -n auto"),
        ("uv run --locked --all-extras pytest -n auto 2>&1", "uv run --locked --all-extras pytest -n auto '2>&1'"),
    ]
    for script, expected_cmd in chained_after_quoted_separators:
        assert _extract_uv_commands_from_script(script) == [expected_cmd]
        assert _missing_extras_from_uv_command(expected_cmd, {"agent", "web"}) == []

    wrapped_uv_commands = [
        ("QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto", "pytest"),
        ("env -u DISPLAY QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto", "pytest"),
        ("exec uv run --locked --all-extras pytest -n auto", "pytest"),
        ("xvfb-run -a uv run --locked --all-extras pytest -n auto", "pytest"),
        ("time -p uv run --locked --all-extras mypy src/napos", "mypy"),
        ("command -- uv sync --locked --all-extras", "sync"),
        ("uv run --locked --all-extras -- pytest -n auto", "pytest"),
        ("uv run --locked --all-extras -m pytest -n auto", "pytest"),
        ("uv run --locked --all-extras python -m pytest -n auto", "pytest"),
        ("uv run --locked --all-extras python -m mypy src/napos", "mypy"),
        ("uv --quiet run --locked --all-extras pytest -n auto", "pytest"),
        ("uv -q --directory /tmp/repo --color=never run --locked --all-extras pytest -n 4 --dist loadscope", "pytest"),
        ("uv --no-cache --project . sync --locked --all-extras", "sync"),
        ("uv --directory run sync --locked --all-extras", "sync"),
        ("uv --config-file uv.toml run --locked --all-extras mypy src/napos", "mypy"),
    ]
    for cmd, expected_kind in wrapped_uv_commands:
        assert _uv_command_kind(cmd) == expected_kind, f"Expected {expected_kind!r} for: {cmd!r}"
        assert _extract_uv_commands_from_script(cmd) == [cmd]
        assert _missing_extras_from_uv_command(cmd, {"agent", "web"}) == []

    assert _uv_command_kind("uv --help run --locked --all-extras pytest -n auto") is None
    assert _uv_command_kind("uv sync --help") is None
    assert _uv_command_kind("uv sync -h") is None
    assert _uv_command_kind("uv sync --locked --all-extras --help") is None
    assert _uv_command_kind("uv sync --locked --all-extras -h") is None
    assert _uv_command_kind("uv run --help pytest -n auto") is None
    assert _uv_command_kind("uv run --locked --all-extras --help pytest -n auto") is None
    assert _uv_command_kind("uv run --locked --all-extras -h mypy src/napos") is None
    assert _uv_command_kind("uv run --locked --all-extras pytest --help -n auto") is None
    assert _uv_command_kind("uv run --locked --all-extras mypy --help src/napos") is None
    assert _uv_command_kind("uv run --locked --all-extras python --help -m pytest -n auto") is None
    assert _uv_command_kind("uv run --locked --all-extras python -m pytest --help -n auto") is None
    assert _uv_command_kind("uv run --locked --all-extras pytest -n auto -- --help") == "pytest"
    assert _extract_uv_commands_from_script("uv sync --locked --all-extras --help") == []
    assert _extract_uv_commands_from_script("uv run --locked --all-extras --help pytest -n auto") == []
    assert _missing_extras_from_uv_command(
        "uv --quiet run --locked --extra agent pytest -n auto", {"agent", "web"}
    ) == ["web"]
    assert _missing_extras_from_uv_command("uv --directory /tmp sync --locked --extra agent", {"agent", "web"}) == [
        "web"
    ]
    assert (
        _pytest_variant_from_uv_command("uv --quiet run --locked --all-extras pytest -n 4 --dist loadscope")
        == "windows"
    )
    assert (
        _pytest_variant_from_uv_command("uv -q --project . run --locked --all-extras pytest -n auto") == "non-windows"
    )
    assert _pytest_variant_from_uv_command("uv run --locked --all-extras pytest -n 4 --dist loadscope -n auto") is None
    assert (
        _pytest_variant_from_uv_command("uv run --locked --all-extras pytest -n 4 --dist loadscope --dist worksteal")
        is None
    )
    assert (
        _pytest_variant_from_uv_command("uv run --locked --all-extras pytest -n auto -n 4 --dist loadscope")
        == "windows"
    )
    assert (
        _pytest_variant_from_uv_command("uv run --locked --all-extras pytest -n 4 --dist loadscope -- -n auto")
        == "windows"
    )

    heredoc_script = textwrap.dedent(
        """\
        cat <<EOF
        uv run --locked --all-extras pytest -n auto
        uv sync --locked --all-extras \\
        EOF
        cat <<- 'END_DOC'
        \tuv run --locked --all-extras pytest -n 4 --dist loadscope
        \tEND_DOC
        cat <<< 'uv run --locked --all-extras pytest -n auto'
        cat <<EOF && uv run --locked --extra agent pytest -n auto
        uv run --locked --all-extras mypy src/napos
        EOF
        uv --quiet run --locked --all-extras mypy src/napos
        """
    )
    assert _extract_uv_commands_from_script(heredoc_script) == [
        "uv run --locked --extra agent pytest -n auto",
        "uv --quiet run --locked --all-extras mypy src/napos",
    ]

    comment_continuation_script = textwrap.dedent(
        """\
        # Bash comment ending in backslash \\
        uv run --locked --extra agent pytest -n auto
        echo ok # inline comment ending in backslash \\
        uv run --locked --extra agent mypy src/napos
        # PowerShell comment ending in backtick `
        uv run --locked --extra agent pytest -n 4 --dist loadscope
        echo "#" && \\
          uv run --locked --all-extras pytest -n auto
        echo ok \\
          # continued into comment ending in backslash \\
        uv sync --locked --extra agent
        """
    )
    assert _extract_uv_commands_from_script(comment_continuation_script) == [
        "uv run --locked --extra agent pytest -n auto",
        "uv run --locked --extra agent mypy src/napos",
        "uv run --locked --extra agent pytest -n 4 --dist loadscope",
        "uv run --locked --all-extras pytest -n auto",
        "uv sync --locked --extra agent",
    ]
    assert _missing_extras_from_uv_command("uv run --locked --extra agent pytest -n auto", {"agent", "web"}) == ["web"]


def test_workflow_uv_scanner_preserves_folded_scalar_command_boundaries() -> None:
    declared = {"agent", "web"}
    workflow = textwrap.dedent(
        """\
        jobs:
          test:
            strategy:
              matrix:
                os: [ubuntu-24.04, windows-2025]
            runs-on: ${{ matrix.os }}
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras mypy src/napos
              - name: Folded scalar with paragraph break
                if: runner.os != 'Windows'
                run: >
                  uv run --locked --all-extras pytest -n auto

                  uv run --locked
                  pytest -n auto
              - name: Run tests (Windows)
                if: runner.os == 'Windows'
                run: >-
                  uv run --locked --all-extras
                  pytest -n 4 --dist loadscope
          arch:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras pytest -n auto
          fedora:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras pytest -n auto
        """
    )

    commands = _extract_workflow_uv_commands(workflow)
    test_commands = [cmd for job_name, cmd in commands if job_name == "test"]
    assert test_commands == [
        "uv sync --locked --all-extras",
        "uv run --locked --all-extras mypy src/napos",
        "uv run --locked --all-extras pytest -n auto",
        "uv run --locked pytest -n auto",
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
    ]
    assert _missing_extras_from_uv_command("uv run --locked pytest -n auto", declared) == ["agent", "web"]
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['agent', 'web'\]"):
        _assert_ci_workflow_extras_coverage(workflow, declared)


def test_workflow_uv_scanner_folds_plain_and_quoted_multiline_scalars() -> None:
    declared = {"agent", "web"}
    workflow = textwrap.dedent(
        """\
        jobs:
          test:
            strategy:
              matrix:
                os: [ubuntu-24.04, windows-2025]
            runs-on: ${{ matrix.os }}
            steps:
              - run: uv sync --locked --all-extras
                  --no-extra web
              - name: Plain scalar starting on next line
                run:
                  uv run --locked --all-extras
                  --no-extra=web
                  mypy src/napos
              - name: Plain scalar with blank line separator
                if: runner.os != 'Windows'
                run: uv run --locked --all-extras pytest -n auto

                  uv run --locked pytest -n auto
              - name: Quoted multiline scalar
                if: runner.os == 'Windows'
                run: "uv run --locked --all-extras
                  --no-extra web
                  pytest -n 4 --dist loadscope"
          arch:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - run: 'uv run --locked --all-extras
                  --no-extra web pytest -n auto'
          fedora:
            runs-on: ubuntu-24.04
            steps:
              - run: uv sync --locked --all-extras
              - run: uv run --locked --all-extras pytest -n auto
        """
    )

    commands = _extract_workflow_uv_commands(workflow)
    assert commands == [
        ("test", "uv sync --locked --all-extras --no-extra web"),
        ("test", "uv run --locked --all-extras --no-extra=web mypy src/napos"),
        ("test", "uv run --locked --all-extras pytest -n auto"),
        ("test", "uv run --locked pytest -n auto"),
        ("test", "uv run --locked --all-extras --no-extra web pytest -n 4 --dist loadscope"),
        ("arch", "uv sync --locked --all-extras"),
        ("arch", "uv run --locked --all-extras --no-extra web pytest -n auto"),
        ("fedora", "uv sync --locked --all-extras"),
        ("fedora", "uv run --locked --all-extras pytest -n auto"),
    ]
    assert _missing_extras_from_uv_command(commands[0][1], declared) == ["web"]
    assert _missing_extras_from_uv_command(commands[1][1], declared) == ["web"]
    assert _missing_extras_from_uv_command(commands[3][1], declared) == ["agent", "web"]
    assert _missing_extras_from_uv_command(commands[4][1], declared) == ["web"]
    assert _missing_extras_from_uv_command(commands[6][1], declared) == ["web"]
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['web'\]"):
        _assert_ci_workflow_extras_coverage(workflow, declared)


def _pytest_flag_value(tokens: list[str], short_flag: str, long_flag: str) -> str | None:
    """Return the effective (last) value passed to a pytest option such as `-n`/`--numprocesses` or `--dist`."""
    value: str | None = None
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if token == "--":
            break
        if ((short_flag and token == short_flag) or token == long_flag) and idx + 1 < len(tokens):
            value = tokens[idx + 1]
            idx += 2
            continue
        if token.startswith(f"{long_flag}="):
            value = token.split("=", 1)[1]
        elif (
            short_flag and not token.startswith("--") and token.startswith(short_flag) and len(token) > len(short_flag)
        ):
            value = token[len(short_flag) :]
        idx += 1
    return value


def _extract_agents_md_uv_commands(agents_text: str) -> tuple[list[list[str]], list[str]]:
    """Extract executable `uv sync`/`mypy`/`pytest` commands from fenced code blocks and inline code spans.

    Returns `(fenced_block_commands, inline_commands)` so callers can enforce required commands in
    fenced code blocks independently of inline prose examples while still validating extras everywhere.
    """
    fenced_blocks: list[list[str]] = []
    inline_commands: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lines: list[str] = []

    for line in agents_text.splitlines():
        stripped = line.lstrip(" ")
        if not in_fence:
            fence_match = re.match(r"^(?P<fence>`{3,}|~{3,})", stripped)
            if fence_match:
                in_fence = True
                fence = fence_match.group("fence")
                fence_char = fence[0]
                fence_len = len(fence)
                fence_lines = []
                continue
            for span_match in re.finditer(r"`([^`\n]+)`", line):
                inline_commands.extend(_extract_uv_commands_from_script(span_match.group(1)))
        else:
            close_match = re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$", stripped)
            if close_match:
                block_commands = _extract_uv_commands_from_script("\n".join(fence_lines))
                if block_commands:
                    fenced_blocks.append(block_commands)
                in_fence = False
                fence_lines = []
            else:
                fence_lines.append(line)

    if in_fence and fence_lines:
        block_commands = _extract_uv_commands_from_script("\n".join(fence_lines))
        if block_commands:
            fenced_blocks.append(block_commands)

    return fenced_blocks, inline_commands


def _pytest_variant_from_uv_command(cmd: str) -> str | None:
    """Return `'windows'` or `'non-windows'` if `cmd` is one of the documented pytest variants."""
    if _uv_command_kind(cmd) != "pytest":
        return None
    tokens = shlex.split(cmd)
    uv_index = _find_uv_executable_index(tokens)
    assert uv_index is not None
    parsed = _split_uv_subcommand(tokens, uv_index)
    assert parsed is not None and parsed[0] == "run"
    _, cmd_tokens = _split_uv_run_options_and_command(parsed[1])
    pytest_args = cmd_tokens[1:]
    workers = _pytest_flag_value(pytest_args, "-n", "--numprocesses")
    dist = _pytest_flag_value(pytest_args, "", "--dist")
    if workers == "4" and dist == "loadscope":
        return "windows"
    if workers == "auto" and dist is None:
        return "non-windows"
    return None


def _assert_agents_md_extras_coverage(agents_text: str, declared_extras: set[str]) -> None:
    """Assert required `uv` command kinds in fenced blocks, platform pytest variants, and full extras coverage."""
    fenced_blocks, inline_commands = _extract_agents_md_uv_commands(agents_text)
    fenced_commands = [cmd for block in fenced_blocks for cmd in block]

    expected_counts: dict[str, int] = {"sync": 1, "mypy": 1, "pytest": 2}
    actual_counts = Counter(_uv_command_kind(cmd) for cmd in fenced_commands)
    for kind, expected_min in expected_counts.items():
        assert actual_counts[kind] >= expected_min, (
            f"Expected at least {expected_min} `uv` {kind!r} command(s) in AGENTS.md fenced code blocks, "
            f"found {actual_counts[kind]} (counts={dict(actual_counts)})"
        )

    pytest_variants = {
        variant for cmd in fenced_commands if (variant := _pytest_variant_from_uv_command(cmd)) is not None
    }
    expected_variants = {"non-windows", "windows"}
    assert expected_variants <= pytest_variants, (
        "Expected both platform-specific pytest invocations in AGENTS.md fenced code blocks "
        f"({sorted(expected_variants)}: `-n auto` and `-n 4 --dist loadscope`), "
        f"found: {sorted(pytest_variants)}"
    )

    has_local_ci_block = any(
        {"sync", "mypy"} <= {_uv_command_kind(cmd) for cmd in block}
        and any(_pytest_variant_from_uv_command(cmd) == "non-windows" for cmd in block)
        for block in fenced_blocks
    )
    assert has_local_ci_block, (
        "Expected a local CI fenced code block in AGENTS.md containing `uv sync`, `mypy`, "
        "and non-Windows `pytest -n auto`"
    )

    for cmd in [*fenced_commands, *inline_commands]:
        missing = _missing_extras_from_uv_command(cmd, declared_extras)
        assert not missing, (
            f"AGENTS.md command {cmd!r} is missing declared optional extras: {missing} "
            "(pass `--all-extras` or every declared `--extra`)"
        )


def test_agents_md_extras_guard_requires_expected_kinds_and_platform_variants() -> None:
    declared = {"agent", "web"}
    base_agents = textwrap.dedent(
        """\
        ```bash
        uv sync --locked --all-extras
        uv run --locked --all-extras mypy src/napos scripts
        QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto
        ```

        ```powershell
        $env:QT_QPA_PLATFORM = "offscreen"
        uv run --locked --all-extras pytest -n 4 --dist loadscope
        ```

        The local `mypy` hook runs `uv run --locked --all-extras mypy src/napos scripts` and requires `uv sync --locked --all-extras`.
        """
    )
    _assert_agents_md_extras_coverage(base_agents, declared)

    without_non_windows_pytest = base_agents.replace(
        "QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto\n",
        "",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_agents_md_extras_coverage(without_non_windows_pytest, declared)

    without_windows_pytest = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope\n",
        "",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_agents_md_extras_coverage(without_windows_pytest, declared)

    duplicate_non_windows_pytest = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
        "uv run --locked --all-extras pytest -n auto",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_agents_md_extras_coverage(duplicate_non_windows_pytest, declared)

    duplicate_windows_pytest = base_agents.replace(
        "QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto",
        "QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n 4 --dist loadscope",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_agents_md_extras_coverage(duplicate_windows_pytest, declared)

    without_sync = base_agents.replace("uv sync --locked --all-extras", "echo synced")
    with pytest.raises(AssertionError, match="sync"):
        _assert_agents_md_extras_coverage(without_sync, declared)

    without_mypy = base_agents.replace("uv run --locked --all-extras mypy src/napos scripts", "echo mypy")
    with pytest.raises(AssertionError, match="mypy"):
        _assert_agents_md_extras_coverage(without_mypy, declared)

    echoed_pytest = base_agents.replace(
        "uv run --locked --all-extras pytest -n auto",
        "uv run --locked --all-extras echo pytest -n auto",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_agents_md_extras_coverage(echoed_pytest, declared)

    echo_prefixed_non_windows_pytest = base_agents.replace(
        "QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto",
        "echo uv run --locked --all-extras pytest -n auto",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_agents_md_extras_coverage(echo_prefixed_non_windows_pytest, declared)

    echo_prefixed_windows_pytest = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
        "echo uv run --locked --all-extras pytest -n 4 --dist loadscope",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_agents_md_extras_coverage(echo_prefixed_windows_pytest, declared)

    commented_out_pytest = base_agents.replace(
        "QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto",
        "# QT_QPA_PLATFORM=offscreen uv run --locked --all-extras pytest -n auto",
    )
    with pytest.raises(AssertionError, match="pytest"):
        _assert_agents_md_extras_coverage(commented_out_pytest, declared)

    echo_prefixed_sync = base_agents.replace(
        "uv sync --locked --all-extras",
        "echo uv sync --locked --all-extras",
    )
    with pytest.raises(AssertionError, match="sync"):
        _assert_agents_md_extras_coverage(echo_prefixed_sync, declared)

    windows_missing_workers = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
        "uv run --locked --all-extras pytest --dist loadscope",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_agents_md_extras_coverage(windows_missing_workers, declared)

    windows_wrong_workers = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
        "uv run --locked --all-extras pytest -n auto --dist loadscope",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_agents_md_extras_coverage(windows_wrong_workers, declared)

    windows_missing_dist = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
        "uv run --locked --all-extras pytest -n 4",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_agents_md_extras_coverage(windows_missing_dist, declared)

    windows_overridden_workers = base_agents.replace(
        "uv run --locked --all-extras pytest -n 4 --dist loadscope",
        "uv run --locked --all-extras pytest -n 4 --dist loadscope -n auto",
    )
    with pytest.raises(AssertionError, match="platform-specific pytest"):
        _assert_agents_md_extras_coverage(windows_overridden_workers, declared)

    inline_partial_extra = base_agents.replace(
        "`uv run --locked --all-extras mypy src/napos scripts`",
        "`uv run --locked --extra agent mypy src/napos scripts`",
    )
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['web'\]"):
        _assert_agents_md_extras_coverage(inline_partial_extra, declared)

    without_local_ci_sync_only = base_agents.replace("uv sync --locked --all-extras\n", "", 1)
    assert "`uv sync --locked --all-extras`" in without_local_ci_sync_only
    with pytest.raises(AssertionError, match="sync"):
        _assert_agents_md_extras_coverage(without_local_ci_sync_only, declared)

    without_local_ci_mypy_only = base_agents.replace("uv run --locked --all-extras mypy src/napos scripts\n", "", 1)
    assert "`uv run --locked --all-extras mypy src/napos scripts`" in without_local_ci_mypy_only
    with pytest.raises(AssertionError, match="mypy"):
        _assert_agents_md_extras_coverage(without_local_ci_mypy_only, declared)

    sync_moved_out_of_local_ci_block = (
        base_agents.replace("uv sync --locked --all-extras\n", "", 1)
        + "\n```bash\nuv sync --locked --all-extras\n```\n"
    )
    with pytest.raises(AssertionError, match="local CI fenced code block"):
        _assert_agents_md_extras_coverage(sync_moved_out_of_local_ci_block, declared)


def _parse_pre_commit_hooks(pre_commit_text: str) -> list[dict[str, str]]:
    """Parse hook definitions (`id`, `entry`, etc.) from `.pre-commit-config.yaml`."""
    lines = pre_commit_text.splitlines()
    hooks: list[dict[str, str]] = []
    idx = 0
    n = len(lines)

    while idx < n:
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if not re.match(r"^hooks:\s*(?:#.*)?$", stripped):
            idx += 1
            continue

        hooks_indent = len(line) - len(line.lstrip(" "))
        idx += 1
        hook_indent: int | None = None
        current_hook: dict[str, str] | None = None

        while idx < n:
            hline = lines[idx]
            hstripped = hline.strip()
            if not hstripped or hstripped.startswith("#"):
                idx += 1
                continue
            hindent = len(hline) - len(hline.lstrip(" "))
            if hindent <= hooks_indent:
                break

            item_match = re.match(r"^\s*-\s+(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)$", hline)
            if item_match and (hook_indent is None or hindent == hook_indent):
                if current_hook is not None:
                    hooks.append(current_hook)
                hook_indent = hindent
                key = item_match.group("key")
                key_indent = item_match.start("key")
                raw_val = item_match.group("value").strip()
                idx += 1
                if raw_val and raw_val[0] in {"'", '"'}:
                    parsed_val, idx = _parse_yaml_quoted_scalar(raw_val, lines, idx, key_indent)
                else:
                    parsed_val = _parse_yaml_inline_scalar(raw_val)
                current_hook = {key: parsed_val}
                continue

            if current_hook is not None and hook_indent is not None and hindent > hook_indent:
                field_match = re.match(r"^\s*(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)$", hline)
                if field_match:
                    key = field_match.group("key")
                    key_indent = field_match.start("key")
                    raw_val = field_match.group("value").strip()
                    idx += 1
                    if raw_val and raw_val[0] in {"'", '"'}:
                        parsed_val, idx = _parse_yaml_quoted_scalar(raw_val, lines, idx, key_indent)
                    else:
                        parsed_val = _parse_yaml_inline_scalar(raw_val)
                    current_hook[key] = parsed_val
                    continue

            idx += 1

        if current_hook is not None:
            hooks.append(current_hook)

    return hooks


def _assert_pre_commit_extras_coverage(pre_commit_text: str, declared_extras: set[str]) -> None:
    """Assert that the `mypy` pre-commit hook invokes `uv ... mypy` with all declared extras."""
    hooks = _parse_pre_commit_hooks(pre_commit_text)
    mypy_hooks = [hook for hook in hooks if hook.get("id") == "mypy"]
    assert mypy_hooks, f"Expected a `mypy` hook (id: mypy) in .pre-commit-config.yaml, found hooks: {hooks}"

    for hook in mypy_hooks:
        entry = hook.get("entry", "").strip()
        assert entry and _uv_command_kind(entry) == "mypy", (
            f".pre-commit-config.yaml `mypy` hook must invoke `uv ... mypy`, got entry: {entry!r}"
        )
        missing = _missing_extras_from_uv_command(entry, declared_extras)
        assert not missing, (
            f".pre-commit-config.yaml `mypy` hook entry {entry!r} is missing declared optional extras: {missing} "
            "(pass `--all-extras` or every declared `--extra`)"
        )

    for hook in hooks:
        entry = hook.get("entry", "").strip()
        if entry and _is_uv_sync_mypy_or_pytest_command(entry):
            missing = _missing_extras_from_uv_command(entry, declared_extras)
            assert not missing, (
                f".pre-commit-config.yaml hook {hook.get('id')!r} entry {entry!r} is missing declared optional "
                f"extras: {missing} (pass `--all-extras` or every declared `--extra`)"
            )


def test_pre_commit_extras_guard_binds_to_mypy_hook_id() -> None:
    declared = {"agent", "web"}
    base_pre_commit = textwrap.dedent(
        """\
        repos:
          - repo: local
            hooks:
              - id: mypy
                name: mypy
                entry: uv run --locked --all-extras mypy src/napos scripts
                language: system
              - id: actionlint
                name: Lint GitHub Actions workflows
                entry: uv run --locked actionlint
                language: system
        """
    )
    _assert_pre_commit_extras_coverage(base_pre_commit, declared)

    mypy_without_uv_masked_by_sync = textwrap.dedent(
        """\
        repos:
          - repo: local
            hooks:
              - id: mypy
                name: mypy
                entry: mypy src/napos scripts
                language: system
              - id: sync-env
                name: Sync uv environment
                entry: uv sync --locked --all-extras
                language: system
        """
    )
    with pytest.raises(AssertionError, match=r"`mypy` hook must invoke `uv \.\.\. mypy`"):
        _assert_pre_commit_extras_coverage(mypy_without_uv_masked_by_sync, declared)

    mypy_missing_extra_masked_by_sync = textwrap.dedent(
        """\
        repos:
          - repo: local
            hooks:
              - id: mypy
                name: mypy
                entry: uv run --locked --extra agent mypy src/napos scripts
                language: system
              - id: sync-env
                name: Sync uv environment
                entry: uv sync --locked --all-extras
                language: system
        """
    )
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['web'\]"):
        _assert_pre_commit_extras_coverage(mypy_missing_extra_masked_by_sync, declared)

    mypy_running_sync_instead = textwrap.dedent(
        """\
        repos:
          - repo: local
            hooks:
              - id: mypy
                name: mypy
                entry: uv sync --locked --all-extras
                language: system
        """
    )
    with pytest.raises(AssertionError, match=r"`mypy` hook must invoke `uv \.\.\. mypy`"):
        _assert_pre_commit_extras_coverage(mypy_running_sync_instead, declared)

    missing_mypy_hook_with_sync = textwrap.dedent(
        """\
        repos:
          - repo: local
            hooks:
              - id: sync-env
                name: Sync uv environment
                entry: uv sync --locked --all-extras
                language: system
        """
    )
    with pytest.raises(AssertionError, match=r"Expected a `mypy` hook"):
        _assert_pre_commit_extras_coverage(missing_mypy_hook_with_sync, declared)

    extra_pytest_hook_missing_extra = base_pre_commit + textwrap.indent(
        textwrap.dedent(
            """\
            - id: pytest-quick
              name: pytest
              entry: uv run --locked --extra agent pytest -q
              language: system
            """
        ),
        "      ",
    )
    with pytest.raises(AssertionError, match=r"missing declared optional extras: \['web'\]"):
        _assert_pre_commit_extras_coverage(extra_pytest_hook_missing_extra, declared)

    reordered_quoted_entry = textwrap.dedent(
        """\
        repos:
          - repo: local
            hooks:
              - entry: "uv run --locked --all-extras mypy src/napos scripts"
                id: mypy
                language: system
        """
    )
    _assert_pre_commit_extras_coverage(reordered_quoted_entry, declared)


def test_ci_pre_commit_and_agents_md_cover_all_declared_extras() -> None:
    declared_extras = _declared_optional_extras()

    _assert_ci_workflow_extras_coverage(CI_WORKFLOW.read_text(encoding="utf-8"), declared_extras)
    _assert_pre_commit_extras_coverage(PRE_COMMIT_CONFIG.read_text(encoding="utf-8"), declared_extras)
    _assert_agents_md_extras_coverage(AGENTS_MD.read_text(encoding="utf-8"), declared_extras)


def test_install_windows_excludes_paths_from_windows_defender() -> None:
    jobs = _parse_workflow_jobs(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert "install-windows" in jobs, "Expected job 'install-windows' in .github/workflows/ci.yml"
    steps = _iter_step_blocks(jobs["install-windows"])

    defender_idx: int | None = None
    defender_text = ""
    download_idx: int | None = None
    verify_idx: int | None = None
    verify_text = ""
    upload_idx: int | None = None
    upload_text = ""

    for idx, step in enumerate(steps):
        text = _step_text(step)
        if "Add-MpPreference" in text:
            defender_idx = idx
            defender_text = text
        if "actions/download-artifact@" in text:
            download_idx = idx
        if "verify-windows.ps1" in text:
            verify_idx = idx
            verify_text = text
        if "actions/upload-artifact@" in text:
            upload_idx = idx
            upload_text = text

    assert defender_idx is not None, "install-windows is missing a Windows Defender exclusion step"
    assert download_idx is not None, "install-windows is missing an actions/download-artifact step"
    assert verify_idx is not None, "install-windows is missing a verify-windows.ps1 step"
    assert upload_idx is not None, "install-windows is missing a setup-log upload step"
    assert defender_idx < download_idx < verify_idx < upload_idx, (
        "install-windows must exclude paths from Windows Defender before downloading artifacts, running "
        f"verify-windows.ps1, and uploading logs (defender={defender_idx}, download={download_idx}, "
        f"verify={verify_idx}, upload={upload_idx})"
    )
    assert "shell: pwsh" in defender_text
    assert "Add-MpPreference -ExclusionPath" in defender_text
    for expected_path in (
        "$env:GITHUB_WORKSPACE",
        "$env:RUNNER_TEMP",
        "$env:TEMP",
        "$env:TMP",
        r"$env:LOCALAPPDATA\Programs\Not Another POS",
        r"$env:LOCALAPPDATA\napos",
    ):
        assert expected_path in defender_text, (
            f"Expected install-windows Defender exclusions to include {expected_path!r}"
        )
    assert '-LogDir (Join-Path $env:RUNNER_TEMP "napos-setup-logs")' in verify_text
    assert "if: always()" in upload_text
    assert "name: install-windows-setup-logs" in upload_text
    assert "path: ${{ runner.temp }}/napos-setup-logs" in upload_text
    assert "retention-days: 7" in upload_text
    assert "compression-level: 0" in upload_text


def test_verify_windows_waits_for_locks_retries_exit_7_and_dumps_diagnostics() -> None:
    script = VERIFY_WINDOWS_PS1.read_text(encoding="utf-8")

    # Wait-FileUnlocked matches Inno Setup's read-write share check on both runtime binaries
    # and emits holder/process diagnostics before throwing on timeout.
    assert "function Wait-FileUnlocked" in script
    assert "[System.IO.FileAccess]::ReadWrite" in script
    assert "[System.IO.FileShare]::ReadWrite" in script
    assert r'"$app\napos-runtime\python.exe"' in script
    assert r'"$app\napos-runtime\pythonw.exe"' in script

    # Separate Inno /LOG=<file> capture for every setup/uninstall invocation, routed through
    # Write-DiagnosticLine (Information stream) so return-value assignment never swallows diagnostics.
    assert "function Write-DiagnosticLine" in script
    assert "Write-Information -MessageData $Message -InformationAction Continue" in script
    assert "function Write-InnoLog" in script
    assert "function Write-SetupRefusalDiagnostic" in script
    assert 'DllImport("rstrtmgr.dll"' in script
    assert "RmStartSession" in script
    assert "RmRegisterResources" in script
    assert "RmGetList" in script
    assert "Get-CimInstance -ClassName Win32_Process" in script
    for expected_log_name in (
        '"setup-initial.log"',
        '"unins-while-running.log"',
        '"setup-while-running.log"',
        '"$LogPrefix-attempt-$attempt.log"',
        '"setup-repeat-no-kiosk"',
        '"setup-repeat-kiosk"',
        '"unins-final.log"',
    ):
        assert expected_log_name in script, (
            f"Expected separate Inno log identifier {expected_log_name} in verify-windows.ps1"
        )
    # 5 /LOG= templates: 1 inside Invoke-SetupWithRetry (shared by both repeat installs) + 4 direct calls
    # (initial install, while-running uninstall, while-running setup, final uninstall).
    assert script.count('/LOG=`"') == 5, "Expected /LOG= on every setup and uninstaller invocation"

    # Dot-source guard keeps helper functions testable without running the installer.
    assert "if ($MyInvocation.InvocationName -ne '.')" in script

    # Invoke-SetupWithRetry logs holder/process diagnostics + Inno log on refusal, defaults to
    # one bounded retry (MaxAttempts = 2), and gates retry on absence of active till/supervisor processes.
    assert "function Get-ActiveTillProcess" in script
    assert "return ,$active" not in script, (
        "Get-ActiveTillProcess must emit flattened process objects so @(Get-ActiveTillProcess ...) is not double-wrapped"
    )
    assert "function Test-CanRetrySetupExit7" in script
    assert "function Invoke-SetupWithRetry" in script
    assert "[int]$MaxAttempts = 2" in script
    assert "[int]$MaxAttempts = 3" not in script
    assert not re.search(r"\$null\s*=\s*Invoke-SetupWithRetry", script), (
        "verify-windows.ps1 must not discard Invoke-SetupWithRetry output with `$null =`"
    )
    assert 'Invoke-SetupWithRetry -FilePath $setupFile -ArgumentList ($quiet + "/MERGETASKS=!kiosk")' in script
    assert 'Invoke-SetupWithRetry -FilePath $setupFile -ArgumentList ($quiet + "/TASKS=kiosk")' in script
    retry_match = re.search(
        r"function Invoke-SetupWithRetry\s*\{(?P<body>.*?)^\}",
        script,
        re.MULTILINE | re.DOTALL,
    )
    assert retry_match is not None, "Could not locate Invoke-SetupWithRetry in verify-windows.ps1"
    retry_body = retry_match.group("body")
    assert "return $proc" not in retry_body, (
        "Invoke-SetupWithRetry should return without emitting a Process object to the pipeline"
    )
    assert "Write-SetupRefusalDiagnostic" in retry_body
    assert "-LogPath $logPath" in retry_body
    assert "Test-CanRetrySetupExit7" in retry_body
    assert retry_body.index("Write-SetupRefusalDiagnostic") < retry_body.index("Test-CanRetrySetupExit7")
    assert "if ($retryDecision.CanRetry)" in retry_body

    can_retry_match = re.search(
        r"function Test-CanRetrySetupExit7\s*\{(?P<body>.*?)^\}",
        script,
        re.MULTILINE | re.DOTALL,
    )
    assert can_retry_match is not None, "Could not locate Test-CanRetrySetupExit7 in verify-windows.ps1"
    can_retry_body = can_retry_match.group("body")
    assert "if ($ExitCode -ne 7)" in can_retry_body
    assert "if ($Attempt -ge $MaxAttempts)" in can_retry_body
    assert "Get-ActiveTillProcess" in can_retry_body
    assert "if ($activeProcesses.Count -gt 0)" in can_retry_body

    wait_lock_match = re.search(
        r"function Wait-FileUnlocked\s*\{(?P<body>.*?)^\}",
        script,
        re.MULTILINE | re.DOTALL,
    )
    assert wait_lock_match is not None, "Could not locate Wait-FileUnlocked in verify-windows.ps1"
    assert "Write-SetupRefusalDiagnostic" in wait_lock_match.group("body")

    assert re.search(
        r'Wait-FileUnlocked\s+-Path\s+\$runtimeBinaries\s+\$finalUninsLog\s*=.*?Start-Process\s+-FilePath\s+"\$app\\unins000\.exe"',
        script,
        re.DOTALL,
    ), "Expected Wait-FileUnlocked before final unins000.exe"

    # Active-till refusal check must remain direct (no retry helper), and no-kiosk/re-enable/data assertions must remain.
    assert (
        '$again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/LOG=`"$runningSetupLog`"")'
        in script
    )
    assert (
        'if (Test-Path $startup) { throw "Setting up again without the kiosk task left the Startup shortcut." }'
        in script
    )
    assert 'if (-not (Test-Path $startup)) { throw "Ticking the kiosk task again made no Startup shortcut." }' in script
    assert 'if (-not (Test-Path "$data\\till.db")) { throw "Uninstalling removed the till\'s data." }' in script

    # Write-TillDiagnostic captures UI Automation dialog text, process state, and log tails
    # using PSScriptAnalyzer-safe cmdlets and non-empty catch blocks.
    assert "function Write-TillDiagnostic" in script
    assert "UIAutomationClient" in script
    assert "AutomationElement]::FromHandle" in script
    assert 'Join-Path $DataDir "logs"' in script
    assert r'Join-Path $env:LOCALAPPDATA "napos\logs"' in script
    assert "Write-Host" not in script, "verify-windows.ps1 must not use Write-Host (PSScriptAnalyzer)"
    assert not re.search(r"\bcatch(?:\s*\[[^\]]+\])?\s*\{\s*\}", script), (
        "verify-windows.ps1 must not contain empty catch blocks (PSScriptAnalyzer)"
    )

    # Every throw in Wait-ChildTillWindow must dump diagnostics first.
    match = re.search(r"function Wait-ChildTillWindow\s*\{(?P<body>.*?)^\}", script, re.MULTILINE | re.DOTALL)
    assert match is not None, "Could not locate Wait-ChildTillWindow in verify-windows.ps1"
    wait_lines = match.group("body").splitlines()
    throw_indices = [idx for idx, line in enumerate(wait_lines) if re.search(r"\bthrow\b", line)]
    assert len(throw_indices) == 6, f"Expected 6 throw sites in Wait-ChildTillWindow, found {len(throw_indices)}"
    for idx in throw_indices:
        preceding = "\n".join(wait_lines[max(0, idx - 3) : idx])
        assert "Write-TillDiagnostic" in preceding, (
            f"Expected Write-TillDiagnostic before throw on Wait-ChildTillWindow line {idx + 1}: {wait_lines[idx]!r}"
        )


PWSH = shutil.which("pwsh")


def _run_pwsh_verify_windows_test(
    tmp_path: Path, body: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    if PWSH is None:
        if sys.platform == "win32":
            pytest.fail("pwsh must be available on Windows to run verify-windows.ps1 behavioral tests")
        pytest.skip("pwsh is not available on this platform")

    log_dir = tmp_path / "setup-logs"
    log_dir.mkdir()
    wait_file = tmp_path / "pythonw.exe"
    wait_file.write_bytes(b"stub")
    result_file = tmp_path / "result.json"
    script_file = tmp_path / "test_harness.ps1"
    script_file.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "$PSNativeCommandUseErrorActionPreference = $true\n"
        ". $env:VERIFY_WINDOWS_PS1\n" + textwrap.dedent(body),
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "VERIFY_WINDOWS_PS1": str(VERIFY_WINDOWS_PS1),
        "TEST_LOG_DIR": str(log_dir),
        "TEST_WAIT_FILE": str(wait_file),
        "TEST_RESULT_JSON": str(result_file),
    }
    proc = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-File", str(script_file)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, (
        f"pwsh harness failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    payload = json.loads(result_file.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return proc, payload


def test_verify_windows_retry_stops_after_second_exit_7_and_retains_diagnostics(tmp_path: Path) -> None:
    proc, result = _run_pwsh_verify_windows_test(
        tmp_path,
        """\
        function Get-CimInstance {
            param([string]$ClassName, [string]$Filter = "")
            return @(
                [pscustomobject]@{
                    ProcessId      = 201
                    ParentProcessId = 4
                    Name           = "MsMpEng.exe"
                    ExecutablePath = "C:\\ProgramData\\Microsoft\\Windows Defender\\MsMpEng.exe"
                    CommandLine    = ""
                }
            )
        }
        $script:attempts = 0
        $threw = $false
        $errorMessage = ""
        try {
            Invoke-SetupWithRetry `
                -FilePath "stub-setup.exe" `
                -ArgumentList @("/VERYSILENT", "/MERGETASKS=!kiosk") `
                -WaitPaths @($env:TEST_WAIT_FILE) `
                -Context "Setting up again" `
                -LogDir $env:TEST_LOG_DIR `
                -LogPrefix "setup-repeat-no-kiosk" `
                -RetryDelaySeconds 0 `
                -AppDir "C:\\Users\\ci\\AppData\\Local\\Programs\\Not Another POS" `
                -DataDir "C:\\Users\\ci\\AppData\\Local\\napos\\till" `
                -StartSetup {
                    param($filePath, $attemptArgs, $logPath, $attempt)
                    $script:attempts++
                    Set-Content -LiteralPath $logPath -Value "PrepareToInstall refused attempt $attempt"
                    return [pscustomobject]@{ ExitCode = 7 }
                }
        }
        catch {
            $threw = $true
            $errorMessage = $_.Exception.Message
        }
        [pscustomobject]@{
            attempts     = $script:attempts
            threw        = $threw
            errorMessage = $errorMessage
        } | ConvertTo-Json | Set-Content -LiteralPath $env:TEST_RESULT_JSON -Encoding utf8
        """,
    )

    assert result["threw"] is True
    assert result["attempts"] == 2
    assert "attempt 2/2" in str(result["errorMessage"])

    log_dir = tmp_path / "setup-logs"
    attempt_1_log = log_dir / "setup-repeat-no-kiosk-attempt-1.log"
    attempt_2_log = log_dir / "setup-repeat-no-kiosk-attempt-2.log"
    attempt_3_log = log_dir / "setup-repeat-no-kiosk-attempt-3.log"
    assert attempt_1_log.is_file()
    assert attempt_2_log.is_file()
    assert not attempt_3_log.exists()
    assert "PrepareToInstall refused attempt 1" in attempt_1_log.read_text(encoding="utf-8")
    assert "PrepareToInstall refused attempt 2" in attempt_2_log.read_text(encoding="utf-8")

    assert "diag: setup refusal: Setting up again exited with 7 (attempt 1/2)" in proc.stdout
    assert "diag: setup refusal: Setting up again exited with 7 (attempt 2/2)" in proc.stdout
    assert "PrepareToInstall refused attempt 1" in proc.stdout
    assert "PrepareToInstall refused attempt 2" in proc.stdout


def test_verify_windows_active_till_denial_is_not_retried(tmp_path: Path) -> None:
    proc, result = _run_pwsh_verify_windows_test(
        tmp_path,
        """\
        function Get-CimInstance {
            param([string]$ClassName, [string]$Filter = "")
            return @(
                [pscustomobject]@{
                    ProcessId       = 4242
                    ParentProcessId = 100
                    Name            = "pythonw.exe"
                    ExecutablePath  = "C:\\Users\\ci\\AppData\\Local\\Programs\\Not Another POS\\napos-runtime\\pythonw.exe"
                    CommandLine     = '"C:\\Users\\ci\\AppData\\Local\\Programs\\Not Another POS\\napos-runtime\\pythonw.exe" -I -m napos'
                }
            )
        }
        $script:attempts = 0
        $threw = $false
        $errorMessage = ""
        try {
            Invoke-SetupWithRetry `
                -FilePath "stub-setup.exe" `
                -ArgumentList @("/VERYSILENT", "/MERGETASKS=!kiosk") `
                -WaitPaths @($env:TEST_WAIT_FILE) `
                -Context "Setting up again" `
                -LogDir $env:TEST_LOG_DIR `
                -LogPrefix "setup-repeat-no-kiosk" `
                -RetryDelaySeconds 0 `
                -AppDir "C:\\Users\\ci\\AppData\\Local\\Programs\\Not Another POS" `
                -DataDir "C:\\Users\\ci\\AppData\\Local\\napos\\till" `
                -StartSetup {
                    param($filePath, $attemptArgs, $logPath, $attempt)
                    $script:attempts++
                    Set-Content -LiteralPath $logPath -Value "Not Another POS is running. Close it, then run setup again."
                    return [pscustomobject]@{ ExitCode = 7 }
                }
        }
        catch {
            $threw = $true
            $errorMessage = $_.Exception.Message
        }
        [pscustomobject]@{
            attempts     = $script:attempts
            threw        = $threw
            errorMessage = $errorMessage
        } | ConvertTo-Json | Set-Content -LiteralPath $env:TEST_RESULT_JSON -Encoding utf8
        """,
    )

    assert result["threw"] is True
    assert result["attempts"] == 1
    assert "pid=4242" in str(result["errorMessage"])

    log_dir = tmp_path / "setup-logs"
    attempt_1_log = log_dir / "setup-repeat-no-kiosk-attempt-1.log"
    attempt_2_log = log_dir / "setup-repeat-no-kiosk-attempt-2.log"
    assert attempt_1_log.is_file()
    assert not attempt_2_log.exists()
    assert "Not Another POS is running." in attempt_1_log.read_text(encoding="utf-8")

    assert "diag: setup refusal: Setting up again exited with 7 (attempt 1/2)" in proc.stdout
    assert "Not Another POS is running." in proc.stdout
    assert "pid=4242" in proc.stdout


def test_verify_windows_test_can_retry_default_path_process_enumerator(tmp_path: Path) -> None:
    _, result = _run_pwsh_verify_windows_test(
        tmp_path,
        """\
        $appDir = "C:\\Users\\ci\\AppData\\Local\\Programs\\Not Another POS"
        $script:cimMode = "empty"
        function Get-CimInstance {
            param([string]$ClassName, [string]$Filter = "")
            switch ($script:cimMode) {
                "empty" {
                    return @()
                }
                "unrelated" {
                    return @(
                        [pscustomobject]@{ ProcessId = 201; Name = "MsMpEng.exe"; ExecutablePath = "C:\\ProgramData\\Microsoft\\Windows Defender\\MsMpEng.exe"; CommandLine = "" },
                        [pscustomobject]@{ ProcessId = 202; Name = "python.exe"; ExecutablePath = "C:\\Python315\\python.exe"; CommandLine = "python.exe -m pytest" },
                        [pscustomobject]@{ ProcessId = 203; Name = "unins000.exe"; ExecutablePath = "$appDir\\unins000.exe"; CommandLine = "`"$appDir\\unins000.exe`" /VERYSILENT" }
                    )
                }
                "one" {
                    return @(
                        [pscustomobject]@{ ProcessId = 201; Name = "MsMpEng.exe"; ExecutablePath = "C:\\ProgramData\\Microsoft\\Windows Defender\\MsMpEng.exe"; CommandLine = "" },
                        [pscustomobject]@{ ProcessId = 4242; Name = "pythonw.exe"; ExecutablePath = "$appDir\\napos-runtime\\pythonw.exe"; CommandLine = "`"$appDir\\napos-runtime\\pythonw.exe`" -I -m napos" }
                    )
                }
                "multiple" {
                    return @(
                        [pscustomobject]@{ ProcessId = 201; Name = "MsMpEng.exe"; ExecutablePath = "C:\\ProgramData\\Microsoft\\Windows Defender\\MsMpEng.exe"; CommandLine = "" },
                        [pscustomobject]@{ ProcessId = 4101; Name = "pythonw.exe"; ExecutablePath = "$appDir\\napos-runtime\\pythonw.exe"; CommandLine = "`"$appDir\\napos-runtime\\pythonw.exe`" -I `"$appDir\\napos-kiosk-watch.pyw`"" },
                        [pscustomobject]@{ ProcessId = 4102; Name = "pythonw.exe"; ExecutablePath = "$appDir\\napos-runtime\\pythonw.exe"; CommandLine = "`"$appDir\\napos-runtime\\pythonw.exe`" -I -m napos" }
                    )
                }
                "query_failure" {
                    throw "WMI Win32_Process query failed"
                }
                "absent" {
                    throw [System.Management.Automation.CommandNotFoundException]::new("The term 'Get-CimInstance' is not recognized.")
                }
            }
        }

        $cases = [ordered]@{}
        foreach ($mode in @("empty", "unrelated", "one", "multiple", "query_failure", "absent")) {
            $script:cimMode = $mode
            $decision = Test-CanRetrySetupExit7 -ExitCode 7 -Attempt 1 -MaxAttempts 2 -AppDir $appDir
            $activeList = @($decision.ActiveProcesses)
            $cases[$mode] = [pscustomobject]@{
                canRetry    = $decision.CanRetry
                activeCount = $activeList.Count
                pids        = @($activeList | ForEach-Object { $_.ProcessId })
                reason      = $decision.Reason
            }
        }
        $cases | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $env:TEST_RESULT_JSON -Encoding utf8
        """,
    )

    assert result["empty"]["canRetry"] is True
    assert result["empty"]["activeCount"] == 0
    assert result["empty"]["pids"] == []

    assert result["unrelated"]["canRetry"] is True
    assert result["unrelated"]["activeCount"] == 0
    assert result["unrelated"]["pids"] == []

    assert result["one"]["canRetry"] is False
    assert result["one"]["activeCount"] == 1
    assert result["one"]["pids"] == [4242]
    assert "pid=4242 name=pythonw.exe" in result["one"]["reason"]

    assert result["multiple"]["canRetry"] is False
    assert result["multiple"]["activeCount"] == 2
    assert result["multiple"]["pids"] == [4101, 4102]
    assert "pid=4101 name=pythonw.exe, pid=4102 name=pythonw.exe" in result["multiple"]["reason"]

    assert result["query_failure"]["canRetry"] is False
    assert result["query_failure"]["activeCount"] == 0
    assert "Cannot verify absence of active till/supervisor processes" in result["query_failure"]["reason"]
    assert "WMI Win32_Process query failed" in result["query_failure"]["reason"]

    assert result["absent"]["canRetry"] is False
    assert result["absent"]["activeCount"] == 0
    assert "Cannot verify absence of active till/supervisor processes" in result["absent"]["reason"]
    assert "Get-CimInstance" in result["absent"]["reason"]


def test_verify_windows_get_active_till_process_filters_processes(tmp_path: Path) -> None:
    _, result = _run_pwsh_verify_windows_test(
        tmp_path,
        """\
        $appDir = "C:\\Users\\ci\\AppData\\Local\\Programs\\Not Another POS"
        $emptyFound = @(Get-ActiveTillProcess -AppDir $appDir -ProcessEnumerator { @() })
        $singleFound = @(
            Get-ActiveTillProcess -AppDir $appDir -ProcessEnumerator {
                @(
                    [pscustomobject]@{ ProcessId = 101; Name = "napos.exe"; ExecutablePath = "$appDir\\napos.exe"; CommandLine = "$appDir\\napos.exe" }
                )
            }
        )
        $found = @(
            Get-ActiveTillProcess -AppDir $appDir -ProcessEnumerator {
                @(
                    [pscustomobject]@{ ProcessId = 101; Name = "napos.exe"; ExecutablePath = "$appDir\\napos.exe"; CommandLine = "$appDir\\napos.exe" },
                    [pscustomobject]@{ ProcessId = 102; Name = "pythonw.exe"; ExecutablePath = "C:\\Other\\pythonw.exe"; CommandLine = "pythonw.exe -I `"$appDir\\napos-kiosk-watch.pyw`"" },
                    [pscustomobject]@{ ProcessId = 103; Name = "pythonw.exe"; ExecutablePath = "$appDir\\napos-runtime\\pythonw.exe"; CommandLine = "`"$appDir\\napos-runtime\\pythonw.exe`"" },
                    [pscustomobject]@{ ProcessId = 104; Name = "python.exe"; ExecutablePath = "C:\\Other\\python.exe"; CommandLine = "python.exe -I -m napos --trial C:\\data" },
                    [pscustomobject]@{ ProcessId = 201; Name = "MsMpEng.exe"; ExecutablePath = "C:\\ProgramData\\Microsoft\\Windows Defender\\MsMpEng.exe"; CommandLine = "" },
                    [pscustomobject]@{ ProcessId = 202; Name = "python.exe"; ExecutablePath = "C:\\Python315\\python.exe"; CommandLine = "python.exe -m pytest" },
                    [pscustomobject]@{ ProcessId = 203; Name = "unins000.exe"; ExecutablePath = "$appDir\\unins000.exe"; CommandLine = "`"$appDir\\unins000.exe`" /VERYSILENT" }
                )
            }
        )
        [pscustomobject]@{
            emptyCount      = $emptyFound.Count
            singleCount     = $singleFound.Count
            singleIsNested  = ($singleFound.Count -gt 0 -and $singleFound[0] -is [System.Array])
            multiCount      = $found.Count
            multiIsNested   = ($found.Count -gt 0 -and $found[0] -is [System.Array])
            pids            = @($found | ForEach-Object { $_.ProcessId })
        } | ConvertTo-Json | Set-Content -LiteralPath $env:TEST_RESULT_JSON -Encoding utf8
        """,
    )

    assert result["emptyCount"] == 0
    assert result["singleCount"] == 1
    assert result["singleIsNested"] is False
    assert result["multiCount"] == 4
    assert result["multiIsNested"] is False
    assert result["pids"] == [101, 102, 103, 104]


def test_install_rpm_job_keeps_bounded_timeout_unconditional_verification_and_ci_gate() -> None:
    workflow_text = CI_WORKFLOW.read_text(encoding="utf-8")
    jobs = _parse_workflow_jobs(workflow_text)
    assert "install-rpm" in jobs, "Expected `install-rpm` job in .github/workflows/ci.yml"
    rpm_lines = jobs["install-rpm"]

    timeout_matches = [
        int(match.group("minutes"))
        for line in rpm_lines
        if (match := re.match(r"^\s*timeout-minutes:\s*(?P<minutes>\d+)\s*(?:#.*)?$", line))
    ]
    assert timeout_matches == [10], (
        f"Expected `install-rpm` to keep its 10-minute timeout bound without blanket increase, got: {timeout_matches}"
    )
    assert not any(re.match(r"^\s*if:", line) for line in rpm_lines), (
        "`install-rpm` must not declare conditional skip rules"
    )
    assert not any(re.match(r"^\s*continue-on-error:\s*true\s*(?:#.*)?$", line) for line in rpm_lines), (
        "`install-rpm` must not ignore failures via continue-on-error"
    )

    steps = _iter_step_blocks(rpm_lines)
    checksum_idx: int | None = None
    install_idx: int | None = None
    verify_idx: int | None = None

    for idx, step in enumerate(steps):
        text = _step_text(step)
        if "Verify SHA-256 checksums" in text:
            checksum_idx = idx
            assert 'test "$actual" = "$(cat SHA256SUMS)"' in text
        elif "Install the package" in text:
            install_idx = idx
            assert "sh packaging/ci/install-rpm.sh" in text
            assert "--setopt=install_weak_deps=False" in text
            assert "./download/*.rpm" in text
        elif "Verify the installed till" in text:
            verify_idx = idx
            assert "sh packaging/ci/verify-linux.sh fedora" in text

    assert checksum_idx is not None and install_idx is not None and verify_idx is not None
    assert checksum_idx < install_idx < verify_idx, (
        f"`install-rpm` must run checksum -> install -> verify in order "
        f"(checksum={checksum_idx}, install={install_idx}, verify={verify_idx})"
    )

    gate_needs = set(_parse_job_needs(jobs["ci-gate"]))
    assert "install-rpm" in gate_needs, "`install-rpm` must remain required by `ci-gate`"
    attest_rpm_needs = set(_parse_job_needs(jobs["attest-rpm"]))
    assert "install-rpm" in attest_rpm_needs, "`install-rpm` must remain required by `attest-rpm`"

    verify_linux = VERIFY_LINUX_SCRIPT.read_text(encoding="utf-8")
    assert 'fedora) sh "$here/install-rpm.sh" xorg-x11-server-Xvfb xorg-x11-xauth xdotool ;;' in verify_linux


def test_install_rpm_script_configures_dnf5_progress_bounds_and_preserves_gpg_checks() -> None:
    script_text = INSTALL_RPM_SCRIPT.read_text(encoding="utf-8")
    for required_token in (
        "--downloadonly",
        "--cacheonly",
        "--refresh",
        "--setopt=timeout=$dnf_timeout",
        "--setopt=minrate=$dnf_minrate",
        "--setopt=retries=$dnf_retries",
        "--setopt=max_downloads_per_mirror=$dnf_max_per_mirror",
        "--setopt=max_parallel_downloads=$parallel",
        "--setopt=fastestmirror=1",
        "--setopt=ip_resolve=4",
        "max_download_attempts=2",
    ):
        assert required_token in script_text, f"Missing {required_token!r} in {INSTALL_RPM_SCRIPT}"

    for forbidden_token in ("--no-gpgchecks", "--nogpgcheck", "gpgcheck=0", "pkg_gpgcheck=0"):
        assert forbidden_token not in script_text, f"Forbidden GPG-weakening option {forbidden_token!r} in script"


def _write_stub_dnf(tmp_path: Path, body: str) -> tuple[Path, Path]:
    """Create an executable stub `dnf` script that logs each invocation's argv."""
    calls_file = tmp_path / "dnf-calls.log"
    stub_path = tmp_path / "stub-dnf"
    stub_path.write_text(
        f'#!/bin/sh\nset -eu\nprintf "%s\\n" "$*" >> "{calls_file}"\n{body}\n',
        encoding="utf-8",
    )
    stub_path.chmod(0o755)
    return stub_path, calls_file


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and GNU timeout helper")
def test_install_rpm_script_clean_first_attempt_succeeds(tmp_path: Path) -> None:
    stub_dnf, calls_file = _write_stub_dnf(tmp_path, "echo 'Complete!'\nexit 0")
    proc = subprocess.run(
        ["sh", str(INSTALL_RPM_SCRIPT), "--setopt=install_weak_deps=False", "findutils", "./download/pkg.rpm"],
        text=True,
        capture_output=True,
        env={**os.environ, "NAPOS_DNF_BIN": str(stub_dnf), "NAPOS_DNF_DOWNLOAD_TIMEOUT": "10"},
        check=False,
    )
    assert proc.returncode == 0, f"Expected success, got {proc.returncode}: stderr={proc.stderr!r}"
    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2, f"Expected 1 download call + 1 cacheonly install call, got: {calls}"
    assert "--downloadonly" in calls[0]
    assert "--refresh" not in calls[0]
    assert "--setopt=max_parallel_downloads=3" in calls[0]
    assert "--setopt=timeout=15" in calls[0]
    assert "--setopt=minrate=16384" in calls[0]
    assert "--setopt=retries=4" in calls[0]
    assert "--setopt=max_downloads_per_mirror=1" in calls[0]
    assert "--setopt=fastestmirror=1" in calls[0]
    assert "--setopt=ip_resolve=4" in calls[0]
    assert "--cacheonly" in calls[1]
    assert "./download/pkg.rpm" in calls[1]
    assert "[install-rpm] status=ok" in proc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and GNU timeout helper")
def test_install_rpm_script_retries_once_on_transient_http_500_mirror_error(tmp_path: Path) -> None:
    state_file = tmp_path / "attempt.count"
    stub_dnf, calls_file = _write_stub_dnf(
        tmp_path,
        textwrap.dedent(
            f"""\
            count=0
            if [ -f "{state_file}" ]; then
                count=$(cat "{state_file}")
            fi
            count=$((count + 1))
            printf '%s\\n' "$count" > "{state_file}"
            if [ "$count" -eq 1 ]; then
                echo "[57/59] libgpg-error-1.51-1.fc45.x86_64 100%"
                echo ">>> Status code: 500 for https://mirror.fcix.net/fedora/fontconfig.rpm" >&2
                exit 1
            fi
            echo "Complete!"
            exit 0
            """
        ),
    )
    proc = subprocess.run(
        ["sh", str(INSTALL_RPM_SCRIPT), "fontconfig"],
        text=True,
        capture_output=True,
        env={**os.environ, "NAPOS_DNF_BIN": str(stub_dnf), "NAPOS_DNF_DOWNLOAD_TIMEOUT": "10"},
        check=False,
    )
    assert proc.returncode == 0, f"Expected retry recovery, got {proc.returncode}: stderr={proc.stderr!r}"
    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 3, f"Expected 2 download calls + 1 cacheonly install call, got: {calls}"
    assert "--downloadonly" in calls[0] and "--setopt=max_parallel_downloads=3" in calls[0]
    assert "--downloadonly" in calls[1] and "--refresh" in calls[1] and "--setopt=max_parallel_downloads=1" in calls[1]
    assert "--cacheonly" in calls[2]
    assert "classification=transient-download" in proc.stderr
    assert "[install-rpm] status=ok" in proc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and GNU timeout helper")
def test_install_rpm_script_bounds_download_stall_to_two_attempts_no_third_retry(tmp_path: Path) -> None:
    stub_dnf, calls_file = _write_stub_dnf(tmp_path, "echo '[58/59] waiting on mirror.fcix.net'\nsleep 5\nexit 0")
    proc = subprocess.run(
        ["sh", str(INSTALL_RPM_SCRIPT), "fontconfig"],
        text=True,
        capture_output=True,
        env={**os.environ, "NAPOS_DNF_BIN": str(stub_dnf), "NAPOS_DNF_DOWNLOAD_TIMEOUT": "1"},
        check=False,
    )
    assert proc.returncode == 124, f"Expected timeout exit 124, got {proc.returncode}: stderr={proc.stderr!r}"
    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2, f"Expected strictly 2 download attempts (no 3rd blind retry), got {len(calls)}: {calls}"
    assert all("--downloadonly" in call for call in calls)
    assert not any("--cacheonly" in call for call in calls)
    assert "classification=transient-download-stall" in proc.stderr
    assert "aborting (no further retries)" in proc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and GNU timeout helper")
@pytest.mark.parametrize(
    ("error_output", "expected_classification"),
    [
        ('OpenPGP check for package "fontconfig" failed: bad signature', "checksum-or-signature"),
        ("Checksum mismatch for package fontconfig-2.18.4-1.fc45.x86_64.rpm", "checksum-or-signature"),
        ("Problem: conflicting requests - nothing provides libmissing.so.1", "package-or-dependency"),
        ("Unexpected internal dnf5 state error", "unclassified-download-error"),
    ],
)
def test_install_rpm_script_never_retries_non_transient_download_failures(
    tmp_path: Path,
    error_output: str,
    expected_classification: str,
) -> None:
    stub_dnf, calls_file = _write_stub_dnf(tmp_path, f"echo {shlex.quote(error_output)} >&2\nexit 1")
    proc = subprocess.run(
        ["sh", str(INSTALL_RPM_SCRIPT), "fontconfig"],
        text=True,
        capture_output=True,
        env={**os.environ, "NAPOS_DNF_BIN": str(stub_dnf), "NAPOS_DNF_DOWNLOAD_TIMEOUT": "10"},
        check=False,
    )
    assert proc.returncode == 1
    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1, f"Non-transient failure ({expected_classification}) must never retry, got: {calls}"
    assert f"classification={expected_classification}" in proc.stderr
    assert "not retrying non-transient failure" in proc.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and GNU timeout helper")
def test_install_rpm_script_classifies_cacheonly_install_failure_without_retry(tmp_path: Path) -> None:
    stub_dnf, calls_file = _write_stub_dnf(
        tmp_path,
        textwrap.dedent(
            """\
            case "$*" in
                *--cacheonly*)
                    echo "Transaction failed: file conflict" >&2
                    exit 1
                    ;;
                *)
                    echo "Complete!"
                    exit 0
                    ;;
            esac
            """
        ),
    )
    proc = subprocess.run(
        ["sh", str(INSTALL_RPM_SCRIPT), "./download/pkg.rpm"],
        text=True,
        capture_output=True,
        env={**os.environ, "NAPOS_DNF_BIN": str(stub_dnf), "NAPOS_DNF_DOWNLOAD_TIMEOUT": "10"},
        check=False,
    )
    assert proc.returncode == 1
    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2, f"Cacheonly install failure must not retry, got: {calls}"
    assert "--downloadonly" in calls[0]
    assert "--cacheonly" in calls[1]
    assert "phase=install classification=install-transaction" in proc.stderr
