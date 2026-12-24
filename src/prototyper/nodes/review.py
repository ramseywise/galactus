"""``review_design``: deterministic checks first, then one reporter per dimension, then the
verdict from ``review.verdict.compute_verdict``. A reporter that cannot be trusted is a failed
dispatch entry, never an empty pass (A3)."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Literal

from prototyper import router
from prototyper.calls import structured_call, wrap_design
from prototyper.checks import check_design
from prototyper.gapmap import map_component
from prototyper.nodes import NodeContext, build_system, trace_context
from prototyper.ports import ModelOutputInvalid, SpendCeilingExceeded, TransientModelError
from prototyper.schemas import Component, ReviewerFindings
from prototyper.state import GraphState
from review.models import MergeImpact, ReporterDispatchEntry, ReviewFinding
from review.signals import detect_injection
from review.validate import validate_finding
from review.verdict import compute_verdict

DESIGN_FILE = "design.md"
CAP_REVISION = 2  # the loop ends once the design has been redrafted twice
PASSING_VERDICTS = ("approve", "comment")


def dimensions_for(track: str, ml_component: bool) -> list[str]:
    """Reporter names, in the order they run. `leakage` joins for ML or an ML component."""
    dims = list(router.DIMENSIONS_BASE)
    if track == "ml" or ml_component:
        dims += router.DIMENSIONS_ML
    return [d.removeprefix("review-").replace("-", "_") for d in dims]


def _norm(text: str) -> str:
    return " ".join(str(text).split())


def _cited_path(data: Any) -> str | None:
    try:
        files = data["location"]["files"]
        path = files[0]["path"]
    except (KeyError, IndexError, TypeError):
        return None
    return path if isinstance(path, str) else None


def _span_in_design(data: dict[str, Any], design: str) -> tuple[bool, str, str]:
    """The finding's `quoted_span` must occur in design.md. `validate_finding` accepts a
    finding with no line anchor unchecked, so this is the whole-file backstop (spec § Harness)."""
    span = data.get("quoted_span")
    if not isinstance(span, str) or _norm(span) not in _norm(design):
        return False, "quoted_span", f"quoted_span not found in {DESIGN_FILE}"
    return True, "", ""


def _validate_one(data: Any, reporter: str, design: str, repo_root: str) -> tuple[bool, str, str]:
    """(ok, reason_tag, message) for one finding: it cites design.md, passes
    ``validate_finding`` and its span occurs in the design."""
    cited = _cited_path(data)
    if cited is not None and PurePosixPath(cited) != PurePosixPath(DESIGN_FILE):
        return False, "location", f"finding cites {cited!r}, not {DESIGN_FILE}"
    ok, tag, message = validate_finding(data, assigned_reporter=reporter, repo_root=repo_root)
    if ok:
        return _span_in_design(data, design)
    return ok, tag, message


def round_outcome(
    *,
    checks_passed: bool,
    verdict: str | None,
    failed_dispatch: bool,
    spend: bool,
    revision: int,
    spans: list[str],
    previous_spans: list[str],
) -> Literal["pass", "cap", "stall", "spend"] | None:
    """Why the loop ends this round, or None to redraft. Precedence: spend, pass, stall, cap."""
    if spend:
        return "spend"
    if checks_passed and verdict in PASSING_VERDICTS and not failed_dispatch:
        return "pass"
    if spans and set(spans) & set(previous_spans):
        return "stall"
    if revision >= CAP_REVISION:
        return "cap"
    return None


def decide_next(state: GraphState) -> Literal["revise", "gate"]:
    return "gate" if state.get("loop_end_reason") else "revise"


def review_design(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    ctx.bind(state)
    run, tracer = ctx.require()
    tracer.start("review_design")
    track = state.get("track") or "unknown"
    ml_component = bool(state.get("ml_component", False))
    revision = int(state.get("revision", 0))
    design = run.path(state.get("design_path") or DESIGN_FILE).read_text(encoding="utf-8")
    components = [Component.model_validate(c) for c in state.get("components", [])]
    previous_spans = list(state.get("stall_spans") or [])

    # (1) Deterministic checks, before any reporter (D4: a failure skips the reporters).
    report = check_design(
        design,
        components,
        track=track,
        ml_component=ml_component,
        repo_root=ctx.repo_root,
        map_component=lambda c: map_component(c, ctx.choices),
    )
    checks = {"passed": report.passed, "failures": list(report.failures), "metrics": report.metrics}
    if not report.passed:
        tracer.event("review.checks_failed", failures=report.failures, revision=revision)
        reason = round_outcome(
            checks_passed=False,
            verdict=None,
            failed_dispatch=False,
            spend=False,
            revision=revision,
            spans=[],
            previous_spans=previous_spans,
        )
        tracer.done("review_design", checks_passed=False, loop_end_reason=reason)
        return {
            "checks": checks,
            "findings": [],
            "verdict": None,
            "loop_end_reason": reason,
            "has_blocker": False,
            "stall_spans": [],
            "reporter_failures": [],
            "spent_usd": ctx.meter.spent,
        }

    # (2) One reporter per dimension, in sequence, each with only the design in its window.
    records: list[dict[str, Any]] = []
    valid: list[ReviewFinding] = []
    dispatch: list[ReporterDispatchEntry] = []
    validation_failures = 0
    reasons: dict[str, str] = {}  # reporter -> why it is not completed (for the gate payload)
    spend = False
    reporters = dimensions_for(track, ml_component)
    for i, reporter in enumerate(reporters):
        try:
            loaded = router.assemble("review_design", track, ml_component, dimension=reporter)
            trace_context(tracer, f"review_design:{reporter}", loaded)
            reply = structured_call(
                ctx.port,
                node="review_design",
                system=build_system("review_design", track, loaded),
                user=(
                    f"Dimension: {reporter}\n"
                    f"File: {DESIGN_FILE} (cite this exact path in location.files)\n\n"
                    + wrap_design(design)
                ),
                schema=ReviewerFindings,
                tracer=tracer,
            )
        except SpendCeilingExceeded as exc:
            spend = True
            tracer.event("review.spend_ceiling", reporter=reporter, spent=exc.spent)
            dispatch += [ReporterDispatchEntry(reporter=r, status="dropped") for r in reporters[i:]]
            for r in reporters[i:]:
                reasons[r] = "spend ceiling reached before this reporter ran"
            break
        except (ModelOutputInvalid, TransientModelError) as exc:
            tracer.event("review.reporter_failed", reporter=reporter, error=str(exc))
            dispatch.append(ReporterDispatchEntry(reporter=reporter, status="failed"))
            reasons[reporter] = f"{type(exc).__name__}: {exc}"
            continue
        assert isinstance(reply, ReviewerFindings)

        bad_reasons: list[str] = []
        count = 0
        for item in reply.findings:
            # Back to the dict the model sent (unset fields stay unset): the validator and
            # the stored record both work on the reply, not on a defaulted copy of it.
            data = item.model_dump(mode="json", exclude_unset=True)
            ok, tag, message = _validate_one(data, reporter, design, str(run.root))
            if not ok:
                bad_reasons.append(f"{tag}: {message}")
            tracer.event(
                "review.finding_validated", reporter=reporter, ok=ok, reason_tag=tag, finding=data
            )
            records.append(
                {
                    "reporter": reporter,
                    "valid": ok,
                    "reason_tag": tag,
                    "message": message,
                    "data": data,
                }
            )
            if ok:
                valid.append(ReviewFinding.model_validate(data))
                count += 1
            else:
                validation_failures += 1
        # A3: one invalid finding makes this reporter's whole dispatch failed.
        dispatch.append(
            ReporterDispatchEntry(
                reporter=reporter,
                status="failed" if bad_reasons else "completed",
                finding_count=count,
            )
        )
        if bad_reasons:
            reasons[reporter] = f"{len(bad_reasons)} finding(s) failed validation: " + "; ".join(
                bad_reasons
            )

    # (3) injection evidence, (4) the verdict ladder.
    injection_hits = detect_injection([DESIGN_FILE], repo_root=str(run.root))
    verdict = compute_verdict(valid, dispatch, injection_hits, validation_failures)
    spans = sorted({_norm(f.quoted_span) for f in valid})
    has_blocker = any(f.severity.merge_impact == MergeImpact.BLOCKER for f in valid)
    reason = round_outcome(
        checks_passed=True,
        verdict=verdict.value,
        failed_dispatch=any(e.status in ("failed", "dropped") for e in dispatch),
        spend=spend,
        revision=revision,
        spans=spans,
        previous_spans=previous_spans,
    )
    tracer.done(
        "review_design",
        checks_passed=True,
        verdict=verdict.value,
        loop_end_reason=reason,
        has_blocker=has_blocker,
        validation_failures=validation_failures,
        injection_hits=len(injection_hits),
        dispatch=[e.model_dump(mode="json") for e in dispatch],
    )
    return {
        "checks": checks,
        "findings": records,
        "verdict": verdict.value,
        "loop_end_reason": reason,
        "has_blocker": has_blocker,
        "stall_spans": spans,
        "reporter_failures": [
            {"reporter": e.reporter, "status": e.status, "reason": reasons.get(e.reporter, "")}
            for e in dispatch
            if e.status != "completed"
        ],
        "spent_usd": ctx.meter.spent,
    }
