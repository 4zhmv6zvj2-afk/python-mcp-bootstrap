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


def _write_fake_uv_exe(path: Path, version: str | None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Windows uses .exe extension for uv discovery; write a non-empty file for path tests.
        body = f"# uv {version}\n" if version else ""
        path.write_text(body, encoding="utf-8", newline="\n")
    else:
        script = (
            f"#!/bin/sh\necho 'uv {version}'\n" if version is not None else "#!/bin/sh\nexit 1\n"
        )
        path.write_text(script, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    return path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3.15.2", (3, 15, 2)),
        ("Python 3.14.10", (3, 14, 10)),
        (" 3.14 ", (3, 14, 0)),
        ("3", (3, 0, 0)),
        ("3.15.2.post1", (3, 15, 2)),
        ("3.15.2+local", (3, 15, 2)),
    ],
)
def test_version_tuple_parses_supported_text(text: str, expected: tuple[int, int, int]) -> None:
    assert version_tuple(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Python",
        "3..2",
        "v3.15.2",
        None,
        "3.14.0rc1",
        "3.15.2a1",
        "3.15.2b1",
        "3.15.2.dev1",
        "3.15.2-rc1",
    ],
)
def test_version_tuple_rejects_non_versions(text: object) -> None:
    assert version_tuple(text) is None


@pytest.mark.parametrize("raw", ["3.15.2+local\nfoo", "3.15.", ".3", "3..5"])
def test_version_tuple_rejects_malformed_and_multiline_suffixes(raw: str) -> None:
    assert version_tuple(raw) is None


def test_format_and_required_text() -> None:
    assert format_version((3, 14, 10)) == "3.14.10"
    assert required_text(REQUIRED) == "3.12.0"
    assert required_text((3, 15, 2)) == "3.15.2"
    assert floor_text(REQUIRED) == "3.12"
    assert floor_text((3, 14, 10)) == "3.14.10"


def test_spec_defaults_are_the_shared_contract() -> None:
    spec = BootstrapSpec(app="example-mcp")
    assert spec.entrypoint == "first_run.py"
    assert spec.env_var == "MCP_BOOTSTRAP_INTERPRETER"
    assert spec.package_main is None
    assert spec.required == REQUIRED
    assert spec.pin == PIN
    assert spec.install_args == ("-e", ".")
    assert spec.requirements == ()
    assert spec.build_requirements == ()
    assert spec.verify_import is None
    assert spec.card == CARD
    assert spec.repair_card == REPAIR_CARD
    assert spec.venv_dir == ".venv"
    assert spec.python_dir == ".uv-python"
    assert spec.pin_file == ".python-version"
    assert spec.uv_bin_dir == ".uv-bin"


def test_spec_default_card_follows_a_pin_override() -> None:
    default = BootstrapSpec(app="example-mcp")
    overridden = BootstrapSpec(app="example-mcp", pin="3.16.1")
    custom = BootstrapSpec(app="example-mcp", pin="3.16.1", card="Continue?")

    assert default.card == CARD
    assert "3.16.1" in overridden.card
    assert f"Python {PIN} " not in overridden.card
    assert custom.card == "Continue?"


def test_spec_rejects_pin_below_required() -> None:
    with pytest.raises(ValueError, match="pin"):
        BootstrapSpec(app="example-mcp", required=(3, 16, 0), pin="3.15.2")
    assert BootstrapSpec(app="example-mcp", required=(3, 15, 0), pin="3.15.2").pin == "3.15.2"


@pytest.mark.parametrize(
    "pin",
    ["3.15.2.post1", "3.15.2+local", "3.15.2.1", "Python 3.15.2", "v3.15.2"],
)
def test_spec_rejects_non_plain_pins(pin: str) -> None:
    with pytest.raises(ValueError, match="pin"):
        BootstrapSpec(app="example-mcp", pin=pin)


def test_spec_accepts_plain_pins() -> None:
    assert BootstrapSpec(app="example-mcp", pin="3.15.2").pin == "3.15.2"
    assert BootstrapSpec(app="example-mcp", pin="3.15").pin == "3.15"


def test_default_card_matches_the_move_aside_behavior() -> None:
    assert "moved aside" in CARD
    assert "Nothing already installed" not in CARD


