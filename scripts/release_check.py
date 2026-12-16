#!/usr/bin/env python3
"""Check release invariants before tagging or publishing.

The check is offline and read-only.  It verifies the dynamic version
configuration, metadata, Starter Script sync with ``core.py``, the changelog,
release notes, Python compatibility, tag/version and annotated-tag agreement
when ``--tag`` is given, GitHub release assets when ``gh`` is available, the
checksum of a ``--dist`` directory when one is given, and tracked-file hygiene.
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
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parents[1]
LOCAL_PATTERNS = ("/Volumes/", "/Users/", "gho_", "github_pat_")
_CORE_CONSTANT_NAMES = frozenset(
    {
        "PIN",
        "REQUIRED",
        "UV_VERSION",
        "UV_MIN_FOR_PIN",
        "UV_DOWNLOAD_BASE",
        "UV_SHA256",
        "_SH_NEXT_COMMAND",
        "_PS1_NEXT_COMMAND",
    }
)
_REQUIRED_CORE_SYNC_KEYS = (
    "PIN",
    "REQUIRED",
    "UV_VERSION",
    "UV_MIN_FOR_PIN",
    "UV_DOWNLOAD_BASE",
    "UV_SHA256",
    "_SH_NEXT_COMMAND",
    "_PS1_NEXT_COMMAND",
)
_SH_PLATFORMS = {
    "darwin-arm64": "DARWIN_ARM64",
    "darwin-x86_64": "DARWIN_X86_64",
    "linux-x86_64": "LINUX_X86_64",
    "linux-aarch64": "LINUX_AARCH64",
}
_PS1_PLATFORMS = ("windows-x86_64", "windows-arm64")


def _as_version_tuple(value: object) -> tuple[int, int, int] | None:
    if (
        isinstance(value, tuple)
        and len(value) == 3
        and all(isinstance(part, int) and not isinstance(part, bool) for part in value)
    ):
        return (value[0], value[1], value[2])
    return None


@dataclass(frozen=True, slots=True)
class _CoreConstants:
    """Single-source AST reader for top-level literal constants in ``core.py``."""

    source: str
    values: dict[str, Any]

    @classmethod
    def load(cls, core_path: Path) -> _CoreConstants | None:
        try:
            source = core_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(core_path))
        except (OSError, SyntaxError):
            return None

        values: dict[str, Any] = {}
        for node in tree.body:
            name: str | None = None
            value_node: ast.expr | None = None
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                name = node.targets[0].id
                value_node = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                name = node.target.id
                value_node = node.value
            if name not in _CORE_CONSTANT_NAMES or value_node is None:
                continue
            try:
                values[name] = ast.literal_eval(value_node)
            except (ValueError, SyntaxError):
                continue
        return cls(source=source, values=values)


@dataclass(frozen=True, slots=True)
class VersionPolicy:
    """Single-source Python version policy derived from ``core.py``."""

    pin: str
    required: tuple[int, int, int]
    source: str = ""
    syntax_error: str | None = None

    @classmethod
    def _from_constants(cls, core_path: Path, parsed: _CoreConstants) -> VersionPolicy | None:
        pin = parsed.values.get("PIN")
        required = _as_version_tuple(parsed.values.get("REQUIRED"))
        if not isinstance(pin, str) or required is None:
            return None

        feature = (required[0], required[1])
        syntax_error: str | None = None
        try:
            ast.parse(parsed.source, filename=str(core_path), feature_version=feature)
        except SyntaxError as exc:
            syntax_error = f"core.py is not Python {feature[0]}.{feature[1]} syntax: {exc}"

        return cls(pin=pin, required=required, source=parsed.source, syntax_error=syntax_error)

    @classmethod
    def from_core(cls, core_path: Path) -> VersionPolicy | None:
        """Read ``PIN``, ``REQUIRED``, and floor syntax compatibility once."""

        parsed = _CoreConstants.load(core_path)
        if parsed is None:
            return None
        return cls._from_constants(core_path, parsed)

    @property
    def floor_line(self) -> str:
        """Minor line of the package floor (``major.minor``)."""

        return f"{self.required[0]}.{self.required[1]}"

    @property
    def requires_python(self) -> str:
        """Metadata floor (``>=major.minor``); the patch component is excluded."""

        return f">={self.floor_line}"

    @property
    def pin_line(self) -> str:
        """Minor line of the product provisioning pin (``major.minor``)."""

        return ".".join(self.pin.split(".")[:2])

    @property
    def ci_lines(self) -> list[str]:
        """Continuous minor run from the floor through the pin's minor."""

        major, floor_minor, _patch = self.required
        pin_minor = int(self.pin_line.split(".")[1])
        return [f"{major}.{minor}" for minor in range(floor_minor, pin_minor + 1)]

    @property
    def imports_mcp(self) -> bool:
        return "import mcp" in self.source or "from mcp" in self.source

    def floor_errors(self) -> list[str]:
        if self.required[2] != 0:
            return [
                f"package floor {self.required[0]}.{self.required[1]}.{self.required[2]} "
                "must use patch 0"
            ]
        return []


