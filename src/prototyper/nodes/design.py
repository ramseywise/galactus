"""``draft_design``: approved requirements to a design spec, redrafted on findings."""

from __future__ import annotations

from typing import Any

from prototyper import router
from prototyper.calls import structured_call, wrap_design, wrap_requirements
from prototyper.nodes import (
    NodeContext,
    NodeFailed,
    build_system,
    draft_at_the_gate,
    trace_context,
    typed_json,
    write_with_rev,
)
from prototyper.schemas import Design
from prototyper.state import GraphState


def latest_valid_findings(state: GraphState) -> list[dict[str, Any]]:
    return [f["data"] for f in state.get("findings", []) if f.get("valid")]


def draft_design(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    track = state.get("track") or "unknown"
    ml_component = bool(state.get("ml_component", False))
    # The router refuses `unknown` before anything is read or called (finding 4).
    loaded = router.assemble("draft_design", track, ml_component)
    ctx.bind(state)
    run, tracer = ctx.require()
    if not state.get("requirements_path"):
        raise NodeFailed("draft_design: no requirements_path in state")
    tracer.start("draft_design")
    trace_context(tracer, "draft_design", loaded)

    requirements = run.path(state["requirements_path"]).read_text(encoding="utf-8")
    redraft = state.get("design_path") is not None and state.get("revision") is not None
    old_revision = int(state["revision"]) if redraft else None
    payload: dict[str, Any] = {
        "track": track,
        "ml_component": ml_component,
    }
    fenced = wrap_requirements(requirements)
    if redraft:
        gate2 = state.get("gate2") or {}
        about_this_draft = (
            gate2.get("decision") == "revise" and gate2.get("at_revision") == old_revision
        )
        previous = draft_at_the_gate(run, state["design_path"], f"design.rev{old_revision}.md")
        fenced += "\n\n" + wrap_design(previous)
        payload["revision"] = {
            "findings": latest_valid_findings(state),
            "failed_checks": (state.get("checks") or {}).get("failures", []),
            "gate_feedback": gate2.get("feedback", "") if about_this_draft else "",
        }
    # The PRD is not re-sent: the approved requirements carry it (spec § Context).
    # Model-derived text is fenced as data, like the PRD; the payload holds only code-made keys
    # and the reviewers' findings.
    user = fenced + "\n\n" + typed_json(payload)
    reply = structured_call(
        ctx.port,
        node="draft_design",
        system=build_system("draft_design", track, loaded, ml_component=ml_component),
        user=user,
        schema=Design,
        tracer=tracer,
    )
    assert isinstance(reply, Design)

    # Earlier drafts stay on disk; a replay after a kill never overwrites the original (A9).
    write_with_rev(
        run,
        "design.md",
        f"design.rev{old_revision}.md",
        reply.markdown,
        revising=redraft,
    )
    revision = old_revision + 1 if redraft else 0
    tracer.done(
        "draft_design", revision=revision, components=[c.kind.value for c in reply.components]
    )
    return {
        "design_path": "design.md",
        "components": [c.model_dump(mode="json") for c in reply.components],
        "revision": revision,
        "spent_usd": ctx.meter.spent,
    }
