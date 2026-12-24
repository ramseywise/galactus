"""In-process drivers for the compiled graph. Scripted model, fake copier, tmp run directory."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from langgraph.types import Command

from prototyper.answers import load_choices
from prototyper.graph import build_graph, open_checkpointer, run_config
from prototyper.meter import Meter
from prototyper.nodes import NodeContext
from prototyper.scripted import ScriptedModelPort, default_script
from prototyper.sections import repo_root

# No token: `drive` and `answer` add the pending gate's, as a caller reading the payload would.
APPROVE = {"decision": "approve"}
Decide = Callable[[dict[str, Any]], dict[str, Any]]


class Run:
    """The result of driving the graph until it ended or ran out of decisions."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.decisions: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {}
        self.run_dir: Path = Path()
        self.port: Any = None
        self.ctx: NodeContext | None = None
        self.paused: bool = False

    @property
    def status(self) -> str | None:
        return self.state.get("status")


def make_context(
    script=None, *, env=None, ceiling=10.0, port=None, spent=0.0, meter=None
) -> NodeContext:
    merged = {**default_script(), **(script or {})}
    return NodeContext(
        repo_root=repo_root(),
        port=port or ScriptedModelPort(merged),
        meter=meter or Meter(ceiling, spent=spent),
        choices=load_choices(repo_root()),
        env=env or {},
    )


def write_prd(tmp_path: Path, text: str, name: str = "my-prd.md") -> Path:
    prd = tmp_path / "prd" / name
    prd.parent.mkdir(parents=True, exist_ok=True)
    prd.write_text(text, encoding="utf-8")
    return prd


def drive(
    tmp_path: Path,
    prd_text: str,
    decisions: list[dict[str, Any]] | Decide,
    *,
    script=None,
    env=None,
    port=None,
    ceiling=10.0,
    meter=None,
    run_id="run-1",
    prd_name="my-prd.md",
) -> Run:
    """Start a run and answer each gate pause from `decisions` (a list, or a function of the
    payload). Stops when the graph ends or the list is exhausted (then `paused` is True)."""
    out = Run()
    prd = write_prd(tmp_path, prd_text, prd_name)
    out.run_dir = tmp_path / "run"
    out.run_dir.mkdir(exist_ok=True)
    out.ctx = make_context(script, env=env, ceiling=ceiling, port=port, meter=meter)
    queue = None if callable(decisions) else list(decisions)
    config = run_config(run_id)
    initial = {
        "prd_path": str(prd),
        "run_id": run_id,
        "run_dir": str(out.run_dir),
        "slug": "my-prd",
    }
    with open_checkpointer(out.run_dir) as saver:
        graph = build_graph(out.ctx, saver)
        result: Any = graph.invoke(initial, config)
        while "__interrupt__" in result:
            payload = result["__interrupt__"][0].value
            out.payloads.append(payload)
            if queue is None:
                decision = decisions(payload)  # type: ignore[operator]
            elif queue:
                decision = queue.pop(0)
            else:
                out.paused = True
                break
            if isinstance(decision, dict) and "token" not in decision:
                decision = {**decision, "token": payload["decision_token"]}
            out.decisions.append(decision)
            result = graph.invoke(Command(resume=decision), config)
        out.state = dict(graph.get_state(config).values)
    return out


def pending_token(run_dir: Path | str) -> str | None:
    """The `decision_token` of the gate a run directory is paused at, read from its
    checkpoint. None when there is no checkpoint or no gate is pending."""
    from prototyper.graph import CHECKPOINT_FILE, run_ids

    if not (Path(run_dir) / CHECKPOINT_FILE).is_file():
        return None
    with open_checkpointer(Path(run_dir)) as saver:
        ids = run_ids(saver)
        tup = saver.get_tuple(run_config(ids[0])) if ids else None
        for _task, channel, value in (tup.pending_writes or []) if tup else []:
            if channel == "__interrupt__":
                first = value[0] if isinstance(value, list | tuple) else value
                return first.value.get("decision_token")
    return None


def answer(run_dir: Path | str, decision: dict[str, Any]) -> dict[str, Any]:
    """`decision` with the pending gate's token, unless it already names one. With no gate
    pending it is returned as it came, so the CLI's own refusal is what the test sees."""
    if "token" in decision:
        return decision
    token = pending_token(run_dir)
    return decision if token is None else {**decision, "token": token}


def events(run_dir: Path | str, name: str | None = None) -> list[dict[str, Any]]:
    from prototyper.trace import read_events

    evs = read_events(Path(run_dir) / "trace.jsonl")
    return [e for e in evs if name is None or e["event"] == name]


# --- subprocess CLI ------------------------------------------------------------------------

import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from dataclasses import dataclass  # noqa: E402

ROOT = repo_root()
CLI_TIMEOUT = 60


@dataclass
class Cli:
    code: int
    out: str
    err: str

    @property
    def json(self) -> dict[str, Any]:
        return json.loads(self.out)


def cli_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    # Neither the live flag nor a key reaches a child: no test can make a paid call.
    env = {k: v for k, v in os.environ.items() if k not in ("PROTOTYPER_LIVE", "ANTHROPIC_API_KEY")}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT)])
    env.update(extra or {})
    return env


def cli_cmd(args: list[str]) -> list[str]:
    return [sys.executable, "-m", "prototyper", *args]


def run_cli(args: list[str], env: dict[str, str] | None = None, timeout=CLI_TIMEOUT) -> Cli:
    """`python -m prototyper ...` in its own session; a hung child is killed with its group."""
    import signal

    proc = subprocess.Popen(
        cli_cmd(args),
        cwd=ROOT,
        env=cli_env(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    return Cli(proc.returncode, out, err)
