"""Pins the LangGraph checkpoint round trip the scaffold's approval gate relies on.

Findings (langgraph 1.3.5, observed 2026-12-26):
- With `InMemorySaver` and `interrupt_before=[node]`, `invoke` stops before the node and
  returns the state so far; `get_state(config).next` names the pending node.
- `invoke(Command(resume=...), config)` on the same `thread_id` continues from the saved
  state, and the values written before the interrupt are still there.
- A different `thread_id` has no saved state.

This is the fixture a strict-mode checkpoint test would build on. No model, no network.
Run with `make test-learning`.
"""

from __future__ import annotations

from typing import TypedDict

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

pytestmark = pytest.mark.learning


class _State(TypedDict, total=False):
    question: str
    plan: str
    answer: str


def _graph():
    def plan(state: _State) -> _State:
        return {"plan": f"plan for {state['question']}"}

    def act(state: _State) -> _State:
        return {"answer": f"done: {state['plan']}"}

    g = StateGraph(_State)
    g.add_node("plan", plan)
    g.add_node("act", act)
    g.add_edge(START, "plan")
    g.add_edge("plan", "act")
    g.add_edge("act", END)
    return g.compile(checkpointer=InMemorySaver(), interrupt_before=["act"])


def test_interrupt_saves_state_and_resume_continues_from_it():
    graph = _graph()
    config = {"configurable": {"thread_id": "t1"}}

    paused = graph.invoke({"question": "q"}, config)
    assert paused == {"question": "q", "plan": "plan for q"}
    saved = graph.get_state(config)
    assert saved.next == ("act",)
    assert saved.values == paused

    resumed = graph.invoke(Command(resume=True), config)
    assert resumed["plan"] == saved.values["plan"]
    assert resumed["answer"] == "done: plan for q"
    assert graph.get_state(config).next == ()


def test_other_thread_has_no_saved_state():
    graph = _graph()
    graph.invoke({"question": "q"}, {"configurable": {"thread_id": "t1"}})
    assert graph.get_state({"configurable": {"thread_id": "t2"}}).values == {}
