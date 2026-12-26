from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from core.outbound import bridge as b
from core.outbound.approval import ApprovalRequired


def rec(**over):
    args = {"source_id": "s", "host": "h", "path_prefix": "/v1"} | over
    return SimpleNamespace(args=json.dumps(args), requester_id="alice")


def evaluate(record, *, now, requester_id):
    return "approved"


class Store:
    def __init__(self, record=None, delay=0.0, boom=False):
        self.record, self.delay, self.boom = record, delay, boom

    async def get(self, _id):
        if self.boom:
            raise OSError("db down")
        await asyncio.sleep(self.delay)
        return self.record


@pytest.fixture
def bridge():
    br = b.AsyncVerdictBridge(timeout_s=0.3)
    yield br
    br.close()


def adapter(store, bridge, requester="alice"):
    return b.StoreReadApproval(
        store, bridge, requester_id=requester, approval_id="a", evaluate=evaluate, now=lambda: 0
    )


def test_store_through_bridge(bridge):
    ad = adapter(Store(rec()), bridge)
    assert ad.verdict("s", "h", "/v1/items") == "approved"
    assert ad.verdict("s", "h", "/v10") == "denied"
    assert ad.verdict("s", "other", "/v1") == "denied"


def test_requester_binding(bridge):
    store = Store(rec())
    assert adapter(store, bridge, "alice").verdict("s", "h", "/v1") == "approved"
    assert adapter(store, bridge, "bob").verdict("s", "h", "/v1") == "denied"


def test_missing_record_is_denied(bridge):
    assert adapter(Store(None), bridge).verdict("s", "h", "/v1") == "denied"


def test_bridge_refused_inside_running_loop(bridge):
    async def go():
        return adapter(Store(rec()), bridge).verdict("s", "h", "/v1")

    with pytest.raises(b.BridgeInEventLoop):
        asyncio.run(go())


def test_bridge_timeout_refuses(bridge):
    with pytest.raises(ApprovalRequired):
        adapter(Store(rec(), delay=2), bridge).verdict("s", "h", "/v1")


def test_bridge_store_error_refuses(bridge):
    with pytest.raises(ApprovalRequired):
        adapter(Store(boom=True), bridge).verdict("s", "h", "/v1")


def test_unwired_approval_refuses():
    b.set_approval_factory(None)
    with pytest.raises(ApprovalRequired):
        b.approval_for(object())
