"""Workflow guardrails: preparing artifacts and publishing them stay separate."""

from __future__ import annotations

import re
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


def test_all_workflows_pin_shas_disable_checkout_creds_and_stay_read_only() -> None:
    sha_re = re.compile(r"^.+@[0-9a-f]{40}$")
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert files
    for wf in files:
        doc = _load(wf.name)
        perms = doc.get("permissions")
        assert perms == "read-all" or (isinstance(perms, dict) and perms == {"contents": "read"}), (
            f"{wf.name} top-level permissions must be read-only, got {perms!r}"
        )
        for job_name, job in doc["jobs"].items():
            if "uses" in job:
                assert sha_re.fullmatch(str(job["uses"])), (
                    f"{wf.name}:{job_name} uses unpinned ref {job['uses']!r}"
                )
            for step in job.get("steps", []):
                uses = str(step.get("uses", ""))
                if not uses:
                    continue
                assert sha_re.fullmatch(uses), f"{wf.name}:{job_name} uses unpinned ref {uses!r}"
                if uses.startswith("actions/checkout@"):
                    persist = step.get("with", {}).get("persist-credentials")
                    assert str(persist).lower() == "false", (
                        f"{wf.name}:{job_name} checkout must set persist-credentials: false"
                    )


def test_security_and_reproduce_workflows_exist_with_least_privilege() -> None:
    zizmor = _load("zizmor.yml")
    z_job = zizmor["jobs"]["zizmor"]
    assert z_job["runs-on"] == "ubuntu-24.04"
    assert z_job["permissions"] == {
        "contents": "read",
        "security-events": "write",
        "actions": "read",
    }
    z_steps = [
        s for s in _steps(zizmor, "zizmor") if "zizmorcore/zizmor-action@" in str(s.get("uses", ""))
    ]
    assert len(z_steps) == 2
    assert z_steps[0]["with"]["advanced-security"] == "true"
    assert z_steps[1]["with"]["advanced-security"] == "false"
    assert z_steps[1]["with"]["annotations"] == "true"
    assert all(s["with"]["fail-on-no-inputs"] == "true" for s in z_steps)

    osv = _load("osv-scanner.yml")
    o_job = osv["jobs"]["scan-locks"]
    assert o_job["permissions"] == {
        "contents": "read",
        "security-events": "write",
        "actions": "read",
    }
    assert "google/osv-scanner-action/" in str(o_job["uses"])
    assert o_job["with"]["upload-sarif"] == "true"
    assert o_job["with"]["fail-on-vuln"] == "false"
    scan_args = str(o_job["with"]["scan-args"])
    for lockfile in (
        "requirements-build.txt",
        "requirements-ci.txt",
        "requirements-test312.txt",
        "requirements-uv.txt",
    ):
        assert f"--lockfile={lockfile}" in scan_args

    repro = _load("reproduce.yml")
    r_job = repro["jobs"]["reproduce"]
    assert "permissions" not in r_job
    assert repro["permissions"] == {"contents": "read"}
    assert "schedule" in repro["on"] and "workflow_dispatch" in repro["on"]
    r_runs = _runs(repro, "reproduce")
    assert all("gh release upload" not in r for r in r_runs)
    assert any("sha256sum -c SHA256SUMS" in r for r in r_runs)
    assert any("merge-base --is-ancestor" in r for r in r_runs)
    resolve_step = next(s for s in _steps(repro, "reproduce") if s.get("id") == "release")
    err_lines = [line for line in str(resolve_step["run"]).splitlines() if "::error::" in line]
    invalid_tag_err = next(line for line in err_lines if "invalid release tag" in line)
    assert "$tag" not in invalid_tag_err and "${tag}" not in invalid_tag_err
    verify_step = next(
        s for s in _steps(repro, "reproduce") if "merge-base --is-ancestor" in str(s.get("run", ""))
    )
    assert "GH_TOKEN" in verify_step.get("env", {})
    assert "gh api" in str(verify_step["run"]) and ".default_branch" in str(verify_step["run"])


def test_ci_concurrency_shellcheck_hygiene_and_reproducible_release_parity() -> None:
    ci = _load("ci.yml")
    conc = ci.get("concurrency", {})
    assert conc.get("group") == "${{ github.workflow }}-${{ github.ref }}"
    assert "github.ref_type != 'tag'" in str(conc.get("cancel-in-progress", ""))

    pkg_steps = _steps(ci, "package")
    pkg_runs = _runs(ci, "package")
    assert any(
        "shellcheck src/python_mcp_bootstrap/bootstrap.sh scripts/ci_failed_log.sh" in r
        for r in pkg_runs
    )
    rel_step = next(s for s in pkg_steps if "scripts/release_check.py" in str(s.get("run", "")))
    assert "if" not in rel_step
    assert "hygiene" in str(rel_step.get("name", "")).lower()

    prep = _load("prepare-release.yml")
    repro = _load("reproduce.yml")
    assert (
        prep["jobs"]["prepare"]["runs-on"]
        == repro["jobs"]["reproduce"]["runs-on"]
        == "ubuntu-24.04"
    )
    for doc, job in ((prep, "prepare"), (repro, "reproduce")):
        runs = _runs(doc, job)
        assert any("SOURCE_DATE_EPOCH=" in r and "GITHUB_ENV" in r for r in runs)
        assert any("python scripts/reproducible_build.py --outdir " in r for r in runs)

    prep_steps = _steps(prep, "prepare")
    idx_epoch = next(
        i for i, s in enumerate(prep_steps) if "SOURCE_DATE_EPOCH=" in str(s.get("run", ""))
    )
    idx_build = next(
        i
        for i, s in enumerate(prep_steps)
        if "scripts/reproducible_build.py" in str(s.get("run", ""))
    )
    idx_sums = next(i for i, s in enumerate(prep_steps) if s.get("name") == "Write SHA256SUMS")
    idx_upload = next(
        i for i, s in enumerate(prep_steps) if s.get("name") == "Upload release artifacts"
    )
    idx_attest = next(
        i for i, s in enumerate(prep_steps) if s.get("name") == "Attest build provenance"
    )
    idx_sign = next(
        i for i, s in enumerate(prep_steps) if s.get("name") == "Sign release artifacts"
    )
    assert idx_epoch < idx_build < idx_sums < idx_upload < idx_attest < idx_sign

    for wf_name, job_name in (
        ("prepare-release.yml", "prepare"),
        ("publish.yml", "publish"),
        ("sign-release.yml", "sign"),
    ):
        cosign_step = next(
            s
            for s in _steps(_load(wf_name), job_name)
            if "sigstore/cosign-installer@" in str(s.get("uses", ""))
        )
        assert cosign_step["with"]["cosign-release"] == "v3.1.5"