def test_spec_rejects_empty_and_invalid_fields() -> None:
    with pytest.raises(ValueError, match="app"):
        BootstrapSpec(app=" ")
    with pytest.raises(ValueError, match="pin"):
        BootstrapSpec(app="example-mcp", pin="main")
    with pytest.raises(ValueError, match="verify_import"):
        BootstrapSpec(app="example-mcp", verify_import="not a module")
    with pytest.raises(ValueError, match="verify_import"):
        BootstrapSpec(app="example-mcp", verify_import="import")
    with pytest.raises(ValueError, match="card"):
        BootstrapSpec(app="example-mcp", card=" ")
    with pytest.raises(ValueError, match="repair_card"):
        BootstrapSpec(app="example-mcp", repair_card=" ")
    with pytest.raises(ValueError, match="uv_bin_dir"):
        BootstrapSpec(app="example-mcp", uv_bin_dir=" ")
    with pytest.raises(ValueError, match="uv_bin_dir"):
        BootstrapSpec(app="example-mcp", uv_bin_dir="../uv-bin")
    with pytest.raises(ValueError, match="env_var"):
        BootstrapSpec(app="example-mcp", env_var="1BAD-NAME")


def test_spec_requirements_are_copied_and_validated() -> None:
    spec = BootstrapSpec(app="example-mcp", requirements=["requirements-runtime.txt"])
    assert spec.requirements == ("requirements-runtime.txt",)
    with pytest.raises(FrozenInstanceError):
        spec.requirements = ()  # type: ignore[misc]

    with pytest.raises(ValueError, match="requirements"):
        BootstrapSpec(app="example-mcp", requirements="requirements-runtime.txt")  # type: ignore[arg-type]
    for bad in ("", "  ", "/etc/passwd", "C:\\tmp\\x", "../x", "..\\x"):
        with pytest.raises(ValueError, match="requirements"):
            BootstrapSpec(app="example-mcp", requirements=(bad,))


def test_spec_build_requirements_are_copied_and_validated() -> None:
    spec = BootstrapSpec(app="example-mcp", build_requirements=["requirements-build.txt"])
    assert spec.build_requirements == ("requirements-build.txt",)
    with pytest.raises(FrozenInstanceError):
        spec.build_requirements = ()  # type: ignore[misc]

    with pytest.raises(ValueError, match="build_requirements"):
        BootstrapSpec(app="example-mcp", build_requirements="requirements-build.txt")  # type: ignore[arg-type]
    for bad in ("", "  ", "/etc/passwd", "C:\\tmp\\x", "../x", "..\\x"):
        with pytest.raises(ValueError, match="build_requirements"):
            BootstrapSpec(app="example-mcp", build_requirements=(bad,))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"entrypoint": " "}, "entrypoint"),
        ({"env_var": " "}, "env_var"),
        ({"venv_dir": " "}, "venv_dir"),
        ({"required": (3,)}, "required"),
    ],
)
def test_spec_rejects_incomplete_paths(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        BootstrapSpec(app="example-mcp", **kwargs)  # type: ignore[arg-type]


def test_spec_is_frozen() -> None:
    spec = BootstrapSpec(app="example-mcp")
    with pytest.raises(AttributeError):
        spec.app = "other"  # type: ignore[misc]


def test_venv_python_uses_posix_and_windows_layouts() -> None:
    assert core._venv_python_for_platform(Path("/tmp/project"), ".venv", is_windows=False) == Path(
        "/tmp/project/.venv/bin/python"
    )
    assert core._venv_python_for_platform(Path("C:/project"), ".venv", is_windows=True) == Path(
        "C:/project/.venv/Scripts/python.exe"
    )
    expected = (
        Path("/tmp/project/.venv/Scripts/python.exe")
        if os.name == "nt"
        else Path("/tmp/project/.venv/bin/python")
    )
    assert venv_python(Path("/tmp/project")) == expected


def test_core_stays_parseable_on_python_312() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    ast.parse(source, filename=str(core.__file__), feature_version=(3, 12))


def test_core_stdlib_purity_and_no_shell() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert "shell=True" not in source
    assert "os.system" not in source
    assert "curl" not in source.casefold()

    tree = ast.parse(source, filename=str(core.__file__))
    forbidden = {"urllib", "tarfile", "zipfile", "ssl", "hashlib", "hmac", "mcp"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])

    assert not (imported & forbidden)
    assert imported <= sys.stdlib_module_names


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("entrypoint", "../run.py", "entrypoint"),
        ("entrypoint", "/etc/passwd", "entrypoint"),
        ("entrypoint", "\\temp\\outside.py", "entrypoint"),
        ("venv_dir", "{absolute}", "venv_dir"),
        ("venv_dir", "\\temp\\outside", "venv_dir"),
        ("python_dir", "../python", "python_dir"),
        ("python_dir", "\\temp\\outside", "python_dir"),
        ("pin_file", "{absolute}", "pin_file"),
        ("pin_file", "\\temp\\outside", "pin_file"),
    ],
)
def test_spec_rejects_paths_outside_the_project(
    tmp_path: Path, field: str, value: str, message: str
) -> None:
    if value == "{absolute}":
        value = str(tmp_path / "outside")
    with pytest.raises(ValueError, match=message):
        BootstrapSpec(app="example-mcp", **{field: value})  # type: ignore[arg-type]


