# jobs: queue, worker, dead-letter replay, enqueue/status router

Optional capability (`include_job_queue`, off by default). Nothing is mounted for you.
**Tested with a stub SQS client only. No live AWS run backs any claim here.**

## Wiring

```python
from fastapi import FastAPI
from jobs.api import MemoryRateLimiter, build_router
from jobs.jobqueue import LocalQueue
from jobs.settings import JobSettings
from jobs.sqs import make_sqs_queue
from jobs.store import MemoryJobStore
from middleware.auth import get_current_user_id

settings = JobSettings.from_env()  # raises Refused on a bad value
queue = make_sqs_queue(settings) if settings.queue_backend == "sqs" else LocalQueue()
app.include_router(
    build_router(
        queue=queue,
        store=store,
        settings=settings,
        user_dep=get_current_user_id,
        limiter=MemoryRateLimiter(),
    )
)
```

Worker: `Worker(queue, store, handler, settings, handler_timeout_s=...).run(stop_event)`.
`check_start` runs first and refuses an unset backend, unset or too-short
`JOBS_VISIBILITY_TIMEOUT_S` (under handler limit + 30 s, a chosen margin, not measured),
unconfigured SQS settings, and a `MemoryJobStore` on the sqs backend.

Replay is an operator call, never scheduled: `replay_dead(queue, store, settings, limit=100)`.

## Settings (env)

`JOBS_QUEUE_BACKEND` (no default: `local` or `sqs`), `JOBS_VISIBILITY_TIMEOUT_S` (no default),
`JOBS_QUEUE_URL`, `JOBS_DEAD_LETTER_URL`, `JOBS_AWS_REGION`, `JOBS_MAX_RECEIVES` (8),
`JOBS_BACKOFF_BASE_S` (5), `JOBS_BACKOFF_CAP_S` (300, at most 43200), `JOBS_MAX_REPLAYS` (1),
`JOBS_STALE_AFTER_S` (900), `JOBS_MAX_PAYLOAD_BYTES` (16384), `JOBS_ENQUEUE_PER_MINUTE` (30),
`JOBS_STATUS_PER_MINUTE` (120). A malformed value fails at load.

**Retry budget** at the defaults: 5+10+20+40+80+160+300 = **615 s** (`JobSettings.retry_budget_s()`),
full jitter in [0.5x, x]. The 300 s cap and 30 s margin are chosen, not measured.

## Queue versus log (SQS standard queue)

| | Standard SQS queue | Log (Kafka, Kinesis) |
|---|---|---|
| Ordering | none | per partition |
| Offsets | none; the receive count stands in | consumer offsets |
| Replay | only `replay_dead`, bounded by `JOBS_MAX_REPLAYS` | rewind to an offset |

No consumer groups, offsets or Kafka or Kinesis consumer exist here.

## Create the queues

Dead-letter queue retention at the SQS maximum (14 days); a shorter retention can drop
unreplayed jobs. Main queue redrive policy `maxReceiveCount = JOBS_MAX_RECEIVES + 1`, so the
worker's own bound (`receive_count > max_receives`) acts first and the redrive is a backstop.
Set the queue's visibility timeout at or above `JOBS_VISIBILITY_TIMEOUT_S`.

## Contract and limits

- **Idempotent handlers.** Delivery is at least once: a crash before the ack, a job longer than
  its visibility timeout, or a stale-claim takeover delivers twice. Key any external effect by
  `job.id`. The store row is fenced by attempt number; the effect is not (no fencing token).
- **Contract 2.** A handler with an external or destructive effect must read a stored approval
  the requester cannot grant. The example handlers in tests do nothing external.
- **No heartbeat.** A job longer than its visibility timeout is delivered twice.
- **Store.** `MemoryJobStore` is for one process and tests only; a worker in a second process
  never sees the API's rows (the worker leaves unknown jobs on the queue, never acks them).
- **Dual write.** A crash between writing the row and sending leaves a `pending_send` row with no
  message. The client never got 202; recovery is the same request with the same
  `Idempotency-Key`. Nothing sweeps such rows.
- **Limiter** is per process: N workers allow N times the limit.
- **`AUTH_DISABLED`.** With the scaffold auth in that mode every job belongs to the dev user.
- **Replay stated limit.** A dead job whose dead-letter message passed the queue's retention is
  still `dead` in the store but cannot be reached by `replay_dead`. A message for a job the
  store does not know is reported `unknown` and left on the dead-letter queue.
- **`local` backend** is single-process and must be chosen by name.
- **Turning the flag off** later: `copier update` with the flag off removes `jobs/` and its tests
  through the `_tasks` entry; copier refuses a dirty project, so it shows as a git diff.
