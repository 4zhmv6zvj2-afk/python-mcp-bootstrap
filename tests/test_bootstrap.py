"""Selection, consent, provisioning, and handoff tests."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from python_mcp_bootstrap import core
from python_mcp_bootstrap.core import (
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


def _fake_venv(root: Path, spec: BootstrapSpec, *, is_windows: bool | None = None) -> Path:
    python = (
        venv_python(root, spec.venv_dir)
        if is_windows is None
        else core._venv_python_for_platform(root, spec.venv_dir, is_windows=is_windows)
    )
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    return python


def _clear_uv_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: tmp_path / "empty-home"))


def test_python_override_that_cannot_import_the_app_fails_verification(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
    spec = _spec(verify_import=None)
    _fake_venv(tmp_path, spec)

    def raising_exec(_path: str, _argv: list[str], _env: dict[str, str]) -> None:
        raise OSError("interpreter vanished")

    code = bootstrap(
        [],
        tmp_path,
        spec,
        exec_fn=raising_exec,
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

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
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MCP_BOOTSTRAP_STARTER", raising=False)
    monkeypatch.setattr(
        core, "find_uv", lambda *_a, **_kw: pytest.fail("find_uv must not run without consent")
    )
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
    assert report["found"] == "3.11.13"
    assert report["required"] == ">=3.12"
    assert report["needs_consent"] is True
    assert report["card"] == core.CARD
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


def test_consent_without_uv_returns_needs_uv(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_uv_env(monkeypatch, tmp_path)
    spec = _spec()
    execs = ExecRecorder()
    runs = RunRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runs,
        current=(3, 11, 13),
        probe=lambda _exe: None,
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 4
    assert report["reason"] == "needs_uv"
    assert report["app"] == "example-mcp"
    assert report["tip"] == spec.uv_install
    assert "docs.astral.sh" in report["tip"]
    assert "curl" not in report["tip"]
    assert "|" not in report["tip"]
    assert report["installed"] is False
    assert execs.calls == []
    assert runs.calls == []


def test_explicit_uv_overrides_mcp_bootstrap_uv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", "/env/uv")
    runner = RunRecorder()
    result = provision(
        tmp_path,
        _spec(),
        uv="/explicit/uv",
        run=runner,
        probe=lambda _exe: (3, 15, 2),
    )
    assert result["ok"] is True
    assert runner.calls[0][0][0] == "/explicit/uv"


def test_python_override_is_checked_before_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _spec()
    execs = ExecRecorder()

    code = bootstrap(
        ["--python", "/fake/python3.11"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=RunRecorder(),
        current=(3, 11, 13),
        probe=lambda _exe: (3, 11, 9),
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


@pytest.mark.parametrize(
    "args",
    [
        ["--python"],
        ["--python="],
        ["--python", "--install-python"],
        ["--python", "-x"],
        ["--python=-x"],
    ],
)
def test_incomplete_python_override_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    code = bootstrap(args, tmp_path, _spec(), current=(3, 11, 13))
    report = json.loads(capsys.readouterr().out)
    assert code == 2
    assert report["reason"] == "python_flag_missing"
    assert report["app"] == "example-mcp"


def test_a_good_running_python_calls_continuation_and_sets_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_MCP_INTERPRETER", "before")
    seen_args: list[list[str]] = []
    seen_env: list[str | None] = []

    def main(args: list[str]) -> int:
        seen_args.append(args)
        seen_env.append(os.environ.get("EXAMPLE_MCP_INTERPRETER"))
        return 0

    spec = _spec(package_main=main)
    code = bootstrap(["--verbose"], tmp_path, spec, run=RunRecorder(), current=(3, 14, 10))
    assert code == 0
    assert seen_args == [["--verbose"]]
    assert seen_env == [sys.executable]


def test_running_good_python_without_continuation_raises_value_error(tmp_path: Path) -> None:
    spec = _spec(verify_import=None, package_main=None)
    with pytest.raises(
        ValueError,
        match=re.escape("BootstrapSpec.package_main or main_fn is required to continue in-process"),
    ):
        bootstrap([], tmp_path, spec, current=(3, 15, 2))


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

    def probe(exe: str) -> tuple[int, int, int]:
        probes.append(exe)
        return (3, 10, 6) if len(probes) == 1 else (3, 15, 2)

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

    bad = tmp_path / "bad_python"
    bad.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    bad.chmod(0o755)
    assert interpreter_version(bad) is None

    pre = tmp_path / "pre_python"
    pre.write_text("#!/bin/sh\nprintf '3.14.0rc1\\n'\n", encoding="utf-8")
    pre.chmod(0o755)
    assert interpreter_version(pre) is None

    assert interpreter_version(tmp_path / "missing") is None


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


def test_venv_locked_is_reported_without_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)

    def locked(_self: Path, _dst: Path) -> None:
        raise OSError("locked with https://user:s3cret@example.com/pkg")

    monkeypatch.setattr(Path, "rename", locked)
    result = provision(tmp_path, spec, uv="/fake/uv", probe=lambda _exe: (3, 10, 6))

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


def test_run_command_edge_cases_and_redaction(tmp_path: Path) -> None:
    empty = core.run_command([], tmp_path, {}, 1)
    assert empty["returncode"] == 2
    assert empty["stderr"] == "empty command"

    missing = core.run_command([str(tmp_path / "missing")], tmp_path, {}, 1)
    assert missing["returncode"] != 0
    assert missing["stderr"]

    undecodable = core.run_command(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff')"], tmp_path, {}, 5
    )
    assert undecodable["returncode"] == 0
    assert "\ufffd" in undecodable["stdout"]

    script = (
        "import sys; "
        "print('HEAD ' + 'x' * 2200, file=sys.stderr); "
        "print('https://user:pass@example.com', file=sys.stderr); "
        'print(\'{"Cookie": "session=secret-cookie"}\', file=sys.stderr); '
        "print('Authorization: Bearer abcdefghijklmnop', file=sys.stderr)"
    )
    redacted = core.run_command([sys.executable, "-c", script], tmp_path, {}, 5)
    assert len(redacted["stderr"]) == 2000
    assert "HEAD " not in redacted["stderr"]
    assert "user:pass" not in redacted["stderr"]
    assert "secret-cookie" not in redacted["stderr"]
    assert "abcdefghijklmnop" not in redacted["stderr"]
    assert "https://***@example.com" in redacted["stderr"]
    assert '"Cookie": ***' in redacted["stderr"]
    assert "Bearer ***" in redacted["stderr"]


def test_steps_redact_credentials_in_commands(tmp_path: Path) -> None:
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


def test_move_aside_uses_numbered_backup_and_skips_dangling_symlink(tmp_path: Path) -> None:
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


def test_existing_good_venv_with_missing_module_needs_repair_consent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MCP_BOOTSTRAP_STARTER", raising=False)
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
    execs = ExecRecorder()

    code = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=record_probe,
    )

    assert code == 0
    commands = runner.commands
    assert len(commands) == 3
    assert len(probed) == 2
    assert any("pip install --python" in command and "-e ." in command for command in commands)
    assert any("example_mcp" in command for command in commands)
    assert not any("python install" in command for command in commands)
    assert not any("venv .venv" in command for command in commands)
    assert (tmp_path / ".python-version").exists() is False


def test_flat_layout_verify_import_fails_without_install(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    flat = tmp_path / "example_mcp"
    flat.mkdir()
    (flat / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")

    spec = _spec()
    for key in ("PYTHONPATH", "PYTHONSAFEPATH", "PYTHONHOME"):
        monkeypatch.delenv(key, raising=False)
    plain = core.run_command(
        [sys.executable, "-c", "import example_mcp"], tmp_path, dict(os.environ), 60
    )
    assert plain["returncode"] == 0

    monkeypatch.setattr(core, "venv_python", lambda *_a, **_kw: Path(sys.executable))
    execs = ExecRecorder()
    code = bootstrap(
        [],
        tmp_path,
        spec,
        exec_fn=execs,
        run=core.run_command,
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 6
    assert report["reason"] == "needs_install"
    assert report["installed"] is False
    assert execs.calls == []


def test_reuse_path_preserves_existing_or_absent_pin(tmp_path: Path) -> None:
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

    pin.unlink()
    runner2 = ScriptedRunner([1, 0, 0])
    result2 = provision(
        tmp_path,
        spec,
        uv="/fake/uv",
        run=runner2,
        probe=lambda _exe: (3, 14, 10),
    )
    assert result2["ok"] is True
    assert not pin.exists()


def test_utf16_and_directory_pin_file_return_pin_write_failed(tmp_path: Path) -> None:
    spec = _spec()
    (tmp_path / ".python-version").write_bytes("3.15.2\n".encode("utf-16"))
    res_utf16 = provision(
        tmp_path, spec, uv="/fake/uv", run=RunRecorder(), probe=lambda _exe: (3, 15, 2)
    )
    assert res_utf16["ok"] is False
    assert res_utf16["reason"] == "pin_write_failed"
    assert res_utf16["detail"]
    assert list(tmp_path.glob(".*.tmp")) == []

    (tmp_path / ".python-version").unlink()
    (tmp_path / ".python-version").mkdir()
    res_dir = provision(
        tmp_path, spec, uv="/fake/uv", run=RunRecorder(), probe=lambda _exe: (3, 15, 2)
    )
    assert res_dir["ok"] is False
    assert res_dir["reason"] == "pin_write_failed"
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
    spec = _spec(package_main=lambda args: seen.append(args) or 0, verify_import=None)
    assert bootstrap([], tmp_path, spec, current=(3, 12, 13)) == 0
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
    assert "--no-build-isolation" not in project_command
    assert commands.index(requirements_command) < commands.index(project_command)
    assert "-e ." in project_command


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


def test_requirements_and_build_requirements_flow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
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
    build_cmd = next(c for c in commands if "requirements-build.txt" in c)
    runtime_cmd = next(c for c in commands if "requirements-runtime.txt" in c)
    project_cmd = next(c for c in commands if "-e ." in c)
    assert "--require-hashes" in build_cmd
    assert "--require-hashes" in runtime_cmd
    assert "--no-deps" in project_cmd
    assert "--no-build-isolation" in project_cmd
    assert commands.index(build_cmd) < commands.index(runtime_cmd) < commands.index(project_cmd)

    # No duplicate flags when caller already supplies them.
    dedup_runner = RunRecorder()
    dedup_spec = _spec(
        build_requirements=("requirements-build.txt",),
        install_args=("--no-build-isolation", "--no-deps", "-e", "."),
    )
    assert provision(
        tmp_path, dedup_spec, uv="/fake/uv", run=dedup_runner, probe=lambda _e: (3, 15, 2)
    )["ok"]
    project_argv = next(call[0] for call in dedup_runner.calls if "-e" in call[0])
    assert project_argv.count("--no-build-isolation") == 1
    assert project_argv.count("--no-deps") == 1

    # Failure in build_requirements stops before runtime and project.
    fail_build = RunRecorder(failures={"requirements-build.txt"})
    code_b = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=fail_build,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )
    assert code_b == 5
    assert json.loads(capsys.readouterr().out)["reason"] == "build_requirements_failed"
    assert not any("requirements-runtime.txt" in c for c in fail_build.commands)

    # Failure in runtime requirements stops before project.
    fail_rt = RunRecorder(failures={"requirements-runtime.txt"})
    code_r = bootstrap(
        ["--install-python"],
        tmp_path,
        spec,
        exec_fn=ExecRecorder(),
        run=fail_rt,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 15, 2),
    )
    assert code_r == 5
    assert json.loads(capsys.readouterr().out)["reason"] == "runtime_requirements_failed"
    assert not any("--no-deps" in c for c in fail_rt.commands)


def test_missing_requirements_stop_before_moving_venv_or_subprocesses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_venv(tmp_path, _spec())
    execs = ExecRecorder()
    runner = RunRecorder()

    code_build = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(build_requirements=("missing-build.txt",)),
        exec_fn=execs,
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 9, 6),
    )
    assert code_build == 5
    assert json.loads(capsys.readouterr().out)["reason"] == "build_requirements_failed"

    code_rt = bootstrap(
        ["--install-python"],
        tmp_path,
        _spec(requirements=("missing-rt.txt",)),
        exec_fn=execs,
        run=runner,
        uv="/fake/uv",
        current=(3, 11, 13),
        probe=lambda _exe: (3, 9, 6),
    )
    assert code_rt == 5
    assert json.loads(capsys.readouterr().out)["reason"] == "runtime_requirements_failed"
    assert (tmp_path / ".venv").is_dir()
    assert not (tmp_path / ".venv.previous").exists()
    assert runner.calls == []
    assert execs.calls == []


def test_requirements_run_on_repair_and_skip_on_ready_venv(tmp_path: Path) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(
        build_requirements=("requirements-build.txt",),
        requirements=("requirements-runtime.txt",),
    )
    _fake_venv(tmp_path, spec)

    repair_runner = ScriptedRunner([1, 0, 0, 0, 0])
    repaired = provision(
        tmp_path, spec, uv="/fake/uv", run=repair_runner, probe=lambda _exe: (3, 15, 2)
    )
    assert repaired["ok"] is True
    assert not any("python install" in c for c in repair_runner.commands)

    ready_runner = RunRecorder()
    ready = provision(
        tmp_path,
        _spec(build_requirements=("missing.txt",)),
        uv="/fake/uv",
        run=ready_runner,
        probe=lambda _exe: (3, 15, 2),
    )
    assert ready["ok"] is True
    assert ready["ran_install"] is False
    assert ready["steps"] == []


def test_double_dash_args_are_not_reparsed_after_exec_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    probed: list[str] = []

    def record_probe(exe: str) -> tuple[int, int, int]:
        probed.append(exe)
        return (3, 15, 2)

    spec = _spec(package_main=lambda args: seen.append(args) or 0)
    python = _fake_venv(tmp_path, spec)
    execs = ExecRecorder()

    code = bootstrap(
        ["--", "--python=/evil/python", "--install-python"],
        tmp_path,
        spec,
        exec_fn=execs,
        run=RunRecorder(),
        current=(3, 11, 13),
        probe=record_probe,
    )
    assert code == 0
    _path, argv, env = execs.calls[0]
    assert argv == [
        str(python),
        str(tmp_path / "first_run.py"),
        "--python=/evil/python",
        "--install-python",
    ]

    probed.clear()
    monkeypatch.setenv(spec.env_var, env[spec.env_var])
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, env[core._HANDOFF_ENV_VAR])
    monkeypatch.setattr(core.sys, "executable", str(python))
    reentry_code = bootstrap(argv[2:], tmp_path, spec, current=(3, 15, 2), probe=record_probe)
    assert reentry_code == 0
    assert probed == []
    assert seen == [["--python=/evil/python", "--install-python"]]
    assert core._HANDOFF_ENV_VAR not in os.environ


@pytest.mark.parametrize("is_windows", [False, True])
def test_bootstrap_selects_platform_venv_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(core, "_is_windows", lambda: is_windows)
    spec = _spec()
    expected_python = _fake_venv(tmp_path, spec, is_windows=is_windows)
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
    assert execs.calls[0][0] == str(expected_python)


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell probe scripts")
def test_probe_and_verify_handles_missing_no_verify_noisy_stdout_and_legacy_python(
    tmp_path: Path,
) -> None:
    spec = _spec(verify_import="example_mcp")

    # Missing file.
    assert core._probe_and_verify(
        tmp_path / "absent", spec, tmp_path, {}, run=None, probe=None
    ) == (
        None,
        False,
    )

    # verify_import=None skips -I -P and uses -V probe.
    ok_py = tmp_path / "ok_python"
    ok_py.write_text("#!/bin/sh\necho 'Python 3.15.2'\n", encoding="utf-8")
    ok_py.chmod(0o755)
    assert core._probe_and_verify(
        ok_py, _spec(verify_import=None), tmp_path, {}, run=None, probe=None
    ) == ((3, 15, 2), True)

    # Noisy import prints >2KB after version line -> falls back to -V.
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
    assert core._probe_and_verify(noisy_py, spec, tmp_path, {}, run=None, probe=None) == (
        (3, 15, 2),
        True,
    )

    # Legacy Python rejecting -P -> falls back to -V and reports old version.
    legacy_py = tmp_path / "legacy_python"
    legacy_py.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-V" ]; then echo "Python 3.10.14"; exit 0; fi\n'
        'echo "Unknown option: -P" >&2\n'
        "exit 2\n",
        encoding="utf-8",
    )
    legacy_py.chmod(0o755)
    assert core._probe_and_verify(legacy_py, spec, tmp_path, {}, run=None, probe=None) == (
        (3, 10, 14),
        False,
    )


def test_isolated_verify_fused_probe_and_verify_with_real_interpreter(tmp_path: Path) -> None:
    spec = _spec(verify_import="pytest")
    found, verified = core._probe_and_verify(
        Path(sys.executable), spec, tmp_path, dict(os.environ), run=None, probe=None
    )
    assert found is not None and found >= spec.required
    assert verified is True


def test_post_handoff_reentry_verify_behavior_and_symlink_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str]] = []
    spec = _spec(package_main=lambda args: seen.append(args) or 0)
    python = _fake_venv(tmp_path, spec)

    # 1. Matching interpreter and token skips duplicate verify_import and pops token.
    monkeypatch.setenv(spec.env_var, str(python))
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, spec.env_var)
    monkeypatch.setattr(core.sys, "executable", str(python))
    runner = RunRecorder()
    assert bootstrap(["--python=/not-a-flag"], tmp_path, spec, run=runner) == 0
    assert seen == [["--python=/not-a-flag"]]
    assert runner.commands == []
    assert core._HANDOFF_ENV_VAR not in os.environ

    # 2. Missing _HANDOFF_ENV_VAR still verifies.
    runner_no_marker = RunRecorder(failures={"example_mcp"})
    assert bootstrap([], tmp_path, spec, run=runner_no_marker, probe=lambda _exe: (3, 15, 2)) == 6
    capsys.readouterr()
    assert any("example_mcp" in cmd for cmd in runner_no_marker.commands)

    # 3. Symlinked .venv/bin/python does not match base interpreter target.
    base_python = tmp_path / "base" / "python"
    base_python.parent.mkdir(parents=True)
    base_python.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    link_venv = tmp_path / "linkproj"
    venv_py = venv_python(link_venv, spec.venv_dir)
    venv_py.parent.mkdir(parents=True)
    try:
        venv_py.symlink_to(base_python)
    except OSError:
        pytest.skip("symlinks are unavailable in this environment")
    monkeypatch.setenv(spec.env_var, str(venv_py))
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, spec.env_var)
    monkeypatch.setattr(core.sys, "executable", str(base_python))
    runner_sym = RunRecorder(failures={"example_mcp"})
    assert bootstrap([], link_venv, spec, run=runner_sym, probe=lambda _exe: (3, 15, 2)) == 6
    capsys.readouterr()
    assert any("example_mcp" in cmd for cmd in runner_sym.commands)


def test_handoff_token_is_popped_before_continuation_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_MCP_BOOTSTRAP_HANDED_OFF`` must be gone before ``continuation`` runs."""

    observed_handoff: list[str | None] = []
    observed_interpreter: list[str | None] = []

    spec = _spec()
    python = _fake_venv(tmp_path, spec)
    monkeypatch.setenv(spec.env_var, str(python))
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, spec.env_var)
    monkeypatch.setattr(core.sys, "executable", str(python))

    def main(args: list[str]) -> int:
        assert args == ["--python=/not-a-flag"]
        observed_handoff.append(os.environ.get(core._HANDOFF_ENV_VAR))
        observed_interpreter.append(os.environ.get(spec.env_var))
        return 0

    code = bootstrap(["--python=/not-a-flag"], tmp_path, spec, main_fn=main)

    assert code == 0
    assert observed_handoff == [None]
    assert observed_interpreter == [str(python)]
    assert core._HANDOFF_ENV_VAR not in os.environ


