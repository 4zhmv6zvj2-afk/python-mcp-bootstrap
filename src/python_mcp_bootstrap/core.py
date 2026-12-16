"""Core contract for the pre-install Python bootstrap.

Stdlib-only, single-file vendorable Stage 2 bootstrap: handles ``.venv`` setup,
``build_requirements``/``requirements``, isolated ``-I -P`` import verification,
and ``package_main`` handoff.
"""

from __future__ import annotations

import json
import keyword
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, cast

Version = tuple[int, int, int]
Main = Callable[[list[str]], int]
Runner = Callable[[list[str], Path, dict[str, str], int], dict[str, Any]]
Probe = Callable[[str], Version | None]
Exec = Callable[[str, list[str], dict[str, str]], int | None]

REQUIRED: Version = (3, 12, 0)
PIN = "3.15"
UV_MIN_FOR_PIN: Version = (0, 13, 0)
VENV_DIR = ".venv"
PYTHON_DIR = ".uv-python"
UV_BIN_DIR = ".uv-bin"
PIN_FILE = ".python-version"
_STARTER_ENV_VAR = "MCP_BOOTSTRAP_STARTER"
_UV_ENV_VAR = "MCP_BOOTSTRAP_UV"
_HANDOFF_ENV_VAR = "_MCP_BOOTSTRAP_HANDED_OFF"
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
_PROJECT_PATH_FIELDS = ("entrypoint", "venv_dir", "python_dir", "pin_file", "uv_bin_dir")
_NONEMPTY_FIELDS = ("app", *_PROJECT_PATH_FIELDS, "env_var", "card", "repair_card")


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

    def __post_init__(self) -> None:
        for field in _NONEMPTY_FIELDS:
            if not getattr(self, field).strip():
                raise ValueError(f"{field} must not be empty")
        for field in _PROJECT_PATH_FIELDS:
            if _escapes_project(getattr(self, field)):
                raise ValueError(f"{field} must stay inside the project: {getattr(self, field)!r}")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.env_var) is None:
            raise ValueError(f"env_var is not a valid environment name: {self.env_var!r}")
        req = _spec_required(self.required)
        object.__setattr__(self, "required", req)
        pin_ver = version_tuple(self.pin)
        if re.fullmatch(r"\d+(?:\.\d+){0,2}", self.pin) is None or pin_ver is None:
            raise ValueError(f"pin must be a plain version: {self.pin!r}")
        if pin_ver < req:
            raise ValueError(f"pin {self.pin!r} is older than required {req!r}")
        if self.verify_import is not None and not _valid_module(self.verify_import):
            raise ValueError(f"verify_import is not a module: {self.verify_import!r}")
        _require_project_install_args(self.install_args)
        object.__setattr__(self, "install_args", tuple(self.install_args))
        object.__setattr__(self, "requirements", _spec_requirements(self.requirements))
        object.__setattr__(
            self,
            "build_requirements",
            _spec_requirements(self.build_requirements, field="build_requirements"),
        )
        if self.card == CARD and self.pin != PIN:
            object.__setattr__(self, "card", CARD_TEMPLATE.format(pin=self.pin))


def _spec_required(values: object) -> Version:
    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"required is not a version: {values!r}")
    parts = tuple(values)
    if len(parts) != 3 or any(not isinstance(p, int) or isinstance(p, bool) for p in parts):
        raise ValueError(f"required is not a version: {values!r}")
    return cast("Version", parts)


def _spec_requirements(values: object, *, field: str = "requirements") -> tuple[str, ...]:
    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"{field} must be a sequence of paths: {values!r}")
    items = tuple(values)
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field} must be non-empty paths: {values!r}")
        if _escapes_project(item):
            raise ValueError(f"{field} must stay inside the project: {item!r}")
    return cast("tuple[str, ...]", items)


def _valid_module(value: str) -> bool:
    parts = value.split(".")
    return bool(parts) and all(p.isidentifier() and not keyword.iskeyword(p) for p in parts)


