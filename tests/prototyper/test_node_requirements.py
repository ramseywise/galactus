import json

import pytest

from prototyper.checks import check_requirements
from prototyper.nodes import NodeFailed
from prototyper.nodes.requirements import (
    TRACK_QUESTION,
    deferred_lines,
    draft_requirements,
    insert_deferred,
    normalise_questions,
    previous_deferred,
    required_headings,
)
from prototyper.runfs import RunDir
from prototyper.schemas import Question
from prototyper.scripted import requirements_responder
from prototyper.trace import read_events
from tests.prototyper.conftest import PRD_AGENT, PRD_ML, Recorder

SHORT = "Support bot."


def _read(state, rel="requirements.md"):
    return RunDir(state["run_dir"]).path(rel).read_text(encoding="utf-8")


def test_agent_track_writes_requirements_that_pass_the_check(started):
    state, ctx = started(PRD_AGENT, track="agent", track_signals={"ml_hits": 0})
    out = draft_requirements(state, ctx)
    assert out["requirements_path"] == "requirements.md" and out["requirements_track"] == "agent"
    assert out["ml_component"] is False
    assert check_requirements(_read(state), track="agent", ml_component=False).passed
    assert not (RunDir(state["run_dir"]).path("requirements.rev0.md")).exists()


def test_unknown_track_puts_the_track_question_first(started):
    state, ctx = started(SHORT)
    out = draft_requirements(state, ctx)
    first = out["open_questions"][0]
    assert first["id"] == "q-track" and first["kind"] == "track" and first["deferrable"] is False
    assert out["requirements_track"] == "unknown"


def test_normalise_keeps_first_model_track_question():
    mine = Question(id="q-mine", text="t", kind="track", deferrable=False)
    fact = Question(id="q1", text="t", kind="fact", deferrable=True)
    assert normalise_questions([fact, mine], "unknown")[0].id == "q-mine"
    assert normalise_questions([fact], "unknown")[0] == TRACK_QUESTION
    assert normalise_questions([fact], "agent") == [fact]


def test_ml_track_requires_the_ml_headings(started):
    state, ctx = started(PRD_ML, track="ml", track_signals={"ml_hits": 3})
    out = draft_requirements(state, ctx)
    assert out["ml_component"] is True
    assert "## Baseline metric" in _read(state)
    assert "## Baseline metric" in required_headings("ml", False)


def test_a1_model_cannot_clear_the_flag_when_the_detector_saw_ml(started):
    def reply(system, user):
        out = requirements_responder(system, user)
        out["ml_component"] = False
        out["markdown"] = out["markdown"].split("## Baseline metric")[0]  # ignores the prompt
        return out

    # the flag stays set in code, so the ML headings are required and the reply lacks them
    state, ctx = started(
        PRD_AGENT, {"draft_requirements": reply}, track="agent", track_signals={"ml_hits": 1}
    )
    with pytest.raises(NodeFailed, match="Baseline metric"):
        draft_requirements(state, ctx)


def test_a1_flag_is_set_when_the_detector_saw_ml_and_headings_are_present(started):
    def reply(system, user):
        out = requirements_responder(system, user)
        out["ml_component"] = False
        body = "\n\n## Baseline metric\n\nA majority baseline.\n\n## Leakage risks\n\nA leak."
        out["markdown"] += body
        return out

    state, ctx = started(
        PRD_AGENT, {"draft_requirements": reply}, track="agent", track_signals={"ml_hits": 1}
    )
    assert draft_requirements(state, ctx)["ml_component"] is True


def test_check_failure_gets_one_repair_then_node_failed(started):
    bad = {"markdown": "# nothing", "open_questions": [], "ml_component": False}
    rec = Recorder([bad, bad])
    state, ctx = started(
        PRD_AGENT, {"draft_requirements": rec}, track="agent", track_signals={"ml_hits": 0}
    )
    with pytest.raises(NodeFailed):
        draft_requirements(state, ctx)
    assert len(rec.seen) == 2
    assert "check_failures" in rec.seen[1][1]


def test_repair_succeeds_on_the_second_call(started):
    bad = {"markdown": "# nothing", "open_questions": [], "ml_component": False}
    calls = []

    def reply(system, user):
        calls.append(user)
        return bad if len(calls) == 1 else requirements_responder(system, user)

    state, ctx = started(
        PRD_AGENT, {"draft_requirements": reply}, track="agent", track_signals={"ml_hits": 0}
    )
    assert draft_requirements(state, ctx)["requirements_path"] == "requirements.md"
    assert len(calls) == 2


def _revise(started, answers, feedback="", **extra):
    state, ctx = started(SHORT)
    first = draft_requirements(state, ctx)
    state.update(first)
    state["gate1"] = {"decision": "revise", "answers": answers, "feedback": feedback, **extra}
    state["gate1_revisions"] = 1
    return state, ctx


def test_revise_copies_the_old_draft_and_writes_the_new(started):
    state, ctx = _revise(started, {"q-track": "agent", "q-users": "support staff"})
    before = _read(state)
    out = draft_requirements(state, ctx)
    assert out["requirements_path"] == "requirements.md"
    assert _read(state, "requirements.rev0.md") == before


def test_a9_replay_does_not_overwrite_the_rev_copy(started):
    state, ctx = _revise(started, {"q-track": "agent"})
    original = _read(state)
    draft_requirements(state, ctx)  # first revise: rev0 = original
    draft_requirements(state, ctx)  # replay: requirements.md is now the revised draft
    assert _read(state, "requirements.rev0.md") == original


