"""Hard question set for retrieval comparison (slice A1).

`make_hard_questions(seed, cid, docs)` reads finished documents and draws from its own
generator, `random.Random(f"{seed}:{cid}:hard")`. It draws nothing from the generator that built
the documents, so every byte the corpus generator wrote before this module existed is unchanged.

Four variants, each aimed at a different weakness of a name-keyed lexical ranker:

- `synonym`: counterparty named, topic phrase replaced by a phrase sharing no matching token with
  its clause (English contracts only).
- `cross_language`: an English question about a French contract.
- `no_name`: no counterparty; the question quotes a figure from the clause. Relevant is every
  clause of that company with the same topic and the same figure, computed here.
- `two_topics`: two topics of one contract in one question; both clauses are relevant.

Contract text is deterministic, so nothing here reads a clock or the network.
"""

from __future__ import annotations

import itertools
import random
import re

import wording_en
import wording_fr
import wording_hard

WORDING = {"en": wording_en, "fr": wording_fr}
VARIANTS = ("synonym", "cross_language", "no_name", "two_topics")
MAX_PER_VARIANT = 25

_FIGURES = (
    ("days", re.compile(r"(\d+) (?:days|jours)\b")),
    ("amount", re.compile(r"(\d+\.\d{2}) EUR")),
    ("date", re.compile(r"\d{4}-\d{2}-\d{2}")),
)


def clause_figure(text: str) -> tuple[str, str] | None:
    """The first figure a clause holds, as (kind, value); None when it holds none."""
    for kind, pattern in _FIGURES:
        match = pattern.search(text)
        if match:
            return kind, match.group(1) if match.groups() else match.group(0)
    return None


def _figure_phrase(kind: str, value: str, lang: str) -> str:
    if kind == "days":
        return f"{value} {wording_hard.DAYS_UNIT[lang]}"
    if kind == "amount":
        return f"{value} EUR"
    return value


def _row(doc: dict, clause: dict, question: str, variant: str, relevant: list[str]) -> dict:
    return {
        "company": doc["company"],
        "question": question,
        "kind": "answerable",
        "contract_id": doc["doc_id"],
        "clause_id": clause["clause_id"],
        "topic": clause["topic"],
        "language": doc["language"],
        "variant": variant,
        "relevant_clause_ids": relevant,
    }


def _contracts(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d["type"] == "contract"]


def make_hard_questions(seed: int, cid: str, docs: list[dict]) -> list[dict]:
    rng = random.Random(f"{seed}:{cid}:hard")
    contracts = _contracts(docs)
    pairs = [(d, c) for d in contracts for c in d["clauses"]]
    rows: list[dict] = []

    # synonym: English contracts only, one relevant clause.
    eligible = [(d, c) for d, c in pairs if d["language"] == "en"]
    for doc, clause in rng.sample(eligible, min(MAX_PER_VARIANT, len(eligible))):
        phrase = wording_hard.SYNONYMS[clause["topic"]]
        question = wording_en.QUESTION_TEMPLATE.format(
            counterparty=doc["counterparty"], topic_phrase=phrase
        )
        rows.append(_row(doc, clause, question, "synonym", [clause["clause_id"]]))

    # cross_language: English question, French contract.
    eligible = [(d, c) for d, c in pairs if d["language"] == "fr"]
    for doc, clause in rng.sample(eligible, min(MAX_PER_VARIANT, len(eligible))):
        question = wording_en.QUESTION_TEMPLATE.format(
            counterparty=doc["counterparty"],
            topic_phrase=wording_en.TOPIC_PHRASES[clause["topic"]],
        )
        rows.append(_row(doc, clause, question, "cross_language", [clause["clause_id"]]))

    # no_name: quote a figure, name nobody; relevant = same topic and same figure in the company.
    figured = [(d, c, clause_figure(c["text"])) for d, c in pairs]
    eligible_fig = [(d, c, f) for d, c, f in figured if f is not None]
    for doc, clause, figure in rng.sample(eligible_fig, min(MAX_PER_VARIANT, len(eligible_fig))):
        kind, value = figure
        lang = doc["language"]
        phrase = WORDING[lang].TOPIC_PHRASES[clause["topic"]]
        question = f"{phrase} {_figure_phrase(kind, value, lang)}"
        relevant = sorted(
            c2["clause_id"]
            for _d2, c2, f2 in eligible_fig
            if c2["topic"] == clause["topic"] and f2 == figure
        )
        rows.append(_row(doc, clause, question, "no_name", relevant))

    # two_topics: two clauses of one contract in one question.
    combos = [(d, a, b) for d in contracts for a, b in itertools.combinations(d["clauses"], 2)]
    for doc, first, second in rng.sample(combos, min(MAX_PER_VARIANT, len(combos))):
        lang = doc["language"]
        wording = WORDING[lang]
        joined = (
            f"{wording.TOPIC_PHRASES[first['topic']]} {wording_hard.AND[lang]} "
            f"{wording.TOPIC_PHRASES[second['topic']]}"
        )
        question = wording.QUESTION_TEMPLATE.format(
            counterparty=doc["counterparty"], topic_phrase=joined
        )
        rows.append(
            _row(doc, first, question, "two_topics", [first["clause_id"], second["clause_id"]])
        )
    return rows


def counts(rows: list[dict]) -> dict[str, dict[str, int]]:
    """Rows per variant per company, as recorded in the gold file."""
    out: dict[str, dict[str, int]] = {}
    for row in rows:
        by_variant = out.setdefault(row["company"], dict.fromkeys(VARIANTS, 0))
        by_variant[row["variant"]] += 1
    return out
