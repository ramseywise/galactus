"""One paid call, bracketed by the ledger: reserve, hold, then settle or release.

    with paid_call(model, system, messages, tools, max_tokens) as call:
        call.mark_sent()                 # immediately before the SDK method is entered
        response = client.messages.create(...)
        call.record(model, response.usage)

``async with`` does the same for an async call; the ledger runs in a thread so a sqlite
wait never blocks the event loop.

What happens on exit (FA-015, FA-016):

- No exception: settle at the priced cost from ``record`` (the estimate when it cannot be
  priced).
- An exception before ``mark_sent``: our own code failed before the request left, so
  ``release``.
- Any exception after ``mark_sent``, ``asyncio.CancelledError`` included: the request may
  have been billed, and the SDK does not say where it failed, so settle at the estimate (an
  upper bound). This errs toward refusing.
- ``settle`` itself failing: the reservation is not released. The row keeps counting at
  its estimate, and the heartbeat retries the settle on every tick until it lands. The
  heartbeat is a daemon thread (sync) or a task held in a module registry (async), never a
  child of the request, so a client disconnect after a failed settle does not stop the
  retry. Residual: a crash before the retry succeeds undercounts that one call.

Also here: ``next_call_id``. A call id is per paid call, ``f"{request_id}:{turn}"``. A route
that sets ``request_scope(request_id)`` gets a deterministic id, so a retry of the same
request reserves the same ids and is refused as a duplicate (one reservation, one paid
call). With no scope a uuid4 is minted and no dedupe is possible.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from types import TracebackType
from typing import Any

from . import ledger
from .estimate import cost_or_none, estimate_usd

log = logging.getLogger(__name__)

DEFAULT_HEARTBEAT_S = 60.0


class _Scope:
    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        self.turn = -1
        self.lock = threading.Lock()


_scope: contextvars.ContextVar[_Scope | None] = contextvars.ContextVar("spend_scope", default=None)


@contextmanager
def request_scope(request_id: str) -> Iterator[None]:
    """Make every paid call inside this block draw ``f"{request_id}:{turn}"`` ids."""
    token = _scope.set(_Scope(request_id))
    try:
        yield
    finally:
        _scope.reset(token)


def next_call_id() -> str:
    scope = _scope.get()
    if scope is None:
        return f"{uuid.uuid4().hex}:0"
    with scope.lock:
        scope.turn += 1
        return f"{scope.request_id}:{scope.turn}"


def heartbeat_s() -> float:
    raw = os.environ.get("SPEND_HEARTBEAT_S", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_HEARTBEAT_S
    except ValueError:
        return DEFAULT_HEARTBEAT_S
    return value if math.isfinite(value) and value > 0 else DEFAULT_HEARTBEAT_S


class _Call:
    """State shared by the sync and the async bracket."""

    def __init__(
        self,
        model: str,
        system: Any,
        messages: list[dict],
        tools: list[dict] | None,
        max_tokens: int,
    ) -> None:
        self.model = model
        self.call_id = next_call_id()
        self.estimate = estimate_usd(model, system, messages, tools, max_tokens)
        self.cost: float | None = None
        self.sent = False
        self.pending: float | None = None  # a settle that has not landed yet
        self.finished = threading.Event()
        self.lock = threading.Lock()

    def mark_sent(self) -> None:
        """Call immediately before the SDK method is entered."""
        self.sent = True

    def record(self, model: str, usage: Any) -> None:
        """Price the finished call from its usage. Unpriceable stays at the estimate."""
        self.cost = cost_or_none(
            model,
            getattr(usage, "input_tokens", None),
            getattr(usage, "output_tokens", None),
            getattr(usage, "cache_read_input_tokens", None) or 0,
            getattr(usage, "cache_creation_input_tokens", None) or 0,
        )

    # -- ledger steps (blocking) -------------------------------------------------
    def reserve(self) -> None:
        ledger.reserve(self.call_id, self.estimate)

    def try_settle(self) -> bool:
        """One settle attempt for the pending amount. True when nothing is left to do."""
        with self.lock:
            amount = self.pending
            if amount is None:
                return True
            try:
                ledger.settle(self.call_id, amount)
            except Exception:
                log.warning("spend_settle_failed", extra={"call_id": self.call_id}, exc_info=True)
                return False
            self.pending = None
            self.finished.set()
            return True

    def tick(self) -> None:
        """One heartbeat beat: retry a pending settle, else refresh the row."""
        if self.pending is not None:
            self.try_settle()
            return
        try:
            ledger.touch(self.call_id)
        except Exception:
            log.warning("spend_touch_failed", extra={"call_id": self.call_id}, exc_info=True)

    def release(self) -> None:
        try:
            ledger.release(self.call_id)
        except Exception:
            log.warning("spend_release_failed", extra={"call_id": self.call_id}, exc_info=True)
        self.finished.set()

    def finish(self, failed: bool) -> None:
        """Decide what the row becomes; the caller runs ``try_settle`` or ``release``."""
        if not self.sent:
            self.pending = None
            return
        if failed or self.cost is None:
            self.pending = self.estimate
        else:
            self.pending = self.cost


class paid_call(_Call):  # noqa: N801 - used as a context manager, reads like a function
    """Sync bracket: ``with paid_call(...) as call``. Heartbeats on a daemon thread."""

    def __enter__(self) -> paid_call:
        self.reserve()
        try:
            self._thread = threading.Thread(target=self._beat, daemon=True, name="spend-heartbeat")
            self._thread.start()
        except BaseException:
            self.release()  # our own code failed before the request left
            raise
        return self

    def _beat(self) -> None:
        while not self.finished.wait(heartbeat_s()):
            self.tick()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.finish(failed=exc_type is not None)
        if self.pending is None:
            self.release()
        else:
            self.try_settle()  # on failure the heartbeat thread keeps retrying


_TASKS: set[asyncio.Task] = set()


class apaid_call(_Call):  # noqa: N801
    """Async bracket: ``async with apaid_call(...) as call``. Heartbeats on a detached task."""

    async def __aenter__(self) -> apaid_call:
        await asyncio.to_thread(self.reserve)
        try:
            self._task = asyncio.get_running_loop().create_task(self._beat())
            _TASKS.add(self._task)  # held here, so it outlives the request task that started it
            self._task.add_done_callback(_TASKS.discard)
        except BaseException:
            await asyncio.shield(asyncio.to_thread(self.release))
            raise
        return self

    async def _beat(self) -> None:
        while not self.finished.is_set():
            await asyncio.sleep(heartbeat_s())
            if self.finished.is_set():
                break
            await asyncio.to_thread(self.tick)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.finish(failed=exc_type is not None)
        try:
            if self.pending is None:
                await asyncio.shield(asyncio.to_thread(self.release))
            else:
                await asyncio.shield(asyncio.to_thread(self.try_settle))
        except asyncio.CancelledError:
            # Cancelled again while settling: the detached heartbeat finishes the job.
            if exc_type is None:
                raise
        finally:
            if self.finished.is_set():
                self._task.cancel()  # nothing left to retry; a failed settle keeps it alive
