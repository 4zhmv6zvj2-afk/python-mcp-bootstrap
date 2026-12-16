"""Release invariant tests exercised through the deepened release-check interface."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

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
    """In-memory ``ReleaseStore`` adapter for testing ``run_check`` without ``gh``."""

    def __init__(
        self,
        *,
        assets: dict[str, bytes] | None = None,
        skip_reason: str | None = None,
        failing_downloads: set[str] | None = None,
    ) -> None:
        self._assets = assets
        self._skip_reason = skip_reason
        self._failing_downloads = failing_downloads or set()

    def list_assets(self, root: Path, tag: str) -> ReleaseListing:
        del root, tag
        if self._assets is None:
            return ReleaseListing(names=None, skip_reason=self._skip_reason)
        return ReleaseListing(names=frozenset(self._assets))

    def fetch_asset(self, root: Path, tag: str, name: str) -> bytes | None:
        del root, tag
        if self._assets is None or name in self._failing_downloads:
            return None
        return self._assets.get(name)


def _release_assets_fixture(
    version: str = "0.1.0",
    *,
    tamper: bool = False,
    drop: str | None = None,
    dot_slash_prefix: bool = False,
) -> dict[str, bytes]:
    wheel, sdist = artifact_names(version)
    payloads: dict[str, bytes] = {
        wheel: b"wheel-bytes",
        sdist: b"sdist-bytes",
        f"{wheel}.sigstore.json": b"wheel-signature",
        f"{sdist}.sigstore.json": b"sdist-signature",
        "SHA256SUMS.sigstore.json": b"sums-signature",
        "provenance.intoto.jsonl": b"provenance-bytes",
    }
    prefix = "./" if dot_slash_prefix else ""
    sums = "\n".join(
        f"{hashlib.sha256(payloads[name]).hexdigest()}  {prefix}{name}" for name in (wheel, sdist)
    )
    payloads["SHA256SUMS"] = (sums + "\n").encode("utf-8")
    if tamper:
        payloads[wheel] = b"tampered"
    if drop is not None:
        payloads.pop(drop, None)
    return payloads


def _release_tree(root: Path, *, version: str = "0.1.0") -> None:
    package = root / "src" / "python_mcp_bootstrap"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    shas = {
        "darwin-arm64": ("uv-aarch64-apple-darwin.tar.gz", "1" * 64),
        "darwin-x86_64": ("uv-x86_64-apple-darwin.tar.gz", "2" * 64),
        "linux-x86_64": ("uv-x86_64-unknown-linux-gnu.tar.gz", "3" * 64),
        "linux-aarch64": ("uv-aarch64-unknown-linux-gnu.tar.gz", "4" * 64),
        "windows-x86_64": ("uv-x86_64-pc-windows-msvc.zip", "5" * 64),
        "windows-arm64": ("uv-aarch64-pc-windows-msvc.zip", "6" * 64),
    }
    (package / "core.py").write_text(
        'PIN = "3.15"\n'
        "REQUIRED: tuple[int, int, int] = (3, 12, 0)\n"
        'UV_VERSION = "0.13.7"\n'
        "UV_MIN_FOR_PIN: tuple[int, int, int] = (0, 13, 0)\n"
        'UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"\n'
        f"UV_SHA256: dict[str, tuple[str, str]] = {shas!r}\n"
        '_SH_NEXT_COMMAND = "./bootstrap.sh --install-python"\n'
        "_PS1_NEXT_COMMAND = (\n"
        '    "powershell -NoProfile -ExecutionPolicy Bypass -File .\\\\bootstrap.ps1 --install-python"\n'
        ")\n",
        encoding="utf-8",
    )
    (package / "bootstrap.sh").write_text(
        "#!/bin/sh\n"
        'PIN="${MCP_BOOTSTRAP_PIN:-${PIN:-3.15}}"\n'
        'REQUIRED="${MCP_BOOTSTRAP_REQUIRED:-${REQUIRED:-3.12}}"\n'
        'UV_VERSION="0.13.7"\n'
        'UV_MIN_FOR_PIN="0.13.0"\n'
        'UV_DOWNLOAD_BASE="https://github.com/astral-sh/uv/releases/download"\n'
        f'UV_ARCHIVE_DARWIN_ARM64="{shas["darwin-arm64"][0]}"\n'
        f'UV_SHA256_DARWIN_ARM64="{shas["darwin-arm64"][1]}"\n'
        f'UV_ARCHIVE_DARWIN_X86_64="{shas["darwin-x86_64"][0]}"\n'
        f'UV_SHA256_DARWIN_X86_64="{shas["darwin-x86_64"][1]}"\n'
        f'UV_ARCHIVE_LINUX_X86_64="{shas["linux-x86_64"][0]}"\n'
        f'UV_SHA256_LINUX_X86_64="{shas["linux-x86_64"][1]}"\n'
        f'UV_ARCHIVE_LINUX_AARCH64="{shas["linux-aarch64"][0]}"\n'
        f'UV_SHA256_LINUX_AARCH64="{shas["linux-aarch64"][1]}"\n'
        'printf \'{"next": "./bootstrap.sh --install-python"}\\n\'\n',
        encoding="utf-8",
        newline="\n",
    )
    (package / "bootstrap.ps1").write_text(
        '$PIN = Get-BootstrapDefault "MCP_BOOTSTRAP_PIN" "PIN" "3.15"\n'
        '$REQUIRED = Get-BootstrapDefault "MCP_BOOTSTRAP_REQUIRED" "REQUIRED" "3.12"\n'
        '$UV_VERSION = "0.13.7"\n'
        '$UV_MIN_FOR_PIN = "0.13.0"\n'
        '$UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"\n'
        "$UV_SHA256 = @{\n"
        f'    "windows-x86_64" = @("{shas["windows-x86_64"][0]}", "{shas["windows-x86_64"][1]}")\n'
        f'    "windows-arm64"  = @("{shas["windows-arm64"][0]}", "{shas["windows-arm64"][1]}")\n'
        "}\n"
        "$payload = @{\n"
        '    next = "powershell -NoProfile -ExecutionPolicy Bypass -File .\\bootstrap.ps1 --install-python"\n'
        "}\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "pyproject.toml").write_text(
        "[project]\n"
        'name = "python-mcp-bootstrap"\n'
        'dynamic = ["version"]\n'
        'requires-python = ">=3.12"\n'
        'license = "MIT"\n'
        "\n[tool.hatch.version]\n"
        'path = "src/python_mcp_bootstrap/__init__.py"\n',
        encoding="utf-8",
    )
    (root / ".python-version").write_text("3.15\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## {version} — 2026-01-01\n", encoding="utf-8"
    )
    notes = root / "docs" / "releases"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / f"{version}.md").write_text("notes\n", encoding="utf-8")
    (root / "docs" / "integration.md").write_text("", encoding="utf-8")
    (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    minor = ".".join(version.split(".")[:2]) + ".x"
    (root / "SECURITY.md").write_text(
        f"# Security policy\n\n| Version | Supported |\n|---|---|\n| {minor} | yes |\n",
        encoding="utf-8",
    )
    scripts = root / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / "vendor.py").write_text("", encoding="utf-8")


def _write_dist(
    dist: Path,
    version: str,
    *,
    tamper: bool = False,
    dot_slash_prefix: bool = False,
) -> None:
    dist.mkdir(parents=True, exist_ok=True)
    wheel_name, sdist_name = artifact_names(version)
    payloads = {wheel_name: b"wheel-bytes", sdist_name: b"sdist-bytes"}
    prefix = "./" if dot_slash_prefix else ""
    lines: list[str] = []
    for name, payload in payloads.items():
        (dist / name).write_bytes(payload)
        lines.append(f"{hashlib.sha256(payload).hexdigest()}  {prefix}{name}")
    (dist / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if tamper:
        (dist / wheel_name).write_bytes(b"tampered")


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )


def _local_tag_is_annotated(tag: str) -> bool:
    """Return whether ``tag`` exists locally as an annotated tag object."""

    result = subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "-t", f"refs/tags/{tag}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and result.stdout.strip() == "tag"


def test_current_tree_is_release_ready() -> None:
    result = run_check(ROOT, allow_dirty=True)
    assert result.ok
    assert result.failures == []


def test_version_policy_reads_core_constants() -> None:
    policy = VersionPolicy.from_core(ROOT / "src" / "python_mcp_bootstrap" / "core.py")
    assert policy is not None
    assert (policy.pin, policy.required) == (bootstrap_core.PIN, bootstrap_core.REQUIRED)
    assert policy.syntax_error is None
    assert not policy.imports_mcp


@pytest.mark.parametrize(
    ("pyproject_body", "expected"),
    [
        (
            "[project]\n"
            'name = "python-mcp-bootstrap"\n'
            'dynamic = ["version"]\n'
            'version = "0.1.5"\n'
            'requires-python = ">=3.12"\n'
            'license = "MIT"\n'
            '\n[tool.hatch.version]\npath = "src/python_mcp_bootstrap/__init__.py"\n',
            "static version",
        ),
        (
            "[project]\n"
            'name = "python-mcp-bootstrap"\n'
            'requires-python = ">=3.12"\n'
            'license = "MIT"\n'
            '\n[tool.hatch.version]\npath = "src/python_mcp_bootstrap/__init__.py"\n',
            "must be dynamic",
        ),
        (
            "[project]\n"
            'name = "python-mcp-bootstrap"\n'
            'dynamic = ["version"]\n'
            'requires-python = ">=3.12"\n'
            'license = "MIT"\n'
            '\n[tool.hatch.version]\npath = "src/other/__init__.py"\n',
            "hatch version path",
        ),
        (
            "[project]\n"
            'name = "python-mcp-bootstrap"\n'
            'dynamic = ["version"]\n'
            'requires-python = ">=3.12"\n'
            'license = "MIT"\n',
            "hatch version path",
        ),
        ("not = [toml", "unreadable pyproject.toml"),
    ],
)
def test_version_configuration_errors_are_reported(
    tmp_path: Path, pyproject_body: str, expected: str
) -> None:
    _release_tree(tmp_path)
    (tmp_path / "pyproject.toml").write_text(pyproject_body, encoding="utf-8")

    result = run_check(tmp_path, allow_dirty=True)
    assert not result.ok
    assert any(expected in failure for failure in result.failures)


@pytest.mark.skipif(
    not _local_tag_is_annotated(f"v{package_version(ROOT)}"),
    reason="release tag is absent or not annotated; CI restores it after checkout",
)
def test_matching_release_tag_passes() -> None:
    version = package_version(ROOT)
    store = InMemoryReleaseStore(assets=_release_assets_fixture(version))
    result = run_check(ROOT, allow_dirty=True, tag=f"v{version}", releases=store)
    assert result.ok
    assert result.skips == []


def test_mismatched_release_tag_fails(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    result = run_check(tmp_path, allow_dirty=True, tag="v9.9.9", releases=InMemoryReleaseStore())
    assert any("tag" in failure for failure in result.failures)


def test_tag_check_enforces_annotated_tags_and_skips_missing(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    _init_git_repo(tmp_path)
    store = InMemoryReleaseStore(assets=_release_assets_fixture())

    # Absent tag is reported as a skip, not a failure.
    missing = run_check(tmp_path, tag="v0.1.0", releases=store)
    assert missing.ok
    assert any("not present" in skip for skip in missing.skips)

    # Lightweight tag fails.
    subprocess.run(["git", "-C", str(tmp_path), "tag", "v0.1.0"], check=True)
    light = run_check(tmp_path, tag="v0.1.0", releases=store)
    assert any("not annotated" in failure for failure in light.failures)

    # Annotated tag passes cleanly with no skips.
    subprocess.run(["git", "-C", str(tmp_path), "tag", "-d", "v0.1.0"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "tag", "-a", "v0.1.0", "-m", "release"], check=True)
    annotated = run_check(tmp_path, tag="v0.1.0", releases=store)
    assert annotated.ok
    assert annotated.skips == []


def test_release_assets_verify_matching_and_dot_slash_sums(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    for dot_slash in (False, True):
        store = InMemoryReleaseStore(
            assets=_release_assets_fixture(dot_slash_prefix=dot_slash),
        )
        result = run_check(tmp_path, allow_dirty=True, tag="v0.1.0", releases=store)
        assert result.ok


def test_unreadable_release_store_records_skip_without_failing(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    store = InMemoryReleaseStore(
        assets=None,
        skip_reason="release check: release 'v0.1.0' is not readable; skipping asset check",
    )
    result = run_check(tmp_path, allow_dirty=True, tag="v0.1.0", releases=store)
    assert result.ok
    assert any("not readable" in skip for skip in result.skips)


@pytest.mark.parametrize("missing", list(required_asset_names("0.1.0")))
def test_every_required_asset_is_enforced(tmp_path: Path, missing: str) -> None:
    _release_tree(tmp_path)
    store = InMemoryReleaseStore(assets=_release_assets_fixture(drop=missing))

    result = run_check(tmp_path, allow_dirty=True, tag="v0.1.0", releases=store)
    assert any("missing asset" in failure and missing in failure for failure in result.failures)


def test_checksum_mismatch_is_reported(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    store = InMemoryReleaseStore(assets=_release_assets_fixture(tamper=True))

    result = run_check(tmp_path, allow_dirty=True, tag="v0.1.0", releases=store)
    assert any("digest mismatch" in failure for failure in result.failures)


def test_asset_download_failure_is_reported(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    wheel, _sdist = artifact_names("0.1.0")
    store = InMemoryReleaseStore(
        assets=_release_assets_fixture(),
        failing_downloads={wheel},
    )

    result = run_check(tmp_path, allow_dirty=True, tag="v0.1.0", releases=store)
    assert any("could not be downloaded" in failure for failure in result.failures)


def test_malformed_and_missing_sha256sums_entries_are_reported(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    dist = tmp_path / "dist"
    _write_dist(dist, "0.1.0")
    wheel, _sdist = artifact_names("0.1.0")
    (dist / "SHA256SUMS").write_text(
        "not-a-valid-line\n" + f"{'0' * 64}  absent.bin\n" + f"{'1' * 64}  {wheel}\n",
        encoding="utf-8",
    )

    result = run_check(tmp_path, allow_dirty=True, dist=dist)
    assert any("malformed SHA256SUMS" in failure for failure in result.failures)
    assert any("missing asset absent.bin" in failure for failure in result.failures)
    assert any("digest mismatch" in failure for failure in result.failures)
    assert any("does not list" in failure and "tar.gz" in failure for failure in result.failures)


def test_changelog_duplicate_heading_is_reported(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## 0.1.0 — 2026-11-04\n\nfirst\n\n## 0.1.0 — 2026-11-05\n\nsecond\n",
        encoding="utf-8",
    )

    result = run_check(tmp_path, allow_dirty=True)
    assert "CHANGELOG has duplicate entries for 0.1.0" in result.failures


def test_check_requires_metadata_and_version_literal(tmp_path: Path) -> None:
    result = run_check(tmp_path, allow_dirty=True)
    assert any("pyproject.toml" in failure for failure in result.failures)

    init = tmp_path / "src" / "python_mcp_bootstrap" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="no __version__"):
        package_version(tmp_path)


def test_check_reports_non_git_and_dirty_trees(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    non_git = run_check(tmp_path, allow_dirty=False)
    assert any("not a Git checkout" in failure for failure in non_git.failures)

    _init_git_repo(tmp_path)
    assert run_check(tmp_path, allow_dirty=False).ok

    (tmp_path / "untracked.txt").write_text("dirty\n", encoding="utf-8")
    dirty = run_check(tmp_path, allow_dirty=False)
    assert any("working tree is dirty" in failure for failure in dirty.failures)


def test_check_reports_machine_specific_tracked_text(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    volume_path = "/Vol" + "umes/external/project"
    home_path = "/Us" + "ers/alice/project"
    (tmp_path / "notes.txt").write_text(
        f"built in {volume_path}\ncloned in {home_path}\n",
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "release_check.py").write_text(
        "/Vol" + "umes/ignored-here\n" + "/Us" + "ers/ignored-here\n",
        encoding="utf-8",
    )
    _init_git_repo(tmp_path)

    result = run_check(tmp_path, allow_dirty=True)
    flagged = [failure for failure in result.failures if "machine-specific" in failure]
    assert any("notes.txt" in failure and "/Vol" + "umes/" in failure for failure in flagged)
    assert any("notes.txt" in failure and "/Us" + "ers/" in failure for failure in flagged)
    assert not any("scripts/release_check.py" in failure for failure in flagged)


def test_check_requires_security_policy_for_current_minor_line(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    assert run_check(tmp_path, allow_dirty=True).ok

    (tmp_path / "SECURITY.md").write_text(
        "# Security policy\n\n| Version | Supported |\n|---|---|\n| 0.1.x | Yes |\n",
        encoding="utf-8",
    )
    assert run_check(tmp_path, allow_dirty=True).ok

    (tmp_path / "SECURITY.md").write_text(
        "# Security policy\n\n| Version | Supported |\n|---|---|\n| 0.0.x | yes |\n",
        encoding="utf-8",
    )
    stale = run_check(tmp_path, allow_dirty=True)
    assert any("SECURITY.md" in failure and "0.1.x" in failure for failure in stale.failures)

    (tmp_path / "SECURITY.md").write_text(
        "# Security policy\n\n| Version | Supported |\n|---|---|\n| 0.1.x | no |\n",
        encoding="utf-8",
    )
    unsupported = run_check(tmp_path, allow_dirty=True)
    assert any("SECURITY.md" in failure and "0.1.x" in failure for failure in unsupported.failures)

    (tmp_path / "SECURITY.md").unlink()
    missing = run_check(tmp_path, allow_dirty=True)
    assert any("missing SECURITY.md" in failure for failure in missing.failures)


def test_check_fails_when_pin_file_or_core_violates_policy(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    (tmp_path / ".python-version").write_text("9.9.9\n", encoding="utf-8")
    failures = run_check(tmp_path, allow_dirty=True).failures
    assert any("python pin line is not 3.15" in failure for failure in failures)

    _release_tree(tmp_path)
    (tmp_path / "src" / "python_mcp_bootstrap" / "core.py").write_text(
        "undefined = True\n", encoding="utf-8"
    )
    unreadable = run_check(tmp_path, allow_dirty=True).failures
    assert any("cannot read PIN and REQUIRED" in failure for failure in unreadable)

    _release_tree(tmp_path)
    (tmp_path / "src" / "python_mcp_bootstrap" / "core.py").write_text(
        'PIN = "3.15"\nREQUIRED: tuple[int, int, int] = (3, 12, 0)\nimport mcp\n',
        encoding="utf-8",
    )
    imports_mcp = run_check(tmp_path, allow_dirty=True).failures
    assert any("imports mcp" in failure for failure in imports_mcp)


def test_nonzero_floor_patch_is_rejected(tmp_path: Path) -> None:
    """AC-boot-ver-6"""

    _release_tree(tmp_path)
    core_path = tmp_path / "src" / "python_mcp_bootstrap" / "core.py"
    core_path.write_text(
        'PIN = "3.15.2"\nREQUIRED: Version = (3, 12, 1)\n',
        encoding="utf-8",
    )
    failures = run_check(tmp_path, allow_dirty=True).failures
    assert any("3.12.1" in failure and "must use patch 0" in failure for failure in failures)
    assert not any("requires-python is not" in failure for failure in failures)
    policy = VersionPolicy.from_core(core_path)
    assert policy is not None
    assert policy.requires_python == ">=3.12"


def _publish_workflow() -> Path | None:
    workflow = ROOT / ".github" / "workflows" / "publish.yml"
    return workflow if workflow.is_file() else None


def test_publish_workflow_checks_the_distribution_directory() -> None:
    """AC-boot-rel-1"""

    workflow = _publish_workflow()
    if workflow is None:
        pytest.skip("workflow files are not shipped in the sdist")
    text = workflow.read_text(encoding="utf-8")
    assert "sha256sum" not in text
    assert 'python scripts/release_check.py --tag "$TAG" --dist dist' in text


def test_check_owns_asset_names_and_distribution_checksum(tmp_path: Path) -> None:
    """AC-boot-rel-2"""

    version = "0.1.0"
    names = required_asset_names(version)
    wheel_name, sdist_name = artifact_names(version)
    assert names[0] == wheel_name
    assert names[1] == sdist_name
    assert "SHA256SUMS" in names
    assert f"{wheel_name}.sigstore.json" in names
    assert f"{sdist_name}.sigstore.json" in names
    assert "SHA256SUMS.sigstore.json" in names
    assert "provenance.intoto.jsonl" in names
    checker = Path(release_check.__file__).read_text(encoding="utf-8")
    assert "sha256sum" not in checker

    _release_tree(tmp_path, version=version)
    dist = tmp_path / "dist"
    _write_dist(dist, version, dot_slash_prefix=True)
    assert run_check(tmp_path, allow_dirty=True, dist=dist).ok

    absent = run_check(tmp_path, allow_dirty=True, dist=tmp_path / "absent").failures
    assert any("not a directory" in error for error in absent)

    _write_dist(dist, version, tamper=True)
    tampered = run_check(tmp_path, allow_dirty=True, dist=dist).failures
    assert any("digest mismatch" in error for error in tampered)


def test_distribution_directory_problems_are_reported(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-boot-rel-3"""

    _release_tree(tmp_path)
    tag = "v0.1.0"
    skipped_store = InMemoryReleaseStore(
        assets=None,
        skip_reason="release check: gh not found; skipping GitHub release asset check",
    )

    empty = tmp_path / "empty"
    empty.mkdir()
    failures = check(tmp_path, allow_dirty=True, tag=tag, dist=empty, releases=skipped_store)
    assert any("dist is missing" in failure for failure in failures)
    assert "skipping" in capsys.readouterr().err

    good = tmp_path / "good"
    _write_dist(good, "0.1.0")
    assert check(tmp_path, allow_dirty=True, tag=tag, dist=good, releases=skipped_store) == []
    assert "skipping" in capsys.readouterr().err

    unreadable_store = InMemoryReleaseStore(
        assets=None,
        skip_reason="release check: release 'v0.1.0' is not readable; skipping asset check",
    )
    bad = tmp_path / "bad"
    _write_dist(bad, "0.1.0", tamper=True)
    failures = check(tmp_path, allow_dirty=True, tag=tag, dist=bad, releases=unreadable_store)
    assert any("digest mismatch" in failure for failure in failures)
    assert "not readable" in capsys.readouterr().err
    assert check(tmp_path, allow_dirty=True, tag=tag, dist=good, releases=unreadable_store) == []
    assert "not readable" in capsys.readouterr().err

    bare = tmp_path / "bare"
    bare.mkdir()
    unreadable = run_check(bare, allow_dirty=True, dist=bare).failures
    assert any("package version is unreadable" in failure for failure in unreadable)

    workflow = _publish_workflow()
    if workflow is not None:
        text = workflow.read_text(encoding="utf-8")
        command = 'python scripts/release_check.py --tag "$TAG" --dist dist'
        assert command in text
        window = text[text.index(command) : text.index(command) + len(command) + 80]
        assert "continue-on-error" not in window