def _escapes_project(value: str) -> bool:
    """True when ``value`` names a path outside the project root."""
    posix, windows = Path(value), PureWindowsPath(value)
    return (
        posix.is_absolute()
        or windows.is_absolute()
        or bool(windows.drive)
        or bool(windows.root)
        or ".." in posix.parts
        or ".." in windows.parts
    )


_RESERVED_LONG_FLAGS = frozenset(
    {"--target", "--prefix", "--root", "--python", "--system", "--break-system-packages"}
)
_CONFIG_LONG_FLAGS = frozenset(
    {"--config-setting", "--config-settings", "--config-settings-package"}
)
_VALUE_SHORT_FLAGS = frozenset({"e", "r", "c", "b", "f", "i", "C"})
_FILE_URL = re.compile(r"(?i)^(?:[a-z0-9.+-]+\+)?file:")


def _is_unsafe_install_value(value: str) -> bool:
    stripped = value.strip()
    if _FILE_URL.match(stripped) or _escapes_project(stripped):
        return True
    head, sep, tail = stripped.partition("@")
    return bool(sep and "://" not in head and _is_unsafe_install_value(tail))


def _require_project_install_args(values: object) -> None:
    """Keep consumer-supplied install arguments inside the project venv."""
    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"install_args must be a sequence of strings: {values!r}")
    expect_config_value = False
    for value in values:
        if not isinstance(value, str):
            raise ValueError(f"install_args must be strings: {value!r}")
        if expect_config_value:
            expect_config_value = False
            parts = value.split("=")[1:] if "=" in value else []
            if _is_unsafe_install_value(value) or any(_is_unsafe_install_value(p) for p in parts):
                raise ValueError(f"install_args must stay inside the project: {value!r}")
            if not value.startswith("-"):
                continue
        if value.startswith("--"):
            name = value.split("=", 1)[0]
            if name in _RESERVED_LONG_FLAGS:
                raise ValueError(f"install_args must not redirect the install: {value!r}")
            if name in _CONFIG_LONG_FLAGS and "=" not in value:
                expect_config_value = True
                continue
            if any(_is_unsafe_install_value(part) for part in value.split("=")[1:]):
                raise ValueError(f"install_args must stay inside the project: {value!r}")
        elif value.startswith("-"):
            cluster = value[1:]
            for idx, ch in enumerate(cluster):
                if ch in {"t", "p"}:
                    raise ValueError(f"install_args must not redirect the install: {value!r}")
                if (
                    ch in {"/", "\\", ":"}
                    or cluster.startswith("..", idx)
                    or cluster.lower().startswith("file:", idx)
                ):
                    raise ValueError(f"install_args must stay inside the project: {value!r}")
                if ch in _VALUE_SHORT_FLAGS:
                    tail = cluster[idx + 1 :]
                    if not tail:
                        expect_config_value = ch == "C"
                    else:
                        parts = tail.split("=")[1:] if "=" in tail else []
                        if _is_unsafe_install_value(tail) or any(
                            _is_unsafe_install_value(p) for p in parts
                        ):
                            raise ValueError(
                                f"install_args must stay inside the project: {value!r}"
                            )
                    break
        elif _is_unsafe_install_value(value):
            raise ValueError(f"install_args must stay inside the project: {value!r}")


def version_tuple(text: object) -> Version | None:
    """Parse ``3.15.2`` or ``Python 3.15.2`` into a three-part version."""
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


def _is_windows() -> bool:
    return os.name == "nt"


def _venv_python_for_platform(root: Path, venv_dir: str, *, is_windows: bool) -> Path:
    sub = ("Scripts", "python.exe") if is_windows else ("bin", "python")
    return Path(root) / venv_dir / sub[0] / sub[1]


def venv_python(root: Path, venv_dir: str = VENV_DIR) -> Path:
    """The interpreter a project-local venv writes on this platform."""
    return _venv_python_for_platform(root, venv_dir, is_windows=_is_windows())


