"""Core contract for the pre-install Python bootstrap.

This module is deliberately stdlib-only and importable on Python 3.9+.  The
package metadata requires 3.12+, and consumers copy this file into a first-run
entry point that may execute under an older system Python before the
application's dependencies exist so it can report ``python_too_old`` and
provision the pinned Python (``3.15`` by default) via ``--install-python``.
A consumer may raise ``BootstrapSpec.required`` to ask for a newer floor.
"""

from __future__ import annotations

import io
import keyword
import os
import re
import sys
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    import tarfile
    import zipfile
    from typing import IO

_LAZY_STDLIB = frozenset(
    {
        "hashlib",
        "hmac",
        "json",
        "platform",
        "shutil",
        "ssl",
        "subprocess",
        "tarfile",
        "zipfile",
    }
)


def _lazy(name: str) -> Any:
    """Import a stdlib module on first use and cache it in module globals."""

    cached = globals().get(name)
    if cached is not None:
        return cached
    if name == "urllib":
        # Populate urllib.error/parse/request together so monkeypatching
        # core.urllib.request works even when core.urllib is accessed first.
        import urllib.error
        import urllib.parse
        import urllib.request

        globals()["urllib"] = urllib
        return urllib
    module = __import__(name)
    globals()[name] = module
    return module


def __getattr__(name: str) -> Any:
    if name == "urllib" or name in _LAZY_STDLIB:
        return _lazy(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


Version = tuple[int, int, int]
Main = Callable[[list[str]], int]
Runner = Callable[[list[str], Path, dict[str, str], int], dict[str, Any]]
Probe = Callable[[str], "Version | None"]
Exec = Callable[[str, list[str], dict[str, str]], "int | None"]

REQUIRED: Version = (3, 12, 0)
PIN = "3.15"
# uv releases before this cannot resolve the pinned managed-Python build.
UV_MIN_FOR_PIN: Version = (0, 13, 0)
VENV_DIR = ".venv"
PYTHON_DIR = ".uv-python"
UV_BIN_DIR = ".uv-bin"
PIN_FILE = ".python-version"
UV_VERSION = "0.13.7"
UV_DOWNLOAD_BASE = "https://github.com/astral-sh/uv/releases/download"
UV_SHA256: dict[str, tuple[str, str]] = {
    "darwin-arm64": (
        "uv-aarch64-apple-darwin.tar.gz",
        "81b811b57e4624df7ed3aac148e0359100d9962f3d9dce00aec533dc2e086731",
    ),
    "darwin-x86_64": (
        "uv-x86_64-apple-darwin.tar.gz",
        "20c47e4c1f630b8abaff8c291fa9b9aa300fef92c4fbff95adf198b55287cda7",
    ),
    "linux-x86_64": (
        "uv-x86_64-unknown-linux-gnu.tar.gz",
        "c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83",
    ),
    "linux-aarch64": (
        "uv-aarch64-unknown-linux-gnu.tar.gz",
        "71279f8d3c67241e807b9d8db872d1bf541579fb9f08b7d1eb1682196d1e57dc",
    ),
    "windows-x86_64": (
        "uv-x86_64-pc-windows-msvc.zip",
        "0cdc5b38fe5a8168ed6a25814f5ba43c21d313dd3187314fccb37b7cec46e021",
    ),
    "windows-arm64": (
        "uv-aarch64-pc-windows-msvc.zip",
        "505d9e65e7692bac3ddf98c66754aa26c5050c409c184af30a881a0a72cc85e3",
    ),
}
_MAX_UV_ARCHIVE_BYTES = 128 * 1024 * 1024
_SYSTEM_CA_BUNDLES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)
_NO_UV_DOWNLOAD_ENV = "MCP_BOOTSTRAP_NO_UV_DOWNLOAD"
_STARTER_ENV_VAR = "MCP_BOOTSTRAP_STARTER"
_SH_NEXT_COMMAND = "./bootstrap.sh --install-python"
_PS1_NEXT_COMMAND = (
    "powershell -NoProfile -ExecutionPolicy Bypass -File .\\bootstrap.ps1 --install-python"
)
UV_INSTALL = (
    "uv is not installed. Install it from the official instructions, then "
    "re-run with --install-python: "
    "https://docs.astral.sh/uv/getting-started/installation/"
)
CARD_TEMPLATE = (
    "Set up needs a project-local Python {pin} on this computer (one-time "
    "download). Your system Python is not changed; a mismatched .venv is "
    "moved aside. Continue?"
)
CARD = CARD_TEMPLATE.format(pin=PIN)
REPAIR_CARD = (
    "The project environment is missing the app or MCP. Re-run with "
    "--install-python to repair it. Nothing has been downloaded. Continue?"
)


@dataclass(frozen=True)
class BootstrapSpec:
    """Application-specific settings for one bootstrap entry point."""

    app: str
    entrypoint: str = "first_run.py"
    env_var: str = "MCP_BOOTSTRAP_INTERPRETER"
    package_main: Main | None = None
    required: Version = REQUIRED
    pin: str = PIN
    install_args: tuple[str, ...] = ("-e", ".")
    requirements: tuple[str, ...] = ()
    build_requirements: tuple[str, ...] = ()
    verify_import: str | None = None
    card: str = CARD
    venv_dir: str = VENV_DIR
    python_dir: str = PYTHON_DIR
    pin_file: str = PIN_FILE
    uv_install: str = UV_INSTALL
    repair_card: str = REPAIR_CARD
    uv_bin_dir: str = UV_BIN_DIR
    download_uv: bool = True

    def __post_init__(self) -> None:
        if not self.app.strip():
            raise ValueError("app must not be empty")
        if not self.entrypoint.strip():
            raise ValueError("entrypoint must not be empty")
        if not self.env_var.strip():
            raise ValueError("env_var must not be empty")
        if (
            not self.venv_dir.strip()
            or not self.python_dir.strip()
            or not self.pin_file.strip()
            or not self.uv_bin_dir.strip()
        ):
            raise ValueError("venv_dir, python_dir, pin_file, and uv_bin_dir must not be empty")
        for field, value in (
            ("entrypoint", self.entrypoint),
            ("venv_dir", self.venv_dir),
            ("python_dir", self.python_dir),
            ("pin_file", self.pin_file),
            ("uv_bin_dir", self.uv_bin_dir),
        ):
            _require_project_path(field, value)
        if not isinstance(self.download_uv, bool):
            raise ValueError("download_uv must be a bool")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.env_var) is None:
            raise ValueError(f"env_var is not a valid environment name: {self.env_var!r}")
        object.__setattr__(self, "required", _spec_required(self.required))
        if re.fullmatch(r"\d+(?:\.\d+){0,2}", self.pin) is None:
            raise ValueError(f"pin must be a plain version: {self.pin!r}")
        pin_version = version_tuple(self.pin)
        if pin_version is None:
            raise ValueError(f"pin is not a version: {self.pin!r}")
        if pin_version < self.required:
            raise ValueError(f"pin {self.pin!r} is older than required {self.required!r}")
        if self.verify_import is not None and not _valid_module(self.verify_import):
            raise ValueError(f"verify_import is not a module: {self.verify_import!r}")
        object.__setattr__(self, "install_args", _spec_install_args(self.install_args))
        object.__setattr__(self, "requirements", _spec_requirements(self.requirements))
        object.__setattr__(
            self,
            "build_requirements",
            _spec_requirements(self.build_requirements, field="build_requirements"),
        )
        if not self.card.strip():
            raise ValueError("card must not be empty")
        if not self.repair_card.strip():
            raise ValueError("repair_card must not be empty")
        if self.card == CARD and self.pin != PIN:
            object.__setattr__(self, "card", CARD_TEMPLATE.format(pin=self.pin))


def _spec_required(values: object) -> Version:
    """Return ``values`` as a validated version tuple.

    Accepting a list keeps the constructor friendly; storing a tuple keeps the
    frozen dataclass actually immutable after validation.
    """

    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"required is not a version: {values!r}")
    parts = tuple(values)
    if len(parts) != 3 or any(
        not isinstance(part, int) or isinstance(part, bool) for part in parts
    ):
        raise ValueError(f"required is not a version: {values!r}")
    return cast("Version", parts)


