# python-mcp-bootstrap

Pre-install Python runtime selection, consented provisioning, isolated import verification, and release/vendoring verification for Python MCP applications.

## Language

### Bootstrap runtime

**Bootstrap Spec**:
The immutable declaration of an application's Python floor, provisioning pin, project-local paths, verification module, and consent prompts.
_Avoid_: Config, options, settings

**Floor**:
The minimum final-release Python minor line (always with patch zero) accepted by this package or a consumer application.
_Avoid_: Minimum version, target version

**Pin**:
The plain Python version (`X.Y` or `X.Y.Z`) provisioned into the project-local environment after consent and written to `.python-version`.
_Avoid_: Default Python, latest

**Consent Card**:
The human-readable prompt returned when no usable interpreter exists and downloading a project-local Python requires explicit `--install-python` approval.
_Avoid_: Prompt, warning, dialog

**Repair Card**:
The human-readable prompt returned when an eligible interpreter or `.venv` exists but cannot import the application, requesting approval to repair the install.
_Avoid_: Reinstall prompt, error card

**Handoff**:
Transferring execution to the chosen interpreter—either in-process via a continuation or via process exec—with the interpreter environment variable recorded so re-entry never loops.
_Avoid_: Relaunch, respawn, redirect

**Bootstrap Outcome**:
The complete, credential-redacted result of a bootstrap or provisioning pass, pairing the JSON report payload with its contract exit code.
_Avoid_: Result dict, response, status

**Host**:
The local execution environment supplying environment variables, platform identity, `uv` discovery, subprocess execution, interpreter probing, process handoff, rename, and report output.
_Avoid_: System, OS layer, runtime wrapper

### Release and vendoring

**Version Policy**:
The single-source rules deriving the package metadata floor, minor pin line, supported CI minor lines, and syntax floor from the core's `REQUIRED` and `PIN`.
_Avoid_: Version constants, matrix config

**Release Store**:
The source of draft or published release asset listings and downloadable artifact bytes for a given release tag.
_Avoid_: GitHub client, asset API, remote fetcher

**Source Snapshot**:
A single-read immutable capture of `core.py` bytes, optional starter script bytes, SHA-256 digests, package version, tag, and commit used for both vendoring writes and drift verification.
_Avoid_: Vendor bundle, release copy

**Starter Script**:
A Python-free shell (`bootstrap.sh`) or PowerShell (`bootstrap.ps1`) wrapper vendored alongside `core.py` that probes existing runtimes safely and, only with `--install-python` consent, provisions SHA-256-verified project-local `uv` and Python before handing off to `first_run.py`.
_Avoid_: Installer script, launcher
