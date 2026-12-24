import pytest

from prototyper import graph as graph_mod
from prototyper.graph import (
    NODES,
    RECURSION_LIMIT,
    WriteViolation,
    after_gate1,
    after_gate2,
    after_review,
    after_route,
    build_graph,
    checkpoint_state,
    open_checkpointer,
    run_config,
    spent_from_checkpoint,
)
from prototyper.meter import Meter
from prototyper.ports import GuardedPort, ModelResult, SpendCeilingExceeded, Usage
from prototyper.scripted import ScriptedModelPort, default_script
from prototyper.state import WRITERS
from prototyper.trace import human_inputs
from tests.prototyper.conftest import PRD_AGENT, PRD_ML, finding
from tests.prototyper.graph_helpers import APPROVE, drive, events, make_context

SPANS = [
    "The system answers requests for its users",
    "Each section below states the decision and what it rests on",
    "See .claude/specs/agent-architecture.md",
]


def _names(run_dir, kind):
    return [e["event"] for e in events(run_dir) if e["event"].endswith(kind)]


def _blocker_reporter(spans):
    """The intent reporter reports one blocker per round, quoting `spans[round]` (clamped)."""
    seen = {"n": 0}

    def reply(system, user):
        if "Dimension: intent" not in user:
            return {"findings": []}
        span = spans[min(seen["n"], len(spans) - 1)]
        seen["n"] += 1
        return {"findings": [finding("intent", prefix="IN", impact="blocker", span=span)]}

    return reply


def test_a_agent_prd_with_two_approvals_completes(tmp_path, fake_copier):
    run = drive(tmp_path, PRD_AGENT, [APPROVE, APPROVE], env=fake_copier.env())
    assert run.status == "complete" and not run.paused
    for name in ("requirements.md", "design.md", "gap-report.md", "trace.jsonl"):
        assert (run.run_dir / name).is_file(), name
    assert (run.run_dir / "checkpoints.sqlite").is_file()
    assert (run.run_dir / "scaffold" / "README.md").is_file()
    assert [p["gate"] for p in run.payloads] == ["requirements", "design"]
    assert run.state["loop_end_reason"] == "pass"


def test_b_abstaining_prd_takes_resolve_track_and_a_routable_one_does_not(tmp_path, fake_copier):
    thin = drive(tmp_path / "thin", "Predict churn.", [], env=fake_copier.env())
    assert "graph.resolve_track.start" in _names(thin.run_dir, ".start")
    assert thin.state["track_source"] == "model" and thin.state["track"] == "unknown"
    routable = drive(tmp_path / "ml", PRD_ML, [], env=fake_copier.env())
    assert routable.state["track_source"] == "rule" and routable.state["track"] == "ml"
    assert "graph.resolve_track.start" not in _names(routable.run_dir, ".start")


def test_c_three_gate1_revises_abandon_the_run_before_any_design(tmp_path, fake_copier):
    revise = {"decision": "revise", "feedback": "again"}
    run = drive(tmp_path, PRD_AGENT, [revise] * 3, env=fake_copier.env())
    assert run.status == "abandoned_at_gate" and not run.paused
    assert events(run.run_dir, "graph.draft_design.start") == []
    assert len(events(run.run_dir, "graph.draft_requirements.start")) == 3
    assert not (run.run_dir / "scaffold").exists()


def test_d_the_same_blocker_every_round_ends_with_stall(tmp_path, fake_copier):
    script = {"review_design": _blocker_reporter(SPANS[:1])}
    run = drive(tmp_path, PRD_AGENT, [APPROVE, APPROVE], script=script, env=fake_copier.env())
    assert run.state["loop_end_reason"] == "stall"  # exactly: not "cap"
    assert len(events(run.run_dir, "graph.draft_design.start")) == 2
    gate2 = run.payloads[-1]
    assert gate2["loop_end_reason"] == "stall" and gate2["has_blocker"] is True
    assert run.status == "complete"


def test_d_a_new_span_every_round_ends_with_cap_after_three_drafts(tmp_path, fake_copier):
    script = {"review_design": _blocker_reporter(SPANS)}
    run = drive(tmp_path, PRD_AGENT, [APPROVE, APPROVE], script=script, env=fake_copier.env())
    assert run.state["loop_end_reason"] == "cap"  # exactly: not "stall"
    assert len(events(run.run_dir, "graph.draft_design.start")) == 3  # initial + 2 revisions
    assert run.state["revision"] == 2


def test_e_abort_at_gate1_ends_without_a_design(tmp_path, fake_copier):
    run = drive(tmp_path, PRD_AGENT, [{"decision": "abort"}], env=fake_copier.env())
    assert run.status == "aborted" and not run.paused
    assert not (run.run_dir / "design.md").exists()


def test_e_abort_at_gate2_ends_without_a_scaffold(tmp_path, fake_copier):
    run = drive(tmp_path, PRD_AGENT, [APPROVE, {"decision": "abort"}], env=fake_copier.env())
    assert run.status == "aborted" and not run.paused
    assert (run.run_dir / "design.md").exists()
    assert not (run.run_dir / "scaffold").exists() and not (run.run_dir / "gap-report.md").exists()


def test_f_run_config_carries_the_recursion_limit_and_thread():
    cfg = run_config("r1")
    assert cfg == {"configurable": {"thread_id": "r1"}, "recursion_limit": 40}
    assert RECURSION_LIMIT == 40


