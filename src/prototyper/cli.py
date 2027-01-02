"""Command line: ``run`` a PRD to the first gate, ``resume`` a run from its SQLite checkpoint.

Exit codes (A4): 0 complete, 10 paused at a gate, 3 render_failed, 4 abandoned_at_gate or
aborted, 1 error, 2 the live guard refused. Stdout carries one JSON object (the gate payload
or the final summary); the price estimate and the not-run lines go to stderr.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import sqlite3
import sys
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.types import Command
from pydantic import ValidationError

from prototyper.answers import load_choices
from prototyper.graph import (
    CHECKPOINT_FILE,
    build_graph,
    open_checkpointer,
    run_config,
    run_ids,
    spent_from_checkpoint,
)
from prototyper.meter import Meter, estimate_run_cost
from prototyper.nodes import NodeContext
from prototyper.ports import (
    GuardedPort,
    LiveCallBlocked,
    LiveCallFailed,
    LivePortRefused,
    ModelPort,
    SpendCeilingExceeded,
    live_enabled,
)
from prototyper.reconcile import ReconcileRefused, reconcile
from prototyper.routing import (
    DEFAULT_MODEL,
    NODES,
    PROVIDERS,
    Routing,
    RoutingError,
    live_port,
    resolve,
)
from prototyper.runfs import RunDir, default_run_dir, make_run_id, make_slug
from prototyper.schemas import GateDecision
from prototyper.scripted import ScriptedModelPort, default_script
from prototyper.sections import repo_root
from prototyper.trace import human_inputs

EXIT_COMPLETE, EXIT_ERROR, EXIT_LIVE_GUARD, EXIT_RENDER_FAILED, EXIT_ABANDONED = 0, 1, 2, 3, 4
EXIT_PAUSED = 10
ESTIMATE_MODEL = DEFAULT_MODEL  # the model a run uses when nothing routes it elsewhere
DEFAULT_CEILING_USD = 5.0
LIVE_CEILING_USD = 1.0  # issue #60: the approved cap on the first paid runs
LIVE_REQUIRED = "live calls require PROTOTYPER_LIVE=1"
LOCK_FILE = "run.lock"
STATUS_EXIT = {
    "complete": EXIT_COMPLETE,
    "render_failed": EXIT_RENDER_FAILED,
    "abandoned_at_gate": EXIT_ABANDONED,
    "aborted": EXIT_ABANDONED,
}


class CliError(Exception):
    """A failure reported on stderr with exit 1."""


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _out(obj: Any) -> None:
    print(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str))


def _build_port(
    dry_run: bool,
    meter: Meter,
    script: Mapping[str, Any] | None,
    env: Mapping[str, str],
    routing: Routing | None = None,
) -> ModelPort:
    """The guarded port. Dry run: scripted, never paid. Otherwise the live port, which is
    only built when PROTOTYPER_LIVE=1 is in `env`: no caller gets a paid port without it.
    It calls the models `routing` names (the ones the estimate was priced for), each through
    its own provider's port, and reads each key from `env` per call."""
    if dry_run:
        scripted = ScriptedModelPort({**default_script(), **(script or {})})
        return GuardedPort(scripted, live=False, meter=meter)
    if not live_enabled(env, dry_run):
        raise LiveCallBlocked(LIVE_REQUIRED)
    return GuardedPort(live_port(env, routing or Routing()), live=True, meter=meter)


def _estimate_line(routing: Routing | None = None) -> str:
    """With routes, the whole run is priced on the dearest model in play: an upper bound."""
    routing = routing or Routing()
    models = routing.models()
    nominal = max(estimate_run_cost(m, True) for m in models)
    worst = max(estimate_run_cost(m, False) for m in models)
    on = models[0] if len(models) == 1 else f"{', '.join(models)} (priced on the dearest)"
    return (
        f"estimate for one full run on {on} (prices as of {routing.prices_read()}): "
        f"nominal {nominal:.2f} USD, worst case {worst:.2f} USD"
    )


def _routing(args: argparse.Namespace, env: Mapping[str, str]) -> Routing:
    try:
        return resolve(
            env,
            model=getattr(args, "model", None),
            routes=getattr(args, "route", None) or (),
            key_envs=getattr(args, "key_env", None) or (),
        )
    except RoutingError as err:
        raise CliError(f"{err}; nothing was changed") from None