def _spec_install_args(values: object) -> tuple[str, ...]:
    """Return ``values`` as a validated, immutable install-argument tuple."""

    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"install_args must be a sequence of strings: {values!r}")
    items = tuple(values)
    _require_project_install_args(items)
    return cast("tuple[str, ...]", items)


def _spec_requirements(values: object, *, field: str = "requirements") -> tuple[str, ...]:
    """Return hash-pinned requirement-file paths as an immutable tuple.

    Each entry is a project-relative path to a ``uv pip install
    --require-hashes -r`` input.  The project-path guard keeps the
    provisioning command inside the consumer's checkout.
    """

    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"{field} must be a sequence of paths: {values!r}")
    items = tuple(values)
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field} must be non-empty paths: {values!r}")
        _require_project_path(field, item)
    return cast("tuple[str, ...]", items)


def _valid_module(value: str) -> bool:
    parts = value.split(".")
    return bool(parts) and all(
        part.isidentifier() and not keyword.iskeyword(part) for part in parts
    )


def _escapes_project(value: str) -> bool:
    """True when ``value`` names a path outside the project root.

    ``PureWindowsPath`` is checked on every platform: a Unix-style rooted
    path such as ``/etc/passwd`` is not absolute on Windows and would
    otherwise pass ``Path.is_absolute()``.
    """

    posix = Path(value)
    windows = PureWindowsPath(value)
    return (
        posix.is_absolute()
        or windows.is_absolute()
        or bool(windows.drive)
        or bool(windows.root)
        or ".." in posix.parts
        or ".." in windows.parts
    )


def _require_project_path(field: str, value: str) -> None:
    if _escapes_project(value):
        raise ValueError(f"{field} must stay inside the project: {value!r}")


_RESERVED_LONG_FLAGS = frozenset(
    {
        "--target",
        "--prefix",
        "--root",
        "--python",
        "--system",
        "--break-system-packages",
    }
)
_VALUE_LONG_FLAGS = frozenset(
    {
        "--find-links",
        "--index-url",
        "--extra-index-url",
        "--requirement",
        "--constraint",
        "--config-setting",
        "--config-settings",
        "--config-settings-package",
        "--only-binary",
        "--no-binary",
        "--upgrade-strategy",
    }
)


_FILE_URL = re.compile(r"(?i)^(?:[a-z0-9.+-]+\+)?file:")


_RESERVED_SHORT_FLAGS = frozenset({"t", "p"})
_VALUE_SHORT_FLAGS = frozenset({"e", "r", "c", "b", "f", "i", "C"})


def _is_unsafe_install_value(value: str) -> bool:
    """True when an install value names a local file/VCS-file URL or escapes the project."""

    stripped = value.strip()
    if _FILE_URL.match(stripped) or _escapes_project(stripped):
        return True
    head, sep, tail = stripped.partition("@")
    if sep and "://" not in head:
        target = tail.strip()
        if _FILE_URL.match(target) or _escapes_project(target):
            return True
    return False


def _short_flag_problem(value: str) -> bool:
    """True when a short token redirects the install or embeds a path.

    A cluster such as ``-vt/tmp`` means ``-v -t /tmp``, so checking only the
    first letter is not enough.  Walk the cluster until a value-taking option.
    """

    cluster = value[1:]
    for idx, char in enumerate(cluster):
        if (
            char in ("/", "\\", ":")
            or cluster.startswith("..", idx)
            or cluster.lower().startswith("file:", idx)
        ):
            return True
        if char in _RESERVED_SHORT_FLAGS:
            return True
        if char in _VALUE_SHORT_FLAGS:
            tail = cluster[idx + 1 :]
            if not tail:
                return False
            if _is_unsafe_install_value(tail):
                return True
            if "=" in tail:
                return any(_is_unsafe_install_value(part) for part in tail.split("=")[1:])
            return False
    return "/" in cluster or "\\" in cluster or ".." in cluster


def _short_flag_expects_config_value(value: str) -> bool:
    """True when a short flag ends with ``-C`` expecting ``KEY=VALUE`` next."""

    cluster = value[1:]
    for idx, char in enumerate(cluster):
        if char in _VALUE_SHORT_FLAGS:
            return char == "C" and not cluster[idx + 1 :]
    return False


def _require_project_install_args(values: object) -> None:
    """Keep consumer-supplied install arguments inside the project.

    A bare flag is passed through, but a path-like value is rejected whether
    it is a separate entry (``-e ../app``), embedded in a long flag
    (``--find-links=/tmp/wheels``), or attached to a short flag (``-t/tmp``).
    Flags that redirect the install away from the project venv
    (``--target``, ``--prefix``, ``--root``, ``--python`` and their short
    forms) are rejected.  Non-path flags such as ``--index-url=...`` are left
    alone; credentials in them are redacted before reporting.
    """

    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"install_args must be a sequence of strings: {values!r}")
    expect_config_value = False
    for value in values:
        if not isinstance(value, str):
            raise ValueError(f"install_args must be strings: {value!r}")
        if expect_config_value:
            expect_config_value = False
            if _is_unsafe_install_value(value) or any(
                _is_unsafe_install_value(part) for part in value.split("=")[1:]
            ):
                raise ValueError(f"install_args must stay inside the project: {value!r}")
            if not value.startswith("-"):
                continue
        if value.startswith("-"):
            if value.startswith("--"):
                name = value.split("=", 1)[0]
                if name in _RESERVED_LONG_FLAGS:
                    raise ValueError(f"install_args must not redirect the install: {value!r}")
                if name in _VALUE_LONG_FLAGS and "=" not in value:
                    raise ValueError(f"install_args must pass {name} as {name}=VALUE: {value!r}")
                embedded = value.split("=")[1:]
            else:
                if _short_flag_problem(value):
                    raise ValueError(
                        f"install_args must not redirect or escape the project: {value!r}"
                    )
                expect_config_value = _short_flag_expects_config_value(value)
                embedded = []
            if any(_is_unsafe_install_value(part) for part in embedded):
                raise ValueError(f"install_args must stay inside the project: {value!r}")
            continue
        if _is_unsafe_install_value(value):
            raise ValueError(f"install_args must stay inside the project: {value!r}")


def version_tuple(text: object) -> Version | None:
    """Parse ``3.15.2`` or ``Python 3.15.2`` into a three-part version.

    Pre-release suffixes (``rc``, ``a``, ``b``, ``dev``) return ``None`` so a
    release candidate never satisfies the final-release floor.  A ``.post``
    or ``+local`` suffix is accepted as the same final version.
    """

    raw = str(text).strip()
    if raw.casefold().startswith("python"):
        raw = raw[6:].strip()
    if not raw:
        return None
    match = re.fullmatch(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)", raw)
    if match is None:
        return None
    major, minor, patch, suffix = match.groups()
    if suffix and not (suffix.startswith("+") or suffix.startswith(".post")):
        return None
    return (int(major), int(minor or 0), int(patch or 0))


def format_version(found: Version) -> str:
    """Render a parsed version as ``major.minor.patch``."""

    return ".".join(str(part) for part in found)


def required_text(required: Version = REQUIRED) -> str:
    """Render the full floor version, including the patch component."""

    return format_version(required)


def floor_text(required: Version = REQUIRED) -> str:
    """Render the human-facing floor, dropping a zero patch component."""

    major, minor, patch = required
    return f"{major}.{minor}" if patch == 0 else format_version(required)


def _venv_python_for_platform(root: Path, venv_dir: str, *, is_windows: bool) -> Path:
    if is_windows:
        return Path(root) / venv_dir / "Scripts" / "python.exe"
    return Path(root) / venv_dir / "bin" / "python"


def venv_python(root: Path, venv_dir: str = VENV_DIR) -> Path:
    """The interpreter a project-local venv writes on this platform."""

    return _venv_python_for_platform(root, venv_dir, is_windows=os.name == "nt")


_REDACT_PATTERNS: tuple[re.Pattern[str], ...] | None = None


