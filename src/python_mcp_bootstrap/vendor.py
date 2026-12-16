"""Vendor the bootstrap core into a consumer tree.

The vendored file is copied byte-for-byte and accompanied by a ``VENDOR.json``
manifest.  ``--check`` verifies an existing copy without writing anything.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
STARTER_FILES = ("bootstrap.sh", "bootstrap.ps1")
NAME = "python-mcp-bootstrap"
SOURCE = "https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap"
MANIFEST_NAME = "VENDOR.json"
BUILD_META_NAME = "_build_meta.json"
_COMMIT_HEX_RE = re.compile(r"^[0-9a-f]{40}$")


def _pkg_dir(source_root: Path | None = None) -> Path:
    if source_root is None:
        return PACKAGE_DIR
    return Path(source_root) / "src" / "python_mcp_bootstrap"


def package_version(root: Path | None = None) -> str:
    """Read the package version without importing the package."""

    init = _pkg_dir(root) / "__init__.py"
    for line in init.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__ = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError(f"no __version__ in {init}")


def git_commit(root: Path | None = None) -> str:
    """Return the current commit, or ``unknown`` outside a Git checkout."""

    if root is None:
        if PACKAGE_DIR.parent.name != "src":
            return "unknown"
        target = PACKAGE_DIR.parents[1]
    else:
        target = Path(root)
    try:
        result = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "unknown"
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _read_build_meta(pkg_dir: Path) -> str | None:
    meta_path = pkg_dir / BUILD_META_NAME
    if not meta_path.is_file():
        return None
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    commit = payload.get("commit")
    if isinstance(commit, str) and _COMMIT_HEX_RE.fullmatch(commit):
        return commit
    return None


def _resolve_commit(pkg_dir: Path, source_root: Path | None) -> str:
    if source_root is None:
        if PACKAGE_DIR.parent.name == "src":
            commit = git_commit(PACKAGE_DIR.parents[1])
            if commit != "unknown":
                return commit
        return _read_build_meta(PACKAGE_DIR) or "unknown"

    commit = git_commit(source_root)
    if commit != "unknown":
        return commit
    return _read_build_meta(pkg_dir) or "unknown"


def sha256(path: Path) -> str:
    """Return the lowercase hex SHA-256 digest of ``path``."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """Single-read immutable capture of the vendored core, starters, and metadata."""

    data: bytes
    sha256: str
    version: str
    tag: str
    commit: str
    source: str
    starters: dict[str, tuple[bytes, str]] = field(default_factory=dict)

    @classmethod
    def load(
        cls,
        source_root: Path | None = None,
        *,
        tag: str | None = None,
        source: str = SOURCE,
    ) -> SourceSnapshot:
        pkg_dir = _pkg_dir(source_root)
        core_path = pkg_dir / "core.py"
        data = core_path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        version = package_version(source_root)
        starters: dict[str, tuple[bytes, str]] = {}
        for starter in STARTER_FILES:
            starter_path = pkg_dir / starter
            if starter_path.is_file():
                raw = starter_path.read_bytes()
                starters[starter] = (raw, hashlib.sha256(raw).hexdigest())
        return cls(
            data=data,
            sha256=digest,
            version=version,
            tag=tag or f"v{version}",
            commit=_resolve_commit(pkg_dir, source_root),
            source=source,
            starters=starters,
        )

    def manifest(
        self,
        file_name: str,
        *,
        files: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": NAME,
            "version": self.version,
            "tag": self.tag,
            "commit": self.commit,
            "source": self.source,
            "file": file_name,
            "sha256": self.sha256,
        }
        if files is not None:
            payload["files"] = files
        return payload


def _atomic_write(path: Path, data: bytes, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    if mode is not None and os.name != "nt":
        temporary.chmod(mode)
    os.replace(temporary, path)


def _resolve_in_target(target: Path, rel: str, *, field_name: str) -> Path:
    if not rel.strip():
        raise ValueError(f"{field_name} must not be empty")
    if Path(rel).is_absolute():
        raise ValueError(f"{field_name} must stay inside target")
    resolved = (target / rel).resolve()
    try:
        resolved.relative_to(target)
    except ValueError as exc:
        raise ValueError(f"{field_name} must stay inside target") from exc
    return resolved


def _check_existing(
    dest_path: Path,
    manifest_path: Path,
    expected: dict[str, Any],
    source_digest: str,
    *,
    starter_checks: list[tuple[Path, str, str]] | None = None,
) -> list[str]:
    errors: list[str] = []
    if not dest_path.is_file():
        errors.append(f"missing vendored file: {dest_path}")
    if not manifest_path.is_file():
        errors.append(f"missing manifest: {manifest_path}")
    for starter_path, _rel_key, _expected_digest in starter_checks or ():
        if not starter_path.is_file():
            errors.append(f"missing vendored file: {starter_path}")
    if errors:
        return errors

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"unreadable manifest: {exc}"]
    if not isinstance(manifest, dict):
        return ["manifest is not a JSON object"]

    for key, value in expected.items():
        if manifest.get(key) != value:
            errors.append(f"manifest {key} is {manifest.get(key)!r}, expected {value!r}")

    actual_digest = sha256(dest_path)
    if actual_digest != source_digest:
        errors.append("vendored file differs from the source core")
    if manifest.get("sha256") != actual_digest:
        errors.append("manifest sha256 does not match the vendored file")

    raw_files = manifest.get("files")
    manifest_files: dict[str, Any] = raw_files if isinstance(raw_files, dict) else {}
    for starter_path, rel_key, expected_digest in starter_checks or ():
        starter_digest = sha256(starter_path)
        if starter_digest != expected_digest:
            errors.append(f"vendored file differs from source {starter_path.name}")
        if manifest_files.get(rel_key) != starter_digest:
            errors.append(f"manifest files[{rel_key!r}] does not match {starter_path.name}")
    return errors


def vendor(
    target: Path,
    dest: str,
    *,
    tag: str | None = None,
    source: str = SOURCE,
    check: bool = False,
    source_root: Path | None = None,
    with_starters: bool = False,
    starters_dir: str | None = None,
) -> dict[str, Any]:
    """Copy the core (and optionally starter scripts) to ``target`` and write ``VENDOR.json``.

    With ``check=True``, verify the existing copy and manifest instead of
    writing.  Paths that escape ``target`` are rejected.
    """

    target = Path(target).resolve()
    dest_path = _resolve_in_target(target, dest, field_name="dest")
    if dest_path.name == MANIFEST_NAME:
        raise ValueError("dest must not be the manifest file")

    starter_target_dir: Path | None = None
    if starters_dir is not None:
        starter_target_dir = _resolve_in_target(target, starters_dir, field_name="starters_dir")
    elif with_starters:
        starter_target_dir = dest_path.parent

    pkg_dir = _pkg_dir(source_root)
    snapshot = SourceSnapshot.load(source_root, tag=tag, source=source)
    manifest_path = dest_path.with_name(MANIFEST_NAME)

    starter_targets: list[tuple[str, Path, str, bytes, str]] = []
    manifest_files: dict[str, str] | None = None
    if starter_target_dir is not None:
        manifest_files = {
            dest_path.relative_to(target).as_posix(): snapshot.sha256,
        }
        for starter_name in STARTER_FILES:
            if starter_name not in snapshot.starters:
                raise FileNotFoundError(
                    f"missing starter script in source: {pkg_dir / starter_name}"
                )
            starter_bytes, starter_digest = snapshot.starters[starter_name]
            starter_path = (starter_target_dir / starter_name).resolve()
            try:
                rel_key = starter_path.relative_to(target).as_posix()
            except ValueError as exc:
                raise ValueError(f"starter path {starter_name} must stay inside target") from exc
            if starter_path in {dest_path, manifest_path}:
                raise ValueError(f"starter path collides with {starter_path.name}")
            manifest_files[rel_key] = starter_digest
            starter_targets.append(
                (starter_name, starter_path, rel_key, starter_bytes, starter_digest)
            )

    expected = snapshot.manifest(dest_path.name, files=manifest_files)

    if check:
        starter_checks = [
            (starter_path, rel_key, starter_digest)
            for _name, starter_path, rel_key, _bytes, starter_digest in starter_targets
        ]
        errors = _check_existing(
            dest_path,
            manifest_path,
            expected,
            snapshot.sha256,
            starter_checks=starter_checks,
        )
        return {
            "ok": not errors,
            "check": True,
            "path": str(dest_path),
            "manifest": str(manifest_path),
            "errors": errors,
        }

    if target.exists() and not target.is_dir():
        raise NotADirectoryError(str(target))
    target.mkdir(parents=True, exist_ok=True)
    changed = not dest_path.is_file() or dest_path.read_bytes() != snapshot.data
    _atomic_write(dest_path, snapshot.data)
    written_starters: list[str] = []
    for starter_name, starter_path, _rel_key, starter_bytes, _digest in starter_targets:
        if not starter_path.is_file() or starter_path.read_bytes() != starter_bytes:
            changed = True
        mode = 0o755 if starter_name.endswith(".sh") else None
        _atomic_write(starter_path, starter_bytes, mode=mode)
        written_starters.append(str(starter_path))
    _atomic_write(
        manifest_path,
        (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    return {
        "ok": True,
        "check": False,
        "path": str(dest_path),
        "manifest": str(manifest_path),
        "starters": written_starters,
        "changed": changed,
        "data": expected,
    }


def _extract_core_constants(core_path: Path) -> dict[str, Any]:
    tree = ast.parse(core_path.read_text(encoding="utf-8"), filename=str(core_path))
    values: dict[str, Any] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name = node.targets[0].id
            if name in {"PIN", "UV_VERSION", "UV_DOWNLOAD_BASE"}:
                values[name] = ast.literal_eval(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
            if name in {"REQUIRED", "UV_MIN_FOR_PIN", "UV_SHA256"} and node.value is not None:
                values[name] = ast.literal_eval(node.value)
    return values


def _extract_shell_vars(sh_path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in sh_path.read_text(encoding="utf-8").splitlines():
        match = re.match(r'^([A-Z0-9_]+)="([^"]*)"$', line.strip())
        if match:
            found[match.group(1)] = match.group(2)
        default_match = re.match(
            r'^(PIN|REQUIRED)="\$\{MCP_BOOTSTRAP_[A-Z]+:-\$\{[A-Z]+:-([^}]+)\}\}"$',
            line.strip(),
        )
        if default_match:
            found[default_match.group(1)] = default_match.group(2)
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
    sha_map: dict[str, tuple[str, str]] = {}
    for match in re.finditer(
        r'"(windows-[a-z0-9_]+)"\s*=\s*@\("([^"]+)",\s*"([0-9a-f]{64})"\)',
        text,
    ):
        sha_map[match.group(1)] = (match.group(2), match.group(3))
    found["UV_SHA256"] = sha_map
    return found


def check_uv_manifest_sync(source_root: Path | None = None) -> list[str]:
    """Verify pinned uv manifest and floor/pin defaults match across core, sh, and ps1."""

    pkg_dir = _pkg_dir(source_root)
    core_vals = _extract_core_constants(pkg_dir / "core.py")
    sh_vals = _extract_shell_vars(pkg_dir / "bootstrap.sh")
    ps1_vals = _extract_ps1_vars(pkg_dir / "bootstrap.ps1")

    errors: list[str] = []
    req = core_vals["REQUIRED"]
    core_floor = f"{req[0]}.{req[1]}" if req[2] == 0 else f"{req[0]}.{req[1]}.{req[2]}"
    uv_min = core_vals["UV_MIN_FOR_PIN"]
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

    uv_sha256: dict[str, tuple[str, str]] = core_vals["UV_SHA256"]
    sh_platforms = {
        "darwin-arm64": "DARWIN_ARM64",
        "darwin-x86_64": "DARWIN_X86_64",
        "linux-x86_64": "LINUX_X86_64",
        "linux-aarch64": "LINUX_AARCH64",
    }
    for plat, suffix in sh_platforms.items():
        expected_pair = uv_sha256[plat]
        actual_pair = (
            sh_vals.get(f"UV_ARCHIVE_{suffix}"),
            sh_vals.get(f"UV_SHA256_{suffix}"),
        )
        if actual_pair != expected_pair:
            errors.append(f"bootstrap.sh {plat} {actual_pair!r} != core {expected_pair!r}")

    ps1_sha = ps1_vals.get("UV_SHA256", {})
    for plat in ("windows-x86_64", "windows-arm64"):
        if ps1_sha.get(plat) != uv_sha256[plat]:
            errors.append(f"bootstrap.ps1 {plat} {ps1_sha.get(plat)!r} != core {uv_sha256[plat]!r}")

    return errors


def main(argv: list[str] | None = None, *, source_root: Path | None = None) -> int:
    """CLI entry point for vendoring ``core.py`` and optional starter scripts."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True, help="consumer checkout")
    parser.add_argument("--dest", required=True, help="path relative to target")
    parser.add_argument("--tag", help="release tag (default: v<version>)")
    parser.add_argument("--source", default=SOURCE, help="source repository URL")
    parser.add_argument(
        "--with-starters",
        action="store_true",
        help="also vendor bootstrap.sh and bootstrap.ps1 alongside dest",
    )
    parser.add_argument(
        "--starters-dir",
        help="directory relative to target where bootstrap.sh and bootstrap.ps1 are vendored",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the existing copy and manifest instead of writing",
    )
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)

    try:
        result = vendor(
            args.target,
            args.dest,
            tag=args.tag,
            source=args.source,
            check=args.check,
            source_root=source_root,
            with_starters=args.with_starters,
            starters_dir=args.starters_dir,
        )
    except (OSError, ValueError) as exc:
        print(f"vendor: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["ok"]:
        print(f"{'verified' if result['check'] else 'vendored'}: {result['path']}")
    else:
        for error in result["errors"]:
            print(f"vendor: {error}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
