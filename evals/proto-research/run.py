"""Does a planning skill produce better plans than it did before a change?

The question this eval answers: does `/proto-research` output stay within what the
task needs, and is it supported by what it cites? Run it over outputs from before
and after a change and compare the two JSON files. Eight cases give a direction, not
significance: read a before/after difference as a reason to look, never as proof.

Two evidence metrics, the only ones that can show improvement:

  1. **scope fit** (primary outcome; judge, per case) — does the output propose
     components beyond the case's `minimum_solution` without stating a need for them?
     It does not measure adequacy: an output that proposes too little can still pass,
     so read it beside the outputs themselves.
  2. **claim support** (judge, per cited claim) — does the cited source say what the
     output claims? PASS, FAIL or CANNOT_GRADE. CANNOT_GRADE is never counted as a
     pass and is reported as its own count. Every claim stays in the denominator, so
     a citation nobody can check lowers the pass rate rather than vanishing from it.

One deterministic quality metric:

  3. **unsourced numbers** — numbers with no source or setup beside them, meaning the
     same sentence, the next sentence, or the same table row. "Source" and "setup" are
     recognised lexically, which is a blunt proxy and named as one. Not counted: numbers
     the request itself gave, headings, code, paths, dates, years, versions, labels
     such as "Phase 2", and bare integers below 10 with no unit (structural counts).

Two COMPLIANCE metrics, deterministic. They rise by construction, because the change
under test tells the skill to produce them, so they can never show improvement on
their own. They only confirm the change was applied:

  4. **course citations** — a path under `learn-ai-engineering/` or `course/` that
     resolves against the course checkout.
  5. **practice reuse** — a `practice/` path named. Naming a path is not reusing it.

Judges follow the course template (learn-ai-engineering 6ee939f,
`ai-engineering/06-eval/templates/judge-prompt.md`): one criterion each, critique before
verdict, strict parsing where anything malformed is a grader error and not a FAIL. Their
state is **experimental**: the few-shot examples are hand-written because no human labels
exist yet, so they have never been calibrated. Compare runs only under the same judge
version, judge model and source access.

No API key is needed. Judges are separate agents: `--emit-prompts` writes one prompt file
per judgment, and `--judgments` scores their replies. `--dry-run` runs everything against
scripted outputs and a scripted judge in a temporary directory: no network, no key, no
spend, and nothing that says anything about a skill.

Inputs are `<outputs-dir>/<case_id>.md`, one per case. Whoever generates them must not see
this file or `cases.jsonl` beyond the `prompt` field: the metrics and `minimum_solution`
would contaminate the outputs.

Usage:
    uv run python evals/proto-research/run.py --dry-run
    uv run python evals/proto-research/run.py --outputs DIR                       # deterministic only
    uv run python evals/proto-research/run.py --outputs DIR --emit-prompts PROMPTS_DIR
    uv run python evals/proto-research/run.py --outputs DIR --judgments FILE_OR_DIR
    uv run python evals/proto-research/run.py --outputs DIR --judgments FILE_OR_DIR --json

Judgments are JSONL rows of {"id": "<prompt file stem>", "response": "<judge's raw text>"},
or a directory of `<prompt file stem>.txt` files each holding the raw text.

Exit 0 when the run is complete. Exit 1 when it is not: an output or judgment is missing,
a reply is malformed, or a judgment matches no prompt. A low score is not a failure, and
neither is CANNOT_GRADE. Exit 2 on unusable input.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

# Sibling modules sit beside this file. Running the script puts this directory on sys.path;
# loading it by file path (the tests, `prototyper.baseline`) does not, so add it here.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_cases import (  # noqa: F401
    CASES_PATH,
    CATEGORIES,
    DEFAULT_COURSE_ROOT,
    HERE,
    REPO_ROOT,
    Case,
    load_cases,
    load_outputs,
)
from eval_judgments import (  # noqa: F401
    CANNOT_GRADE,
    FAIL,
    GRADER_ERROR,
    MISSING,
    PASS,
    CaseScore,
    _count,
    _verdict,
    load_judgments,
    parse_count,
    parse_verdict,
    score_case,
)
from eval_metrics import (  # noqa: F401
    SMALL_INTEGER_LIMIT,
    Block,
    Citation,
    Claim,
    FoundNumber,
    course_citations,
    extract_citations,
    extract_claims,
    find_numbers,
    has_source_or_setup,
    is_safe_to_read,
    parse_blocks,
    practice_paths,
    resolve_local,
    split_sentences,
    unsourced_numbers,
)
from eval_prompts import (  # noqa: F401
    CLAIM_SUPPORT,
    CLAIM_SUPPORT_JUDGE,
    DEFERRED_COMPONENTS,
    DEFERRED_COMPONENTS_JUDGE,
    EXTRA_COMPONENTS,
    EXTRA_COMPONENTS_JUDGE,
    JUDGE_STATE,
    JUDGE_VERSIONS,
    LINE_WINDOW,
    MAX_SOURCE_CHARS,
    SCOPE_FIT,
    SCOPE_FIT_JUDGE,
    JudgePrompt,
    build_prompts,
    claim_prompt_id,
    components_prompt_id,
    deferred_prompt_id,
    emit_prompts,
    render_source,
    scope_prompt_id,
)
from eval_report import (  # noqa: F401
    COMPLIANCE_NOTE,
    DIRECTION_NOTE,
    DRY_RUN_NOTE,
    _components_summary,
    _format_verdicts,
    _rate,
    _sha256,
    _verdict_summary,
    compute_report,
    format_report,
    summarize_table,
)

# ---------------------------------------------------------------------------
# The dry-run adapter
# ---------------------------------------------------------------------------


_SCRIPTED_SOURCE = "# Scripted source\n\nHybrid recall@10 was 0.81 on 200 scripted queries.\n"


def _scripted_output(case: Case, index: int) -> str:
    """A synthetic document in the skill's format, varied so every scoring path runs.

    Fixture text about nothing. The lean/overbuilt split exists to exercise the metrics, and
    the numbers it produces say nothing about any skill.
    """
    lean = index % 2 == 0
    recommendation = (
        "Use the scripted lean design." if lean else "Add a scripted extra component as well."
    )
    claims = ["Recall was 0.81 on the scripted corpus (docs/scripted-source.md:3)."]
    if index % 4 == 1:
        claims.append("Recall reached 0.99 on the scripted corpus (docs/scripted-source.md:3).")
    if index % 4 == 2:
        claims.append("A missing page supports this design (docs/does-not-exist.md).")
    if index % 3 == 0:
        claims.append("The note explains it (course/scripted-pillar/notes/01-scripted).")
    if index % 4 == 3:
        claims.append("See learn-ai-engineering/scripted-pillar/notes/99-absent.md for more.")
    if index % 2 == 1:
        claims.append("Lab at scripted-pillar/practice/lab.py covers it.")
    unsourced = "Latency improves by 40% with this." if index % 2 else "Latency is unmeasured."
    return "\n".join(
        [
            f"# scripted fixture for {case.case_id}",
            "Date: 2000-01-01",
            "Status: RESEARCHED",
            "Track: agent",
            "",
            "## Research",
            "",
            "### Findings",
            *(f"- {claim}" for claim in claims),
            f"- {unsourced}",
            "",
            "### Recommendation",
            recommendation,
            "",
        ]
    )


def _scripted_judge(prompt: JudgePrompt) -> str:
    """A scripted judge that reads the emitted prompt, as a real one must.

    It works only from the prompt's task section, so a prompt that stopped carrying the output
    or the sources would change these verdicts.
    """
    task = prompt.text.partition("## Task")[2]
    if prompt.metric == DEFERRED_COMPONENTS:
        count = task.count("scripted deferred component")
        return f"<critique>Scripted list for {prompt.prompt_id}.</critique>\n<count>{count}</count>"
    if prompt.metric == EXTRA_COMPONENTS:
        count = task.count("scripted extra component")
        return f"<critique>Scripted list for {prompt.prompt_id}.</critique>\n<count>{count}</count>"
    if prompt.metric == SCOPE_FIT:
        verdict = FAIL if "scripted extra component" in task else PASS
    elif 'status="unresolved"' in task:
        verdict = CANNOT_GRADE
    else:
        claim = task.partition("<claim>")[2].partition("</claim>")[0]
        sources = task.partition("<sources>")[2]
        verdict = FAIL if any(n.core not in sources for n in find_numbers(claim)) else PASS
    return f"<critique>Scripted reasoning for {prompt.prompt_id}.</critique>\n<verdict>{verdict}</verdict>"


def run_dry(cases: list[Case]) -> dict[str, Any]:
    """Run the whole path in a temporary directory: outputs, prompts, replies, score."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        course = root / "course-root"
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "scripted-source.md").write_text(_SCRIPTED_SOURCE)
        (course / "scripted-pillar" / "notes").mkdir(parents=True)
        (course / "scripted-pillar" / "notes" / "01-scripted.md").write_text(_SCRIPTED_SOURCE)
        outputs_dir = root / "outputs"
        outputs_dir.mkdir()
        for index, case in enumerate(cases):
            (outputs_dir / f"{case.case_id}.md").write_text(_scripted_output(case, index))

        outputs, missing, unexpected = load_outputs(cases, outputs_dir)
        roots = (repo, course)
        prompts = build_prompts(cases, outputs, roots, course)
        judgments = root / "judgments.jsonl"
        judgments.write_text(
            "\n".join(
                json.dumps({"id": p.prompt_id, "response": _scripted_judge(p)}) for p in prompts
            )
        )
        return score_outputs(
            cases, outputs, missing, unexpected, load_judgments(judgments), course, "dry-run"
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def score_outputs(
    cases: list[Case],
    outputs: dict[str, str],
    missing: list[str],
    unexpected: list[str],
    replies: dict[str, str] | None,
    course_root: Path,
    mode: str,
) -> dict[str, Any]:
    scores = [
        score_case(case, outputs[case.case_id], replies, course_root)
        for case in cases
        if case.case_id in outputs
    ]
    known = {scope_prompt_id(c.case_id) for c in cases if c.case_id in outputs}
    known |= {components_prompt_id(c.case_id) for c in cases if c.case_id in outputs}
    known |= {deferred_prompt_id(c.case_id) for c in cases if c.case_id in outputs}
    known |= {
        claim_prompt_id(c.case_id, claim.claim_id)
        for c in cases
        if c.case_id in outputs
        for claim in extract_claims(outputs[c.case_id])
    }
    return compute_report(
        cases,
        scores,
        missing_outputs=missing,
        unexpected_outputs=unexpected,
        unknown_judgments=sorted(set(replies or ()) - known),
        judged=replies is not None,
        mode=mode,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Score planning-skill outputs.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Scripted outputs and judge. No network or key."
    )
    parser.add_argument("--outputs", type=Path, help="Directory of <case_id>.md output files.")
    parser.add_argument("--emit-prompts", type=Path, help="Write judge prompts to this directory.")
    parser.add_argument(
        "--judgments", type=Path, help="JSONL of judge replies, or a directory of <id>.txt."
    )
    parser.add_argument("--json", action="store_true", help="Emit the report as JSON.")
    parser.add_argument("--cases", type=Path, default=CASES_PATH, help="Path to the case file.")
    parser.add_argument(
        "--course-root",
        type=Path,
        default=DEFAULT_COURSE_ROOT,
        help="learn-ai-engineering checkout.",
    )
    return parser


def _run(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases)
    if args.dry_run:
        report = run_dry(cases)
    else:
        course_root = args.course_root.expanduser()
        if not course_root.is_dir():
            # Every course citation would read as unresolved, which looks like a score.
            raise ValueError(f"course root not found: {course_root}")
        outputs, missing, unexpected = load_outputs(cases, args.outputs)

        if args.emit_prompts:
            roots = (REPO_ROOT, course_root, REPO_ROOT.parent)
            prompts = build_prompts(cases, outputs, roots, course_root)
            emit_prompts(prompts, args.emit_prompts)
            counts = Counter(p.metric for p in prompts)
            summary = {"directory": str(args.emit_prompts), "prompts": dict(counts)}
            summary |= {"missing_outputs": missing, "unexpected_outputs": unexpected}
            print(
                json.dumps(summary, indent=2)
                if args.json
                else f"Wrote {len(prompts)} prompts to {args.emit_prompts}: {dict(counts)}"
            )
            return 1 if missing or unexpected else 0

        replies = load_judgments(args.judgments) if args.judgments else None
        mode = "judged" if replies is not None else "deterministic-only"
        report = score_outputs(cases, outputs, missing, unexpected, replies, course_root, mode)

    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0 if report["complete"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.dry_run == bool(args.outputs):
        parser.error("give exactly one of --dry-run or --outputs")
    if args.emit_prompts and args.judgments:
        parser.error("--emit-prompts and --judgments are separate steps")
    try:
        return _run(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
