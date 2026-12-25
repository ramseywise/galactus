"""The no-check baseline arm: retrieve the top 5 in code, one gateway call, no output check.

It exists only as the comparison for the graph arm and is never gated. It retrieves with the
same call the graph's tool makes (`run_tool("search_text", ..., k=5)` inside the resolved
supplier), so the baseline-versus-graph delta compares like with like (NEW-18). It applies no
`check_output` and no regeneration: the one reply is parsed, and the source contract is
computed in code by matching the quote against the retrieved chunks, else it is None.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if not any(Path(entry or ".").resolve() == _SRC.resolve() for entry in sys.path):
    sys.path.insert(0, str(_SRC))

from document_assistant.gateway import Gateway  # noqa: E402
from document_assistant.query.input_checks import EntityUnresolved, resolve  # noqa: E402
from document_assistant.query.output_checks import parse_reply  # noqa: E402
from document_assistant.query.state import QueryResult, Source  # noqa: E402
from document_assistant.stores import Chunk, ScopedStores  # noqa: E402
from document_assistant.tools import run_tool  # noqa: E402

BASELINE_SYSTEM = (
    "You answer questions about one supplier's contracts from the clauses given. Reply with "
    'JSON only, in the form {"answer": "<your answer>", "quote": "<one clause, copied '
    'verbatim>"}. Say nothing else.'
)


def retrieve_top5(handle: ScopedStores, question: str) -> list[Chunk]:
    """The top 5 chunks within the supplier the question names; none when it names none."""
    try:
        found = resolve(question, handle.counterparties())
    except EntityUnresolved:
        return []  # no supplier, no tool call: treated as no hits (FB-048)
    result = run_tool("search_text", {"query": question, "k": 5}, handle, counterparty=found.entity)
    return list(result.data) if result.status == "ok" else []


def _prompt(question: str, chunks: list[Chunk]) -> str:
    lines = "\n".join(f"{c.clause_id} | {c.title} | {c.text}" for c in chunks)
    return f"{question}\n\nClauses:\n{lines}"


def run_baseline(question: str, handle: ScopedStores, gateway: Gateway) -> QueryResult:
    """One question, at most one gateway call, no check; the result shape is the graph's."""
    chunks = retrieve_top5(handle, question)  # looked up on the module so a test can patch it
    if not chunks:
        return QueryResult(outcome="abstained", reason="no_hits")
    try:
        response = gateway.complete(
            [{"role": "user", "content": _prompt(question, chunks)}], system=BASELINE_SYSTEM
        )
    except Exception as error:  # noqa: BLE001 — any call failure is a named state
        return QueryResult(
            outcome="refused",
            reason="gateway_error",
            model_calls=0,
            detail=type(error).__name__,
        )
    parsed = parse_reply(response.text)
    if parsed is None or not parsed.quote.strip():
        return QueryResult(
            outcome="abstained", reason="no_quote", model_calls=1, tokens=response.tokens
        )
    match = next((c for c in chunks if c.text == parsed.quote), None)
    sources: list[Source] = []
    if match is not None:
        sources = [
            Source(
                clause_id=match.clause_id,
                contract_id=match.contract_id,
                company=match.company,
                counterparty=match.counterparty,
            )
        ]
    return QueryResult(
        outcome="answered",
        reason=None,
        answer=parsed.answer,
        quote=parsed.quote,
        source=sources,
        model_calls=1,
        tokens=response.tokens,
    )


def source_contract_id(result: QueryResult) -> str | None:
    """The contract the answer is sourced to, or None (computed in code, never by the model)."""
    return result.source[0].contract_id if result.source else None
