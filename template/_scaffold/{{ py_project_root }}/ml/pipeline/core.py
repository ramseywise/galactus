"""Types and small helpers for the partitioned pipeline runner.

Plain data and plain functions: no clock is read to pick a partition, nothing here
runs a model, and nothing is imported from `experiments/`. The partition is always an
argument, so a first run, a rerun and a backfill are the same code.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

SOURCES = ("source:frame", "source:reference")


class PartitionLockedError(RuntimeError):
    """Another run holds this partition. Exit code 4; see the README to clear a stale lock."""


class PartitionTooSmallError(ValueError):
    """The partition has fewer rows than the configured floor: a broken extract, not a result."""


@dataclass
class StepResult:
    status: str  # "ok" | "skipped"
    reason: str | None = None
    input_fingerprints: dict[str, str] = field(default_factory=dict)
    model_version: str | None = None

    def __post_init__(self) -> None:
        if self.status not in ("ok", "skipped"):
            raise ValueError(f"StepResult.status must be 'ok' or 'skipped', not {self.status!r}")


@dataclass
class RunContext:
    """Per-run state. `run_id` and `started_at` are per-run fields and stay out of the
    deterministic block of a lineage record."""

    out_dir: Path
    run_id: str
    started_at: str
    code_version: dict[str, Any]
    shared: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Step:
    name: str
    fn: Callable[[str, RunContext], StepResult]
    inputs: tuple[str, ...] = ()  # "source:frame" or an earlier step's output path
    outputs: tuple[str, ...] = ()  # paths relative to out_dir, "{partition}" substituted

    def resolved_outputs(self, partition: str) -> list[str]:
        return [o.format(partition=partition) for o in self.outputs]

    def resolved_inputs(self, partition: str) -> list[str]:
        return [i.format(partition=partition) for i in self.inputs]


def validate_partition(p: str) -> str:
    """ISO `YYYY-MM-DD` that round-trips, so `20261225`, `2026-2-5` and `../x` are refused."""
    try:
        ok = str(date.fromisoformat(p)) == p
    except (ValueError, TypeError):
        ok = False
    if not ok:
        raise ValueError(f"partition must be an ISO date YYYY-MM-DD, got {p!r}")
    return p


def validate_steps(
    steps: list[Step] | tuple[Step, ...], sources: tuple[str, ...] = SOURCES
) -> None:
    """Each declared input is a `source:*` name or an earlier step's output. Checked here,
    at construction, so a mis-ordered list fails before any partition is touched."""
    produced: set[str] = set()
    names: set[str] = set()
    basenames: dict[str, str] = {}
    for step in steps:
        if step.name in names:
            raise ValueError(f"duplicate step name {step.name!r}")
        names.add(step.name)
        for declared in step.inputs:
            if declared.startswith("source:"):
                if declared not in sources:
                    raise ValueError(f"step {step.name!r}: unknown source {declared!r}")
            elif declared not in produced:
                raise ValueError(
                    f"step {step.name!r}: input {declared!r} is not produced by an earlier step"
                )
        for out in step.outputs:
            base = Path(out).name
            if base in basenames:
                raise ValueError(
                    f"steps {basenames[base]!r} and {step.name!r} both write a file named "
                    f"{base!r}; history keeps outputs by file name, so names must differ"
                )
            basenames[base] = step.name
            produced.add(out)


def atomic_write(path: Path, text: str) -> None:
    """Write whole or not at all: a temp file beside the target, then `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    return done.stdout if done.returncode == 0 else None


def git_sha(cwd: Path | str) -> str | None:
    out = _git(["rev-parse", "HEAD"], Path(cwd))
    return out.strip() if out else None


def tree_sha256(root: Path | str) -> str:
    """sha256 over the sorted relative paths and bytes of every `*.py` under `root`."""
    base = Path(root)
    digest = hashlib.sha256()
    for path in sorted(base.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        digest.update(path.relative_to(base).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def code_version(root: Path | str | None = None) -> dict[str, Any]:
    """`{"git_sha", "dirty", "tree_sha256"}`. The git fields are `None` outside a checkout;
    `tree_sha256` (the `ml/` source itself) is never null, so the identity always exists."""
    base = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    sha = git_sha(base)
    status = _git(["status", "--porcelain", "--", str(base)], base) if sha else None
    return {
        "git_sha": sha,
        "dirty": None if status is None else bool(status.strip()),
        "tree_sha256": tree_sha256(base),
    }
