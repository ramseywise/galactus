"""The scaffold's docker smoke job and the launch points that must refuse to start (#98).

Text checks on the template sources; the rendered job is parsed in the render matrix.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCAFFOLD = ROOT / "template" / "_scaffold"
AI = SCAFFOLD / "{{ py_project_root }}" / "{{ ai_source_root }}"
CI = SCAFFOLD / ".github" / "workflows" / "ci.yml.jinja"
AUTH = AI / "middleware" / "auth.py.jinja"
GATEWAY = AI / "agents" / "{{ lg_agent_dir }}" / "model" / "gateway.py"

# One launch point per file shape; each must pin `--lifespan on` so the start-time
# refusal exits non-zero instead of serving.
LAUNCH_POINTS = [
    SCAFFOLD / "Makefile.jinja",
    SCAFFOLD / ".vscode" / "launch.json.jinja",
    SCAFFOLD / "railway.toml.jinja",
    SCAFFOLD / "infrastructure" / "containers" / "{{ lg_agent_dir }}" / "Dockerfile.jinja",
]


def _job() -> str:
    text = CI.read_text()
    m = re.search(r"^  docker:\n(?:.*\n)*?(?=^  audit:)", text, re.M)
    assert m, "ci.yml.jinja has no docker job before audit"
    return m.group(0)


@pytest.mark.parametrize("path", LAUNCH_POINTS, ids=lambda p: p.name)
def test_launch_point_pins_lifespan_on(path: Path) -> None:
    text = path.read_text()
    assert "uvicorn" in text or path.name == "launch.json.jinja"
    if path.name == "launch.json.jinja":
        assert re.search(r'"--lifespan",\s*"on"', text)
    else:
        assert "--lifespan on" in text
    assert "--lifespan off" not in text


def test_job_is_gated_on_lg_agent_without_corpus_pipeline() -> None:
    job = (CI.read_text().split("  docker:")[0]).rsplit("{%-", 1)[1]
    assert "scaffold_full_project" in job
    assert "lg_agent" in job
    assert "not has_corpus_pipeline" in job


def test_job_checks_the_refusal_text_not_just_the_exit_code() -> None:
    job = _job()
    assert "test -s" in job, "an empty expected-text file would match everything"
    assert "grep -F -f" in job
    assert "124" in job, "a timeout must not count as a refusal"


def test_job_reads_refusal_text_from_the_source_constants() -> None:
    job = _job()
    for const, src in (("AUTH_SECRET_REFUSAL", AUTH), ("FAKE_MODEL_REFUSAL", GATEWAY)):
        assert const in job
        assert re.search(rf'^{const} = "', src.read_text(), re.M), (
            f"{const} must be a single-line string constant for the job's sed"
        )


def test_job_uses_fake_model_markers_and_no_real_key() -> None:
    job = _job()
    assert "LG_FAKE_MODEL=1" in job and "CI_SMOKE=1" in job
    assert "ANTHROPIC_API_KEY=ci-not-real" in job
    assert "X-Fake-Model" in job.replace("x-fake-model", "X-Fake-Model")
    assert "docker push" not in job and "login" not in job


def test_job_keeps_pinned_actions_and_read_only_checkout() -> None:
    job = _job()
    assert "persist-credentials: false" in job
    assert re.search(r"astral-sh/setup-uv@[0-9a-f]{40}", job)


def test_job_checks_the_lifespan_off_per_request_refusal() -> None:
    assert "--lifespan off" in _job()


DOCKERFILE = LAUNCH_POINTS[-1]
LG_AGENT = AI / "agents" / "{{ lg_agent_dir }}"


def test_image_copies_every_top_level_tree_the_agent_imports() -> None:
    # Found by running the job locally (2026-12-27): verification_loop imports `evals`,
    # the image copied only src/ and core/, so the app died at import and no refusal ran.
    imported = set()
    for path in LG_AGENT.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".jinja"}:
            imported |= set(re.findall(r"^(?:from|import) (evals|core)\b", path.read_text(), re.M))
    copies = DOCKERFILE.read_text()
    tree = {"evals": "{{ eval_root }}", "core": "core"}
    for name in sorted(imported):
        assert f"COPY {tree[name]}/ ./{tree[name]}/" in copies, f"image does not copy {name}/"


def test_job_does_not_create_the_token_venv_twice() -> None:
    # RUNNER_TEMP is shared by every step of a job, and `uv venv` refuses an existing
    # directory, so the second step must reuse the first step's venv.
    job = _job()
    assert '\n          uv venv "$RUNNER_TEMP/jwt"' not in job
    assert job.count('[ -x "$RUNNER_TEMP/jwt/bin/python" ] || uv venv "$RUNNER_TEMP/jwt"') == 2
