import json
from functools import partial

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from prototyper.nodes import NodeFailed
from prototyper.nodes.gates import (
    MAX_GATE_REVISES,
    design_gate,
    finish_gate1,
    finish_gate2,
    gate1_conflicts,
    gate1_payload,
    gate2_payload,
    gate_token,
    parse_decision,
    requirements_gate,
    resolve_gate1,
    revises_left,
)
from prototyper.nodes.requirements import draft_requirements
from prototyper.schemas import GateDecision
from prototyper.state import GraphState
from prototyper.trace import human_inputs, read_events
from tests.prototyper.conftest import PRD_AGENT


def _t1(state):
    return gate_token("requirements", int(state.get("gate1_revisions", 0)))


def _t2(state):
    return gate_token("design", int(state.get("gate2_revisions", 0)))


def _gate1_state(started, prd="Support bot.", **extra):
    state, ctx = started(prd, **extra)
    state.update(draft_requirements(state, ctx))
    return state, ctx


def _events(state, name):
    return [e for e in read_events(f"{state['run_dir']}/trace.jsonl") if e["event"] == name]


def test_revises_left_counts_down_to_zero():
    assert [revises_left(n) for n in range(5)] == [2, 1, 0, 0, 0]
    assert MAX_GATE_REVISES == 3


def test_gate1_payload_shape(started):
    state, _ = _gate1_state(
        started,
        PRD_AGENT,
        track="agent",
        track_source="model",
        track_evidence=["answers questions from our uploaded"],
        track_signals={"ml_hits": 0, "agent_hits": 2, "detector": {"reason": "why"}},
    )
    p = gate1_payload(state)
    assert list(p["track"])[:3] == ["decided", "decided_by", "evidence"]
    assert p["track"]["other_track_signal"] == {"track": "ml", "hits": 0}
    assert p["track"]["reason"] == "why"
    assert len(p["requirements"]["summary"]) <= 600
    assert "Goal" in p["requirements"]["headings"]
    assert p["gate1_revisions_left"] == 2 and p["error"] is None
    assert p["estimated_remaining_cost"]["spent_usd"] == 0
    json.dumps(p)  # the payload is JSON-native


def test_gate1_payload_for_unknown_track_shows_both_counts(started):
    state, _ = _gate1_state(started)
    state["track_signals"] = {"ml_hits": 1, "agent_hits": 0}
    assert gate1_payload(state)["track"]["other_track_signal"] == {"ml_hits": 1, "agent_hits": 0}


def test_unknown_track_approve_is_a_conflict_without_override(started):
    state, _ = _gate1_state(started)
    answers = {"q-track": "agent", "q-users": "staff", "q-volume": "low"}
    d = GateDecision(token="requirements:0", decision="approve", answers=answers)
    assert any("track is unknown" in c for c in gate1_conflicts(state, d))
    assert resolve_gate1(state, d) == "revise"


def test_override_differing_from_drafted_track_forces_a_redraft(started):
    state, _ = _gate1_state(started)
    answers = {"q-track": "ml", "q-users": "staff", "q-volume": "low"}
    d = GateDecision(
        token="requirements:0", decision="approve", answers=answers, track_override="ml"
    )
    assert any("redrafted first" in c for c in gate1_conflicts(state, d))


def test_approve_stands_when_all_questions_answered(started):
    state, _ = _gate1_state(started, PRD_AGENT, track="agent", track_signals={"ml_hits": 0})
    assert state["open_questions"] == []
    assert (
        resolve_gate1(state, GateDecision(token="requirements:0", decision="approve")) == "approve"
    )


def test_non_deferrable_question_cannot_be_deferred(started):
    state, _ = _gate1_state(started)
    answers = {"q-track": "deferred", "q-users": "deferred", "q-volume": "deferred"}
    d = GateDecision(
        token="requirements:0", decision="approve", answers=answers, track_override="agent"
    )
    out = gate1_conflicts(state, d)
    assert any("q-track" in c for c in out) and not any("q-users" in c for c in out)


def test_abort_and_revise_are_never_conflicts(started):
    state, _ = _gate1_state(started)
    assert gate1_conflicts(state, GateDecision(token="requirements:0", decision="abort")) == []
    assert resolve_gate1(state, GateDecision(token="requirements:0", decision="abort")) == "abort"


def test_invalid_decision_becomes_revise_and_does_not_count(started):
    state, ctx = _gate1_state(started)
    out = finish_gate1(state, ctx, {"token": _t1(state), "decision": "maybe"})
    assert out["gate1"]["decision"] == "revise" and out["gate1_revisions"] == 0
    assert "invalid gate decision" in out["gate1_error"]
    assert "status" not in out


