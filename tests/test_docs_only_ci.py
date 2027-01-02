"""Regression tests for the fail-closed docs-only CI sanity path (Issue #503)."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
SCRIPT_PATH = ROOT / "scripts" / "ci_docs_only.py"


def _load_ci_docs_only_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_docs_only", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DOCS_CI = _load_ci_docs_only_module()

VALID_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">'
    '<defs><linearGradient id="g"><stop stop-color="#fff"/></linearGradient></defs>'
    '<rect width="100" height="100" fill="url(#g)"/>'
    "</svg>\n"
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_sample_repo(tmp_path: Path) -> tuple[Path, str]:
    """Create a minimal git repository with README.md, docs/art/napos-hero.svg, and code."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")

    (repo / "README.md").write_text("# Demo\n\n![Hero](docs/art/napos-hero.svg)\n", encoding="utf-8")
    (repo / "docs" / "art").mkdir(parents=True)
    (repo / "docs" / "art" / "napos-hero.svg").write_text(VALID_SVG, encoding="utf-8")
    (repo / "docs" / "design.md").write_text("# Design\n", encoding="utf-8")
    (repo / "src" / "napos").mkdir(parents=True)
    (repo / "src" / "napos" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "LICENSE").write_text("BUSL-1.1\n", encoding="utf-8")
    (repo / "CHANGE_DATES.md").write_text("# Change Dates\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "packaging").mkdir()
    (repo / "packaging" / "THIRD_PARTY_COMPLIANCE.md").write_text("# Compliance\n", encoding="utf-8")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    base_sha = _git(repo, "rev-parse", "HEAD")
    return repo, base_sha


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


# ---------------------------------------------------------------------------
# 1. Git delta classification tests
# ---------------------------------------------------------------------------


def test_classify_docs_only_readme_and_art_svg_pr(tmp_path: Path) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)
    (repo / "README.md").write_text(
        "# Demo Updated\n\n![Hero](docs/art/napos-hero.svg)\n![Extra](docs/art/extra.svg)\n",
        encoding="utf-8",
    )
    (repo / "docs" / "art" / "napos-hero.svg").write_text(
        VALID_SVG.replace("#fff", "#eee"),
        encoding="utf-8",
    )
    (repo / "docs" / "art" / "extra.svg").write_text(VALID_SVG, encoding="utf-8")
    head_sha = _commit_all(repo, "docs update")

    result = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=head_sha,
        head_ref="HEAD",
    )
    assert result.docs_only is True
    assert result.changed_paths == ("README.md", "docs/art/extra.svg", "docs/art/napos-hero.svg")


def test_classify_code_only_requires_full_ci(tmp_path: Path) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)
    (repo / "src" / "napos" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    head_sha = _commit_all(repo, "code change")

    result = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=head_sha,
    )
    assert result.docs_only is False
    assert "src/napos/app.py" in result.reason


def test_classify_mixed_docs_and_code_requires_full_ci(tmp_path: Path) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)
    (repo / "README.md").write_text("# Updated\n", encoding="utf-8")
    (repo / "src" / "napos" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    head_sha = _commit_all(repo, "mixed change")

    result = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=head_sha,
    )
    assert result.docs_only is False
    assert "src/napos/app.py" in result.reason


def test_classify_rename_runtime_into_docs_and_docs_into_runtime_require_full_ci(tmp_path: Path) -> None:
    # Rename runtime/code file -> allowlisted docs path
    repo_in, base_in = _init_sample_repo(tmp_path / "in")
    _git(repo_in, "mv", "src/napos/app.py", "docs/art/app.svg")
    head_in = _commit_all(repo_in, "rename runtime into docs")

    res_in = DOCS_CI.classify_change(
        repo_in,
        event_name="pull_request",
        pr_base=base_in,
        pr_head=head_in,
    )
    assert res_in.docs_only is False
    assert "rename" in res_in.reason.lower() or "src/napos/app.py" in res_in.reason

    # Rename allowlisted docs path -> runtime/code path
    repo_out, base_out = _init_sample_repo(tmp_path / "out")
    _git(repo_out, "mv", "docs/art/napos-hero.svg", "src/napos/hero.svg")
    head_out = _commit_all(repo_out, "rename docs out to runtime")

    res_out = DOCS_CI.classify_change(
        repo_out,
        event_name="pull_request",
        pr_base=base_out,
        pr_head=head_out,
    )
    assert res_out.docs_only is False
    assert "rename" in res_out.reason.lower() or "src/napos/hero.svg" in res_out.reason


