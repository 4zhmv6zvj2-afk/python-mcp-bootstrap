"""Hatchling build hook to stamp deterministic commit metadata into builds."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

_COMMIT_HEX_RE = re.compile(r"^[0-9a-f]{40}$")
_TARGET_DESTS = {
    "sdist": "src/python_mcp_bootstrap/_build_meta.json",
    "wheel": "python_mcp_bootstrap/_build_meta.json",
}


def _git_commit_sha(root: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha if _COMMIT_HEX_RE.fullmatch(sha) else None


class CustomBuildHook(BuildHookInterface[Any]):
    """Stamp ``_build_meta.json`` with the Git HEAD SHA for sdist and wheel builds."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None

    def _cleanup(self) -> None:
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        del version
        if self.target_name == "editable":
            return
        dest = _TARGET_DESTS.get(self.target_name)
        if dest is None:
            return

        existing = Path(self.root) / "src" / "python_mcp_bootstrap" / "_build_meta.json"
        if existing.is_file():
            return

        sha = _git_commit_sha(self.root)
        if sha is None:
            return

        self._cleanup()
        self._temp_dir = tempfile.TemporaryDirectory(prefix="pmb-build-meta-")
        try:
            meta_path = Path(self._temp_dir.name) / "_build_meta.json"
            payload = json.dumps({"commit": sha}) + "\n"
            meta_path.write_text(payload, encoding="utf-8", newline="\n")
            force_include = build_data.setdefault("force_include", {})
            force_include[str(meta_path)] = dest
        except Exception:
            self._cleanup()
            raise

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        del version, build_data, artifact_path
        self._cleanup()
