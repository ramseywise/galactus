"""At-least-once worker.

Handler contract: `Handler = Callable[[Job], str]`. A handler MUST be idempotent:
a message can be delivered twice (a crash before the ack, a job longer than its
visibility timeout, a stale-claim takeover), so any external effect is keyed by
`job.id`. The store row is fenced by attempt number; the handler's effect is not.
A handler with an external effect must also read a stored approval the requester
cannot grant (contract 2); this template's handlers do nothing external.

Raise `Retryable` for a failure worth retrying and `Permanent` for one that is not.
Any other exception is treated as retryable until `max_receives`, then dead-lettered.
Exception text is logged, never stored.
"""

from __future__ import annotations

import logging
import random
import threading
from collections.abc import Callable

from . import store as st
from .jobqueue import Message, Queue
from .settings import JobSettings, Refused
from .sqs import require_sqs_settings

logger = logging.getLogger(__name__)

# Chosen, not measured: headroom over the handler's own time limit.
MARGIN_S = 30.0

Handler = Callable[[st.Job], str]


class Retryable(Exception):  # noqa: N818
    code = "retryable"


class Permanent(Exception):  # noqa: N818
    code = "permanent"


def backoff_s(n: int, base: float, cap: float, rng: random.Random) -> float:
    raw = min(cap, base * 2 ** min(max(n, 1) - 1, 30))
    return rng.uniform(raw / 2, raw)


def check_start(
    settings: JobSettings,
    handler_timeout_s: float | None = None,
    store: object | None = None,
) -> None:
    """Refuse to start on a missing or unsafe setting. Called by Worker.run and build_router."""
    if settings.queue_backend is None:
        raise Refused("JOBS_QUEUE_BACKEND is not set (choose local or sqs)")
    if settings.queue_backend == "sqs":
        require_sqs_settings(settings)
        if isinstance(store, st.MemoryJobStore):
            raise Refused("a worker on sqs needs a store shared with the API")
    if handler_timeout_s is None:
        return
    floor = handler_timeout_s + MARGIN_S
    if settings.visibility_timeout_s is None:
        raise Refused("JOBS_VISIBILITY_TIMEOUT_S is not set")
    if settings.visibility_timeout_s < floor:
        raise Refused("JOBS_VISIBILITY_TIMEOUT_S is under the handler limit plus margin")
    if settings.stale_after_s < floor:
        raise Refused("JOBS_STALE_AFTER_S is under the handler limit plus margin")


class Worker:
    def __init__(
        self,
        queue: Queue,
        store: st.JobStore,
        handler: Handler,
        settings: JobSettings,
        *,
        handler_timeout_s: float = 60.0,
        rng: random.Random | None = None,
        idle_sleep_s: float = 1.0,
    ) -> None:
        self.queue = queue
        self.store = store
        self.handler = handler
        self.settings = settings
        self.handler_timeout_s = handler_timeout_s
        self._rng = rng or random.Random()
        self._idle = idle_sleep_s
        self.unknown_count = 0

    def handle(self, message: Message) -> str:
        s = self.settings
        job = self.store.get(message.job_id)

        # The poison bound is checked before the claim, on every path (E3).
        if message.receive_count > s.max_receives:
            if job is not None and job.status in (st.DONE, st.FAILED):
                self.queue.ack(message.handle)
                return "already_finished"
            if job is not None:
                self.store.mark_dead(job.id, "retries_exhausted")
            self.queue.dead_letter(message.handle)
            return "dead_lettered"

        if job is None:
            # Never ack a job this store does not know: it may live in the API's store.
            logger.warning("jobs.unknown_job job=%s", message.job_id)
            self.unknown_count += 1
            return "unknown_job"
        if job.status in (st.DONE, st.FAILED):
            self.queue.ack(message.handle)
            return "already_finished"
        if job.status == st.DEAD:
            return "dead_row_left"

        attempt = self.store.claim(job.id, s.stale_after_s)
        if attempt is None:
            return "not_claimable"

        try:
            result = self.handler(job)
        except Permanent as exc:
            logger.warning("jobs.permanent job=%s", job.id, exc_info=True)
            return self._settle(
                message, job.id, st.FAILED, getattr(exc, "code", "permanent"), attempt
            )
        except Exception as exc:
            logger.warning("jobs.handler_error job=%s", job.id, exc_info=True)
            code = exc.code if isinstance(exc, Retryable) else "unclassified_error"
            if message.receive_count >= s.max_receives:
                if self.store.finish(job.id, st.DEAD, "retries_exhausted", attempt):
                    self.queue.dead_letter(message.handle)
                    return "dead_lettered"
                return "stale_finish"
            if not self.store.finish(job.id, st.QUEUED, code, attempt):
                return "stale_finish"
            delay = backoff_s(message.receive_count, s.backoff_base_s, s.backoff_cap_s, self._rng)
            self.queue.release(message.handle, delay)
            return "retry"
        logger.info("jobs.done job=%s result=%s", job.id, result)
        return self._settle(message, job.id, st.DONE, None, attempt)

    def _settle(
        self, message: Message, job_id: str, status: str, code: str | None, attempt: int
    ) -> str:
        # Outcome is written before the ack. A late finisher changes nothing and acks nothing.
        if not self.store.finish(job_id, status, code, attempt):
            return "stale_finish"
        self.queue.ack(message.handle)
        return status

    def run_once(self) -> bool:
        if self.settings.visibility_timeout_s is None:
            raise Refused("JOBS_VISIBILITY_TIMEOUT_S is not set")
        message = self.queue.receive(self.settings.visibility_timeout_s)
        if message is None:
            return False
        self.handle(message)
        return True

    def run(self, stop: threading.Event) -> None:
        check_start(self.settings, self.handler_timeout_s, self.store)
        while not stop.is_set():
            if not self.run_once():
                stop.wait(self._idle)
