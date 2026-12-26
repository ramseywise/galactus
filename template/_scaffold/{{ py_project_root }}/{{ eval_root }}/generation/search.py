"""Test-time search for the generation harness: sample n, score, keep the best.

A generic helper, stdlib only. The caller owns both halves: ``sample`` produces
one candidate (a model call, in a real run) and ``score`` turns a candidate into
a sortable key, lower is better (a validator's violation count is the natural
choice, so counting stays in code and the model only writes candidates).

What this does not do, so a result is not over-read:

- The score sees whatever the caller gives it. A layout-only score cannot see
  grounding or quality, so on a real model a larger ``n`` can pick a draft that
  fits and reads worse (best-of-N with an imperfect reward).
- Nothing here measures how much search helps. A by-n quality-against-cost report
  is the caller's; the reference run in the galactus repo
  (``runs/ai/marketing-comms/evals/search_eval.py``) prints one offline on a
  seeded scripted model with stipulated breach rates, which shows the harness
  works and nothing about a real model.
- Samples are drawn one after another, not in parallel.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BestOfNResult:
    """The chosen candidate and the evidence for the choice."""

    best: Any
    keys: tuple[Any, ...]
    n: int
    best_index: int


async def best_of_n(
    sample: Callable[[], Awaitable[Any]],
    score: Callable[[Any], Any],
    n: int,
) -> BestOfNResult:
    """Call ``sample`` exactly ``n`` times and return the candidate with the lowest key.

    Ties go to the earliest sample. ``n < 1`` raises ``ValueError``; ``n == 1``
    makes one call and returns it.
    """
    if n < 1:
        raise ValueError(f"n must be at least 1, got {n}")

    candidates: list[Any] = []
    keys: list[Any] = []
    for _ in range(n):
        candidate = await sample()
        candidates.append(candidate)
        keys.append(score(candidate))

    best_index = 0
    for i in range(1, n):
        if keys[i] < keys[best_index]:  # strict: a tie keeps the earlier sample
            best_index = i

    return BestOfNResult(
        best=candidates[best_index],
        keys=tuple(keys),
        n=n,
        best_index=best_index,
    )