def test_a_decision_without_a_token_is_invalid_and_does_not_count(started):
    state, ctx = _gate1_state(started)
    out = finish_gate1(state, ctx, {"decision": "abort"})
    assert out["gate1"]["decision"] == "revise" and out["gate1"]["requested"] == "revise"
    assert out["gate1_revisions"] == 0 and "status" not in out
    assert "token" in out["gate1_error"]


def test_a_token_for_another_pause_is_invalid_and_does_not_count(started):
    state, ctx = _gate1_state(started)
    for token in ("design:0", "requirements:1", ""):
        out = finish_gate1(state, ctx, {"decision": "abort", "token": token})
        assert out["gate1"]["decision"] == "revise" and out["gate1_revisions"] == 0
        assert "status" not in out and "token" in out["gate1_error"]


def test_unparseable_string_is_also_invalid():
    d, err = parse_decision("{not json")
    assert d.decision == "revise" and err


def test_json_string_decision_parses():
    d, err = parse_decision('{"decision": "approve", "token": "requirements:0"}')
    assert d.decision == "approve" and err is None


def test_three_revises_abandon_the_run(started):
    state, ctx = _gate1_state(started)
    seen = []
    for _ in range(3):
        out = finish_gate1(
            state, ctx, {"token": _t1(state), "decision": "revise", "feedback": "again"}
        )
        state.update(out)
        seen.append(out["gate1_revisions"])
    assert seen == [1, 2, 3] and state["status"] == "abandoned_at_gate"


def test_second_revise_does_not_abandon(started):
    state, ctx = _gate1_state(started)
    state["gate1_revisions"] = 1
    out = finish_gate1(state, ctx, {"token": _t1(state), "decision": "revise"})
    assert out["gate1_revisions"] == 2 and "status" not in out


def test_abort_sets_status(started):
    state, ctx = _gate1_state(started)
    assert (
        finish_gate1(state, ctx, {"token": _t1(state), "decision": "abort"})["status"] == "aborted"
    )


def test_conflicted_approve_counts_as_a_revise(started):
    state, ctx = _gate1_state(started)
    out = finish_gate1(state, ctx, {"token": _t1(state), "decision": "approve"})
    assert out["gate1"]["decision"] == "revise" and out["gate1"]["requested"] == "approve"
    assert out["gate1_revisions"] == 1 and out["gate1_error"]


def test_a11_decision_is_traced_with_a_stable_id(started):
    state, ctx = _gate1_state(started)
    finish_gate1(state, ctx, {"token": _t1(state), "decision": "abort"})
    finish_gate1(
        state, ctx, {"token": _t1(state), "decision": "abort"}
    )  # a replay of the same decision
    events = _events(state, "graph.requirements_gate.decision")
    assert len(events) == 2 and events[0]["decision_id"] == events[1]["decision_id"]
    assert human_inputs(f"{state['run_dir']}/trace.jsonl") == 1


def _design_state(started):
    state, ctx = started(PRD_AGENT, track="agent", track_signals={"ml_hits": 0})
    state.update(
        {
            "components": [{"kind": "agent_loop", "name": "Loop", "description": "d"}],
            "findings": [
                {
                    "reporter": "intent",
                    "valid": True,
                    "data": {"severity": {"merge_impact": "nit"}},
                },
                {
                    "reporter": "architecture",
                    "valid": True,
                    "data": {"severity": {"merge_impact": "blocker"}},
                },
            ],
            "verdict": "request_changes",
            "has_blocker": True,
            "loop_end_reason": "cap",
            "checks": {"passed": True, "failures": []},
            "design_path": "design.md",
        }
    )
    return state, ctx


def test_gate2_payload_lists_blockers_first_and_gap_report(started):
    state, ctx = _design_state(started)
    p = gate2_payload(state, ctx.choices)
    assert [f["reporter"] for f in p["findings"]] == ["architecture", "intent"]
    assert p["has_blocker"] is True and p["loop_end_reason"] == "cap"
    assert p["gap_report"] and p["copier_answers"]
    assert p["destination"].endswith("/scaffold")
    assert p["project_name_default"] and p["gate2_revisions_left"] == 2
    json.dumps(p)


