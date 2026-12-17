# Bootstrap contract

This is the contract for the bootstrap selection, consent, provisioning,
verification, and handoff path.

## Inputs

`bootstrap(args, root, spec, ...)` accepts the application's command-line
arguments plus a `BootstrapSpec`:

| Field | Meaning | Default |
|---|---|---|
| `app` | Application name used in reports | required |
| `entrypoint` | First-run script relaunched under the chosen interpreter | `first_run.py` |
| `env_var` | Environment variable set to the chosen interpreter for the exec handoff and the in-process continuation. A wrapper may branch on it and skip `bootstrap()` after the handoff | `MCP_BOOTSTRAP_INTERPRETER` |
| `package_main` | In-process continuation when already on a good interpreter. Required when continuing in-process: a missing continuation raises `ValueError`, never a silent re-exec | `None` |
| `required` | Minimum final interpreter version | `(3, 12, 0)` |
| `pin` | Plain final interpreter version (`X[.Y[.Z]]`) installed after consent; must be at or above `required` | `3.15` |
| `install_args` | Arguments to `uv pip install`; path-like entries, PEP 508 `@` targets, and `file:` / VCS `+file:` URLs must not be absolute, Windows-rooted, or contain `..`, including `--flag=VALUE` values, two-token `-C KEY=VALUE` / `--config-setting*` values, and attached short values (`-t/tmp/x`, `-ffile:///...`); `--target`, `--prefix`, `--root`, `--python`, `--system`, and `--break-system-packages` (and `-t`, `-p` short forms) are reserved | `("-e", ".")` |
| `requirements` | Optional project-relative, hash-pinned requirement files. Validated for existence before moving `.venv` or starting any subprocess (returning `runtime_requirements_failed`, exit `5`, if missing), then installed with `uv pip install --require-hashes -r <file>` before the project install, which then runs with `--no-deps` | `()` |
| `build_requirements` | Optional project-relative, hash-pinned PEP 517 build requirement files. Validated for existence before provisioning, installed with `uv pip install --require-hashes -r <file>` before runtime `requirements`, and causes the project install to run with `--no-build-isolation` and `--no-deps` | `()` |
| `verify_import` | Module imported, in isolated mode, to verify the install; must be dotted identifiers and must not contain Python keywords | `None` |
| `card` | Consent text returned when a download would be needed; must be non-empty, and the default names `spec.pin` | built-in card |
| `venv_dir` | Project-local virtual environment directory relative to `root`; validated to stay inside the project | `".venv"` |
| `python_dir` | Project-local directory for `uv`-managed Python installs; validated to stay inside the project | `".uv-python"` |
| `pin_file` | Project-local Python version pin file written when provisioning installs the pinned Python; validated to stay inside the project | `".python-version"` |
| `uv_install` | Human-readable installation guidance returned in `tip` when `uv` is missing (`needs_uv`); never executed | `UV_INSTALL` |
| `repair_card` | Consent text returned when an existing venv needs the app/MCP reinstalled | built-in repair card |
| `uv_bin_dir` | Project-local directory checked by `find_uv()` for `uv`; validated to stay inside the project | `".uv-bin"` |

Bootstrap flags are reserved and removed before the application sees its
arguments:

- `--python PATH` — use and check a named interpreter. `--python=PATH` is also
  accepted; an empty value, a value beginning with `-`, or a following flag is a
  usage error (`python_flag_missing`, exit `2`).
- `--install-python` — consent to provision the pinned interpreter.
- `--` — stop bootstrap parsing; everything after it belongs to the app.

`required` is a final-release floor: pre-release versions (`rc`, `a`, `b`,
`dev`) do not satisfy it. A spec whose `pin` is below `required` is rejected
when it is built, before any download. The chosen interpreter is exported in
`spec.env_var` for the exec handoff and for the in-process continuation.

`pin` is stricter than the version probe parser: it must be a plain
`X[.Y[.Z]]` string that `uv python install` can use. `.post` and `+local`
strings are parser-only for probes and are rejected as pins.

## Selection order

1. `--python PATH`, after probing it and, when `verify_import` is configured,
   importing the module under it. An explicit interpreter is never silently
   replaced: if it is missing, unreadable, or below the floor, `bootstrap()`
   returns `python_too_old` (exit `3`, `override: true`); if it meets the floor
   but cannot import `verify_import`, `bootstrap()` returns
   `verify_import_failed` (exit `5`, `override: true`).
