# ruff: noqa: RUF059
from jobs import store as st
from jobs.jobqueue import LocalQueue
from jobs.replay import replay_dead
from jobs.settings import JobSettings
from jobs.worker import Retryable, Worker

S = JobSettings(
    queue_backend="local",
    visibility_timeout_s=60.0,
    max_receives=3,
    stale_after_s=900.0,
    max_replays=1,
)


def world(clock, handler=lambda j: "ok"):
    q = LocalQueue(max_receives=None, clock=clock)
    s = st.MemoryJobStore(clock)
    return q, s, Worker(q, s, handler, S)


def dead_job(q, s, jid="j1", replays=0):
    s.create_if_absent(
        st.Job(id=jid, owner="o", kind="k", payload={}, status=st.DEAD, replays=replays)
    )
    q._dead.append(
        __import__("jobs.jobqueue", fromlist=["_Entry"])._Entry(len(q._dead) + 100, jid, 0.0, 9)
    )


def test_replay_resends_and_acks_dead_message(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    r = replay_dead(q, s, S)
    assert r.replayed == 1 and q.dead == [] and q.depth() == 1
    assert s.get("j1").status == st.QUEUED and s.get("j1").replays == 1


def test_replayed_poison_job_dies_again_and_is_not_replayed_twice(clock):
    calls = []

    def h(j):
        calls.append(1)
        raise Retryable()

    q, s, w = world(clock, h)
    s.create_if_absent(st.Job(id="j1", owner="o", kind="k", payload={}, status=st.QUEUED))
    q.send("j1")
    for rnd in range(2):
        for _ in range(40):
            w.run_once()
            clock.advance(400)
        assert s.get("j1").status == st.DEAD
        if rnd == 0:
            assert replay_dead(q, s, S).replayed == 1
    clock.advance(100)
    assert replay_dead(q, s, S).skipped_over_limit == 1
    assert len(calls) == 2 * S.max_receives


def test_replay_many_times_total_sends_bounded(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    sends = []
    orig = q.send
    q.send = lambda j: (sends.append(j), orig(j))[1]
    for _ in range(50):
        replay_dead(q, s, S)
        clock.advance(100)
    assert sends == ["j1"]


def test_replay_visits_each_message_once_per_call(clock):
    q, s, w = world(clock)
    dead_job(q, s, "a", replays=1)
    dead_job(q, s, "b", replays=1)
    r = replay_dead(q, s, S)
    assert r.skipped_over_limit == 2 and len(q._dead) == 2


def test_replay_unknown_job_is_left_on_the_dead_letter_queue(clock):
    q, s, w = world(clock)
    q.send("ghost")
    q.dead_letter(q.receive(1).handle)
    r = replay_dead(q, s, S)
    assert r.unknown == 1 and q.dead == ["ghost"]


def test_failed_send_returns_the_job_to_dead_with_counter_untouched(clock):
    q, s, w = world(clock)
    dead_job(q, s)

    def boom(j):
        raise RuntimeError("down")

    q.send = boom
    r = replay_dead(q, s, S)
    assert r.send_failed == 1 and q.dead == ["j1"]
    j = s.get("j1")
    assert j.status == st.DEAD and j.replays == 0


def test_exhausted_messages_do_not_block_replayable_ones(clock):
    q, s, w = world(clock)
    for i in range(3):
        dead_job(q, s, f"x{i}", replays=1)
    dead_job(q, s, "good")
    r = replay_dead(q, s, S, limit=1)
    assert r.replayed == 1 and r.skipped_over_limit == 3


def test_worker_receiving_between_send_and_commit_runs_the_job(clock):
    calls = []
    q, s, w = world(clock, lambda j: calls.append(1) or "ok")
    dead_job(q, s)
    orig = q.send

    def send(jid):
        orig(jid)
        w.run_once()  # worker gets the message before commit_replay

    q.send = send
    r = replay_dead(q, s, S)
    j = s.get("j1")
    assert j.status == st.DONE and calls == [1] and j.replays == 1
    assert q.depth() == 0 and q.dead == [] and r.replayed == 1


def test_crash_after_send_leaves_the_job_claimable(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    s.begin_replay("j1", 900, 1)
    q.send("j1")  # crash before commit: row replaying, message present
    assert w.run_once() and s.get("j1").status == st.DONE and s.get("j1").replays == 1
    assert replay_dead(q, s, S).already_replayed == 1 and q.dead == []


def test_crash_after_begin_is_retaken_only_when_stale(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    s.begin_replay("j1", 900, 1)
    assert replay_dead(q, s, S).in_flight == 1
    clock.advance(1000)
    assert replay_dead(q, s, S).replayed == 1


def test_leftover_dead_message_is_acked_without_a_second_send(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    t = s.begin_replay("j1", 900, 1)
    s.commit_replay("j1", t)  # crash before ack_dead
    sends = []
    q.send = lambda j: sends.append(j)
    r = replay_dead(q, s, S)
    assert r.already_replayed == 1 and sends == [] and q.dead == []


def test_replays_incremented_once_whichever_side_commits(clock):
    s = st.MemoryJobStore(clock)
    s.create_if_absent(st.Job(id="a", owner="o", kind="k", payload={}, status=st.DEAD))
    t = s.begin_replay("a", 900, 1)
    s.claim("a", 900)  # worker leaves replaying first
    assert s.commit_replay("a", t) is False
    assert s.get("a").replays == 1
    s.create_if_absent(st.Job(id="b", owner="o", kind="k", payload={}, status=st.DEAD))
    t = s.begin_replay("b", 900, 1)
    assert s.commit_replay("b", t) and s.claim("b", 900) == 1
    assert s.get("b").replays == 1


def test_abort_with_wrong_token_changes_nothing(clock):
    s = st.MemoryJobStore(clock)
    s.create_if_absent(st.Job(id="a", owner="o", kind="k", payload={}, status=st.DEAD))
    s.begin_replay("a", 900, 1)
    assert s.abort_replay("a", "wrong") is False
    assert s.get("a").status == st.REPLAYING


def test_stalled_replayer_cannot_lose_a_retaken_job(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    ta = s.begin_replay("j1", 900, 1)  # A stalls
    clock.advance(1000)
    tb = s.begin_replay("j1", 900, 1)  # B retakes with a new token
    assert tb and tb != ta
    q.send("j1")  # B's send
    assert s.abort_replay("j1", ta) is False  # A's send failed, abort by A's token
    assert w.run_once()
    assert s.get("j1").status == st.DONE


def test_two_replayers_cannot_exceed_the_allowance(clock):
    s = st.MemoryJobStore(clock)
    s.create_if_absent(st.Job(id="a", owner="o", kind="k", payload={}, status=st.DEAD, replays=1))
    assert s.begin_replay("a", 900, 1) is None


def test_two_stalled_replayers_do_not_lose_the_job(clock):
    q, s, w = world(clock)
    dead_job(q, s)
    ta = s.begin_replay("j1", 900, 1)
    q.send("j1")  # A's message; A stalls before commit
    clock.advance(1000)
    tb = s.begin_replay("j1", 900, 1)  # B retakes
    clock.advance(1000)  # B stalls past the window
    assert s.commit_replay("j1", ta) is False
    assert s.get("j1").status == st.REPLAYING  # A re-reads: must not ack
    assert s.abort_replay("j1", tb) is True  # B's send failed
    assert s.get("j1").status == st.DEAD
    m = q.receive(60)
    assert w.handle(m) == "dead_row_left" and q.depth() == 1  # not acked
    q2 = q
    # at the receive limit it lands on the dead-letter queue
    for _ in range(S.max_receives + 2):
        clock.advance(61)
        m = q2.receive(60)
        if m:
            w.handle(m)
    assert q2.dead == ["j1", "j1"] or q2.dead.count("j1") >= 1
    replay_dead(q2, s, S)
    for _ in range(5):
        w.run_once()
        clock.advance(100)
    assert s.get("j1").status == st.DONE
