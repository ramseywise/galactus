import pytest

from prototyper.nodes.design import draft_design
from prototyper.nodes.review import (
    CAP_REVISION,
    decide_next,
    dimensions_for,
    review_design,
    round_outcome,
)
from prototyper.ports import SpendCeilingExceeded
from prototyper.runfs import RunDir
from tests.prototyper.conftest import PRD_ML, Recorder, finding

SPAN = "The system answers requests for its users"
PREFIX = {"intent": "IN", "architecture": "AR", "silent_failure": "SI", "leakage": "LK"}


def _reporter(per_dimension):
    """A responder that answers by the `Dimension:` line of the user message."""

    def reply(system, user):
        dim = user.split("Dimension: ", 1)[1].split("\n", 1)[0]
        return {"findings": per_dimension.get(dim, [])}

    return reply


def _ready(drafted, reporter=None, prd=None, **kw):
    script = {"review_design": reporter} if reporter else None
    state, ctx = drafted(*([prd] if prd else []), script=script, **kw)
    state.update(draft_design(state, ctx))
    return state, ctx


def _f(dim, impact="important", **kw):
    return finding(dim, prefix=PREFIX[dim], impact=impact, **kw)


def test_dimension_sets():
    assert dimensions_for("agent", False) == ["intent", "architecture", "silent_failure"]
    assert dimensions_for("agent", True)[-1] == "leakage"
    assert dimensions_for("ml", False)[-1] == "leakage"


def test_clean_design_passes_with_one_call_per_reporter(drafted):
    rec = Recorder(_reporter({}))
    state, ctx = _ready(drafted, rec)
    out = review_design(state, ctx)
    assert out["checks"]["passed"] and out["verdict"] == "approve"
    assert out["loop_end_reason"] == "pass" and out["findings"] == []
    assert [u.split("\n")[0] for _s, u in rec.seen] == [
        "Dimension: intent",
        "Dimension: architecture",
        "Dimension: silent_failure",
    ]
    assert all("File: design.md" in u for _s, u in rec.seen)


def test_ml_track_adds_the_leakage_reporter(drafted):
    rec = Recorder(_reporter({}))
    state, ctx = _ready(drafted, rec, PRD_ML, track="ml", ml_hits=3)
    review_design(state, ctx)
    assert len(rec.seen) == 4 and rec.seen[-1][1].startswith("Dimension: leakage")


def test_failed_checks_skip_the_reporters(drafted):
    rec = Recorder(_reporter({}))
    state, ctx = _ready(drafted, rec)
    RunDir(state["run_dir"]).write_text("design.md", "# Design\n\nnothing here\n")
    out = review_design(state, ctx)
    assert rec.seen == [] and not out["checks"]["passed"]
    assert out["findings"] == [] and out["verdict"] is None
    assert out["loop_end_reason"] is None  # revision 0: redraft


def test_failed_checks_at_the_cap_end_the_loop(drafted):
    state, ctx = _ready(drafted, Recorder(_reporter({})))
    RunDir(state["run_dir"]).write_text("design.md", "# Design\n")
    state["revision"] = CAP_REVISION
    assert review_design(state, ctx)["loop_end_reason"] == "cap"


def test_valid_blocker_requests_changes_and_is_kept(drafted):
    rep = _reporter({"intent": [_f("intent", "blocker", span=SPAN)]})
    state, ctx = _ready(drafted, rep)
    out = review_design(state, ctx)
    assert out["verdict"] == "request_changes" and out["has_blocker"] is True
    assert out["loop_end_reason"] is None
    rec = out["findings"][0]
    assert rec["valid"] and rec["reporter"] == "intent" and rec["data"]["id"] == "IN-001"
    assert out["stall_spans"] == [SPAN]


def test_important_finding_is_a_comment_and_passes(drafted):
    rep = _reporter({"architecture": [_f("architecture", "important")]})
    state, ctx = _ready(drafted, rep)
    out = review_design(state, ctx)
    assert out["verdict"] == "comment" and out["loop_end_reason"] == "pass"


def test_a3_one_bad_finding_fails_the_whole_dispatch(drafted):
    good = _f("intent", "nit")
    bad = _f("intent", "nit", fid="002", span="a sentence the design never contains")
    state, ctx = _ready(drafted, _reporter({"intent": [good, bad]}))
    out = review_design(state, ctx)
    assert [r["valid"] for r in out["findings"]] == [True, False]
    assert out["findings"][1]["reason_tag"] == "quoted_span"
    assert out["verdict"] == "insufficient_context"
    assert out["loop_end_reason"] is None  # not a pass: a failed dispatch


def test_finding_citing_another_file_is_invalid(drafted):
    f = _f("intent", path="requirements.md")
    state, ctx = _ready(drafted, _reporter({"intent": [f]}))
    rec = review_design(state, ctx)["findings"][0]
    assert not rec["valid"] and rec["reason_tag"] == "location"