@dataclass(frozen=True, slots=True)
class ReleaseListing:
    """Asset names present on a release, or a skip notice when unreadable."""

    names: frozenset[str] | None
    skip_reason: str | None = None


class ReleaseStore(Protocol):
    """Seam for querying and fetching release assets for a tag."""

    def list_assets(self, root: Path, tag: str) -> ReleaseListing: ...

    def fetch_asset(self, root: Path, tag: str, name: str) -> bytes | None: ...


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Structured outcome of a release check: blocking failures and skip notices."""

    failures: list[str]
    skips: list[str]

    @property
    def ok(self) -> bool:
        return not self.failures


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


def _check_annotated_tag(root: Path, tag: str) -> tuple[str | None, str | None]:
    """Return ``(failure, skip)`` for ``tag``; skips when the tag is not fetched."""

    result = _git(root, "cat-file", "-t", f"refs/tags/{tag}")
    if result.returncode != 0:
        return None, f"release check: tag {tag!r} is not present; skipping annotated-tag check"
    if result.stdout.strip() != "tag":
        return f"tag {tag!r} is not annotated", None
    return None, None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class GhCliReleaseStore:
    """Production ``ReleaseStore`` adapter backed by the ``gh`` CLI.

    Drafts are included by the releases list endpoint, which is why this does
    not use ``gh release view``: that command returns 404 for a draft.
    """

    def __init__(self) -> None:
        self._cache: dict[tuple[Path, str], tuple[str, str, dict[str, int]]] = {}

    @staticmethod
    def slug_from_remote(url: str) -> str | None:
        """Extract ``owner/repo`` from a GitHub remote URL."""

        match = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
        if match is None:
            return None
        return f"{match.group(1)}/{match.group(2)}"

    @classmethod
    def repo_slug(cls, root: Path) -> str | None:
        """Return ``owner/repo`` from ``GITHUB_REPOSITORY`` or the origin remote."""

        from_env = os.environ.get("GITHUB_REPOSITORY", "").strip()
        if re.fullmatch(r"[^/\s]+/[^/\s]+", from_env):
            return from_env
        remote = _git(root, "remote", "get-url", "origin")
        if remote.returncode != 0:
            return None
        return cls.slug_from_remote(remote.stdout)

    @staticmethod
    def parse_release_pages(raw: str) -> list[dict[str, Any]]:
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

    def list_assets(self, root: Path, tag: str) -> ReleaseListing:
        gh = shutil.which("gh")
        if gh is None:
            return ReleaseListing(
                names=None,
                skip_reason="release check: gh not found; skipping GitHub release asset check",
            )
        slug = self.repo_slug(root)
        if slug is None:
            return ReleaseListing(
                names=None,
                skip_reason="release check: cannot determine the repository; skipping asset check",
            )
        result = subprocess.run(
            [gh, "api", f"repos/{slug}/releases?per_page=100", "--paginate"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return ReleaseListing(
                names=None,
                skip_reason=f"release check: release {tag!r} is not readable; skipping asset check",
            )
        for release in self.parse_release_pages(result.stdout):
            if release.get("tag_name") != tag:
                continue
            assets = release.get("assets")
            if not isinstance(assets, list):
                mapping: dict[str, int] = {}
            else:
                mapping = {
                    str(asset["name"]): int(asset["id"])
                    for asset in assets
                    if isinstance(asset, dict) and "name" in asset and "id" in asset
                }
            self._cache[(root, tag)] = (gh, slug, mapping)
            return ReleaseListing(names=frozenset(mapping))
        return ReleaseListing(
            names=None,
            skip_reason=f"release check: release {tag!r} is not readable; skipping asset check",
        )

    def fetch_asset(self, root: Path, tag: str, name: str) -> bytes | None:
        cached = self._cache.get((root, tag))
        if cached is None:
            return None
        gh, slug, assets = cached
        asset_id = assets.get(name)
        if asset_id is None:
            return None
        result = subprocess.run(
            [
                gh,
                "api",
                f"repos/{slug}/releases/assets/{asset_id}",
                "-H",
                "Accept: application/octet-stream",
            ],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            return None
        return result.stdout


def artifact_names(version: str) -> tuple[str, str]:
    """Wheel and sdist filenames for ``version``."""

    wheel = f"python_mcp_bootstrap-{version}-py3-none-any.whl"
    sdist = f"python_mcp_bootstrap-{version}.tar.gz"
    return wheel, sdist


def required_asset_names(version: str) -> tuple[str, ...]:
    """Asset names a release must carry. This check owns the list."""

    wheel, sdist = artifact_names(version)
    return (
        wheel,
        sdist,
        "SHA256SUMS",
        f"{wheel}.sigstore.json",
        f"{sdist}.sigstore.json",
        "SHA256SUMS.sigstore.json",
        "provenance.intoto.jsonl",
    )


def _verify_checksums(
    sums_text: str,
    digest_for: Callable[[str], str | None],
    version: str,
) -> list[str]:
    """Verify SHA256SUMS names every artifact and matches its bytes."""

    errors: list[str] = []
    wheel, sdist = artifact_names(version)
    listed: set[str] = set()
    for line in sums_text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 2:
            errors.append(f"release asset check: malformed SHA256SUMS line {line!r}")
            continue
        digest, name = parts
        name = name.removeprefix("./")
        listed.add(name)
        actual = digest_for(name)
        if actual is None:
            errors.append(f"release asset check: SHA256SUMS names missing asset {name}")
        elif actual != digest:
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
    wheel, sdist = artifact_names(version)
    errors: list[str] = []
    for name in (wheel, sdist, "SHA256SUMS"):
        if not (dist / name).is_file():
            errors.append(f"release asset check: dist is missing {name}")
    if errors:
        return errors

    def digest_from_dir(name: str) -> str | None:
        artifact = dist / name
        return _sha256_file(artifact) if artifact.is_file() else None

    sums_text = (dist / "SHA256SUMS").read_text(encoding="utf-8")
    return _verify_checksums(sums_text, digest_from_dir, version)


def _release_asset_check(
    root: Path, tag: str, version: str, store: ReleaseStore
) -> tuple[list[str], list[str]]:
    """Verify release assets through ``store``, returning ``(failures, skips)``."""

    listing = store.list_assets(root, tag)
    if listing.names is None:
        skips = [listing.skip_reason] if listing.skip_reason else []
        return [], skips

    wheel, sdist = artifact_names(version)
    required = set(required_asset_names(version))
    missing = [
        f"release {tag!r} is missing asset {name}" for name in sorted(required - listing.names)
    ]
    if missing:
        return missing, []

    fetched: dict[str, bytes] = {}
    for name in (wheel, sdist, "SHA256SUMS"):
        payload = store.fetch_asset(root, tag, name)
        if payload is None:
            return [f"release asset {name!r} could not be downloaded"], []
        fetched[name] = payload

    def digest_from_fetched(name: str) -> str | None:
        payload = fetched.get(name)
        return _sha256_bytes(payload) if payload is not None else None

    sums_text = fetched["SHA256SUMS"].decode("utf-8")
    return _verify_checksums(sums_text, digest_from_fetched, version), []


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


def _extract_shell_vars(sh_path: Path) -> dict[str, str]:
    text = sh_path.read_text(encoding="utf-8")
    found: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        match = re.match(r'^([A-Z0-9_]+)="([^"]*)"$', stripped)
        if match:
            found[match.group(1)] = match.group(2)
        default_match = re.match(
            r'^(PIN|REQUIRED)="\$\{MCP_BOOTSTRAP_[A-Z]+:-\$\{[A-Z]+:-([^}]+)\}\}"$',
            stripped,
        )
        if default_match:
            found[default_match.group(1)] = default_match.group(2)
    next_match = re.search(r'"next"\s*:\s*"([^"]*)"', text)
    if next_match:
        found["NEXT_COMMAND"] = next_match.group(1)
    return found


def _extract_ps1_vars(ps1_path: Path) -> dict[str, Any]:
    text = ps1_path.read_text(encoding="utf-8")
    found: dict[str, Any] = {}
    for name in ("UV_VERSION", "UV_MIN_FOR_PIN", "UV_DOWNLOAD_BASE"):
        match = re.search(rf'^\${name}\s*=\s*"([^"]*)"', text, re.MULTILINE)
        if match:
            found[name] = match.group(1)
    for key_var in ("PIN", "REQUIRED"):
        match = re.search(
            rf'^\${key_var}\s*=\s*Get-BootstrapDefault\s+"[^"]+"\s+"[^"]+"\s+"([^"]+)"',
            text,
            re.MULTILINE,
        )
        if match:
            found[key_var] = match.group(1)
    next_match = re.search(r'^\s*next\s*=\s*"([^"]*)"', text, re.MULTILINE)
    if next_match:
        found["NEXT_COMMAND"] = next_match.group(1)
    sha_map: dict[str, tuple[str, str]] = {}
    for match in re.finditer(
        r'"(windows-[a-z0-9_]+)"\s*=\s*@\("([^"]+)",\s*"([0-9a-f]{64})"\)',
        text,
    ):
        sha_map[match.group(1)] = (match.group(2), match.group(3))
    found["UV_SHA256"] = sha_map
    return found


def check_uv_manifest_sync(
    root: Path = ROOT,
    *,
    _core: _CoreConstants | None = None,
) -> list[str]:
    """Verify Starter Scripts agree with ``core.py`` on defaults, uv manifest, and next commands."""

    pkg_dir = root / "src" / "python_mcp_bootstrap"
    core_path = pkg_dir / "core.py"
    sh_path = pkg_dir / "bootstrap.sh"
    ps1_path = pkg_dir / "bootstrap.ps1"

    errors: list[str] = []
    for starter_path in (sh_path, ps1_path):
        if not starter_path.is_file():
            errors.append(f"missing starter script: {starter_path}")
    parsed = _core if _core is not None else _CoreConstants.load(core_path)
    if parsed is None:
        errors.append(f"cannot read constants from {core_path}")
        return errors
    if errors:
        return errors

    core_vals = parsed.values
    missing_keys = [key for key in _REQUIRED_CORE_SYNC_KEYS if key not in core_vals]
    if missing_keys:
        return [f"core.py is missing starter sync constants: {', '.join(missing_keys)}"]

    req = _as_version_tuple(core_vals["REQUIRED"])
    uv_min = _as_version_tuple(core_vals["UV_MIN_FOR_PIN"])
    if req is None or uv_min is None:
        return ["core.py REQUIRED and UV_MIN_FOR_PIN must be 3-int version tuples"]

    raw_sha = core_vals["UV_SHA256"]
    if not isinstance(raw_sha, dict):
        return ["core.py UV_SHA256 must be a mapping"]
    uv_sha256: dict[str, tuple[str, str]] = {}
    for plat in (*_SH_PLATFORMS, *_PS1_PLATFORMS):
        entry = raw_sha.get(plat)
        if (
            not isinstance(entry, tuple)
            or len(entry) != 2
            or not isinstance(entry[0], str)
            or not isinstance(entry[1], str)
        ):
            errors.append(f"core.py UV_SHA256 is missing or invalid for {plat}")
        else:
            uv_sha256[plat] = (entry[0], entry[1])
    if errors:
        return errors

    sh_vals = _extract_shell_vars(sh_path)
    ps1_vals = _extract_ps1_vars(ps1_path)
    core_floor = f"{req[0]}.{req[1]}" if req[2] == 0 else f"{req[0]}.{req[1]}.{req[2]}"
    core_uv_min = f"{uv_min[0]}.{uv_min[1]}.{uv_min[2]}"

    for label, vals in (("bootstrap.sh", sh_vals), ("bootstrap.ps1", ps1_vals)):
        if vals.get("PIN") != core_vals["PIN"]:
            errors.append(f"{label} PIN {vals.get('PIN')!r} != core {core_vals['PIN']!r}")
        if vals.get("REQUIRED") != core_floor:
            errors.append(f"{label} REQUIRED {vals.get('REQUIRED')!r} != core {core_floor!r}")
        if vals.get("UV_VERSION") != core_vals["UV_VERSION"]:
            errors.append(
                f"{label} UV_VERSION {vals.get('UV_VERSION')!r} != core {core_vals['UV_VERSION']!r}"
            )
        if vals.get("UV_MIN_FOR_PIN") != core_uv_min:
            errors.append(
                f"{label} UV_MIN_FOR_PIN {vals.get('UV_MIN_FOR_PIN')!r} != core {core_uv_min!r}"
            )
        if vals.get("UV_DOWNLOAD_BASE") != core_vals["UV_DOWNLOAD_BASE"]:
            errors.append(
                f"{label} UV_DOWNLOAD_BASE {vals.get('UV_DOWNLOAD_BASE')!r} "
                f"!= core {core_vals['UV_DOWNLOAD_BASE']!r}"
            )

    if sh_vals.get("NEXT_COMMAND") != core_vals["_SH_NEXT_COMMAND"]:
        errors.append(
            f"bootstrap.sh next {sh_vals.get('NEXT_COMMAND')!r} "
            f"!= core {core_vals['_SH_NEXT_COMMAND']!r}"
        )
    if ps1_vals.get("NEXT_COMMAND") != core_vals["_PS1_NEXT_COMMAND"]:
        errors.append(
            f"bootstrap.ps1 next {ps1_vals.get('NEXT_COMMAND')!r} "
            f"!= core {core_vals['_PS1_NEXT_COMMAND']!r}"
        )

    for plat, suffix in _SH_PLATFORMS.items():
        expected_pair = uv_sha256[plat]
        actual_pair = (
            sh_vals.get(f"UV_ARCHIVE_{suffix}"),
            sh_vals.get(f"UV_SHA256_{suffix}"),
        )
        if actual_pair != expected_pair:
            errors.append(f"bootstrap.sh {plat} {actual_pair!r} != core {expected_pair!r}")

    ps1_sha = ps1_vals.get("UV_SHA256")
    ps1_sha_map: dict[str, Any] = ps1_sha if isinstance(ps1_sha, dict) else {}
    for plat in _PS1_PLATFORMS:
        if ps1_sha_map.get(plat) != uv_sha256[plat]:
            errors.append(
                f"bootstrap.ps1 {plat} {ps1_sha_map.get(plat)!r} != core {uv_sha256[plat]!r}"
            )

    return errors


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


def run_check(
    root: Path = ROOT,
    *,
    allow_dirty: bool = False,
    tag: str | None = None,
    dist: Path | None = None,
    releases: ReleaseStore | None = None,
) -> CheckResult:
    """Verify release invariants without printing; returns failures and skips."""

    failures: list[str] = []
    skips: list[str] = []
    store: ReleaseStore = releases if releases is not None else GhCliReleaseStore()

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
    require(core_path.is_file(), "missing core.py")
    parsed_core = _CoreConstants.load(core_path) if core_path.is_file() else None
    policy = (
        VersionPolicy._from_constants(core_path, parsed_core) if parsed_core is not None else None
    )
    if policy is None:
        failures.append("cannot read PIN and REQUIRED from core.py")
    else:
        failures.extend(policy.floor_errors())
        require(
            project.get("requires-python") == policy.requires_python,
            f"requires-python is not {policy.requires_python}",
        )
        if policy.syntax_error is not None:
            failures.append(policy.syntax_error)
        require(not policy.imports_mcp, "core.py imports mcp")
    if parsed_core is not None:
        failures.extend(check_uv_manifest_sync(root, _core=parsed_core))

    if tag is not None:
        require(tag == f"v{version}", f"tag {tag!r} does not match version {version!r}")
        if tag == f"v{version}":
            tag_error, tag_skip = _check_annotated_tag(root, tag)
            if tag_error:
                failures.append(tag_error)
            if tag_skip:
                skips.append(tag_skip)
            asset_failures, asset_skips = _release_asset_check(root, tag, version, store)
            failures.extend(asset_failures)
            skips.extend(asset_skips)
    if dist is not None:
        if version:
            failures.extend(_dist_errors(dist, version))
        else:
            failures.append(
                "release asset check: dist was given but the package version is unreadable"
            )

    pin_path = root / ".python-version"
    require(pin_path.is_file(), "missing .python-version")
    if pin_path.is_file() and policy is not None:
        require(
            pin_path.read_text(encoding="utf-8").strip() == policy.pin_line,
            f"python pin line is not {policy.pin_line}",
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

    return CheckResult(failures=failures, skips=skips)


def check(
    root: Path = ROOT,
    *,
    allow_dirty: bool = False,
    tag: str | None = None,
    dist: Path | None = None,
    releases: ReleaseStore | None = None,
) -> list[str]:
    """Backwards-compatible release check returning failures and printing skips."""

    result = run_check(root, allow_dirty=allow_dirty, tag=tag, dist=dist, releases=releases)
    for notice in result.skips:
        print(notice, file=sys.stderr)
    return result.failures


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
    result = run_check(allow_dirty=args.allow_dirty, tag=args.tag, dist=args.dist)
    for notice in result.skips:
        print(notice, file=sys.stderr)
    if result.failures:
        for failure in result.failures:
            print(f"release check failed: {failure}", file=sys.stderr)
        return 1
    print("release check: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
