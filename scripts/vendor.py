#!/usr/bin/env python3
"""Compatibility shim delegating to ``python_mcp_bootstrap.vendor`` from this checkout."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src" / "python_mcp_bootstrap" / "core.py"
_SRC = str(ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from python_mcp_bootstrap import vendor as _pkg_vendor  # noqa: E402
from python_mcp_bootstrap.vendor import (  # noqa: E402
    MANIFEST_NAME,
    NAME,
    SOURCE,
    STARTER_FILES,
    SourceSnapshot,
    VendoredFile,
    VendorPlan,
    sha256,
)


def package_version(root: Path = ROOT) -> str:
    return _pkg_vendor.package_version(root)


def git_commit(root: Path = ROOT) -> str:
    return _pkg_vendor.git_commit(root)


def vendor(
    target: Path,
    dest: str,
    *,
    tag: str | None = None,
    source: str = SOURCE,
    check: bool = False,
    source_root: Path = ROOT,
    with_starters: bool = False,
    starters_dir: str | None = None,
) -> dict[str, Any]:
    return _pkg_vendor.vendor(
        target,
        dest,
        tag=tag,
        source=source,
        check=check,
        source_root=source_root,
        with_starters=with_starters,
        starters_dir=starters_dir,
    )


def main(argv: list[str] | None = None) -> int:
    return _pkg_vendor.main(argv, source_root=ROOT)


__all__ = [
    "CORE",
    "MANIFEST_NAME",
    "NAME",
    "ROOT",
    "SOURCE",
    "STARTER_FILES",
    "SourceSnapshot",
    "VendorPlan",
    "VendoredFile",
    "git_commit",
    "main",
    "package_version",
    "sha256",
    "vendor",
]

if __name__ == "__main__":
    raise SystemExit(main())
