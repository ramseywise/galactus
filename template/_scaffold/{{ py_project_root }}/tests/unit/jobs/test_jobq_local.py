import pytest

from jobs.jobqueue import LocalQueue
from jobs.settings import JobSettings, Refused


def test_visibility_hides_then_redelivers(clock):
    q = LocalQueue(clock=clock)
    q.send("a")
    m = q.receive(30)
    assert m.job_id == "a" and q.receive(30) is None
    clock.advance(31)
    assert q.receive(30).job_id == "a"


def test_receive_count_increments(clock):
    q = LocalQueue(clock=clock)
    q.send("a")
    counts = []
    for _ in range(3):
        counts.append(q.receive(1).receive_count)
        clock.advance(2)
    assert counts == [1, 2, 3]


def test_unacked_message_over_limit_moves_to_dead_list(clock):
    q = LocalQueue(max_receives=2, clock=clock)
    q.send("a")
    for _ in range(2):
        assert q.receive(1) is not None
        clock.advance(2)
    assert q.receive(1) is None
    assert q.dead == ["a"]


def test_release_delays_redelivery(clock):
    q = LocalQueue(clock=clock)
    q.send("a")
    m = q.receive(100)
    q.release(m.handle, 10)
    clock.advance(9)
    assert q.receive(100) is None
    clock.advance(2)
    assert q.receive(100).job_id == "a"


def test_settings_unset_limit_uses_documented_default():
    s = JobSettings.from_env({})
    assert (s.max_receives, s.backoff_base_s, s.backoff_cap_s) == (8, 5.0, 300.0)
    assert s.visibility_timeout_s is None and s.queue_backend is None


@pytest.mark.parametrize(
    "name,val",
    [("JOBS_MAX_RECEIVES", "abc"), ("JOBS_BACKOFF_BASE_S", "-1"), ("JOBS_ENQUEUE_PER_MINUTE", "0")],
)
def test_settings_bad_value_raises_refused(name, val):
    with pytest.raises(Refused):
        JobSettings.from_env({name: val})


def test_settings_backoff_cap_over_sqs_maximum_refused():
    with pytest.raises(Refused):
        JobSettings.from_env({"JOBS_BACKOFF_CAP_S": "50000"})
