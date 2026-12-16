"""Workflow guardrails: preparing artifacts and publishing them stay separate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

pytestmark = pytest.mark.skipif(
    not WORKFLOWS.is_dir(),
    reason="workflow files are not shipped in the sdist",
)


def _load(name: str) -> dict[str, Any]:
    yaml = YAML(typ="base")  # every scalar is a string, so ``on:`` stays "on"
    data = yaml.load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _steps(document: dict[str, Any], job: str) -> list[dict[str, Any]]:
    return document["jobs"][job]["steps"]


def _runs(document: dict[str, Any], job: str) -> list[str]:
    return [str(step["run"]) for step in _steps(document, job) if "run" in step]


def test_publish_workflow_cannot_modify_release_assets() -> None:
    doc = _load("publish.yml")
    job = doc["jobs"]["publish"]
    assert doc.get("permissions", {}).get("contents", "read") == "read"
    assert job.get("permissions", {}).get("contents", "read") == "read"
    assert job.get("environment") == "pypi"
    steps = _steps(doc, "publish")
    assert all("gh release upload" not in str(step.get("run", "")) for step in steps)
    pypa = [i for i, s in enumerate(steps) if "gh-action-pypi-publish" in str(s.get("uses", ""))]
    assert len(pypa) == 1 and steps[pypa[0]]["with"]["packages-dir"] == "pypi-dist/"
    assert any("python scripts/release_check.py" in str(s.get("run", "")) for s in steps[: pypa[0]])


def test_publish_verifies_sigstore_bundles_before_pypi() -> None:
    doc = _load("publish.yml")
    steps = _steps(doc, "publish")
    names = [str(s.get("name", "")) for s in steps]
    dl = next(s for s in steps if s.get("name") == "Download published distributions")
    assert "*.sigstore.json" in str(dl["run"])
    assert any("sigstore/cosign-installer" in str(s.get("uses", "")) for s in steps)

    run = str(next(s for s in steps if s.get("name") == "Verify Sigstore bundles")["run"])
    assert all(
        tok in run
        for tok in ("cosign verify-blob", "prepare-release.yml", "certificate-oidc-issuer")
    )
    assert any(
        line.strip() == "issuer='https://token.actions.githubusercontent.com'"
        for line in run.splitlines()
    )

    vi = names.index("Verify Sigstore bundles")
    assert vi < names.index("Stage PyPI distributions only")
    assert vi < names.index("Publish with OIDC trusted publishing")
    staged = next(s for s in steps if s.get("name") == "Stage PyPI distributions only")
    assert ".sigstore.json" not in str(staged["run"])


def test_prepare_release_and_draft_immutability_guards() -> None:
    prep = _load("prepare-release.yml")
    job, runs = prep["jobs"]["prepare"], _runs(prep, "prepare")
    assert "gh-action-pypi-publish" not in " ".join(
        str(s.get("uses", "")) for s in _steps(prep, "prepare")
    )
    assert "environment" not in job and job["permissions"]["contents"] == "write"
    assert any("gh release create" in r and "--draft" in r for r in runs)
    assert any("gh release upload" in r for r in runs)
    create = next(r for r in runs if "gh release create" in r)
    assert "releases?per_page=100" in create and "select(.tag_name" in create
    assert all("gh release view" not in r for r in runs)

    guard = next(
        r for r in _runs(_load("publish.yml"), "publish") if ".draft" in r and ".immutable" in r
    )
    assert "still a draft" in guard and "not immutable" in guard
