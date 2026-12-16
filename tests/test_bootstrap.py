"""Selection, consent, provisioning, and handoff tests."""

from __future__ import annotations

import json
import os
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
    def __init__(
        self,
        failures: set[str] | None = None,
        returncodes: list[int] | None = None,
        uv_version: str | None = None,
    ) -> None:
        self.calls: list[tuple[list[str], Path, dict[str, str], int]] = []
        self.failures, self.uv_version = failures or set(), uv_version
        self.returncodes = list(returncodes) if returncodes is not None else None

    def __call__(
        self, cmd: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        self.calls.append((list(cmd), cwd, dict(env), timeout))
        if self.uv_version is not None:
            if cmd[1:] == ["--version"]:
                return {"returncode": 0, "stdout": f"uv {self.uv_version}\n", "stderr": ""}
            return {"returncode": 1, "stdout": "", "stderr": "No download found"}
        if self.returncodes is not None:
            code = self.returncodes.pop(0) if self.returncodes else 0
            return {"returncode": code, "stdout": "", "stderr": "" if code == 0 else "failed"}
        bad = any(n in " ".join(cmd) for n in self.failures)
        return {"returncode": 1 if bad else 0, "stdout": "", "stderr": "failed" if bad else ""}

    @property
    def commands(self) -> list[str]:
        return [" ".join(c[0]) for c in self.calls]


def _spec(**overrides: Any) -> BootstrapSpec:
    vals: dict[str, Any] = {
        "app": "example-mcp",
        "entrypoint": "first_run.py",
        "env_var": "EXAMPLE_MCP_INTERPRETER",
        "install_args": ("-e", "."),
        "verify_import": "example_mcp",
    }
    return BootstrapSpec(**{**vals, **overrides})


def _dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _fake_venv(root: Path, spec: BootstrapSpec, *, is_windows: bool | None = None) -> Path:
    fn = core._venv_python_for_platform
    py = (
        venv_python(root, spec.venv_dir)
        if is_windows is None
        else fn(root, spec.venv_dir, is_windows=is_windows)
    )
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    return py


def _b(args: list[str], root: Path, spec: BootstrapSpec | None = None, **kw: Any) -> int:
    kw.setdefault("run", RunRecorder())
    kw.setdefault("current", (3, 11, 13))
    kw.setdefault("probe", lambda _: (3, 15, 2))
    return bootstrap(args, root, spec or _spec(), **kw)


def _bj(
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    root: Path,
    spec: BootstrapSpec | None = None,
    **kw: Any,
) -> tuple[int, dict[str, Any]]:
    return _b(args, root, spec, **kw), json.loads(capsys.readouterr().out)


def _p(root: Path, spec: BootstrapSpec | None = None, **kw: Any) -> dict[str, Any]:
    uv, run, probe = (
        kw.pop("uv", "/fake/uv"),
        kw.pop("run", RunRecorder()),
        kw.pop("probe", lambda _: (3, 15, 2)),
    )
    return provision(root, spec or _spec(), uv=uv, run=run, probe=probe, **kw)


def _clear_uv_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: tmp_path / "empty-home"))


def test_python_override_and_incomplete_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    execs = ExecRecorder()
    c1, r1 = _bj(
        capsys, ["--python", "/fake/py311"], tmp_path, exec_fn=execs, probe=lambda _: (3, 11, 9)
    )
    assert (c1, r1["override"], execs.calls) == (3, True, [])

    c2, r2 = _bj(
        capsys,
        ["--python", "/opt/other"],
        tmp_path,
        exec_fn=execs,
        run=RunRecorder(returncodes=[1]),
        current=(3, 14, 10),
    )
    assert (c2, r2["reason"], r2["override"]) == (5, "verify_import_failed", True)
    assert r2["interpreter"] == str(Path("/opt/other")) and execs.calls == []

    assert _b(["--python=/fake/py316"], tmp_path, exec_fn=execs, probe=lambda _: (3, 16, 0)) == 0
    assert execs.calls[0][0] == str(Path("/fake/py316"))

    for bad in (
        ["--python"],
        ["--python="],
        ["--python", "--install-python"],
        ["--python", "-x"],
        ["--python=-x"],
    ):
        c, r = _bj(capsys, bad, tmp_path)
        assert (c, r["reason"], r["app"]) == (2, "python_flag_missing", "example-mcp")