_QUOTED_VALUE = (
    r'(?:\\"(?:\\\\\\"|\\\\|\\[^"\\]|[^"\\])*\\"|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
)
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)\S*@"), r"\1***@"),
    (
        re.compile(
            rf"(?i)((?:\\?[\"'])?(?<![A-Za-z0-9_-])(?:(?:proxy-)?authorization|(?:set-)?cookie)"
            rf"(?![A-Za-z0-9_-])(?:\\?[\"'])?\s*[:=]\s*){_QUOTED_VALUE}"
        ),
        r"\1***",
    ),
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization\s*:\s*"
            r"(?:(?:basic|bearer|token|digest|negotiate|ntlm|oauth|apikey|aws4-hmac-sha256)[ \t]+)?)[^\r\n]+"
        ),
        r"\1***",
    ),
    (re.compile(r"(?i)(?<![A-Za-z0-9_-])((?:set-)?cookie\s*:\s*)[^\r\n]+"), r"\1***"),
    (re.compile(rf"(?i)\b(bearer[ \t]+)(?:{_QUOTED_VALUE}|[A-Za-z0-9._~+/=-]{{8,}})"), r"\1***"),
)


def _redact(text: str) -> str:
    """Mask URL userinfo, auth/cookie headers, and Bearer tokens in diagnostics."""
    for pattern, replacement in _REDACT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[-2000:] if len(text) > 2000 else text


def _redact_command(command: list[str]) -> list[str]:
    return [_redact(part) for part in command]


def run_command(command: list[str], cwd: Path, env: dict[str, str], timeout: int) -> dict[str, Any]:
    """Run one provisioning step. Never raises for a missing or slow tool."""
    if not command:
        return {"returncode": 2, "stdout": "", "stderr": "empty command"}
    try:
        done = subprocess.run(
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
    except (OSError, subprocess.SubprocessError) as exc:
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
    result = run_command([str(path), "-V"], path.parent, dict(os.environ), 30)
    if result.get("returncode") != 0:
        return None
    return version_tuple(result.get("stdout", "")) or version_tuple(result.get("stderr", ""))


def _move_aside(path: Path) -> Path:
    backup = path.with_name(path.name + ".previous")
    index = 1
    while backup.exists() or backup.is_symlink():
        backup = path.with_name(path.name + f".previous-{index}")
        index += 1
    path.rename(backup)
    return backup


def _verify_command(
    python: Path, spec: BootstrapSpec, *, emit_version: bool = False
) -> list[str] | None:
    if spec.verify_import is None:
        return None
    prefix = (
        "import sys, importlib; print(sys.version.split()[0]); "
        if emit_version
        else "import importlib; "
    )
    return [
        str(python),
        "-I",
        "-P",
        "-c",
        f"{prefix}importlib.import_module({spec.verify_import!r})",
    ]


def _installed(
    python: Path, spec: BootstrapSpec, root: Path, env: dict[str, str], run: Runner
) -> bool:
    command = _verify_command(python, spec)
    return command is None or run(command, root, env, 60).get("returncode") == 0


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
    "exec_failed": 8,
}


@dataclass(frozen=True)
class _ResolvedUv:
    path: str
    version: Version | None = None
    version_known: bool = False


