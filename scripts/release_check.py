#!/usr/bin/env python3
"""Check release invariants before tagging or publishing (offline and read-only)."""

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
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parents[1]
LOCAL_PATTERNS = ("/Volumes/", "/Users/", "ghp_", "gho_", "github_pat_")
ALLOWED_PATH_SEGMENTS = frozenset({"student", "example", "alice", "bob", "user", "you"})
_LOCAL_NOTE_EXACT = frozenset({"NOTES.local", "LOCAL-NOTES.md"})
_PATH_PATTERN = re.compile(r"/(Users|Volumes|home)/([A-Za-z0-9][A-Za-z0-9._-]*)", re.IGNORECASE)
_SECRET_PATTERN = re.compile(
    "|".join(
        (
            "BEGIN ([A-Z]+ )?PR" + "IVATE KEY",
            r"(?<![A-Za-z0-9_-])(?:"
            + "gh"
            + "p|"
            + "gh"
            + "o|"
            + "gh"
            + "u|"
            + "gh"
            + "s|"
            + "gh"
            + "r"
            + r")_[A-Za-z0-9]{16,}",
            r"(?<![A-Za-z0-9_-])" + "github_" + r"pat_[A-Za-z0-9_]{16,}",
            r"(?<![A-Za-z0-9_-])" + "sk" + r"-(?:or-v1-[A-Za-z0-9_-]{12,}|[A-Za-z0-9_-]{20,})",
            r"(?<![A-Za-z0-9_-])(?:" + "AK" + "IA|" + "AS" + r"IA)[0-9A-Z]{16}",
            r"(?<![A-Za-z0-9_-])" + "xo" + r"x[abposr]-[A-Za-z0-9-]{10,}",
        )
    )
)
_SYNC_KEYS = ("PIN", "REQUIRED", "UV_MIN_FOR_PIN", "_SH_NEXT_COMMAND", "_PS1_NEXT_COMMAND")
_SH_PLATS = {
    "darwin-arm64": "DARWIN_ARM64",
    "darwin-x86_64": "DARWIN_X86_64",
    "linux-x86_64": "LINUX_X86_64",
    "linux-aarch64": "LINUX_AARCH64",
}
_PS1_PLATS = ("windows-x86_64", "windows-arm64")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _ver3(v: object) -> tuple[int, int, int] | None:
    if isinstance(v, tuple) and len(v) == 3 and all(type(p) is int for p in v):
        return (v[0], v[1], v[2])
    return None


def _read_core(core_path: Path) -> tuple[str, dict[str, Any]] | None:
    try:
        src = core_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(core_path))
    except (OSError, SyntaxError):
        return None
    vals: dict[str, Any] = {}
    for node in tree.body:
        tgt = (
            node.targets[0]
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            else (node.target if isinstance(node, ast.AnnAssign) else None)
        )
        val = getattr(node, "value", None)
        if isinstance(tgt, ast.Name) and tgt.id in _SYNC_KEYS and val is not None:
            try:
                vals[tgt.id] = ast.literal_eval(val)
            except (ValueError, SyntaxError):
                continue
    return src, vals


@dataclass(frozen=True, slots=True)
class VersionPolicy:
    """Single-source Python version policy derived from ``core.py``."""

    pin: str
    required: tuple[int, int, int]
    source: str = ""
    syntax_error: str | None = None

    @classmethod
    def _from_parsed(cls, path: Path, src: str, vals: dict[str, Any]) -> VersionPolicy | None:
        pin, req = vals.get("PIN"), _ver3(vals.get("REQUIRED"))
        if not isinstance(pin, str) or req is None:
            return None
        feat, err = (req[0], req[1]), None
        try:
            ast.parse(src, filename=str(path), feature_version=feat)
        except SyntaxError as exc:
            err = f"core.py is not Python {feat[0]}.{feat[1]} syntax: {exc}"
        return cls(pin=pin, required=req, source=src, syntax_error=err)

    @classmethod
    def from_core(cls, core_path: Path) -> VersionPolicy | None:
        p = _read_core(core_path)
        return cls._from_parsed(core_path, *p) if p is not None else None

    @property
    def floor_line(self) -> str:
        return f"{self.required[0]}.{self.required[1]}"

    @property
    def requires_python(self) -> str:
        return f">={self.floor_line}"

    @property
    def pin_line(self) -> str:
        return ".".join(self.pin.split(".")[:2])

    @property
    def ci_lines(self) -> list[str]:
        maj, fmin, _ = self.required
        return [f"{maj}.{m}" for m in range(fmin, int(self.pin_line.split(".")[1]) + 1)]

    @property
    def imports_mcp(self) -> bool:
        return "import mcp" in self.source or "from mcp" in self.source

    def floor_errors(self) -> list[str]:
        r = self.required
        return [f"package floor {r[0]}.{r[1]}.{r[2]} must use patch 0"] if r[2] else []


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


