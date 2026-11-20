import json

from prototyper.nodes.resolve import check_decision, resolve_track
from prototyper.schemas import TrackDecision
from prototyper.trace import read_events
from tests.prototyper.conftest import PRD_AGENT, Recorder

QUOTE = "answers questions from our uploaded"  # 5 words, verbatim in PRD_AGENT


def _run(started, reply, prd=PRD_AGENT, ml_hits=0):
    rec = Recorder(lambda s, u: reply)
    state, ctx = started(
        prd, {"resolve_track": rec}, track_signals={"ml_hits": ml_hits, "agent_hits": 0}
    )
    return resolve_track(state, ctx), state, rec


def _events(state, name):
    return [e for e in read_events(f"{state['run_dir']}/trace.jsonl") if e["event"] == name]


def test_agent_with_verbatim_evidence_stands(started):
    out, _s, _r = _run(started, {"track": "agent", "evidence": [QUOTE], "reason": "r"})
    assert out["track"] == "agent" and out["track_source"] == "model"
    assert out["track_evidence"] == [QUOTE]


def test_unknown_stays_unknown(started):
    out, _s, _r = _run(started, {"track": "unknown", "evidence": [], "reason": "thin"})
    assert out["track"] == "unknown" and out["track_evidence"] == []


def test_no_evidence_downgrades_and_traces_an_abstention(started):
    out, state, _r = _run(started, {"track": "agent", "evidence": [], "reason": "r"})
    assert out["track"] == "unknown" and out["track_source"] == "model"
    assert _events(state, "abstention")


def test_short_quote_downgrades(started):
    # A2: three words of verbatim text is not enough
    out, _s, _r = _run(
        started, {"track": "agent", "evidence": ["answers questions from"], "reason": "r"}
    )
    assert out["track"] == "unknown"


def test_quote_not_in_prd_downgrades(started):
    reply = {"track": "agent", "evidence": ["a sentence that is not there"], "reason": "r"}
    out, _s, _r = _run(started, reply)
    assert out["track"] == "unknown"


def test_whitespace_differences_in_the_quote_are_tolerated():
    d = TrackDecision(
        track="agent", evidence=["answers   questions\nfrom our uploaded"], reason="r"
    )
    assert check_decision(d, PRD_AGENT, 0)[0] == "agent"


def test_agent_with_an_ml_hit_downgrades_but_ml_does_not():
    agent = TrackDecision(track="agent", evidence=[QUOTE], reason="r")
    assert check_decision(agent, PRD_AGENT, 1)[0] == "unknown"
    ml = TrackDecision(track="ml", evidence=[QUOTE], reason="r")
    assert check_decision(ml, PRD_AGENT, 1)[0] == "ml"


def test_node_returns_spend_and_makes_one_scripted_call(started):
    out, _state, rec = _run(started, {"track": "agent", "evidence": [QUOTE], "reason": "r"})
    assert "spent_usd" in out and len(rec.seen) == 1
    _system, user = rec.seen[0]
    assert "<prd>" in user and json.dumps(QUOTE)[1:-1] not in user.split("</prd>")[1]


def test_a2_boundary_four_word_quote_passes_three_word_downgrades():
    four = TrackDecision(track="agent", evidence=["answers questions from our"], reason="r")
    three = TrackDecision(track="agent", evidence=["answers questions from"], reason="r")
    assert check_decision(four, PRD_AGENT, 0)[0] == "agent"
    assert check_decision(three, PRD_AGENT, 0) == ("unknown", [], "evidence too short")


def test_default_script_track_responder_output_passes_the_nodes_own_check(started):
    # no override: the default responder runs through resolve_track and its quote is verbatim
    state, ctx = started(PRD_AGENT, track_signals={"ml_hits": 0, "agent_hits": 0})
    out = resolve_track(state, ctx)
    assert out["track"] == "agent" and out["track_evidence"]
    ml_prd = "Predict which invoices will be paid late, using the history of past invoices."
    state, ctx = started(ml_prd, track_signals={"ml_hits": 0, "agent_hits": 0})
    out = resolve_track(state, ctx)
    assert out["track"] == "ml" and out["track_evidence"]
    state, ctx = started("Support bot.", track_signals={"ml_hits": 0, "agent_hits": 0})
    assert resolve_track(state, ctx)["track"] == "unknown"
