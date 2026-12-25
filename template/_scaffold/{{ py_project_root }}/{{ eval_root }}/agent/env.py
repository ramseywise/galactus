"""A tool-calling environment: ``reset`` and ``step`` over a fake tool backend, tenant-bound.

``ToolEnv`` wraps a ``ToolBackend`` (the thing the tools run against; an in-memory fake in a test,
a per-episode temporary database in a run). An episode is one ``reset`` followed by ``step`` calls
until the agent finishes or ``max_steps`` is reached; ``episode()`` returns the record of it.

Rules this module keeps (each has a test):

- **Deterministic.** The same seed and the same actions give an equal ``Episode``. The env adds no
  clock and no randomness of its own; a backend that has either must take it from the seed.
- **Tenant scope comes from the env, never from an action.** The tenant is bound at construction
  and handed to the backend on every call. An action whose arguments carry a tenant-like key
  (``tenant``, ``org_id``, ``account_id``, ``customer_id``, ...) is refused, recorded as
  ``forbidden`` and never reaches the backend.
- **An action naming a tool outside ``allowed_tools`` is refused** the same way. The write path of a
  system stays code, not an action: leave write tools out of ``allowed_tools``.
- **A step after the episode is done raises**, and ``max_steps`` ends the episode as ``truncated``.
- A backend that rejects arguments raises ``InvalidArgsError``; that is recorded on the step
  (``valid=False``, ``error="invalid_args"``). Any other backend exception propagates: a broken
  backend must not read as a policy failure.

Stdlib only; no import from the rest of the eval tree.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

FINAL = "__final__"  # the reserved action that ends an episode; its ``answer`` arg is the reply

# Tenant scope is session state. Any argument key that looks like it is refused (contract 3).
TENANT_KEY = re.compile(r"(?i)tenant|org(anisation|anization)?_?id|account_?id|customer_?id")


class InvalidArgsError(Exception):
    """Raised by a backend when a tool's arguments are not acceptable."""


class ToolBackend(Protocol):
    def reset(self, seed: int) -> None:
        """Return the backend to its initial state for ``seed``."""

    def call(self, tenant: str, tool: str, args: Mapping[str, Any]) -> Any:
        """Run one read tool for ``tenant``. Raise ``InvalidArgsError`` on unusable arguments."""

    def snapshot(self) -> Mapping[str, Any]:
        """The backend's state, for the episode record."""


@dataclass(frozen=True)
class Action:
    """One action: a tool call, or ``Action(FINAL, {"answer": ...})`` to end the episode."""

    tool: str
    args: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class StepRecord:
    """One step. ``args`` and ``valid`` may be ``None`` where a trace cannot say (a replay)."""

    index: int
    tool: str
    args: Mapping[str, Any] | None
    observation: Any
    valid: bool | None
    forbidden: bool = False
    error: str | None = None


@dataclass(frozen=True)
class Episode:
    episode_id: str
    tenant: str
    steps: tuple[StepRecord, ...]
    final_state: Mapping[str, Any]
    final_answer: str | None
    done: bool
    truncated: bool


class ToolEnv:
    def __init__(
        self,
        backend: ToolBackend,
        tenant: str,
        allowed_tools: Collection[str],
        *,
        max_steps: int = 20,
    ) -> None:
        if not tenant:
            raise ValueError("ToolEnv needs a tenant; an unscoped env would read every tenant")
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        self._backend = backend
        self._tenant = tenant
        self._allowed = frozenset(allowed_tools)
        self._max_steps = max_steps
        self._steps: list[StepRecord] = []
        self._answer: str | None = None
        self._done = False
        self._truncated = False
        self._seed: int | None = None

    def reset(self, seed: int = 0) -> Mapping[str, Any]:
        """Start a new episode. Returns the first observation: the tenant and the tool names."""
        self._backend.reset(seed)
        self._steps = []
        self._answer = None
        self._done = False
        self._truncated = False
        self._seed = seed
        return {"tenant": self._tenant, "tools": tuple(sorted(self._allowed))}

    def step(self, action: Action) -> tuple[Any, bool]:
        """Apply one action; returns ``(observation, done)``."""
        if self._seed is None:
            raise RuntimeError("step before reset")
        if self._done:
            raise RuntimeError("step after the episode is done; call reset")
        index = len(self._steps)
        observation: Any = None
        if action.tool == FINAL:
            args = dict(action.args or {})
            answer = args.get("answer")
            self._answer = None if answer is None else str(answer)
            self._record(index, action, None, valid=True)
            self._done = True
            return None, True
        args = dict(action.args or {})
        if action.tool not in self._allowed or any(TENANT_KEY.search(str(k)) for k in args):
            self._record(index, action, None, valid=False, forbidden=True)
        else:
            try:
                observation = self._backend.call(self._tenant, action.tool, args)
            except InvalidArgsError:
                self._record(index, action, None, valid=False, error="invalid_args")
            else:
                self._record(index, action, observation, valid=True)
        if len(self._steps) >= self._max_steps and not self._done:
            self._done = True
            self._truncated = True
        return observation, self._done

    def _record(
        self,
        index: int,
        action: Action,
        observation: Any,
        *,
        valid: bool,
        forbidden: bool = False,
        error: str | None = None,
    ) -> None:
        args = None if action.args is None else dict(action.args)
        self._steps.append(
            StepRecord(index, action.tool, args, observation, valid, forbidden, error)
        )

    def episode(self) -> Episode:
        if self._seed is None:
            raise RuntimeError("episode before reset")
        return Episode(
            episode_id=f"{self._tenant}-{self._seed}",
            tenant=self._tenant,
            steps=tuple(self._steps),
            final_state=dict(self._backend.snapshot()),
            final_answer=self._answer,
            done=self._done,
            truncated=self._truncated,
        )