2. The currently running interpreter, when it meets the floor and, when
   `verify_import` is configured, can import the module. A good-enough
   interpreter that cannot import the app is treated as unusable for this
   application and selection continues.
3. A project-local `.venv` that meets the floor and passes `verify_import`, when
   configured.
4. The consent card (or the repair card), with no install and no write.

The Python-download consent card is step 4. If a `.venv` meets the floor but
the `verify_import` check fails, bootstrap returns `needs_install` and asks for
`--install-python` before running the installer. The same `needs_install` report
is returned when the running interpreter meets the floor but cannot import the
app; with consent, provisioning continues into the project-local `.venv`.

`verify_import` runs as `python -I -P -c "import ..."`. Only the target
interpreter's own site-packages can satisfy it: the project cwd, the script
directory, `PYTHONPATH`, and user site-packages are not on `sys.path`. A flat
package at the project root therefore cannot hide a missing install.

## Provisioning sequence

After explicit consent, `provision()` runs in this order:

1. If a `.venv` exists, probe it:
   - meets the floor and passes `verify_import` (when configured) — reuse it:
     no download, no new venv, and no pin write;
   - meets the floor but is missing the app/module — repair it in place
     instead of moving it aside (skip step 4 and run steps 5–7 into the
     existing venv);
   - interpreter too old or a non-venv `.venv` directory — prepare to move it
     aside after step 2 passes.
2. When `build_requirements` or `requirements` is non-empty, verify every listed
   file exists inside the project before downloading `uv`, moving `.venv`, or
   starting any subprocess; a missing `build_requirements` file returns
   `build_requirements_failed` (exit `5`), and a missing `requirements` file
   returns `runtime_requirements_failed` (exit `5`).
3. Resolve `uv` (`_discover_uv`: checks `MCP_BOOTSTRAP_UV`, `root / spec.uv_bin_dir`,
   all `PATH` directories, and user-local install directories; when
   creating/rebuilding a venv for a pin requiring `UV_MIN_FOR_PIN`, probes
   candidates to prefer one `>= UV_MIN_FOR_PIN`, falling back to the first
   working older candidate or the first executable candidate if version probing
   fails; when `UV_MIN_FOR_PIN` is not required, such as in-place repair or
   `--check`, selects the first executable candidate without probing). If no
   `uv` exists, return `needs_uv` (exit `4`) with the official install tip
   (Stage 1 starters handle SHA-256-verified `uv` acquisition before invoking
   Stage 2).
   If `.venv` (including a dangling `.venv` symlink) needed replacement in step 1,
   move it aside now to `.venv.previous[-N]` (never deleted); a lock or OS error
   returns `venv_locked` (exit `5`).
4. When the venv must be (re)built, run `uv python install <pin>` and then
   `uv venv .venv --python <pin>` (without `--seed`, so unpinned/unhashed
   `pip` is not downloaded from PyPI), with `UV_PYTHON_INSTALL_DIR` set to
   the project-local `.uv-python`, `UV_PYTHON_PREFERENCE=only-managed`, and
   `UV_PYTHON_DOWNLOADS=automatic`.
5. When `build_requirements` is non-empty, run
   `uv pip install --require-hashes -r <each file> --python <venv python>`;
   a failure returns `build_requirements_failed` (exit `5`) before runtime
   requirements or the project install.
6. When `requirements` is non-empty, run
   `uv pip install --require-hashes -r <each file> --python <venv python>`;
   a failure returns `runtime_requirements_failed` (exit `5`) before the
   project install.
7. Install the project with
   `uv pip install --python <venv python> [--no-deps] [--no-build-isolation] <install_args>`;
   `--no-deps` is added when `requirements` or `build_requirements` is
   non-empty, and `--no-build-isolation` is added when `build_requirements` is
   non-empty (without duplicating flags already present in `install_args`).
8. Verify with `verify_import` when configured, then probe the interpreter
   version against the floor. Either failure returns `provision_failed`
   (exit `5`).
9. Write `.python-version` with `spec.pin`, but only when step 4 ran in this
   call, that is, when this run installed the pinned interpreter.
10. Return the chosen interpreter to the caller, which execs the entrypoint (or
    continues in-process); an `OSError` during the handoff returns
    `exec_failed` (exit `8`) as a JSON report.

If a supported `.venv` already exists and only the app/MCP is missing, steps
4–7 become a repair install into that venv: no Python download, but the
`build_requirements` and `requirements` installs still run when configured.
Because this run did not install the pin, step 9 is skipped and the existing pin
file is left exactly as it was (including when it is absent).

