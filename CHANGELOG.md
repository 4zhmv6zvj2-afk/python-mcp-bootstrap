# Changelog

## 0.5.1 — 2026-12-20

Patch release shipping CI security hardening, broadened repository hygiene checks, deterministic `SOURCE_DATE_EPOCH` double-builds with automated reproducibility verification, and updated contributor standards (#73). No runtime code or dependency changes (`dependencies = []`).

### Added

- **CI security scanning workflows (`zizmor.yml`, `osv-scanner.yml`):** Added
  SHA-pinned `.github/workflows/zizmor.yml` and advisory
  `.github/workflows/osv-scanner.yml` (SARIF upload, non-failing on lockfile
  findings) (#73).
- **Reproducible build helper and verification workflow:** Added
  `scripts/reproducible_build.py` to build the wheel and sdist twice under
  `SOURCE_DATE_EPOCH` and verify exact SHA-256 parity, and added read-only
  `.github/workflows/reproduce.yml` (weekly and manual dispatch, with `gh api`
  default-branch fallback for scheduled runs and sanitized invalid-tag errors)
  to rebuild published releases and compare against `SHA256SUMS` (#73).

### Changed

- **Workflow hardening and Dependabot cooldowns:** Added 7-day cooldowns in
  `.github/dependabot.yml`; resolved offline `zizmor` findings across workflows
  (`persist-credentials: false`, `env:`-passed expressions, pinned
  `cosign-release: "v3.1.5"`, and pinned `ubuntu-24.04` on `scorecard.yml` and
  `prepare-release.yml`); wired `SOURCE_DATE_EPOCH` double-builds into
  `prepare-release.yml`; and added tag-safe `concurrency` and `shellcheck` to
  `ci.yml` (#73).
- **Broadened repository hygiene gate:** Expanded `check_repo_hygiene()` in
  `scripts/release_check.py` to check tracked files on every push and PR for
  local notes, case-insensitive machine paths outside documented placeholders,
  and secret material while skipping symlinks and binary files (#73).
- **Standards and threat-model alignment:** Updated `CODING_STANDARDS.md`
  (minimal comments, feature-aligned tests, and the Boy Scout Rule) and aligned
  `THREAT-MODEL.md` (`S3`, `I9`, `I10`) (#73).
- **No runtime or dependency changes:** Runtime modules (`core.py`,
  `bootstrap.sh`, `bootstrap.ps1`, `vendor.py`, `cli.py`) are unchanged and
  `pyproject.toml` keeps `dependencies = []`.

## 0.5.0 — 2026-12-17

Two-stage bootstrap refactor splitting Python-free Stage 1 starter scripts (`bootstrap.sh`, `bootstrap.ps1`) from a Python 3.12+ Stage 2 `core.py`, adding offline `uv` manifest verification, and aligning starters, CI, and documentation.

### Breaking Changes

- **Python 3.12+ required at import time for vendored `core.py`:** `core.py`
  now uses Python 3.12+ runtime syntax (for example, the `Version | None`
  union in `Probe` at `core.py:24` raises `TypeError` on Python 3.9), and the
  old Python 3.9 pre-install consent/report path in `core.py` has been removed.
  Consumers supporting zero-Python or pre-3.12 hosts should vendor the Stage 1
  starter scripts (`bootstrap.sh`, `bootstrap.ps1`) alongside `core.py` via
  `--with-starters` or `--starters-dir`.
- **`core.py` no longer downloads `uv`:** When `uv` is missing during
  provisioning, Stage 2 returns `needs_uv` (exit `4`) with `tip` instead of
  fetching `uv` itself. Pinned, SHA-256-verified `uv` downloads now live
  exclusively in the Stage 1 starter scripts.
- **Removed `BootstrapSpec.download_uv`, `UV_VERSION`, and `UV_SHA256`; updated
  `find_uv` signature:** Passing `download_uv=...` to `BootstrapSpec` now raises
  `TypeError`, and importing `UV_VERSION` or `UV_SHA256` from
  `python_mcp_bootstrap` or `python_mcp_bootstrap.core` raises `ImportError`.
  `find_uv` now accepts `uv_bin_dir` as a positional-or-keyword parameter:
  `find_uv(root=None, uv_bin_dir=UV_BIN_DIR, *, min_version=UV_MIN_FOR_PIN)`.
- **Missing continuation raises `ValueError`:** Calling `bootstrap()` on a
  ready interpreter without `BootstrapSpec.package_main` or `main_fn` now raises
  `ValueError` instead of self-re-execing or emitting `missing_continuation`
  (exit `7`).
- **Narrowed credential redaction:** `_redact()` in `core.py` and starter
  script redaction now mask URL userinfo on any scheme,
  `Authorization`/`Proxy-Authorization`/`Cookie`/`Set-Cookie` headers, and
  `Bearer` tokens; generic `key=value` fields are no longer masked.
- **Simplified `install_args` validation:** Streamlined `install_args`
  checking while preserving project-local lexical path confinement, `file:` /
  VCS `+file:` / PEP 508 `@` target checks, two-token `-C` /
  `--config-setting*` guards, and venv-redirecting flag rejections.

### Added

- **Offline `uv` manifest source of truth (`scripts/uv-manifest.json`):**
  Added `scripts/uv-manifest.json` as the canonical pinned `uv` version,
  `https://` download base, and platform archive/SHA-256 manifest, enforced by
  `scripts/release_check.py` against `bootstrap.sh` and `bootstrap.ps1` (#71).
- **PowerShell native stderr capture (`Invoke-NativeCapture`):** Added
  `Invoke-NativeCapture` and exit/error-preference guards in `bootstrap.ps1`
  so native tool stderr does not terminate PowerShell 7+ callers with
  `$ErrorActionPreference = "Stop"` (#66).

### Changed

- **Stage 1 starter scripts slimmed to project-local provisioning:** Focused
  `bootstrap.sh` and `bootstrap.ps1` on project-local `.venv` / `.uv-python` /
  `.uv-bin` provisioning, exported `MCP_BOOTSTRAP_UV` on `--install-python`,
  stopped searching system Python paths, and handled unsupported OS/arch
  cleanly (#67).
- **Stage 2 `core.py` refactored for Python 3.12+:** Removed embedded `uv`
  downloading/extraction and Python 3.9 compatibility shims from `core.py` and
  `__init__.py`, and dropped the `py39-smoke` CI job (#68).
- **Slimmed tooling, consolidated tests, and wired 2-stage CI example:**
  Simplified `scripts/release_check.py`, `scripts/vendor.py`, and
  `src/python_mcp_bootstrap/vendor.py`, consolidated the test suite, updated the
  CI `example` job to vendor starters and run the two-stage `./bootstrap.sh`
  flow, and polished project docs (#69).
- **Documentation & release policy alignment:** Clarified network behavior
  after `--install-python` in `README.md` (#65), and updated `SECURITY.md`,
  `CODING_STANDARDS.md`, `docs/contract.md`, and `THREAT-MODEL.md` for the
  two-stage architecture and offline `uv` manifest (#71).

### Fixed

- **POSIX system CA fallback & starter exit-code alignment:** Added POSIX
  system CA bundle fallback for `urllib` prior to moving `uv` downloads into
  Stage 1 `curl`/`wget` (#66), and aligned unsupported OS/architecture cold-path
  exits in `bootstrap.sh` and `bootstrap.ps1` to `needs_uv` (exit `4`) with
  `tip` (#71).

## 0.4.1 — 2026-12-17

Packaged wheel vendoring, starter-context propagation with OS-aware `next` commands, `install_args` and musl/symlink hardening, and internal deepening of the vendoring, release-check, and bootstrap core seams.

### Added

- **Packaged vendoring CLI (`python -m python_mcp_bootstrap.vendor`):**
  Packaged the vendoring tool inside `src/python_mcp_bootstrap/vendor.py` so
  consumers can run it directly from an installed wheel or `uvx` without a Git
  checkout, stamped `_build_meta.json` into built wheels via `hatch_build.py`,
  and kept `scripts/vendor.py` as a checkout shim (#59).
- **Starter context and OS-aware `next` commands:** Propagated starter context
  via `MCP_BOOTSTRAP_STARTER` (`sh` / `ps1`, strictly allowlisted and verified
  against an existing root starter file) across `bootstrap.sh`,
  `bootstrap.ps1`, and `core.py` so consent and repair `next` commands match
  the active starter or host OS without interpolating untrusted values (#61).

### Fixed

- **Security & edge-case hardening in `core.py` and `bootstrap.sh`:**
  Hardened `install_args` validation against attached short-flag values,
  two-token `-C KEY=VALUE` / `--config-setting` / `--config-settings-package`
  forms, PEP 508 `@` targets, and VCS `+file:` URLs; added musl/non-glibc
  Linux fallback to `needs_uv` instead of downloading a glibc `uv` binary;
  handled dangling-symlink `.venv` move-aside safely; and normalized only the
  parent path on handoff re-entry (#60).

### Changed

- **Release-check starter sync & unified vendoring plan:** Relocated Starter
  Script sync verification (`check_uv_manifest_sync`) out of the shipped
  `vendor.py` wheel into `scripts/release_check.py` using one shared `core.py`
  AST reader and release-gate enforcement, and deepened `SourceSnapshot` around
  a unified vendoring plan (`VendoredFile`, `VendorPlan`,
  `SourceSnapshot.plan()`) with consistent 40-character hexadecimal commit SHA
  validation (#62).
- **Bootstrap core deepening:** Consolidated `uv` resolution and cached version
  probing in `core.py` (`_UvResolver`, `_ResolvedUv`, and shared
  `_read_capped_stream`), completed the typed `_Host.probe_and_verify` seam
  with a single `-I -P` command builder and pure `_platform_key_for`
  classification, and extracted pure `_parse_args` alongside a consolidated
  `_Handoff` state machine (#63).

## 0.4.0 — 2026-12-16

Zero-Python and zero-`uv` bootstrap support with Python-free starter scripts (`bootstrap.sh`, `bootstrap.ps1`), SHA-256-verified project-local `uv` provisioning, three-file vendoring, and full contract/threat-model alignment while preserving all v0.3.4 contracts and exit codes.

### Added

- **Python-free starter scripts (`bootstrap.sh` / `bootstrap.ps1`):** Added
  vendored POSIX `sh` and PowerShell 5.1+ / 7+ starters under
  `src/python_mcp_bootstrap/` with configurable defaults (`ENTRYPOINT`, `PIN`,
  `REQUIRED`, `VENV_DIR`, `PYTHON_DIR`, `UV_BIN_DIR`), clean forwarding of
  unknown CLI flags, safe detection order (`.venv` → `uv >= UV_MIN_FOR_PIN` →
  existing Python `>= REQUIRED`), macOS Xcode CLT check (`xcode-select -p`)
  before touching `/usr/bin/python3`, Windows Store alias filtering, and
  credential-redacted error reporting.
- **Consented, SHA-256-verified `uv` provisioning in `core.py`:** Added
  `UV_BIN_DIR = ".uv-bin"`, `UV_VERSION = "0.13.7"`, `UV_DOWNLOAD_BASE`,
  `UV_SHA256` manifest, `BootstrapSpec.uv_bin_dir`, and
  `BootstrapSpec.download_uv`. After `--install-python` consent, missing or
  outdated `uv` is downloaded over HTTPS, verified against the embedded SHA-256
  digest, safely extracted (rejecting path traversal, symlinks, hardlinks, and
  oversized entries) into `root / spec.uv_bin_dir`, or falls back cleanly to
  `needs_uv` / `provision_failed`.
- **Three-file vendoring & manifest sync:** Extended `scripts/vendor.py` with
  `--with-starters`, `--starters-dir`, `VENDOR.json` `"files"` SHA-256 tracking,
  and `check_uv_manifest_sync()`.

### Changed

- Updated `find_uv(root=None, *, uv_bin_dir=UV_BIN_DIR, min_version=UV_MIN_FOR_PIN)`
  to search `root / uv_bin_dir` first and prefer candidates meeting
  `UV_MIN_FOR_PIN`, while keeping `python_mcp_bootstrap --check` subprocess-free
  via `min_version=None`.
- Updated `docs/contract.md`, `docs/integration.md`, `THREAT-MODEL.md`,
  `README.md`, `SECURITY.md`, and `GLOSSARY.md` to document starter scripts,
  `uv_bin_dir`, `download_uv`, and three-file vendoring.
- Reduced warm startup and discovery latency across `core.py`, `bootstrap.sh`,
  and `bootstrap.ps1`: lazy-loaded provisioning/archive/network stdlib modules
  and redaction regexes in `core.py`, switched `interpreter_version()` to
  `python -V`, fused interpreter version probing with isolated `-I -P` import
  verification into a single check, and eliminated redundant startup forks and
  duplicate `PATH`/candidate checks in the starter scripts.

## 0.3.4 — 2026-12-13

Python 3.9+ import and runtime compatibility for the vendored bootstrap core so consumer wrappers running on older system interpreters cleanly report `python_too_old` and support `--install-python`.

### Fixed

- Made `src/python_mcp_bootstrap/core.py` (vendored as `python_mcp_bootstrap.py`)
  importable and runnable on Python 3.9+ while keeping the module stdlib-only,
  single-file, and compliant with `ruff` `UP` rules targeting `py312`:
  - String-quoted the union return types in `Probe` and `Exec` so module-level
    type aliases no longer evaluate PEP 604 `|` unions at import time on
    Python 3.9.
  - Dropped `slots=True` from `@dataclass(frozen=True)` on `BootstrapSpec`,
    `_Outcome`, `_VenvState`, and `_ParsedArgs`.
- Kept `REQUIRED = (3, 12, 0)`, `PIN = "3.15"`, JSON report payloads, and exit
  codes unchanged.

### Added

- Added `test_core_stays_parseable_on_python_39` in `tests/test_core.py` and
  `test_vendored_example_runs_on_real_python_39` in `tests/test_examples.py`
  to exercise real Python 3.9 `python_too_old` reporting and `--install-python`
  provisioning into a Python 3.12+ `.venv`.
- Added the `py39-smoke` CI job in `.github/workflows/ci.yml` to test the
  vendored example wrapper on real Python 3.9 against real `uv`.

### Docs

- Updated `core.py`, `README.md`, `CONTRIBUTING.md`, `docs/integration.md`, and
  `docs/version-policy.md` to document that `core.py` stays Python 3.9+
  compatible so pre-install wrappers can detect older interpreters and
  provision the pinned Python (`3.15` by default).

## 0.3.3 — 2026-12-12

Internal deepening of the bootstrap engine, release checker, and vendoring tooling, plus canonical local check runner and cross-platform test guardrails.

### Changed

- Deepened `core.py` so `.venv` inspection runs once per bootstrap pass,
  consolidated local environment interactions behind the internal `_Host` seam,
  and aligned `cli.py` `--check` floor formatting (`>=3.12` via `floor_text`)
  (#53).
- Deepened `scripts/release_check.py` with `VersionPolicy` and `ReleaseStore`
  seams and `scripts/vendor.py` with a single-read `SourceSnapshot` (#53).

### Added

- Added `GLOSSARY.md` defining the repository's domain language (#53).
- Added canonical local check runner (`scripts/check.py`), CI failed-job log
  helper (`scripts/ci_failed_log.sh`), `AGENTS.md`, `CODING_STANDARDS.md`,
  `mirrors-mypy` pre-commit hook, and Windows fixture regression guards (#54).

## 0.3.2 — 2026-12-12

Provisioning edge-case fixes, early runtime requirements validation, release-check hardening, and documentation alignment.

### Fixed

- `_move_aside()` now checks `backup.exists() or backup.is_symlink()` so
  dangling symlinks at `.venv.previous` or `.venv.previous-N` are skipped
  instead of colliding when moving a mismatched `.venv` aside (#48).
- `bootstrap()` now gates the `UV_MIN_FOR_PIN` version probe and
  `uv self update` tip so it only runs when `spec.pin` is at or above default
  `PIN` (`3.15`) (#50).

### Changed

- `provision()` now validates that all `BootstrapSpec.requirements` files exist
  inside `root` before moving `.venv` aside or starting any `uv` subprocess,
  returning `runtime_requirements_failed` (exit `5`) early (#51).
- `scripts/release_check.py` now enforces that `SECURITY.md` lists the current
  `<major>.<minor>.x` line as supported (updating `SECURITY.md` to `0.3.x`) and
  generalizes `LOCAL_PATTERNS` to generic local volume/user-home path prefixes
  and GitHub OAuth / personal access token prefixes (#49).

### Docs

- Aligned `docs/contract.md` Step 2 (repair-in-place for a floor-meeting
  `.venv` missing the app), `docs/integration.md` (`--python` precedes
  `install_args`), and `docs/version-policy.md` (generic consumer-repository
  wording) (#47).

## 0.3.1 — 2026-12-11

Security hardening for exec handoff argument handling and diagnostic credential redaction.

### Fixed

- **Security:** Preserved the end-of-options (`--`) boundary across `_exec()`
  handoffs in `bootstrap()` by passing a one-time internal handoff marker
  (`_MCP_BOOTSTRAP_HANDED_OFF`) that is popped on re-entry, preventing
  forwarded post-`--` application arguments from being re-parsed as
  bootstrap flags (`--python`, `--install-python`) in unconditional
  wrappers.
- **Security:** Hardened `_redact()` and `_step()` in `core.py` to mask
  multi-parameter `Authorization: Digest` headers, quoted/JSON/dict
  `Authorization` and `Proxy-Authorization` headers, quoted `Bearer`
  tokens, `Cookie`/`Set-Cookie` headers, additional HTTP auth schemes
  (`Negotiate`, `NTLM`, `OAuth`, `ApiKey`, `AWS4-HMAC-SHA256`, and custom
  schemes), CamelCase/plural secret field names, JSON-escaped keys and
  quoted values with escaped quotes, space-delimited secret flags and
  `.netrc`-style entries, and multi-word or split command-line secret
  arguments.

### Added

- Added repository threat model (`THREAT-MODEL.md`) documenting principals,
  assets, surfaces, invariants, and accepted boundaries.

## 0.3.0 — 2026-12-11

Supply-chain hardening for hash-pinned downstream installs and minor-line
product provisioning.

### Fixed

- **Security:** Dropped `--seed` from `uv venv` in `provision()`. Because
  `provision()` already runs `uv pip install --python <venv_python> ...`,
  seeding `pip` inside the venv was unnecessary and bypassed
  `--require-hashes` by fetching unpinned, unhashed `pip` from PyPI.

### Added

- `BootstrapSpec.build_requirements`: optional project-relative, hash-pinned
  PEP 517 build requirement files. When configured, `provision()` validates
  that all `build_requirements` files exist before modifying `.venv` or running
  install steps, installs them with `uv pip install --require-hashes -r <file>`
  before runtime `requirements`, and runs the project install with
  `--no-build-isolation` and `--no-deps` (deduplicated if already present in
  `install_args`). Missing or failing build requirement installs return
  `build_requirements_failed` (exit `5`) before runtime requirements or the
  project install.
- Preserved full backwards compatibility for downstream callers that place build
  requirements inside `requirements` and `"--no-build-isolation"` inside
  `install_args`.

### Changed

- Switched `core.PIN` from `"3.15.2"` to the `"3.15"` minor line so newly
  provisioned environments automatically receive `3.15.x` security patches via
  `uv` without breaking users on older `uv` versions. Build and release CI jobs
  keep an exact `3.15.2` patch pin for reproducible artifacts.

### Docs

- Updated `docs/contract.md`, `docs/integration.md`, `docs/version-policy.md`,
  `CONTRIBUTING.md`, and `README.md` for unseeded `uv venv`,
  `build_requirements`, and the `3.15` provisioning line.

## 0.2.1 — 2026-11-22

The release check verifies the distributions about to be published, and the
Python policy checks take their numbers from `core.py`.

### Changed

- `publish.yml` runs `scripts/release_check.py` on the `dist/` directory it is
  about to publish instead of running its own checksum command. The checker
  owns the required asset names and that directory's checksum, and the
  contributor guide uses the same command.
- The GitHub release asset check still skips when `gh` is missing or the
  release is not readable yet. Signature and provenance verification stay in
  the workflow.
- The checker and the version-policy tests read the package floor and the
  product pin from `core.py`. Expected CI lines are the continuous minor run
  from the floor through the pin's minor; a floor patch other than zero is
  rejected, and `requires-python` stays `>=` plus major and minor.

## 0.2.0 — 2026-11-05

One Python floor for the bootstrap and its consumers, and the hash-pinned
runtime install becomes an upstream feature.

### Added

- `BootstrapSpec.requirements`: optional project-relative, hash-pinned
  requirement files. Provisioning installs them with
  `uv pip install --require-hashes -r <file>` before the project install, then
  installs the project with `--no-deps`. A failure returns
  `runtime_requirements_failed` (exit `5`) and stops before the project
  install. This replaces the per-consumer patch that vendored copies carried.
- `docs/version-policy.md`: the floor/CI-line/provisioning-pin policy shared by
  the Python repos.

### Changed

- Python floor is 3.12 everywhere in the package: metadata
  `requires-python = ">=3.12"`, `core.REQUIRED = (3, 12, 0)`, and the advertised
  supported interpreters are 3.12–3.15. Consumers may still raise
  `required` for their own application.
- CI runs the minor lines `3.12`, `3.13`, `3.14`, `3.15` with
  `check-latest: true` and records the resolved patch with `python -VV`.
  Release/build jobs keep the exact 3.15.2 pin; `PIN` stays 3.15.2.
- The committed `.python-version` names the `3.15` line; runtime provisioning
  still writes the exact `PIN`. `release_check` enforces the line rule.
- `requirements-ci.txt` is compiled for the 3.12 floor; `hatchling` is part of
  the dev extra so the documented build path works from a clean dev install.
- macOS CI uses the `3.15` line and measures `scripts/` coverage like the main
  job.

### Docs

- README, CONTRIBUTING, `docs/contract.md`, and `docs/integration.md` describe
  the single 3.12 floor, vendoring as the recommended pre-install pattern (not
  a floor workaround), and the two-phase requirements install.

## 0.1.6 — 2026-11-05

First release exercising the hardened release gates end to end.

### Changed

- `--python` values beginning with `-` are usage errors (`python_flag_missing`,
  exit `2`), in both the `--python -x` and `--python=-x` forms.
- `verify_import` rejects Python keywords such as `import` when the spec is
  built.
- `BootstrapSpec.card` must be non-empty.
- URL redaction masks passwords containing `@` through the last `@`, so
  `https://user:p@ss@example` becomes `https://***@example`.

### Pipeline

- `release_check --tag` is draft-aware: it resolves releases through the
  releases-list endpoint and downloads assets by id, so the `prepare-release`
  final gate verifies a draft's assets instead of skipping. The required-asset
  set (wheel, sdist, `SHA256SUMS`, three Sigstore bundles and provenance) and
  the checksum verification are unchanged.
- The release gate rejects duplicate `## <version> — <date>` changelog headings.
- `pypi-dist/` is ignored.

### Tooling

- Coverage includes `scripts/` (95.91% total at the time of the change; the
  90% floor is unchanged).
- mypy strict covers `scripts/`.
- The version is single-sourced: `pyproject.toml` declares `dynamic = ["version"]`
  and hatch reads `__version__` from
  `src/python_mcp_bootstrap/__init__.py`; the wheel job asserts the installed
  distribution metadata matches `__version__`.
- Packaging tests cover distribution metadata, the console-script entry point,
  `__all__`, and `python -m python_mcp_bootstrap --version`.
- `.github/PULL_REQUEST_TEMPLATE.md` added with the release checklist.

### Docs

- README: "Why this is public", absolute links for the PyPI description, and
  version history (0.1.1 never published; 0.1.3 GitHub-only; 0.1.4 skipped;
  0.1.5 the first installable release after 0.1.2).
- CONTRIBUTING: the version bump is `__init__.__version__` only;
  `pyproject.toml` has no version.

## 0.1.5 — 2026-11-05

First installable release after PyPI 0.1.2. The code is identical to 0.1.3;
only the version string and documentation differ.

An earlier iteration of this repository published 0.1.3 and 0.1.4 through
trusted publishing. Those releases were deleted when the repository history
was replaced, and PyPI permanently reserves the filenames of deleted releases.
As a result:

- `v0.1.3` remains a GitHub-only release with its verified assets (wheel,
  sdist, `SHA256SUMS`, three Sigstore signature bundles and build provenance);
  it was never published to PyPI.
- The `0.1.4` version number cannot be uploaded either, so it is skipped
  entirely.
- `0.1.5` is the first version whose filenames are free, which is why the
  number jumps from 0.1.2 on PyPI.

See the 0.1.3 section for the actual changes: the extracted-sdist suite fix,
the install-argument ordering fix, and the pipeline and documentation
corrections. Users upgrading from the PyPI 0.1.2 artifacts get all of those,
including an sdist whose bundled tests pass.

## 0.1.3 — 2026-11-05

Patch release: the first sdist whose bundled test suite passes, plus a
structural fix to install-argument ordering.

### Fixed

- The `v0.1.2` sdist could not run its own test suite. It omitted
  `requirements-ci.txt` and `requirements-build.txt`, and
  `tests/test_workflows.py` read `.github/workflows` even outside a repository
  checkout. The sdist now ships both pinned requirement files,
  repository-only workflow tests skip when `.github/` is absent, and CI runs
  the extracted-sdist suite so this cannot regress. `v0.1.3` is the first
  sdist whose bundled tests pass; users of the `v0.1.2` sdist should upgrade.
- Install-argument ordering: the provisioning command is now
  `uv pip install --python <venv python> <install_args>`, so a trailing
  consumer-supplied flag can no longer swallow the appended interpreter
  argument. The `install_args` validation rules are unchanged.

### Pipeline

- `publish.yml` verifies build provenance for the sdist as well as the wheel.
- CI builds the wheel and sdist with `--no-isolation` using the pinned backend,
  matching the release build instead of silently re-resolving.
- Removed the dead wait loop from `release-gate.yml`: assets exist before
  publication now, so the gate verifies immediately.

### Docs

- README and CONTRIBUTING corrections: `v0.1.2` is named as the first release
  with provenance, and macOS is documented as running on `main`, tags and a
  weekly schedule rather than on pull requests.

## 0.1.2 — 2026-11-05

First published release of the hardened 0.1.x line. `v0.1.1` was tagged but
never published: after its initial immutable release was deleted, GitHub
refused to bind a new release to that tag name, so the same content ships here
under a fresh tag. The `v0.1.1` tag is kept as history only.

### Added

- Draft-first release pipeline: `prepare-release.yml` builds with the pinned
  backend, writes `SHA256SUMS`, creates a draft release, uploads the wheel,
  sdist, checksums, Sigstore signature bundles and a signed build-provenance
  attestation, and verifies the draft. Publishing the draft fires
  `publish.yml`, which re-verifies the published assets (checksums, signatures,
  provenance) and publishes to PyPI last. The publishing workflow has no
  permission to modify release assets.
- Failure result `exec_failed` (exit `8`) when the chosen interpreter cannot be
  started; JSON report with a redacted `detail`, never a traceback.
- A `provision_failed` report carries a `tip` when the installed uv is older
  than 0.13 and may not resolve the pinned interpreter.
- Hash-pinned build, test, and uv requirements files, plus a
  `.pre-commit-config.yaml` running the same ruff checks as CI.

### Changed

- `BootstrapSpec` is genuinely frozen: `required` and `install_args` are copied
  to tuples and validated at construction; `required` raises `ValueError` for
  bad lengths, non-integers, booleans, or non-sequences.
- Credential redaction covers URL userinfo on any scheme (including passwords
  containing `/`), `Authorization`/`Proxy-Authorization` headers (Basic, Bearer,
  Token, Digest), and prefixed/suffixed credential keys such as
  `AWS_SECRET_ACCESS_KEY` and `MY_API_KEY`.
- `verify_import` is checked on every interpreter branch, including an explicit
  `--python`; an explicit interpreter that cannot import the app reports
  `verify_import_failed` (exit `5`), and a running interpreter that cannot
  import it returns `needs_install` instead of reporting success.
- `install_args` reject `--system`/`--break-system-packages`, `file:` URLs
  (including inside `--flag=...`), drive-relative Windows paths such as
  `C:tmp`, and value-taking long flags passed without `=`.
- The release gate downloads and verifies published assets: `SHA256SUMS`
  against the bytes, plus signature bundles and provenance. `SHA256SUMS` uses
  plain filenames; both the checker and the workflow tolerate a leading `./`.
- The extracted sdist contains `.python-version`; CI now runs the extracted
  sdist suite (repository-only workflow tests are skipped when `.github/` is
  absent).

### Docs

- Python-floor split documented: PyPI installs require 3.14+; Python 3.12/3.13
  consumers vendor `core.py`.
- Package metadata adds authors, maintainers, and Issues/README project URLs.
- Contract, integration, and CONTRIBUTING release docs match the implemented
  selection/provisioning order, exit codes, `install_args` rules, and the
  draft-first release flow.

## 0.1.1 — 2026-11-05

Tagged but never published (see 0.1.2). Kept in the changelog for the record.

Patch release: behavior fixes and a release pipeline that produces verified,
checksummed, signed artifacts.

### Added

- Release artifacts now carry `SHA256SUMS` (generated by the publish workflow),
  Sigstore `.sigstore.json` signature bundles, and a signed build-provenance
  attestation (`provenance.intoto.jsonl`), attached to the GitHub release before
  PyPI publishing.
- Failure result `exec_failed` (exit `8`) when the chosen interpreter cannot be
  started; the report is JSON with a redacted `detail`, not a traceback.
- A `provision_failed` report now carries a `tip` when the installed uv is older
  than 0.13 and may not resolve the pinned interpreter.
- Hash-pinned build, test, and uv requirements files, plus a `.pre-commit-config.yaml`
  running the same ruff checks as CI.

### Changed

- `BootstrapSpec` is actually frozen: `required` and `install_args` are copied
  to tuples during construction and validated there; a list passed by the
  caller can no longer mutate a validated spec. `required` must be a 3-integer
  sequence and raises `ValueError` for bad lengths, non-integers, booleans, or
  non-sequences.
- Credential redaction covers URL userinfo on any scheme (including passwords
  containing `/`), `Authorization`/`Proxy-Authorization` headers (Basic, Bearer,
  Token, Digest), and credential-shaped names with prefixes/suffixes such as
  `AWS_SECRET_ACCESS_KEY` and `MY_API_KEY`.
- `verify_import` is now checked on every interpreter branch, including an
  explicit `--python`; an explicit interpreter that cannot import the app
  reports `verify_import_failed` (exit `5`), and a running interpreter that
  cannot import it returns the repair card (`needs_install`) instead of
  reporting success.
- `install_args` additionally reject `--system` and `--break-system-packages`,
  `file:` URLs (including inside `--flag=...`), drive-relative Windows paths
  such as `C:tmp`, and value-taking long flags passed without `=`, which could
  otherwise swallow the appended `--python`.
- The release gate now verifies the published assets instead of only their
  names: it downloads the wheel/sdist, checks `SHA256SUMS` against the bytes,
  and requires the signature bundles and provenance. PyPI publishing is the last
  publish step, so an earlier failure leaves the version unconsumed.
- The extracted sdist now contains `.python-version`; its test suite no longer
  fails outside a git checkout.

### Docs

- The Python-floor split is stated explicitly: PyPI installs require 3.14+, and
  Python 3.12/3.13 consumers vendor `core.py`.
- Package metadata now includes authors, maintainers, and Issues/README
  project URLs.
- Contract documentation matches the implemented selection and provisioning
  order, the new exit codes, and the hardened `install_args` rules.

## 0.1.0 — 2026-11-04

First release of the shared pre-install Python bootstrap for MCP applications.

- `BootstrapSpec`, version parsing, platform-aware venv paths, and uv discovery
  in a single stdlib-only `core.py` that stays importable on Python 3.12.
- Selection order (`--python`, the running interpreter, an existing `.venv`,
  then the consent card), explicit `--install-python` consent before any
  download, project-local provisioning, install verification, atomic pin
  writes, and exec handoff.
- The good-running path hands off once and records the chosen interpreter in
  `spec.env_var`. A later pass that arrives with that variable set and no
  continuation reports `missing_continuation` (exit `7`) instead of
  re-executing the entry point; a wrapper that branches on `spec.env_var`
  continues normally.
- Windows-aware handoff and uv discovery, managed-only interpreter selection,
  project-path validation, `--` argument handling, and credential-redacted
  diagnostics.
- `install_args` reject path-like entries (absolute, Windows-rooted, `..`, and
  attached short forms) and venv-redirecting flags (`--target`, `--prefix`,
  `--root`, `--python`); non-path flags such as `--index-url` pass through.
- `pin` is a plain `X[.Y[.Z]]` final version at or above `required`.
- A broken or mismatched `.venv` is moved aside, never deleted, and
  `verify_import` runs isolated (`-I -P`).
- Vendor tooling (`scripts/vendor.py`) with `VENDOR.json` manifests and a
  `--check` drift test, plus the vendored example first run in CI.
- `scripts/release_check.py` validates metadata, changelog, release notes, the
  Python pin, tracked-file hygiene, annotated tags, and published release
  assets.
- CI on Python 3.14.10 and 3.15.2 on Ubuntu, macOS, and Windows, plus a 3.12
  compatibility job, a wheel/release gate, and the vendored example first run.
- Distribution on PyPI via OIDC trusted publishing, with GitHub Actions pinned
  to commit SHAs and the wheel, sdist, and `SHA256SUMS` attached to the GitHub
  release.
- Development pin 3.15.2 and MIT license.
- Honest limits: path checks are lexical (symlinks are not resolved), and
  concurrent first runs against one project are unsupported.
