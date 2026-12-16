"""Unit tests for the stable bootstrap contract."""

from __future__ import annotations

import ast
import os
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from python_mcp_bootstrap import core
from python_mcp_bootstrap.core import (
    CARD,
    PIN,
    REPAIR_CARD,
    REQUIRED,
    UV_INSTALL,
    BootstrapSpec,
    find_uv,
    floor_text,
    format_version,
    required_text,
    venv_python,
    version_tuple,
)


def _fake_uv(path: Path, version: str | None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path.write_text(f"# uv {version}\n" if version else "", encoding="utf-8", newline="\n")
    else:
        body = f"#!/bin/sh\necho 'uv {version}'\n" if version is not None else "#!/bin/sh\nexit 1\n"
        path.write_text(body, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    return path


def test_version_tuple_and_formatting() -> None:
    good = [
        ("3.15.2", (3, 15, 2)),
        ("Python 3.14.10", (3, 14, 10)),
        (" 3.14 ", (3, 14, 0)),
        ("3", (3, 0, 0)),
        ("3.15.2.post1", (3, 15, 2)),
        ("3.15.2+local", (3, 15, 2)),
    ]
    for txt, exp in good:
        assert version_tuple(txt) == exp
    for txt in (
        None,
        "",
        *str.split(
            "Python 3..2 v3.15.2 3.14.0rc1 3.15.2a1 3.15.2b1 3.15.2.dev1 3.15.2-rc1 3.15. .3 3..5"
        ),
        "3.15.2+local\nfoo",
    ):
        assert version_tuple(txt) is None
    assert format_version((3, 14, 10)) == "3.14.10"
    assert (required_text(REQUIRED), required_text((3, 15, 2))) == ("3.12.0", "3.15.2")
    assert (floor_text(REQUIRED), floor_text((3, 14, 10))) == ("3.12", "3.14.10")


def test_spec_defaults_card_pin_and_immutability() -> None:
    s = BootstrapSpec(app="example-mcp")
    assert (s.entrypoint, s.env_var, s.package_main) == (
        "first_run.py",
        "MCP_BOOTSTRAP_INTERPRETER",
        None,
    )
    assert (s.required, s.pin, s.install_args) == (REQUIRED, PIN, ("-e", "."))
    assert (s.requirements, s.build_requirements, s.verify_import) == ((), (), None)
    assert (s.card, s.repair_card) == (CARD, REPAIR_CARD)
    assert (s.venv_dir, s.python_dir, s.pin_file, s.uv_bin_dir) == (
        ".venv",
        ".uv-python",
        ".python-version",
        ".uv-bin",
    )
    assert "moved aside" in CARD and "Nothing already installed" not in CARD
    ovr = BootstrapSpec(app="example-mcp", pin="3.16.1")
    assert "3.16.1" in ovr.card and f"Python {PIN} " not in ovr.card
    assert BootstrapSpec(app="example-mcp", pin="3.16.1", card="Continue?").card == "Continue?"
    assert BootstrapSpec(app="example-mcp", required=(3, 15, 0), pin="3.15.2").pin == "3.15.2"
    assert BootstrapSpec(app="example-mcp", pin="3.15").pin == "3.15"

    with pytest.raises(ValueError, match="pin"):
        BootstrapSpec(app="example-mcp", required=(3, 16, 0), pin="3.15.2")
    for bad_pin in ("3.15.2.post1", "3.15.2+local", "3.15.2.1", "Python 3.15.2", "v3.15.2", "main"):
        with pytest.raises(ValueError, match="pin"):
            BootstrapSpec(app="example-mcp", pin=bad_pin)

    iargs, req = ["-e", "."], [3, 14, 0]
    copied = BootstrapSpec(app="example-mcp", install_args=iargs, required=req)  # type: ignore[arg-type]
    iargs.append("--system")
    req.append(99)
    assert copied.install_args == ("-e", ".") and copied.required == (3, 14, 0)
    with pytest.raises(FrozenInstanceError):
        copied.app = "other"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        copied.install_args = ("--system",)  # type: ignore[misc]


def test_spec_rejects_invalid_fields_and_requirements(tmp_path: Path) -> None:
    bad: list[tuple[str, object]] = [
        ("app", " "),
        ("verify_import", "not a module"),
        ("verify_import", "import"),
        ("card", " "),
        ("repair_card", " "),
        ("uv_bin_dir", " "),
        ("uv_bin_dir", "../uv-bin"),
        ("env_var", "1BAD-NAME"),
        ("env_var", " "),
        ("entrypoint", " "),
        ("venv_dir", " "),
        ("required", (3,)),
        ("entrypoint", "../run.py"),
        ("entrypoint", "/etc/passwd"),
        ("entrypoint", "\\temp\\outside.py"),
        ("venv_dir", str(tmp_path / "out")),
        ("venv_dir", "\\temp\\outside"),
        ("python_dir", "../python"),
        ("python_dir", "\\temp\\outside"),
        ("pin_file", str(tmp_path / "out")),
        ("pin_file", "\\temp\\outside"),
    ]
    for field, val in bad:
        with pytest.raises(ValueError, match=field):
            BootstrapSpec(**({"app": "example-mcp"} | {field: val}))  # type: ignore[arg-type]
    for bad_req in ((3, 14), ("3", 14, 0), (3, 14, True), "314", 314):
        with pytest.raises(ValueError, match="required"):
            BootstrapSpec(app="example-mcp", required=bad_req)  # type: ignore[arg-type]

    for field in ("requirements", "build_requirements"):
        spec = BootstrapSpec(app="example-mcp", **{field: ["reqs.txt"]})  # type: ignore[arg-type]
        assert getattr(spec, field) == ("reqs.txt",)
        with pytest.raises(FrozenInstanceError):
            setattr(spec, field, ())
        with pytest.raises(ValueError, match=field):
            BootstrapSpec(app="example-mcp", **{field: "reqs.txt"})  # type: ignore[arg-type]
        for b in ("", "  ", "/etc/passwd", "C:\\tmp\\x", "../x", "..\\x"):
            with pytest.raises(ValueError, match=field):
                BootstrapSpec(app="example-mcp", **{field: (b,)})  # type: ignore[arg-type]


def test_venv_python_layouts_and_core_stdlib_purity() -> None:
    fn = core._venv_python_for_platform
    assert fn(Path("/tmp/p"), ".venv", is_windows=False) == Path("/tmp/p/.venv/bin/python")
    assert fn(Path("C:/p"), ".venv", is_windows=True) == Path("C:/p/.venv/Scripts/python.exe")
    exp = (
        Path("/tmp/p/.venv/Scripts/python.exe")
        if os.name == "nt"
        else Path("/tmp/p/.venv/bin/python")
    )
    assert venv_python(Path("/tmp/p")) == exp

    src = Path(core.__file__).read_text(encoding="utf-8")
    ast.parse(src, filename=str(core.__file__), feature_version=(3, 12))
    assert "shell=True" not in src and "os.system" not in src and "curl" not in src.casefold()
    tree = ast.parse(src, filename=str(core.__file__))
    imp = {
        a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    } | {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    assert (
        not (imp & {"urllib", "tarfile", "zipfile", "ssl", "hashlib", "hmac", "mcp"})
        and imp <= sys.stdlib_module_names
    )


def test_find_uv_discovery_ordering_and_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: home))
    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert find_uv() is None

    env_uv = _fake_uv(tmp_path / "env" / "uv", "0.13.7")
    proj_uv = _fake_uv(tmp_path / "proj" / ".uv-bin" / "uv", "0.13.7")
    pa = _fake_uv(tmp_path / "pa" / "uv", "0.11.27")
    pb = _fake_uv(tmp_path / "pb" / "uv", "0.13.7")
    lb = _fake_uv(home / ".local" / "bin" / "uv", "0.13.7")
    cb = _fake_uv(home / ".cargo" / "bin" / "uv", "0.13.7")
    env_p = os.pathsep.join([str(pa.parent), str(pa.parent), str(pb.parent)])
    cands = core._uv_executable_candidates(
        tmp_path / "proj",
        ".uv-bin",
        env={"MCP_BOOTSTRAP_UV": str(env_uv), "PATH": env_p},
        is_windows=False,
    )
    assert cands == [str(p) for p in (env_uv, proj_uv, pa, pb, lb, cb)]

    la = tmp_path / "localappdata"
    win_ps = [
        tmp_path / "proj" / ".uv-bin" / "uv.exe",
        la / "uv" / "uv.exe",
        la / "Microsoft" / "WinGet" / "Links" / "uv.exe",
    ]
    for wp in win_ps:
        wp.parent.mkdir(parents=True, exist_ok=True)
        wp.write_text("", encoding="utf-8", newline="\n")
    wcands = core._uv_executable_candidates(
        tmp_path / "proj", ".uv-bin", env={"PATH": "", "LOCALAPPDATA": str(la)}, is_windows=True
    )
    assert wcands == [str(p) for p in win_ps]

    exe = "uv.exe" if os.name == "nt" else "uv"
    if os.name == "nt":

        def fake_run(cmd: list[str], _c: Path, _e: dict[str, str], _t: int) -> dict[str, object]:
            t = Path(cmd[0]).read_text(encoding="utf-8").strip()
            return (
                {"returncode": 0, "stdout": t[2:] + "\n", "stderr": ""}
                if t.startswith("# uv ")
                else {"returncode": 1, "stdout": "", "stderr": ""}
            )

        monkeypatch.setattr(core, "run_command", fake_run)

    proj = tmp_path / "project"
    p_loc = _fake_uv(proj / ".uv-bin" / exe, "0.13.7")
    p_old = _fake_uv(tmp_path / "old" / exe, "0.11.27")
    p_good = _fake_uv(tmp_path / "good" / exe, "0.13.7")
    p_env = _fake_uv(tmp_path / "ovr" / exe, "0.13.8")
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", str(p_env))
    monkeypatch.setenv("PATH", os.pathsep.join([str(p_old.parent), str(p_good.parent)]))
    assert find_uv(proj) == str(p_env)
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", str(tmp_path / "missing" / exe))
    assert find_uv(proj) == str(p_loc)
    p_loc.unlink()
    p_old_env = _fake_uv(tmp_path / "old_env" / exe, "0.11.27")
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", str(p_old_env))
    assert find_uv(proj) == str(p_good) and find_uv(proj, min_version=None) == str(p_old_env)

    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    lb.unlink()
    cb.unlink()
    p_brk, p_older = (
        _fake_uv(tmp_path / "broken" / exe, None),
        _fake_uv(tmp_path / "older" / exe, "0.10.0"),
    )
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(p_brk.parent), str(p_old.parent), str(p_older.parent)])
    )
    assert find_uv(proj) == str(p_old)

    b1, b2 = _fake_uv(tmp_path / "b1" / exe, None), _fake_uv(tmp_path / "b2" / exe, None)
    b_env = {"PATH": os.pathsep.join([str(b1.parent), str(b2.parent)])}
    res_b = core._discover_uv(
        None,
        ".uv-bin",
        min_version=core.UV_MIN_FOR_PIN,
        run=lambda *_a: {"returncode": 1, "stdout": "", "stderr": ""},
        env=b_env,
        is_windows=(os.name == "nt"),
    )
    assert res_b == core._ResolvedUv(path=str(b1), version=None, version_known=True)