def test_gate2_approve_stores_project_name_and_ignores_override(started):
    state, ctx = _design_state(started)
    out = finish_gate2(
        state,
        ctx,
        {
            "token": _t2(state),
            "decision": "approve",
            "answers": {"project_name": "My Proto"},
            "track_override": "ml",
        },
    )
    assert out["gate2"]["decision"] == "approve" and out["project_name"] == "My Proto"
    assert _events(state, "graph.design_gate.track_override_ignored")
    assert "track" not in out


def test_gate2_invalid_does_not_count_and_has_no_project_name(started):
    state, ctx = _design_state(started)
    out = finish_gate2(state, ctx, "nonsense")
    assert out["gate2"]["decision"] == "revise" and out["gate2_revisions"] == 0
    assert "project_name" not in out


def test_gate2_third_revise_abandons(started):
    state, ctx = _design_state(started)
    state["gate2_revisions"] = 2
    out = finish_gate2(state, ctx, {"token": _t2(state), "decision": "revise"})
    assert out["status"] == "abandoned_at_gate"


def test_gate2_decision_records_the_design_revision(started):
    state, ctx = _design_state(started)
    state["revision"] = 2
    assert (
        finish_gate2(state, ctx, {"token": _t2(state), "decision": "revise"})["gate2"][
            "at_revision"
        ]
        == 2
    )


# --- the interrupt itself, through a real graph ------------------------------------------


def _graph(ctx, node):
    g = StateGraph(GraphState)
    g.add_node("gate", partial(node, ctx=ctx))
    g.add_edge(START, "gate")
    g.add_edge("gate", END)
    return g.compile(checkpointer=MemorySaver())


def test_requirements_gate_interrupts_with_the_payload_and_resumes(started):
    state, ctx = _gate1_state(started, PRD_AGENT, track="agent", track_signals={"ml_hits": 0})
    graph = _graph(ctx, requirements_gate)
    cfg = {"configurable": {"thread_id": "t1"}}
    first = graph.invoke(state, cfg)
    payload = first["__interrupt__"][0].value
    assert payload["gate"] == "requirements"
    done = graph.invoke(
        Command(resume={"token": payload["decision_token"], "decision": "approve"}), cfg
    )
    assert done["gate1"]["decision"] == "approve"
    # the gate node runs twice (resume re-runs it), and writes only a start line above interrupt
    starts = _events(state, "graph.requirements_gate.start")
    assert len(starts) == 2
    assert len(_events(state, "graph.requirements_gate.decision")) == 1


def test_design_gate_interrupts_with_the_gate2_payload(started):
    state, ctx = _design_state(started)
    graph = _graph(ctx, design_gate)
    cfg = {"configurable": {"thread_id": "t2"}}
    payload = graph.invoke(state, cfg)["__interrupt__"][0].value
    assert payload["gate"] == "design"
    done = graph.invoke(
        Command(resume={"token": payload["decision_token"], "decision": "abort"}), cfg
    )
    assert done["status"] == "aborted"


@pytest.mark.parametrize("node", [requirements_gate, design_gate])
def test_gate_nodes_make_no_model_call(started, node):
    # nothing above interrupt() may cost: the scripted port records every call
    state, ctx = _design_state(started)
    graph = _graph(ctx, node)
    graph.invoke(state, {"configurable": {"thread_id": "t3"}})
    assert ctx.port.calls == []


def test_gate2_payload_names_failed_reporters_and_reasons(started):
    state, ctx = _design_state(started)
    state["reporter_failures"] = [{"reporter": "intent", "status": "failed", "reason": "boom"}]
    p = gate2_payload(state, ctx.choices)
    assert p["reporter_failures"] == [{"reporter": "intent", "status": "failed", "reason": "boom"}]


def test_gate2_payload_without_a_track_fails_loudly(started):
    state, ctx = _design_state(started)
    del state["track"]
    with pytest.raises(NodeFailed):
        gate2_payload(state, ctx.choices)


def test_resolve_gate1_is_the_rule_finish_applies(started):
    state, ctx = _gate1_state(started, PRD_AGENT, track="agent")
    state["open_questions"] = [{"id": "q1", "text": "t", "kind": "fact", "deferrable": False}]
    for decision in (
        GateDecision(token="requirements:0", decision="approve"),  # unresolved question: a conflict
        GateDecision(token="requirements:0", decision="approve", answers={"q1": "yes"}),
        GateDecision(token="requirements:0", decision="abort"),
    ):
        out = finish_gate1(state, ctx, decision.model_dump(mode="json"))
        assert out["gate1"]["decision"] == resolve_gate1(state, decision)
