"""Tests for --fullscreen CLI launch, mode-aware window titles, and packaging files."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import open_past_setup

from napos import __main__ as start
from napos.ui.controller import Controller
from napos.ui.window import make_view

ROOT = Path(__file__).resolve().parent.parent


def test_parse_args_demo_windowed_and_fullscreen() -> None:
    windowed = start.parse_args(["--demo"])
    assert windowed == start.LaunchOptions(mode="demo", trial_dir=None, fullscreen=False)

    kiosk = start.parse_args(["--demo", "--fullscreen"])
    assert kiosk == start.LaunchOptions(mode="demo", trial_dir=None, fullscreen=True)


def test_parse_args_trial_windowed_and_fullscreen(tmp_path: Path) -> None:
    windowed = start.parse_args(["--trial", str(tmp_path)])
    assert windowed == start.LaunchOptions(mode="trial", trial_dir=tmp_path, fullscreen=False)

    kiosk = start.parse_args(["--trial", str(tmp_path), "--fullscreen"])
    assert kiosk == start.LaunchOptions(mode="trial", trial_dir=tmp_path, fullscreen=True)


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--fullscreen"],
        ["--demo", "--trial", "/tmp/example"],
    ],
)
def test_parse_args_rejects_invalid_mode_combinations(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        start.parse_args(arguments)
    assert exc.value.code == 2


def test_make_view_sets_mode_aware_window_title(qt_app: QGuiApplication, tmp_path: Path) -> None:
    demo_view = make_view(Controller())
    try:
        assert demo_view.title() == "Not Another POS (demo)"
        assert (demo_view.width(), demo_view.height()) == (1024, 768)
    finally:
        demo_view.setSource(QUrl())
        demo_view.close()

    till, _ = open_past_setup(tmp_path)
    try:
        trial_controller = Controller(till)
        trial_view = make_view(trial_controller)
        try:
            assert trial_view.title() == "Not Another POS (trial)"
            assert (trial_view.width(), trial_view.height()) == (1024, 768)
        finally:
            trial_view.setSource(QUrl())
            trial_view.close()

        explicit_demo = make_view(trial_controller, mode="demo")
        try:
            assert explicit_demo.title() == "Not Another POS (demo)"
        finally:
            explicit_demo.setSource(QUrl())
            explicit_demo.close()
    finally:
        till.close()


def test_main_qml_keeps_scale_one_at_1024x768(qt_app: QGuiApplication) -> None:
    view = make_view(Controller(), mode="demo")
    try:
        view.show()
        QTest.qWait(50)
        root = view.rootObject()
        assert isinstance(root, QQuickItem)
        canvas = root.childItems()[0]
        assert (view.width(), view.height()) == (1024, 768)
        assert canvas.scale() == pytest.approx(1.0)
        assert 48.0 * canvas.scale() == pytest.approx(48.0)
    finally:
        view.setSource(QUrl())
        view.close()


@pytest.mark.parametrize(
    ("extra_args", "expected_method"),
    [
        ([], "showMaximized"),
        (["--fullscreen"], "showFullScreen"),
    ],
)
@pytest.mark.parametrize("mode", ["demo", "trial"])
def test_main_dispatches_show_vs_show_fullscreen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    extra_args: list[str],
    expected_method: str,
) -> None:
    calls: list[str] = []
    seen_modes: list[str | None] = []
    opened_tills: list[object] = []
    quit_callbacks: list[object] = []

    class FakeSignal:
        def connect(self, callback: object) -> None:
            quit_callbacks.append(callback)

    class FakeApp:
        def __init__(self, argv: list[str]) -> None:
            self.argv = argv
            self.aboutToQuit = FakeSignal()

        def exec(self) -> int:
            calls.append("exec")
            return 0

    class FakeView:
        def show(self) -> None:
            calls.append("show")

        def showMaximized(self) -> None:
            calls.append("showMaximized")

        def showFullScreen(self) -> None:
            calls.append("showFullScreen")

        def setSource(self, url: QUrl) -> None:
            calls.append(f"setSource:{url.toString()}")

    real_open_till = start.open_till

    def fake_open_till(options: start.LaunchOptions) -> object:
        till = real_open_till(options)
        if till is not None:
            opened_tills.append(till)
        return till

    def fake_make_view(controller: Controller, mode: start.RunMode | None = None) -> FakeView:
        seen_modes.append(mode)
        return FakeView()

    monkeypatch.setattr(start, "QGuiApplication", FakeApp)
    monkeypatch.setattr(start, "open_till", fake_open_till)
    monkeypatch.setattr(start, "make_view", fake_make_view)

    argv = ["--demo", *extra_args] if mode == "demo" else ["--trial", str(tmp_path), *extra_args]
    try:
        code = start.main(argv)
    finally:
        for till in opened_tills:
            close = getattr(till, "close", None)
            if callable(close):
                close()

    assert code == 0
    assert seen_modes == [mode]
    assert len(quit_callbacks) == 1
    assert calls == [expected_method, "exec", "setSource:"]


def test_starter_packaging_templates_exist_and_match_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    name = project["name"]
    version = project["version"]
    license_id = project["license"]

    expected_files = [
        ROOT / "packaging" / "README.md",
        ROOT / "packaging" / "linux" / "napos-kiosk.service",
        ROOT / "packaging" / "debian" / "control",
        ROOT / "packaging" / "debian" / "rules",
        ROOT / "packaging" / "debian" / "napos-kiosk.service",
        ROOT / "packaging" / "arch" / "PKGBUILD",
        ROOT / "packaging" / "fedora" / "not-another-pos.spec",
        ROOT / "packaging" / "windows" / "install-kiosk.ps1",
        ROOT / "packaging" / "windows" / "napos-kiosk-startup.cmd",
    ]
    for path in expected_files:
        assert path.is_file(), f"Missing packaging template: {path}"

    # Verify systemd user service units
    linux_unit_path = ROOT / "packaging" / "linux" / "napos-kiosk.service"
    debian_unit_path = ROOT / "packaging" / "debian" / "napos-kiosk.service"
    assert linux_unit_path.read_bytes() == debian_unit_path.read_bytes()
    for unit_path in (linux_unit_path, debian_unit_path):
        unit = unit_path.read_text(encoding="utf-8")
        assert "After=graphical-session.target" in unit
        assert "Restart=on-failure" in unit
        assert "ExecStart=/usr/bin/napos --trial ${NAPOS_DATA_DIR} --fullscreen" in unit
        assert 'Environment="NAPOS_DATA_DIR=%h/.local/share/napos/till"' in unit
        assert "NAPOS_DATA_DIR=%h/" in unit
        assert "till.key" not in unit
        assert "PRAGMA key" not in unit

    # Verify Debian starter metadata
    deb_control = (ROOT / "packaging" / "debian" / "control").read_text(encoding="utf-8")
    assert f"Source: {name}" in deb_control
    assert f"Package: {name}" in deb_control
    deb_changelog = (ROOT / "packaging" / "debian" / "changelog").read_text(encoding="utf-8")
    assert deb_changelog.startswith(f"{name} ({version}-")
    deb_rules = (ROOT / "packaging" / "debian" / "rules").read_text(encoding="utf-8")
    assert "napos-kiosk.service" in deb_rules

    # Verify Arch starter PKGBUILD
    pkgbuild = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    assert f"pkgname={name}" in pkgbuild
    assert f"pkgver={version}" in pkgbuild
    assert f"license=('{license_id}')" in pkgbuild
    assert "napos-kiosk.service" in pkgbuild

    # Verify Fedora starter RPM spec
    spec = (ROOT / "packaging" / "fedora" / "not-another-pos.spec").read_text(encoding="utf-8")
    assert f"Name:           {name}" in spec
    assert f"Version:        {version}" in spec
    assert f"License:        {license_id}" in spec
    assert "napos-kiosk.service" in spec

    # Verify Windows 10/11 installer and Startup template
    ps1 = (ROOT / "packaging" / "windows" / "install-kiosk.ps1").read_text(encoding="utf-8")
    assert "--trial" in ps1 and "--fullscreen" in ps1
    assert "LOCALAPPDATA" in ps1
    assert "Startup" in ps1

    cmd = (ROOT / "packaging" / "windows" / "napos-kiosk-startup.cmd").read_text(encoding="utf-8")
    assert "--trial" in cmd and "--fullscreen" in cmd
    assert "LOCALAPPDATA" in cmd


def _load_windows_supervisor() -> ModuleType:
    path = ROOT / "packaging" / "windows" / "napos-kiosk-watch.pyw"
    loader = importlib.machinery.SourceFileLoader("napos_kiosk_watch", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_windows_kiosk_supervisor_clean_exit_does_not_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _load_windows_supervisor()
    assert supervisor.RESTART_DELAY_SECONDS == 3.0

    commands: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run(command: list[str], *, check: bool = False) -> subprocess.CompletedProcess[bytes]:
        assert check is False
        commands.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)

    code = supervisor.supervise(["--trial", r"C:\Users\till\AppData\Local\napos\till", "--fullscreen"])

    assert code == 0
    assert commands == [
        [sys.executable, "-I", "-m", "napos", "--trial", r"C:\Users\till\AppData\Local\napos\till", "--fullscreen"]
    ]
    assert sleeps == []


def test_windows_kiosk_supervisor_restarts_after_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _load_windows_supervisor()

    return_codes = iter([4294967295, 3221225477, 0])  # killed, then an access violation
    commands: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run(command: list[str], *, check: bool = False) -> subprocess.CompletedProcess[bytes]:
        assert check is False
        commands.append(command)
        return subprocess.CompletedProcess(command, next(return_codes))

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)

    code = supervisor.supervise(
        ["--trial", r"C:\till", "--fullscreen"],
        executable=r"C:\Program\napos-runtime\pythonw.exe",
    )

    assert code == 0
    assert (
        commands
        == [[r"C:\Program\napos-runtime\pythonw.exe", "-I", "-m", "napos", "--trial", r"C:\till", "--fullscreen"]] * 3
    )
    assert sleeps == [3.0, 3.0]


def test_windows_kiosk_supervisor_does_not_restart_a_till_that_could_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _load_windows_supervisor()
    commands: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run(command: list[str], *, check: bool = False) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)

    assert supervisor.supervise(["--trial", r"C:\till"]) == 3
    assert len(commands) == 1 and sleeps == []


def test_windows_kiosk_supervisor_gives_up_on_a_till_that_dies_at_every_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _load_windows_supervisor()
    sleeps: list[float] = []
    gave_up: list[bool] = []
    monkeypatch.setattr(supervisor.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1))
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)
    monkeypatch.setattr(supervisor, "give_up", lambda: gave_up.append(True))

    assert supervisor.supervise(["--trial", r"C:\till"]) == 1
    assert gave_up == [True] and len(sleeps) == supervisor.MAX_QUICK_RUNS - 1


def test_windows_installer_supervisor_and_cli_wrapper_packaging() -> None:
    watch = (ROOT / "packaging" / "windows" / "napos-kiosk-watch.pyw").read_text(encoding="utf-8")
    assert "till.key" not in watch
    assert "PRAGMA key" not in watch

    cli_cmd = (ROOT / "packaging" / "windows" / "napos.cmd").read_text(encoding="utf-8")
    assert cli_cmd.splitlines() == [
        "@echo off",
        '"%~dp0napos-runtime\\python.exe" -I -m napos %*',
    ]
    assert "till.key" not in cli_cmd
    assert "PRAGMA key" not in cli_cmd

    iss = (ROOT / "packaging" / "windows" / "napos.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert "ChangesEnvironment=yes" in iss
    assert "HKEY_LOCAL_MACHINE" not in iss
    assert "HKLM" not in iss
    assert "function TillIsRunning(): Boolean;" in iss
    assert (
        'Name: "{userprograms}\\Not Another POS"; Filename: "{app}\\napos-runtime\\pythonw.exe"; '
        'Parameters: "-I -m napos --trial ""{localappdata}\\napos\\till"""; WorkingDir: "{app}"'
    ) in iss
    assert (
        'Name: "{userstartup}\\Not Another POS"; Filename: "{app}\\napos-runtime\\pythonw.exe"; '
        'Parameters: "-I ""{app}\\napos-kiosk-watch.pyw"" --trial ""{localappdata}\\napos\\till"" --fullscreen"; '
        'WorkingDir: "{app}"; Tasks: kiosk'
    ) in iss
    assert "HKEY_CURRENT_USER, 'Environment', 'Path'" in iss
    assert "CurStepChanged" in iss
    assert "CurUninstallStepChanged" in iss
    assert "till.key" not in iss
    assert "PRAGMA key" not in iss

    build_ps1 = (ROOT / "packaging" / "ci" / "build-windows.ps1").read_text(encoding="utf-8")
    assert 'Copy-Item "$root\\packaging\\windows\\napos-kiosk-watch.pyw" $payload' in build_ps1
    assert 'Copy-Item "$root\\packaging\\windows\\napos.cmd" $payload' in build_ps1