def test_signature_verification_stays_in_the_workflow() -> None:
    """AC-boot-rel-4"""

    checker = Path(release_check.__file__).read_text(encoding="utf-8")
    assert "cosign" not in checker
    assert "gh attestation" not in checker
    workflow = _publish_workflow()
    if workflow is None:
        pytest.skip("workflow files are not shipped in the sdist")
    text = workflow.read_text(encoding="utf-8")
    assert "cosign verify-blob" in text
    assert "gh attestation verify" in text
    assert "sigstore/cosign-installer" in text
    check_at = text.index("scripts/release_check.py")
    attest_at = text.index("gh attestation verify")
    cosign_at = text.index("cosign verify-blob")
    assert check_at < attest_at < cosign_at


def test_contributor_guide_uses_the_release_check() -> None:
    """AC-boot-rel-5"""

    text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "python scripts/release_check.py --tag v<version> --dist /tmp/release-check" in text
    assert "sha256sum" not in text


def test_main_reports_skips_failures_and_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seen: dict[str, object] = {}

    def fake_fail(**kwargs: object) -> CheckResult:
        seen.update(kwargs)
        return CheckResult(failures=["boom"], skips=["notice"])

    monkeypatch.setattr(release_check, "run_check", fake_fail)
    assert release_check.main(["--allow-dirty", "--dist", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "notice" in err
    assert "release check failed: boom" in err
    assert seen["dist"] == tmp_path
    assert seen["allow_dirty"] is True
    assert seen["tag"] is None

    monkeypatch.setattr(
        release_check, "run_check", lambda **_kwargs: CheckResult(failures=[], skips=[])
    )
    assert release_check.main(["--allow-dirty"]) == 0
    assert "release check: ok" in capsys.readouterr().out


# --- Focused GhCliReleaseStore production-adapter tests ---


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/owner/repo", "owner/repo"),
        ("https://github.com/owner/repo.git", "owner/repo"),
        ("git@github.com:owner/repo.git", "owner/repo"),
        ("ssh://git@github.com/owner/repo.git", "owner/repo"),
        ("https://example.com/owner/repo", None),
    ],
)
def test_gh_adapter_slug_from_remote(url: str, expected: str | None) -> None:
    assert GhCliReleaseStore.slug_from_remote(url) == expected