def test_handoff_leaves_unrelated_app_reentry_token_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, "OTHER_APP_INTERPRETER")
    spec = _spec(env_var="APP_A_INTERPRETER")
    assert bootstrap(["--python"], tmp_path, spec, current=(3, 11, 13)) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "python_flag_missing"
    assert os.environ[core._HANDOFF_ENV_VAR] == "OTHER_APP_INTERPRETER"


def _run_next_scenario(
    tmp_path: Path,
    scenario: str,
    *,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    is_windows: bool,
    starter_env: str | None = None,
    executable: str = "/custom/bin/python-3.11",
    entrypoint: str = "first_run.py",
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(core, "_is_windows", lambda: is_windows)
    monkeypatch.setattr(core.sys, "executable", executable)
    if starter_env is None:
        monkeypatch.delenv("MCP_BOOTSTRAP_STARTER", raising=False)
    else:
        monkeypatch.setenv("MCP_BOOTSTRAP_STARTER", starter_env)
    spec = _spec(entrypoint=entrypoint)
    if scenario == "python_too_old":
        code = bootstrap([], tmp_path, spec, current=(3, 11, 13), probe=lambda _exe: None)
    elif scenario == "needs_install_running":
        code = bootstrap([], tmp_path, spec, current=(3, 14, 10), run=ScriptedRunner([1]))
    elif scenario == "needs_install_repair":
        _fake_venv(tmp_path, spec, is_windows=is_windows)
        code = bootstrap(
            [],
            tmp_path,
            spec,
            current=(3, 11, 13),
            run=RunRecorder(failures={"example_mcp"}),
            probe=lambda _exe: (3, 15, 2),
        )
    else:
        raise AssertionError(f"unexpected scenario: {scenario}")
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("is_windows", [False, True])
@pytest.mark.parametrize(
    ("scenario", "expected_code", "expected_reason"),
    [
        ("python_too_old", 3, "python_too_old"),
        ("needs_install_running", 6, "needs_install"),
        ("needs_install_repair", 6, "needs_install"),
    ],
)
def test_next_command_direct_python_fallback_respects_os(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    is_windows: bool,
    scenario: str,
    expected_code: int,
    expected_reason: str,
) -> None:
    expected_py = "python" if is_windows else "python3"
    code, report = _run_next_scenario(
        tmp_path,
        scenario,
        monkeypatch=monkeypatch,
        capsys=capsys,
        is_windows=is_windows,
        entrypoint="scripts/setup.py",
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
    [("python_too_old", 3), ("needs_install_running", 6), ("needs_install_repair", 6)],
)
def test_next_command_propagates_allowlisted_starter_when_root_file_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    starter_env: str,
    starter_file: str,
    expected_next: str,
    scenario: str,
    expected_code: int,
) -> None:
    (tmp_path / starter_file).write_text("# starter\n", encoding="utf-8", newline="\n")
    code, report = _run_next_scenario(
        tmp_path,
        scenario,
        monkeypatch=monkeypatch,
        capsys=capsys,
        is_windows=(starter_file == "bootstrap.ps1"),
        starter_env=starter_env,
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
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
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
            monkeypatch=monkeypatch,
            capsys=capsys,
            is_windows=is_windows,
            starter_env=starter_env,
        )
        assert code == expected_code
        assert report["next"] == f"{expected_py} first_run.py --install-python"


