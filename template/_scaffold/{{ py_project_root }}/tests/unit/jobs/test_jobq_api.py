# ruff: noqa: RUF059, F841
import json

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from jobs import store as st
from jobs.api import MemoryRateLimiter, build_router
from jobs.jobqueue import LocalQueue
from jobs.settings import JobSettings, Refused

S = JobSettings(
    queue_backend="local", visibility_timeout_s=60.0, max_payload_bytes=100, enqueue_per_minute=3
)


async def user(x_user: str = Header(default="alice")):
    return x_user


async def no_auth():
    raise HTTPException(503, "Auth is not configured")


class BrokenLimiter:
    def allow(self, key, per_minute):
        raise RuntimeError("cannot read")


def app(clock, *, queue="default", limiter="default", settings=S, dep=user):
    q = LocalQueue(clock=clock) if queue == "default" else queue
    store = st.MemoryJobStore(clock)
    lim = MemoryRateLimiter(clock) if limiter == "default" else limiter
    a = FastAPI()
    a.include_router(
        build_router(queue=q, store=store, settings=settings, user_dep=dep, limiter=lim)
    )
    return TestClient(a), q, store


def post(c, body=None, headers=None):
    return c.post(
        "/jobs",
        content=json.dumps(body or {"kind": "k", "payload": {"a": 1}}),
        headers=headers or {},
    )


def test_enqueue_returns_202_and_status(clock):
    c, q, s = app(clock)
    r = post(c)
    assert r.status_code == 202
    got = c.get(f"/jobs/{r.json()['id']}")
    assert got.status_code == 200 and got.json()["status"] == "queued"


def test_enqueue_refuses_when_limiter_cannot_answer(clock):
    c, q, s = app(clock, limiter=BrokenLimiter())
    assert post(c).status_code == 503
    assert len(s) == 0 and q.depth() == 0


def test_enqueue_refuses_when_queue_unconfigured_and_writes_nothing(clock):
    c, q, s = app(clock, queue=None)
    assert post(c).status_code == 503 and len(s) == 0


def test_enqueue_refuses_when_auth_unavailable(clock):
    c, q, s = app(clock, dep=no_auth)
    assert post(c).status_code == 503 and len(s) == 0


def test_send_failure_marks_failed_and_503_without_exception_text(clock):
    class Bad(LocalQueue):
        def send(self, job_id):
            raise RuntimeError("secret-endpoint")

    c, q, s = app(clock, queue=Bad(clock=clock))
    r = post(c)
    assert r.status_code == 503 and "secret" not in r.text
    (job,) = s._jobs.values()
    assert job.status == st.ENQUEUE_FAILED


def test_body_owner_field_is_rejected_422(clock):
    c, q, s = app(clock)
    r = post(c, {"kind": "k", "payload": {}, "owner": "bob"})
    assert r.status_code == 422 and len(s) == 0


def test_job_owner_is_the_session_owner(clock):
    c, q, s = app(clock)
    post(c, headers={"x-user": "carol"})
    (job,) = s._jobs.values()
    assert job.owner == "carol"


def test_status_of_another_owners_job_is_404(clock):
    c, q, s = app(clock)
    jid = post(c, headers={"x-user": "alice"}).json()["id"]
    assert c.get(f"/jobs/{jid}", headers={"x-user": "bob"}).status_code == 404


def test_status_of_unknown_job_is_404_with_the_same_body(clock):
    c, q, s = app(clock)
    jid = post(c).json()["id"]
    other = c.get(f"/jobs/{jid}", headers={"x-user": "bob"})
    unknown = c.get("/jobs/nope", headers={"x-user": "bob"})
    assert other.status_code == unknown.status_code == 404 and other.json() == unknown.json()


def test_queue_message_carries_only_job_id(clock):
    c, q, s = app(clock)
    jid = post(c).json()["id"]
    m = q.receive(10)
    assert m.job_id == jid and set(vars(m)) == {"job_id", "handle", "receive_count"}


def test_payload_over_cap_declared_length_413_without_row(clock):
    c, q, s = app(clock)
    r = post(c, {"kind": "k", "payload": {"a": "x" * 200}})
    assert r.status_code == 413 and len(s) == 0


def test_payload_over_cap_without_header_abandoned_at_cap(clock):
    c, q, s = app(clock)

    def gen():
        yield b'{"kind":"k","payload":{"a":"'
        yield "é".encode() * 80  # 160 bytes, 80 characters
        yield b'"}}'

    r = c.post("/jobs", content=gen())
    assert r.status_code == 413 and len(s) == 0


