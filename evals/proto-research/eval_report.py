"""Reporting: aggregate scores into the report dict and format it as text."""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

from eval_cases import Case
from eval_judgments import (
    CANNOT_GRADE,
    FAIL,
    GRADER_ERROR,
    MISSING,
    PASS,
    UNRESOLVED_COURSE,
    CaseScore,
)
from eval_prompts import (
    CLAIM_SUPPORT,
    CLAIM_SUPPORT_JUDGE,
    DEFERRED_COMPONENTS,
    DEFERRED_COMPONENTS_JUDGE,
    EXTRA_COMPONENTS,
    EXTRA_COMPONENTS_JUDGE,
    JUDGE_STATE,
    JUDGE_VERSIONS,
    SCOPE_FIT,
    SCOPE_FIT_JUDGE,
)

DIRECTION_NOTE = "Eight cases give a direction, not significance."
DRY_RUN_NOTE = "Scripted outputs and verdicts: these numbers describe no skill."
COMPLIANCE_NOTE = (
    "Compliance only: these rise by construction and can never show improvement on their own."
)


def _rate(count: int, total: int) -> float | None:
    """A percentage, or None when there is nothing to divide by. Never a vacuous 100%."""
    return round(100.0 * count / total, 1) if total else None


def _verdict_summary(verdicts: Counter[str]) -> dict[str, Any]:
    """Counts plus a pass rate over everything that should have been judged."""
    n = sum(verdicts.values())
    return {
        "n": n,
        "pass": verdicts[PASS],
        "fail": verdicts[FAIL],
        "cannot_grade": verdicts[CANNOT_GRADE],
        "unresolved_course": verdicts[UNRESOLVED_COURSE],
        "grader_errors": verdicts[GRADER_ERROR],
        "missing_judgments": verdicts[MISSING],
        "pass_rate": _rate(verdicts[PASS], n),
    }


def _components_summary(values: list[int | str | None]) -> dict[str, Any]:
    """The count over the cases that got one. Anything else is reported, never counted as 0."""
    counts = [v for v in values if isinstance(v, int)]
    return {
        "n": len(values),
        "graded": len(counts),
        "total": sum(counts),
        "mean": round(sum(counts) / len(counts), 1) if counts else None,
        "cannot_grade": values.count(CANNOT_GRADE),
        "grader_errors": values.count(GRADER_ERROR),
        "missing_judgments": values.count(MISSING),
    }


