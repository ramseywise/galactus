"""State for the voice graph. Everything the caller must carry between invocations is
here as plain data (`guard`, `shown`, `draft`): the graph has no checkpointer."""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

Status = Literal[
    "running",
    "awaiting_caller",
    "written",
    "stale",
    "incomplete",
    "not_confirmed",
    "ended",
    "abstained",
    "refused",
]


class VoiceState(TypedDict):
    utterance: str
    # Carried by the caller: the guard counters (ToolGuard.to_json()), what was last read
    # back (Shown.to_dict()) and the draft (Draft.to_dict()). Validated on every entry.
    guard: NotRequired[str | None]
    shown: NotRequired[dict[str, Any] | None]
    draft: NotRequired[dict[str, Any] | None]
    steps: NotRequired[int]
    bad_turns: NotRequired[int]
    replies: NotRequired[list[str]]
    tool_results: NotRequired[list[dict[str, Any]]]
    last_error: NotRequired[str]
    status: NotRequired[Status]
    reason: NotRequired[str]
