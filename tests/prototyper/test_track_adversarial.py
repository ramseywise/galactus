"""Adversarial track routing: PRDs where the agent and ML signals disagree.

Each PRD is followed through the real chain: the rule (`route_track`), the model node behind
its abstention (`resolve_track`), the requirements draft that sets `ml_component`, and the
context the router then loads for the design and its review. The primary track and the ML
component are separate facts: an agent system can carry a fitted model, and must then keep
both the agent architecture and the leakage discipline.

Scripted model only. Tests whose name says `known_limit` or `documented_limit` pin behaviour
that is a gap, so a change to it is seen rather than silent.
"""

import pytest

from prototyper import router
from prototyper.checks import (
    REQUIREMENT_HEADINGS_ML,
    agent_design_headings,
    design_required_headings,
    required_headings,
)
from prototyper.graph import after_route
from prototyper.nodes.gates import gate1_conflicts, gate1_payload
from prototyper.nodes.requirements import draft_requirements
from prototyper.nodes.resolve import check_decision, resolve_track
from prototyper.nodes.review import dimensions_for
from prototyper.nodes.track import route_track
from prototyper.router import assemble
from prototyper.schemas import GateDecision, TrackDecision
from prototyper.scripted import requirements_responder
from prototyper.state import rule_hits
from tests.prototyper.graph_helpers import APPROVE, drive, events

# agent: "agent loop", "tool call", "retrieval" (3). ml: "tabular" (1).
STRONG_AGENT_WEAK_ML = (
    "A support assistant built as an agent loop: it makes one tool call per question, runs "
    "retrieval over our uploaded policy documents and cites the page it used. Ticket volume "
    "arrives each week as a tabular export that the assistant can read."
)
# ml: "tabular", "train/test split", "AUC" (3). agent: "tool call" (1).
STRONG_ML_WEAK_AGENT = (
    "Fit a churn model on tabular customer records with a train/test split and report AUC "
    "against last quarter's numbers. The CRM reads each result through one tool call."
)
# agent: "agent loop", "retrieval" (2). ml: "cross-validation", "RMSE" (2).
TIED_BOTH = (
    "An agent loop answers planners' questions using retrieval over the demand reports. It "
    "also needs a demand model, chosen by cross-validation and judged by RMSE."
)
# agent: 3, ml: "train/test split", "AUC" (2). The agent side outvotes a real ML signal.
AGENT_OUTVOTES_ML = (
    "An agent loop that makes a tool call for each claim and uses retrieval over the policy "
    "wording. The fraud check inside it is trained with a train/test split and judged by AUC."
)
# agent: 4 (agent loop, tool call, retrieval, system prompt), ml: 2. A lead of 2 is enough for the rule.
AGENT_CLEARLY_OUTVOTES_ML = (
    "An agent loop that makes a tool call for each claim, uses retrieval over the policy "
    "wording and reads a system prompt. The fraud check inside it is trained with a "
    "train/test split and judged by AUC."
)
# No pattern on either side: the model inside the agent is described in plain words.
EMBEDDED_MODEL_PLAIN_WORDS = (
    "A claims assistant that plans each step, looks up the policy wording and drafts a reply "
    "for a person to send. One step asks a fitted model, built from labelled past claims, "
    "for a fraud estimate before the reply is drafted."
)
EMBEDDED_QUOTE = "drafts a reply for a person to send"
MODEL_QUOTE = "One step asks a fitted model, built from labelled past claims"
# The body is ML; the header says agent.
DECLARED_AGENT_ML_BODY = (
    "Track: agent\n\nFit a model on tabular records with a train/test split and report AUC."
)


def _routed(started, prd, script=None):
    state, ctx = started(prd, script)
    state.update(route_track(state, ctx))
    return state, ctx


def _files(ctx_loaded):
    return {s.file for s in ctx_loaded.sections}


def _design_files(state):
    return _files(assemble("draft_design", state["track"], bool(state["ml_component"])))


