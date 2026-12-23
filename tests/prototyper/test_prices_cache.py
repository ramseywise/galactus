"""Integer micro-USD cost and the cache-rate refusal. Fixture prices only."""

from __future__ import annotations

import pytest

from prototyper import prices
from prototyper.prices import (
    CacheRateMissing,
    ModelPrice,
    UnpricedModel,
    cost_micro_usd,
    cost_of_window,
)


def toks(i=0, o=0, cw=0, cr=0) -> dict[str, int]:
    return {
        "input_tokens": i,
        "output_tokens": o,
        "cache_creation_tokens": cw,
        "cache_read_tokens": cr,
    }


@pytest.fixture(autouse=True)
def fixture_prices(monkeypatch):
    table = {
        "m-plain": ModelPrice(2.00, 10.00),
        "m-cached": ModelPrice(2.00, 10.00, cache_read_per_mtok=0.2, cache_write_per_mtok=2.5),
        "m-cheap": ModelPrice(0.10, 0.50),
    }
    monkeypatch.setattr(prices, "PRICES", table)


def test_exact_integer_cost() -> None:
    assert cost_micro_usd("m-plain", toks(1_000_000, 1_000_000)) == 12_000_000


def test_one_token_rounds_up_not_to_zero() -> None:
    assert cost_micro_usd("m-cheap", toks(i=1)) == 1


def test_cache_rates_are_priced_when_present() -> None:
    assert cost_micro_usd("m-cached", toks(cw=1_000_000, cr=1_000_000)) == 2_700_000


def test_cost_is_an_int() -> None:
    assert type(cost_micro_usd("m-plain", toks(3, 3))) is int


def test_unpriced_model_with_tokens_raises() -> None:
    with pytest.raises(UnpricedModel) as exc:
        cost_micro_usd("m-unknown", toks(i=1))
    assert exc.value.model == "m-unknown"
    assert not isinstance(exc.value, CacheRateMissing)


def test_cache_tokens_with_no_cache_rate_raise_cache_rate_missing() -> None:
    with pytest.raises(CacheRateMissing) as exc:
        cost_micro_usd("m-plain", toks(i=1, cr=1))
    assert exc.value.model == "m-plain"
    assert isinstance(exc.value, UnpricedModel)


def test_zero_cache_tokens_need_no_cache_rate() -> None:
    assert cost_micro_usd("m-plain", toks(1_000_000)) == 2_000_000


def test_missing_key_is_value_error_not_zero() -> None:
    bad = toks(1)
    del bad["cache_read_tokens"]
    with pytest.raises(ValueError):
        cost_micro_usd("m-plain", bad)


@pytest.mark.parametrize("value", [True, -1, 1.5, "1"])
def test_bad_count_is_value_error(value) -> None:
    bad = toks(1)
    bad["output_tokens"] = value
    with pytest.raises(ValueError):
        cost_micro_usd("m-plain", bad)


def test_zero_token_unlisted_model_contributes_zero() -> None:
    window = {"m-plain": toks(1_000_000), "m-unknown": toks()}
    assert cost_of_window(window) == cost_micro_usd("m-plain", toks(1_000_000))


def test_nonzero_unlisted_model_still_raises() -> None:
    with pytest.raises(UnpricedModel):
        cost_of_window({"m-plain": toks(1), "m-unknown": toks(o=1)})


def test_zero_token_missing_key_on_unlisted_model_still_raises() -> None:
    bad = toks()
    del bad["input_tokens"]
    with pytest.raises(ValueError):
        cost_micro_usd("m-unknown", bad)


def test_empty_token_map_is_refused_not_zero() -> None:
    with pytest.raises(ValueError):
        cost_of_window({})


def test_window_sums_models() -> None:
    window = {"m-plain": toks(1_000_000), "m-cheap": toks(o=1_000_000)}
    assert cost_of_window(window) == 2_000_000 + 500_000
