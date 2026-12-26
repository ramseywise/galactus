"""A scripted ModelPort for tests and the offline run: fixed replies, fixed usage, call counts.

Each script entry is a ``Reply``, an exception instance (raised, to model a failing call) or a
callable ``(question, docs_or_None) -> Reply``. Entries are replayed in order; running past the
end raises ``IndexError`` so a test notices an unexpected extra call.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from core.research.claims import Claim
from core.research.ports import Reply

DEFAULT_USAGE = (1000, 200)


class ScriptedModel:
    def __init__(self, plan: Sequence[Any] = (), cite: Sequence[Any] = ()):
        self._plan = list(plan)
        self._cite = list(cite)
        self.plan_calls = 0
        self.cite_calls = 0
        self.last_cite_docs: list[tuple[str, str]] | None = None

    @property
    def calls(self) -> int:
        return self.plan_calls + self.cite_calls

    @staticmethod
    def _play(entry: Any, *args: Any) -> Reply:
        if isinstance(entry, BaseException):
            raise entry
        return entry(*args) if callable(entry) else entry

    def plan(self, question: str) -> Reply:
        self.plan_calls += 1
        return self._play(self._plan[self.plan_calls - 1], question, None)

    def cite(self, question: str, docs: Sequence[tuple[str, str]]) -> Reply:
        self.cite_calls += 1
        self.last_cite_docs = list(docs)
        return self._play(self._cite[self.cite_calls - 1], question, docs)


def claims_reply(*claims: dict[str, str], usage=DEFAULT_USAGE) -> Reply:
    return Reply([Claim(c["claim"], c["source_id"], c["quote"]) for c in claims], usage)


def queries_reply(*queries: str, usage=DEFAULT_USAGE) -> Reply:
    return Reply(list(queries), usage)
