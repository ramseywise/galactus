"""Fail-closed spend and step meter for one research run.

Dollars and steps are enforced in code, before each model call and each search or read. The
price comes from an injected ``price_fn(model, input_tokens, output_tokens) -> float | None``;
an unpriced model, a missing token count, a NaN or a negative cost never reads as free: the
run stops, and the sticky ``unmetered`` flag refuses every later model call.

Limits, stated: the pre-call estimate is UTF-8 bytes divided by 2 (rounded up), a guess. It
over-counts English (about 2x) and covers CJK, but dense base64 or symbol text can run near
1.3 bytes a token, so there it can under-count by up to about 1.5x. Overshoot is bounded by
that estimate error times one call, not by a whole call. The default caps are placeholders,
unmeasured against any real model run. The cite reserve is itself an estimate.

Single branch only: the ledger is guarded by a lock, but a reservation scheme for parallel
branches does not exist. The graph has no parallel edges and a test fails if one is added.

Stdlib only; it must not import ``observability``.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable

BYTES_PER_TOKEN = 2

PriceFn = Callable[[str, int, int], "float | None"]


class BudgetConfigError(ValueError):
    """The budget cannot be built safely (unpriced model, bad cap, ceiling below the cite reserve)."""


class BudgetStop(Exception):  # noqa: N818
    """The run must stop. ``reason`` is one of unmetered, input_cap, output_cap, usd_ceiling,
    unreadable_usage, step_cap."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _finite(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class Budget:
    def __init__(
        self,
        model: str,
        max_usd: float,
        max_steps: int,
        max_input_tokens: int,
        max_output_tokens: int,
        price_fn: PriceFn,
    ):
        for name, value in (
            ("max_usd", max_usd),
            ("max_steps", max_steps),
            ("max_input_tokens", max_input_tokens),
            ("max_output_tokens", max_output_tokens),
        ):
            if not _finite(value) or value <= 0:
                raise BudgetConfigError(f"{name} must be finite and above 0, got {value!r}")
        if price_fn is None:
            raise BudgetConfigError("a price function is required")
        self.model = model
        self.max_usd = float(max_usd)
        self.max_steps = int(max_steps)
        self.max_input_tokens = int(max_input_tokens)
        self.max_output_tokens = int(max_output_tokens)
        self._price_fn = price_fn
        if self._price(0, 0) is None:
            raise BudgetConfigError(
                f"model {model!r} has no price; an unpriced model never reads as free"
            )
        reserve = self._price(self.max_input_tokens, self.max_output_tokens)
        if reserve is None or not _finite(reserve) or reserve < 0:
            raise BudgetConfigError("the cite reserve cannot be priced")
        if self.max_usd < reserve:
            raise BudgetConfigError(
                f"max_usd {self.max_usd} is below the cite reserve {reserve:.6f}; one cite call must stay affordable"
            )
        self.cite_reserve_usd = float(reserve)
        self.spent_usd = 0.0
        self.steps_used = 0
        self.unmetered = False
        self._lock = threading.Lock()

    def _price(self, input_tokens: int, output_tokens: int) -> float | None:
        try:
            return self._price_fn(self.model, input_tokens, output_tokens)
        except Exception:  # a failing price function reads as "unknown", never as free
            return None

    def before_model_call(
        self, prompt_bytes: int, max_output_tokens: int, is_cite: bool = False
    ) -> None:
        """Refuse the call when it cannot be afforded. A cite call spends the reserve."""
        with self._lock:
            if self.unmetered:
                raise BudgetStop("unmetered")
            est_in = -(-int(prompt_bytes) // BYTES_PER_TOKEN)
            if est_in > self.max_input_tokens:
                raise BudgetStop("input_cap")
            if max_output_tokens > self.max_output_tokens:
                raise BudgetStop("output_cap")
            est = self._price(est_in, int(max_output_tokens))
            if est is None or not _finite(est) or est < 0:
                raise BudgetStop("usd_ceiling")
            reserve = 0.0 if is_cite else self.cite_reserve_usd
            if self.spent_usd + est + reserve > self.max_usd:
                raise BudgetStop("usd_ceiling")

    def charge_model_call(self, usage: tuple[int | None, int | None]) -> None:
        """Record one call's cost before any check. Unreadable usage makes the run unmetered."""
        in_tok, out_tok = usage
        cost = None
        if in_tok is not None and out_tok is not None:
            cost = self._price(in_tok, out_tok)
        with self._lock:
            if cost is not None and _finite(cost):
                self.spent_usd += cost  # ledger first, even a negative one is visible
            if cost is None or not _finite(cost) or cost < 0:
                self.unmetered = True
                raise BudgetStop("unreadable_usage")
            if self.spent_usd > self.max_usd:
                raise BudgetStop("usd_ceiling")

    def note_model_error(self) -> None:
        """A failed call may have been billed, so the run is unmetered from here on."""
        with self._lock:
            self.unmetered = True

    def charge_search(self, usd: float) -> None:
        """Charge one priced search. Refused, and not charged, when it would eat the cite reserve."""
        with self._lock:
            if not _finite(usd) or usd < 0:
                self.unmetered = True
                raise BudgetStop("unreadable_usage")
            if self.spent_usd + usd + self.cite_reserve_usd > self.max_usd:
                raise BudgetStop("usd_ceiling")
            self.spent_usd += usd

    def charge_step(self, kind: str) -> None:
        """Count one search or read step; refuse once ``max_steps`` are used."""
        with self._lock:
            if self.steps_used >= self.max_steps:
                raise BudgetStop("step_cap")
            self.steps_used += 1
