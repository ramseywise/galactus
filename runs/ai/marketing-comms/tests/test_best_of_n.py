"""Best-of-n selection: the rank, and the wrapper that applies it.

Hand-written drafts through the shared `ScriptedLLM`. No network, no spend.
"""

from __future__ import annotations

import pytest
from fakes import ScriptedLLM
from search import BestOfNLLM, rank_key

from generate import generate_collateral
from guardrails.validator import validate
from model.gateway import LLMError
from models import PipelineState, Violation

SCHEMA: dict = {"type": "object", "properties": {}}


def _headline(draft: dict[str, str], words: int) -> dict[str, str]:
    return {**draft, "headline": " ".join(["word"] * words)}


async def _first(llm: BestOfNLLM) -> dict[str, str]:
    return await llm.complete_structured("p", SCHEMA)


# ---------------------------------------------------------------------------
# rank_key
# ---------------------------------------------------------------------------


def test_valid_draft_ranks_zero(template, clean_draft):
    assert rank_key(validate(clean_draft, template)) == (0, 0.0)


def test_fewer_violations_beats_more(template, clean_draft):
    one = {**clean_draft, "headline": " ".join(["w"] * 12)}
    two = {**one, "subheadline": " ".join(["w"] * 40)}
    assert rank_key(validate(one, template)) < rank_key(validate(two, template))


def test_equal_counts_break_on_overshoot(template, clean_draft):
    small = _headline(clean_draft, 10)
    big = _headline(clean_draft, 13)
    ks, kb = rank_key(validate(small, template)), rank_key(validate(big, template))
    assert ks[0] == kb[0] == 1
    assert ks < kb


def test_presence_only_constraints_have_no_magnitude():
    v = Violation(field="f", constraint="color_ref", repair_hint="x", actual="#fff", limit="a, b")
    assert rank_key([v]) == (1, 0.0)


def test_zero_limit_counts_without_dividing():
    v = Violation(field="f", constraint="max_words", repair_hint="x", actual=3, limit=0)
    assert rank_key([v]) == (1, 1.0)


# ---------------------------------------------------------------------------
# BestOfNLLM
# ---------------------------------------------------------------------------


async def test_passing_draft_beats_failing_one(template, clean_draft):
    bad = _headline(clean_draft, 20)
    llm = BestOfNLLM(ScriptedLLM([bad, clean_draft]), template, 2)
    assert await _first(llm) == clean_draft


async def test_fewer_violations_wins(template, clean_draft):
    two = {**_headline(clean_draft, 20), "subheadline": " ".join(["w"] * 40)}
    one = _headline(clean_draft, 20)
    llm = BestOfNLLM(ScriptedLLM([two, one]), template, 2)
    assert await _first(llm) == one


async def test_overshoot_breaks_equal_counts(template, clean_draft):
    three_over = _headline(clean_draft, 12)  # limit 9
    one_over = _headline(clean_draft, 10)
    llm = BestOfNLLM(ScriptedLLM([three_over, one_over]), template, 2)
    assert await _first(llm) == one_over


async def test_tie_returns_earliest(template, clean_draft):
    a = {**clean_draft, "cta": clean_draft["cta"]}
    b = dict(clean_draft)
    b["pull_quote"] = clean_draft["pull_quote"]
    first = dict(clean_draft)
    llm = BestOfNLLM(ScriptedLLM([first, a, b]), template, 3)
    assert await _first(llm) is not None
    assert [v for _, v in llm.candidates] == [True, True, True]
    assert llm.inner.draft_calls == 3


async def test_tie_keeps_first_of_equal_rank(template, clean_draft):
    d1 = _headline(clean_draft, 12)
    d2 = {**d1, "cta": d1["cta"]}  # equal content, equal rank
    d2["headline"] = " ".join(["other"] * 12)
    llm = BestOfNLLM(ScriptedLLM([d1, d2]), template, 2)
    assert (await _first(llm))["headline"] == d1["headline"]


async def test_n_one_is_one_pass_through_call(template, clean_draft):
    inner = ScriptedLLM([clean_draft])
    llm = BestOfNLLM(inner, template, 1)
    assert await _first(llm) == clean_draft
    assert inner.call_count == 1
    assert llm.calls == 1


async def test_n_three_makes_three_calls_then_repair_passes_through(template, clean_draft):
    bad = _headline(clean_draft, 20)
    inner = ScriptedLLM([bad, bad, bad, clean_draft])
    llm = BestOfNLLM(inner, template, 3)
    first = await _first(llm)
    assert inner.call_count == 3
    assert first == bad
    repaired = await llm.complete_structured("repair", SCHEMA)
    assert inner.call_count == 4
    assert repaired == clean_draft
    assert llm.calls == inner.calls == 4


def test_n_zero_raises(template):
    with pytest.raises(ValueError):
        BestOfNLLM(ScriptedLLM([{}]), template, 0)


async def test_generate_collateral_through_the_wrapper_ends_valid(template, clean_draft):
    bad = _headline(clean_draft, 20)
    inner = ScriptedLLM([bad, clean_draft, bad])
    llm = BestOfNLLM(inner, template, 3)
    state = PipelineState(job_id="j", prompt="p")
    draft, used_fallback = await generate_collateral(state, template, llm)
    assert draft == clean_draft
    assert not used_fallback
    assert state.first_pass_valid is True
    assert state.repair_attempts == 0


async def test_prompt_and_completion_chars_cover_repairs(template, clean_draft):
    bad = _headline(clean_draft, 20)
    llm = BestOfNLLM(ScriptedLLM([bad, clean_draft]), template, 1)
    await llm.complete_structured("abcd", SCHEMA)
    await llm.complete_structured("ef", SCHEMA)
    assert llm.prompt_chars == 6
    assert llm.completion_chars > 0


class _Flaky:
    """Raises on chosen calls, otherwise returns `draft`."""

    def __init__(self, draft: dict[str, str], fail_on: set[int]) -> None:
        self.draft, self.fail_on, self.calls = draft, fail_on, 0

    async def complete_structured(self, prompt, schema, *, images=()):
        self.calls += 1
        if self.calls in self.fail_on:
            raise LLMError("boom")
        return dict(self.draft)


async def test_a_raising_sample_is_dropped_and_counted(template, clean_draft):
    llm = BestOfNLLM(_Flaky(clean_draft, {1}), template, 3)
    assert await _first(llm) == clean_draft
    assert llm.dropped == 1
    assert len(llm.candidates) == 2


async def test_request_fails_only_when_every_sample_raises(template, clean_draft):
    llm = BestOfNLLM(_Flaky(clean_draft, {1, 2}), template, 2)
    with pytest.raises(LLMError):
        await _first(llm)
    assert llm.dropped == 2