def _uv_version(run: Runner, uv: str, root: Path, env: dict[str, str]) -> Version | None:
    result = run([uv, "--version"], root, env, 10)
    match = re.search(
        r"(\d+)\.(\d+)\.(\d+)", str(result.get("stdout", "")) + str(result.get("stderr", ""))
    )
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def _uv_executable_candidates(
    root: Path | None,
    uv_bin_dir: str,
    *,
    env: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
) -> list[str]:
    windows = _is_windows() if is_windows is None else is_windows
    environ = os.environ if env is None else env
    exe_name = "uv.exe" if windows else "uv"
    candidates: list[str] = []
    seen: set[str] = set()

    def add_if_usable(path: Path) -> None:
        if not (path.is_file() and (windows or os.access(path, os.X_OK))):
            return
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            candidates.append(str(path))

    env_uv = environ.get(_UV_ENV_VAR, "").strip()
    if env_uv:
        add_if_usable(Path(env_uv))
    if root is not None:
        add_if_usable(Path(root) / uv_bin_dir / exe_name)
    for entry in environ.get("PATH", "").split(os.pathsep):
        if entry.strip():
            add_if_usable(Path(entry.strip()) / exe_name)

    home = Path.home()
    fallback_dirs: list[Path] = [home / ".local" / "bin", home / ".cargo" / "bin"]
    if windows and (local := environ.get("LOCALAPPDATA", "").strip()):
        fallback_dirs.extend([Path(local) / "uv", Path(local) / "Microsoft" / "WinGet" / "Links"])
    for fb_dir in fallback_dirs:
        add_if_usable(fb_dir / exe_name)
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
    candidates = _uv_executable_candidates(root, uv_bin_dir, env=env, is_windows=is_windows)
    if not candidates:
        return None
    if min_version is None:
        return _ResolvedUv(path=candidates[0])
    first_working: _ResolvedUv | None = None
    for candidate in candidates:
        version = _uv_version(run, candidate, Path(candidate).parent, env)
        if version is not None:
            if version >= min_version:
                return _ResolvedUv(path=candidate, version=version, version_known=True)
            if first_working is None:
                first_working = _ResolvedUv(path=candidate, version=version, version_known=True)
    return first_working or _ResolvedUv(path=candidates[0], version=None, version_known=True)


def find_uv(
    root: Path | None = None,
    uv_bin_dir: str = UV_BIN_DIR,
    *,
    min_version: Version | None = UV_MIN_FOR_PIN,
) -> str | None:
    """Find uv without installing or downloading anything."""
    found = _discover_uv(
        root,
        uv_bin_dir,
        min_version=min_version,
        run=run_command,
        env=dict(os.environ),
        is_windows=_is_windows(),
    )
    return found.path if found is not None else None


def _pin_needs_uv_min(spec: BootstrapSpec) -> bool:
    pin_ver, default_pin = version_tuple(spec.pin), version_tuple(PIN)
    return pin_ver is not None and default_pin is not None and pin_ver >= default_pin


def _uv_upgrade_tip(
    resolved: _ResolvedUv, spec: BootstrapSpec, root: Path, env: dict[str, str], run: Runner
) -> str | None:
    if not _pin_needs_uv_min(spec):
        return None
    version = (
        resolved.version if resolved.version_known else _uv_version(run, resolved.path, root, env)
    )
    if version is None or version >= UV_MIN_FOR_PIN:
        return None
    return (
        f"installed uv reports {format_version(version)}, which may not resolve "
        "the pinned Python build. Run `uv self update`, or pass --python with an "
        "interpreter that is already installed."
    )


@dataclass(frozen=True)
class _Outcome:
    code: int
    payload: dict[str, Any]

    def emit(self) -> int:
        sys.stdout.write(json.dumps(self.payload, indent=2) + "\n")
        return self.code


@dataclass(frozen=True)
class _VenvState:
    python: Path
    status: str
    version: Version | None = None


def _outcome(reason: str | None, spec: BootstrapSpec, **fields: object) -> _Outcome:
    ok = reason is None
    payload: dict[str, Any] = {
        "ok": ok,
        "installed": ok,
        "app": spec.app,
        "reason": reason,
        **fields,
    }
    if isinstance(payload.get("detail"), str):
        payload["detail"] = _redact(payload["detail"])
    if isinstance(payload.get("steps"), list):
        payload["steps"] = [
            {
                "command": _redact_command([str(p) for p in entry["command"]])
                if isinstance(entry.get("command"), list)
                else [],
                "returncode": entry.get("returncode"),
                "stderr": _redact(str(entry.get("stderr", "")))[-2000:],
            }
            for entry in payload["steps"]
        ]
    return _Outcome(code=_EXIT_CODES[reason], payload=payload)


