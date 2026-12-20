"""Version policy guard: one floor, minor-line CI, exact product pin."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from scripts import release_check
from scripts.release_check import VersionPolicy

ROOT = release_check.ROOT
WORKFLOWS = ROOT / ".github" / "workflows"
CORE = ROOT / "src" / "python_mcp_bootstrap" / "core.py"

requires_workflows = pytest.mark.skipif(
    not WORKFLOWS.is_dir(), reason="workflow files are not shipped in the sdist"
)


def _policy() -> VersionPolicy:
    found = VersionPolicy.from_core(CORE)
    assert found is not None
    return found


def _load(name: str) -> dict[str, Any]:
    data = YAML(typ="base").load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _setup_python(document: dict[str, Any], job: str) -> dict[str, Any]:
    return next(
        s
        for s in document["jobs"][job]["steps"]
        if "actions/setup-python" in str(s.get("uses", ""))
    )


def test_metadata_floor_and_committed_python_version() -> None:
    """AC-boot-ver-1."""
    policy = _policy()
    proj = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    committed = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert policy.required[2] == 0 and proj["requires-python"] == policy.requires_python
    assert re.fullmatch(rf">={policy.required[0]}\.\d+", proj["requires-python"])
    assert committed == policy.pin_line == policy.pin == "3.15" and re.fullmatch(
        r"3\.\d+", policy.pin
    )


@requires_workflows
def test_ci_matrix_and_jobs_follow_version_policy() -> None:
    """AC-boot-ver-2, AC-boot-ver-3, AC-boot-ver-4."""
    policy, ci = _policy(), _load("ci.yml")
    expected = policy.ci_lines
    assert expected[0] == policy.floor_line and expected[-1] == policy.pin_line
    assert expected == [
        f"{policy.required[0]}.{m}"
        for m in range(policy.required[1], int(policy.pin_line.split(".")[1]) + 1)
    ]
    matrix = list(ci["jobs"]["test"]["strategy"]["matrix"]["python-version"])
    assert matrix == expected and all(
        re.fullmatch(rf"{policy.required[0]}\.\d+", v) for v in matrix
    )

    moved_minor = int(policy.pin_line.split(".")[1]) + 1
    moved = VersionPolicy(pin=f"{policy.required[0]}.{moved_minor}.0", required=policy.required)
    assert (
        moved.ci_lines[:-1] == expected
        and moved.ci_lines[-1] == f"{policy.required[0]}.{moved_minor}"
    )

    for job in ("test", "py312-smoke", "example"):
        setup = _setup_python(ci, job)
        assert str(setup["with"].get("check-latest")) == "true"
        assert any("python -VV" in str(s.get("run", "")) for s in ci["jobs"][job]["steps"])
        if job != "test":
            assert setup["with"]["python-version"] == policy.floor_line

    macos = _load("macos.yml")
    msetup = _setup_python(macos, "test")
    assert (
        msetup["with"]["python-version"] == policy.pin_line
        and str(msetup["with"].get("check-latest")) == "true"
    )
    assert any("python -VV" in str(s.get("run", "")) for s in macos["jobs"]["test"]["steps"])

    exact_pins: set[str] = set()
    rel_jobs = [
        (d := _load(w), next(iter(d["jobs"])))
        for w in ("prepare-release.yml", "publish.yml", "release-gate.yml", "reproduce.yml")
    ]
    for doc, job in ((ci, "package"), (ci, "sdist-suite"), *rel_jobs):
        setup = _setup_python(doc, job)
        ver = str(setup["with"]["python-version"])
        assert (
            re.fullmatch(rf"{re.escape(policy.pin_line)}\.\d+", ver)
            and "check-latest" not in setup["with"]
        )
        exact_pins.add(ver)
    assert len(exact_pins) == 1

    checker = Path(release_check.__file__).read_text(encoding="utf-8")
    assert ".github" not in checker
    for path in sorted(WORKFLOWS.glob("*.yml")):
        txt = path.read_text(encoding="utf-8")
        assert "core.py" not in txt
        if "python-version:" in txt:
            assert f'"{policy.floor_line}"' in txt or re.search(
                rf'"{re.escape(policy.pin_line)}(?:\.\d+)?"', txt
            )


def test_checker_without_workflows_prose_untouched_and_core_boundary(tmp_path: Path) -> None:
    """AC-boot-ver-5, AC-boot-ver-7, AC-boot-ver-8, AC-boot-ver-9."""
    from tests.test_release_check import _release_tree

    _release_tree(tmp_path)
    assert (
        not (tmp_path / ".github").exists()
        and release_check.check(tmp_path, allow_dirty=True) == []
    )
    marks = getattr(test_ci_matrix_and_jobs_follow_version_policy, "pytestmark", [])
    skip = [
        m
        for m in (marks if isinstance(marks, list) else [marks])
        if getattr(m, "name", "") == "skipif"
    ]
    assert skip and "sdist" in skip[0].kwargs["reason"]

    assert VersionPolicy.__module__ == "scripts.release_check"
    names = {p.name for p in (ROOT / "scripts").glob("*.py")}
    assert "release_check.py" in names and "version_policy.py" not in names

    paths = [ROOT / "docs" / "version-policy.md", ROOT / "README.md", ROOT / "CONTRIBUTING.md"]
    before = {p: p.read_bytes() for p in paths}
    assert (
        release_check.check(ROOT, allow_dirty=True) == []
        and {p: p.read_bytes() for p in paths} == before
    )
    checker = Path(release_check.__file__).read_text(encoding="utf-8")
    assert all(n not in checker for n in ("version-policy.md", "README.md", "CONTRIBUTING.md"))

    pkg = ROOT / "src" / "python_mcp_bootstrap"
    assert list(pkg.rglob("core.py")) == [CORE]
    fns = {
        n.name: n
        for n in ast.parse(CORE.read_text(encoding="utf-8")).body
        if isinstance(n, ast.FunctionDef)
    }
    assert {"bootstrap", "provision"} <= set(fns)
    for fn_name in ("provision", "_provision_outcome"):
        called = {
            n.func.id
            for n in ast.walk(fns[fn_name])
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        assert "bootstrap" not in called
