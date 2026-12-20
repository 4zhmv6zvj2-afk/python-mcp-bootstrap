# Threat model: python-mcp-bootstrap
<!-- threat-model-format: 1 -->

## System
`python-mcp-bootstrap` is a stdlib-only pre-install Python runtime bootstrap library and diagnostic CLI for MCP applications. Consumers either install it from PyPI or vendor `src/python_mcp_bootstrap/core.py` into a first-run wrapper (`first_run.py`) that executes on end-user machines before application dependencies exist. It inspects Python interpreters, optionally provisions a project-local Python and `.venv` via `uv` after explicit consent, verifies an isolated import, and hands off execution. `tests/**`, `examples/**`, and `docs/**` do not ship in the PyPI wheel runtime (tests, scripts, and examples are included in the sdist for verification).

## Principals
- P1 Untrusted external contributor or remote actor: Submits pull requests, supplies untrusted CLI arguments forwarded to a consumer wrapper, or serves remote package-index/release content if an upstream is compromised. Controls: PR branches, forwarded app arguments, remote package-index responses. Trusted for: nothing.
- P2 Local end-user: Runs a consumer app's first-run script or the diagnostic CLI on their own workstation. Controls: CLI flags (`--python`, `--install-python`, `--`, app args), local environment variables, local `PATH`/`uv`, local filesystem. Trusted for: deciding whether to consent via `--install-python` or select an explicit `--python`; relies on the bootstrap not modifying system Python, not deleting `.venv`, and not leaking credentials in reports.
- P3 Consumer app developer / integrator: Embeds or vendors `core.py`, constructs `BootstrapSpec`, passes `root`, and runs `scripts/vendor.py`. Controls: `BootstrapSpec` fields, project layout (including symlinks inside `root`), requirement files. Trusted for: defining the `root` trust boundary and packaging their app; `BootstrapSpec` guards defend against path escapes and venv redirection.
- P4 Repository maintainer: Pushes to protected `main`, creates annotated tags, triggers `prepare-release.yml` / `sign-release.yml`, and publishes GitHub releases. Controls: source code, workflow dispatch `tag` inputs, release publication. Trusted for: code review and release approval, subject to separation between draft release building and PyPI publishing.

## Assets
- A1 User system Python and existing `.venv`: Unauthorized modification of system site-packages, silent deletion of `.venv`, or unconsented downloads/installs violate user trust.
- A2 Credentials in environment, URLs, or subprocess diagnostics: Tokens, API keys, passwords, or URL userinfo echoed in JSON reports leak secrets to logs or MCP hosts.
- A3 Local execution integrity during bootstrap and vendoring: Arbitrary command execution, shell injection, escaping `root`/`--target`, or bypassing `verify_import` isolation compromises the host or consumer project.
- A4 Release and supply-chain integrity: Compromised CI/release workflows, tampered PyPI distributions, or bypassed signature/provenance/hash checks affect all downstream MCP applications.

## Wanted
- W1 Unconsented downloads, installs, `curl | sh` execution, or writes outside `root` / to system Python. Where: S1, S2. Why: Violates the core consent and project-isolation guarantees in `SECURITY.md`.
- W2 Bypass of `BootstrapSpec` path-escape or venv-redirecting flag guards, or shell/argument injection into `uv`, Python subprocesses, or exec handoff. Where: S1. Why: Allows escaping the project boundary or hijacking execution.
- W3 Bypass of `verify_import` isolation (`-I -P`) or hash-pinned `build_requirements`/`requirements` enforcement (`--require-hashes`, `--no-deps`, `--no-build-isolation`). Where: S1. Why: Enables unverified or shadowed code execution in the consumer environment.
- W4 Credential leakage in JSON reports, step commands, `detail` fields, or captured subprocess output. Where: S1. Why: Leaks tokens/passwords to MCP clients or logs.
- W5 Path traversal, manifest/digest verification bypass, or unsafe subprocess/file handling in vendoring or release-checking scripts. Where: S3. Why: Corrupts consumer trees or allows unverified releases to pass checks.
- W6 CI/CD workflow injection, privilege escalation, or bypass of immutable-release, Sigstore, or provenance verification before PyPI publishing. Where: S4. Why: Enables supply-chain compromise of published wheels/sdists.

