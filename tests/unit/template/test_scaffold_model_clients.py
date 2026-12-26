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
