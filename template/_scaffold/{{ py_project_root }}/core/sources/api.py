"""An incremental, paginated API source: a generator over a cursor, behind `safe_get`.

Reads go through `core.outbound.safe_get`, which asks the stored approval on every
request, redirect hop and retry. Nothing here checks approval itself, so there is no
second check that could drift from the first. `iter_pages` and `run_source` take
`approval` and `source_id` and only pass them to each fetch; neither takes a requester
id (the adapter holds it) and `source_id` comes from code config, never a model argument.

Retry: per page, on 429 and 5xx only (any other 4xx raises at once), jittered backoff,
`Retry-After` honoured up to a cap, a per-page attempt limit and a per-run retry budget.
Exhausted retries raise `RetriesExhausted`, a refusal: the run ends with no mark.

Cursor versus mark: the page cursor is opaque, short-lived and per run, and is never
persisted. The mark is the cross-run high-water mark (for example `updated_since`). The
source PROPOSES a mark after a complete run and never saves it; the caller commits after
its own write succeeds (at-least-once). Limits carried over from `ml/ingest/incremental.py`
(`WatermarkStore`): a single writer with no lock; a strict `>` on the mark, so a row that
lands late below it is missed; hard deletes are invisible. Do not import `ml.*` here.

Defaults (5 attempts per page, 50 retries per run, 10 requests per second, 300 s per run)
are guesses, not measurements.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from core.outbound.approval import ApprovalRequired, ReadApproval
from core.outbound.fetch import Resolver, SourceHTTPError, safe_get
from core.outbound.policy import FetchPolicy

__all__ = [
    "ApprovalRequired",
    "InvalidSourceConfig",
    "MaxPagesExceeded",
    "PageRun",
    "RateLimiter",
    "ReadApproval",
    "RepeatedCursor",
    "ReplyShapeError",
    "RetriesExhausted",
    "RetryBudget",
    "RunDeadlineExceeded",
    "SourceConfig",
    "SourceRefusal",
    "SourceResult",
    "api_fetch_page",
    "backoff_delay",
    "iter_pages",
    "retry_page",
    "run_source",
]

FetchPage = Callable[..., Any]


class SourceRefusal(Exception):  # noqa: N818 - a refusal is a terminal state, not an error branch
    """The run stopped on purpose. No mark is proposed; the caller commits nothing."""


class InvalidSourceConfig(ValueError):  # noqa: N818
    """A setting that cannot be used. Refused at construction, before any call."""


class RetriesExhausted(SourceRefusal):
    pass


class RunDeadlineExceeded(SourceRefusal):
    pass


class ReplyShapeError(SourceRefusal):
    """A 200 whose body is not `{"items": [...], "next_cursor": str | null}`."""


class RepeatedCursor(SourceRefusal):
    pass


class MaxPagesExceeded(SourceRefusal):
    pass


@dataclass(frozen=True)
class SourceConfig:
    rate_per_s: float = 10.0
    max_attempts: int = 5
    retry_budget: int = 50
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 30.0
    retry_after_cap_s: float = 60.0
    max_pages: int = 1000
    deadline_s: float = 300.0

    def __post_init__(self) -> None:
        bad = [
            self.rate_per_s <= 0,
            self.max_attempts < 1,
            self.retry_budget < 0,
            self.backoff_base_s <= 0,
            self.backoff_cap_s <= 0,
            self.retry_after_cap_s < 0,
            self.max_pages < 1,
            self.deadline_s <= 0,
        ]
        if any(bad):
            raise InvalidSourceConfig("source settings out of range")


def backoff_delay(attempt: int, base: float, cap: float, rng: random.Random) -> float:
    """Full jitter: uniform in [0, min(cap, base * 2**attempt)], attempt counted from 0."""
    return rng.uniform(0.0, min(cap, base * (2**attempt)))


class RateLimiter:
    """Spaces calls at least 1/rate apart. Clock and sleeper are injected."""

    def __init__(
        self, rate_per_s: float, clock: Callable[[], float], sleep: Callable[[float], None]
    ):
        if rate_per_s <= 0:
            raise InvalidSourceConfig("rate must be positive")
        self._gap, self._clock, self._sleep = 1.0 / rate_per_s, clock, sleep
        self._next = 0.0

    def wait(self) -> None:
        now = self._clock()
        if now < self._next:
            self._sleep(self._next - now)
            now = self._next
        self._next = now + self._gap


class RetryBudget:
    """A cap on total retries in one run, so a failing API is not hammered page after page."""

    def __init__(self, total: int) -> None:
        if total < 0:
            raise InvalidSourceConfig("retry budget cannot be negative")
        self.left = total

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def retry_page(
    call: Callable[[], Any],
    cfg: SourceConfig,
    budget: RetryBudget,
    *,
    sleep: Callable[[float], None],
    rng: random.Random,
    clock: Callable[[], float] = time.monotonic,
    deadline_at: float | None = None,
    limiter: RateLimiter | None = None,
) -> Any:
    """Call until it returns; retry only `SourceHTTPError` 429 and 5xx. Each retry is a
    fresh `call()`, so the approval is asked again."""
    attempt = 0
    while True:
        if limiter is not None:
            limiter.wait()
        try:
            return call()
        except SourceHTTPError as err:
            if not (err.status == 429 or 500 <= err.status < 600):
                raise
            failure = err
        attempt += 1
        if attempt >= cfg.max_attempts or not budget.take():
            raise RetriesExhausted(f"gave up after {attempt} attempts: HTTP {failure.status}")
        if failure.retry_after is not None:
            delay = min(failure.retry_after, cfg.retry_after_cap_s)
        else:
            delay = backoff_delay(attempt - 1, cfg.backoff_base_s, cfg.backoff_cap_s, rng)
        if deadline_at is not None and clock() + delay > deadline_at:
            raise RunDeadlineExceeded("run deadline would pass during backoff")
        sleep(delay)


@dataclass
class PageRun:
    """Read after the generator is exhausted. `proposed_mark` stays None on a partial run."""

    complete: bool = False
    proposed_mark: Any = None
    pages: int = 0
    retries_left: int | None = None
    seen_cursors: set[str] = field(default_factory=set)


def _default_cursor(reply: Mapping[str, Any]) -> Any:
    return reply["next_cursor"]


def _check_shape(reply: Any, cursor_of: Callable[[Any], Any]) -> tuple[list[Any], str | None]:
    if not isinstance(reply, Mapping) or not isinstance(reply.get("items"), list):
        raise ReplyShapeError("reply has no items list")
    try:
        cursor = cursor_of(reply)
    except (KeyError, TypeError):
        raise ReplyShapeError("reply has no next_cursor") from None
    if cursor is not None and not isinstance(cursor, str):
        raise ReplyShapeError("next_cursor is not a string or null")
    return reply["items"], cursor or None


def iter_pages(
    fetch_page: FetchPage,
    *,
    approval: ReadApproval,
    source_id: str,
    run: PageRun,
    config: SourceConfig | None = None,
    since: Any = None,
    mark_of: Callable[[Any], Any] | None = None,
    cursor_of: Callable[[Any], Any] = _default_cursor,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
) -> Iterator[Any]:
    """Yield records page by page. `fetch_page(cursor, *, approval, source_id)` returns
    the parsed reply and must read through `safe_get`; the approval is therefore asked on
    every page and every retry, never cached for the run.

    Stops when a page has no cursor. Bounded by `max_pages`, a repeated-cursor check and a
    wall-clock deadline. The mark is proposed on `run` only after the last page; an
    interrupted generator proposes nothing.
    """
    cfg = config or SourceConfig()
    rng = rng or random.Random()
    budget = RetryBudget(cfg.retry_budget)
    limiter = RateLimiter(cfg.rate_per_s, clock, sleep)
    deadline_at = clock() + cfg.deadline_s
    cursor: str | None = None
    high = since
    while True:
        if clock() > deadline_at:
            raise RunDeadlineExceeded("run deadline passed")
        if run.pages >= cfg.max_pages:
            raise MaxPagesExceeded("page limit reached")
        reply = retry_page(
            lambda c=cursor: fetch_page(c, approval=approval, source_id=source_id),
            cfg,
            budget,
            sleep=sleep,
            rng=rng,
            clock=clock,
            deadline_at=deadline_at,
            limiter=limiter,
        )
        items, nxt = _check_shape(reply, cursor_of)
        run.pages += 1
        run.retries_left = budget.left
        for record in items:
            if mark_of is not None:
                value = mark_of(record)
                if high is None or value > high:
                    high = value
            yield record
        if nxt is None:
            break
        if nxt in run.seen_cursors:
            raise RepeatedCursor("server echoed a cursor it already sent")
        run.seen_cursors.add(nxt)
        cursor = nxt
    run.proposed_mark = high if mark_of is not None else None
    run.complete = True


@dataclass(frozen=True)
class SourceResult:
    records: list[Any]
    proposed_mark: Any
    pages: int


def run_source(
    fetch_page: FetchPage,
    *,
    approval: ReadApproval,
    source_id: str,
    since: Any = None,
    mark_of: Callable[[Any], Any] | None = None,
    **kw: Any,
) -> SourceResult:
    """Drain `iter_pages`. Raises on any refusal: a partial result is never returned."""
    run = PageRun()
    records = list(
        iter_pages(
            fetch_page,
            approval=approval,
            source_id=source_id,
            run=run,
            since=since,
            mark_of=mark_of,
            **kw,
        )
    )
    return SourceResult(records, run.proposed_mark, run.pages)


def api_fetch_page(
    base_url: str,
    policy: FetchPolicy,
    *,
    params: Mapping[str, str] | None = None,
    cursor_param: str = "cursor",
    auth_headers: Mapping[str, str] | None = None,
    resolver: Resolver | None = None,
) -> FetchPage:
    """A `fetch_page` over `safe_get`. The URL is code config plus the cursor as a query
    value; a cursor never becomes a path or a host."""

    def fetch_page(cursor: str | None, *, approval: ReadApproval, source_id: str) -> Any:
        query = dict(params or {})
        if cursor is not None:
            query[cursor_param] = cursor
        url = str(httpx.URL(base_url).copy_merge_params(query))
        got = safe_get(
            url,
            policy,
            approval=approval,
            source_id=source_id,
            resolver=resolver,
            auth_headers=auth_headers,
        )
        try:
            return json.loads(got.body)
        except ValueError:
            raise ReplyShapeError("reply is not JSON") from None

    return fetch_page
