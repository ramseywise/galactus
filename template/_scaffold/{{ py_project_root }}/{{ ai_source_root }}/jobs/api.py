"""Enqueue-and-status router: `POST /jobs` (202) and `GET /jobs/{job_id}`.

`build_router` is a factory and nothing mounts it by default. The shipped wiring
passes `middleware.auth.get_current_user_id` as `user_dep` (see README). The job's
owner is the dependency's value, never a body field.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any, Protocol

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import store as st
from .jobqueue import Queue
from .settings import JobSettings, Refused
from .worker import check_start

logger = logging.getLogger(__name__)


class Limiter(Protocol):
    def allow(self, key: str, per_minute: int) -> bool: ...


class MemoryRateLimiter:
    """Sliding one-minute window. Per process: N workers allow N times the limit (app-boundaries 3.6)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, per_minute: int) -> bool:
        now = self._clock()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= 60.0:
                hits.popleft()
            if len(hits) >= per_minute:
                return False
            hits.append(now)
            return True


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)


class JobOut(BaseModel):
    id: str
    kind: str
    status: str
    attempts: int
    last_error_code: str | None = None


def _out(job: st.Job) -> JobOut:
    return JobOut(
        id=job.id,
        kind=job.kind,
        status=job.status,
        attempts=job.attempts,
        last_error_code=job.last_error_code,
    )


def _body_hash(kind: str, payload: dict[str, Any]) -> str:
    canon = json.dumps({"kind": kind, "payload": payload}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def job_id_for(owner: str, key: str | None) -> str:
    if key:
        return hashlib.sha256(f"{owner}:{key}".encode()).hexdigest()
    return uuid.uuid4().hex


async def _read_body(request: Request, cap: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > cap:
                raise HTTPException(413, "request too large")
        except ValueError:
            raise HTTPException(400, "bad request") from None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cap:  # bytes as received, not characters; header may be absent or wrong
            raise HTTPException(413, "request too large")
        chunks.append(chunk)
    return b"".join(chunks)


def build_router(
    *,
    queue: Queue | None,
    store: st.JobStore,
    settings: JobSettings,
    user_dep: Callable[..., Any],
    limiter: Limiter | None,
) -> APIRouter:
    if limiter is None:
        raise Refused("a rate limiter is required")
    check_start(settings, None, store)
    router = APIRouter()

    @router.post("/jobs", status_code=202, response_model=JobOut)
    async def enqueue(
        request: Request,
        response: Response,
        owner: str = Depends(user_dep),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JobOut:
        # A person or one client submitting jobs a few times a minute. Per process:
        # N workers allow N times this (app-boundaries 3.6).
        try:
            allowed = limiter.allow(f"enqueue:{owner}", settings.enqueue_per_minute)
        except Exception:
            logger.error("jobs.limit_unreadable", exc_info=True)
            raise HTTPException(503, "service unavailable") from None
        if not allowed:
            raise HTTPException(429, "too many requests")
        if queue is None:
            raise HTTPException(503, "service unavailable")
        if idempotency_key is not None and len(idempotency_key) > 128:
            raise HTTPException(400, "idempotency key too long")

        raw = await _read_body(request, settings.max_payload_bytes)
        try:
            body = JobIn.model_validate(json.loads(raw or b"{}"))
        except (ValueError, ValidationError):
            raise HTTPException(422, "invalid request") from None

        job_id = job_id_for(owner, idempotency_key)
        digest = _body_hash(body.kind, body.payload)
        job, created = store.create_if_absent(
            st.Job(
                id=job_id,
                owner=owner,
                kind=body.kind,
                payload=body.payload,
                request_hash=digest,
            )
        )
        if not created:
            if job.owner != owner or job.request_hash != digest:
                raise HTTPException(409, "idempotency key reused with a different request")
            if not store.retake_send(job_id, settings.stale_after_s):
                response.status_code = 200
                return _out(job)
        try:
            queue.send(job_id)
        except Exception:
            logger.error("jobs.send_failed job=%s", job_id, exc_info=True)
            store.mark_enqueue_failed(job_id)
            raise HTTPException(503, "service unavailable") from None
        store.mark_queued(job_id)
        fresh = store.get(job_id)
        return _out(fresh or job)

    @router.get("/jobs/{job_id}", response_model=JobOut)
    async def status(job_id: str, owner: str = Depends(user_dep)) -> JobOut:
        try:
            if not limiter.allow(f"status:{owner}", settings.status_per_minute):
                raise HTTPException(429, "too many requests")
        except HTTPException:
            raise
        except Exception:
            # A read: fail open and say so.
            logger.error("jobs.limit_open", exc_info=True)
        job = store.get(job_id)
        if job is None or job.owner != owner:
            raise HTTPException(404, "job not found")
        return _out(job)

    return router
