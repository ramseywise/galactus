# ruff: noqa: RUF059, F841, C408
import threading

import pytest

from jobs import store as st
from jobs.jobqueue import LocalQueue
from jobs.settings import JobSettings, Refused
from jobs.worker import Permanent, Retryable, Worker, backoff_s, check_start


def settings(**kw):
    base = dict(
        queue_backend="local",
        visibility_timeout_s=60.0,
        max_receives=3,
        backoff_base_s=5.0,
        backoff_cap_s=300.0,
        stale_after_s=900.0,
    )
    base.update(kw)
    return JobSettings(**base)


def make(clock, handler, s=None, queue=None, store=None):
    s = s or settings()
    queue = queue or LocalQueue(max_receives=None, clock=clock)
    store = store or st.MemoryJobStore(clock)
    return Worker(queue, store, handler, s), queue, store


def add(store, queue, jid="j1", status=st.QUEUED):
    store.create_if_absent(st.Job(id=jid, owner="o", kind="k", payload={}, status=status))
    queue.send(jid)


def drain(w, clock, step=1.0, max_iter=2000):
    for _ in range(max_iter):
        w.run_once()
        clock.advance(step)


def test_same_message_delivered_twice_has_one_effect(clock):
    effects = []
    w, q, s = make(clock, lambda j: effects.append(j.id) or "ok")
    add(s, q)
    q.send("j1")
    assert w.handle(q.receive(60)) == "done"
    assert w.handle(q.receive(60)) == "already_finished"
    assert effects == ["j1"] and q.depth() == 0


def test_crash_after_effect_before_ack_redelivers_without_rerun(clock):
    calls = []
    w, q, s = make(clock, lambda j: calls.append(1) or "ok")
    add(s, q)
    m = q.receive(60)
    a = s.claim("j1", 900)
    s.finish("j1", st.DONE, None, a)  # effect and finish written, ack skipped
    clock.advance(61)
    assert w.handle(q.receive(60)) == "already_finished"
    assert calls == [] and q.depth() == 0


def test_in_flight_job_is_left_alone(clock):
    w, q, s = make(clock, lambda j: "ok")
    add(s, q)
    s.claim("j1", 900)
    assert w.handle(q.receive(60)) == "not_claimable"
    assert q.depth() == 1


def test_poison_message_reaches_dead_letter_after_receive_limit(clock):
    calls = []

    def h(j):
        calls.append(1)
        raise Retryable()

    w, q, s = make(clock, h)
    add(s, q)
    drain(w, clock, step=400)
    assert len(calls) == 3
    assert s.get("j1").status == st.DEAD
    assert q.dead == ["j1"]


def test_backoff_is_bounded_for_any_receive_count(rng):
    for n in range(1, 100001, 997):
        d = backoff_s(n, 5.0, 300.0, rng)
        assert 0 <= d <= 300.0
    assert backoff_s(10**6, 5.0, 300.0, rng) <= 300.0


def test_backoff_grows_then_caps(rng):
    assert 2.5 <= backoff_s(1, 5, 300, rng) <= 5
    assert 5 <= backoff_s(2, 5, 300, rng) <= 10
    assert 150 <= backoff_s(20, 5, 300, rng) <= 300


def test_check_start_refuses_unset_visibility_timeout():
    with pytest.raises(Refused):
        check_start(settings(visibility_timeout_s=None), 60)


def test_check_start_refuses_timeout_under_handler_limit():
    with pytest.raises(Refused):
        check_start(settings(visibility_timeout_s=70), 60)
    check_start(settings(visibility_timeout_s=90), 60)


def test_non_retryable_marks_failed_and_acks(clock):
    def h(j):
        raise Permanent()

    w, q, s = make(clock, h)
    add(s, q)
    assert w.handle(q.receive(60)) == "failed"
    assert s.get("j1").status == st.FAILED and q.depth() == 0


def test_permanent_fails_once_with_no_retry(clock):
    calls = []

    def h(j):
        calls.append(1)
        raise Permanent()

    w, q, s = make(clock, h)
    add(s, q)
    drain(w, clock, 400, 20)
    assert len(calls) == 1


def test_unexpected_exception_text_not_stored(clock):
    def h(j):
        raise ValueError("secret-token-123")

    w, q, s = make(clock, h)
    add(s, q)
    w.handle(q.receive(60))
    assert "secret" not in (s.get("j1").last_error_code or "")


def test_unclassified_exception_is_retried_then_dead_lettered(clock):
    calls = []

    def h(j):
        calls.append(1)
        raise RuntimeError("x")

    w, q, s = make(clock, h)
    add(s, q)
    drain(w, clock, 400)
    assert len(calls) == 3 and s.get("j1").status == st.DEAD and q.dead == ["j1"]


