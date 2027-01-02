"""Run a repo's declared gates and type the result from the exit status.

A gate is a command the repo declares under `[tool.review.gates.<name>]` in its
`pyproject.toml`. Code runs it and reads its exit status; no model reads its
output, which is discarded. Every way of not knowing is a result, never a raise
and never an empty list: a check that cannot run must not read as a pass
(CLAUDE.md contract 6).
"""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import subprocess
import tomllib
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

DEFAULT_TIMEOUT_S = 600
DEFAULT_BASES = ("origin/main", "main")
DECLARATION_GATE = "gate-declaration"

_GIT_TIMEOUT_S = 60


class GateState(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_RUN = "not_run"
    UNAVAILABLE = "unavailable"


class GateSpec(BaseModel):
    """One declared gate."""

    name: str
    command: str
    required: bool
    timeout_s: int = DEFAULT_TIMEOUT_S


class GateResult(BaseModel):
    """What happened to one gate."""

    name: str
    state: GateState
    required: bool
    command: str | None = None
    exit_code: int | None = None
    reason: str | None = None


def _unavailable(name: str, reason: str, command: str | None = None) -> GateResult:
    return GateResult(
        name=name, state=GateState.UNAVAILABLE, required=True, command=command, reason=reason
    )


def _git(repo_root: str | Path, *args: str) -> str | None:
    """Stdout of a git command, or None when it could not be answered."""
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout


def _tree_status(repo_root: str | Path) -> str | None:
    # `--untracked-files=all`: the default collapses an untracked directory to one
    # line, so a file a gate adds inside it would not show.
    return _git(repo_root, "status", "--porcelain", "--untracked-files=all")


def _gate_table(toml_text: str) -> object:
    """The `tool.review.gates` value, or None when there is none. Raises on bad TOML."""
    node: object = tomllib.loads(toml_text)
    for key in ("tool", "review", "gates"):
        if not isinstance(node, dict):
            raise ValueError(f"the table above {key!r} is not a table")
        if key not in node:
            return None
        node = node[key]
    return node


def _parse_specs(table: object) -> list[GateSpec]:
    """Specs from the gate table. Raises `ValueError` on anything not exactly valid."""
    if not isinstance(table, dict):
        raise ValueError("tool.review.gates is not a table")
    specs = []
    for name, entry in table.items():
        if not isinstance(entry, dict):
            raise ValueError(f"gate {name!r} is not a table")
        unknown = sorted(set(entry) - {"command", "required", "timeout_s"})
        if unknown:
            raise ValueError(f"gate {name!r} has unknown keys {unknown}")
        command = entry.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"gate {name!r} needs a non-empty string 'command'")
        required = entry.get("required")
        if not isinstance(required, bool):
            raise ValueError(f"gate {name!r} needs a boolean 'required'")
        timeout_s = entry.get("timeout_s", DEFAULT_TIMEOUT_S)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise ValueError(f"gate {name!r} needs a positive integer 'timeout_s'")
        specs.append(GateSpec(name=name, command=command, required=required, timeout_s=timeout_s))
    return specs


def _base_difference(repo_root: str | Path, table: object, base: str | None) -> str | None:
    """Why the declaration cannot be trusted against the base branch, or None.

    The base is the merge base, so a branch cannot loosen or remove its own
    gates and still be approved by code.
    """
    sha = None
    for ref in (base,) if base else DEFAULT_BASES:
        # `--` is not accepted by merge-base; a leading dash would read as a flag.
        if ref.startswith("-"):
            continue
        out = _git(repo_root, "merge-base", "HEAD", ref)
        if out and out.strip():
            sha = out.strip()
            break
    if sha is None:
        tried = base or " or ".join(DEFAULT_BASES)
        return f"base cannot be read: no merge base with {tried}"

    listed = _git(repo_root, "ls-tree", sha, "--", "pyproject.toml")
    if listed is None:
        return f"base cannot be read at {sha[:12]}"
    base_table = None
    if listed.strip():
        text = _git(repo_root, "show", f"{sha}:./pyproject.toml")
        if text is None:
            return f"base cannot be read at {sha[:12]}"
        try:
            base_table = _gate_table(text)
        except ValueError as e:
            return f"base cannot be read at {sha[:12]}: {e}"
    if base_table != table:
        return f"declaration differs from base {sha[:12]}"
    return None


def load_gates(
    repo_root: str | Path = ".", base: str | None = None
) -> tuple[list[GateSpec], list[GateResult]]:
    """The gates to run, and the rows already decided without running anything.

    Never raises, and the two lists are never both empty.
    """
    path = Path(repo_root) / "pyproject.toml"
    try:
        table = _gate_table(path.read_text(encoding="utf-8")) if path.exists() else None
        specs = [] if table is None else _parse_specs(table)
    except (OSError, ValueError) as e:  # TOMLDecodeError and UnicodeError are ValueErrors
        return [], [_unavailable(DECLARATION_GATE, f"declaration is not valid: {e}")]

    rows = []
    if not specs:
        rows.append(_unavailable("tests", "no gates declared"))
    difference = _base_difference(repo_root, table, base)
    if difference:
        rows.append(_unavailable(DECLARATION_GATE, difference))
    return specs, rows


def _execute(spec: GateSpec, repo_root: str | Path) -> tuple[GateState, int | None, str | None]:
    try:
        argv = shlex.split(spec.command)
        # Its own session, so a timeout can kill everything the command started.
        process = subprocess.Popen(
            argv,
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (OSError, ValueError, IndexError) as e:
        return GateState.UNAVAILABLE, None, f"cannot start the command: {e}"

    try:
        code = process.wait(timeout=spec.timeout_s)
    except subprocess.TimeoutExpired:
        return GateState.NOT_RUN, None, "timeout"
    finally:
        # Also reached on an interrupt: no gate outlives the run that started it.
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    if code == 0:
        return GateState.PASSED, code, None
    return GateState.FAILED, code, None


def _run_gate(spec: GateSpec, repo_root: str | Path) -> GateResult:
    fields = {"name": spec.name, "required": spec.required, "command": spec.command}
    unreadable = "cannot read the working tree"
    before = _tree_status(repo_root)
    if before is None:
        return GateResult(state=GateState.UNAVAILABLE, reason=unreadable, **fields)
    state, code, reason = _execute(spec, repo_root)
    after = _tree_status(repo_root)
    if after is None:
        state, reason = GateState.UNAVAILABLE, unreadable
    elif after != before:
        state, reason = GateState.UNAVAILABLE, "changed the working tree"
    return GateResult(state=state, exit_code=code, reason=reason, **fields)


def run_gates(specs: list[GateSpec], repo_root: str | Path = ".") -> list[GateResult]:
    """Run each gate in declaration order. A failure does not stop the next one."""
    return [_run_gate(spec, repo_root) for spec in specs]


def collect_gates(repo_root: str | Path = ".", base: str | None = None) -> list[GateResult]:
    """Load the declaration and run it: one result per gate, plus any declaration row."""
    specs, rows = load_gates(repo_root, base)
    return run_gates(specs, repo_root) + rows
