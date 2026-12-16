"""Vendor tooling tests."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import vendor as vendor_shim
from scripts.vendor import MANIFEST_NAME, SourceSnapshot, main, sha256, vendor

from python_mcp_bootstrap import __version__
from python_mcp_bootstrap import vendor as pkg_vendor

_DEST = "src/example/_vendor/python_mcp_bootstrap.py"


def _synthetic_source(root: Path, *, version: str = "1.2.3", body: str = "PIN = '3.15'\n") -> Path:
    pkg = root / "src" / "python_mcp_bootstrap"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8", newline="\n")
    (pkg / "core.py").write_bytes(body.encode("utf-8"))
    return root


def _init_git(repo: Path) -> str:
    for cmd in (
        ["init", "-q", str(repo)],
        ["-C", str(repo), "config", "user.email", "t@e.com"],
        ["-C", str(repo), "config", "user.name", "T"],
        ["-C", str(repo), "add", "."],
        ["-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
    ):
        subprocess.run(["git", *cmd], check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _vcli(
    *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "python_mcp_bootstrap.vendor", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_vendor_writes_idempotently_and_tracks_git_commit(tmp_path: Path) -> None:
    first, second = vendor(tmp_path / "repo", _DEST), vendor(tmp_path / "repo", _DEST)
    assert (first["ok"], first["changed"], second["changed"]) == (True, True, False)
    dest = tmp_path / "repo" / _DEST
    man = json.loads(dest.with_name(MANIFEST_NAME).read_text(encoding="utf-8"))
    exp = ("python-mcp-bootstrap", __version__, dest.name, sha256(dest), f"v{__version__}")
    assert (man["name"], man["version"], man["file"], man["sha256"], man["tag"]) == exp
    assert man["source"].startswith("https://github.com/")

    src = _synthetic_source(tmp_path / "src-repo", version="2.0.0", body="VALUE = 1\n")
    tgt = tmp_path / "consumer"
    out = vendor(tgt, _DEST, source_root=src)
    d = out["data"]
    assert (d["version"], d["commit"], d["sha256"]) == (
        "2.0.0",
        "unknown",
        hashlib.sha256(b"VALUE = 1\n").hexdigest(),
    )
    assert vendor(tgt, _DEST, check=True, source_root=src)["ok"]

    sha = _init_git(src)
    assert vendor(tgt, _DEST, source_root=src)["data"]["commit"] == sha
    assert vendor(tgt, _DEST, check=True, source_root=src)["ok"]
    (src / "src" / "python_mcp_bootstrap" / "__init__.py").write_text(
        "", encoding="utf-8", newline="\n"
    )
    with pytest.raises(RuntimeError, match="no __version__"):
        vendor(tmp_path / "bad", _DEST, source_root=src)


def test_vendor_check_detects_drift_and_corruption(tmp_path: Path) -> None:
    cases = (
        ("edit_core", "differs"),
        ("edit_ver", "version"),
        ("unlink_core", "missing vendored file"),
        ("unlink_man", "missing manifest"),
        ("bad_json", "unreadable manifest"),
        ("non_obj", "manifest is not a JSON object"),
    )
    for mut, frag in cases:
        proj = tmp_path / mut
        vendor(proj, _DEST)
        assert vendor(proj, _DEST, check=True)["ok"]
        dest = proj / _DEST
        mp = dest.with_name(MANIFEST_NAME)
        if mut == "edit_core":
            dest.write_text(
                dest.read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8", newline="\n"
            )
        elif mut == "edit_ver":
            m = json.loads(mp.read_text(encoding="utf-8"))
            m["version"] = "9.9.9"
            mp.write_text(json.dumps(m), encoding="utf-8", newline="\n")
        elif mut == "unlink_core":
            dest.unlink()
        elif mut == "unlink_man":
            mp.unlink()
        else:
            mp.write_text("not json" if mut == "bad_json" else "[]", encoding="utf-8", newline="\n")
        res = vendor(proj, _DEST, check=True)
        assert not res["ok"] and any(frag in e for e in res["errors"])


def test_vendor_path_validation_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for bad, match in (
        ("   ", "empty"),
        ("../outside.py", "inside"),
        (str(tmp_path / "abs.py"), "inside target"),
        (MANIFEST_NAME, "manifest"),
    ):
        with pytest.raises(ValueError, match=match):
            vendor(tmp_path, bad)
    (ft := tmp_path / "file").write_text("x", encoding="utf-8", newline="\n")
    with pytest.raises(NotADirectoryError):
        vendor(ft, _DEST)
    for kw, match in (
        ({"starters_dir": "../escape"}, "inside target"),
        ({"starters_dir": "  "}, "empty"),
    ):
        with pytest.raises(ValueError, match=match):
            vendor(tmp_path, _DEST, **kw)
    with pytest.raises(FileNotFoundError, match=r"bootstrap\.sh"):
        no_st = _synthetic_source(tmp_path / "no-starters")
        vendor(tmp_path / "cons", _DEST, source_root=no_st, with_starters=True)

    for argv, exp_rc, stream, needle in (
        (["--dest", "../outside.py"], 2, "err", "vendor:"),
        (["--dest", _DEST, "--json"], 0, "out", '"ok": true'),
        (["--dest", _DEST], 0, "out", "vendored:"),
        (["--dest", _DEST, "--check"], 0, "out", "verified:"),
    ):
        assert main(["--target", str(tmp_path), *argv]) == exp_rc
        assert needle in getattr(capsys.readouterr(), stream)
    (tgt := tmp_path / _DEST).write_text(
        tgt.read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8", newline="\n"
    )
    assert main(["--target", str(tmp_path), "--dest", _DEST, "--check"]) == 1
    assert "vendor:" in capsys.readouterr().err


def test_vendor_tests_avoid_platform_dependent_write_text_newlines() -> None:
    """Byte-exact vendor fixtures must use write_bytes() or explicit newline=."""
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    off = [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "write_text"
        and not any(k.arg == "newline" for k in n.keywords)
    ]
    assert off == [], f"write_text() without newline= on lines {off}"


def test_vendor_with_starters_plan_and_symlinks(tmp_path: Path) -> None:
    t_same, sd = tmp_path / "same", "_vendor/python_mcp_bootstrap.py"
    assert vendor(t_same, _DEST, with_starters=True)["ok"]
    assert vendor(t_same, _DEST, with_starters=True, check=True)["ok"]
    assert all(
        (t_same / f"src/example/_vendor/{s}").is_file() for s in ("bootstrap.sh", "bootstrap.ps1")
    )

    t_root = tmp_path / "root-starters"
    assert vendor(t_root, sd, starters_dir=".")["ok"]
    man = json.loads((t_root / "_vendor/VENDOR.json").read_text(encoding="utf-8"))
    assert man["files"][sd] == sha256(t_root / sd)
    assert man["files"]["bootstrap.sh"] == sha256(t_root / "bootstrap.sh")
    assert man["files"]["bootstrap.ps1"] == sha256(t_root / "bootstrap.ps1")
    assert vendor(t_root, sd, starters_dir=".", check=True)["ok"]

    (t_root / "bootstrap.sh").write_text(
        "#!/bin/sh\necho tampered\n", encoding="utf-8", newline="\n"
    )
    errs = vendor(t_root, sd, starters_dir=".", check=True)["errors"]
    assert any("bootstrap.sh" in e for e in errs)
    (t_root / "bootstrap.ps1").unlink()
    errs2 = vendor(t_root, sd, starters_dir=".", check=True)["errors"]
    assert any("missing vendored file" in e for e in errs2)

    snap = SourceSnapshot.load()
    (pdir := tmp_path / "plan").mkdir()
    cp, sp = snap.plan(pdir, _DEST), snap.plan(pdir, _DEST, with_starters=True)
    by_n = {e.path.name: e for e in sp.files}
    assert not cp.include_files_map and "files" not in cp.manifest and len(cp.files) == 1
    assert (
        sp.include_files_map
        and by_n["bootstrap.sh"].mode == 0o755
        and by_n["bootstrap.ps1"].mode is None
    )
    for dest, ws, match in (
        ("bootstrap.sh", True, "collides"),
        (MANIFEST_NAME, True, "manifest"),
        (".", False, "inside target"),
    ):
        with pytest.raises(ValueError, match=match):
            snap.plan(pdir, dest, with_starters=ws)

    (out_d := tmp_path / "outside").mkdir()
    (out_sh := tmp_path / "outside.sh").write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    (cons := tmp_path / "cons").mkdir()
    try:
        (cons / "escape").symlink_to(out_d, target_is_directory=True)
        (cons / "bootstrap.sh").symlink_to(out_sh)
    except OSError:
        pytest.skip("symlinks unavailable")
    for kw in (
        {"dest": "escape/python_mcp_bootstrap.py"},
        {"dest": _DEST, "starters_dir": "escape"},
        {"dest": sd, "starters_dir": "."},
    ):
        with pytest.raises(ValueError, match="inside target"):
            vendor(cons, **kw)  # type: ignore[arg-type]


def test_package_vendor_cli_and_build_meta_isolation(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    src_pkg, env = (
        repo / "src" / "python_mcp_bootstrap",
        {**os.environ, "PYTHONPATH": str(repo / "src")},
    )
    target = tmp_path / "consumer"
    assert (
        _vcli("--target", str(target), "--dest", _DEST, "--with-starters", env=env).returncode == 0
    )
    assert (
        _vcli(
            "--target", str(target), "--dest", _DEST, "--with-starters", "--check", env=env
        ).returncode
        == 0
    )

    (crepo := tmp_path / "consumer-repo").mkdir()
    (crepo / "README.md").write_text("consumer\n", encoding="utf-8", newline="\n")
    _init_git(crepo)
    (spkg := crepo / ".venv" / "lib" / "site-packages" / "python_mcp_bootstrap").mkdir(parents=True)
    for name in ("__init__.py", "core.py", "vendor.py", "bootstrap.sh", "bootstrap.ps1"):
        shutil.copyfile(src_pkg / name, spkg / name)
    senv = {**os.environ, "PYTHONPATH": str(spkg.parent)}
    for raw_meta, exp_c, oname in (
        ({"commit": "a" * 40}, "a" * 40, "o1"),
        ({"commit": "bad"}, "unknown", "o2"),
    ):
        (spkg / "_build_meta.json").write_text(
            json.dumps(raw_meta) + "\n", encoding="utf-8", newline="\n"
        )
        out = tmp_path / oname
        assert (
            _vcli(
                "--target", str(out), "--dest", _DEST, "--with-starters", cwd=crepo, env=senv
            ).returncode
            == 0
        )
        assert (
            json.loads((out / _DEST).with_name(MANIFEST_NAME).read_text(encoding="utf-8"))["commit"]
            == exp_c
        )

    sdist = _synthetic_source(tmp_path / "sdist-like", version="2.1.0", body="X = 1\n")
    (sdist / "src" / "python_mcp_bootstrap" / "_build_meta.json").write_text(
        json.dumps({"commit": "b" * 40}) + "\n", encoding="utf-8", newline="\n"
    )
    assert vendor(tmp_path / "c2", _DEST, source_root=sdist)["data"]["commit"] == "b" * 40


def test_hatch_build_hook_and_vendor_sanity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pytest.importorskip("hatchling")
    from hatch_build import CustomBuildHook

    repo = _synthetic_source(tmp_path / "repo")
    sha = _init_git(repo)
    for tgt, exp_rel in (
        ("editable", None),
        ("sdist", "src/python_mcp_bootstrap/_build_meta.json"),
        ("wheel", "python_mcp_bootstrap/_build_meta.json"),
    ):
        hook = CustomBuildHook(str(repo), {}, None, None, str(repo), tgt)
        data: dict[str, object] = {}
        hook.initialize("0.4.0", data)
        if exp_rel is None:
            assert data == {}
        else:
            fi = data["force_include"]
            assert isinstance(fi, dict) and len(fi) == 1
            src_m, rel = next(iter(fi.items()))
            assert rel == exp_rel and json.loads(Path(src_m).read_text(encoding="utf-8")) == {
                "commit": sha
            }
            assert not (repo / "src" / "python_mcp_bootstrap" / "_build_meta.json").exists()
        hook.finalize("0.4.0", data, "")
        if exp_rel is not None:
            assert not Path(src_m).exists()

    (ex := repo / "src" / "python_mcp_bootstrap" / "_build_meta.json").write_text(
        '{"commit": "0123456789abcdef0123456789abcdef01234567"}\n', encoding="utf-8", newline="\n"
    )
    for rd in (repo, _synthetic_source(tmp_path / "non-git")):
        h = CustomBuildHook(str(rd), {}, None, None, str(rd), "wheel")
        d: dict[str, object] = {}
        h.initialize("0.4.0", d)
        assert d == {}
        h.finalize("0.4.0", d, "")

    broken = CustomBuildHook(str(repo), {}, None, None, str(repo), "wheel")
    ex.unlink()
    with pytest.raises(TypeError):
        broken.initialize("0.4.0", {"force_include": "not-a-dict"})
    assert broken._temp_dir is None

    monkeypatch.setattr(
        pkg_vendor.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="not-a-sha\n"),
    )
    assert pkg_vendor.git_commit(tmp_path) == "unknown"
    assert not hasattr(pkg_vendor, "check_uv_manifest_sync") and not hasattr(
        vendor_shim, "check_uv_manifest_sync"
    )