def test_gh_adapter_repo_slug_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    assert GhCliReleaseStore.repo_slug(tmp_path) == "owner/repo"

    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert GhCliReleaseStore.repo_slug(tmp_path) is None

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "remote", "add", "origin", "git@github.com:owner/repo.git"],
        check=True,
    )
    assert GhCliReleaseStore.repo_slug(tmp_path) == "owner/repo"


@pytest.mark.parametrize(
    ("raw", "expected_count"),
    [
        ("", 0),
        ("  \n\t ", 0),
        ('{"not": "a list"}', 0),
        ('[{"tag_name": "v1"}]\n[{"tag_name": "v2"}]', 2),
    ],
)
def test_gh_adapter_parse_release_pages(raw: str, expected_count: int) -> None:
    pages = GhCliReleaseStore.parse_release_pages(raw)
    assert len(pages) == expected_count
    assert all(isinstance(page, dict) for page in pages)


def test_gh_adapter_list_and_fetch_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = GhCliReleaseStore()

    # Missing gh binary skips.
    monkeypatch.setattr(release_check.shutil, "which", lambda _name: None)
    listing = store.list_assets(tmp_path, "v0.1.0")
    assert listing.names is None
    assert listing.skip_reason is not None and "gh not found" in listing.skip_reason

    # Missing repo slug skips.
    monkeypatch.setattr(release_check.shutil, "which", lambda _name: "/fake/gh")
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    listing = store.list_assets(tmp_path, "v0.1.0")
    assert listing.names is None
    assert listing.skip_reason is not None and "cannot determine" in listing.skip_reason

    # Unreadable gh API response skips.
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        release_check.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stdout="", stderr=""),
    )
    listing = store.list_assets(tmp_path, "v0.1.0")
    assert listing.names is None
    assert listing.skip_reason is not None and "not readable" in listing.skip_reason

    # Release present without assets list returns empty frozenset.
    monkeypatch.setattr(
        release_check.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout='[{"tag_name": "v0.1.0", "draft": true}]', stderr=""
        ),
    )
    listing = store.list_assets(tmp_path, "v0.1.0")
    assert listing.names == frozenset()
    assert store.fetch_asset(tmp_path, "v0.1.0", "missing") is None

    # Release absent from pages skips.
    listing = store.list_assets(tmp_path, "v9.9.9")
    assert listing.names is None
    assert listing.skip_reason is not None and "not readable" in listing.skip_reason
    assert store.fetch_asset(tmp_path, "v9.9.9", "anything") is None

    # Listed asset downloads bytes and handles download failure.
    responses = iter(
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
    monkeypatch.setattr(release_check.subprocess, "run", lambda *_args, **_kwargs: next(responses))
    listing = store.list_assets(tmp_path, "v0.1.0")
    assert listing.names == frozenset({"SHA256SUMS"})
    assert store.fetch_asset(tmp_path, "v0.1.0", "SHA256SUMS") == b"digest  file\n"
    assert store.fetch_asset(tmp_path, "v0.1.0", "SHA256SUMS") is None


@pytest.mark.parametrize(
    ("starter_name", "old_text", "new_text", "expected_fragment"),
    [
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
            'UV_DOWNLOAD_BASE="https://github.com/astral-sh/uv/releases/download"',
            'UV_DOWNLOAD_BASE="https://example.invalid/uv"',
            "bootstrap.sh UV_DOWNLOAD_BASE",
        ),
        ("bootstrap.sh", "1" * 64, "a" * 64, "bootstrap.sh darwin-arm64"),
        ("bootstrap.ps1", "5" * 64, "f" * 64, "bootstrap.ps1 windows-x86_64"),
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
    ],
)
def test_run_check_enforces_starter_script_sync(
    tmp_path: Path,
    starter_name: str,
    old_text: str,
    new_text: str,
    expected_fragment: str,
) -> None:
    _release_tree(tmp_path)
    starter_path = tmp_path / "src" / "python_mcp_bootstrap" / starter_name
    original = starter_path.read_text(encoding="utf-8")
    assert old_text in original
    starter_path.write_text(original.replace(old_text, new_text, 1), encoding="utf-8", newline="\n")

    result = run_check(tmp_path, allow_dirty=True)
    assert not result.ok
    assert any(expected_fragment in failure for failure in result.failures)


