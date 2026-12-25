"""Sparse and dense reward for a tool-calling episode, both computed in code, gated by success.

``sparse_reward`` is the terminal check: 1.0 when the caller's code check says the episode reached
the goal, else 0.0. ``dense_reward`` scores one step from signals read off the record. The two are
combined by ``episode_return`` with a gate: a failed episode returns exactly 0.0 whatever its steps
did, and a successful one returns ``1.0`` plus the summed step reward clamped to
``[-DENSE_CAP, +DENSE_CAP]``. So every success outranks every failure, and:

- doing nothing is not optimal (no success, no reward; penalties cannot make quitting look good),
- farming the dense signal does not pay (a required read earns credit once; repeats are penalised;
  and the cap bounds the whole dense part),
- many valid reads with the wrong end state earn nothing.

The weights are stipulated here, not fitted to data. A reward model or a judge is not used: the
success check is code the caller supplies.

Stdlib only; no import from the rest of the eval tree.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .env import StepRecord
from .trajectory import ExpectedCall, ToolCall, grade_trajectory

# Stipulated weights (not fitted).
REQUIRED_READ = 0.1
REPEATED = -0.1
INVALID_ARGS = -0.2
FORBIDDEN = -0.5
DENSE_CAP = 0.5


@dataclass(frozen=True)
class StepSignals:
    required_read: bool = False  # first valid call of a read the goal requires
    valid_call: bool = True
    repeated: bool = False  # the same tool with the same arguments as an earlier step
    invalid_args: bool = False
    forbidden: bool = False


def sparse_reward(success: bool) -> float:
    """1.0 when the code check passed, else 0.0."""
    return 1.0 if success else 0.0


def dense_reward(signals: StepSignals) -> float:
    """One step's reward. Forbidden outranks invalid outranks repeated; otherwise a credit or 0."""
    if signals.forbidden:
        return FORBIDDEN
    if signals.invalid_args:
        return INVALID_ARGS
    if signals.repeated:
        return REPEATED
    if signals.required_read:
        return REQUIRED_READ
    return 0.0


def episode_return(success: bool, per_step: Sequence[float]) -> float:
    """0.0 on failure; on success ``1.0`` plus the dense total clamped to the cap."""
    if not success:
        return 0.0
    dense = max(-DENSE_CAP, min(DENSE_CAP, sum(per_step)))
    return 1.0 + dense


def _key(step: StepRecord) -> tuple[str, str | None]:
    args = None if step.args is None else json.dumps(step.args, sort_keys=True, default=str)
    return step.tool, args


def signals_from_steps(
    steps: Sequence[StepRecord], required_reads: Iterable[str]
) -> list[StepSignals]:
    """Signals per step. Required-read credit goes to the first valid call of each required tool.

    Which required reads were made is decided with ``grade_trajectory(..., "any_order")`` over the
    valid calls; the credit is then given to the first valid occurrence of each matched name, so a
    read repeated 50 times is credited once.
    """
    required = tuple(dict.fromkeys(required_reads))
    credited: set[str] = set()
    if required:
        observed = [
            ToolCall(s.tool, s.args) for s in steps if s.valid is not False and not s.forbidden
        ]
        grade = grade_trajectory([ExpectedCall(n) for n in required], observed, "any_order")
        credited = set(grade.matched)
    seen: set[tuple[str, str | None]] = set()
    out: list[StepSignals] = []
    for s in steps:
        key = _key(s)
        repeated = key in seen
        seen.add(key)
        ok = s.valid is not False and not s.forbidden
        first_credit = ok and s.tool in credited
        if first_credit:
            credited.discard(s.tool)
        out.append(
            StepSignals(
                required_read=first_credit and not repeated,
                valid_call=ok,
                repeated=repeated and ok,
                invalid_args=s.error == "invalid_args",
                forbidden=s.forbidden,
            )
        )
    return out
