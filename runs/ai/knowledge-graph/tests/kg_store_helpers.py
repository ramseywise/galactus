"""Shared builders for the store tests: one triple + evidence + judgement in one call."""

from __future__ import annotations

from kg.models import Evidence, Judgement, Tier, Triple
from kg.store import SqliteStore

NEO4J_SKIP_REASON = "neo4j: NEO4J_URI not set"
"""Neo4j tests skip with this exact reason; the summary hook in `conftest.py` counts on it, because the
`neo4j` marker would have to be registered in the root `pyproject.toml`."""

TEST_BUILD_PREFIX = "kgtest-"
"""Both constants live here and not in `conftest.py`: every test directory in this repo is
collected in one pytest session, so `from conftest import ...` resolves to whichever
`conftest.py` was imported first."""


def put(
    store: SqliteStore,
    build_id: str,
    s: str,
    rel: str,
    o: str,
    *,
    page: str = "eval/p.md",
    tier: Tier = "accept",
    quote: str | None = None,
    score: float = 0.9,
) -> Triple:
    quote = quote or f"{s} {rel} {o} in this sentence."
    t = Triple(
        subject=s,
        subject_type="Method",
        relation=rel,
        object=o,
        object_type="Metric",
        page_path=page,
    )
    ev = Evidence(quote=quote, span=(0, len(quote)), page_path=page)
    j = Judgement(seat="judge-a", label="supported", score=score, model="fake")
    store.write_triple(build_id, t, ev, j, tier)
    return t


def promoted(store: SqliteStore, build_id: str, profile_hash: str = "p0") -> str:
    store.open_build(build_id, "pack0", profile_hash)
    store.set_build_status(build_id, "promoted")
    return build_id