## Not wanted
- N1 Symlink inside `root` pointing outside the project directory bypassing lexical path checks in `core.py`.
  Reason: Accepted risk; path checks are intentionally lexical and the consumer owns the symlink boundary. Source: `SECURITY.md`, `docs/contract.md`.
- N2 Race conditions from concurrent first runs against the same project directory (e.g., concurrent `.venv` move-aside or provisioning).
  Reason: Accepted risk; concurrent first runs are explicitly unsupported and unlocked. Source: `SECURITY.md`, `docs/contract.md`.
- N3 Unsigned Git tags (tags are annotated, not GPG/SSH signed).
  Reason: Accepted risk; release integrity is verified via `SHA256SUMS`, Sigstore bundles, and provenance attestations. Source: `SECURITY.md`, `README.md`.
- N4 Defects confined strictly to `tests/**` or `examples/**` that do not affect `src/`, `scripts/`, or workflows.
  Reason: Does not ship in wheel runtime. Source: `pyproject.toml`, `README.md`.

## Validation
- V1 A finding must trace a concrete input controlled by a lower-trust principal (or violating a stated guarantee for P2/P3) through exact repository files and lines to the crossed boundary and concrete security outcome.
- V2 Findings against `BootstrapSpec` or CLI parsing must demonstrate the exact argument/field value that bypasses the guard in `src/python_mcp_bootstrap/core.py`.
- V3 Workflow or release-script findings must identify the trigger/input, the exact workflow step or script function, and the reachable privilege or verification bypass.
- V4 Local regression verification (not run by unit reviewers): `python -m pytest --cov --cov-fail-under=90` and `python scripts/release_check.py --allow-dirty`.

