"""Failure injection: what a run is left holding when something breaks in the middle.

Six failures, one section each. Scripted model and fake copier throughout; no network and no
paid call. Where the failure is a dead process, the process is really killed (SIGKILL), so no
`except` or `finally` gets to tidy up.

1. The process dies after a model call was charged and before the node checkpointed.
2. The process dies while the scaffold is being promoted.
3. The same gate decision is submitted twice.
4. The PRD file changes, or disappears, after intake.
5. The run directory holds a symlink that points outside it.
6. The model keeps returning output that fails validation.
"""

import hashlib
import json
import os
import signal
import subprocess
import sys
import textwrap

import pytest

from prototyper import cli as cli_mod
from prototyper.graph import checkpoint_state, open_checkpointer
from prototyper.nodes.requirements import draft_requirements
from prototyper.nodes.review import CAP_REVISION, dimensions_for
from prototyper.render import render_scaffold
from prototyper.runfs import OutsideRunDir, RunDir
from prototyper.sections import repo_root
from prototyper.trace import Tracer, human_inputs
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import APPROVE, ROOT, cli_env, drive, events, write_prd
from tests.prototyper.test_render import ANSWERS
from tests.prototyper.test_spend_resume import (  # noqa: F401 - `priced` is a fixture
    CALL_COST,
    SpyMeter,
    priced,
)

RUN_ID = "fault"
FAULT_DRIVER = ROOT / "tests" / "prototyper" / "fault_driver.py"


def _state(run_dir):
    with open_checkpointer(run_dir) as saver:
        return checkpoint_state(saver, RUN_ID)


def _cli(args, fake, capsys, script=None):
    """One in-process CLI call: (exit code, stdout JSON or None, stderr)."""
    capsys.readouterr()
    code = cli_mod.main(args, env=fake.env(), script=script)
    out, err = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else None), err


def _start(prd, run_dir, fake, capsys, script=None):
    args = ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID]
    return _cli(args, fake, capsys, script)


def _resume(run_dir, fake, capsys, decision=None, script=None):
    args = ["resume", "--run-dir", str(run_dir), "--dry-run"]
    if decision is not None:
        args += ["--decision", json.dumps(decision)]
    return _cli(args, fake, capsys, script)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- 1. killed after a charge, before the checkpoint ---------------------------------------


