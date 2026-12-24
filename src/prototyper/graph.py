"""Graph assembly (spec § Graph): nine nodes, four named edge functions, a SQLite checkpointer.

No node chooses its successor. The only branching lives in ``after_route``, ``after_gate1``,
``after_review`` and ``after_gate2`` below, each a named function over state.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from prototyper.nodes import NodeContext
from prototyper.nodes.design import draft_design
from prototyper.nodes.gates import design_gate, requirements_gate
from prototyper.nodes.intake import intake_prd
from prototyper.nodes.requirements import draft_requirements
from prototyper.nodes.resolve import resolve_track
from prototyper.nodes.review import decide_next, review_design
from prototyper.nodes.scaffold import render_scaffold
from prototyper.nodes.track import route_track
from prototyper.runfs import RunDir
from prototyper.state import WRITERS, GraphState

RECURSION_LIMIT = 40
CHECKPOINT_FILE = "checkpoints.sqlite"
ENDING_STATUSES = ("abandoned_at_gate", "aborted")

NODES: dict[str, Callable[[GraphState, NodeContext], dict[str, Any]]] = {
    "intake_prd": intake_prd,
    "route_track": route_track,
    "resolve_track": resolve_track,
    "draft_requirements": draft_requirements,
    "requirements_gate": requirements_gate,
    "draft_design": draft_design,
    "review_design": review_design,
    "design_gate": design_gate,
    "render_scaffold": render_scaffold,
}


class WriteViolation(RuntimeError):
    """A node returned a key its ``WRITERS`` entry does not allow."""


# --- edge functions -------------------------------------------------------------------------


def after_route(state: GraphState) -> Literal["draft_requirements", "resolve_track"]:
    return "draft_requirements" if state.get("track") in ("agent", "ml") else "resolve_track"


def after_gate1(state: GraphState) -> Literal["draft_design", "draft_requirements", "__end__"]:
    if state.get("status") in ENDING_STATUSES:
        return END
    decision = (state.get("gate1") or {}).get("decision")
    if decision == "approve":
        return "draft_design"
    return "draft_requirements"  # revise


def after_review(state: GraphState) -> Literal["draft_design", "design_gate"]:
    return "design_gate" if decide_next(state) == "gate" else "draft_design"


def after_gate2(state: GraphState) -> Literal["render_scaffold", "draft_design", "__end__"]:
    if state.get("status") in ENDING_STATUSES:
        return END
    decision = (state.get("gate2") or {}).get("decision")
    if decision == "approve":
        return "render_scaffold"
    return "draft_design"  # revise


# --- assembly -------------------------------------------------------------------------------


def _bind(
    name: str,
    fn: Callable[[GraphState, NodeContext], dict[str, Any]],
    ctx: NodeContext,
    on_delta: Callable[[str, dict[str, Any]], None] | None,
) -> Callable[[GraphState], dict[str, Any]]:
    allowed = set(WRITERS[name])

    def node(state: GraphState) -> dict[str, Any]:
        delta = fn(state, ctx)
        extra = set(delta) - allowed
        if extra:
            raise WriteViolation(f"{name} returned keys it may not write: {sorted(extra)}")
        if on_delta is not None:
            on_delta(name, delta)
        return delta

    node.__name__ = name
    return node


def build_graph(
    ctx: NodeContext,
    checkpointer: Any,
    *,
    on_delta: Callable[[str, dict[str, Any]], None] | None = None,
):
    g = StateGraph(GraphState)
    for name, fn in NODES.items():
        g.add_node(name, _bind(name, fn, ctx, on_delta))
    g.add_edge(START, "intake_prd")
    g.add_edge("intake_prd", "route_track")
    g.add_conditional_edges(
        "route_track",
        after_route,
        {"draft_requirements": "draft_requirements", "resolve_track": "resolve_track"},
    )
    g.add_edge("resolve_track", "draft_requirements")
    g.add_edge("draft_requirements", "requirements_gate")
    g.add_conditional_edges(
        "requirements_gate",
        after_gate1,
        {"draft_design": "draft_design", "draft_requirements": "draft_requirements", END: END},
    )
    g.add_edge("draft_design", "review_design")
    g.add_conditional_edges(
        "review_design",
        after_review,
        {"draft_design": "draft_design", "design_gate": "design_gate"},
    )
    g.add_conditional_edges(
        "design_gate",
        after_gate2,
        {"render_scaffold": "render_scaffold", "draft_design": "draft_design", END: END},
    )
    g.add_edge("render_scaffold", END)
    return g.compile(checkpointer=checkpointer)


def run_config(run_id: str, recursion_limit: int = RECURSION_LIMIT) -> dict[str, Any]:
    return {"configurable": {"thread_id": run_id}, "recursion_limit": recursion_limit}


def open_checkpointer(run_dir: Path | str):
    """A context manager yielding a ``SqliteSaver`` on ``<run_dir>/checkpoints.sqlite``.

    The path goes through the run-directory guard, so a ``checkpoints.sqlite`` that is a
    symlink out of the run directory raises ``OutsideRunDir`` and is never opened.
    """
    return SqliteSaver.from_conn_string(str(RunDir(run_dir).path(CHECKPOINT_FILE)))


def checkpoint_state(saver: Any, run_id: str) -> dict[str, Any]:
    """The latest saved state values for a run (empty before the first checkpoint)."""
    tup = saver.get_tuple({"configurable": {"thread_id": run_id}})
    return dict(tup.checkpoint["channel_values"]) if tup else {}


def spent_from_checkpoint(saver: Any, run_id: str) -> float:
    """What a resumed run has already spent, to seed its ``Meter`` (A12)."""
    return float(checkpoint_state(saver, run_id).get("spent_usd", 0.0))


def run_ids(saver: Any) -> list[str]:
    seen: list[str] = []
    for tup in saver.list(None):
        tid = tup.config["configurable"]["thread_id"]
        if tid not in seen:
            seen.append(tid)
    return seen
