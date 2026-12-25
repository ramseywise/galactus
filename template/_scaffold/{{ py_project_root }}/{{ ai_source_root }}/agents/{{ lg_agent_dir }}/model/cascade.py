"""Model cascade seam: ask a cheap model first, escalate the final answer on a failed check.

Off by default: ``settings.lg_strong_model`` is empty. Escalation is a spend path, so
the call site logs ``cascade.escalated`` with the reason, escalates at most once per
generation, and only on the final-answer turn (never mid tool loop, which would replay
tool calls). Triggers are computed in code; there is no self-reported confidence.
"""

from __future__ import annotations

from ..settings import settings


def strong_model() -> str | None:
    # empty -> off. This only reads the setting; it does not catch escalation failures
    # (those are handled at the call site, which falls back to the cheap answer).
    return settings.lg_strong_model.strip() or None


def escalation_reason(
    *, text: str, stop_reason: str | None, guard_clean: bool, stalled: bool = False
) -> str | None:
    """Why the cheap answer should be re-asked of the strong model, or None."""
    if stalled:
        return "stall"
    if not guard_clean:
        return "output_check"
    if not text.strip():
        return "empty_text"
    if stop_reason == "max_tokens":
        return "max_tokens"
    return None
