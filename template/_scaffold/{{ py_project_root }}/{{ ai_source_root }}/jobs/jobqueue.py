"""The queue seam and the in-process queue.

Named `jobqueue`, not `queue`, which would shadow the standard library. A message
body is the job id only: owner, payload and status live in the store, so a message
field can never carry tenant scope.

The in-process queue is single-process and for tests and local development; it is
never the default backend (`JobSettings.queue_backend` has no default).
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

# How long a message read from the dead-letter queue stays hidden. A replay pass
# reads each message once because the ones it leaves are hidden for this long.
REPLAY_VISIBILITY_S = 60.0


@dataclass(frozen=True)
class Message:
    job_id: str
    handle: Any
    receive_count: int


class Queue(Protocol):
    def send(self, job_id: str) -> None: ...

    def receive(self, visibility_s: float) -> Message | None: ...

    def ack(self, handle: Any) -> None: ...

    def release(self, handle: Any, delay_s: float) -> None:
        """Make the message visible again after `delay_s`."""
        ...

    def dead_letter(self, handle: Any) -> None:
        """Move the message to the dead-letter queue (send first, then delete)."""
        ...

    def receive_dead(self, visibility_s: float = REPLAY_VISIBILITY_S) -> Message | None: ...

    def ack_dead(self, handle: Any) -> None: ...


@dataclass
class _Entry:
    id: int
    job_id: str
    visible_at: float
    receive_count: int = 0


class LocalQueue:
    """In-process queue with visibility, receive counting and a dead list.

    `max_receives` is the redrive analogue: a message that has been received
    `max_receives` times and is still not acked moves to the dead list on the next
    receive attempt. Pass `max_receives=None` for a queue with no redrive.
    """

    def __init__(
        self,
        max_receives: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max = max_receives
        self._clock = clock
        self._ids = itertools.count(1)
        self._main: list[_Entry] = []
        self._dead: list[_Entry] = []
        self._lock = threading.Lock()

    @property
    def dead(self) -> list[str]:
        with self._lock:
            return [e.job_id for e in self._dead]

    def depth(self) -> int:
        with self._lock:
            return len(self._main)

    def send(self, job_id: str) -> None:
        with self._lock:
            self._main.append(_Entry(next(self._ids), job_id, self._clock()))

    def receive(self, visibility_s: float) -> Message | None:
        with self._lock:
            now = self._clock()
            for entry in list(self._main):
                if entry.visible_at > now:
                    continue
                if self._max is not None and entry.receive_count >= self._max:
                    self._main.remove(entry)
                    entry.visible_at = now
                    self._dead.append(entry)
                    continue
                entry.receive_count += 1
                entry.visible_at = now + visibility_s
                return Message(entry.job_id, entry.id, entry.receive_count)
            return None

    def _find(self, handle: Any, pool: list[_Entry]) -> _Entry | None:
        for entry in pool:
            if entry.id == handle:
                return entry
        return None

    def ack(self, handle: Any) -> None:
        with self._lock:
            entry = self._find(handle, self._main)
            if entry is not None:
                self._main.remove(entry)

    def release(self, handle: Any, delay_s: float) -> None:
        with self._lock:
            entry = self._find(handle, self._main)
            if entry is not None:
                entry.visible_at = self._clock() + max(0.0, delay_s)

    def dead_letter(self, handle: Any) -> None:
        with self._lock:
            entry = self._find(handle, self._main)
            if entry is not None:
                self._main.remove(entry)
                entry.visible_at = self._clock()
                self._dead.append(entry)

    def receive_dead(self, visibility_s: float = REPLAY_VISIBILITY_S) -> Message | None:
        with self._lock:
            now = self._clock()
            for entry in self._dead:
                if entry.visible_at <= now:
                    entry.visible_at = now + visibility_s
                    return Message(entry.job_id, entry.id, entry.receive_count)
            return None

    def ack_dead(self, handle: Any) -> None:
        with self._lock:
            entry = self._find(handle, self._dead)
            if entry is not None:
                self._dead.remove(entry)
