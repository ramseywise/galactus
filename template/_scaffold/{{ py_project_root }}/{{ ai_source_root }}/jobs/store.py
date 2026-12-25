"""Job record and store.

Statuses: pending_send, enqueue_failed, queued, in_flight, replaying, done,
failed, dead. `done` and `failed` are terminal; `dead` is terminal until a replay.

`MemoryJobStore` is for one process and for tests. A worker in another process
can never see the API's rows, so `check_start` refuses it on the sqs backend.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

logger = logging.getLogger(__name__)

PENDING_SEND = "pending_send"
ENQUEUE_FAILED = "enqueue_failed"
QUEUED = "queued"
IN_FLIGHT = "in_flight"
REPLAYING = "replaying"
DONE = "done"
FAILED = "failed"
DEAD = "dead"

CLAIMABLE = (QUEUED, PENDING_SEND, ENQUEUE_FAILED, REPLAYING)


@dataclass
class Job:
    id: str
    owner: str
    kind: str
    payload: dict[str, Any]
    request_hash: str = ""
    status: str = PENDING_SEND
    attempts: int = 0
    last_error_code: str | None = None
    replays: int = 0
    created_at: float = 0.0
    status_at: float = 0.0
    replay_token: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class JobStore(Protocol):
    def create_if_absent(self, job: Job) -> tuple[Job, bool]: ...
    def get(self, job_id: str) -> Job | None: ...
    def mark_queued(self, job_id: str) -> bool: ...
    def mark_enqueue_failed(self, job_id: str) -> bool: ...
    def retake_send(self, job_id: str, stale_after_s: float) -> bool: ...
    def claim(self, job_id: str, stale_after_s: float) -> int | None: ...
    def finish(self, job_id: str, status: str, code: str | None, attempt: int) -> bool: ...
    def mark_dead(self, job_id: str, code: str) -> bool: ...
    def begin_replay(self, job_id: str, stale_after_s: float, max_replays: int) -> str | None: ...
    def commit_replay(self, job_id: str, token: str) -> bool: ...
    def abort_replay(self, job_id: str, token: str) -> bool: ...


class MemoryJobStore:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._jobs)

    def create_if_absent(self, job: Job) -> tuple[Job, bool]:
        with self._lock:
            existing = self._jobs.get(job.id)
            if existing is not None:
                return copy.deepcopy(existing), False
            now = self._clock()
            job.created_at = job.status_at = now
            self._jobs[job.id] = copy.deepcopy(job)
            return copy.deepcopy(job), True

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job else None

    def _set(self, job: Job, status: str) -> None:
        job.status = status
        job.status_at = self._clock()

    def mark_queued(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != PENDING_SEND:
                return False
            self._set(job, QUEUED)
            return True

    def mark_enqueue_failed(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != PENDING_SEND:
                return False
            self._set(job, ENQUEUE_FAILED)
            job.last_error_code = "enqueue_failed"
            return True

    def retake_send(self, job_id: str, stale_after_s: float) -> bool:
        """Compare and set: the caller may send again for this row."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            now = self._clock()
            if job.status == ENQUEUE_FAILED or (
                job.status == PENDING_SEND and now - job.status_at > stale_after_s
            ):
                self._set(job, PENDING_SEND)
                return True
            return False

    def claim(self, job_id: str, stale_after_s: float) -> int | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            now = self._clock()
            if job.status == REPLAYING:
                # Whichever of claim or commit_replay leaves REPLAYING adds the one.
                job.replays += 1
                job.replay_token = None
                job.attempts = 0
            elif job.status == IN_FLIGHT:
                if now - job.status_at <= stale_after_s:
                    return None
            elif job.status not in CLAIMABLE:
                return None
            job.attempts += 1
            self._set(job, IN_FLIGHT)
            return job.attempts

    def finish(self, job_id: str, status: str, code: str | None, attempt: int) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != IN_FLIGHT or job.attempts != attempt:
                logger.warning("jobs.stale_finish job=%s attempt=%s", job_id, attempt)
                return False
            self._set(job, status)
            job.last_error_code = code
            return True

    def mark_dead(self, job_id: str, code: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status in (DONE, FAILED):
                return False
            self._set(job, DEAD)
            job.last_error_code = code
            job.replay_token = None
            return True

    def begin_replay(self, job_id: str, stale_after_s: float, max_replays: int) -> str | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.replays >= max_replays:
                return None
            now = self._clock()
            if job.status == DEAD or (
                job.status == REPLAYING and now - job.status_at > stale_after_s
            ):
                token = uuid.uuid4().hex
                self._set(job, REPLAYING)
                job.replay_token = token
                return token
            return None

    def commit_replay(self, job_id: str, token: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != REPLAYING or job.replay_token != token:
                return False
            job.replays += 1
            job.attempts = 0
            job.replay_token = None
            self._set(job, QUEUED)
            return True

    def abort_replay(self, job_id: str, token: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != REPLAYING or job.replay_token != token:
                return False
            job.replay_token = None
            self._set(job, DEAD)
            return True
