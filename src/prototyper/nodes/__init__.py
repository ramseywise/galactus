"""Graph nodes. Every node is ``node(state, ctx) -> dict`` and returns only the keys
``state.WRITERS`` allows for it. Node bodies hold no side effects beyond ``RunDir`` writes and
trace events; the scaffold render is a tool call into ``render.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prototyper.calls import wrapper_system
from prototyper.meter import Meter
from prototyper.ports import ModelPort
from prototyper.router import LoadedContext
from prototyper.runfs import RunDir
from prototyper.trace import Tracer


class NodeFailed(RuntimeError):
    """A node could not produce an output that passes its deterministic check."""


@dataclass
class NodeContext:
    """What a node may touch. ``run`` and ``tracer`` are bound from ``state["run_dir"]`` so a
    graph rebuilt in a new process (a resume) picks the same run directory up again."""

    repo_root: Path
    port: ModelPort
    meter: Meter
    choices: dict[str, list[str]]
    env: Mapping[str, str] = field(default_factory=dict)
    # models the run routes to; the gate prices what is left on the dearest of them
    estimate_models: tuple[str, ...] = ("claude-sonnet-5-5",)
    run: RunDir | None = None
    tracer: Tracer | None = None

    def bind(self, state: Mapping[str, Any]) -> None:
        root = state.get("run_dir")
        if not root:
            if self.run is None or self.tracer is None:
                raise NodeFailed("state has no run_dir: intake_prd has not run")
            return
        resolved = Path(root).resolve()
        if self.run is None or self.run.root != resolved:
            self.run = RunDir(resolved)
        if self.tracer is None or self.tracer.path.parent != resolved:
            if self.tracer is not None:
                self.tracer.close()
            self.tracer = Tracer(resolved)

    def require(self) -> tuple[RunDir, Tracer]:
        if self.run is None or self.tracer is None:
            raise NodeFailed("run directory is not bound")
        return self.run, self.tracer


def build_system(
    node: str, track: str, loaded: LoadedContext, *, ml_component: bool = False
) -> str:
    """Per-node wrapper first, then every loaded section under a source header."""
    parts = [wrapper_system(node, track, ml_component=ml_component)]
    for s in loaded.sections:
        where = f"{s.file} :: {s.heading}" if s.heading else s.file
        parts.append(f"<<<{where}>>>\n{s.text}")
    return "\n\n".join(parts)


def trace_context(tracer: Tracer, node: str, loaded: LoadedContext) -> None:
    tracer.event(
        "context.loaded",
        node=node,
        sections=[
            {"file": s.file, "heading": s.heading, "sha256": s.sha256, "est_tokens": s.est_tokens}
            for s in loaded.sections
        ],
        est_tokens=loaded.est_tokens,
        sha256=loaded.sha256,
    )


def typed_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False)


def read_prd(state: Mapping[str, Any]) -> str:
    """The PRD as intake validated it: the run-dir snapshot, verified against the hash intake
    recorded. The original file is never re-read, so an edit after intake changes nothing."""
    rel, run_dir, expected = (state.get(k) for k in ("prd_snapshot", "run_dir", "prd_sha256"))
    if not (rel and run_dir and expected):
        raise NodeFailed("state has no prd_snapshot / run_dir / prd_sha256: intake_prd has not run")
    path = RunDir(run_dir).path(rel)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise NodeFailed(f"PRD snapshot is missing: {path}") from None
    if hashlib.sha256(data).hexdigest() != expected:
        raise NodeFailed(f"PRD snapshot does not match the sha256 recorded at intake: {path}")
    return data.decode("utf-8")  # intake proved it decodes


def draft_at_the_gate(run: RunDir, rel: str, rev_rel: str) -> str:
    """The draft a redraft starts from. Normally that is `rel`. If `rev_rel` already exists,
    this node ran once from the same state and was killed before its checkpoint: `rel` is
    then that attempt's output, and the draft the gate showed is the copy in `rev_rel`."""
    kept = run.path(rev_rel)
    return (kept if kept.exists() else run.path(rel)).read_text(encoding="utf-8")


def write_with_rev(run: RunDir, rel: str, rev_rel: str, text: str, *, revising: bool) -> None:
    """Temp-then-rename write; the replaced draft is copied to `rev_rel` only if that file
    does not already exist, so a replay after a kill cannot overwrite the original (A9)."""
    target = run.path(rel)
    if revising and target.exists() and not run.path(rev_rel).exists():
        run.write_text(rev_rel, target.read_text(encoding="utf-8"))
    run.write_text(rel, text)
