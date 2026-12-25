"""Chunking: one chunk per clause. No windowing, no overlap; the clause is the unit."""

from __future__ import annotations

from dataclasses import dataclass

from document_assistant.ingest.parse import ParsedContract


@dataclass(frozen=True)
class ChunkRecord:
    clause_id: str
    contract_id: str
    ordinal: int
    counterparty: str
    title: str
    text: str


def chunk_contract(parsed: ParsedContract) -> list[ChunkRecord]:
    """Clause order, title and text verbatim, the counterparty on every chunk."""
    return [
        ChunkRecord(
            clause_id=clause.clause_id,
            contract_id=parsed.contract_id,
            ordinal=clause.ordinal,
            counterparty=parsed.counterparty,
            title=clause.title,
            text=clause.text,
        )
        for clause in parsed.clauses
    ]