## Results and exit codes

| Code | Reason | Meaning |
|---|---|---|
| `0` | — | Handoff or in-process continuation succeeded |
| `2` | `python_flag_missing` | `--python` had no value |
| `3` | `python_too_old`, `python_missing` | No usable interpreter and no consent (starter scripts emit `python_missing` when no Python is found) |
| `4` | `needs_uv` | Consent was given, but no usable `uv` is installed (Stage 2, or Stage 1 cold install with `MCP_BOOTSTRAP_NO_UV_DOWNLOAD=1`, an unsupported OS/architecture, or non-glibc Linux); `tip` carries the official install instructions |
| `5` | `provision_failed`, `venv_locked`, `pin_write_failed`, `verify_import_failed`, `build_requirements_failed`, `runtime_requirements_failed` | Provisioning, verification, pin write, or a hash-pinned requirements install failed; `verify_import_failed` is reported when an explicitly chosen interpreter cannot import `verify_import`; `build_requirements_failed` and `runtime_requirements_failed` stop before the project install |
| `6` | `needs_install` | Existing venv is missing the app/MCP; consent is needed to repair it |
| `8` | `exec_failed` | The chosen interpreter could not be started (for example it vanished between probe and exec). A JSON report with a redacted `detail` is written; no traceback escapes |

JSON reports go to stdout. Subprocess output is captured, truncated, and
redacted; the report's `steps` carry the redacted command, return code, and
stderr. Reports include `app` plus the keys used by consumers: `ok`,
`installed`, `reason`, `found`, `required`, `pin`, `needs_consent`, `card`,
`next`, `tip`, `override`, `steps`, `interpreter`, `python_version`, and
`ran_install`.

When `bootstrap()` emits a consent or repair card (`python_too_old` or
`needs_install`), `next` resolves in this order:

1. `./bootstrap.sh --install-python` when `MCP_BOOTSTRAP_STARTER` (trimmed)
   equals `"sh"` and `root / "bootstrap.sh"` exists as a file.
2. `powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python`
   when `MCP_BOOTSTRAP_STARTER` (trimmed) equals `"ps1"` and
   `root / "bootstrap.ps1"` exists as a file.
3. Otherwise, `python <entrypoint> --install-python` on Windows or
   `python3 <entrypoint> --install-python` on POSIX.

Unrecognized or unverified `MCP_BOOTSTRAP_STARTER` values are ignored safely and
are never interpolated into `next` (nor is `sys.executable`).

## Zero-Python starter scripts (`bootstrap.sh` / `bootstrap.ps1`)

Consumers may also vendor `bootstrap.sh` (POSIX `sh`, macOS/Linux) and
`bootstrap.ps1` (PowerShell 5.1+ / 7+, Windows) so users without any Python
or `uv` pre-installed can bootstrap from scratch without hunting system Python:

- Flag parsing: stops at `--` (arguments after `--` never grant consent); `--python` with a missing, empty, or flag-like value emits `python_flag_missing` and exits `2` with zero downloads; explicit `--python PATH` probes only that named interpreter (handing off to `<ENTRYPOINT>` if `>= REQUIRED`, otherwise emitting `python_too_old` with `override: true` and exiting `3`).
- Warm `.venv` fast path (`.venv/bin/python` or `.venv\Scripts\python.exe`):
  - If `>= REQUIRED` and `--install-python` was not passed: immediately hands off to `<ENTRYPOINT>` (`MCP_BOOTSTRAP_STARTER="sh"` or `"ps1"`) with zero downloads and no `uv` probing.
  - If `>= REQUIRED` and `--install-python` was passed (repair flow): checks `.uv-bin/`, all `PATH` directories, and standard user directories (`~/.local/bin`, `~/.cargo/bin`, plus `%LOCALAPPDATA%\uv` and WinGet links on Windows) for `uv >= UV_MIN_FOR_PIN`, or attempts a best-effort SHA-256-verified download into `.uv-bin/` when enabled and supported; even if download is disabled, unsupported (e.g., musl Linux), or fails offline, cleans up temporary files and still hands off to `<ENTRYPOINT>` so Stage 2 (`core.py`) can reuse a healthy `.venv` or report `needs_uv` if repair is required.
  - If `< REQUIRED`: records `found` so cold no-consent reports `python_too_old` (with `found`) instead of `python_missing`.
