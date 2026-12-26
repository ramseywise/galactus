"""Spend meter. The ceiling is per run, so a resumed run seeds it from state (A12)."""

from __future__ import annotations

from collections.abc import Callable

from prototyper.ports import SpendCeilingExceeded, Usage
from prototyper.prices import cost_micro_usd, price_for

# spec § Scale: tokens per run (input, output).
NOMINAL_TOKENS = (70_000, 15_000)
WORST_TOKENS = (190_000, 40_000)


def cost_of(usage: Usage) -> float:
    """Dollar cost of one call, from `prices.cost_micro_usd`: all four token counts
    (input, output, cache write, cache read), rounded up to a whole micro-dollar so a call
    is never under-counted. A call that used no tokens on a model with no price (the
    scripted port) costs nothing. A paid port that reports zero tokens is rejected by
    GuardedPort, not priced here."""
    micro = cost_micro_usd(
        usage.model,
        {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_creation_tokens": usage.cache_creation_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
        },
    )
    return micro / 1e6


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
        # `not (a <= b)` rather than `a > b`: a NaN on either side trips the meter
        # instead of disabling it.
        self._tripped = not (spent <= ceiling_usd)

    @property
    def spent(self) -> float:
        return self._spent

    @property
    def tripped(self) -> bool:
        """True when no paid call may start: spend has passed the ceiling, started past it, or
        sits exactly on it (nothing left to spend; ceiling 0 pays for nothing). Read-only;
        `charge` still trips only on spend strictly above the ceiling."""
        return self._tripped or not (self._spent < self.ceiling_usd)

    def charge(self, usage: Usage) -> float:
        """Record a call's cost. Raises once spend exceeds the ceiling, and on every
        charge after that."""
        if self._tripped:
            raise SpendCeilingExceeded(self._spent)
        cost = cost_of(usage)
        if cost and self._ledger is not None:
            self._ledger(cost)
        self._spent += cost
        if not (self._spent <= self.ceiling_usd):
            self._tripped = True
            raise SpendCeilingExceeded(self._spent)
        return cost


def estimate_run_cost(model: str, nominal: bool = True) -> float:
    tokens_in, tokens_out = NOMINAL_TOKENS if nominal else WORST_TOKENS
    price = price_for(model)
    return tokens_in * price.input_per_mtok / 1e6 + tokens_out * price.output_per_mtok / 1e6
