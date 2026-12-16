"""Vendor the bootstrap core into a consumer tree."""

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
from typing import Any, NamedTuple

PACKAGE_DIR = Path(__file__).resolve().parent
STARTER_FILES = ("bootstrap.sh", "bootstrap.ps1")
NAME = "python-mcp-bootstrap"
SOURCE = "https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap"
MANIFEST_NAME = "VENDOR.json"
BUILD_META_NAME = "_build_meta.json"
_COMMIT_HEX_RE = re.compile(r"^[0-9a-f]{40}$")


def _pkg_dir(root: Path | None = None) -> Path:
    return PACKAGE_DIR if root is None else Path(root) / "src" / "python_mcp_bootstrap"


def _valid_commit(v: object) -> str | None:
    return v if isinstance(v, str) and _COMMIT_HEX_RE.fullmatch(v) else None


def package_version(root: Path | None = None) -> str:
    """Read the package version without importing the package."""
    init = _pkg_dir(root) / "__init__.py"
    for line in init.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__ = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError(f"no __version__ in {init}")


def git_commit(root: Path | None = None) -> str:
    """Return the current commit, or ``unknown`` outside a Git checkout."""
    fallback = PACKAGE_DIR.parents[1] if PACKAGE_DIR.parent.name == "src" else None
    if (target := Path(root) if root is not None else fallback) is None:
        return "unknown"
    try:
        cmd = ["git", "-C", str(target), "rev-parse", "HEAD"]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError:
        return "unknown"
    return _valid_commit(res.stdout.strip()) or "unknown" if res.returncode == 0 else "unknown"


