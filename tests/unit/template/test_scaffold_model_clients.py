"""Scaffold model clients come from one factory with a timeout and retry budget (#80.1).

Conformance check for contract 6 of `.claude/specs/ai-reliability-contract.md`:
"Eval model clients use the same timeout and retry budget as production".
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCAFFOLD = ROOT / "template" / "_scaffold"
SCRIPT = SCAFFOLD / "scripts" / "check_model_clients.py"


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


def write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


def test_scaffold_has_no_bare_model_clients() -> None:
    r = run(SCAFFOLD)
    assert r.returncode == 0, r.stdout


def test_bare_constructor_is_flagged(tmp_path: Path) -> None:
    write(tmp_path, "evals/judge.py", "import anthropic\nc = anthropic.Anthropic()\n")
    r = run(tmp_path)
    assert r.returncode == 1
    assert "evals/judge.py:2" in r.stdout


@pytest.mark.parametrize(
    "body",
    [
        "import anthropic as a\nc = a.AsyncAnthropic(timeout=1, max_retries=1)\n",
        "from anthropic import Anthropic as A\nc = A(timeout=1, max_retries=1)\n",
        "from langchain_anthropic import ChatAnthropic\nm = ChatAnthropic(model='x')\n",
        "import openai\nc = openai.OpenAI()\n",
    ],
)
def test_aliased_and_langchain_constructors_outside_factory_are_flagged(
    tmp_path: Path, body: str
) -> None:
    write(tmp_path, "evals/x.py", body)
    assert run(tmp_path).returncode == 1


def test_factory_without_budget_is_flagged(tmp_path: Path) -> None:
    write(
        tmp_path, "integrations/model/gateway.py", "import anthropic\nc = anthropic.Anthropic()\n"
    )
    r = run(tmp_path)
    assert r.returncode == 1
    assert "lacks timeout, max_retries" in r.stdout


def test_factory_with_budget_passes(tmp_path: Path) -> None:
    write(
        tmp_path,
        "integrations/model/gateway.py",
        "import anthropic\nc = anthropic.Anthropic(timeout=30, max_retries=2)\n",
    )
    assert run(tmp_path).returncode == 0


def test_unparsable_file_fails_closed(tmp_path: Path) -> None:
    write(tmp_path, "evals/broken.py", "def (:\n")
    assert run(tmp_path).returncode == 1


def test_check_is_wired_into_ci_pre_commit_and_makefile() -> None:
    ci = (SCAFFOLD / ".github" / "workflows" / "ci.yml.jinja").read_text()
    assert "python3 scripts/check_model_clients.py" in ci
    pre_commit = (SCAFFOLD / ".pre-commit-config.yaml").read_text()
    assert "id: check-model-clients" in pre_commit
    assert "scripts/check_model_clients.py" in pre_commit
    makefile = (SCAFFOLD / "Makefile.jinja").read_text()
    assert "check-model-clients:\n\tuv run python scripts/check_model_clients.py" in makefile


@pytest.mark.parametrize(
    "call",
    [
        "anthropic.Anthropic(timeout=None, max_retries=2)",
        "anthropic.Anthropic(timeout=30, max_retries=0)",
    ],
)
def test_factory_with_literal_disabled_budget_is_flagged(tmp_path: Path, call: str) -> None:
    write(tmp_path, "integrations/model/gateway.py", f"import anthropic\nc = {call}\n")
    r = run(tmp_path)
    assert r.returncode == 1
    assert "timeout=None" in r.stdout or "max_retries=0" in r.stdout


def test_factory_with_non_literal_budget_passes(tmp_path: Path) -> None:
    write(
        tmp_path,
        "integrations/model/gateway.py",
        "import anthropic\n"
        "c = anthropic.Anthropic(timeout=settings.llm_timeout_seconds, max_retries=settings.n)\n",
    )
    assert run(tmp_path).returncode == 0


@pytest.mark.parametrize(
    "body",
    [
        "from langchain_anthropic.chat_models import ChatAnthropic\nm = ChatAnthropic(model='x')\n",
        "from anthropic import *\nc = Anthropic()\n",
        "from openai import *\nc = AsyncOpenAI()\n",
        "import anthropic.types\nc = anthropic.Anthropic()\n",
    ],
)
def test_submodule_and_star_imports_are_recognised(tmp_path: Path, body: str) -> None:
    write(tmp_path, "evals/x.py", body)
    assert run(tmp_path).returncode == 1


def test_kwargs_splat_has_its_own_message(tmp_path: Path) -> None:
    write(
        tmp_path,
        "integrations/model/gateway.py",
        "import anthropic\nc = anthropic.Anthropic(**opts)\n",
    )
    r = run(tmp_path)
    assert r.returncode == 1
    assert "cannot be inspected" in r.stdout
    assert "lacks" not in r.stdout


def test_zero_files_scanned_fails(tmp_path: Path) -> None:
    r = run(tmp_path)
    assert r.returncode == 1
    assert "no Python files scanned" in r.stdout


def test_skipped_directories_are_pruned_not_descended(tmp_path: Path) -> None:
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import check_model_clients as mod
    finally:
        sys.path.remove(str(SCRIPT.parent))
    write(tmp_path, "node_modules/deep/pkg/a.py", "x = 1\n")
    write(tmp_path, ".venv/lib/b.py", "x = 1\n")
    write(tmp_path, "src/c.py", "x = 1\n")
    assert [p.name for p in mod.python_files(tmp_path)] == ["c.py"]
    # Only a skipped tree: nothing is scanned, so the check fails closed.
    only_skipped = tmp_path / "only"
    write(only_skipped, "node_modules/a.py", "import anthropic\nanthropic.Anthropic()\n")
    assert run(only_skipped).returncode == 1


def test_zero_retries_allowed_only_when_marked_as_metered(tmp_path: Path) -> None:
    write(
        tmp_path,
        "integrations/model/gateway.py",
        "import anthropic\n"
        "c = anthropic.Anthropic(\n"
        "    timeout=30,\n"
        "    max_retries=0,  # retries-metered: budget counts every call\n"
        ")\n",
    )
    assert run(tmp_path).returncode == 0


# --- rendered-project tests (slow: one real copier render, about 4 s) ---------------------

_RENDER_ARGS = [
    "-d", "project_name=TestProject",
    "-d", "scaffold_full_project=true",
    "-d", "include_agent_reference_library=false",
    "-d", "global_skills_source=none",
    "-d", "enable_macos_notifications=false",
    "-d", "primary_backend_language=python",
    "-d", "primary_chat_agent=lg_agent",
]  # fmt: skip

_JUDGE_FAILURE = """
import logging, sys, types
logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(message)s")
gw = types.ModuleType("integrations.model.gateway")
def get_client():
    raise RuntimeError("boom")