def _stubborn(system, user):
    """A requirements reply that always says there is no ML component."""
    return {**requirements_responder(system, user), "ml_component": False}


# --- strong agent, weak ML -----------------------------------------------------------------


def test_strong_agent_with_one_ml_word_stays_agent_and_keeps_the_ml_discipline(started):
    state, ctx = _routed(started, STRONG_AGENT_WEAK_ML, {"draft_requirements": _stubborn})
    assert (state["track"], state["track_source"]) == ("agent", "rule")
    assert state["track_signals"]["ml_hits"] == 1 and state["track_signals"]["agent_hits"] == 3
    assert after_route(state) == "draft_requirements"  # the rule decided; no model is asked

    state.update(draft_requirements(state, ctx))
    # the model said "no ML component"; one ML hit from the rule keeps the flag on regardless
    assert state["ml_component"] is True
    text = (ctx.require()[0].path("requirements.md")).read_text()
    assert all(h in text for h in REQUIREMENT_HEADINGS_ML)
    files = _design_files(state)
    assert router.AGENT_ARCHITECTURE in files and router.ML_SELECT in files
    assert "leakage" in dimensions_for(state["track"], state["ml_component"])


def test_the_weaker_track_signal_is_put_in_front_of_the_person_at_gate_1(started):
    state, ctx = _routed(started, AGENT_CLEARLY_OUTVOTES_ML)
    state.update(draft_requirements(state, ctx))
    payload = gate1_payload(state)
    assert payload["track"]["decided"] == "agent" and payload["track"]["decided_by"] == "rule"
    assert payload["track"]["other_track_signal"] == {"track": "ml", "hits": 2}
    assert payload["ml_component"] is True


def test_the_rule_abstains_when_agent_leads_an_ml_hit_by_less_than_two(started):
    state, _ctx = _routed(started, AGENT_OUTVOTES_ML)
    assert state["track"] is None
    assert (state["track_signals"]["ml_hits"], state["track_signals"]["agent_hits"]) == (2, 3)
    assert after_route(state) == "resolve_track"


def test_the_rule_and_the_model_path_agree_when_agent_leads_an_ml_hit_by_one(started):
    # Agent 3 vs ml 2: the rule abstains; the model path refuses `agent` at any ML hit.
    said_agent = {"track": "agent", "evidence": ["An agent loop that makes"], "reason": "r"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: said_agent})
    state.update(resolve_track(state, ctx))
    assert state["track"] == "unknown" and state["track_evidence"] == []

    said_ml = {"track": "ml", "evidence": ["trained with a train/test split"], "reason": "r"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: said_ml})
    state.update(resolve_track(state, ctx))
    assert (state["track"], state["track_source"]) == ("ml", "model")


def test_a_clear_agent_lead_over_ml_hits_still_routes_by_rule(started):
    # Stated limit: with a lead of 2 the model is not asked, though its path would refuse agent.
    state, _ctx = _routed(started, AGENT_CLEARLY_OUTVOTES_ML)
    sig = state["track_signals"]
    assert (sig["ml_hits"], sig["agent_hits"]) == (2, 4)
    assert (state["track"], state["track_source"]) == ("agent", "rule")


# --- strong ML, weak agent -----------------------------------------------------------------


def test_strong_ml_with_one_agent_word_routes_ml_with_leakage_review(started):
    state, ctx = _routed(started, STRONG_ML_WEAK_AGENT)
    assert (state["track"], state["track_source"]) == ("ml", "rule")
    assert state["track_signals"]["agent_hits"] == 1
    state.update(draft_requirements(state, ctx))
    assert state["ml_component"] is True
    assert "leakage" in dimensions_for("ml", state["ml_component"])
    payload = gate1_payload(state)
    assert payload["track"]["other_track_signal"] == {"track": "agent", "hits": 1}


