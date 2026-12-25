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

D1 run mode (no spend in this slice; see README "D1 harness"):
    uv run python evals/proto-research/run.py --arm grounded --outputs ROOT \
        --cap-usd 5 --prices prices.json            # dry run: a printed worst case

Scoring now needs a sidecar per output (`<case_id>.sidecar.json`), written by the runner: a
directory with no sidecars, mixed arms or mixed runs is refused (exit 2), and a case that fails
an outage gate keeps its place in the denominator and makes the run incomplete (exit 1).

Exit 0 when the run is complete. Exit 1 when it is not: an output or judgment is missing,
a reply is malformed, or a judgment matches no prompt. A low score is not a failure, and
neither is CANNOT_GRADE. Exit 2 on unusable input.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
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
    UNRESOLVED_COURSE,
    CaseScore,
    _count,
    _verdict,
    classify_claim_sources,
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
from eval_runner import (  # noqa: F401
    ModelRequest,
    ModelResponse,
    RunnerRefused,
    RunSummary,
    exit_code,
    load_prices,
    make_log_reader,
    parse_cap,
    preflight,
    reservation_usd,
    run_arm,
)
from eval_sidecar import (  # noqa: F401
    ARM_RETRIEVAL,
    ARM_TOOLS,
    ARMS,
    QueryLine,
    SidecarError,
    build_sidecar,
    check_single_arm,
    check_single_run,
    gate_failures,
    load_sidecars,
    parse_query_lines,
    write_sidecar,
)

# ---------------------------------------------------------------------------
# The dry-run adapter
# ---------------------------------------------------------------------------


_SCRIPTED_QUERY = "scripted recall"
_SCRIPTED_ROW = {
    "ts": "2000-01-01T00:00:00.500+00:00",
    "tool": "search_wiki",
    "query": _SCRIPTED_QUERY,
    "domain": "course",
    "n_results": 2,
    "degraded": [],
}
_SCRIPTED_WINDOW = (
    datetime(2000, 1, 1, 0, 0, 0, tzinfo=UTC),
    datetime(2000, 1, 1, 0, 0, 1, tzinfo=UTC),
)


def _write_scripted_sidecar(directory: Path, case_id: str, text: str) -> None:
    """A scripted sidecar and transcript beside an output: one matched query line, no degraded."""
    lines, _ = parse_query_lines(text)
    response = SimpleNamespace(
        transcript="scripted transcript", retries=0, input_tokens=0, output_tokens=0
    )
    write_sidecar(
        directory,
        build_sidecar(
            case_id, "grounded", "dry-run", response, _SCRIPTED_WINDOW, [_SCRIPTED_ROW], text, lines
        ),
    )
    (directory / f"{case_id}.transcript.txt").write_text(response.transcript)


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
            "### Course grounding",
            f"- query: `{_SCRIPTED_QUERY}` (domain=course) → 2 hits",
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
            text = _scripted_output(case, index)
            (outputs_dir / f"{case.case_id}.md").write_bytes(text.encode())
            _write_scripted_sidecar(outputs_dir, case.case_id, text)

        outputs, missing, unexpected = load_outputs(cases, outputs_dir)
        gates = run_gates(cases, outputs, outputs_dir, outputs_dir)
        roots = (repo, course)
        prompts = build_prompts(cases, outputs, roots, course)
        judgments = root / "judgments.jsonl"
        judgments.write_text(
            "\n".join(
                json.dumps({"id": p.prompt_id, "response": _scripted_judge(p)}) for p in prompts
            )
        )
        return score_outputs(
            cases,
            outputs,
            missing,
            unexpected,
            load_judgments(judgments),
            course,
            "dry-run",
            **gates,
        )