def test_windows_kiosk_supervisor_logs_crash_exits_and_not_final_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = _load_windows_supervisor()
    log_dir = tmp_path / "trial" / "logs"

    # Clean exit (0) and could-not-start (3) must not write crash-exit records.
    for final_code in (0, 3):
        monkeypatch.setattr(
            supervisor.subprocess,
            "run",
            lambda command, *, check=False, code=final_code: subprocess.CompletedProcess(command, code),
        )
        assert supervisor.supervise(["--trial", str(tmp_path / "trial")], log_dir=log_dir) == final_code
    assert not (log_dir / "supervisor.log").exists()

    # Non-0 and non-3 exits append crash-exit records with UTC timestamp, exit code, duration, and quick count.
    return_codes = iter([1, 3221225477, 0])
    sleeps: list[float] = []
    monkeypatch.setattr(
        supervisor.subprocess,
        "run",
        lambda command, *, check=False: subprocess.CompletedProcess(command, next(return_codes)),
    )
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)

    code = supervisor.supervise(["--trial", str(tmp_path / "trial")], log_dir=log_dir)
    assert code == 0
    assert sleeps == [supervisor.RESTART_DELAY_SECONDS, supervisor.RESTART_DELAY_SECONDS]

    log_file = log_dir / "supervisor.log"
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert "exit_code=1 " in lines[0]
    assert "quick_restarts=1/5 action=restart" in lines[0]
    assert "exit_code=3221225477 " in lines[1]
    assert "quick_restarts=2/5 action=restart" in lines[1]