def _probe_and_verify(
    python: Path,
    spec: BootstrapSpec,
    root: Path,
    env: dict[str, str],
    *,
    run: Runner | None,
    probe: Probe | None,
) -> tuple[Version | None, bool]:
    if probe is None and run is None:
        if not python.is_file():
            return (None, False)
        command = _verify_command(python, spec, emit_version=True)
        if command is None:
            found = interpreter_version(python)
            return (found, bool(found and found >= spec.required))
        result = run_command(command, root, env, 60)
        lines = str(result.get("stdout", "")).splitlines()
        found = version_tuple(lines[0]) if lines else None
        if found is None:
            found = interpreter_version(python)
        return (found, bool(found and found >= spec.required and result.get("returncode") == 0))
    found = (probe if probe is not None else interpreter_version)(str(python))
    if not found or found < spec.required:
        return (found, False)
    return (found, _installed(python, spec, root, env, run if run is not None else run_command))


def _inspect_venv(
    root: Path, spec: BootstrapSpec, *, run: Runner | None, probe: Probe | None
) -> _VenvState:
    python = venv_python(root, spec.venv_dir)
    if not python.is_file():
        return _VenvState(python=python, status="missing_or_mismatch")
    found, verified = _probe_and_verify(python, spec, root, dict(os.environ), run=run, probe=probe)
    if not found or found < spec.required:
        return _VenvState(python=python, status="missing_or_mismatch", version=found)
    return _VenvState(python=python, status="ready" if verified else "needs_repair", version=found)


def _provision_failure(
    reason: str, spec: BootstrapSpec, *, tip: str | None = None, **extra: object
) -> _Outcome:
    fields: dict[str, object] = {"card": spec.card, **extra}
    if tip is not None:
        fields["tip"] = tip
    return _outcome(reason, spec, **fields)


def _run_step(
    run_fn: Runner,
    command: list[str],
    root: Path,
    env: dict[str, str],
    timeout: int,
    steps: list[dict[str, Any]],
) -> bool:
    result = run_fn(command, root, env, timeout)
    steps.append(_step(command, result))
    return result.get("returncode") == 0


def _write_pin_file(
    root: Path, spec: BootstrapSpec, steps: list[dict[str, Any]]
) -> _Outcome | None:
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
    return None