def test_parse_args_verify_command_and_uv_install_tip(tmp_path: Path) -> None:
    spec = BootstrapSpec(app="example-mcp", verify_import="example_mcp")
    assert core._parse_args(
        ["--install-python", "--python", "/opt/py", "--verbose"], spec
    ) == core._ParsedArgs(["--verbose"], "/opt/py", True)
    assert core._parse_args(["--python=/opt/py315", "serve"], spec) == core._ParsedArgs(
        ["serve"], "/opt/py315", False
    )
    assert core._parse_args(["--", "--python=/evil", "--install-python"], spec) == core._ParsedArgs(
        ["--python=/evil", "--install-python"], None, False
    )
    miss = core._parse_args(["--python"], spec)
    assert (
        isinstance(miss, core._Outcome)
        and miss.code == 2
        and miss.payload["reason"] == "python_flag_missing"
    )

    py = Path("/opt/python")
    sa, fu = core._verify_command(py, spec), core._verify_command(py, spec, emit_version=True)
    assert sa is not None and fu is not None and sa[:4] == fu[:4] == [str(py), "-I", "-P", "-c"]
    assert "importlib.import_module('example_mcp')" in sa[4] and "sys.version" in fu[4]
    assert core._verify_command(py, BootstrapSpec(app="example-mcp")) is None

    ran: list[list[str]] = []
    assert (
        core.bootstrap(
            [],
            tmp_path,
            BootstrapSpec(
                app="example-mcp", verify_import="pytest", package_main=lambda a: ran.append(a) or 0
            ),
        )
        == 0
    )
    assert ran == [[]]
    assert (
        "docs.astral.sh" in UV_INSTALL
        and "curl" not in UV_INSTALL.casefold()
        and "|" not in UV_INSTALL
    )