def _effective_ceiling(args: argparse.Namespace, env: Mapping[str, str]) -> float:
    """The ceiling this run or resume uses. Unset: 1 USD live, 5 USD otherwise. An explicit
    value is honoured as given (0 included); one above the live cap is refused, not clamped.
    `resume` stores no ceiling, so it re-resolves here exactly as `run` does."""
    given = getattr(args, "ceiling_usd", None)
    live = live_enabled(env, args.dry_run)
    if given is None:
        return LIVE_CEILING_USD if live else DEFAULT_CEILING_USD
    if live and given > LIVE_CEILING_USD:
        raise LiveCallBlocked(
            f"--ceiling-usd {given:g} is above the live cap of {LIVE_CEILING_USD:g} USD; "
            "nothing was changed"
        )
    return given


def _pending(snap: Any) -> dict[str, Any] | None:
    for task in snap.tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def _summary(values: Mapping[str, Any], run_dir: Path, dry_run: bool) -> dict[str, Any]:
    quality = "not_run (reason: dry run)" if dry_run else "not_run"
    return {
        "status": values.get("status"),
        "run_id": values.get("run_id"),
        "run_dir": str(run_dir),
        "track": values.get("track"),
        "loop_end_reason": values.get("loop_end_reason"),
        "requirements_path": values.get("requirements_path"),
        "design_path": values.get("design_path"),
        "gap_report_path": values.get("gap_report_path"),
        "scaffold_path": values.get("scaffold_path"),
        "human_inputs": human_inputs(run_dir / "trace.jsonl"),
        "spent_usd": values.get("spent_usd", 0.0),
        "course_grounding": values.get("course_grounding", "not_run"),
        "quality_metrics": quality,
    }


def _report(graph: Any, config: dict[str, Any], run_dir: Path, dry_run: bool) -> int:
    snap = graph.get_state(config)
    payload = _pending(snap)
    if payload is not None:
        _out(payload)
        return EXIT_PAUSED
    values = dict(snap.values)
    status = values.get("status")
    _out(_summary(values, run_dir, dry_run))
    _err("course_grounding: not_run")
    _err("quality metrics: not_run (reason: dry run)" if dry_run else "quality metrics: not_run")
    if status in STATUS_EXIT:
        return STATUS_EXIT[status]
    raise CliError(f"run ended without a status (state: {sorted(values)})")


def _make_ctx(
    env: Mapping[str, str], meter: Meter, port: ModelPort, routing: Routing | None = None
) -> NodeContext:
    root = repo_root()
    return NodeContext(
        repo_root=root,
        port=port,
        meter=meter,
        choices=load_choices(root),
        env=dict(env),
        estimate_models=(routing or Routing()).models(),
    )


def _guard(args: argparse.Namespace, env: Mapping[str, str]) -> int | None:
    if not args.dry_run and not live_enabled(env, args.dry_run):
        _err(LIVE_REQUIRED)
        return EXIT_LIVE_GUARD
    return None


def _guarded_invoke(ctx: NodeContext, fn: Any) -> Any:
    try:
        return fn()
    finally:
        if ctx.tracer is not None:
            ctx.tracer.close()


@contextlib.contextmanager
def _exclusive(run_dir: Path) -> Iterator[None]:
    """Hold the run directory for one process, and refuse before any state is touched when
    that cannot be done: the directory is not writable, or another process holds it.

    The lock is an ``flock`` on ``run.lock``. The file stays behind; the lock itself ends
    with the process, so a killed run never blocks the next one. Two processes on one run
    would each replay the pending node and each pay for it.
    """
    if not os.access(run_dir, os.W_OK | os.X_OK):
        raise CliError(f"run directory {run_dir} is not writable; nothing was changed")
    path = RunDir(run_dir).path(LOCK_FILE)
    try:
        fh = open(path, "a")  # noqa: SIM115 - held for the whole command
    except OSError as err:
        raise CliError(f"cannot open {path}: {err.strerror}; nothing was changed") from err
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CliError(
                f"another process is running {run_dir} (it holds {LOCK_FILE}); nothing was changed"
            ) from None
        except OSError as err:  # a lock that cannot be taken is not a lock that is free
            raise CliError(f"cannot lock {path}: {err.strerror}; nothing was changed") from err
        try:
            yield
        except sqlite3.Error as err:
            raise CliError(
                f"checkpoint database {run_dir / CHECKPOINT_FILE}: {err}; "
                "the last checkpoint written stands"
            ) from err
    finally:
        fh.close()


