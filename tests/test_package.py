"""Package-level smoke tests."""

from __future__ import annotations

import importlib.metadata
import json
import os
import subprocess
import sys
import tarfile
import venv
import zipfile
from pathlib import Path

import pytest

import python_mcp_bootstrap

try:
    DISTRIBUTION = importlib.metadata.distribution("python-mcp-bootstrap")
except importlib.metadata.PackageNotFoundError:  # extracted sdist, no install
    DISTRIBUTION = None

requires_distribution = pytest.mark.skipif(
    DISTRIBUTION is None,
    reason="package is not installed (for example in the extracted sdist)",
)

PUBLIC_NAMES = set(
    str.split(
        "CARD PIN PIN_FILE PYTHON_DIR REPAIR_CARD REQUIRED UV_BIN_DIR UV_INSTALL UV_MIN_FOR_PIN VENV_DIR "
        "BootstrapSpec Exec Main Probe Runner __version__ bootstrap find_uv floor_text format_version "
        "interpreter_version provision required_text run_command venv_python version_tuple"
    )
)


def test_package_basics_and_all() -> None:
    parts = python_mcp_bootstrap.__version__.split(".")
    assert len(parts) == 3 and all(part.isdigit() for part in parts)
    assert (Path(python_mcp_bootstrap.__file__).parent / "py.typed").is_file()
    assert set(python_mcp_bootstrap.__all__) == PUBLIC_NAMES
    assert all(getattr(python_mcp_bootstrap, n) is not None for n in python_mcp_bootstrap.__all__)

    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    res = subprocess.run(
        [sys.executable, "-m", "python_mcp_bootstrap", "--version"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert res.returncode == 0 and python_mcp_bootstrap.__version__ in res.stdout


@requires_distribution
def test_distribution_metadata_and_console_script() -> None:
    assert DISTRIBUTION is not None
    md = DISTRIBUTION.metadata
    assert md["Name"] == "python-mcp-bootstrap"
    assert DISTRIBUTION.version == python_mcp_bootstrap.__version__, (
        f"Stale metadata: {DISTRIBUTION.version}"
    )
    assert md["Requires-Python"] == ">=3.12" and md["License-Expression"] == "MIT"
    labels = {e.split(", ", 1)[0] for e in md.get_all("Project-URL") or []}
    assert {"Repository", "Documentation", "Changelog", "Issues"} <= labels
    scripts = {e.name: e.value for e in importlib.metadata.entry_points(group="console_scripts")}
    assert scripts.get("python-mcp-bootstrap") == "python_mcp_bootstrap.cli:main"


def test_wheel_build_install_and_vendor_smoke(tmp_path: Path) -> None:
    pytest.importorskip("build")
    pytest.importorskip("hatchling")
    root = Path(__file__).resolve().parents[1]
    meta_p = root / "src" / "python_mcp_bootstrap" / "_build_meta.json"
    had_meta = meta_p.exists()
    exp_commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )

    dist = tmp_path / "dist"
    bp = subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(dist), str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bp.returncode == 0, bp.stderr + bp.stdout
    assert meta_p.exists() is had_meta

    sdists, wheels = list(dist.glob("*.tar.gz")), list(dist.glob("*.whl"))
    assert len(sdists) == 1 and len(wheels) == 1
    with tarfile.open(sdists[0], "r:gz") as tf:
        snames = set(tf.getnames())
        assert any(n.endswith("/hatch_build.py") for n in snames)
        assert any(n.endswith("/src/python_mcp_bootstrap/_build_meta.json") for n in snames)
    with zipfile.ZipFile(wheels[0]) as zf:
        wnames = set(zf.namelist())
        assert {"python_mcp_bootstrap/vendor.py", "python_mcp_bootstrap/_build_meta.json"} <= wnames
        meta = json.loads(zf.read("python_mcp_bootstrap/_build_meta.json").decode("utf-8"))
        if exp_commit.returncode == 0:
            assert meta["commit"] == exp_commit.stdout.strip()

    vdir = tmp_path / "venv"
    venv.create(vdir, with_pip=True)
    vpy = str(
        vdir
        / ("Scripts" if os.name == "nt" else "bin")
        / ("python.exe" if os.name == "nt" else "python")
    )

    def run_v(args: list[str], cwd: Path, **kw: object) -> subprocess.CompletedProcess[str]:
        p = subprocess.run([vpy, *args], cwd=cwd, capture_output=True, text=True, check=False, **kw)  # type: ignore[call-overload]
        assert p.returncode == 0, p.stderr + p.stdout
        return p

    raw_t = tmp_path / "raw-consumer"
    dest_rel = "_vendor/python_mcp_bootstrap.py"
    run_v(
        [str(root / "scripts" / "vendor.py"), "--target", str(raw_t), "--dest", dest_rel],
        root,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
    )
    assert (raw_t / dest_rel).is_file()

    run_v(["-m", "pip", "install", "--no-index", "--no-deps", str(wheels[0])], tmp_path)
    (cons := tmp_path / "consumer").mkdir()
    base = [
        "-m",
        "python_mcp_bootstrap.vendor",
        "--target",
        str(cons),
        "--dest",
        dest_rel,
        "--with-starters",
    ]
    run_v(base, cons)
    assert (
        json.loads((cons / "_vendor" / "VENDOR.json").read_text(encoding="utf-8"))["commit"]
        == meta["commit"]
    )
    run_v([*base, "--check"], cons)


def test_reproducible_build_epoch_resolution_and_double_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import reproducible_build as rb

    assert rb.resolve_epoch(123456, root=tmp_path, env={}) == 123456
    assert rb.resolve_epoch(None, root=tmp_path, env={"SOURCE_DATE_EPOCH": "1700000000"}) == (
        1700000000
    )
    with pytest.raises(ValueError, match="non-negative"):
        rb.resolve_epoch(-1, root=tmp_path, env={})
    for bad in ("", "abc", "-5", "12.3", "+10"):
        with pytest.raises(ValueError, match="SOURCE_DATE_EPOCH"):
            rb.resolve_epoch(None, root=tmp_path, env={"SOURCE_DATE_EPOCH": bad})

    monkeypatch.setattr(
        rb.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess([], 0, stdout="1700000001\n", stderr=""),
    )
    assert rb.resolve_epoch(None, root=tmp_path, env={}) == 1700000001
    monkeypatch.setattr(
        rb.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess([], 1, stdout="", stderr="not a repo"),
    )
    with pytest.raises(RuntimeError, match="SOURCE_DATE_EPOCH"):
        rb.resolve_epoch(None, root=tmp_path, env={})

    calls: list[tuple[list[str], dict[str, str]]] = []
    build_dir = tmp_path / "build"

    def make_runner(
        *, second_wheel: bytes = b"whl", include_sdist: bool = True, fail_on: int | None = None
    ) -> object:
        def runner(
            cmd: list[str], *, cwd: Path, env: dict[str, str]
        ) -> subprocess.CompletedProcess[str]:
            del cwd
            calls.append((cmd, env))
            idx = len(calls)
            if fail_on == idx:
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="build boom")
            assert not build_dir.exists()
            build_dir.mkdir(parents=True)
            (build_dir / "stale").write_text("x", encoding="utf-8")
            out = Path(cmd[cmd.index("--outdir") + 1])
            (out / "pkg-0.1.0-py3-none-any.whl").write_bytes(b"whl" if idx == 1 else second_wheel)
            if include_sdist:
                (out / "pkg-0.1.0.tar.gz").write_bytes(b"sdist")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return runner

    outdir = tmp_path / "dist"
    calls.clear()
    rc = rb.reproducible_build(
        outdir,
        epoch=1700000000,
        root=tmp_path,
        runner=make_runner(),  # type: ignore[arg-type]
    )
    assert rc == 0 and len(calls) == 2 and not build_dir.exists()
    assert all(env["SOURCE_DATE_EPOCH"] == "1700000000" for _, env in calls)
    assert {p.name for p in outdir.iterdir()} == {
        "pkg-0.1.0-py3-none-any.whl",
        "pkg-0.1.0.tar.gz",
    }
    assert "match" in capsys.readouterr().out.lower()

    bad_out = tmp_path / "bad-dist"
    calls.clear()
    rc_bad = rb.reproducible_build(
        bad_out,
        epoch=1700000000,
        root=tmp_path,
        runner=make_runner(second_wheel=b"different"),  # type: ignore[arg-type]
    )
    assert rc_bad == 1 and not bad_out.exists() and not build_dir.exists()
    assert "mismatch" in capsys.readouterr().err.lower()

    miss_out = tmp_path / "miss-dist"
    calls.clear()
    rc_miss = rb.reproducible_build(
        miss_out,
        epoch=1700000000,
        root=tmp_path,
        runner=make_runner(include_sdist=False),  # type: ignore[arg-type]
    )
    assert rc_miss == 1 and not miss_out.exists()
    assert "tar.gz" in capsys.readouterr().err

    fail_out = tmp_path / "fail-dist"
    calls.clear()
    rc_fail = rb.reproducible_build(
        fail_out,
        epoch=1700000000,
        root=tmp_path,
        runner=make_runner(fail_on=1),  # type: ignore[arg-type]
    )
    assert rc_fail == 1 and not fail_out.exists()
    assert "build boom" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        rb.main(["--help"])
    assert exc.value.code == 0
    capsys.readouterr()

    monkeypatch.setattr(rb, "reproducible_build", lambda *_a, **_kw: 0)
    assert rb.main(["--outdir", str(outdir), "--epoch", "1700000000"]) == 0
    monkeypatch.undo()
    assert rb.main(["--outdir", str(bad_out), "--epoch", "-1"]) == 1
    assert "non-negative" in capsys.readouterr().err
