"""Tests for the canonical local check runner."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts import check


def test_build_steps_fast_runs_format_lint_and_mypy(tmp_path: Path) -> None:
    steps = check.build_steps(tmp_path, python="/py", fast=True)

    assert [label for label, _ in steps] == ["ruff format", "ruff check", "mypy"]
    assert steps[0][1] == ["/py", "-m", "ruff", "format", "--check"]
    assert steps[1][1] == ["/py", "-m", "ruff", "check"]
    assert steps[2][1] == ["/py", "-m", "mypy"]


def test_build_steps_full_includes_pytest_release_check_and_vendor_smoke(tmp_path: Path) -> None:
    vendor_dir = tmp_path / "vendor-tmp"
    steps = check.build_steps(tmp_path, python="/py", vendor_target=vendor_dir)

    labels = [label for label, _ in steps]
    assert labels == [
        "ruff format",
        "ruff check",
        "mypy",
        "pytest",
        "release_check",
        "vendor smoke",
        "vendor check",
    ]
    release_cmd = dict(steps)["release_check"]
    assert "--allow-dirty" in release_cmd

    strict_steps = dict(check.build_steps(tmp_path, python="/py", clean=True))
    assert "--allow-dirty" not in strict_steps["release_check"]
    assert "vendor smoke" not in strict_steps


def test_run_checks_stops_on_first_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str]] = []

    def fake_runner(command: list[str], cwd: Path) -> int:
        assert cwd == tmp_path
        seen.append(command)
        return 1 if len(seen) == 2 else 0

    code = check.run_checks(tmp_path, python="/py", fast=True, runner=fake_runner)

    assert code == 1
    assert len(seen) == 2
    assert "ruff check" in capsys.readouterr().err


def test_run_checks_full_passes_isolated_vendor_dir(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def fake_runner(command: list[str], cwd: Path) -> int:
        assert cwd == tmp_path
        seen.append(command)
        return 0

    code = check.run_checks(tmp_path, python="/py", runner=fake_runner)

    assert code == 0
    assert len(seen) == 7
    vendor_cmd = seen[-2]
    target = Path(vendor_cmd[vendor_cmd.index("--target") + 1])
    assert not target.exists()  # temporary directory was cleaned up


def test_run_subprocess_executes_command(tmp_path: Path) -> None:
    assert check._run_subprocess([check.sys.executable, "-c", "pass"], tmp_path) == 0


def test_main_forwards_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[bool, bool]] = []

    def fake_run_checks(*, fast: bool = False, clean: bool = False) -> int:
        captured.append((fast, clean))
        return 0

    monkeypatch.setattr(check, "run_checks", fake_run_checks)

    assert check.main(["--fast", "--clean"]) == 0
    assert captured == [(True, True)]
