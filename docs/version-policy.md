# Python version policy

## Three numbers, never confused

- Floor: 3.12.0 (minor line). Metadata: `requires-python = ">=3.12"`.
  Code: `sys.version_info >= (3, 12)`. A patch is never a floor.
- CI lines: 3.12 (floor), 3.13, 3.14, 3.15. The runner resolves the latest
  patch in each line (`check-latest: true`) and the job prints it (`python -VV`).
- Product provisioning pin: `3.15` (minor line, not `"latest"` across major/minor
  versions), so provisioned environments automatically receive `3.15.x` security
  patches via `uv` without breaking older `uv` releases.
- Build and release jobs: exact `3.15.x` patch pin (`3.15.2`) for reproducible
  release artifacts.

## Repos

This policy applies to `python-mcp-bootstrap` and consumer repositories that
vendor it. Committed `.python-version` files and `core.PIN` both name the
`3.15` minor line.

## Bump rule

Line-level only: add the next line when it ships; drop a line at EOL; change the
floor or provisioning line only as a deliberate policy change. Never hand-bump
patch numbers in `PIN` or `.python-version`.

## Vendoring

Consumers vendor `python-mcp-bootstrap` `core.py` with `VENDOR.json` (`name`,
`version`, `tag`, `commit`, `source`, `file`, `sha256`, plus a `"files"` map
when starter scripts are included). No local patches.
Update via the bootstrap's `scripts/vendor.py` at a released tag. The
vendored `core.py` targets Python 3.12+ (`REQUIRED`) with standard library only,
while Stage 1 starter scripts (`bootstrap.sh`, `bootstrap.ps1`) handle
zero-Python detection and provision the pinned `3.15` runtime via
`--install-python`.