def _resolve_commit(pkg_dir: Path, root: Path | None) -> str:
    if (commit := git_commit(root)) != "unknown":
        return commit
    try:
        payload = json.loads((pkg_dir / BUILD_META_NAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return "unknown"
    found = _valid_commit(payload.get("commit")) if isinstance(payload, dict) else None
    return found or "unknown"


def sha256(path: Path) -> str:
    """Return the lowercase hex SHA-256 digest of ``path``."""
    with path.open("rb") as h:
        return hashlib.file_digest(h, "sha256").hexdigest()


class VendoredFile(NamedTuple):
    path: Path
    manifest_key: str
    data: bytes
    sha256: str
    mode: int | None = None
    is_core: bool = False
    label: str = ""


class VendorPlan(NamedTuple):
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
        cls, source_root: Path | None = None, *, tag: str | None = None, source: str = SOURCE
    ) -> SourceSnapshot:
        pkg = _pkg_dir(source_root)
        data, ver = (pkg / "core.py").read_bytes(), package_version(source_root)
        starters = {
            n: (raw := (pkg / n).read_bytes(), hashlib.sha256(raw).hexdigest())
            for n in STARTER_FILES
            if (pkg / n).is_file()
        }
        return cls(
            data,
            hashlib.sha256(data).hexdigest(),
            ver,
            tag or f"v{ver}",
            _resolve_commit(pkg, source_root),
            source,
            starters,
            pkg,
        )

    def plan(
        self,
        target: Path,
        dest: str,
        *,
        with_starters: bool = False,
        starters_dir: str | None = None,
    ) -> VendorPlan:
        """Build and validate a unified vendoring plan inside ``target``."""
        res_t = Path(target).resolve()
        dest_p = _resolve_in_target(res_t, dest, field_name="dest")
        man_p = dest_p.with_name(MANIFEST_NAME)
        if not man_p.is_relative_to(res_t):
            raise ValueError("dest must name a file inside target")
        if dest_p == man_p:
            raise ValueError("dest must not be the manifest file")
        core_key = dest_p.relative_to(res_t).as_posix()
        planned = [
            VendoredFile(dest_p, core_key, self.data, self.sha256, None, True, "the source core")
        ]

        sdir = (
            _resolve_in_target(res_t, starters_dir, field_name="starters_dir")
            if starters_dir is not None
            else (dest_p.parent if with_starters else None)
        )
        if sdir is not None:
            rel_dir = sdir.relative_to(res_t)
            for name in STARTER_FILES:
                if name not in self.starters:
                    raise FileNotFoundError(
                        f"missing starter script in source: {self.pkg_dir / name}"
                    )
                raw, digest = self.starters[name]
                sp = _resolve_in_target(
                    res_t, (rel_dir / name).as_posix(), field_name=f"starter path {name}"
                )
                if sp == man_p or any(e.path == sp for e in planned):
                    raise ValueError(f"starter path collides with {sp.name}")
                mode = 0o755 if name.endswith(".sh") else None
                key = sp.relative_to(res_t).as_posix()
                planned.append(VendoredFile(sp, key, raw, digest, mode, False, f"source {name}"))

        inc_map = sdir is not None
        manifest: dict[str, Any] = {
            "name": NAME,
            "version": self.version,
            "tag": self.tag,
            "commit": self.commit,
            "source": self.source,
            "file": dest_p.name,
            "sha256": self.sha256,
        }
        if inc_map:
            manifest["files"] = {e.manifest_key: e.sha256 for e in planned}
        return VendorPlan(res_t, dest_p, man_p, tuple(planned), manifest, inc_map)


def _atomic_write(path: Path, data: bytes, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    if mode is not None and os.name != "nt":
        tmp.chmod(mode)
    os.replace(tmp, path)


def _resolve_in_target(target: Path, rel: str, *, field_name: str) -> Path:
    if not rel.strip():
        raise ValueError(f"{field_name} must not be empty")
    if Path(rel).is_absolute() or not (resolved := (target / rel).resolve()).is_relative_to(target):
        raise ValueError(f"{field_name} must stay inside target")
    return resolved


def _check_existing(plan: VendorPlan) -> list[str]:
    errors = [f"missing vendored file: {e.path}" for e in plan.files if not e.path.is_file()]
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
    errors.extend(
        f"manifest {k} is {manifest.get(k)!r}, expected {v!r}"
        for k, v in plan.manifest.items()
        if manifest.get(k) != v
    )
    raw_files = manifest.get("files")
    mfiles: dict[str, Any] = raw_files if isinstance(raw_files, dict) else {}
    for e in plan.files:
        actual = sha256(e.path)
        if actual != e.sha256:
            errors.append(f"vendored file differs from {e.label}")
        if e.is_core and manifest.get("sha256") != actual:
            errors.append("manifest sha256 does not match the vendored file")
        if plan.include_files_map and mfiles.get(e.manifest_key) != actual:
            errors.append(f"manifest files[{e.manifest_key!r}] does not match {e.path.name}")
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
    """Copy the core (and optionally starter scripts) to ``target`` and write ``VENDOR.json``."""
    plan = SourceSnapshot.load(source_root, tag=tag, source=source).plan(
        target, dest, with_starters=with_starters, starters_dir=starters_dir
    )
    base: dict[str, Any] = {"path": str(plan.dest_path), "manifest": str(plan.manifest_path)}
    if check:
        errs = _check_existing(plan)
        return {**base, "ok": not errs, "check": True, "errors": errs}
    if plan.target.exists() and not plan.target.is_dir():
        raise NotADirectoryError(str(plan.target))
    plan.target.mkdir(parents=True, exist_ok=True)
    changed, written = False, []
    for e in plan.files:
        if not e.path.is_file() or e.path.read_bytes() != e.data:
            changed = True
        _atomic_write(e.path, e.data, mode=e.mode)
        if not e.is_core:
            written.append(str(e.path))
    raw_man = (json.dumps(plan.manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write(plan.manifest_path, raw_man)
    return {
        **base,
        "ok": True,
        "check": False,
        "starters": written,
        "changed": changed,
        "data": plan.manifest,
    }


def main(argv: list[str] | None = None, *, source_root: Path | None = None) -> int:
    """CLI entry point for vendoring ``core.py`` and optional starter scripts."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--target", type=Path, required=True)
    p.add_argument("--dest", required=True)
    for opt in ("--tag", "--starters-dir"):
        p.add_argument(opt)
    p.add_argument("--source", default=SOURCE)
    for flag in ("--with-starters", "--check", "--json"):
        p.add_argument(flag, action="store_true")
    opts = vars(p.parse_args(argv))
    want_json = opts.pop("json")
    try:
        res = vendor(source_root=source_root, **opts)
    except (OSError, ValueError) as exc:
        print(f"vendor: {exc}", file=sys.stderr)
        return 2
    if want_json:
        print(json.dumps(res, indent=2, sort_keys=True))
    elif res["ok"]:
        print(f"{'verified' if res['check'] else 'vendored'}: {res['path']}")
    else:
        for err in res["errors"]:
            print(f"vendor: {err}", file=sys.stderr)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
