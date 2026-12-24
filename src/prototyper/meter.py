"""Spend meter. The ceiling is per run, so a resumed run seeds it from state (A12)."""

from __future__ import annotations

from collections.abc import Callable

from prototyper.ports import SpendCeilingExceeded, Usage
from prototyper.prices import UnpricedModel, price_for

# spec § Scale: tokens per run (input, output).
NOMINAL_TOKENS = (70_000, 15_000)
WORST_TOKENS = (190_000, 40_000)


def cost_of(usage: Usage) -> float:
    """Dollar cost of one call. The price table is consulted first; a call that used no
    tokens on a model with no price (the scripted port) costs nothing. A paid port that
    reports zero tokens is rejected by GuardedPort, not priced here."""
    try:
        price = price_for(usage.model)
    except UnpricedModel:
        if usage.input_tokens == 0 and usage.output_tokens == 0:
            return 0.0
        raise
    return (
        usage.input_tokens * price.input_per_mtok + usage.output_tokens * price.output_per_mtok
    ) / 1e6


class Meter:
    def __init__(
        self,
        ceiling_usd: float,
        *,
        spent: float = 0.0,
        ledger: Callable[[float], None] | None = None,
    ):
        """`ledger` is called with each nonzero cost before the ceiling check, so spend is
        durable per charge even when the node that made the call never returns."""
        self.ceiling_usd = ceiling_usd
        self._ledger = ledger
        self._spent = spent
        self._tripped = spent > ceiling_usd

    @property
    def spent(self) -> float:
        return self._spent

    def charge(self, usage: Usage) -> float:
        """Record a call's cost. Raises once spend exceeds the ceiling, and on every
        charge after that."""
        if self._tripped:
            raise SpendCeilingExceeded(self._spent)
        cost = cost_of(usage)
        if cost and self._ledger is not None:
            self._ledger(cost)
        self._spent += cost
        if self._spent > self.ceiling_usd:
            self._tripped = True
            raise SpendCeilingExceeded(self._spent)
        return cost


def estimate_run_cost(model: str, nominal: bool = True) -> float:
    tokens_in, tokens_out = NOMINAL_TOKENS if nominal else WORST_TOKENS
    price = price_for(model)
    return tokens_in * price.input_per_mtok / 1e6 + tokens_out * price.output_per_mtok / 1e6
