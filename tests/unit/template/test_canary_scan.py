"""The scaffold's cd.yml scans the canary image before it is pushed (#100).

Fast checks read the template source; the slow check renders the docker profile and
runs actionlint on the result.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CD = ROOT / "template" / "_scaffold" / ".github" / "workflows" / "cd.yml.jinja"
SCAN = re.compile(r"uses: anchore/scan-action@([0-9a-f]{40}) # v\d")


def _canary_job(text: str) -> str:
    m = re.search(r"^  build-canary:\n(.*?)(?=^  promote:)", text, re.M | re.S)
    assert m, "cd.yml.jinja has no build-canary job before promote"
    return m.group(1)


def _order(job: str) -> list[str]:
    marks = {
        "build": job.find("docker/build-push-action@"),
        "scan": job.find("anchore/scan-action@"),
        "push": job.find('docker push "$tag"'),
    }
    assert all(v >= 0 for v in marks.values()), f"missing step: {marks}"
    return sorted(marks, key=marks.__getitem__)


def test_scan_runs_between_build_and_push() -> None:
    assert _order(_canary_job(CD.read_text())) == ["build", "scan", "push"]


def test_build_step_does_not_push() -> None:
    job = _canary_job(CD.read_text())
    build = job[job.find("docker/build-push-action@") : job.find("anchore/scan-action@")]
    assert "push: false" in build and "load: true" in build
    assert "push: true" not in job


def test_scan_is_pinned_and_fails_the_job() -> None:
    job = _canary_job(CD.read_text())
    assert SCAN.search(job), "scan action must be pinned to a full commit with a '# vN' comment"
    assert "fail-build: true" in job
    assert re.search(r"severity-cutoff: (critical|high)", job)


def test_teeth_scan_after_push_is_caught() -> None:
    job = _canary_job(CD.read_text())
    scan_start = job.find("      - name: Scan the canary image")
    push_start = job.find("      # Push exactly the tags")
    scan_block = job[scan_start:push_start]
    moved = job.replace(scan_block, "") + scan_block
    assert _order(moved) == ["build", "push", "scan"]


@pytest.fixture(scope="module")
def rendered_cd(tmp_path_factory: pytest.TempPathFactory) -> Path:
    dst = tmp_path_factory.mktemp("canary-scan")
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", "-d", "project_name=TestProject", "-d", "scaffold_full_project=true",
        "-d", "global_skills_source=none", "-d", "enable_macos_notifications=false",
        "-d", "primary_chat_agent=lg_agent", "-d", "deployment_target=docker",
        str(ROOT), str(dst),
    ]  # fmt: skip
    r = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, (r.stderr or r.stdout)[-800:]
    cd = dst / ".github" / "workflows" / "cd.yml"
    assert cd.is_file(), "docker profile rendered no cd.yml"
    return cd


@pytest.mark.slow
def test_rendered_canary_job_parses_and_orders_steps(rendered_cd: Path) -> None:
    steps = yaml.safe_load(rendered_cd.read_text())["jobs"]["build-canary"]["steps"]
    kinds = [
        "build" if "build-push-action" in s.get("uses", "")
        else "scan" if "scan-action" in s.get("uses", "")
        else "push" if "docker push" in s.get("run", "")
        else None
        for s in steps
    ]  # fmt: skip
    assert [k for k in kinds if k] == ["build", "scan", "push"]


@pytest.mark.slow
def test_rendered_cd_passes_actionlint(rendered_cd: Path) -> None:
    if shutil.which("actionlint") is None:
        pytest.skip("actionlint not installed (the workflow-lint CI job has it)")
    r = subprocess.run(["actionlint", str(rendered_cd)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
