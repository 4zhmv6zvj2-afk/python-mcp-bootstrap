"""Unit tests for the stable bootstrap contract."""

from __future__ import annotations

import ast
import io
import os
import ssl
import subprocess
import sys
import urllib.error
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from typing import Any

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


def test_prerelease_does_not_satisfy_the_floor() -> None:
    assert version_tuple("3.14.0rc1") is None
    assert version_tuple("3.15.2") == (3, 15, 2)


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
    assert spec.download_uv is True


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


def test_spec_rejects_empty_app_and_bad_pin() -> None:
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
    with pytest.raises(ValueError, match="download_uv"):
        BootstrapSpec(app="example-mcp", download_uv="yes")  # type: ignore[arg-type]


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


def test_venv_python_uses_posix_layout() -> None:
    assert core._venv_python_for_platform(Path("/tmp/project"), ".venv", is_windows=False) == Path(
        "/tmp/project/.venv/bin/python"
    )
    assert core._venv_python_for_platform(Path("/tmp/project"), "env", is_windows=False) == Path(
        "/tmp/project/env/bin/python"
    )


def test_venv_python_uses_windows_layout() -> None:
    assert core._venv_python_for_platform(Path("C:/project"), ".venv", is_windows=True) == Path(
        "C:/project/.venv/Scripts/python.exe"
    )
    expected = (
        Path("/tmp/project/.venv/Scripts/python.exe")
        if os.name == "nt"
        else Path("/tmp/project/.venv/bin/python")
    )
    assert venv_python(Path("/tmp/project")) == expected


def test_find_uv_prefers_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core.shutil, "which", lambda _name: "/fake/uv")
    assert find_uv() == "/fake/uv"


def test_core_stays_parseable_on_python_39() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    ast.parse(source, filename=str(core.__file__), feature_version=(3, 9))


def test_core_stays_parseable_on_python_312() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    ast.parse(source, filename=str(core.__file__), feature_version=(3, 12))


def test_core_does_not_import_mcp() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert "import mcp" not in source
    assert "from mcp" not in source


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


def test_spec_rejects_an_invalid_environment_name() -> None:
    with pytest.raises(ValueError, match="env_var"):
        BootstrapSpec(app="example-mcp", env_var="1BAD-NAME")


@pytest.mark.skipif(os.name == "nt", reason="POSIX uv path")
def test_find_uv_falls_back_to_local_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    exe = home / ".local" / "bin" / "uv"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setattr(core.shutil, "which", lambda _name: None)
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: home))

    assert find_uv() == str(exe)


def test_find_uv_returns_none_when_nothing_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core.shutil, "which", lambda _name: None)
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: tmp_path / "home"))
    assert find_uv() is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX uv path")
def test_find_uv_prefers_project_bin_and_min_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    local_uv = project / ".uv-bin" / "uv"
    local_uv.parent.mkdir(parents=True)
    local_uv.write_text("#!/bin/sh\necho 'uv 0.13.7'\n", encoding="utf-8")
    local_uv.chmod(0o755)

    old_uv = tmp_path / "old" / "uv"
    old_uv.parent.mkdir(parents=True)
    old_uv.write_text("#!/bin/sh\necho 'uv 0.11.27'\n", encoding="utf-8")
    old_uv.chmod(0o755)

    good_uv = tmp_path / "home" / ".local" / "bin" / "uv"
    good_uv.parent.mkdir(parents=True)
    good_uv.write_text("#!/bin/sh\necho 'uv 0.13.7'\n", encoding="utf-8")
    good_uv.chmod(0o755)

    monkeypatch.setattr(core.shutil, "which", lambda _name: str(old_uv))
    monkeypatch.setattr(core.Path, "home", classmethod(lambda _cls: tmp_path / "home"))

    # Project-local .uv-bin is checked first.
    assert find_uv(project) == str(local_uv)
    # Without project .uv-bin, prefers ~/.local/bin (0.13.7) over PATH (0.11.27).
    local_uv.unlink()
    assert find_uv(project) == str(good_uv)
    # With min_version=None, returns the first candidate without probing.
    assert find_uv(project, min_version=None) == str(old_uv)
    # When no candidate meets min_version, falls back to the first candidate and caches its version.
    good_uv.write_text("#!/bin/sh\necho 'uv 0.10.0'\n", encoding="utf-8")
    good_uv.chmod(0o755)
    discovered = core._discover_uv(
        project,
        ".uv-bin",
        min_version=core.UV_MIN_FOR_PIN,
        run=core.run_command,
        env=dict(os.environ),
        is_windows=False,
    )
    assert discovered == core._ResolvedUv(path=str(old_uv), version=(0, 11, 27), version_known=True)
    good_uv.unlink()
    assert find_uv(project) == str(old_uv)


