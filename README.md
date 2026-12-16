# python-mcp-bootstrap

[![ci](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/actions/workflows/ci.yml/badge.svg)](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/badge)](https://securityscorecards.dev/viewer/?uri=github.com/4zhmv6zvj2-afk/python-mcp-bootstrap)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/16336/badge)](https://www.bestpractices.dev/projects/16336)

A small setup helper for Python apps that use MCP.

MCP (Model Context Protocol) is a way for AI assistants to use tools and data.
Before one of those apps starts, this helper makes sure it runs on a supported
version of Python. If your computer does not have one, it explains what is
missing and asks before downloading anything. It never changes the Python that
is already installed.

This is a bootstrap *for* MCP applications, not an MCP implementation. It has
no runtime dependency on the MCP SDK and never imports one.

**Most people do not need to run this directly.** The app's setup script uses
it. If you are a developer adding it to an app, jump to
[For developers](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/README.md#for-developers).

## Why this is public

This helper runs before an app's dependencies exist, which means it executes
during someone else's setup. A tool in that position should be inspectable
rather than trusted on faith: the source is MIT-licensed, the PyPI wheel and
sdist are the same code published from this repository, and releases from
`v0.1.2` onward are checksummed, signed and attested (see
[release verification](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/README.md#verifying-releases)).
It makes no network calls unless you pass `--install-python`; it has no
telemetry and no runtime dependency on the MCP SDK. After you pass
`--install-python`, Stage 1 starter scripts can download a SHA-256-verified
`uv` release archive (unless automatic `uv` download is disabled) and then run
`uv` to download the pinned interpreter, while Stage 2 (`core.py`) provisions
the `.venv` and installs the app's dependencies from the package index you
configured.

## Do I need this?

- If an app's setup tells you to run `python first_run.py`, that script uses
  this helper. Follow the app's instructions.
- If you are building or packaging an MCP app and need a first-run Python
  check, use this library.
- If you just want to run an app that is already set up, no.

## What it does

1. Looks for Python 3.12 or newer.
2. Looks for a working `.venv` in the project.
3. If the Python or the app environment is missing or incomplete, prints a
   JSON report with a `card` and a `next` command. Nothing is downloaded.
4. If you agree, the wrapper re-runs with `--install-python`, which installs
   what is missing inside the project.
5. Continues setup with that Python.

It can also check a Python you name:

```bash
python first_run.py --python /path/to/python
```

## What it will not do

- It will not download Python without `--install-python`.
- It will not change your system Python or system packages.
- It will not delete an existing `.venv`; a wrong one is moved aside.
- It will not run `curl | sh` or `irm | iex`. After `--install-python`, Stage 1
  starter scripts can download the pinned `uv` release archive over HTTPS,
  verify its SHA-256 against an embedded checksum table, and extract `uv` into
  project-local `.uv-bin/`. When `uv` is missing and automatic download is
  disabled (`MCP_BOOTSTRAP_NO_UV_DOWNLOAD=1`) or Stage 2 (`core.py`) runs
  without `uv`, it prints a tip with the official uv installation page and
  stops. That tip is never executed.
- It will not run commands through a shell.
- It masks URL userinfo, `Authorization`/`Proxy-Authorization`/`Cookie`/`Set-Cookie`
  headers, and `Bearer` tokens in its reports and captured output.

## For developers

This repository is a library, not the app. The command-line tool is a
diagnostic:

```bash
python -m python_mcp_bootstrap --check
python -m python_mcp_bootstrap --version
```

Install from PyPI:

```bash
python -m pip install python-mcp-bootstrap
```

PyPI installs require Python 3.12+. Vendoring `core.py` (alongside the
zero-Python starter scripts `bootstrap.sh` and `bootstrap.ps1`) remains the
recommended pattern for pre-install wrappers (see
[Vendoring](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/README.md#vendoring)):
it is auth-free, needs no pip or PyPI at first run, and keeps the wrapper
importable before the app's dependencies exist. `core.py` uses Python 3.12+
syntax and standard library only, while the Stage 1 starters provision `uv`
and the pinned Python (`3.15` by default) when `--install-python` is passed.

GitHub releases from `v0.1.2` onward attach the wheel, the sdist,
`SHA256SUMS`, Sigstore signature bundles (`.sigstore.json`), and a signed
build-provenance attestation to the
[releases page](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/releases). All are built from the same tagged tree, so
their digests match. `v0.1.0` predates the attestation step: it has
`SHA256SUMS` and the `.sigstore.json` signatures, but no
`provenance.intoto.jsonl`.

Version history as users see it on PyPI:
`v0.1.1` was tagged but never published. `v0.1.3` exists on GitHub only: PyPI
permanently reserves the filenames of a deleted release, and an earlier
iteration of this repository had published and removed that version. `v0.1.4`
was skipped for the same filename reason. `0.1.5` is the first installable
release after `0.1.2`, and `pip install python-mcp-bootstrap` resolves to the
newest release.

### Verifying releases

To verify a download:

```bash
sha256sum -c SHA256SUMS
gh attestation verify python_mcp_bootstrap-<version>-py3-none-any.whl \
  --repo 4zhmv6zvj2-afk/python-mcp-bootstrap   # releases from v0.1.2 onward
```

`gh attestation verify` checks the signed provenance record: which repository,
commit, workflow and builder produced the file. The `.sigstore.json` bundles
carry the matching keyless signatures for every release that has them; they can
also be checked manually with `cosign verify-blob`, while `gh attestation verify`
is the automated provenance path used by the release workflow.

Use `BootstrapSpec` and `bootstrap()` from an app's first-run wrapper:

```python
import sys
from pathlib import Path

from python_mcp_bootstrap import BootstrapSpec, bootstrap


def continue_setup(args: list[str]) -> int:
    # The rest of setup goes here.
    del args
    return 0


root = Path(__file__).resolve().parent
spec = BootstrapSpec(
    app="example-mcp",
    entrypoint="first_run.py",
    env_var="EXAMPLE_MCP_INTERPRETER",
    install_args=("-e", "."),
    verify_import="example_mcp",
    package_main=continue_setup,
)
raise SystemExit(bootstrap(sys.argv[1:], root, spec))
```

`package_main` is the function `bootstrap()` calls when the current Python is
already suitable. Pass it (or `main_fn`) when continuing in-process: if
neither is configured on that path, `bootstrap()` raises `ValueError` instead
of re-executing itself.

`bootstrap()` checks `--python`, the current interpreter, and an existing
`.venv`, in that order. It only offers to install the pinned Python after
`--install-python`. An existing `.venv` is also checked with `verify_import`;
the check runs isolated (`-I -P`), so only that venv's installed packages
count. If the app or MCP module is missing, the repair card asks for
`--install-python` before running the installer.

`install_args` are consumer-controlled. Path-like entries are rejected when
the spec is built if they are absolute, Windows-rooted, `file:` / `+file:` URLs,
or contain `..`, including `--flag=VALUE` values and attached short-option
values (`-t/tmp/x`, `-ffile:///...`). Venv-redirecting flags (`--target`,
`--prefix`, `--root`, `--python`, `--system`, `--break-system-packages`, `-t`,
`-p`) are rejected. Non-path flags such as `--index-url=https://...` pass
through; URL userinfo and auth headers in reports are masked.

`build_requirements` and `requirements` are optional tuples of project-relative,
hash-pinned requirement files. Provisioning creates an unseeded `.venv`
(`uv venv` without `--seed`, avoiding unpinned `pip` downloads), validates that
`build_requirements` files exist, runs `uv pip install --require-hashes -r <file>`
for `build_requirements` then `requirements`, and finally installs the project
with `--no-deps` (plus `--no-build-isolation` when `build_requirements` is set,
without duplicating flags already in `install_args`). Failures return
`build_requirements_failed` or `runtime_requirements_failed` before the project
install starts.

The core is one stdlib-only file, `core.py` (Python 3.12+ matching
`pyproject.toml`, never importing the MCP SDK). Stage 1 starter scripts
(`bootstrap.sh` / `bootstrap.ps1`) handle zero-Python detection and pinned
`uv` + Python (`3.15` by default) acquisition, and CI runs the suite across the
3.12–3.15 lines.

### Vendoring

Consumers copy `core.py` (and optionally the zero-Python starter scripts
`bootstrap.sh` and `bootstrap.ps1`) plus a `VENDOR.json` manifest instead of
taking a runtime dependency. The starter scripts probe only the project-local
`.venv` (or an explicit `--python` path) without scanning system Python, and
with `--install-python` consent provision SHA-256-verified project-local `uv`
and Python `3.15` before handing off to `first_run.py`:

```bash
python scripts/vendor.py \
  --target /path/to/consumer \
  --dest src/example/_vendor/python_mcp_bootstrap.py \
  --starters-dir .
```

Use `--check` to verify a pinned copy. The example app vendors `core.py` into
`examples/_vendor/` alongside the starter scripts in `examples/`, and CI runs
the same `vendor.py --check` sequence before exercising the two-stage flow.

The vendoring tool (`scripts/vendor.py`) ships in the source tree, not in the
wheel: vendoring requires a source checkout. A PyPI install provides the
contract and the diagnostic CLI, not the vendor command.

- Contract: [docs/contract.md](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/docs/contract.md)
- Integration details: [docs/integration.md](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/docs/integration.md)
- Version policy: [docs/version-policy.md](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/docs/version-policy.md)
- Example first run: [examples/first_run.py](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/examples/first_run.py)
- Changelog: [CHANGELOG.md](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/CHANGELOG.md)
- Contributing and release checks: [CONTRIBUTING.md](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/CONTRIBUTING.md)

## Development

Requires Python 3.12+. The committed toolchain line and product provisioning
`PIN` both target the `3.15` line (`.python-version` and `core.PIN`); the
package floor is 3.12; build and release jobs pin `3.15.2`.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest --cov --cov-fail-under=90
python -m ruff format --check
python -m ruff check
python -m mypy
python -m build
```

CI runs the suite on the 3.12, 3.13, 3.14 and 3.15 lines on Ubuntu and
Windows (each runner resolves the latest patch; the job prints `python -VV`),
plus a wheel/release gate, an extracted-sdist suite, and the vendored example
first run.
`main` is protected: the wheel/release gate, the Python 3.12 import job, the
Windows Python 3.12 test cell (`test (windows-latest, 3.12)`), the vendored
example run, and the CodeQL analysis jobs (`Analyze (python)`,
`Analyze (actions)`) are required before a merge, and force-pushes and deletions
are blocked.
The macOS 15 job (`.github/workflows/macos.yml`) runs the same suite on pushes
to `main`, on tags, and weekly, but not on pull requests: GitHub's macOS arm64
pool is capacity-constrained and must not gate merges. An extracted-sdist suite
(job `sdist-suite`) runs on every pull request and checks that the sdist's own
bundled tests pass; it is not a required branch-protection check, so read the
run rather than the badge.

## License

MIT. See [LICENSE](https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap/blob/main/LICENSE).