def test_payload_at_cap_accepted(clock):
    c, q, s = app(clock)
    body = json.dumps({"kind": "k", "payload": {"a": ""}})
    pad = "x" * (100 - len(body))
    raw = json.dumps({"kind": "k", "payload": {"a": pad}})
    assert len(raw.encode()) == 100
    assert c.post("/jobs", content=raw).status_code == 202


def test_idempotency_key_same_body_returns_same_job(clock):
    c, q, s = app(clock)
    a = post(c, headers={"Idempotency-Key": "k1"})
    b = post(c, headers={"Idempotency-Key": "k1"})
    assert a.json()["id"] == b.json()["id"] and b.status_code == 200 and q.depth() == 1


def test_idempotency_key_different_body_409(clock):
    c, q, s = app(clock)
    post(c, headers={"Idempotency-Key": "k1"})
    r = post(c, {"kind": "other", "payload": {}}, headers={"Idempotency-Key": "k1"})
    assert r.status_code == 409


def test_idempotency_key_scoped_by_owner(clock):
    c, q, s = app(clock)
    a = post(c, headers={"Idempotency-Key": "k1", "x-user": "a"})
    b = post(c, headers={"Idempotency-Key": "k1", "x-user": "b"})
    assert a.json()["id"] != b.json()["id"]


def test_status_reply_has_no_payload_or_owner(clock):
    c, q, s = app(clock)
    jid = post(c).json()["id"]
    assert set(c.get(f"/jobs/{jid}").json()) == {
        "id",
        "kind",
        "status",
        "attempts",
        "last_error_code",
    }


def test_every_route_declares_the_auth_dependency(clock):
    c, q, s = app(clock)
    router = build_router(queue=q, store=s, settings=S, user_dep=user, limiter=MemoryRateLimiter())
    assert router.routes
    for route in router.routes:
        calls = [d.call for d in route.dependant.dependencies]
        assert user in calls, route.path


def test_rate_limit_429_after_limit(clock):
    c, q, s = app(clock)
    codes = [post(c).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429]


def test_same_key_after_a_failed_send_sends_again(clock):
    class Flaky(LocalQueue):
        fail = True

        def send(self, job_id):
            if self.fail:
                raise RuntimeError("x")
            super().send(job_id)

    q = Flaky(clock=clock)
    c, _, s = app(clock, queue=q)
    assert post(c, headers={"Idempotency-Key": "k"}).status_code == 503
    q.fail = False
    r = post(c, headers={"Idempotency-Key": "k"})
    assert r.status_code == 202 and q.depth() == 1


def test_same_key_after_a_crash_between_row_and_send_sends_again(clock):
    c, q, s = app(clock)
    owner_id = __import__("jobs.api", fromlist=["x"]).job_id_for("alice", "k")
    from jobs.api import _body_hash

    s.create_if_absent(
        st.Job(
            id=owner_id,
            owner="alice",
            kind="k",
            payload={"a": 1},
            request_hash=_body_hash("k", {"a": 1}),
        )
    )
    clock.advance(1000)
    r = post(c, headers={"Idempotency-Key": "k"})
    assert r.status_code == 202 and q.depth() == 1


def test_same_key_on_a_queued_job_does_not_send_twice(clock):
    c, q, s = app(clock)
    for _ in range(3):
        post(c, headers={"Idempotency-Key": "k"})
    assert q.depth() == 1


def test_build_router_without_a_limiter_refuses(clock):
    with pytest.raises(Refused):
        build_router(
            queue=LocalQueue(), store=st.MemoryJobStore(), settings=S, user_dep=user, limiter=None
        )


def test_limiter_that_cannot_be_read_refuses_the_enqueue(clock):
    c, q, s = app(clock, limiter=BrokenLimiter())
    assert post(c).status_code == 503


def test_unset_backend_refuses_in_build_router(clock):
    with pytest.raises(Refused):
        build_router(
            queue=LocalQueue(),
            store=st.MemoryJobStore(),
            settings=JobSettings(),
            user_dep=user,
            limiter=MemoryRateLimiter(),
        )


def test_status_limiter_error_fails_open(clock):
    c, q, s = app(clock)
    jid = post(c).json()["id"]
    c2, q2, s2 = app(clock, limiter=BrokenLimiter())
    s2.create_if_absent(st.Job(id="x", owner="alice", kind="k", payload={}))
    assert c2.get("/jobs/x").status_code == 200