@pytest.mark.parametrize(
    ("plat", "machine", "is_linux_glibc", "expected"),
    [
        ("darwin", "arm64", False, "darwin-arm64"),
        ("darwin", "x86_64", False, "darwin-x86_64"),
        ("darwin", "ppc", False, None),
        ("linux", "x86_64", True, "linux-x86_64"),
        ("linux", "aarch64", True, "linux-aarch64"),
        ("linux", "x86_64", False, None),
        ("linux", "aarch64", False, None),
        ("linux", "armv7l", True, None),
        ("win32", "AMD64", False, "windows-x86_64"),
        ("win32", "ARM64", False, "windows-arm64"),
        ("win32", "x86", False, None),
        ("freebsd14", "amd64", False, None),
    ],
)
def test_platform_key_for_maps_supported_hosts(
    plat: str, machine: str, is_linux_glibc: bool, expected: str | None
) -> None:
    assert core._platform_key_for(plat, machine, is_linux_glibc=is_linux_glibc) == expected


def test_is_linux_glibc_uses_confstr_and_falls_back_to_libc_ver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(core.os, "confstr", lambda _name: "glibc 2.39", raising=False)
    monkeypatch.setattr(
        core.platform,
        "libc_ver",
        lambda: pytest.fail("libc_ver fallback should not run when confstr reports glibc"),
    )
    assert core._is_linux_glibc() is True

    def fail_confstr(_name: str) -> str:
        raise ValueError("unrecognized confstr")

    monkeypatch.setattr(core.os, "confstr", fail_confstr, raising=False)
    monkeypatch.setattr(core.platform, "libc_ver", lambda: ("glibc", "2.36"))
    assert core._is_linux_glibc() is True

    monkeypatch.setattr(core.platform, "libc_ver", lambda: ("", ""))
    assert core._is_linux_glibc() is False

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(core.platform, "machine", lambda: "x86_64")
    assert core._current_platform_key() is None


def test_parse_args_is_pure_and_handles_bootstrap_flags() -> None:
    spec = BootstrapSpec(app="example-mcp")

    parsed = core._parse_args(["--install-python", "--python", "/opt/py", "--verbose"], spec)
    assert isinstance(parsed, core._ParsedArgs)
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


def test_download_https_rejects_non_https_and_oversized_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="non-HTTPS"):
        core._download_https("http://example.com/uv.tar.gz", 10)

    class FakeResponse(io.BytesIO):
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    monkeypatch.setattr(
        core.urllib.request,
        "urlopen",
        lambda _req, timeout: FakeResponse(b"ok-bytes"),
    )
    assert core._download_https("https://example.com/uv.tar.gz", 10) == b"ok-bytes"

    monkeypatch.setattr(core, "_MAX_UV_ARCHIVE_BYTES", 4)
    monkeypatch.setattr(
        core.urllib.request,
        "urlopen",
        lambda _req, timeout: FakeResponse(b"too-many-bytes"),
    )
    with pytest.raises(ValueError, match="exceeds"):
        core._download_https("https://example.com/uv.tar.gz", 10)


def test_download_https_retries_with_system_ca_bundle_when_default_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "cert.pem"
    bundle.write_text("PEM", encoding="utf-8")

    class FakeResponse(io.BytesIO):
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    monkeypatch.setattr(
        core,
        "_SYSTEM_CA_BUNDLES",
        (str(tmp_path / "missing.pem"), str(bundle)),
    )
    monkeypatch.setattr(core.os, "name", "posix")
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setattr(
        core.ssl,
        "get_default_verify_paths",
        lambda: SimpleNamespace(
            cafile=None,
            capath=None,
            openssl_cafile_env="SSL_CERT_FILE",
            openssl_capath_env="SSL_CERT_DIR",
        ),
    )
    fake_ctx = object()
    created_ca: list[str | None] = []

    def fake_create_default_context(*, cafile: str | None = None) -> object:
        created_ca.append(cafile)
        return fake_ctx

    monkeypatch.setattr(core.ssl, "create_default_context", fake_create_default_context)

    calls: list[dict[str, Any]] = []

    def fake_urlopen(req: Any, *, timeout: int, context: object = None) -> FakeResponse:
        calls.append({"url": req.full_url, "timeout": timeout, "context": context})
        if context is None:
            raise urllib.error.URLError(ssl.SSLCertVerificationError("missing CA"))
        return FakeResponse(b"ok-bytes")

    monkeypatch.setattr(core.urllib.request, "urlopen", fake_urlopen)

    assert core._download_https("https://example.com/uv.tar.gz", 10) == b"ok-bytes"
    assert created_ca == [str(bundle)]
    assert len(calls) == 2
    assert calls[0]["context"] is None
    assert calls[1]["context"] is fake_ctx


