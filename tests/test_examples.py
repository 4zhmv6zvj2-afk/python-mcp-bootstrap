"""Example wrapper tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.vendor import vendor

from python_mcp_bootstrap.core import version_tuple

ROOT = Path(__file__).resolve().parents[1]


def _find_python_39() -> str | None:
    """Return an installed Python 3.9 interpreter path, or None if unavailable."""

    candidates: list[str] = []
    from_env = os.environ.get("PYTHON39_BIN")
    if from_env:
        candidates.append(from_env)
    for name in ("python3.9", "python3", "python"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    if os.name != "nt":
        candidates.append("/usr/bin/python3")

    seen: set[str] = set()
    for candidate in candidates:
        resolved = str(Path(candidate))
        if resolved in seen or not Path(resolved).is_file():
            continue
        seen.add(resolved)
        result = subprocess.run(
            [resolved, "-c", "import sys; print(sys.version.split()[0])"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode != 0:
            continue
        version = version_tuple(result.stdout)
        if version is not None and version[:2] == (3, 9):
            return resolved
    return None


def _write_fake_uv(bin_dir: Path, project_root: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    driver = bin_dir / "fake_uv.py"
    driver.write_text(
        f"""from __future__ import annotations
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path({str(project_root)!r})
args = sys.argv[1:]
if args[:2] == ["python", "install"]:
    raise SystemExit(0)
if args[:1] == ["venv"]:
    venv_dir = PROJECT_ROOT / args[1]
    subprocess.run([{sys.executable!r}, "-m", "venv", "--without-pip", str(venv_dir)], check=True)
    raise SystemExit(0)
if args[:2] == ["pip", "install"]:
    venv_python = args[args.index("--python") + 1]
    purelib = subprocess.run(
        [venv_python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (Path(purelib) / "example_mcp.pth").write_text(str(PROJECT_ROOT) + "\\n", encoding="utf-8")
    raise SystemExit(0)
raise SystemExit(2)
""",
        encoding="utf-8",
        newline="\n",
    )
    if os.name == "nt":
        shim = bin_dir / "uv.cmd"
        shim.write_text(
            f'@echo off\r\n"{sys.executable}" "{driver}" %*\r\n',
            encoding="utf-8",
            newline="\n",
        )
    else:
        shim = bin_dir / "uv"
        shim.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{driver}" "$@"\n',
            encoding="utf-8",
            newline="\n",
        )
        shim.chmod(0o755)


def test_example_explains_missing_vendor(tmp_path: Path) -> None:
    source = ROOT / "examples" / "first_run.py"
    target = tmp_path / "first_run.py"
    shutil.copyfile(source, target)

    result = subprocess.run(
        [sys.executable, str(target)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 2
    assert "vendored core is missing" in result.stderr
    assert "scripts/vendor.py" in result.stderr


def test_vendored_example_runs_on_real_python_39(tmp_path: Path) -> None:
    """Real Python 3.9 imports python_mcp_bootstrap.py, reports python_too_old, and upgrades."""

    python39 = _find_python_39()
    if python39 is None:
        pytest.skip("real Python 3.9 interpreter is not installed on this host")

    project = tmp_path / "consumer"
    project.mkdir()
    shutil.copyfile(ROOT / "examples" / "first_run.py", project / "first_run.py")
    shutil.copyfile(ROOT / "examples" / "pyproject.toml", project / "pyproject.toml")
    shutil.copytree(ROOT / "examples" / "example_mcp", project / "example_mcp")
    assert vendor(project, "_vendor/python_mcp_bootstrap.py")["ok"] is True

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bin_dir = tmp_path / "bin"
    _write_fake_uv(bin_dir, project)

    env = dict(os.environ)
    env["HOME"] = str(fake_home)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env.pop("EXAMPLE_MCP_INTERPRETER", None)
    env.pop("_MCP_BOOTSTRAP_HANDED_OFF", None)
    env.pop("MCP_BOOTSTRAP_STARTER", None)

    first = subprocess.run(
        [python39, str(project / "first_run.py")],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert first.returncode == 3, first.stderr
    report = json.loads(first.stdout)
    assert report["reason"] == "python_too_old"
    assert report["found"].startswith("3.9.")
    assert report["required"] == ">=3.12"
    assert report["needs_consent"] is True
    expected_py = "python" if os.name == "nt" else "python3"
    assert report["next"] == f"{expected_py} first_run.py --install-python"

    upgraded = subprocess.run(
        [python39, str(project / "first_run.py"), "--install-python", "--hello"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert upgraded.returncode == 0, (upgraded.stdout, upgraded.stderr)
    expected_version = f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}"
    assert f"example-mcp: setup complete on Python {expected_version}" in upgraded.stdout
    assert "example-mcp: forwarded arguments: --hello" in upgraded.stdout
    assert (project / ".python-version").read_text(encoding="utf-8") == "3.15\n"
