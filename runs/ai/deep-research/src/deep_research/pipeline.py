"""Build the template graph over the offline corpus and a scripted model, and run it.

Everything here is fake: documents are synthetic fixtures, the model replays a script, no
network, no spend. The point is to run the template's real graph and check what it keeps and cuts.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

# paths puts the template root on sys.path, so it must be imported before core.
# isort: off
from deep_research import paths
from deep_research.prices import MODEL, price_fn
from core.research.budget import Budget
from core.research.claims import Claim
from core.research.nodes import Deps, initial_state
from core.research.offline import OfflineCorpus
from core.research.ports import Document, FetchFailed, Hit, Reply, SearchFailed, SearchSchemaError
from core.research.scripted import ScriptedModel, queries_reply
# isort: on

DEFAULT_QUESTION = "What was Northwind revenue in 2023?"
MAX_INPUT_TOKENS = 20_000
MAX_OUTPUT_TOKENS = 1_000


class FaultySearch:
    """Wraps a search port and injects one fault: a search that fails, an unreadable response, or fetches that fail."""

    def __init__(self, inner, *, search: str | None = None, fetch_fail: Sequence[str] | str = ()):
        self._inner = inner
        self._search = search
        self._fetch_fail = "all" if fetch_fail == "all" else set(fetch_fail)

    def search(self, query: str, k: int) -> list[Hit]:
        if self._search == "timeout":
            raise SearchFailed("timeout")
        if self._search == "schema":
            raise SearchSchemaError("unexpected response shape")
        return self._inner.search(query, k)

    def fetch(self, doc_id: str) -> Document:
        if self._fetch_fail == "all" or doc_id in self._fetch_fail:
            raise FetchFailed(f"fetch failed for {doc_id}")
        return self._inner.fetch(doc_id)


def script_entry(entry: dict[str, Any]) -> Any:
    """One cite script entry from its JSON form."""
    if "raise" in entry:
        return RuntimeError(str(entry["raise"]))
    usage = tuple(entry.get("usage", (1000, 200)))
    if entry.get("usage") == "unreadable":
        usage = (None, None)
    if entry.get("malformed"):
        return Reply([], usage, parsed=False)
    return Reply(
        [Claim(c["claim"], c["source_id"], c["quote"]) for c in entry.get("claims", [])], usage
    )


def build_budget(
    *, model: str = MODEL, max_usd: float = 0.05, max_steps: int = 8, price=price_fn
) -> Budget:
    return Budget(model, max_usd, max_steps, MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS, price)


def run(
    question: str = DEFAULT_QUESTION,
    *,
    cite: Sequence[Any] = (),
    plan: Sequence[Sequence[str]] | None = None,
    corpus_dir: Path | None = None,
    fault: dict[str, Any] | None = None,
    model: str = MODEL,
    max_usd: float = 0.05,
    max_steps: int = 8,
    k: int = 5,
    max_docs: int = 3,
    search_usd_per_call: float = 0.0,
    price=price_fn,
) -> tuple[dict[str, Any], ScriptedModel, Budget]:
    """Run the graph once. Raises ``BudgetConfigError`` for an unpriced model or a bad cap."""
    corpus = OfflineCorpus(corpus_dir or paths.CORPUS_DIR)
    search = FaultySearch(corpus, **fault) if fault else corpus
    budget = build_budget(model=model, max_usd=max_usd, max_steps=max_steps, price=price)
    scripted = ScriptedModel(
        plan=[queries_reply(*q) for q in plan or ()],
        cite=[script_entry(c) if isinstance(c, dict) else c for c in cite],
    )
    deps = Deps(
        search=search,
        model=scripted,
        budget=budget,
        k=k,
        max_docs=max_docs,
        use_model_planning=plan is not None,
        search_usd_per_call=search_usd_per_call,
    )
    graph = paths.graph_module().build_graph(deps)
    return graph.invoke(initial_state(question)), scripted, budget