@pytest.mark.parametrize(
    ("os_name", "cafile", "capath", "env_vars", "has_bundle", "reason"),
    [
        (
            "posix",
            "/existing/cert.pem",
            None,
            {},
            True,
            ssl.SSLCertVerificationError("verify failed"),
        ),
        (
            "posix",
            None,
            None,
            {"SSL_CERT_FILE": "/custom/cert.pem"},
            True,
            ssl.SSLCertVerificationError("verify failed"),
        ),
        (
            "posix",
            None,
            None,
            {"SSL_CERT_DIR": "/custom/certs"},
            True,
            ssl.SSLCertVerificationError("verify failed"),
        ),
        (
            "posix",
            None,
            None,
            {},
            True,
            OSError("connection refused"),
        ),
        (
            "posix",
            None,
            None,
            {},
            False,
            ssl.SSLCertVerificationError("verify failed"),
        ),
        (
            "nt",
            None,
            None,
            {},
            True,
            ssl.SSLCertVerificationError("verify failed"),
        ),
    ],
)
def test_download_https_refuses_ca_fallback_when_ineligible(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    os_name: str,
    cafile: str | None,
    capath: str | None,
    env_vars: dict[str, str],
    has_bundle: bool,
    reason: BaseException,
) -> None:
    bundle = tmp_path / "cert.pem"
    if has_bundle:
        bundle.write_text("PEM", encoding="utf-8")

    monkeypatch.setattr(core, "_SYSTEM_CA_BUNDLES", (str(bundle),))
    monkeypatch.setattr(core.os, "name", os_name)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    for key, val in env_vars.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setattr(
        core.ssl,
        "get_default_verify_paths",
        lambda: SimpleNamespace(
            cafile=cafile,
            capath=capath,
            openssl_cafile_env="SSL_CERT_FILE",
            openssl_capath_env="SSL_CERT_DIR",
        ),
    )
    created_ca: list[str | None] = []
    monkeypatch.setattr(
        core.ssl,
        "create_default_context",
        lambda *, cafile=None: created_ca.append(cafile) or object(),
    )

    calls = 0

    def fake_urlopen(_req: Any, *, timeout: int, context: object = None) -> Any:
        nonlocal calls
        calls += 1
        raise urllib.error.URLError(reason)

    monkeypatch.setattr(core.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(urllib.error.URLError):
        core._download_https("https://example.com/uv.tar.gz", 10)
    assert calls == 1
    assert created_ca == []


def test_isolated_verify_still_imports_site_packages(tmp_path: Path) -> None:
    """`-I -P` must not hide the target interpreter's site-packages.

    Editable src-layout installs are ``.pth`` entries in site-packages, so the
    isolation flags must not behave like ``-S``.  ``pytest`` is used because it
    is guaranteed to be installed for the running interpreter.
    """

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
        "/etc/passwd",  # Unix absolute: not absolute on Windows, still rooted
        "../outside",
        "tools/../../outside",
        "C:\\outside\\app",  # Windows drive absolute
        "\\temp\\outside",  # Windows rooted, drive-relative
        "--target=/etc/passwd",  # path embedded in a long flag value
        "--target=C:\\outside\\app",
        "--target=../outside",
        "--config-settings=--prefix=/tmp/outside",
        "-t/tmp/outside",  # attached short-option value
        "-tC:\\outside\\app",
        "-t../outside",
        "-e../outside",
        "-f/tmp/outside",
        "-t=/tmp/outside",
        "-vt/tmp/outside",  # clustered short option: -v -t /tmp/outside
        "-vtC:\\outside\\app",
        "-vt../outside",
        "-Ckey=/tmp/outside",
        "--target=dist",  # venv-redirecting long flag with a relative path
        "--target",
        "--prefix=dist",
        "--root=dist",
        "--python=python3",
        "-t",
        "-p",
        "-vt",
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
        " file:///tmp/x",
        "--find-links= file:///tmp/x",
    ],
)
def test_spec_rejects_install_args_that_escape_the_project(value: str) -> None:
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args=(value,))


