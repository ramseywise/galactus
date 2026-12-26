"""The deep research StateGraph: a thin wiring of ``core.research.nodes``.

Fixed phases with a code-decided loop: plan, search, read, then search again or cite, then
verify. No parallel branches (the budget assumes a single branch), no checkpointer (one
request). Imports only ``langgraph`` and ``core.research``, so the same file loads by path in
the repo's tests and in the thin run.
"""

from __future__ import annotations

from functools import partial

from langgraph.graph import END, START, StateGraph

from core.research.nodes import (
    Deps,
    State,
    cite_node,
    plan_node,
    read_node,
    route_after_read,
    search_node,
    verify_node,
)


def build_graph(deps: Deps):
    g = StateGraph(State)
    for name, fn in (
        ("plan", plan_node),
        ("search", search_node),
        ("read", read_node),
        ("cite", cite_node),
        ("verify", verify_node),
    ):
        g.add_node(name, partial(fn, deps))
    g.add_edge(START, "plan")
    g.add_edge("plan", "search")
    g.add_edge("search", "read")
    g.add_conditional_edges(
        "read", partial(route_after_read, deps), {"search": "search", "cite": "cite"}
    )
    g.add_edge("cite", "verify")
    g.add_edge("verify", END)
    return g.compile()
