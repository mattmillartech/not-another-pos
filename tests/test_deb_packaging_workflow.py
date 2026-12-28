"""Tests for self-contained Ubuntu 24.04 .deb packaging scripts and CI/release workflows."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _extract_run_blocks(workflow_text: str) -> list[str]:
    """Return every `run:` command body from a GitHub Actions workflow file."""
    lines = workflow_text.splitlines()
    blocks: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = re.match(r"^(\s*(?:-\s+)?)run:\s*(.*)$", line)
        if not match:
            index += 1
            continue
        indent = len(match.group(1))
        inline = match.group(2).strip()
        if inline in ("|", "|-", ">", ">-"):
            block_lines: list[str] = []
            index += 1
            while index < len(lines):
                candidate = lines[index]
                if candidate.strip() == "":
                    block_lines.append("")
                    index += 1
                    continue
                if len(candidate) - len(candidate.lstrip(" ")) <= indent:
                    break
                block_lines.append(candidate)
                index += 1
            blocks.append("\n".join(block_lines))
        else:
            blocks.append(inline)
            index += 1
    return blocks


def test_deb_packaging_scripts_exist_and_have_valid_shell_syntax() -> None:
    build_script = ROOT / "packaging" / "build-deb.sh"
    verify_script = ROOT / "packaging" / "verify-deb.sh"

    for script in (build_script, verify_script):
        assert script.is_file(), f"Missing packaging script: {script}"
        if sys.platform != "win32":
            mode = os.stat(script).st_mode
            assert mode & stat.S_IXUSR, f"Script is not executable: {script}"
        bash = shutil.which("bash")
        if bash is not None and sys.platform != "win32":
            result = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True, check=False)
            assert result.returncode == 0, f"bash -n failed for {script}: {result.stderr}"

    build_text = build_script.read_text(encoding="utf-8")
    assert "/opt/napos" in build_text
    assert "--locked" in build_text
    assert "--no-editable" in build_text
    for dep in ("libegl1", "libgl1", "libxkbcommon0", "libfontconfig1", "libdbus-1-3"):
        assert dep in build_text
    assert "napos-kiosk.service" not in build_text
    assert "udev" not in build_text.lower()

    verify_text = verify_script.read_text(encoding="utf-8")
    assert "PRAGMA cipher_version" in verify_text
    assert "WrongKey" in verify_text
    assert "sqlite3.connect" in verify_text


def test_ci_workflow_preserves_existing_jobs_and_adds_deb_dry_run() -> None:
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    # Preserve existing jobs and checks
    assert "os: [ubuntu-24.04, windows-2025]" in ci_text
    assert "uv run --locked ruff check ." in ci_text
    assert "uv run --locked ruff format --check ." in ci_text
    assert "uv run --locked --extra agent mypy src/napos" in ci_text
    assert "uv run --locked --extra agent pytest" in ci_text
    assert "name: test (arch)" in ci_text
    assert "name: test (fedora)" in ci_text

    # Dry-run .deb packaging job on ubuntu-24.04
    assert "package-deb:" in ci_text
    assert "packaging/build-deb.sh --output-dir dist" in ci_text
    assert "packaging/verify-deb.sh" in ci_text
    assert "not-another-pos-deb-ubuntu-24.04-${{ github.run_id }}-${{ github.run_attempt }}" in ci_text

    for block in _extract_run_blocks(ci_text):
        assert "${{" not in block, f"Unsafe inline expression in CI run block: {block}"


def test_release_workflow_enforces_least_privilege_checksums_and_attestation() -> None:
    release_path = ROOT / ".github" / "workflows" / "release.yml"
    assert release_path.is_file()
    release_text = release_path.read_text(encoding="utf-8")

    # Tag trigger and workflow-level read-only permissions
    assert 'tags:\n      - "v*"' in release_text
    assert "\npermissions:\n  contents: read\n" in release_text

    # Build job inherits read-only permissions; publish job gets scoped write permissions
    build_section, publish_section = release_text.split("  publish:", maxsplit=1)
    assert "contents: write" not in build_section
    assert "id-token: write" not in build_section
    assert "attestations: write" not in build_section

    assert "needs: [build-deb]" in publish_section
    assert "contents: write" in publish_section
    assert "id-token: write" in publish_section
    assert "attestations: write" in publish_section
    assert "actions/attest-build-provenance@v2" in publish_section
    assert "SHA256SUMS" in build_section
    assert "SHA256SUMS" in publish_section
    assert "release-deb-ubuntu-24.04-${{ github.run_id }}-${{ github.run_attempt }}" in build_section
    assert "release-deb-ubuntu-24.04-${{ github.run_id }}-${{ github.run_attempt }}" in publish_section

    # Prevent command injection: no ${{ ... }} expressions inside shell run blocks
    for block in _extract_run_blocks(release_text):
        assert "${{" not in block, f"Unsafe inline expression in release run block: {block}"


def test_agents_md_documents_local_deb_packaging_and_verification() -> None:
    agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "packaging/build-deb.sh --output-dir dist" in agents_text
    assert "packaging/verify-deb.sh" in agents_text
    assert "SHA256SUMS" in agents_text