def test_find_uv_returns_none_when_nothing_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: tmp_path / "home"))
    assert find_uv() is None


def test_uv_executable_candidates_walks_env_project_all_path_and_os_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: home))

    # POSIX candidate ordering and deduplication.
    env_uv = _write_fake_uv_exe(tmp_path / "env" / "uv", "0.13.7")
    proj_uv = _write_fake_uv_exe(tmp_path / "proj" / ".uv-bin" / "uv", "0.13.7")
    path_a = _write_fake_uv_exe(tmp_path / "path_a" / "uv", "0.11.27")
    path_b = _write_fake_uv_exe(tmp_path / "path_b" / "uv", "0.13.7")
    local_bin = _write_fake_uv_exe(home / ".local" / "bin" / "uv", "0.13.7")
    cargo_bin = _write_fake_uv_exe(home / ".cargo" / "bin" / "uv", "0.13.7")
    posix_cands = core._uv_executable_candidates(
        tmp_path / "proj",
        ".uv-bin",
        env={
            "MCP_BOOTSTRAP_UV": str(env_uv),
            "PATH": os.pathsep.join([str(path_a.parent), str(path_a.parent), str(path_b.parent)]),
        },
        is_windows=False,
    )
    assert posix_cands == [
        str(env_uv),
        str(proj_uv),
        str(path_a),
        str(path_b),
        str(local_bin),
        str(cargo_bin),
    ]

    # Windows candidate ordering includes %LOCALAPPDATA%\uv and WinGet\Links.
    local_app = tmp_path / "localappdata"
    win_proj = tmp_path / "proj" / ".uv-bin" / "uv.exe"
    win_proj.parent.mkdir(parents=True, exist_ok=True)
    win_proj.write_text("", encoding="utf-8", newline="\n")
    win_local = local_app / "uv" / "uv.exe"
    win_local.parent.mkdir(parents=True, exist_ok=True)
    win_local.write_text("", encoding="utf-8", newline="\n")
    win_winget = local_app / "Microsoft" / "WinGet" / "Links" / "uv.exe"
    win_winget.parent.mkdir(parents=True, exist_ok=True)
    win_winget.write_text("", encoding="utf-8", newline="\n")

    win_cands = core._uv_executable_candidates(
        tmp_path / "proj",
        ".uv-bin",
        env={"PATH": "", "LOCALAPPDATA": str(local_app)},
        is_windows=True,
    )
    assert win_cands == [str(win_proj), str(win_local), str(win_winget)]


