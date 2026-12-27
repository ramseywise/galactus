"""Idempotency claims: one winner per key, the loser replays, an unreadable store refuses.

A stub provider counts calls; no model client is involved. The root conftest already
gives every test a private ``SPEND_DB_PATH``, which is where the claims table lives.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from idempotency import (
    ClaimInProgress,
    ClaimRefused,
    arun_idempotent,
    claim,
    complete,
    idempotent,
    release,
    run_idempotent,
    stored_response,
    touch,
)
from idempotency import claims


class StubProvider:
    def __init__(self) -> None:
        self.calls = 0
        self._lock = threading.Lock()

    def __call__(self) -> dict:
        with self._lock:
            self.calls += 1
        return {"answer": "paid"}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1_000_000.0]
    monkeypatch.setattr(claims, "_now", lambda: now[0])
    return now


@pytest.fixture(autouse=True)
def fast_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IDEMPOTENCY_WAIT_S", "3")


def test_concurrent_claim_of_one_key_has_one_winner() -> None:
    stub = StubProvider()
    barrier = threading.Barrier(8)
    results: list[object] = []

    def worker() -> None:
        barrier.wait()
        results.append(run_idempotent("k1", stub))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert stub.calls == 1
    assert results == [{"answer": "paid"}] * 8


async def test_loser_replays_stored_response() -> None:
    stub = StubProvider()

    async def work() -> dict:
        return stub()

    first = await arun_idempotent("k2", work)
    second = await arun_idempotent("k2", work)
    assert first == second == {"answer": "paid"}
    assert stub.calls == 1
    assert stored_response("k2") is not None


def test_stale_claim_is_taken_over_after_the_window(clock: list[float]) -> None:
    assert claim("k3", "dead-holder")
    assert not claim("k3", "newcomer")
    clock[0] += claims.stale_s() + 1
    assert claim("k3", "newcomer")


def test_a_live_claim_that_keeps_touching_is_never_taken_over(clock: list[float]) -> None:
    assert claim("k4", "slow-holder")
    for _ in range(5):
        clock[0] += claims.stale_s() / 2
        assert touch("k4", "slow-holder")
        assert not claim("k4", "newcomer")


def test_release_by_a_non_holder_is_refused_and_by_the_holder_frees_the_key() -> None:
    assert claim("k5", "a")
    assert release("k5", "b") is False
    assert not claim("k5", "c")
    assert release("k5", "a") is True
    assert claim("k5", "c")


def test_a_done_claim_cannot_be_released_and_replays() -> None:
    assert claim("k6", "a")
    assert complete("k6", "a", '{"x": 1}')
    assert complete("k6", "a", '{"x": 2}') is False
    assert release("k6", "a") is False
    assert stored_response("k6") == '{"x": 1}'
    assert not claim("k6", "b")


def test_a_failed_winner_releases_so_a_retry_runs() -> None:
    stub = StubProvider()

    def boom() -> dict:
        raise RuntimeError("provider failed")

    with pytest.raises(RuntimeError):
        run_idempotent("k7", boom)
    assert run_idempotent("k7", stub) == {"answer": "paid"}
    assert stub.calls == 1


def test_a_loser_times_out_with_in_progress_while_the_winner_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("IDEMPOTENCY_WAIT_S", "0.5")
    assert claim("k8", "winner")
    stub = StubProvider()
    with pytest.raises(ClaimInProgress) as exc:
        run_idempotent("k8", stub)
    assert exc.value.status_code == 409
    assert stub.calls == 0


@pytest.fixture
def unreadable_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    blocker = tmp_path / "a_file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("SPEND_DB_PATH", str(blocker / "idem.sqlite"))


def test_unreadable_store_refuses_with_zero_provider_calls(unreadable_store: None) -> None:
    stub = StubProvider()
    with pytest.raises(ClaimRefused) as exc:
        run_idempotent("k9", stub)
    assert exc.value.status_code == 503
    assert exc.value.code == "idempotency_unavailable"
    assert stub.calls == 0


def test_break_it_a_fail_open_claim_runs_unclaimed_and_is_caught(unreadable_store: None) -> None:
    """The refusal test has teeth: a claim that swallows the store error calls the stub."""

    def fail_open(key: str, work):
        try:
            return run_idempotent(key, work)
        except ClaimRefused:
            return work()

    stub = StubProvider()
    fail_open("k10", stub)
    assert stub.calls == 1  # the shape the real test forbids (it asserts 0)


def _app(stub: StubProvider) -> TestClient:
    app = FastAPI()

    @app.post("/paid")
    @idempotent
    async def paid(http_request: Request) -> dict:
        return stub()

    @app.exception_handler(ClaimRefused)
    async def refused(request: Request, exc: ClaimRefused):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=exc.status_code, content={"detail": exc.code})

    return TestClient(app)


def test_decorator_runs_once_per_header_and_every_time_without_one() -> None:
    stub = StubProvider()
    client = _app(stub)
    a = client.post("/paid", headers={"Idempotency-Key": "abc"})
    b = client.post("/paid", headers={"Idempotency-Key": "abc"})
    assert a.json() == b.json() == {"answer": "paid"}
    assert stub.calls == 1
    client.post("/paid")
    client.post("/paid")
    assert stub.calls == 3  # no header: opt-in per request, no claim


def test_decorator_answers_503_when_the_store_is_unreadable(unreadable_store: None) -> None:
    stub = StubProvider()
    resp = _app(stub).post("/paid", headers={"Idempotency-Key": "abc"})
    assert resp.status_code == 503
    assert resp.json() == {"detail": "idempotency_unavailable"}
    assert stub.calls == 0


def test_async_and_sync_share_one_table() -> None:
    stub = StubProvider()
    run_idempotent("shared", stub)

    async def never() -> dict:
        raise AssertionError("the replay must not run the work")

    assert asyncio.run(arun_idempotent("shared", never)) == {"answer": "paid"}
