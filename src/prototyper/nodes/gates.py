"""The two human gates. Each gate node is a node of its own with nothing above ``interrupt()``
but a trace line, so on resume the re-run of the interrupted node repeats nothing that costs
(a work node never holds an interrupt). Payloads and decision logic are pure functions of
state, so tests do not need the graph.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from langgraph.types import interrupt
from pydantic import ValidationError

from prototyper.answers import derive_project_name
from prototyper.checks import h2_headings
from prototyper.gapmap import build_plan, render_gap_report
from prototyper.meter import estimate_run_cost
from prototyper.nodes import NodeContext, NodeFailed
from prototyper.nodes.requirements import is_deferred
from prototyper.runfs import RunDir
from prototyper.schemas import Component, GateDecision
from prototyper.state import GraphState, rule_hits

MAX_GATE_REVISES = 3  # the third revise at a gate ends the run
ESTIMATE_MODEL = "claude-sonnet-5-5"
SUMMARY_CHARS = 600
_IMPACT_ORDER = {"blocker": 0, "important": 1, "question": 2, "suggestion": 3, "nit": 4}


def revises_left(revisions: int) -> int:
    """Revises that will still produce a new draft; the next one after these ends the run."""
    return max(MAX_GATE_REVISES - 1 - revisions, 0)


def gate_token(gate: str, revisions: int) -> str:
    """Names one pause: the gate and how many revisions it has counted. Sent back as
    ``token`` in a decision, it ties that decision to the payload it answers."""
    return f"{gate.removesuffix('_gate')}:{revisions}"


def _read_run_file(state: GraphState, rel: str | None) -> str:
    if not rel or not state.get("run_dir"):
        return ""
    path = RunDir(state["run_dir"]).path(rel)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _cost(state: GraphState, models: tuple[str, ...] = (ESTIMATE_MODEL,)) -> dict[str, Any]:
    """Priced on the dearest model the run routes to (an upper bound when nodes are split
    across models). ``model`` names every model in play, comma-joined."""
    spent = float(state.get("spent_usd", 0.0))
    models = models or (ESTIMATE_MODEL,)
    nominal = max(estimate_run_cost(m, True) for m in models)
    worst = max(estimate_run_cost(m, False) for m in models)
    return {
        "nominal_remaining_usd": round(max(nominal - spent, 0), 6),
        "worst_remaining_usd": round(max(worst - spent, 0), 6),
        "spent_usd": round(spent, 6),
        "model": ", ".join(models),
    }


def gate1_payload(state: GraphState, models: tuple[str, ...] = (ESTIMATE_MODEL,)) -> dict[str, Any]:
    sig = state.get("track_signals")
    sig = sig if isinstance(sig, dict) else {}
    # None, not 0, when a count could not be read: the reviewer is the support check here
    ml_hits, agent_hits = rule_hits(state, "ml_hits"), rule_hits(state, "agent_hits")
    track = state.get("track") or "unknown"
    if track == "agent":
        other: dict[str, Any] = {"track": "ml", "hits": ml_hits}
    elif track == "ml":
        other = {"track": "agent", "hits": agent_hits}
    else:
        other = {"ml_hits": ml_hits, "agent_hits": agent_hits}
    text = _read_run_file(state, state.get("requirements_path"))
    return {
        "gate": "requirements",
        "decision_token": gate_token("requirements", int(state.get("gate1_revisions", 0))),
        # supporting quotes first, the other track's strongest signal beside them
        "track": {
            "decided": track,
            "decided_by": state.get("track_source") or "none",
            "evidence": list(state.get("track_evidence") or []),
            "reason": (sig.get("detector") or {}).get("reason"),
            # set when code refused the model's answer: what it said and why it did not stand
            "refusal": state.get("track_refusal"),
            "other_track_signal": other,
        },
        "requirements": {
            "summary": text[:SUMMARY_CHARS],
            "headings": h2_headings(text),
            "path": state.get("requirements_path"),
        },
        "open_questions": [
            {k: q.get(k) for k in ("id", "text", "kind", "deferrable")}
            for q in state.get("open_questions", [])
        ],
        "ml_component": bool(state.get("ml_component", False)),
        "estimated_remaining_cost": _cost(state, models),
        "gate1_revisions_left": revises_left(int(state.get("gate1_revisions", 0))),
        "error": state.get("gate1_error"),
    }


def _impact(record: dict[str, Any]) -> int:
    data = record.get("data") or {}
    sev = data.get("severity") if isinstance(data, dict) else None
    impact = sev.get("merge_impact") if isinstance(sev, dict) else None
    return _IMPACT_ORDER.get(impact, len(_IMPACT_ORDER))


def decided_track(state: GraphState) -> str:
    """The track the design was built under. Fails loudly: a design without one is a bug."""
    track = state.get("track")
    if track not in ("agent", "ml"):
        raise NodeFailed(f"no decided track in state (track={track!r}); refusing to default")
    return track


def gate2_payload(state: GraphState, choices: dict[str, list[str]]) -> dict[str, Any]:
    components = [Component.model_validate(c) for c in state.get("components", [])]
    default_name = derive_project_name(state["prd_path"]) if state.get("prd_path") else "Prototype"
    plan = build_plan(
        components,
        decided_track(state),
        choices,
        project_name=state.get("project_name"),
        default_name=default_name,
    )
    findings = sorted(state.get("findings", []), key=_impact)  # stable: blocker first
    run_dir = state.get("run_dir")
    return {
        "gate": "design",
        "decision_token": gate_token("design", int(state.get("gate2_revisions", 0))),
        "design_path": state.get("design_path"),
        "checks": state.get("checks"),
        "verdict": state.get("verdict"),
        "findings": findings,
        "loop_end_reason": state.get("loop_end_reason"),
        "has_blocker": bool(state.get("has_blocker", False)),
        "reporter_failures": list(state.get("reporter_failures") or []),
        "copier_answers": plan.answers,
        "gap_report": render_gap_report(plan, run_id=state.get("run_id", "")),
        "destination": str(Path(run_dir) / "scaffold") if run_dir else None,
        "project_name_default": plan.answers.get("project_name", default_name),
        "gate2_revisions_left": revises_left(int(state.get("gate2_revisions", 0))),
    }


def gate1_conflicts(state: GraphState, decision: GateDecision) -> list[str]:
    """Reasons an approve cannot stand (D5). Empty for any other decision."""
    if decision.decision != "approve":
        return []
    out: list[str] = []
    drafted = state.get("requirements_track")
    if decision.track_override is not None:
        if decision.track_override != drafted:
            out.append(
                f"track_override {decision.track_override!r} differs from the track the "
                f"requirements were drafted under ({drafted!r}); they are redrafted first"
            )
    elif (state.get("track") or "unknown") not in ("agent", "ml"):
        out.append("track is unknown; choose agent or ml with track_override")
    unresolved = []
    for q in state.get("open_questions", []):
        value = decision.answers.get(q["id"])
        answered = value is not None and value.strip() != "" and not is_deferred(value)
        deferred = value is not None and is_deferred(value) and bool(q.get("deferrable"))
        if not (answered or deferred):
            unresolved.append(q["id"])
    if unresolved:
        out.append(f"open questions neither answered nor deferred: {', '.join(unresolved)}")
    return out


def _effective(
    decision: GateDecision, conflicts: list[str]
) -> Literal["approve", "revise", "abort"]:
    """The one rule: a decision with conflicts is a revise."""
    return "revise" if conflicts else decision.decision


def resolve_gate1(
    state: GraphState, decision: GateDecision
) -> Literal["approve", "revise", "abort"]:
    return _effective(decision, gate1_conflicts(state, decision))


def parse_decision(value: Any) -> tuple[GateDecision, str | None]:
    """(decision, error). An invalid value becomes a revise whose feedback names the error."""
    try:
        if isinstance(value, str):
            value = json.loads(value)
        return GateDecision.model_validate(value), None
    except (ValidationError, ValueError, TypeError) as err:
        message = f"invalid gate decision: {err}"
        # the empty token matches no pause; the caller already treats this value as invalid
        return GateDecision(decision="revise", feedback=message, token=""), message


def _finish(
    gate: str,
    key: str,
    state: GraphState,
    ctx: NodeContext,
    value: Any,
    effective_of,
) -> dict[str, Any]:
    _run, tracer = ctx.require()
    count_key = f"{key}_revisions"
    n = int(state.get(count_key, 0))
    decision, invalid = parse_decision(value)
    expected = gate_token(gate, n)
    if not invalid and decision.token != expected:
        # a decision written for another pause (a retry, or one meant for the other gate)
        invalid = f"invalid gate decision: token {decision.token!r} is not {expected!r}"
    tracer.decision(gate, n, decision.model_dump(mode="json"))
    conflicts: list[str] = []
    if invalid:
        effective = "revise"
    else:
        conflicts = effective_of(state, decision)
        effective = _effective(decision, conflicts)
    error = invalid or ("; ".join(conflicts) or None)

    stored = decision.model_dump(mode="json")
    stored["requested"] = stored["decision"]
    stored["decision"] = effective
    stored["at_revision"] = state.get("revision")
    out: dict[str, Any] = {key: stored, count_key: n}
    if effective == "revise" and not invalid:  # an invalid value does not count (A14)
        out[count_key] = n + 1
        if n + 1 >= MAX_GATE_REVISES:
            out["status"] = "abandoned_at_gate"
    elif effective == "abort":
        out["status"] = "aborted"
    tracer.done(gate, decision=effective, requested=stored["requested"], error=error)
    return out | ({"gate1_error": error} if key == "gate1" else {})


def finish_gate1(state: GraphState, ctx: NodeContext, value: Any) -> dict[str, Any]:
    return _finish("requirements_gate", "gate1", state, ctx, value, gate1_conflicts)


def finish_gate2(state: GraphState, ctx: NodeContext, value: Any) -> dict[str, Any]:
    _run, tracer = ctx.require()
    decision, invalid = parse_decision(value)
    if not invalid and decision.track_override is not None:
        tracer.event(
            "graph.design_gate.track_override_ignored", track_override=decision.track_override
        )
    out = _finish("design_gate", "gate2", state, ctx, value, lambda _s, _d: [])
    name = None if invalid else decision.answers.get("project_name")
    if name is not None:
        out["project_name"] = name
    return out


def requirements_gate(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    ctx.bind(state)
    ctx.require()[1].start("requirements_gate")
    value = interrupt(gate1_payload(state, ctx.estimate_models))
    return finish_gate1(state, ctx, value)


def design_gate(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    ctx.bind(state)
    ctx.require()[1].start("design_gate")
    value = interrupt(gate2_payload(state, ctx.choices))
    return finish_gate2(state, ctx, value)
