"""Tests for the extracted UI state module and shared Controller helpers."""

from __future__ import annotations

import ast
from pathlib import Path

from napos.services.till import SaveFailed
from napos.ui import controller as controller_module
from napos.ui import state as state_module
from napos.ui.controller import Controller, Good, Naming
from napos.ui.importing import FolderPicker

UI_DIR = Path(controller_module.__file__).parent
MIXIN_FILES = ("invoicing.py", "methods.py", "paying.py", "paying_out.py", "reporting.py")


def _imports_in(path: Path) -> list[tuple[int, str | None, list[str]]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str | None, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found.append((node.level, node.module, [alias.name for alias in node.names]))
        elif isinstance(node, ast.Import):
            found.append((0, None, [alias.name for alias in node.names]))
    return found


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _runtime_imports_in(path: Path) -> list[tuple[int, str | None, list[str]]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str | None, list[str]]] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking_guard(node):
            return
        if isinstance(node, ast.ImportFrom):
            found.append((node.level, node.module, [alias.name for alias in node.names]))
        elif isinstance(node, ast.Import):
            found.append((0, None, [alias.name for alias in node.names]))
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def test_state_types_are_defined_in_state_and_reexported_by_controller() -> None:
    assert Good is state_module.Good
    assert Naming is state_module.Naming
    assert Good.__module__ == "napos.ui.state"
    assert Naming.__module__ == "napos.ui.state"


def test_state_module_has_no_controller_or_mixin_imports() -> None:
    forbidden = {
        "controller",
        "invoicing",
        "methods",
        "paying",
        "paying_out",
        "reporting",
        "importing",
        "devices",
        "staff",
        "backing_up",
    }
    for level, module, names in _runtime_imports_in(UI_DIR / "state.py"):
        assert level == 0, f"state.py should not use runtime relative imports: {module}"
        if module is not None:
            assert not any(part in forbidden for part in module.split(".")), f"Unexpected runtime import: {module}"
        assert not any(name in forbidden for name in names), f"Unexpected runtime import: {names}"


def test_controller_host_is_empty_at_runtime_and_shared_by_all_mixins() -> None:
    host = state_module.ControllerHost
    assert not {k for k in host.__dict__ if not (k.startswith("__") and k.endswith("__"))}
    assert issubclass(Controller, host)
    controller = Controller()
    assert isinstance(controller, host)

    all_mixins = (*MIXIN_FILES, "staff.py", "backing_up.py", "correcting.py", "picking.py")
    for filename in all_mixins:
        tree = ast.parse((UI_DIR / filename).read_text(encoding="utf-8"), filename=filename)
        guards = [node for node in ast.walk(tree) if isinstance(node, ast.If) and _is_type_checking_guard(node)]
        assert not guards, f"{filename} should inherit from ControllerHost instead of defining TYPE_CHECKING stubs"


def test_mixins_have_no_controller_imports() -> None:
    for filename in MIXIN_FILES:
        for _level, module, names in _imports_in(UI_DIR / filename):
            assert module != "controller", f"{filename} still imports from .controller"
            assert not (module and module.endswith(".controller")), f"{filename} still imports from {module}"
            assert "controller" not in names, f"{filename} still imports controller"


def test_open_naming_sets_state_and_emits() -> None:
    controller = Controller()
    emitted: list[int] = []
    controller.changed.connect(lambda: emitted.append(1))

    controller._open_naming("report", "Sales", title="Name", hint="Hint", done=lambda text: text)

    assert controller._naming is not None
    assert controller._naming.purpose == "report"
    assert controller._naming.text == "Sales"
    assert controller._naming.title == "Name"
    assert controller._naming.hint == "Hint"
    assert len(emitted) == 1


def test_invoice_does_keeps_save_failed_without_prefix() -> None:
    controller = Controller()
    controller._elevated = True
    controller._screen = "invoices"

    def fail() -> None:
        raise SaveFailed("disk full")

    controller._invoice_does(fail)
    assert controller.view["message"] == "disk full"


def test_method_does_prefixes_save_failed_and_syncs_in_finally() -> None:
    controller = Controller()
    controller._elevated = True
    controller._screen = "methods"
    controller.sale.methods = {}

    def fail() -> None:
        raise SaveFailed("disk full")

    controller.methods._method_does(fail)
    assert controller.view["message"] == "Not saved: disk full"
    assert controller.sale.methods == controller.till.methods


def test_payout_does_syncs_entry_before_and_after_and_prefixes_save_failed() -> None:
    controller = Controller()
    controller._elevated = True
    controller._screen = "payouts"
    controller._entry = "1250"
    seen: list[str] = []

    def act() -> None:
        seen.append(controller._payouts.typed)
        controller._payouts.typed = ""
        raise SaveFailed("disk full")

    controller._payout_does(act)
    assert seen == ["1250"]
    assert controller._entry == ""
    assert controller.view["message"] == "Not saved: disk full"


def test_report_does_enforces_busy_and_saving_guards() -> None:
    controller = Controller()
    controller._elevated = True
    controller._screen = "reports"
    ran: list[str] = []

    # saving=True is blocked when _saving_to is None
    controller._report_does(lambda: ran.append("saving") or None, saving=True)
    assert ran == []

    # saving=False runs when _saving_to is None and not busy
    controller._report_does(lambda: ran.append("normal") or None)
    assert ran == ["normal"]

    # When _saving_to is set and busy, both saving=True and saving=False are blocked
    picker = FolderPicker(Path.cwd())
    picker.busy = True
    controller._saving_to = picker
    controller._report_does(lambda: ran.append("busy") or None, saving=True)
    controller.reportSaveAs()
    assert ran == ["normal"]
    assert controller._naming is None

    # When not busy and _saving_to is set, saving=True runs and saving=False is blocked
    picker.busy = False
    controller._report_does(lambda: ran.append("not-saving") or None, saving=False)
    controller._report_does(lambda: ran.append("picker") or None, saving=True)
    assert ran == ["normal", "picker"]