@pytest.mark.parametrize(
    "deleted_path",
    [
        "README.md",
        "docs/art/napos-hero.svg",
        "src/napos/app.py",
    ],
)
def test_classify_deletions_require_full_ci(tmp_path: Path, deleted_path: str) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)
    (repo / deleted_path).unlink()
    head_sha = _commit_all(repo, f"delete {deleted_path}")

    result = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=head_sha,
    )
    assert result.docs_only is False
    assert "deletion" in result.reason.lower()


def test_classify_unknown_event_and_empty_delta_fail_closed(tmp_path: Path) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)

    # Empty commit (no file changes)
    _git(repo, "commit", "--allow-empty", "-m", "empty")
    empty_head = _git(repo, "rev-parse", "HEAD")
    res_empty = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=empty_head,
    )
    assert res_empty.docs_only is False
    assert "empty" in res_empty.reason.lower()

    # Equal base and head
    res_same = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=base_sha,
        head_ref=base_sha,
    )
    assert res_same.docs_only is False

    # Unsupported events fail closed
    for unsupported_event in (
        "workflow_dispatch",
        "schedule",
        "merge_group",
        "pull_request_target",
        "release",
        "",
    ):
        res_unknown = DOCS_CI.classify_change(
            repo,
            event_name=unsupported_event,
            pr_base=base_sha,
            pr_head=empty_head,
        )
        assert res_unknown.docs_only is False
        assert "unsupported event" in res_unknown.reason.lower()


def test_classify_missing_base_zero_sha_and_shallow_clone_fail_closed(tmp_path: Path) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)
    (repo / "README.md").write_text("# Docs only\n", encoding="utf-8")
    head_sha = _commit_all(repo, "docs only")

    # Missing / unknown base SHA
    res_missing = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base="a" * 40,
        pr_head=head_sha,
    )
    assert res_missing.docs_only is False

    # Zero SHA on push
    res_zero = DOCS_CI.classify_change(
        repo,
        event_name="push",
        push_before="0" * 40,
        push_after=head_sha,
    )
    assert res_zero.docs_only is False

    # Shallow clone missing base commit
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "--depth=1", f"file://{repo}", str(shallow)],
        check=True,
        capture_output=True,
        text=True,
    )
    res_shallow = DOCS_CI.classify_change(
        shallow,
        event_name="push",
        push_before=base_sha,
        push_after=head_sha,
    )
    assert res_shallow.docs_only is False


