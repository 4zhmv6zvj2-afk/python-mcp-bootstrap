"""Lockfile sync checks between pyproject.toml and hash-pinned requirements files."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
_FIX_HINT = (
    "Regenerate the affected lockfile(s) after editing pyproject.toml or requirements*.txt:\n"
    "  uv pip compile --universal --generate-hashes --python-version 3.12 "
    "pyproject.toml --extra dev -o requirements-ci.txt\n"
    "  uv pip compile --universal --generate-hashes --python-version 3.14 "
    "- -o requirements-build.txt\n"
    "  uv pip compile --universal --generate-hashes --python-version 3.12 "
    "- -o requirements-test312.txt"
)


def _pinned_requirements(path: Path) -> tuple[dict[str, str], list[str]]:
    pins: dict[str, str] = {}
    errors: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "--")):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", line)
        if not match:
            continue
        name = canonicalize_name(match.group(1))
        version = match.group(2)
        if name in pins and pins[name] != version:
            errors.append(f"{path.name} pins {name} to both {pins[name]} and {version}")
        pins[name] = version
    return pins, errors


def _declared_specs(entries: list[str]) -> dict[str, SpecifierSet]:
    specs: dict[str, SpecifierSet] = {}
    for raw in entries:
        req = Requirement(raw)
        specs[canonicalize_name(req.name)] = req.specifier
    return specs


def _check_declared(
    label: str,
    specs: dict[str, SpecifierSet],
    pinned: dict[str, str],
) -> list[str]:
    errors: list[str] = []
    for name, spec in sorted(specs.items()):
        version = pinned.get(name)
        if version is None:
            errors.append(f"{label} is missing declared dependency {name}{spec}")
        elif Version(version) not in spec:
            errors.append(f"{label} pins {name}=={version}, which does not satisfy {spec}")
    return errors


def _check_shared_pins(
    baseline_name: str,
    baseline: dict[str, str],
    other_name: str,
    other: dict[str, str],
) -> list[str]:
    errors: list[str] = []
    for name in sorted(set(baseline) & set(other)):
        if baseline[name] != other[name]:
            errors.append(
                f"{other_name} pins {name}=={other[name]}, but {baseline_name} pins {name}=={baseline[name]}"
            )
    return errors


def lockfile_sync_errors(root: Path, *, include_checkout_only: bool = True) -> list[str]:
    """Return human-readable drift errors between pyproject.toml and requirements-*.txt."""
    errors: list[str] = []
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]

    ci_pins, ci_dup = _pinned_requirements(root / "requirements-ci.txt")
    build_pins, build_dup = _pinned_requirements(root / "requirements-build.txt")
    errors.extend(ci_dup)
    errors.extend(build_dup)

    ci_specs = _declared_specs(
        [
            *project.get("dependencies", []),
            *project.get("optional-dependencies", {}).get("dev", []),
        ]
    )
    errors.extend(_check_declared("requirements-ci.txt", ci_specs, ci_pins))

    build_specs = _declared_specs(pyproject.get("build-system", {}).get("requires", []))
    errors.extend(_check_declared("requirements-build.txt", build_specs, build_pins))
    errors.extend(
        _check_shared_pins("requirements-ci.txt", ci_pins, "requirements-build.txt", build_pins)
    )

    if include_checkout_only:
        test312_path = root / "requirements-test312.txt"
        if not test312_path.is_file():
            errors.append("requirements-test312.txt is missing from repository checkout")
        else:
            test312_pins, test312_dup = _pinned_requirements(test312_path)
            errors.extend(test312_dup)
            errors.extend(
                _check_shared_pins(
                    "requirements-ci.txt", ci_pins, "requirements-test312.txt", test312_pins
                )
            )
    return errors


def test_repo_lockfiles_satisfy_pyproject_and_agree() -> None:
    errors = lockfile_sync_errors(ROOT, include_checkout_only=(ROOT / ".github").is_dir())
    assert not errors, "Lockfile sync check failed:\n- " + "\n- ".join(errors) + "\n\n" + _FIX_HINT


def _write_minimal_repo(
    root: Path,
    *,
    pytest_declared: str = ">=8.3",
    hatchling_declared: str = ">=1.27",
    ci_txt: str | None = None,
    build_txt: str | None = None,
    test312_txt: str | None = None,
) -> None:
    (root / "pyproject.toml").write_text(
        f"""
