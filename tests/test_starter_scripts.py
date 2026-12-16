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

_SYSTEM_TOOLS = (
    "awk",
    "chmod",
    "cp",
    "dirname",
    "find",
    "gunzip",
    "gzip",
    "head",
    "mkdir",
    "mktemp",
    "mv",
    "openssl",
    "readlink",
    "rm",
    "sed",
    "sh",
    "sha256sum",
    "shasum",
    "tar",
    "tr",
    "uname",
    "wc",
)


def _isolated_tool_bin(tmp_path: Path) -> Path:
    """Create a hermetic PATH directory with POSIX core tools, excluding python/uv/curl."""

    tool_bin = tmp_path / "tool-bin"
    tool_bin.mkdir(parents=True, exist_ok=True)
    for name in _SYSTEM_TOOLS:
        resolved = shutil.which(name)
        if resolved:
            link = tool_bin / name
            if not link.exists():
                link.symlink_to(resolved)
    return tool_bin


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        path.unlink()
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def _make_tar_gz_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in entries:
            info = tarfile.TarInfo(name=name)
            info.type = tarfile.REGTYPE
            info.mode = 0o755
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _copy_starter(project: Path) -> Path:
    dest = project / "bootstrap.sh"
    shutil.copyfile(BOOTSTRAP_SH, dest)
    dest.chmod(0o755)
    return dest


def _run_sh(
    script: Path,
    args: list[str],
    *,
    tool_bin: Path,
    home: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": str(tool_bin),
        "HOME": str(home),
        "TMPDIR": str(script.parent),
    }
    if extra_env:
        env.update(extra_env)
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
    match = re.search(rf'^{re.escape(name)}="([^"]*)"', text, re.MULTILINE)
    assert match is not None, f"missing {name} in bootstrap.sh"
    return match.group(1)


def test_uv_manifest_is_identical_across_core_sh_and_ps1() -> None:
    assert check_uv_manifest_sync(ROOT) == []


