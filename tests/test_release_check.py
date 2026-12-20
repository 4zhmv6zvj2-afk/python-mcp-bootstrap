"""Release invariant tests exercised through the deepened release-check interface."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from scripts import release_check
from scripts.release_check import (
    ROOT,
    CheckResult,
    GhCliReleaseStore,
    ReleaseListing,
    VersionPolicy,
    artifact_names,
    check,
    check_uv_manifest_sync,
    package_version,
    required_asset_names,
    run_check,
)

from python_mcp_bootstrap import core as bootstrap_core


class InMemoryReleaseStore:
    def __init__(
        self,
        *,
        assets: dict[str, bytes] | None = None,
        skip_reason: str | None = None,
        failing_downloads: set[str] | None = None,
    ) -> None:
        self._assets, self._skip_reason, self._failing = (
            assets,
            skip_reason,
            failing_downloads or set(),
        )

    def list_assets(self, root: Path, tag: str) -> ReleaseListing:
        del root, tag
        return (
            ReleaseListing(names=None, skip_reason=self._skip_reason)
            if self._assets is None
            else ReleaseListing(names=frozenset(self._assets))
        )

    def fetch_asset(self, root: Path, tag: str, name: str) -> bytes | None:
        del root, tag
        return None if (self._assets is None or name in self._failing) else self._assets.get(name)


def _rc(root: Path, **kw: Any) -> CheckResult:
    kw.setdefault("allow_dirty", True)
    return run_check(root, **kw)


def _release_assets_fixture(
    version: str = "0.1.0",
    *,
    tamper: bool = False,
    drop: str | None = None,
    dot_slash_prefix: bool = False,
) -> dict[str, bytes]:
    whl, sdist = artifact_names(version)
    p: dict[str, bytes] = {
        whl: b"wheel-bytes",
        sdist: b"sdist-bytes",
        f"{whl}.sigstore.json": b"w-sig",
        f"{sdist}.sigstore.json": b"s-sig",
        "SHA256SUMS.sigstore.json": b"sums-sig",
        "provenance.intoto.jsonl": b"prov",
    }
    pfx = "./" if dot_slash_prefix else ""
    p["SHA256SUMS"] = (
        "\n".join(f"{hashlib.sha256(p[n]).hexdigest()}  {pfx}{n}" for n in (whl, sdist)) + "\n"
    ).encode("utf-8")
    if tamper:
        p[whl] = b"tampered"
    if drop is not None:
        p.pop(drop, None)
    return p


def _release_tree(root: Path, *, version: str = "0.1.0") -> None:
    shas = {
        "darwin-arm64": ("uv-aarch64-apple-darwin.tar.gz", "1" * 64),
        "darwin-x86_64": ("uv-x86_64-apple-darwin.tar.gz", "2" * 64),
        "linux-x86_64": ("uv-x86_64-unknown-linux-gnu.tar.gz", "3" * 64),
        "linux-aarch64": ("uv-aarch64-unknown-linux-gnu.tar.gz", "4" * 64),
        "windows-x86_64": ("uv-x86_64-pc-windows-msvc.zip", "5" * 64),
        "windows-arm64": ("uv-aarch64-pc-windows-msvc.zip", "6" * 64),
    }
    sh_ent = "".join(
        f'UV_ARCHIVE_{k.upper().replace("-", "_")}="{v[0]}"\nUV_SHA256_{k.upper().replace("-", "_")}="{v[1]}"\n'
        for k, v in shas.items()
        if not k.startswith("windows-")
    )
    manifest = {
        "version": "0.13.7",
        "download_base": (base_uv := "https://github.com/astral-sh/uv/releases/download"),
        "platforms": {k: {"archive": v[0], "sha256": v[1]} for k, v in shas.items()},
    }
    minor = ".".join(version.split(".")[:2]) + ".x"
    ps_nxt = r"powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python"
    files = {
        "src/python_mcp_bootstrap/__init__.py": f'__version__ = "{version}"\n',
        "src/python_mcp_bootstrap/core.py": f'PIN = "3.15"\nREQUIRED: tuple[int, int, int] = (3, 12, 0)\nUV_MIN_FOR_PIN: tuple[int, int, int] = (0, 13, 0)\n_SH_NEXT_COMMAND = "./bootstrap.sh --install-python"\n_PS1_NEXT_COMMAND = {ps_nxt!r}\n',
        "src/python_mcp_bootstrap/bootstrap.sh": f'#!/bin/sh\nPIN="${{MCP_BOOTSTRAP_PIN:-${{PIN:-3.15}}}}"\nREQUIRED="${{MCP_BOOTSTRAP_REQUIRED:-${{REQUIRED:-3.12}}}}"\nUV_VERSION="0.13.7"\nUV_MIN_FOR_PIN="0.13.0"\nUV_DOWNLOAD_BASE="{base_uv}"\n{sh_ent}printf \'{{"next": "./bootstrap.sh --install-python"}}\\n\'\n',
        "src/python_mcp_bootstrap/bootstrap.ps1": f'$PIN = Get-BootstrapDefault "MCP_BOOTSTRAP_PIN" "PIN" "3.15"\n$REQUIRED = Get-BootstrapDefault "MCP_BOOTSTRAP_REQUIRED" "REQUIRED" "3.12"\n$UV_VERSION = "0.13.7"\n$UV_MIN_FOR_PIN = "0.13.0"\n$UV_DOWNLOAD_BASE = "{base_uv}"\n$UV_SHA256 = @{{\n    "windows-x86_64" = @("uv-x86_64-pc-windows-msvc.zip", "{"5" * 64}")\n    "windows-arm64"  = @("uv-aarch64-pc-windows-msvc.zip", "{"6" * 64}")\n}}\n$payload = @{{\n    next = "{ps_nxt}"\n}}\n',
        "scripts/uv-manifest.json": json.dumps(manifest, indent=2) + "\n",
        "pyproject.toml": '[project]\nname = "python-mcp-bootstrap"\ndynamic = ["version"]\nrequires-python = ">=3.12"\nlicense = "MIT"\n[tool.hatch.version]\npath = "src/python_mcp_bootstrap/__init__.py"\n',
        ".python-version": "3.15\n",
        "CHANGELOG.md": f"# Changelog\n\n## {version} — 2026-01-01\n",
        f"docs/releases/{version}.md": "notes\n",
        "docs/integration.md": "",
        "LICENSE": "MIT License\n",
        "SECURITY.md": f"# Security\n\n| Version | Supported |\n|---|---|\n| {minor} | yes |\n",
        "scripts/vendor.py": "",
    }
    for rel, body in files.items():
        (p := root / rel).parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8", newline="\n")


def _write_dist(
    dist: Path, version: str, *, tamper: bool = False, dot_slash_prefix: bool = False
) -> None:
    dist.mkdir(parents=True, exist_ok=True)
    whl, sdist = artifact_names(version)
    pfx = "./" if dot_slash_prefix else ""
    lines = [
        (dist / n).write_bytes(d) and f"{hashlib.sha256(d).hexdigest()}  {pfx}{n}"
        for n, d in ((whl, b"wheel-bytes"), (sdist, b"sdist-bytes"))
    ]
    (dist / "SHA256SUMS").write_text("\n".join(str(x) for x in lines) + "\n", encoding="utf-8")
    if tamper:
        (dist / whl).write_bytes(b"tampered")


def _init_git(root: Path) -> None:
    for args in (
        ["init", "-q", str(root)],
        ["-C", str(root), "config", "user.email", "t@e.com"],
        ["-C", str(root), "config", "user.name", "T"],
        ["-C", str(root), "add", "."],
        ["-C", str(root), "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], check=True)


def _local_tag_is_annotated(tag: str) -> bool:
    r = subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "-t", f"refs/tags/{tag}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return r.returncode == 0 and r.stdout.strip() == "tag"


def test_current_tree_version_policy_and_config_errors(tmp_path: Path) -> None:
    res = _rc(ROOT)
    assert res.ok and res.failures == []
    pol = VersionPolicy.from_core(ROOT / "src" / "python_mcp_bootstrap" / "core.py")
    assert pol is not None and (pol.pin, pol.required, pol.syntax_error, pol.imports_mcp) == (
        bootstrap_core.PIN,
        bootstrap_core.REQUIRED,
        None,
        False,
    )

    _release_tree(tmp_path)
    base = '[project]\nname = "python-mcp-bootstrap"\nrequires-python = ">=3.12"\nlicense = "MIT"\n'
    hp = '[tool.hatch.version]\npath = "src/python_mcp_bootstrap/__init__.py"\n'
    for body, exp in (
        (base + 'dynamic = ["version"]\nversion = "0.1.5"\n' + hp, "static version"),
        (base + hp, "must be dynamic"),
        (
            base + 'dynamic = ["version"]\n[tool.hatch.version]\npath = "src/other/__init__.py"\n',
            "hatch version path",
        ),
        (base + 'dynamic = ["version"]\n', "hatch version path"),
        ("not = [toml", "unreadable pyproject.toml"),
    ):
        (tmp_path / "pyproject.toml").write_text(body, encoding="utf-8")
        r = _rc(tmp_path)
        assert not r.ok and any(exp in f for f in r.failures)


@pytest.mark.skipif(
    not _local_tag_is_annotated(f"v{package_version(ROOT)}"),
    reason="release tag absent or not annotated",
)
def test_matching_release_tag_passes() -> None:
    v = package_version(ROOT)
    r = _rc(ROOT, tag=f"v{v}", releases=InMemoryReleaseStore(assets=_release_assets_fixture(v)))
    assert r.ok and r.skips == []


def _rel_assets(v: str = "0.1.0", **kw: Any) -> InMemoryReleaseStore:
    return InMemoryReleaseStore(assets=_release_assets_fixture(v, **kw))


def test_tags_assets_and_missing_required_assets(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    assert any(
        "tag" in f for f in _rc(tmp_path, tag="v9.9.9", releases=InMemoryReleaseStore()).failures
    )

    _init_git(tmp_path)
    store = _rel_assets()
    miss = _rc(tmp_path, allow_dirty=False, tag="v0.1.0", releases=store)
    assert miss.ok and any("not present" in s for s in miss.skips)

    def git(*a: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True)

    git("tag", "v0.1.0")
    r_light = _rc(tmp_path, allow_dirty=False, tag="v0.1.0", releases=store)
    assert any("not annotated" in f for f in r_light.failures)
    git("tag", "-d", "v0.1.0")
    git("tag", "-a", "v0.1.0", "-m", "rel")
    ann = _rc(tmp_path, allow_dirty=False, tag="v0.1.0", releases=store)
    assert ann.ok and ann.skips == []

    def check_tag(rs: InMemoryReleaseStore) -> CheckResult:
        return _rc(tmp_path, tag="v0.1.0", releases=rs)

    for ds in (False, True):
        assert check_tag(_rel_assets(dot_slash_prefix=ds)).ok
    skip_msg = "release check: release 'v0.1.0' is not readable; skipping asset check"
    skip = check_tag(InMemoryReleaseStore(assets=None, skip_reason=skip_msg))
    assert skip.ok and any("not readable" in s for s in skip.skips)
    assert any("digest mismatch" in f for f in check_tag(_rel_assets(tamper=True)).failures)
    whl, _ = artifact_names("0.1.0")
    fail_dl = InMemoryReleaseStore(assets=_release_assets_fixture(), failing_downloads={whl})
    assert any("could not be downloaded" in f for f in check_tag(fail_dl).failures)

    for drop in required_asset_names("0.1.0"):
        errs = check_tag(_rel_assets(drop=drop)).failures
        assert any("missing asset" in f and drop in f for f in errs)


def test_dist_sha256sums_and_workflow_guardrails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-boot-rel-1..5."""
    ver = "0.1.0"
    names, (whl, sdist) = required_asset_names(ver), artifact_names(ver)
    sigs = {
        f"{whl}.sigstore.json",
        f"{sdist}.sigstore.json",
        "SHA256SUMS.sigstore.json",
        "provenance.intoto.jsonl",
    }
    assert names[:3] == (whl, sdist, "SHA256SUMS") and sigs <= set(names)
    checker = Path(release_check.__file__).read_text(encoding="utf-8")
    assert all(tok not in checker for tok in ("sha256sum", "cosign", "gh attestation"))

    _release_tree(tmp_path, version=ver)
    _write_dist(dist := tmp_path / "dist", ver, dot_slash_prefix=True)
    assert _rc(tmp_path, dist=dist).ok
    assert any("not a directory" in e for e in _rc(tmp_path, dist=tmp_path / "absent").failures)

    (dist / "SHA256SUMS").write_text(
        f"bad-line\n{'0' * 64}  absent.bin\n{'1' * 64}  {whl}\n", encoding="utf-8"
    )
    errs = _rc(tmp_path, dist=dist).failures
    assert any("malformed SHA256SUMS" in e for e in errs) and any(
        "missing asset absent.bin" in e for e in errs
    )
    assert any("digest mismatch" in e for e in errs) and any(
        "does not list" in e and "tar.gz" in e for e in errs
    )

    sk_store = InMemoryReleaseStore(
        assets=None, skip_reason="release check: gh not found; skipping GitHub release asset check"
    )
    (empty := tmp_path / "empty").mkdir()
    res_e = check(tmp_path, allow_dirty=True, tag="v0.1.0", dist=empty, releases=sk_store)
    assert any("dist is missing" in f for f in res_e) and "skipping" in capsys.readouterr().err
    _write_dist(dist, ver)
    assert check(tmp_path, allow_dirty=True, tag="v0.1.0", dist=dist, releases=sk_store) == []
    assert "skipping" in capsys.readouterr().err

    (bare := tmp_path / "bare").mkdir()
    assert any("package version is unreadable" in f for f in _rc(bare, dist=bare).failures)
    contrib = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "python scripts/release_check.py --tag v<version> --dist /tmp/release-check" in contrib
    assert "sha256sum" not in contrib
    if (wf := ROOT / ".github" / "workflows" / "publish.yml").is_file():
        t = wf.read_text(encoding="utf-8")
        cmd = 'python scripts/release_check.py --tag "$TAG" --dist dist'
        assert "sha256sum" not in t and cmd in t
        assert "continue-on-error" not in t[t.index(cmd) : t.index(cmd) + len(cmd) + 80]
        assert (
            t.index("scripts/release_check.py")
            < t.index("gh attestation verify")
            < t.index("cosign verify-blob")
        )