def _provision_outcome(
    root: Path,
    spec: BootstrapSpec,
    *,
    uv: str | None = None,
    run: Runner | None = None,
    probe: Probe | None = None,
    venv_state: _VenvState | None = None,
) -> _Outcome:
    root = Path(root)
    run_fn: Runner = run if run is not None else run_command
    probe_fn: Probe = probe if probe is not None else interpreter_version
    state = (
        venv_state if venv_state is not None else _inspect_venv(root, spec, run=run, probe=probe)
    )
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
        missing = [req for req in req_files if not (root / req).is_file()]
        if missing:
            return _provision_failure(
                failure_reason,
                spec,
                detail=f"missing {label} requirements file(s): {', '.join(missing)}",
                steps=steps,
            )

    env = dict(os.environ)
    if uv:
        resolved_uv: _ResolvedUv | None = _ResolvedUv(path=uv)
    else:
        min_ver = UV_MIN_FOR_PIN if (need_venv and _pin_needs_uv_min(spec)) else None
        resolved_uv = _discover_uv(
            root,
            spec.uv_bin_dir,
            min_version=min_ver,
            run=run_fn,
            env=env,
            is_windows=_is_windows(),
        )
    if resolved_uv is None:
        return _provision_failure("needs_uv", spec, tip=spec.uv_install)
    uv_bin = resolved_uv.path

    def fail_provision(**extra: object) -> _Outcome:
        return _provision_failure(
            "provision_failed",
            spec,
            tip=_uv_upgrade_tip(resolved_uv, spec, root, env, run_fn),
            steps=steps,
            **extra,
        )

    if need_venv and (venv_path.exists() or venv_path.is_symlink()):
        try:
            _move_aside(venv_path)
        except OSError as exc:
            return _provision_failure("venv_locked", spec, detail=str(exc), steps=steps)

    env["UV_PYTHON_INSTALL_DIR"] = str(root / spec.python_dir)
    env["UV_PYTHON_DOWNLOADS"] = "automatic"
    env["UV_PYTHON_PREFERENCE"] = "only-managed"
    env["UV_NO_PROGRESS"] = "1"

    if need_venv:
        for command, timeout in (
            ([uv_bin, "python", "install", spec.pin], 600),
            ([uv_bin, "venv", spec.venv_dir, "--python", spec.pin], 300),
        ):
            if not _run_step(run_fn, command, root, env, timeout, steps):
                return fail_provision()

    for req_files, failure_reason in (
        (spec.build_requirements, "build_requirements_failed"),
        (spec.requirements, "runtime_requirements_failed"),
    ):
        if req_files:
            req_cmd = [
                uv_bin,
                "pip",
                "install",
                "--require-hashes",
                *[part for req in req_files for part in ("-r", req)],
                "--python",
                str(python),
            ]
            if not _run_step(run_fn, req_cmd, root, env, 600, steps):
                return _provision_failure(failure_reason, spec, steps=steps)

    extra_args: list[str] = []
    if (spec.requirements or spec.build_requirements) and "--no-deps" not in spec.install_args:
        extra_args.append("--no-deps")
    if spec.build_requirements and "--no-build-isolation" not in spec.install_args:
        extra_args.append("--no-build-isolation")
    install_cmd = [
        uv_bin,
        "pip",
        "install",
        "--python",
        str(python),
        *extra_args,
        *spec.install_args,
    ]
    if not _run_step(run_fn, install_cmd, root, env, 600, steps):
        return fail_provision()

    verify_cmd = _verify_command(python, spec)
    if verify_cmd is not None and not _run_step(run_fn, verify_cmd, root, env, 60, steps):
        return fail_provision()

    found = probe_fn(str(python))
    if not found or found < spec.required:
        return fail_provision(python_version=None)

    if need_venv and (pin_error := _write_pin_file(root, spec, steps)) is not None:
        return pin_error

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
) -> dict[str, Any]:
    """Provision the pinned interpreter, venv, and application install."""
    return _provision_outcome(root, spec, uv=uv, run=run, probe=probe).payload


def _default_exec(path: str, argv: list[str], env: dict[str, str]) -> int | None:
    if _is_windows():
        return int(subprocess.call(argv, env=env))
    os.execve(path, argv, env)


def _normalize_interpreter_path(value: str) -> str:
    expanded = Path(os.path.abspath(value))
    try:
        parent = expanded.parent.resolve()
    except OSError:
        parent = expanded.parent
    return os.path.normcase(str(parent / expanded.name))


def _current_python_version() -> Version:
    info = sys.version_info
    if info.releaselevel == "final":
        return (info.major, info.minor, info.micro)
    return version_tuple(sys.version.split()[0]) or (0, 0, 0)


@dataclass(frozen=True)
class _ParsedArgs:
    cleaned: list[str]
    override: str | None = None
    consent: bool = False


def _parse_args(args: list[str], spec: BootstrapSpec) -> _ParsedArgs | _Outcome:
    cleaned: list[str] = []
    override: str | None = None
    consent, index = False, 0
    while index < len(args):
        token = args[index]
        if token == "--":
            cleaned.extend(args[index + 1 :])
            break
        if token == "--python" or token.startswith("--python="):
            if token == "--python":
                if index + 1 >= len(args):
                    return _outcome("python_flag_missing", spec)
                value = args[index + 1]
                index += 2
            else:
                value = token.split("=", 1)[1]
                index += 1
            if not value or value.startswith("-"):
                return _outcome("python_flag_missing", spec)
            override = value
        elif token == "--install-python":
            consent = True
            index += 1
        else:
            cleaned.append(token)
            index += 1
    return _ParsedArgs(cleaned=cleaned, override=override, consent=consent)


