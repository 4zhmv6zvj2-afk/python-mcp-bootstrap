#!/usr/bin/env python3
"""Build wheel and sdist twice under SOURCE_DATE_EPOCH and verify exact SHA-256 parity."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

REPO = Path(__file__).resolve().parents[1]
_EPOCH_RE = re.compile(r"[0-9]+")


class Runner(Protocol):
    """Callable seam executing one isolated build invocation."""

    def __call__(
        self, cmd: list[str], *, cwd: Path, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]: ...


def _default_runner(
    cmd: list[str], *, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def resolve_epoch(
    explicit: int | None = None,
    *,
    root: Path = REPO,
    env: Mapping[str, str] | None = None,
) -> int:
    """Resolve a non-negative SOURCE_DATE_EPOCH from CLI, env, or Git commit timestamp."""
    if explicit is not None:
        if explicit < 0:
            raise ValueError(
                "SOURCE_DATE_EPOCH must be a non-negative integer; "
                "pass --epoch <seconds> or unset SOURCE_DATE_EPOCH"
            )
        return explicit
    source_env = os.environ if env is None else env
    if (raw := source_env.get("SOURCE_DATE_EPOCH")) is not None:
        stripped = raw.strip()
        if not _EPOCH_RE.fullmatch(stripped):
            raise ValueError(
                f"invalid SOURCE_DATE_EPOCH {raw!r}; "
                "set a non-negative integer or pass --epoch <seconds>"
            )
        return int(stripped)
    res = subprocess.run(
        ["git", "-C", str(root), "log", "-1", "--format=%ct"],
        capture_output=True,
        text=True,
        check=False,
    )
    ts = res.stdout.strip()
    if res.returncode != 0 or not _EPOCH_RE.fullmatch(ts):
        raise RuntimeError(
            "could not resolve SOURCE_DATE_EPOCH from git history; "
            "set SOURCE_DATE_EPOCH or pass --epoch <seconds>"
        )
    return int(ts)


def _sha256_file(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _hash_artifacts(directory: Path) -> dict[str, str]:
    wheels = sorted(directory.glob("*.whl"))
    sdists = sorted(directory.glob("*.tar.gz"))
    if not wheels:
        raise RuntimeError(f"build in {directory} produced no .whl artifact")
    if not sdists:
        raise RuntimeError(f"build in {directory} produced no .tar.gz artifact")
    return {p.name: _sha256_file(p) for p in (*wheels, *sdists)}


def _remove_build_dir(build_dir: Path) -> None:
    if build_dir.exists():
        shutil.rmtree(build_dir)


def reproducible_build(
    outdir: Path,
    *,
    epoch: int | None = None,
    root: Path = REPO,
    runner: Runner | None = None,
) -> int:
    """Run two clean builds and copy artifacts to ``outdir`` only when SHA-256 digests match."""
    try:
        epoch_val = resolve_epoch(epoch, root=root)
    except (ValueError, RuntimeError) as exc:
        print(f"reproducible build failed: {exc}", file=sys.stderr)
        return 1

    run_build = _default_runner if runner is None else runner
    build_env = {**os.environ, "SOURCE_DATE_EPOCH": str(epoch_val)}
    build_dir = root / "build"

    with tempfile.TemporaryDirectory(prefix="repro-build-") as tmp:
        b1 = Path(tmp) / "build1"
        b2 = Path(tmp) / "build2"
        b1.mkdir()
        b2.mkdir()
        try:
            for label, target in (("build 1", b1), ("build 2", b2)):
                _remove_build_dir(build_dir)
                cmd = [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(target)]
                res = run_build(cmd, cwd=root, env=build_env)
                if res.returncode != 0:
                    detail = (res.stderr or res.stdout).strip()
                    print(
                        f"reproducible build failed during {label} (exit {res.returncode}): "
                        f"{detail}",
                        file=sys.stderr,
                    )
                    return 1
        finally:
            _remove_build_dir(build_dir)

        try:
            h1 = _hash_artifacts(b1)
            h2 = _hash_artifacts(b2)
        except RuntimeError as exc:
            print(f"reproducible build failed: {exc}", file=sys.stderr)
            return 1

        print(f"Reproducible build SHA-256 comparison (SOURCE_DATE_EPOCH={epoch_val}):")
        for name in sorted(set(h1) | set(h2)):
            print(
                f"  {name}: build1={h1.get(name, '<missing>')} build2={h2.get(name, '<missing>')}"
            )
        if h1 != h2:
            print(
                f"reproducible build failed: SHA-256 mismatch between build 1 and build 2; "
                f"nothing copied to {outdir}",
                file=sys.stderr,
            )
            return 1

        outdir.mkdir(parents=True, exist_ok=True)
        for name in sorted(h1):
            shutil.copy2(b1 / name, outdir / name)
        print(f"reproducible build: exact SHA-256 match; copied {len(h1)} artifacts to {outdir}")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", type=Path, default=REPO / "dist")
    parser.add_argument("--epoch", type=int, default=None)
    args = parser.parse_args(argv)
    return reproducible_build(args.outdir, epoch=args.epoch)


if __name__ == "__main__":
    raise SystemExit(main())
