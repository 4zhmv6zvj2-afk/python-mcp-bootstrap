"""Package-level smoke tests."""

from __future__ import annotations

import importlib.metadata
import os
import subprocess
import sys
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

PUBLIC_NAMES = {
    "CARD",
    "PIN",
    "PIN_FILE",
    "PYTHON_DIR",
    "REPAIR_CARD",
    "REQUIRED",
    "UV_BIN_DIR",
    "UV_INSTALL",
    "UV_MIN_FOR_PIN",
    "UV_SHA256",
    "UV_VERSION",
    "VENV_DIR",
    "BootstrapSpec",
    "Exec",
    "Main",
    "Probe",
    "Runner",
    "__version__",
    "bootstrap",
    "find_uv",
    "floor_text",
    "format_version",
    "interpreter_version",
    "provision",
    "required_text",
    "run_command",
    "venv_python",
    "version_tuple",
}


def test_package_version_is_semver() -> None:
    parts = python_mcp_bootstrap.__version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)


def test_py_typed_is_packaged() -> None:
    package = Path(python_mcp_bootstrap.__file__).parent
    assert (package / "py.typed").is_file()


@requires_distribution
def test_distribution_metadata_matches_the_package() -> None:
    assert DISTRIBUTION is not None
    metadata = DISTRIBUTION.metadata
    assert metadata["Name"] == "python-mcp-bootstrap"
    assert DISTRIBUTION.version == python_mcp_bootstrap.__version__, (
        f"Stale editable metadata ({DISTRIBUTION.version} != {python_mcp_bootstrap.__version__}); "
        "refresh with: python -m pip install --no-build-isolation --no-deps -e ."
    )
    assert metadata["Requires-Python"] == ">=3.12"
    assert metadata["License-Expression"] == "MIT"
    labels = {entry.split(", ", 1)[0] for entry in metadata.get_all("Project-URL") or []}
    assert {"Repository", "Documentation", "Changelog", "Issues"} <= labels


@requires_distribution
def test_console_script_is_declared() -> None:
    scripts = {
        entry.name: entry.value
        for entry in importlib.metadata.entry_points(group="console_scripts")
    }
    assert scripts.get("python-mcp-bootstrap") == "python_mcp_bootstrap.cli:main"


def test_public_all_covers_the_documented_names() -> None:
    assert set(python_mcp_bootstrap.__all__) == PUBLIC_NAMES
    for name in python_mcp_bootstrap.__all__:
        assert getattr(python_mcp_bootstrap, name) is not None


def test_module_version_smoke() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-m", "python_mcp_bootstrap", "--version"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert python_mcp_bootstrap.__version__ in result.stdout


def test_wheel_build_install_and_vendor_smoke(tmp_path: Path) -> None:
    import json
    import tarfile
    import venv
    import zipfile

    pytest.importorskip("build")
    pytest.importorskip("hatchling")

    root = Path(__file__).resolve().parents[1]
    meta_path = root / "src" / "python_mcp_bootstrap" / "_build_meta.json"
    had_meta_before = meta_path.exists()
    expected_commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    dist_dir = tmp_path / "dist"
    build_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            "--no-isolation",
            "--outdir",
            str(dist_dir),
            str(root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build_proc.returncode == 0, build_proc.stderr + build_proc.stdout
    assert meta_path.exists() is had_meta_before

    sdists = list(dist_dir.glob("*.tar.gz"))
    assert len(sdists) == 1
    with tarfile.open(sdists[0], "r:gz") as tf:
        sdist_names = set(tf.getnames())
        assert any(name.endswith("/hatch_build.py") for name in sdist_names)
        assert any(
            name.endswith("/src/python_mcp_bootstrap/_build_meta.json") for name in sdist_names
        )

    wheels = list(dist_dir.glob("*.whl"))
    assert len(wheels) == 1
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        assert "python_mcp_bootstrap/vendor.py" in names
        assert "python_mcp_bootstrap/_build_meta.json" in names
        meta = json.loads(zf.read("python_mcp_bootstrap/_build_meta.json").decode("utf-8"))
        if expected_commit.returncode == 0:
            assert meta["commit"] == expected_commit.stdout.strip()

    venv_dir = tmp_path / "venv"
    venv.create(venv_dir, with_pip=True)
    venv_python = (
        venv_dir
        / ("Scripts" if os.name == "nt" else "bin")
        / ("python.exe" if os.name == "nt" else "python")
    )

    # Before installing the wheel, verify scripts/vendor.py works from a raw checkout.
    raw_target = tmp_path / "raw-consumer"
    raw_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    shim_proc = subprocess.run(
        [
            str(venv_python),
            str(root / "scripts" / "vendor.py"),
            "--target",
            str(raw_target),
            "--dest",
            "_vendor/python_mcp_bootstrap.py",
        ],
        cwd=root,
        env=raw_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert shim_proc.returncode == 0, shim_proc.stderr + shim_proc.stdout
    assert (raw_target / "_vendor" / "python_mcp_bootstrap.py").is_file()

    install_proc = subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stderr + install_proc.stdout

    consumer = tmp_path / "consumer"
    consumer.mkdir()
    vendor_proc = subprocess.run(
        [
            str(venv_python),
            "-m",
            "python_mcp_bootstrap.vendor",
            "--target",
            str(consumer),
            "--dest",
            "_vendor/python_mcp_bootstrap.py",
            "--with-starters",
        ],
        cwd=consumer,
        capture_output=True,
        text=True,
        check=False,
    )
    assert vendor_proc.returncode == 0, vendor_proc.stderr + vendor_proc.stdout
    manifest = json.loads((consumer / "_vendor" / "VENDOR.json").read_text(encoding="utf-8"))
    assert manifest["commit"] == meta["commit"]

    check_proc = subprocess.run(
        [
            str(venv_python),
            "-m",
            "python_mcp_bootstrap.vendor",
            "--target",
            str(consumer),
            "--dest",
            "_vendor/python_mcp_bootstrap.py",
            "--with-starters",
            "--check",
        ],
        cwd=consumer,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_proc.returncode == 0, check_proc.stderr + check_proc.stdout
