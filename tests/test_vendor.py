"""Vendor tooling tests."""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from scripts import vendor as vendor_shim
from scripts.vendor import MANIFEST_NAME, SourceSnapshot, main, sha256, vendor

from python_mcp_bootstrap import __version__
from python_mcp_bootstrap import vendor as pkg_vendor


def _dest() -> str:
    return "src/example/_vendor/python_mcp_bootstrap.py"


def _synthetic_source(root: Path, *, version: str = "1.2.3", body: str = "PIN = '3.15'\n") -> Path:
    package = root / "src" / "python_mcp_bootstrap"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8", newline="\n"
    )
    (package / "core.py").write_bytes(body.encode("utf-8"))
    return root


def test_vendor_writes_core_and_manifest(tmp_path: Path) -> None:
    result = vendor(tmp_path, _dest())

    assert result["ok"] is True
    dest = tmp_path / _dest()
    manifest_path = dest.with_name(MANIFEST_NAME)
    assert dest.is_file()
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["name"] == "python-mcp-bootstrap"
    assert manifest["version"] == __version__
    assert manifest["file"] == dest.name
    assert manifest["sha256"] == sha256(dest)
    assert manifest["tag"] == f"v{__version__}"
    assert manifest["source"].startswith("https://github.com/")


def test_vendor_uses_unknown_commit_outside_git_and_real_commit_inside_git(tmp_path: Path) -> None:
    source = _synthetic_source(tmp_path / "src-repo", version="2.0.0", body="VALUE = 1\n")
    target = tmp_path / "consumer"

    # Outside a Git checkout, commit records "unknown".
    result = vendor(target, _dest(), source_root=source)
    assert result["ok"] is True
    assert result["data"]["version"] == "2.0.0"
    assert result["data"]["tag"] == "v2.0.0"
    assert result["data"]["commit"] == "unknown"
    assert result["data"]["sha256"] == hashlib.sha256(b"VALUE = 1\n").hexdigest()
    assert vendor(target, _dest(), check=True, source_root=source)["ok"] is True

    # Inside a real Git checkout, commit records HEAD.
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(source), "config", "user.name", "T"], check=True)
    subprocess.run(["git", "-C", str(source), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(source), "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )
    expected_commit = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    git_result = vendor(target, _dest(), source_root=source)
    assert git_result["data"]["commit"] == expected_commit
    assert vendor(target, _dest(), check=True, source_root=source)["ok"] is True


def test_vendor_requires_a_version_literal_in_source(tmp_path: Path) -> None:
    source = _synthetic_source(tmp_path / "bad-source")
    (source / "src" / "python_mcp_bootstrap" / "__init__.py").write_text(
        "", encoding="utf-8", newline="\n"
    )

    with pytest.raises(RuntimeError, match="no __version__"):
        vendor(tmp_path / "consumer", _dest(), source_root=source)


def test_vendor_check_passes_then_detects_an_edit(tmp_path: Path) -> None:
    vendor(tmp_path, _dest())
    assert vendor(tmp_path, _dest(), check=True)["ok"] is True

    dest = tmp_path / _dest()
    dest.write_text(
        dest.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8", newline="\n"
    )
    result = vendor(tmp_path, _dest(), check=True)

    assert result["ok"] is False
    assert any("differs" in error for error in result["errors"])


def test_vendor_check_detects_manifest_drift(tmp_path: Path) -> None:
    vendor(tmp_path, _dest())
    manifest_path = (tmp_path / _dest()).with_name(MANIFEST_NAME)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["version"] = "9.9.9"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8", newline="\n")

    result = vendor(tmp_path, _dest(), check=True)

    assert result["ok"] is False
    assert any("version" in error for error in result["errors"])


def test_vendor_rejects_a_path_outside_the_target(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        vendor(tmp_path, "   ")
    with pytest.raises(ValueError, match="inside"):
        vendor(tmp_path, "../outside.py")
    with pytest.raises(ValueError, match="inside"):
        vendor(tmp_path, str(tmp_path / "absolute.py"))


def test_vendor_is_idempotent(tmp_path: Path) -> None:
    first = vendor(tmp_path, _dest())
    second = vendor(tmp_path, _dest())

    assert first["changed"] is True
    assert second["changed"] is False


def test_vendor_cli_reports_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--target", str(tmp_path), "--dest", _dest(), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["ok"] is True
    assert payload["check"] is False


def test_check_detects_a_missing_vendored_file(tmp_path: Path) -> None:
    vendor(tmp_path, _dest())
    dest = tmp_path / _dest()
    dest.unlink()

    checked = vendor(tmp_path, _dest(), check=True)
    assert checked["ok"] is False
    assert any("missing vendored file" in error for error in checked["errors"])


def test_check_detects_a_missing_manifest(tmp_path: Path) -> None:
    vendor(tmp_path, _dest())
    (tmp_path / _dest()).with_name(MANIFEST_NAME).unlink()

    checked = vendor(tmp_path, _dest(), check=True)
    assert checked["ok"] is False
    assert any("missing manifest" in error for error in checked["errors"])


def test_check_detects_an_unreadable_manifest(tmp_path: Path) -> None:
    vendor(tmp_path, _dest())
    manifest_path = (tmp_path / _dest()).with_name(MANIFEST_NAME)
    manifest_path.write_text("not json", encoding="utf-8", newline="\n")

    checked = vendor(tmp_path, _dest(), check=True)
    assert checked["ok"] is False
    assert any("unreadable manifest" in error for error in checked["errors"])


def test_check_detects_a_non_object_manifest(tmp_path: Path) -> None:
    vendor(tmp_path, _dest())
    manifest_path = (tmp_path / _dest()).with_name(MANIFEST_NAME)
    manifest_path.write_text("[]", encoding="utf-8", newline="\n")

    checked = vendor(tmp_path, _dest(), check=True)
    assert checked["ok"] is False
    assert "manifest is not a JSON object" in checked["errors"]


def test_vendor_rejects_an_absolute_dest(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="inside target"):
        vendor(tmp_path, str(tmp_path / "x.py"))


def test_vendor_rejects_the_manifest_as_dest(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="manifest"):
        vendor(tmp_path, MANIFEST_NAME)


def test_vendor_rejects_a_file_as_target(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8", newline="\n")
    with pytest.raises(NotADirectoryError):
        vendor(target, _dest())


def test_cli_reports_errors_and_check_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--target", str(tmp_path), "--dest", "../outside.py"]) == 2
    assert "vendor:" in capsys.readouterr().err

    vendor(tmp_path, _dest())
    target = tmp_path / _dest()
    target.write_text(
        target.read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8", newline="\n"
    )
    assert main(["--target", str(tmp_path), "--dest", _dest(), "--check"]) == 1
    assert "vendor:" in capsys.readouterr().err


def test_cli_prints_success_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--target", str(tmp_path), "--dest", _dest()]) == 0
    assert "vendored:" in capsys.readouterr().out
    assert main(["--target", str(tmp_path), "--dest", _dest(), "--check"]) == 0
    assert "verified:" in capsys.readouterr().out


def test_vendor_tests_avoid_platform_dependent_write_text_newlines() -> None:
    """Byte-exact vendor fixtures must use write_bytes() or explicit newline=."""

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    offenders: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "write_text"
            and not any(kw.arg == "newline" for kw in node.keywords)
        ):
            offenders.append(node.lineno)
    assert offenders == [], f"write_text() without newline= on lines {offenders}"


def test_vendor_with_starters_and_starters_dir(tmp_path: Path) -> None:
    target_same = tmp_path / "same"
    res_same = vendor(target_same, _dest(), with_starters=True)
    assert res_same["ok"] is True
    sh_same = target_same / "src/example/_vendor/bootstrap.sh"
    ps1_same = target_same / "src/example/_vendor/bootstrap.ps1"
    assert sh_same.is_file()
    assert ps1_same.is_file()
    assert vendor(target_same, _dest(), with_starters=True, check=True)["ok"] is True

    target_root = tmp_path / "root-starters"
    res_root = vendor(target_root, "_vendor/python_mcp_bootstrap.py", starters_dir=".")
    assert res_root["ok"] is True
    sh_root = target_root / "bootstrap.sh"
    ps1_root = target_root / "bootstrap.ps1"
    assert sh_root.is_file()
    assert ps1_root.is_file()
    manifest = json.loads((target_root / "_vendor/VENDOR.json").read_text(encoding="utf-8"))
    assert manifest["files"]["_vendor/python_mcp_bootstrap.py"] == sha256(
        target_root / "_vendor/python_mcp_bootstrap.py"
    )
    assert manifest["files"]["bootstrap.sh"] == sha256(sh_root)
    assert manifest["files"]["bootstrap.ps1"] == sha256(ps1_root)
    assert (
        vendor(target_root, "_vendor/python_mcp_bootstrap.py", starters_dir=".", check=True)["ok"]
        is True
    )

    # Tampering with a vendored starter is detected by --check.
    sh_root.write_text("#!/bin/sh\necho tampered\n", encoding="utf-8", newline="\n")
    tampered = vendor(target_root, "_vendor/python_mcp_bootstrap.py", starters_dir=".", check=True)
    assert tampered["ok"] is False
    assert any("bootstrap.sh" in err for err in tampered["errors"])

    # Missing starter is detected by --check.
    ps1_root.unlink()
    missing = vendor(target_root, "_vendor/python_mcp_bootstrap.py", starters_dir=".", check=True)
    assert missing["ok"] is False
    assert any("missing vendored file" in err for err in missing["errors"])


def test_vendor_starters_dir_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="inside target"):
        vendor(tmp_path, _dest(), starters_dir="../escape")
    with pytest.raises(ValueError, match="empty"):
        vendor(tmp_path, _dest(), starters_dir="  ")
    source = _synthetic_source(tmp_path / "no-starters")
    with pytest.raises(FileNotFoundError, match=r"bootstrap\.sh"):
        vendor(tmp_path / "consumer", _dest(), source_root=source, with_starters=True)


def test_vendor_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = tmp_path / "consumer"
    target.mkdir()
    escape = target / "escape"
    try:
        escape.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable on this platform")

    with pytest.raises(ValueError, match="inside target"):
        vendor(target, "escape/python_mcp_bootstrap.py")
    with pytest.raises(ValueError, match="inside target"):
        vendor(target, _dest(), starters_dir="escape")


def test_package_vendor_module_cli_and_check(tmp_path: Path) -> None:
    import os
    import sys

    src_root = Path(__file__).resolve().parents[1] / "src"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(src_root)
    target = tmp_path / "consumer"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "python_mcp_bootstrap.vendor",
            "--target",
            str(target),
            "--dest",
            _dest(),
            "--with-starters",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert (target / _dest()).is_file()
    assert (target / "src/example/_vendor/bootstrap.sh").is_file()
    assert (target / "src/example/_vendor/bootstrap.ps1").is_file()

    check_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "python_mcp_bootstrap.vendor",
            "--target",
            str(target),
            "--dest",
            _dest(),
            "--with-starters",
            "--check",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert check_proc.returncode == 0, check_proc.stderr


def test_package_vendor_reads_build_meta_outside_src_and_ignores_consumer_git(
    tmp_path: Path,
) -> None:
    import os
    import shutil
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    src_pkg = repo_root / "src" / "python_mcp_bootstrap"

    # Simulate an installed wheel located inside a consumer's own git repo.
    consumer_repo = tmp_path / "consumer-repo"
    consumer_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(consumer_repo)], check=True)
    subprocess.run(
        ["git", "-C", str(consumer_repo), "config", "user.email", "t@example.com"], check=True
    )
    subprocess.run(["git", "-C", str(consumer_repo), "config", "user.name", "T"], check=True)
    (consumer_repo / "README.md").write_text("consumer\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(consumer_repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(consumer_repo), "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )

    site_pkg = consumer_repo / ".venv" / "lib" / "site-packages" / "python_mcp_bootstrap"
    site_pkg.mkdir(parents=True)
    for name in ("__init__.py", "core.py", "vendor.py", "bootstrap.sh", "bootstrap.ps1"):
        shutil.copyfile(src_pkg / name, site_pkg / name)

    stamped = "a" * 40
    (site_pkg / "_build_meta.json").write_text(
        json.dumps({"commit": stamped}) + "\n", encoding="utf-8", newline="\n"
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = str(site_pkg.parent)

    target = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "python_mcp_bootstrap.vendor",
            "--target",
            str(target),
            "--dest",
            _dest(),
            "--with-starters",
        ],
        cwd=consumer_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    manifest = json.loads((target / _dest()).with_name(MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["commit"] == stamped

    # Invalid or missing _build_meta.json falls back to "unknown" rather than consumer git.
    (site_pkg / "_build_meta.json").write_text(
        json.dumps({"commit": "not-a-sha"}) + "\n", encoding="utf-8", newline="\n"
    )
    target2 = tmp_path / "out-invalid"
    proc2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "python_mcp_bootstrap.vendor",
            "--target",
            str(target2),
            "--dest",
            _dest(),
        ],
        cwd=consumer_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr
    manifest2 = json.loads((target2 / _dest()).with_name(MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest2["commit"] == "unknown"


def test_source_root_falls_back_to_build_meta_when_outside_git(tmp_path: Path) -> None:
    source = _synthetic_source(tmp_path / "sdist-like", version="2.1.0", body="X = 1\n")
    stamped = "b" * 40
    (source / "src" / "python_mcp_bootstrap" / "_build_meta.json").write_text(
        json.dumps({"commit": stamped}) + "\n", encoding="utf-8", newline="\n"
    )
    result = vendor(tmp_path / "consumer", _dest(), source_root=source)
    assert result["data"]["commit"] == stamped


def test_hatch_build_hook_stamps_sdist_and_wheel_and_preserves_existing(tmp_path: Path) -> None:
    pytest.importorskip("hatchling")
    from hatch_build import CustomBuildHook

    # Prepare a git repo with minimal src/python_mcp_bootstrap
    repo = _synthetic_source(tmp_path / "repo")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )
    expected_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    # Editable build is a no-op.
    editable_hook = CustomBuildHook(str(repo), {}, None, None, str(repo), "editable")
    editable_data: dict[str, object] = {}
    editable_hook.initialize("0.4.0", editable_data)
    assert editable_data == {}
    editable_hook.finalize("0.4.0", editable_data, "")

    # sdist build maps to src/python_mcp_bootstrap/_build_meta.json without touching src/.
    sdist_hook = CustomBuildHook(str(repo), {}, None, None, str(repo), "sdist")
    sdist_data: dict[str, object] = {}
    sdist_hook.initialize("0.4.0", sdist_data)
    force_include = sdist_data["force_include"]
    assert isinstance(force_include, dict)
    assert len(force_include) == 1
    src_meta_str, target_rel = next(iter(force_include.items()))
    assert target_rel == "src/python_mcp_bootstrap/_build_meta.json"
    src_meta = Path(src_meta_str)
    assert src_meta.is_file()
    assert json.loads(src_meta.read_text(encoding="utf-8")) == {"commit": expected_sha}
    assert not (repo / "src" / "python_mcp_bootstrap" / "_build_meta.json").exists()
    sdist_hook.finalize("0.4.0", sdist_data, "")
    assert not src_meta.exists()

    # wheel build maps to python_mcp_bootstrap/_build_meta.json.
    wheel_hook = CustomBuildHook(str(repo), {}, None, None, str(repo), "wheel")
    wheel_data: dict[str, object] = {}
    wheel_hook.initialize("0.4.0", wheel_data)
    w_force = wheel_data["force_include"]
    assert isinstance(w_force, dict)
    w_src_str, w_rel = next(iter(w_force.items()))
    assert w_rel == "python_mcp_bootstrap/_build_meta.json"
    assert json.loads(Path(w_src_str).read_text(encoding="utf-8")) == {"commit": expected_sha}
    wheel_hook.finalize("0.4.0", wheel_data, "")
    assert not Path(w_src_str).exists()

    # Pre-existing _build_meta.json (extracted sdist) is preserved without overwriting.
    existing = repo / "src" / "python_mcp_bootstrap" / "_build_meta.json"
    existing.write_text(
        '{"commit": "0123456789abcdef0123456789abcdef01234567"}\n', encoding="utf-8", newline="\n"
    )
    sdist_wheel_hook = CustomBuildHook(str(repo), {}, None, None, str(repo), "wheel")
    sdist_wheel_data: dict[str, object] = {}
    sdist_wheel_hook.initialize("0.4.0", sdist_wheel_data)
    assert sdist_wheel_data == {}
    sdist_wheel_hook.finalize("0.4.0", sdist_wheel_data, "")
    assert "0123456789abcdef0123456789abcdef01234567" in existing.read_text(encoding="utf-8")

    # Non-git directory without _build_meta.json is a no-op.
    non_git = _synthetic_source(tmp_path / "non-git")
    non_git_hook = CustomBuildHook(str(non_git), {}, None, None, str(non_git), "wheel")
    non_git_data: dict[str, object] = {}
    non_git_hook.initialize("0.4.0", non_git_data)
    assert non_git_data == {}
    non_git_hook.finalize("0.4.0", non_git_data, "")

    # Exception during initialize cleans up temporary directory.
    broken_hook = CustomBuildHook(str(repo), {}, None, None, str(repo), "wheel")
    existing.unlink()
    with pytest.raises(TypeError):
        broken_hook.initialize("0.4.0", {"force_include": "not-a-dict"})
    assert broken_hook._temp_dir is None


def test_source_snapshot_plan_unifies_entries_and_validates_collisions(tmp_path: Path) -> None:
    snapshot = SourceSnapshot.load()
    target = tmp_path / "consumer"
    target.mkdir()

    core_plan = snapshot.plan(target, _dest())
    assert core_plan.include_files_map is False
    assert "files" not in core_plan.manifest
    assert len(core_plan.files) == 1
    assert core_plan.files[0].is_core is True
    assert core_plan.files[0].mode is None

    starter_plan = snapshot.plan(target, _dest(), with_starters=True)
    assert starter_plan.include_files_map is True
    assert "files" in starter_plan.manifest
    assert len(starter_plan.files) == 3
    by_name = {entry.path.name: entry for entry in starter_plan.files}
    assert by_name["python_mcp_bootstrap.py"].is_core is True
    assert by_name["bootstrap.sh"].mode == 0o755
    assert by_name["bootstrap.ps1"].mode is None
    assert set(starter_plan.manifest["files"]) == {
        entry.manifest_key for entry in starter_plan.files
    }

    with pytest.raises(ValueError, match="collides"):
        snapshot.plan(target, "bootstrap.sh", with_starters=True)
    with pytest.raises(ValueError, match="manifest"):
        snapshot.plan(target, MANIFEST_NAME, with_starters=True)
    with pytest.raises(ValueError, match="inside target"):
        snapshot.plan(target, ".")


def test_vendor_rejects_starter_file_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside.sh"
    outside.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    target = tmp_path / "consumer"
    target.mkdir()
    try:
        (target / "bootstrap.sh").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable on this platform")

    with pytest.raises(ValueError, match="inside target"):
        vendor(target, "_vendor/python_mcp_bootstrap.py", starters_dir=".")


def test_git_commit_rejects_non_hex_sha_and_starter_sync_is_not_in_vendor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        pkg_vendor.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="not-a-valid-sha\n"),
    )
    assert pkg_vendor.git_commit(tmp_path) == "unknown"
    assert not hasattr(pkg_vendor, "check_uv_manifest_sync")
    assert not hasattr(vendor_shim, "check_uv_manifest_sync")
