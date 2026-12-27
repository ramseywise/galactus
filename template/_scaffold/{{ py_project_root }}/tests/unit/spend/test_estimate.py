"""The estimate is an upper bound: what a call can cost never exceeds what was reserved."""

from __future__ import annotations

import json

import pytest

from spend import SpendUnavailable, estimate_usd
from spend.estimate import FRAMING_TOKENS, input_token_bound

pricing = pytest.importorskip("observability.pricing", reason="observability/ is not rendered")

MODEL = "claude-haiku-5-5"
MAX_TOKENS = 512
CJK_PROMPT = "日本語のテキストです。" * 400
TOOLS = [
    {
        "name": "lookup",
        "description": "Look up a record by 識別子 in the store.",
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "fields": {"type": "array"}},
        },
    }
]
MESSAGES = [{"role": "user", "content": CJK_PROMPT}]


def _worst_case_tokens() -> int:
    """One token per character: the densest tokenization a real tokenizer could produce."""
    return len(CJK_PROMPT) + len(CJK_PROMPT) + len(json.dumps(TOOLS, ensure_ascii=False))


def test_estimate_is_upper_bound() -> None:
    estimate = estimate_usd(MODEL, CJK_PROMPT, MESSAGES, TOOLS, MAX_TOKENS)
    actual = pricing.cost_usd(MODEL, _worst_case_tokens(), MAX_TOKENS, 0, 0)
    assert actual is not None
    assert actual <= estimate


def test_estimate_is_upper_bound_with_cache_write() -> None:
    """Every input token reported as a cache write (priced above base input) still fits."""
    estimate = estimate_usd(MODEL, CJK_PROMPT, MESSAGES, TOOLS, MAX_TOKENS)
    actual = pricing.cost_usd(MODEL, 0, MAX_TOKENS, 0, _worst_case_tokens())
    assert actual is not None
    assert actual <= estimate


def test_estimate_above_the_tier_threshold_uses_the_higher_rates() -> None:
    price = pricing.price_for(MODEL)
    assert price is not None
    assert price.tier_threshold is not None
    big = "x" * (price.tier_threshold + 10)
    estimate = estimate_usd(MODEL, big, [{"role": "user", "content": "hi"}], None, MAX_TOKENS)
    actual = pricing.cost_usd(MODEL, price.tier_threshold + 10, MAX_TOKENS, 0, 0)
    assert actual is not None
    assert actual <= estimate


def test_break_it_a_char_over_four_estimate_undercounts_cjk_and_tools() -> None:
    """The old guess fails the bound this module keeps, so the upper-bound tests have teeth."""
    guess_tokens = (len(CJK_PROMPT) + len(CJK_PROMPT)) // 4
    price = pricing.price_for(MODEL)
    assert price is not None
    guess = (guess_tokens * price.input + MAX_TOKENS * price.output) / 1_000_000
    actual = pricing.cost_usd(MODEL, _worst_case_tokens(), MAX_TOKENS, 0, 0)
    assert actual is not None
    assert actual > guess


def test_tool_schemas_and_framing_are_counted() -> None:
    bare = input_token_bound("s", MESSAGES, None)
    with_tools = input_token_bound("s", MESSAGES, TOOLS)
    assert with_tools - bare >= len(json.dumps(TOOLS, ensure_ascii=False)) + FRAMING_TOKENS


def test_unpriced_model_without_a_ceiling_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPEND_ESTIMATE_USD", raising=False)
    with pytest.raises(SpendUnavailable):
        estimate_usd("no-such-model", "hi", [{"role": "user", "content": "hi"}], None, 10)


def test_unpriced_model_uses_the_fixed_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPEND_ESTIMATE_USD", "0.25")
    assert estimate_usd("no-such-model", "hi", [], None, 10) == 0.25


@pytest.mark.parametrize("bad", ["", "abc", "0", "-1", "nan"])
def test_a_bad_fixed_ceiling_is_refused(bad: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPEND_ESTIMATE_USD", bad)
    with pytest.raises(SpendUnavailable):
        estimate_usd("no-such-model", "hi", [], None, 10)