def test_an_ml_track_design_loads_the_agent_architecture_but_is_not_asked_for_its_headings(
    started,
):
    # Stated limit: B2 loads the text only. There is no `agent_component` flag, and the ML
    # design headings stay a fixed list, so nothing checks an ML design uses the agent part.
    state, ctx = _routed(started, STRONG_ML_WEAK_AGENT)
    state.update(draft_requirements(state, ctx))
    assert router.AGENT_ARCHITECTURE in _design_files(state)
    wanted = {h.casefold() for h in design_required_headings("ml", True)}
    # every heading the agent template has and the ML list does not share by name
    agent_only = {h.casefold() for h in agent_design_headings()} - wanted
    assert {"loop", "graph", "prompt", "context"} <= agent_only
    # no ML heading carries an agent-only one inside it ("Agent loop" would, "Loop" exact would not)
    carried = sorted((w, a) for w in wanted for a in agent_only if a in w)
    assert carried == []


# --- both, evenly --------------------------------------------------------------------------


def test_a_real_tie_goes_to_ml_the_direction_that_keeps_leakage_review(started):
    state, _ctx = _routed(started, TIED_BOTH)
    sig = state["track_signals"]
    assert sig["ml_hits"] == sig["agent_hits"] == 2
    assert state["track"] == "ml"


def test_overriding_a_tie_to_agent_at_gate_1_redrafts_as_a_hybrid_not_agent_only(started):
    state, ctx = _routed(started, TIED_BOTH, {"draft_requirements": _stubborn})
    state.update(draft_requirements(state, ctx))
    override = GateDecision(token="requirements:0", decision="approve", track_override="agent")
    assert any("redrafted first" in c for c in gate1_conflicts(state, override))

    state["gate1"] = {**override.model_dump(mode="json"), "decision": "revise"}
    state.update(draft_requirements(state, ctx))
    assert (state["track"], state["track_source"]) == ("agent", "human")
    assert state["requirements_track"] == "agent"
    assert state["ml_component"] is True  # the person chose agent; the ML hits still count
    files = _design_files(state)
    assert router.AGENT_ARCHITECTURE in files and router.ML_SELECT in files


# --- a model inside an agent system --------------------------------------------------------


def test_embedded_model_in_plain_words_the_rule_abstains_and_the_model_is_asked(started):
    state, _ctx = _routed(started, EMBEDDED_MODEL_PLAIN_WORDS)
    assert state["track"] is None and state["track_source"] is None
    assert state["track_signals"]["ml_hits"] == 0 == state["track_signals"]["agent_hits"]
    assert after_route(state) == "resolve_track"


def test_embedded_model_ends_as_agent_track_with_an_ml_component(tmp_path, fake_copier):
    reply = {"track": "agent", "evidence": [EMBEDDED_QUOTE], "reason": "a system around a model"}
    run = drive(
        tmp_path,
        EMBEDDED_MODEL_PLAIN_WORDS,
        [APPROVE, APPROVE],
        script={"resolve_track": lambda s, u: reply},
        env=fake_copier.env(),
    )
    assert run.status == "complete"
    assert (run.state["track"], run.state["track_source"]) == ("agent", "model")
    assert run.state["ml_component"] is True  # set by the requirements draft, not the track
    kinds = {c["kind"] for c in run.state["components"]}
    assert {"agent_loop", "ml_model"} <= kinds
    loaded = events(run.run_dir, "graph.review_design.start")
    assert loaded  # the review ran
    assert "leakage" in dimensions_for(run.state["track"], run.state["ml_component"])


@pytest.mark.parametrize("track", ["agent", "ml"])
def test_track_and_ml_component_are_independent_inputs_to_every_router_row(track):
    for flag in (False, True):
        heads = required_headings(track, flag)
        wants_ml = track == "ml" or flag
        assert all((h in heads) == wants_ml for h in REQUIREMENT_HEADINGS_ML)
        assert ("leakage" in dimensions_for(track, flag)) == wants_ml
        files = _files(assemble("draft_design", track, flag))
        assert (router.ML_SELECT in files) == wants_ml
        # every design loads section 0: ML designs routinely wrap a call to a model
        assert router.AGENT_ARCHITECTURE in files


