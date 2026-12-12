# Contributing

## Setup

The development toolchain and product provisioning follow the `3.15` minor line
(`.python-version` and `core.PIN`), while the package floor is `3.12` and build
and release jobs pin `3.15.2` for reproducible artifacts. See
[docs/version-policy.md](docs/version-policy.md).

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

## Checks

Run the canonical local check script before proposing a change (it runs Ruff
format, Ruff lint, strict mypy, pytest with the 90% coverage floor,
`scripts/release_check.py --allow-dirty`, and the vendoring smoke check in an
isolated temporary directory):

```bash
python scripts/check.py
```

Pass `--fast` for format + lint + mypy only, or `--clean` to require a clean
working tree in `release_check.py`.

To catch formatting, lint, and typing errors automatically on commit, install
the hooks configured in `.pre-commit-config.yaml`:

```bash
pre-commit install
```

Build the distribution as a final packaging check:

```bash
python -m build
```

## CI status

`main` is protected. The wheel/release gate, the Python 3.12 import job, the
Windows Python 3.12 test cell (`test (windows-latest, 3.12)`), the vendored
example run, and the CodeQL analysis jobs (`Analyze (python)`,
`Analyze (actions)`) are required status checks before a pull request merges,
and force-pushes and branch deletions are blocked.

The remaining 3.12–3.15 matrix cells run alongside those required jobs, so read
the run rather than the badge: a queued Windows cell is not green. macOS runs
on `main`, tags and a weekly schedule, not on pull requests. An
extracted-sdist suite (job `sdist-suite`) runs on every pull request and
verifies that the sdist's bundled tests pass, but it is not a required
branch-protection check; read that run too. A green tag run is the strongest
evidence for a release.

## Tests for new functionality

New functionality lands with tests. The suite runs in CI with a 90% line
coverage floor (`--cov-fail-under=90`), so behaviour added without tests fails
the build; a change that fixes a bug should include a regression test.

## Rules

- `src/python_mcp_bootstrap/core.py` stays stdlib-only.
- `core.py` must remain importable and runnable on Python 3.9+ so it can
  detect older interpreters and provision the pinned Python (`3.15` by default)
  via `--install-python`; CI runs the suite on the 3.12–3.15 lines and
  smoke-tests the vendored core on Python 3.9.
- Never import `mcp` from the bootstrap path.
- Never add an install, download, or provisioning subprocess before explicit
  consent. Version probes and the isolated import check may run before consent.
- Never use `shell=True`.
- Keep machine-specific paths, credentials, and private labels out of tracked
  files.

## Release

Releases are draft-first because GitHub release immutability is enabled: assets
cannot be attached after a release is published. Build and attach them while
the release is still a draft, verify, then publish the draft.

Commits and tags in this public repository must not use `[skip ci]`.
GitHub also skips tag-push workflows when the tagged commit message
contains it.

1. Merge the version bump — the `__version__` in
   `src/python_mcp_bootstrap/__init__.py` (there is no version in
   `pyproject.toml`) — plus the changelog entry and
   `docs/releases/<version>.md` to `main` with all checks green.
2. From a clean `main`, run the release check and create the annotated tag:

   ```bash
   git pull --ff-only
   python scripts/release_check.py
   git tag -a v<version> -m "python-mcp-bootstrap v<version>"
   git push origin v<version>
   ```

3. Prepare the draft. This builds with the pinned backend, writes
   `SHA256SUMS`, creates or reuses a **draft** release, uploads the assets,
   attests provenance, signs every artifact, and re-runs the release check
   against the draft. It never publishes the release and never talks to PyPI.

   ```bash
   gh workflow run prepare-release.yml --ref main -f tag=v<version>
   gh run watch <run-id>
   gh release view v<version> --json isDraft,assets \
     --jq '{draft:.isDraft, assets:[.assets[].name]}'
   ```

   The draft must have exactly seven assets: wheel, sdist, `SHA256SUMS`, three
   `.sigstore.json` bundles, and `provenance.intoto.jsonl`.

4. Verify the draft before flipping it:

   ```bash
   gh release download v<version> --dir /tmp/release-check \
     --pattern '*.whl' --pattern '*.tar.gz' --pattern SHA256SUMS
   python scripts/release_check.py --tag v<version> --dist /tmp/release-check
   gh attestation verify /tmp/release-check/*.whl \
     --repo 4zhmv6zvj2-afk/python-mcp-bootstrap
   ```

   Do not publish on partial success.

5. Publish the draft. This is irreversible: it makes the release immutable and
   locks the tag.

   ```bash
   gh release edit v<version> --draft=false --latest
   ```

   Publishing fires `publish.yml`, which downloads the published assets,
   runs the same `release_check.py --tag` on that `dist/`, verifies signatures
   and provenance, and only then publishes to PyPI under the `pypi`
   environment. It has no permission to modify release assets.

6. Never hand-attach assets, never publish a draft before every check passes,
   and do not edit a published release: GitHub refuses asset changes there. If
   a step fails before PyPI, fix and re-run the workflow; the version is not
   consumed until PyPI accepts it. If PyPI accepts and something later fails,
   the next version fixes it.

`sign-release.yml` remains for mutable or draft releases created outside this
flow; it cannot modify an immutable release.

Never upload test artifacts to real PyPI: a deleted release permanently
reserves its filenames, so a rehearsal upload can burn a version number for
good. Use TestPyPI for upload rehearsals and the draft-first flow above for
real releases.

Before tagging, confirm the version has never been uploaded: with project
owner access, open the project's Manage → History page and check that no
`Version <x.y.z> created` row exists. PyPI permanently reserves filenames
from deleted releases, and
`https://pypi.org/pypi/<project>/<version>/json` returns 404 both for a
version that was never published and for one whose release was deleted, so
History is the only reliable check. If a row exists, use the next free
version number instead.

## Scope

The core owns interpreter selection, consent, provisioning, verification, and
handoff. MCP server behavior and consumer-specific install steps belong in the
consumer repositories.
