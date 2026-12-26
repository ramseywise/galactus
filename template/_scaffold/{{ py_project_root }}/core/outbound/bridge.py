"""Adapter from an async approval store to the sync `ReadApproval` the guard asks.

`safe_get` is sync; the approval store is async. `AsyncVerdictBridge` runs a dedicated
loop on its own thread and waits on it with a timeout. Called from inside a running event
loop it refuses (`BridgeInEventLoop`) rather than block that loop: an async caller wraps
the whole source run in `asyncio.to_thread`. A timeout or a store error is an
`ApprovalRequired`, never a pass (a check that cannot run never widens access).

The adapter is built per session with the requester id from the session, never from a
model argument. It does not import the store module: it takes the store and the pure
`evaluate` and `now` callables, so this file ships whether or not the approval gate does.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from core.outbound.approval import ApprovalRequired, Verdict, path_in_prefix


class BridgeInEventLoop(RuntimeError):  # noqa: N818
    """The bridge was called from a thread that is running an event loop."""


class AsyncVerdictBridge:
    def __init__(self, timeout_s: float = 5.0) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout must be positive")
        self._timeout = timeout_s
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def run(self, coro: Awaitable[Any]) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            close = getattr(coro, "close", None)
            if close:
                close()
            raise BridgeInEventLoop("use asyncio.to_thread around the source run")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)  # type: ignore[arg-type]
        try:
            return fut.result(self._timeout)
        except BaseException:
            fut.cancel()
            raise

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)


class StoreReadApproval:
    """One session's view of one stored approval record, re-read on every call."""

    def __init__(
        self,
        store: Any,
        bridge: AsyncVerdictBridge,
        *,
        requester_id: str,
        approval_id: str,
        evaluate: Callable[..., str],
        now: Callable[[], Any],
    ) -> None:
        self._store, self._bridge = store, bridge
        self._requester, self._id = requester_id, approval_id
        self._evaluate, self._now = evaluate, now

    def verdict(self, source_id: str, host: str, path: str) -> Verdict:
        try:
            record = self._bridge.run(self._store.get(self._id))
        except BridgeInEventLoop:
            raise
        except Exception as exc:
            raise ApprovalRequired("approval store unavailable") from exc
        if record is None:
            return "denied"
        if getattr(record, "requester_id", None) != self._requester:
            # a record belongs to one requester; another session's adapter gets nothing
            return "denied"
        try:
            args = json.loads(record.args) if isinstance(record.args, str) else dict(record.args)
            scope_ok = (
                args["source_id"] == source_id
                and args["host"] == host
                and path_in_prefix(path, args["path_prefix"])
            )
        except (KeyError, TypeError, ValueError):
            return "denied"
        if not scope_ok:
            return "denied"
        return self._evaluate(record, now=self._now(), requester_id=self._requester)  # type: ignore[return-value]


_factory: Callable[[Any], Any] | None = None


def set_approval_factory(factory: Callable[[Any], Any] | None) -> None:
    global _factory
    _factory = factory


def approval_for(session: Any) -> Any:
    """The per-session adapter. Unwired means refuse, not allow."""
    if _factory is None:
        raise ApprovalRequired("no approval store is wired")
    return _factory(session)