def cmd_run(args: argparse.Namespace, env: Mapping[str, str], script: Any) -> int:
    args.ceiling_usd = _effective_ceiling(args, env)  # before anything is read or created
    args.routing = _routing(args, env)
    prd = Path(args.prd).expanduser()
    try:
        data = prd.read_bytes()
    except OSError as err:
        raise CliError(f"cannot read PRD {args.prd}: {err}") from err
    sha = hashlib.sha256(data).hexdigest()
    run_id = args.run_id or make_run_id(datetime.now(UTC), sha)
    slug = make_slug(prd)
    run_dir = Path(args.run_dir) if args.run_dir else default_run_dir(repo_root(), slug, run_id)
    run_dir = run_dir.resolve()
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise CliError(f"cannot create run directory {run_dir}: {err.strerror}") from err
    with _exclusive(run_dir):
        if (run_dir / CHECKPOINT_FILE).exists():
            raise CliError(f"{run_dir} already holds a run; use `resume --run-dir`")
        return _run(args, env, script, prd, run_dir, run_id, slug)


def _run(
    args: argparse.Namespace,
    env: Mapping[str, str],
    script: Any,
    prd: Path,
    run_dir: Path,
    run_id: str,
    slug: str,
) -> int:
    meter = Meter(args.ceiling_usd, ledger=RunDir(run_dir).record_spend)
    port = _build_port(args.dry_run, meter, script, env, args.routing)
    ctx = _make_ctx(env, meter, port, args.routing)
    _err(_estimate_line(args.routing))
    config = run_config(run_id)
    initial = {
        "prd_path": str(prd.resolve()),
        "run_id": run_id,
        "slug": slug,
        "run_dir": str(run_dir),
    }
    with open_checkpointer(run_dir) as saver:
        graph = build_graph(ctx, saver)
        _guarded_invoke(ctx, lambda: graph.invoke(initial, config, durability=DURABILITY))
        return _report(graph, config, run_dir, args.dry_run)


def _read_decision(args: argparse.Namespace) -> dict[str, Any] | None:
    if args.decision_file:
        try:
            raw = Path(args.decision_file).read_text(encoding="utf-8")
        except OSError as err:
            raise CliError(f"cannot read decision file: {err}") from err
    elif args.decision is not None:
        raw = args.decision
    else:
        return None
    try:
        value = json.loads(raw)
        if isinstance(value, dict) and value.get("token") is None:
            # Everything but the token is checked here. The missing token is refused in
            # `cmd_resume`, which knows the pending gate and can print the token to send.
            checked = GateDecision.model_validate({**value, "token": ""})
            return checked.model_dump(mode="json", exclude={"token"})
        return GateDecision.model_validate(value).model_dump(mode="json")  # A14
    except (ValueError, ValidationError) as err:
        raise CliError(f"invalid gate decision: {err}") from err


# Each step's checkpoint is committed before the next step starts. With LangGraph's default
# ("async") a SIGKILL in the step after a gate can land before that gate's checkpoint is
# written: the decision is lost and the artifact on disk is the killed process's redraft.
DURABILITY = "sync"


def _unsaved_step(snap: Any) -> bool:
    """A node's writes are stored but the checkpoint after it is not.

    The saver stores a node's writes and the next checkpoint separately. When the second
    write fails or the process dies between them, the snapshot has nothing in `next` and
    reads like a finished run, with the finished node still listed as a task.
    """
    return any(t.result is not None for t in snap.tasks)


def cmd_resume(args: argparse.Namespace, env: Mapping[str, str], script: Any) -> int:
    args.ceiling_usd = _effective_ceiling(args, env)
    args.routing = _routing(args, env)
    run_dir = Path(args.run_dir).resolve()
    if not (run_dir / CHECKPOINT_FILE).is_file():
        raise CliError(f"no {CHECKPOINT_FILE} in {run_dir}")
    decision = _read_decision(args)  # validated before anything is opened or resumed
    with _exclusive(run_dir), open_checkpointer(run_dir) as saver:
        ids = run_ids(saver)
        if len(ids) != 1:
            raise CliError(f"expected one run in {run_dir}, found {len(ids)}")
        run_id = ids[0]
        rd = RunDir(run_dir)
        # A12: the ledger is written per charge, so it covers a node that died before its
        # delta reached the checkpoint; the checkpoint covers a run that predates the ledger.
        spent = max(rd.spend_total(), spent_from_checkpoint(saver, run_id))
        meter = Meter(args.ceiling_usd, spent=spent, ledger=rd.record_spend)
        port = _build_port(args.dry_run, meter, script, env, args.routing)
        ctx = _make_ctx(env, meter, port, args.routing)
        config = run_config(run_id)
        graph = build_graph(ctx, saver)
        snap = graph.get_state(config)
        pending = _pending(snap)
        if pending is not None:
            if decision is None:
                raise CliError("a gate is pending: pass --decision or --decision-file")
            expected, sent = pending.get("decision_token"), decision.get("token")
            if sent is None:
                raise CliError(
                    f'the decision has no token: add "token": {json.dumps(expected)} to answer '
                    "the pending gate; nothing was changed"
                )
            if sent != expected:
                raise CliError(
                    f"decision token {sent!r} is not for the pending gate (expected "
                    f"{expected!r}); nothing was changed"
                )
            _guarded_invoke(
                ctx, lambda: graph.invoke(Command(resume=decision), config, durability=DURABILITY)
            )
        elif snap.next or _unsaved_step(snap):
            if decision is not None:
                raise CliError(
                    "no gate is pending; the decision would be ignored (resume without one)"
                )
            # A run killed mid-node, or one whose node finished and whose checkpoint was not
            # written: the node's stored writes are applied, it is not run a second time.
            _guarded_invoke(ctx, lambda: graph.invoke(None, config, durability=DURABILITY))
        elif decision is not None:
            raise CliError("the run has finished; the decision would be ignored")
        return _report(graph, config, run_dir, args.dry_run)


