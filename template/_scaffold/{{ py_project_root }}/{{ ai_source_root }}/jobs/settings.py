"""Job settings, loaded once from the environment and validated at load.

An unset limit takes the documented default. A malformed or non-positive value
raises `Refused` at load, so a typo fails the deploy and not one request
(`app-boundaries.md` 5.2, 5.4). Two settings have no default on purpose:
`queue_backend` (nothing falls back to the in-memory queue) and
`visibility_timeout_s` (the worker refuses to start without it).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

# SQS allows at most 12 hours for a visibility timeout.
SQS_MAX_VISIBILITY_S = 43200.0

BACKENDS = ("local", "sqs")


class Refused(Exception):  # noqa: N818 (a refusal, not an error)
    """A required setting is missing or invalid; the caller must not proceed."""


def _positive_float(env: Mapping[str, str], name: str, default: float | None) -> float | None:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise Refused(f"{name} is not a number") from None
    if not value > 0 or value != value or value == float("inf"):
        raise Refused(f"{name} must be a positive finite number")
    return value


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise Refused(f"{name} is not an integer") from None
    if value < 1:
        raise Refused(f"{name} must be at least 1")
    return value


def _non_negative_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise Refused(f"{name} is not an integer") from None
    if value < 0:
        raise Refused(f"{name} must not be negative")
    return value


@dataclass(frozen=True)
class JobSettings:
    # Chosen, not measured: a person or one client submitting jobs.
    max_payload_bytes: int = 16384
    # 8 receives with a 5 s base and a 300 s cap is a 615 s retry budget
    # (see retry_budget_s), long enough to outlast a five-minute upstream outage.
    max_receives: int = 8
    backoff_base_s: float = 5.0
    backoff_cap_s: float = 300.0
    max_replays: int = 1
    enqueue_per_minute: int = 30
    status_per_minute: int = 120
    # A job `in_flight` (or `pending_send`) longer than this may be claimed again.
    stale_after_s: float = 900.0
    # No default: the worker refuses to start without it.
    visibility_timeout_s: float | None = None
    # No default: unset refuses in build_router and check_start.
    queue_backend: str | None = None
    queue_url: str | None = None
    dead_letter_url: str | None = None
    region: str | None = None

    def __post_init__(self) -> None:
        if self.backoff_cap_s > SQS_MAX_VISIBILITY_S:
            raise Refused(
                f"JOBS_BACKOFF_CAP_S must be at most {int(SQS_MAX_VISIBILITY_S)} (the SQS maximum)"
            )
        if self.backoff_base_s <= 0 or self.backoff_cap_s <= 0:
            raise Refused("backoff values must be positive")
        if self.max_receives < 1:
            raise Refused("JOBS_MAX_RECEIVES must be at least 1")
        if self.queue_backend is not None and self.queue_backend not in BACKENDS:
            raise Refused(f"JOBS_QUEUE_BACKEND must be one of {', '.join(BACKENDS)}")

    def retry_budget_s(self) -> float:
        """Sum of the capped, un-jittered delays between the `max_receives` deliveries."""
        return sum(
            min(self.backoff_cap_s, self.backoff_base_s * 2 ** min(n - 1, 30))
            for n in range(1, self.max_receives)
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> JobSettings:
        env = os.environ if env is None else env
        backend = (env.get("JOBS_QUEUE_BACKEND") or "").strip() or None
        return cls(
            max_payload_bytes=_positive_int(env, "JOBS_MAX_PAYLOAD_BYTES", 16384),
            max_receives=_positive_int(env, "JOBS_MAX_RECEIVES", 8),
            backoff_base_s=_positive_float(env, "JOBS_BACKOFF_BASE_S", 5.0) or 5.0,
            backoff_cap_s=_positive_float(env, "JOBS_BACKOFF_CAP_S", 300.0) or 300.0,
            max_replays=_non_negative_int(env, "JOBS_MAX_REPLAYS", 1),
            enqueue_per_minute=_positive_int(env, "JOBS_ENQUEUE_PER_MINUTE", 30),
            status_per_minute=_positive_int(env, "JOBS_STATUS_PER_MINUTE", 120),
            stale_after_s=_positive_float(env, "JOBS_STALE_AFTER_S", 900.0) or 900.0,
            visibility_timeout_s=_positive_float(env, "JOBS_VISIBILITY_TIMEOUT_S", None),
            queue_backend=backend,
            queue_url=(env.get("JOBS_QUEUE_URL") or "").strip() or None,
            dead_letter_url=(env.get("JOBS_DEAD_LETTER_URL") or "").strip() or None,
            region=(env.get("JOBS_AWS_REGION") or "").strip() or None,
        )