@pytest.mark.parametrize(
    ("starter_env", "starter_file"),
    [("sh", "bootstrap.sh"), ("ps1", "bootstrap.ps1")],
)
def test_next_command_ignores_dangling_starter_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    starter_env: str,
    starter_file: str,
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
        monkeypatch=monkeypatch,
        capsys=capsys,
        is_windows=False,
        starter_env=starter_env,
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bad_starter: str,
    is_windows: bool,
) -> None:
    """Untrusted MCP_BOOTSTRAP_STARTER values and sys.executable never enter report['next']."""

    expected_py = "python" if is_windows else "python3"
    weird_exe = "/untrusted/executable/python-custom"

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
            monkeypatch=monkeypatch,
            capsys=capsys,
            is_windows=is_windows,
            starter_env=bad_starter,
            executable=weird_exe,
        )
        assert code == expected_code
        assert report["next"] == f"{expected_py} first_run.py --install-python"
        assert weird_exe not in report["next"]
        if bad_starter.strip():
            assert bad_starter.strip() not in report["next"]


def test_uv_version_probe_is_cached_across_resolution_and_failure_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv_exe = tmp_path / ".uv-bin" / ("uv.exe" if os.name == "nt" else "uv")
    uv_exe.parent.mkdir(parents=True)
    uv_exe.write_text("", encoding="utf-8")
    if os.name != "nt":
        uv_exe.chmod(0o755)
    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: tmp_path / "home"))

    runner = UvVersionRunner("0.11.27")
    result = provision(tmp_path, _spec(), run=runner, probe=lambda _exe: None)
    assert result["ok"] is False
    assert result["reason"] == "provision_failed"
    assert "0.11.27" in result["tip"]
    assert sum(1 for call in runner.calls if call[0][1:] == ["--version"]) == 1