def test_windows_kiosk_supervisor_rotates_bounded_log_and_give_up_mentions_log_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import stat

    supervisor = _load_windows_supervisor()
    log_dir = tmp_path / "trial" / "logs"

    for index in range(8):
        supervisor.record_crash_exit(
            log_dir,
            exit_code=1,
            run_seconds=1.5,
            quick_restarts=index + 1,
            action="restart",
            max_bytes=120,
            backup_count=2,
        )

    assert (log_dir / "supervisor.log").is_file()
    assert (log_dir / "supervisor.log.1").is_file()
    assert (log_dir / "supervisor.log.2").is_file()
    assert not (log_dir / "supervisor.log.3").exists()
    if os.name != "nt":
        assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((log_dir / "supervisor.log").stat().st_mode) == 0o600
        assert stat.S_IMODE((log_dir / "supervisor.log.1").stat().st_mode) == 0o600

    # After MAX_QUICK_RUNS crashes, give_up() message points to the log folder.
    sleeps: list[float] = []
    monkeypatch.setattr(
        supervisor.subprocess,
        "run",
        lambda command, *, check=False: subprocess.CompletedProcess(command, 2),
    )
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)
    shown: list[str] = []
    monkeypatch.setattr(supervisor, "give_up", lambda: shown.append(supervisor.give_up_message()))

    assert supervisor.supervise(["--trial", str(tmp_path / "trial")]) == 2
    assert len(shown) == 1
    assert str(log_dir) in shown[0]
    lines = (log_dir / "supervisor.log").read_text(encoding="utf-8").splitlines()
    assert lines[-1].endswith("quick_restarts=5/5 action=give_up")
