"""Tests for --fullscreen CLI launch, mode-aware window titles, and packaging files."""

from __future__ import annotations

import configparser
import gc
import importlib.machinery
import importlib.util
import json
import logging
import os
import re
import shutil
import signal
import site
import stat
import subprocess
import sys
import time
import tomllib
import warnings
from pathlib import Path
from types import ModuleType

import pytest
from PySide6.QtCore import QRect, QSocketNotifier, Qt, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import open_past_setup

from napos import __main__ as start
from napos import demo
from napos.data import database
from napos.services.till import open_trial
from napos.ui.controller import Controller
from napos.ui.window import make_view

ROOT = Path(__file__).resolve().parent.parent


def test_clerk_fullscreen_covers_the_output_and_only_xcb_stays_above_the_panel() -> None:
    """Issue #428: request the full output. Stay-on-top is X11 only, and it drops when leaving fullscreen."""
    from napos.ui.window import clerk_fullscreen_flags

    plain = Qt.WindowType.Window
    above = plain | Qt.WindowType.WindowStaysOnTopHint
    assert clerk_fullscreen_flags("xcb", plain, fullscreen=True) & Qt.WindowType.WindowStaysOnTopHint
    assert not (clerk_fullscreen_flags("wayland", plain, fullscreen=True) & Qt.WindowType.WindowStaysOnTopHint)
    assert not (clerk_fullscreen_flags("offscreen", above, fullscreen=False) & Qt.WindowType.WindowStaysOnTopHint)
    assert not (clerk_fullscreen_flags("xcb", above, fullscreen=False) & Qt.WindowType.WindowStaysOnTopHint)


