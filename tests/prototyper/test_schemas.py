import keyword

import pytest
from pydantic import ValidationError

from prototyper.schemas import (
    Component,
    ComponentKind,
    Design,
    GateDecision,
    Question,
    Requirements,
    TrackDecision,
)
from prototyper.state import SET_BY_CLI, WRITERS, GraphState

SPEC_NODES = {
    "intake_prd",
    "route_track",
    "resolve_track",
    "draft_requirements",
    "requirements_gate",
    "draft_design",
    "review_design",
    "design_gate",
    "render_scaffold",
}


def test_requirements_without_open_questions_fails():
    with pytest.raises(ValidationError):
        Requirements.model_validate({"markdown": "x", "ml_component": False})


def test_requirements_accepts_empty_question_list():
    r = Requirements(markdown="x", open_questions=[], ml_component=False)
    assert r.open_questions == []


def test_other_component_needs_description():
    with pytest.raises(ValidationError):
        Component(kind="other", name="n", description="")
    with pytest.raises(ValidationError):
        Component(kind="other", name="n", description="   ")
    assert Component(kind="other", name="n", description="why").kind is ComponentKind.other
    assert Component(kind="rag", name="n", description="").kind is ComponentKind.rag


def test_component_kinds_are_identifiers():
    for kind in ComponentKind:
        assert kind.value.isidentifier() and not keyword.iskeyword(kind.value)
        assert kind.name == kind.value


def test_gate_decision_rejects_bad_values():
    with pytest.raises(ValidationError):
        GateDecision(token="requirements:0", decision="maybe")
    with pytest.raises(ValidationError):
        GateDecision(token="requirements:0", decision="approve", track_override="unknown")
    assert (
        GateDecision(token="requirements:0", decision="approve", track_override="ml").track_override
        == "ml"
    )


def test_gate_decision_requires_a_token():
    with pytest.raises(ValidationError) as err:
        GateDecision.model_validate({"decision": "approve"})
    assert [e["loc"] for e in err.value.errors()] == [("token",)]


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError):
        GateDecision.model_validate({"decison": "approve", "token": "requirements:0"})
    with pytest.raises(ValidationError):
        TrackDecision.model_validate({"track": "agent", "evidence": [], "reason": "r", "extra": 1})
    with pytest.raises(ValidationError):
        Design.model_validate({"markdown": "m", "components": [], "x": 1})
    with pytest.raises(ValidationError):
        Question.model_validate(
            {"id": "q1", "text": "t", "kind": "fact", "deferrable": True, "x": 1}
        )


def test_writers_cover_spec_nodes():
    assert set(WRITERS) == SPEC_NODES


def test_every_state_key_has_a_writer_or_is_set_by_cli():
    written = {k for keys in WRITERS.values() for k in keys}
    for key in GraphState.__annotations__:
        assert key in written or key in SET_BY_CLI, key
    for key in written:
        assert key in GraphState.__annotations__, key


def test_spent_usd_is_in_state_and_written_by_model_nodes():
    assert "spent_usd" in GraphState.__annotations__
    for node in (
        "resolve_track",
        "draft_requirements",
        "draft_design",
        "review_design",
    ):
        assert "spent_usd" in WRITERS[node]
    for node in ("intake_prd", "route_track", "render_scaffold"):
        assert "spent_usd" not in WRITERS[node]


def test_track_writers_are_the_two_deciders_and_the_override_applier():
    # Step 15: draft_requirements applies a gate-1 track_override (track_source="human").
    assert [n for n, k in WRITERS.items() if "track" in k] == [
        "route_track",
        "resolve_track",
        "draft_requirements",
    ]
