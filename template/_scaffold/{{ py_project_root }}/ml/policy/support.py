"""Support check: which actions of a policy can be scored from a log, and which cannot.

An off-policy estimate is only defined where the logging policy tried the action. This
module fails closed: a context whose chosen action has no usable logged propensity makes
the whole result unsupported, with a reason. It never returns a number for it, and it
never reads "no data" as "zero" (contract 6, `app-boundaries.md`; abstaining is a
terminal state, contract 5).

Named, stipulated constants (not findings; change them in one place):

- `W_MAX`: the importance-weight clip level.
- `MIN_PROP = 1 / W_MAX`: a cell below it is unsupported, so at any clip level no
  supported weight is clipped (clipping cannot quietly bias a headline).
- `MIN_COUNT`: training rows a (context, action) cell needs before a policy may pick it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import pandas as pd

W_MAX: float = 20.0
MIN_PROP: float = 1.0 / W_MAX
MIN_COUNT: int = 30

# A policy that does not know what to do (unseen context, no supported cell) returns this
# instead of guessing. Actions are non-negative integers, so -1 cannot collide.
ABSTAIN: int = -1


class PropensityLeakError(ValueError):
    """The rows that fit the propensity table also appear in the evaluation rows."""


class PropensitySource(Protocol):
    """Anything that gives a logged propensity and a training count per (context, action)."""

    def lookup(
        self, frame: pd.DataFrame, actions: Sequence[Any] | None = None
    ) -> tuple[np.ndarray, np.ndarray]: ...

    def has_context(self, frame: pd.DataFrame) -> np.ndarray: ...


@dataclass(frozen=True)
class Support:
    ok: bool
    reason: str  # "" when ok, never empty when not ok
    n_unsupported: int


def _fail(reason: str, n: int = 0) -> Support:
    return Support(ok=False, reason=reason, n_unsupported=n)


def check_support(
    table: PropensitySource,
    frame: pd.DataFrame,
    policy_actions: Sequence[Any],
    min_prop: float = MIN_PROP,
    min_count: int = MIN_COUNT,
    context_cols: Sequence[str] = (),
) -> Support:
    """Check every evaluation context the policy acts on, not only rows where it matches the log.

    Unsupported (with a reason and the count of offending contexts) when any acting context
    has: an unseen context, no logged cell, a propensity that is NaN, not above 0, above 1,
    or below `min_prop`, or fewer than `min_count` training rows in its cell. An empty
    frame, NaN in the policy's actions or in `context_cols`, or a policy that abstains
    everywhere is also unsupported. Abstained contexts are excluded, not scored.
    """
    n = len(frame)
    if n == 0:
        return _fail("empty frame")
    actions = np.asarray(policy_actions, dtype=float)
    if len(actions) != n:
        return _fail(f"policy_actions has {len(actions)} entries for {n} contexts", n)
    nan_actions = int(np.isnan(actions).sum())
    if nan_actions:
        return _fail(f"{nan_actions} policy action(s) are NaN", nan_actions)
    if context_cols:
        nan_ctx = int(frame[list(context_cols)].isna().any(axis=1).sum())
        if nan_ctx:
            return _fail(f"{nan_ctx} context row(s) have NaN in {list(context_cols)}", nan_ctx)
    acting = actions != ABSTAIN
    if not acting.any():
        return _fail("the policy abstains on every context", n)

    sub = frame.loc[acting]
    sub_actions = actions[acting].astype(int)
    prop, count = table.lookup(sub, sub_actions)
    seen = np.asarray(table.has_context(sub), dtype=bool)
    nan_prop = np.isnan(prop)
    with np.errstate(invalid="ignore"):
        bad_range = ~nan_prop & ((prop <= 0) | (prop > 1.0 + 1e-9))
        low = ~nan_prop & ~bad_range & (prop < min_prop - 1e-12)
        thin = ~nan_prop & ~bad_range & (np.nan_to_num(count) < min_count)
    unseen = ~seen
    no_cell = seen & nan_prop
    bad = unseen | no_cell | bad_range | low | thin
    n_bad = int(bad.sum())
    if n_bad == 0:
        return Support(ok=True, reason="", n_unsupported=0)
    parts = []
    if unseen.any():
        parts.append(f"{int(unseen.sum())} unseen context(s)")
    if no_cell.any():
        parts.append(f"{int(no_cell.sum())} with no logged support for the chosen action")
    if bad_range.any():
        parts.append(f"{int(bad_range.sum())} with a propensity outside (0, 1]")
    if low.any():
        parts.append(f"{int(low.sum())} with propensity below {min_prop:.4g}")
    if thin.any():
        parts.append(f"{int(thin.sum())} in a cell with fewer than {min_count} training rows")
    return _fail(
        f"{n_bad} of {int(acting.sum())} acting contexts unsupported: " + "; ".join(parts), n_bad
    )


def assert_fit_disjoint(fit_ids: Sequence[Any], eval_ids: Sequence[Any]) -> None:
    """Raise `PropensityLeakError` if any row id is in both the fit rows and the eval rows."""
    shared = set(np.asarray(fit_ids).tolist()) & set(np.asarray(eval_ids).tolist())
    if shared:
        raise PropensityLeakError(
            f"{len(shared)} row(s) fit the propensity table and are also evaluated, e.g. "
            f"{sorted(map(str, shared))[:5]}. The estimate would be scored on its own fit."
        )
