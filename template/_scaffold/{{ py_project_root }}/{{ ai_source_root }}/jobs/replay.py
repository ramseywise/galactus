"""Operator-invoked dead-letter replay. Nothing calls it on a schedule.

Replay is a handoff across two systems with no transaction, so it is a
compare-and-set with an owner token:

    begin_replay (dead -> replaying, token) -> queue.send -> commit_replay -> ack_dead

`ack_dead` runs only when this caller's own send returned and a re-read of the row
then shows queued, in_flight, done or failed. A row that reads dead or replaying
leaves the dead-letter message in place. A send that raises aborts with the
caller's own token and never acks. The replay allowance (`max_replays`) is checked
inside `begin_replay`, so it is bounded however many callers race.

Stated limit: a dead job whose dead-letter message has passed the queue's
retention is still dead in the store but cannot be reached from here. A message
for a job this store does not know is counted `unknown` and left in place.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from . import store as st
from .jobqueue import Queue
from .settings import JobSettings

logger = logging.getLogger(__name__)

MAX_DLQ_READS = 10_000


@dataclass
class ReplayReport:
    replayed: int = 0
    skipped_over_limit: int = 0
    unknown: int = 0
    already_replayed: int = 0
    in_flight: int = 0  # fresh `replaying` rows, owned by another caller
    left_in_dlq: int = 0
    send_failed: int = 0


def replay_dead(
    queue: Queue,
    store: st.JobStore,
    settings: JobSettings,
    *,
    limit: int = 100,
) -> ReplayReport:
    report = ReplayReport()
    reads = 0
    while report.replayed < limit and reads < MAX_DLQ_READS:
        message = queue.receive_dead()
        if message is None:
            break  # read once through: unacked messages stay hidden
        reads += 1
        job = store.get(message.job_id)
        if job is None:
            report.unknown += 1
            continue
        if job.status in (st.DONE, st.FAILED, st.QUEUED, st.IN_FLIGHT):
            queue.ack_dead(message.handle)  # leftover of an earlier replay
            report.already_replayed += 1
            continue

        token = store.begin_replay(job.id, settings.stale_after_s, settings.max_replays)
        if token is None:
            now = store.get(job.id)
            if now is not None and now.status == st.REPLAYING:
                report.in_flight += 1
            elif now is not None and now.status == st.DEAD and now.replays >= settings.max_replays:
                report.skipped_over_limit += 1  # stays dead: a human raises JOBS_MAX_REPLAYS
            else:
                report.left_in_dlq += 1
            continue
        try:
            queue.send(job.id)
        except Exception:
            logger.error("jobs.replay_send_failed job=%s", job.id, exc_info=True)
            store.abort_replay(job.id, token)
            report.send_failed += 1
            continue
        store.commit_replay(job.id, token)
        after = store.get(job.id)
        if after is not None and after.status in (st.QUEUED, st.IN_FLIGHT, st.DONE, st.FAILED):
            queue.ack_dead(message.handle)
            report.replayed += 1
        else:
            report.left_in_dlq += 1
    return report
