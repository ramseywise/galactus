"""Failure injection: what a run is left holding when something breaks in the middle.

Eleven failures, one section each. Scripted model and fake copier throughout; no network and no
paid call. Where the failure is a dead process, the process is really killed (SIGKILL), so no
`except` or `finally` gets to tidy up.

1. The process dies after a model call was charged and before the node checkpointed.
2. The process dies while the scaffold is being promoted.
3. The same gate decision is submitted twice.
4. The PRD file changes, or disappears, after intake.
5. The run directory holds a symlink that points outside it.
6. The model keeps returning output that fails validation.
7. The process dies after a work node wrote its artifact and before its checkpoint.
8. The process dies inside a checkpoint write.
9. The trace ends in a torn line.
10. Two processes resume one run directory at once.
11. The run directory cannot be written: read-only, or the disk is full.
"""

import errno
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from prototyper import cli as cli_mod
from prototyper import runfs as runfs_mod
from prototyper import trace as trace_mod
from prototyper.graph import checkpoint_state, open_checkpointer
from prototyper.nodes.requirements import draft_requirements
from prototyper.nodes.review import CAP_REVISION, dimensions_for
from prototyper.render import render_scaffold
from prototyper.runfs import OutsideRunDir, RunDir
from prototyper.scripted import default_script
from prototyper.sections import repo_root
from prototyper.trace import Tracer, human_inputs, read_events
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.fault_driver import MARK
from tests.prototyper.graph_helpers import APPROVE, ROOT, answer, cli_env, drive, events, write_prd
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


def _pending_channels(run_dir):
    """Channels with writes stored against the latest checkpoint and not yet folded into it."""
    with open_checkpointer(run_dir) as saver:
        tup = saver.get_tuple({"configurable": {"thread_id": RUN_ID}})
        return {channel for _task, channel, _value in (tup.pending_writes or [])} if tup else set()


def _cli(args, fake, capsys, script=None):
    """One in-process CLI call: (exit code, stdout JSON or None, stderr)."""
    capsys.readouterr()
    code = cli_mod.main(args, env=fake.env(), script=script)
    out, err = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else None), err


def _start(prd, run_dir, fake, capsys, script=None):
    args = ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID]
    return _cli(args, fake, capsys, script)


def _resume(run_dir, fake, capsys, decision=None, script=None, bare=False):
    args = ["resume", "--run-dir", str(run_dir), "--dry-run"]
    if decision is not None:
        args += ["--decision", json.dumps(decision if bare else answer(run_dir, decision))]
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


def test_a_bare_approve_is_refused_at_every_gate_so_a_repeat_cannot_reach_the_next_one(
    at_gate1, fake_copier, capsys
):
    # The token is required (#62). While it was optional, a bare {"decision": "approve"}
    # sent twice approved the requirements and then the design, which the sender never saw.
    run_dir, _payload = at_gate1
    before = _state(run_dir)
    code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE, bare=True)
    assert code == 1 and out is None and '"token": "requirements:0"' in err
    assert _state(run_dir) == before
    assert events(run_dir, "graph.requirements_gate.decision") == []

    assert _resume(run_dir, fake_copier, capsys, APPROVE)[0] == 10  # with the token: gate 2
    before = _state(run_dir)
    code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE, bare=True)  # the repeat
    assert code == 1 and out is None and '"token": "design:0"' in err
    assert _state(run_dir) == before and not (run_dir / "scaffold").exists()
    assert events(run_dir, "graph.design_gate.decision") == []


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


# --- 7. killed after the artifact was written, before the checkpoint ------------------------

REVISE = {"decision": "revise", "feedback": "say more"}


def _driver_cmd(args):
    return [sys.executable, str(FAULT_DRIVER), *args]


