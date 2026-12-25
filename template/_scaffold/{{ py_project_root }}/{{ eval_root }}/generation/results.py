"""Result types for the generation-under-contract harness.

``CaseResult`` is what one case produced; the metrics are computed from a
list of these. Zero imports from ``galactus.*``, ``ml.*``, or ``agents.*`` —
this module is case-agnostic by construction.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class CaseResult:
    """What one case produced. The metrics are computed from a list of these."""

    case_id: str
    difficulty: str
    first_pass_valid: bool
    repair_attempts: int
    used_fallback: bool
    grounded: bool
    contract_valid: bool
    # None when the run was concurrent: a shared provider's cumulative count is
    # not attributable to one case then (see runner.run_all).
    llm_calls: int | None
    error: str | None = None
