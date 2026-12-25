"""Slice A1, step 1: the hard question set and its discrimination gate.

The byte-identity pin compares every file the generator wrote before `questions_hard.json`
existed against hashes recorded from the unedited generator (seed 0, and seed 0 with
`--perturb-company c2`). The three gold files are pinned one by one; the other 300 or 301 files
are pinned by one digest over the sorted `<sha256>  ./<path>` listing.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from document_assistant.records import CompanyScope
from document_assistant.stores import (
    Stores,
    chunk_embedding_text,
    lexical_score,
    tokenise,
)

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
CORPUS_DIR = DA_ROOT / "evals" / "corpus"
GENERATOR = CORPUS_DIR / "corpus_gen.py"
COMPANIES = ("c1", "c2", "c3")
VARIANTS = ("synonym", "cross_language", "no_name", "two_topics")

if str(CORPUS_DIR) not in sys.path:
    sys.path.insert(0, str(CORPUS_DIR))
import hard_questions  # noqa: E402
import wording_en  # noqa: E402
import wording_hard  # noqa: E402

PINNED = {
    "seed0": {
        "gold/documents.json": "40b20352195c9034c196237e6194b7fc56358887184508f872add091fe43093e",
        "gold/questions.json": "160863a355e48636e04b8d52741fea9c619deb71b55d6f7eae6e6ae3cbe167e0",
        "gold/tenancy.json": "41135b34f29e4dc21828f92c8b9ae290d4d64b99c324216c1a43163364c09351",
        "files": 303,
        "digest": "76dbbf459bcdd10498fc20f08f000ac8a6b98e4ba13cef4e4961aa6b4119fd86",
    },
    "perturbed_c2": {
        "gold/documents.json": "8a28d20547d3ff3f66c9c75efae77919070eda1e20b9c9a0e1969614943b0cf5",
        "gold/questions.json": "160863a355e48636e04b8d52741fea9c619deb71b55d6f7eae6e6ae3cbe167e0",
        "gold/tenancy.json": "85fb544d554325149ef2466f995c5669ba78ef71dab8fd9e6135a12beac07d0b",
        "files": 304,
        "digest": "ec2a30c89c8a72412c4e21ad65dcbcd0b918d1a9f9dcbc73ca05233537315c45",
    },
}
NEW_FILE = "gold/questions_hard.json"
DENY_LIST = ("Google", "Microsoft", "Amazon", "Siemens", "Volkswagen", "Toyota", "Walmart")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _legacy_digest(root: Path) -> tuple[int, str]:
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != "questions_hard.json")
    listing = "".join(f"{_sha(p)}  ./{p.relative_to(root).as_posix()}\n" for p in files)
    return len(files), hashlib.sha256(listing.encode("utf-8")).hexdigest()


def _hard(corpus: Path) -> dict[str, Any]:
    return json.loads((corpus / NEW_FILE).read_text("utf-8"))  # type: ignore[no-any-return]


def _documents(corpus: Path) -> list[dict[str, Any]]:
    return json.loads((corpus / "gold" / "documents.json").read_text("utf-8"))  # type: ignore[no-any-return]


# --- 1. byte identity of everything written before this step ---------------------------------


@pytest.mark.parametrize(
    ("key", "fixture"), [("seed0", "corpus_seed0"), ("perturbed_c2", "corpus_perturbed_c2")]
)
def test_existing_generator_output_is_byte_identical(key, fixture, request):
    root: Path = request.getfixturevalue(fixture)
    pinned = PINNED[key]
    for rel in ("gold/documents.json", "gold/questions.json", "gold/tenancy.json"):
        assert _sha(root / rel) == pinned[rel], rel
    count, digest = _legacy_digest(root)
    assert count == pinned["files"]
    assert digest == pinned["digest"]


# --- 2. determinism ---------------------------------------------------------------------------


def _generate(out: Path, seed: int) -> Path:
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--seed", str(seed), "--out", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return out


def test_same_seed_same_file_and_other_seed_differs(corpus_seed0, tmp_path):
    again = _generate(tmp_path / "again", 0)
    other = _generate(tmp_path / "seed1", 1)
    base = (corpus_seed0 / NEW_FILE).read_bytes()
    assert (again / NEW_FILE).read_bytes() == base
    assert (other / NEW_FILE).read_bytes() != base


# --- 3. shape, counts, relevance, synonym rule ------------------------------------------------


def test_counts_rows_and_relevant_ids(corpus_seed0):
    data = _hard(corpus_seed0)
    rows = data["rows"]
    clause_company = {
        c["clause_id"]: doc["company"]
        for doc in _documents(corpus_seed0)
        if doc["type"] == "contract"
        for c in doc["clauses"]
    }
    seen: dict[str, dict[str, int]] = {cid: dict.fromkeys(VARIANTS, 0) for cid in COMPANIES}
    for row in rows:
        seen[row["company"]][row["variant"]] += 1
        assert row["relevant_clause_ids"], row
        assert row["clause_id"] in row["relevant_clause_ids"] or row["variant"] == "no_name"
        for clause_id in row["relevant_clause_ids"]:
            assert clause_company[clause_id] == row["company"]
        if row["variant"] == "no_name":
            assert "contract" not in row["question"].casefold()
    assert data["counts"] == seen
    for cid in COMPANIES:
        for variant in VARIANTS:
            assert 10 <= seen[cid][variant] <= hard_questions.MAX_PER_VARIANT


def test_no_name_rows_name_no_counterparty_and_two_topics_have_two(corpus_seed0):
    docs = _documents(corpus_seed0)
    counterparties = {d["counterparty"] for d in docs if d["type"] == "contract"}
    for row in _hard(corpus_seed0)["rows"]:
        if row["variant"] == "no_name":
            assert not any(cp.casefold() in row["question"].casefold() for cp in counterparties)
        if row["variant"] == "two_topics":
            assert len(row["relevant_clause_ids"]) == 2


def test_no_name_relevant_set_is_every_same_topic_same_figure_clause(corpus_seed0):
    docs = _documents(corpus_seed0)
    by_company: dict[str, list[tuple[str, str, tuple[str, str] | None]]] = {}
    for doc in docs:
        if doc["type"] != "contract":
            continue
        for c in doc["clauses"]:
            by_company.setdefault(doc["company"], []).append(
                (c["clause_id"], c["topic"], hard_questions.clause_figure(c["text"]))
            )
    topic_of = {cid: topic for rows in by_company.values() for cid, topic, _ in rows}
    for row in _hard(corpus_seed0)["rows"]:
        if row["variant"] != "no_name":
            continue
        own = next(f for cid, _, f in by_company[row["company"]] if cid == row["clause_id"])
        expected = sorted(
            cid
            for cid, topic, fig in by_company[row["company"]]
            if topic == topic_of[row["clause_id"]] and fig == own
        )
        assert row["relevant_clause_ids"] == expected


def test_every_synonym_scores_zero_against_its_own_clause(corpus_seed0):
    docs = {d["doc_id"]: d for d in _documents(corpus_seed0) if d["type"] == "contract"}
    # Every synonym against every clause variant of its topic, not only the drawn ones.
    for topic, phrase in wording_hard.SYNONYMS.items():
        for wording in (wording_en,):
            for variant in wording.CLAUSE_WORDING[topic]:
                text = variant.format(days=30, amount="1000.00", date="2025-01-01")
                chunk_tokens = set(
                    tokenise(chunk_embedding_text("", wording.TOPIC_TITLES[topic], text))
                )
                assert lexical_score(tokenise(phrase), chunk_tokens) == 0, (topic, phrase)
    # And against the real chunk, counterparty tokens removed.
    for row in _hard(corpus_seed0)["rows"]:
        if row["variant"] != "synonym":
            continue
        doc = docs[row["contract_id"]]
        clause = next(c for c in doc["clauses"] if c["clause_id"] == row["clause_id"])
        name = set(tokenise(doc["counterparty"]))
        tokens = set(
            tokenise(chunk_embedding_text(doc["counterparty"], clause["title"], clause["text"]))
        )
        phrase = wording_hard.SYNONYMS[clause["topic"]]
        assert lexical_score(tokenise(phrase), tokens - name) == 0, row["question"]


# --- 4. no `@`, no deny-list name -------------------------------------------------------------


def test_new_file_has_no_at_sign_and_no_deny_list_name(corpus_seed0):
    text = (corpus_seed0 / NEW_FILE).read_text("utf-8")
    assert "@" not in text
    for entry in DENY_LIST:
        assert entry.casefold() not in text.casefold(), entry


# --- 5. the discrimination gate ---------------------------------------------------------------


def _scope(db: Path, company: str) -> Any:
    return Stores(db)._for_scope(CompanyScope(company=company))


def test_hard_set_discriminates_the_current_ranker(corpus_seed0, ingested_seed0, capsys):
    db = ingested_seed0.db
    handles = {cid: _scope(db, cid) for cid in COMPANIES}
    chunks: dict[str, list[Any]] = {}
    for cid, handle in handles.items():
        chunks[cid] = [
            ch
            for contract in handle.list_contracts()
            for ch in handle.get_contract_chunks(contract)
        ]
    size = {
        ch.contract_id: sum(1 for x in chunks[ch.company] if x.contract_id == ch.contract_id)
        for cs in chunks.values()
        for ch in cs
    }

    stats: dict[str, dict[str, Any]] = {
        v: {"n": 0, "hit": 0.0, "recall": 0.0, "chance": 0.0, "pos": 0.0, "zero": 0, "miss5": {}}
        for v in VARIANTS
    }
    for row in _hard(corpus_seed0)["rows"]:
        variant, cid = row["variant"], row["company"]
        relevant = set(row["relevant_clause_ids"])
        handle = handles[cid]
        top = handle.search_chunks(row["question"], 1)
        top5 = [c.clause_id for c in handle.search_chunks(row["question"], 5)]
        query_tokens = tokenise(row["question"])
        candidates = [
            ch
            for ch in chunks[cid]
            if lexical_score(
                query_tokens,
                set(tokenise(chunk_embedding_text(ch.counterparty, ch.title, ch.text))),
            )
            >= 1
        ]
        s = stats[variant]
        s["n"] += 1
        if top:
            s["hit"] += top[0].clause_id in relevant
            s["recall"] += (top[0].clause_id in relevant) / len(relevant)
        if candidates:
            s["chance"] += sum(c.clause_id in relevant for c in candidates) / len(candidates)
            lowest = min(c.clause_id for c in candidates)
            s["pos"] += lowest in relevant
        else:
            s["zero"] += 1
        if not relevant & set(top5):
            key = size[row["contract_id"]]
            s["miss5"][key] = s["miss5"].get(key, 0) + 1

    lines = [
        "",
        "variant           n  top1_hit  recall@1  chance  position  zero_cand  miss@5_by_size",
    ]
    margins = {}
    total_n = sum(s["n"] for s in stats.values())
    total_hit = sum(s["hit"] for s in stats.values())
    for variant, s in stats.items():
        n = s["n"]
        hit, recall, chance, pos = (s[k] / n for k in ("hit", "recall", "chance", "pos"))
        margins[variant] = hit - max(chance, pos)
        lines.append(
            f"{variant:<16}{n:>4}  {hit:8.3f}  {recall:8.3f}  {chance:6.3f}  {pos:8.3f}  {s['zero']:9d}  {dict(sorted(s['miss5'].items()))}"
        )
    pooled = total_hit / total_n
    lines.append(f"pooled top-1 hit rate: {pooled:.3f} over {total_n} rows")
    lines.append(
        "margin over max(chance, position-only): "
        + ", ".join(f"{v}={m:+.3f}" for v, m in margins.items())
    )
    with capsys.disabled():
        print("\n".join(lines))
    assert pooled < 0.9, "hard set is too easy for the current ranker"
    assert max(margins.values()) >= 0.15, "no variant carries signal above chance and position"
