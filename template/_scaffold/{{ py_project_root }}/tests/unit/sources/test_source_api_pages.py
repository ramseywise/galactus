from __future__ import annotations

import inspect
import json

import pytest

from core.outbound.testing import HOST, Resolver, http_response
from core.sources import api
from core.sources.api import (
    MaxPagesExceeded,
    PageRun,
    RepeatedCursor,
    ReplyShapeError,
    RetriesExhausted,
    RunDeadlineExceeded,
    SourceConfig,
    api_fetch_page,
    iter_pages,
    run_source,
)


def paged(replies):
    seq = list(replies)
    calls = []

    def fetch(cursor, *, approval, source_id):
        calls.append(cursor)
        approval.verdict(source_id, "h", "/p")
        return seq.pop(0)

    fetch.calls = calls
    return fetch


def page(items, nxt=None):
    return {"items": items, "next_cursor": nxt}


def kw(approval, clock, rng, **extra):
    return dict(approval=approval, source_id="s", clock=clock, sleep=clock.sleep, rng=rng, **extra)


def test_walks_pages_and_proposes_mark(approval, clock, rng):
    f = paged([page([{"t": 1}, {"t": 5}], "a"), page([{"t": 3}])])
    res = run_source(f, since=2, mark_of=lambda r: r["t"], **kw(approval, clock, rng))
    assert [r["t"] for r in res.records] == [1, 5, 3]
    assert res.proposed_mark == 5 and res.pages == 2
    assert f.calls == [None, "a"]


def test_mark_never_lower_than_since(approval, clock, rng):
    res = run_source(
        paged([page([{"t": 1}])]), since=9, mark_of=lambda r: r["t"], **kw(approval, clock, rng)
    )
    assert res.proposed_mark == 9


def test_partial_run_proposes_nothing(approval, clock, rng):
    run = PageRun()
    gen = iter_pages(
        paged([page([{"t": 1}], "a"), page([])]),
        run=run,
        mark_of=lambda r: r["t"],
        **kw(approval, clock, rng),
    )
    next(gen)
    gen.close()
    assert run.proposed_mark is None and not run.complete


def test_echoed_cursor_stops(approval, clock, rng):
    f = paged([page([], "a"), page([], "a"), page([])])
    with pytest.raises(RepeatedCursor):
        run_source(f, **kw(approval, clock, rng))


def test_max_pages(approval, clock, rng):
    f = paged([page([], str(i)) for i in range(10)])
    with pytest.raises(MaxPagesExceeded):
        run_source(f, config=SourceConfig(max_pages=3), **kw(approval, clock, rng))


def test_slow_drip_hits_deadline(approval, clock, rng):
    def fetch(cursor, *, approval, source_id):
        clock.now += 40
        return page([1], str((cursor or "") + "x"))

    with pytest.raises(RunDeadlineExceeded):
        run_source(
            fetch, config=SourceConfig(deadline_s=100, rate_per_s=1000), **kw(approval, clock, rng)
        )


@pytest.mark.parametrize(
    "bad", [[], {"items": "x", "next_cursor": None}, {"items": []}, {"items": [], "next_cursor": 5}]
)
def test_unexpected_reply_shape_raises(approval, clock, rng, bad):
    with pytest.raises(ReplyShapeError):
        run_source(paged([bad]), **kw(approval, clock, rng))


def test_signatures_carry_no_requester():
    for fn in (iter_pages, run_source, api_fetch_page):
        assert "requester_id" not in inspect.signature(fn).parameters


def test_end_to_end_through_safe_get(approval, clock, rng, policy, backend_for):
    bodies = [json.dumps(page([{"t": 1}], "c2")).encode(), json.dumps(page([{"t": 2}])).encode()]
    backend = backend_for(lambda host, req: http_response(200, bodies.pop(0)))
    fetch = api_fetch_page(
        f"https://{HOST}/v1/items", policy, params={"limit": "1"}, resolver=Resolver()
    )
    res = run_source(fetch, mark_of=lambda r: r["t"], **kw(approval, clock, rng))
    assert res.proposed_mark == 2 and len(res.records) == 2
    assert "cursor=c2" in backend.requests[1]
    assert set(backend.connects) == {"93.184.216.34"}


def test_retry_through_safe_get_exhausts_to_refusal(approval, clock, rng, policy, backend_for):
    backend_for(lambda host, req: http_response(503, b""))
    fetch = api_fetch_page(f"https://{HOST}/v1/items", policy, resolver=Resolver())
    with pytest.raises(RetriesExhausted):
        run_source(fetch, config=SourceConfig(max_attempts=2), **kw(approval, clock, rng))


def test_slow_store_latency_is_additive(approval, clock, rng, policy, backend_for):
    """A slow approval read counts against the run deadline; nothing is cached to hide it."""

    class Slow:
        def verdict(self, source_id, host, path):
            clock.now += 60
            return "approved"

    n = iter(range(100))
    backend_for(lambda host, req: http_response(200, json.dumps(page([1], f"n{next(n)}")).encode()))
    fetch = api_fetch_page(f"https://{HOST}/v1/items", policy, resolver=Resolver())
    with pytest.raises(RunDeadlineExceeded):
        run_source(
            fetch,
            approval=Slow(),
            source_id="s",
            clock=clock,
            sleep=clock.sleep,
            rng=rng,
            config=SourceConfig(deadline_s=100, rate_per_s=1000),
        )
    assert api  # module imported through its public path