- Cold path without `--install-python`: never searches system Python (`PATH`, Homebrew, `py -3`, `/usr/bin/python3`, or Windows Store stubs); downloads nothing, prints the typed consent JSON (`python_too_old` or `python_missing`, `needs_consent: true`, `card`, `pin`, `required`, `next`), and exits `3`. `bootstrap.sh` emits `"./bootstrap.sh --install-python"`, and `bootstrap.ps1` emits `"powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap.ps1 --install-python"`.
- Cold path with `--install-python`: resolves `uv >= UV_MIN_FOR_PIN` across `.uv-bin/`, all `PATH` directories, and user directories, or downloads the pinned `uv` release archive (returning `needs_uv` exit `4` with `tip` when `MCP_BOOTSTRAP_NO_UV_DOWNLOAD` is truthy, on non-glibc / musl Linux rather than downloading a glibc binary, or on an unsupported OS/architecture), verifies its SHA-256 against the embedded manifest (never `curl | sh` or `irm | iex`), checks archive entry paths for traversal, rejects non-regular/symlink entries before and after extraction on POSIX in `bootstrap.sh`, stream-copies only the single `uv.exe` entry in `bootstrap.ps1`, installs `uv` into `.uv-bin/`, runs `uv python install <PIN>` into `.uv-python`, cleans up temporary files, and hands off via `uv run --no-project --python <PIN> <ENTRYPOINT> <forwarded args>`.
- On handoff to `<ENTRYPOINT>`: `bootstrap.sh` exports `MCP_BOOTSTRAP_STARTER="sh"` right before `exec` on both direct Python (`handoff_python`) and `uv run` handoff paths; `bootstrap.ps1` sets `MCP_BOOTSTRAP_STARTER="ps1"` across both `Invoke-PythonHandoff` and the final `uv run` handoff and restores any prior value in `finally`, so downstream `bootstrap()` consent/repair cards preserve the active starter's `next` command. When `--install-python` resolves or downloads a usable `uv` binary, Stage 1 also exports `MCP_BOOTSTRAP_UV` with that resolved `uv` path (restored in `finally` in `bootstrap.ps1`). Subprocess error details are redacted for URL userinfo, `Authorization`/`Proxy-Authorization`/`Cookie`/`Set-Cookie` headers, and `Bearer` tokens, and tail-truncated to 2,000 characters.

## Non-negotiable safety properties

- Version probes and the isolated import check may run before consent. No
  install, download, or provisioning subprocess starts without explicit
  consent.
- No automatic `curl | sh`.
- No `shell=True`.
- No deletion of an existing `.venv`.
- No writes to the system Python.
- When the running interpreter already meets the floor and passes
  `verify_import`, `bootstrap()` sets `spec.env_var` and invokes
  `main_fn or spec.package_main` in-process (raising `ValueError` if neither
  is provided). When re-entry arrives directly from a `--python` or `.venv`
  exec handoff (`_MCP_BOOTSTRAP_HANDED_OFF` matches `spec.env_var`) and the
  running interpreter path matches the recorded `spec.env_var` path (resolving
  only parent directories so a `.venv/bin/python` symlink is not conflated with
  its base interpreter target), the duplicate pre-continuation `verify_import`
  subprocess is skipped.
- `root` is the trust boundary: it is the working directory for every step,
  and the consumer supplies it as its own project directory.
- Bootstrap paths, `build_requirements` files, `requirements` files, and path-like `install_args` are
  project-local: absolute, Windows-rooted, `file:` / VCS `+file:` URLs, PEP 508
  `@` targets, and `..` values are rejected, whether they are separate
  arguments, `--flag=VALUE` values, two-token `-C KEY=VALUE` /
  `--config-setting*` values, or attached to a short flag (`-t/tmp/x`,
  `-ffile:///...`). Venv-redirecting flags (`--target`, `--prefix`, `--root`,
  `--python`, `--system`, `--break-system-packages`, `-t`, `-p`) are rejected.
- Path checks are lexical: they do not resolve symlinks. A symlink inside the
  project can still point outside; the consumer owns that boundary.
- Concurrent first runs against one project are not supported. There is no
  lock around the `.venv` move or the provisioning steps; run one at a time.
- The import check is isolated (`-I -P`), so the cwd cannot satisfy it.
- `tip` is human guidance only. It is never executed.
- Command arguments and captured error text are redacted for URL userinfo on
  any scheme, `Authorization`/`Proxy-Authorization`/`Cookie`/`Set-Cookie`
  headers, and `Bearer` tokens (and tail-truncated to 2,000 characters) before
  they enter a report.