def test_spec_allows_short_flag_values_that_stay_local() -> None:
    args = (
        "-e.",
        "-vU",
        "-e",
        ".",
        "-Ckey=value",
        "-C",
        "key=value",
        "-b",
        "requirements-build.txt",
        "-f",
        "dist/wheels",
        "-ihttps://user:token@example/simple",
        "-ihttps://example.com/file:foo",
    )
    assert BootstrapSpec(app="example-mcp", install_args=args).install_args == args
    assert BootstrapSpec(app="example-mcp", install_args=("-C",)).install_args == ("-C",)


def test_spec_allows_credentialed_url_install_args() -> None:
    """A URL is a package source, not a project path; reports redact it."""

    args = (
        "--index-url=https://user:token@example/simple",
        "https://example.com/file:foo",
        "https://user:pass@example.com/file:foo",
        "pkg @ https://user:pass@example.com/file:foo",
        "--find-links=https://example.com/file:foo",
        "example-mcp",
    )
    assert BootstrapSpec(app="example-mcp", install_args=args).install_args == args


def test_spec_allows_project_local_install_args() -> None:
    args = ("-e", ".", "-U", "dist/example_mcp.whl")
    assert BootstrapSpec(app="example-mcp", install_args=args).install_args == args


def test_spec_rejects_a_bare_string_install_args() -> None:
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args="-e .")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_args",
    [
        ("--system",),
        ("--break-system-packages",),
        ("--find-links",),
        ("--index-url",),
        ("file:///tmp/wheels",),
        ("file:",),
        ("file:/tmp/x",),
        ("git+file:///tmp/repo",),
        ("hg+file:///tmp/repo",),
        ("pkg @ file:///tmp/x",),
        ("pkg@file:///tmp/x",),
        ("pkg[extra]@file:///tmp/x",),
        ("pkg @ file:/tmp/x",),
        ("pkg @ git+file:///tmp/repo",),
        ("pkg @ ../x",),
        ("pkg @ /tmp/x",),
        ("--find-links=file:///tmp/wheels",),
        ("--find-links=git+file:///tmp/wheels",),
        ("--config-settings=k=file:///tmp/x",),
        ("--config-setting", "key=file:///tmp/x"),
        ("--config-setting=key=file:///tmp/x",),
        ("--config-settings-package=pkg:k=file:///tmp/x",),
        ("-C", "key=file:///tmp/x"),
        ("-vC", "key=file:///tmp/x"),
        ("-C", "key=/tmp/x"),
        ("-C", "key=../x"),
        ("C:tmp",),
        ("--target=C:/tmp",),
    ],
)
def test_spec_rejects_unsafe_install_args(bad_args: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="install_args"):
        BootstrapSpec(app="example-mcp", install_args=bad_args)


