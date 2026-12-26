"""Cost and latency summary over recorded interactions.

Pure: counts, hit rate, percentiles and dollars are computed here, never by a
model. A value that cannot be computed stays None ("n/a" / "no price" in the
report), never 0.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from evals.models import EvalInteraction, Percentile, UsageRow, UsageSummary

CostFn = Callable[..., float | None]

_USAGE_FIELDS = (
    "model",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "ttft_ms",
    "tokens_per_second",
)


def _default_cost_fn() -> tuple[CostFn | None, str | None]:
    """The pricing module lives in observability/, which some renders do not ship."""
    try:
        from observability.pricing import PRICES_AS_OF, cost_usd
    except ImportError:
        return None, None
    return cost_usd, PRICES_AS_OF


def nearest_rank(values: list[float], q: float) -> float | None:
    """Sorted value at index ceil(q*n)-1. At small n, p95 is the maximum."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(q * len(ordered)) - 1, 0)]


def _pct(values: list[float], q: float, total: int) -> Percentile:
    return Percentile(value=nearest_rank(values, q), n=len(values), of=total)


def _hit_rate(read: int, creation: int, fresh: int) -> float:
    # Same formula as context_budget.cache_stats; evals/ may not import it.
    denom = read + creation + fresh
    return read / denom if denom else 0.0


def summarize_usage(
    interactions: list[EvalInteraction],
    cost_fn: CostFn | None = None,
    prices_as_of: str | None = None,
) -> UsageSummary | None:
    """None when no interaction carries any usage field (the panel says so)."""
    used = [i for i in interactions if any(getattr(i, f) is not None for f in _USAGE_FIELDS)]
    if not used:
        return None
    if cost_fn is None:
        cost_fn, prices_as_of = _default_cost_fn()

    rows: list[UsageRow] = []
    for i in used:
        read = i.cache_read_tokens or 0
        creation = i.cache_creation_tokens or 0
        hit = _hit_rate(read, creation, i.input_tokens or 0) if i.input_tokens is not None else None
        cost: float | None = None
        if cost_fn is not None and i.model is not None:
            cost = cost_fn(
                i.model,
                i.input_tokens,
                i.output_tokens,
                i.cache_read_tokens or 0,
                i.cache_creation_tokens or 0,
            )
        rows.append(
            UsageRow(
                id=i.id,
                model=i.model,
                input_tokens=i.input_tokens,
                output_tokens=i.output_tokens,
                cache_read_tokens=i.cache_read_tokens,
                cache_creation_tokens=i.cache_creation_tokens,
                hit_rate=hit,
                ttft_ms=i.ttft_ms,
                tokens_per_second=i.tokens_per_second,
                cost_usd=cost,
            )
        )

    def total(field: str) -> int:
        return sum(getattr(r, field) or 0 for r in rows)

    t_in, t_read, t_creation = (
        total("input_tokens"),
        total("cache_read_tokens"),
        total("cache_creation_tokens"),
    )
    priced = [r.cost_usd for r in rows if r.cost_usd is not None]
    ttft = [r.ttft_ms for r in rows if r.ttft_ms is not None]
    tps = [r.tokens_per_second for r in rows if r.tokens_per_second is not None]
    n = len(rows)
    return UsageSummary(
        rows=rows,
        n_with_usage=n,
        n_interactions=len(interactions),
        input_tokens=t_in,
        output_tokens=total("output_tokens"),
        cache_read_tokens=t_read,
        cache_creation_tokens=t_creation,
        hit_rate=_hit_rate(t_read, t_creation, t_in),
        cost_usd_total=sum(priced) if priced else None,
        n_unpriced=n - len(priced),
        ttft_p50=_pct(ttft, 0.5, n),
        ttft_p95=_pct(ttft, 0.95, n),
        tps_p50=_pct(tps, 0.5, n),
        tps_p95=_pct(tps, 0.95, n),
        prices_as_of=prices_as_of,
    )
