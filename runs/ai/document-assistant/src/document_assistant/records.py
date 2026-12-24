"""Records shared by every layer: the session scope and what the gateway returns.

`CompanyScope` is defined here and only here. Later slices import it; none defines or
subclasses it. The company comes from the session, never from a model argument
(`agent-safety.md` section 4, contract 3).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CompanyScope(BaseModel):
    """The per-session company. Required, no default, never empty after stripping."""

    model_config = ConfigDict(frozen=True)

    company: str

    @field_validator("company")
    @classmethod
    def _non_empty_after_strip(cls, value: str) -> str:
        # `min_length=1` alone accepts "   ", so strip first and reject an empty result.
        stripped = value.strip()
        if not stripped:
            raise ValueError("company must not be empty or whitespace only")
        return stripped


class ToolCall(BaseModel):
    """A tool call the model asked for. It carries no company: scope is the session's."""

    model_config = ConfigDict(frozen=True)

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class GatewayResponse(BaseModel):
    """One model reply: the text, any tool call, and tokens (input plus output)."""

    model_config = ConfigDict(frozen=True)

    text: str = ""
    tool_call: ToolCall | None = None
    tokens: int = 0