def test_run_stops_after_message_in_hand(clock):
    stop = threading.Event()

    def h(j):
        stop.set()
        return "ok"

    w, q, s = make(clock, h)
    w.handler_timeout_s = 10
    add(s, q)
    add(s, q, "j2")
    w.run(stop)
    assert s.get("j1").status == st.DONE and s.get("j2").status == st.QUEUED


def test_unknown_job_is_not_acked(clock):
    w, q, s = make(clock, lambda j: "ok")
    q.send("ghost")
    assert w.handle(q.receive(60)) == "unknown_job"
    assert q.depth() == 1 and w.unknown_count == 1
    clock.advance(61)
    assert q.receive(60).job_id == "ghost"


def test_two_stores_never_lose_a_job(clock):
    api_store = st.MemoryJobStore(clock)
    w, q, s = make(clock, lambda j: "ok", store=st.MemoryJobStore(clock))
    api_store.create_if_absent(st.Job(id="j1", owner="o", kind="k", payload={}))
    q.send("j1")
    drain(w, clock, 70, 30)
    assert q.dead == ["j1"] and q.depth() == 0
    assert api_store.get("j1").status != st.DONE


def test_worker_refuses_memory_store_on_sqs(clock):
    s = settings(queue_backend="sqs", queue_url="u", dead_letter_url="d", region="r")
    with pytest.raises(Refused, match="shared with the API"):
        check_start(s, 10, st.MemoryJobStore())


def test_retry_budget_matches_the_documented_sum():
    assert JobSettings().retry_budget_s() == 615.0


def test_retry_budget_covers_a_five_minute_outage(clock, rng):
    s = settings(max_receives=8)
    start = clock()

    def h(j):
        if clock() - start < 300:
            raise Retryable()
        return "ok"

    w, q, st_ = make(clock, h, s=s)
    w._rng = rng
    add(st_, q)
    drain(w, clock, 1.0, 700)
    assert st_.get("j1").status == st.DONE


def test_a_message_that_keeps_crashing_the_worker_is_dead_lettered(clock):
    s = settings(max_receives=3)
    q = LocalQueue(max_receives=None, clock=clock)
    st_ = st.MemoryJobStore(clock)
    w = Worker(q, st_, lambda j: "ok", s)
    add(st_, q)
    for _ in range(4):  # received but never handled: no attempt recorded
        m = q.receive(10)
        clock.advance(11)
    assert m.receive_count == 4
    # the worker sees the 5th? re-receive and hand to the worker: count 5 > 3
    m = q.receive(10)
    assert w.handle(m) == "dead_lettered"
    assert st_.get("j1").status == st.DEAD and q.dead == ["j1"]


def test_stale_running_job_is_reclaimed(clock):
    s = st.MemoryJobStore(clock)
    s.create_if_absent(st.Job(id="a", owner="o", kind="k", payload={}, status=st.QUEUED))
    assert s.claim("a", 900) == 1
    clock.advance(901)
    assert s.claim("a", 900) == 2


def test_fresh_running_job_is_not_reclaimed(clock):
    s = st.MemoryJobStore(clock)
    s.create_if_absent(st.Job(id="a", owner="o", kind="k", payload={}, status=st.QUEUED))
    s.claim("a", 900)
    clock.advance(10)
    assert s.claim("a", 900) is None


def test_stale_finisher_does_not_overwrite_the_new_attempt(clock):
    s = st.MemoryJobStore(clock)
    s.create_if_absent(st.Job(id="a", owner="o", kind="k", payload={}, status=st.QUEUED))
    a1 = s.claim("a", 900)
    clock.advance(901)
    a2 = s.claim("a", 900)
    assert s.finish("a", st.DONE, None, a1) is False
    assert s.get("a").status == st.IN_FLIGHT
    assert s.finish("a", st.DONE, None, a2) is True


def test_check_start_refuses_stale_after_under_handler_timeout():
    with pytest.raises(Refused):
        check_start(settings(stale_after_s=60), 60)


def test_check_start_refuses_unconfigured_sqs():
    with pytest.raises(Refused, match="JOBS_QUEUE_URL"):
        check_start(settings(queue_backend="sqs"), 10)


def test_unset_backend_refuses():
    with pytest.raises(Refused):
        check_start(JobSettings(), None)


def test_worker_that_loses_the_claim_does_not_ack(clock):
    w, q, s = make(clock, lambda j: "ok")
    add(s, q)
    m = q.receive(60)
    s.claim("j1", 900)  # another worker wins
    assert w.handle(m) == "not_claimable" and q.depth() == 1


def test_worker_does_not_ack_a_message_for_a_dead_row(clock):
    w, q, s = make(clock, lambda j: "ok")
    add(s, q, status=st.DEAD)
    assert w.handle(q.receive(60)) == "dead_row_left"
    assert q.depth() == 1
