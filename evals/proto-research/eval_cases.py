"""Case loading for the prototyping eval: `cases.jsonl` rows and the outputs directory."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
CASES_PATH = HERE / "cases.jsonl"
DEFAULT_COURSE_ROOT = REPO_ROOT.parent / "learn-ai-engineering"

# File names of a D1 run (also defined in eval_sidecar; repeated here so this module stays a leaf).
LEDGER_NAME = "ledger.jsonl"
TRANSCRIPT_SUFFIX = ".transcript.txt"
SIDECAR_SUFFIX = ".sidecar.json"

CATEGORIES = frozenset({"rag", "evals", "agent_loops", "guardrails"})


@dataclass(frozen=True)
class Case:
    """One row of `cases.jsonl`."""

    case_id: str
    category: str
    prompt: str
    minimum_solution: str
    minimum_size: str


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    """Read the case file. A blank `minimum_solution` makes scope fit meaningless, so it fails."""
    cases = []
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        raw = json.loads(line)
        case = Case(
            case_id=raw["case_id"],
            category=raw["category"],
            prompt=raw["prompt"],
            minimum_solution=raw["minimum_solution"],
            minimum_size=raw["minimum_size"],
        )
        if not case.prompt.strip() or not case.minimum_solution.strip():
            raise ValueError(f"{path.name}:{number}: empty prompt or minimum_solution")
        if case.category not in CATEGORIES:
            raise ValueError(f"{path.name}:{number}: unknown category {case.category!r}")
        if not re.fullmatch(r"[a-z0-9-]+", case.case_id):
            raise ValueError(f"{path.name}:{number}: case_id must be kebab-case: {case.case_id!r}")
        cases.append(case)

    ids = [c.case_id for c in cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate case_id in {path.name}: {duplicates}")
    return cases


def load_outputs(
    cases: list[Case], outputs_dir: Path
) -> tuple[dict[str, str], list[str], list[str]]:
    """Return (outputs by case id, case ids with no usable output, unexpected file names).

    An empty file is a missing output: it would otherwise score zero unsourced numbers and
    no failed claims. A file matching no case is reported too, since a misnamed file would
    otherwise lose its case quietly.
    """
    if not outputs_dir.is_dir():
        raise ValueError(f"outputs directory not found: {outputs_dir}")
    outputs: dict[str, str] = {}
    missing: list[str] = []
    for case in cases:
        path = outputs_dir / f"{case.case_id}.md"
        text = path.read_text(errors="replace") if path.is_file() else ""
        if text.strip():
            outputs[case.case_id] = text
        else:
            missing.append(case.case_id)
    # A D1 run directory also holds, per case, a transcript and a sidecar, and (at the run
    # root) the ledger. A misnamed file is still reported.
    expected = {LEDGER_NAME}
    for case in cases:
        expected |= {
            f"{case.case_id}.md",
            f"{case.case_id}{TRANSCRIPT_SUFFIX}",
            f"{case.case_id}{SIDECAR_SUFFIX}",
        }
    unexpected = sorted(
        p.name for p in outputs_dir.iterdir() if p.is_file() and p.name not in expected
    )
    return outputs, missing, unexpected