def _get_redact_patterns() -> tuple[re.Pattern[str], ...]:
    """Compile and cache credential redaction regexes on first use."""

    global _REDACT_PATTERNS
    if _REDACT_PATTERNS is not None:
        return _REDACT_PATTERNS
    quoted_value = (
        r'(?:\\"(?:\\\\\\"|\\\\|\\[^"\\]|[^"\\])*\\"'
        r'|"(?:\\.|[^"\\])*"'
        r"|'(?:\\.|[^'\\])*')"
    )
    secret_value = rf"(?:{quoted_value}|\[[^\]\r\n]*\]|\S+)"
    secret_name_stem = (
        r"(?:tokens?|api[_-]?keys?|passwords?|passwd|secrets?|private[_-]?keys?|access[_-]?keys?)"
    )
    _REDACT_PATTERNS = (
        re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)\S*@"),
        re.compile(
            rf"(?i)((?:\\?[\"'])?(?<![A-Za-z0-9_-])(?:(?:proxy-)?authorization|(?:set-)?cookie)"
            rf"(?![A-Za-z0-9_-])(?:\\?[\"'])?\s*[:=]\s*){quoted_value}"
        ),
        re.compile(
            r"(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization\s*:\s*"
            r"(?:(?:basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[ \t]+)?)[^\r\n]+"
        ),
        re.compile(r"(?i)(?<![A-Za-z0-9_-])((?:set-)?cookie\s*:\s*)[^\r\n]+"),
        re.compile(rf"(?i)\b(bearer[ \t]+)(?:{quoted_value}|[A-Za-z0-9._~+/=-]{{8,}})"),
        re.compile(
            rf"(?i)((?:\\?[\"'])?(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*{secret_name_stem}[A-Za-z0-9_-]*"
            rf"(?:\\?[\"'])?)(\s*[=:]\s*){secret_value}"
        ),
        re.compile(
            rf"(?i)((?<![A-Za-z0-9_-])--[A-Za-z0-9_-]*{secret_name_stem}[A-Za-z0-9_-]*)([ \t]+)"
            rf"{secret_value}"
        ),
        re.compile(
            r"(?i)((?<![A-Za-z0-9_-])(?:password|passwd|api[_-]?key|access[_-]?key|private[_-]?key)"
            rf"(?![A-Za-z0-9_-]))([ \t]+)(?![=:])(?:{quoted_value}|\S+)"
        ),
        re.compile(
            rf"(?i)((?<![A-Za-z0-9_-])[A-Za-z0-9_-]*{secret_name_stem}[A-Za-z0-9_-]*)([=:])(.+)$",
            re.DOTALL,
        ),
        re.compile(rf"(?i)^--[A-Za-z0-9_-]*{secret_name_stem}[A-Za-z0-9_-]*$"),
    )
    return _REDACT_PATTERNS


def _redact(text: str) -> str:
    """Mask credentials that a tool may echo into diagnostics.

    Covers URL userinfo (including passwords containing ``/`` or ``@``),
    ``Authorization``/``Proxy-Authorization``/``Cookie``/``Set-Cookie`` headers
    (HTTP lines, JSON/dict representations, and multi-parameter schemes), bare
    or quoted bearer tokens, ``key=value`` / ``"key": "value"`` pairs
    (including CamelCase, plural, and JSON-escaped keys), and space-delimited
    secret flags or ``.netrc``-style entries.  Over-redacting is preferred to
    leaking.
    """

    (
        cred_url,
        auth_quoted,
        auth_line,
        cookie_line,
        bearer_token,
        secret_field,
        secret_flag,
        secret_space,
        _arg_assign,
        _flag_only,
    ) = _get_redact_patterns()
    text = cred_url.sub(r"\1***@", text)
    text = auth_quoted.sub(r"\1***", text)
    text = auth_line.sub(r"\1***", text)
    text = cookie_line.sub(r"\1***", text)
    text = bearer_token.sub(r"\1***", text)
    text = secret_field.sub(r"\1\2***", text)
    text = secret_flag.sub(r"\1\2***", text)
    return secret_space.sub(r"\1\2***", text)


def _redact_command(command: list[str]) -> list[str]:
    """Redact credentials in argv tokens, including multi-word and split flag values."""

    patterns = _get_redact_patterns()
    secret_arg_assign = patterns[8]
    secret_flag_only = patterns[9]
    redacted: list[str] = []
    mask_next = False
    for part in command:
        if mask_next:
            redacted.append("***")
            mask_next = False
            continue
        masked = _redact(part)
        masked = secret_arg_assign.sub(r"\1\2***", masked)
        redacted.append(masked)
        if secret_flag_only.match(part):
            mask_next = True
    return redacted


def run_command(command: list[str], cwd: Path, env: dict[str, str], timeout: int) -> dict[str, Any]:
    """Run one provisioning step. Never raises for a missing or slow tool."""

    if not command:
        return {"returncode": 2, "stdout": "", "stderr": "empty command"}

    subprocess_mod = _lazy("subprocess")
    try:
        done = subprocess_mod.run(
            command,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess_mod.SubprocessError) as exc:
        return {"returncode": 1, "stdout": "", "stderr": _redact(str(exc))[-2000:]}
    return {
        "returncode": done.returncode,
        "stdout": _redact(done.stdout or "")[-2000:],
        "stderr": _redact(done.stderr or "")[-2000:],
    }


def interpreter_version(exe: str | Path) -> Version | None:
    """Version of another interpreter, without importing the application."""

    path = Path(exe)
    if not path.is_file():
        return None
    result = run_command(
        [str(path), "-V"],
        path.parent,
        dict(os.environ),
        30,
    )
    if result.get("returncode") != 0:
        return None
    return version_tuple(result.get("stdout", "")) or version_tuple(result.get("stderr", ""))


def _move_aside(path: Path, *, rename: Callable[[Path, Path], None] | None = None) -> Path:
    """Keep a venv from another version or a broken run instead of deleting it."""

    backup = path.with_name(path.name + ".previous")
    index = 1
    while backup.exists() or backup.is_symlink():
        backup = path.with_name(path.name + f".previous-{index}")
        index += 1
    if rename is None:
        path.rename(backup)
    else:
        rename(path, backup)
    return backup


def _verify_command(
    python: Path, spec: BootstrapSpec, *, emit_version: bool = False
) -> list[str] | None:
    module = spec.verify_import
    if module is None:
        return None
    if emit_version:
        code = (
            "import sys, importlib; "
            "print(sys.version.split()[0]); "
            f"importlib.import_module({module!r})"
        )
    else:
        code = f"import importlib; importlib.import_module({module!r})"
    # ``-I`` implies ``-P`` and also drops PYTHONPATH/user site: only the target
    # interpreter's own site-packages may satisfy the import.  Without this, a
    # flat package at the project root imports through the cwd on sys.path, the
    # check passes, and the repair install never runs.
    return [str(python), "-I", "-P", "-c", code]


def _installed(
    python: Path,
    spec: BootstrapSpec,
    root: Path,
    env: dict[str, str],
    run: Runner,
) -> bool:
    command = _verify_command(python, spec)
    if command is None:
        return True
    result = run(command, root, env, 60)
    return result.get("returncode") == 0


def _step(command: list[str], result: dict[str, Any]) -> dict[str, Any]:
    return {
        "command": _redact_command(command),
        "returncode": result.get("returncode"),
        "stderr": _redact(str(result.get("stderr", "")))[-2000:],
    }


_EXIT_CODES: dict[str | None, int] = {
    None: 0,
    "python_flag_missing": 2,
    "python_too_old": 3,
    "needs_uv": 4,
    "provision_failed": 5,
    "venv_locked": 5,
    "pin_write_failed": 5,
    "verify_import_failed": 5,
    "build_requirements_failed": 5,
    "runtime_requirements_failed": 5,
    "needs_install": 6,
    "missing_continuation": 7,
    "exec_failed": 8,
}