def test_find_uv_handles_mcp_bootstrap_uv_and_full_path_version_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: home))
    exe_name = "uv.exe" if os.name == "nt" else "uv"
    if os.name == "nt":
        # Fake .exe files carry "# uv X.Y.Z"; stub run_command on Windows so find_uv probes them.
        def fake_run(
            cmd: list[str], _cwd: Path, _env: dict[str, str], _timeout: int
        ) -> dict[str, object]:
            text = Path(cmd[0]).read_text(encoding="utf-8").strip()
            if text.startswith("# uv "):
                return {"returncode": 0, "stdout": text[2:] + "\n", "stderr": ""}
            return {"returncode": 1, "stdout": "", "stderr": ""}

        monkeypatch.setattr(core, "run_command", fake_run)

    project = tmp_path / "project"
    local_uv = _write_fake_uv_exe(project / ".uv-bin" / exe_name, "0.13.7")
    old_uv = _write_fake_uv_exe(tmp_path / "old" / exe_name, "0.11.27")
    good_uv = _write_fake_uv_exe(tmp_path / "good" / exe_name, "0.13.7")

    # MCP_BOOTSTRAP_UV wins when valid and >= min_version.
    env_uv = _write_fake_uv_exe(tmp_path / "override" / exe_name, "0.13.8")
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", str(env_uv))
    monkeypatch.setenv("PATH", os.pathsep.join([str(old_uv.parent), str(good_uv.parent)]))
    assert find_uv(project) == str(env_uv)

    # Missing MCP_BOOTSTRAP_UV falls back to project .uv-bin.
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", str(tmp_path / "missing" / exe_name))
    assert find_uv(project) == str(local_uv)

    # Old MCP_BOOTSTRAP_UV (< min_version) continues checking later PATH candidates.
    local_uv.unlink()
    old_env_uv = _write_fake_uv_exe(tmp_path / "old_env" / exe_name, "0.11.27")
    monkeypatch.setenv("MCP_BOOTSTRAP_UV", str(old_env_uv))
    assert find_uv(project) == str(good_uv)

    # With min_version=None, returns MCP_BOOTSTRAP_UV immediately without probing.
    assert find_uv(project, min_version=None) == str(old_env_uv)

    # When no candidate meets min_version, falls back to the first working older candidate.
    monkeypatch.delenv("MCP_BOOTSTRAP_UV", raising=False)
    broken_uv = _write_fake_uv_exe(tmp_path / "broken" / exe_name, None)
    good_uv = _write_fake_uv_exe(tmp_path / "good" / exe_name, "0.10.0")
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(broken_uv.parent), str(old_uv.parent), str(good_uv.parent)])
    )
    assert find_uv(project) == str(old_uv)


def test_discover_uv_caches_version_and_handles_all_broken(tmp_path: Path) -> None:
    exe_name = "uv.exe" if os.name == "nt" else "uv"
    p1 = _write_fake_uv_exe(tmp_path / "bin1" / exe_name, None)
    p2 = _write_fake_uv_exe(tmp_path / "bin2" / exe_name, None)

    def run_all_broken(
        _cmd: list[str], _cwd: Path, _env: dict[str, str], _timeout: int
    ) -> dict[str, object]:
        return {"returncode": 1, "stdout": "", "stderr": ""}

    res = core._discover_uv(
        None,
        ".uv-bin",
        min_version=core.UV_MIN_FOR_PIN,
        run=run_all_broken,
        env={"PATH": os.pathsep.join([str(p1.parent), str(p2.parent)])},
        is_windows=(os.name == "nt"),
    )
    assert res == core._ResolvedUv(path=str(p1), version=None, version_known=True)


def test_parse_args_is_pure_and_handles_bootstrap_flags() -> None:
    spec = BootstrapSpec(app="example-mcp")

    parsed = core._parse_args(["--install-python", "--python", "/opt/py", "--verbose"], spec)
    assert parsed == core._ParsedArgs(cleaned=["--verbose"], override="/opt/py", consent=True)

    equals = core._parse_args(["--python=/opt/py315", "serve"], spec)
    assert equals == core._ParsedArgs(cleaned=["serve"], override="/opt/py315", consent=False)

    passthrough = core._parse_args(["--", "--python=/evil", "--install-python"], spec)
    assert passthrough == core._ParsedArgs(
        cleaned=["--python=/evil", "--install-python"], override=None, consent=False
    )

    missing = core._parse_args(["--python"], spec)
    assert isinstance(missing, core._Outcome)
    assert missing.code == 2
    assert missing.payload["reason"] == "python_flag_missing"


def test_verify_command_shares_isolated_flags_for_standalone_and_fused_checks() -> None:
    spec = BootstrapSpec(app="example-mcp", verify_import="example_mcp")
    python = Path("/opt/python")

    standalone = core._verify_command(python, spec)
    fused = core._verify_command(python, spec, emit_version=True)

    assert standalone is not None
    assert fused is not None
    assert standalone[:4] == [str(python), "-I", "-P", "-c"]
    assert fused[:4] == [str(python), "-I", "-P", "-c"]
    assert "importlib.import_module('example_mcp')" in standalone[4]
    assert "importlib.import_module('example_mcp')" in fused[4]
    assert "sys.version" in fused[4]
    assert core._verify_command(python, BootstrapSpec(app="example-mcp")) is None


def test_isolated_verify_still_imports_site_packages(tmp_path: Path) -> None:
    ran: list[list[str]] = []
    spec = BootstrapSpec(
        app="example-mcp",
        verify_import="pytest",
        package_main=lambda args: ran.append(args) or 0,
    )
    code = core.bootstrap([], tmp_path, spec)
    assert code == 0
    assert ran == [[]]