def test_g_unknown_track_approved_without_override_becomes_a_revise(tmp_path, fake_copier):
    run = drive(tmp_path, "Predict churn.", [APPROVE], env=fake_copier.env())
    assert run.paused  # the revise sent it back to gate 1
    assert run.payloads[0]["track"]["decided"] == "unknown"
    assert run.payloads[0]["open_questions"][0]["id"] == "q-track"  # the track question first
    gate1 = run.state["gate1"]
    assert gate1["decision"] == "revise" and gate1["requested"] == "approve"
    assert run.state["gate1_revisions"] == 1 and "track is unknown" in run.state["gate1_error"]
    assert events(run.run_dir, "graph.draft_design.start") == []
    assert run.payloads[1]["error"]


def test_h_every_delta_is_within_the_writers_map(tmp_path, fake_copier):
    seen = []
    run = drive(tmp_path, PRD_AGENT, [APPROVE, APPROVE], env=fake_copier.env())
    assert run.status == "complete"
    assert set(NODES) == set(WRITERS)

    # the shim records every delta, so the subset check is shown, not assumed
    ctx = make_context(env=fake_copier.env())
    prd = tmp_path / "p.md"
    prd.write_text(PRD_AGENT, encoding="utf-8")
    (tmp_path / "r2").mkdir()
    with open_checkpointer(tmp_path / "r2") as saver:
        g = build_graph(ctx, saver, on_delta=lambda n, d: seen.append((n, set(d))))
        g.invoke(
            {"prd_path": str(prd), "run_id": "x", "run_dir": str(tmp_path / "r2"), "slug": "p"},
            run_config("x"),
        )
    assert {n for n, _ in seen} >= {"intake_prd", "route_track", "draft_requirements"}
    assert all(keys <= set(WRITERS[n]) for n, keys in seen)


def test_h_a_node_writing_a_foreign_key_is_refused(tmp_path, monkeypatch):
    monkeypatch.setitem(NODES, "route_track", lambda s, c: {"track": None, "scaffold_path": "x"})
    prd = tmp_path / "p.md"
    prd.write_text(PRD_AGENT, encoding="utf-8")
    with open_checkpointer(tmp_path) as saver:
        g = build_graph(make_context(), saver)
        with pytest.raises(WriteViolation, match="scaffold_path"):
            g.invoke(
                {"prd_path": str(prd), "run_id": "x", "run_dir": str(tmp_path), "slug": "p"},
                run_config("x"),
            )


def test_i_two_approvals_are_two_human_inputs(tmp_path, fake_copier):
    run = drive(tmp_path, PRD_AGENT, [APPROVE, APPROVE], env=fake_copier.env())
    assert human_inputs(run.run_dir / "trace.jsonl") == 2


def test_edge_functions_are_pure_over_state():
    assert after_route({"track": "ml"}) == "draft_requirements"
    assert after_route({"track": None}) == "resolve_track"
    assert after_route({"track": "unknown"}) == "resolve_track"
    assert after_gate1({"status": "aborted"}) == "__end__"
    assert (
        after_gate1({"status": "abandoned_at_gate", "gate1": {"decision": "revise"}}) == "__end__"
    )
    assert after_gate1({"gate1": {"decision": "approve"}}) == "draft_design"
    assert after_gate1({"gate1": {"decision": "revise"}}) == "draft_requirements"
    assert after_review({"loop_end_reason": "pass"}) == "design_gate"
    assert after_review({"loop_end_reason": None}) == "draft_design"
    assert after_gate2({"status": "abandoned_at_gate"}) == "__end__"
    assert after_gate2({"gate2": {"decision": "approve"}}) == "render_scaffold"
    assert after_gate2({"gate2": {"decision": "revise"}}) == "draft_design"
    assert callable(graph_mod.after_route) and graph_mod.after_route.__name__ == "after_route"


def test_gate2_revise_redrafts_and_a_third_revise_abandons(tmp_path, fake_copier):
    revise = {"decision": "revise", "feedback": "tighten"}
    run = drive(tmp_path, PRD_AGENT, [APPROVE, revise, revise, revise], env=fake_copier.env())
    assert run.status == "abandoned_at_gate" and not (run.run_dir / "scaffold").exists()
    assert (run.run_dir / "design.rev0.md").exists()


class _Priced:
    """Not paid, but reports real tokens so the meter has something to add up."""

    name = "priced-scripted"
    is_paid = False

    def __init__(self):
        self.inner = ScriptedModelPort(default_script())

    def complete(self, **kw):
        r = self.inner.complete(**kw)
        return ModelResult(r.parsed, Usage("claude-sonnet-5-5", 1000, 500), r.raw)


def test_a12_spent_usd_is_in_state_and_seeds_a_resumed_meter(tmp_path, fake_copier):
    meter = Meter(10.0)
    port = GuardedPort(_Priced(), live=False, meter=meter)
    run = drive(tmp_path, PRD_AGENT, [], env=fake_copier.env(), port=port, meter=meter)
    assert run.paused and meter.spent > 0
    assert run.state["spent_usd"] == pytest.approx(meter.spent)
    with open_checkpointer(run.run_dir) as saver:  # what a resume in a new process reads
        seeded = Meter(10.0, spent=spent_from_checkpoint(saver, "run-1"))
        assert checkpoint_state(saver, "run-1")["spent_usd"] == seeded.spent
    assert seeded.spent == pytest.approx(meter.spent)


def test_a12_a_seeded_meter_stops_at_the_per_run_ceiling():
    meter = Meter(1.0, spent=1.0 - 1e-9)
    with pytest.raises(SpendCeilingExceeded):
        meter.charge(Usage("claude-sonnet-5-5", 1000, 1000))
