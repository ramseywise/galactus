"""Cross-process resume (spec: resume correctness). Each CLI call is its own process.

Gate-pause scenarios (nothing is killed: the process exits 10 and a new one resumes) and two
real kills: one inside `draft_design`, one inside the render. Every flow is compared with one
uninterrupted baseline run in a separate directory.
"""

import contextlib
import hashlib
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from prototyper.graph import checkpoint_state, open_checkpointer
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import (
    APPROVE,
    ROOT,
    answer,
    cli_cmd,
    cli_env,
    events,
    run_cli,
    write_prd,
)

RUN_ID = "fixed-run"
FILES = ("requirements.md", "design.md", "gap-report.md")
VOLATILE = ("run_dir", "prd_path")
DRIVER = ROOT / "tests" / "prototyper" / "resume_driver.py"
WAIT = 20  # seconds to wait for a marker file


def final(run_dir):
    with open_checkpointer(run_dir) as saver:
        return checkpoint_state(saver, RUN_ID)


def normalized_state(run_dir):
    """The final graph state with the per-directory fields dropped, plus the file hashes."""
    state = {k: v for k, v in final(run_dir).items() if k not in VOLATILE}
    hashes = {f: hashlib.sha256((run_dir / f).read_bytes()).hexdigest() for f in FILES}
    return json.loads(json.dumps(state, sort_keys=True)), hashes


def scaffold_tree(run_dir):
    """Relative path -> content hash for every file under scaffold/."""
    base = run_dir / "scaffold"
    return {
        str(f.relative_to(base)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in sorted(base.rglob("*"))
        if f.is_file()
    }


def start(prd, run_dir, env, mode="ok"):
    return run_cli(
        ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID],
        {**env, "FAKE_COPIER_MODE": mode},
    )


def resume(run_dir, env, decision=None):
    args = ["resume", "--run-dir", str(run_dir), "--dry-run"]
    if decision is not None:
        args += ["--decision", json.dumps(answer(run_dir, decision))]
    return run_cli(args, env)


@pytest.fixture(scope="module")
def mod(tmp_path_factory):
    from tests.prototyper.conftest import FakeCopier

    root = tmp_path_factory.mktemp("resume")
    fake = FakeCopier(root)
    prd = write_prd(root, PRD_AGENT)
    return root, prd, fake


@pytest.fixture(scope="module")
def baseline(mod):
    """One uninterrupted run: the three CLI calls in a row, nothing killed or repeated."""
    root, prd, fake = mod
    run_dir = root / "baseline"
    env = fake.env()
    assert start(prd, run_dir, env).code == 10
    assert resume(run_dir, env, APPROVE).code == 10
    assert resume(run_dir, env, APPROVE).code == 0
    return run_dir, normalized_state(run_dir)


def test_baseline_is_complete_and_deterministic(mod, baseline):
    root, prd, fake = mod
    run_dir, (state, hashes) = baseline
    assert state["status"] == "complete" and (run_dir / "scaffold").is_dir()
    again = root / "baseline2"
    env = fake.env()
    start(prd, again, env)
    resume(again, env, APPROVE)
    resume(again, env, APPROVE)
    assert normalized_state(again) == (state, hashes)


def test_scenario_1_resume_in_a_new_process_after_the_gate_1_pause(mod, baseline):
    root, prd, fake = mod
    run_dir = root / "s1"
    env = fake.env()
    first = start(prd, run_dir, env)
    assert first.code == 10 and first.json["gate"] == "requirements"  # exited, nothing killed
    assert not (run_dir / "design.md").exists()
    assert resume(run_dir, env, APPROVE).code == 10
    assert resume(run_dir, env, APPROVE).code == 0
    assert normalized_state(run_dir) == baseline[1]


def test_scenario_2_resume_in_a_new_process_after_the_gate_2_pause(mod, baseline):
    root, prd, fake = mod
    run_dir = root / "s2"
    env = fake.env()
    start(prd, run_dir, env)
    paused = resume(run_dir, env, APPROVE)
    assert paused.code == 10 and paused.json["gate"] == "design"
    assert not (run_dir / "scaffold").exists()
    done = resume(run_dir, env, APPROVE)
    assert done.code == 0
    assert normalized_state(run_dir) == baseline[1]


