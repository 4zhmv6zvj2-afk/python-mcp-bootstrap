"""Vendor tooling tests."""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from scripts.vendor import MANIFEST_NAME, main, sha256, vendor

from python_mcp_bootstrap import __version__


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
