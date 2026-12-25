"""Test-time search: sample n candidates, rank them in code, keep the best.

Ranking is a pure function over the validator's violations; the model only
writes candidates. That is the thesis applied to search: counting (here, how far
a draft overshoots its limits) is code, content is the model.

`BestOfNLLM` wraps the provider port rather than editing `generate_collateral`.
Its first `complete_structured` call (the first-pass generation) samples `n`
drafts from the inner provider and returns the best; every later call, which is
the repair loop, passes straight through. `n=1` is a single pass-through call, so
the wrapper at its default costs nothing.

Limits worth knowing before quoting a result from this module:

  - The rank looks at layout fit only. It cannot see grounding or quality, so on
    a real model a larger `n` can select a draft that fits and reads worse.
  - Sampling parameters are rejected by current models (see `model.gateway`), so
    variety between samples is whatever the model's own randomness gives. A real
    run may return near-duplicates.
  - `n` is not wired into the API or `Settings`. Nothing in the served path
    changes.
"""

from __future__ import annotations

import json
from typing import Any

from generate import _coerce_draft
from guardrails.validator import validate
from model.gateway import LLM
from models import LayoutTemplate, Violation

_COUNT_CONSTRAINTS = frozenset({"max_words", "max_chars"})


def _overshoot(violation: Violation) -> float:
    """Relative size of one violation; 0 for presence-only constraints.

    `max_words` / `max_chars`: `(actual - limit) / limit`. `min_words`:
    `(limit - actual) / limit`. A limit of 0 means any content is a violation, so
    it counts as 1.0 without dividing. Non-integer values (the presence-only
    constraints carry strings or nothing) contribute 0.
    """
    actual, limit = violation.actual, violation.limit
    if not isinstance(actual, int) or not isinstance(limit, int):
        return 0.0
    if violation.constraint in _COUNT_CONSTRAINTS:
        if limit <= 0:
            return 1.0
        return max(0.0, (actual - limit) / limit)
    if violation.constraint == "min_words":
        if limit <= 0:
            return 0.0
        return max(0.0, (limit - actual) / limit)
    return 0.0


def rank_key(violations: list[Violation]) -> tuple[int, float]:
    """`(violation count, summed relative overshoot)`. Lower is better.

    A draft with no violations is `(0, 0.0)`, which nothing beats.
    """
    return (len(violations), round(sum(_overshoot(v) for v in violations), 9))


class BestOfNLLM:
    """A provider that answers the first call with the best of `n` samples.

    Build one per request: the "first call" state belongs to the instance, so a
    reused wrapper would search the first request only.
    """

    def __init__(self, inner: LLM, template: LayoutTemplate, n: int) -> None:
        if n < 1:
            raise ValueError(f"n must be at least 1, got {n}")
        self.inner = inner
        self.template = template
        self.n = n
        self.candidates: list[tuple[tuple[int, float], bool]] = []
        self.dropped = 0
        self.prompt_chars = 0
        self.completion_chars = 0
        self._searched = False

    @property
    def calls(self) -> int:
        """Provider calls made, samples and repairs together."""
        return int(getattr(self.inner, "calls", 0))

    async def complete_structured(
        self, prompt: str, schema: dict[str, Any], *, images: Any = ()
    ) -> dict[str, Any]:
        if self._searched:
            return await self._call(prompt, schema, images)
        self._searched = True

        best: dict[str, Any] | None = None
        best_key: tuple[int, float] | None = None
        last_error: Exception | None = None

        for _ in range(self.n):
            try:
                draft = await self._call(prompt, schema, images)
            except Exception as exc:  # noqa: BLE001 - one dead sample must not end the search
                self.dropped += 1
                last_error = exc
                continue
            violations = validate(_coerce_draft(draft), self.template)
            key = rank_key(violations)
            self.candidates.append((key, not violations))
            # Strictly better only, so a tie keeps the earliest sample.
            if best_key is None or key < best_key:
                best, best_key = draft, key

        if best is None:
            assert last_error is not None
            raise last_error
        return best

    async def _call(self, prompt: str, schema: dict[str, Any], images: Any) -> dict[str, Any]:
        self.prompt_chars += len(prompt)
        draft = await self.inner.complete_structured(prompt, schema, images=images)
        self.completion_chars += len(json.dumps(draft))
        return draft