def _ceiling_usd(text: str) -> float:
    """A finite, non-negative dollar amount. NaN compares false against every spend,
    so `--ceiling-usd nan` would never trip the meter; inf and negatives are refused
    for the same reason (no ceiling, or one already exceeded)."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite amount >= 0, got {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="prototyper", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--dry-run", action="store_true", help="scripted model, no paid call")
        sp.add_argument(
            "--ceiling-usd",
            type=_ceiling_usd,
            default=None,
            help=f"USD cap per run; unset: {LIVE_CEILING_USD:g} live, {DEFAULT_CEILING_USD:g} dry run",
        )
        sp.add_argument(
            "--model",
            help=f"model for every node (any priced model; default {DEFAULT_MODEL}, "
            "or PROTOTYPER_MODEL)",
        )
        sp.add_argument(
            "--route",
            action="append",
            metavar="NODE=MODEL",
            help=f"send one node to another model; repeatable (nodes: {', '.join(NODES)})",
        )
        sp.add_argument(
            "--key-env",
            action="append",
            metavar="PROVIDER=VARIABLE",
            help="NAME of the environment variable holding a provider's key, never the key "
            f"(providers: {', '.join(sorted(PROVIDERS))})",
        )

    run = sub.add_parser("run", help="start a run on a PRD and go to the first gate")
    run.add_argument("prd")
    run.add_argument("--run-dir")
    run.add_argument("--run-id")
    common(run)
    res = sub.add_parser("resume", help="continue a run from its checkpoint")
    res.add_argument("--run-dir", required=True)
    group = res.add_mutually_exclusive_group()
    group.add_argument("--decision", help="gate decision as JSON")
    group.add_argument("--decision-file")
    common(res)
    rec = sub.add_parser(
        "reconcile", help="compare a run's ledger and trace with the provider's usage export"
    )
    rec.add_argument("--run-dir", required=True)
    rec.add_argument("--provider-usage", required=True, help="JSON export, shape in reconcile.py")
    return p


def cmd_reconcile(args: argparse.Namespace) -> int:
    try:
        report, code = reconcile(Path(args.run_dir), Path(args.provider_usage))
    except ReconcileRefused as err:
        _err(f"error: reconcile refused: {err}")
        return EXIT_ERROR
    _out(report)
    if report["provider_above_ledger"]:
        _err(
            "provider usage is ABOVE the ledger: a billed call left no ledger line "
            "(timeout, malformed reply or a failed ledger write)"
        )
    if code == EXIT_ERROR:
        _err("error: ledger and provider differ by a cent or more")
    elif code != EXIT_COMPLETE:
        _err("price table unchecked: the provider file has no cost_usd; this is not a pass")
    return code


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    script: Mapping[str, Any] | None = None,
) -> int:
    """`script` overrides scripted responders per node; it only applies under --dry-run."""
    env = os.environ if env is None else env
    args = build_parser().parse_args(argv)
    if args.command == "reconcile":
        return cmd_reconcile(args)
    refused = _guard(args, env)
    if refused is not None:
        return refused
    try:
        handler = cmd_run if args.command == "run" else cmd_resume
        return handler(args, env, script)
    except CliError as err:
        _err(f"error: {err}")
    except LiveCallBlocked as err:
        _err(f"error: {err}")
        return EXIT_LIVE_GUARD
    except (LivePortRefused, LiveCallFailed, SpendCeilingExceeded) as err:
        _err(f"error: {err}")
    except Exception as err:  # noqa: BLE001 - the CLI's contract is an exit code, never a traceback
        _err(f"error: {type(err).__name__}: {err}")
    return EXIT_ERROR