def package_version(root: Path = ROOT) -> str:
    init = root / "src" / "python_mcp_bootstrap" / "__init__.py"
    for line in init.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__ = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError(f"no __version__ in {init}")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


class GhCliReleaseStore:
    """Production ``ReleaseStore`` adapter backed by the ``gh`` CLI."""

    def __init__(self) -> None:
        self._cache: dict[tuple[Path, str], tuple[str, str, dict[str, int]]] = {}

    @staticmethod
    def slug_from_remote(url: str) -> str | None:
        m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
        return f"{m.group(1)}/{m.group(2)}" if m else None

    @classmethod
    def repo_slug(cls, root: Path) -> str | None:
        env = os.environ.get("GITHUB_REPOSITORY", "").strip()
        if re.fullmatch(r"[^/\s]+/[^/\s]+", env):
            return env
        remote = _git(root, "remote", "get-url", "origin")
        return cls.slug_from_remote(remote.stdout) if remote.returncode == 0 else None

    @staticmethod
    def parse_release_pages(raw: str) -> list[dict[str, Any]]:
        releases: list[dict[str, Any]] = []
        dec, s = json.JSONDecoder(), raw.lstrip()
        while s:
            page, idx = dec.raw_decode(s)
            if isinstance(page, list):
                releases.extend(x for x in page if isinstance(x, dict))
            s = s[idx:].lstrip()
        return releases

    def _gh(
        self, gh: str, root: Path, endpoint: str, *, accept_bin: bool = False
    ) -> subprocess.CompletedProcess[Any]:
        args = [
            gh,
            "api",
            endpoint,
            *(["-H", "Accept: application/octet-stream"] if accept_bin else ["--paginate"]),
        ]
        return subprocess.run(
            args, cwd=str(root), capture_output=True, text=not accept_bin, check=False
        )

    def list_assets(self, root: Path, tag: str) -> ReleaseListing:
        def skip(msg: str) -> ReleaseListing:
            return ReleaseListing(None, f"release check: {msg}")

        if (gh := shutil.which("gh")) is None:
            return skip("gh not found; skipping GitHub release asset check")
        if (slug := self.repo_slug(root)) is None:
            return skip("cannot determine the repository; skipping asset check")
        res = self._gh(gh, root, f"repos/{slug}/releases?per_page=100")
        if res.returncode == 0:
            for rel in self.parse_release_pages(res.stdout):
                if rel.get("tag_name") == tag:
                    assets = rel.get("assets")
                    mapping = (
                        {
                            str(a["name"]): int(a["id"])
                            for a in assets
                            if isinstance(a, dict) and "name" in a and "id" in a
                        }
                        if isinstance(assets, list)
                        else {}
                    )
                    self._cache[(root, tag)] = (gh, slug, mapping)
                    return ReleaseListing(names=frozenset(mapping))
        return skip(f"release {tag!r} is not readable; skipping asset check")

    def fetch_asset(self, root: Path, tag: str, name: str) -> bytes | None:
        if (cached := self._cache.get((root, tag))) is None or (aid := cached[2].get(name)) is None:
            return None
        res = self._gh(cached[0], root, f"repos/{cached[1]}/releases/assets/{aid}", accept_bin=True)
        return res.stdout if isinstance(res.stdout, bytes) and res.returncode == 0 else None


def artifact_names(ver: str) -> tuple[str, str]:
    """Wheel and sdist filenames for ``ver``."""
    return f"python_mcp_bootstrap-{ver}-py3-none-any.whl", f"python_mcp_bootstrap-{ver}.tar.gz"


