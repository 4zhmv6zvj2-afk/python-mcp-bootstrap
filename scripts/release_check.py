#!/usr/bin/env python3
"""Check release invariants before tagging or publishing.

The check is offline and read-only.  It verifies the dynamic version
configuration, metadata, the changelog, release notes, Python compatibility,
tag/version and annotated-tag agreement when ``--tag`` is given, GitHub release
assets when ``gh`` is available, the checksum of a ``--dist`` directory when
one is given, and tracked-file hygiene.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LOCAL_PATTERNS = ("/Volumes/", "/Users/", "gho_", "github_pat_")


def _core_constants(
    core_path: Path,
) -> tuple[str, tuple[int, int, int]] | None:
    """Read ``PIN`` and ``REQUIRED`` from a core.py without importing it."""

    try:
        tree = ast.parse(core_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    pin: str | None = None
    required_parts: list[int] | None = None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "PIN"
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            pin = node.value.value
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "REQUIRED"
            and isinstance(node.value, ast.Tuple)
            and len(node.value.elts) == 3
        ):
            parts: list[int] = []
            for element in node.value.elts:
                if not isinstance(element, ast.Constant) or not isinstance(element.value, int):
                    parts = []
                    break
                parts.append(element.value)
            if len(parts) == 3:
                required_parts = parts
    if pin is None or required_parts is None:
        return None
    return pin, (required_parts[0], required_parts[1], required_parts[2])


def _pin_line(pin: str) -> str:
    """Return the ``major.minor`` line of the product provisioning pin.

    Both committed ``.python-version`` files and runtime provisioning ``PIN``
    name the ``3.15`` minor line; this helper normalizes any ``X.Y[.Z]`` pin
    to ``X.Y``.
    """

    return ".".join(pin.split(".")[:2])


def _metadata_requires_python(required: tuple[int, int, int]) -> str:
    """Metadata floor: ``>=`` plus major and minor.

    The patch component is not part of the comparison.
    """

    return f">={required[0]}.{required[1]}"


def _ci_lines(required: tuple[int, int, int], pin: str) -> list[str]:
    """Continuous minor run from the floor through the pin's minor."""

    major, floor_minor, _patch = required
    pin_minor = int(_pin_line(pin).split(".")[1])
    return [f"{major}.{minor}" for minor in range(floor_minor, pin_minor + 1)]


def _supported_minor_line(version: str) -> str:
    """Return the ``major.minor.x`` supported line for ``version``."""

    return ".".join(version.split(".")[:2]) + ".x"