def test_uv_manifest_sync_detects_drift(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "python_mcp_bootstrap"
    pkg.mkdir(parents=True)
    for src in (PKG_DIR / "core.py", BOOTSTRAP_SH, BOOTSTRAP_PS1):
        shutil.copyfile(src, pkg / src.name)

    sh_text = (pkg / "bootstrap.sh").read_text(encoding="utf-8")
    (pkg / "bootstrap.sh").write_text(
        sh_text.replace(_sh_var(sh_text, "UV_VERSION"), "0.99.0"),
        encoding="utf-8",
        newline="\n",
    )
    errors = check_uv_manifest_sync(tmp_path)
    assert any("UV_VERSION" in err for err in errors)


def test_starter_scripts_are_ascii_and_free_of_unsafe_patterns() -> None:
    for path in (BOOTSTRAP_SH, BOOTSTRAP_PS1):
        raw = path.read_bytes()
        raw.decode("ascii")  # pure 7-bit ASCII for POSIX sh and PowerShell 5.1 safety
        text = raw.decode("ascii")
        lowered = text.lower()
        assert "| sh" not in lowered
        assert "| bash" not in lowered
        assert "irm " not in lowered
        assert "invoke-expression" not in lowered
        for pattern in LOCAL_PATTERNS:
            assert pattern.lower() not in lowered


def test_bootstrap_ps1_structural_and_security_contract() -> None:
    text = BOOTSTRAP_PS1.read_text(encoding="ascii")
    assert "Scripts" in text and "python.exe" in text
    assert ".uv-bin" in text and "uv.exe" in text
    assert "LOCALAPPDATA" in text
    assert r"Microsoft\WinGet\Links\uv.exe" in text
    assert 'Get-Command "uv" -All -CommandType Application' in text
    assert r"*\microsoft\windowsapps\*" in text.lower()
    assert "Get-FileHash -Algorithm SHA256" in text
    assert "Invoke-WebRequest -UseBasicParsing" in text
    assert "uv_bin_dir" in text.lower() or "UV_BIN_DIR" in text
    assert "UV_PYTHON_INSTALL_DIR" in text
    assert "UV_PYTHON_DOWNLOADS" in text
    assert "UV_PYTHON_PREFERENCE" in text
    assert "UV_NO_PROGRESS" in text
    assert "Redact-Text" in text
    assert "2000" in text
    assert r"([A-Za-z][A-Za-z0-9+.-]*://)\S*@" in text
    assert "python_flag_missing" in text
    assert '"--"' in text
    ps1_next = (
        r"powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python"
    )
    assert ps1_next in text
    assert 'next          = ".\\bootstrap.ps1 --install-python"' not in text

    # System-Python discovery must not appear in Stage 1.
    assert "Test-WindowsStoreStub" not in text
    assert "windowsapps\\python" not in text.lower()
    assert 'Get-Command "py"' not in text

    # Both handoff paths must save, set, and restore MCP_BOOTSTRAP_STARTER and MCP_BOOTSTRAP_UV
    # in finally, and exit with $handoffExit after finally.
    handoff_fn_match = re.search(
        r"function Invoke-PythonHandoff\b.*?\r?\n\}\r?\n",
        text,
        re.DOTALL,
    )
    assert handoff_fn_match is not None
    handoff_fn_body = handoff_fn_match.group(0)
    assert "$prevStarter = $env:MCP_BOOTSTRAP_STARTER" in handoff_fn_body
    assert "$prevUv = $env:MCP_BOOTSTRAP_UV" in handoff_fn_body
    assert '$env:MCP_BOOTSTRAP_STARTER = "ps1"' in handoff_fn_body
    assert "$env:MCP_BOOTSTRAP_UV = $ResolvedUv" in handoff_fn_body
    assert "$env:MCP_BOOTSTRAP_STARTER = $prevStarter" in handoff_fn_body
    assert "$env:MCP_BOOTSTRAP_UV = $prevUv" in handoff_fn_body
    assert "$handoffExit = $LASTEXITCODE" in handoff_fn_body
    assert "exit $handoffExit" in handoff_fn_body
    assert handoff_fn_body.index("finally") < handoff_fn_body.index(
        "$env:MCP_BOOTSTRAP_STARTER = $prevStarter"
    )
    assert handoff_fn_body.index("finally") < handoff_fn_body.index(
        "$env:MCP_BOOTSTRAP_UV = $prevUv"
    )
    assert handoff_fn_body.index("Pop-Location") < handoff_fn_body.index("exit $handoffExit")

    uv_run_idx = text.index("& $GoodUv run --no-project --python $PIN $EntrypointPath @RawArgs")
    uv_handoff_block = text[uv_run_idx - 350 :]
    assert "$prevStarter = $env:MCP_BOOTSTRAP_STARTER" in uv_handoff_block
    assert "$prevUv = $env:MCP_BOOTSTRAP_UV" in uv_handoff_block
    assert '$env:MCP_BOOTSTRAP_STARTER = "ps1"' in uv_handoff_block
    assert "$env:MCP_BOOTSTRAP_UV = $GoodUv" in uv_handoff_block
    assert "$env:MCP_BOOTSTRAP_STARTER = $prevStarter" in uv_handoff_block
    assert "$env:MCP_BOOTSTRAP_UV = $prevUv" in uv_handoff_block
    assert "$handoffExit = $LASTEXITCODE" in uv_handoff_block
    assert "exit $handoffExit" in uv_handoff_block
    assert uv_handoff_block.index("finally") < uv_handoff_block.index(
        "$env:MCP_BOOTSTRAP_STARTER = $prevStarter"
    )
    assert uv_handoff_block.index("finally") < uv_handoff_block.index(
        "$env:MCP_BOOTSTRAP_UV = $prevUv"
    )
    assert uv_handoff_block.index("Pop-Location") < uv_handoff_block.index("exit $handoffExit")

    # Native commands must run through Invoke-NativeCapture / Continue EAP rather than bare Stop.
    native_fn_match = re.search(
        r"function Invoke-NativeCapture\b.*?\r?\n\}\r?\n",
        text,
        re.DOTALL,
    )
    assert native_fn_match is not None
    native_fn_body = native_fn_match.group(0)
    assert '$ErrorActionPreference = "Continue"' in native_fn_body
    assert "$PSNativeCommandUseErrorActionPreference = $false" in native_fn_body
    assert "$PSNativeCommandUseErrorActionPreference = $prevNative" in native_fn_body
    assert "$global:LASTEXITCODE = 1" in native_fn_body
    assert "finally" in native_fn_body
    assert "$ErrorActionPreference = $prevEap" in native_fn_body
    assert "& $GoodUv python install $PIN 2>&1" not in text
    assert "Invoke-NativeCapture $GoodUv" in text
    assert '$ErrorActionPreference = "Continue"' in handoff_fn_body
    assert "$PSNativeCommandUseErrorActionPreference = $false" in handoff_fn_body
    assert "$PSNativeCommandUseErrorActionPreference = $prevNative" in handoff_fn_body
    assert "$global:LASTEXITCODE = 1" in handoff_fn_body
    assert '$ErrorActionPreference = "Continue"' in uv_handoff_block
    assert "$PSNativeCommandUseErrorActionPreference = $false" in uv_handoff_block
    assert "$PSNativeCommandUseErrorActionPreference = $prevNative" in uv_handoff_block
    assert "$global:LASTEXITCODE = 1" in uv_handoff_block


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_passes_sh_syntax_and_optional_shellcheck() -> None:
    syntax = subprocess.run(
        ["/bin/sh", "-n", str(BOOTSTRAP_SH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert syntax.returncode == 0, syntax.stderr

    shellcheck = shutil.which("shellcheck")
    if shellcheck:
        lint = subprocess.run(
            [shellcheck, str(BOOTSTRAP_SH)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert lint.returncode == 0, lint.stdout + lint.stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_refuses_download_without_consent_when_python_missing(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    curl_log = tmp_path / "curl.log"
    _write_exec(
        tool_bin / "curl",
        f"#!/bin/sh\necho called >> '{curl_log}'\nexit 1\n",
    )

    res = _run_sh(script, [], tool_bin=tool_bin, home=tmp_path / "home")
    assert res.returncode == 3, res.stderr
    report = json.loads(res.stdout)
    assert report["ok"] is False
    assert report["reason"] == "python_missing"
    assert report["found"] is None
    assert report["needs_consent"] is True
    assert report["required"] == ">=3.12"
    assert report["pin"] == core.PIN
    assert report["next"] == "./bootstrap.sh --install-python"
    assert not curl_log.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_ignores_system_python_and_respects_double_dash(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    py_log = tmp_path / "py.log"
    _write_exec(
        tool_bin / "python3",
        f"#!/bin/sh\necho called >> '{py_log}'\necho '3.15.2'\n",
    )

    # Stage 1 ignores system Python on PATH, and `-- --install-python` never grants consent.
    res = _run_sh(
        script,
        ["--", "--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
    )
    assert res.returncode == 3, res.stderr
    report = json.loads(res.stdout)
    assert report["reason"] == "python_missing"
    assert report["found"] is None
    assert report["needs_consent"] is True
    assert report["next"] == "./bootstrap.sh --install-python"
    assert not py_log.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_records_old_venv_as_python_too_old(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    venv_py = project / ".venv" / "bin" / "python"
    _write_exec(venv_py, "#!/bin/sh\necho '3.9.6'\n")
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)

    res = _run_sh(script, [], tool_bin=tool_bin, home=tmp_path / "home")
    assert res.returncode == 3, res.stderr
    report = json.loads(res.stdout)
    assert report["reason"] == "python_too_old"
    assert report["found"] == "3.9.6"
    assert report["needs_consent"] is True
    assert report["next"] == "./bootstrap.sh --install-python"


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_hands_off_to_existing_venv_and_forwards_flags(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    venv_py = project / ".venv" / "bin" / "python"
    _write_exec(
        venv_py,
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then echo \'3.15.2\'; exit 0; fi\n'
        "printf 'STARTER=%s\\n' \"${MCP_BOOTSTRAP_STARTER:-}\"\n"
        "printf 'ENTRY=%s\\n' \"$1\"\n"
        "shift\n"
        'for a in "$@"; do printf \'ARG=%s\\n\' "$a"; done\n',
    )
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    curl_log = tmp_path / "curl.log"
    _write_exec(tool_bin / "curl", f"#!/bin/sh\necho called >> '{curl_log}'\nexit 1\n")

    res = _run_sh(
        script,
        ["--attach-antigravity", "--no-reviewer", "arg with spaces"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
    )
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "STARTER=sh"
    assert lines[1] == f"ENTRY={project / 'first_run.py'}"
    assert lines[2:] == [
        "ARG=--attach-antigravity",
        "ARG=--no-reviewer",
        "ARG=arg with spaces",
    ]
    assert not curl_log.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_warm_venv_install_python_tolerates_offline_or_disabled_uv_download(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    venv_py = project / ".venv" / "bin" / "python"
    _write_exec(
        venv_py,
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then echo \'3.15.2\'; exit 0; fi\n'
        "printf 'WARM_HANDOFF=%s\\n' \"${MCP_BOOTSTRAP_STARTER:-}\"\n"
        "printf 'WARM_UV=%s\\n' \"${MCP_BOOTSTRAP_UV:-}\"\n",
    )
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    tmp_work = tmp_path / "tmpwork"
    tmp_work.mkdir()

    # With MCP_BOOTSTRAP_NO_UV_DOWNLOAD=1 on a warm .venv, Stage 1 must not hard-fail needs_uv.
    res_disabled = _run_sh(
        script,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"MCP_BOOTSTRAP_NO_UV_DOWNLOAD": "1", "TMPDIR": str(tmp_work)},
    )
    assert res_disabled.returncode == 0, res_disabled.stderr
    assert res_disabled.stdout.splitlines() == ["WARM_HANDOFF=sh", "WARM_UV="]
    assert list(tmp_work.iterdir()) == []

    # With a failing download on a warm .venv, Stage 1 cleans TMP_WORKDIR and still hands off.
    _write_exec(tool_bin / "curl", "#!/bin/sh\nexit 22\n")
    res_net = _run_sh(
        script,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"TMPDIR": str(tmp_work)},
    )
    assert res_net.returncode == 0, res_net.stderr
    assert res_net.stdout.splitlines() == ["WARM_HANDOFF=sh", "WARM_UV="]
    assert list(tmp_work.iterdir()) == []

    # When a good uv is present on warm .venv --install-python, MCP_BOOTSTRAP_UV is exported.
    good_uv = _write_exec(tool_bin / "uv", "#!/bin/sh\necho 'uv 0.13.7'\n")
    res_uv = _run_sh(
        script,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"TMPDIR": str(tmp_work)},
    )
    assert res_uv.returncode == 0, res_uv.stderr
    assert res_uv.stdout.splitlines() == ["WARM_HANDOFF=sh", f"WARM_UV={good_uv}"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_python_flag_missing_exits_2_without_downloads(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    curl_log = tmp_path / "curl.log"
    _write_exec(tool_bin / "curl", f"#!/bin/sh\necho called >> '{curl_log}'\nexit 1\n")

    for bad_args in (
        ["--python"],
        ["--python="],
        ["--python", "--install-python"],
        ["--python=-bad"],
    ):
        res = _run_sh(script, bad_args, tool_bin=tool_bin, home=tmp_path / "home")
        assert res.returncode == 2
        assert json.loads(res.stdout)["reason"] == "python_flag_missing"
    assert not curl_log.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_explicit_python_override_probes_only_target(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)

    good_py = tmp_path / "custom_py"
    _write_exec(
        good_py,
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then echo \'3.14.2\'; exit 0; fi\n'
        "printf 'STARTER=%s\\n' \"${MCP_BOOTSTRAP_STARTER:-}\"\n"
        'for a in "$@"; do printf \'ARG=%s\\n\' "$a"; done\n',
    )
    res_ok = _run_sh(
        script,
        ["--python", str(good_py), "--extra-flag"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
    )
    assert res_ok.returncode == 0, res_ok.stderr
    assert res_ok.stdout.splitlines()[0] == "STARTER=sh"
    assert f"ARG={project / 'first_run.py'}" in res_ok.stdout.splitlines()
    assert "ARG=--extra-flag" in res_ok.stdout.splitlines()

    missing_res = _run_sh(
        script,
        ["--python", str(tmp_path / "does-not-exist")],
        tool_bin=tool_bin,
        home=tmp_path / "home",
    )
    assert missing_res.returncode == 3
    missing_report = json.loads(missing_res.stdout)
    assert missing_report["reason"] == "python_too_old"
    assert missing_report["found"] is None
    assert missing_report["override"] is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_no_uv_download_env_returns_needs_uv(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)

    res = _run_sh(
        script,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"MCP_BOOTSTRAP_NO_UV_DOWNLOAD": "1"},
    )
    assert res.returncode == 4
    report = json.loads(res.stdout)
    assert report["reason"] == "needs_uv"
    assert "docs.astral.sh" in report["tip"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_rejects_hash_mismatch_network_error_bad_arch_and_traversal(
    tmp_path: Path,
) -> None:
    tool_bin = _isolated_tool_bin(tmp_path)
    _write_exec(
        tool_bin / "uname",
        '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Linux; else echo x86_64; fi\n',
    )

    # 1. Hash mismatch: archive has wrong contents for embedded SHA-256.
    proj_mismatch = tmp_path / "mismatch"
    proj_mismatch.mkdir()
    script_mismatch = _copy_starter(proj_mismatch)
    bad_tar = tmp_path / "bad.tar.gz"
    bad_tar.write_bytes(_make_tar_gz_bytes([("uv-x86_64-unknown-linux-gnu/uv", b"tampered")]))
    _write_exec(
        tool_bin / "curl",
        f"#!/bin/sh\nout=''\nwhile [ $# -gt 0 ]; do\n"
        f'  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n'
        f"  shift\ndone\ncp '{bad_tar}' \"$out\"\n",
    )
    res_mismatch = _run_sh(
        script_mismatch, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home"
    )
    assert res_mismatch.returncode == 5
    assert "SHA-256 mismatch" in json.loads(res_mismatch.stdout)["detail"]
    assert not (proj_mismatch / ".uv-bin" / "uv").exists()

    # 2. Traversal attack in archive even with matching checksum.
    proj_trav = tmp_path / "traversal"
    proj_trav.mkdir()
    trav_bytes = _make_tar_gz_bytes([("../evil", b"pwn"), ("uv-dir/uv", b"#!/bin/sh\n")])
    trav_tar = tmp_path / "trav.tar.gz"
    trav_tar.write_bytes(trav_bytes)
    trav_sha = hashlib.sha256(trav_bytes).hexdigest()
    script_trav = _copy_starter(proj_trav)
    trav_text = script_trav.read_text(encoding="utf-8")
    script_trav.write_text(
        trav_text.replace(_sh_var(trav_text, "UV_SHA256_LINUX_X86_64"), trav_sha),
        encoding="utf-8",
        newline="\n",
    )
    _write_exec(
        tool_bin / "curl",
        f"#!/bin/sh\nout=''\nwhile [ $# -gt 0 ]; do\n"
        f'  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n'
        f"  shift\ndone\ncp '{trav_tar}' \"$out\"\n",
    )
    res_trav = _run_sh(script_trav, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home")
    assert res_trav.returncode == 5
    assert "unsafe path" in json.loads(res_trav.stdout)["detail"]
    assert not (proj_trav / "evil").exists()

    # 2b. Symlink entry in tar archive even with matching checksum.
    sym_buf = io.BytesIO()
    with tarfile.open(fileobj=sym_buf, mode="w:gz") as tar:
        sym = tarfile.TarInfo(name="uv-dir/uv")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "/etc/passwd"
        tar.addfile(sym)
    sym_bytes = sym_buf.getvalue()
    sym_tar = tmp_path / "sym.tar.gz"
    sym_tar.write_bytes(sym_bytes)
    sym_sha = hashlib.sha256(sym_bytes).hexdigest()
    proj_sym = tmp_path / "symlink-tar"
    proj_sym.mkdir()
    script_sym = _copy_starter(proj_sym)
    sym_text = script_sym.read_text(encoding="utf-8")
    script_sym.write_text(
        sym_text.replace(_sh_var(sym_text, "UV_SHA256_LINUX_X86_64"), sym_sha),
        encoding="utf-8",
        newline="\n",
    )
    _write_exec(
        tool_bin / "curl",
        f"#!/bin/sh\nout=''\nwhile [ $# -gt 0 ]; do\n"
        f'  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n'
        f"  shift\ndone\ncp '{sym_tar}' \"$out\"\n",
    )
    res_sym = _run_sh(script_sym, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home")
    assert res_sym.returncode == 5
    assert "unsafe" in json.loads(res_sym.stdout)["detail"]
    assert not (proj_sym / ".uv-bin" / "uv").exists()

    # 3. Network failure.
    _write_exec(tool_bin / "curl", "#!/bin/sh\nexit 22\n")
    res_net = _run_sh(
        script_mismatch, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home"
    )
    assert res_net.returncode == 5
    assert json.loads(res_net.stdout)["reason"] == "provision_failed"

    # 4. Unsupported architecture.
    _write_exec(
        tool_bin / "uname",
        '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Plan9; else echo mips; fi\n',
    )
    res_arch = _run_sh(
        script_mismatch, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home"
    )
    assert res_arch.returncode == 5
    assert "unsupported" in json.loads(res_arch.stdout)["detail"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_bootstrap_sh_musl_linux_returns_needs_uv_without_downloading(
    tmp_path: Path, arch: str
) -> None:
    project = tmp_path / f"proj-{arch}"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    _write_exec(
        tool_bin / "uname",
        f'#!/bin/sh\nif [ "$1" = "-s" ]; then echo Linux; else echo {arch}; fi\n',
    )
    _write_exec(
        tool_bin / "ldd",
        '#!/bin/sh\necho "musl libc (x86_64)" >&2\nexit 1\n',
    )
    _write_exec(
        tool_bin / "curl",
        "#!/bin/sh\necho unexpected-curl >&2\nexit 99\n",
    )

    res = _run_sh(script, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home")

    assert res.returncode == 4, res.stderr
    report = json.loads(res.stdout)
    assert report["reason"] == "needs_uv"
    assert report["tip"] == core.UV_INSTALL
    assert not (project / ".uv-bin" / "uv").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_install_python_downloads_verifies_extracts_and_hands_off(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    tool_bin = _isolated_tool_bin(tmp_path)
    tmp_work = tmp_path / "tmpwork"
    tmp_work.mkdir()
    _write_exec(
        tool_bin / "uname",
        '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Linux; else echo x86_64; fi\n',
    )

    uv_log = tmp_path / "uv_calls.log"
    fake_uv_body = (
        "#!/bin/sh\n"
        f"printf 'CMD=%s\\n' \"$*\" >> '{uv_log}'\n"
        f"printf 'ENV=%s|%s|%s|%s\\n' "
        '"${UV_PYTHON_INSTALL_DIR:-}" "${UV_PYTHON_DOWNLOADS:-}" '
        '"${UV_PYTHON_PREFERENCE:-}" "${UV_NO_PROGRESS:-}" >> '
        f"'{uv_log}'\n"
        'if [ "$1" = "--version" ]; then echo \'uv 0.13.7\'; exit 0; fi\n'
        'if [ "$1" = "python" ] && [ "$2" = "install" ]; then exit 0; fi\n'
        'if [ "$1" = "run" ]; then\n'
        "  printf 'RUN_STARTER=%s\\n' \"${MCP_BOOTSTRAP_STARTER:-}\"\n"
        "  printf 'RUN_UV=%s\\n' \"${MCP_BOOTSTRAP_UV:-}\"\n"
        "  printf 'RUN_OK:%s\\n' \"$*\"\n"
        "  exit 0\n"
        "fi\n"
        "exit 2\n"
    ).encode()

    archive_bytes = _make_tar_gz_bytes([("uv-x86_64-unknown-linux-gnu/uv", fake_uv_body)])
    archive_path = tmp_path / "uv.tar.gz"
    archive_path.write_bytes(archive_bytes)
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()

    script = _copy_starter(project)
    script_text = script.read_text(encoding="utf-8")
    script.write_text(
        script_text.replace(_sh_var(script_text, "UV_SHA256_LINUX_X86_64"), archive_sha),
        encoding="utf-8",
        newline="\n",
    )

    _write_exec(
        tool_bin / "curl",
        f"#!/bin/sh\nout=''\nwhile [ $# -gt 0 ]; do\n"
        f'  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi\n'
        f"  shift\ndone\ncp '{archive_path}' \"$out\"\n",
    )

    # Existing old uv (< 0.13.0) on PATH must still trigger pinned uv download.
    _write_exec(tool_bin / "uv", "#!/bin/sh\necho 'uv 0.11.27'\n")

    res = _run_sh(
        script,
        ["--install-python", "--attach-antigravity", "--no-reviewer"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"TMPDIR": str(tmp_work)},
    )
    assert res.returncode == 0, res.stderr
    assert (project / ".uv-bin" / "uv").is_file()
    assert list(tmp_work.iterdir()) == []  # TMP_WORKDIR must not linger after exec
    assert (
        f"RUN_OK:run --no-project --python 3.15 {project / 'first_run.py'} --install-python --attach-antigravity --no-reviewer"
        in res.stdout
    )
    assert "RUN_STARTER=sh" in res.stdout
    assert f"RUN_UV={project / '.uv-bin' / 'uv'}" in res.stdout

    logged = uv_log.read_text(encoding="utf-8")
    assert "CMD=python install 3.15" in logged
    assert f"ENV={project / '.uv-python'}|automatic|only-managed|1" in logged

    # Re-running with good uv already in .uv-bin/ must skip curl download.
    _write_exec(tool_bin / "curl", "#!/bin/sh\necho unexpected-curl >&2\nexit 99\n")
    res_reuse = _run_sh(
        script,
        ["--install-python", "--attach-antigravity"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"TMPDIR": str(tmp_work)},
    )
    assert res_reuse.returncode == 0, res_reuse.stderr
    assert "RUN_OK:run --no-project --python 3.15" in res_reuse.stdout
    assert "RUN_STARTER=sh" in res_reuse.stdout
    assert f"RUN_UV={project / '.uv-bin' / 'uv'}" in res_reuse.stdout


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_propagates_starter_to_core_needs_install_report(tmp_path: Path) -> None:
    """Handing off from bootstrap.sh to core.bootstrap() emits ./bootstrap.sh --install-python."""

    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    shutil.copyfile(PKG_DIR / "core.py", project / "core_copy.py")
    (project / "first_run.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "from core_copy import BootstrapSpec, bootstrap\n"
        "spec = BootstrapSpec(app='starter-app', verify_import='missing_pkg_xyz', package_main=lambda _args: 0)\n"
        "raise SystemExit(bootstrap(sys.argv[1:], Path(__file__).resolve().parent, spec))\n",
        encoding="utf-8",
        newline="\n",
    )
    venv_py = project / ".venv" / "bin" / "python"
    _write_exec(venv_py, f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    tool_bin = _isolated_tool_bin(tmp_path)

    res = _run_sh(
        script,
        [],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"MCP_BOOTSTRAP_STARTER": "ps1"},
    )
    assert res.returncode == 6, res.stderr
    report = json.loads(res.stdout)
    assert report["reason"] == "needs_install"
    assert report["next"] == "./bootstrap.sh --install-python"


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_redacts_credentials_and_truncates_detail(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    long_filler = "x" * 2400
    _write_exec(
        tool_bin / "uv",
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo \'uv 0.13.7\'; exit 0; fi\n'
        'if [ "$1" = "python" ] && [ "$2" = "install" ]; then\n'
        f"  echo 'HEAD_TRUNCATED_MARKER {long_filler}' >&2\n"
        "  echo 'https://user:p@ssword@proxy.example:8443 https://u2:second_pw@b.example' >&2\n"
        "  echo 'Authorization: Bearer tok_supersecret_99' >&2\n"
        "  echo 'Proxy-Authorization: Basic proxy_secret_val' >&2\n"
        '  echo \'{"Cookie": "session=sess_secret"}\' >&2\n'
        "  echo 'Set-Cookie: sid=cookie_secret_val; HttpOnly' >&2\n"
        '  echo \'{"Authorization": "Basic dXNlcjpwYXNz"}\' >&2\n'
        '  echo \'{\\"Authorization\\": \\"Basic ZGVmYXVsdA==\\"}\' >&2\n'
        "  echo 'Bearer standalone_bearer_tok_1234' >&2\n"
        "  echo 'TAIL_KEPT_MARKER' >&2\n"
        "  exit 1\n"
        "fi\n"
        "exit 2\n",
    )

    res = _run_sh(script, ["--install-python"], tool_bin=tool_bin, home=tmp_path / "home")
    assert res.returncode == 5
    report = json.loads(res.stdout)
    detail = report["detail"]
    assert len(detail) == 2000
    assert "HEAD_TRUNCATED_MARKER" not in detail
    assert "TAIL_KEPT_MARKER" in detail
    for secret in (
        "p@ssword",
        "second_pw",
        "tok_supersecret_99",
        "proxy_secret_val",
        "sess_secret",
        "cookie_secret_val",
        "dXNlcjpwYXNz",
        "ZGVmYXVsdA==",
        "standalone_bearer_tok_1234",
    ):
        assert secret not in detail
    assert "https://***@proxy.example:8443 https://***@b.example" in detail
    assert "***" in detail


def _find_powershell() -> str | None:
    if os.name == "nt":
        return shutil.which("powershell") or shutil.which("pwsh")
    return shutil.which("pwsh") or shutil.which("powershell")


def _run_windows_ps(
    script: Path,
    args: list[str],
    *,
    tool_bin: Path,
    home: Path,
    local_appdata: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    ps = _find_powershell()
    if ps is None:
        pytest.skip("PowerShell is not installed on this host")
    sys32 = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32")
    env = os.environ.copy()
    env.pop("MCP_BOOTSTRAP_ROOT", None)
    env["PATH"] = f"{tool_bin};{sys32}"
    env["USERPROFILE"] = str(home)
    env["LOCALAPPDATA"] = str(local_appdata)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
        cwd=str(script.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell native stderr behavior tests")
def test_bootstrap_ps1_handles_uv_stderr_progress_and_redacts_install_errors(
    tmp_path: Path,
) -> None:
    project = tmp_path / "ps-uv-ok"
    project.mkdir()
    ps_copy = project / "bootstrap.ps1"
    shutil.copyfile(BOOTSTRAP_PS1, ps_copy)
    tool_bin = tmp_path / "tool-bin"
    tool_bin.mkdir()
    uv_cmd = tool_bin / "uv.cmd"
    uv_cmd.write_text(
        "@echo off\r\n"
        'if "%~1"=="--version" goto do_version\r\n'
        'if "%~1"=="python" goto do_python\r\n'
        'if "%~1"=="run" goto do_run\r\n'
        "exit /b 1\r\n"
        ":do_version\r\n"
        "echo warning: uv stub stderr 1>&2\r\n"
        "echo uv 0.13.7\r\n"
        "exit /b 0\r\n"
        ":do_python\r\n"
        'if "%~2"=="install" goto do_install\r\n'
        "exit /b 1\r\n"
        ":do_install\r\n"
        "echo Downloading cpython-3.15.2-windows-x86_64-none (download) (23.3MiB) 1>&2\r\n"
        "exit /b 0\r\n"
        ":do_run\r\n"
        "echo uv run stderr ok 1>&2\r\n"
        "echo UV_RUN_OK\r\n"
        "exit /b 0\r\n",
        encoding="ascii",
        newline="\n",
    )

    res = _run_windows_ps(
        ps_copy,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        local_appdata=tmp_path / "localappdata",
    )
    assert res.returncode == 0, res.stderr
    assert "UV_RUN_OK" in res.stdout

    # On failure, stderr text must be preserved in detail and credentials redacted.
    uv_cmd.write_text(
        "@echo off\r\n"
        'if "%~1"=="--version" goto do_version\r\n'
        'if "%~1"=="python" goto do_python\r\n'
        "exit /b 1\r\n"
        ":do_version\r\n"
        "echo uv 0.13.7\r\n"
        "exit /b 0\r\n"
        ":do_python\r\n"
        'if "%~2"=="install" goto do_install\r\n'
        "exit /b 1\r\n"
        ":do_install\r\n"
        "echo https://user:secret@example.com Authorization: Bearer secret_tok_99 failed 1>&2\r\n"
        "exit /b 1\r\n",
        encoding="ascii",
        newline="\n",
    )
    fail_res = _run_windows_ps(
        ps_copy,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        local_appdata=tmp_path / "localappdata",
    )
    assert fail_res.returncode == 5, fail_res.stderr
    report = json.loads(fail_res.stdout)
    assert report["reason"] == "provision_failed"
    assert "secret" not in report["detail"]
    assert "secret_tok_99" not in report["detail"]
    assert "https://***@example.com" in report["detail"]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell native stderr behavior tests")
def test_bootstrap_ps1_probe_python_version_tolerates_stderr_warning(tmp_path: Path) -> None:
    project = tmp_path / "ps-py-probe"
    project.mkdir()
    ps_copy = project / "bootstrap.ps1"
    shutil.copyfile(BOOTSTRAP_PS1, ps_copy)
    tool_bin = tmp_path / "tool-bin"
    tool_bin.mkdir()
    py_cmd = tmp_path / "fake_python.cmd"
    py_cmd.write_text(
        "@echo off\r\n"
        'if "%~1"=="-c" goto do_probe\r\n'
        "echo python handoff stderr warning 1>&2\r\n"
        "echo PYTHON_HANDOFF_OK\r\n"
        "exit /b 0\r\n"
        ":do_probe\r\n"
        "echo warning: python probe stderr 1>&2\r\n"
        "echo 3.15.2\r\n"
        "exit /b 0\r\n",
        encoding="ascii",
        newline="\n",
    )

    res = _run_windows_ps(
        ps_copy,
        ["--python", str(py_cmd)],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        local_appdata=tmp_path / "localappdata",
    )
    assert res.returncode == 0, res.stderr
    assert "PYTHON_HANDOFF_OK" in res.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell PATH uv tests")
def test_bootstrap_ps1_searches_all_path_dirs_for_uv(tmp_path: Path) -> None:
    project = tmp_path / "ps-uv-all"
    project.mkdir()
    ps_copy = project / "bootstrap.ps1"
    shutil.copyfile(BOOTSTRAP_PS1, ps_copy)
    old_dir = tmp_path / "old-uv"
    good_dir = tmp_path / "good-uv"
    old_dir.mkdir()
    good_dir.mkdir()
    (old_dir / "uv.cmd").write_text(
        '@echo off\r\nif "%~1"=="--version" (echo uv 0.11.27 & exit /b 0)\r\nexit /b 1\r\n',
        encoding="ascii",
        newline="\n",
    )
    (good_dir / "uv.cmd").write_text(
        "@echo off\r\n"
        'if "%~1"=="--version" (echo uv 0.13.7 & exit /b 0)\r\n'
        'if "%~1"=="python" exit /b 0\r\n'
        'if "%~1"=="run" (echo GOOD_UV_USED & exit /b 0)\r\n'
        "exit /b 1\r\n",
        encoding="ascii",
        newline="\n",
    )
    res = _run_windows_ps(
        ps_copy,
        ["--install-python"],
        tool_bin=Path(f"{old_dir};{good_dir}"),
        home=tmp_path / "home",
        local_appdata=tmp_path / "localappdata",
        extra_env={"MCP_BOOTSTRAP_NO_UV_DOWNLOAD": "1"},
    )
    assert res.returncode == 0, res.stderr
    assert "GOOD_UV_USED" in res.stdout


def test_bootstrap_ps1_syntax_and_behavior_when_powershell_available(tmp_path: Path) -> None:
    ps = _find_powershell()
    if ps is None:
        pytest.skip("PowerShell (pwsh/powershell) is not installed on this host")

    parse_cmd = (
        "$errs = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{BOOTSTRAP_PS1}', [ref]$null, [ref]$errs); "
        "if ($errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_ }; exit 1 }"
    )
    parsed = subprocess.run(
        [ps, "-NoProfile", "-Command", parse_cmd], capture_output=True, text=True
    )
    assert parsed.returncode == 0, parsed.stderr

    # Behavioral check on Windows / PowerShell hosts: --python missing value -> exit 2.
    project = tmp_path / "ps-proj"
    project.mkdir()
    ps_copy = project / "bootstrap.ps1"
    shutil.copyfile(BOOTSTRAP_PS1, ps_copy)
    for bad_args in (["--python"], ["--python", "--install-python"], ["--python="]):
        flag_err = subprocess.run(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_copy), *bad_args],
            cwd=str(project),
            capture_output=True,
            text=True,
            check=False,
        )
        assert flag_err.returncode == 2
        assert json.loads(flag_err.stdout)["reason"] == "python_flag_missing"

    # `-- --install-python` never grants consent.
    dd_res = subprocess.run(
        [
            ps,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps_copy),
            "--",
            "--install-python",
        ],
        cwd=str(project),
        capture_output=True,
        text=True,
        check=False,
    )
    assert dd_res.returncode == 3
    assert json.loads(dd_res.stdout)["needs_consent"] is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
@pytest.mark.parametrize(
    ("raw_version", "expected_rc", "expected_found"),
    [
        ("  Python 3.15.2\r\n", 0, None),
        ("3.12\r\n", 0, None),
        ("3.15.2.post1", 0, None),
        ("3.15.2+local", 0, None),
        ("3.15.0rc1", 3, None),
        ("3.15.0a1", 3, None),
        ("3.15.0dev0", 3, None),
        ("3.15.", 3, None),
        ("3.10.9", 3, "3.10.9"),
    ],
)
def test_bootstrap_sh_parse_final_version_edge_cases(
    tmp_path: Path,
    raw_version: str,
    expected_rc: int,
    expected_found: str | None,
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    py_stub = tmp_path / "fake_python"
    py_stub.parent.mkdir(parents=True, exist_ok=True)
    py_stub.write_bytes(
        b'#!/bin/sh\nif [ "$1" = "-c" ]; then printf \'%s\' \''
        + raw_version.encode("ascii")
        + b"'; exit 0; fi\nexit 0\n"
    )
    py_stub.chmod(0o755)
    res = _run_sh(
        script,
        ["--python", str(py_stub)],
        tool_bin=tool_bin,
        home=tmp_path / "home",
    )
    assert res.returncode == expected_rc, res.stderr
    if expected_rc == 3:
        assert json.loads(res.stdout)["found"] == expected_found


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script tests")
def test_bootstrap_sh_deduplicates_uv_and_searches_all_path_dirs(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    script = _copy_starter(project)
    tool_bin = _isolated_tool_bin(tmp_path)
    uv_log = tmp_path / "uv.log"
    _write_exec(
        tool_bin / "uv",
        f"#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo old >> \'{uv_log}\'; echo "uv 0.11.27"; exit 0; fi\n'
        "exit 1\n",
    )
    good_uv_dir = tmp_path / "good_uv"
    _write_exec(
        good_uv_dir / "uv",
        f"#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo good >> \'{uv_log}\'; echo "uv 0.13.7"; exit 0; fi\n'
        'if [ "$1" = "python" ] && [ "$2" = "install" ]; then exit 0; fi\n'
        'if [ "$1" = "run" ]; then echo FOUND_ALL_PATH_UV; exit 0; fi\n'
        "exit 1\n",
    )
    dup_path = os.pathsep.join([str(tool_bin), str(tool_bin), str(good_uv_dir)])
    res = _run_sh(
        script,
        ["--install-python"],
        tool_bin=tool_bin,
        home=tmp_path / "home",
        extra_env={"PATH": dup_path, "MCP_BOOTSTRAP_NO_UV_DOWNLOAD": "1"},
    )
    assert res.returncode == 0, res.stderr
    assert "FOUND_ALL_PATH_UV" in res.stdout
    assert uv_log.read_text(encoding="utf-8").splitlines() == ["old", "good"]
