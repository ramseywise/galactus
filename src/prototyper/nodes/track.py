"""``route_track``: the deterministic rule. It abstains rather than guessing."""

from __future__ import annotations

from typing import Any

from prototyper.nodes import NodeContext, read_prd
from prototyper.state import GraphState
from review.signals import detect_track, track_signals


def normalize_track(detected: dict[str, Any]) -> str | None:
    """The one rule for turning a detector result into a track: agent, ml, or abstain."""
    track = detected.get("track")
    return track if track in ("agent", "ml") else None


def route_track(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    ctx.bind(state)
    _run, tracer = ctx.require()
    tracer.start("route_track")
    prd = read_prd(state)
    detected = detect_track(doc_text=prd, files=None, repo_root=str(ctx.repo_root))
    signals = track_signals(prd)  # the hit counts, which the detector folds into `reason`
    ml_hits, agent_hits = signals.ml_hits, signals.agent_hits
    track = normalize_track(detected)
    out: dict[str, Any] = {
        "track": track,
        "track_source": "rule" if track else None,
        "track_signals": {
            "detector": dict(detected),
            "ml_hits": int(ml_hits),
            "agent_hits": int(agent_hits),
        },
    }
    tracer.done(
        "route_track",
        track=track,
        source=out["track_source"],
        ml_hits=ml_hits,
        agent_hits=agent_hits,
        abstained=track is None,
    )
    return out