def test_tree_hygiene_changelog_security_policy_and_git_checks(tmp_path: Path) -> None:
    assert any("pyproject.toml" in f for f in _rc(tmp_path).failures)
    (init := tmp_path / "src" / "python_mcp_bootstrap" / "__init__.py").parent.mkdir(parents=True)
    init.write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="no __version__"):
        package_version(tmp_path)

    _release_tree(tmp_path)
    assert any("not a Git checkout" in f for f in _rc(tmp_path, allow_dirty=False).failures)
    (tmp_path / "notes.txt").write_text(
        "built in " + "/Vol" + "umes/ext\ncloned in " + "/Us" + "ers/jdoe\n", encoding="utf-8"
    )
    (tmp_path / "scripts" / "release_check.py").write_text(
        "/Vol" + "umes/ignored\n", encoding="utf-8"
    )
    _init_git(tmp_path)
    flagged = [f for f in _rc(tmp_path).failures if "machine-specific" in f]
    assert any("notes.txt" in f and "/Vol" + "umes/" in f for f in flagged)
    assert any("notes.txt" in f and "/Us" + "ers/" in f for f in flagged)
    assert not any("scripts/release_check.py" in f for f in flagged)

    (tmp_path / "notes.txt").unlink()
    for cmd in (
        ["rm", "-qf", "notes.txt"],
        ["-c", "commit.gpgsign=false", "commit", "-qm", "clean"],
    ):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True)
    assert _rc(tmp_path, allow_dirty=False).ok
    (tmp_path / "untracked.txt").write_text("dirty\n", encoding="utf-8")
    assert any("working tree is dirty" in f for f in _rc(tmp_path, allow_dirty=False).failures)

    _release_tree(tmp_path)
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## 0.1.0 — 2026-11-04\n\n## 0.1.0 — 2026-11-05\n", encoding="utf-8"
    )
    assert "CHANGELOG has duplicate entries for 0.1.0" in _rc(tmp_path).failures

    _release_tree(tmp_path)
    for body, ok in (
        ("| 0.1.x | Yes |\n", True),
        ("| 0.0.x | yes |\n", False),
        ("| 0.1.x | no |\n", False),
    ):
        (tmp_path / "SECURITY.md").write_text(
            "# Security\n\n| Version | Supported |\n|---|---|\n" + body, encoding="utf-8"
        )
        assert _rc(tmp_path).ok is ok
    (tmp_path / "SECURITY.md").unlink()
    assert any("missing SECURITY.md" in f for f in _rc(tmp_path).failures)

    _release_tree(tmp_path)
    (tmp_path / ".python-version").write_text("9.9.9\n", encoding="utf-8")
    assert any("python pin line is not 3.15" in f for f in _rc(tmp_path).failures)

    _release_tree(tmp_path)
    cp = tmp_path / "src" / "python_mcp_bootstrap" / "core.py"
    for src, needle in (
        ("undefined = True\n", "cannot read PIN and REQUIRED"),
        ('PIN = "3.15"\nREQUIRED: tuple[int, int, int] = (3, 12, 0)\nimport mcp\n', "imports mcp"),
    ):
        cp.write_text(src, encoding="utf-8")
        assert any(needle in f for f in _rc(tmp_path).failures)
    cp.write_text('PIN = "3.15.2"\nREQUIRED: Version = (3, 12, 1)\n', encoding="utf-8")
    bf = _rc(tmp_path).failures
    assert any("3.12.1" in f and "must use patch 0" in f for f in bf) and not any(
        "requires-python is not" in f for f in bf
    )