def package_version(root: Path = ROOT) -> str:
    init = root / "src" / "python_mcp_bootstrap" / "__init__.py"
    for line in init.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__ = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError(f"no __version__ in {init}")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _tracked_text(root: Path) -> dict[str, str]:
    listed = _git(root, "ls-files")
    if listed.returncode != 0:
        return {}
    files: dict[str, str] = {}
    for name in listed.stdout.splitlines():
        path = root / name
        try:
            files[name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return files


def _tag_problem(root: Path, tag: str) -> str | None:
    """Fail a lightweight tag; skip the check when the tag is not fetched."""

    result = _git(root, "cat-file", "-t", f"refs/tags/{tag}")
    if result.returncode != 0:
        print(
            f"release check: tag {tag!r} is not present; skipping annotated-tag check",
            file=sys.stderr,
        )
        return None
    if result.stdout.strip() != "tag":
        return f"tag {tag!r} is not annotated"
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _slug_from_remote(url: str) -> str | None:
    """Extract ``owner/repo`` from a GitHub remote URL."""

    match = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
    if match is None:
        return None
    return f"{match.group(1)}/{match.group(2)}"


def _repo_slug(root: Path) -> str | None:
    """Return ``owner/repo`` from GITHUB_REPOSITORY or the origin remote."""

    from_env = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if re.fullmatch(r"[^/\s]+/[^/\s]+", from_env):
        return from_env
    remote = _git(root, "remote", "get-url", "origin")
    if remote.returncode != 0:
        return None
    return _slug_from_remote(remote.stdout)


def _parse_release_pages(raw: str) -> list[dict[str, Any]]:
    """Parse ``gh api --paginate`` output (concatenated JSON arrays)."""

    releases: list[dict[str, Any]] = []
    decoder = json.JSONDecoder()
    index = 0
    while index < len(raw):
        while index < len(raw) and raw[index] in " \t\r\n":
            index += 1
        if index >= len(raw):
            break
        page, index = decoder.raw_decode(raw, index)
        if isinstance(page, list):
            releases.extend(item for item in page if isinstance(item, dict))
    return releases


def _release_assets(root: Path, gh: str, tag: str, slug: str) -> dict[str, int] | None:
    """Return asset name -> asset id for ``tag``, or None when unreadable.

    Drafts are included by the releases list endpoint, which is why this does
    not use ``gh release view``: that command returns 404 for a draft.
    """

    result = subprocess.run(
        [gh, "api", f"repos/{slug}/releases?per_page=100", "--paginate"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(
            f"release check: release {tag!r} is not readable; skipping asset check",
            file=sys.stderr,
        )
        return None
    for release in _parse_release_pages(result.stdout):
        if release.get("tag_name") != tag:
            continue
        assets = release.get("assets")
        if not isinstance(assets, list):
            return {}
        return {
            str(asset["name"]): int(asset["id"])
            for asset in assets
            if isinstance(asset, dict) and "name" in asset and "id" in asset
        }
    print(
        f"release check: release {tag!r} is not readable; skipping asset check",
        file=sys.stderr,
    )
    return None


def _download_assets(
    root: Path,
    gh: str,
    slug: str,
    assets: dict[str, int],
    dest: Path,
    names: list[str],
) -> str | None:
    """Download the named assets by id into ``dest``."""

    for name in names:
        result = subprocess.run(
            [
                gh,
                "api",
                f"repos/{slug}/releases/assets/{assets[name]}",
                "-H",
                "Accept: application/octet-stream",
            ],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            return f"release asset {name!r} could not be downloaded"
        (dest / name).write_bytes(result.stdout)
    return None


def _artifact_names(version: str) -> tuple[str, str]:
    """Wheel and sdist filenames for ``version``."""

    wheel = f"python_mcp_bootstrap-{version}-py3-none-any.whl"
    sdist = f"python_mcp_bootstrap-{version}.tar.gz"
    return wheel, sdist


def _required_asset_names(version: str) -> tuple[str, ...]:
    """Asset names a release must carry. This check owns the list."""

    wheel, sdist = _artifact_names(version)
    return (
        wheel,
        sdist,
        "SHA256SUMS",
        f"{wheel}.sigstore.json",
        f"{sdist}.sigstore.json",
        "SHA256SUMS.sigstore.json",
        "provenance.intoto.jsonl",
    )


def _checksum_errors(dest: Path, version: str) -> list[str]:
    """Verify SHA256SUMS names every artifact and matches its bytes."""

    errors: list[str] = []
    wheel, sdist = _artifact_names(version)
    sums = dest / "SHA256SUMS"
    if not sums.is_file():
        return ["release asset check: SHA256SUMS was not downloaded"]
    listed: set[str] = set()
    for line in sums.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 2:
            errors.append(f"release asset check: malformed SHA256SUMS line {line!r}")
            continue
        digest, name = parts
        name = name.removeprefix("./")
        listed.add(name)
        artifact = dest / name
        if not artifact.is_file():
            errors.append(f"release asset check: SHA256SUMS names missing asset {name}")
        elif _sha256(artifact) != digest:
            errors.append(f"release asset check: digest mismatch for {name}")
    for name in (wheel, sdist):
        if name not in listed:
            errors.append(f"release asset check: SHA256SUMS does not list {name}")
    return errors


def _dist_errors(dist: Path, version: str) -> list[str]:
    """Checksum ``dist``. Missing files and digest mismatches are errors.

    This path does not consult ``gh`` and does not skip.
    """

    if not dist.is_dir():
        return [f"release asset check: dist directory {dist} is not a directory"]
    wheel, sdist = _artifact_names(version)
    errors: list[str] = []
    for name in (wheel, sdist, "SHA256SUMS"):
        if not (dist / name).is_file():
            errors.append(f"release asset check: dist is missing {name}")
    if errors:
        return errors
    return _checksum_errors(dist, version)


def _release_asset_errors(root: Path, tag: str, version: str) -> list[str]:
    """Check the GitHub release assets when gh is available.

    A tag build may run before the release is created; that is reported as a
    skip, not a failure.  A readable release, including a draft, with missing
    assets, mismatched digests, or without signatures/provenance fails.
    """

    gh = shutil.which("gh")
    if gh is None:
        print("release check: gh not found; skipping GitHub release asset check", file=sys.stderr)
        return []
    slug = _repo_slug(root)
    if slug is None:
        print(
            "release check: cannot determine the repository; skipping asset check",
            file=sys.stderr,
        )
        return []
    assets = _release_assets(root, gh, tag, slug)
    if assets is None:
        return []
    wheel, sdist = _artifact_names(version)
    required = set(_required_asset_names(version))
    errors = [
        f"release {tag!r} is missing asset {name}" for name in sorted(required - assets.keys())
    ]
    if errors:
        return errors
    with tempfile.TemporaryDirectory() as temp:
        download_error = _download_assets(
            root, gh, slug, assets, Path(temp), [wheel, sdist, "SHA256SUMS"]
        )
        if download_error:
            return [download_error]
        errors.extend(_checksum_errors(Path(temp), version))
    return errors


def _duplicate_heading_errors(text: str) -> list[str]:
    """Report changelog versions that have more than one dated heading."""

    headings = re.findall(r"^## (\d+\.\d+\.\d+) — \d{4}-\d{2}-\d{2}$", text, re.MULTILINE)
    seen: set[str] = set()
    duplicates: set[str] = set()
    for version in headings:
        if version in seen:
            duplicates.add(version)
        seen.add(version)
    return [f"CHANGELOG has duplicate entries for {version}" for version in sorted(duplicates)]


def _version_config_errors(project: object, tool: object) -> list[str]:
    """Validate that the version is dynamic and sourced from the package init."""

    errors: list[str] = []
    project_map = project if isinstance(project, dict) else {}
    dynamic = project_map.get("dynamic")
    if not isinstance(dynamic, list) or "version" not in dynamic:
        errors.append("pyproject version must be dynamic")
    if "version" in project_map:
        errors.append("pyproject must not have a static version")
    tool_map = tool if isinstance(tool, dict) else {}
    hatch = tool_map.get("hatch")
    hatch_map = hatch if isinstance(hatch, dict) else {}
    version_config = hatch_map.get("version")
    config = version_config if isinstance(version_config, dict) else {}
    path = config.get("path")
    normalized = str(path).replace("\\", "/") if isinstance(path, str) else ""
    if normalized != "src/python_mcp_bootstrap/__init__.py":
        errors.append("hatch version path is not the package __init__")
    return errors


def check(
    root: Path = ROOT,
    *,
    allow_dirty: bool = False,
    tag: str | None = None,
    dist: Path | None = None,
) -> list[str]:
    failures: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    pyproject_path = root / "pyproject.toml"
    require(pyproject_path.is_file(), "missing pyproject.toml")
    project: dict[str, object] = {}
    tool_config: dict[str, object] = {}
    if pyproject_path.is_file():
        try:
            data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            project = data.get("project", {})
            tool_config = data.get("tool", {})
        except (OSError, tomllib.TOMLDecodeError) as exc:
            failures.append(f"unreadable pyproject.toml: {exc}")

    try:
        version = package_version(root)
    except (OSError, RuntimeError) as exc:
        failures.append(f"unreadable package version: {exc}")
        version = ""
    require(project.get("name") == "python-mcp-bootstrap", "unexpected project name")
    failures.extend(_version_config_errors(project, tool_config))
    require(project.get("license") == "MIT", "project license is not MIT")

    core_path = root / "src" / "python_mcp_bootstrap" / "core.py"
    core_constants: tuple[str, tuple[int, int, int]] | None = None
    if core_path.is_file():
        core_constants = _core_constants(core_path)
    if core_constants is None:
        failures.append("cannot read PIN and REQUIRED from core.py")
    else:
        pin, required = core_constants
        if required[2] != 0:
            failures.append(
                f"package floor {required[0]}.{required[1]}.{required[2]} must use patch 0"
            )
        floor_text = _metadata_requires_python(required)
        require(
            project.get("requires-python") == floor_text,
            f"requires-python is not {floor_text}",
        )
    if tag is not None:
        require(tag == f"v{version}", f"tag {tag!r} does not match version {version!r}")
        if tag == f"v{version}":
            tag_error = _tag_problem(root, tag)
            if tag_error:
                failures.append(tag_error)
            failures.extend(_release_asset_errors(root, tag, version))
    if dist is not None:
        if version:
            failures.extend(_dist_errors(dist, version))
        else:
            failures.append(
                "release asset check: dist was given but the package version is unreadable"
            )

    pin_path = root / ".python-version"
    require(pin_path.is_file(), "missing .python-version")
    if pin_path.is_file() and core_constants is not None:
        pin, _required = core_constants
        pin_line = _pin_line(pin)
        require(
            pin_path.read_text(encoding="utf-8").strip() == pin_line,
            f"python pin line is not {pin_line}",
        )

    license_path = root / "LICENSE"
    require(license_path.is_file(), "missing LICENSE")
    if license_path.is_file():
        require("MIT License" in license_path.read_text(encoding="utf-8"), "LICENSE is not MIT")

    security_path = root / "SECURITY.md"
    require(security_path.is_file(), "missing SECURITY.md")
    if security_path.is_file() and version:
        supported_line = _supported_minor_line(version)
        supported_row = re.compile(
            rf"^\|\s*{re.escape(supported_line)}\s*\|\s*yes\s*\|\s*$",
            re.MULTILINE | re.IGNORECASE,
        )
        require(
            bool(supported_row.search(security_path.read_text(encoding="utf-8"))),
            f"SECURITY.md does not list {supported_line} as supported",
        )

    changelog = root / "CHANGELOG.md"
    require(changelog.is_file(), "missing CHANGELOG.md")
    if changelog.is_file():
        text = changelog.read_text(encoding="utf-8")
        heading = re.compile(rf"^## {re.escape(version)} — \d{{4}}-\d{{2}}-\d{{2}}$", re.MULTILINE)
        require(bool(heading.search(text)), "CHANGELOG has no dated release entry")
        failures.extend(_duplicate_heading_errors(text))

    notes = root / "docs" / "releases" / f"{version}.md"
    require(notes.is_file(), f"missing release notes: {notes}")

    core = root / "src" / "python_mcp_bootstrap" / "core.py"
    require(core.is_file(), "missing core.py")
    if core.is_file():
        source = core.read_text(encoding="utf-8")
        if core_constants is not None:
            required = core_constants[1]
            feature = (required[0], required[1])
            try:
                ast.parse(source, filename=str(core), feature_version=feature)
            except SyntaxError as exc:
                failures.append(f"core.py is not Python {feature[0]}.{feature[1]} syntax: {exc}")
        require("import mcp" not in source and "from mcp" not in source, "core.py imports mcp")

    require((root / "scripts" / "vendor.py").is_file(), "missing scripts/vendor.py")
    require((root / "docs" / "integration.md").is_file(), "missing docs/integration.md")

    if not allow_dirty:
        status = _git(root, "status", "--porcelain")
        if status.returncode != 0:
            failures.append("not a Git checkout")
        elif status.stdout.strip():
            failures.append("working tree is dirty")

    for name, text in _tracked_text(root).items():
        if name == "scripts/release_check.py":
            continue  # the checker owns the pattern list
        lowered = text.lower()
        for pattern in LOCAL_PATTERNS:
            if pattern.lower() in lowered:
                failures.append(f"machine-specific path or secret in {name}: {pattern}")

    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--tag", help="release tag that must equal v<version>")
    parser.add_argument(
        "--dist",
        type=Path,
        help="distribution directory to checksum; problems are reported and not skipped",
    )
    args = parser.parse_args(argv)
    failures = check(allow_dirty=args.allow_dirty, tag=args.tag, dist=args.dist)
    if failures:
        for failure in failures:
            print(f"release check failed: {failure}", file=sys.stderr)
        return 1
    print("release check: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