def test_starter_sync_reports_missing_scripts_and_malformed_core(tmp_path: Path) -> None:
    _release_tree(tmp_path)
    pkg = tmp_path / "src" / "python_mcp_bootstrap"
    (pkg / "bootstrap.ps1").unlink()
    missing_ps1 = run_check(tmp_path, allow_dirty=True)
    assert not missing_ps1.ok
    assert any("missing starter script" in failure for failure in missing_ps1.failures)

    # Direct check_uv_manifest_sync handles unreadable/missing core.py and malformed constants.
    (pkg / "core.py").unlink()
    assert any("cannot read constants" in err for err in check_uv_manifest_sync(tmp_path))

    _release_tree(tmp_path)
    (pkg / "core.py").write_text(
        'PIN = "3.15"\n'
        "REQUIRED: tuple[int, int, int] = (3, 12, 0)\n"
        'UV_VERSION = "0.13.7"\n'
        'UV_MIN_FOR_PIN = "not-a-tuple"\n'
        'UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"\n'
        "UV_SHA256 = {}\n"
        '_SH_NEXT_COMMAND = "./bootstrap.sh --install-python"\n'
        '_PS1_NEXT_COMMAND = "pwsh"\n',
        encoding="utf-8",
    )
    assert any("3-int version tuples" in err for err in check_uv_manifest_sync(tmp_path))

    (pkg / "core.py").write_text(
        'PIN = "3.15"\n'
        "REQUIRED: tuple[int, int, int] = (3, 12, 0)\n"
        'UV_VERSION = "0.13.7"\n'
        "UV_MIN_FOR_PIN: tuple[int, int, int] = (0, 13, 0)\n"
        'UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"\n'
        'UV_SHA256 = "not-a-dict"\n'
        '_SH_NEXT_COMMAND = "./bootstrap.sh --install-python"\n'
        '_PS1_NEXT_COMMAND = "pwsh"\n',
        encoding="utf-8",
    )
    assert any("UV_SHA256 must be a mapping" in err for err in check_uv_manifest_sync(tmp_path))

    (pkg / "core.py").write_text(
        'PIN = "3.15"\n'
        "REQUIRED: tuple[int, int, int] = (3, 12, 0)\n"
        'UV_VERSION = "0.13.7"\n'
        "UV_MIN_FOR_PIN: tuple[int, int, int] = (0, 13, 0)\n"
        'UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"\n'
        "UV_SHA256 = {}\n"
        '_SH_NEXT_COMMAND = "./bootstrap.sh --install-python"\n'
        '_PS1_NEXT_COMMAND = "pwsh"\n',
        encoding="utf-8",
    )
    assert any(
        "missing or invalid for darwin-arm64" in err for err in check_uv_manifest_sync(tmp_path)
    )
