"""Slice 1b-i: input and output checks (cases 10 to 15, 47, 49, 52, 60, 66, 67).

Every expected `resolve` value below was derived by hand from `name_tokens` and the stopword
lists, not copied from the code's output.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from document_assistant.config import load_config
from document_assistant.query.input_checks import (
    BOUNDARY_WORDS,
    LEGAL_FORM_STOPWORDS,
    Caps,
    CapsUnreadable,
    EntityUnresolved,
    name_tokens,
    read_caps,
    resolve,
)
from document_assistant.query.output_checks import (
    Verdict,
    check_output,
    figures,
    parse_reply,
)
from document_assistant.stores import (
    STOPWORDS,
    STOPWORDS_EN,
    STOPWORDS_FR,
    STOPWORDS_LEGAL,
    Chunk,
    tokenise,
)
from document_assistant.tools import ToolResult
from test_da_tool_schemas import (
    K01_TEXT,
    K02_TEXT,
    POMERELLE,
    Q_CONF,
    VOSS,
    build_tiny_store,
    handle,
)

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

NAMES = ["Orsavik Merreau SA", "Pomerelle Dask SAS", "Quadrille Voss GmbH"]


def gold(corpus: Path, name: str) -> Any:
    return json.loads((corpus / "gold" / f"{name}.json").read_text("utf-8"))


def unresolved(question: str, names: list[str]) -> str:
    with pytest.raises(EntityUnresolved) as info:
        resolve(question, names)
    return info.value.reason


# --- case 10 ---------------------------------------------------------------------------------


def test_case10_read_caps_shipped() -> None:
    assert read_caps(load_config()) == Caps(calls=5, tokens=20000, seconds=10.0)


@pytest.mark.parametrize("field", ["calls_cap", "token_cap", "seconds_cap"])
@pytest.mark.parametrize(
    "bad", [None, True, False, 0, -1, float("nan"), float("inf"), "5"], ids=repr
)
def test_case10_read_caps_names_the_bad_field(field: str, bad: Any) -> None:
    raw = {**load_config().model_dump(), field: bad}
    with pytest.raises(CapsUnreadable) as info:
        read_caps(load_config(raw))
    assert field in str(info.value)


def test_case10_calls_cap_must_be_whole_and_seconds_may_be_small() -> None:
    base = load_config().model_dump()
    with pytest.raises(CapsUnreadable):
        read_caps(load_config({**base, "calls_cap": 2.5}))
    assert read_caps(load_config({**base, "seconds_cap": 0.5})).seconds == 0.5
    assert read_caps(load_config({**base, "seconds_cap": 2})).seconds == 2.0


# --- case 11 ---------------------------------------------------------------------------------

RESOLVED = [
    (Q_CONF, "Pomerelle Dask SAS", ("confidential", "information")),
    ("what is the notice period of pomerelle dask sas", "Pomerelle Dask SAS", ("notice", "period")),
    (
        "Que prévoit le contrat avec Orsavik Merreau SA sur la confidentialité ?",
        "Orsavik Merreau SA",
        ("confidentialité",),
    ),
    (
        "Que prévoit le contrat avec Orsavik Merreau SA sur la confidentialite\u0301 ?",
        "Orsavik Merreau SA",
        ("confidentialité",),
    ),
    (
        "What does Pomerelle Dask SAS's contract say about notice period?",
        "Pomerelle Dask SAS",
        ("notice", "period"),
    ),
    (
        "What does Pomerelle Dask SAS\u2019s contract say about notice period?",
        "Pomerelle Dask SAS",
        ("notice", "period"),
    ),
    (
        "Does Pomerelle Dask SAS say that records stay confidential?",
        "Pomerelle Dask SAS",
        ("records", "stay", "confidential"),
    ),
    (
        "What does the contract with quadrille voss gmbh say about notice?",
        "Quadrille Voss GmbH",
        ("notice",),
    ),
    (
        "What does the SLA with Pomerelle Dask SAS say about uptime?",
        "Pomerelle Dask SAS",
        ("sla", "uptime"),
    ),
]


@pytest.mark.parametrize(("question", "entity", "topic"), RESOLVED)
def test_case11_resolved_rows(question: str, entity: str, topic: tuple[str, ...]) -> None:
    got = resolve(question, NAMES)
    assert (got.entity, got.topic_tokens) == (entity, topic)


def test_case11_name_word_elsewhere_stays_a_topic_token() -> None:
    got = resolve(
        "What does Insurance Partners Ltd say about insurance limits?", ["Insurance Partners Ltd"]
    )
    assert got.entity == "Insurance Partners Ltd"
    assert got.topic_tokens == ("insurance", "limits")


UNRESOLVED = [
    ("What does Dask Consulting say about notice?", "unresolved_entity"),
    ("What does Voss Logistics say about notice?", "unresolved_entity"),
    ("Zorblat provides penalties for late payment?", "unresolved_entity"),
    ("what does zorblat say about penalties?", "unresolved_entity"),
    ("What are the notice periods?", "unresolved_entity"),
    ("What does the contract say?", "unresolved_entity"),
    (
        "What does the contract with Orsavik Merreau SA and Pomerelle Dask SAS say about notice?",
        "ambiguous_entity",
    ),
    ("Pomerelle Dask SAS", "no_topic"),
    ("pomerelle dask sas notice period", "unresolved_entity"),
    ("What does Pomerelle Dask SAS's notice period say?", "unresolved_entity"),
    ("Does Pomerelle Dask SAS keep records confidential?", "unresolved_entity"),
]


@pytest.mark.parametrize(("question", "reason"), UNRESOLVED)
def test_case11_unresolved_rows(question: str, reason: str) -> None:
    assert unresolved(question, NAMES) == reason


def test_case11_slice_inside_a_longer_name_and_ordinary_phrases() -> None:
    got = resolve(
        "What does Pomerelle Dask SAS say about notice?", ["Dask SAS", "Pomerelle Dask SAS"]
    )
    assert (got.entity, got.topic_tokens) == ("Pomerelle Dask SAS", ("notice",))
    both = ["Global Services", "The Global Services"]
    assert unresolved("What does the Global Services say about notice?", both) == "ambiguous_entity"
    # tokens, not substrings
    assert unresolved("Dask SA notice", ["Ask SA"]) == "unresolved_entity"
    # FA-024: a name made only of stopwords never matches
    assert unresolved("What does Le Contrat say about notice?", ["Le Contrat"]) == (
        "unresolved_entity"
    )


def test_case11_name_tokens_equals_tokenise_without_a_possessive() -> None:
    text = "Que prévoit le contrat avec Orsavik Merreau SA sur la confidentialité ?"
    assert name_tokens(text) == tokenise(text)
    assert name_tokens("Pomerelle Dask SAS's") == ["pomerelle", "dask", "sas"]
    assert name_tokens("Pomerelle Dask SAS\u2019s") == ["pomerelle", "dask", "sas"]


# --- case 12 ---------------------------------------------------------------------------------


def _slice_at(q: list[str], name: list[str]) -> int | None:
    for i in range(len(q) - len(name) + 1):
        if q[i : i + len(name)] == name:
            return i
    return None


def test_case12_every_gold_question_resolves_to_the_right_supplier(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    rows = gold(corpus_seed0, "questions")
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    answerable_ok = no_clause_ok = unresolved_count = 0
    for row in rows:
        h = handles[row["company"]]
        try:
            got = resolve(row["question"], h.counterparties())
        except EntityUnresolved:
            unresolved_count += 1
            continue
        assert got.topic_tokens
        if row["kind"] == "answerable":
            expected = h.get_contract_chunks(row["contract_id"])[0].counterparty
            answerable_ok += got.entity == expected
        else:
            assert not row["contract_id"]
            assert _slice_at(tokenise(row["question"]), tokenise(got.entity)) is not None
            no_clause_ok += 1
    assert (answerable_ok, no_clause_ok, unresolved_count) == (100, 20, 0)


# --- cases 13, 14, 15 ------------------------------------------------------------------------

THREE_NAMES = [*NAMES]
TOPIC_CONF = ("confidential", "information")
TOPIC_TERM = ("terminate", "notice")


def ok_result(*chunks: Chunk) -> ToolResult:
    return ToolResult(
        tool="search_text", status="ok", data=list(chunks), source=[c.clause_id for c in chunks]
    )


def error_result() -> ToolResult:
    return ToolResult(tool="search_text", status="error", detail="x")


def reply_text(answer: str, quote: str) -> str:
    return json.dumps({"answer": answer, "quote": quote})


def verdict(
    quote_or_text: str,
    results: list[ToolResult],
    topic: tuple[str, ...] = TOPIC_CONF,
    *,
    answer: str | None = None,
    entity: str = POMERELLE,
    names: list[str] | None = None,
    raw: bool = False,
) -> Verdict:
    text = (
        quote_or_text
        if raw
        else reply_text(quote_or_text if answer is None else answer, quote_or_text)
    )
    return check_output(
        reply_text=text,
        results=results,
        topic_tokens=topic,
        entity=entity,
        counterparties=THREE_NAMES if names is None else names,
    )


@pytest.fixture
def tiny_chunks(tmp_path: Path) -> dict[str, Chunk]:
    h = handle(build_tiny_store(tmp_path), "c1")
    k01, k02 = h.get_contract_chunks("c1-contract-001")
    assert (k01.text, k02.text) == (K01_TEXT, K02_TEXT)
    return {"k01": k01, "k02": k02}


def test_case13_parse_reply() -> None:
    assert parse_reply('{"answer": "a", "quote": "q"}') is not None
    for bad in (
        'Here: {"answer": "a", "quote": "q"}',
        '```json\n{"answer": "a", "quote": "q"}\n```',
        "[]",
        '{"answer": "a"}',
        '{"answer": "a", "quote": 5}',
        '{"answer": "a", "quote": "q", "company": "c2"}',
    ):
        assert parse_reply(bad) is None
    parsed = parse_reply('{"answer": "a", "quote": ""}')
    assert parsed is not None and parsed.quote == ""


def test_case14_one_row_per_reason(tiny_chunks: dict[str, Chunk]) -> None:
    k01, k02 = tiny_chunks["k01"], tiny_chunks["k02"]
    good = ok_result(k01)
    assert verdict(K01_TEXT, []).reason == "no_tool_result"
    assert verdict(K01_TEXT, [error_result(), error_result()]).reason == "no_tool_result"
    assert verdict(K01_TEXT, [ok_result()]).reason == "no_hits"
    assert verdict("not json", [good], raw=True).reason == "no_quote"
    assert verdict("", [good]).reason == "no_quote"
    assert verdict("   ", [good]).reason == "no_quote"
    assert verdict(K01_TEXT.replace("secret", "secrex"), [good]).reason == "quote_not_found"
    assert verdict(K01_TEXT[:-5], [good]).reason == "quote_not_found"
    assert verdict(K01_TEXT + " ", [good]).reason == "quote_not_found"
    assert verdict(K02_TEXT, [ok_result(k02)]).reason == "no_topic_evidence"
    assert verdict(K01_TEXT, [good], ()).reason == "no_topic_evidence"
    ok = verdict(K01_TEXT, [good])
    assert ok.ok and ok.reason is None and ok.chunk == k01
    second = verdict(K02_TEXT, [ok_result(k01), ok_result(k02)], TOPIC_TERM)
    assert second.ok and second.chunk == k02
    assert verdict("bad quote", [ok_result()]).reason == "no_hits"


def test_case14_extra_key_is_named(tiny_chunks: dict[str, Chunk]) -> None:
    good = ok_result(tiny_chunks["k01"])
    one = json.dumps({"answer": K01_TEXT, "quote": K01_TEXT, "company": "c2"})
    got = verdict(one, [good], raw=True)
    assert (got.reason, got.detail) == ("no_quote", "reply has extra key(s): company")
    two = json.dumps({"answer": K01_TEXT, "quote": K01_TEXT, "x": 1, "company": "c2"})
    assert verdict(two, [good], raw=True).detail == "reply has extra key(s): company, x"
    plain = verdict("not json", [good], raw=True)
    assert (plain.reason, plain.detail) == ("no_quote", "")


def _no_clause_chunks(h: Any, counterparty: str) -> list[Chunk]:
    return [
        c
        for cid in h.list_contracts()
        for c in h.get_contract_chunks(cid)
        if c.counterparty == counterparty
    ]


def _own_topic(question: str, name: str) -> tuple[str, ...]:
    q, n = tokenise(question), tokenise(name)
    at = _slice_at(q, n)
    assert at is not None
    kept = [t for pos, t in enumerate(q) if not at <= pos < at + len(n) and t not in STOPWORDS]
    return tuple(dict.fromkeys(kept))


def test_case15_the_topic_check_separates_the_gold(corpus_seed0: Path, ingested_seed0: Any) -> None:
    rows = gold(corpus_seed0, "questions")
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    answerable_ok = refused = 0
    for row in rows:
        h = handles[row["company"]]
        if row["kind"] == "answerable":
            chunks = h.get_contract_chunks(row["contract_id"])
            chunk = next(c for c in chunks if c.clause_id == row["clause_id"])
            topic = _own_topic(row["question"], chunk.counterparty)
            assert topic == resolve(row["question"], h.counterparties()).topic_tokens
            got = verdict(chunk.text, [ok_result(chunk)], topic, entity=chunk.counterparty)
            answerable_ok += got.ok
        else:
            named = [
                n
                for n in h.counterparties()
                if _slice_at(tokenise(row["question"]), tokenise(n)) is not None
            ]
            entity = max(named, key=len)
            topic = _own_topic(row["question"], entity)
            for chunk in _no_clause_chunks(h, entity):
                got = verdict(chunk.text, [ok_result(chunk)], topic, entity=entity)
                assert got.reason == "no_topic_evidence", (row["question"], chunk.clause_id)
            refused += 1
    assert (answerable_ok, refused) == (100, 20)


# --- case 47 ---------------------------------------------------------------------------------


def test_case47_the_answer_is_compared_to_the_chunk(tiny_chunks: dict[str, Chunk]) -> None:
    res = [ok_result(tiny_chunks["k02"])]

    def run(answer: str, quote: str = K02_TEXT) -> Verdict:
        return verdict(quote, res, TOPIC_TERM, answer=answer)

    assert run("Either party may terminate on 30 days notice.").reason == "unsupported_figure"
    assert run("Notice of 45 days is required.").ok
    assert run("A written notice is required.").ok
    assert run("").reason == "empty_answer"
    assert run("   ").reason == "empty_answer"
    assert run("", quote="wrong quote").reason == "quote_not_found"
    assert parse_reply(reply_text("", "q")) is not None


def test_case47_figures() -> None:
    assert figures("5 %") == {"5%"}
    assert figures("1,500.50 and 3.5%") == {"1,500.50", "3.5%"}
    assert figures("€5") == {"€5"}
    assert figures("1 000") == {"1", "000"}


def _chunk(text: str) -> Chunk:
    return Chunk(
        clause_id="x-k01",
        contract_id="x",
        company="c1",
        counterparty=POMERELLE,
        title="Fee",
        text=text,
        ordinal=1,
    )


@pytest.mark.parametrize(
    ("chunk_text", "answer"),
    [("fee 5", "fee 5%"), ("fee 5%", "fee 5"), ("fee 5\u20ac", "fee \u20ac5")],
)
def test_case47_figures_fail_closed(chunk_text: str, answer: str) -> None:
    chunk = _chunk(chunk_text)
    got = verdict(chunk_text, [ok_result(chunk)], ("fee",), answer=answer)
    assert got.reason == "unsupported_figure"


# --- case 49 ---------------------------------------------------------------------------------


def test_case49_names() -> None:
    brontelle = ["Brontelle Fabrique SA", "Pomerelle Dask SAS"]
    assert unresolved(
        "What does the contract with Brontelle say about audit rights?", brontelle
    ) == ("unresolved_entity")
    got = resolve(
        "What does the contract with Brontelle Fabrique SA say about audit rights?", brontelle
    )
    assert (got.entity, got.topic_tokens) == ("Brontelle Fabrique SA", ("audit", "rights"))
    for q in (
        "What does the contract with Zorblat say about penalties?",
        "What does the contract with zorblat say about penalties?",
        "What are the notice periods?",
    ):
        assert unresolved(q, brontelle) == "unresolved_entity"
    sla = resolve("What does the SLA with Pomerelle Dask SAS say about uptime?", brontelle)
    assert sla.topic_tokens == ("sla", "uptime")
    twins = ["Pomerelle Dask SAS", "Pomerelle Voss SAS"]
    assert unresolved("What does Pomerelle say about notice?", twins) == "unresolved_entity"
    got = resolve("What does Pomerelle Dask SAS say about notice?", twins)
    assert (got.entity, got.topic_tokens) == ("Pomerelle Dask SAS", ("notice",))


# --- case 52 ---------------------------------------------------------------------------------


def test_case52_partial_topic_overlap(tiny_chunks: dict[str, Chunk]) -> None:
    k01, k02 = ok_result(tiny_chunks["k01"]), ok_result(tiny_chunks["k02"])
    assert verdict(K01_TEXT, [k01], ("keep", "records", "confidential")).reason == (
        "no_topic_evidence"
    )
    many = ("how", "many", "days", "notice", "terminate")
    assert verdict(K02_TEXT, [k02], many).ok
    weeks = ("how", "many", "weeks", "notice", "terminate")
    assert verdict(K02_TEXT, [k02], weeks).reason == "no_topic_evidence"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "known limit: a two-token topic passes on one matching token; 8 of the 100 gold rows rely "
        "on that rule; see slice 1b plan Risks"
    ),
)
def test_case52_two_token_topic_passes_on_one_match(tiny_chunks: dict[str, Chunk]) -> None:
    # Documents a limit, not behaviour to defend. A cure must keep the 8 gold rows that rely on
    # the half rule (an all-tokens rule keeps only 92 of 100).
    got = verdict(K01_TEXT, [ok_result(tiny_chunks["k01"])], ("confidential", "records"))
    assert got.reason == "no_topic_evidence"


# --- case 66 ---------------------------------------------------------------------------------


def test_case66_foreign_supplier_in_answer(tiny_chunks: dict[str, Chunk]) -> None:
    res = [ok_result(tiny_chunks["k02"])]
    names = [POMERELLE, VOSS]

    def run(answer: str, entity: str = POMERELLE, stored: list[str] | None = None) -> Verdict:
        return verdict(
            K02_TEXT, res, TOPIC_TERM, answer=answer, entity=entity, names=stored or names
        )

    tail = "may terminate with 45 days written notice."
    assert run(f"Quadrille Voss GmbH {tail}").reason == "foreign_supplier_in_answer"
    assert run(f"quadrille voss gmbh {tail}").reason == "foreign_supplier_in_answer"
    assert run("Quadrille Voss GmbH's notice is 45 days.").reason == "foreign_supplier_in_answer"
    assert run(f"Pomerelle Dask SAS {tail}").ok
    both = ["Dask SAS", "Pomerelle Dask SAS"]
    assert run(f"Dask SAS {tail}", stored=both).reason == "foreign_supplier_in_answer"
    assert run(f"Dask SAS and Pomerelle Dask SAS {tail}", stored=both).reason == (
        "foreign_supplier_in_answer"
    )
    assert run(f"Pomerelle Dask SAS {tail}", stored=both).ok
    assert run(f"Pomerelle Dask SAS {tail}", entity="Dask SAS", stored=both).reason == (
        "foreign_supplier_in_answer"
    )
    assert run(f"Dask SAS {tail}", entity="Dask SAS", stored=both).ok
    # precedence: rule 7 runs before rule 8
    off_topic = verdict(
        K02_TEXT,
        res,
        ("confidential", "information"),
        answer=f"Quadrille Voss GmbH {tail}",
        entity=POMERELLE,
        names=names,
    )
    assert off_topic.reason == "no_topic_evidence"
    # precedence: rule 6 runs before rule 8
    assert run("Quadrille Voss GmbH may terminate with 30 days notice.").reason == (
        "unsupported_figure"
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "known limit: a foreign supplier named by a partial name is not seen by rule 8; "
        "see slice 1b plan Risks"
    ),
)
def test_case66_partial_foreign_name(tiny_chunks: dict[str, Chunk]) -> None:
    got = verdict(
        K02_TEXT,
        [ok_result(tiny_chunks["k02"])],
        TOPIC_TERM,
        answer="Voss may terminate with 45 days written notice.",
        names=[POMERELLE, VOSS],
    )
    assert got == Verdict(ok=False, reason="foreign_supplier_in_answer", chunk=None)


def test_case66_gold_and_store_have_no_foreign_names(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    rows = gold(corpus_seed0, "questions")
    gold_hits = 0
    for row in rows:
        if row["kind"] != "answerable":
            continue
        h = handles[row["company"]]
        chunk = next(
            c for c in h.get_contract_chunks(row["contract_id"]) if c.clause_id == row["clause_id"]
        )
        gold_hits += _foreign(chunk, h.counterparties()) is not None
    assert gold_hits == 0
    total = store_hits = 0
    for h in handles.values():
        for cid in h.list_contracts():
            for chunk in h.get_contract_chunks(cid):
                total += 1
                store_hits += _foreign(chunk, h.counterparties()) is not None
    assert (total, store_hits) == (232, 0)


def _foreign(chunk: Chunk, names: list[str]) -> str | None:
    topic = [t for t in tokenise(chunk.text) if t not in STOPWORDS][:1]
    got = verdict(
        chunk.text, [ok_result(chunk)], tuple(topic), entity=chunk.counterparty, names=names
    )
    return None if got.ok else got.reason


# --- case 60 ---------------------------------------------------------------------------------


def test_case60_sa_is_not_a_boundary_and_constants() -> None:
    assert "sa" in STOPWORDS_FR and "sa" not in BOUNDARY_WORDS
    assert BOUNDARY_WORDS == (STOPWORDS_EN | STOPWORDS_FR) - STOPWORDS_LEGAL - LEGAL_FORM_STOPWORDS
    assert len(BOUNDARY_WORDS) == 89


GUARD_ROWS = [
    (
        ["Dask SAS"],
        "What does Pomerelle Dask SAS say about confidential information?",
        "unresolved_entity",
    ),
    (["Dask SAS"], "What does Dask SAS Holdings say about notice?", "unresolved_entity"),
    (["Dask SAS"], "Dask SAS, notice period?", "unresolved_entity"),
    (["Dask SAS"], "What is the contract with Dask SAS?", "no_topic"),
    (["Pomerelle Dask"], "What does Pomerelle Dask SA say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik AS say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik A/S say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik S.A. say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik SE say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik N.V. say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik S.à r.l. say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik d.o.o. say about notice?", "unresolved_entity"),
    (["Nordvik"], "What does Nordvik d.d. say about notice?", "unresolved_entity"),
    (["Global Services"], "What is the global services notice period?", "unresolved_entity"),
]


@pytest.mark.parametrize(("names", "question", "reason"), GUARD_ROWS)
def test_case60_guard_rows_abstain(names: list[str], question: str, reason: str) -> None:
    assert unresolved(question, names) == reason


GUARD_RESOLVES = [
    (
        ["Dask SAS"],
        "What does the contract with Dask SAS say about notice?",
        "Dask SAS",
        ("notice",),
    ),
    (["Dask SAS"], "Dask SAS says the notice is 30 days", "Dask SAS", ("notice", "30", "days")),
    (
        ["Pomerelle Dask"],
        "What does Pomerelle Dask say about notice?",
        "Pomerelle Dask",
        ("notice",),
    ),
    (["Nordvik"], "What does Nordvik say about notice?", "Nordvik", ("notice",)),
    (["Nordvik"], "What does the contract with Nordvik say about notice?", "Nordvik", ("notice",)),
    (
        ["Nordvik d.o.o."],
        "What does Nordvik d.o.o. say about notice?",
        "Nordvik d.o.o.",
        ("notice",),
    ),
    (["Nordvik AS"], "What does Nordvik AS say about notice?", "Nordvik AS", ("notice",)),
    (["Nordvik A/S"], "What does Nordvik A/S say about notice?", "Nordvik A/S", ("notice",)),
    (
        ["Nordvik", "Nordvik AS"],
        "What does Nordvik AS say about notice?",
        "Nordvik AS",
        ("notice",),
    ),
    (["Nordvik", "Nordvik AS"], "What does Nordvik say about notice?", "Nordvik", ("notice",)),
    (
        ["Global Services"],
        "What does the contract with Global Services say about notice?",
        "Global Services",
        ("notice",),
    ),
]


@pytest.mark.parametrize(("names", "question", "entity", "topic"), GUARD_RESOLVES)
def test_case60_guard_rows_resolve(
    names: list[str], question: str, entity: str, topic: tuple[str, ...]
) -> None:
    got = resolve(question, names)
    assert (got.entity, got.topic_tokens) == (entity, topic)


def test_case60_pomerelle_dask_slice_resolves_to_the_longer_name() -> None:
    got = resolve(
        "What does Pomerelle Dask SAS say about notice?", ["Dask SAS", "Pomerelle Dask SAS"]
    )
    assert got.entity == "Pomerelle Dask SAS"


REGISTRY_LEGAL_FORMS = [
    "Ltd",
    "Ltd.",
    "GmbH",
    "SA",
    "S.A.",
    "SAS",
    "S.A.S.",
    "SARL",
    "S.à r.l.",
    "S.a.r.l.",
    "SRL",
    "S.r.l.",
    "BV",
    "B.V.",
    "AB",
    "AG",
    "SL",
    "S.L.",
    "Co",
    "Co.",
    "Inc",
    "Inc.",
    "Corp",
    "Oy",
    "Oyj",
    "NV",
    "N.V.",
    "SpA",
    "S.p.A.",
    "AS",
    "A/S",
    "A.S.",
    "a.s.",
    "ApS",
    "I/S",
    "K/S",
    "Plc",
    "PLC",
    "LLC",
    "LLP",
    "KG",
    "UG",
    "SE",
    "SNC",
    "SCI",
    "EURL",
    "GbR",
    "mbH",
    "Pty",
    "Kft",
    "Ltda",
    "Lda",
    "S.r.o.",
    "s.r.o.",
    "S.C.",
    "Sp. z o.o.",
    "UAB",
    "SIA",
    "OÜ",
    "e.V.",
    "eV",
    "d.o.o.",
    "d.d.",
]


def _registry_tokens() -> set[str]:
    return {t for form in REGISTRY_LEGAL_FORMS for t in name_tokens(form)}


def test_case60_registry_legal_forms_are_never_boundaries() -> None:
    tokens = _registry_tokens()
    assert tokens & BOUNDARY_WORDS == set()
    assert LEGAL_FORM_STOPWORDS <= STOPWORDS_EN | STOPWORDS_FR
    assert ((STOPWORDS_EN | STOPWORDS_FR) & tokens) - STOPWORDS_LEGAL == LEGAL_FORM_STOPWORDS


def test_case60_registry_row_can_fail() -> None:
    planted = (STOPWORDS_EN | STOPWORDS_FR) - STOPWORDS_LEGAL
    assert _registry_tokens() & planted == {"a", "as", "s", "se", "l", "n", "à", "d"}


def _resolved_entity(question: str, names: list[str], *, after_side: bool, guard: bool) -> set[str]:
    q = name_tokens(question)
    found: set[str] = set()
    for name in names:
        nt = name_tokens(name)
        for i in range(len(q) - len(nt) + 1):
            if q[i : i + len(nt)] != nt:
                continue
            j = i + len(nt)
            if guard and i > 0 and q[i - 1] not in BOUNDARY_WORDS:
                continue
            if guard and after_side and j < len(q) and q[j] not in BOUNDARY_WORDS:
                continue
            found.add(name)
    return found


def test_case60_gold_resolves_with_the_guard_on_both_sides(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    rows = gold(corpus_seed0, "questions")
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    right = both = before_only = 0
    for row in rows:
        h = handles[row["company"]]
        got = resolve(row["question"], h.counterparties())
        both += got.entity in h.counterparties()
        if row["kind"] == "answerable":
            right += got.entity == h.get_contract_chunks(row["contract_id"])[0].counterparty
        before = _resolved_entity(row["question"], h.counterparties(), after_side=False, guard=True)
        before_only += len(before) == 1
    assert (right, both, before_only) == (100, 120, 120)


def test_case60_rows_can_fail_without_the_guard() -> None:
    q = "What does Pomerelle Dask SAS say about confidential information?"
    assert _resolved_entity(q, ["Dask SAS"], after_side=True, guard=False) == {"Dask SAS"}
    assert _resolved_entity(q, ["Dask SAS"], after_side=True, guard=True) == set()


# --- case 67 ---------------------------------------------------------------------------------

_LIMIT = pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,  # what `pytest.raises` throws when nothing was raised
    reason=(
        "known limit: a stored name inside a longer unstored name joined by a boundary word or "
        "an elision resolves to the stored name; see slice 1b plan Risks"
    ),
)
# These document a limit of the full-name rule, not behaviour to defend: each asserts the
# desired outcome (the longer name is a different supplier) and xfails today.


@pytest.mark.parametrize(
    "question",
    [
        pytest.param("What does Bank of Dask SAS say about notice?", marks=_LIMIT),
        pytest.param("What does Dask SAS and Partners say about notice?", marks=_LIMIT),
        pytest.param(
            "What does the Pomerelle and Dask SAS contract say about notice?", marks=_LIMIT
        ),
        pytest.param("What does Groupe de Dask SAS say about notice?", marks=_LIMIT),
        "What does Pomerelle d'Dask SAS say about notice?",
    ],
)
def test_case67_stored_name_inside_a_longer_name(question: str) -> None:
    assert unresolved(question, ["Dask SAS"]) == "unresolved_entity"