def test_uv_install_is_a_human_tip_only() -> None:
    assert "docs.astral.sh" in UV_INSTALL
    assert "curl" not in UV_INSTALL.casefold()
    assert "|" not in UV_INSTALL


@pytest.mark.parametrize(
    "value",
    [
        "/etc/passwd",
        "../outside",
        "tools/../../outside",
        "C:\\outside\\app",
        "\\temp\\outside",
        "C:tmp",
        "file:///tmp/wheels",
        "file:",
        "file:/tmp/x",
        "git+file:///tmp/repo",
        "hg+file:///tmp/repo",
        "pkg @ file:///tmp/x",
        "pkg@file:///tmp/x",
        "pkg[extra]@file:///tmp/x",
        "pkg @ ../x",
        "pkg @ /tmp/x",
        " file:///tmp/x",
        "--target",
        "--target=dist",
        "--target=/etc/passwd",
        "--target=C:\\outside\\app",
        "--target=../outside",
        "--target=C:/tmp",
        "--prefix=dist",
        "--root=dist",
        "--python=python3",
        "--system",
        "--break-system-packages",
        "--find-links=file:///tmp/wheels",
        "--find-links= file:///tmp/x",
        "--find-links=git+file:///tmp/wheels",
        "--config-settings=--prefix=/tmp/outside",
        "--config-settings=k=file:///tmp/x",
        "--config-setting=key=file:///tmp/x",
        "--config-settings-package=pkg:k=file:///tmp/x",
        "-t",
        "-p",
        "-vt",
        "-vp",
        "-t/tmp/outside",
        "-tC:\\outside\\app",
        "-t../outside",
        "-t=/tmp/outside",
        "-vt/tmp/outside",
        "-vtC:\\outside\\app",
        "-vt../outside",
        "-p3.12",
        "-vp/usr/bin/py",
        "-e../outside",
        "-f/tmp/outside",
        "-Ckey=/tmp/outside",
        "-ffile:///tmp/wheels",
        "-ifile:///tmp/index",
        "-efile:///tmp/app",
        "-egit+file:///tmp/repo",
        "-fpkg@file:///tmp/x",
        "-Ckey=file:///tmp/x",
        "-f/tmp/x://y",
        "-fC:tmp",
        "-b/etc/passwd",
        "-b../secret.txt",
        "-bfile:///tmp/constraints.txt",
        "-x/etc/passwd",
        "-xfile:///tmp/constraints.txt",
    ],
)
def test_spec_rejects_install_args_that_escape_or_redirect(value: str) -> None:
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args=(value,))


def test_spec_allows_project_local_and_url_install_args() -> None:
    args = (
        "-e",
        ".",
        "-e.",
        "-vU",
        "-Ckey=value",
        "-C",
        "key=value",
        "-b",
        "requirements-build.txt",
        "-f",
        "dist/wheels",
        "dist/example_mcp.whl",
        "-ihttps://user:token@example/simple",
        "-ihttps://example.com/file:foo",
        "--index-url=https://user:token@example/simple",
        "https://example.com/file:foo",
        "https://user:pass@example.com/file:foo",
        "pkg @ https://user:pass@example.com/file:foo",
        "--find-links=https://example.com/file:foo",
        "example-mcp",
    )
    assert BootstrapSpec(app="example-mcp", install_args=args).install_args == args
    assert BootstrapSpec(app="example-mcp", install_args=("-C",)).install_args == ("-C",)


@pytest.mark.parametrize(
    "bad_args",
    [
        ("-C", "key=file:///tmp/x"),
        ("-vC", "key=file:///tmp/x"),
        ("-C", "key=../outside"),
        ("-C", "key=/tmp/x"),
        ("-C", "--target=/tmp/x"),
        ("-C", "--system"),
        ("--config-setting", "build-dir=/tmp/outside"),
        ("--config-settings", "key=file:///tmp/x"),
        ("--config-settings-package", "pkg:key=file:///tmp/x"),
    ],
)
def test_spec_rejects_two_token_config_install_args_that_escape(
    bad_args: tuple[str, ...],
) -> None:
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args=bad_args)


def test_spec_rejects_invalid_install_args_container_and_elements() -> None:
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args="-e .")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args=(123,))  # type: ignore[arg-type]


