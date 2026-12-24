import json
import socket

import pytest

from prototyper import cli as cli_mod
from prototyper.graph import checkpoint_state, open_checkpointer
from prototyper.prices import SOURCE_DATE
from prototyper.runfs import default_run_dir, make_slug
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import APPROVE, answer, events, run_cli, write_prd

RUN_ID = "cli-run"


@pytest.fixture
def prd(tmp_path):
    return write_prd(tmp_path, PRD_AGENT)


def _start(prd, run_dir, fake, mode="ok", extra=()):
    return run_cli(
        ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID, *extra],
        fake.env(mode),
    )


def _resume(run_dir, fake, decision=None, mode="ok", bare=False):
    args = ["resume", "--run-dir", str(run_dir), "--dry-run"]
    if decision is not None and not isinstance(decision, str):
        decision = json.dumps(decision if bare else answer(run_dir, decision))
    if decision is not None:
        args += ["--decision", decision]
    return run_cli(args, fake.env(mode))


def _state(run_dir):
    with open_checkpointer(run_dir) as saver:
        return checkpoint_state(saver, RUN_ID)


def test_without_dry_run_and_without_the_env_var_exits_2_and_creates_nothing(tmp_path):
    run_dir = tmp_path / "never"
    res = run_cli(["run", str(tmp_path / "missing.md"), "--run-dir", str(run_dir)])
    assert res.code == 2 and "live calls require PROTOTYPER_LIVE=1" in res.err
    assert not run_dir.exists()  # and the (missing) PRD was not even looked at


def test_resume_without_dry_run_is_guarded_too(tmp_path):
    res = run_cli(["resume", "--run-dir", str(tmp_path)])
    assert res.code == 2 and "PROTOTYPER_LIVE=1" in res.err


def test_live_env_without_a_key_exits_1_before_any_network_call(tmp_path, prd, monkeypatch, capsys):
    def no_socket(*a, **k):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "socket", no_socket)
    code = cli_mod.main(
        ["run", str(prd), "--run-dir", str(tmp_path / "live")],
        env={"PROTOTYPER_LIVE": "1"},
    )
    err = capsys.readouterr().err
    assert code == 1 and "ANTHROPIC_API_KEY is not set; no live call was made" in err


def test_dry_run_with_the_live_flag_set_makes_no_paid_call(
    tmp_path, prd, fake_copier, monkeypatch, capsys
):
    """`--dry-run` wins over PROTOTYPER_LIVE=1: no paid port is built, called, or dialled."""
    from prototyper import ports
    from prototyper.meter import Meter

    def paid_call(*a, **k):
        raise AssertionError("the paid port was used under --dry-run")

    def no_socket(*a, **k):
        raise AssertionError("network used under --dry-run")

    live = {"PROTOTYPER_LIVE": "1"}
    assert not cli_mod._build_port(True, Meter(1.0), None, live).is_paid

    monkeypatch.setattr(ports.AnthropicPort, "__init__", paid_call)
    monkeypatch.setattr(ports.AnthropicPort, "complete", paid_call)
    monkeypatch.setattr(socket, "socket", no_socket)
    code = cli_mod.main(
        ["run", str(prd), "--dry-run", "--run-dir", str(tmp_path / "run"), "--run-id", RUN_ID],
        env={**fake_copier.env("ok"), **live},
    )
    captured = capsys.readouterr()
    assert code == 10, captured.err  # paused at gate 1, exactly as without the flag
    assert json.loads(captured.out)["gate"] == "requirements"


def test_dry_run_prints_an_estimate_and_pauses_at_gate_1_with_json_on_stdout(
    tmp_path, prd, fake_copier
):
    res = _start(prd, tmp_path / "run", fake_copier)
    assert res.code == 10, res.err
    assert "USD" in res.err and "nominal" in res.err and SOURCE_DATE in res.err
    payload = res.json  # stdout is exactly one JSON object
    assert payload["gate"] == "requirements"
    assert "track" in payload and "open_questions" in payload