def test_spec_install_args_guardrails() -> None:
    bad_single = [
        *str.split(
            "/etc/passwd ../outside tools/../../outside C:\\outside\\app \\temp\\outside C:tmp "
            "file:///tmp/wheels file: file:/tmp/x git+file:///tmp/repo hg+file:///tmp/repo "
            "pkg@file:///tmp/x pkg[extra]@file:///tmp/x --target --target=dist --target=/etc/passwd "
            "--target=C:\\outside\\app --target=../outside --target=C:/tmp --prefix=dist --root=dist "
            "--python=python3 --system --break-system-packages --find-links=file:///tmp/wheels "
            "--find-links=git+file:///tmp/wheels --config-settings=--prefix=/tmp/outside "
            "--config-settings=k=file:///tmp/x --config-setting=key=file:///tmp/x "
            "--config-settings-package=pkg:k=file:///tmp/x -t -p -vt -vp -t/tmp/outside "
            "-tC:\\outside\\app -t../outside -t=/tmp/outside -vt/tmp/outside -vtC:\\outside\\app "
            "-vt../outside -p3.12 -vp/usr/bin/py -e../outside -f/tmp/outside -Ckey=/tmp/outside "
            "-ffile:///tmp/wheels -ifile:///tmp/index -efile:///tmp/app -egit+file:///tmp/repo "
            "-fpkg@file:///tmp/x -Ckey=file:///tmp/x -f/tmp/x://y -fC:tmp -b/etc/passwd "
            "-b../secret.txt -bfile:///tmp/constraints.txt -x/etc/passwd -xfile:///tmp/constraints.txt"
        ),
        "pkg @ file:///tmp/x",
        "pkg @ ../x",
        "pkg @ /tmp/x",
        " file:///tmp/x",
        "--find-links= file:///tmp/x",
    ]
    for val in bad_single:
        with pytest.raises(ValueError, match="install_args"):
            BootstrapSpec(app="example-mcp", install_args=(val,))

    bad_two = (
        ("-C", "key=file:///tmp/x"),
        ("-vC", "key=file:///tmp/x"),
        ("-C", "key=../outside"),
        ("-C", "key=/tmp/x"),
        ("-C", "--target=/tmp/x"),
        ("-C", "--system"),
        ("--config-setting", "build-dir=/tmp/outside"),
        ("--config-settings", "key=file:///tmp/x"),
        ("--config-settings-package", "pkg:key=file:///tmp/x"),
    )
    for pair in bad_two:
        with pytest.raises(ValueError, match="install_args"):
            BootstrapSpec(app="example-mcp", install_args=pair)

    allowed = [
        *str.split(
            "-e . -e. -vU -Ckey=value -C key=value -b requirements-build.txt -f dist/wheels "
            "dist/example_mcp.whl -ihttps://user:token@example/simple -ihttps://example.com/file:foo "
            "--index-url=https://user:token@example/simple https://example.com/file:foo "
            "https://user:pass@example.com/file:foo --find-links=https://example.com/file:foo example-mcp"
        ),
        "pkg @ https://user:pass@example.com/file:foo",
    ]
    assert BootstrapSpec(app="example-mcp", install_args=allowed).install_args == tuple(allowed)
    assert BootstrapSpec(app="example-mcp", install_args=("-C",)).install_args == ("-C",)
    for bad in ("-e .", (123,)):
        with pytest.raises(ValueError, match="install_args"):
            BootstrapSpec(app="example-mcp", install_args=bad)  # type: ignore[arg-type]