def test_present_clerk_window_covers_output_and_raises_only_on_xcb(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped presenter uses full-screen geometry and never raises the customer path."""
    from napos.ui import window as window_mod

    class Screen:
        def geometry(self) -> QRect:
            return QRect(10, 20, 1920, 1080)

    class View:
        def __init__(self) -> None:
            self._flags = Qt.WindowType.Window
            self.geometry: QRect | None = None
            self.shown = ""

        def screen(self) -> Screen:
            return Screen()

        def flags(self) -> Qt.WindowType:
            return self._flags

        def setFlags(self, flags: Qt.WindowType) -> None:
            self._flags = flags

        def setGeometry(self, rect: QRect) -> None:
            self.geometry = QRect(rect)

        def showFullScreen(self) -> None:
            self.shown = "full"

        def showMaximized(self) -> None:
            self.shown = "max"

    monkeypatch.setattr(window_mod.QGuiApplication, "instance", staticmethod(lambda: None))
    before_app = View()
    window_mod.present_clerk_window(before_app, fullscreen=True)
    assert before_app.geometry == QRect(10, 20, 1920, 1080)
    assert before_app.shown == "full"
    assert not (before_app.flags() & Qt.WindowType.WindowStaysOnTopHint)

    class Named:
        pass

    def use_platform(name: str) -> None:
        monkeypatch.setattr(window_mod.QGuiApplication, "instance", staticmethod(lambda: Named()))
        monkeypatch.setattr(window_mod.QGuiApplication, "platformName", staticmethod(lambda: name))

    use_platform("xcb")
    xcb = View()
    window_mod.present_clerk_window(xcb, fullscreen=True)
    assert xcb.geometry == QRect(10, 20, 1920, 1080)
    assert xcb.shown == "full"
    assert xcb.flags() & Qt.WindowType.WindowStaysOnTopHint
    window_mod.present_clerk_window(xcb, fullscreen=False)
    assert xcb.shown == "max"
    assert not (xcb.flags() & Qt.WindowType.WindowStaysOnTopHint)

    use_platform("wayland")
    wayland = View()
    window_mod.present_clerk_window(wayland, fullscreen=True)
    assert wayland.geometry == QRect(10, 20, 1920, 1080)
    assert wayland.shown == "full"
    assert not (wayland.flags() & Qt.WindowType.WindowStaysOnTopHint)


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
    demo_controller = Controller()
    demo_view = make_view(demo_controller)
    try:
        assert demo_view.title() == "Not Another POS (demo)"
        assert (demo_view.width(), demo_view.height()) == (1024, 768)
    finally:
        demo_view.setSource(QUrl())
        demo_view.close()
        demo_controller.till.close()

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

    class FakeScreen:
        def geometry(self) -> QRect:
            return QRect(0, 0, 1920, 1080)

    class FakeView:
        def __init__(self) -> None:
            self._flags = Qt.WindowType.Window

        def show(self) -> None:
            calls.append("show")

        def showMaximized(self) -> None:
            calls.append("showMaximized")

        def showFullScreen(self) -> None:
            calls.append("showFullScreen")

        def screen(self) -> FakeScreen:
            return FakeScreen()

        def setGeometry(self, rect: QRect) -> None:
            calls.append(f"setGeometry:{rect.x()},{rect.y()},{rect.width()}x{rect.height()}")

        def flags(self) -> Qt.WindowType:
            return self._flags

        def setFlags(self, flags: Qt.WindowType) -> None:
            self._flags = flags
            calls.append("setFlags")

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

    # present_clerk_window reads napos.ui.window.QGuiApplication, not the fake app
    # installed on napos.__main__. Pin the platform the same way as
    # test_present_clerk_window so a live xcb or offscreen app cannot change
    # the recorded order. On xcb the shipped function sets flags before geometry.
    from napos.ui import window as window_mod

    class _PinnedPlatform:
        pass

    monkeypatch.setattr(window_mod.QGuiApplication, "instance", staticmethod(lambda: _PinnedPlatform()))
    monkeypatch.setattr(window_mod.QGuiApplication, "platformName", staticmethod(lambda: "xcb"))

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
    if expected_method == "showFullScreen":
        assert calls == [
            "setFlags",
            "setGeometry:0,0,1920x1080",
            "showFullScreen",
            "exec",
            "setSource:",
        ]
    else:
        assert calls == ["showMaximized", "exec", "setSource:"]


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

        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str  # type: ignore[assignment]
        parser.read_string(unit)
        assert parser["Unit"]["StartLimitIntervalSec"] == "60"
        assert parser["Unit"]["StartLimitBurst"] == "5"
        assert "StartLimitIntervalSec" not in parser["Service"]
        assert "StartLimitBurst" not in parser["Service"]
        assert parser["Service"]["Restart"] == "on-failure"
        assert parser["Service"]["RestartSec"] == "3"
        assert parser["Service"]["RestartPreventExitStatus"] == "3"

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

    # Verify exact == pins for all runtime dependencies in pyproject.toml
    runtime_deps = project["dependencies"]
    assert runtime_deps, "Expected runtime dependencies in pyproject.toml"
    for dep in runtime_deps:
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9._+-]+", dep), (
            f"Runtime dependency must use an exact == pin: {dep}"
        )
    assert "argon2-cffi==25.1.0" in runtime_deps

    # Verify Windows 10/11 installer and Startup template
    ps1 = (ROOT / "packaging" / "windows" / "install-kiosk.ps1").read_text(encoding="utf-8")
    assert "--trial" in ps1 and "--fullscreen" in ps1
    assert "LOCALAPPDATA" in ps1
    assert "Startup" in ps1
    assert "--upgrade pip" not in ps1
    assert "Get-Command uv" in ps1
    assert "--locked" in ps1 and "--require-hashes" in ps1 and "--only-binary=:all:" in ps1
    assert "--disable-pip-version-check --force-reinstall --only-binary=:all: --require-hashes" in ps1
    assert "-I -m pip" in ps1 and "--no-deps" in ps1
    assert "*.whl" in ps1
    assert 'notlike "not_another_pos-*.whl"' in ps1
    assert "pip --isolated check" in ps1 and "import napos.__main__" in ps1

    cmd = (ROOT / "packaging" / "windows" / "napos-kiosk-startup.cmd").read_text(encoding="utf-8")
    assert "--trial" in cmd and "--fullscreen" in cmd
    assert "LOCALAPPDATA" in cmd
    assert "NAPOS_PYTHONW" in cmd and "NAPOS_EXE" not in cmd
    assert ">&2" in cmd
    for script in (cmd, ps1):
        assert "pythonw.exe" in script and "-I -m napos --trial" in script
    assert "napos-gui" not in cmd and "exit /b 1" in cmd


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

    def fake_run(command: list[str], *, check: bool = False, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if kwargs.get("capture_output"):
            return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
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


def test_windows_kiosk_supervisor_restarts_after_nonzero_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _load_windows_supervisor()

    return_codes = iter([4294967295, 3221225477, 0])  # killed, then an access violation
    commands: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run(command: list[str], *, check: bool = False, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if kwargs.get("capture_output"):
            return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
        assert check is False
        commands.append(command)
        return subprocess.CompletedProcess(command, next(return_codes))

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)

    code = supervisor.supervise(
        ["--trial", r"C:\till", "--fullscreen"],
        executable=r"C:\Program\napos-runtime\pythonw.exe",
        log_dir=tmp_path / "logs",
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

    def fake_run(command: list[str], *, check: bool = False, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if kwargs.get("capture_output"):
            return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
        commands.append(command)
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(supervisor.subprocess, "run", fake_run)
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)

    assert supervisor.supervise(["--trial", r"C:\till"]) == 3
    assert len(commands) == 1 and sleeps == []


def test_windows_kiosk_supervisor_gives_up_on_a_till_that_dies_at_every_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = _load_windows_supervisor()
    sleeps: list[float] = []
    gave_up: list[bool] = []
    monkeypatch.setattr(supervisor.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1))
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)
    monkeypatch.setattr(supervisor, "give_up", lambda: gave_up.append(True))

    assert supervisor.supervise(["--trial", r"C:\till"], log_dir=tmp_path / "logs") == 1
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
            lambda command, *, check=False, code=final_code, **kwargs: (
                subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
                if kwargs.get("capture_output")
                else subprocess.CompletedProcess(command, code)
            ),
        )
        assert supervisor.supervise(["--trial", str(tmp_path / "trial")], log_dir=log_dir) == final_code
    assert not (log_dir / "supervisor.log").exists()

    # Non-0 and non-3 exits append crash-exit records with UTC timestamp, exit code, duration, and quick count.
    return_codes = iter([1, 3221225477, 0])
    sleeps: list[float] = []

    def fake_crash_run(
        command: list[str], *, check: bool = False, **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        if kwargs.get("capture_output"):
            return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
        return subprocess.CompletedProcess(command, next(return_codes))

    monkeypatch.setattr(supervisor.subprocess, "run", fake_crash_run)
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
        lambda command, *, check=False, **kwargs: (
            subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
            if kwargs.get("capture_output")
            else subprocess.CompletedProcess(command, 2)
        ),
    )
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)
    shown: list[str] = []
    monkeypatch.setattr(supervisor, "give_up", lambda: shown.append(supervisor.give_up_message()))

    assert supervisor.supervise(["--trial", str(tmp_path / "trial")]) == 2
    assert len(shown) == 1
    assert str(log_dir) in shown[0]
    lines = (log_dir / "supervisor.log").read_text(encoding="utf-8").splitlines()
    assert lines[-1].endswith("quick_restarts=5/5 action=give_up")


def test_windows_kiosk_supervisor_handles_missing_captured_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.data import permissions

    supervisor = _load_windows_supervisor()
    monkeypatch.setattr(supervisor.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 0))

    assert supervisor._run_windows_tool("whoami.exe", "/user", "/fo", "csv", "/nh") == ""
    supervisor._fallback_windows_acl(tmp_path / "logs", "(OI)(CI)(F)")
    assert permissions._run("whoami.exe", "/user", "/fo", "csv", "/nh") == ""


def test_windows_kiosk_supervisor_restrict_path_skips_acl_fallback_on_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor = _load_windows_supervisor()
    tool_calls: list[tuple[str, tuple[str, ...]]] = []

    def fail_if_called(tool: str, *arguments: str) -> str:
        tool_calls.append((tool, arguments))
        return ""

    monkeypatch.setattr(supervisor, "_run_windows_tool", fail_if_called)
    monkeypatch.setattr(supervisor.os, "name", "nt")

    target_file = tmp_path / "target.txt"
    target_file.write_text("secret", encoding="utf-8")
    link_file = tmp_path / "link.txt"
    try:
        link_file.symlink_to(target_file)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks symbolic link privilege")
        raise

    target_dir = tmp_path / "target-dir"
    target_dir.mkdir()
    link_dir = tmp_path / "link-dir"
    try:
        link_dir.symlink_to(target_dir, target_is_directory=True)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks symbolic link privilege")
        raise

    supervisor._restrict_path(link_file, is_dir=False)
    supervisor._restrict_path(link_dir, is_dir=True)
    supervisor._fallback_windows_acl(link_file, "(F)")
    supervisor._fallback_windows_acl(link_dir, "(OI)(CI)(F)")

    assert tool_calls == []


def test_windows_kiosk_supervisor_rejects_symlinked_log_paths_and_backups(tmp_path: Path) -> None:
    supervisor = _load_windows_supervisor()

    # Symlinked supervisor.log must not be written to.
    log_dir = tmp_path / "trial" / "logs"
    log_dir.mkdir(parents=True)
    victim = tmp_path / "victim.log"
    victim.write_text("original\n", encoding="utf-8")
    try:
        (log_dir / "supervisor.log").symlink_to(victim)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks symbolic link privilege")
        raise

    assert (
        supervisor.record_crash_exit(log_dir, exit_code=1, run_seconds=1.0, quick_restarts=1, action="restart") is None
    )
    assert victim.read_text(encoding="utf-8") == "original\n"

    # Symlinked log_dir must not be used.
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    linked_log_dir = tmp_path / "linked-logs"
    try:
        linked_log_dir.symlink_to(outside_dir, target_is_directory=True)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks symbolic link privilege")
        raise
    assert (
        supervisor.record_crash_exit(linked_log_dir, exit_code=1, run_seconds=1.0, quick_restarts=1, action="restart")
        is None
    )
    assert list(outside_dir.iterdir()) == []

    # Symlinked log_dir.parent must not be used.
    outside_parent = tmp_path / "outside-parent"
    outside_parent.mkdir()
    linked_parent = tmp_path / "linked-parent"
    try:
        linked_parent.symlink_to(outside_parent, target_is_directory=True)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks symbolic link privilege")
        raise
    assert (
        supervisor.record_crash_exit(
            linked_parent / "logs", exit_code=1, run_seconds=1.0, quick_restarts=1, action="restart"
        )
        is None
    )
    assert not (outside_parent / "logs").exists()

    # Symlinked rotation backup must abort rotation without touching victim.
    rot_dir = tmp_path / "rot-trial" / "logs"
    rot_dir.mkdir(parents=True)
    (rot_dir / "supervisor.log").write_text("x" * 200, encoding="utf-8")
    try:
        (rot_dir / "supervisor.log.1").symlink_to(victim)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account lacks symbolic link privilege")
        raise
    oldest = rot_dir / "supervisor.log.2"
    oldest.write_bytes(b"history")
    assert (
        supervisor.record_crash_exit(
            rot_dir, exit_code=1, run_seconds=1.0, quick_restarts=1, action="restart", max_bytes=50, backup_count=2
        )
        is None
    )
    assert oldest.read_bytes() == b"history"
    assert victim.read_text(encoding="utf-8") == "original\n"


def test_windows_verify_script_filters_child_processes_by_till_command() -> None:
    verify_windows = (ROOT / "packaging" / "ci" / "verify-windows.ps1").read_text(encoding="utf-8")
    match = re.search(
        r"function Wait-ChildTillWindow\s*\{(?P<body>.*?)\n\}\r?\n",
        verify_windows,
        re.DOTALL,
    )
    assert match is not None
    body = match.group("body")
    assert "Win32_Process" in body
    assert '$_.Name -ieq "pythonw.exe"' in body
    assert "-not [string]::IsNullOrWhiteSpace($_.CommandLine)" in body

    pattern_match = re.search(r"\$_\.CommandLine\s+-match\s+'(?P<pattern>[^']+)'", body)
    assert pattern_match is not None
    cmd_re = re.compile(pattern_match.group("pattern"), re.IGNORECASE)

    assert cmd_re.search(
        r'"C:\Users\runner\AppData\Local\Programs\Not Another POS\napos-runtime\pythonw.exe" -I -m napos'
    )
    assert cmd_re.search(r'"C:\Program Files\Not Another POS\napos-runtime\pythonw.exe" -I -m napos --fullscreen')
    assert cmd_re.search(r'"C:\app\pythonw.exe" -I -m napos --trial C:\temp\trial')
    assert not cmd_re.search(r'"C:\Windows\System32\whoami.exe" /user /fo csv /nh')
    assert not cmd_re.search(r'"C:\Windows\System32\icacls.exe" C:\logs /inheritance:r')
    assert not cmd_re.search(r'"C:\app\pythonw.exe" -I "C:\app\napos-kiosk-watch.pyw"')
    assert not cmd_re.search(r'"C:\app\pythonw.exe" -I -m napos_other')

    # Keep the finally cleanup loop unfiltered so all stray children of the supervisor are terminated.
    assert (
        'foreach ($stray in @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($supervisor.Id)"))'
        in verify_windows
    )


def test_linux_install_runtime_and_verify_scripts_use_python_isolated_mode() -> None:
    install_runtime = (ROOT / "packaging" / "linux" / "install-runtime.sh").read_text(encoding="utf-8")
    assert "exec /usr/bin/python3 -I -c" in install_runtime
    assert 'runpy.run_module("napos", run_name="__main__", alter_sys=True)' in install_runtime
    assert "PYTHONPATH" not in install_runtime
    assert " -P " not in install_runtime

    verify_linux = (ROOT / "packaging" / "ci" / "verify-linux.sh").read_text(encoding="utf-8")
    assert " -P" not in verify_linux
    assert "usercustomize.py" in verify_linux
    assert "PYTHONUSERBASE=" in verify_linux
    assert "PYTHONPATH=" in verify_linux
    assert "/usr/bin/napos-gui" in verify_linux


def _parse_freedesktop_exec(raw_value: str) -> list[str]:
    """Parse a FreeDesktop Desktop Entry Exec value per the Desktop Entry Spec."""
    # Step 1: General string value unescaping (\s, \n, \t, \r, \\ only).
    string_escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    unescaped: list[str] = []
    index = 0
    while index < len(raw_value):
        char = raw_value[index]
        if char == "\\":
            index += 1
            if index >= len(raw_value) or raw_value[index] not in string_escapes:
                raise ValueError(f"Invalid Desktop Entry string escape at index {index - 1}: {raw_value!r}")
            unescaped.append(string_escapes[raw_value[index]])
        else:
            unescaped.append(char)
        index += 1
    value = "".join(unescaped)

    # Step 2: Exec key tokenization and double-quote unescaping.
    reserved_unquoted = set(" \t\n\"'\\><~|&;$*?()#`")
    escapable_in_quotes = {'"', "`", "$", "\\"}
    argv: list[str] = []
    current: list[str] = []
    in_token = False
    in_quotes = False
    index = 0
    while index < len(value):
        char = value[index]
        if in_quotes:
            if char == '"':
                in_quotes = False
            elif char == "\\":
                index += 1
                if index >= len(value) or value[index] not in escapable_in_quotes:
                    raise ValueError(f"Invalid Exec quoted escape at index {index - 1}: {value!r}")
                current.append(value[index])
            elif char in {"`", "$"}:
                raise ValueError(f"Unescaped {char!r} inside Exec double quotes: {value!r}")
            else:
                current.append(char)
        elif char in {" ", "\t"}:
            if in_token:
                argv.append("".join(current))
                current = []
                in_token = False
        elif char == '"':
            in_quotes = True
            in_token = True
        elif char in reserved_unquoted:
            raise ValueError(f"Reserved character {char!r} outside double quotes in Exec: {value!r}")
        else:
            current.append(char)
            in_token = True
        index += 1

    if in_quotes:
        raise ValueError(f"Unterminated double quote in Exec: {value!r}")
    if in_token:
        argv.append("".join(current))
    return argv


def test_linux_desktop_entry_metadata_quoting_and_package_wiring(tmp_path: Path) -> None:
    desktop_path = ROOT / "packaging" / "linux" / "napos.desktop"
    assert desktop_path.is_file(), f"Missing shared Linux desktop entry: {desktop_path}"

    raw_text = desktop_path.read_text(encoding="utf-8")
    for forbidden in ("till.key", "PRAGMA key", "recovery", "--fullscreen", "napos-kiosk.service"):
        assert forbidden not in raw_text

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string(raw_text)
    assert parser.sections() == ["Desktop Entry"]

    entry = parser["Desktop Entry"]
    assert entry["Type"] == "Application"
    assert entry["Version"] == "1.0"
    assert entry["Name"] == "Not Another POS"
    assert entry["GenericName"] == "Point of Sale"
    assert entry["Comment"] == "Offline point of sale for small shops and market stalls"
    assert entry["TryExec"] == "/usr/bin/napos-gui"
    assert entry["Terminal"] == "false"
    assert entry["StartupNotify"] == "true"
    assert entry["Categories"] == "Office;Finance;"

    exec_argv = _parse_freedesktop_exec(entry["Exec"])
    assert exec_argv == [
        "/bin/sh",
        "-c",
        'exec /usr/bin/napos-gui --trial "${XDG_DATA_HOME:-$HOME/.local/share}/napos/till"',
    ]

    if sys.platform != "win32":
        stub = tmp_path / "stub-napos-gui"
        stub.write_text(
            f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        test_argv = [exec_argv[0], exec_argv[1], exec_argv[2].replace("/usr/bin/napos-gui", f'"{stub}"')]

        home_dir = tmp_path / "shop owner home"
        xdg_dir = tmp_path / "custom xdg data"
        cases = [
            ({"HOME": str(home_dir)}, ["--trial", f"{home_dir}/.local/share/napos/till"]),
            ({"HOME": str(home_dir), "XDG_DATA_HOME": ""}, ["--trial", f"{home_dir}/.local/share/napos/till"]),
            ({"HOME": str(home_dir), "XDG_DATA_HOME": str(xdg_dir)}, ["--trial", f"{xdg_dir}/napos/till"]),
        ]
        for env, expected_args in cases:
            run = subprocess.run(test_argv, env=env, check=False, capture_output=True, text=True)
            assert run.returncode == 0, run.stderr
            assert json.loads(run.stdout) == expected_args

    # Confirm all three Linux package definitions install napos.desktop with mode 0644 and preserve kiosk invariants.
    deb_rules = (ROOT / "packaging" / "debian" / "rules").read_text(encoding="utf-8")
    assert "install -Dm644 packaging/linux/napos.desktop" in deb_rules
    assert "debian/not-another-pos/usr/share/applications/napos.desktop" in deb_rules
    assert "dh_installsystemduser --no-enable" in deb_rules

    pkgbuild = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    assert "install -Dm644 packaging/linux/napos.desktop" in pkgbuild
    assert '"${pkgdir}/usr/share/applications/napos.desktop"' in pkgbuild

    spec = (ROOT / "packaging" / "fedora" / "not-another-pos.spec").read_text(encoding="utf-8")
    assert "install -Dm644 packaging/linux/napos.desktop %{buildroot}%{_datadir}/applications/napos.desktop" in spec
    files_section = spec.split("%files", maxsplit=1)[1].split("%changelog", maxsplit=1)[0]
    assert "%{_datadir}/applications/napos.desktop" in files_section

    verify_linux = (ROOT / "packaging" / "ci" / "verify-linux.sh").read_text(encoding="utf-8")
    assert "/usr/share/applications/napos.desktop" in verify_linux
    assert "644" in verify_linux
    assert "/usr/bin/napos-gui --trial" in verify_linux
    assert "test ! -L /etc/systemd/user/graphical-session.target.wants/napos-kiosk.service" in verify_linux


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell launcher")
def test_linux_install_runtime_generated_launchers_isolate_env_and_forward_args(tmp_path: Path) -> None:
    staging_root = tmp_path / "staging"
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    (wheelhouse / "requirements.txt").write_text("", encoding="utf-8")
    app_wheel = tmp_path / "not_another_pos-0.0.1-py3-none-any.whl"
    app_wheel.write_bytes(b"")

    true_bin = shutil.which("true")
    assert true_bin is not None
    result = subprocess.run(
        [
            "sh",
            str(ROOT / "packaging" / "linux" / "install-runtime.sh"),
            true_bin,
            str(staging_root),
            str(wheelhouse),
            str(app_wheel),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    fake_runtime = tmp_path / "runtime"
    (fake_runtime / "napos").mkdir(parents=True)
    (fake_runtime / "napos" / "__init__.py").write_text("", encoding="utf-8")
    (fake_runtime / "napos" / "__main__.py").write_text(
        "import json, sys\nprint(json.dumps({'argv': sys.argv, 'path': sys.path, 'isolated': sys.flags.isolated}))\n",
        encoding="utf-8",
    )

    # Prefer the base interpreter outside any virtualenv so PYTHONUSERBASE would be loaded without -I.
    base_python = Path(sys.base_prefix) / "bin" / "python3"
    python_bin = str(base_python) if base_python.is_file() else sys.executable

    poison_userbase = tmp_path / "poison-userbase"
    user_site_out = subprocess.run(
        [python_bin, "-c", "import site; print(site.getusersitepackages())"],
        env={**os.environ, "PYTHONUSERBASE": str(poison_userbase)},
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    user_site = Path(user_site_out)
    user_site.mkdir(parents=True, exist_ok=True)
    (user_site / "usercustomize.py").write_text(
        'raise SystemExit("usercustomize.py should not run under -I")\n',
        encoding="utf-8",
    )

    poison_pythonpath = tmp_path / "poison-pythonpath"
    (poison_pythonpath / "napos").mkdir(parents=True)
    (poison_pythonpath / "napos" / "__init__.py").write_text(
        'raise SystemExit("PYTHONPATH napos should not import under -I")\n',
        encoding="utf-8",
    )
    (poison_pythonpath / "napos" / "__main__.py").write_text(
        'raise SystemExit("PYTHONPATH napos.__main__ should not run under -I")\n',
        encoding="utf-8",
    )

    cli_flags = ["--trial", str(tmp_path / "till"), "--fullscreen"]
    for name in ("napos", "napos-gui"):
        launcher = staging_root / "usr" / "bin" / name
        assert launcher.is_file()
        assert stat.S_IMODE(launcher.stat().st_mode) == 0o755

        script = launcher.read_text(encoding="utf-8")
        assert "/usr/bin/python3 -I" in script
        assert "PYTHONPATH" not in script
        assert " -P " not in script

        # Point the generated wrapper at the test interpreter and fake runtime to verify runtime behavior.
        executable_copy = tmp_path / f"test-{name}"
        executable_copy.write_text(
            script.replace("/usr/bin/python3", python_bin).replace("/usr/lib/napos-runtime", str(fake_runtime)),
            encoding="utf-8",
        )
        executable_copy.chmod(0o755)

        env = {
            **os.environ,
            "PYTHONUSERBASE": str(poison_userbase),
            "PYTHONPATH": str(poison_pythonpath),
        }
        run = subprocess.run(
            [str(executable_copy), *cli_flags],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        assert run.returncode == 0, run.stderr
        payload = json.loads(run.stdout)
        assert payload["isolated"] == 1
        assert payload["argv"][0] == str(fake_runtime / "napos" / "__main__.py")
        assert payload["argv"][1:] == cli_flags
        assert payload["path"][0] == str(fake_runtime)
        assert str(poison_pythonpath) not in payload["path"]
        assert str(user_site) not in payload["path"]
        assert site.getusersitepackages() not in payload["path"]


def test_locked_runtime_dependencies_use_pyside6_essentials_only() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared_deps = pyproject["project"]["dependencies"]
    declared_names = {
        re.sub(r"[-_.]+", "-", re.split(r"[<>=!~;\s\[]", dep, maxsplit=1)[0]).lower() for dep in declared_deps
    }
    assert "pyside6-essentials" in declared_names
    assert "pyside6" not in declared_names

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages_by_name = {re.sub(r"[-_.]+", "-", pkg["name"]).lower(): pkg for pkg in lock["package"]}

    forbidden = {"pyside6", "pyside6-webengine", "pyside6-addons", "pyside6-pdf"}
    assert declared_names.isdisjoint(forbidden)
    pending = ["not-another-pos"]
    reachable: set[str] = set()
    while pending:
        name = pending.pop()
        if name not in reachable:
            reachable.add(name)
            pending.extend(dep["name"] for dep in packages_by_name[name].get("dependencies", []))
    assert {"pyside6-essentials", "shiboken6"} <= reachable
    unexpected = sorted(forbidden & packages_by_name.keys())
    assert not unexpected, f"Unexpected PySide6 packages in uv.lock: {unexpected}"

    for required in ("pyside6-essentials", "shiboken6"):
        assert required in packages_by_name, f"Missing {required} in uv.lock"
        wheels = packages_by_name[required].get("wheels", [])
        assert wheels, f"Expected wheel entries for {required} in uv.lock"
        assert all(wheel.get("hash") for wheel in wheels), f"Missing wheel hashes for {required} in uv.lock"


def test_locked_build_dependencies_and_packaging_build_hash_enforcement() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["dependency-groups"]["build"] == ["hatchling"]
    assert pyproject["build-system"]["requires"] == ["hatchling"]

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages_by_name = {re.sub(r"[-_.]+", "-", pkg["name"]).lower(): pkg for pkg in lock["package"]}
    assert "hatchling" in packages_by_name, "Missing hatchling in uv.lock"
    hatchling_wheels = packages_by_name["hatchling"].get("wheels", [])
    assert hatchling_wheels, "Expected wheel entries for hatchling in uv.lock"
    assert all(wheel.get("hash") for wheel in hatchling_wheels), "Missing wheel hashes for hatchling in uv.lock"

    root_pkg = packages_by_name["not-another-pos"]
    runtime_dep_names = {dep["name"] for dep in root_pkg.get("dependencies", [])}
    assert "hatchling" not in runtime_dep_names
    build_group_deps = {dep["name"] for dep in root_pkg.get("dev-dependencies", {}).get("build", [])}
    assert "hatchling" in build_group_deps

    for rel_path in (
        "packaging/ci/build-deb.sh",
        "packaging/ci/build-windows.ps1",
        "packaging/windows/install-kiosk.ps1",
    ):
        script = (ROOT / rel_path).read_text(encoding="utf-8")
        assert "--only-group build" in script, f"Missing --only-group build in {rel_path}"
        assert "--build-constraints" in script, f"Missing --build-constraints in {rel_path}"
        assert "--require-build-hashes" in script, f"Missing --require-build-hashes in {rel_path}"


def test_source_install_and_ci_include_qt_runtime_dependencies() -> None:
    root = Path(__file__).resolve().parents[1]
    for source in ("README.md", ".github/workflows/ci.yml"):
        lines = (root / source).read_text(encoding="utf-8").splitlines()
        for tool, packages in (
            ("apt-get", {"libglib2.0-0t64", "libgssapi-krb5-2"}),
            ("pacman", {"glib2", "krb5"}),
            ("dnf", {"glib2", "krb5-libs"}),
        ):
            command = next(line for line in lines if tool in line and "libxkbcommon" in line)
            assert packages <= set(command.split())


def test_qt_signal_shutdown_wakes_event_loop_ignores_duplicates_and_restores_state(
    qt_app: QGuiApplication,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("tests.signal_shutdown")
    prior_handlers = {
        signum: signal.getsignal(signum)
        for name in start._TERMINATION_SIGNALS
        if isinstance((signum := getattr(signal, name, None)), int)
    }
    prior_wakeup_fd = signal.set_wakeup_fd(-1)
    signal.set_wakeup_fd(prior_wakeup_fd)

    quit_calls = 0
    real_quit = qt_app.quit

    def counting_quit() -> None:
        nonlocal quit_calls
        quit_calls += 1
        real_quit()

    about_to_quit_calls: list[bool] = []

    def on_about_to_quit() -> None:
        about_to_quit_calls.append(True)

    monkeypatch.setattr(qt_app, "quit", counting_quit)
    qt_app.aboutToQuit.connect(on_about_to_quit)
    try:
        with (
            caplog.at_level(logging.INFO, logger=logger.name),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always", ResourceWarning)
            with start._qt_signal_shutdown(qt_app, logger):
                # Deliver duplicate termination signals while the event loop is active.
                def trigger_signals() -> None:
                    signal.raise_signal(signal.SIGINT)
                    signal.raise_signal(signal.SIGINT)

                QTimer.singleShot(0, trigger_signals)
                code = qt_app.exec()
            gc.collect()
    finally:
        qt_app.aboutToQuit.disconnect(on_about_to_quit)

    assert code == 0
    assert quit_calls == 1
    assert about_to_quit_calls == [True]
    assert "SIGINT" in caplog.text
    for signum, handler in prior_handlers.items():
        assert signal.getsignal(signum) == handler
    restored_wakeup_fd = signal.set_wakeup_fd(-1)
    signal.set_wakeup_fd(restored_wakeup_fd)
    assert restored_wakeup_fd == prior_wakeup_fd
    assert [w for w in caught if issubclass(w.category, ResourceWarning)] == []


def test_qt_signal_shutdown_ignores_spurious_empty_activation(
    qt_app: QGuiApplication,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("tests.signal_shutdown.spurious")
    quit_calls = 0
    real_quit = qt_app.quit

    def counting_quit() -> None:
        nonlocal quit_calls
        quit_calls += 1
        real_quit()

    monkeypatch.setattr(qt_app, "quit", counting_quit)
    events: list[str] = []
    with (
        caplog.at_level(logging.INFO, logger=logger.name),
        start._qt_signal_shutdown(qt_app, logger),
    ):
        notifiers = qt_app.findChildren(QSocketNotifier)
        assert len(notifiers) == 1
        notifier = notifiers[0]

        def send_spurious_then_check() -> None:
            notifier.activated.emit(notifier.socket())
            events.append("after_spurious")
            QTimer.singleShot(0, verify_still_open_then_quit)

        def verify_still_open_then_quit() -> None:
            assert quit_calls == 0
            assert notifier.isEnabled()
            assert caplog.text == ""
            events.append("still_open")
            signal.raise_signal(signal.SIGINT)

        QTimer.singleShot(0, send_spurious_then_check)
        code = qt_app.exec()

    assert code == 0
    assert events == ["after_spurious", "still_open"]
    assert quit_calls == 1
    assert "SIGINT" in caplog.text


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="requires POSIX SIGUSR1")
def test_qt_signal_shutdown_keeps_running_on_handled_non_termination_signal(
    qt_app: QGuiApplication,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("tests.signal_shutdown.non_termination")
    sigusr1 = signal.SIGUSR1
    handled_usr1: list[int] = []

    def on_usr1(signum: int, _frame: object) -> None:
        handled_usr1.append(signum)

    quit_calls = 0
    real_quit = qt_app.quit

    def counting_quit() -> None:
        nonlocal quit_calls
        quit_calls += 1
        real_quit()

    about_to_quit_calls: list[bool] = []

    def on_about_to_quit() -> None:
        about_to_quit_calls.append(True)

    previous_usr1 = signal.signal(sigusr1, on_usr1)
    monkeypatch.setattr(qt_app, "quit", counting_quit)
    qt_app.aboutToQuit.connect(on_about_to_quit)
    events: list[str] = []
    activations: list[int] = []
    try:
        with (
            caplog.at_level(logging.INFO, logger=logger.name),
            start._qt_signal_shutdown(qt_app, logger),
        ):
            notifiers = qt_app.findChildren(QSocketNotifier)
            assert len(notifiers) == 1
            notifier = notifiers[0]
            notifier.activated.connect(lambda _fd: activations.append(1))
            deadline = time.monotonic() + 5.0

            def send_non_termination() -> None:
                signal.raise_signal(sigusr1)
                events.append("sent_sigusr1")
                QTimer.singleShot(10, verify_still_open_then_terminate)

            def verify_still_open_then_terminate() -> None:
                if not activations:
                    if time.monotonic() >= deadline:
                        real_quit()
                        return
                    QTimer.singleShot(10, verify_still_open_then_terminate)
                    return
                assert handled_usr1 == [int(sigusr1)]
                assert quit_calls == 0
                assert about_to_quit_calls == []
                assert notifier.isEnabled()
                assert caplog.text == ""
                events.append("still_open_after_sigusr1")
                signal.raise_signal(signal.SIGTERM)

            QTimer.singleShot(0, send_non_termination)
            code = qt_app.exec()

        assert signal.getsignal(sigusr1) is on_usr1
    finally:
        qt_app.aboutToQuit.disconnect(on_about_to_quit)
        signal.signal(sigusr1, previous_usr1)

    assert code == 0
    assert events == ["sent_sigusr1", "still_open_after_sigusr1"]
    assert handled_usr1 == [int(sigusr1)]
    assert len(activations) >= 2
    assert quit_calls == 1
    assert about_to_quit_calls == [True]
    assert "SIGTERM" in caplog.text
    assert "SIGUSR1" not in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal delivery")
def test_qt_signal_shutdown_ignores_termination_signal_whose_handler_failed_to_install(
    qt_app: QGuiApplication,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("tests.signal_shutdown.uninstalled")
    handled_term: list[int] = []

    def on_term(signum: int, _frame: object) -> None:
        handled_term.append(signum)

    real_signal = signal.signal

    def fail_sigterm_install(signum: int, handler: object) -> object:
        if signum == signal.SIGTERM and handler is start._ignore_signal:
            raise OSError("cannot install SIGTERM handler")
        return real_signal(signum, handler)  # type: ignore[arg-type]

    quit_calls = 0
    real_quit = qt_app.quit

    def counting_quit() -> None:
        nonlocal quit_calls
        quit_calls += 1
        real_quit()

    previous_term = real_signal(signal.SIGTERM, on_term)
    monkeypatch.setattr(signal, "signal", fail_sigterm_install)
    monkeypatch.setattr(qt_app, "quit", counting_quit)
    events: list[str] = []
    activations: list[int] = []
    try:
        with (
            caplog.at_level(logging.INFO, logger=logger.name),
            start._qt_signal_shutdown(qt_app, logger),
        ):
            notifiers = qt_app.findChildren(QSocketNotifier)
            assert len(notifiers) == 1
            notifier = notifiers[0]
            notifier.activated.connect(lambda _fd: activations.append(1))
            deadline = time.monotonic() + 5.0

            def send_uninstalled_sigterm() -> None:
                signal.raise_signal(signal.SIGTERM)
                events.append("sent_sigterm")
                QTimer.singleShot(10, verify_still_open_then_sigint)

            def verify_still_open_then_sigint() -> None:
                if not activations:
                    if time.monotonic() >= deadline:
                        real_quit()
                        return
                    QTimer.singleShot(10, verify_still_open_then_sigint)
                    return
                assert handled_term == [int(signal.SIGTERM)]
                assert quit_calls == 0
                assert notifier.isEnabled()
                events.append("still_open_after_uninstalled_sigterm")
                signal.raise_signal(signal.SIGINT)

            QTimer.singleShot(0, send_uninstalled_sigterm)
            code = qt_app.exec()
    finally:
        monkeypatch.undo()
        real_signal(signal.SIGTERM, previous_term)

    assert code == 0
    assert events == ["sent_sigterm", "still_open_after_uninstalled_sigterm"]
    assert handled_term == [int(signal.SIGTERM)]
    assert quit_calls == 1
    assert "SIGINT" in caplog.text
    assert "SIGTERM" not in caplog.text


def _signal_handler_installed(pid: int, signum: int) -> bool | None:
    status_path = Path(f"/proc/{pid}/status")
    try:
        text = status_path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("SigCgt:"):
            mask = int(line.split(":", 1)[1].strip(), 16)
            return bool(mask & (1 << (signum - 1)))
    return None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal delivery")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_trial_process_exits_cleanly_on_posix_signal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sig: signal.Signals,
) -> None:
    trial_dir = tmp_path / f"trial-{sig.name.lower()}"
    wal_path = trial_dir / "till.db-wal"
    log_path = trial_dir / "logs" / "napos.log"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}

    child = subprocess.Popen(
        [sys.executable, "-m", "napos", "--trial", str(trial_dir)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if child.poll() is not None:
                stdout, stderr = child.communicate(timeout=5.0)
                pytest.fail(f"napos --trial exited early ({child.returncode}): stdout={stdout!r} stderr={stderr!r}")
            wal_ready = wal_path.is_file() and wal_path.stat().st_size > 0
            caught = _signal_handler_installed(child.pid, signal.SIGTERM)
            if wal_ready and (caught is True or (caught is None and log_path.is_file())):
                if caught is None:
                    time.sleep(0.5)
                ready = True
                break
            time.sleep(0.05)
        assert ready, "timed out waiting for napos --trial to arm signal shutdown"

        child.send_signal(sig)
        stdout, stderr = child.communicate(timeout=10.0)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5.0)

    assert child.returncode == 0, f"expected clean exit on {sig.name}, got {child.returncode}: {stderr or stdout}"
    assert not wal_path.exists() or wal_path.stat().st_size == 0
    assert log_path.is_file()
    assert sig.name in log_path.read_text(encoding="utf-8")

    def fail_if_wal_check_runs(*_args: object, **_kwargs: object) -> str:
        pytest.fail("unexpected WAL verification copy after clean signal shutdown")

    monkeypatch.setattr(database, "_read_copy", fail_if_wal_check_runs)
    reopened = open_trial(trial_dir, demo.PRODUCTS, demo.TAX, demo.people())
    reopened.close()
