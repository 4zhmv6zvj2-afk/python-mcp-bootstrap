"""Vendor the bootstrap core into a consumer tree.

The vendored file is copied byte-for-byte and accompanied by a ``VENDOR.json``
manifest.  ``--check`` verifies an existing copy without writing anything.
"""

from __future__ import annotations

import argparse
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


def _checkout_root(source_root: Path | None = None) -> Path | None:
    """Return the Git checkout root when running from a source tree, else ``None``."""

    if source_root is not None:
        return Path(source_root)
    if PACKAGE_DIR.parent.name == "src":
        return PACKAGE_DIR.parents[1]
    return None


def _valid_commit(value: object) -> str | None:
    """Return ``value`` if it is a 40-character lowercase Git SHA, else ``None``."""

    if isinstance(value, str) and _COMMIT_HEX_RE.fullmatch(value):
        return value
    return None


def package_version(root: Path | None = None) -> str:
    """Read the package version without importing the package."""

    init = _pkg_dir(root) / "__init__.py"
    for line in init.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__ = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError(f"no __version__ in {init}")


def git_commit(root: Path | None = None) -> str:
    """Return the current commit, or ``unknown`` outside a Git checkout."""

    target = _checkout_root(root)
    if target is None:
        return "unknown"
    try:
        result = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "unknown"
    if result.returncode != 0:
        return "unknown"
    return _valid_commit(result.stdout.strip()) or "unknown"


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
    return _valid_commit(payload.get("commit"))


def _resolve_commit(pkg_dir: Path, source_root: Path | None) -> str:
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
class VendoredFile:
    """One planned file to vendor and verify inside a consumer target."""

    path: Path
    manifest_key: str
    data: bytes
    sha256: str
    mode: int | None = None
    is_core: bool = False
    label: str = ""


@dataclass(frozen=True, slots=True)
class VendorPlan:
    """Validated, immutable vendoring plan of files and expected manifest."""

    target: Path
    dest_path: Path
    manifest_path: Path
    files: tuple[VendoredFile, ...]
    manifest: dict[str, Any]
    include_files_map: bool = False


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
    pkg_dir: Path = PACKAGE_DIR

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
            pkg_dir=pkg_dir,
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

    def plan(
        self,
        target: Path,
        dest: str,
        *,
        with_starters: bool = False,
        starters_dir: str | None = None,
    ) -> VendorPlan:
        """Build and validate a unified vendoring plan inside ``target``."""

        resolved_target = Path(target).resolve()
        dest_path = _resolve_in_target(resolved_target, dest, field_name="dest")
        manifest_path = dest_path.with_name(MANIFEST_NAME)
        try:
            manifest_path.relative_to(resolved_target)
        except ValueError as exc:
            raise ValueError("dest must name a file inside target") from exc

        planned: list[VendoredFile] = [
            VendoredFile(
                path=dest_path,
                manifest_key=dest_path.relative_to(resolved_target).as_posix(),
                data=self.data,
                sha256=self.sha256,
                mode=None,
                is_core=True,
                label="the source core",
            )
        ]

        starter_target_dir: Path | None = None
        if starters_dir is not None:
            starter_target_dir = _resolve_in_target(
                resolved_target, starters_dir, field_name="starters_dir"
            )
        elif with_starters:
            starter_target_dir = dest_path.parent

        if starter_target_dir is not None:
            starter_rel_dir = starter_target_dir.relative_to(resolved_target)
            for starter_name in STARTER_FILES:
                if starter_name not in self.starters:
                    raise FileNotFoundError(
                        f"missing starter script in source: {self.pkg_dir / starter_name}"
                    )
                starter_bytes, starter_digest = self.starters[starter_name]
                starter_path = _resolve_in_target(
                    resolved_target,
                    (starter_rel_dir / starter_name).as_posix(),
                    field_name=f"starter path {starter_name}",
                )
                planned.append(
                    VendoredFile(
                        path=starter_path,
                        manifest_key=starter_path.relative_to(resolved_target).as_posix(),
                        data=starter_bytes,
                        sha256=starter_digest,
                        mode=0o755 if starter_name.endswith(".sh") else None,
                        is_core=False,
                        label=f"source {starter_name}",
                    )
                )

        seen_paths: set[Path] = set()
        for entry in planned:
            if entry.path == manifest_path:
                if entry.is_core:
                    raise ValueError("dest must not be the manifest file")
                raise ValueError(f"starter path collides with {entry.path.name}")
            if entry.path in seen_paths:
                raise ValueError(f"starter path collides with {entry.path.name}")
            seen_paths.add(entry.path)

        include_files_map = starter_target_dir is not None
        manifest_files = (
            {entry.manifest_key: entry.sha256 for entry in planned} if include_files_map else None
        )
        expected_manifest = self.manifest(dest_path.name, files=manifest_files)
        return VendorPlan(
            target=resolved_target,
            dest_path=dest_path,
            manifest_path=manifest_path,
            files=tuple(planned),
            manifest=expected_manifest,
            include_files_map=include_files_map,
        )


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


def _check_existing(plan: VendorPlan) -> list[str]:
    errors: list[str] = []
    for entry in plan.files:
        if not entry.path.is_file():
            errors.append(f"missing vendored file: {entry.path}")
    if not plan.manifest_path.is_file():
        errors.append(f"missing manifest: {plan.manifest_path}")
    if errors:
        return errors

    try:
        manifest = json.loads(plan.manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"unreadable manifest: {exc}"]
    if not isinstance(manifest, dict):
        return ["manifest is not a JSON object"]

    for key, value in plan.manifest.items():
        if manifest.get(key) != value:
            errors.append(f"manifest {key} is {manifest.get(key)!r}, expected {value!r}")

    raw_files = manifest.get("files")
    manifest_files: dict[str, Any] = raw_files if isinstance(raw_files, dict) else {}
    for entry in plan.files:
        actual_digest = sha256(entry.path)
        if actual_digest != entry.sha256:
            errors.append(f"vendored file differs from {entry.label}")
        if entry.is_core and manifest.get("sha256") != actual_digest:
            errors.append("manifest sha256 does not match the vendored file")
        if plan.include_files_map and manifest_files.get(entry.manifest_key) != actual_digest:
            errors.append(
                f"manifest files[{entry.manifest_key!r}] does not match {entry.path.name}"
            )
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

    snapshot = SourceSnapshot.load(source_root, tag=tag, source=source)
    plan = snapshot.plan(
        target,
        dest,
        with_starters=with_starters,
        starters_dir=starters_dir,
    )

    if check:
        errors = _check_existing(plan)
        return {
            "ok": not errors,
            "check": True,
            "path": str(plan.dest_path),
            "manifest": str(plan.manifest_path),
            "errors": errors,
        }

    if plan.target.exists() and not plan.target.is_dir():
        raise NotADirectoryError(str(plan.target))
    plan.target.mkdir(parents=True, exist_ok=True)
    changed = False
    written_starters: list[str] = []
    for entry in plan.files:
        if not entry.path.is_file() or entry.path.read_bytes() != entry.data:
            changed = True
        _atomic_write(entry.path, entry.data, mode=entry.mode)
        if not entry.is_core:
            written_starters.append(str(entry.path))
    _atomic_write(
        plan.manifest_path,
        (json.dumps(plan.manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    return {
        "ok": True,
        "check": False,
        "path": str(plan.dest_path),
        "manifest": str(plan.manifest_path),
        "starters": written_starters,
        "changed": changed,
        "data": plan.manifest,
    }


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