def test_redaction_url_headers_bearer_unicode_and_truncation() -> None:
    spec = BootstrapSpec(app="example-mcp")
    urls = (
        "https://user:s3cret@example/simple",
        "ssh://user:s3cret@example/repo",
        "git+ssh://user:s3cret@example/repo",
        "https://user:pa/ss@example/simple",
        "https://user:p@ss@example/simple",
    )
    for u in urls:
        m = core._outcome("provision_failed", spec, detail=u).payload["detail"]
        assert "***@" in m and all(s not in m for s in ("s3cret", "pa/ss", "p@ss"))

    header_cases = [
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", ("dXNlcjpwYXNzd29yZA==",)),
        ("Proxy-Authorization: Basic cHJveHk6cGFzcw==", ("cHJveHk6cGFzcw==",)),
        ("Authorization: Bearer abcdefghijklmnop", ("abcdefghijklmnop",)),
        ("Authorization: Token tok_1234567890", ("tok_1234567890",)),
        (
            'Authorization: Digest username="alice", nonce="n1234", response="deadbeef"',
            ("alice", "n1234", "deadbeef"),
        ),
        ('{"Authorization": "Basic dXNlcjpwYXNzd29yZA=="}', ("dXNlcjpwYXNzd29yZA==",)),
        ("{'Proxy-Authorization': 'Basic cHJveHk6cGFzcw=='}", ("cHJveHk6cGFzcw==",)),
        ('{"Authorization": "Token tok_1234567890"}', ("tok_1234567890",)),
        ('{\\"Authorization\\": \\"Basic dXNlcjpwYXNzd29yZA==\\"}', ("dXNlcjpwYXNzd29yZA==",)),
        ('Authorization: "Basic dXNlcjpwYXNzd29yZA=="', ("dXNlcjpwYXNzd29yZA==",)),
        ('Authorization: Bearer "abcdefghijklmnop"', ("abcdefghijklmnop",)),
        ('Bearer "quoted_bearer_1234"', ("quoted_bearer_1234",)),
        ("Authorization: Negotiate YII_neg_secret", ("YII_neg_secret",)),
        ("Authorization: NTLM TlRMTVNTUA_secret", ("TlRMTVNTUA_secret",)),
        ('Authorization: OAuth oauth_token="oauth_secret"', ("oauth_secret",)),
        ("Authorization: ApiKey my_apikey_secret", ("my_apikey_secret",)),
        (
            "Authorization: AWS4-HMAC-SHA256 Credential=AKIA12345, Signature=sig_secret",
            ("AKIA12345", "sig_secret"),
        ),
        ("Proxy-Authorization: CustomScheme custom_secret", ("custom_secret",)),
        ("Cookie: session=sess_secret; csrf=csrf_secret", ("sess_secret", "csrf_secret")),
        ("Set-Cookie: sid=sid_secret; HttpOnly", ("sid_secret",)),
        ('{"Cookie": "session=sess_secret"}', ("sess_secret",)),
    ]
    for text, leaked in header_cases:
        masked = core._outcome("provision_failed", spec, detail=text).payload["detail"]
        assert "***" in masked and all(secret not in masked for secret in leaked)

    for text, sec in (
        ("İ" * 30 + " Authorization: Bearer topsecret_token_99", "topsecret_token_99"),
        ("İ" * 30 + " https://user:urlpw@example.com/simple", "urlpw"),
    ):
        assert "***" in (m := core._redact(text)) and sec not in m

    trunc = core._redact("HEAD_MARKER " + "x" * 2100 + " https://user:pw@example.com TAIL_MARKER")
    assert (
        len(trunc) == 2000
        and "HEAD_MARKER" not in trunc
        and "TAIL_MARKER" in trunc
        and "pw" not in trunc
        and "https://***@example.com" in trunc
    )
    resps = core._redact_command(
        [
            "uv",
            "pip",
            "install",
            "--index-url=https://user:s3cret@example/simple",
            "Authorization: Bearer tok_secret_1234",
        ]
    )
    assert resps == [
        "uv",
        "pip",
        "install",
        "--index-url=https://***@example/simple",
        "Authorization: Bearer ***",
    ]
