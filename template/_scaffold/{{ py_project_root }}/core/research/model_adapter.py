"""ModelPort over one injected ``complete`` function.

``complete(system, user, max_tokens) -> (text, usage)`` is bound by the render's factory
(``agents/deep_research/model/gateway.py``), the one file that builds a client. Model JSON that
does not match the schema returns ``Reply(parsed=False)`` and the run abstains. An exception
from ``complete`` is not swallowed here: the node maps it to a ``model_error`` stop.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from core.research.claims import Claim
from core.research.ports import Reply, Usage, cite_prompt, plan_prompt

Complete = Callable[[str, str, int], "tuple[str, Usage]"]


def _load(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            return json.loads(text[start : end + 1])
        except ValueError:
            return None


def _strs(items: Any, keys: tuple[str, ...]) -> bool:
    return isinstance(items, list) and all(
        isinstance(i, dict) and all(isinstance(i.get(k), str) for k in keys) for i in items
    )


class GatewayModel:
    def __init__(self, complete: Complete, model: str, max_tokens: int = 1000):
        self._complete = complete
        self.model = model
        self._max_tokens = max_tokens

    def plan(self, question: str) -> Reply:
        system, user = plan_prompt(question)
        text, usage = self._complete(system, user, self._max_tokens)
        data = _load(text)
        queries = data.get("queries") if isinstance(data, dict) else None
        if (
            not isinstance(queries, list)
            or not queries
            or not all(isinstance(q, str) and q for q in queries)
        ):
            return Reply(None, usage, parsed=False)
        return Reply(queries, usage)

    def cite(self, question: str, docs: Sequence[tuple[str, str]]) -> Reply:
        system, user = cite_prompt(question, docs)
        text, usage = self._complete(system, user, self._max_tokens)
        data = _load(text)
        claims = data.get("claims") if isinstance(data, dict) else None
        if not _strs(claims, ("claim", "source_id", "quote")):
            return Reply(None, usage, parsed=False)
        return Reply([Claim(c["claim"], c["source_id"], c["quote"]) for c in claims], usage)