def test_cold_and_repair_cards_respect_consent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MCP_BOOTSTRAP_STARTER", raising=False)
    monkeypatch.setattr(
        core, "find_uv", lambda *_a, **_kw: pytest.fail("find_uv must not run without consent")
    )
    exp_py, execs, runs = (
        ("python" if os.name == "nt" else "python3"),
        ExecRecorder(),
        RunRecorder(),
    )

    c, r = _bj(capsys, [], tmp_path, exec_fn=execs, run=runs, probe=lambda _: None)
    assert (c, r["reason"], r["found"], r["required"]) == (3, "python_too_old", "3.11.13", ">=3.12")
    assert (
        r["needs_consent"]
        and r["card"] == core.CARD
        and r["next"] == f"{exp_py} first_run.py --install-python"
    )
    assert execs.calls == [] and runs.calls == []

    cf, rf = _bj(capsys, [], tmp_path, _spec(required=(3, 15, 0)), current=(3, 14, 10))
    assert (cf, rf["required"]) == (3, ">=3.15")

    cr, rr = _bj(
        capsys, [], tmp_path, exec_fn=execs, run=RunRecorder(returncodes=[1]), current=(3, 14, 10)
    )
    assert (cr, rr["reason"], rr["card"], rr["interpreter"]) == (
        6,
        "needs_install",
        REPAIR_CARD,
        sys.executable,
    )
    assert execs.calls == []

    py = _fake_venv(tmp_path, _spec())
    cv, rv = _bj(capsys, [], tmp_path, exec_fn=execs, run=RunRecorder(failures={"example_mcp"}))
    assert (cv, rv["reason"], rv["interpreter"], rv["card"]) == (
        6,
        "needs_install",
        str(py),
        REPAIR_CARD,
    )