def test_two_approvals_reach_exit_0_with_a_scaffold(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    assert _start(prd, run_dir, fake_copier).code == 10
    gate2 = _resume(run_dir, fake_copier, APPROVE)
    assert gate2.code == 10 and gate2.json["gate"] == "design"
    done = _resume(run_dir, fake_copier, '{"decision":"approve","token":"design:0"}')
    assert done.code == 0, done.err
    summary = done.json
    assert summary["status"] == "complete" and summary["human_inputs"] == 2
    assert summary["course_grounding"] == "not_run"
    assert summary["quality_metrics"] == "not_run (reason: dry run)"
    assert "quality metrics: not_run (reason: dry run)" in done.err
    assert (run_dir / "scaffold" / "README.md").is_file()


def test_malformed_json_exits_1_and_leaves_state_unchanged(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    before = (_state(run_dir), (run_dir / "trace.jsonl").read_bytes())
    res = _resume(run_dir, fake_copier, "{not json")
    assert res.code == 1 and "invalid gate decision" in res.err
    assert (_state(run_dir), (run_dir / "trace.jsonl").read_bytes()) == before


def test_a14_a_misspelt_decision_exits_1_and_the_gate_is_still_pending(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    before = _state(run_dir)
    res = _resume(run_dir, fake_copier, {"decison": "approve"})
    assert res.code == 1 and "invalid gate decision" in res.err
    assert _state(run_dir) == before
    assert len(events(run_dir, "graph.draft_requirements.start")) == 1  # none followed
    assert events(run_dir, "graph.requirements_gate.decision") == []
    # the gate is pending: a valid decision still resumes it
    assert _resume(run_dir, fake_copier, APPROVE).code == 10


def test_a_decision_without_a_token_exits_1_and_prints_the_pending_token(
    tmp_path, prd, fake_copier
):
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    before = (_state(run_dir), (run_dir / "trace.jsonl").read_bytes())
    res = _resume(run_dir, fake_copier, APPROVE, bare=True)
    assert res.code == 1 and '"token": "requirements:0"' in res.err
    assert (_state(run_dir), (run_dir / "trace.jsonl").read_bytes()) == before
    assert _resume(run_dir, fake_copier, APPROVE).code == 10  # the gate was still open
    res = _resume(run_dir, fake_copier, APPROVE, bare=True)
    assert res.code == 1 and '"token": "design:0"' in res.err


def test_a_bare_decision_is_still_checked_for_everything_but_the_token(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    res = _resume(run_dir, fake_copier, {"decision": "maybe"}, bare=True)
    assert res.code == 1 and "invalid gate decision" in res.err and "token" not in res.err


def test_a4_a_failed_render_exits_3_with_no_scaffold(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    _resume(run_dir, fake_copier, APPROVE)
    res = _resume(run_dir, fake_copier, APPROVE, mode="fail")
    assert res.code == 3 and res.json["status"] == "render_failed"
    assert not (run_dir / "scaffold").exists() and not (run_dir / "scaffold.tmp").exists()


def test_a4_abort_and_abandon_exit_4(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    res = _resume(run_dir, fake_copier, {"decision": "abort"})
    assert res.code == 4 and res.json["status"] == "aborted"
    other = tmp_path / "other"
    _start(prd, other, fake_copier)
    revise = {"decision": "revise", "feedback": "again"}
    assert _resume(other, fake_copier, revise).code == 10
    assert _resume(other, fake_copier, revise).code == 10
    res = _resume(other, fake_copier, revise)
    assert res.code == 4 and res.json["status"] == "abandoned_at_gate"


def test_resume_errors_exit_1(tmp_path, prd, fake_copier):
    assert _resume(tmp_path / "none", fake_copier, APPROVE).code == 1  # no checkpoint
    run_dir = tmp_path / "run"
    _start(prd, run_dir, fake_copier)
    res = _resume(run_dir, fake_copier)  # a gate is pending and no decision given
    assert res.code == 1 and "pass --decision" in res.err
    done = tmp_path / "done"
    _start(prd, done, fake_copier)
    _resume(done, fake_copier, {"decision": "abort"})
    assert _resume(done, fake_copier, APPROVE).code == 1  # finished: decision would be ignored
    assert _resume(done, fake_copier).code == 4  # no decision: just the summary again


def test_run_refuses_a_directory_that_already_holds_a_run(tmp_path, prd, fake_copier):
    run_dir = tmp_path / "run"
    assert _start(prd, run_dir, fake_copier).code == 10
    res = _start(prd, run_dir, fake_copier)
    assert res.code == 1 and "already holds a run" in res.err


def test_missing_prd_exits_1_in_dry_run(tmp_path, fake_copier):
    res = run_cli(["run", str(tmp_path / "no.md"), "--dry-run", "--run-dir", str(tmp_path / "r")])
    assert res.code == 1 and "cannot read PRD" in res.err


def test_default_run_directory_is_designs_slug_run_id_under_the_repo(tmp_path, prd, monkeypatch):
    got = {}

    def fake_default(root, slug, run_id):
        got.update(root=root, slug=slug, run_id=run_id)
        return tmp_path / "chosen"

    monkeypatch.setattr(cli_mod, "default_run_dir", fake_default)
    code = cli_mod.main(["run", str(prd), "--dry-run", "--run-id", "abc"], env={})
    assert code == 10 and (tmp_path / "chosen" / "checkpoints.sqlite").is_file()
    assert got["slug"] == make_slug(prd) == "my-prd" and got["run_id"] == "abc"
    from prototyper.sections import repo_root

    assert got["root"] == repo_root()
    assert str(default_run_dir(repo_root(), "my-prd", "abc")).endswith("designs/my-prd-abc")