def test_deferred_answer_becomes_a_code_written_line(started):
    state, ctx = _revise(started, {"q-track": "agent", "q-users": "DEFERRED"})
    draft_requirements(state, ctx)
    text = _read(state)
    assert "DEFERRED — Who are the users of this system?: when " in text
    assert text.index("## Deferred") < text.index("DEFERRED —")


def test_deferred_lines_survive_a_second_revise(started):
    state, ctx = _revise(started, {"q-track": "agent", "q-users": "deferred"})
    state.update(draft_requirements(state, ctx))  # as the graph does between two drafts
    state["gate1"] = {"decision": "revise", "answers": {}, "feedback": "again"}
    state["gate1_revisions"] = 2
    draft_requirements(state, ctx)
    assert "DEFERRED — Who are the users" in _read(state)
    assert "DEFERRED — Who are the users" in _read(state, "requirements.rev1.md")


def test_insert_deferred_is_idempotent_and_ignores_fences():
    md = "# R\n\n## Deferred\n\nNone.\n\n## Next\n\nx\n"
    lines = ["- DEFERRED — q: when later"]
    once = insert_deferred(md, lines)
    assert insert_deferred(once, lines) == once
    fenced = "```\nDEFERRED — not real: when x\n```\n"
    assert previous_deferred(fenced) == []
    assert previous_deferred(once) == ["- DEFERRED — q: when later"]


def test_deferred_lines_only_for_deferred_answers():
    qs = [{"id": "a", "text": "A?"}, {"id": "b", "text": "B?"}]
    assert deferred_lines(qs, {"a": "x", "b": "Deferred"}) == [
        "- DEFERRED — B?: when the answer is known and the requirements are next revised"
    ]


def test_override_applies_the_human_track(started):
    state, ctx = _revise(started, {"q-track": "ml"}, track_override="ml")
    out = draft_requirements(state, ctx)
    assert out["track"] == "ml" and out["track_source"] == "human"
    assert out["requirements_track"] == "ml"


def test_revision_payload_carries_answers_not_deferred_ones(started):
    rec = Recorder(requirements_responder)
    state, ctx = started(SHORT, {"draft_requirements": rec})
    state.update(draft_requirements(state, ctx))
    state["gate1"] = {"decision": "revise", "answers": {"q-users": "ops", "q-volume": "deferred"}}
    state["gate1_revisions"] = 1
    draft_requirements(state, ctx)
    user = rec.seen[-1][1]
    payload = json.loads(user[user.index("{", user.index("</prd>")) :])["revision"]
    assert payload["answers"] == {"q-users": "ops"}
    assert payload["deferred_question_ids"] == ["q-volume"]


def test_trace_records_the_context_loaded(started):
    state, ctx = started(PRD_AGENT, track="agent", track_signals={"ml_hits": 0})
    draft_requirements(state, ctx)
    names = [e["event"] for e in read_events(f"{state['run_dir']}/trace.jsonl")]
    assert "context.loaded" in names and "graph.draft_requirements.done" in names


def _system_and_payload(rec, index):
    system, user = rec.seen[index]
    cut = user.rfind("\n</prd>")
    tail = user[user.index("{", cut) :]
    dec = json.JSONDecoder()
    obj, end = dec.raw_decode(tail)
    if "check_failures" not in tail[end:]:
        return system, obj
    # a repair appends a second blob; the later one wins for the keys it carries
    second, _ = dec.raw_decode(tail[tail.index("{", end) :])
    return system, obj | second


def test_in001_first_call_is_told_the_ml_headings_when_the_detector_saw_ml(started):
    rec = Recorder(requirements_responder)
    state, ctx = started(
        PRD_AGENT, {"draft_requirements": rec}, track="agent", track_signals={"ml_hits": 1}
    )
    draft_requirements(state, ctx)
    system, payload = _system_and_payload(rec, 0)
    assert len(rec.seen) == 1  # the prompt-following reply needed no repair
    assert "## Baseline metric" in payload["required_headings"]
    assert "## Leakage risks" in payload["required_headings"]
    assert "## Baseline metric" in system and "## Leakage risks" in system


def test_in001_repair_carries_the_ml_headings_when_the_reply_sets_the_flag(started):
    def first(system, user):
        out = requirements_responder(system, user)
        out["markdown"] = out["markdown"].split("## Baseline metric")[0]
        out["ml_component"] = True  # the prompt did not ask for ML headings
        return out

    replies = iter([first, requirements_responder])
    rec = Recorder(lambda s, u: next(replies)(s, u))
    state, ctx = started(
        PRD_AGENT, {"draft_requirements": rec}, track="agent", track_signals={"ml_hits": 0}
    )
    draft_requirements(state, ctx)
    assert len(rec.seen) == 2
    first_system, first_payload = _system_and_payload(rec, 0)
    assert "## Baseline metric" not in first_payload["required_headings"]
    system, payload = _system_and_payload(rec, 1)
    assert "## Baseline metric" in payload["required_headings"]
    assert "## Baseline metric" in system and "## Baseline metric" not in first_system
    assert "## Baseline metric" in _read(state)


def test_revision_fences_the_previous_draft(started):
    rec = Recorder(requirements_responder)
    state, ctx = started(PRD_AGENT, {"draft_requirements": rec}, track="agent")
    state.update(draft_requirements(state, ctx))
    state["gate1"] = {"decision": "revise", "feedback": "more", "answers": {}}
    state["gate1_revisions"] = 1
    draft_requirements(state, ctx)
    user = rec.seen[-1][1]
    assert "<requirements>\n" in user
    assert "current_draft" not in _system_and_payload(rec, -1)[1]["revision"]
