# Coding Standards

Judgement-call standards enforced during code review. Mechanical checks (formatting, linting, strict typing, stdlib-only core, no `shell=True`, coverage floor, release invariants) run via `python scripts/check.py`.

## Two-stage vendorable architecture

Stage 1 Python-free starters (`src/python_mcp_bootstrap/bootstrap.sh`, `src/python_mcp_bootstrap/bootstrap.ps1`) handle zero-Python provisioning and pinned `uv` acquisition, while Stage 2 runtime logic stays self-contained in `src/python_mcp_bootstrap/core.py` (Python 3.12+ stdlib-only); consumers vendor all three files via `scripts/vendor.py --with-starters` (or `core.py` alone when Python 3.12+ is guaranteed). Keep MCP server behavior and consumer-specific install steps in consumer repositories.

## Seam-level testing

Exercise behavior through public entry points and callbacks (`run`, `probe`, `exec_fn`, `uv`, `current`, `main_fn`) or deepened seams (`ReleaseStore`, `SourceSnapshot`) rather than duplicating private logic. Add a new seam only when a second real adapter (such as an in-memory test double alongside production I/O) earns it.

## Cross-platform test fixtures

Build fixtures so POSIX and Windows runs stay aligned:
- Resolve fake `.venv` paths through the same host platform (`venv_python(...)`, `_venv_python_for_platform(...)`, or `os.name == "nt"`).
- Normalize symlink/path assertions where Windows adds extended-length (`\\?\`) prefixes.
- Write byte-exact fixtures with `write_bytes()` or explicit `newline="\n"`.

## Domain vocabulary alignment

Use the canonical terms in [GLOSSARY.md](GLOSSARY.md) consistently across symbol names, docstrings, report payloads, and documentation.

## Contract and threat-model alignment

Changes to exit codes, JSON report shapes, consent gates, subprocess invocation, or credential redaction land in the same PR as matching updates to [docs/contract.md](docs/contract.md) and [THREAT-MODEL.md](THREAT-MODEL.md).

## Minimal comments

Fix unclear naming or structure first. Keep comments for tool directives or external constraints that code cannot express; avoid section banners and narration of what the code does.

## Feature-aligned tests

Keep non-vendorable helpers and tests organized as one topic per small file with a matching test file (keeping `core.py` intentionally single-file for vendoring): extract shared checks first, and never create catch-all files. Add tests to the feature's existing test file rather than creating `test_pr*`, `test_wave*`, `*_polish.py`, or `*_fixes.py` buckets.

## Keep large modules from growing (Boy Scout Rule)

Keep `src/python_mcp_bootstrap/core.py` under ~1,500 lines and functions focused under ~150 lines. When changing a large module or function, extract the touched piece into a focused helper instead of rewriting untouched working code.