def run_gates(
    cases: list[Case], outputs: dict[str, str], sidecars_dir: Path, outputs_dir: Path
) -> dict[str, Any]:
    """Load every sidecar, refuse a mixed or stale directory, and run the outage gates per case.

    Raises SidecarError (a ValueError, so `main` exits 2) when a sidecar is missing, edited
    around, refused, or from another arm or run. Returns the keyword arguments for
    `score_outputs`.
    """
    sidecars = load_sidecars(cases, sidecars_dir, outputs_dir)
    arm = check_single_arm(sidecars)
    check_single_run(sidecars)
    failures: dict[str, list[str]] = {}
    checked = 0
    for case in cases:
        if case.case_id not in outputs:
            continue
        transcript = None
        for directory in (sidecars_dir, outputs_dir):
            path = directory / f"{case.case_id}.transcript.txt"
            if path.is_file():
                transcript = path.read_text(errors="replace")
                break
        output = outputs[case.case_id]
        failures[case.case_id] = gate_failures(
            case.case_id, output, transcript, sidecars[case.case_id]
        )
        checked += len(parse_query_lines(output)[0])
    return {"gate_failures": failures, "arm": arm or None, "query_lines_checked": checked}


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
    gate_failures: dict[str, list[str]] | None = None,
    arm: str | None = None,
    query_lines_checked: int = 0,
) -> dict[str, Any]:
    """Score the outputs. `gate_failures=None` means the outage gates were not run."""
    scores = [
        score_case(case, outputs[case.case_id], replies, course_root)
        for case in cases
        if case.case_id in outputs
    ]
    for score in scores:
        score.gate_failures = list((gate_failures or {}).get(score.case_id, []))
    known = {scope_prompt_id(c.case_id) for c in cases if c.case_id in outputs}
    known |= {components_prompt_id(c.case_id) for c in cases if c.case_id in outputs}
    known |= {deferred_prompt_id(c.case_id) for c in cases if c.case_id in outputs}
    known |= {
        claim_prompt_id(c.case_id, claim.claim_id)
        for c in cases
        if c.case_id in outputs
        for claim in extract_claims(outputs[c.case_id])
        if classify_claim_sources(claim, course_root) is None
    }
    return compute_report(
        cases,
        scores,
        missing_outputs=missing,
        unexpected_outputs=unexpected,
        unknown_judgments=sorted(set(replies or ()) - known),
        judged=replies is not None,
        mode=mode,
        gate_failures=gate_failures,
        arm=arm,
        query_lines_checked=query_lines_checked,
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
    parser.add_argument(
        "--sidecars", type=Path, help="Directory of sidecars (default: the --outputs directory)."
    )
    parser.add_argument("--json", action="store_true", help="Emit the report as JSON.")
    parser.add_argument("--cases", type=Path, default=CASES_PATH, help="Path to the case file.")
    parser.add_argument(
        "--course-root",
        type=Path,
        default=DEFAULT_COURSE_ROOT,
        help="learn-ai-engineering checkout.",
    )
    run = parser.add_argument_group("D1 run mode (needs --arm)")
    run.add_argument("--arm", choices=ARMS, help="Run one arm; --outputs is then the run root.")
    run.add_argument("--cap-usd", type=str, help="One cap for the whole run, all arms.")
    run.add_argument("--prices", type=Path, help="The operator's price and limits JSON.")
    run.add_argument("--retrieval-log", type=Path, help="Librarian retrieval.jsonl.")
    run.add_argument(
        "--approve-spend", action="store_true", help="Absent: a dry run, nothing is called."
    )
    run.add_argument(
        "--resume-after-stop",
        action="store_true",
        help="Allow a run on a ledger whose last line is a stop line.",
    )
    return parser


def _format_run_summary(summary: RunSummary) -> str:
    kind = "Dry run" if summary.dry_run else "Run"
    lines = [
        f"{kind}, arm {summary.arm}, run {summary.run_id}",
        f"  Cap ${summary.cap_usd:.2f}; ledger total so far ${summary.spent_usd:.2f}",
        f"  Reservation per case: ${summary.reservation_usd:.2f}",
        f"  To run: {len(summary.to_run)} case(s), worst case ${summary.planned_usd:.2f}"
        + (f" ({', '.join(summary.to_run)})" if summary.to_run else ""),
    ]
    if summary.cases_resumed:
        lines.append(f"  Already done: {', '.join(summary.cases_resumed)}")
    if summary.cases_refused:
        lines.append(
            f"  Refused (a refused sidecar blocks the arm): {', '.join(summary.cases_refused)}"
        )
    if summary.cases_not_run:
        lines.append(f"  Not run: {', '.join(summary.cases_not_run)}")
    if summary.stopped:
        lines.append(
            f"  Stopped: {summary.stopped}" + (f" ({summary.reason})" if summary.reason else "")
        )
    return "\n".join(lines)


def _run_arm_mode(args: argparse.Namespace) -> int:
    """D1 run mode. In this slice it can only dry-run or refuse: there is no model adapter."""
    cases = load_cases(args.cases)
    common = {"prices": args.prices, "cap_usd": args.cap_usd}
    if not args.approve_spend:
        summary = run_arm(
            args.arm,
            cases,
            args.outputs,
            call=None,
            read_log=None,
            approve_spend=False,
            now=lambda: datetime.now(UTC),
            resume_after_stop=args.resume_after_stop,
            **common,
        )
        print(
            json.dumps(dataclasses.asdict(summary), indent=2)
            if args.json
            else _format_run_summary(summary)
        )
        return exit_code(summary)
    preflight(
        args.arm,
        args.outputs,
        cases=cases,
        resume_after_stop=args.resume_after_stop,
        **common,
    )
    make_log_reader(args.retrieval_log)
    raise RunnerRefused(
        "no model adapter is built in this slice; "
        "the real claude -p adapter arrives with the D1 spend decision"
    )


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
        gates = run_gates(cases, outputs, args.sidecars or args.outputs, args.outputs)
        report = score_outputs(
            cases, outputs, missing, unexpected, replies, course_root, mode, **gates
        )

    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0 if report["complete"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.arm is not None:
        if args.dry_run or args.emit_prompts or args.judgments:
            parser.error("--arm cannot be combined with --dry-run, --emit-prompts or --judgments")
        if not args.outputs:
            parser.error("--arm requires --outputs ROOT")
        try:
            return _run_arm_mode(args)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    run_flags = (args.cap_usd, args.prices, args.retrieval_log, args.approve_spend)
    if any(run_flags) or args.resume_after_stop:
        parser.error(
            "--cap-usd, --prices, --retrieval-log, --approve-spend and --resume-after-stop "
            "need --arm"
        )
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
