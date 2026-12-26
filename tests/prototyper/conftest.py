"""Shared fixtures. ``fake_copier`` stands in for the real CLI in every default test."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

FAKE_COPIER = f"""#!{sys.executable}
import json, os, subprocess, sys, time
argv = sys.argv[1:]
record = os.environ.get("FAKE_COPIER_RECORD")
if record:
    with open(record, "w") as fh:
        json.dump(argv, fh)
dest = argv[-1]
mode = os.environ.get("FAKE_COPIER_MODE", "ok")
if mode == "fail":
    sys.stderr.write("fake copier: boom\\n")
    sys.exit(1)
if mode == "sleep":
    os.makedirs(dest, exist_ok=True)  # a render that was under way when it was killed
    with open(os.path.join(dest, "partial.txt"), "w") as fh:
        fh.write("partial\\n")
    child = subprocess.Popen(["sleep", "60"])
    pids = os.environ.get("FAKE_COPIER_PIDS")
    if pids:
        with open(pids, "w") as fh:
            json.dump([os.getpid(), child.pid], fh)
    time.sleep(60)
    sys.exit(0)
os.makedirs(dest, exist_ok=True)
if mode == "empty":
    sys.exit(0)
for name in ("README.md", "pyproject.toml", "src/app.py"):
    path = os.path.join(dest, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("fake\\n")
"""


@pytest.fixture(autouse=True)
def _no_live_credentials(monkeypatch):
    """No test in this directory sees a real key or the live flag, whatever the shell holds."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("PROTOTYPER_LIVE", raising=False)


class FakeCopier:
    def __init__(self, root: Path):
        self.script = root / "fake_copier.py"
        self.script.write_text(FAKE_COPIER)
        self.script.chmod(self.script.stat().st_mode | stat.S_IXUSR)
        self.record = root / "fake_copier_argv.json"
        self.pids = root / "fake_copier_pids.json"

    def env(self, mode: str = "ok", **extra: str) -> dict[str, str]:
        return {
            "PROTOTYPER_COPIER_CMD": str(self.script),
            "FAKE_COPIER_MODE": mode,
            "FAKE_COPIER_RECORD": str(self.record),
            "FAKE_COPIER_PIDS": str(self.pids),
            **extra,
        }

    def argv(self) -> list[str]:
        return json.loads(self.record.read_text())

    def pids_alive(self) -> list[int]:
        # No file: the copier was killed before it started its child (interpreter start-up
        # can outlast a short timeout under parallel load), so there is nothing to outlive it.
        if not self.pids.exists():
            return []
        alive = []
        for pid in json.loads(self.pids.read_text()):
            for _ in range(40):  # an orphan is reaped by init a moment after the kill
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                alive.append(pid)
        return alive


@pytest.fixture
def fake_copier(tmp_path_factory) -> FakeCopier:
    return FakeCopier(tmp_path_factory.mktemp("fake_copier"))


# --- node fixtures -----------------------------------------------------------------------

from prototyper.answers import load_choices  # noqa: E402
from prototyper.meter import Meter  # noqa: E402
from prototyper.nodes import NodeContext  # noqa: E402
from prototyper.nodes.intake import intake_prd  # noqa: E402
from prototyper.scripted import ScriptedModelPort, default_script  # noqa: E402
from prototyper.sections import repo_root  # noqa: E402

PRD_AGENT = (
    "An assistant that answers questions from our uploaded policy documents for the support "
    "team, and cites the page it used. About fifty users, a few hundred questions a day."
)
PRD_ML = (
    "Train a classifier on tabular customer records to score churn risk, using a train/test "
    "split and reporting AUC against a baseline."
)


class Recorder:
    """Wrap a responder (or a list of replies) and keep every (system, user) it saw."""

    def __init__(self, reply):
        self.reply = reply
        self.seen: list[tuple[str, str]] = []

    def __call__(self, system: str, user: str) -> dict:
        self.seen.append((system, user))
        if isinstance(self.reply, list):
            return self.reply.pop(0)
        return self.reply(system, user)


@pytest.fixture
def make_ctx():
    def make(script=None, *, env=None, ceiling=10.0, port=None) -> NodeContext:
        merged = {**default_script(), **(script or {})}
        return NodeContext(
            repo_root=repo_root(),
            port=port or ScriptedModelPort(merged),
            meter=Meter(ceiling),
            choices=load_choices(repo_root()),
            env=env or {},
        )

    return make


@pytest.fixture
def started(tmp_path, make_ctx):
    """Run intake for a PRD text and return (state, ctx) with the run directory bound."""

    def go(prd_text: str = PRD_AGENT, script=None, *, env=None, **state_extra):
        prd = tmp_path / "prd" / "my-prd.md"
        prd.parent.mkdir(exist_ok=True)
        prd.write_text(prd_text, encoding="utf-8")
        ctx = make_ctx(script, env=env)
        state = {
            "prd_path": str(prd),
            "run_id": "run-1",
            "run_dir": str(tmp_path / "run"),
            "revision": None,
        }
        del state["revision"]
        state.update(intake_prd(state, ctx))
        state.update(state_extra)
        return state, ctx

    return go


@pytest.fixture
def drafted(started):
    """State after intake, a decided track and an approved requirements draft."""
    from prototyper.nodes.requirements import draft_requirements

    def go(prd_text=PRD_AGENT, script=None, *, track="agent", ml_hits=0, env=None, **extra):
        state, ctx = started(
            prd_text,
            script,
            env=env,
            track=track,
            track_signals={"ml_hits": ml_hits, "agent_hits": 0},
        )
        state.update(draft_requirements(state, ctx))
        state.update(extra)
        return state, ctx

    return go


def finding(
    reporter="intent", *, prefix="IN", impact="important", span=None, path="design.md", fid="001"
):
    """A reviewer finding that passes review.validate_finding."""
    return {
        "id": f"{prefix}-{fid}",
        "reporter": reporter,
        "category": "correctness",
        "evidence_state": "supported",
        "location": {"files": [{"path": path}]},
        "claim": {"title": "t", "observation": "o"},
        "severity": {"merge_impact": impact},
        "comment_type": "request_change" if impact == "blocker" else "suggestion",
        "quoted_span": span or "The system answers requests for its users",
    }