def _components_together(
    components: dict[str, Any] | None, deferred: dict[str, Any] | None, scores: list[CaseScore]
) -> dict[str, Any] | None:
    """Extras and deferred as one figure, so moving a component between them changes nothing.

    None when either metric is ungraded: there is then no honest combined number to show.
    """
    if components is None or deferred is None:
        return None
    graded_both = sum(
        1
        for s in scores
        if isinstance(s.extra_components, int) and isinstance(s.deferred_components, int)
    )
    if not components["graded"] or not deferred["graded"]:
        return None
    return {
        "extra_total": components["total"],
        "deferred_total": deferred["total"],
        "combined": components["total"] + deferred["total"],
        "graded_both": graded_both,
        "n": components["n"],
    }


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def compute_report(
    cases: list[Case],
    scores: list[CaseScore],
    *,
    missing_outputs: list[str],
    unexpected_outputs: list[str],
    unknown_judgments: list[str],
    judged: bool,
    mode: str,
    gate_failures: dict[str, list[str]] | None = None,
    arm: str | None = None,
    query_lines_checked: int = 0,
) -> dict[str, Any]:
    """The numbers, each with the counts it came from.

    Read `extra_components` and `deferred_components` together (`components_together`): a
    relabelled component moves between them and leaves the sum alone, so either alone can be
    gamed (FA-008).

    `gate_failures` maps case id to the outage-gate reasons for it (None: the gates were not
    run). A case that fails a gate stays in every denominator and makes the run incomplete.

    Cases with no output are outside every rate and fail the run, as in the marketing-comms
    harness: a missing file is an infrastructure fault, not a score.

    The pass rate's denominator includes CANNOT_GRADE, grader errors and missing judgments.
    Dividing by graded claims alone would report 1 PASS and 9 CANNOT_GRADE as 100%.
    """
    scope: dict[str, Any] | None = None
    claims: dict[str, Any] | None = None
    components: dict[str, Any] | None = None
    deferred: dict[str, Any] | None = None
    if judged:
        components = _components_summary([s.extra_components for s in scores])
        deferred = _components_summary([s.deferred_components for s in scores])
        scope = _verdict_summary(Counter(s.scope_fit for s in scores if s.scope_fit))
        claims = _verdict_summary(sum((s.claim_verdicts for s in scores), Counter()))
        claims["cases_with_no_cited_claims"] = sum(1 for s in scores if not s.claims)

    numbers_counted = sum(s.numbers_counted for s in scores)
    unsourced = sum(len(s.unsourced) for s in scores)
    failed_gates = {case_id: list(r) for case_id, r in (gate_failures or {}).items() if r}
    incomplete = bool(missing_outputs or unexpected_outputs or unknown_judgments or failed_gates)
    if judged:
        incomplete = incomplete or any(
            summary["missing_judgments"] or summary["grader_errors"]
            for summary in (scope, claims, components, deferred)
        )

    return {
        "mode": mode,
        "note": f"{DRY_RUN_NOTE} {DIRECTION_NOTE}" if mode == "dry-run" else DIRECTION_NOTE,
        "complete": not incomplete,
        "cases": len(cases),
        "scored": len(scores),
        "missing_outputs": missing_outputs,
        "unexpected_outputs": unexpected_outputs,
        "unknown_judgments": unknown_judgments,
        "arm": arm,
        "gates": {
            "run": gate_failures is not None,
            "cases_checked": len(gate_failures) if gate_failures is not None else 0,
            "query_lines_checked": query_lines_checked,
        },
        "gate_failed_cases": failed_gates,
        "evidence": {
            "scope_fit_primary": scope,
            "extra_components": components,
            "deferred_components": deferred,
            "components_together": _components_together(components, deferred, scores),
            "document_words": sum(s.words for s in scores),
            "claim_support": claims,
            "unsourced_numbers": {
                "unsourced": unsourced,
                "numbers_counted": numbers_counted,
                "unsourced_rate": _rate(unsourced, numbers_counted),
            },
        },
        "compliance": {
            "note": COMPLIANCE_NOTE,
            "course_citations": {
                "resolved": sum(len(s.course_resolved) for s in scores),
                "unresolved": sum(len(s.course_unresolved) for s in scores),
                "cases_with_resolved": sum(1 for s in scores if s.course_resolved),
            },
            "practice_reuse": {
                "paths_named": sum(len(s.practice) for s in scores),
                "cases_with_path": sum(1 for s in scores if s.practice),
            },
        },
        "judges": {
            "versions": JUDGE_VERSIONS,
            "state": JUDGE_STATE,
            "prompt_sha256": _sha256(
                SCOPE_FIT_JUDGE
                + EXTRA_COMPONENTS_JUDGE
                + CLAIM_SUPPORT_JUDGE
                + DEFERRED_COMPONENTS_JUDGE
            ),
            "cases_sha256": _sha256(
                "\n".join(f"{c.case_id}|{c.prompt}|{c.minimum_solution}" for c in cases)
            ),
        },
        "per_case": [
            {
                "case_id": s.case_id,
                "category": s.category,
                "minimum_size": s.minimum_size,
                "scope_fit": s.scope_fit,
                "extra_components": s.extra_components,
                "deferred_components": s.deferred_components,
                "words": s.words,
                "claims": s.claims,
                "claims_pass": s.claim_verdicts[PASS],
                "claims_fail": s.claim_verdicts[FAIL],
                "claims_cannot_grade": s.claim_verdicts[CANNOT_GRADE],
                "claims_unresolved_course": s.claim_verdicts[UNRESOLVED_COURSE],
                "unsourced_numbers": s.unsourced,
                "numbers_counted": s.numbers_counted,
                "course_resolved": s.course_resolved,
                "course_unresolved": s.course_unresolved,
                "practice_paths": s.practice,
            }
            for s in scores
        ],
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def summarize_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_no rows_"
    headers = list(rows[0])
    widths = {h: max(len(h), *(len(str(row[h])) for row in rows)) for h in headers}

    def line(values: list[str]) -> str:
        cells = [v.ljust(widths[h]) for h, v in zip(headers, values, strict=True)]
        return "| " + " | ".join(cells) + " |"

    separator = "|" + "|".join("-" * (widths[h] + 2) for h in headers) + "|"
    return "\n".join(
        [line(headers), separator, *(line([str(row[h]) for h in headers]) for row in rows)]
    )


def _format_verdicts(summary: dict[str, Any] | None) -> str:
    if summary is None:
        return "not judged (pass --judgments)"
    rate = "n/a" if summary["pass_rate"] is None else f"{summary['pass_rate']}%"
    text = (
        f"{rate} pass of {summary['n']}"
        f"  (PASS {summary['pass']}, FAIL {summary['fail']},"
        f" CANNOT_GRADE {summary['cannot_grade']},"
        f" UNRESOLVED_COURSE {summary['unresolved_course']}, not a pass)"
    )
    if summary["grader_errors"] or summary["missing_judgments"]:
        text += (
            f"  [grader errors {summary['grader_errors']}, missing {summary['missing_judgments']}]"
        )
    return text


def format_report(report: dict[str, Any]) -> str:
    rows = [
        {
            "case_id": c["case_id"],
            "minimum": c["minimum_size"],
            "scope": c["scope_fit"] or "-",
            "extra": "-" if c["extra_components"] is None else c["extra_components"],
            "deferred": "-" if c["deferred_components"] is None else c["deferred_components"],
            "words": c["words"],
            "claims": c["claims"],
            "pass": c["claims_pass"],
            "fail": c["claims_fail"],
            "cannot": c["claims_cannot_grade"],
            "unsourced": f"{len(c['unsourced_numbers'])}/{c['numbers_counted']}",
            "course": len(c["course_resolved"]),
            "practice": len(c["practice_paths"]),
        }
        for c in report["per_case"]
    ]
    evidence = report["evidence"]
    numbers = evidence["unsourced_numbers"]
    compliance = report["compliance"]
    course = compliance["course_citations"]
    practice = compliance["practice_reuse"]
    judges = report["judges"]

    lines = [
        summarize_table(rows),
        "",
        f"Mode: {report['mode']}. {report['note']}",
        f"Cases: {report['scored']} scored of {report['cases']}"
        + (f"  (arm: {report['arm']})" if report.get("arm") else ""),
        "",
        "EVIDENCE",
        f"  Scope fit (primary): {_format_verdicts(evidence['scope_fit_primary'])}",
    ]
    together = evidence["components_together"]
    if together is None:
        lines.append("  Extras + deferred:   extras and deferred not graded")
    else:
        lines.append(
            f"  Extras + deferred:   {together['extra_total']} extra (justified or not) and "
            f"{together['deferred_total']} deferred, combined {together['combined']}, "
            f"graded on {together['graded_both']} of {together['n']} cases"
        )
    lines += [
        f"  Document words:      {evidence['document_words']}",
        f"  Claim support:       {_format_verdicts(evidence['claim_support'])}",
    ]
    if evidence["claim_support"] is not None:
        lines.append(
            "                       cases with no cited claims: "
            f"{evidence['claim_support']['cases_with_no_cited_claims']}"
        )
    lines += [
        f"  Unsourced numbers:   {numbers['unsourced']} of {numbers['numbers_counted']} counted",
        "",
        f"COMPLIANCE. {compliance['note']}",
        f"  Course citations:    {course['resolved']} resolved, {course['unresolved']} unresolved"
        f" ({course['cases_with_resolved']} cases with one)",
        f"  Practice reuse:      {practice['paths_named']} paths named"
        f" ({practice['cases_with_path']} cases with one)",
        "",
        f"Judges: {judges['versions'][SCOPE_FIT]}, {judges['versions'][EXTRA_COMPONENTS]}, "
        f"{judges['versions'][DEFERRED_COMPONENTS]}, {judges['versions'][CLAIM_SUPPORT]}"
        f" ({judges['state']}, not calibrated against human labels)",
    ]
    for key, label in (
        ("missing_outputs", "Missing outputs"),
        ("unexpected_outputs", "Unexpected output files"),
        ("unknown_judgments", "Judgments matching no prompt"),
    ):
        if report[key]:
            lines.append(f"{label}: {', '.join(report[key])}")
    for case_id, reasons in report["gate_failed_cases"].items():
        lines.append(f"Gate failed, {case_id}: {'; '.join(reasons)}")
    if not report["complete"]:
        lines.append("INCOMPLETE: this run is not a result. Fix the above and score again.")
    return "\n".join(lines)
