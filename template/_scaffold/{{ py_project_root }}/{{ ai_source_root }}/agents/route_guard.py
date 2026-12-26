"""Route guards: one declaration per HTTP route of who may call it and how often.

Every route an app serves either carries ``route_guard(...)`` in its ``dependencies``
or is listed, with a reason, in the public list of ``tests/unit/routes/test_route_guards.py``.
That test walks ``app.routes`` and fails on a bare route, so a new route cannot ship
without someone deciding its auth and its limit (app-boundaries.md sections 2.1-2.4).

What a guard does, in order:

1. Runs the route's auth dependency, when it has one. A failed lookup answers what the
   auth dependency answers (401, or 503 when it cannot run); nothing is counted.
2. Counts the request against the route's limit, keyed by the authenticated principal or,
   with no principal, by a salted hash of the client address (section 3.4). The raw
   address is never stored or logged.
3. Over the limit: 429 with ``Retry-After``. The limiter itself failing: a spend or write
   route answers 503 ``rate_limit_unavailable`` (fails closed); a read route lets the
   request through and logs ``fail="open"`` (section 3.1, contract 6).

Limits come from the environment, read once at import (section 5.4):

    ROUTE_LIMIT_SPEND_PER_MIN   default 20   routes that call a model (spend tokens)
    ROUTE_LIMIT_WRITE_PER_MIN   default 30   routes that change stored state
    ROUTE_LIMIT_READ_PER_MIN    default 120  routes that only read

Unset means the default, never unlimited: missing configuration does not widen access
(section 5.2). A value that is not a positive integer stops the app at import.

Windows (section 3.3): one minute, sliding. 20 model calls a minute is above what one
person typing produces and well below what a loop or a scraper produces; a spend route
at that rate per principal bounds one key's cost to minutes of tokens, not hours. Reads
are cheap, so their limit only stops a runaway client.

The limiter is in-process (section 3.6): with N workers or replicas each keeps its own
count, so the effective limit is N times the configured one, and a restart resets it.
Run one worker, divide the limit by N, or replace ``limiter`` with a shared store
(Redis) before scaling out. Behind a proxy every request shares the proxy's address, so
anonymous callers share one bucket unless the proxy's forwarded address is trusted
(uvicorn ``--proxy-headers --forwarded-allow-ips``).

This limits request rate. It is not a spend cap: a token budget per tenant, reserved
before the call and settled after it, is ai-reliability-contract.md section 4 and is
not built here.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request

log = logging.getLogger(__name__)

Kind = Literal["spend", "write", "read"]
AuthName = Literal["session", "api_key", "none"]

_WINDOW_S = 60
_DEFAULTS: dict[str, int] = {"spend": 20, "write": 30, "read": 120}
# Above this many tracked keys, empty buckets are dropped on the next hit.
_PRUNE_ABOVE = 10_000
# Per-process salt: address hashes cannot be reversed from a log line or a memory dump,
# and they do not link one process's buckets to another's.
_SALT = secrets.token_bytes(16)


@dataclass(frozen=True)
class RouteLimit:
    limit: int
    window_s: int = _WINDOW_S


@dataclass(frozen=True)
class GuardSpec:
    """What the enumeration test reads off a guarded route."""

    scope: str
    kind: Kind
    auth: AuthName
    limit: RouteLimit


def _limit_from_env(kind: str) -> RouteLimit:
    name = f"ROUTE_LIMIT_{kind.upper()}_PER_MIN"
    raw = os.getenv(name, "").strip()
    if not raw:
        return RouteLimit(_DEFAULTS[kind])
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name}={raw!r} is not an integer") from None
    if value <= 0:
        # Zero would mean "refuse everything" to one reader and "no limit" to another.
        raise ValueError(f"{name} must be a positive integer, got {value}")
    return RouteLimit(value)


LIMITS: dict[str, RouteLimit] = {kind: _limit_from_env(kind) for kind in _DEFAULTS}


class SlidingWindowLimiter:
    """Counts hits per (scope, key) over a sliding window, in this process only."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, scope: str, key: str, limit: RouteLimit) -> float | None:
        """Record one hit. None when allowed; else the seconds until a slot frees."""
        now = time.monotonic()
        cutoff = now - limit.window_s
        with self._lock:
            if len(self._hits) > _PRUNE_ABOVE:
                self._prune(cutoff)
            bucket = self._hits.setdefault((scope, key), deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit.limit:
                return bucket[0] + limit.window_s - now
            bucket.append(now)
            return None

    def _prune(self, cutoff: float) -> None:
        for k in [k for k, b in self._hits.items() if not b or b[-1] <= cutoff]:
            del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter()


def client_key(request: Request, principal: object) -> str:
    """The bucket key: the principal when there is one, else a salted address hash."""
    if isinstance(principal, str) and principal:
        return f"principal:{principal}"
    host = request.client.host if request.client else "unknown"
    return "addr:" + hashlib.sha256(_SALT + host.encode()).hexdigest()[:32]


async def _no_auth() -> None:
    return None


def route_guard(
    scope: str,
    *,
    kind: Kind,
    auth: Callable[..., Any] | None = None,
    auth_name: AuthName = "none",
    limit: RouteLimit | None = None,
) -> list:
    """The ``dependencies=`` list for one route: auth first, then the limit.

    ``scope`` names the bucket, so one route's traffic does not use up another's
    (section 3.5). ``auth`` is the route's auth dependency (it may return the
    principal id); pass the same callable the handler depends on, and FastAPI runs it
    once per request. ``auth_name`` is what the enumeration test reports; it must be
    ``"none"`` exactly when ``auth`` is None.

    Fail direction: spend and write fail closed (503), read fails open (logged).
    """
    if (auth is None) != (auth_name == "none"):
        raise ValueError(f"route_guard({scope!r}): auth and auth_name={auth_name!r} disagree")
    resolved = limit or LIMITS[kind]
    spec = GuardSpec(scope=scope, kind=kind, auth=auth_name, limit=resolved)

    async def guard(request: Request, principal: object = Depends(auth or _no_auth)) -> None:
        key = client_key(request, principal)
        try:
            retry_after = limiter.hit(scope, key, resolved)
        except Exception:
            if kind == "read":
                log.error("route_guard.limiter_error", extra={"scope": scope, "fail": "open"})
                return
            log.error(
                "route_guard.limiter_error",
                exc_info=True,
                extra={"scope": scope, "fail": "closed"},
            )
            raise HTTPException(status_code=503, detail="rate_limit_unavailable") from None
        if retry_after is not None:
            raise HTTPException(
                status_code=429,
                detail="rate_limited",
                headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
            )

    guard.__route_guard__ = spec  # type: ignore[attr-defined]
    return [Depends(guard)]


def guard_spec(route: Any) -> GuardSpec | None:
    """The GuardSpec on a route's own dependencies, or None for a bare route."""
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return None
    for dep in dependant.dependencies:
        # Duck-typed, not isinstance: a test that reloads this module redefines GuardSpec,
        # and specs built before the reload must still read as guards.
        spec = getattr(dep.call, "__route_guard__", None)
        if spec is not None:
            return spec
    return None