def _is_linux_glibc() -> bool:
    """True when the Linux host uses glibc rather than musl or another libc."""

    confstr = getattr(os, "confstr", None)
    if callable(confstr):
        try:
            value = confstr("CS_GNU_LIBC_VERSION")
        except (OSError, ValueError):
            value = None
        if isinstance(value, str) and value and "glibc" in value.lower():
            return True
    libc_name, _ = _lazy("platform").libc_ver()
    return str(libc_name).lower() == "glibc"


def _platform_key_for(
    sys_platform: str, machine: str, *, is_linux_glibc: bool = True
) -> str | None:
    """Map OS platform, CPU machine, and Linux glibc status to a ``UV_SHA256`` key."""

    plat = sys_platform.lower()
    arch = machine.lower()
    if plat == "darwin":
        if arch in {"arm64", "aarch64"}:
            return "darwin-arm64"
        if arch in {"x86_64", "amd64"}:
            return "darwin-x86_64"
        return None
    if plat.startswith("linux"):
        if not is_linux_glibc:
            return None
        if arch in {"x86_64", "amd64"}:
            return "linux-x86_64"
        if arch in {"aarch64", "arm64"}:
            return "linux-aarch64"
        return None
    if plat == "win32":
        if arch in {"x86_64", "amd64"}:
            return "windows-x86_64"
        if arch in {"arm64", "aarch64"}:
            return "windows-arm64"
        return None
    return None


def _current_platform_key() -> str | None:
    """Return the pinned uv release platform key for the current OS and CPU."""

    plat = str(sys.platform)
    machine = str(_lazy("platform").machine())
    is_glibc = _is_linux_glibc() if plat.lower().startswith("linux") else False
    return _platform_key_for(plat, machine, is_linux_glibc=is_glibc)


# ---------------------------------------------------------------------------
# uv discovery, version caching, and SHA-256-verified pinned acquisition
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ResolvedUv:
    """Discovered or downloaded ``uv`` executable with its cached version probe."""

    path: str
    version: Version | None = None
    version_known: bool = False


def _uv_version(run: Runner, uv: str | None, root: Path, env: dict[str, str]) -> Version | None:
    """Return the installed uv version, or None when it cannot be determined."""

    if uv is None:
        return None
    result = run([uv, "--version"], root, env, 10)
    match = re.search(
        r"(\d+)\.(\d+)\.(\d+)",
        str(result.get("stdout", "")) + str(result.get("stderr", "")),
    )
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _uv_executable_candidates(
    root: Path | None,
    uv_bin_dir: str,
    *,
    env: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
) -> list[str]:
    windows = (os.name == "nt") if is_windows is None else is_windows
    environ = os.environ if env is None else env
    exe_name = "uv.exe" if windows else "uv"
    candidates: list[str] = []
    seen: set[str] = set()

    def add(path: str | Path | None) -> None:
        if not path:
            return
        text = str(path)
        if text not in seen:
            seen.add(text)
            candidates.append(text)

    if root is not None:
        local_uv = Path(root) / uv_bin_dir / exe_name
        if local_uv.is_file() and os.access(local_uv, os.X_OK):
            add(local_uv)

    which_uv = _lazy("shutil").which("uv")
    if which_uv:
        add(which_uv)

    home = Path.home()
    fallback_paths: list[Path]
    if windows:
        fallback_paths = [
            home / ".local" / "bin" / "uv.exe",
            home / ".cargo" / "bin" / "uv.exe",
        ]
        local = environ.get("LOCALAPPDATA")
        if local:
            fallback_paths.extend(
                [
                    Path(local) / "uv" / "uv.exe",
                    Path(local) / "Microsoft" / "WinGet" / "Links" / "uv.exe",
                ]
            )
    else:
        fallback_paths = [
            home / ".local" / "bin" / "uv",
            home / ".cargo" / "bin" / "uv",
        ]

    for candidate in fallback_paths:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            add(candidate)

    return candidates


def _discover_uv(
    root: Path | None,
    uv_bin_dir: str,
    *,
    min_version: Version | None,
    run: Runner,
    env: dict[str, str],
    is_windows: bool,
) -> _ResolvedUv | None:
    """Locate a usable ``uv`` candidate and cache any version probe performed."""

    candidates = _uv_executable_candidates(root, uv_bin_dir, env=env, is_windows=is_windows)
    if not candidates:
        return None
    if min_version is None or len(candidates) == 1 or not Path(candidates[0]).is_file():
        return _ResolvedUv(path=candidates[0])
    first_version: Version | None = None
    for index, candidate in enumerate(candidates):
        version = _uv_version(run, candidate, Path(candidate).parent, env)
        if index == 0:
            first_version = version
        if version is not None and version >= min_version:
            return _ResolvedUv(path=candidate, version=version, version_known=True)
    return _ResolvedUv(path=candidates[0], version=first_version, version_known=True)


def find_uv(
    root: Path | None = None,
    *,
    uv_bin_dir: str = UV_BIN_DIR,
    min_version: Version | None = UV_MIN_FOR_PIN,
) -> str | None:
    """Find uv without installing or downloading anything.

    Checks ``root / uv_bin_dir``, ``PATH``, and standard user-local install
    directories.  When multiple executables exist and ``min_version`` is set,
    prefers the first candidate meeting ``min_version``.
    """

    found = _discover_uv(
        root,
        uv_bin_dir,
        min_version=min_version,
        run=run_command,
        env=dict(os.environ),
        is_windows=os.name == "nt",
    )
    return found.path if found is not None else None


def _pin_needs_uv_min(spec: BootstrapSpec) -> bool:
    pin_version = version_tuple(spec.pin)
    default_pin = version_tuple(PIN)
    return pin_version is not None and default_pin is not None and pin_version >= default_pin


def _read_capped_stream(stream: IO[bytes], *, label: str = "extracted binary") -> bytes:
    """Read ``stream`` in 64 KiB chunks, aborting above ``_MAX_UV_ARCHIVE_BYTES``."""

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_UV_ARCHIVE_BYTES:
            raise ValueError(f"{label} exceeds {_MAX_UV_ARCHIVE_BYTES} bytes limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _fallback_ssl_context(
    exc: Exception,
    *,
    env: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
    ca_bundles: tuple[str, ...] = _SYSTEM_CA_BUNDLES,
) -> Any | None:
    """Return a system-CA SSLContext for POSIX Pythons lacking default CA config."""

    ssl_mod = _lazy("ssl")
    if not isinstance(getattr(exc, "reason", None), ssl_mod.SSLCertVerificationError):
        return None
    if os.name == "nt" if is_windows is None else is_windows:
        return None
    paths = ssl_mod.get_default_verify_paths()
    if paths.cafile is not None or paths.capath is not None:
        return None
    active_env = os.environ if env is None else env
    if active_env.get(paths.openssl_cafile_env) or active_env.get(paths.openssl_capath_env):
        return None
    for candidate in ca_bundles:
        if Path(candidate).is_file():
            return ssl_mod.create_default_context(cafile=candidate)
    return None


def _download_https(
    url: str,
    timeout: int,
    *,
    env: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
    ca_bundles: tuple[str, ...] = _SYSTEM_CA_BUNDLES,
) -> bytes:
    """Download an HTTPS URL into memory up to ``_MAX_UV_ARCHIVE_BYTES``."""

    urllib_mod = _lazy("urllib")
    parsed = urllib_mod.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise ValueError(f"refusing non-HTTPS download URL: {url!r}")
    request = urllib_mod.request.Request(url, headers={"User-Agent": "python-mcp-bootstrap"})
    # Scheme is explicitly validated above to be https:// only.
    try:
        with urllib_mod.request.urlopen(request, timeout=timeout) as response:
            return _read_capped_stream(response, label="downloaded archive")
    except urllib_mod.error.URLError as exc:
        ctx = _fallback_ssl_context(
            exc,
            env=env,
            is_windows=is_windows,
            ca_bundles=ca_bundles,
        )
        if ctx is None:
            raise
        with urllib_mod.request.urlopen(request, timeout=timeout, context=ctx) as response:
            return _read_capped_stream(response, label="downloaded archive")