def test_finding_with_a_wrong_prefix_is_invalid(drafted):
    f = finding("intent", prefix="AR")
    state, ctx = _ready(drafted, _reporter({"intent": [f]}))
    assert review_design(state, ctx)["findings"][0]["reason_tag"] == "prefix"


def test_reporter_that_cannot_produce_a_valid_envelope_is_failed(drafted):
    def reply(system, user):
        return {"findings": []} if "Dimension: intent" in user else {"nonsense": 1}

    state, ctx = _ready(drafted, reply)
    out = review_design(state, ctx)
    assert out["verdict"] == "insufficient_context" and out["loop_end_reason"] is None


def test_spend_ceiling_drops_the_rest_and_ends_the_loop(drafted):
    seen = []

    def reply(system, user):
        seen.append(user)
        if len(seen) == 2:
            raise SpendCeilingExceeded(9.0)
        return {"findings": []}

    state, ctx = _ready(drafted, reply)
    out = review_design(state, ctx)
    assert out["loop_end_reason"] == "spend" and out["verdict"] == "insufficient_context"
    assert len(seen) == 2


def test_the_same_span_two_rounds_running_stalls_at_revision_one(drafted):
    rep = _reporter({"intent": [_f("intent", "blocker", span=SPAN)]})
    state, ctx = _ready(drafted, rep)
    first = review_design(state, ctx)
    assert first["loop_end_reason"] is None
    state.update(first)
    state["revision"] = 1
    assert review_design(state, ctx)["loop_end_reason"] == "stall"


def test_a_blocker_at_the_cap_ends_with_cap(drafted):
    rep = _reporter({"intent": [_f("intent", "blocker", span=SPAN)]})
    state, ctx = _ready(drafted, rep)
    state["revision"] = CAP_REVISION
    assert review_design(state, ctx)["loop_end_reason"] == "cap"


def test_review_never_sees_the_prd_only_the_design(drafted):
    rec = Recorder(_reporter({}))
    state, ctx = _ready(drafted, rec)
    review_design(state, ctx)
    assert all("<design>" in u for _s, u in rec.seen)
    assert all("<prd>" not in u for _s, u in rec.seen)


def _o(**kw):
    base = {
        "checks_passed": True,
        "verdict": "approve",
        "failed_dispatch": False,
        "spend": False,
        "revision": 0,
        "spans": [],
        "previous_spans": [],
    }
    return round_outcome(**{**base, **kw})


@pytest.mark.parametrize(
    "kw, want",
    [
        ({}, "pass"),
        ({"verdict": "comment"}, "pass"),
        ({"verdict": "request_changes"}, None),
        ({"verdict": "insufficient_context"}, None),
        ({"failed_dispatch": True}, None),
        ({"checks_passed": False}, None),
        ({"spend": True}, "spend"),
        ({"spend": True, "verdict": "approve"}, "spend"),
        ({"verdict": "request_changes", "spans": ["a"], "previous_spans": ["a"]}, "stall"),
        ({"verdict": "request_changes", "revision": 2}, "cap"),
        (
            {"verdict": "request_changes", "revision": 2, "spans": ["a"], "previous_spans": ["a"]},
            "stall",
        ),
        ({"verdict": "approve", "revision": 2}, "pass"),
        ({"verdict": "request_changes", "spans": ["a"], "previous_spans": ["b"]}, None),
    ],
)
def test_round_outcome_precedence(kw, want):
    assert _o(**kw) == want


def test_decide_next():
    assert decide_next({"loop_end_reason": "cap"}) == "gate"
    assert decide_next({"loop_end_reason": None}) == "revise"
    assert decide_next({}) == "revise"


def test_default_script_reporters_run_and_pass_the_nodes_own_checks(drafted):
    state, ctx = _ready(drafted)  # draft_design and review_design both on the default script
    out = review_design(state, ctx)
    assert out["checks"]["passed"], out["checks"]["failures"]
    assert out["verdict"] == "approve" and out["findings"] == []
    assert out["reporter_failures"] == []


def test_failed_reporters_are_named_with_a_reason(drafted):
    def reply(system, user):
        if "Dimension: intent" in user:
            return {"nonsense": 1}
        if "Dimension: architecture" in user:
            bad = _f("architecture", "nit", span="a sentence the design never contains")
            return {"findings": [bad]}
        return {"findings": []}

    state, ctx = _ready(drafted, reply)
    failures = {f["reporter"]: f for f in review_design(state, ctx)["reporter_failures"]}
    assert set(failures) == {"intent", "architecture"}
    assert failures["intent"]["status"] == "failed" and failures["intent"]["reason"]
    assert "quoted_span" in failures["architecture"]["reason"]