gw.get_client = get_client
for name in ("integrations", "integrations.model"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["integrations.model.gateway"] = gw
from evals.pipelines import grade
grade.main(["run", "--input", "data/evals/interactions_sample.jsonl", "--no-redact"])
"""


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Path:
    dst = tmp_path_factory.mktemp("rendered")
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", *_RENDER_ARGS, str(ROOT), str(dst),
    ]  # fmt: skip
    r = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, (r.stderr or r.stdout)[-800:]
    return dst


@pytest.mark.slow
def test_check_passes_on_a_rendered_project(rendered: Path) -> None:
    r = subprocess.run(
        [sys.executable, "scripts/check_model_clients.py"],
        capture_output=True, text=True, cwd=rendered,
    )  # fmt: skip
    assert r.returncode == 0, r.stdout


@pytest.mark.slow
def test_judge_failure_warns_and_run_counts_abstentions(rendered: Path) -> None:
    import os

    env = {**os.environ, "ANTHROPIC_API_KEY": "test-key-not-real", "PYTHONPATH": str(rendered)}
    r = subprocess.run(
        [sys.executable, "-c", _JUDGE_FAILURE],
        capture_output=True, text=True, cwd=rendered, env=env,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr[-1500:]
    assert "WARNING llm-judge-failed" in r.stderr
    assert "judge call(s) returned no verdict" in r.stderr


@pytest.mark.slow
def test_report_records_judge_abstentions_and_html_shows_them(rendered: Path) -> None:
    import os

    script = _JUDGE_FAILURE.split("from evals.pipelines import grade")[0] + (
        "from pathlib import Path\n"
        "from evals.pipelines import grade\n"
        "from evals.reports.renderer import render_html\n"
        "report = grade.run_grading(input_path=Path('data/evals/interactions_sample.jsonl'),"
        " use_judges=True, redact=False, sample_n=None, seed=42, gate=False)\n"
        "print('ABSTAINED', report.judge_abstained)\n"
        "print('HTML_SHOWS', 'no verdict' in render_html(report))\n"
    )
    env = {**os.environ, "ANTHROPIC_API_KEY": "test-key-not-real", "PYTHONPATH": str(rendered)}
    r = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, cwd=rendered, env=env
    )
    assert r.returncode == 0, r.stderr[-1500:]
    count = int(next(ln for ln in r.stdout.splitlines() if ln.startswith("ABSTAINED")).split()[1])
    assert count > 0
    assert "HTML_SHOWS True" in r.stdout