def required_asset_names(ver: str) -> tuple[str, ...]:
    """Asset names a release must carry."""
    whl, sdist = artifact_names(ver)
    return (
        whl,
        sdist,
        "SHA256SUMS",
        f"{whl}.sigstore.json",
        f"{sdist}.sigstore.json",
        "SHA256SUMS.sigstore.json",
        "provenance.intoto.jsonl",
    )


def _verify_checksums(sums: str, digest_for: Callable[[str], str | None], ver: str) -> list[str]:
    errors, listed, pfx = [], set(), "release asset check:"
    for line in sums.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 2:
            errors.append(f"{pfx} malformed SHA256SUMS line {line!r}")
            continue
        digest, name = parts[0], parts[1].removeprefix("./")
        listed.add(name)
        if (actual := digest_for(name)) is None:
            errors.append(f"{pfx} SHA256SUMS names missing asset {name}")
        elif actual != digest:
            errors.append(f"{pfx} digest mismatch for {name}")
    errors.extend(
        f"{pfx} SHA256SUMS does not list {n}" for n in artifact_names(ver) if n not in listed
    )
    return errors


def _dist_errors(dist: Path, ver: str) -> list[str]:
    if not dist.is_dir():
        return [f"release asset check: dist directory {dist} is not a directory"]
    req = (*artifact_names(ver), "SHA256SUMS")
    if missing := [
        f"release asset check: dist is missing {n}" for n in req if not (dist / n).is_file()
    ]:
        return missing

    def dig(name: str) -> str | None:
        if not (p := dist / name).is_file():
            return None
        with p.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    return _verify_checksums((dist / "SHA256SUMS").read_text(encoding="utf-8"), dig, ver)


def _release_asset_check(
    root: Path, tag: str, ver: str, store: ReleaseStore
) -> tuple[list[str], list[str]]:
    listing = store.list_assets(root, tag)
    if listing.names is None:
        return [], ([listing.skip_reason] if listing.skip_reason else [])
    if diff := sorted(set(required_asset_names(ver)) - listing.names):
        return [f"release {tag!r} is missing asset {n}" for n in diff], []
    fetched: dict[str, bytes] = {}
    for name in (*artifact_names(ver), "SHA256SUMS"):
        if (payload := store.fetch_asset(root, tag, name)) is None:
            return [f"release asset {name!r} could not be downloaded"], []
        fetched[name] = payload
    return _verify_checksums(
        fetched["SHA256SUMS"].decode("utf-8"),
        lambda n: hashlib.sha256(fetched[n]).hexdigest() if n in fetched else None,
        ver,
    ), []