# --- contradictory model evidence ----------------------------------------------------------


def test_one_fabricated_quote_among_real_ones_downgrades_the_whole_answer():
    d = TrackDecision(
        track="ml",
        evidence=[MODEL_QUOTE, "the model is retrained every night on new claims"],
        reason="r",
    )
    assert check_decision(d, EMBEDDED_MODEL_PLAIN_WORDS, 0) == (
        "unknown",
        [],
        "evidence not in PRD",
    )


def test_an_unknown_answer_keeps_none_of_the_evidence_it_came_with():
    d = TrackDecision(track="unknown", evidence=[MODEL_QUOTE, EMBEDDED_QUOTE], reason="both")
    assert check_decision(d, EMBEDDED_MODEL_PLAIN_WORDS, 0) == ("unknown", [], "both")


def test_agent_answer_against_a_rule_ml_hit_abstains_and_the_run_cannot_pass_gate_1(started):
    # one ML word: the rule abstains, the model says agent, code refuses the cheap answer
    prd = "A helper for the finance team that reads the monthly tabular export and replies."
    reply = {"track": "agent", "evidence": ["A helper for the finance team"], "reason": "r"}
    state, ctx = _routed(started, prd, {"resolve_track": lambda s, u: reply})
    assert state["track"] is None and state["track_signals"]["ml_hits"] == 1
    state.update(resolve_track(state, ctx))
    assert state["track"] == "unknown" and state["track_evidence"] == []
    state.update(draft_requirements(state, ctx))
    assert any(q["id"] == "q-track" for q in state["open_questions"])
    answers = {q["id"]: "yes" for q in state["open_questions"]}
    conflicts = gate1_conflicts(
        state, GateDecision(token="requirements:0", decision="approve", answers=answers)
    )
    assert any("track is unknown" in c for c in conflicts)


def test_documented_limit_the_evidence_check_proves_presence_not_support_gate_1_shows_the_quote():
    # The check is that the quote exists, not that it argues for the answer. With no ML hit
    # from the rule, `agent` stands on the sentence that describes the fitted model. The
    # quote is shown at gate 1 (`track.evidence`), which is where a person can catch it.
    d = TrackDecision(track="agent", evidence=[MODEL_QUOTE], reason="r")
    assert check_decision(d, EMBEDDED_MODEL_PLAIN_WORDS, 0)[0] == "agent"
    assert check_decision(d, EMBEDDED_MODEL_PLAIN_WORDS, 1)[0] == "unknown"
    state = {
        "track": "agent",
        "track_source": "model",
        "track_evidence": [MODEL_QUOTE],
        "track_signals": {"ml_hits": 0, "agent_hits": 0},
    }
    assert gate1_payload(state)["track"]["evidence"] == [MODEL_QUOTE]


def test_gate_1_shows_a_refused_model_answer_as_unknown_with_what_it_said_and_why(started):
    """The model's `agent` answer is refused by code (the rule saw ML hits). Gate 1 gets
    `unknown`, decided by `model`, no evidence, the rule's reason, and `refusal`: the answer
    the model gave and the code's reason for not letting it stand. The model's own `reason`
    text stays in the trace."""
    said_agent = {"track": "agent", "evidence": ["An agent loop that makes"], "reason": "r"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: said_agent})
    state.update(resolve_track(state, ctx))
    track = gate1_payload(state)["track"]
    assert (track["decided"], track["decided_by"], track["evidence"]) == ("unknown", "model", [])
    assert "too close to classify" in track["reason"]
    assert track["refusal"] == (
        "model answered agent; refused: rule saw an ML signal and the model said agent"
    )
    assert track["other_track_signal"] == {"ml_hits": 2, "agent_hits": 3}


