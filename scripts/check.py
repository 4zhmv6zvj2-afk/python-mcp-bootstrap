#!/usr/bin/env python3
"""Run the repository's local verification checks in one command.

Mirrors the CI checks locally: Ruff format, Ruff lint, strict mypy, pytest with
the 90% coverage floor, ``scripts/release_check.py``, and the vendoring smoke
check in an isolated temporary directory.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR_DEST = "_vendor/python_mcp_bootstrap.py"

CommandRunner = Callable[[list[str], Path], int]


def _run_subprocess(command: list[str], cwd: Path) -> int:
    completed = subprocess.run(command, cwd=cwd, check=False)
    return completed.returncode


def build_steps(
    root: Path = ROOT,
    *,
    python: str = sys.executable,
    fast: bool = False,
    clean: bool = False,
    vendor_target: Path | None = None,
) -> list[tuple[str, list[str]]]:
    """Return the ordered ``(label, argv)`` verification steps."""

    steps: list[tuple[str, list[str]]] = [
        ("ruff format", [python, "-m", "ruff", "format", "--check"]),
        ("ruff check", [python, "-m", "ruff", "check"]),
        ("mypy", [python, "-m", "mypy"]),
    ]
    if fast:
        return steps

    steps.append(("pytest", [python, "-m", "pytest", "--cov", "--cov-fail-under=90"]))

    release_cmd = [python, str(root / "scripts" / "release_check.py")]
    if not clean:
        release_cmd.append("--allow-dirty")
    steps.append(("release_check", release_cmd))

    if vendor_target is not None:
        vendor_script = str(root / "scripts" / "vendor.py")
        steps.append(
            (
                "vendor smoke",
                [python, vendor_script, "--target", str(vendor_target), "--dest", VENDOR_DEST],
            )
        )
        steps.append(
            (
                "vendor check",
                [
                    python,
                    vendor_script,
                    "--target",
                    str(vendor_target),
                    "--dest",
                    VENDOR_DEST,
                    "--check",
                ],
            )
        )

    return steps


def run_checks(
    root: Path = ROOT,
    *,
    python: str = sys.executable,
    fast: bool = False,
    clean: bool = False,
    runner: CommandRunner = _run_subprocess,
) -> int:
    """Execute the verification steps and stop at the first failure."""

    if fast:
        steps = build_steps(root, python=python, fast=True, clean=clean)
        return _execute(steps, root, runner)

    with tempfile.TemporaryDirectory(prefix="pmb-vendor-smoke-") as tmp:
        steps = build_steps(
            root,
            python=python,
            fast=False,
            clean=clean,
            vendor_target=Path(tmp),
        )
        return _execute(steps, root, runner)


def _execute(steps: list[tuple[str, list[str]]], root: Path, runner: CommandRunner) -> int:
    for label, command in steps:
        print(f"==> {label}", flush=True)
        code = runner(command, root)
        if code != 0:
            print(f"check failed at {label} (exit {code})", file=sys.stderr)
            return code
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Run format, lint, and mypy only (skip pytest, release_check, and vendor smoke).",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Run scripts/release_check.py in strict clean-working-tree mode.",
    )
    args = parser.parse_args(argv)
    return run_checks(fast=args.fast, clean=args.clean)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
