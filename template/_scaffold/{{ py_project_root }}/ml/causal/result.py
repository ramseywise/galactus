"""The shared return type for the causal estimators: an estimate or a named abstention."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

UNMEASURED_CONFOUNDING = "no unmeasured confounding: not checked by any diagnostic here"


@dataclass(frozen=True)
class CausalResult:
    """`effect` and `ci` are None exactly when `abstain` is set.

    `checks` maps each abstain rule to True (passed) / False (failed), so a caller can see
    which rule fired and that the others did not. `assumptions` is printed under the
    estimate; nothing here certifies an assumption, it only names it.
    """

    method: str
    estimand: str  # "ATE" | "ATT" | "ATT (DiD)" | "LATE at cutoff"
    effect: float | None
    ci: tuple[float, float] | None
    abstain: str | None
    assumptions: tuple[str, ...]
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    naive_effect: float | None = None
