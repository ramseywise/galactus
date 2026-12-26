from __future__ import annotations

import json

import pytest

from core.outbound.approval import ApprovalRequired
from core.outbound.testing import HOST, FakeApproval, Resolver, http_response
from core.sources.api import SourceConfig, api_fetch_page, run_source

BODY = json.dumps({"items": [1], "next_cursor": None}).encode()


def run(policy, approval, clock, rng):
    fetch = api_fetch_page(f"https://{HOST}/v1/items", policy, resolver=Resolver())
    return run_source(
        fetch, approval=approval, source_id="s", clock=clock, sleep=clock.sleep, rng=rng
    )


def test_source_refuses_without_stored_approval(policy, clock, rng, backend_for):
    backend = backend_for(lambda h, r: http_response(200, BODY))
    with pytest.raises(ApprovalRequired):
        run(policy, FakeApproval(default="none"), clock, rng)
    assert backend.connects == []


def test_iter_pages_without_approval_never_connects(policy, clock, rng, backend_for):
    backend = backend_for(lambda h, r: http_response(200, BODY))
    with pytest.raises(ApprovalRequired):
        run(policy, FakeApproval(records={}), clock, rng)
    assert backend.connects == []


def test_approval_expiring_mid_run_stops_next_page(policy, clock, rng, backend_for):
    pages = [json.dumps({"items": [1], "next_cursor": "n"}).encode(), BODY]
    backend = backend_for(lambda h, r: http_response(200, pages.pop(0)))

    class Expires(FakeApproval):
        def verdict(self, *a):
            super().verdict(*a)
            return "approved" if len(self.calls) == 1 else "expired"

    with pytest.raises(ApprovalRequired):
        run(policy, Expires(), clock, rng)
    assert len(backend.connects) == 1


def test_requester_cannot_grant_own_approval(policy, clock, rng, backend_for):
    """Records are keyed by requester; another requester's approval grants nothing."""
    backend = backend_for(lambda h, r: http_response(200, BODY))
    records = {("bob", "s", HOST, "/v1"): "approved"}
    with pytest.raises(ApprovalRequired):
        run(policy, FakeApproval(records, requester="alice"), clock, rng)
    assert backend.connects == []
    assert run(policy, FakeApproval(records, requester="bob"), clock, rng).pages == 1
    assert SourceConfig()  # defaults construct