def test_gate_1_refusal_is_empty_when_the_model_answer_stood_or_was_itself_unknown(started):
    stood = {"track": "ml", "evidence": ["The fraud check inside it is trained"], "reason": "r"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: stood})
    state.update(resolve_track(state, ctx))
    assert state["track"] == "ml" and gate1_payload(state)["track"]["refusal"] is None
    own = {"track": "unknown", "evidence": [], "reason": "model text"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: own})
    state.update(resolve_track(state, ctx))
    assert state["track"] == "unknown" and gate1_payload(state)["track"]["refusal"] is None


@pytest.mark.parametrize("signals", [None, {}, {"agent_hits": 3}, {"ml_hits": None}, "x"])
def test_an_agent_answer_is_refused_when_the_rules_ml_count_cannot_be_read(started, signals):
    # contract 6: a missing count is not a count of zero
    said_agent = {"track": "agent", "evidence": ["An agent loop that makes"], "reason": "r"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: said_agent})
    if signals is None:
        del state["track_signals"]
    else:
        state["track_signals"] = signals
    out = resolve_track(state, ctx)
    assert out["track"] == "unknown" and out["track_evidence"] == []
    assert "rule signals missing" in out["track_refusal"]


def test_an_ml_answer_still_stands_when_the_rules_ml_count_cannot_be_read(started):
    said_ml = {"track": "ml", "evidence": ["The fraud check inside it is trained"], "reason": "r"}
    state, ctx = _routed(started, AGENT_OUTVOTES_ML, {"resolve_track": lambda s, u: said_ml})
    del state["track_signals"]
    assert resolve_track(state, ctx)["track"] == "ml"


@pytest.mark.parametrize("signals", [None, {}, {"ml_hits": None}, {"ml_hits": True}, "x"])
def test_an_unreadable_count_is_none_and_never_zero(signals):
    assert rule_hits({"track_signals": signals}, "ml_hits") is None
    assert rule_hits({"track_signals": {"ml_hits": 0}}, "ml_hits") == 0


@pytest.mark.parametrize("track", ["agent", "ml", "unknown"])
def test_gate_1_shows_an_unreadable_count_as_null_and_not_as_zero(started, track):
    state, _ = _routed(started, AGENT_OUTVOTES_ML, {})
    del state["track_signals"]
    state["track"] = track
    other = gate1_payload(state)["track"]["other_track_signal"]
    assert 0 not in other.values() and None in other.values()


@pytest.mark.parametrize(
    ("signals", "flag"),
    [
        ({"ml_hits": 0, "agent_hits": 0}, False),  # a readable zero adds nothing
        (None, True),
        ({}, True),
        ({"ml_hits": None}, True),
        ({"ml_hits": True}, True),
        ("x", True),
    ],
)
def test_an_unreadable_count_keeps_the_ml_sections_on_in_requirements(started, signals, flag):
    # contract 6: a count that cannot be read cannot rule ML out; same direction as a tie
    state, ctx = _routed(started, EMBEDDED_MODEL_PLAIN_WORDS, {"draft_requirements": _stubborn})
    state["track"] = "agent"
    if signals is None:
        del state["track_signals"]
    else:
        state["track_signals"] = signals
    state.update(draft_requirements(state, ctx))
    assert state["ml_component"] is flag
    text = (ctx.require()[0].path("requirements.md")).read_text()
    assert all(h in text for h in REQUIREMENT_HEADINGS_ML) is flag


def test_a_declared_agent_track_over_an_ml_body_still_carries_the_ml_sections(started):
    state, ctx = _routed(started, DECLARED_AGENT_ML_BODY, {"draft_requirements": _stubborn})
    assert state["track"] == "agent" and state["track_signals"]["detector"]["source"] == "declared"
    assert state["track_signals"]["ml_hits"] == 3
    state.update(draft_requirements(state, ctx))
    assert state["ml_component"] is True
    assert gate1_payload(state)["track"]["other_track_signal"] == {"track": "ml", "hits": 3}
