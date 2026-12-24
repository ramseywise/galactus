"""``resolve_track``: a model node behind the rule's abstention, bounded by an evidence check."""

from __future__ import annotations

from typing import Any

from prototyper import router
from prototyper.calls import structured_call, wrap_prd
from prototyper.nodes import NodeContext, build_system, read_prd, trace_context
from prototyper.schemas import TrackDecision
from prototyper.state import GraphState

MIN_EVIDENCE_WORDS = 4  # A2


def _norm(text: str) -> str:
    return " ".join(text.split())


def check_decision(
    decision: TrackDecision, prd: str, ml_hits: int | None
) -> tuple[str, list[str], str]:
    """(track, evidence kept, reason). Code decides whether the model's answer stands.

    Downgrades to ``unknown``: no evidence, a quote under four words, a quote that is not a
    substring of the PRD, or an ``agent`` answer when the rule saw an ML signal (the expensive
    direction to get wrong, agent-uncertainty.md section 3). ``ml`` is never blocked on that
    ground: the cheap direction. ``ml_hits`` of ``None`` means the rule's count could not be
    read; ``agent`` is refused then too, because a check that cannot run must not wave the
    expensive answer through (CLAUDE.md contract 6).

    Limit, by decision 2026-12-24 (D3 in
    ``.claude/docs/decisions/2026-12-24-track-routing-mixed-prd.md``): this proves the quotes
    exist and are long enough, not that they support the answer. A real quote about a fitted
    model can back ``agent`` when the rule saw no ML hit. Gate 1 shows ``track.evidence`` and
    ``other_track_signal`` to a person, who is the support check.
    """
    if decision.track == "unknown":
        return "unknown", [], decision.reason
    if not decision.evidence:
        return "unknown", [], "no evidence"
    quotes = [_norm(e) for e in decision.evidence]
    if any(len(q.split()) < MIN_EVIDENCE_WORDS for q in quotes):
        return "unknown", [], "evidence too short"
    haystack = _norm(prd)
    if any(q not in haystack for q in quotes):
        return "unknown", [], "evidence not in PRD"
    if decision.track == "agent" and ml_hits is None:
        return "unknown", [], "rule signals missing, agent cannot be confirmed"
    if decision.track == "agent" and ml_hits >= 1:
        return "unknown", [], "rule saw an ML signal and the model said agent"
    return decision.track, quotes, decision.reason


def rule_ml_hits(state: GraphState) -> int | None:
    """The rule's ML hit count, or None when ``route_track`` left none to read."""
    signals = state.get("track_signals")
    hits = signals.get("ml_hits") if isinstance(signals, dict) else None
    return hits if isinstance(hits, int) and not isinstance(hits, bool) else None


def resolve_track(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    ctx.bind(state)
    _run, tracer = ctx.require()
    tracer.start("resolve_track")
    prd = read_prd(state)
    loaded = router.assemble("resolve_track", "agent")
    trace_context(tracer, "resolve_track", loaded)
    decision = structured_call(
        ctx.port,
        node="resolve_track",
        system=build_system("resolve_track", "agent", loaded),
        user=wrap_prd(prd),
        schema=TrackDecision,
        tracer=tracer,
    )
    assert isinstance(decision, TrackDecision)
    track, evidence, reason = check_decision(decision, prd, rule_ml_hits(state))
    refusal: str | None = None
    if track != decision.track:
        # code-written text only: the model's own `reason` stays in the trace
        refusal = f"model answered {decision.track}; refused: {reason}"
        tracer.event(
            "abstention",
            node="resolve_track",
            model_track=decision.track,
            reason=reason,
            model_evidence=decision.evidence,
        )
    tracer.done("resolve_track", track=track, source="model", reason=reason)
    return {
        "track": track,
        "track_source": "model",  # kept as "model" even when downgraded to unknown
        "track_evidence": evidence,
        "track_refusal": refusal,  # None when the model's answer stood or was itself unknown
        "spent_usd": ctx.meter.spent,
    }
