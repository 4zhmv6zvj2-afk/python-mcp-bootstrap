# Consumer integration

Consumers pin a released version of this repository and vendor
`src/python_mcp_bootstrap/core.py` (plus optionally the zero-Python starter
scripts `bootstrap.sh` and `bootstrap.ps1`). The vendored files are committed
with a `VENDOR.json` manifest so drift is visible in review.

A runnable example lives in [`examples/first_run.py`](../examples/first_run.py).
It imports a vendored `_vendor/python_mcp_bootstrap.py`; CI generates that copy
with `scripts/vendor.py`, runs `--check`, and then runs the first-run wrapper
against real `uv` on Python 3.12.

## Vendor layout

```text
consumer/
├── bootstrap.sh                  # optional POSIX starter (--starters-dir .)
├── bootstrap.ps1                 # optional Windows starter (--starters-dir .)
├── src/<package>/_vendor/
│   ├── python_mcp_bootstrap.py   # copied core.py
│   └── VENDOR.json               # source tag, commit, per-file sha256
└── first_run.py                  # tiny adapter, must run on older Python
```

Use `--with-starters` to place `bootstrap.sh` and `bootstrap.ps1` alongside
`python_mcp_bootstrap.py`, or `--starters-dir .` to place them at the consumer
repository root.

From the published wheel (without a Git checkout):

```bash
uvx --from python-mcp-bootstrap python -m python_mcp_bootstrap.vendor \
  --target /path/to/consumer \
  --dest src/<package>/_vendor/python_mcp_bootstrap.py \
  --starters-dir .
```

Or `python -m python_mcp_bootstrap.vendor ...` in an environment where
`python-mcp-bootstrap` is installed, or `python scripts/vendor.py ...` from a
repository checkout:

```bash
python scripts/vendor.py \
  --target /path/to/consumer \
  --dest src/<package>/_vendor/python_mcp_bootstrap.py \
  --starters-dir .
```

When starters are included, `VENDOR.json` records both the core `"file"` /
`"sha256"` fields and a `"files"` map covering all three vendored files and
their SHA-256 digests:

```json
{
  "name": "python-mcp-bootstrap",
  "version": "0.4.1",
  "tag": "v0.4.1",
  "commit": "<full commit>",
  "source": "https://github.com/4zhmv6zvj2-afk/python-mcp-bootstrap",
  "file": "python_mcp_bootstrap.py",
  "sha256": "<sha256 of python_mcp_bootstrap.py>",
  "files": {
    "bootstrap.ps1": "<sha256 of bootstrap.ps1>",
    "bootstrap.sh": "<sha256 of bootstrap.sh>",
    "src/<package>/_vendor/python_mcp_bootstrap.py": "<sha256 of python_mcp_bootstrap.py>"
  }
}
```

Use `--check` with the same `--with-starters` or `--starters-dir` flag to
verify all three files and their `VENDOR.json` digests without writing.

Starter scripts accept consumer environment overrides (`MCP_BOOTSTRAP_APP`,
`MCP_BOOTSTRAP_ENTRYPOINT`, `MCP_BOOTSTRAP_PIN`, `MCP_BOOTSTRAP_REQUIRED`,
`MCP_BOOTSTRAP_VENV_DIR`, `MCP_BOOTSTRAP_PYTHON_DIR`,
`MCP_BOOTSTRAP_UV_BIN_DIR`, and `MCP_BOOTSTRAP_NO_UV_DOWNLOAD=1`) and forward
all unknown CLI flags to `first_run.py`.

## Consumer adapter

The consumer imports the vendored core and passes its own app-specific values:

```python
from _vendor.python_mcp_bootstrap import BootstrapSpec, bootstrap


def continue_setup(args: list[str]) -> int:
    # The consumer's installer continues here.
    del args
    return 0


SPEC = BootstrapSpec(
    app="example-mcp",
    entrypoint="first_run.py",
    env_var="EXAMPLE_MCP_INTERPRETER",
    verify_import="example_mcp",
    package_main=continue_setup,
)
```

