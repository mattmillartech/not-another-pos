"""Fail-closed git delta classifier and bounded docs-only sanity verifier for CI.

Implements GitHub Issue #503:
- Classifies the complete actual git delta between known base and head commits
  (including renames, deletions, and file modes) and permits ONLY explicitly
  allowlisted inert documentation paths (`README.md` and `docs/art/*.svg`).
- Fails closed (`docs_only=false`) on any unknown/empty delta, missing/invalid
  base ref, non-ancestor history, rename, deletion, mode/symlink/submodule
  change, or any non-allowlisted file.
- Verifies allowlisted documentation files for metadata/permissions/size/UTF-8,
  Markdown relative link/image existence within repository bounds, and strict
  XML SVG safety (rejecting malformed XML, DOCTYPE/entities, external resources,
  scripts, event handlers, active URIs, and `<foreignObject>`).
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.parsers import expat

ZERO_SHA = "0" * 40
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
REGULAR_FILE_MODE = "100644"
ABSENT_FILE_MODE = "000000"

MAX_MARKDOWN_BYTES = 512 * 1024  # 512 KiB
MAX_SVG_BYTES = 1024 * 1024  # 1 MiB

ALLOWED_SVG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.svg$")

SVG_NAMESPACE = "http://www.w3.org/2000/svg"

FORBIDDEN_SVG_ELEMENTS = frozenset(
    {
        "script",
        "foreignobject",
        "iframe",
        "object",
        "embed",
        "applet",
        "frame",
        "frameset",
        "audio",
        "video",
        "source",
        "track",
        "animate",
        "animatemotion",
        "animatetransform",
        "set",
        "handler",
        "listener",
        "feimage",
        "image",
    }
)

URI_ATTR_NAMES = frozenset(
    {
        "href",
        "src",
        "action",
        "formaction",
        "poster",
        "background",
        "codebase",
    }
)

URL_FUNC_RE = re.compile(r"url\s*\(([^)]*)\)", re.IGNORECASE)
ACTIVE_SCHEME_RE = re.compile(r"(?:javascript|vbscript|data)\s*:", re.IGNORECASE)
DANGEROUS_MD_SCHEME_RE = re.compile(r"^(?:javascript|vbscript|data|file):", re.IGNORECASE)
EXTERNAL_MD_SCHEME_RE = re.compile(r"^(?:https?|mailto):", re.IGNORECASE)
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

MD_INLINE_LINK_RE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(([^)\r\n]+)\)")
MD_REF_DEF_RE = re.compile(r"^[ \t]{0,3}\[[^\]]+\]:[ \t]*(\S+)", re.MULTILINE)
HTML_LINK_ATTR_RE = re.compile(
    r"<(?:a|img)\b[^>]*?\b(?:href|src)\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DiffEntry:
    """One parsed entry from `git diff --raw -z -M`."""

    src_mode: str
    dst_mode: str
    src_sha: str
    dst_sha: str
    status: str
    src_path: str
    dst_path: str | None = None


@dataclass(frozen=True)
class ClassificationResult:
    """Result of classifying whether a git delta qualifies for docs-only CI."""

    docs_only: bool
    reason: str
    changed_paths: tuple[str, ...] = ()


def is_allowlisted_docs_path(rel_posix_path: str) -> bool:
    """Return True iff `rel_posix_path` is explicitly allowlisted for docs-only CI."""
    if not rel_posix_path or "\\" in rel_posix_path or rel_posix_path.startswith("/"):
        return False
    pure = PurePosixPath(rel_posix_path)
    parts = pure.parts
    if any(part in {"", ".", ".."} for part in parts):
        return False
    if parts == ("README.md",):
        return True
    if len(parts) == 3 and parts[0] == "docs" and parts[1] == "art":
        return bool(ALLOWED_SVG_NAME_RE.fullmatch(parts[2]))
    return False


def _run_git(repo_root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )


def _is_valid_nonzero_sha(value: str) -> bool:
    normalized = value.strip().lower()
    return bool(SHA40_RE.fullmatch(normalized)) and normalized != ZERO_SHA


def _resolve_commit(repo_root: Path, ref: str) -> str | None:
    if not ref.strip():
        return None
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if proc.returncode != 0:
        return None
    resolved = proc.stdout.decode("utf-8", errors="replace").strip().lower()
    return resolved if _is_valid_nonzero_sha(resolved) else None


def _is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    proc = _run_git(repo_root, ["merge-base", "--is-ancestor", ancestor, descendant])
    return proc.returncode == 0


def parse_raw_z_diff(raw_output: bytes) -> list[DiffEntry]:
    """Parse NUL-delimited `git diff --raw -z -M` output into `DiffEntry` records."""
    if not raw_output:
        return []
    tokens = raw_output.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()

    entries: list[DiffEntry] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        header_bytes = tokens[idx]
        idx += 1
        if not header_bytes.startswith(b":"):
            raise ValueError(f"Malformed git diff --raw header: {header_bytes!r}")
        header = header_bytes[1:].decode("utf-8", errors="strict")
        parts = header.split()
        if len(parts) != 5:
            raise ValueError(f"Expected 5 fields in git diff --raw header, got {len(parts)}: {header!r}")
        src_mode, dst_mode, src_sha, dst_sha, status = parts
        if idx >= total:
            raise ValueError(f"Missing path for git diff entry: {header!r}")
        src_path = tokens[idx].decode("utf-8", errors="strict")
        idx += 1
        dst_path: str | None = None
        if status.startswith(("R", "C")):
            if idx >= total:
                raise ValueError(f"Missing destination path for rename/copy entry: {header!r}")
            dst_path = tokens[idx].decode("utf-8", errors="strict")
            idx += 1
        entries.append(
            DiffEntry(
                src_mode=src_mode,
                dst_mode=dst_mode,
                src_sha=src_sha,
                dst_sha=dst_sha,
                status=status,
                src_path=src_path,
                dst_path=dst_path,
            )
        )
    return entries


def classify_diff_entries(entries: Sequence[DiffEntry]) -> ClassificationResult:
    """Classify parsed `git diff --raw -z -M` entries; fail closed on any risk."""
    if not entries:
        return ClassificationResult(docs_only=False, reason="empty delta")

    changed_paths: list[str] = []
    for entry in entries:
        if entry.status.startswith(("R", "C")):
            return ClassificationResult(
                docs_only=False,
                reason=f"rename/copy requires full CI: {entry.status} {entry.src_path} -> {entry.dst_path}",
            )
        if entry.status == "D":
            return ClassificationResult(
                docs_only=False,
                reason=f"deletion requires full CI: {entry.src_path}",
            )
        if entry.status not in {"A", "M"}:
            return ClassificationResult(
                docs_only=False,
                reason=f"unsupported git status {entry.status!r} for {entry.src_path}",
            )

        expected_src_mode = ABSENT_FILE_MODE if entry.status == "A" else REGULAR_FILE_MODE
        if entry.src_mode != expected_src_mode or entry.dst_mode != REGULAR_FILE_MODE:
            return ClassificationResult(
                docs_only=False,
                reason=(
                    f"disallowed file mode for {entry.src_path}: "
                    f"{entry.src_mode} -> {entry.dst_mode} (status={entry.status})"
                ),
            )

        if not is_allowlisted_docs_path(entry.src_path):
            return ClassificationResult(
                docs_only=False,
                reason=f"non-allowlisted path requires full CI: {entry.src_path}",
            )
        changed_paths.append(entry.src_path)

    return ClassificationResult(
        docs_only=True,
        reason=f"allowlisted docs-only delta ({len(changed_paths)} file(s))",
        changed_paths=tuple(sorted(changed_paths)),
    )


def classify_change(
    repo_root: Path,
    *,
    event_name: str,
    pr_base: str = "",
    pr_head: str = "",
    push_before: str = "",
    push_after: str = "",
    head_ref: str = "HEAD",
) -> ClassificationResult:
    """Classify a GitHub Actions event delta; always fails closed to full CI."""
    event = event_name.strip()
    if event == "pull_request":
        if not _is_valid_nonzero_sha(pr_base) or not _is_valid_nonzero_sha(pr_head):
            return ClassificationResult(
                docs_only=False,
                reason="missing or invalid pull_request base/head SHA",
            )
        base_sha = _resolve_commit(repo_root, pr_base.strip())
        pr_head_sha = _resolve_commit(repo_root, pr_head.strip())
        checked_out_head = _resolve_commit(repo_root, head_ref)
        if base_sha is None or pr_head_sha is None or checked_out_head is None:
            return ClassificationResult(
                docs_only=False,
                reason="unavailable pull_request base/head commit in local git history",
            )
        if base_sha == checked_out_head:
            return ClassificationResult(docs_only=False, reason="empty delta (base equals head)")
        if not _is_ancestor(repo_root, base_sha, checked_out_head):
            return ClassificationResult(
                docs_only=False,
                reason="pull_request base SHA is not an ancestor of checked-out HEAD",
            )
        if not _is_ancestor(repo_root, pr_head_sha, checked_out_head):
            return ClassificationResult(
                docs_only=False,
                reason="pull_request head SHA is not an ancestor of checked-out HEAD",
            )
        diff_base, diff_head = base_sha, checked_out_head
    elif event == "push":
        if not _is_valid_nonzero_sha(push_before) or not _is_valid_nonzero_sha(push_after):
            return ClassificationResult(
                docs_only=False,
                reason="missing or zero push before/after SHA",
            )
        before_sha = _resolve_commit(repo_root, push_before.strip())
        after_sha = _resolve_commit(repo_root, push_after.strip())
        checked_out_head = _resolve_commit(repo_root, head_ref)
        if before_sha is None or after_sha is None or checked_out_head is None:
            return ClassificationResult(
                docs_only=False,
                reason="unavailable push before/after commit in local git history",
            )
        if after_sha != checked_out_head:
            return ClassificationResult(
                docs_only=False,
                reason="checked-out HEAD does not match push after SHA",
            )
        if before_sha == after_sha:
            return ClassificationResult(docs_only=False, reason="empty delta (before equals after)")
        if not _is_ancestor(repo_root, before_sha, after_sha):
            return ClassificationResult(
                docs_only=False,
                reason="push before SHA is not an ancestor of push after SHA",
            )
        diff_base, diff_head = before_sha, after_sha
    else:
        return ClassificationResult(
            docs_only=False,
            reason=f"unsupported event {event!r} requires full CI",
        )

    proc = _run_git(repo_root, ["diff", "--raw", "-z", "-M", diff_base, diff_head])
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        return ClassificationResult(
            docs_only=False,
            reason=f"git diff failed ({proc.returncode}): {err or 'unknown error'}",
        )

    try:
        entries = parse_raw_z_diff(proc.stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        return ClassificationResult(
            docs_only=False,
            reason=f"failed to parse git diff output: {exc}",
        )

    return classify_diff_entries(entries)


def _strip_markdown_code(text: str) -> str:
    """Remove fenced code blocks, indented code blocks, and inline code spans."""
    cleaned_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        stripped = line.lstrip(" ")
        leading_spaces = len(line) - len(stripped)
        if not in_fence:
            if leading_spaces <= 3 and stripped.startswith(("```", "~~~")):
                ch = stripped[0]
                run_len = len(stripped) - len(stripped.lstrip(ch))
                if run_len >= 3:
                    in_fence = True
                    fence_char = ch
                    fence_len = run_len
                    cleaned_lines.append("")
                    continue
            if line.startswith(("    ", "\t")):
                cleaned_lines.append("")
                continue
            cleaned_lines.append(line)
        else:
            if leading_spaces <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char).strip()
                if not rest:
                    in_fence = False
            cleaned_lines.append("")

    joined = "\n".join(cleaned_lines)
    # Remove inline code spans (`...` or ``...``).
    return re.sub(r"(`+)(?:(?!\1).)*?\1", "", joined, flags=re.DOTALL)


def _normalize_md_target(raw_target: str) -> str:
    target = raw_target.strip()
    if target.startswith("<") and ">" in target:
        return target[1 : target.index(">")].strip()
    # Split off optional Markdown link title after whitespace.
    parts = target.split(None, 1)
    return parts[0] if parts else ""


def _extract_markdown_targets(text: str) -> list[str]:
    stripped = _strip_markdown_code(text)
    targets: list[str] = []
    for match in MD_INLINE_LINK_RE.finditer(stripped):
        target = _normalize_md_target(match.group(1))
        if target:
            targets.append(target)
    for match in MD_REF_DEF_RE.finditer(stripped):
        target = _normalize_md_target(match.group(1))
        if target:
            targets.append(target)
    for match in HTML_LINK_ATTR_RE.finditer(stripped):
        raw = match.group(1) or match.group(2) or match.group(3) or ""
        target = raw.strip()
        if target:
            targets.append(target)
    return targets


def _check_file_metadata(repo_root: Path, rel_path: str, *, max_bytes: int) -> tuple[str | None, list[str]]:
    errors: list[str] = []
    root_resolved = repo_root.resolve()
    full_path = repo_root / PurePosixPath(rel_path)

    try:
        st = os.lstat(full_path)
    except OSError as exc:
        return None, [f"{rel_path}: cannot stat file: {exc}"]

    if stat.S_ISLNK(st.st_mode):
        return None, [f"{rel_path}: symlinks are not permitted"]
    if not stat.S_ISREG(st.st_mode):
        return None, [f"{rel_path}: must be a regular file"]

    try:
        full_path.resolve().relative_to(root_resolved)
    except ValueError:
        return None, [f"{rel_path}: resolves outside repository root"]

    if os.name != "nt" and (st.st_mode & 0o111) != 0:
        errors.append(f"{rel_path}: executable permission bits are not permitted (mode={oct(st.st_mode & 0o777)})")

    if st.st_size <= 0:
        errors.append(f"{rel_path}: file must not be empty")
    elif st.st_size > max_bytes:
        errors.append(f"{rel_path}: file size {st.st_size} exceeds limit of {max_bytes} bytes")

    try:
        raw = full_path.read_bytes()
    except OSError as exc:
        return None, [*errors, f"{rel_path}: failed to read file: {exc}"]

    if b"\x00" in raw:
        errors.append(f"{rel_path}: NUL bytes are not permitted in text documentation")
        return None, errors

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, [*errors, f"{rel_path}: invalid UTF-8: {exc}"]

    return text, errors


def verify_markdown_file(repo_root: Path, rel_path: str) -> list[str]:
    """Validate metadata, UTF-8, and relative link/image targets for a Markdown file."""
    text, errors = _check_file_metadata(repo_root, rel_path, max_bytes=MAX_MARKDOWN_BYTES)
    if text is None:
        return errors

    root_resolved = repo_root.resolve()
    md_parent = (repo_root / PurePosixPath(rel_path)).parent

    for raw_target in _extract_markdown_targets(text):
        normalized_scheme = re.sub(r"[\s\x00-\x1f]+", "", raw_target)
        if not normalized_scheme or normalized_scheme.startswith("#"):
            continue
        if DANGEROUS_MD_SCHEME_RE.match(normalized_scheme):
            errors.append(f"{rel_path}: disallowed URI scheme in link/image target: {raw_target!r}")
            continue
        if EXTERNAL_MD_SCHEME_RE.match(normalized_scheme):
            continue
        if normalized_scheme.startswith("//"):
            errors.append(f"{rel_path}: protocol-relative external target is not permitted: {raw_target!r}")
            continue

        path_part = raw_target.split("#", 1)[0].split("?", 1)[0]
        path_part = unquote(path_part)
        if not path_part:
            continue
        if path_part.startswith("/") or WINDOWS_DRIVE_RE.match(path_part):
            errors.append(f"{rel_path}: absolute local link/image target is not permitted: {raw_target!r}")
            continue

        candidate = (md_parent / path_part).resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError:
            errors.append(f"{rel_path}: relative link/image escapes repository root: {raw_target!r}")
            continue

        if not candidate.exists():
            errors.append(f"{rel_path}: broken relative link/image target {raw_target!r}")

    return errors


def _local_name(tag_or_attr: str) -> str:
    if "}" in tag_or_attr:
        return tag_or_attr.rsplit("}", 1)[1].lower()
    return tag_or_attr.lower()


def _namespace_of(tag: str) -> str | None:
    if tag.startswith("{") and "}" in tag:
        return tag[1 : tag.index("}")]
    return None


def _check_expat_prolog_safety(text: str, rel_path: str) -> list[str]:
    """Use expat handlers to reject DOCTYPE, entity declarations, and xml-stylesheet PIs."""
    errors: list[str] = []

    def _on_doctype(*_args: object) -> None:
        errors.append(f"{rel_path}: DOCTYPE declarations are forbidden in SVG")

    def _on_entity(*_args: object) -> None:
        errors.append(f"{rel_path}: XML ENTITY declarations are forbidden in SVG")

    def _on_external_entity(*_args: object) -> int:
        errors.append(f"{rel_path}: external XML entity references are forbidden in SVG")
        return 0

    def _on_pi(target: str, _data: str) -> None:
        if target.lower() == "xml-stylesheet":
            errors.append(f"{rel_path}: xml-stylesheet processing instructions are forbidden in SVG")

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _on_doctype
    parser.EntityDeclHandler = _on_entity
    parser.UnparsedEntityDeclHandler = _on_entity
    parser.ExternalEntityRefHandler = _on_external_entity
    parser.ProcessingInstructionHandler = _on_pi

    try:
        parser.Parse(text.encode("utf-8"), True)
    except expat.ExpatError as exc:
        errors.append(f"{rel_path}: malformed XML: {exc}")

    return errors


def _check_url_functions(value: str, rel_path: str, context: str) -> list[str]:
    errors: list[str] = []
    for match in URL_FUNC_RE.finditer(value):
        inner = match.group(1).strip().strip("\"'").strip()
        if not inner.startswith("#") or len(inner) < 2:
            errors.append(f"{rel_path}: non-fragment url(...) reference in {context}: {match.group(0)!r}")
    return errors


def verify_svg_file(repo_root: Path, rel_path: str) -> list[str]:
    """Validate metadata, well-formed XML, and absence of active/external content in an SVG."""
    text, errors = _check_file_metadata(repo_root, rel_path, max_bytes=MAX_SVG_BYTES)
    if text is None:
        return errors

    expat_errors = _check_expat_prolog_safety(text, rel_path)
    if expat_errors:
        return [*errors, *expat_errors]

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [*errors, f"{rel_path}: malformed XML: {exc}"]

    if _local_name(root.tag) != "svg":
        errors.append(f"{rel_path}: root XML element must be <svg>, got <{root.tag}>")

    root_ns = _namespace_of(root.tag)
    if root_ns is not None and root_ns != SVG_NAMESPACE:
        errors.append(f"{rel_path}: unexpected root SVG namespace: {root_ns!r}")

    for elem in root.iter():
        tag_local = _local_name(elem.tag)
        if tag_local in FORBIDDEN_SVG_ELEMENTS:
            errors.append(f"{rel_path}: forbidden SVG element <{tag_local}>")

        if tag_local == "style" and elem.text:
            style_text = elem.text
            compact_style = re.sub(r"[\s\x00-\x1f]+", "", style_text)
            if "@import" in compact_style.lower():
                errors.append(f"{rel_path}: CSS @import is forbidden in SVG <style>")
            if "expression(" in compact_style.lower():
                errors.append(f"{rel_path}: CSS expression() is forbidden in SVG <style>")
            if ACTIVE_SCHEME_RE.search(compact_style):
                errors.append(f"{rel_path}: active URI scheme is forbidden in SVG <style>")
            errors.extend(_check_url_functions(style_text, rel_path, "<style>"))

        for attr_name, attr_val in elem.attrib.items():
            attr_local = _local_name(attr_name)
            if attr_local.startswith("on"):
                errors.append(f"{rel_path}: event handler attribute {attr_local!r} on <{tag_local}> is forbidden")
                continue

            compact_val = re.sub(r"[\s\x00-\x1f]+", "", attr_val)
            if ACTIVE_SCHEME_RE.search(compact_val):
                errors.append(
                    f"{rel_path}: active URI scheme in attribute {attr_local!r} on <{tag_local}> is forbidden"
                )

            if attr_local in URI_ATTR_NAMES:
                stripped_val = attr_val.strip()
                if not stripped_val.startswith("#") or len(stripped_val) < 2:
                    errors.append(
                        f"{rel_path}: external or non-fragment {attr_local!r} on <{tag_local}> is forbidden: "
                        f"{attr_val!r}"
                    )

            if attr_local == "style" and ("@import" in compact_val.lower() or "expression(" in compact_val.lower()):
                errors.append(f"{rel_path}: disallowed CSS directive in style attribute on <{tag_local}>")

            errors.extend(_check_url_functions(attr_val, rel_path, f"<{tag_local} {attr_local}>"))

    return errors


def discover_allowlisted_docs_paths(repo_root: Path) -> list[str]:
    """Return sorted repo-relative POSIX paths for all allowlisted documentation files."""
    paths: list[str] = ["README.md"]
    art_dir = repo_root / "docs" / "art"
    if art_dir.is_dir():
        for entry in sorted(art_dir.iterdir(), key=lambda p: p.name):
            if entry.name.endswith(".svg"):
                paths.append(f"docs/art/{entry.name}")
    return paths


def verify_docs_paths(repo_root: Path, paths: Sequence[str] | None = None) -> list[str]:
    """Run bounded docs-only sanity checks on allowlisted Markdown and SVG files."""
    target_paths = list(paths) if paths is not None else discover_allowlisted_docs_paths(repo_root)
    if not target_paths:
        return ["no allowlisted documentation paths found to verify"]

    errors: list[str] = []
    for rel_path in target_paths:
        if not is_allowlisted_docs_path(rel_path):
            errors.append(f"{rel_path}: path is not in the docs-only allowlist")
            continue
        if rel_path.endswith(".md"):
            errors.extend(verify_markdown_file(repo_root, rel_path))
        elif rel_path.endswith(".svg"):
            errors.extend(verify_svg_file(repo_root, rel_path))
        else:
            errors.append(f"{rel_path}: unsupported documentation file extension")
    return errors


def _sanitize_github_output_value(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def _write_github_output(output_path: Path, result: ClassificationResult) -> None:
    lines = [
        f"docs_only={'true' if result.docs_only else 'false'}",
        f"reason={_sanitize_github_output_value(result.reason)}",
    ]
    with output_path.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(f"{line}\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fail-closed docs-only CI scope classifier and bounded docs sanity checker."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    classify_p = sub.add_parser("classify", help="Classify git delta as docs-only or full CI (fail-closed).")
    classify_p.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    classify_p.add_argument("--event", required=True)
    classify_p.add_argument("--pr-base", default="")
    classify_p.add_argument("--pr-head", default="")
    classify_p.add_argument("--push-before", default="")
    classify_p.add_argument("--push-after", default="")
    classify_p.add_argument("--head", default="HEAD")
    classify_p.add_argument("--github-output", type=Path, default=None)

    verify_p = sub.add_parser("verify", help="Run bounded docs sanity checks on allowlisted docs files.")
    verify_p.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    verify_p.add_argument("--paths", nargs="*", default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "classify":
        result = classify_change(
            args.repo_root,
            event_name=args.event,
            pr_base=args.pr_base,
            pr_head=args.pr_head,
            push_before=args.push_before,
            push_after=args.push_after,
            head_ref=args.head,
        )
        print(f"docs_only={'true' if result.docs_only else 'false'} reason={result.reason}")
        if args.github_output is not None:
            _write_github_output(args.github_output, result)
        return 0

    if args.command == "verify":
        target_paths = list(args.paths) if args.paths else None
        errors = verify_docs_paths(args.repo_root, target_paths)
        if errors:
            for err in errors:
                print(f"error: {err}", file=sys.stderr)
            return 1
        checked = target_paths if target_paths is not None else discover_allowlisted_docs_paths(args.repo_root)
        print(f"ok: bounded docs sanity check passed ({len(checked)} file(s): {', '.join(checked)})")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