def test_exec_oserror_and_windows_default_exec(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec(verify_import=None)
    _fake_venv(tmp_path, spec)

    def boom(*_a: object) -> None:
        raise OSError("interpreter vanished")

    code = _b([], tmp_path, spec, exec_fn=boom)
    cap = capsys.readouterr()
    rep = json.loads(cap.out)
    assert (code, rep["reason"]) == (8, "exec_failed") and "interpreter vanished" in rep["detail"]
    assert "Traceback" not in cap.err

    calls: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(
        core.subprocess, "call", lambda argv, env: calls.append((list(argv), dict(env))) or 7
    )
    assert core._default_exec("python", ["python", "-V"], {"A": "1"}) == 7 and calls == [
        (["python", "-V"], {"A": "1"})
    ]


def test_uv_upgrade_tip_and_pin_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for pin, uv_ver, exp_tip, exp_probe in (
        ("3.15", "0.11.27", True, True),
        ("3.15.2", "0.11.27", True, True),
        ("3.15", "0.13.7", False, True),
        ("3.12", "0.11.27", False, False),
        ("3.14", "0.11.27", False, False),
    ):
        runner = RunRecorder(uv_version=uv_ver)
        code, rep = _bj(
            capsys,
            ["--install-python"],
            tmp_path,
            _spec(pin=pin),
            run=runner,
            probe=lambda _: None,
            uv="/fake/uv",
        )
        assert (code, rep["reason"], "tip" in rep) == (5, "provision_failed", exp_tip)
        if exp_tip:
            assert uv_ver in rep["tip"] and "uv self update" in rep["tip"]
        assert any(c[0][1:] == ["--version"] for c in runner.calls) is exp_probe


def test_existing_good_venv_spaces_and_consent_provisioning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, spec = _dir(tmp_path / "project with spaces and café"), _spec(entrypoint="first run.py")
    py, execs, runs = _fake_venv(root, spec), ExecRecorder(), RunRecorder()
    assert _b(["--verbose"], root, spec, exec_fn=execs, run=runs) == 0
    assert len(runs.calls) == 1 and execs.calls[0][:2] == (
        str(py),
        [str(py), str(root / "first run.py"), "--verbose"],
    )
    assert execs.calls[0][2]["EXAMPLE_MCP_INTERPRETER"] == str(py)

    ready = _p(root, _spec(verify_import=None))
    assert ready["ok"] and not ready["ran_install"] and ready["steps"] == []

    p_prov, execs2, runs2 = _dir(tmp_path / "prov"), ExecRecorder(), RunRecorder()
    assert (
        _b(
            ["--install-python", "--verbose"],
            p_prov,
            _spec(),
            exec_fn=execs2,
            run=runs2,
            uv="/fake/uv",
        )
        == 0
    )
    assert any("python install 3.15" in c for c in runs2.commands)
    assert next(c[0] for c in runs2.calls if "venv" in c[0]) == [
        "/fake/uv",
        "venv",
        ".venv",
        "--python",
        "3.15",
    ]
    assert (p_prov / ".python-version").read_text(encoding="utf-8") == "3.15\n"
    assert execs2.calls[0][0] == str(venv_python(p_prov, ".venv"))
    ic = next(c for c in runs2.calls if "pip install" in " ".join(c[0]))
    assert ic[0].index("--python") < ic[0].index("-e")
    assert ic[2]["UV_PYTHON_INSTALL_DIR"] == str(p_prov / ".uv-python")
    assert (
        ic[2]["UV_PYTHON_DOWNLOADS"] == "automatic"
        and ic[2]["UV_PYTHON_PREFERENCE"] == "only-managed"
    )

    monkeypatch.setenv("MCP_BOOTSTRAP_UV", "/env/uv")
    r_ovr = RunRecorder()
    assert _p(_dir(tmp_path / "ovr"), _spec(), uv="/explicit/uv", run=r_ovr)["ok"]
    assert r_ovr.calls[0][0][0] == "/explicit/uv"

    _clear_uv_env(monkeypatch, tmp_path)
    no_uv = _dir(tmp_path / "no-uv")
    c, rep = _bj(
        capsys, ["--install-python"], no_uv, _spec(), exec_fn=ExecRecorder(), probe=lambda _: None
    )
    assert (c, rep["reason"], rep["tip"], rep["installed"]) == (
        4,
        "needs_uv",
        _spec().uv_install,
        False,
    )
    assert "curl" not in rep["tip"] and "|" not in rep["tip"]


def test_continuation_and_floor_312(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXAMPLE_MCP_INTERPRETER", "before")
    seen: list[tuple[list[str], str | None]] = []

    def pm(a: list[str]) -> int:
        seen.append((a, os.environ.get("EXAMPLE_MCP_INTERPRETER")))
        return 0

    assert _b(["--verbose"], tmp_path, _spec(package_main=pm), current=(3, 14, 10)) == 0
    assert seen == [(["--verbose"], sys.executable)]

    seen312: list[list[str]] = []
    sp = _spec(verify_import=None, package_main=lambda a: seen312.append(a) or 0)
    assert _b(["--", "--install-python", "--python", "x"], tmp_path, sp, current=(3, 12, 13)) == 0
    assert seen312 == [["--install-python", "--python", "x"]]

    with pytest.raises(ValueError, match="package_main or main_fn is required"):
        _b([], tmp_path, _spec(verify_import=None, package_main=None), current=(3, 15, 2))


def test_repair_move_aside_and_pin_preservation(tmp_path: Path) -> None:
    spec = _spec()
    _fake_venv(tmp_path, spec)
    (pin := tmp_path / ".python-version").write_text("3.14.10\n", encoding="utf-8")
    runner = RunRecorder(returncodes=[1, 0, 0])
    assert (
        _b(["--install-python"], tmp_path, spec, exec_fn=ExecRecorder(), run=runner, uv="/fake/uv")
        == 0
    )
    assert len(runner.commands) == 3 and not any(
        "python install" in c or "venv .venv" in c for c in runner.commands
    )
    assert pin.read_text(encoding="utf-8") == "3.14.10\n"

    pin.unlink()
    assert _p(tmp_path, spec, run=RunRecorder(returncodes=[1, 0, 0]), probe=lambda _: (3, 14, 10))[
        "ok"
    ]
    assert not pin.exists()

    pin.write_text("3.14.10\n", encoding="utf-8")
    probes: list[str] = []
    res2 = _p(
        tmp_path,
        spec,
        probe=lambda e: (probes.append(e), (3, 10, 6) if len(probes) == 1 else (3, 15, 2))[1],
    )
    assert (
        res2["ok"]
        and (tmp_path / ".venv.previous").is_dir()
        and pin.read_text(encoding="utf-8") == "3.15\n"
    )

    proj2 = _dir(tmp_path / "broken-venv")
    (proj2 / ".venv").mkdir()
    assert _p(proj2, spec)["ok"] and (proj2 / ".venv.previous").is_dir()


def test_provision_failures_and_dangling_symlinks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _spec()
    for needle, pver, steps in (
        ("python install", None, 1),
        ("venv .venv", (3, 15, 2), 2),
        ("pip install", (3, 15, 2), 3),
        ("example_mcp", (3, 15, 2), 4),
    ):
        proj, execs, rr = (
            _dir(tmp_path / f"fail-{steps}"),
            ExecRecorder(),
            RunRecorder(failures={needle}),
        )
        c, r = _bj(
            capsys,
            ["--install-python"],
            proj,
            exec_fn=execs,
            run=rr,
            uv="/fake/uv",
            probe=lambda _, v=pver: v,
        )
        assert (c, r["reason"], r["installed"], len(r["steps"]), execs.calls) == (
            5,
            "provision_failed",
            False,
            steps,
            [],
        )
        assert not (proj / ".python-version").exists()

    assert _p(_dir(tmp_path / "no-verify"), _spec(verify_import=None))["ok"]
    bad = _p(_dir(tmp_path / "bad-probe"), spec, probe=lambda _: (3, 11, 0))
    assert (bad["ok"], bad["reason"], bad["python_version"]) == (False, "provision_failed", None)

    assert (
        _p(_dir(tmp_path / "pin-miss"), _spec(pin_file="missing/pin"))["reason"]
        == "pin_write_failed"
    )
    p_u16 = _dir(tmp_path / "pin-u16")
    (p_u16 / ".python-version").write_bytes("3.15.2\n".encode("utf-16"))
    assert _p(p_u16, spec)["reason"] == "pin_write_failed" and list(p_u16.glob(".*.tmp")) == []
    (p_u16 / ".python-version").unlink()
    (p_u16 / ".python-version").mkdir()
    assert _p(p_u16, spec)["reason"] == "pin_write_failed"

    p_lock = tmp_path / "locked"
    _fake_venv(p_lock, spec)

    def fail_ren(_s: object, _d: object) -> None:
        raise OSError("locked https://user:s3cret@example.com/pkg")

    monkeypatch.setattr(Path, "rename", fail_ren)
    lk = _p(p_lock, spec, probe=lambda _: (3, 10, 6))
    assert lk["reason"] == "venv_locked" and "s3cret" not in lk["detail"] and "***@" in lk["detail"]
    assert (p_lock / ".venv").is_dir()
    monkeypatch.undo()

    p_sym = _dir(tmp_path / "sym")
    _dir(p_sym / ".venv")
    (p_sym / ".venv" / "marker").write_text("old", encoding="utf-8")
    try:
        (p_sym / ".venv.previous").symlink_to(p_sym / "missing-target")
    except OSError:
        pytest.skip("symlinks unavailable")
    bk = core._move_aside(p_sym / ".venv")
    assert bk == p_sym / ".venv.previous-1" and (bk / "marker").read_text(encoding="utf-8") == "old"

    p_dang = _dir(tmp_path / "dangling-venv")
    (p_dang / ".venv").symlink_to(p_dang / "missing-venv-target")
    assert (
        _p(p_dang, spec)["ok"]
        and not (p_dang / ".venv").is_symlink()
        and (p_dang / ".venv.previous").is_symlink()
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX probe script")
def test_interpreter_version_and_probe_and_verify_scripts(tmp_path: Path) -> None:
    def mk(name: str, body: str) -> Path:
        (p := tmp_path / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
        p.chmod(0o755)
        return p

    assert interpreter_version(mk("py_ok", "printf '3.15.2\\n'\n")) == (3, 15, 2)
    assert interpreter_version(mk("py_bad", "exit 3\n")) is None
    assert interpreter_version(mk("py_pre", "printf '3.14.0rc1\\n'\n")) is None
    assert interpreter_version(tmp_path / "missing") is None

    sp, pv = _spec(verify_import="example_mcp"), core._probe_and_verify
    assert pv(tmp_path / "absent", sp, tmp_path, {}, run=None, probe=None) == (None, False)
    assert pv(
        mk("ok_v", "echo 'Python 3.15.2'\n"),
        _spec(verify_import=None),
        tmp_path,
        {},
        run=None,
        probe=None,
    ) == ((3, 15, 2), True)
    noisy = mk(
        "noisy",
        'if [ "$1" = "-V" ]; then echo "Python 3.15.2"; exit 0; fi\necho "3.15.2"\nprintf "%0.sbanner " $(seq 1 400)\nexit 0\n',
    )
    assert pv(noisy, sp, tmp_path, {}, run=None, probe=None) == ((3, 15, 2), True)
    legacy = mk(
        "legacy",
        'if [ "$1" = "-V" ]; then echo "Python 3.10.14"; exit 0; fi\necho "Unknown option: -P" >&2\nexit 2\n',
    )
    assert pv(legacy, sp, tmp_path, {}, run=None, probe=None) == ((3, 10, 14), False)


def test_run_command_step_redaction_and_isolated_verify(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert core.run_command([], tmp_path, {}, 1)["stderr"] == "empty command"
    assert core.run_command([str(tmp_path / "missing")], tmp_path, {}, 1)["returncode"] != 0
    undec = core.run_command(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff')"], tmp_path, {}, 5
    )
    assert undec["returncode"] == 0 and "\ufffd" in undec["stdout"]

    script = "import sys; print('HEAD ' + 'x' * 2200, file=sys.stderr); print('https://user:pass@example.com', file=sys.stderr); print('{\"Cookie\": \"session=secret-cookie\"}', file=sys.stderr); print('Authorization: Bearer abcdefghijklmnop', file=sys.stderr)"
    red = core.run_command([sys.executable, "-c", script], tmp_path, {}, 5)["stderr"]
    assert len(red) == 2000 and all(
        s not in red for s in ("HEAD ", "user:pass", "secret-cookie", "abcdefghijklmnop")
    )
    assert "https://***@example.com" in red and '"Cookie": ***' in red and "Bearer ***" in red

    sp_bad = _spec(install_args=("--index-url=https://user:s3cret@example/simple", "example-mcp"))
    res = _p(tmp_path, sp_bad, run=RunRecorder(returncodes=[0, 0, 1]))
    ser = json.dumps(res["steps"])
    assert not res["ok"] and "s3cret" not in ser and "***" in ser

    (_dir(tmp_path / "example_mcp") / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    for k in ("PYTHONPATH", "PYTHONSAFEPATH", "PYTHONHOME"):
        monkeypatch.delenv(k, raising=False)
    res_imp = core.run_command(
        [sys.executable, "-c", "import example_mcp"], tmp_path, dict(os.environ), 60
    )
    assert res_imp["returncode"] == 0
    monkeypatch.setattr(core, "venv_python", lambda *_a, **_kw: Path(sys.executable))
    execs = ExecRecorder()
    c, r = _bj(capsys, [], tmp_path, exec_fn=execs, run=core.run_command)
    assert (c, r["reason"], execs.calls) == (6, "needs_install", [])
    sp_py = _spec(verify_import="pytest")
    found, ok = core._probe_and_verify(
        Path(sys.executable), sp_py, tmp_path, dict(os.environ), run=None, probe=None
    )
    assert found is not None and found >= (3, 12, 0) and ok


def test_requirements_and_build_requirements_flows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "requirements-build.txt").write_text("hatchling==1.27.0\n", encoding="utf-8")
    (tmp_path / "requirements-runtime.txt").write_text("mcp==1.0.0\n", encoding="utf-8")
    spec = _spec(
        build_requirements=("requirements-build.txt",), requirements=("requirements-runtime.txt",)
    )

    runner = RunRecorder()
    assert (
        _b(["--install-python"], tmp_path, spec, exec_fn=ExecRecorder(), run=runner, uv="/fake/uv")
        == 0
    )
    cmds = runner.commands
    bc, rc, pc = (
        next(c for c in cmds if n in c)
        for n in ("requirements-build.txt", "requirements-runtime.txt", "-e .")
    )
    assert "--require-hashes" in bc and "--require-hashes" in rc
    assert "--no-deps" in pc and "--no-build-isolation" in pc
    assert cmds.index(bc) < cmds.index(rc) < cmds.index(pc)

    rt_r = RunRecorder()
    assert _p(tmp_path, _spec(requirements=("requirements-runtime.txt",)), run=rt_r)["ok"]
    rt_p = next(c for c in rt_r.commands if "-e ." in c)
    assert "--no-deps" in rt_p and "--no-build-isolation" not in rt_p

    dedup = RunRecorder()
    sp_dedup = _spec(
        build_requirements=("requirements-build.txt",),
        install_args=("--no-build-isolation", "--no-deps", "-e", "."),
    )
    assert _p(tmp_path, sp_dedup, run=dedup)["ok"]
    p_argv = next(c[0] for c in dedup.calls if "-e" in c[0])
    assert p_argv.count("--no-build-isolation") == 1 and p_argv.count("--no-deps") == 1

    for needle, reason in (
        ("requirements-build.txt", "build_requirements_failed"),
        ("requirements-runtime.txt", "runtime_requirements_failed"),
    ):
        fail_r = RunRecorder(failures={needle})
        c, r = _bj(
            capsys,
            ["--install-python"],
            tmp_path,
            spec,
            exec_fn=ExecRecorder(),
            run=fail_r,
            uv="/fake/uv",
        )
        assert (c, r["reason"]) == (5, reason) and not any(
            "--no-deps" in cmd for cmd in fail_r.commands
        )

    _fake_venv(tmp_path, _spec())
    for kw, reason in (
        ({"build_requirements": ("missing-b.txt",)}, "build_requirements_failed"),
        ({"requirements": ("missing-r.txt",)}, "runtime_requirements_failed"),
    ):
        r_miss = RunRecorder()
        c, r = _bj(
            capsys,
            ["--install-python"],
            tmp_path,
            _spec(**kw),
            exec_fn=ExecRecorder(),
            run=r_miss,
            uv="/fake/uv",
            probe=lambda _: (3, 9, 6),
        )
        assert (c, r["reason"], r_miss.calls) == (5, reason, [])
    assert (tmp_path / ".venv").is_dir() and not (tmp_path / ".venv.previous").exists()
    assert _p(tmp_path, _spec(build_requirements=("missing.txt",)))["ran_install"] is False
    assert _p(tmp_path, spec, run=RunRecorder(returncodes=[1, 0, 0, 0, 0]))["ok"]


def test_handoff_reentry_double_dash_and_symlink_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[list[str], str | None, str | None]] = []
    probed: list[str] = []

    def pm(a: list[str]) -> int:
        seen.append(
            (a, os.environ.get(core._HANDOFF_ENV_VAR), os.environ.get("EXAMPLE_MCP_INTERPRETER"))
        )
        return 0

    def rec_probe(e: str) -> tuple[int, int, int]:
        probed.append(e)
        return (3, 15, 2)

    spec, execs = _spec(package_main=pm), ExecRecorder()
    py = _fake_venv(tmp_path, spec)
    dd_args = ["--", "--python=/evil/py", "--install-python"]
    assert _b(dd_args, tmp_path, spec, exec_fn=execs, probe=rec_probe) == 0
    _path, argv, env = execs.calls[0]
    assert argv == [
        str(py),
        str(tmp_path / "first_run.py"),
        "--python=/evil/py",
        "--install-python",
    ]

    probed.clear()
    monkeypatch.setenv(spec.env_var, env[spec.env_var])
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, env[core._HANDOFF_ENV_VAR])
    monkeypatch.setattr(core.sys, "executable", str(py))
    runner = RunRecorder()
    assert _b(argv[2:], tmp_path, spec, run=runner, current=(3, 15, 2), probe=rec_probe) == 0
    assert (probed, runner.commands) == ([], []) and core._HANDOFF_ENV_VAR not in os.environ
    assert seen == [(["--python=/evil/py", "--install-python"], None, str(py))]

    assert (
        _b([], tmp_path, spec, run=RunRecorder(failures={"example_mcp"}), current=(3, 15, 2)) == 6
    )
    capsys.readouterr()
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, "OTHER_APP_INTERPRETER")
    assert _b(["--python"], tmp_path, _spec(env_var="APP_A_INTERPRETER")) == 2
    capsys.readouterr()
    assert os.environ[core._HANDOFF_ENV_VAR] == "OTHER_APP_INTERPRETER"

    base_py = _dir(tmp_path / "base") / "python"
    base_py.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    link_proj = tmp_path / "linkproj"
    _dir((venv_py := venv_python(link_proj, spec.venv_dir)).parent)
    try:
        venv_py.symlink_to(base_py)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setenv(spec.env_var, str(venv_py))
    monkeypatch.setenv(core._HANDOFF_ENV_VAR, spec.env_var)
    monkeypatch.setattr(core.sys, "executable", str(base_py))
    r_sym = RunRecorder(failures={"example_mcp"})
    assert _b([], link_proj, spec, run=r_sym, current=(3, 15, 2)) == 6
    capsys.readouterr()
    assert any("example_mcp" in c for c in r_sym.commands)


def test_platform_venv_next_command_starter_and_uv_probe_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run_next(
        proj: Path,
        scen: str,
        is_win: bool,
        starter: str | None = None,
        exe: str = "/custom/py311",
        ep: str = "first_run.py",
    ) -> tuple[int, dict[str, Any]]:
        monkeypatch.setattr(core, "_is_windows", lambda: is_win)
        monkeypatch.setattr(core.sys, "executable", exe)
        monkeypatch.setenv(
            "MCP_BOOTSTRAP_STARTER", starter
        ) if starter is not None else monkeypatch.delenv("MCP_BOOTSTRAP_STARTER", raising=False)
        sp = _spec(entrypoint=ep)
        if scen == "python_too_old":
            return _bj(capsys, [], proj, sp, probe=lambda _: None)
        if scen == "needs_install_running":
            return _bj(capsys, [], proj, sp, current=(3, 14, 10), run=RunRecorder(returncodes=[1]))
        _fake_venv(proj, sp, is_windows=is_win)
        return _bj(capsys, [], proj, sp, run=RunRecorder(failures={"example_mcp"}))

    scens = (("python_too_old", 3), ("needs_install_running", 6), ("needs_install_repair", 6))
    for is_win in (False, True):
        monkeypatch.setattr(core, "_is_windows", lambda w=is_win: w)
        proj, execs = _dir(tmp_path / f"plat-{is_win}"), ExecRecorder()
        exp_py_path = _fake_venv(proj, _spec(), is_windows=is_win)
        assert _b([], proj, exec_fn=execs) == 0 and execs.calls[0][0] == str(exp_py_path)

        exp_py, pf = ("python" if is_win else "python3"), _dir(tmp_path / f"wf-{is_win}")
        (pf / "bootstrap.sh").write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
        (pf / "bootstrap.ps1").write_text("# ps1\n", encoding="utf-8", newline="\n")
        for scen, exp_c in scens:
            c, r = run_next(
                _dir(tmp_path / f"pl-{is_win}-{scen}"), scen, is_win, ep="scripts/setup.py"
            )
            assert (c, r["next"]) == (exp_c, f"{exp_py} scripts/setup.py --install-python")
            for bad in (
                "",
                "   ",
                "sh; rm -rf /",
                "ps1 && calc",
                "bash",
                "PS1",
                "SH",
                "../bootstrap.sh",
            ):
                cb, rb = run_next(pf, scen, is_win, starter=bad, exe="/untrusted/py")
                assert (cb, rb["next"]) == (exp_c, f"{exp_py} first_run.py --install-python")
                assert "/untrusted/py" not in rb["next"]

    ps1_cmd = (
        "powershell -NoProfile -ExecutionPolicy Bypass -File .\\bootstrap.ps1 --install-python"
    )
    cases = (
        ("sh", "bootstrap.sh", "./bootstrap.sh --install-python"),
        (" sh ", "bootstrap.sh", "./bootstrap.sh --install-python"),
        ("ps1", "bootstrap.ps1", ps1_cmd),
    )
    for idx, (s_env, s_file, exp_next) in enumerate(cases):
        is_win, exp_py = (
            (s_file == "bootstrap.ps1"),
            ("python" if s_file == "bootstrap.ps1" else "python3"),
        )
        for scen, exp_c in scens:
            proj = _dir(tmp_path / f"ok-{idx}-{scen}")
            (proj / s_file).write_text("# starter\n", encoding="utf-8", newline="\n")
            c, r = run_next(proj, scen, is_win, starter=s_env)
            assert (c, r["next"]) == (exp_c, exp_next)
        for kind in ("missing", "dir", "other"):
            proj = _dir(tmp_path / f"fb-{idx}-{kind}")
            if kind == "dir":
                (proj / s_file).mkdir()
            elif kind == "other":
                other = "bootstrap.ps1" if s_file == "bootstrap.sh" else "bootstrap.sh"
                (proj / other).write_text("# other\n", encoding="utf-8", newline="\n")
            c, r = run_next(proj, "python_too_old", is_win, starter=s_env)
            assert (c, r["next"]) == (3, f"{exp_py} first_run.py --install-python")

    dang = _dir(tmp_path / "dangling-starter")
    for s_env, s_file in (("sh", "bootstrap.sh"), ("ps1", "bootstrap.ps1")):
        try:
            (dang / s_file).symlink_to(tmp_path / "missing-target")
        except OSError:
            pytest.skip("symlinks unavailable")
        c, r = run_next(dang, "python_too_old", False, starter=s_env)
        assert (c, r["next"]) == (3, "python3 first_run.py --install-python")

    monkeypatch.undo()
    uv_exe = _dir(tmp_path / "uvcache" / ".uv-bin") / ("uv.exe" if os.name == "nt" else "uv")
    uv_exe.write_text("", encoding="utf-8")
    if os.name != "nt":
        uv_exe.chmod(0o755)
    _clear_uv_env(monkeypatch, tmp_path)
    runner = RunRecorder(uv_version="0.11.27")
    res = _p(tmp_path / "uvcache", uv=None, run=runner, probe=lambda _: None)
    assert res["reason"] == "provision_failed" and "0.11.27" in res["tip"]
    assert sum(1 for c in runner.calls if c[0][1:] == ["--version"]) == 1
