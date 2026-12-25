"""State for the supervisor graph. Separate from the single agent's State on purpose."""

from __future__ import annotations

from typing import Annotated, NotRequired, TypedDict

from .handoff import TerminalState


def _count(current: int | None, update: int | None) -> int:
    """Counting reducer. `None` resets to 0 (the guardrail node uses it, so a reused thread
    does not carry one turn's handoffs into the next)."""
    if update is None:
        return 0
    return (current or 0) + update


class SupervisorState(TypedDict):
    message: str
    handoff_count: NotRequired[Annotated[int, _count]]
    # Set by the input guardrail (the single graph's guardrail_node), read by main.py.
    blocked: NotRequired[bool]
    block_reason: NotRequired[str]
    notes: NotRequired[list[str]]
    evidence_count: NotRequired[int]
    # Model text is written only by compose_worker; the abstain node writes the
    # fixed ABSTAIN_ANSWER, which is code, not model output.
    answer: NotRequired[str]
    answer_length: NotRequired[int]
    terminal_state: NotRequired[TerminalState | None]
    terminal_reason: NotRequired[str]
