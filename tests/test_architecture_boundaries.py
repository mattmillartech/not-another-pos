"""Static AST enforcement of package layer import boundaries across ``src/napos/``.

Keeps core layers (domain, devices, data, agent, services) isolated from Qt and
upward UI/web dependencies without introducing third-party tooling.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "napos"

# Composition root modules that are allowed to wire all internal packages together.
COMPOSITION_ROOT_LAYERS: frozenset[str] = frozenset({"napos.__main__"})

# Verified allowed dependency targets per top-level ``src/napos/`` package or module.
# Standard library modules (``sys.stdlib_module_names``) are always allowed.
LAYER_ALLOWED_DEPENDENCIES: dict[str, frozenset[str]] = {
    "napos.__init__": frozenset(),
    "napos.domain": frozenset({"napos.domain"}),
    "napos.demo": frozenset({"napos.demo", "napos.domain"}),
    "napos.devices": frozenset({"napos.devices", "napos.domain", "serial"}),
    "napos.data": frozenset({"napos.data", "napos.domain", "sqlcipher3"}),
    "napos.agent": frozenset({"napos.agent", "anyio", "mcp", "pydantic"}),
    "napos.diagnostics": frozenset({"napos.diagnostics", "napos.data"}),
    "napos.support": frozenset({"napos.support", "napos.data", "napos.diagnostics", "napos.services", "sqlcipher3"}),
    "napos.services": frozenset(
        {
            "napos.services",
            "napos.domain",
            "napos.data",
            "napos.devices",
            "napos.agent",
            "napos.demo",
            "napos.diagnostics",
            "argon2",
            "sqlcipher3",
        }
    ),
    "napos.ui": frozenset(
        {
            "napos.ui",
            "napos.domain",
            "napos.data",
            "napos.devices",
            "napos.agent",
            "napos.demo",
            "napos.diagnostics",
            "napos.services",
            "PySide6",
        }
    ),
    "napos.web": frozenset(
        {
            "napos.web",
            "napos.domain",
            "napos.data",
            "napos.agent",
            "napos.services",
            "starlette",
            "uvicorn",
        }
    ),
}

DECLARED_LAYERS: frozenset[str] = frozenset(LAYER_ALLOWED_DEPENDENCIES) | COMPOSITION_ROOT_LAYERS


@dataclass(frozen=True)
class AllowlistedImport:
    """Explicitly tracked temporary or lazy cross-layer import exception."""

    rel_path: str
    target: str
    scope: str
    reason: str


# Existing cross-layer exceptions. Removing an exception from source code without
# removing its entry here fails the boundary check so allowlists stay minimal.
ALLOWED_EXCEPTIONS: tuple[AllowlistedImport, ...] = (
    AllowlistedImport(
        rel_path="diagnostics.py",
        target="PySide6.QtCore",
        scope="DiagnosticsSession.install_qt_handler",
        reason="Lazy Qt message handler registration; top-level Qt imports remain forbidden.",
    ),
    AllowlistedImport(
        rel_path="diagnostics.py",
        target="PySide6.QtCore",
        scope="DiagnosticsSession.close",
        reason="Lazy Qt message handler teardown; top-level Qt imports remain forbidden.",
    ),
    AllowlistedImport(
        rel_path="support.py",
        target="PySide6",
        scope="_runtime_checks",
        reason="Lazy PySide6/Qt version probe for --doctor; top-level Qt imports remain forbidden.",
    ),
    AllowlistedImport(
        rel_path="web/server.py",
        target="PySide6.QtCore",
        scope="module",
        reason="Existing Qt main-thread queued-signal marshaling in web Portal.",
    ),
)


@dataclass(frozen=True)
class ImportRecord:
    """A single resolved import statement discovered by the AST scanner."""

    rel_path: str
    layer: str
    lineno: int
    scope: str
    target: str
    target_layer: str


@dataclass(frozen=True)
class BoundaryViolation:
    """A disallowed import detected against the declared layer matrix."""

    record: ImportRecord
    detail: str

    def format(self) -> str:
        r = self.record
        return f"{r.rel_path}:{r.lineno} [{r.scope}] ({r.layer}) imports forbidden target {r.target!r} ({self.detail})"


def _layer_for_path(rel_path: Path) -> str:
    if len(rel_path.parts) > 1:
        return f"napos.{rel_path.parts[0]}"
    return f"napos.{rel_path.stem}"


def _package_parts_for_path(rel_path: Path) -> tuple[str, ...]:
    return ("napos", *rel_path.parts[:-1])


def _is_type_checking_test(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _classify_target_layer(target: str) -> str:
    parts = target.split(".")
    if parts[0] == "napos":
        return f"napos.{parts[1]}" if len(parts) >= 2 else "napos"
    return parts[0]


def _resolve_import_from(node: ast.ImportFrom, pkg_parts: tuple[str, ...]) -> list[str]:
    if node.level > 0:
        up = node.level - 1
        if up > len(pkg_parts):
            raise ValueError(f"Relative import level {node.level} escapes package {'.'.join(pkg_parts)}")
        base = pkg_parts[: len(pkg_parts) - up]
        if node.module:
            return [".".join((*base, *node.module.split(".")))]
        targets: list[str] = []
        for alias in node.names:
            if alias.name == "*":
                targets.append(".".join(base))
            else:
                targets.append(".".join((*base, alias.name)))
        return targets

    if not node.module:
        return []
    if node.module == "napos":
        targets = []
        for alias in node.names:
            if alias.name == "*":
                targets.append("napos")
            else:
                targets.append(f"napos.{alias.name}")
        return targets
    return [node.module]


class _ImportCollector(ast.NodeVisitor):
    """Collect all Import and ImportFrom nodes with enclosing scope context."""

    def __init__(self, rel_path: Path) -> None:
        self._rel_posix = rel_path.as_posix()
        self._layer = _layer_for_path(rel_path)
        self._pkg_parts = _package_parts_for_path(rel_path)
        self._scope_stack: list[str] = []
        self._type_checking_depth = 0
        self.records: list[ImportRecord] = []

    def _current_scope(self) -> str:
        base = ".".join(self._scope_stack) if self._scope_stack else "module"
        if self._type_checking_depth > 0:
            return "TYPE_CHECKING" if base == "module" else f"{base} (TYPE_CHECKING)"
        return base

    def _record(self, lineno: int, target: str) -> None:
        self.records.append(
            ImportRecord(
                rel_path=self._rel_posix,
                layer=self._layer,
                lineno=lineno,
                scope=self._current_scope(),
                target=target,
                target_layer=_classify_target_layer(target),
            )
        )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scope_stack.append(node.name)
        self.generic_visit(node)
        self._scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scope_stack.append(node.name)
        self.generic_visit(node)
        self._scope_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._scope_stack.append(node.name)
        self.generic_visit(node)
        self._scope_stack.pop()

    def visit_If(self, node: ast.If) -> None:
        if _is_type_checking_test(node.test):
            self.visit(node.test)
            self._type_checking_depth += 1
            for stmt in node.body:
                self.visit(stmt)
            self._type_checking_depth -= 1
            for stmt in node.orelse:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._record(node.lineno, alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for target in _resolve_import_from(node, self._pkg_parts):
            self._record(node.lineno, target)


def scan_package_imports(package_root: Path) -> tuple[set[str], list[ImportRecord]]:
    """Scan every ``.py`` file recursively under ``package_root``."""
    discovered_layers: set[str] = set()
    records: list[ImportRecord] = []

    for path in sorted(package_root.rglob("*.py")):
        rel_path = path.relative_to(package_root)
        discovered_layers.add(_layer_for_path(rel_path))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        collector = _ImportCollector(rel_path)
        collector.visit(tree)
        records.extend(collector.records)

    return discovered_layers, records


def _matches_allowlist(record: ImportRecord, entry: AllowlistedImport) -> bool:
    return (
        record.rel_path == entry.rel_path
        and record.scope == entry.scope
        and (record.target == entry.target or record.target.startswith(f"{entry.target}."))
    )


def check_architecture_boundaries(
    package_root: Path,
    *,
    allowed_dependencies: dict[str, frozenset[str]] = LAYER_ALLOWED_DEPENDENCIES,
    composition_roots: frozenset[str] = COMPOSITION_ROOT_LAYERS,
    allowed_exceptions: tuple[AllowlistedImport, ...] = ALLOWED_EXCEPTIONS,
) -> tuple[list[BoundaryViolation], set[str], list[AllowlistedImport]]:
    """Validate all imports under ``package_root`` against the layer dependency matrix.

    Returns ``(violations, undeclared_layers, stale_allowlist_entries)``.
    """
    discovered_layers, records = scan_package_imports(package_root)
    declared = frozenset(allowed_dependencies) | composition_roots
    undeclared_layers = discovered_layers - declared

    matched_exceptions: set[AllowlistedImport] = set()
    violations: list[BoundaryViolation] = []

    for record in records:
        top_pkg = record.target.split(".", 1)[0]
        if top_pkg in sys.stdlib_module_names:
            continue

        if record.layer in composition_roots:
            continue

        allowed = allowed_dependencies.get(record.layer)
        if allowed is None:
            violations.append(BoundaryViolation(record=record, detail=f"undeclared layer {record.layer!r}"))
            continue

        if record.target_layer in allowed:
            continue

        matched = [entry for entry in allowed_exceptions if _matches_allowlist(record, entry)]
        if matched:
            matched_exceptions.update(matched)
            continue

        violations.append(
            BoundaryViolation(
                record=record,
                detail=f"target layer {record.target_layer!r} not in allowed set for {record.layer!r}",
            )
        )

    stale_exceptions = [entry for entry in allowed_exceptions if entry not in matched_exceptions]
    return violations, undeclared_layers, stale_exceptions


# ----- live codebase architecture boundary tests -----


def test_all_top_level_napos_layers_are_declared() -> None:
    discovered_layers, _ = scan_package_imports(SRC_ROOT)
    undeclared = sorted(discovered_layers - DECLARED_LAYERS)
    stale_layers = sorted(DECLARED_LAYERS - discovered_layers)
    assert not undeclared, (
        f"New top-level src/napos/ package/module lacks a declared layer rule: {undeclared}. "
        "Add it to LAYER_ALLOWED_DEPENDENCIES in tests/test_architecture_boundaries.py."
    )
    assert not stale_layers, f"Declared layer(s) no longer exist under src/napos/: {stale_layers}"


def test_package_layer_import_boundaries() -> None:
    violations, undeclared_layers, stale_exceptions = check_architecture_boundaries(SRC_ROOT)

    assert not undeclared_layers, f"Undeclared layers under src/napos/: {sorted(undeclared_layers)}"
    assert not violations, "Architecture layer import violations found:\n" + "\n".join(
        f"  - {v.format()}" for v in violations
    )
    assert not stale_exceptions, (
        "Stale allowlist entries are no longer present in source code and should be removed:\n"
        + "\n".join(f"  - {e.rel_path} [{e.scope}] -> {e.target} ({e.reason})" for e in stale_exceptions)
    )


def test_services_and_core_layers_never_import_qt_ui_or_web() -> None:
    qt_prefixes = ("PySide6", "PyQt")
    _, records = scan_package_imports(SRC_ROOT)

    forbidden_core_layers = {
        "napos.__init__",
        "napos.domain",
        "napos.demo",
        "napos.devices",
        "napos.data",
        "napos.agent",
        "napos.services",
    }
    hits = [
        r
        for r in records
        if r.layer in forbidden_core_layers
        and (r.target.startswith(qt_prefixes) or r.target_layer in {"napos.ui", "napos.web"})
    ]
    assert not hits, "Forbidden Qt/UI/web import in core/service layer:\n" + "\n".join(
        f"  - {r.rel_path}:{r.lineno} [{r.scope}] imports {r.target!r}" for r in hits
    )


def test_ui_layer_never_imports_web() -> None:
    _, records = scan_package_imports(SRC_ROOT)
    hits = [r for r in records if r.layer == "napos.ui" and r.target_layer == "napos.web"]
    assert not hits, "Forbidden napos.web import in napos.ui:\n" + "\n".join(
        f"  - {r.rel_path}:{r.lineno} [{r.scope}] imports {r.target!r}" for r in hits
    )


# ----- scanner self-tests on synthetic fixtures -----


def _write_module(root: Path, rel_path: str, source: str) -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")


def test_scanner_catches_forbidden_top_level_imports(tmp_path: Path) -> None:
    _write_module(tmp_path, "domain/pricing.py", "import PySide6.QtCore\n")
    _write_module(tmp_path, "ui/panel.py", "from napos.web.server import Portal\n")
    _write_module(tmp_path, "services/checkout.py", "from PyQt6 import QtWidgets\n")

    violations, undeclared, _ = check_architecture_boundaries(tmp_path, allowed_exceptions=())

    assert not undeclared
    formatted = [v.format() for v in violations]
    assert len(violations) == 3
    assert any("domain/pricing.py:1 [module]" in line and "PySide6.QtCore" in line for line in formatted)
    assert any("ui/panel.py:1 [module]" in line and "napos.web.server" in line for line in formatted)
    assert any("services/checkout.py:1 [module]" in line and "PyQt6" in line for line in formatted)


def test_scanner_catches_function_body_lazy_imports_and_top_level_diagnostics_qt(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "domain/lazy.py",
        "def helper():\n    from PySide6.QtCore import QObject\n    return QObject\n",
    )
    _write_module(
        tmp_path,
        "diagnostics.py",
        "from PySide6.QtCore import QTimer\n",
    )

    violations, _, _ = check_architecture_boundaries(
        tmp_path,
        allowed_exceptions=(
            AllowlistedImport(
                rel_path="diagnostics.py",
                target="PySide6.QtCore",
                scope="DiagnosticsSession.install_qt_handler",
                reason="Only lazy method import is allowlisted.",
            ),
        ),
    )

    formatted = [v.format() for v in violations]
    assert len(violations) == 2
    assert any("domain/lazy.py:2 [helper]" in line and "PySide6.QtCore" in line for line in formatted)
    assert any("diagnostics.py:1 [module]" in line and "PySide6.QtCore" in line for line in formatted)


def test_scanner_catches_relative_cross_layer_imports_including_module_none(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "services/worker.py",
        "from .. import ui\nfrom ..web.server import Portal\n",
    )
    _write_module(
        tmp_path,
        "domain/item.py",
        "from .. import data\n",
    )

    violations, _, _ = check_architecture_boundaries(tmp_path, allowed_exceptions=())

    formatted = [v.format() for v in violations]
    assert len(violations) == 3
    assert any("services/worker.py:1 [module]" in line and "'napos.ui'" in line for line in formatted)
    assert any("services/worker.py:2 [module]" in line and "'napos.web.server'" in line for line in formatted)
    assert any("domain/item.py:1 [module]" in line and "'napos.data'" in line for line in formatted)


def test_scanner_catches_type_checking_violations(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "services/typed.py",
        (
            "from typing import TYPE_CHECKING\n"
            "import typing\n"
            "if TYPE_CHECKING:\n"
            "    from napos.ui.controller import Controller\n"
            "if typing.TYPE_CHECKING:\n"
            "    from PySide6.QtCore import QObject\n"
        ),
    )

    violations, _, _ = check_architecture_boundaries(tmp_path, allowed_exceptions=())

    formatted = [v.format() for v in violations]
    assert len(violations) == 2
    assert any("services/typed.py:4 [TYPE_CHECKING]" in line and "napos.ui.controller" in line for line in formatted)
    assert any("services/typed.py:6 [TYPE_CHECKING]" in line and "PySide6.QtCore" in line for line in formatted)


def test_scanner_detects_undeclared_top_level_package_and_stale_allowlist(tmp_path: Path) -> None:
    _write_module(tmp_path, "plugins/custom.py", "import json\n")
    _write_module(tmp_path, "domain/clean.py", "import decimal\n")

    stale_entry = AllowlistedImport(
        rel_path="web/server.py",
        target="napos.ui.controller",
        scope="module",
        reason="No longer used after refactor.",
    )
    violations, undeclared, stale = check_architecture_boundaries(
        tmp_path,
        allowed_exceptions=(stale_entry,),
    )

    assert not violations
    assert undeclared == {"napos.plugins"}
    assert stale == [stale_entry]