def _driver(args, fake, **fault):
    """The CLI in a child process with one fault armed (see fault_driver.py)."""
    return subprocess.run(
        _driver_cmd(args),
        cwd=ROOT,
        env=cli_env({**fake.env(), **fault}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _resume_args(run_dir, decision=None):
    args = ["resume", "--run-dir", str(run_dir), "--dry-run"]
    if decision is None:
        return args
    return [*args, "--decision", json.dumps(answer(run_dir, decision))]


def _recording():
    """The default script, with every drafting prompt kept for the test to read."""
    seen = []

    def keep(responder):
        def wrapped(system, user):
            seen.append(user)
            return responder(system, user)

        return wrapped

    script = default_script()
    return {k: keep(script[k]) for k in ("draft_requirements", "draft_design")}, seen


def _debris(run_dir):
    return sorted(
        p.name for p in run_dir.iterdir() if p.name.endswith(".tmp") or p.name == "scaffold.old"
    )


def _rev_copies(run_dir):
    return sorted(p.name for p in run_dir.glob("*.rev*.md"))


# (node killed, gate decisions made first, decision the killed process carried, artifact the
#  node rewrites, revision copy it owes, exit code of the resume)
KILLS_AFTER_THE_WRITE = [
    ("draft_requirements", [], None, "requirements.md", None, 10),
    ("draft_requirements", [], REVISE, "requirements.md", "requirements.rev0.md", 10),
    ("draft_design", [], APPROVE, "design.md", None, 10),
    ("draft_design", [APPROVE], REVISE, "design.md", "design.rev0.md", 10),
    ("review_design", [], APPROVE, None, None, 10),
    ("render_scaffold", [APPROVE], APPROVE, "gap-report.md", None, 0),
]


@pytest.mark.parametrize(
    ("node", "before", "carried", "artifact", "rev_copy", "exit_code"),
    KILLS_AFTER_THE_WRITE,
    ids=[f"{k[0]}-{'redraft' if k[4] else 'first'}" for k in KILLS_AFTER_THE_WRITE],
)
def test_a_kill_between_the_artifact_and_the_checkpoint_is_replayed_whole(
    tmp_path, fake_copier, capsys, node, before, carried, artifact, rev_copy, exit_code
):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    start = ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID]
    if before or carried is not None:
        assert _start(prd, run_dir, fake_copier, capsys)[0] == 10
        for decision in before:
            assert _resume(run_dir, fake_copier, capsys, decision)[0] == 10
    at_the_gate = _sha(run_dir / artifact) if rev_copy else None
    done_before = len(events(run_dir, f"graph.{node}.done"))

    killed = _driver(
        start if carried is None else _resume_args(run_dir, carried),
        fake_copier,
        FAULT_KILL_AT_DONE=node,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    assert len(events(run_dir, f"graph.{node}.done")) == done_before  # it never reported done
    if artifact:
        assert (run_dir / artifact).is_file()  # the write did land before the kill

    script, prompts = _recording()
    code, out, err = _resume(run_dir, fake_copier, capsys, script=script)
    assert code == exit_code, err
    assert len(events(run_dir, f"graph.{node}.done")) == done_before + 1
    # the replay drafted from what the gate showed, never from the killed process's draft
    assert not [p for p in prompts if MARK in p]
    if artifact in ("requirements.md", "design.md"):
        assert MARK not in (run_dir / artifact).read_text()  # rewritten whole
    assert _rev_copies(run_dir) == ([rev_copy] if rev_copy else [])
    if rev_copy:
        assert _sha(run_dir / rev_copy) == at_the_gate  # the copy is the draft that was replaced
    assert _debris(run_dir) == []
    state = _state(run_dir)
    assert RunDir(run_dir).spend_total() == pytest.approx(state["spent_usd"])
    if exit_code == 0:
        assert out["status"] == "complete" and (run_dir / "scaffold" / "README.md").is_file()


def test_a_redraft_after_an_invalid_decision_keeps_its_own_copy(tmp_path, fake_copier):
    # An invalid decision is a revise that does not count toward the limit (A14). The copy
    # of the draft it replaced must not take the name the next counted revise will use.
    stale = {"decision": "approve", "token": "design:0"}
    run = drive(tmp_path, PRD_AGENT, [stale, REVISE], env=fake_copier.env())
    assert run.paused and run.state["gate1_revisions"] == 1
    assert len(events(run.run_dir, "graph.draft_requirements.done")) == 3
    assert _rev_copies(run.run_dir) == ["requirements.rev0.md", "requirements.rev1.md"]


# --- 8. killed inside a checkpoint write ----------------------------------------------------


def test_a_kill_inside_a_checkpoint_write_resumes_from_the_checkpoint_before_it(
    tmp_path, fake_copier, capsys
):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    killed = _driver(
        ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID],
        fake_copier,
        FAULT_KILL_IN_CHECKPOINT="draft_requirements",
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    assert len(events(run_dir, "graph.draft_requirements.done")) == 1  # the node had finished

    before = _state(run_dir)  # the database opens
    assert before["track"] == "agent"  # the checkpoint after route_track stands
    # The saver stores a node's writes and the checkpoint after it on separate threads, so
    # the kill lands either before the writes are stored (the node runs again) or after
    # (they are applied and it does not). Both are a whole recovery; a mix of them is not.
    # Which one happened is visible here already, in the writes stored against the checkpoint
    # before it (checkpoint_state reads the checkpoint alone and does not fold them in).
    # (This was asserted absent outright until 2026-12-24, which failed on CI whenever the
    # kill landed after the writes; it then read `before`, which never holds them.)
    assert "requirements_path" not in before  # the checkpoint after the node never committed
    writes_stored = "requirements_path" in _pending_channels(run_dir)

    code, payload, err = _resume(run_dir, fake_copier, capsys)
    assert code == 10 and payload["gate"] == "requirements", err
    starts = len(events(run_dir, "graph.draft_requirements.start"))
    assert starts in (1, 2)
    reran = starts == 2
    assert reran is not writes_stored  # the resume agrees with what the database held
    assert (MARK in (run_dir / "requirements.md").read_text()) is not reran
    assert RunDir(run_dir).spend_total() >= CALL_COST  # the killed process's call
    assert RunDir(run_dir).spend_total() == pytest.approx(_state(run_dir)["spent_usd"])


# --- 9. the trace ends in a torn line -------------------------------------------------------


def _tear_last_line(path):
    data = path.read_bytes()
    assert data.endswith(b"\n")
    last = data.rstrip(b"\n").rfind(b"\n") + 1
    path.write_bytes(data[: last + (len(data) - last) // 2])


def test_a_torn_last_trace_line_does_not_stop_the_count_or_the_summary(
    at_gate1, fake_copier, capsys
):
    run_dir, _payload = at_gate1
    assert _resume(run_dir, fake_copier, capsys, APPROVE)[0] == 10
    trace = run_dir / "trace.jsonl"
    whole = len(read_events(trace))
    _tear_last_line(trace)  # the last event was the design gate's start

    assert len(read_events(trace)) == whole - 1
    assert human_inputs(trace) == 1
    code, done, err = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert code == 0 and done["status"] == "complete", err
    assert done["human_inputs"] == 2
    # the first event of the new process starts its own line: it is not lost to the fragment
    assert len(events(run_dir, "graph.design_gate.start")) == 1
    assert len(events(run_dir, "graph.design_gate.decision")) == 1


def test_a_torn_line_in_the_middle_of_the_trace_is_skipped_and_the_rest_is_read(tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.write_text('{"event": "a"}\n{"event": "graph.x.deci\n{"event": "b"}\n')
    assert [e["event"] for e in read_events(trace)] == ["a", "b"]


# --- 10. two processes resume one run directory ---------------------------------------------


def _wait_for(path, proc):
    deadline = time.monotonic() + 30
    while not path.exists():
        assert proc.poll() is None, proc.communicate()
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.02)


def test_a_second_resume_is_refused_while_the_first_is_running(
    at_gate1, fake_copier, capsys, tmp_path
):
    run_dir, _payload = at_gate1
    hold = tmp_path / "hold"
    hold.mkdir()
    first = subprocess.Popen(
        _driver_cmd(_resume_args(run_dir, APPROVE)),
        cwd=ROOT,
        env=cli_env({**fake_copier.env(), "FAULT_HOLD": "draft_design", "FAULT_HOLD_DIR": hold}),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for(hold / "entered", first)  # the first process is inside draft_design
        for decision in (None, APPROVE):
            code, out, err = _resume(run_dir, fake_copier, capsys, decision)
            assert code == 1 and out is None
            assert "another process" in err and str(run_dir) in err
        (hold / "go").touch()
        out, err = first.communicate(timeout=60)
    finally:
        if first.poll() is None:
            first.kill()
            first.communicate()
    assert first.returncode == 10, err
    assert json.loads(out)["gate"] == "design"
    assert len(events(run_dir, "graph.draft_design.start")) == 1  # drafted once, charged once
    assert RunDir(run_dir).spend_total() == pytest.approx(_state(run_dir)["spent_usd"])
    assert human_inputs(run_dir / "trace.jsonl") == 1

    code, done, err = _resume(run_dir, fake_copier, capsys, APPROVE)  # the lock went with it
    assert code == 0 and done["status"] == "complete", err


def test_a_lock_left_by_a_killed_process_does_not_block_the_next_one(tmp_path, fake_copier, capsys):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    killed = _driver(
        ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID],
        fake_copier,
        FAULT_KILL_AT_DONE="draft_requirements",
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    assert (run_dir / "run.lock").exists()  # the file stays; the lock on it died with the process
    assert _resume(run_dir, fake_copier, capsys)[0] == 10


# --- 11. the run directory cannot be written ------------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through a read-only directory")
@pytest.mark.parametrize("command", ["resume", "run"])
def test_a_read_only_run_directory_is_refused_before_anything_runs(
    tmp_path, fake_copier, capsys, command
):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    if command == "resume":
        assert _start(prd, run_dir, fake_copier, capsys)[0] == 10
        before, trace = _state(run_dir), _sha(run_dir / "trace.jsonl")
    else:
        run_dir.mkdir()
    approve = {**APPROVE, "token": "requirements:0"}  # named here: the helper cannot open
    run_dir.chmod(0o555)  # the checkpoint of a read-only directory to look it up
    try:
        if command == "resume":
            code, out, err = _resume(run_dir, fake_copier, capsys, approve)
        else:
            code, out, err = _start(prd, run_dir, fake_copier, capsys)
        listing = sorted(p.name for p in run_dir.iterdir())
    finally:
        run_dir.chmod(0o755)
    assert code == 1 and out is None
    assert "not writable" in err and str(run_dir) in err
    if command == "resume":
        assert _state(run_dir) == before and _sha(run_dir / "trace.jsonl") == trace
        assert _resume(run_dir, fake_copier, capsys, APPROVE)[0] == 10  # writable again
    else:
        assert listing == []


class _FullDisk:
    """A file that takes half of what it is given and then reports the disk full."""

    def __init__(self, fh, after=0):
        self.fh, self.after = fh, after

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.fh.close()

    def write(self, data):
        if self.after > 0:
            self.after -= 1
            return self.fh.write(data)
        self.fh.write(data[: len(data) // 2])
        self.fh.flush()
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    def __getattr__(self, name):
        return getattr(self.fh, name)


def _fill_disk_under(monkeypatch, name):
    """The temp file behind the artifact `name` runs out of space half way through."""
    real_mkstemp, real_fdopen, doomed = runfs_mod.tempfile.mkstemp, os.fdopen, set()

    def mkstemp(*args, **kwargs):
        fd, tmp = real_mkstemp(*args, **kwargs)
        if kwargs.get("prefix") == f".{name}.":
            doomed.add(fd)
        return fd, tmp

    def fdopen(fd, *args, **kwargs):
        fh = real_fdopen(fd, *args, **kwargs)
        return _FullDisk(fh) if fd in doomed else fh

    monkeypatch.setattr(runfs_mod.tempfile, "mkstemp", mkstemp)
    monkeypatch.setattr(runfs_mod.os, "fdopen", fdopen)


# (artifact, gate decisions made first, decision carried by the failing call, exit code once
#  the disk has room again)
FULL_DISK_AT = [
    ("requirements.md", None, None, 10),
    ("requirements.md", [], REVISE, 10),
    ("design.md", [], APPROVE, 10),
    ("design.md", [APPROVE], REVISE, 10),
    ("design.rev0.md", [APPROVE], REVISE, 10),
    ("gap-report.md", [APPROVE], APPROVE, 0),
]


@pytest.mark.parametrize(
    ("artifact", "before", "carried", "exit_code"),
    FULL_DISK_AT,
    ids=[f"{a}-{'first' if not c or c == APPROVE else 'redraft'}" for a, _b, c, _e in FULL_DISK_AT],
)
def test_a_full_disk_at_an_artifact_write_names_the_file_and_leaves_no_half_of_it(
    tmp_path, fake_copier, capsys, monkeypatch, artifact, before, carried, exit_code
):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    if before is not None:
        assert _start(prd, run_dir, fake_copier, capsys)[0] == 10
        for decision in before:
            assert _resume(run_dir, fake_copier, capsys, decision)[0] == 10
    target = run_dir / artifact
    held = _sha(target) if target.exists() else None

    with monkeypatch.context() as patch:
        _fill_disk_under(patch, artifact)
        if before is None:
            code, out, err = _start(prd, run_dir, fake_copier, capsys)
        else:
            code, out, err = _resume(run_dir, fake_copier, capsys, carried)
    assert code == 1 and out is None
    assert str(target) in err and "No space left" in err
    # the artifact is the whole previous one, or not there: never the half that was written
    assert (_sha(target) if target.exists() else None) == held
    assert [p.name for p in run_dir.iterdir() if p.name.endswith(".tmp")] == []

    code, _out, err = _resume(run_dir, fake_copier, capsys)  # room again: the node reruns
    assert code == exit_code, err
    assert target.is_file()


def test_a_full_disk_at_the_spend_ledger_stops_the_run_and_names_the_ledger(
    at_gate1,
    fake_copier,
    capsys,
    monkeypatch,
    priced,  # noqa: F811
):
    run_dir, _payload = at_gate1

    def full(path, *args, **kwargs):
        if str(path).endswith("spend.ledger"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runfs_mod, "open", full, raising=False)
        code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert code == 1 and out is None
    assert str(run_dir / "spend.ledger") in err and "No space left" in err
    assert not (run_dir / "design.md").exists()  # a charge that cannot be recorded stops the node
    code, payload, err = _resume(run_dir, fake_copier, capsys)
    assert code == 10 and payload["gate"] == "design", err


def test_a_full_disk_at_the_trace_stops_the_run_and_names_the_trace(
    at_gate1, fake_copier, capsys, monkeypatch
):
    run_dir, _payload = at_gate1
    trace = run_dir / "trace.jsonl"

    def full(path, *args, **kwargs):
        return _FullDisk(open(path, *args, **kwargs), after=2)

    with monkeypatch.context() as patch:
        patch.setattr(trace_mod, "open", full, raising=False)
        code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert code == 1 and out is None
    assert str(trace) in err and "No space left" in err

    code, payload, err = _resume(run_dir, fake_copier, capsys, APPROVE)  # the half line is skipped
    assert code in (10, 1), err
    if code == 1:  # the approval was checkpointed before the disk filled
        code, payload, err = _resume(run_dir, fake_copier, capsys)
    assert code == 10 and payload["gate"] == "design", err
    assert human_inputs(trace) == 1


def test_a_checkpoint_that_cannot_be_written_names_the_database_and_keeps_the_last_one(
    at_gate1, fake_copier, capsys, monkeypatch
):
    run_dir, _payload = at_gate1
    before = _state(run_dir)

    def full(self, *args, **kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(SqliteSaver, "put", full)
        code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert code == 1 and out is None
    assert str(run_dir / "checkpoints.sqlite") in err and "disk is full" in err
    assert _state(run_dir) == before

    # The gate took the decision and its writes are stored; only the checkpoint after it is
    # missing. The run is not finished, and the decision is not asked for a second time.
    code, out, err = _resume(run_dir, fake_copier, capsys, APPROVE)
    assert code == 1 and "no gate is pending" in err
    code, payload, err = _resume(run_dir, fake_copier, capsys)
    assert code == 10 and payload["gate"] == "design", err
    assert human_inputs(run_dir / "trace.jsonl") == 1
    assert len(events(run_dir, "graph.requirements_gate.done")) == 1
