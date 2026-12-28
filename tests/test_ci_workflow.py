"""Security regression tests for GitHub Actions CI workflow."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

USES_LINE_RE = re.compile(r"^(?P<indent>\s*)(?:-\s+)?uses:\s*(?P<value>.+?)\s*$")
PINNED_ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}(?:\s+#.*)?$")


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