def _exec_handoff(
    python: Path, root: Path, args: list[str], spec: BootstrapSpec, *, exec_fn: Exec | None
) -> int:
    env = dict(os.environ)
    env[spec.env_var] = str(python)
    env[_HANDOFF_ENV_VAR] = spec.env_var
    argv = [str(python), str(Path(root) / spec.entrypoint), *args]
    try:
        result = (exec_fn if exec_fn is not None else _default_exec)(str(python), argv, env)
    except OSError as exc:
        return _outcome("exec_failed", spec, interpreter=str(python), detail=str(exc)).emit()
    return int(result or 0)


def _next_command(root: Path, spec: BootstrapSpec) -> str:
    starter = os.environ.get(_STARTER_ENV_VAR, "").strip()
    if starter == "sh" and (root / "bootstrap.sh").is_file():
        return _SH_NEXT_COMMAND
    if starter == "ps1" and (root / "bootstrap.ps1").is_file():
        return _PS1_NEXT_COMMAND
    python_cmd = "python" if _is_windows() else "python3"
    return f"{python_cmd} {spec.entrypoint} --install-python"


def _consent_card_outcome(
    root: Path, spec: BootstrapSpec, running: Version, venv_state: _VenvState
) -> _Outcome:
    common: dict[str, object] = {
        "required": f">={floor_text(spec.required)}",
        "pin": spec.pin,
        "needs_consent": True,
        "next": _next_command(root, spec),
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
            interpreter=sys.executable,
            python_version=format_version(running),
            card=spec.repair_card,
            **common,
        )
    return _outcome("python_too_old", spec, found=format_version(running), card=spec.card, **common)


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
) -> int:
    """Decide which interpreter runs the install, then hand over to it."""
    root = Path(root)
    reentered = os.environ.get(_HANDOFF_ENV_VAR) == spec.env_var
    if reentered:
        os.environ.pop(_HANDOFF_ENV_VAR, None)
    recorded = os.environ.get(spec.env_var, "").strip()

    parsed = _ParsedArgs(cleaned=list(args)) if reentered else _parse_args(args, spec)
    if isinstance(parsed, _Outcome):
        return parsed.emit()

    running = current if current is not None else _current_python_version()
    continuation = main_fn or spec.package_main
    run_fn: Runner = run if run is not None else run_command

    if parsed.override is not None:
        override_path = Path(parsed.override)
        found, verified = _probe_and_verify(
            override_path, spec, root, dict(os.environ), run=run, probe=probe
        )
        if not found or found < spec.required:
            return _outcome(
                "python_too_old",
                spec,
                found=format_version(found) if found else None,
                required=f">={floor_text(spec.required)}",
                pin=spec.pin,
                override=True,
            ).emit()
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
            ).emit()
        return _exec_handoff(override_path, root, parsed.cleaned, spec, exec_fn=exec_fn)

    skips_verify = (
        reentered
        and bool(recorded)
        and _normalize_interpreter_path(sys.executable) == _normalize_interpreter_path(recorded)
    )
    running_has_app = True
    if running >= spec.required and spec.verify_import is not None and not skips_verify:
        running_has_app = _installed(Path(sys.executable), spec, root, dict(os.environ), run_fn)

    if running >= spec.required and running_has_app:
        if continuation is None:
            raise ValueError(
                "BootstrapSpec.package_main or main_fn is required to continue in-process"
            )
        os.environ[spec.env_var] = sys.executable
        return continuation(parsed.cleaned)

    venv_state = _inspect_venv(root, spec, run=run, probe=probe)
    if venv_state.status == "ready":
        return _exec_handoff(venv_state.python, root, parsed.cleaned, spec, exec_fn=exec_fn)
    if not parsed.consent:
        return _consent_card_outcome(root, spec, running, venv_state).emit()

    provisioned = _provision_outcome(root, spec, uv=uv, run=run, probe=probe, venv_state=venv_state)
    if provisioned.code != 0:
        return provisioned.emit()
    return _exec_handoff(
        Path(str(provisioned.payload["interpreter"])), root, parsed.cleaned, spec, exec_fn=exec_fn
    )