def test_scenario_4_completed_nodes_do_not_rerun_but_the_interrupted_gate_does(mod):
    root, prd, fake = mod
    run_dir = root / "s4"
    env = fake.env()
    start(prd, run_dir, env)
    resume(run_dir, env, APPROVE)
    assert len(events(run_dir, "graph.draft_requirements.start")) == 1
    assert len(events(run_dir, "graph.requirements_gate.start")) == 2  # re-run from line 1
    assert len(events(run_dir, "graph.intake_prd.start")) == 1
    assert len(events(run_dir, "graph.draft_design.start")) == 1
    assert len(events(run_dir, "graph.requirements_gate.decision")) == 1


def _wait_for(path, what):
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _spawn(args, env):
    return subprocess.Popen(
        cli_cmd(args),
        cwd=ROOT,
        env=cli_env(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )


def _kill_group(proc):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.communicate(timeout=20)


def test_scenario_3_kill_inside_the_render_then_resume_without_a_decision(mod, baseline):
    root, prd, fake = mod
    run_dir = root / "s3"
    env = fake.env()
    start(prd, run_dir, env)
    resume(run_dir, env, APPROVE)  # to gate 2
    fake.pids.unlink(missing_ok=True)
    proc = _spawn(
        [
            "resume",
            "--run-dir",
            str(run_dir),
            "--dry-run",
            "--decision",
            json.dumps(answer(run_dir, APPROVE)),
        ],
        fake.env("sleep"),  # the fake copier blocks inside the render
    )
    copier_pids = []
    try:
        _wait_for(fake.pids, "the blocked fake copier")
        copier_pids = json.loads(fake.pids.read_text())
        _kill_group(proc)  # the copier runs in its own session, so it is killed by pid below
    finally:
        for pid in copier_pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    assert (run_dir / "scaffold.tmp").is_dir() and not (run_dir / "scaffold").exists()
    assert len(events(run_dir, "graph.render_scaffold.start")) == 1
    done = resume(run_dir, env)  # no decision: a run killed mid-node continues
    assert done.code == 0, done.err
    assert not (run_dir / "scaffold.tmp").exists() and (run_dir / "scaffold").is_dir()
    assert len(events(run_dir, "graph.render_scaffold.start")) == 2
    assert normalized_state(run_dir) == baseline[1]
    tree = scaffold_tree(run_dir)
    assert tree and tree == scaffold_tree(baseline[0])
    assert not any(name.endswith("partial.txt") for name in tree)


def test_scenario_5_kill_inside_draft_design_then_resume_equals_the_baseline(mod, baseline):
    root, prd, fake = mod
    run_dir = root / "s5"
    block, started = root / "block-design", root / "design-started"
    env = fake.env(BLOCK_DESIGN_IF=str(block), BLOCK_DESIGN_STARTED=str(started))
    cmd = [sys.executable, str(DRIVER)]
    started.unlink(missing_ok=True)
    block.write_text("blocked")

    def driver(args):
        proc = subprocess.Popen(
            [*cmd, *args],
            cwd=ROOT,
            env=cli_env(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        return proc

    first = driver(["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID])
    out, _err = first.communicate(timeout=60)
    assert first.returncode == 10 and not started.exists()  # gate 1: draft_design not reached

    proc = driver(
        [
            "resume",
            "--run-dir",
            str(run_dir),
            "--dry-run",
            "--decision",
            json.dumps(answer(run_dir, APPROVE)),
        ]
    )
    try:
        _wait_for(started, "draft_design to start blocking")
    finally:
        _kill_group(proc)  # killed inside the node
    assert len(events(run_dir, "graph.draft_design.start")) == 1
    assert events(run_dir, "graph.draft_design.done") == []
    assert not (run_dir / "design.md").exists()

    block.unlink()  # the node can now finish; no decision: the run was killed mid-node
    second = driver(["resume", "--run-dir", str(run_dir), "--dry-run"])
    out, err = second.communicate(timeout=60)
    assert second.returncode == 10, err
    assert json.loads(out)["gate"] == "design"
    assert len(events(run_dir, "graph.draft_design.start")) == 2  # same revision, twice
    assert [e["revision"] for e in events(run_dir, "graph.draft_design.done")] == [0]

    assert resume(run_dir, fake.env(), APPROVE).code == 0
    assert normalized_state(run_dir) == baseline[1]