## Surfaces
### S1 Bootstrap runtime and provisioning API
- paths: `src/python_mcp_bootstrap/core.py`, `src/python_mcp_bootstrap/__init__.py`, `src/python_mcp_bootstrap/bootstrap.sh`, `src/python_mcp_bootstrap/bootstrap.ps1`
- reached by: P1, P2, P3
- input: `args` (`--python`, `--install-python`, `--`, app args), `os.environ` (including `MCP_BOOTSTRAP_STARTER`, `MCP_BOOTSTRAP_UV`, and Stage 1 `MCP_BOOTSTRAP_NO_UV_DOWNLOAD`), `root` filesystem state, and `BootstrapSpec` fields (`app`, `entrypoint`, `env_var`, `required`, `pin`, `install_args`, `requirements`, `build_requirements`, `verify_import`, `venv_dir`, `python_dir`, `pin_file`, `uv_install`, `uv_bin_dir`, cards).
- invariants:
  - I1 No download, install, or provisioning subprocess runs without explicit `--install-python` consent. Stage 2 (`core.py`) never downloads `uv` itself (returning `needs_uv` exit `4` when `find_uv()` finds no usable `uv`). Stage 1 starters (`bootstrap.sh`, `bootstrap.ps1`), when consented provisioning needs `uv`, download only HTTPS archives matching the embedded `UV_VERSION` / SHA-256 manifest, verify SHA-256, and extract only the `uv` binary into project-local `uv_bin_dir` (POSIX `bootstrap.sh` checks path traversal and symlinks; Windows `bootstrap.ps1` validates entry paths and stream-copies only `uv.exe`), and never execute `curl | sh` / `irm | iex`. When `MCP_BOOTSTRAP_NO_UV_DOWNLOAD=1`, on non-glibc (e.g., musl) Linux, or on an unsupported platform, missing `uv` returns a human `tip` (`needs_uv`, exit `4`) instead of downloading a glibc binary (or on a warm `.venv` repair flow in Stage 1 starters, falls through to handoff so Stage 2 decides whether repair is needed). Stage 1 starters never search or invoke system Python (probing only project-local `.venv` or an explicit `--python` override). Enforced: `src/python_mcp_bootstrap/core.py` `bootstrap`, `provision`, `_discover_uv`, `find_uv`; `bootstrap.sh`, `bootstrap.ps1`.
  - I2 All subprocesses use fixed argv lists with `shell=False` and no shell executor. Enforced: `src/python_mcp_bootstrap/core.py` `run_command`, `_default_exec`.
  - I3 Project-local paths and path-like `install_args` reject absolute, Windows-rooted, `file:` / VCS `+file:` URLs, PEP 508 `@` targets pointing to `file:` / escaping paths, attached short-flag URLs/paths (`-ffile:///...`, `-b/etc/passwd`, `-Ckey=file:///...`), two-token `-C KEY=VALUE` / `--config-setting` / `--config-settings` / `--config-settings-package` values, `--flag=VALUE` escapes, and `..` values lexically, and reject venv-redirecting flags (`--target`, `--prefix`, `--root`, `--python`, `--system`, `--break-system-packages`, `-t`, `-p`). Enforced: `src/python_mcp_bootstrap/core.py` `BootstrapSpec.__post_init__`, `_escapes_project`, `_is_unsafe_install_value`, `_require_project_install_args`.
  - I4 `verify_import` accepts only dotted non-keyword identifiers and runs isolated (`-I -P`). Enforced: `src/python_mcp_bootstrap/core.py` `_valid_module`, `_verify_command`, `_installed`.
  - I5 Existing `.venv` directories are moved aside rather than deleted; URL userinfo, `Authorization`/`Proxy-Authorization`/`Cookie`/`Set-Cookie` headers, and `Bearer` tokens are redacted and tail-truncated to 2,000 characters before entering JSON reports (`core.py` `_redact` / `_redact_command`; Stage 1 starters `bootstrap.sh` `redact_text` and `bootstrap.ps1` `Redact-Text`); in-process continuation requires `package_main` or `main_fn` (raising `ValueError` if absent); `MCP_BOOTSTRAP_STARTER` is strictly allowlisted (`sh` or `ps1`, case-sensitive) and verified against an existing root starter file (`bootstrap.sh` / `bootstrap.ps1`), and neither `MCP_BOOTSTRAP_STARTER` nor `sys.executable` is ever interpolated into report `next` commands. Enforced: `src/python_mcp_bootstrap/core.py` `_move_aside`, `_redact`, `_redact_command`, `_step`, `run_command`, `_next_command`, `bootstrap`; `bootstrap.sh` `redact_text`, `handoff_python`; `bootstrap.ps1` `Redact-Text`, `Invoke-PythonHandoff`.
  - I6 `build_requirements` and `requirements` install with `uv pip install --require-hashes -r` before project install, which adds `--no-deps` (and `--no-build-isolation` when `build_requirements` is set). Enforced: `src/python_mcp_bootstrap/core.py` `provision`.
- sinks: `subprocess.run`, `os.execve` / `subprocess.call`, Stage 1 HTTPS download of pinned `uv` archive (`curl` / `Invoke-WebRequest`), filesystem rename/write (`.venv.previous*`, `.python-version`, `.uv-bin/*`), stdout JSON reports.

### S2 Diagnostic CLI
- paths: `src/python_mcp_bootstrap/cli.py`, `src/python_mcp_bootstrap/__main__.py`
- reached by: P2
- input: CLI flags (`--check`, `--version`), `PATH` and user home environment variables via `find_uv`.
- invariants:
  - I7 The diagnostic CLI is read-only and never invokes `uv`, `pip`, or any subprocess. Enforced: `src/python_mcp_bootstrap/cli.py` `main`.
- sinks: stdout JSON output, `find_uv` path probing.

