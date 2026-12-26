from __future__ import annotations

import random

import pytest

from core.outbound.fetch import SourceHTTPError
from core.sources.api import (
    InvalidSourceConfig,
    RateLimiter,
    RetriesExhausted,
    RetryBudget,
    RunDeadlineExceeded,
    SourceConfig,
    backoff_delay,
    retry_page,
)


def flaky(*statuses, retry_after=None):
    seq = list(statuses)

    def call():
        s = seq.pop(0)
        if s == 200:
            return "ok"
        raise SourceHTTPError(s, "h", retry_after)

    return call


def test_backoff_is_full_jitter_and_capped():
    rng = random.Random(1)
    for attempt in range(12):
        d = backoff_delay(attempt, 0.5, 8.0, rng)
        assert 0 <= d <= min(8.0, 0.5 * 2**attempt)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retryable_status_retries(clock, rng, status):
    out = retry_page(flaky(status, 200), SourceConfig(), RetryBudget(5), sleep=clock.sleep, rng=rng)
    assert out == "ok" and len(clock.slept) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_other_4xx_not_retried(clock, rng, status):
    with pytest.raises(SourceHTTPError):
        retry_page(flaky(status, 200), SourceConfig(), RetryBudget(5), sleep=clock.sleep, rng=rng)
    assert clock.slept == []


def test_retry_after_honoured_and_clamped(clock, rng):
    cfg = SourceConfig(retry_after_cap_s=10)
    retry_page(flaky(429, 429, 200, retry_after=3), cfg, RetryBudget(5), sleep=clock.sleep, rng=rng)
    assert clock.slept == [3, 3]
    clock.slept.clear()
    retry_page(flaky(429, 200, retry_after=9999), cfg, RetryBudget(5), sleep=clock.sleep, rng=rng)
    assert clock.slept == [10]


def test_attempt_limit_returns_refusal(clock, rng):
    with pytest.raises(RetriesExhausted):
        retry_page(
            flaky(500, 500, 500),
            SourceConfig(max_attempts=3),
            RetryBudget(50),
            sleep=clock.sleep,
            rng=rng,
        )


def test_run_budget_is_shared_across_pages(clock, rng):
    budget = RetryBudget(1)
    retry_page(flaky(500, 200), SourceConfig(), budget, sleep=clock.sleep, rng=rng)
    with pytest.raises(RetriesExhausted):
        retry_page(flaky(500, 200), SourceConfig(), budget, sleep=clock.sleep, rng=rng)


def test_backoff_past_deadline_refuses(clock, rng):
    with pytest.raises(RunDeadlineExceeded):
        retry_page(
            flaky(429, 200, retry_after=30),
            SourceConfig(),
            RetryBudget(5),
            sleep=clock.sleep,
            rng=rng,
            clock=clock,
            deadline_at=10.0,
        )


def test_rate_limiter_spaces_calls(clock):
    lim = RateLimiter(2.0, clock, clock.sleep)
    for _ in range(3):
        lim.wait()
    assert clock.slept == [0.5, 0.5]


@pytest.mark.parametrize(
    "kw",
    [
        {"rate_per_s": 0},
        {"max_attempts": 0},
        {"retry_budget": -1},
        {"max_pages": 0},
        {"deadline_s": 0},
        {"backoff_base_s": 0},
    ],
)
def test_invalid_fetch_config_refused(kw):
    with pytest.raises(InvalidSourceConfig):
        SourceConfig(**kw)