[build-system]
requires = ["hatchling{hatchling_declared}"]

[project]
name = "python-mcp-bootstrap"
version = "0.1.0"
dependencies = []

[project.optional-dependencies]
dev = ["pytest{pytest_declared}", "hatchling{hatchling_declared}"]
""".lstrip(),
        encoding="utf-8",
        newline="\n",
    )
    (root / "requirements-ci.txt").write_text(
        "hatchling==1.33.0\npygments==2.21.0\npytest==9.2.0\n" if ci_txt is None else ci_txt,
        encoding="utf-8",
        newline="\n",
    )
    (root / "requirements-build.txt").write_text(
        "hatchling==1.33.0\n" if build_txt is None else build_txt,
        encoding="utf-8",
        newline="\n",
    )
    (root / "requirements-test312.txt").write_text(
        "pygments==2.21.0\npytest==9.2.0\n" if test312_txt is None else test312_txt,
        encoding="utf-8",
        newline="\n",
    )


def test_lockfile_sync_errors_catches_pyproject_and_cross_file_drift(tmp_path: Path) -> None:
    _write_minimal_repo(tmp_path)
    assert lockfile_sync_errors(tmp_path) == []

    # Floor bumped in pyproject.toml dev extra past requirements-ci.txt pin.
    _write_minimal_repo(tmp_path, pytest_declared=">=9.5")
    errors = lockfile_sync_errors(tmp_path)
    assert any("requirements-ci.txt pins pytest==9.2.0" in e for e in errors)

    # Missing declared dev dependency in requirements-ci.txt.
    _write_minimal_repo(tmp_path, ci_txt="hatchling==1.33.0\npygments==2.21.0\n")
    errors = lockfile_sync_errors(tmp_path)
    assert any(
        "requirements-ci.txt is missing declared dependency pytest>=8.3" in e for e in errors
    )

    # Build-system floor bumped past requirements-build.txt pin.
    _write_minimal_repo(tmp_path, hatchling_declared=">=2.0")
    errors = lockfile_sync_errors(tmp_path)
    assert any("requirements-build.txt pins hatchling==1.33.0" in e for e in errors)

    # Cross-file drift between requirements-ci.txt and requirements-test312.txt.
    _write_minimal_repo(tmp_path, test312_txt="pygments==2.21.1\npytest==9.2.0\n")
    errors = lockfile_sync_errors(tmp_path)
    assert any("requirements-test312.txt pins pygments==2.21.1" in e for e in errors)

    # Cross-file drift between requirements-ci.txt and requirements-build.txt.
    _write_minimal_repo(tmp_path, build_txt="hatchling==1.34.0\n")
    errors = lockfile_sync_errors(tmp_path)
    assert any("requirements-build.txt pins hatchling==1.34.0" in e for e in errors)

    # Duplicate conflicting pin inside one lockfile.
    _write_minimal_repo(
        tmp_path,
        ci_txt="hatchling==1.33.0\npygments==2.21.0\npygments==2.21.1\npytest==9.2.0\n",
    )
    errors = lockfile_sync_errors(tmp_path)
    assert any("requirements-ci.txt pins pygments to both 2.21.0 and 2.21.1" in e for e in errors)

    # Missing requirements-test312.txt in checkout mode fails explicitly.
    (tmp_path / "requirements-test312.txt").unlink()
    errors = lockfile_sync_errors(tmp_path, include_checkout_only=True)
    assert any("requirements-test312.txt is missing from repository checkout" in e for e in errors)
    assert lockfile_sync_errors(tmp_path, include_checkout_only=False) == [
        "requirements-ci.txt pins pygments to both 2.21.0 and 2.21.1"
    ]