def _read_uv_manifest(
    manifest_p: Path,
) -> tuple[str, str, dict[str, tuple[str, str]], list[str]]:
    if not manifest_p.is_file():
        return "", "", {}, [f"missing uv manifest: {manifest_p}"]
    try:
        data = json.loads(manifest_p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return "", "", {}, [f"unreadable or invalid uv manifest {manifest_p}: {exc}"]
    if not isinstance(data, dict):
        return "", "", {}, [f"uv manifest {manifest_p} must be a JSON object"]
    errors: list[str] = []
    ver, base = data.get("version"), data.get("download_base")
    if not isinstance(ver, str) or not ver.strip():
        errors.append(f"uv manifest {manifest_p} has invalid or missing 'version'")
    if not isinstance(base, str) or not base.startswith("https://"):
        errors.append(f"uv manifest {manifest_p} has invalid or missing 'download_base'")
    plats_raw = data.get("platforms")
    if not isinstance(plats_raw, dict):
        return "", "", {}, [*errors, f"uv manifest {manifest_p} must define a 'platforms' object"]
    for plat in (*_SH_PLATS, *_PS1_PLATS):
        if plat not in plats_raw:
            errors.append(f"uv manifest {manifest_p} is missing platform {plat}")
    plats: dict[str, tuple[str, str]] = {}
    for plat, entry in plats_raw.items():
        if not isinstance(entry, dict):
            errors.append(f"uv manifest {manifest_p} platform {plat} must be an object")
            continue
        arc, sha = entry.get("archive"), entry.get("sha256")
        if not isinstance(arc, str) or not arc.strip():
            errors.append(f"uv manifest {manifest_p} platform {plat} has invalid archive")
        elif not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            errors.append(f"uv manifest {manifest_p} platform {plat} has invalid SHA-256")
        else:
            plats[plat] = (arc, sha)
    if errors:
        return "", "", {}, errors
    return str(ver), str(base), plats, []


def check_uv_manifest_sync(
    root: Path = ROOT, *, _core: tuple[str, dict[str, Any]] | None = None
) -> list[str]:
    """Verify Starter Scripts agree with ``core.py`` and ``scripts/uv-manifest.json``."""
    pkg = root / "src" / "python_mcp_bootstrap"
    core_p, sh_p, ps1_p = pkg / "core.py", pkg / "bootstrap.sh", pkg / "bootstrap.ps1"
    errors = [f"missing starter script: {p}" for p in (sh_p, ps1_p) if not p.is_file()]
    parsed = _core if _core is not None else _read_core(core_p)
    if parsed is None:
        return [*errors, f"cannot read constants from {core_p}"]
    if errors:
        return errors
    m_ver, m_base, m_plats, m_errs = _read_uv_manifest(root / "scripts" / "uv-manifest.json")
    if m_errs:
        return m_errs

    vals = parsed[1]
    if missing := [k for k in _SYNC_KEYS if k not in vals]:
        return [f"core.py is missing starter sync constants: {', '.join(missing)}"]
    req, uv_min = _ver3(vals["REQUIRED"]), _ver3(vals["UV_MIN_FOR_PIN"])
    if req is None or uv_min is None:
        return ["core.py REQUIRED and UV_MIN_FOR_PIN must be 3-int version tuples"]

    sh_t, ps1_t = sh_p.read_text(encoding="utf-8"), ps1_p.read_text(encoding="utf-8")
    sh_v: dict[str, Any] = dict(re.findall(r'^([A-Z0-9_]+)="([^"]*)"$', sh_t, re.M))
    sh_v.update(
        re.findall(
            r'^(PIN|REQUIRED)="\$\{MCP_BOOTSTRAP_[A-Z]+:-\$\{[A-Z]+:-([^}]+)\}\}"$', sh_t, re.M
        )
    )
    sh_v["NEXT"] = m.group(1) if (m := re.search(r'"next"\s*:\s*"([^"]*)"', sh_t)) else None
    ps1_v: dict[str, Any] = {
        k: m.group(1)
        for k in ("UV_VERSION", "UV_MIN_FOR_PIN", "UV_DOWNLOAD_BASE")
        if (m := re.search(rf'^\${k}\s*=\s*"([^"]*)"', ps1_t, re.M))
    }
    ps1_v.update(
        re.findall(
            r'^\$(PIN|REQUIRED)\s*=\s*Get-BootstrapDefault\s+"[^"]+"\s+"[^"]+"\s+"([^"]+)"',
            ps1_t,
            re.M,
        )
    )
    ps1_v["NEXT"] = (
        m.group(1) if (m := re.search(r'^\s*next\s*=\s*"([^"]*)"', ps1_t, re.M)) else None
    )
    ps1_sha = {
        m.group(1): (m.group(2), m.group(3))
        for m in re.finditer(
            r'"(windows-[a-z0-9_]+)"\s*=\s*@\("([^"]+)",\s*"([0-9a-f]{64})"\)', ps1_t
        )
    }

    req_s = f"{req[0]}.{req[1]}" if req[2] == 0 else f"{req[0]}.{req[1]}.{req[2]}"
    exp = {
        "PIN": vals["PIN"],
        "REQUIRED": req_s,
        "UV_MIN_FOR_PIN": f"{uv_min[0]}.{uv_min[1]}.{uv_min[2]}",
    }
    for lbl, sv, nk in (
        ("bootstrap.sh", sh_v, "_SH_NEXT_COMMAND"),
        ("bootstrap.ps1", ps1_v, "_PS1_NEXT_COMMAND"),
    ):
        errors.extend(
            f"{lbl} {k} {sv.get(k)!r} != core {w!r}" for k, w in exp.items() if sv.get(k) != w
        )
        if sv.get("NEXT") != vals[nk]:
            errors.append(f"{lbl} next {sv.get('NEXT')!r} != core {vals[nk]!r}")
    for k, want in (("UV_VERSION", m_ver), ("UV_DOWNLOAD_BASE", m_base)):
        for lbl, sv in (("bootstrap.sh", sh_v), ("bootstrap.ps1", ps1_v)):
            val = sv.get(k)
            if not val:
                errors.append(f"{lbl} is missing {k}")
            elif val != want:
                errors.append(f"{lbl} {k} {val!r} != manifest {want!r}")
    sh_items = [
        ("bootstrap.sh", p, sh_v.get(f"UV_ARCHIVE_{s}"), sh_v.get(f"UV_SHA256_{s}"))
        for p, s in _SH_PLATS.items()
    ]
    ps_items = [("bootstrap.ps1", p, *ps1_sha.get(p, (None, None))) for p in _PS1_PLATS]
    for lbl, plat, arc, sha in (*sh_items, *ps_items):
        if not arc or not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            errors.append(f"{lbl} {plat} has missing archive or invalid SHA-256")
        elif (arc, sha) != m_plats[plat]:
            errors.append(f"{lbl} {plat} {(arc, sha)!r} != manifest {m_plats[plat]!r}")
    return errors


def _version_config_errors(project: dict[str, object], tool: dict[str, object]) -> list[str]:
    errors = []
    if not isinstance(dyn := project.get("dynamic"), list) or "version" not in dyn:
        errors.append("pyproject version must be dynamic")
    if "version" in project:
        errors.append("pyproject must not have a static version")
    hatch = tool.get("hatch")
    vcfg = hatch.get("version") if isinstance(hatch, dict) else None
    path = vcfg.get("path") if isinstance(vcfg, dict) else None
    norm = str(path).replace("\\", "/") if isinstance(path, str) else ""
    if norm != "src/python_mcp_bootstrap/__init__.py":
        errors.append("hatch version path is not the package __init__")
    return errors


def check_repo_hygiene(root: Path = ROOT) -> list[str]:
    """Scan Git-tracked files for local notes, machine paths, and secret material."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0:
        return []
    findings: list[str] = []
    for rel in listed.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if not rel:
            continue
        name = Path(rel).name
        if name.lower().endswith(".local.md") or name in _LOCAL_NOTE_EXACT:
            findings.append(f"local note must stay untracked: {rel}; run git rm --cached {rel}")
        if rel == "scripts/release_check.py":
            continue
        path = root / rel
        if path.is_symlink() or not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in _PATH_PATTERN.finditer(line):
                if match.group(2).lower() not in ALLOWED_PATH_SEGMENTS:
                    findings.append(
                        f"machine-specific path in {rel}:{lineno}: {match.group(0)}; "
                        "use a documented placeholder such as student/example/alice/bob/user/you "
                        "or remove it"
                    )
            if _SECRET_PATTERN.search(line):
                findings.append(
                    f"secret material in {rel}:{lineno}; remove credential material from tracked files"
                )
    return findings


def run_check(
    root: Path = ROOT,
    *,
    allow_dirty: bool = False,
    tag: str | None = None,
    dist: Path | None = None,
    releases: ReleaseStore | None = None,
) -> CheckResult:
    """Verify release invariants without printing; returns failures and skips."""
    failures, skips = [], []
    store: ReleaseStore = releases if releases is not None else GhCliReleaseStore()

    def req(cond: bool, msg: str) -> None:
        if not cond:
            failures.append(msg)

    def read_req(rel: str) -> str | None:
        if not (p := root / rel).is_file():
            failures.append(f"missing {rel}")
            return None
        return p.read_text(encoding="utf-8")

    project: dict[str, object] = {}
    tool_cfg: dict[str, object] = {}
    if (pyp_t := read_req("pyproject.toml")) is not None:
        try:
            data = tomllib.loads(pyp_t)
            project = data["project"] if isinstance(data.get("project"), dict) else {}
            tool_cfg = data["tool"] if isinstance(data.get("tool"), dict) else {}
        except tomllib.TOMLDecodeError as exc:
            failures.append(f"unreadable pyproject.toml: {exc}")
    try:
        ver = package_version(root)
    except (OSError, RuntimeError) as exc:
        failures.append(f"unreadable package version: {exc}")
        ver = ""
    req(project.get("name") == "python-mcp-bootstrap", "unexpected project name")
    failures.extend(_version_config_errors(project, tool_cfg))
    req(project.get("license") == "MIT", "project license is not MIT")

    core_p = root / "src" / "python_mcp_bootstrap" / "core.py"
    req(core_p.is_file(), "missing core.py")
    parsed = _read_core(core_p) if core_p.is_file() else None
    policy = VersionPolicy._from_parsed(core_p, *parsed) if parsed is not None else None
    if policy is None:
        failures.append("cannot read PIN and REQUIRED from core.py")
    else:
        failures.extend(policy.floor_errors())
        exp_req = policy.requires_python
        req(project.get("requires-python") == exp_req, f"requires-python is not {exp_req}")
        if policy.syntax_error is not None:
            failures.append(policy.syntax_error)
        req(not policy.imports_mcp, "core.py imports mcp")
    if parsed is not None:
        failures.extend(check_uv_manifest_sync(root, _core=parsed))

    if tag is not None:
        req(tag == f"v{ver}", f"tag {tag!r} does not match version {ver!r}")
        if tag == f"v{ver}":
            cat = _git(root, "cat-file", "-t", f"refs/tags/{tag}")
            if cat.returncode != 0:
                skips.append(
                    f"release check: tag {tag!r} is not present; skipping annotated-tag check"
                )
            elif cat.stdout.strip() != "tag":
                failures.append(f"tag {tag!r} is not annotated")
            af, ask = _release_asset_check(root, tag, ver, store)
            failures.extend(af)
            skips.extend(ask)
    if dist is not None:
        msg = "release asset check: dist was given but the package version is unreadable"
        failures.extend(_dist_errors(dist, ver) if ver else [msg])

    if (pin_t := read_req(".python-version")) is not None and policy is not None:
        req(pin_t.strip() == policy.pin_line, f"python pin line is not {policy.pin_line}")
    if (lic_t := read_req("LICENSE")) is not None:
        req("MIT License" in lic_t, "LICENSE is not MIT")
    if (sec_t := read_req("SECURITY.md")) is not None and ver:
        sup = ".".join(ver.split(".")[:2]) + ".x"
        pat = rf"^\|\s*{re.escape(sup)}\s*\|\s*yes\s*\|\s*$"
        req(
            bool(re.search(pat, sec_t, re.M | re.I)),
            f"SECURITY.md does not list {sup} as supported",
        )
    if (cl_t := read_req("CHANGELOG.md")) is not None:
        pat = rf"^## {re.escape(ver)} — \d{{4}}-\d{{2}}-\d{{2}}$"
        req(bool(re.search(pat, cl_t, re.M)), "CHANGELOG has no dated release entry")
        heads = re.findall(r"^## (\d+\.\d+\.\d+) — \d{4}-\d{2}-\d{2}$", cl_t, re.M)
        for v, n in sorted(Counter(heads).items()):
            req(n <= 1, f"CHANGELOG has duplicate entries for {v}")

    notes = root / "docs" / "releases" / f"{ver}.md"
    req(notes.is_file(), f"missing release notes: {notes}")
    for rel in ("scripts/vendor.py", "docs/integration.md"):
        req((root / rel).is_file(), f"missing {rel}")
    if not allow_dirty:
        st = _git(root, "status", "--porcelain")
        if st.returncode != 0:
            failures.append("not a Git checkout")
        elif st.stdout.strip():
            failures.append("working tree is dirty")
    failures.extend(check_repo_hygiene(root))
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
    res = run_check(root, allow_dirty=allow_dirty, tag=tag, dist=dist, releases=releases)
    for notice in res.skips:
        print(notice, file=sys.stderr)
    return res.failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--tag", help="release tag that must equal v<version>")
    parser.add_argument("--dist", type=Path, help="distribution directory to checksum")
    args = parser.parse_args(argv)
    res = run_check(allow_dirty=args.allow_dirty, tag=args.tag, dist=args.dist)
    for notice in res.skips:
        print(notice, file=sys.stderr)
    for f in res.failures:
        print(f"release check failed: {f}", file=sys.stderr)
    if not res.failures:
        print("release check: ok")
    return 1 if res.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