def _extract_tar_uv_bytes(archive_bytes: bytes, binary_name: str) -> bytes:
    tarfile_mod = _lazy("tarfile")
    with tarfile_mod.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        matches: list[tarfile.TarInfo] = []
        for member in tar.getmembers():
            if _escapes_project(member.name):
                raise ValueError(f"unsafe archive member path: {member.name!r}")
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise ValueError(f"unsafe archive entry type: {member.name!r}")
            if member.size < 0 or member.size > _MAX_UV_ARCHIVE_BYTES:
                raise ValueError(f"archive member exceeds size limit: {member.name!r}")
            if member.isreg() and PurePosixPath(member.name).name == binary_name:
                matches.append(member)
        if len(matches) != 1:
            raise ValueError(f"expected single {binary_name!r} in archive, found {len(matches)}")
        extracted = tar.extractfile(matches[0])
        if extracted is None:
            raise ValueError(f"unable to read {binary_name!r} from archive")
        with extracted:
            return _read_capped_stream(extracted)


def _extract_zip_uv_bytes(archive_bytes: bytes, binary_name: str) -> bytes:
    zipfile_mod = _lazy("zipfile")
    with zipfile_mod.ZipFile(io.BytesIO(archive_bytes), mode="r") as archive:
        matches: list[zipfile.ZipInfo] = []
        for info in archive.infolist():
            normalized = info.filename.replace("\\", "/")
            if _escapes_project(normalized):
                raise ValueError(f"unsafe archive member path: {info.filename!r}")
            posix_mode = (info.external_attr >> 16) & 0o170000
            if posix_mode == 0o120000:
                raise ValueError(f"unsafe symlink entry in archive: {info.filename!r}")
            if info.file_size > _MAX_UV_ARCHIVE_BYTES:
                raise ValueError(f"archive member exceeds size limit: {info.filename!r}")
            if not info.is_dir() and PurePosixPath(normalized).name == binary_name:
                matches.append(info)
        if len(matches) != 1:
            raise ValueError(f"expected single {binary_name!r} in archive, found {len(matches)}")
        with archive.open(matches[0], mode="r") as extracted:
            return _read_capped_stream(extracted)