### S3 Vendoring, build-metadata stamping, and release-verification scripts
- paths: `src/python_mcp_bootstrap/vendor.py`, `hatch_build.py`, `scripts/vendor.py`, `scripts/release_check.py`, `scripts/reproducible_build.py`, `scripts/__init__.py`, `scripts/uv-manifest.json`
- reached by: P3, P4
- input: CLI options (`--target`, `--dest`, `--with-starters`, `--starters-dir`, `--tag`, `--source`, `--dist`), local Git state, `_build_meta.json`, `GITHUB_REPOSITORY`, GitHub Releases API responses and assets via `gh`, `SHA256SUMS`, `pyproject.toml`, `core.py`, `bootstrap.sh`, `bootstrap.ps1`, `scripts/uv-manifest.json`.
- invariants:
  - I8 `vendor.py` resolves `dest` and `starters_dir` inside `target` (including symlink resolution), rejects absolute paths, escapes outside `target`, and overwriting `VENDOR.json` or colliding planned paths; `--check` verifies SHA-256 and manifest equality without writing; installed wheels read stamped `_build_meta.json` without consulting any consumer Git repository; `hatch_build.py` stamps `_build_meta.json` in a temporary directory without mutating `src/`. Enforced: `src/python_mcp_bootstrap/vendor.py` `vendor`, `SourceSnapshot.plan`, `_resolve_in_target`, `_pkg_dir`, `_valid_commit`, `_resolve_commit`, `_check_existing`, `_atomic_write`; `scripts/vendor.py` shim; `hatch_build.py` `CustomBuildHook`.
  - I9 `release_check.py` verifies tag/version match, annotated tag object type, Starter Script sync (`PIN`, `REQUIRED`, `UV_MIN_FOR_PIN`, `_SH_NEXT_COMMAND`, `_PS1_NEXT_COMMAND` against `core.py`, and `UV_VERSION`, `UV_DOWNLOAD_BASE`, archive names, and 64-hex SHA-256 digests in `bootstrap.sh` and `bootstrap.ps1` against `scripts/uv-manifest.json`), required release assets (wheel, sdist, `SHA256SUMS`, `.sigstore.json`, `provenance.intoto.jsonl`), SHA-256 digests, and repository hygiene in Git-tracked files (blocking tracked local notes, machine-specific paths outside the documented placeholder allowlist, and secret material while skipping symlinks and binary files). Enforced: `scripts/release_check.py` `run_check`, `check`, `check_repo_hygiene`, `check_uv_manifest_sync`, `_read_uv_manifest`, `_release_asset_check`, `_verify_checksums`, `_dist_errors`.
- sinks: `subprocess.run` (`git`, `gh`), atomic writes into consumer `--target`, temporary directory build metadata and asset downloads.

### S4 CI, signing, and publishing workflows
- paths: `.github/workflows/*.yml`, `requirements-*.txt`, `pyproject.toml`
- reached by: P1, P4
- input: Pull requests, branch/tag pushes, `workflow_dispatch` `tag` inputs, GitHub release events, hash-pinned requirement lockfiles.
- invariants:
  - I10 Workflows pin third-party GitHub Actions to full commit SHAs and install CI/build Python tools with `pip install --require-hashes`. Enforced: `.github/workflows/ci.yml`, `.github/workflows/prepare-release.yml`, `.github/workflows/publish.yml`, `.github/workflows/macos.yml`, `.github/workflows/release-gate.yml`, `.github/workflows/sign-release.yml`, `.github/workflows/scorecard.yml`, `.github/workflows/zizmor.yml`, `.github/workflows/osv-scanner.yml`, `.github/workflows/reproduce.yml`.
  - I11 `publish.yml` holds `contents: read` (cannot alter release assets), enforces a published immutable release, and verifies `release_check.py --tag --dist`, `gh attestation verify`, and `cosign verify-blob` against `prepare-release.yml` OIDC identity before PyPI OIDC publishing. Enforced: `.github/workflows/publish.yml` `publish`.
- sinks: GitHub Actions shell steps, `gh release create/upload`, `cosign sign-blob`, `actions/attest-build-provenance`, `pypa/gh-action-pypi-publish`.

## Global invariants
- G1 No target code runs with `shell=True` or downloads tools via `curl | sh`. Enforced: `src/python_mcp_bootstrap/core.py` `run_command`, `_default_exec`; `src/python_mcp_bootstrap/vendor.py` `git_commit`; `scripts/release_check.py` `_git`, `GhCliReleaseStore`, `_release_asset_check`.
- G2 `src/python_mcp_bootstrap/core.py` has zero third-party or MCP SDK dependencies and remains stdlib-only Python 3.12+ syntax. Enforced: `pyproject.toml` `dependencies = []`, `scripts/release_check.py` `check`.
