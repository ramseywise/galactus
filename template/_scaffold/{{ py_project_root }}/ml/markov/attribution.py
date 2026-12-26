"""Removal-effect attribution on a journey chain.

Removal effect of state s = 1 - P(conv | s removed) / P(conv), where removing s
redirects all inbound probability to the declared churn state, so rows stay
stochastic. Shares normalise the positive effects only; a negative effect is
reported as-is under ``negative`` and is not clipped.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from .absorbing import absorbing_split, analyse_absorbing
from .chain import MarkovChain, Refusal


@dataclass(frozen=True)
class Attribution:
    p_conversion: float
    raw_effects: dict[str, float]
    shares: dict[str, float]
    negative: dict[str, float]


def _p_conv(P: np.ndarray, keep: list[int], start: int, conv: int, churn: int) -> float:
    """P(absorb in conv from start) over transient states ``keep``, removed mass sent to churn."""
    if start not in keep:
        return 0.0
    abs_idx = [conv, churn]
    Q = P[np.ix_(keep, keep)]
    R = P[np.ix_(keep, abs_idx)]
    # mass leaving to removed (non-kept transient) states is redirected to churn
    lost = 1.0 - Q.sum(axis=1) - R.sum(axis=1)
    R = R.copy()
    R[:, 1] += lost
    B = np.linalg.solve(np.eye(len(keep)) - Q, R)
    return float(B[keep.index(start), 0])


def removal_effects(
    chain: MarkovChain,
    *,
    start: str,
    conversion: str,
    churn: str,
    states: Sequence[str] | None = None,
) -> Attribution | Refusal:
    names = chain.states
    for role, s in (("start", start), ("conversion", conversion), ("churn", churn)):
        if s not in names:
            return Refusal(f"{role} state {s!r} not in chain")
    if len({start, conversion, churn}) != 3:
        return Refusal("start, conversion and churn must be three distinct states")
    analysis = analyse_absorbing(chain)
    if isinstance(analysis, Refusal):
        return analysis
    if conversion not in analysis.absorbing or churn not in analysis.absorbing:
        return Refusal("conversion and churn must both be absorbing states")
    if start not in analysis.transient:
        return Refusal(f"start state {start!r} must be transient")

    t_idx, _ = absorbing_split(chain)
    ix = {s: i for i, s in enumerate(names)}
    candidates = [names[i] for i in t_idx if names[i] != start] if states is None else list(states)
    for s in candidates:
        if s not in ix:
            return Refusal(f"state {s!r} not in chain")
        if s == start or s not in analysis.transient:
            return Refusal(f"cannot remove start or absorbing state: {s!r}")

    P = chain.transition_matrix
    base = _p_conv(P, t_idx, ix[start], ix[conversion], ix[churn])
    if base <= 0:
        return Refusal("P(conversion) is 0: nothing to attribute")
    raw = {
        s: 1.0
        - _p_conv(P, [i for i in t_idx if i != ix[s]], ix[start], ix[conversion], ix[churn]) / base
        for s in candidates
    }
    positive = {s: v for s, v in raw.items() if v > 0}
    total = sum(raw.values())
    if total <= 0 or not positive:
        return Refusal("raw removal effects sum to 0 or less")
    pos_total = sum(positive.values())
    return Attribution(
        p_conversion=base,
        raw_effects=raw,
        shares={s: v / pos_total for s, v in positive.items()},
        negative={s: v for s, v in raw.items() if v < 0},
    )
