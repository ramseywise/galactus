"""``route_track``: the deterministic rule. It abstains rather than guessing."""

from __future__ import annotations

from typing import Any

from prototyper.nodes import NodeContext, read_prd
from prototyper.state import GraphState

# `_doc_scan` is private, but no public review.signals function returns the hit counts
# (detect_track folds them into `reason`); review/ is not ours to edit.
from review.signals import _doc_scan, detect_track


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
    # The hit counts are not in the detector's return except inside `reason`.
    ml_hits, agent_hits = _doc_scan(prd)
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