def test_classify_main_push_multi_commit_and_merge_parents(tmp_path: Path) -> None:
    # Multi-commit docs-only push to main -> docs_only=True
    repo, m0 = _init_sample_repo(tmp_path / "multi_docs")
    (repo / "README.md").write_text("# Commit 1\n", encoding="utf-8")
    _commit_all(repo, "c1 readme")
    (repo / "docs" / "art" / "napos-hero.svg").write_text(VALID_SVG.replace("#fff", "#ddd"), encoding="utf-8")
    m2 = _commit_all(repo, "c2 svg")

    res_multi_docs = DOCS_CI.classify_change(
        repo,
        event_name="push",
        push_before=m0,
        push_after=m2,
    )
    assert res_multi_docs.docs_only is True

    # Multi-commit mixed push to main -> docs_only=False
    repo_mix, mix0 = _init_sample_repo(tmp_path / "multi_mix")
    (repo_mix / "src" / "napos" / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    _commit_all(repo_mix, "c1 code")
    (repo_mix / "README.md").write_text("# Commit 2\n", encoding="utf-8")
    mix2 = _commit_all(repo_mix, "c2 readme")

    res_multi_mix = DOCS_CI.classify_change(
        repo_mix,
        event_name="push",
        push_before=mix0,
        push_after=mix2,
    )
    assert res_multi_mix.docs_only is False

    # Merge commit on main where merged branch is docs-only -> docs_only=True
    repo_merge_docs, md0 = _init_sample_repo(tmp_path / "merge_docs")
    _git(repo_merge_docs, "checkout", "-b", "docs-branch")
    (repo_merge_docs / "README.md").write_text("# Branch docs\n", encoding="utf-8")
    _commit_all(repo_merge_docs, "branch docs")
    _git(repo_merge_docs, "checkout", "main")
    _git(repo_merge_docs, "merge", "--no-ff", "docs-branch", "-m", "merge docs")
    md_head = _git(repo_merge_docs, "rev-parse", "HEAD")

    res_merge_docs = DOCS_CI.classify_change(
        repo_merge_docs,
        event_name="push",
        push_before=md0,
        push_after=md_head,
    )
    assert res_merge_docs.docs_only is True

    # Merge commit on main where merged branch includes code -> docs_only=False
    repo_merge_mix, mm0 = _init_sample_repo(tmp_path / "merge_mix")
    _git(repo_merge_mix, "checkout", "-b", "mixed-branch")
    (repo_merge_mix / "README.md").write_text("# Branch docs\n", encoding="utf-8")
    (repo_merge_mix / "src" / "napos" / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
    _commit_all(repo_merge_mix, "branch mixed")
    _git(repo_merge_mix, "checkout", "main")
    _git(repo_merge_mix, "merge", "--no-ff", "mixed-branch", "-m", "merge mixed")
    mm_head = _git(repo_merge_mix, "rev-parse", "HEAD")

    res_merge_mix = DOCS_CI.classify_change(
        repo_merge_mix,
        event_name="push",
        push_before=mm0,
        push_after=mm_head,
    )
    assert res_merge_mix.docs_only is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX git mode bits and symlinks")
def test_classify_rejects_executable_mode_symlink_and_submodule(tmp_path: Path) -> None:
    # Executable bit on README.md (100755)
    repo_exec, base_exec = _init_sample_repo(tmp_path / "exec")
    (repo_exec / "README.md").chmod(0o755)
    head_exec = _commit_all(repo_exec, "chmod +x README.md")
    res_exec = DOCS_CI.classify_change(
        repo_exec,
        event_name="pull_request",
        pr_base=base_exec,
        pr_head=head_exec,
    )
    assert res_exec.docs_only is False
    assert "mode" in res_exec.reason.lower()

    # Symlink at docs/art/link.svg (120000)
    repo_sym, base_sym = _init_sample_repo(tmp_path / "sym")
    (repo_sym / "docs" / "art" / "link.svg").symlink_to("napos-hero.svg")
    head_sym = _commit_all(repo_sym, "add symlink")
    res_sym = DOCS_CI.classify_change(
        repo_sym,
        event_name="pull_request",
        pr_base=base_sym,
        pr_head=head_sym,
    )
    assert res_sym.docs_only is False
    assert "mode" in res_sym.reason.lower()

    # Submodule entry (160000) via diff parser
    submodule_entry = DOCS_CI.DiffEntry(
        src_mode="000000",
        dst_mode="160000",
        src_sha="0" * 40,
        dst_sha="1" * 40,
        status="A",
        src_path="docs/art/sub.svg",
    )
    res_sub = DOCS_CI.classify_diff_entries([submodule_entry])
    assert res_sub.docs_only is False
    assert "mode" in res_sub.reason.lower()


@pytest.mark.parametrize(
    "non_allowlisted_path",
    [
        "LICENSE",
        "CHANGE_DATES.md",
        "pyproject.toml",
        "uv.lock",
        "packaging/THIRD_PARTY_COMPLIANCE.md",
        ".github/workflows/ci.yml",
        "docs/design.md",
        "docs/art/nested/hero.svg",
        "docs/art/icon.png",
    ],
)
def test_classify_release_license_workflow_and_non_allowlisted_paths_require_full_ci(
    tmp_path: Path,
    non_allowlisted_path: str,
) -> None:
    repo, base_sha = _init_sample_repo(tmp_path)
    target = repo / non_allowlisted_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed\n", encoding="utf-8")
    head_sha = _commit_all(repo, f"touch {non_allowlisted_path}")

    result = DOCS_CI.classify_change(
        repo,
        event_name="pull_request",
        pr_base=base_sha,
        pr_head=head_sha,
    )
    assert result.docs_only is False


# ---------------------------------------------------------------------------
# 2. Bounded docs sanity check tests (SVG, Markdown, metadata/permissions)
# ---------------------------------------------------------------------------


def test_verify_passes_on_current_repository_docs() -> None:
    errors = DOCS_CI.verify_docs_paths(ROOT)
    assert errors == [], f"Expected current repository docs to pass sanity checks, got: {errors}"


@pytest.mark.parametrize(
    ("case_name", "svg_content"),
    [
        ("malformed_xml", '<svg xmlns="http://www.w3.org/2000/svg"><rect></svg>'),
        ("wrong_root", '<html xmlns="http://www.w3.org/1999/xhtml"><body/></html>'),
        (
            "doctype_entity",
            '<!DOCTYPE svg [<!ENTITY xxe "boom">]><svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>',
        ),
        (
            "xml_stylesheet",
            (
                '<?xml-stylesheet type="text/xsl" href="https://evil.example/x.xsl"?>'
                '<svg xmlns="http://www.w3.org/2000/svg"/>'
            ),
        ),
        ("script_tag", '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
        ("onload_event", '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'),
        ("onclick_event", '<svg xmlns="http://www.w3.org/2000/svg"><rect onclick="alert(1)"/></svg>'),
        (
            "foreign_object",
            '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div/></foreignObject></svg>',
        ),
        (
            "external_href",
            '<svg xmlns="http://www.w3.org/2000/svg"><a href="https://evil.example"><rect/></a></svg>',
        ),
        (
            "external_xlink_href",
            (
                '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
                '<use xlink:href="https://evil.example/sprite.svg#a"/></svg>'
            ),
        ),
        (
            "external_image",
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.example/a.png"/></svg>',
        ),
        (
            "remote_url_func",
            '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(https://evil.example/p.svg#g)"/></svg>',
        ),
        (
            "javascript_uri",
            '<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect/></a></svg>',
        ),
        (
            "data_uri",
            '<svg xmlns="http://www.w3.org/2000/svg"><a href="data:text/html,<script>alert(1)</script>"><rect/></a></svg>',
        ),
        (
            "style_import",
            '<svg xmlns="http://www.w3.org/2000/svg"><style>@import url("https://evil.example/a.css");</style></svg>',
        ),
        (
            "style_remote_url",
            '<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill: url(https://evil.example/x.svg#p)"/></svg>',
        ),
    ],
)
def test_verify_rejects_malformed_and_hostile_svgs(
    tmp_path: Path,
    case_name: str,
    svg_content: str,
) -> None:
    repo, _ = _init_sample_repo(tmp_path)
    svg_path = repo / "docs" / "art" / "hostile.svg"
    svg_path.write_text(svg_content, encoding="utf-8")

    errors = DOCS_CI.verify_svg_file(repo, "docs/art/hostile.svg")
    assert errors, f"Expected hostile/malformed SVG case {case_name!r} to be rejected"


@pytest.mark.parametrize(
    ("case_name", "markdown_content"),
    [
        ("missing_image", "# Title\n\n![Broken](docs/art/does-not-exist.svg)\n"),
        ("missing_link", "# Title\n\nSee [missing](docs/missing.md#section).\n"),
        ("path_traversal", "# Title\n\nSee [escape](../../etc/passwd).\n"),
        ("absolute_path", "# Title\n\nSee [abs](/etc/passwd).\n"),
        ("javascript_link", "# Title\n\nSee [xss](javascript:alert(1)).\n"),
        ("data_uri_image", "# Title\n\n![Data](data:image/svg+xml,<svg/>).\n"),
    ],
)
def test_verify_rejects_broken_and_unsafe_markdown_links(
    tmp_path: Path,
    case_name: str,
    markdown_content: str,
) -> None:
    repo, _ = _init_sample_repo(tmp_path)
    (repo / "README.md").write_text(markdown_content, encoding="utf-8")

    errors = DOCS_CI.verify_markdown_file(repo, "README.md")
    assert errors, f"Expected Markdown case {case_name!r} to be rejected"


def test_verify_ignores_markdown_links_inside_code_blocks(tmp_path: Path) -> None:
    repo, _ = _init_sample_repo(tmp_path)
    (repo / "README.md").write_text(
        "# Title\n\n"
        "![Hero](docs/art/napos-hero.svg)\n\n"
        "```markdown\n"
        "![Fake](docs/art/nonexistent.svg)\n"
        "```\n\n"
        "    [Indented](docs/nonexistent.md)\n\n"
        "Inline `[code](docs/nonexistent.md)` link.\n",
        encoding="utf-8",
    )
    assert DOCS_CI.verify_markdown_file(repo, "README.md") == []


def test_verify_rejects_bad_metadata_permissions_utf8_and_size(tmp_path: Path) -> None:
    repo, _ = _init_sample_repo(tmp_path)

    # Invalid UTF-8
    (repo / "docs" / "art" / "bad-utf8.svg").write_bytes(b"\xff\xfe<svg/>")
    assert DOCS_CI.verify_svg_file(repo, "docs/art/bad-utf8.svg")

    # Oversized SVG
    (repo / "docs" / "art" / "huge.svg").write_bytes(b"<svg>" + b"a" * (DOCS_CI.MAX_SVG_BYTES + 10) + b"</svg>")
    assert DOCS_CI.verify_svg_file(repo, "docs/art/huge.svg")

    if os.name != "nt":
        # Executable README.md on disk
        (repo / "README.md").chmod(0o755)
        assert DOCS_CI.verify_markdown_file(repo, "README.md")
        (repo / "README.md").chmod(0o644)

        # Symlink SVG on disk
        sym = repo / "docs" / "art" / "sym.svg"
        sym.symlink_to("napos-hero.svg")
        assert DOCS_CI.verify_svg_file(repo, "docs/art/sym.svg")


# ---------------------------------------------------------------------------
# 3. Workflow wiring and release/license policy preservation tests
# ---------------------------------------------------------------------------


def test_ci_workflow_preserves_required_identities_and_release_policy() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    # Required check identities remain active and unmodified
    assert "os: [ubuntu-24.04, windows-2025]" in text
    assert "name: ci-gate" in text

    # Classify job runs with full git history and persist-credentials: false
    assert "  classify:\n" in text
    assert "fetch-depth: 0" in text
    assert "docs_only: ${{ steps.classify.outputs.docs_only }}" in text

    # Docs-only path genuinely runs both docs sanity and release/license gate on Linux and Windows
    assert "python3 scripts/ci_docs_only.py verify" in text
    assert "python3 packaging/ci/check_installed.py verify-release-gate" in text
    assert "python scripts/ci_docs_only.py verify" in text
    assert "python packaging/ci/check_installed.py verify-release-gate" in text

    # Packaging/distro jobs fail closed via `needs.classify.outputs.docs_only != 'true'`
    for job_header in (
        "  arch:\n",
        "  fedora:\n",
        "  package-deb:\n",
        "  package-arch:\n",
        "  package-rpm:\n",
        "  package-windows:\n",
    ):
        idx = text.index(job_header)
        snippet = text[idx : idx + 220]
        assert "needs: [classify]" in snippet, f"{job_header.strip()} must depend on classify"
        assert "if: needs.classify.outputs.docs_only != 'true'" in snippet, (
            f"{job_header.strip()} must fail closed with docs_only != 'true'"
        )

    # ci-gate passes explicit event context for conditional attestation checks
    assert "EVENT_NAME: ${{ github.event_name }}" in text
    assert "EVENT_REF: ${{ github.ref }}" in text


CI_GATE_FULL_MODE_JOBS = (
    "arch",
    "fedora",
    "package-deb",
    "install-deb",
    "package-arch",
    "install-arch",
    "package-rpm",
    "install-rpm",
    "package-windows",
    "install-windows",
)
CI_GATE_ATTEST_JOBS = (
    "attest-deb",
    "attest-arch",
    "attest-rpm",
    "attest-windows",
)


def _extract_ci_gate_script() -> str:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"python3 - <<'PY'\n(?P<script>.*?)\n\s+PY", text, re.DOTALL)
    assert match is not None
    lines = match.group("script").splitlines()
    min_indent = min(len(line) - len(line.lstrip(" ")) for line in lines if line.strip())
    return "\n".join(line[min_indent:] for line in lines) + "\n"


def _make_ci_gate_payload(
    *,
    docs_only: str = "false",
    event_name: str = "pull_request",
    event_ref: str = "refs/pull/504/merge",
    overrides: dict[str, object] | None = None,
) -> dict[str, object]:
    full_result = "skipped" if docs_only == "true" else "success"
    attest_result = (
        "success" if (docs_only == "false" and event_name == "push" and event_ref == "refs/heads/main") else "skipped"
    )
    payload: dict[str, object] = {
        "classify": {"result": "success", "outputs": {"docs_only": docs_only, "reason": "synthetic"}},
        "test": {"result": "success"},
    }
    for job in CI_GATE_FULL_MODE_JOBS:
        payload[job] = {"result": full_result}
    for job in CI_GATE_ATTEST_JOBS:
        payload[job] = {"result": attest_result}
    if overrides:
        payload.update(overrides)
    return payload


def _run_ci_gate(
    payload: object,
    *,
    event_name: str = "pull_request",
    event_ref: str = "refs/pull/504/merge",
) -> subprocess.CompletedProcess[str]:
    script = _extract_ci_gate_script()
    env = {
        **os.environ,
        "NEEDS_JSON": payload if isinstance(payload, str) else json.dumps(payload),
        "EVENT_NAME": event_name,
        "EVENT_REF": event_ref,
    }
    return subprocess.run(
        [sys.executable, "-"],
        input=script,
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def _extract_ci_gate_needs_from_workflow() -> list[str]:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    match = re.search(
        r"^  ci-gate:\n.*?\n    needs:\n(?P<items>(?:      - [^\n]+\n)+)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, "Expected `needs:` list on `ci-gate` job in .github/workflows/ci.yml"
    return [line.strip()[2:].strip() for line in match.group("items").splitlines() if line.strip().startswith("- ")]


def test_ci_gate_needs_list_stays_in_exact_lockstep_with_expected_jobs() -> None:
    needs_list = _extract_ci_gate_needs_from_workflow()
    assert len(needs_list) == len(set(needs_list)), f"Duplicate entries in ci-gate needs: {needs_list}"
    needs_set = set(needs_list)

    expected_16 = {"classify", "test", *CI_GATE_FULL_MODE_JOBS, *CI_GATE_ATTEST_JOBS}
    assert len(expected_16) == 16
    assert needs_set == expected_16

    script = _extract_ci_gate_script()
    tree = ast.parse(script)
    script_sets: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {"always_required", "full_mode_jobs", "attest_jobs"}:
                value = ast.literal_eval(node.value)
                assert isinstance(value, set)
                script_sets[name] = value

    assert set(script_sets) == {"always_required", "full_mode_jobs", "attest_jobs"}
    script_expected_jobs = script_sets["always_required"] | script_sets["full_mode_jobs"] | script_sets["attest_jobs"]
    assert needs_set == script_expected_jobs


@pytest.mark.parametrize(
    ("docs_only", "event_name", "event_ref"),
    [
        ("true", "pull_request", "refs/pull/504/merge"),
        ("true", "push", "refs/heads/main"),
        ("false", "pull_request", "refs/pull/504/merge"),
        ("false", "push", "refs/heads/main"),
        ("false", "push", "refs/heads/feature"),
        ("false", "workflow_dispatch", "refs/heads/main"),
        ("false", "schedule", "refs/heads/main"),
        ("false", "merge_group", "refs/heads/gh-readonly-queue/main/pr-504"),
    ],
)
def test_ci_gate_accepts_valid_docs_only_and_full_mode_payloads(
    docs_only: str,
    event_name: str,
    event_ref: str,
) -> None:
    payload = _make_ci_gate_payload(docs_only=docs_only, event_name=event_name, event_ref=event_ref)
    proc = _run_ci_gate(payload, event_name=event_name, event_ref=event_ref)
    assert proc.returncode == 0, f"Expected ci-gate pass, got {proc.returncode}: {proc.stderr}"


@pytest.mark.parametrize(
    "unsupported_event",
    ("workflow_dispatch", "schedule", "merge_group", "pull_request_target", "release"),
)
def test_ci_gate_rejects_docs_only_true_on_unsupported_events(unsupported_event: str) -> None:
    payload = _make_ci_gate_payload(docs_only="true", event_name=unsupported_event, event_ref="refs/heads/main")
    proc = _run_ci_gate(payload, event_name=unsupported_event, event_ref="refs/heads/main")
    assert proc.returncode != 0, f"Expected ci-gate to reject docs_only=true on event {unsupported_event!r}"
    assert "not permitted for event" in proc.stderr


def test_ci_gate_rejects_synthetic_full_path_all_non_test_skips() -> None:
    """Exact regression: full-mode classification must reject skipped distro/package/install jobs."""
    payload = _make_ci_gate_payload(docs_only="false", event_name="pull_request", event_ref="refs/pull/504/merge")
    for job in (*CI_GATE_FULL_MODE_JOBS, *CI_GATE_ATTEST_JOBS):
        payload[job] = {"result": "skipped"}

    proc = _run_ci_gate(payload, event_name="pull_request", event_ref="refs/pull/504/merge")
    assert proc.returncode != 0, f"Expected full-path skip rejection, stdout={proc.stdout!r}"
    assert "expected success" in proc.stderr


@pytest.mark.parametrize("skipped_job", CI_GATE_FULL_MODE_JOBS)
def test_ci_gate_rejects_any_individual_skipped_job_in_full_mode(skipped_job: str) -> None:
    payload = _make_ci_gate_payload(
        docs_only="false",
        event_name="pull_request",
        event_ref="refs/pull/504/merge",
        overrides={skipped_job: {"result": "skipped"}},
    )
    proc = _run_ci_gate(payload, event_name="pull_request", event_ref="refs/pull/504/merge")
    assert proc.returncode != 0, f"Expected rejection when {skipped_job} is skipped in full mode"
    assert f"{skipped_job}=skipped (expected success)" in proc.stderr


@pytest.mark.parametrize("attest_job", CI_GATE_ATTEST_JOBS)
def test_ci_gate_requires_attestation_success_on_full_main_push_and_skip_on_pr(attest_job: str) -> None:
    # Full push to main: skipped attestation must fail
    push_payload = _make_ci_gate_payload(
        docs_only="false",
        event_name="push",
        event_ref="refs/heads/main",
        overrides={attest_job: {"result": "skipped"}},
    )
    proc_push = _run_ci_gate(push_payload, event_name="push", event_ref="refs/heads/main")
    assert proc_push.returncode != 0
    assert f"{attest_job}=skipped (expected success)" in proc_push.stderr

    # Full PR: unexpected attestation failure or success must fail
    for bad_pr_result in ("failure", "success"):
        pr_payload = _make_ci_gate_payload(
            docs_only="false",
            event_name="pull_request",
            event_ref="refs/pull/504/merge",
            overrides={attest_job: {"result": bad_pr_result}},
        )
        proc_pr = _run_ci_gate(pr_payload, event_name="pull_request", event_ref="refs/pull/504/merge")
        assert proc_pr.returncode != 0
        assert f"{attest_job}={bad_pr_result} (expected skipped)" in proc_pr.stderr

    # Full push to non-main branch: unexpected attestation success must fail
    feature_payload = _make_ci_gate_payload(
        docs_only="false",
        event_name="push",
        event_ref="refs/heads/feature",
        overrides={attest_job: {"result": "success"}},
    )
    proc_feature = _run_ci_gate(feature_payload, event_name="push", event_ref="refs/heads/feature")
    assert proc_feature.returncode != 0
    assert f"{attest_job}=success (expected skipped)" in proc_feature.stderr

    # Docs-only push to main: unexpected attestation success must fail
    docs_main_payload = _make_ci_gate_payload(
        docs_only="true",
        event_name="push",
        event_ref="refs/heads/main",
        overrides={attest_job: {"result": "success"}},
    )
    proc_docs_main = _run_ci_gate(docs_main_payload, event_name="push", event_ref="refs/heads/main")
    assert proc_docs_main.returncode != 0
    assert f"{attest_job}=success (expected skipped)" in proc_docs_main.stderr


@pytest.mark.parametrize(
    ("case_name", "classify_record"),
    [
        ("classify_skipped", {"result": "skipped", "outputs": {"docs_only": "true"}}),
        ("classify_failure", {"result": "failure", "outputs": {"docs_only": "false"}}),
        ("missing_outputs_key", {"result": "success"}),
        ("outputs_not_dict", {"result": "success", "outputs": "true"}),
        ("missing_docs_only", {"result": "success", "outputs": {}}),
        ("empty_docs_only", {"result": "success", "outputs": {"docs_only": ""}}),
        ("null_docs_only", {"result": "success", "outputs": {"docs_only": None}}),
        ("invalid_string_docs_only", {"result": "success", "outputs": {"docs_only": "yes"}}),
        ("uppercase_docs_only", {"result": "success", "outputs": {"docs_only": "TRUE"}}),
        ("bool_true_docs_only", {"result": "success", "outputs": {"docs_only": True}}),
        ("bool_false_docs_only", {"result": "success", "outputs": {"docs_only": False}}),
    ],
)
def test_ci_gate_rejects_missing_or_invalid_classifier_output(
    case_name: str,
    classify_record: dict[str, object],
) -> None:
    payload = _make_ci_gate_payload(docs_only="true", overrides={"classify": classify_record})
    proc = _run_ci_gate(payload)
    assert proc.returncode != 0, f"Expected ci-gate rejection for classifier case {case_name!r}"


@pytest.mark.parametrize(
    "missing_job",
    ("classify", "test", "arch", "fedora", "package-rpm", "install-windows", "attest-deb"),
)
def test_ci_gate_rejects_missing_expected_job_records(missing_job: str) -> None:
    payload = _make_ci_gate_payload(docs_only="false")
    del payload[missing_job]
    proc = _run_ci_gate(payload)
    assert proc.returncode != 0, f"Expected rejection when job record {missing_job!r} is missing"
    assert f"missing={missing_job}" in proc.stderr


def test_ci_gate_rejects_unexpected_job_records_and_docs_only_violations() -> None:
    # Unexpected extra job record
    extra_payload = _make_ci_gate_payload(docs_only="true", overrides={"mystery-job": {"result": "success"}})
    proc_extra = _run_ci_gate(extra_payload)
    assert proc_extra.returncode != 0
    assert "unexpected=mystery-job" in proc_extra.stderr

    # Docs-only and full-mode with test skipped
    test_skipped_docs = _make_ci_gate_payload(docs_only="true", overrides={"test": {"result": "skipped"}})
    assert _run_ci_gate(test_skipped_docs).returncode != 0

    test_skipped_full = _make_ci_gate_payload(docs_only="false", overrides={"test": {"result": "skipped"}})
    proc_test_full = _run_ci_gate(test_skipped_full)
    assert proc_test_full.returncode != 0
    assert "test=skipped (expected success)" in proc_test_full.stderr

    # Docs-only with unexpected full-mode job success or failure
    unexpected_success = _make_ci_gate_payload(docs_only="true", overrides={"package-deb": {"result": "success"}})
    assert _run_ci_gate(unexpected_success).returncode != 0

    unexpected_failure = _make_ci_gate_payload(docs_only="true", overrides={"arch": {"result": "failure"}})
    assert _run_ci_gate(unexpected_failure).returncode != 0

    # Missing event context
    valid_payload = _make_ci_gate_payload(docs_only="true")
    assert _run_ci_gate(valid_payload, event_name="", event_ref="refs/pull/504/merge").returncode != 0
    assert _run_ci_gate(valid_payload, event_name="pull_request", event_ref="").returncode != 0

    # Invalid JSON / non-dict record
    assert _run_ci_gate("{invalid-json").returncode != 0
    bad_record = _make_ci_gate_payload(docs_only="true", overrides={"arch": "skipped"})
    assert _run_ci_gate(bad_record).returncode != 0


def test_cli_classify_writes_github_output_and_verify_exits_cleanly(tmp_path: Path) -> None:
    repo, base_sha = _init_sample_repo(tmp_path / "cli")
    (repo / "README.md").write_text("# Updated\n\n![Hero](docs/art/napos-hero.svg)\n", encoding="utf-8")
    head_sha = _commit_all(repo, "docs update")
    gh_out = tmp_path / "github_output.txt"

    proc_classify = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "classify",
            "--repo-root",
            str(repo),
            "--event",
            "pull_request",
            "--pr-base",
            base_sha,
            "--pr-head",
            head_sha,
            "--github-output",
            str(gh_out),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc_classify.returncode == 0, proc_classify.stderr
    out_text = gh_out.read_text(encoding="utf-8")
    assert "docs_only=true\n" in out_text

    proc_verify = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "verify", "--repo-root", str(repo)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc_verify.returncode == 0, proc_verify.stderr
    assert "bounded docs sanity check passed" in proc_verify.stdout
