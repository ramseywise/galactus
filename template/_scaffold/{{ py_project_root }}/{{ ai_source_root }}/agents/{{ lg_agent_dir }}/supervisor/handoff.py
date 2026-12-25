"""The one thing the router model is allowed to say: who goes next, and why.

Everything that decides whether the turn *ends* lives in code (graph.py), not here
and not in a prompt. The model's output is parsed against this schema; anything
else is treated as "no valid handoff" and the turn abstains.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

Target = Literal["lookup", "compose", "finish", "abstain"]
TerminalState = Literal["answered", "abstained", "handoff_cap"]

# Handoffs to a worker per turn. The router is asked at most this many times.
DEFAULT_MAX_HANDOFFS = 4

# Code-owned. An abstained turn never returns model text as its answer.
ABSTAIN_ANSWER = "I can't answer that reliably, so I am handing it back instead of guessing."


class Handoff(BaseModel):
    """A handoff carries a target and a reason. No scope, tenant or credential field."""

    model_config = ConfigDict(extra="forbid")

    target: Target
    reason: str


def parse_handoff(raw: object) -> Handoff | None:
    """Return a Handoff, or None on any parse or schema error (never raises)."""
    try:
        if isinstance(raw, Handoff):
            return raw
        if isinstance(raw, (str, bytes)):
            raw = json.loads(raw)
        if not isinstance(raw, dict):
            return None
        return Handoff.model_validate(raw)
    except (ValueError, ValidationError, TypeError):
        return None
