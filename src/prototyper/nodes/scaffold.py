"""``render_scaffold``: after gate 2, the gap report first, then the copier render."""

from __future__ import annotations

from typing import Any

from prototyper import render
from prototyper.answers import derive_project_name
from prototyper.gapmap import build_plan, render_gap_report
from prototyper.nodes import NodeContext
from prototyper.nodes.gates import decided_track
from prototyper.schemas import Component
from prototyper.state import GraphState

GAP_REPORT = "gap-report.md"


class NotApproved(RuntimeError):
    """The node ran without an approved gate-2 decision (routing already prevents this)."""


def render_scaffold(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    if (state.get("gate2") or {}).get("decision") != "approve":
        raise NotApproved("render_scaffold requires gate2.decision == 'approve'")
    ctx.bind(state)
    run, tracer = ctx.require()
    tracer.start("render_scaffold")

    components = [Component.model_validate(c) for c in state.get("components", [])]
    plan = build_plan(
        components,
        decided_track(state),
        ctx.choices,
        project_name=state.get("project_name"),
        default_name=derive_project_name(state["prd_path"]),
    )
    for rejected in plan.rejected:
        tracer.event(
            "scaffold.answer_rejected",
            key=rejected.key,
            value=str(rejected.value),
            reason=rejected.reason,
        )
    # The report goes down before the render, so a failed render still leaves it.
    run.write_text(GAP_REPORT, render_gap_report(plan, run_id=state.get("run_id", "")))

    result = render.render_scaffold(
        run, plan.answers, repo_root=ctx.repo_root, env=ctx.env, choices=ctx.choices
    )
    if not result.ok:
        # A deterministic failure must not loop on resume: record it and finish the run.
        tracer.event(
            "scaffold.render_failed", exit_code=result.exit_code, stderr=result.stderr_tail
        )
        tracer.done("render_scaffold", status="render_failed", exit_code=result.exit_code)
        return {"status": "render_failed", "gap_report_path": GAP_REPORT}
    tracer.done("render_scaffold", status="complete", answers=plan.answers)
    return {
        "copier_answers": plan.answers,
        "gap_report_path": GAP_REPORT,
        "scaffold_path": "scaffold",
        "status": "complete",
    }
