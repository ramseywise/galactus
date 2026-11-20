import pytest

from prototyper import render as render_mod
from prototyper.nodes.scaffold import NotApproved, render_scaffold
from prototyper.runfs import RunDir
from prototyper.trace import read_events
from tests.prototyper.conftest import PRD_AGENT


def _approved(drafted, fake_copier, mode="ok", **extra):
    state, ctx = drafted(PRD_AGENT, env=fake_copier.env(mode))
    state.update(
        components=[{"kind": "agent_loop", "name": "Loop", "description": "d"}],
        gate2={"decision": "approve"},
        **extra,
    )
    return state, ctx


def test_not_approved_raises_and_writes_nothing(drafted, fake_copier):
    state, ctx = _approved(drafted, fake_copier)
    for gate2 in ({"decision": "revise"}, {"decision": "abort"}, None):
        state["gate2"] = gate2
        with pytest.raises(NotApproved):
            render_scaffold(state, ctx)
    run = RunDir(state["run_dir"])
    assert not run.path("gap-report.md").exists() and not run.path("scaffold").exists()


def test_approved_run_completes(drafted, fake_copier):
    state, ctx = _approved(drafted, fake_copier)
    out = render_scaffold(state, ctx)
    assert out["status"] == "complete" and out["scaffold_path"] == "scaffold"
    assert out["gap_report_path"] == "gap-report.md" and out["copier_answers"]
    run = RunDir(state["run_dir"])
    assert run.path("scaffold/README.md").exists() and run.path("gap-report.md").exists()


def test_project_name_from_state_reaches_the_answers(drafted, fake_copier):
    state, ctx = _approved(drafted, fake_copier, project_name="Named Proto")
    assert render_scaffold(state, ctx)["copier_answers"]["project_name"] == "Named Proto"


def test_project_name_default_is_derived_from_the_prd(drafted, fake_copier):
    state, ctx = _approved(drafted, fake_copier)
    assert render_scaffold(state, ctx)["copier_answers"]["project_name"]


def test_failed_render_keeps_the_report_and_ends_the_run(drafted, fake_copier):
    state, ctx = _approved(drafted, fake_copier, "fail")
    out = render_scaffold(state, ctx)
    assert out == {"status": "render_failed", "gap_report_path": "gap-report.md"}
    run = RunDir(state["run_dir"])
    assert run.path("gap-report.md").exists() and not run.path("scaffold").exists()
    names = [e["event"] for e in read_events(f"{state['run_dir']}/trace.jsonl")]
    assert "scaffold.render_failed" in names


def test_a17_gap_report_is_written_before_the_render_call(drafted, fake_copier, monkeypatch):
    state, ctx = _approved(drafted, fake_copier)
    order = []
    real = render_mod.render_scaffold

    def spy(run, *a, **kw):
        order.append(("render", run.path("gap-report.md").exists()))
        return real(run, *a, **kw)

    monkeypatch.setattr(render_mod, "render_scaffold", spy)
    render_scaffold(state, ctx)
    assert order == [("render", True)]


def test_rejected_answer_is_traced_not_rendered(drafted, fake_copier):
    state, ctx = _approved(drafted, fake_copier, project_name="bad; rm -rf /")
    out = render_scaffold(state, ctx)
    assert out["status"] == "complete"
    names = [e["event"] for e in read_events(f"{state['run_dir']}/trace.jsonl")]
    assert "scaffold.answer_rejected" in names
    assert "rm -rf" not in " ".join(fake_copier.argv())


def test_no_track_in_state_fails_loudly(drafted, fake_copier):
    from prototyper.nodes import NodeFailed

    state, ctx = _approved(drafted, fake_copier)
    del state["track"]
    with pytest.raises(NodeFailed):
        render_scaffold(state, ctx)
