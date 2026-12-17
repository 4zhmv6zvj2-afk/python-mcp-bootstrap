"""Tests for zero-Python starter scripts (bootstrap.sh and bootstrap.ps1) and manifest sync."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from scripts.release_check import LOCAL_PATTERNS, check_uv_manifest_sync

from python_mcp_bootstrap import core

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "src" / "python_mcp_bootstrap"
BOOTSTRAP_SH = PKG_DIR / "bootstrap.sh"
BOOTSTRAP_PS1 = PKG_DIR / "bootstrap.ps1"
_SYSTEM_TOOLS = str.split(
    "awk chmod cp dirname find gunzip gzip head mkdir mktemp mv openssl "
    "readlink rm sed sh sha256sum shasum tar tr uname wc"
)


def _tool_bin(tmp_path: Path) -> Path:
    tb = tmp_path / "tool-bin"
    tb.mkdir(parents=True, exist_ok=True)
    for name in _SYSTEM_TOOLS:
        if (resolved := shutil.which(name)) and not (link := tb / name).exists():
            link.symlink_to(resolved)
    return tb


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        path.unlink()
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def _make_tar_gz(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in entries:
            info = tarfile.TarInfo(name=name)
            info.type, info.mode, info.size = tarfile.REGTYPE, 0o755, len(content)
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _sh_setup(tmp_path: Path, name: str = "proj") -> tuple[Path, Path, Path]:
    proj = tmp_path / name
    proj.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(BOOTSTRAP_SH, dest := proj / "bootstrap.sh")
    dest.chmod(0o755)
    return proj, dest, _tool_bin(tmp_path)


def _patch_sh_tar(script: Path, tb: Path, tar_path: Path, raw: bytes) -> None:
    txt = script.read_text(encoding="utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    script.write_text(
        txt.replace(_sh_var(txt, "UV_SHA256_LINUX_X86_64"), sha), encoding="utf-8", newline="\n"
    )
    tar_path.write_bytes(raw)
    _write_exec(
        tb / "curl",
        f'#!/bin/sh\nout=\'\'\nwhile [ $# -gt 0 ]; do\n  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n  shift\ndone\ncp \'{tar_path}\' "$out"\n',
    )


def _run_sh(
    script: Path, args: list[str], tb: Path, home: Path, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = {"PATH": str(tb), "HOME": str(home), "TMPDIR": str(script.parent), **extra}
    return subprocess.run(
        ["/bin/sh", str(script), *args],
        cwd=str(script.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _sh_var(text: str, name: str) -> str:
    m = re.search(rf'^{re.escape(name)}="([^"]*)"', text, re.M)
    assert m is not None, f"missing {name} in bootstrap.sh"
    return m.group(1)


def test_uv_manifest_sync_and_script_hygiene(tmp_path: Path) -> None:
    assert check_uv_manifest_sync(ROOT) == []
    pkg = tmp_path / "src" / "python_mcp_bootstrap"
    pkg.mkdir(parents=True)
    for src in (PKG_DIR / "core.py", BOOTSTRAP_SH, BOOTSTRAP_PS1):
        shutil.copyfile(src, pkg / src.name)
    (scripts_dir := tmp_path / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts" / "uv-manifest.json", scripts_dir / "uv-manifest.json")
    sh_t = (pkg / "bootstrap.sh").read_text(encoding="utf-8")
    (pkg / "bootstrap.sh").write_text(
        sh_t.replace(_sh_var(sh_t, "UV_VERSION"), "0.99.0"), encoding="utf-8", newline="\n"
    )
    assert any("UV_VERSION" in e for e in check_uv_manifest_sync(tmp_path))

    for p in (BOOTSTRAP_SH, BOOTSTRAP_PS1):
        low = p.read_bytes().decode("ascii").lower()
        assert all(b not in low for b in ("| sh", "| bash", "irm ", "invoke-expression"))
        assert all(pat.lower() not in low for pat in LOCAL_PATTERNS)


def test_bootstrap_ps1_structural_and_security_contract() -> None:
    text = BOOTSTRAP_PS1.read_text(encoding="ascii")
    needles = [
        *str.split(
            "Scripts python.exe .uv-bin uv.exe LOCALAPPDATA UV_BIN_DIR UV_PYTHON_INSTALL_DIR "
            "UV_PYTHON_DOWNLOADS UV_PYTHON_PREFERENCE UV_NO_PROGRESS Redact-Text 2000 python_flag_missing"
        ),
        r"Microsoft\WinGet\Links\uv.exe",
        'Get-Command "uv" -All -CommandType Application',
        "Get-FileHash -Algorithm SHA256",
        "Invoke-WebRequest -UseBasicParsing",
        r"([A-Za-z][A-Za-z0-9+.-]*://)\S*@",
        '"--"',
        r"powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python",
        "Invoke-NativeCapture $GoodUv",
        '$UV_INSTALL_TIP = "uv is not installed. Install it from the official instructions, then re-run with --install-python: https://docs.astral.sh/uv/getting-started/installation/"',
        'Emit-ErrorReport "needs_uv" "unsupported Windows architecture for pinned uv download" $UV_INSTALL_TIP; exit 4',
    ]
    assert all(n in text for n in needles) and r"*\microsoft\windowsapps\*" in text.lower()
    assert 'next          = ".\\bootstrap.ps1 --install-python"' not in text
    assert "& $GoodUv python install $PIN 2>&1" not in text
    assert all(
        b not in text and b not in text.lower()
        for b in ("Test-WindowsStoreStub", "windowsapps\\python", 'Get-Command "py"')
    )

    hm = re.search(r"function Invoke-PythonHandoff\b.*?\r?\n\}\r?\n", text, re.S)
    assert hm is not None
    uv_idx = text.index("& $GoodUv run --no-project --python $PIN $EntrypointPath @RawArgs")
    common = [
        "$prevStarter = $env:MCP_BOOTSTRAP_STARTER",
        "$prevUv = $env:MCP_BOOTSTRAP_UV",
        '$env:MCP_BOOTSTRAP_STARTER = "ps1"',
        "$env:MCP_BOOTSTRAP_STARTER = $prevStarter",
        "$env:MCP_BOOTSTRAP_UV = $prevUv",
        "$handoffExit = $LASTEXITCODE",
        "exit $handoffExit",
        '$ErrorActionPreference = "Continue"',
        "$PSNativeCommandUseErrorActionPreference = $false",
        "$PSNativeCommandUseErrorActionPreference = $prevNative",
        "$global:LASTEXITCODE = 1",
    ]
    for blk, uv_v in ((hm.group(0), "$ResolvedUv"), (text[uv_idx - 350 :], "$GoodUv")):
        assert all(s in blk for s in (*common, f"$env:MCP_BOOTSTRAP_UV = {uv_v}"))
        assert blk.index("finally") < blk.index("$env:MCP_BOOTSTRAP_STARTER = $prevStarter")
        assert blk.index("finally") < blk.index("$env:MCP_BOOTSTRAP_UV = $prevUv")
        assert blk.index("Pop-Location") < blk.index("exit $handoffExit")

    nm = re.search(r"function Invoke-NativeCapture\b.*?\r?\n\}\r?\n", text, re.S)
    assert nm is not None and all(
        s in nm.group(0) for s in (*common[7:], "finally", "$ErrorActionPreference = $prevEap")
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_syntax_cold_consent_double_dash_and_old_venv(tmp_path: Path) -> None:
    assert subprocess.run(["/bin/sh", "-n", str(BOOTSTRAP_SH)], check=False).returncode == 0
    if sc := shutil.which("shellcheck"):
        lint = subprocess.run([sc, str(BOOTSTRAP_SH)], capture_output=True, text=True, check=False)
        assert lint.returncode == 0, lint.stdout + lint.stderr

    proj, script, tb = _sh_setup(tmp_path)
    curl_log, py_log = tmp_path / "curl.log", tmp_path / "py.log"
    _write_exec(tb / "curl", f"#!/bin/sh\necho called >> '{curl_log}'\nexit 1\n")
    _write_exec(tb / "python3", f"#!/bin/sh\necho called >> '{py_log}'\necho '3.15.2'\n")

    for args in ([], ["--", "--install-python"]):
        res = _run_sh(script, args, tb, tmp_path / "home")
        rep = json.loads(res.stdout)
        assert (res.returncode, rep["ok"], rep["reason"], rep["found"]) == (
            3,
            False,
            "python_missing",
            None,
        )
        assert rep["needs_consent"] is True and rep["required"] == ">=3.12"
        assert rep["pin"] == core.PIN and rep["next"] == "./bootstrap.sh --install-python"
    assert not curl_log.exists() and not py_log.exists()

    for bad in (["--python"], ["--python="], ["--python", "--install-python"], ["--python=-bad"]):
        r = _run_sh(script, bad, tb, tmp_path / "home")
        assert r.returncode == 2 and json.loads(r.stdout)["reason"] == "python_flag_missing"
    assert not curl_log.exists()

    _write_exec(proj / ".venv" / "bin" / "python", "#!/bin/sh\necho '3.9.6'\n")
    r_old = _run_sh(script, [], tb, tmp_path / "home")
    ro = json.loads(r_old.stdout)
    assert r_old.returncode == 3 and ro["reason"] == "python_too_old" and ro["found"] == "3.9.6"


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_warm_venv_handoff_and_install_python_repair(tmp_path: Path) -> None:
    proj, script, tb = _sh_setup(tmp_path)
    curl_log = tmp_path / "curl.log"
    _write_exec(tb / "curl", f"#!/bin/sh\necho called >> '{curl_log}'\nexit 1\n")
    _write_exec(
        proj / ".venv" / "bin" / "python",
        '#!/bin/sh\nif [ "$1" = "-c" ]; then echo \'3.15.2\'; exit 0; fi\n'
        'printf \'STARTER=%s\\nUV=%s\\nENTRY=%s\\n\' "${MCP_BOOTSTRAP_STARTER:-}" "${MCP_BOOTSTRAP_UV:-}" "$1"\n'
        'shift\nfor a in "$@"; do printf \'ARG=%s\\n\' "$a"; done\n',
    )
    res = _run_sh(
        script, ["--attach-antigravity", "--no-reviewer", "arg with spaces"], tb, tmp_path / "home"
    )
    assert res.returncode == 0 and not curl_log.exists()
    exp_lines = [
        "STARTER=sh",
        "UV=",
        f"ENTRY={proj / 'first_run.py'}",
        "ARG=--attach-antigravity",
        "ARG=--no-reviewer",
        "ARG=arg with spaces",
    ]
    assert res.stdout.splitlines() == exp_lines

    (tw := tmp_path / "tmpwork").mkdir()
    for extra in ({"MCP_BOOTSTRAP_NO_UV_DOWNLOAD": "1", "TMPDIR": str(tw)}, {"TMPDIR": str(tw)}):
        _write_exec(tb / "curl", "#!/bin/sh\nexit 22\n")
        r = _run_sh(script, ["--install-python"], tb, tmp_path / "home", **extra)
        assert (
            r.returncode == 0
            and r.stdout.splitlines()[:2] == ["STARTER=sh", "UV="]
            and list(tw.iterdir()) == []
        )

    good_uv = _write_exec(tb / "uv", "#!/bin/sh\necho 'uv 0.13.7'\n")
    r_uv = _run_sh(script, ["--install-python"], tb, tmp_path / "home", TMPDIR=str(tw))
    assert r_uv.returncode == 0 and r_uv.stdout.splitlines()[:2] == ["STARTER=sh", f"UV={good_uv}"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_explicit_python_and_no_uv_download_and_musl(tmp_path: Path) -> None:
    proj, script, tb = _sh_setup(tmp_path)
    good_py = _write_exec(
        tmp_path / "custom_py",
        '#!/bin/sh\nif [ "$1" = "-c" ]; then echo \'3.14.2\'; exit 0; fi\nprintf \'STARTER=%s\\n\' "${MCP_BOOTSTRAP_STARTER:-}"\nfor a in "$@"; do printf \'ARG=%s\\n\' "$a"; done\n',
    )
    r_ok = _run_sh(script, ["--python", str(good_py), "--extra-flag"], tb, tmp_path / "home")
    lines = r_ok.stdout.splitlines()
    assert r_ok.returncode == 0 and lines[0] == "STARTER=sh"
    assert f"ARG={proj / 'first_run.py'}" in lines and "ARG=--extra-flag" in lines

    r_miss = _run_sh(script, ["--python", str(tmp_path / "does-not-exist")], tb, tmp_path / "home")
    rep = json.loads(r_miss.stdout)
    assert (r_miss.returncode, rep["reason"], rep["found"], rep["override"]) == (
        3,
        "python_too_old",
        None,
        True,
    )

    r_nouv = _run_sh(
        script, ["--install-python"], tb, tmp_path / "home", MCP_BOOTSTRAP_NO_UV_DOWNLOAD="1"
    )
    assert r_nouv.returncode == 4 and "docs.astral.sh" in json.loads(r_nouv.stdout)["tip"]

    for arch in ("x86_64", "aarch64"):
        pm, sm, tbm = _sh_setup(tmp_path, f"musl-{arch}")
        _write_exec(
            tbm / "uname", f'#!/bin/sh\nif [ "$1" = "-s" ]; then echo Linux; else echo {arch}; fi\n'
        )
        _write_exec(tbm / "ldd", '#!/bin/sh\necho "musl libc (x86_64)" >&2\nexit 1\n')
        _write_exec(tbm / "curl", "#!/bin/sh\necho unexpected-curl >&2\nexit 99\n")
        rm = _run_sh(sm, ["--install-python"], tbm, tmp_path / "home")
        assert rm.returncode == 4 and json.loads(rm.stdout)["tip"] == core.UV_INSTALL
        assert not (pm / ".uv-bin" / "uv").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_rejects_hash_mismatch_traversal_symlink_network_and_bad_arch(
    tmp_path: Path,
) -> None:
    tb = _tool_bin(tmp_path)
    _write_exec(
        tb / "uname", '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Linux; else echo x86_64; fi\n'
    )

    pm, sm, _ = _sh_setup(tmp_path, "mismatch")
    (bad_tar := tmp_path / "bad.tar.gz").write_bytes(
        _make_tar_gz([("uv-x86_64-unknown-linux-gnu/uv", b"tampered")])
    )
    _write_exec(
        tb / "curl",
        f'#!/bin/sh\nout=\'\'\nwhile [ $# -gt 0 ]; do\n  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n  shift\ndone\ncp \'{bad_tar}\' "$out"\n',
    )
    rm = _run_sh(sm, ["--install-python"], tb, tmp_path / "home")
    assert rm.returncode == 5 and "SHA-256 mismatch" in json.loads(rm.stdout)["detail"]
    assert not (pm / ".uv-bin" / "uv").exists()

    sym_buf = io.BytesIO()
    with tarfile.open(fileobj=sym_buf, mode="w:gz") as tar:
        sym = tarfile.TarInfo(name="uv-dir/uv")
        sym.type, sym.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(sym)
    trav_raw = _make_tar_gz([("../evil", b"pwn"), ("uv-dir/uv", b"#!/bin/sh\n")])
    for label, raw, needle, check_p in (
        ("trav", trav_raw, "unsafe path", lambda p: not (p / "evil").exists()),
        ("sym", sym_buf.getvalue(), "unsafe", lambda p: not (p / ".uv-bin" / "uv").exists()),
    ):
        px, sx, _ = _sh_setup(tmp_path, label)
        _patch_sh_tar(sx, tb, tmp_path / f"{label}.tar.gz", raw)
        rx = _run_sh(sx, ["--install-python"], tb, tmp_path / "home")
        assert rx.returncode == 5 and needle in json.loads(rx.stdout)["detail"] and check_p(px)

    _write_exec(tb / "curl", "#!/bin/sh\nexit 22\n")
    assert _run_sh(sm, ["--install-python"], tb, tmp_path / "home").returncode == 5
    _write_exec(
        tb / "uname", '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Plan9; else echo mips; fi\n'
    )
    ra = _run_sh(sm, ["--install-python"], tb, tmp_path / "home")
    ra_payload = json.loads(ra.stdout)
    assert (
        ra.returncode == 4
        and ra_payload["reason"] == "needs_uv"
        and "unsupported" in ra_payload["detail"]
        and "https://docs.astral.sh/uv/getting-started/installation/" in ra_payload["tip"]
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_full_provision_reuse_propagation_and_redaction(tmp_path: Path) -> None:
    proj, script, tb = _sh_setup(tmp_path)
    (tw := tmp_path / "tmpwork").mkdir()
    _write_exec(
        tb / "uname", '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Linux; else echo x86_64; fi\n'
    )
    uv_log = tmp_path / "uv_calls.log"
    fake_uv = (
        f'#!/bin/sh\nprintf \'CMD=%s\\nENV=%s|%s|%s|%s\\n\' "$*" "${{UV_PYTHON_INSTALL_DIR:-}}" "${{UV_PYTHON_DOWNLOADS:-}}" "${{UV_PYTHON_PREFERENCE:-}}" "${{UV_NO_PROGRESS:-}}" >> \'{uv_log}\'\n'
        'if [ "$1" = "--version" ]; then echo \'uv 0.13.7\'; exit 0; fi\nif [ "$1" = "python" ] && [ "$2" = "install" ]; then exit 0; fi\n'
        'if [ "$1" = "run" ]; then printf \'RUN_STARTER=%s\\nRUN_UV=%s\\nRUN_OK:%s\\n\' "${MCP_BOOTSTRAP_STARTER:-}" "${MCP_BOOTSTRAP_UV:-}" "$*"; exit 0; fi\nexit 2\n'
    ).encode()
    _patch_sh_tar(
        script,
        tb,
        tmp_path / "uv.tar.gz",
        _make_tar_gz([("uv-x86_64-unknown-linux-gnu/uv", fake_uv)]),
    )
    _write_exec(tb / "uv", "#!/bin/sh\necho 'uv 0.11.27'\n")
    res = _run_sh(
        script,
        ["--install-python", "--attach-antigravity", "--no-reviewer"],
        tb,
        tmp_path / "home",
        TMPDIR=str(tw),
    )
    assert res.returncode == 0 and (proj / ".uv-bin" / "uv").is_file() and list(tw.iterdir()) == []
    exp_cmd = f"RUN_OK:run --no-project --python 3.15 {proj / 'first_run.py'} --install-python --attach-antigravity --no-reviewer"
    assert (
        exp_cmd in res.stdout
        and "RUN_STARTER=sh" in res.stdout
        and f"RUN_UV={proj / '.uv-bin' / 'uv'}" in res.stdout
    )
    logged = uv_log.read_text(encoding="utf-8")
    assert (
        "CMD=python install 3.15" in logged
        and f"ENV={proj / '.uv-python'}|automatic|only-managed|1" in logged
    )

    _write_exec(tb / "curl", "#!/bin/sh\necho unexpected-curl >&2\nexit 99\n")
    r2 = _run_sh(
        script, ["--install-python", "--attach-antigravity"], tb, tmp_path / "home", TMPDIR=str(tw)
    )
    assert (
        r2.returncode == 0
        and "RUN_OK:run --no-project --python 3.15" in r2.stdout
        and "RUN_STARTER=sh" in r2.stdout
    )

    pp, sp, tbp = _sh_setup(tmp_path, "prop")
    shutil.copyfile(PKG_DIR / "core.py", pp / "core_copy.py")
    (pp / "first_run.py").write_text(
        "import sys\nfrom pathlib import Path\nfrom core_copy import BootstrapSpec, bootstrap\nraise SystemExit(bootstrap(sys.argv[1:], Path(__file__).resolve().parent, BootstrapSpec(app='s', verify_import='missing_pkg_xyz', package_main=lambda _: 0)))\n",
        encoding="utf-8",
        newline="\n",
    )
    _write_exec(pp / ".venv" / "bin" / "python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    rp = _run_sh(sp, [], tbp, tmp_path / "home", MCP_BOOTSTRAP_STARTER="ps1")
    rpj = json.loads(rp.stdout)
    assert (rp.returncode, rpj["reason"], rpj["next"]) == (
        6,
        "needs_install",
        "./bootstrap.sh --install-python",
    )

    _pr, sr, tbr = _sh_setup(tmp_path, "redact")
    lines = [
        f"HEAD_TRUNCATED_MARKER {'x' * 2400}",
        "https://user:p@ssword@proxy.example:8443 https://u2:second_pw@b.example",
        "Authorization: Bearer tok_supersecret_99",
        "Proxy-Authorization: Basic proxy_secret_val",
        '{"Cookie": "session=sess_secret"}',
        "Set-Cookie: sid=cookie_secret_val; HttpOnly",
        '{"Authorization": "Basic dXNlcjpwYXNz"}',
        '{\\"Authorization\\": \\"Basic ZGVmYXVsdA==\\"}',
        "Bearer standalone_bearer_tok_1234",
        "TAIL_KEPT_MARKER",
    ]
    echo_blk = "\n".join(f"  printf '%s\\n' '{ln}' >&2" for ln in lines)
    _write_exec(
        tbr / "uv",
        f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo \'uv 0.13.7\'; exit 0; fi\nif [ "$1" = "python" ] && [ "$2" = "install" ]; then\n{echo_blk}\n  exit 1\nfi\nexit 2\n',
    )
    rr = _run_sh(sr, ["--install-python"], tbr, tmp_path / "home")
    det = json.loads(rr.stdout)["detail"]
    assert (
        rr.returncode == 5
        and len(det) == 2000
        and "HEAD_TRUNCATED_MARKER" not in det
        and "TAIL_KEPT_MARKER" in det
    )
    secrets = str.split(
        "p@ssword second_pw tok_supersecret_99 proxy_secret_val sess_secret "
        "cookie_secret_val dXNlcjpwYXNz ZGVmYXVsdA== standalone_bearer_tok_1234"
    )
    assert (
        all(s not in det for s in secrets)
        and "https://***@proxy.example:8443 https://***@b.example" in det
        and "***" in det
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_parse_version_and_path_uv_dedup(tmp_path: Path) -> None:
    _proj, script, tb = _sh_setup(tmp_path)
    py_stub = tmp_path / "fake_python"
    for raw, rc, found in (
        ("  Python 3.15.2\r\n", 0, None),
        ("3.12\r\n", 0, None),
        ("3.15.2.post1", 0, None),
        ("3.15.2+local", 0, None),
        ("3.15.0rc1", 3, None),
        ("3.15.0a1", 3, None),
        ("3.15.0dev0", 3, None),
        ("3.15.", 3, None),
        ("3.10.9", 3, "3.10.9"),
    ):
        hdr = b'#!/bin/sh\nif [ "$1" = "-c" ]; then printf \'%s\' \''
        py_stub.write_bytes(hdr + raw.encode("ascii") + b"'; exit 0; fi\nexit 0\n")
        py_stub.chmod(0o755)
        r = _run_sh(script, ["--python", str(py_stub)], tb, tmp_path / "home")
        assert r.returncode == rc and (rc != 3 or json.loads(r.stdout)["found"] == found)

    uv_log, good_d = tmp_path / "uv.log", tmp_path / "good_uv"
    _write_exec(
        tb / "uv",
        f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo old >> \'{uv_log}\'; echo "uv 0.11.27"; exit 0; fi\nexit 1\n',
    )
    _write_exec(
        good_d / "uv",
        f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo good >> \'{uv_log}\'; echo "uv 0.13.7"; exit 0; fi\nif [ "$1" = "python" ]; then exit 0; fi\nif [ "$1" = "run" ]; then echo FOUND_ALL_PATH_UV; exit 0; fi\nexit 1\n',
    )
    r_dup = _run_sh(
        script,
        ["--install-python"],
        tb,
        tmp_path / "home",
        PATH=os.pathsep.join([str(tb), str(tb), str(good_d)]),
        MCP_BOOTSTRAP_NO_UV_DOWNLOAD="1",
    )
    assert r_dup.returncode == 0 and "FOUND_ALL_PATH_UV" in r_dup.stdout
    assert uv_log.read_text(encoding="utf-8").splitlines() == ["old", "good"]


def _find_powershell() -> str | None:
    return (
        (shutil.which("powershell") or shutil.which("pwsh"))
        if os.name == "nt"
        else (shutil.which("pwsh") or shutil.which("powershell"))
    )


def _run_win_ps(
    script: Path, args: list[str], tb: Path | str, home: Path, la: Path, **extra: str
) -> subprocess.CompletedProcess[str]:
    if (ps := _find_powershell()) is None:
        pytest.skip("PowerShell is not installed on this host")
    sys32 = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32")
    env = {k: v for k, v in os.environ.items() if k != "MCP_BOOTSTRAP_ROOT"}
    env.update(
        {"PATH": f"{tb};{sys32}", "USERPROFILE": str(home), "LOCALAPPDATA": str(la), **extra}
    )
    return subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
        cwd=str(script.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell behavior tests")
def test_bootstrap_ps1_windows_stderr_redaction_probe_and_all_path(tmp_path: Path) -> None:
    def mk_ps(name: str) -> Path:
        (proj := tmp_path / name).mkdir()
        shutil.copyfile(BOOTSTRAP_PS1, ps := proj / "bootstrap.ps1")
        return ps

    def bat(p: Path, body: str) -> Path:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("@echo off\r\n" + body + "\r\nexit /b 1\r\n", encoding="ascii", newline="\n")
        return p

    ps1, tb1 = mk_ps("ps-uv"), tmp_path / "tb1"
    uv_cmd = bat(
        tb1 / "uv.cmd",
        'if "%~1"=="--version" (echo warn 1>&2 & echo uv 0.13.7 & exit /b 0)\r\nif "%~1"=="python" (echo Downloading 1>&2 & exit /b 0)\r\nif "%~1"=="run" (echo err 1>&2 & echo UV_RUN_OK & exit /b 0)',
    )
    assert (
        "UV_RUN_OK"
        in _run_win_ps(ps1, ["--install-python"], tb1, tmp_path / "h1", tmp_path / "la1").stdout
    )

    bat(
        uv_cmd,
        'if "%~1"=="--version" (echo uv 0.13.7 & exit /b 0)\r\nif "%~1"=="python" (echo https://user:secret@example.com Authorization: Bearer secret_tok_99 failed 1>&2 & exit /b 1)',
    )
    rf = _run_win_ps(ps1, ["--install-python"], tb1, tmp_path / "h1", tmp_path / "la1")
    rep = json.loads(rf.stdout)
    assert rf.returncode == 5 and rep["reason"] == "provision_failed"
    assert (
        "secret" not in rep["detail"]
        and "secret_tok_99" not in rep["detail"]
        and "https://***@example.com" in rep["detail"]
    )

    ps2, tb2 = mk_ps("ps-py"), tmp_path / "tb2"
    tb2.mkdir()
    py_cmd = bat(
        tmp_path / "fake_py.cmd",
        'if "%~1"=="-c" (echo warn 1>&2 & echo 3.15.2 & exit /b 0)\r\necho warn 1>&2 & echo PYTHON_HANDOFF_OK & exit /b 0',
    )
    assert (
        "PYTHON_HANDOFF_OK"
        in _run_win_ps(
            ps2, ["--python", str(py_cmd)], tb2, tmp_path / "h2", tmp_path / "la2"
        ).stdout
    )

    ps3, old_d, good_d = mk_ps("ps-path"), tmp_path / "old-uv", tmp_path / "good-uv"
    bat(old_d / "uv.cmd", 'if "%~1"=="--version" (echo uv 0.11.27 & exit /b 0)')
    bat(
        good_d / "uv.cmd",
        'if "%~1"=="--version" (echo uv 0.13.7 & exit /b 0)\r\nif "%~1"=="python" exit /b 0\r\nif "%~1"=="run" (echo GOOD_UV_USED & exit /b 0)',
    )
    r_win = _run_win_ps(
        ps3,
        ["--install-python"],
        f"{old_d};{good_d}",
        tmp_path / "h3",
        tmp_path / "la3",
        MCP_BOOTSTRAP_NO_UV_DOWNLOAD="1",
    )
    assert "GOOD_UV_USED" in r_win.stdout

    ps4, tb4 = mk_ps("ps-arch"), tmp_path / "tb4"
    tb4.mkdir()
    ps4_text = ps4.read_text(encoding="utf-8")
    patched = re.sub(
        r"function Get-WindowsPlatformKey \{.*?\r?\n\}",
        "function Get-WindowsPlatformKey { return $null }",
        ps4_text,
        count=1,
        flags=re.S,
    )
    assert patched != ps4_text
    ps4.write_text(patched, encoding="utf-8", newline="\n")
    ra = _run_win_ps(
        ps4,
        ["--install-python"],
        tb4,
        tmp_path / "h4",
        tmp_path / "la4",
        MCP_BOOTSTRAP_NO_UV_DOWNLOAD="",
    )
    ra_rep = json.loads(ra.stdout)
    assert (
        ra.returncode == 4
        and ra_rep["reason"] == "needs_uv"
        and "unsupported" in ra_rep["detail"]
        and "https://docs.astral.sh/uv/getting-started/installation/" in ra_rep["tip"]
    )


def test_bootstrap_ps1_syntax_and_behavior_when_powershell_available(tmp_path: Path) -> None:
    if (ps := _find_powershell()) is None:
        pytest.skip("PowerShell (pwsh/powershell) is not installed on this host")
    pc = f"$errs = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile('{BOOTSTRAP_PS1}', [ref]$null, [ref]$errs); if ($errs.Count -gt 0) {{ $errs | ForEach-Object {{ Write-Error $_ }}; exit 1 }}"
    assert (
        subprocess.run(
            [ps, "-NoProfile", "-Command", pc], capture_output=True, text=True
        ).returncode
        == 0
    )

    (proj := tmp_path / "ps-proj").mkdir()
    shutil.copyfile(BOOTSTRAP_PS1, ps_copy := proj / "bootstrap.ps1")

    def ps_run(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_copy), *args]
        return subprocess.run(cmd, cwd=str(proj), capture_output=True, text=True, check=False)

    for bad in (["--python"], ["--python", "--install-python"], ["--python="]):
        r = ps_run(*bad)
        assert r.returncode == 2 and json.loads(r.stdout)["reason"] == "python_flag_missing"
    dd = ps_run("--", "--install-python")
    assert dd.returncode == 3 and json.loads(dd.stdout)["needs_consent"] is True