def test_main_and_gh_cli_adapter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: dict[str, object] = {}

    def fake_rc(**kw: object) -> CheckResult:
        seen.update(kw)
        return CheckResult(["boom"], ["notice"])

    monkeypatch.setattr(release_check, "run_check", fake_rc)
    assert release_check.main(["--allow-dirty", "--dist", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "notice" in err and "release check failed: boom" in err
    assert seen == {"dist": tmp_path, "allow_dirty": True, "tag": None}
    monkeypatch.setattr(release_check, "run_check", lambda **_kw: CheckResult([], []))
    assert (
        release_check.main(["--allow-dirty"]) == 0
        and "release check: ok" in capsys.readouterr().out
    )

    for url, exp in (
        ("https://github.com/owner/repo", "owner/repo"),
        ("https://github.com/owner/repo.git", "owner/repo"),
        ("git@github.com:owner/repo.git", "owner/repo"),
        ("ssh://git@github.com/owner/repo.git", "owner/repo"),
        ("https://example.com/owner/repo", None),
    ):
        assert GhCliReleaseStore.slug_from_remote(url) == exp

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    assert GhCliReleaseStore.repo_slug(tmp_path) == "owner/repo"
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert GhCliReleaseStore.repo_slug(tmp_path) is None
    for cmd in (
        ["init", "-q", str(tmp_path)],
        ["-C", str(tmp_path), "remote", "add", "origin", "git@github.com:owner/repo.git"],
    ):
        subprocess.run(["git", *cmd], check=True)
    assert GhCliReleaseStore.repo_slug(tmp_path) == "owner/repo"
    for raw, cnt in (
        ("", 0),
        ("  \n\t ", 0),
        ('{"not": "a list"}', 0),
        ('[{"tag_name": "v1"}]\n[{"tag_name": "v2"}]', 2),
    ):
        assert len(GhCliReleaseStore.parse_release_pages(raw)) == cnt

    store = GhCliReleaseStore()

    def set_run(fn: object) -> None:
        monkeypatch.setattr(release_check.subprocess, "run", fn)

    monkeypatch.setattr(release_check.shutil, "which", lambda _: None)
    assert "gh not found" in (store.list_assets(tmp_path, "v0.1.0").skip_reason or "")
    monkeypatch.setattr(release_check.shutil, "which", lambda _: "/fake/gh")
    set_run(lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout="", stderr=""))
    assert "cannot determine" in (store.list_assets(tmp_path.parent, "v0.1.0").skip_reason or "")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    assert "not readable" in (store.list_assets(tmp_path, "v0.1.0").skip_reason or "")

    set_run(
        lambda *_a, **_kw: SimpleNamespace(
            returncode=0, stdout='[{"tag_name": "v0.1.0", "draft": true}]', stderr=""
        )
    )
    assert (
        store.list_assets(tmp_path, "v0.1.0").names == frozenset()
        and store.fetch_asset(tmp_path, "v0.1.0", "missing") is None
    )
    assert (
        "not readable" in (store.list_assets(tmp_path, "v9.9.9").skip_reason or "")
        and store.fetch_asset(tmp_path, "v9.9.9", "x") is None
    )

    resps = iter(
        [
            SimpleNamespace(
                returncode=0,
                stdout='[{"tag_name": "v0.1.0", "assets": [{"name": "SHA256SUMS", "id": 42}]}]',
                stderr="",
            ),
            SimpleNamespace(returncode=0, stdout=b"digest  file\n", stderr=b""),
            SimpleNamespace(returncode=1, stdout=b"", stderr=b"err"),
        ]
    )
    set_run(lambda *_a, **_kw: next(resps))
    assert store.list_assets(tmp_path, "v0.1.0").names == frozenset({"SHA256SUMS"})
    assert (
        store.fetch_asset(tmp_path, "v0.1.0", "SHA256SUMS") == b"digest  file\n"
        and store.fetch_asset(tmp_path, "v0.1.0", "SHA256SUMS") is None
    )


def test_starter_script_sync_drift_and_malformed_core(tmp_path: Path) -> None:
    drifts = (
        ("bootstrap.sh", "PIN:-3.15", "PIN:-3.14", "bootstrap.sh PIN"),
        ("bootstrap.ps1", '"PIN" "3.15"', '"PIN" "3.14"', "bootstrap.ps1 PIN"),
        ("bootstrap.sh", "REQUIRED:-3.12", "REQUIRED:-3.11", "bootstrap.sh REQUIRED"),
        ("bootstrap.sh", 'UV_VERSION="0.13.7"', 'UV_VERSION="0.99.0"', "bootstrap.sh UV_VERSION"),
        (
            "bootstrap.ps1",
            '$UV_MIN_FOR_PIN = "0.13.0"',
            '$UV_MIN_FOR_PIN = "0.12.0"',
            "bootstrap.ps1 UV_MIN_FOR_PIN",
        ),
        (
            "bootstrap.sh",
            "https://github.com/astral-sh/uv/releases/download",
            "https://example.invalid/uv",
            "bootstrap.sh UV_DOWNLOAD_BASE",
        ),
        ("bootstrap.sh", "1" * 64, "not-a-sha", "bootstrap.sh darwin-arm64"),
        ("bootstrap.sh", "1" * 64, "a" * 64, "bootstrap.sh darwin-arm64"),
        (
            "bootstrap.sh",
            "uv-aarch64-apple-darwin.tar.gz",
            "uv-other-darwin.tar.gz",
            "bootstrap.sh darwin-arm64",
        ),
        ("bootstrap.ps1", "5" * 64, "not-a-sha", "bootstrap.ps1 windows-x86_64"),
        ("bootstrap.ps1", "5" * 64, "a" * 64, "bootstrap.ps1 windows-x86_64"),
        (
            "bootstrap.ps1",
            "uv-x86_64-pc-windows-msvc.zip",
            "uv-other-win.zip",
            "bootstrap.ps1 windows-x86_64",
        ),
        (
            "bootstrap.sh",
            "./bootstrap.sh --install-python",
            "./bootstrap.sh --wrong-flag",
            "bootstrap.sh next",
        ),
        (
            "bootstrap.ps1",
            "powershell -NoProfile -ExecutionPolicy Bypass -File .\\bootstrap.ps1 --install-python",
            ".\\bootstrap.ps1 --install-python",
            "bootstrap.ps1 next",
        ),
    )
    pkg = tmp_path / "src" / "python_mcp_bootstrap"
    for sname, old, new, frag in drifts:
        _release_tree(tmp_path)
        p = pkg / sname
        orig = p.read_text(encoding="utf-8")
        assert old in orig
        p.write_text(orig.replace(old, new, 1), encoding="utf-8", newline="\n")
        assert any(frag in f for f in _rc(tmp_path).failures)

    _release_tree(tmp_path)
    (pkg / "bootstrap.ps1").unlink()
    assert any("missing starter script" in f for f in _rc(tmp_path).failures)
    (pkg / "core.py").unlink()
    assert any("cannot read constants" in e for e in check_uv_manifest_sync(tmp_path))

    _release_tree(tmp_path)
    bad_min = 'PIN = "3.15"\nREQUIRED: tuple[int, int, int] = (3, 12, 0)\nUV_MIN_FOR_PIN = "bad"\n_SH_NEXT_COMMAND = "a"\n_PS1_NEXT_COMMAND = "b"\n'
    for src, msg in (
        (bad_min, "3-int version tuples"),
        (
            'PIN = "3.15"\nREQUIRED: tuple[int, int, int] = (3, 12, 0)\n',
            "missing starter sync constants",
        ),
    ):
        (pkg / "core.py").write_text(src, encoding="utf-8", newline="\n")
        assert any(msg in e for e in check_uv_manifest_sync(tmp_path))

    _release_tree(tmp_path)
    for fname, line, msg in (
        ("bootstrap.sh", 'UV_VERSION="0.13.7"\n', "bootstrap.sh is missing UV_VERSION"),
        (
            "bootstrap.ps1",
            '$UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"\n',
            "bootstrap.ps1 is missing UV_DOWNLOAD_BASE",
        ),
    ):
        fp = pkg / fname
        fp.write_text(
            fp.read_text(encoding="utf-8").replace(line, ""), encoding="utf-8", newline="\n"
        )
        assert any(msg in e for e in check_uv_manifest_sync(tmp_path))

    _release_tree(tmp_path)
    mf_p = tmp_path / "scripts" / "uv-manifest.json"
    orig_mf = json.loads(mf_p.read_text(encoding="utf-8"))
    mf_p.unlink()
    assert any("uv-manifest.json" in e for e in check_uv_manifest_sync(tmp_path))
    mf_p.write_text("{not-json", encoding="utf-8", newline="\n")
    assert any("uv-manifest.json" in e for e in check_uv_manifest_sync(tmp_path))

    bad_mf_ver = {**orig_mf, "version": ""}
    bad_mf_base = {**orig_mf, "download_base": "http://example.invalid/uv"}
    bad_mf_plat = {
        **orig_mf,
        "platforms": {
            **orig_mf["platforms"],
            "darwin-arm64": {"archive": "uv.tar.gz", "sha256": "bad"},
        },
    }
    bad_mf_miss = {
        **orig_mf,
        "platforms": {k: v for k, v in orig_mf["platforms"].items() if k != "windows-arm64"},
    }
    for bad_obj in (["not-an-object"], bad_mf_ver, bad_mf_plat, bad_mf_miss):
        mf_p.write_text(json.dumps(bad_obj), encoding="utf-8", newline="\n")
        assert check_uv_manifest_sync(tmp_path)
    mf_p.write_text(json.dumps(bad_mf_base), encoding="utf-8", newline="\n")
    assert any("download_base" in e for e in check_uv_manifest_sync(tmp_path))


def test_repo_hygiene_paths_secrets_local_notes_and_binaries(tmp_path: Path) -> None:
    _release_tree(tmp_path)

    flagged_paths = {
        "home_jdoe.txt": "/" + "home" + "/jdoe/proj\n",
        "users_jdoe.txt": "/" + "Users" + "/jdoe/proj\n",
        "users_jdoe_lower.txt": "/" + "users" + "/jdoe/proj\n",
        "volumes_ext.txt": "/" + "Volumes" + "/ext/data\n",
        "volumes_ext_lower.txt": "/" + "volumes" + "/ext/data\n",
    }
    allowed_paths = [
        "/" + "home" + f"/{seg}/proj"
        for seg in ("student", "example", "alice", "bob", "user", "you")
    ] + [
        "/" + "Users" + "/alice/proj",
        "/" + "Users" + "/user/proj",
        "/" + "users" + "/alice/proj",
    ]
    flagged_secrets = {
        "pem_rsa.txt": "-----" + "BEGIN RSA " + "PRIVATE KEY-----\n",
        "pem_generic.txt": "-----" + "BEGIN " + "PRIVATE KEY-----\n",
        "gh_p.txt": "tok=" + "gh" + "p_" + "A" * 20 + "\n",
        "gh_o.txt": "tok=" + "gh" + "o_" + "B" * 20 + "\n",
        "gh_pat.txt": "tok=" + "github_" + "pat_" + "C" * 20 + "\n",
        "sk_tok.txt": "key=" + "sk" + "-" + "D" * 24 + "\n",
        "aws_tok.txt": "cred=" + "AK" + "IA" + "0123456789ABCDEF\n",
        "slack_b.txt": "t=" + "xo" + "xb-" + "1234567890-abc\n",
        "slack_p.txt": "t=" + "xo" + "xp-" + "1234567890-xyz\n",
    }
    benign_lines = [
        "Credential=" + "AK" + "IA12345",
        "di" + "sk-check and ta" + "sk-runner and ma" + "sk-" + "a" * 24,
        *allowed_paths,
    ]
    local_notes = ("scratch.local.md", "docs/foo.local.md", "NOTES.local", "LOCAL-NOTES.md")

    for name, body in (*flagged_paths.items(), *flagged_secrets.items()):
        (tmp_path / name).write_text(body, encoding="utf-8", newline="\n")
    (tmp_path / "benign.txt").write_text("\n".join(benign_lines) + "\n", encoding="utf-8")
    (tmp_path / "blob.bin").write_bytes(
        b"\x00\x01" + ("/" + "Users" + "/jdoe " + "gh" + "p_" + "A" * 20).encode("utf-8")
    )
    for note in local_notes:
        p = tmp_path / note
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("private note\n", encoding="utf-8", newline="\n")
    _init_git(tmp_path)

    findings = release_check.check_repo_hygiene(tmp_path)
    for name in flagged_paths:
        assert any(name in f and "machine-specific path" in f for f in findings), name
    for name in flagged_secrets:
        assert any(name in f and "secret material" in f for f in findings), name
    for note in local_notes:
        assert any(note in f and "git rm --cached" in f for f in findings), note
    assert not any("benign.txt" in f for f in findings)
    assert not any("blob.bin" in f for f in findings)
    assert all(
        tok not in Path(release_check.__file__).read_text(encoding="utf-8") for tok in (".github",)
    )
    assert "ghp_" in release_check.LOCAL_PATTERNS


def test_repo_hygiene_skips_symlinks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _release_tree(repo)
    outside = tmp_path / "outside.txt"
    outside.write_text(
        "/" + "Users" + "/jdoe/secret\ntok=" + "gh" + "p_" + "A" * 20 + "\n",
        encoding="utf-8",
        newline="\n",
    )
    try:
        (repo / "ext_link.txt").symlink_to(outside)
        (repo / "broken_link.txt").symlink_to(tmp_path / "does-not-exist.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable on this host")
    _init_git(repo)
    findings = release_check.check_repo_hygiene(repo)
    assert not any("ext_link.txt" in f or "broken_link.txt" in f for f in findings)
