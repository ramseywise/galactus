"""Copier answer validation: the model proposes, code accepts or rejects.

A rejected answer is recorded, never repaired (spec § Harness "Copier answers are valid").
The enumerated values are read from ``copier.yaml`` at run time through ``sections.py``'s
allowed-read check, so a renamed choice fails here and not in a render.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from prototyper.runfs import make_slug
from prototyper.sections import _read_allowed

NAME_RE = re.compile(r"[A-Za-z0-9 _-]{1,40}")  # used with fullmatch: `$` would admit a newline

# Every answer the package may pass to copier, and how it is validated. "enum" and "multi"
# need choices from copier.yaml; with none present the answer is rejected (fail closed, A15).
ANSWER_KINDS: dict[str, str] = {
    "project_name": "text",
    "project_type": "enum",
    "primary_chat_agent": "enum",
    "agent_tools": "multi",
    "agent_memory": "enum",
    "human_approval": "enum",
    "include_rag_agent": "bool",
    "vector_backend": "enum",
    "corpus_pipeline_kind": "enum",
    "enable_postgres_checkpointer": "bool",
    "observability_provider": "enum",
    "include_security_guards": "bool",
    "include_interaction_evals": "bool",
    "deployment_target": "enum",
    "external_systems": "multi",
}
ENUMERATED = tuple(k for k, v in ANSWER_KINDS.items() if v in ("enum", "multi"))


class ChoicesMissing(LookupError):
    """A question the package enumerates has no ``choices`` in copier.yaml."""


@dataclass(frozen=True)
class Rejection:
    key: str
    value: Any
    reason: str


def _values(choices: Any) -> list[str]:
    """Answer values of a copier ``choices`` block (a label->value map, or a list)."""
    if isinstance(choices, dict):
        return [str(v) for v in choices.values()]
    out = []
    for item in choices:
        out.append(str(item["value"]) if isinstance(item, dict) and "value" in item else str(item))
    return out


def load_choices(repo_root: Path | str | None = None) -> dict[str, list[str]]:
    root = Path(repo_root) if repo_root is not None else None
    doc = yaml.safe_load("\n".join(_read_allowed("copier.yaml", root)))
    found: dict[str, list[str]] = {}
    for key, spec in doc.items():
        if isinstance(spec, dict) and spec.get("choices"):
            found[key] = _values(spec["choices"])
    missing = [name for name in ENUMERATED if name not in found]
    if missing:
        raise ChoicesMissing(f"copier.yaml has no choices for: {', '.join(missing)}")
    return found


def validate_answers(
    proposed: dict[str, Any], choices: dict[str, list[str]]
) -> tuple[dict[str, Any], list[Rejection]]:
    accepted: dict[str, Any] = {}
    rejected: list[Rejection] = []
    for key, value in proposed.items():
        kind = ANSWER_KINDS.get(key)
        if kind is None:
            rejected.append(Rejection(key, value, "unknown answer"))
        elif kind == "text":
            if isinstance(value, str) and NAME_RE.fullmatch(value):
                accepted[key] = value
            else:
                rejected.append(Rejection(key, value, f"must match {NAME_RE.pattern}"))
        elif kind == "bool":
            if isinstance(value, bool):
                accepted[key] = value
            else:
                rejected.append(Rejection(key, value, "must be a bool"))
        else:
            allowed = choices.get(key)
            if not allowed:
                rejected.append(Rejection(key, value, "no choices known for this question"))
            elif kind == "enum":
                if isinstance(value, str) and value in allowed:
                    accepted[key] = value
                else:
                    rejected.append(Rejection(key, value, f"not one of {allowed}"))
            else:  # multi
                if isinstance(value, list) and all(
                    isinstance(v, str) and v in allowed for v in value
                ):
                    accepted[key] = list(value)
                else:
                    rejected.append(Rejection(key, value, f"not a list drawn from {allowed}"))
    return accepted, rejected


def derive_project_name(prd_path: Path | str) -> str:
    """The project name comes from the PRD filename, never from the model."""
    name = make_slug(prd_path).replace("-", " ").title()
    if not NAME_RE.fullmatch(name):  # unreachable for a slug, kept as a loud guard
        raise ValueError(f"derived project name {name!r} fails {NAME_RE.pattern}")
    return name
