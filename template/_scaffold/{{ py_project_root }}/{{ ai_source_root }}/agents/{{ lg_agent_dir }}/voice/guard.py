"""The tool guard: every model tool call passes here, in code, before it runs.

Re-derived from the order-voice reference run (`core/voice_limits.py`), without an enforced
spend cap (a later slice, once a live model spends). Checks run in this order and the first
failure is the answer:

  1. the tool is on the allow-list
  2. the arguments are a mapping
  3. no forbidden key at any depth (tenant, credentials), counted as an attempt
  4. the tool's own argument validator accepts them
  5. spend is known (`spent_usd` None refuses: a check that cannot run never widens access;
     the value itself is not capped in this slice)
  6. per-turn cap, 7. session cap, 8. the same call twice in a row

A refusal is a returned value, never an exception, and a refused call does not count toward
the caps. Counters are plain integers: `to_json()` / `from_json()` let the caller hold them
between invocations, so a new invocation cannot reset them.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .refusals import ToolRefused, forbidden_key

Validator = Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class VoiceLimits:
    max_calls_per_turn: int = 4
    max_calls_per_session: int = 20
    max_forbidden_attempts: int = 2


@dataclass(frozen=True)
class Allowed:
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class Refused:
    reason: str
    fatal: bool = False  # True ends the session (too many forbidden attempts)

    def as_exception(self) -> ToolRefused:
        return ToolRefused(self.reason)


def _canonical(name: str, args: dict[str, Any]) -> str:
    return name + json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)


class ToolGuard:
    def __init__(self, validators: Mapping[str, Validator], limits: VoiceLimits | None = None):
        self.validators = dict(validators)
        self.limits = limits or VoiceLimits()
        self.turn_calls = 0
        self.session_calls = 0
        self.forbidden_attempts = 0
        self.last_call = ""

    def begin_turn(self) -> None:
        """A new caller turn: the per-turn counter and the repeat check start over."""
        self.turn_calls = 0
        self.last_call = ""

    def check(self, name: str, args: Any, spent_usd: float | None) -> Allowed | Refused:
        validator = self.validators.get(name)
        if validator is None:
            return Refused(f"tool_outside_allow_list:{str(name)[:60]}")
        if not isinstance(args, dict):
            return Refused("bad_arguments:not_a_mapping")
        bad = forbidden_key(args)
        if bad:
            self.forbidden_attempts += 1
            fatal = self.forbidden_attempts >= self.limits.max_forbidden_attempts
            return Refused(f"forbidden_argument:{bad.lower()}", fatal=fatal)
        try:
            valid = bool(validator(args))
        except Exception:
            valid = False
        if not valid:
            return Refused(f"bad_arguments:{name}")
        if spent_usd is None:
            return Refused("spend_unknown")
        if self.turn_calls >= self.limits.max_calls_per_turn:
            return Refused("turn_cap")
        if self.session_calls >= self.limits.max_calls_per_session:
            return Refused("session_cap")
        key = _canonical(name, args)
        if key == self.last_call:
            return Refused("repeat_call")
        self.turn_calls += 1
        self.session_calls += 1
        self.last_call = key
        return Allowed(name, args)

    def to_json(self) -> str:
        return json.dumps(
            {
                "turn_calls": self.turn_calls,
                "session_calls": self.session_calls,
                "forbidden_attempts": self.forbidden_attempts,
                "last_call": self.last_call,
            }
        )

    @classmethod
    def from_json(
        cls, raw: str, validators: Mapping[str, Validator], limits: VoiceLimits | None = None
    ) -> ToolGuard:
        """Raises ValueError on anything but the exact shape `to_json` writes."""
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            raise ValueError("guard state is not JSON") from None
        counters = ("turn_calls", "session_calls", "forbidden_attempts")
        if not isinstance(data, dict) or set(data) != {*counters, "last_call"}:
            raise ValueError("guard state has the wrong keys")
        for key in counters:
            value = data[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"guard state field {key} is not a count")
        if not isinstance(data["last_call"], str):
            raise ValueError("guard state field last_call is not text")
        guard = cls(validators, limits)
        guard.turn_calls = data["turn_calls"]
        guard.session_calls = data["session_calls"]
        guard.forbidden_attempts = data["forbidden_attempts"]
        guard.last_call = data["last_call"]
        return guard