def test_spec_copies_install_args_and_required_to_tuples() -> None:
    install_args = ["-e", "."]
    required = [3, 14, 0]
    spec = BootstrapSpec(
        app="example-mcp",
        install_args=install_args,  # type: ignore[arg-type]
        required=required,  # type: ignore[arg-type]
    )

    assert spec.install_args == ("-e", ".")
    assert spec.required == (3, 14, 0)

    install_args.append("--system")
    required.append(99)
    assert spec.install_args == ("-e", ".")
    assert spec.required == (3, 14, 0)


def test_spec_is_frozen_after_construction() -> None:
    spec = BootstrapSpec(app="example-mcp")
    with pytest.raises(FrozenInstanceError):
        spec.install_args = ("--system",)  # type: ignore[misc]


@pytest.mark.parametrize(
    "bad_required",
    [(3, 14), ("3", 14, 0), (3, 14, True), "314", 314],
)
def test_spec_rejects_a_bad_required(bad_required: object) -> None:
    with pytest.raises(ValueError, match="required"):
        BootstrapSpec(app="example-mcp", required=bad_required)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        "https://user:s3cret@example/simple",
        "ssh://user:s3cret@example/repo",
        "git+ssh://user:s3cret@example/repo",
        "https://user:pa/ss@example/simple",
        "https://user:p@ss@example/simple",
    ],
)
def test_redact_masks_url_userinfo(text: str) -> None:
    outcome = core._outcome("provision_failed", BootstrapSpec(app="example-mcp"), detail=text)
    masked = outcome.payload["detail"]
    assert "s3cret" not in masked
    assert "pa/ss" not in masked
    assert "p@ss" not in masked
    assert "***@" in masked


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", ("dXNlcjpwYXNzd29yZA==",)),
        ("Proxy-Authorization: Basic cHJveHk6cGFzcw==", ("cHJveHk6cGFzcw==",)),
        ("Authorization: Bearer abcdefghijklmnop", ("abcdefghijklmnop",)),
        ("Authorization: Token tok_1234567890", ("tok_1234567890",)),
        (
            'Authorization: Digest username="alice", realm="pkg", nonce="n1234", response="deadbeef"',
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
            "Authorization: AWS4-HMAC-SHA256 Credential=AKIA12345/us-east-1, Signature=sig_secret",
            ("AKIA12345", "sig_secret"),
        ),
        ("Proxy-Authorization: CustomScheme custom_secret", ("custom_secret",)),
        ("Cookie: session=sess_secret; csrf=csrf_secret", ("sess_secret", "csrf_secret")),
        ("Set-Cookie: sid=sid_secret; HttpOnly", ("sid_secret",)),
        ('{"Cookie": "session=sess_secret"}', ("sess_secret",)),
    ],
)
def test_redact_masks_authorization_headers_and_bearer_tokens(
    text: str, leaked: tuple[str, ...]
) -> None:
    outcome = core._outcome("provision_failed", BootstrapSpec(app="example-mcp"), detail=text)
    masked = outcome.payload["detail"]
    assert "***" in masked
    for secret in leaked:
        assert secret not in masked


@pytest.mark.parametrize(
    "text",
    [
        "İ" * 30 + " Authorization: Bearer topsecret_token_99",
        "İ" * 30 + " https://user:urlpw@example.com/simple",
    ],
)
def test_redact_handles_case_expanding_unicode_prefixes(text: str) -> None:
    masked = core._redact(text)
    assert "***" in masked
    for secret in ("topsecret_token_99", "urlpw"):
        assert secret not in masked


def test_redact_tail_truncates_to_2000_chars() -> None:
    raw = "HEAD_MARKER " + "x" * 2100 + " https://user:pw@example.com TAIL_MARKER"
    masked = core._redact(raw)
    assert len(masked) == 2000
    assert "HEAD_MARKER" not in masked
    assert "TAIL_MARKER" in masked
    assert "pw" not in masked
    assert "https://***@example.com" in masked


def test_redact_command_masks_argv_tokens() -> None:
    masked = core._redact_command(
        [
            "uv",
            "pip",
            "install",
            "--index-url=https://user:s3cret@example/simple",
            "Authorization: Bearer tok_secret_1234",
        ]
    )
    assert masked == [
        "uv",
        "pip",
        "install",
        "--index-url=https://***@example/simple",
        "Authorization: Bearer ***",
    ]