def test_spec_copies_install_args_and_required_to_tuples() -> None:
    """Callers may pass lists; the frozen spec must not retain them."""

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
def test_redact_masks_authorization_headers(text: str, leaked: tuple[str, ...]) -> None:
    outcome = core._outcome("provision_failed", BootstrapSpec(app="example-mcp"), detail=text)
    masked = outcome.payload["detail"]
    assert "***" in masked
    for secret in leaked:
        assert secret not in masked


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("AWS_SECRET_ACCESS_KEY=abc123secret", ("abc123secret",)),
        ("MY_API_KEY: abcdef123456", ("abcdef123456",)),
        ("db_password='hunter2'", ("hunter2",)),
        ("private_key=keymaterial", ("keymaterial",)),
        ('{"accessToken": "tok_a", "refreshToken": "tok_r"}', ("tok_a", "tok_r")),
        ('{"idToken": "tok_id", "authToken": "tok_auth"}', ("tok_id", "tok_auth")),
        ('{"clientSecret": "sec_c", "secretKey": "sec_k"}', ("sec_c", "sec_k")),
        (
            "dbPassword=pw_camel myApiKey=key_camel csrftoken=csrf_v",
            ("pw_camel", "key_camel", "csrf_v"),
        ),
        (
            '{"tokens": ["t1", "t2"], "passwords": ["p1", "p2"], "secrets": ["s1"]}',
            ("t1", "t2", "p1", "p2", "s1"),
        ),
        (
            '{"body": "{\\"token\\": \\"secret value\\", \\"clientSecret\\": \\"s3cr3t\\"}"}',
            ("secret value", "s3cr3t"),
        ),
        ('password="a\\"b_secret"', ("a\\", "b_secret")),
        ('{\\"token\\": \\"a\\\\\\"b_secret\\"}', ("b_secret",)),
        ("--token tok_space_secret --verbose", ("tok_space_secret",)),
        ('--password "my secret pass" --verbose', ("my secret pass",)),
        ("machine example.com login alice password netrc_secret", ("netrc_secret",)),
    ],
)
def test_redact_masks_credential_shaped_fields(text: str, leaked: tuple[str, ...]) -> None:
    outcome = core._outcome("provision_failed", BootstrapSpec(app="example-mcp"), detail=text)
    masked = outcome.payload["detail"]
    assert "***" in masked
    for secret in leaked:
        assert secret not in masked


def test_outcome_redacts_multiword_and_split_command_secrets() -> None:
    outcome = core._outcome(
        "provision_failed",
        BootstrapSpec(app="example-mcp"),
        steps=[
            {
                "command": [
                    "uv",
                    "pip",
                    "install",
                    "-Cpassword=my secret value",
                    "--config-settings=clientSecret=top secret",
                    "--token",
                    "split secret token",
                    "--index-url=https://token:urlsecret@example.com/simple",
                ],
                "returncode": 1,
                "stderr": "failed",
            }
        ],
    )
    step = outcome.payload["steps"][0]
    rendered = " ".join(step["command"])
    for secret in ("my secret value", "top secret", "split secret token", "urlsecret"):
        assert secret not in rendered
    assert "-Cpassword=***" in step["command"]
    assert "--config-settings=clientSecret=***" in step["command"]
    assert step["command"][step["command"].index("--token") + 1] == "***"
    assert "--index-url=https://***@example.com/simple" in step["command"]


def test_core_never_uses_a_shell_or_the_curl_tip() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert "shell=True" not in source
    assert "os.system" not in source
    assert "curl" not in source.casefold()


def test_core_defers_heavy_stdlib_imports_until_needed() -> None:
    src_dir = str(Path(core.__file__).resolve().parents[1])
    script = (
        "import sys\n"
        f"sys.path.insert(0, {src_dir!r})\n"
        "import python_mcp_bootstrap.core as c\n"
        "spec = c.BootstrapSpec(app='demo', env_var='DEMO_PY', pin='3.15', install_args=('-e', '.'))\n"
        "assert c.version_tuple('Python 3.15.2') == (3, 15, 2)\n"
        "deferred = ('urllib.request', 'subprocess', 'json', 'tarfile', 'zipfile', 'shutil', 'platform', 'hashlib', 'hmac', 'ssl')\n"
        "loaded = [m for m in deferred if m in sys.modules]\n"
        "assert not loaded, f'eagerly loaded: {loaded}'\n"
        "assert callable(c.urllib.request.urlopen)\n"
        "assert callable(c.shutil.which)\n"
        "assert callable(c.platform.machine)\n"
        "assert callable(c.subprocess.run)\n"
        "assert callable(c.ssl.create_default_context)\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize(
    "text",
    [
        "İ" * 30 + " token=supersecret123",
        "İ" * 30 + " Authorization: Bearer topsecret_token_99",
        "İ" * 30 + " https://user:urlpw@example.com/simple",
    ],
)
def test_redact_handles_case_expanding_unicode_prefixes(text: str) -> None:
    masked = core._redact(text)
    assert "***" in masked
    for secret in ("supersecret123", "topsecret_token_99", "urlpw"):
        assert secret not in masked


@pytest.mark.parametrize("raw", ["3.15.2+local\nfoo", "3.15.", ".3", "3..5"])
def test_version_tuple_rejects_malformed_and_multiline_suffixes(raw: str) -> None:
    assert version_tuple(raw) is None