`package_main` is required for a safe in-process continuation. Bootstrap hands
off once and records the chosen interpreter in `spec.env_var`; a later pass
that arrives with the variable set and no continuation gets a
`missing_continuation` report (exit `7`) instead of another exec. A wrapper
that branches on `spec.env_var` and skips `bootstrap()` after the handoff still
works.

Tip: when `first_run.py` runs on every launch, point `verify_import` at a
lightweight leaf module (such as `example_mcp._version`) rather than a heavy
server entrypoint so isolated import checks stay fast.

The example uses a top-level `_vendor/`; if your layout is
`src/<package>/_vendor/`, adjust the import. If the pre-install path exposes
the file as `python_mcp_bootstrap`, that import also works. Keep `VENDOR.json`
beside the vendored file.

`install_args` are consumer-controlled. Path-like entries are rejected when
the spec is built if they are absolute, Windows-rooted (including drive-relative
`C:tmp`), contain `..`, or use a `file:` URL, including attached short values
(`-t/tmp/x`) and `--flag=file:///...` forms. Venv- or system-redirecting flags
(`--target`, `--prefix`, `--root`, `--python`, `--system`,
`--break-system-packages`, and short forms) are rejected. Bootstrap places
`--python <venv python>` before `install_args` and requires value-taking long
flags to be passed as `--flag=VALUE` so they remain unambiguous during
validation. Non-path flags such as `--index-url=https://...`
pass through; credentials in reports are masked. The bootstrap passes the list
to `uv pip install` directly and never uses a shell.

For a source distribution, the adapter imports the vendored file rather than a
Git dependency. The vendor step keeps the pre-install path auth-free.

`build_requirements` and `requirements` are the upstream forms of hash-pinned
build and runtime installs. The bootstrap creates an unseeded `.venv`
(`uv venv` without `--seed`, avoiding unhashed `pip` downloads from PyPI),
validates that every `build_requirements` file exists, installs
`build_requirements` first, installs runtime `requirements` next, and then
installs the project with `--no-deps` and `--no-build-isolation` (without
duplicating flags already in `install_args`):

```python
SPEC = BootstrapSpec(
    app="example-mcp",
    entrypoint="first_run.py",
    env_var="EXAMPLE_MCP_INTERPRETER",
    build_requirements=("requirements-build.txt",),
    requirements=("requirements-runtime.txt",),
    verify_import="example_mcp",
    package_main=continue_setup,
)
```

A missing or failing build requirements file returns
`build_requirements_failed`, and a failing runtime requirements install returns
`runtime_requirements_failed`, both before the project install starts. Paths are
validated with the same project-local rule as the other bootstrap paths.
Downstream callers that already place build requirements in `requirements` and
pass `"--no-build-isolation"` in `install_args` continue to work without changes.

## Python floor and vendoring

The package floor is Python 3.12: `requires-python = ">=3.12"`, and `REQUIRED`
defaults to `(3, 12, 0)`. A consumer may raise `BootstrapSpec.required` when
it needs a newer interpreter, while the package itself targets 3.12+.

Vendoring `core.py` remains the recommended pattern for pre-install wrappers,
so the first-run path stays auth-free, independent of pip or PyPI, and
importable before the application's dependencies exist. The vendored core is
held to Python 3.9+ syntax and standard library only (and never imports the
MCP SDK), so running a consumer's `first_run.py` under an older system Python
(such as macOS `/usr/bin/python3` 3.9.6) cleanly reports `python_too_old` and
supports `--install-python` to provision the pinned Python (`3.15` by default).

## Updating

1. Tag and release this repository.
2. Run `uvx --from python-mcp-bootstrap==<version> python -m python_mcp_bootstrap.vendor ...` (or the consumer's vendor script from a checkout of the new tag).
3. Commit the copied core and the new `VENDOR.json`; do not add a local patch.
4. Run the consumer's full test suite on the 3.12–3.15 lines.