def _safe_extract_uv(
    archive_bytes: bytes,
    archive_name: str,
    dest_dir: Path,
    *,
    is_windows: bool,
) -> Path:
    """Safely validate and extract only ``uv``/``uv.exe`` into ``dest_dir``."""

    binary_name = "uv.exe" if is_windows else "uv"
    if archive_name.endswith(".tar.gz"):
        binary_bytes = _extract_tar_uv_bytes(archive_bytes, binary_name)
    elif archive_name.endswith(".zip"):
        binary_bytes = _extract_zip_uv_bytes(archive_bytes, binary_name)
    else:
        raise ValueError(f"unsupported uv archive format: {archive_name!r}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / binary_name
    temporary = dest_dir / f".{binary_name}.{os.getpid()}.tmp"
    try:
        temporary.write_bytes(binary_bytes)
        if not is_windows:
            temporary.chmod(0o755)
        os.replace(temporary, target)
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise
    return target


def _install_pinned_uv(
    root: Path,
    spec: BootstrapSpec,
    host: _Host,
    steps: list[dict[str, Any]],
    *,
    manifest: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[_ResolvedUv | None, str | None]:
    """Download, SHA-256 verify, and extract the pinned ``uv`` binary."""

    effective_manifest = manifest if manifest is not None else host.uv_manifest
    platform_key = host.platform_key()
    if platform_key is None or platform_key not in effective_manifest:
        return None, f"unsupported platform for pinned uv download: {platform_key!r}"
    archive_name, expected_sha256 = effective_manifest[platform_key]
    url = f"{UV_DOWNLOAD_BASE}/{UV_VERSION}/{archive_name}"
    download_cmd = ["download-uv", url]
    hashlib_mod = _lazy("hashlib")
    hmac_mod = _lazy("hmac")
    tarfile_mod = _lazy("tarfile")
    zipfile_mod = _lazy("zipfile")
    urllib_mod = _lazy("urllib")
    try:
        archive_bytes = host.download(url, 120)
        actual_sha256 = hashlib_mod.sha256(archive_bytes).hexdigest()
        if not hmac_mod.compare_digest(actual_sha256, expected_sha256):
            raise ValueError(
                f"SHA-256 mismatch for {archive_name}: expected {expected_sha256}, got {actual_sha256}"
            )
        installed = _safe_extract_uv(
            archive_bytes,
            archive_name,
            root / spec.uv_bin_dir,
            is_windows=platform_key.startswith("windows-"),
        )
    except (
        OSError,
        ValueError,
        tarfile_mod.TarError,
        zipfile_mod.BadZipFile,
        urllib_mod.error.URLError,
    ) as exc:
        detail = _redact(str(exc))
        steps.append(_step(download_cmd, {"returncode": 1, "stderr": detail}))
        return None, detail
    steps.append(_step(download_cmd, {"returncode": 0, "stderr": ""}))
    return (
        _ResolvedUv(path=str(installed), version=version_tuple(UV_VERSION), version_known=True),
        None,
    )


class _UvResolver:
    """Resolve ``uv``, acquire a pinned copy when allowed, and cache its version."""

    def __init__(
        self,
        root: Path,
        spec: BootstrapSpec,
        host: _Host,
        *,
        uv_pinned: bool = False,
        manifest: Mapping[str, tuple[str, str]] | None = None,
    ) -> None:
        self._root = root
        self._spec = spec
        self._host = host
        self._uv_pinned = uv_pinned
        self._manifest: Mapping[str, tuple[str, str]] = (
            manifest if manifest is not None else host.uv_manifest
        )

    def can_download(self) -> bool:
        if self._uv_pinned or not self._spec.download_uv:
            return False
        disabled = self._host.env.get(_NO_UV_DOWNLOAD_ENV, "").strip().lower()
        if disabled in {"1", "true", "yes"}:
            return False
        platform_key = self._host.platform_key()
        return platform_key is not None and platform_key in self._manifest

    def _ensure_version(self, resolved: _ResolvedUv) -> _ResolvedUv:
        if resolved.version_known:
            return resolved
        version = _uv_version(self._host.run, resolved.path, self._root, dict(self._host.env))
        return _ResolvedUv(path=resolved.path, version=version, version_known=True)

    def _install_or_fail(self, steps: list[dict[str, Any]]) -> _ResolvedUv | _Outcome:
        installed, download_error = _install_pinned_uv(
            self._root, self._spec, self._host, steps, manifest=self._manifest
        )
        if installed is None:
            return _provision_failure(
                "provision_failed", self._spec, detail=download_error, steps=steps
            )
        return installed

    def resolve(self, *, need_venv: bool, steps: list[dict[str, Any]]) -> _ResolvedUv | _Outcome:
        min_version = UV_MIN_FOR_PIN if (need_venv and _pin_needs_uv_min(self._spec)) else None
        resolved = self._host.find_uv(self._root, self._spec.uv_bin_dir, min_version=min_version)
        if resolved is None:
            if not self.can_download():
                return _provision_failure("needs_uv", self._spec, tip=self._spec.uv_install)
            return self._install_or_fail(steps)

        if min_version is not None and self.can_download():
            resolved = self._ensure_version(resolved)
            if resolved.version is not None and resolved.version < min_version:
                return self._install_or_fail(steps)

        return resolved

    def upgrade_tip(self, resolved: _ResolvedUv) -> str | None:
        if not _pin_needs_uv_min(self._spec):
            return None
        probed = self._ensure_version(resolved)
        if probed.version is None or probed.version >= UV_MIN_FOR_PIN:
            return None
        return (
            f"installed uv reports {format_version(probed.version)}, which may not resolve "
            "the pinned Python build. Run `uv self update`, or pass --python with an "
            "interpreter that is already installed."
        )


class _Host(Protocol):
    """Internal seam for process and OS dependencies."""

    @property
    def env(self) -> MutableMapping[str, str]: ...

    @property
    def executable(self) -> str: ...

    @property
    def current_version(self) -> Version: ...

    @property
    def is_windows(self) -> bool: ...

    @property
    def uv_manifest(self) -> Mapping[str, tuple[str, str]]: ...

    def venv_python(self, root: Path, venv_dir: str) -> Path: ...

    def find_uv(
        self,
        root: Path | None = None,
        uv_bin_dir: str = UV_BIN_DIR,
        *,
        min_version: Version | None = UV_MIN_FOR_PIN,
    ) -> _ResolvedUv | None: ...

    def platform_key(self) -> str | None: ...

    def download(self, url: str, timeout: int) -> bytes: ...

    def run(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]: ...

    def probe(self, exe: str) -> Version | None: ...

    def probe_and_verify(
        self, python: Path, spec: BootstrapSpec, root: Path, env: dict[str, str]
    ) -> tuple[Version | None, bool]: ...

    def exec(self, path: str, argv: list[str], env: dict[str, str]) -> int | None: ...

    def rename(self, src: Path, dst: Path) -> None: ...

    def emit_report(self, payload: dict[str, Any]) -> None: ...


class _RealHost:
    """Production stdlib adapter for ``_Host``."""

    @property
    def env(self) -> MutableMapping[str, str]:
        return os.environ

    @property
    def executable(self) -> str:
        return sys.executable

    @property
    def current_version(self) -> Version:
        info = sys.version_info
        if info.releaselevel == "final":
            return (info.major, info.minor, info.micro)
        return version_tuple(sys.version.split()[0]) or (0, 0, 0)

    @property
    def is_windows(self) -> bool:
        return os.name == "nt"

    @property
    def uv_manifest(self) -> Mapping[str, tuple[str, str]]:
        return UV_SHA256

    def venv_python(self, root: Path, venv_dir: str) -> Path:
        return venv_python(root, venv_dir)

    def find_uv(
        self,
        root: Path | None = None,
        uv_bin_dir: str = UV_BIN_DIR,
        *,
        min_version: Version | None = UV_MIN_FOR_PIN,
    ) -> _ResolvedUv | None:
        return _discover_uv(
            root,
            uv_bin_dir,
            min_version=min_version,
            run=self.run,
            env=dict(self.env),
            is_windows=self.is_windows,
        )

    def platform_key(self) -> str | None:
        return _current_platform_key()

    def download(self, url: str, timeout: int) -> bytes:
        return _download_https(url, timeout, env=self.env, is_windows=self.is_windows)

    def run(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        return run_command(command, cwd, env, timeout)

    def probe(self, exe: str) -> Version | None:
        return interpreter_version(exe)

    def probe_and_verify(
        self, python: Path, spec: BootstrapSpec, root: Path, env: dict[str, str]
    ) -> tuple[Version | None, bool]:
        if not python.is_file():
            return (None, False)
        command = _verify_command(python, spec, emit_version=True)
        if command is None:
            found = self.probe(str(python))
            return (found, bool(found and found >= spec.required))
        # Fuse version probe and isolated import check into a single -I -P subprocess.
        result = self.run(command, root, env, 60)
        stdout_lines = str(result.get("stdout", "")).splitlines()
        found = version_tuple(stdout_lines[0]) if stdout_lines else None
        if found is None:
            # Fall back to -V if -P is rejected (Python <3.11) or import output obscured line 1.
            found = self.probe(str(python))
        verified = bool(found and found >= spec.required and result.get("returncode") == 0)
        return (found, verified)

    def exec(self, path: str, argv: list[str], env: dict[str, str]) -> int | None:
        return _default_exec(path, argv, env)

    def rename(self, src: Path, dst: Path) -> None:
        src.rename(dst)

    def emit_report(self, payload: dict[str, Any]) -> None:
        sys.stdout.write(_lazy("json").dumps(payload, indent=2) + "\n")


class _HostOverrides:
    """Layer legacy keyword overrides onto a ``_Host`` adapter."""

    def __init__(
        self,
        base: _Host,
        *,
        exec_fn: Exec | None = None,
        run: Runner | None = None,
        uv: str | None = None,
        probe: Probe | None = None,
        current: Version | None = None,
    ) -> None:
        self._base = base
        self._exec_fn = exec_fn
        self._run = run
        self._uv = uv
        self._probe = probe
        self._current = current

    @property
    def env(self) -> MutableMapping[str, str]:
        return self._base.env

    @property
    def executable(self) -> str:
        return self._base.executable

    @property
    def current_version(self) -> Version:
        return self._current if self._current is not None else self._base.current_version

    @property
    def is_windows(self) -> bool:
        return self._base.is_windows

    @property
    def uv_manifest(self) -> Mapping[str, tuple[str, str]]:
        return self._base.uv_manifest

    def venv_python(self, root: Path, venv_dir: str) -> Path:
        return self._base.venv_python(root, venv_dir)

    def find_uv(
        self,
        root: Path | None = None,
        uv_bin_dir: str = UV_BIN_DIR,
        *,
        min_version: Version | None = UV_MIN_FOR_PIN,
    ) -> _ResolvedUv | None:
        if self._uv:
            return _ResolvedUv(path=self._uv)
        return self._base.find_uv(root, uv_bin_dir, min_version=min_version)

    def platform_key(self) -> str | None:
        return self._base.platform_key()

    def download(self, url: str, timeout: int) -> bytes:
        return self._base.download(url, timeout)

    def run(
        self, command: list[str], cwd: Path, env: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        if self._run is not None:
            return self._run(command, cwd, env, timeout)
        return self._base.run(command, cwd, env, timeout)

    def probe(self, exe: str) -> Version | None:
        if self._probe is not None:
            return self._probe(exe)
        return self._base.probe(exe)

    def probe_and_verify(
        self, python: Path, spec: BootstrapSpec, root: Path, env: dict[str, str]
    ) -> tuple[Version | None, bool]:
        if self._probe is None and self._run is None:
            return self._base.probe_and_verify(python, spec, root, env)
        found = self.probe(str(python))
        if not found or found < spec.required:
            return (found, False)
        return (found, _installed(python, spec, root, env, self.run))

    def exec(self, path: str, argv: list[str], env: dict[str, str]) -> int | None:
        if self._exec_fn is not None:
            return self._exec_fn(path, argv, env)
        return self._base.exec(path, argv, env)

    def rename(self, src: Path, dst: Path) -> None:
        self._base.rename(src, dst)

    def emit_report(self, payload: dict[str, Any]) -> None:
        self._base.emit_report(payload)


def _resolve_host(
    host: _Host | None,
    *,
    exec_fn: Exec | None = None,
    run: Runner | None = None,
    uv: str | None = None,
    probe: Probe | None = None,
    current: Version | None = None,
) -> _Host:
    base: _Host = host if host is not None else _RealHost()
    if any(item is not None for item in (exec_fn, run, uv, probe, current)):
        return _HostOverrides(
            base,
            exec_fn=exec_fn,
            run=run,
            uv=uv,
            probe=probe,
            current=current,
        )
    return base


@dataclass(frozen=True)
class _Outcome:
    """Complete, credential-redacted result of a bootstrap or provisioning pass."""

    code: int
    payload: dict[str, Any]

    def emit(self, host: _Host) -> int:
        host.emit_report(self.payload)
        return self.code


@dataclass(frozen=True)
class _VenvState:
    """Single-pass inspection of a project-local ``.venv``."""

    python: Path
    status: str
    version: Version | None = None


def _sanitize_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for entry in steps:
        command = entry.get("command")
        sanitized.append(
            {
                "command": _redact_command([str(part) for part in command])
                if isinstance(command, list)
                else [],
                "returncode": entry.get("returncode"),
                "stderr": _redact(str(entry.get("stderr", "")))[-2000:],
            }
        )
    return sanitized


def _outcome(reason: str | None, spec: BootstrapSpec, **fields: object) -> _Outcome:
    """Assemble one redacted report payload and bind its contract exit code."""

    ok = reason is None
    payload: dict[str, Any] = {
        "ok": ok,
        "installed": ok,
        "app": spec.app,
        "reason": reason,
    }
    payload.update(fields)
    if isinstance(payload.get("detail"), str):
        payload["detail"] = _redact(payload["detail"])
    if isinstance(payload.get("steps"), list):
        payload["steps"] = _sanitize_steps(payload["steps"])
    return _Outcome(code=_EXIT_CODES[reason], payload=payload)


def _inspect_venv(root: Path, spec: BootstrapSpec, host: _Host) -> _VenvState:
    python = host.venv_python(root, spec.venv_dir)
    if not python.is_file():
        return _VenvState(python=python, status="missing_or_mismatch")
    found, verified = host.probe_and_verify(python, spec, root, dict(host.env))
    if not found or found < spec.required:
        return _VenvState(python=python, status="missing_or_mismatch", version=found)
    if verified:
        return _VenvState(python=python, status="ready", version=found)
    return _VenvState(python=python, status="needs_repair", version=found)


def _provision_failure(
    reason: str,
    spec: BootstrapSpec,
    *,
    tip: str | None = None,
    **extra: object,
) -> _Outcome:
    fields: dict[str, object] = {"card": spec.card, **extra}
    if tip is not None:
        fields["tip"] = tip
    return _outcome(reason, spec, **fields)


def _provision_outcome(
    root: Path,
    spec: BootstrapSpec,
    host: _Host,
    *,
    venv_state: _VenvState | None = None,
    uv_pinned: bool = False,
) -> _Outcome:
    root = Path(root)
    state = venv_state if venv_state is not None else _inspect_venv(root, spec, host)
    python = state.python
    venv_path = root / spec.venv_dir
    steps: list[dict[str, Any]] = []

    if state.status == "ready" and state.version is not None:
        return _outcome(
            None,
            spec,
            interpreter=str(python),
            python_version=format_version(state.version),
            ran_install=False,
            steps=steps,
        )

    need_venv = state.status != "needs_repair"

    for req_files, failure_reason, label in (
        (spec.build_requirements, "build_requirements_failed", "build"),
        (spec.requirements, "runtime_requirements_failed", "runtime"),
    ):
        if req_files:
            missing = [req for req in req_files if not (root / req).is_file()]
            if missing:
                return _provision_failure(
                    failure_reason,
                    spec,
                    detail=f"missing {label} requirements file(s): {', '.join(missing)}",
                    steps=steps,
                )

    uv_resolver = _UvResolver(root, spec, host, uv_pinned=uv_pinned)
    uv_result = uv_resolver.resolve(need_venv=need_venv, steps=steps)
    if isinstance(uv_result, _Outcome):
        return uv_result
    resolved_uv = uv_result
    uv = resolved_uv.path

    def fail_provision(**extra: object) -> _Outcome:
        return _provision_failure(
            "provision_failed",
            spec,
            tip=uv_resolver.upgrade_tip(resolved_uv),
            steps=steps,
            **extra,
        )

    if need_venv and (venv_path.exists() or venv_path.is_symlink()):
        try:
            _move_aside(venv_path, rename=host.rename)
        except OSError as exc:
            return _provision_failure("venv_locked", spec, detail=str(exc), steps=steps)

    env = dict(host.env)
    env["UV_PYTHON_INSTALL_DIR"] = str(root / spec.python_dir)
    env["UV_PYTHON_DOWNLOADS"] = "automatic"
    env["UV_PYTHON_PREFERENCE"] = "only-managed"
    env["UV_NO_PROGRESS"] = "1"

    if need_venv:
        for command, timeout in (
            ([uv, "python", "install", spec.pin], 600),
            ([uv, "venv", spec.venv_dir, "--python", spec.pin], 300),
        ):
            result = host.run(command, root, env, timeout)
            steps.append(_step(command, result))
            if result.get("returncode") != 0:
                return fail_provision()

    for req_files, failure_reason in (
        (spec.build_requirements, "build_requirements_failed"),
        (spec.requirements, "runtime_requirements_failed"),
    ):
        if not req_files:
            continue
        req_command = [
            uv,
            "pip",
            "install",
            "--require-hashes",
            *[part for requirement in req_files for part in ("-r", requirement)],
            "--python",
            str(python),
        ]
        result = host.run(req_command, root, env, 600)
        steps.append(_step(req_command, result))
        if result.get("returncode") != 0:
            return _provision_failure(failure_reason, spec, steps=steps)

    extra_install_args: list[str] = []
    if (spec.requirements or spec.build_requirements) and "--no-deps" not in spec.install_args:
        extra_install_args.append("--no-deps")
    if spec.build_requirements and "--no-build-isolation" not in spec.install_args:
        extra_install_args.append("--no-build-isolation")

    install_command = [
        uv,
        "pip",
        "install",
        "--python",
        str(python),
        *extra_install_args,
        *spec.install_args,
    ]
    result = host.run(install_command, root, env, 600)
    steps.append(_step(install_command, result))
    if result.get("returncode") != 0:
        return fail_provision()

    verify_command = _verify_command(python, spec)
    if verify_command is not None:
        result = host.run(verify_command, root, env, 60)
        steps.append(_step(verify_command, result))
        if result.get("returncode") != 0:
            return fail_provision()

    found = host.probe(str(python))
    if not found or found < spec.required:
        return fail_provision(python_version=None)

    # Only a run that installed the pin may advance ``.python-version``.  On a
    # reuse/repair path the existing interpreter is already good, so writing
    # ``spec.pin`` would point a future offline run at an interpreter that was
    # never downloaded.
    if need_venv:
        pin_path = root / spec.pin_file
        wanted = spec.pin + "\n"
        temporary = pin_path.with_name(f".{pin_path.name}.{os.getpid()}.tmp")
        try:
            if not pin_path.is_file() or pin_path.read_text(encoding="utf-8") != wanted:
                temporary.write_text(wanted, encoding="utf-8")
                os.replace(temporary, pin_path)
        except (OSError, UnicodeError) as exc:
            try:
                if temporary.exists():
                    temporary.unlink()
            except OSError:
                pass
            return _provision_failure("pin_write_failed", spec, detail=str(exc), steps=steps)

    return _outcome(
        None,
        spec,
        interpreter=str(python),
        python_version=format_version(found),
        ran_install=True,
        steps=steps,
    )


def provision(
    root: Path,
    spec: BootstrapSpec,
    *,
    uv: str | None = None,
    run: Runner | None = None,
    probe: Probe | None = None,
    _host: _Host | None = None,
) -> dict[str, Any]:
    """Provision the pinned interpreter, venv, and application install.

    The caller is responsible for obtaining consent first.  This function never
    prompts; if ``uv`` is missing or older than ``UV_MIN_FOR_PIN`` and pinned
    download is enabled on a supported platform, it downloads and SHA-256
    verifies ``uv`` into ``root / spec.uv_bin_dir``.  Otherwise a missing ``uv``
    returns ``needs_uv``.
    """

    host = _resolve_host(_host, uv=uv, run=run, probe=probe)
    return _provision_outcome(root, spec, host, uv_pinned=uv is not None).payload


# ---------------------------------------------------------------------------
# Argument parsing and Handoff state
# ---------------------------------------------------------------------------


def _default_exec(path: str, argv: list[str], env: dict[str, str]) -> int | None:
    """Replace the process on POSIX; wait for the child on Windows."""

    if os.name == "nt":
        return int(_lazy("subprocess").call(argv, env=env))
    os.execve(path, argv, env)


_HANDOFF_ENV_VAR = "_MCP_BOOTSTRAP_HANDED_OFF"


def _normalize_interpreter_path(value: str) -> str:
    """Normalize an interpreter path by resolving only its parent directory."""

    expanded = Path(os.path.abspath(value))
    try:
        parent = expanded.parent.resolve()
    except OSError:
        parent = expanded.parent
    return os.path.normcase(str(parent / expanded.name))


@dataclass(frozen=True)
class _ParsedArgs:
    cleaned: list[str]
    override: str | None = None
    consent: bool = False


def _parse_args(args: list[str], spec: BootstrapSpec) -> _ParsedArgs | _Outcome:
    """Parse bootstrap flags (``--python``, ``--install-python``, ``--``) purely."""

    cleaned: list[str] = []
    override: str | None = None
    consent = False
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--":
            cleaned.extend(args[index + 1 :])
            break
        if token == "--python":
            if index + 1 >= len(args) or args[index + 1].startswith("-"):
                return _outcome("python_flag_missing", spec)
            override = args[index + 1]
            index += 2
            continue
        if token.startswith("--python="):
            value = token.split("=", 1)[1]
            if not value or value.startswith("-"):
                return _outcome("python_flag_missing", spec)
            override = value
            index += 1
            continue
        if token == "--install-python":
            consent = True
            index += 1
            continue
        cleaned.append(token)
        index += 1
    return _ParsedArgs(cleaned=cleaned, override=override, consent=consent)


@dataclass(frozen=True)
class _Handoff:
    """One-shot handoff re-entry state, loop guard, and process exec helper."""

    spec: BootstrapSpec
    host: _Host
    reentered: bool
    recorded_interpreter: str

    @classmethod
    def enter(cls, spec: BootstrapSpec, host: _Host) -> _Handoff:
        """Consume any one-shot re-entry token before argument parsing or continuation."""

        reentered = False
        if host.env.get(_HANDOFF_ENV_VAR) == spec.env_var:
            host.env.pop(_HANDOFF_ENV_VAR, None)
            reentered = True
        recorded = host.env.get(spec.env_var, "").strip()
        return cls(
            spec=spec,
            host=host,
            reentered=reentered,
            recorded_interpreter=recorded,
        )

    def parse_args(self, args: list[str]) -> _ParsedArgs | _Outcome:
        """Skip bootstrap flag parsing after an exec handoff; otherwise parse flags."""

        if self.reentered:
            return _ParsedArgs(cleaned=list(args))
        return _parse_args(args, self.spec)

    def skips_running_verify(self) -> bool:
        """True when re-entering under the same interpreter already verified before exec."""

        return (
            self.reentered
            and bool(self.recorded_interpreter)
            and _normalize_interpreter_path(self.host.executable)
            == _normalize_interpreter_path(self.recorded_interpreter)
        )

    def has_prior_handoff(self) -> bool:
        """True when a previous handoff recorded a usable interpreter.

        ``spec.env_var`` is the handoff signal.  A consumer may branch on it and
        continue without calling ``bootstrap()`` again, so the first pass is
        allowed to exec once to set it.  Every later pass sees it set, which is
        what keeps a consumer that does not branch from looping.
        """

        return bool(self.recorded_interpreter) and Path(self.recorded_interpreter).is_file()

    def continue_in_process(self, continuation: Main, args: list[str]) -> int:
        """Record the running interpreter and invoke the in-process continuation."""

        self.host.env[self.spec.env_var] = self.host.executable
        return continuation(args)

    def missing_continuation(self) -> int:
        """Report a re-entry loop guard failure when no continuation is configured."""

        return _outcome(
            "missing_continuation",
            self.spec,
            interpreter=self.host.executable,
            required=f">={floor_text(self.spec.required)}",
            pin=self.spec.pin,
            env_var=self.spec.env_var,
            handed_off=True,
            detail=(
                "the running interpreter already meets the floor and no continuation "
                "is configured; pass BootstrapSpec.package_main (or main_fn) so setup "
                "can continue in-process instead of re-executing this entry point"
            ),
        ).emit(self.host)

    def exec(self, python: Path, root: Path, args: list[str]) -> int:
        """Replace this process with the chosen interpreter, same script and args."""

        env = dict(self.host.env)
        env[self.spec.env_var] = str(python)
        env[_HANDOFF_ENV_VAR] = self.spec.env_var
        argv = [str(python), str(Path(root) / self.spec.entrypoint), *args]
        try:
            result = self.host.exec(str(python), argv, env)
        except OSError as exc:
            return _outcome(
                "exec_failed",
                self.spec,
                interpreter=str(python),
                detail=str(exc),
            ).emit(self.host)
        return int(result or 0)


def _next_command(root: Path, spec: BootstrapSpec, host: _Host) -> str:
    """Return the copy-pasteable ``--install-python`` command for ``next``."""

    starter = host.env.get(_STARTER_ENV_VAR, "").strip()
    if starter == "sh" and (root / "bootstrap.sh").is_file():
        return _SH_NEXT_COMMAND
    if starter == "ps1" and (root / "bootstrap.ps1").is_file():
        return _PS1_NEXT_COMMAND
    python_cmd = "python" if host.is_windows else "python3"
    return f"{python_cmd} {spec.entrypoint} --install-python"


def _consent_card_outcome(
    root: Path,
    spec: BootstrapSpec,
    host: _Host,
    running: Version,
    venv_state: _VenvState,
) -> _Outcome:
    """Build the repair or consent card outcome when ``--install-python`` was not passed."""

    common: dict[str, object] = {
        "required": f">={floor_text(spec.required)}",
        "pin": spec.pin,
        "needs_consent": True,
        "next": _next_command(root, spec, host),
    }
    if venv_state.status == "needs_repair" and venv_state.version is not None:
        return _outcome(
            "needs_install",
            spec,
            interpreter=str(venv_state.python),
            python_version=format_version(venv_state.version),
            card=spec.repair_card,
            **common,
        )
    if running >= spec.required and spec.verify_import is not None:
        return _outcome(
            "needs_install",
            spec,
            interpreter=host.executable,
            python_version=format_version(running),
            card=spec.repair_card,
            **common,
        )
    return _outcome(
        "python_too_old",
        spec,
        found=format_version(running),
        card=spec.card,
        **common,
    )


def bootstrap(
    args: list[str],
    root: Path,
    spec: BootstrapSpec,
    *,
    exec_fn: Exec | None = None,
    run: Runner | None = None,
    uv: str | None = None,
    probe: Probe | None = None,
    current: Version | None = None,
    main_fn: Main | None = None,
    _host: _Host | None = None,
) -> int:
    """Decide which interpreter runs the install, then hand over to it.

    Order: explicit ``--python``, the running interpreter, an existing good
    ``.venv``, then the consent card.  Only a real download needs consent.
    """

    host = _resolve_host(
        _host,
        exec_fn=exec_fn,
        run=run,
        uv=uv,
        probe=probe,
        current=current,
    )
    root = Path(root)

    handoff = _Handoff.enter(spec, host)
    parsed = handoff.parse_args(args)
    if isinstance(parsed, _Outcome):
        return parsed.emit(host)

    running = host.current_version
    continuation = main_fn or spec.package_main

    if parsed.override is not None:
        override_path = Path(parsed.override)
        found, verified = host.probe_and_verify(override_path, spec, root, dict(host.env))
        if not found or found < spec.required:
            return _outcome(
                "python_too_old",
                spec,
                found=format_version(found) if found else None,
                required=f">={floor_text(spec.required)}",
                pin=spec.pin,
                override=True,
            ).emit(host)
        if spec.verify_import is not None and not verified:
            return _outcome(
                "verify_import_failed",
                spec,
                interpreter=str(override_path),
                python_version=format_version(found),
                required=f">={floor_text(spec.required)}",
                pin=spec.pin,
                detail=f"cannot import {spec.verify_import!r} from this interpreter",
                override=True,
            ).emit(host)
        return handoff.exec(override_path, root, parsed.cleaned)

    running_has_app = True
    if (
        running >= spec.required
        and spec.verify_import is not None
        and not handoff.skips_running_verify()
    ):
        running_has_app = _installed(Path(host.executable), spec, root, dict(host.env), host.run)

    if running >= spec.required and running_has_app:
        if continuation is not None:
            return handoff.continue_in_process(continuation, parsed.cleaned)
        if handoff.has_prior_handoff():
            return handoff.missing_continuation()
        return handoff.exec(Path(host.executable), root, parsed.cleaned)

    venv_state = _inspect_venv(root, spec, host)
    if venv_state.status == "ready":
        return handoff.exec(venv_state.python, root, parsed.cleaned)

    if not parsed.consent:
        return _consent_card_outcome(root, spec, host, running, venv_state).emit(host)

    provisioned = _provision_outcome(
        root, spec, host, venv_state=venv_state, uv_pinned=uv is not None
    )
    if provisioned.code != 0:
        return provisioned.emit(host)
    return handoff.exec(Path(str(provisioned.payload["interpreter"])), root, parsed.cleaned)
