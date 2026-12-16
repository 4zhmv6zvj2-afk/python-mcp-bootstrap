"""Selection, consent, provisioning, and handoff tests."""

from __future__ import annotations

import hashlib
import io
import json
import os
import ssl
import subprocess
import sys
import tarfile
import urllib.error
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from python_mcp_bootstrap import core
from python_mcp_bootstrap.core import (
    CARD,
    REPAIR_CARD,
    BootstrapSpec,
    bootstrap,
    interpreter_version,
    provision,
    venv_python,
)


class ExecRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], dict[str, str]]] = []

    def __call__(self, path: str, argv: list[str], env: dict[str, str]) -> None:
        self.calls.append((path, list(argv), dict(env)))


class RunRecorder:
    def __init__(self, failures: set[str] | None = None) -> None:
        self.calls: list[tuple[list[str], Path, dict[str, str], int]] = []
        self.failures = failures or set()

    def __call__(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        self.calls.append((list(command), cwd, dict(env), timeout))
        if any(needle in " ".join(command) for needle in self.failures):
            return {"returncode": 1, "stdout": "", "stderr": "failed"}
        return {"returncode": 0, "stdout": "", "stderr": ""}

    @property
    def commands(self) -> list[str]:
        return [" ".join(call[0]) for call in self.calls]


class UvVersionRunner(RunRecorder):
    """Report a uv version for --version and fail every other command."""

    def __init__(self, version: str) -> None:
        super().__init__()
        self.version = version

    def __call__(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        self.calls.append((list(command), cwd, dict(env), timeout))
        if command[1:] == ["--version"]:
            return {"returncode": 0, "stdout": f"uv {self.version}\n", "stderr": ""}
        return {"returncode": 1, "stdout": "", "stderr": "No download found"}


class ScriptedRunner(RunRecorder):
    def __init__(self, returncodes: list[int]) -> None:
        super().__init__()
        self.returncodes = list(returncodes)

    def __call__(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        result = super().__call__(command, cwd, env, timeout)
        code = self.returncodes.pop(0) if self.returncodes else 0
        result["returncode"] = code
        result["stderr"] = "" if code == 0 else "failed"
        return result


class FakeHost:
    """In-memory ``core._Host`` adapter for hermetic bootstrap/provision tests."""

    def __init__(
        self,
        *,
        env: dict[str, str] | None = None,
        executable: str = sys.executable,
        current: core.Version = (3, 11, 13),
        is_windows: bool | None = None,
        venv_python_override: Path | None = None,
        uv: str | None = "/fake/uv",
        uv_version: core.Version | None = None,
        find_uv_fn: Callable[[], str | None] | None = None,
        uv_manifest: Mapping[str, tuple[str, str]] | None = None,
        platform_key: str | None = None,
        download_fn: Callable[[str, int], bytes] | None = None,
        run: core.Runner | None = None,
        probe: core.Probe | None = None,
        probe_and_verify_fn: Callable[
            [Path, BootstrapSpec, Path, dict[str, str]], tuple[core.Version | None, bool]
        ]
        | None = None,
        exec_fn: core.Exec | None = None,
        rename_fn: Callable[[Path, Path], None] | None = None,
    ) -> None:
        self.env: dict[str, str] = dict(env) if env is not None else {}
        self.executable = executable
        self.current_version = current
        self.is_windows = (os.name == "nt") if is_windows is None else is_windows
        self._venv_python_override = venv_python_override
        self._uv = uv
        self._uv_version = uv_version
        self._find_uv_fn = find_uv_fn
        self._uv_manifest: Mapping[str, tuple[str, str]] = (
            uv_manifest if uv_manifest is not None else core.UV_SHA256
        )
        self._platform_key = platform_key
        self._download_fn = download_fn
        self.runner: core.Runner = run if run is not None else RunRecorder()
        self._probe: core.Probe = probe if probe is not None else (lambda _exe: (3, 15, 2))
        self._probe_and_verify_fn = probe_and_verify_fn
        self.execs = ExecRecorder()
        self._exec_fn = exec_fn
        self._rename_fn = rename_fn
        self.reports: list[dict[str, Any]] = []

    @property
    def uv_manifest(self) -> Mapping[str, tuple[str, str]]:
        return self._uv_manifest

    def venv_python(self, root: Path, venv_dir: str) -> Path:
        if self._venv_python_override is not None:
            return self._venv_python_override
        return core._venv_python_for_platform(root, venv_dir, is_windows=self.is_windows)

    def find_uv(
        self,
        root: Path | None = None,
        uv_bin_dir: str = core.UV_BIN_DIR,
        *,
        min_version: core.Version | None = core.UV_MIN_FOR_PIN,
    ) -> core._ResolvedUv | None:
        del root, uv_bin_dir, min_version
        path = self._find_uv_fn() if self._find_uv_fn is not None else self._uv
        if not path:
            return None
        if self._uv_version is not None:
            return core._ResolvedUv(path=path, version=self._uv_version, version_known=True)
        return core._ResolvedUv(path=path)

    def platform_key(self) -> str | None:
        return self._platform_key

    def download(self, url: str, timeout: int) -> bytes:
        if self._download_fn is not None:
            return self._download_fn(url, timeout)
        raise AssertionError(f"unexpected download in FakeHost: {url}")

    def run(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        return self.runner(command, cwd, env, timeout)

    def probe(self, exe: str) -> core.Version | None:
        return self._probe(exe)

    def probe_and_verify(
        self, python: Path, spec: BootstrapSpec, root: Path, env: dict[str, str]
    ) -> tuple[core.Version | None, bool]:
        if self._probe_and_verify_fn is not None:
            return self._probe_and_verify_fn(python, spec, root, env)
        found = self.probe(str(python))
        if not found or found < spec.required:
            return (found, False)
        return (found, core._installed(python, spec, root, env, self.run))

    def exec(self, path: str, argv: list[str], env: dict[str, str]) -> int | None:
        if self._exec_fn is not None:
            return self._exec_fn(path, argv, env)
        return self.execs(path, argv, env)

    def rename(self, src: Path, dst: Path) -> None:
        if self._rename_fn is not None:
            self._rename_fn(src, dst)
            return
        src.rename(dst)

    def emit_report(self, payload: dict[str, Any]) -> None:
        self.reports.append(payload)


def _spec(**overrides: Any) -> BootstrapSpec:
    values: dict[str, Any] = {
        "app": "example-mcp",
        "entrypoint": "first_run.py",
        "env_var": "EXAMPLE_MCP_INTERPRETER",
        "install_args": ("-e", "."),
        "verify_import": "example_mcp",
    }
    values.update(overrides)
    return BootstrapSpec(**values)


def _fake_venv(root: Path, spec: BootstrapSpec, *, host: FakeHost | None = None) -> Path:
    python = (
        host.venv_python(root, spec.venv_dir)
        if host is not None
        else venv_python(root, spec.venv_dir)
    )
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    return python


def test_python_override_that_cannot_import_the_app_fails_verification(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The --python branch must not hand off to an interpreter lacking the app."""

    spec = _spec()
    execs = ExecRecorder()

    code = bootstrap(
        ["--python", "/opt/other-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=ScriptedRunner([1]),
        current=(3, 14, 10),
        probe=lambda _exe: (3, 15, 2),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "verify_import_failed"
    assert report["override"] is True
    assert report["interpreter"] == str(Path("/opt/other-python"))
    assert execs.calls == []


def test_running_interpreter_without_the_app_asks_to_repair(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A good-enough interpreter missing the app gets the repair card, not success."""

    spec = _spec()
    execs = ExecRecorder()

    code = bootstrap(
        [],
        tmp_path,
        spec,
        exec_fn=execs,
        run=ScriptedRunner([1]),
        current=(3, 14, 10),
    )

    report = json.loads(capsys.readouterr().out)
    expected_py = "python" if os.name == "nt" else "python3"
    assert code == 6
    assert report["reason"] == "needs_install"
    assert report["card"] == REPAIR_CARD
    assert report["interpreter"] == sys.executable
    assert report["next"] == f"{expected_py} first_run.py --install-python"
    assert execs.calls == []


def test_exec_oserror_becomes_a_json_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A vanished interpreter must produce a report, never a traceback."""

    spec = _spec(verify_import=None)

    def raising_exec(_path: str, _argv: list[str], _env: dict[str, str]) -> None:
        raise OSError("interpreter vanished")

    code = bootstrap([], tmp_path, spec, exec_fn=raising_exec, current=(3, 14, 10))

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert code == 8
    assert report["reason"] == "exec_failed"
    assert "interpreter vanished" in report["detail"]
    assert "Traceback" not in captured.err


def test_old_uv_failure_includes_an_upgrade_tip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(),
        run=UvVersionRunner("0.11.27"),
        current=(3, 11, 13),
        probe=lambda _exe: None,
        uv="/fake/uv",
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "provision_failed"
    assert "0.11.27" in report["tip"]
    assert "uv self update" in report["tip"]


def test_recent_uv_failure_has_no_upgrade_tip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(),
        run=UvVersionRunner("0.13.7"),
        current=(3, 11, 13),
        probe=lambda _exe: None,
        uv="/fake/uv",
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert "tip" not in report


@pytest.mark.parametrize("pin", ["3.12", "3.14"])
def test_older_pin_skips_uv_probe_and_upgrade_tip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], pin: str
) -> None:
    runner = UvVersionRunner("0.11.27")
    code = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(pin=pin),
        run=runner,
        current=(3, 11, 13),
        probe=lambda _exe: None,
        uv="/fake/uv",
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "provision_failed"
    assert "tip" not in report
    assert not any(call[0][1:] == ["--version"] for call in runner.calls)


@pytest.mark.parametrize("pin", ["3.15", "3.15.2"])
def test_pin_at_or_above_default_emits_upgrade_tip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], pin: str
) -> None:
    runner = UvVersionRunner("0.11.27")
    code = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(pin=pin),
        run=runner,
        current=(3, 11, 13),
        probe=lambda _exe: None,
        uv="/fake/uv",
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "provision_failed"
    assert "0.11.27" in report["tip"]
    assert "uv self update" in report["tip"]
    assert any(call[0][1:] == ["--version"] for call in runner.calls)


def test_below_floor_without_consent_stops_before_any_subprocess(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    execs = ExecRecorder()
    runs = RunRecorder()

    code = bootstrap(
        [],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runs,
        current=(3, 11, 13),
        probe=lambda _exe: None,
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 3
    assert report["reason"] == "python_too_old"
    assert report["app"] == "example-mcp"
    assert report["found"] == "3.11.13"
    assert report["required"] == ">=3.12"
    assert report["needs_consent"] is True
    assert report["card"] == CARD
    expected_py = "python" if os.name == "nt" else "python3"
    assert report["next"] == f"{expected_py} first_run.py --install-python"
    assert execs.calls == []
    assert runs.calls == []


def test_existing_good_venv_is_used_without_a_card(tmp_path: Path) -> None:
    spec = _spec()
    python = _fake_venv(tmp_path, spec)
    execs = ExecRecorder()
    runs = RunRecorder()

    code = bootstrap(
        ["--verbose"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runs,
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    assert len(runs.calls) == 1
    assert len(execs.calls) == 1
    path, argv, env = execs.calls[0]
    assert path == str(python)
    assert argv[1] == str(tmp_path / "first_run.py")
    assert "--verbose" in argv
    assert env["EXAMPLE_MCP_INTERPRETER"] == str(python)


def test_consent_provisions_project_local_python(tmp_path: Path) -> None:
    spec = _spec()
    execs = ExecRecorder()
    runs = RunRecorder()

    code = bootstrap(
        ["--install-python", "--verbose"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runs,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    joined = runs.commands
    assert any("python install 3.15" in line for line in joined)
    venv_call = next(call[0] for call in runs.calls if "venv" in call[0])
    assert venv_call == ["/fake/uv", "venv", ".venv", "--python", "3.15"]
    assert "--seed" not in venv_call
    assert any("pip install --python" in line and "-e ." in line for line in joined)
    assert any("example_mcp" in line for line in joined)
    assert (tmp_path / ".python-version").read_text(encoding="utf-8") == "3.15\n"
    assert execs.calls[0][0] == str(venv_python(tmp_path, spec.venv_dir))

    install_call = next(call for call in runs.calls if "pip install" in " ".join(call[0]))
    command = install_call[0]
    assert command.index("--python") < command.index("-e")
    assert install_call[2]["UV_PYTHON_INSTALL_DIR"] == str(tmp_path / ".uv-python")
    assert install_call[2]["UV_PYTHON_DOWNLOADS"] == "automatic"
    assert install_call[2]["UV_PYTHON_PREFERENCE"] == "only-managed"


def test_consent_without_uv_returns_the_install_command(tmp_path: Path) -> None:
    spec = _spec()
    runs = RunRecorder()
    host = FakeHost(uv=None, run=runs, current=(3, 9, 6), probe=lambda _exe: None)

    code = bootstrap(["--install-python"], tmp_path, spec, _host=host)

    assert len(host.reports) == 1
    report = host.reports[0]
    assert code == 4
    assert report["reason"] == "needs_uv"
    assert report["app"] == "example-mcp"
    assert report["tip"] == spec.uv_install
    assert "docs.astral.sh" in report["tip"]
    assert "curl" not in report["tip"]
    assert "|" not in report["tip"]
    assert report["installed"] is False
    assert host.execs.calls == []
    assert runs.calls == []


def test_python_override_is_checked_before_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    execs = ExecRecorder()

    code = bootstrap(
        ["--python", "/fake/python3.9"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=RunRecorder(),
        current=(3, 11, 13),
        probe=lambda _exe: (3, 9, 6),
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 3
    assert report["override"] is True
    assert execs.calls == []

    code = bootstrap(
        ["--python=/fake/python3.16"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=RunRecorder(),
        current=(3, 11, 13),
        probe=lambda _exe: (3, 16, 0),
    )
    assert code == 0
    assert execs.calls[0][0] == str(Path("/fake/python3.16"))


def test_python_flag_without_a_value_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = bootstrap(["--python"], tmp_path, _spec(), current=(3, 11, 13))
    report = json.loads(capsys.readouterr().out)
    assert code == 2
    assert report["reason"] == "python_flag_missing"
    assert report["app"] == "example-mcp"


def test_a_good_running_python_calls_the_continuation(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def main(args: list[str]) -> int:
        seen.append(args)
        return 0

    spec = _spec(package_main=main)
    code = bootstrap(["--verbose"], tmp_path, spec, run=RunRecorder(), current=(3, 14, 10))
    assert code == 0
    assert seen == [["--verbose"]]


def test_in_process_continuation_sets_the_env_var(tmp_path: Path) -> None:
    host = FakeHost(env={"EXAMPLE_MCP_INTERPRETER": "before"}, current=(3, 14, 10))
    seen: list[str | None] = []

    def main(args: list[str]) -> int:
        del args
        seen.append(host.env.get("EXAMPLE_MCP_INTERPRETER"))
        return 0

    spec = _spec(package_main=main)
    code = bootstrap([], tmp_path, spec, _host=host)
    assert code == 0
    assert seen == [sys.executable]


def test_existing_good_venv_with_missing_module_installs_into_it(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)
    runner = ScriptedRunner([1, 0, 0])

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert result["app"] == "example-mcp"
    assert result["ran_install"] is True
    assert any("pip install" in command for command in runner.commands)
    assert not any("venv .venv" in command for command in runner.commands)
    assert len(result["steps"]) == 2


def test_wrong_venv_is_moved_aside_not_deleted(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)
    probes: list[str] = []

    def probe(_exe: str) -> tuple[int, int, int]:
        probes.append(_exe)
        return (3, 9, 6) if len(probes) == 1 else (3, 15, 2)

    result = provision(tmp_path, spec, uv="/fake/uv", run=RunRecorder(), probe=probe)

    assert result["ok"] is True
    assert (tmp_path / ".venv.previous").is_dir()


def test_provision_failure_is_reported_without_handoff(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    execs = ExecRecorder()
    runs = RunRecorder(failures={"python install"})

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runs,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: None,
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "provision_failed"
    assert report["app"] == "example-mcp"
    assert report["installed"] is False
    assert report["steps"]
    assert execs.calls == []


def test_verify_failure_is_reported_without_handoff(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    execs = ExecRecorder()
    runs = RunRecorder(failures={"example_mcp"})

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runs,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "provision_failed"
    assert execs.calls == []
    assert any("example_mcp" in " ".join(step["command"]) for step in report["steps"])


def test_stale_pin_is_updated(tmp_path: Path) -> None:
    spec = _spec()
    (tmp_path / ".python-version").write_text("3.14.10\n", encoding="utf-8")

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert (tmp_path / ".python-version").read_text(encoding="utf-8") == "3.15\n"


def test_paths_with_spaces_are_passed_as_arguments(tmp_path: Path) -> None:
    root = tmp_path / "project with spaces and café"
    root.mkdir()
    spec = _spec()
    python = _fake_venv(root, spec)
    execs = ExecRecorder()

    code = bootstrap(
        [],
        root,
        spec,
        exec_fn=execs,
        run=RunRecorder(),
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    assert execs.calls[0][1][0] == str(python)
    assert "project with spaces and café" in execs.calls[0][1][0]


def test_custom_floor_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    spec = _spec(required=(3, 15, 0))
    code = bootstrap([], tmp_path, spec, current=(3, 14, 10))
    report = json.loads(capsys.readouterr().out)
    assert code == 3
    assert report["required"] == ">=3.15"


@pytest.mark.skipif(os.name == "nt", reason="POSIX probe script")
def test_interpreter_version_probes_an_executable(tmp_path: Path) -> None:
    exe = tmp_path / "python"
    exe.write_text("#!/bin/sh\nprintf '3.15.2\\n'\n", encoding="utf-8")
    exe.chmod(0o755)
    assert interpreter_version(exe) == (3, 15, 2)


@pytest.mark.skipif(os.name == "nt", reason="POSIX probe script")
def test_interpreter_version_rejects_a_prerelease(tmp_path: Path) -> None:
    exe = tmp_path / "python"
    exe.write_text("#!/bin/sh\nprintf '3.14.0rc1\\n'\n", encoding="utf-8")
    exe.chmod(0o755)
    assert interpreter_version(exe) is None


def test_existing_good_venv_without_an_import_check_is_ready(tmp_path: Path) -> None:
    spec = _spec(verify_import=None)
    _fake_venv(tmp_path, spec)
    runner = RunRecorder()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert result["ran_install"] is False
    assert result["steps"] == []
    assert runner.calls == []


def test_venv_locked_is_reported_without_deleting(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)

    def locked(_src: Path, _dst: Path) -> None:
        raise OSError("locked with https://user:s3cret@example.com/pkg")

    host = FakeHost(probe=lambda _exe: (3, 9, 6), rename_fn=locked)
    result = provision(tmp_path, spec, _host=host)

    assert result["ok"] is False
    assert result["installed"] is False
    assert result["reason"] == "venv_locked"
    assert "s3cret" not in result["detail"]
    assert "***@" in result["detail"]
    assert (tmp_path / ".venv").is_dir()


def test_pip_failure_stops_before_verification(tmp_path: Path) -> None:
    spec = _spec()
    runner = RunRecorder(failures={"pip install"})

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is False
    assert result["reason"] == "provision_failed"
    assert not any("example_mcp" in command for command in runner.commands)
    assert (tmp_path / ".python-version").exists() is False


def test_pin_write_failure_is_reported(tmp_path: Path) -> None:
    spec = _spec(pin_file="missing/pin")
    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is False
    assert result["reason"] == "pin_write_failed"


def test_run_command_reports_a_missing_tool(tmp_path: Path) -> None:
    result = core.run_command([str(tmp_path / "missing")], tmp_path, {}, 1)
    assert result["returncode"] != 0
    assert result["stderr"]


def test_run_command_replaces_undecodable_output(tmp_path: Path) -> None:
    script = "import sys; sys.stdout.buffer.write(b'\\xff')"
    result = core.run_command([sys.executable, "-c", script], tmp_path, {}, 5)
    assert result["returncode"] == 0
    assert "\ufffd" in result["stdout"]


def test_interpreter_version_rejects_a_missing_file(tmp_path: Path) -> None:
    assert interpreter_version(tmp_path / "missing") is None


def test_broken_venv_directory_is_moved_aside(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()
    result = provision(
        tmp_path,
        _spec(),
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert (tmp_path / ".venv.previous").is_dir()


def test_venv_creation_failure_stops_before_install(tmp_path: Path) -> None:
    runner = RunRecorder(failures={"venv .venv"})
    result = provision(
        tmp_path,
        _spec(),
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is False
    assert result["reason"] == "provision_failed"
    assert len(result["steps"]) == 2
    assert not any("pip install" in command for command in runner.commands)


def test_double_dash_stops_bootstrap_flag_parsing(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def main(args: list[str]) -> int:
        seen.append(args)
        return 0

    spec = _spec(package_main=main)
    code = bootstrap(
        ["--", "--install-python", "--python", "not-a-flag"],
        tmp_path,
        spec,
        run=RunRecorder(),
        current=(3, 14, 10),
    )

    assert code == 0
    assert seen == [["--install-python", "--python", "not-a-flag"]]


@pytest.mark.parametrize(
    "args",
    [["--python="], ["--python", "--install-python"], ["--python", "-x"], ["--python=-x"]],
)
def test_incomplete_python_override_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    code = bootstrap(args, tmp_path, _spec(), current=(3, 11, 13))
    report = json.loads(capsys.readouterr().out)
    assert code == 2
    assert report["reason"] == "python_flag_missing"
    assert report["app"] == "example-mcp"


def test_no_consent_never_looks_for_uv(tmp_path: Path) -> None:
    def unexpected() -> str | None:
        raise AssertionError("find_uv must not run without consent")

    host = FakeHost(find_uv_fn=unexpected, current=(3, 11, 13), probe=lambda _exe: None)
    code = bootstrap([], tmp_path, _spec(), _host=host)
    assert code == 3
    assert host.reports[0]["reason"] == "python_too_old"


def test_default_exec_uses_subprocess_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(
        core.subprocess,
        "call",
        lambda argv, env: calls.append((list(argv), dict(env))) or 7,
    )

    assert core._default_exec("python", ["python", "-V"], {"A": "1"}) == 7
    assert calls == [(["python", "-V"], {"A": "1"})]


def test_run_command_redacts_credentials(tmp_path: Path) -> None:
    script = (
        "import sys; "
        "print('https://user:pass@example.com token=abc', file=sys.stderr); "
        'print(\'{"api_key": "secret-value"}\', file=sys.stderr); '
        "print('Authorization: Bearer abcdefghijklmnop', file=sys.stderr)"
    )
    result = core.run_command([sys.executable, "-c", script], tmp_path, {}, 5)

    assert "user:pass" not in result["stderr"]
    assert "token=abc" not in result["stderr"]
    assert "secret-value" not in result["stderr"]
    assert "abcdefghijklmnop" not in result["stderr"]
    assert "https://***@example.com token=***" in result["stderr"]
    assert '"api_key": ***' in result["stderr"]
    assert "Bearer ***" in result["stderr"]


def test_steps_redact_credentials_in_commands(tmp_path: Path) -> None:
    """A token in an install argument must never reach the reported steps."""

    spec = _spec(install_args=("--index-url=https://user:s3cret@example/simple", "example-mcp"))
    runner = ScriptedRunner([0, 0, 1])

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is False
    serialized = json.dumps(result["steps"])
    assert "s3cret" not in serialized
    assert "user:s3cret" not in serialized
    assert "***" in serialized


def test_run_command_rejects_an_empty_command(tmp_path: Path) -> None:
    result = core.run_command([], tmp_path, {}, 1)
    assert result["returncode"] == 2
    assert result["stderr"] == "empty command"


def test_entrypoint_with_spaces_is_passed_as_one_argument(tmp_path: Path) -> None:
    spec = _spec(entrypoint="first run.py")
    python = _fake_venv(tmp_path, spec)
    execs = ExecRecorder()

    code = bootstrap(
        [],
        tmp_path,
        spec,
        exec_fn=execs,
        run=RunRecorder(),
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    assert execs.calls[0][1] == [str(python), str(tmp_path / "first run.py")]


def test_good_running_python_without_continuation_hands_off_once(tmp_path: Path) -> None:
    """The first pass may exec once, to record the handoff in ``env_var``."""

    host = FakeHost(current=(3, 14, 10))
    code = bootstrap([], tmp_path, _spec(), _host=host)

    assert code == 0
    assert len(host.execs.calls) == 1
    assert host.execs.calls[0][0] == sys.executable


def test_handed_off_entrypoint_without_continuation_is_reported(tmp_path: Path) -> None:
    """Re-entry with no continuation is an error, never another exec."""

    host = FakeHost(env={"EXAMPLE_MCP_INTERPRETER": sys.executable}, current=(3, 15, 2))

    code = bootstrap([], tmp_path, _spec(), _host=host)

    report = host.reports[0]
    assert code == 7
    assert report["reason"] == "missing_continuation"
    assert report["handed_off"] is True
    assert host.execs.calls == []


def test_a_stale_env_var_that_names_nothing_still_hands_off(tmp_path: Path) -> None:
    """A leftover value that is not an interpreter must not fail the first pass."""

    host = FakeHost(
        env={"EXAMPLE_MCP_INTERPRETER": str(tmp_path / "gone" / "python")},
        current=(3, 15, 2),
    )

    code = bootstrap([], tmp_path, _spec(), _host=host)

    assert code == 0
    assert len(host.execs.calls) == 1


def _write_probe(tmp_path: Path, body: str) -> tuple[Path, Path]:
    counter = tmp_path / "count"
    script = tmp_path / "entry.py"
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "from python_mcp_bootstrap import BootstrapSpec, bootstrap\n"
        f"counter = Path({str(counter)!r})\n"
        "n = int(counter.read_text()) if counter.exists() else 0\n"
        "counter.write_text(str(n + 1))\n" + body,
        encoding="utf-8",
    )
    return script, counter


def _run_probe(script: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run a probe with no inherited handoff, so test order cannot matter."""

    root = Path(__file__).resolve().parents[1]
    clean = {
        key: value
        for key, value in os.environ.items()
        if key not in {"MCP_BOOTSTRAP_INTERPRETER", "EXAMPLE_MCP_INTERPRETER"}
    }
    return subprocess.run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        env={**clean, "PYTHONPATH": str(root / "src")},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_an_entrypoint_without_a_continuation_is_bounded(tmp_path: Path) -> None:
    """Regression: this path used to re-exec the entry point in a tight loop.

    An earlier revision of this path reached 122 re-entries in about five
    seconds.  A naive entry point now starts twice at most: once to record the
    handoff, once to report that it has nowhere to continue.
    """

    script, counter = _write_probe(
        tmp_path,
        "spec = BootstrapSpec(app='probe', entrypoint='entry.py')\n"
        "raise SystemExit(\n"
        "    bootstrap([], Path(__file__).resolve().parent, spec, current=(3, 15, 2))\n"
        ")\n",
    )

    done = _run_probe(script, tmp_path)

    assert done.returncode == 7
    assert counter.read_text(encoding="utf-8") == "2"
    assert json.loads(done.stdout)["reason"] == "missing_continuation"


def test_an_entrypoint_that_branches_on_env_var_continues(tmp_path: Path) -> None:
    """The handoff signal must stay usable.

    This is the supported shape: branch on ``env_var``, and only call
    ``bootstrap()`` when it is unset.  Breaking it turns a working wrapper into
    a ``missing_continuation`` failure.
    """

    script, counter = _write_probe(
        tmp_path,
        "if os.environ.get('MCP_BOOTSTRAP_INTERPRETER'):\n"
        "    print('CONTINUED')\n"
        "    raise SystemExit(0)\n"
        "spec = BootstrapSpec(app='probe', entrypoint='entry.py')\n"
        "raise SystemExit(\n"
        "    bootstrap([], Path(__file__).resolve().parent, spec, current=(3, 15, 2))\n"
        ")\n",
    )

    done = _run_probe(script, tmp_path)

    assert done.returncode == 0
    assert "CONTINUED" in done.stdout
    assert counter.read_text(encoding="utf-8") == "2"


def test_provision_without_verify_import_succeeds(tmp_path: Path) -> None:
    spec = _spec(verify_import=None)
    runner = RunRecorder()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert not any("import_module" in command for command in runner.commands)


def test_post_install_probe_failure_is_reported(tmp_path: Path) -> None:
    result = provision(
        tmp_path,
        _spec(),
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 11, 0),
    )

    assert result["ok"] is False
    assert result["reason"] == "provision_failed"
    assert result["python_version"] is None


def test_move_aside_uses_a_numbered_backup(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)
    (tmp_path / ".venv.previous").mkdir()
    probes: list[str] = []

    def probe(_exe: str) -> tuple[int, int, int]:
        probes.append(_exe)
        return (3, 9, 6) if len(probes) == 1 else (3, 15, 2)

    result = provision(tmp_path, spec, uv="/fake/uv", run=RunRecorder(), probe=probe)

    assert result["ok"] is True
    assert (tmp_path / ".venv.previous-1").is_dir()


def test_move_aside_skips_dangling_symlink(tmp_path: Path) -> None:
    venv = tmp_path / ".venv"
    venv.mkdir()
    (venv / "marker").write_text("old", encoding="utf-8")
    dangling = tmp_path / ".venv.previous"
    target = tmp_path / "missing-target"
    try:
        dangling.symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable in this environment")
    original_link = dangling.readlink()

    backup = core._move_aside(venv)

    assert backup == tmp_path / ".venv.previous-1"
    assert not venv.exists()
    assert (backup / "marker").read_text(encoding="utf-8") == "old"
    assert dangling.is_symlink()
    assert not dangling.exists()
    assert dangling.readlink() == original_link
    assert dangling.readlink().name == target.name


def test_venv_directory_locked_is_reported(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()

    def locked(_src: Path, _dst: Path) -> None:
        raise OSError("locked")

    host = FakeHost(probe=lambda _exe: (3, 15, 2), rename_fn=locked)
    result = provision(tmp_path, _spec(), _host=host)

    assert result["ok"] is False
    assert result["installed"] is False
    assert result["reason"] == "venv_locked"


@pytest.mark.skipif(os.name == "nt", reason="POSIX probe script")
def test_interpreter_version_rejects_a_failed_probe(tmp_path: Path) -> None:
    exe = tmp_path / "python"
    exe.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    exe.chmod(0o755)
    assert interpreter_version(exe) is None


def test_existing_good_venv_with_missing_module_needs_repair_consent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    python = _fake_venv(tmp_path, spec)
    execs = ExecRecorder()

    code = bootstrap(
        [],
        tmp_path,
        spec,
        exec_fn=execs,
        run=RunRecorder(failures={"example_mcp"}),
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 6
    assert report["reason"] == "needs_install"
    assert report["app"] == "example-mcp"
    assert report["interpreter"] == str(python)
    assert report["card"] == spec.repair_card
    expected_py = "python" if os.name == "nt" else "python3"
    assert report["next"] == f"{expected_py} first_run.py --install-python"
    assert execs.calls == []


def test_existing_good_venv_with_missing_module_repairs_with_consent(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)
    probed: list[str] = []

    def record_probe(exe: str) -> core.Version:
        probed.append(exe)
        return (3, 15, 2)

    runner = ScriptedRunner([1, 0, 0])
    host = FakeHost(run=runner, current=(3, 11, 13), probe=record_probe)

    code = bootstrap(["--install-python"], tmp_path, spec, _host=host)

    assert code == 0
    commands = runner.commands
    assert len(commands) == 3  # single pre-repair verify, pip install, post-repair verify
    assert len(probed) == 2  # single pre-repair probe + post-install probe
    assert any("pip install --python" in command and "-e ." in command for command in commands)
    assert any("example_mcp" in command for command in commands)
    assert not any("python install" in command for command in commands)
    assert not any("venv .venv" in command for command in commands)
    # A reuse/repair run never installed the pin, so it must not advance the
    # project pin to an interpreter that was not downloaded.
    assert (tmp_path / ".python-version").exists() is False


def test_flat_layout_verify_import_fails_without_install(tmp_path: Path) -> None:
    """A flat package at the project root must not satisfy the check.

    The project's flat layout puts ``example_mcp`` on ``sys.path`` through the
    cwd, which is exactly what the unisolated verify command trusted.  The
    real verify runner is used here, with the current interpreter standing in
    for the floor-meeting ``.venv``, so cwd leaking back in fails the test.
    """

    flat = tmp_path / "example_mcp"
    flat.mkdir()
    (flat / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")

    spec = _spec()
    # Premise: the module imports through the cwd when the path is not isolated.
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONSAFEPATH", "PYTHONHOME"}
    }
    plain = core.run_command([sys.executable, "-c", "import example_mcp"], tmp_path, clean_env, 60)
    assert plain["returncode"] == 0

    host = FakeHost(
        env=clean_env,
        venv_python_override=Path(sys.executable),
        run=core.run_command,
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )
    code = bootstrap([], tmp_path, spec, _host=host)

    assert code == 6
    report = host.reports[0]
    assert report["reason"] == "needs_install"
    assert report["installed"] is False
    assert host.execs.calls == []


def test_reuse_path_does_not_write_pin_ahead_of_installed_interpreter(tmp_path: Path) -> None:
    """Repairing an existing venv must not write the un-installed pin."""

    spec = _spec()
    _fake_venv(tmp_path, spec)
    pin = tmp_path / ".python-version"
    pin.write_text("3.14.10\n", encoding="utf-8")
    runner = ScriptedRunner([1, 0, 0])

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 14, 10),
    )

    assert result["ok"] is True
    assert result["ran_install"] is True
    assert result["python_version"] == "3.14.10"
    assert not any("python install" in command for command in runner.commands)
    assert pin.read_text(encoding="utf-8") == "3.14.10\n"


def test_reuse_path_leaves_an_absent_pin_absent(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)
    runner = ScriptedRunner([1, 0, 0])

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 14, 10),
    )

    assert result["ok"] is True
    assert not any("python install" in command for command in runner.commands)
    assert (tmp_path / ".python-version").exists() is False


def test_utf16_pin_file_returns_pin_write_failed(tmp_path: Path) -> None:
    """A non-UTF-8 pin file is a JSON failure, not an uncaught crash."""

    spec = _spec()
    (tmp_path / ".python-version").write_bytes("3.15.2\n".encode("utf-16"))

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is False
    assert result["reason"] == "pin_write_failed"
    assert result["detail"]
    assert list(tmp_path.glob(".*.tmp")) == []


def test_pin_write_directory_failure_cleans_up_pid_scoped_temp_file(tmp_path: Path) -> None:
    """Failing ``os.replace`` on ``.python-version`` must not leave a ``.tmp`` file behind."""

    spec = _spec()
    (tmp_path / ".python-version").mkdir()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is False
    assert result["reason"] == "pin_write_failed"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_provision_moves_aside_dangling_venv_symlink(tmp_path: Path) -> None:
    spec = _spec()
    venv = tmp_path / ".venv"
    missing_target = tmp_path / "missing-venv-target"
    try:
        venv.symlink_to(missing_target)
    except OSError:
        pytest.skip("symlinks are unavailable in this environment")

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert not venv.is_symlink()
    backup = tmp_path / ".venv.previous"
    assert backup.is_symlink()
    assert str(backup.readlink()).removeprefix("\\\\?\\") == str(missing_target).removeprefix(
        "\\\\?\\"
    )


def test_floor_is_312_and_accepts_a_312_interpreter(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def main(args: list[str]) -> int:
        seen.append(args)
        return 0

    spec = _spec(package_main=main, verify_import=None)
    code = bootstrap([], tmp_path, spec, current=(3, 12, 13))

    assert code == 0
    assert seen == [[]]


def test_requirements_are_installed_before_the_project_with_no_deps(tmp_path: Path) -> None:
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(requirements=("requirements-runtime.txt",))
    runner = RunRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    commands = runner.commands
    requirements_command = next(command for command in commands if "--require-hashes" in command)
    project_command = next(command for command in commands if "--no-deps" in command)
    assert "-r requirements-runtime.txt" in requirements_command
    assert "--python" in requirements_command
    assert commands.index(requirements_command) < commands.index(project_command)
    assert "-e ." in project_command


def test_runtime_requirements_failure_stops_before_the_project_install(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(requirements=("requirements-runtime.txt",))
    runner = RunRecorder(failures={"--require-hashes"})

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "runtime_requirements_failed"
    assert any("--require-hashes" in command for command in runner.commands)
    assert not any("--no-deps" in command for command in runner.commands)


def test_empty_requirements_keep_the_single_phase_install(tmp_path: Path) -> None:
    runner = RunRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(),
        exec_fn=ExecRecorder(),
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    assert not any("--require-hashes" in command for command in runner.commands)
    assert not any("--no-deps" in command for command in runner.commands)


def test_requirements_run_on_the_repair_path(tmp_path: Path) -> None:
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(requirements=("requirements-runtime.txt",))
    _fake_venv(tmp_path, spec)
    runner = ScriptedRunner([1, 0, 0, 0])

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    commands = runner.commands
    requirements_command = next(command for command in commands if "--require-hashes" in command)
    project_command = next(command for command in commands if "--no-deps" in command)
    assert commands.index(requirements_command) < commands.index(project_command)
    assert not any("python install" in command for command in commands)
    assert not (tmp_path / ".python-version").exists()


def test_build_requirements_installed_before_runtime_and_project_with_no_build_isolation(
    tmp_path: Path,
) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(
        build_requirements=("requirements-build.txt",),
        requirements=("requirements-runtime.txt",),
    )
    runner = RunRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    assert code == 0
    commands = runner.commands
    venv_call = next(call[0] for call in runner.calls if "venv" in call[0])
    assert "--seed" not in venv_call
    build_command = next(command for command in commands if "requirements-build.txt" in command)
    runtime_command = next(command for command in commands if "requirements-runtime.txt" in command)
    project_command = next(command for command in commands if "-e ." in command)
    assert "--require-hashes" in build_command
    assert "--require-hashes" in runtime_command
    assert "--no-deps" in project_command
    assert "--no-build-isolation" in project_command
    assert commands.index(build_command) < commands.index(runtime_command)
    assert commands.index(runtime_command) < commands.index(project_command)


def test_build_requirements_does_not_duplicate_no_build_isolation_or_no_deps(
    tmp_path: Path,
) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    spec = _spec(
        build_requirements=("requirements-build.txt",),
        install_args=("--no-build-isolation", "--no-deps", "-e", "."),
    )
    runner = RunRecorder()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    project_argv = next(call[0] for call in runner.calls if "-e" in call[0])
    assert project_argv.count("--no-build-isolation") == 1
    assert project_argv.count("--no-deps") == 1


def test_build_requirements_alone_passes_no_deps_and_no_build_isolation(tmp_path: Path) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    spec = _spec(build_requirements=("requirements-build.txt",))
    runner = RunRecorder()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    project_argv = next(call[0] for call in runner.calls if "-e" in call[0])
    assert "--no-deps" in project_argv
    assert "--no-build-isolation" in project_argv


def test_missing_build_requirements_file_stops_before_any_subprocess(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec(build_requirements=("requirements-build.txt",))
    runner = RunRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: None,
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "build_requirements_failed"
    assert "requirements-build.txt" in report["detail"]
    assert runner.calls == []


def test_missing_runtime_requirements_file_stops_before_moving_venv_or_subprocesses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec(requirements=("requirements-runtime.txt",))
    _fake_venv(tmp_path, spec)
    execs = ExecRecorder()
    runner = RunRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 9, 6),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "runtime_requirements_failed"
    assert "requirements-runtime.txt" in report["detail"]
    assert (tmp_path / ".venv").is_dir()
    assert not (tmp_path / ".venv.previous").exists()
    assert runner.calls == []
    assert execs.calls == []


def test_build_requirements_failure_stops_before_runtime_and_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(
        build_requirements=("requirements-build.txt",),
        requirements=("requirements-runtime.txt",),
    )
    runner = RunRecorder(failures={"requirements-build.txt"})

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 5
    assert report["reason"] == "build_requirements_failed"
    assert not any("requirements-runtime.txt" in command for command in runner.commands)
    assert not any("--no-deps" in command for command in runner.commands)


def test_backwards_compat_build_requirements_in_requirements_and_install_args(
    tmp_path: Path,
) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(
        requirements=("requirements-build.txt", "requirements-runtime.txt"),
        install_args=("--no-build-isolation", "-e", "."),
    )
    runner = RunRecorder()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    commands = runner.commands
    req_command = next(command for command in commands if "--require-hashes" in command)
    assert "-r requirements-build.txt -r requirements-runtime.txt" in req_command
    project_argv = next(call[0] for call in runner.calls if "-e" in call[0])
    assert "--no-deps" in project_argv
    assert project_argv.count("--no-build-isolation") == 1


def test_build_requirements_run_on_the_repair_path(tmp_path: Path) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(
        build_requirements=("requirements-build.txt",),
        requirements=("requirements-runtime.txt",),
    )
    _fake_venv(tmp_path, spec)
    runner = ScriptedRunner([1, 0, 0, 0, 0])

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    commands = runner.commands
    build_command = next(command for command in commands if "requirements-build.txt" in command)
    runtime_command = next(command for command in commands if "requirements-runtime.txt" in command)
    project_command = next(command for command in commands if "-e ." in command)
    assert "--no-deps" in project_command
    assert "--no-build-isolation" in project_command
    assert commands.index(build_command) < commands.index(runtime_command)
    assert commands.index(runtime_command) < commands.index(project_command)
    assert not any("python install" in command for command in commands)
    assert not (tmp_path / ".python-version").exists()


def test_ready_venv_skips_build_requirements_check_and_install(tmp_path: Path) -> None:
    spec = _spec(build_requirements=("requirements-build.txt",))
    _fake_venv(tmp_path, spec)
    runner = RunRecorder()

    result = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    assert result["ok"] is True
    assert result["ran_install"] is False
    assert result["steps"] == []


def test_double_dash_args_are_not_reparsed_after_exec_handoff(tmp_path: Path) -> None:
    """Post-``--`` arguments must not be re-parsed as bootstrap flags on re-entry."""

    seen: list[list[str]] = []
    probed: list[str] = []

    def main(args: list[str]) -> int:
        seen.append(args)
        return 0

    def record_probe(exe: str) -> tuple[int, int, int]:
        probed.append(exe)
        return (3, 15, 2)

    spec = _spec(package_main=main)
    python = _fake_venv(tmp_path, spec)
    first_host = FakeHost(current=(3, 11, 13), probe=record_probe)

    code = bootstrap(
        ["--", "--python=/evil/python", "--install-python"],
        tmp_path,
        spec,
        _host=first_host,
    )
    assert code == 0
    assert len(first_host.execs.calls) == 1
    _path, argv, env = first_host.execs.calls[0]
    assert argv == [
        str(python),
        str(tmp_path / "first_run.py"),
        "--python=/evil/python",
        "--install-python",
    ]
    assert env[core._HANDOFF_ENV_VAR] == spec.env_var

    # Simulate re-entering bootstrap() in the exec'd child process via an isolated FakeHost.
    probed.clear()
    reentry_host = FakeHost(env=env, current=(3, 15, 2), probe=record_probe)

    reentry_code = bootstrap(argv[2:], tmp_path, spec, _host=reentry_host)
    assert reentry_code == 0
    assert probed == []
    assert reentry_host.execs.calls == []
    assert seen == [["--python=/evil/python", "--install-python"]]
    assert core._HANDOFF_ENV_VAR not in reentry_host.env


def test_provision_direct_caller_gets_complete_diagnostics_and_uv_tip(tmp_path: Path) -> None:
    """Direct ``provision()`` callers receive ``installed=False`` and the old-uv tip."""

    host = FakeHost(run=UvVersionRunner("0.11.27"), probe=lambda _exe: None)

    result = provision(tmp_path, _spec(), _host=host)

    assert result["ok"] is False
    assert result["installed"] is False
    assert result["reason"] == "provision_failed"
    assert "0.11.27" in result["tip"]
    assert "uv self update" in result["tip"]


def test_bootstrap_selects_windows_venv_layout_through_host_seam(tmp_path: Path) -> None:
    """Cross-platform venv layout works through the Host seam without patching ``os``."""

    spec = _spec()
    win_python = tmp_path / ".venv" / "Scripts" / "python.exe"
    win_python.parent.mkdir(parents=True)
    win_python.write_text("", encoding="utf-8")
    host = FakeHost(is_windows=True, current=(3, 11, 13), probe=lambda _exe: (3, 15, 2))

    code = bootstrap([], tmp_path, spec, _host=host)

    assert code == 0
    assert host.execs.calls[0][0] == str(win_python)


def test_double_dash_args_survive_real_exec_handoff_without_hijack(tmp_path: Path) -> None:
    """Real subprocess handoff must not interpret post-``--`` flags on re-entry."""

    script, counter = _write_probe(
        tmp_path,
        "import json\n"
        "spec = BootstrapSpec(app='probe', entrypoint='entry.py')\n"
        "raise SystemExit(\n"
        "    bootstrap(sys.argv[1:], Path(__file__).resolve().parent, spec, current=(3, 15, 2))\n"
        ")\n",
    )
    root = Path(__file__).resolve().parents[1]
    clean = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {"MCP_BOOTSTRAP_INTERPRETER", "EXAMPLE_MCP_INTERPRETER", core._HANDOFF_ENV_VAR}
    }
    completed = subprocess.run(
        [sys.executable, str(script), "--", "--python=/nonexistent/hijack", "--install-python"],
        cwd=str(tmp_path),
        env={**clean, "PYTHONPATH": str(root / "src")},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    report = json.loads(completed.stdout)
    assert completed.returncode == 7
    assert report["reason"] == "missing_continuation"
    assert int(counter.read_text(encoding="utf-8")) == 2


@pytest.mark.parametrize("is_windows", [False, True])
def test_fake_venv_and_fake_host_stay_aligned_across_platforms(
    tmp_path: Path, is_windows: bool
) -> None:
    """Both POSIX and Windows venv layouts must resolve cleanly through FakeHost."""

    spec = _spec()
    host = FakeHost(is_windows=is_windows, current=(3, 11, 13), probe=lambda _exe: (3, 15, 2))
    expected_python = _fake_venv(tmp_path, spec, host=host)

    code = bootstrap([], tmp_path, spec, _host=host)

    assert code == 0
    assert host.execs.calls[0][0] == str(expected_python)
    assert FakeHost().is_windows is (os.name == "nt")


def _make_tar_gz(entries: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content, entry_type in entries:
            info = tarfile.TarInfo(name=name)
            info.type = bytes([entry_type]) if isinstance(entry_type, int) else tarfile.REGTYPE
            if entry_type == 2:  # SYMTYPE
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            else:
                info.type = tarfile.REGTYPE
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _make_zip(entries: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        for name, content, ext_attr in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = ext_attr
            zf.writestr(info, content)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("platform_key", "is_windows", "exe_name"),
    [
        ("darwin-arm64", False, "uv"),
        ("windows-x86_64", True, "uv.exe"),
    ],
)
def test_provision_downloads_verifies_and_extracts_uv_when_missing(
    tmp_path: Path,
    platform_key: str,
    is_windows: bool,
    exe_name: str,
) -> None:
    if is_windows:
        archive = _make_zip([(exe_name, b"fake-uv-exe", 0)])
        archive_name = "uv-x86_64-pc-windows-msvc.zip"
    else:
        archive = _make_tar_gz([(f"uv-aarch64-apple-darwin/{exe_name}", b"fake-uv-bin", 0)])
        archive_name = "uv-aarch64-apple-darwin.tar.gz"
    digest = hashlib.sha256(archive).hexdigest()

    downloads: list[str] = []
    runner = RunRecorder()
    host = FakeHost(
        uv=None,
        is_windows=is_windows,
        platform_key=platform_key,
        uv_manifest={platform_key: (archive_name, digest)},
        download_fn=lambda url, _timeout: downloads.append(url) or archive,
        run=runner,
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    code = bootstrap(["--install-python"], tmp_path, _spec(), _host=host)

    assert code == 0
    assert downloads == [f"{core.UV_DOWNLOAD_BASE}/{core.UV_VERSION}/{archive_name}"]
    installed_uv = tmp_path / ".uv-bin" / exe_name
    assert installed_uv.is_file()
    assert runner.calls[0][0][0] == str(installed_uv)


def test_provision_retries_uv_download_with_system_ca_bundle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    archive = _make_tar_gz([("uv-aarch64-apple-darwin/uv", b"fake-uv-bin", 0)])
    digest = hashlib.sha256(archive).hexdigest()
    bundle = tmp_path / "cert.pem"
    bundle.write_text("PEM", encoding="utf-8")

    class FakeResponse(io.BytesIO):
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    monkeypatch.setattr(
        core.ssl,
        "get_default_verify_paths",
        lambda: SimpleNamespace(
            cafile=None,
            capath=None,
            openssl_cafile_env="SSL_CERT_FILE",
            openssl_capath_env="SSL_CERT_DIR",
        ),
    )
    fake_ctx = object()
    created_ca: list[str | None] = []
    monkeypatch.setattr(
        core.ssl,
        "create_default_context",
        lambda *, cafile=None: created_ca.append(cafile) or fake_ctx,
    )

    contexts: list[object] = []

    def fake_urlopen(_req: Any, *, timeout: int, context: object = None) -> FakeResponse:
        contexts.append(context)
        if context is None:
            raise urllib.error.URLError(ssl.SSLCertVerificationError("missing CA"))
        return FakeResponse(archive)

    monkeypatch.setattr(core.urllib.request, "urlopen", fake_urlopen)

    host = FakeHost(
        uv=None,
        is_windows=False,
        platform_key="darwin-arm64",
        uv_manifest={"darwin-arm64": ("uv-aarch64-apple-darwin.tar.gz", digest)},
        download_fn=lambda url, timeout: core._download_https(
            url,
            timeout,
            env={},
            is_windows=False,
            ca_bundles=(str(bundle),),
        ),
        run=RunRecorder(),
        probe=lambda _exe: (3, 15, 2),
    )

    result = provision(tmp_path, _spec(), _host=host)

    assert result["ok"] is True
    assert created_ca == [str(bundle)]
    assert contexts == [None, fake_ctx]
    installed_uv = tmp_path / ".uv-bin" / "uv"
    assert installed_uv.is_file()
    assert installed_uv.read_bytes() == b"fake-uv-bin"


def test_provision_replaces_old_uv_with_pinned_download(tmp_path: Path) -> None:
    archive = _make_tar_gz([("uv-aarch64-apple-darwin/uv", b"fresh-uv", 0)])
    digest = hashlib.sha256(archive).hexdigest()

    calls: list[list[str]] = []

    def runner(
        command: list[str], _cwd: Path, _env: dict[str, str], _timeout: int
    ) -> dict[str, Any]:
        calls.append(command)
        if command == ["/old/uv", "--version"]:
            return {"returncode": 0, "stdout": "uv 0.11.27\n", "stderr": ""}
        return {"returncode": 0, "stdout": "", "stderr": ""}

    host = FakeHost(
        uv="/old/uv",
        is_windows=False,
        platform_key="darwin-arm64",
        uv_manifest={"darwin-arm64": ("uv-aarch64-apple-darwin.tar.gz", digest)},
        download_fn=lambda _url, _t: archive,
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )

    result = provision(tmp_path, _spec(), _host=host)

    assert result["ok"] is True
    expected_uv = str(tmp_path / ".uv-bin" / "uv")
    assert any(cmd[0] == expected_uv and cmd[1:3] == ["python", "install"] for cmd in calls)


def test_provision_respects_no_uv_download_env_and_download_uv_flag(tmp_path: Path) -> None:
    host_env = FakeHost(
        env={core._NO_UV_DOWNLOAD_ENV: "1"},
        uv=None,
        platform_key="darwin-arm64",
        download_fn=lambda *_args: pytest.fail("download must not run when disabled"),
    )
    res_env = provision(tmp_path, _spec(), _host=host_env)
    assert res_env["ok"] is False
    assert res_env["reason"] == "needs_uv"

    host_flag = FakeHost(
        uv=None,
        platform_key="darwin-arm64",
        download_fn=lambda *_args: pytest.fail("download must not run when download_uv=False"),
    )
    res_flag = provision(tmp_path, _spec(download_uv=False), _host=host_flag)
    assert res_flag["ok"] is False
    assert res_flag["reason"] == "needs_uv"


def test_provision_rejects_uv_hash_mismatch_and_network_errors(tmp_path: Path) -> None:
    bad_archive = _make_tar_gz([("uv-aarch64-apple-darwin/uv", b"tampered", 0)])
    host_mismatch = FakeHost(
        uv=None,
        is_windows=False,
        platform_key="darwin-arm64",
        download_fn=lambda _url, _t: bad_archive,
    )
    res_mismatch = provision(tmp_path, _spec(), _host=host_mismatch)
    assert res_mismatch["ok"] is False
    assert res_mismatch["reason"] == "provision_failed"
    assert "SHA-256 mismatch" in res_mismatch["detail"]
    assert not (tmp_path / ".uv-bin" / "uv").exists()

    def failing_download(_url: str, _t: int) -> bytes:
        raise OSError("failed fetching https://user:secret_pw@example.com/uv.tar.gz")

    host_net = FakeHost(
        uv=None,
        is_windows=False,
        platform_key="darwin-arm64",
        download_fn=failing_download,
    )
    res_net = provision(tmp_path, _spec(), _host=host_net)
    assert res_net["ok"] is False
    assert res_net["reason"] == "provision_failed"
    assert "secret_pw" not in res_net["detail"]
    assert "***@" in res_net["detail"]


@pytest.mark.parametrize(
    ("platform_key", "is_windows", "archive_name", "payload_fn"),
    [
        (
            "darwin-arm64",
            False,
            "uv-aarch64-apple-darwin.tar.gz",
            lambda: _make_tar_gz([("../evil", b"x", 0), ("uv", b"uv", 0)]),
        ),
        (
            "darwin-arm64",
            False,
            "uv-aarch64-apple-darwin.tar.gz",
            lambda: _make_tar_gz([("uv-dir/uv", b"", 2)]),
        ),
        (
            "darwin-arm64",
            False,
            "uv-aarch64-apple-darwin.tar.gz",
            lambda: _make_tar_gz([("uv-dir/other", b"x", 0)]),
        ),
        (
            "windows-x86_64",
            True,
            "uv-x86_64-pc-windows-msvc.zip",
            lambda: _make_zip([("../evil.exe", b"x", 0), ("uv.exe", b"x", 0)]),
        ),
        (
            "windows-x86_64",
            True,
            "uv-x86_64-pc-windows-msvc.zip",
            lambda: _make_zip([("uv.exe", b"symlink", 0o120777 << 16)]),
        ),
        (
            "windows-x86_64",
            True,
            "uv-x86_64-pc-windows-msvc.zip",
            lambda: _make_zip([("other.exe", b"x", 0)]),
        ),
    ],
)
def test_provision_rejects_unsafe_or_incomplete_uv_archives(
    tmp_path: Path,
    platform_key: str,
    is_windows: bool,
    archive_name: str,
    payload_fn: Callable[[], bytes],
) -> None:
    archive = payload_fn()
    digest = hashlib.sha256(archive).hexdigest()

    host = FakeHost(
        uv=None,
        is_windows=is_windows,
        platform_key=platform_key,
        uv_manifest={platform_key: (archive_name, digest)},
        download_fn=lambda _url, _t: archive,
    )
    result = provision(tmp_path, _spec(), _host=host)
    assert result["ok"] is False
    assert result["reason"] == "provision_failed"
    assert not (tmp_path / "evil").exists()
    assert not (tmp_path / ".uv-bin" / ("uv.exe" if is_windows else "uv")).exists()


def test_no_consent_never_downloads_uv(tmp_path: Path) -> None:
    host = FakeHost(
        uv=None,
        platform_key="darwin-arm64",
        download_fn=lambda *_args: pytest.fail("download must not run without consent"),
        current=(3, 11, 13),
        probe=lambda _exe: None,
    )
    code = bootstrap([], tmp_path, _spec(), _host=host)
    assert code == 3
    assert host.reports[0]["reason"] == "python_too_old"


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell probe scripts")
def test_real_host_probe_and_verify_handles_noisy_stdout_and_legacy_python(tmp_path: Path) -> None:
    spec = _spec(verify_import="example_mcp")
    real_host = core._RealHost()

    # 1. Noisy import prints >2KB after version line -> still succeeds via -V fallback.
    noisy_py = tmp_path / "noisy_python"
    noisy_py.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-V" ]; then echo "Python 3.15.2"; exit 0; fi\n'
        'echo "3.15.2"\n'
        'printf "%0.sbanner " $(seq 1 400)\n'
        "exit 0\n",
        encoding="utf-8",
    )
    noisy_py.chmod(0o755)
    assert real_host.probe_and_verify(noisy_py, spec, tmp_path, {}) == ((3, 15, 2), True)

    # 2. Legacy Python rejecting -P -> falls back to -V and reports old version.
    legacy_py = tmp_path / "legacy_python"
    legacy_py.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-V" ]; then echo "Python 3.10.14"; exit 0; fi\n'
        'echo "Unknown option: -P" >&2\n'
        "exit 2\n",
        encoding="utf-8",
    )
    legacy_py.chmod(0o755)
    assert real_host.probe_and_verify(legacy_py, spec, tmp_path, {}) == ((3, 10, 14), False)


def test_post_handoff_reentry_skips_duplicate_verify_import_when_interpreter_matches(
    tmp_path: Path,
) -> None:
    seen: list[list[str]] = []
    spec = _spec(package_main=lambda args: seen.append(args) or 0)
    python = _fake_venv(tmp_path, spec)
    runner = RunRecorder()
    host = FakeHost(
        env={spec.env_var: str(python), core._HANDOFF_ENV_VAR: spec.env_var},
        executable=str(python),
        current=(3, 15, 2),
        run=runner,
    )

    code = bootstrap(["--flag"], tmp_path, spec, _host=host)

    assert code == 0
    assert seen == [["--flag"]]
    assert runner.commands == []
    assert core._HANDOFF_ENV_VAR not in host.env


def test_post_handoff_still_verifies_when_marker_missing_or_interpreter_differs(
    tmp_path: Path,
) -> None:
    spec = _spec(package_main=lambda _args: 0)
    python = _fake_venv(tmp_path, spec)

    # 1. Missing _HANDOFF_ENV_VAR even when spec.env_var matches host.executable.
    runner_no_marker = RunRecorder(failures={"example_mcp"})
    host_no_marker = FakeHost(
        env={spec.env_var: str(python)},
        executable=str(python),
        current=(3, 15, 2),
        run=runner_no_marker,
        probe=lambda _exe: (3, 15, 2),
    )
    code_no_marker = bootstrap([], tmp_path, spec, _host=host_no_marker)
    assert code_no_marker == 6
    assert any("example_mcp" in cmd for cmd in runner_no_marker.commands)

    # 2. spec.env_var names a different interpreter than host.executable.
    other_python = tmp_path / "other" / "python"
    other_python.parent.mkdir(parents=True)
    other_python.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    runner_diff = RunRecorder(failures={"example_mcp"})
    host_diff = FakeHost(
        env={spec.env_var: str(other_python), core._HANDOFF_ENV_VAR: spec.env_var},
        executable=str(python),
        current=(3, 15, 2),
        run=runner_diff,
        probe=lambda _exe: (3, 15, 2),
    )
    code_diff = bootstrap([], tmp_path, spec, _host=host_diff)
    assert code_diff == 6
    assert any("example_mcp" in cmd for cmd in runner_diff.commands)


def test_post_handoff_does_not_resolve_venv_python_symlink_target(tmp_path: Path) -> None:
    """A ``.venv/bin/python`` symlink must not match its base interpreter target."""

    spec = _spec(package_main=lambda _args: 0)
    base_python = tmp_path / "base" / "python"
    base_python.parent.mkdir(parents=True)
    base_python.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")

    venv_py = venv_python(tmp_path, spec.venv_dir)
    venv_py.parent.mkdir(parents=True)
    try:
        venv_py.symlink_to(base_python)
    except OSError:
        pytest.skip("symlinks are unavailable in this environment")

    runner = RunRecorder(failures={"example_mcp"})
    host = FakeHost(
        env={spec.env_var: str(venv_py), core._HANDOFF_ENV_VAR: spec.env_var},
        executable=str(base_python),
        current=(3, 15, 2),
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )
    code = bootstrap([], tmp_path, spec, _host=host)

    assert code == 6
    assert any("example_mcp" in cmd for cmd in runner.commands)


def test_musl_linux_returns_needs_uv_when_uv_missing(tmp_path: Path) -> None:
    host = FakeHost(
        uv=None,
        platform_key=None,
        current=(3, 11, 13),
        probe=lambda _exe: None,
        download_fn=lambda *_args: pytest.fail("download must not run on musl Linux"),
    )

    code = bootstrap(["--install-python"], tmp_path, _spec(), _host=host)

    assert code == 4
    assert host.reports[0]["reason"] == "needs_uv"
    assert host.reports[0]["tip"] == core.UV_INSTALL


def _run_next_scenario(
    tmp_path: Path,
    scenario: str,
    *,
    is_windows: bool,
    env: dict[str, str] | None = None,
    executable: str = "/custom/bin/python-3.9",
    entrypoint: str = "first_run.py",
    uv: str | None = None,
) -> tuple[int, dict[str, Any]]:
    spec = _spec(entrypoint=entrypoint)
    host_env = dict(env) if env is not None else {}
    if scenario == "python_too_old":
        host = FakeHost(
            env=host_env,
            executable=executable,
            is_windows=is_windows,
            platform_key=None,
            current=(3, 11, 13),
            probe=lambda _exe: None,
        )
    elif scenario == "needs_install_running":
        host = FakeHost(
            env=host_env,
            executable=executable,
            is_windows=is_windows,
            platform_key=None,
            current=(3, 14, 10),
            run=ScriptedRunner([1]),
            probe=lambda _exe: None,
        )
    elif scenario == "needs_install_repair":
        host = FakeHost(
            env=host_env,
            executable=executable,
            is_windows=is_windows,
            platform_key=None,
            current=(3, 11, 13),
            run=RunRecorder(failures={"example_mcp"}),
            probe=lambda _exe: (3, 15, 2),
        )
        _fake_venv(tmp_path, spec, host=host)
    else:
        raise AssertionError(f"unexpected scenario: {scenario}")

    code = bootstrap([], tmp_path, spec, uv=uv, _host=host)
    return code, host.reports[0]


@pytest.mark.parametrize("is_windows", [False, True])
@pytest.mark.parametrize(
    ("scenario", "expected_code", "expected_reason"),
    [
        ("python_too_old", 3, "python_too_old"),
        ("needs_install_running", 6, "needs_install"),
        ("needs_install_repair", 6, "needs_install"),
    ],
)
def test_next_command_direct_python_fallback_respects_host_os_and_overrides(
    tmp_path: Path,
    is_windows: bool,
    scenario: str,
    expected_code: int,
    expected_reason: str,
) -> None:
    """Direct-Python fallback uses python3 on POSIX and python on Windows, even with uv= override."""

    assert core._RealHost().is_windows is (os.name == "nt")
    expected_py = "python" if is_windows else "python3"

    code, report = _run_next_scenario(
        tmp_path,
        scenario,
        is_windows=is_windows,
        entrypoint="scripts/setup.py",
        uv="/fake/uv",
    )

    assert code == expected_code
    assert report["reason"] == expected_reason
    assert report["next"] == f"{expected_py} scripts/setup.py --install-python"


@pytest.mark.parametrize(
    ("starter_env", "starter_file", "expected_next"),
    [
        ("sh", "bootstrap.sh", "./bootstrap.sh --install-python"),
        (" sh ", "bootstrap.sh", "./bootstrap.sh --install-python"),
        (
            "ps1",
            "bootstrap.ps1",
            "powershell -NoProfile -ExecutionPolicy Bypass -File .\\bootstrap.ps1 --install-python",
        ),
        (
            " ps1 ",
            "bootstrap.ps1",
            "powershell -NoProfile -ExecutionPolicy Bypass -File .\\bootstrap.ps1 --install-python",
        ),
    ],
)
@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("python_too_old", 3),
        ("needs_install_running", 6),
        ("needs_install_repair", 6),
    ],
)
def test_next_command_propagates_allowlisted_starter_when_root_file_exists(
    tmp_path: Path,
    starter_env: str,
    starter_file: str,
    expected_next: str,
    scenario: str,
    expected_code: int,
) -> None:
    """Allowlisted MCP_BOOTSTRAP_STARTER emits starter next command when verified at root."""

    (tmp_path / starter_file).write_text("# starter\n", encoding="utf-8", newline="\n")

    code, report = _run_next_scenario(
        tmp_path,
        scenario,
        is_windows=(starter_file == "bootstrap.ps1"),
        env={"MCP_BOOTSTRAP_STARTER": starter_env},
    )

    assert code == expected_code
    assert report["next"] == expected_next


@pytest.mark.parametrize("is_windows", [False, True])
@pytest.mark.parametrize(
    ("starter_env", "create_other_starter", "create_dir_instead"),
    [
        ("sh", False, False),
        ("sh", True, False),
        ("sh", False, True),
        ("ps1", False, False),
        ("ps1", True, False),
        ("ps1", False, True),
    ],
)
def test_next_command_falls_back_when_starter_file_missing_or_directory(
    tmp_path: Path,
    is_windows: bool,
    starter_env: str,
    create_other_starter: bool,
    create_dir_instead: bool,
) -> None:
    """Missing starter file (or a directory at that name) falls back to direct Python."""

    wanted = "bootstrap.sh" if starter_env == "sh" else "bootstrap.ps1"
    other = "bootstrap.ps1" if starter_env == "sh" else "bootstrap.sh"

    expected_py = "python" if is_windows else "python3"
    for scenario, expected_code in (
        ("python_too_old", 3),
        ("needs_install_running", 6),
        ("needs_install_repair", 6),
    ):
        proj = tmp_path / scenario
        proj.mkdir()
        if create_dir_instead:
            (proj / wanted).mkdir()
        if create_other_starter:
            (proj / other).write_text("# other starter\n", encoding="utf-8", newline="\n")
        code, report = _run_next_scenario(
            proj,
            scenario,
            is_windows=is_windows,
            env={"MCP_BOOTSTRAP_STARTER": starter_env},
        )
        assert code == expected_code
        assert report["next"] == f"{expected_py} first_run.py --install-python"


@pytest.mark.parametrize(
    ("starter_env", "starter_file"),
    [("sh", "bootstrap.sh"), ("ps1", "bootstrap.ps1")],
)
def test_next_command_ignores_dangling_starter_symlink(
    tmp_path: Path, starter_env: str, starter_file: str
) -> None:
    """A dangling starter symlink at root must not satisfy the root-file check."""

    link = tmp_path / starter_file
    try:
        link.symlink_to(tmp_path / "missing-target")
    except OSError:
        pytest.skip("symlinks are unavailable in this environment")

    code, report = _run_next_scenario(
        tmp_path,
        "python_too_old",
        is_windows=False,
        env={"MCP_BOOTSTRAP_STARTER": starter_env},
    )
    assert code == 3
    assert report["next"] == "python3 first_run.py --install-python"


@pytest.mark.parametrize(
    "bad_starter",
    [
        "",
        "   ",
        "sh; rm -rf /",
        "ps1 && calc",
        "cmd",
        "bash",
        "PS1",
        "SH",
        "../bootstrap.sh",
    ],
)
@pytest.mark.parametrize("is_windows", [False, True])
def test_next_command_ignores_untrusted_starter_values_and_never_interpolates(
    tmp_path: Path, bad_starter: str, is_windows: bool
) -> None:
    """Untrusted MCP_BOOTSTRAP_STARTER values and host.executable never enter report['next']."""

    (tmp_path / "bootstrap.sh").write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    (tmp_path / "bootstrap.ps1").write_text("# ps1\n", encoding="utf-8", newline="\n")
    expected_py = "python" if is_windows else "python3"
    weird_exe = "/untrusted/executable/python3.9-custom"

    for scenario, expected_code in (
        ("python_too_old", 3),
        ("needs_install_running", 6),
        ("needs_install_repair", 6),
    ):
        proj = tmp_path / scenario
        proj.mkdir()
        (proj / "bootstrap.sh").write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
        (proj / "bootstrap.ps1").write_text("# ps1\n", encoding="utf-8", newline="\n")
        code, report = _run_next_scenario(
            proj,
            scenario,
            is_windows=is_windows,
            env={"MCP_BOOTSTRAP_STARTER": bad_starter},
            executable=weird_exe,
        )
        assert code == expected_code
        assert report["next"] == f"{expected_py} first_run.py --install-python"
        assert weird_exe not in report["next"]
        if bad_starter.strip():
            assert bad_starter.strip() not in report["next"]


def test_uv_version_probe_is_cached_across_resolution_and_failure_tip(tmp_path: Path) -> None:
    """``uv --version`` must not be re-probed once resolution already determined it."""

    # 1. Existing recent uv probed during resolution -> failure tip reuses cached version.
    recent_runner = UvVersionRunner("0.13.7")
    recent_host = FakeHost(
        uv="/usr/bin/uv",
        platform_key="darwin-arm64",
        run=recent_runner,
        probe=lambda _exe: None,
    )
    recent_result = provision(tmp_path, _spec(), _host=recent_host)
    assert recent_result["ok"] is False
    assert "tip" not in recent_result
    assert sum(1 for call in recent_runner.calls if call[0][1:] == ["--version"]) == 1

    # 2. Old uv replaced by pinned download -> failure after download does not probe downloaded uv.
    archive = _make_tar_gz([("uv-aarch64-apple-darwin/uv", b"fresh-uv", 0)])
    digest = hashlib.sha256(archive).hexdigest()
    replace_runner = UvVersionRunner("0.11.27")
    replace_host = FakeHost(
        uv="/old/uv",
        is_windows=False,
        platform_key="darwin-arm64",
        uv_manifest={"darwin-arm64": ("uv-aarch64-apple-darwin.tar.gz", digest)},
        download_fn=lambda _url, _t: archive,
        run=replace_runner,
        probe=lambda _exe: None,
    )
    replace_result = provision(tmp_path, _spec(), _host=replace_host)
    assert replace_result["ok"] is False
    assert "tip" not in replace_result
    version_probes = [call[0] for call in replace_runner.calls if call[0][1:] == ["--version"]]
    assert version_probes == [["/old/uv", "--version"]]

    # 3. Pre-probed version cached by find_uv -> failure tip uses it with zero extra probes.
    cached_runner = UvVersionRunner("0.11.27")
    cached_host = FakeHost(
        uv="/old/uv",
        uv_version=(0, 11, 27),
        platform_key=None,
        run=cached_runner,
        probe=lambda _exe: None,
    )
    cached_result = provision(tmp_path, _spec(), _host=cached_host)
    assert cached_result["ok"] is False
    assert "0.11.27" in cached_result["tip"]
    assert not any(call[0][1:] == ["--version"] for call in cached_runner.calls)


def test_host_overrides_platform_key_remains_truthful_when_uv_is_pinned(tmp_path: Path) -> None:
    """Caller-pinned ``uv=`` must suppress download without lying about ``platform_key()``."""

    base = FakeHost(
        platform_key="darwin-arm64",
        download_fn=lambda *_args: pytest.fail("download must not run when caller pinned uv="),
        probe=lambda _exe: None,
    )
    overridden = core._HostOverrides(base, uv="/fake/uv")
    assert overridden.platform_key() == "darwin-arm64"

    runner = UvVersionRunner("0.11.27")
    result = provision(tmp_path, _spec(), uv="/fake/uv", run=runner, _host=base)
    assert result["ok"] is False
    assert result["reason"] == "provision_failed"
    assert "0.11.27" in result["tip"]


def test_handoff_token_is_popped_before_continuation_runs(tmp_path: Path) -> None:
    """``_MCP_BOOTSTRAP_HANDED_OFF`` must be gone before ``continuation`` runs."""

    observed_handoff: list[str | None] = []
    observed_interpreter: list[str | None] = []

    spec = _spec()
    python = _fake_venv(tmp_path, spec)
    host = FakeHost(
        env={spec.env_var: str(python), core._HANDOFF_ENV_VAR: spec.env_var},
        executable=str(python),
        current=(3, 15, 2),
    )

    def main(args: list[str]) -> int:
        assert args == ["--python=/not-a-flag"]
        observed_handoff.append(host.env.get(core._HANDOFF_ENV_VAR))
        observed_interpreter.append(host.env.get(spec.env_var))
        return 0

    code = bootstrap(["--python=/not-a-flag"], tmp_path, spec, main_fn=main, _host=host)

    assert code == 0
    assert observed_handoff == [None]
    assert observed_interpreter == [str(python)]
    assert core._HANDOFF_ENV_VAR not in host.env


def test_handoff_leaves_unrelated_app_reentry_token_intact(tmp_path: Path) -> None:
    """A re-entry token belonging to another app must neither be popped nor skip flag parsing."""

    spec = _spec(env_var="APP_A_INTERPRETER")
    host = FakeHost(
        env={core._HANDOFF_ENV_VAR: "OTHER_APP_INTERPRETER"},
        current=(3, 11, 13),
    )

    code = bootstrap(["--python"], tmp_path, spec, _host=host)

    assert code == 2
    assert host.reports[0]["reason"] == "python_flag_missing"
    assert host.env[core._HANDOFF_ENV_VAR] == "OTHER_APP_INTERPRETER"