def test_a_charge_made_before_a_sigkill_is_still_counted_on_resume(tmp_path, priced):  # noqa: F811
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    proc = subprocess.run(
        [
            sys.executable,
            str(FAULT_DRIVER),
            *("run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID),
        ],
        cwd=ROOT,
        env=cli_env(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == -signal.SIGKILL, proc.stderr
    assert events(run_dir, "graph.draft_requirements.done") == []  # it died inside the node

    ledger = RunDir(run_dir).spend_total()
    checkpointed = _state(run_dir).get("spent_usd", 0.0)
    assert ledger >= CALL_COST  # the call that was paid for before the kill
    assert checkpointed < ledger  # and no checkpoint knows about it

    SpyMeter.made.clear()
    code = cli_mod.main(["resume", "--run-dir", str(run_dir), "--dry-run"], env={})
    assert code == 10  # the node ran again and reached gate 1
    (meter,) = SpyMeter.made
    assert meter.seed == pytest.approx(ledger)
    assert _state(run_dir)["spent_usd"] >= ledger + CALL_COST  # old charge plus the new work
    assert RunDir(run_dir).spend_total() == pytest.approx(_state(run_dir)["spent_usd"])


# --- 2. killed while the scaffold is promoted ----------------------------------------------

KILL_IN_PROMOTE = textwrap.dedent(
    """
    import os, signal, sys
    from prototyper.runfs import RunDir

    die_at, real, seen = int(sys.argv[2]), os.rename, {"n": 0}

    def rename(src, dst):
        seen["n"] += 1
        if seen["n"] == die_at:
            os.kill(os.getpid(), signal.SIGKILL)
        return real(src, dst)

    os.rename = rename
    if die_at == 3:  # die after both renames, before the old copy is cleared
        import shutil
        shutil.rmtree = lambda *a, **k: os.kill(os.getpid(), signal.SIGKILL)
    RunDir(sys.argv[1]).promote_scaffold()
    """
)


def _killed_promotion(tmp_path, die_at):
    """A run directory with a good scaffold, where the promotion of a second render was
    killed at the `die_at`-th step (1: before any rename, 2: between the two, 3: after)."""
    root = tmp_path / "run"
    (root / "scaffold").mkdir(parents=True)
    (root / "scaffold" / "README.md").write_text("first render\n")
    (root / "scaffold.tmp").mkdir()
    (root / "scaffold.tmp" / "README.md").write_text("second render\n")
    proc = subprocess.run(
        [sys.executable, "-c", KILL_IN_PROMOTE, str(root), str(die_at)],
        cwd=ROOT,
        env=cli_env(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == -signal.SIGKILL, proc.stderr
    return RunDir(root)


def _render(run, fake, mode="ok"):
    return render_scaffold(run, ANSWERS, repo_root=repo_root(), env=fake.env(mode))


def test_the_kill_between_the_two_renames_leaves_no_scaffold_in_place(tmp_path):
    # the state the next two tests recover from: the old render moved aside, the new not in
    run = _killed_promotion(tmp_path, 2)
    assert sorted(p.name for p in run.root.iterdir()) == ["scaffold.old", "scaffold.tmp"]
    assert (run.root / "scaffold.old" / "README.md").read_text() == "first render\n"


@pytest.mark.parametrize("die_at", [1, 2])
def test_a_failed_render_after_a_killed_promotion_keeps_the_previous_scaffold(
    tmp_path, fake_copier, die_at
):
    run = _killed_promotion(tmp_path, die_at)
    assert not _render(run, fake_copier, "fail").ok
    assert (run.root / "scaffold" / "README.md").read_text() == "first render\n"
    assert sorted(p.name for p in run.root.iterdir()) == ["scaffold"]


@pytest.mark.parametrize("die_at", [1, 2, 3])
def test_a_good_render_after_a_killed_promotion_replaces_it_and_leaves_no_debris(
    tmp_path, fake_copier, die_at
):
    run = _killed_promotion(tmp_path, die_at)
    assert _render(run, fake_copier).ok
    assert (run.root / "scaffold" / "README.md").read_text() == "fake\n"
    assert sorted(p.name for p in run.root.iterdir()) == ["scaffold"]


def test_a_kill_after_both_renames_keeps_the_new_scaffold_not_the_old(tmp_path, fake_copier):
    run = _killed_promotion(tmp_path, 3)
    assert (run.root / "scaffold" / "README.md").read_text() == "second render\n"
    assert not _render(run, fake_copier, "fail").ok  # a later failure must not roll it back
    assert (run.root / "scaffold" / "README.md").read_text() == "second render\n"
    assert sorted(p.name for p in run.root.iterdir()) == ["scaffold"]


# --- 3. the same gate decision, twice ------------------------------------------------------


@pytest.fixture
def at_gate1(tmp_path, fake_copier, capsys):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    code, payload, _err = _start(prd, run_dir, fake_copier, capsys)
    assert code == 10 and payload["gate"] == "requirements"
    return run_dir, payload


def test_each_gate_payload_carries_a_token_that_names_the_gate_and_its_revision(
    at_gate1, fake_copier, capsys
):
    run_dir, first = at_gate1
    assert first["decision_token"] == "requirements:0"
    revise = {"decision": "revise", "feedback": "again"}
    _c, second, _e = _resume(run_dir, fake_copier, capsys, revise)
    assert second["decision_token"] == "requirements:1"
    _c, third, _e = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert third["gate"] == "design" and third["decision_token"] == "design:0"


def test_an_approve_sent_twice_is_refused_the_second_time_and_changes_nothing(
    at_gate1, fake_copier, capsys
):
    run_dir, payload = at_gate1
    approve = {"decision": "approve", "token": payload["decision_token"]}
    code, design, _err = _resume(run_dir, fake_copier, capsys, approve)
    assert code == 10 and design["gate"] == "design"
    before = _state(run_dir)

    code, out, err = _resume(run_dir, fake_copier, capsys, approve)  # the retry
    assert code == 1 and out is None
    assert "requirements:0" in err and "design:0" in err
    assert _state(run_dir) == before
    assert events(run_dir, "graph.design_gate.decision") == []
    assert not (run_dir / "scaffold").exists()
    assert human_inputs(run_dir / "trace.jsonl") == 1

    code, done, _err = _resume(
        run_dir, fake_copier, capsys, {"decision": "approve", "token": design["decision_token"]}
    )
    assert code == 0 and done["status"] == "complete"  # the gate was still open


def test_a_revise_sent_twice_makes_one_revision_not_two(at_gate1, fake_copier, capsys):
    run_dir, payload = at_gate1
    revise = {"decision": "revise", "feedback": "say more", "token": payload["decision_token"]}
    code, again, _err = _resume(run_dir, fake_copier, capsys, revise)
    assert code == 10 and again["gate1_revisions_left"] == 1

    code, _out, err = _resume(run_dir, fake_copier, capsys, revise)  # the retry
    assert code == 1 and "requirements:1" in err
    assert _state(run_dir)["gate1_revisions"] == 1
    assert len(events(run_dir, "graph.draft_requirements.start")) == 2  # first draft, one redraft
    assert len(events(run_dir, "graph.requirements_gate.decision")) == 1


def test_an_abort_sent_twice_is_refused_and_the_run_stays_aborted(at_gate1, fake_copier, capsys):
    run_dir, _payload = at_gate1
    code, out, _err = _resume(run_dir, fake_copier, capsys, {"decision": "abort"})
    assert code == 4 and out["status"] == "aborted"
    code, _out, err = _resume(run_dir, fake_copier, capsys, {"decision": "abort"})
    assert code == 1 and "finished" in err
    assert _state(run_dir)["status"] == "aborted"
    assert len(events(run_dir, "graph.requirements_gate.decision")) == 1


def test_a_stale_token_that_reaches_the_gate_node_is_an_invalid_decision(tmp_path, fake_copier):
    # not through the CLI: the graph is driven directly, so the node's own check is what holds
    stale = {"decision": "approve", "token": "design:0"}
    run = drive(tmp_path, PRD_AGENT, [stale], env=fake_copier.env())
    assert run.paused and run.payloads[-1]["gate"] == "requirements"
    assert "token" in run.payloads[-1]["error"]
    assert run.state["gate1"]["decision"] == "revise" and run.state["gate1_revisions"] == 0


def test_known_limit_without_a_token_a_repeated_approve_is_taken_by_the_next_gate(
    at_gate1, fake_copier, capsys
):
    # The token is optional. A bare {"decision": "approve"} sent twice approves the
    # requirements and then the design, which the sender never saw. Making the token
    # required closes this; it changes what every caller must send, so it is not done here.
    run_dir, _payload = at_gate1
    assert _resume(run_dir, fake_copier, capsys, APPROVE)[0] == 10
    code, out, _err = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert code == 0 and out["status"] == "complete"


# --- 4. the PRD changes after intake -------------------------------------------------------


def _finish_run(prd, run_dir, fake, capsys, between=lambda: None):
    assert _start(prd, run_dir, fake, capsys)[0] == 10
    between()
    assert _resume(run_dir, fake, capsys, APPROVE)[0] == 10
    between()
    code, out, err = _resume(run_dir, fake, capsys, APPROVE)
    assert code == 0, err
    return out


@pytest.mark.parametrize("change", ["rewrite", "delete"])
def test_a_prd_edited_or_deleted_after_intake_does_not_change_the_run(
    tmp_path, fake_copier, capsys, change
):
    prd = write_prd(tmp_path, PRD_AGENT)
    _finish_run(prd, tmp_path / "untouched", fake_copier, capsys)

    def tamper():
        if change == "delete":
            prd.unlink(missing_ok=True)
        else:  # a different system entirely, with ML vocabulary the first text never had
            prd.write_text("Fit a model on tabular records with a train/test split and AUC.")

    out = _finish_run(prd, tmp_path / "tampered", fake_copier, capsys, between=tamper)
    assert out["track"] == "agent"
    for name in ("prd.snapshot.md", "requirements.md", "design.md", "gap-report.md"):
        assert _sha(tmp_path / "tampered" / name) == _sha(tmp_path / "untouched" / name), name
    state = _state(tmp_path / "tampered")
    assert state["ml_component"] is False and state["prd_sha256"] == _sha(
        tmp_path / "tampered" / "prd.snapshot.md"
    )


def test_a_snapshot_edited_between_processes_stops_the_run_with_an_error(
    at_gate1, fake_copier, capsys
):
    # The snapshot is read by the three nodes before gate 1 and by nothing after it (the
    # design is drafted from the approved requirements), so the redraft is where this shows.
    run_dir, _payload = at_gate1
    before = _sha(run_dir / "requirements.md")
    (run_dir / "prd.snapshot.md").write_text("Something else entirely, slipped in later.")
    revise = {"decision": "revise", "feedback": "again"}
    code, out, err = _resume(run_dir, fake_copier, capsys, revise)
    assert code == 1 and out is None and "snapshot does not match" in err
    assert _sha(run_dir / "requirements.md") == before


# --- 5. a symlink out of the run directory -------------------------------------------------


@pytest.fixture
def outside(tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "victim.txt").write_text("untouched\n")
    return out


def _unchanged(outside):
    return (
        sorted(p.name for p in outside.iterdir()) == ["victim.txt"]
        and (outside / "victim.txt").read_text() == "untouched\n"
    )


@pytest.mark.parametrize("name", ["requirements.md", "design.md", "gap-report.md", "spend.ledger"])
@pytest.mark.parametrize("target", ["victim.txt", "not-there-yet.txt"])
def test_a_run_file_that_is_a_symlink_out_is_never_written_through(tmp_path, outside, name, target):
    run = tmp_path / "run"
    run.mkdir()
    os.symlink(outside / target, run / name)
    rd = RunDir(run)
    with pytest.raises(OutsideRunDir):
        rd.write_text(name, "owned")
    with pytest.raises(OutsideRunDir):
        rd.append_line(name, "owned")
    with pytest.raises(OutsideRunDir):
        rd.record_spend(1.0) if name == "spend.ledger" else rd.write_json(name, {"a": 1})
    assert _unchanged(outside)


def test_the_requirements_node_fails_rather_than_follow_a_planted_symlink(started, outside):
    state, ctx = started(PRD_AGENT, track="agent", track_signals={"ml_hits": 0})
    os.symlink(outside / "victim.txt", ctx.require()[0].root / "requirements.md")
    with pytest.raises(OutsideRunDir):
        draft_requirements(state, ctx)
    assert _unchanged(outside)


def test_the_trace_is_not_appended_through_a_symlink(tmp_path, outside):
    run = tmp_path / "run"
    run.mkdir()
    os.symlink(outside / "victim.txt", run / "trace.jsonl")
    with pytest.raises(OutsideRunDir):
        Tracer(run)
    assert _unchanged(outside)


def test_the_checkpoint_database_is_not_opened_through_a_symlink(tmp_path, outside):
    run = tmp_path / "run"
    run.mkdir()
    os.symlink(outside / "elsewhere.sqlite", run / "checkpoints.sqlite")
    with pytest.raises(OutsideRunDir), open_checkpointer(run) as saver:
        saver.setup()
    assert _unchanged(outside)


@pytest.mark.parametrize("planted", ["trace.jsonl", "checkpoints.sqlite", "prd.snapshot.md"])
def test_a_run_started_in_a_directory_with_a_planted_symlink_exits_1(
    tmp_path, outside, fake_copier, capsys, planted
):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    os.symlink(outside / "victim.txt", run_dir / planted)
    code, out, err = _start(prd, run_dir, fake_copier, capsys)
    assert code == 1 and out is None and err.strip()
    assert _unchanged(outside)


@pytest.mark.parametrize("name", ["scaffold.tmp", "scaffold", "scaffold.old"])
def test_a_scaffold_path_that_is_a_symlink_out_is_neither_filled_nor_emptied(
    tmp_path, outside, fake_copier, name
):
    run = RunDir(tmp_path / "run")
    run.root.mkdir()
    os.symlink(outside, run.root / name)
    with pytest.raises(OutsideRunDir):
        _render(run, fake_copier)
    assert _unchanged(outside)


# --- 6. the model keeps returning invalid output -------------------------------------------


def _always_invalid(calls):
    def responder(system, user):
        calls.append(1)
        return {"not": "the schema"}

    return responder


@pytest.mark.parametrize(
    ("node", "prd", "artifact"),
    [
        ("resolve_track", "A helper for the team that replies to what people ask it.", None),
        ("draft_requirements", PRD_AGENT, "requirements.md"),
    ],
)
def test_two_invalid_replies_stop_the_run_with_a_named_error(
    tmp_path, fake_copier, capsys, node, prd, artifact
):
    calls = []
    path = write_prd(tmp_path, prd)
    run_dir = tmp_path / "run"
    code, out, err = _start(path, run_dir, fake_copier, capsys, {node: _always_invalid(calls)})
    assert code == 1 and out is None
    assert len(calls) == 2  # the call and one repair, never a third
    assert f"{node}: reply invalid after one repair call" in err
    assert _state(run_dir).get("status") is None  # not complete, not paused at a gate
    assert artifact is None or not (run_dir / artifact).exists()

    calls.clear()  # a resume tries the node again, with the same bound
    code, _out, err = _resume(run_dir, fake_copier, capsys, script={node: _always_invalid(calls)})
    assert code == 1 and len(calls) == 2 and "invalid after one repair call" in err

    code, payload, _err = _resume(run_dir, fake_copier, capsys)  # the model recovers
    assert code == 10 and payload["gate"] == "requirements"


def test_two_invalid_design_replies_stop_the_run_and_keep_the_approved_requirements(
    at_gate1, fake_copier, capsys
):
    run_dir, _payload = at_gate1
    before = _sha(run_dir / "requirements.md")
    calls = []
    script = {"draft_design": _always_invalid(calls)}
    code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE, script)
    assert code == 1 and out is None and len(calls) == 2
    assert "draft_design: reply invalid after one repair call" in err
    assert not (run_dir / "design.md").exists()
    assert _sha(run_dir / "requirements.md") == before
    assert _state(run_dir)["gate1"]["decision"] == "approve"  # the approval is not asked again

    code, payload, _err = _resume(run_dir, fake_copier, capsys)
    assert code == 10 and payload["gate"] == "design"
    assert human_inputs(run_dir / "trace.jsonl") == 1


def test_reviewers_that_never_return_a_valid_envelope_end_at_the_gate_named_as_failed(
    tmp_path, fake_copier
):
    calls = []
    run = drive(
        tmp_path,
        PRD_AGENT,
        [APPROVE],
        script={"review_design": _always_invalid(calls)},
        env=fake_copier.env(),
    )
    payload = run.payloads[-1]
    reporters = dimensions_for("agent", False)
    assert run.paused and payload["gate"] == "design"
    assert payload["verdict"] == "insufficient_context" and payload["loop_end_reason"] == "cap"
    assert {f["reporter"] for f in payload["reporter_failures"]} == set(reporters)
    # two calls per reporter per review, one review per draft, CAP_REVISION redrafts at most
    assert len(calls) == 2 * len(reporters) * (CAP_REVISION + 1)
    assert not (run.run_dir / "scaffold").exists()
