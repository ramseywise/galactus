"""The bracket around a paid call: reserve, hold, settle or release. Stub provider only.

No Anthropic client is imported and nothing here can reach the network. The model name
``stub-model`` has no price, so every estimate comes from ``SPEND_ESTIMATE_USD``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from spend import (
    DuplicateRequest,
    SpendCapReached,
    SpendUnavailable,
    apaid_call,
    ledger,
    paid_call,
    request_scope,
)

Rows = Callable[[], list[tuple[str, float]]]
USAGE = SimpleNamespace(input_tokens=10, output_tokens=5)


@pytest.fixture(autouse=True)
def _ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPEND_CAP_USD", "1.0")
    monkeypatch.setenv("SPEND_ESTIMATE_USD", "0.4")
    monkeypatch.setenv("SPEND_HEARTBEAT_S", "0.05")


class Stub:
    def __init__(self) -> None:
        self.calls = 0

    def send(self) -> SimpleNamespace:
        self.calls += 1
        return SimpleNamespace(usage=USAGE)


def _call() -> paid_call:
    return paid_call("stub-model", "system", [{"role": "user", "content": "hi"}], None, 100)


def _acall() -> apaid_call:
    return apaid_call("stub-model", "system", [{"role": "user", "content": "hi"}], None, 100)


def _wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_unset_cap_refuses_and_the_stub_is_never_called(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPEND_CAP_USD")
    stub = Stub()
    with pytest.raises(SpendUnavailable) as caught, _call() as call:
        call.mark_sent()
        stub.send()
    assert caught.value.code == "spend_unavailable"
    assert stub.calls == 0


def test_estimate_past_the_cap_refuses_with_its_own_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPEND_CAP_USD", "0.1")
    stub = Stub()
    with pytest.raises(SpendCapReached) as caught, _call() as call:
        call.mark_sent()
        stub.send()
    assert caught.value.code == "spend_cap_reached"
    assert stub.calls == 0


def test_success_settles_once_at_the_estimate_when_unpriced(rows: Rows) -> None:
    stub = Stub()
    with _call() as call:
        call.mark_sent()
        response = stub.send()
        call.record("stub-model", response.usage)
    assert rows() == [("settled", 0.4)]
    assert stub.calls == 1


def test_raise_before_send_releases_once(rows: Rows) -> None:
    with pytest.raises(RuntimeError), _call():
        raise RuntimeError("our own code failed before the request left")
    assert rows() == [("released", 0.4)]
    assert ledger.total_usd() == 0.0


def test_raise_after_send_settles_at_the_estimate(rows: Rows) -> None:
    stub = Stub()
    with pytest.raises(RuntimeError), _call() as call:
        call.mark_sent()
        stub.send()
        raise RuntimeError("the SDK failed somewhere after the request left")
    assert rows() == [("settled", 0.4)]


@pytest.mark.asyncio
async def test_async_raise_after_send_settles_at_the_estimate(rows: Rows) -> None:
    with pytest.raises(RuntimeError):
        async with _acall() as call:
            call.mark_sent()
            raise RuntimeError("connection dropped mid-stream")
    assert rows() == [("settled", 0.4)]


@pytest.mark.asyncio
async def test_cancel_after_send_settles_at_estimate(rows: Rows) -> None:
    """A cancelled request may already be billed: it settles, it does not release."""
    started = asyncio.Event()

    async def request() -> None:
        async with _acall() as call:
            call.mark_sent()
            started.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(request())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rows() == [("settled", 0.4)]


@pytest.mark.asyncio
async def test_break_it_a_bracket_that_releases_on_cancel_would_free_a_billed_call(
    rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check above has teeth: a release-on-cancel bracket leaves nothing counted."""
    monkeypatch.setattr(apaid_call, "finish", lambda self, failed: setattr(self, "pending", None))
    started = asyncio.Event()

    async def request() -> None:
        async with _acall() as call:
            call.mark_sent()
            started.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(request())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rows() == [("released", 0.4)]  # what the safe bracket must never produce


def test_settle_failure_keeps_the_reservation_and_returns_the_response(
    rows: Rows, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = ledger.settle
    state = {"fail": True}

    def flaky(request_id: str, actual: float) -> bool:
        if state["fail"]:
            raise SpendUnavailable("store went away")
        return real(request_id, actual)

    monkeypatch.setattr(ledger, "settle", flaky)
    stub = Stub()
    with caplog.at_level("WARNING"), _call() as call:
        call.mark_sent()
        response = stub.send()
        call.record("stub-model", response.usage)
    assert response.usage is USAGE  # the paid response is returned, not lost
    assert rows() == [("open", 0.4)]  # still counted, still heartbeating
    assert any(r.getMessage() == "spend_settle_failed" for r in caplog.records)
    state["fail"] = False
    assert _wait_for(lambda: rows() == [("settled", 0.4)])  # test_settle_retried_until_success


@pytest.mark.asyncio
async def test_settle_retry_survives_cancel(rows: Rows, monkeypatch: pytest.MonkeyPatch) -> None:
    """The retry is not a child of the request: cancelling the request does not stop it."""
    real = ledger.settle
    state = {"fail": True}

    def flaky(request_id: str, actual: float) -> bool:
        if state["fail"]:
            raise SpendUnavailable("store went away")
        return real(request_id, actual)

    monkeypatch.setattr(ledger, "settle", flaky)
    settle_failed = asyncio.Event()

    async def request() -> None:
        async with _acall() as call:
            call.mark_sent()
            call.record("stub-model", USAGE)
        settle_failed.set()  # the bracket exited: its settle failed, the row is still open
        await asyncio.sleep(30)

    task = asyncio.create_task(request())
    await settle_failed.wait()
    task.cancel()  # the request is gone; the settle has not landed
    await asyncio.gather(task, return_exceptions=True)
    assert rows() == [("open", 0.4)]
    state["fail"] = False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while rows() != [("settled", 0.4)] and loop.time() < deadline:
        await asyncio.sleep(0.05)
    assert rows() == [("settled", 0.4)]


def test_duplicate_call_id_refuses(rows: Rows) -> None:
    """#81 (a): a retried request reserves the same ids and makes no second paid call."""
    stub = Stub()
    for attempt in range(2):
        with request_scope("req-7"):
            try:
                with _call() as call:
                    call.mark_sent()
                    call.record("stub-model", stub.send().usage)
            except DuplicateRequest as exc:
                assert attempt == 1
                assert exc.code == "duplicate_request"
                assert exc.status_code == 409
    assert stub.calls == 1
    assert rows() == [("settled", 0.4)]


def test_tool_loop_reserves_per_turn() -> None:
    """Three turns make three reservations; a cap that fits two refuses the third."""
    stub = Stub()
    with request_scope("req-8"):
        for turn in range(3):
            try:
                with _call() as call:
                    call.mark_sent()
                    call.record("stub-model", stub.send().usage)
            except SpendCapReached:
                assert turn == 2
    assert stub.calls == 2


def test_concurrent_calls_hold_separate_reservations(rows: Rows) -> None:
    barrier = threading.Barrier(2)
    done: list[str] = []

    def worker() -> None:
        barrier.wait()
        with _call() as call:
            call.mark_sent()
            call.record("stub-model", USAGE)
        done.append("ok")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert done == ["ok", "ok"]
    assert sorted(rows()) == [("settled", 0.4), ("settled", 0.4)]
