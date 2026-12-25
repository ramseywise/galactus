"""Trajectory grader: did the agent make the tool calls the case expects, in the expected order?

The graders elsewhere in this tree score the answer and retrieval. This one scores the run's tool
calls (the trajectory), which can be wrong while the final answer reads fine.

Three match modes (``MatchMode``):

- ``exact``: the observed calls equal the expected calls, same length, same order.
- ``in_order`` (default): every expected call appears in the observed calls in that order, extra
  calls between them are allowed and reported as ``unexpected``.
- ``any_order``: every expected call is matched to a distinct observed call, order ignored. The
  assignment is searched (bipartite matching), not taken greedily, so a valid assignment is found
  whenever one exists.

Arguments are compared only where the expected call names them: each named key must be present in
the observed call's args and equal. A named key the observation does not carry fails the match
(it cannot be verified, so it is not a pass). Unnamed arguments are ignored.

``forbidden`` is a set of tool names. A model-made call to any of them fails the grade in every
mode, whatever the rest of the trajectory looks like. A call with ``origin="node"`` (a step the
graph takes in code, not a call the model chose) is never counted as a forbidden call.

An ``in_order`` or ``any_order`` case with no expected call would pass vacuously, so it raises
``ValueError``; write "no tool calls expected" as ``exact`` with an empty list.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

MatchMode = Literal["exact", "in_order", "any_order"]
MODES: tuple[str, ...] = ("exact", "in_order", "any_order")


@dataclass(frozen=True)
class ToolCall:
    """One observed call. ``args`` is None when the trace does not carry arguments."""

    name: str
    args: Mapping[str, Any] | None = None
    origin: str = "model"  # "model": the model chose it; "node": the graph's own code did


@dataclass(frozen=True)
class ExpectedCall:
    """One expected call. Only the argument keys named here are compared."""

    name: str
    args: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class TrajectoryGrade:
    passed: bool
    mode: str
    matched: tuple[str, ...]  # expected call names that were matched, in expected order
    missing: tuple[str, ...]  # expected call names that were not matched
    unexpected: tuple[str, ...]  # observed call names not used by any match
    detail: str
    reason: str | None = None  # None on a pass; else forbidden_call, length, mismatch, missing
    forbidden: tuple[str, ...] = ()  # forbidden tool names the model called


def call_matches(expected: ExpectedCall, observed: ToolCall) -> bool:
    """Names equal, and every argument key the expected call names is present and equal."""
    if expected.name != observed.name:
        return False
    if not expected.args:
        return True
    if observed.args is None:
        return False
    for key, value in expected.args.items():
        if key not in observed.args or observed.args[key] != value:
            return False
    return True


def _assign_any_order(
    expected: Sequence[ExpectedCall], observed: Sequence[ToolCall]
) -> dict[int, int]:
    """Expected index -> observed index, a maximum matching (augmenting paths)."""
    owner: dict[int, int] = {}  # observed index -> expected index

    def try_assign(e: int, seen: set[int]) -> bool:
        for o, obs in enumerate(observed):
            if o in seen or not call_matches(expected[e], obs):
                continue
            seen.add(o)
            if o not in owner or try_assign(owner[o], seen):
                owner[o] = e
                return True
        return False

    for e in range(len(expected)):
        try_assign(e, set())
    return {e: o for o, e in owner.items()}


def grade_trajectory(
    expected: Sequence[ExpectedCall],
    observed: Sequence[ToolCall],
    mode: MatchMode = "in_order",
    *,
    forbidden: Iterable[str] = (),
) -> TrajectoryGrade:
    """Grade ``observed`` against ``expected`` under ``mode``; see the module docstring."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; use one of {MODES}")
    if not expected and mode != "exact":
        raise ValueError(
            f"mode {mode!r} with no expected call would pass vacuously; "
            "use mode='exact' with an empty list for 'no tool calls expected'"
        )
    names = tuple(c.name for c in observed)
    banned = frozenset(forbidden)
    hit = tuple(c.name for c in observed if c.origin == "model" and c.name in banned)

    used: set[int] = set()  # observed indices consumed by a match
    hit_exp: set[int] = set()  # expected indices that were matched
    reason: str | None = None
    detail = "ok"

    if mode == "exact":
        if len(expected) != len(observed):
            reason, detail = "length", f"expected {len(expected)} calls, observed {len(observed)}"
        for i, (e, o) in enumerate(zip(expected, observed, strict=False)):
            if call_matches(e, o):
                hit_exp.add(i)
                used.add(i)
            elif reason is None:
                reason, detail = "mismatch", f"call {i}: expected {e.name}, observed {o.name}"
    elif mode == "in_order":
        pos = 0
        for ei, e in enumerate(expected):
            while pos < len(observed) and not call_matches(e, observed[pos]):
                pos += 1
            if pos == len(observed):
                break
            hit_exp.add(ei)
            used.add(pos)
            pos += 1
    else:
        for ei, oi in _assign_any_order(expected, observed).items():
            hit_exp.add(ei)
            used.add(oi)

    matched = tuple(e.name for i, e in enumerate(expected) if i in hit_exp)
    missing = tuple(e.name for i, e in enumerate(expected) if i not in hit_exp)
    if mode != "exact" and missing:
        reason, detail = "missing", f"not matched: {', '.join(missing)}"

    unexpected = tuple(n for i, n in enumerate(names) if i not in used)

    if hit:
        reason, detail = "forbidden_call", f"forbidden tool called: {', '.join(hit)}"
    return TrajectoryGrade(
        passed=reason is None,
        mode=mode,
        matched=matched,
        missing=missing,
        unexpected=unexpected,
        detail=detail,
        reason=reason,
        forbidden=hit,
    )
