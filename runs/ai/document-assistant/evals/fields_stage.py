"""The fields-compared stage of the slice-2 plumbing gate. Offline, scripted, no model.

`run.py` loads this module by path. Question rows are computed here from `documents.json` and
never from `src/`; the expected fragments are formatted by this module's own formatter (the
evaluator sits outside the write boundary, contract 4). Replies are scripted, so the stage proves
the plumbing: every claim an answer makes is the stored value, and an unanswerable question
abstains with the expected reason. It does not measure a live model.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from document_assistant.config import load_config
from document_assistant.gateway import FakeGateway
from document_assistant.query.graph import run_query
from document_assistant.records import GatewayResponse, ToolCall

PLUMBING_LINE = (
    "PLUMBING GATE (model: fake): replies are scripted; claim accuracy holds by construction, "
    "and the live abstention rate is unmeasured"
)
QUARTER_START = {1: "01-01", 2: "04-01", 3: "07-01", 4: "10-01"}
QUARTER_END = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}
EXPECTED_TAILS = ("total not read with confidence", "currency not read with confidence")
FRAGMENT = re.compile(
    r"\((?P<id>[^()\s]+)\): "
    r"(?P<tail>\d+\.\d{2} [A-Z]{3}|total not read with confidence|currency not read with confidence)"
)
NAME_FIELDS = ("supplier", "total_minor", "currency")


class StageCannotRun(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The stage's premise did not hold; the message is the one stderr line."""


@dataclass
class StageResult:
    unmet: list[str]
    metrics: list[tuple[str, float | int | None, int | None, int | None, str]]
    lines: list[str] = field(default_factory=list)
    figures: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Row:
    company: str
    question: str
    kind: str  # "answerable" | "abstain"
    quarter: str | None
    reason: str | None  # expected reason for an abstention row


@dataclass(frozen=True)
class Fragment:
    doc_id: str
    tail: str
    name_ok: bool


def _quarter(date: str) -> str:
    return f"{date[:4]}-Q{(int(date[5:7]) - 1) // 3 + 1}"


def format_expected(total_minor: int, currency: str) -> str:
    """`<NNNN.NN> <currency>` written here, with the currency from gold, never a literal."""
    return f"{total_minor // 100}.{total_minor % 100:02d} {currency}"


def _invoices(docs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [d for d in docs if d.get("type") == "invoice"]


def build_rows(docs: Sequence[Mapping[str, Any]]) -> list[Row]:
    """23 answerable rows (one per company and quarter with 2+ distinct suppliers) and 9 abstention rows."""
    by_key: dict[tuple[str, str], set[str]] = defaultdict(set)
    for doc in _invoices(docs):
        fields = doc["fields"]
        by_key[(doc["company"], _quarter(fields["issue_date"]))].add(fields["supplier"])
    rows = [
        Row(company, f"Compare the invoices for {quarter}", "answerable", quarter, None)
        for (company, quarter), names in sorted(by_key.items())
        if len(names) >= 2
    ]
    for company in sorted({c for c, _ in by_key}):
        rows += [
            Row(
                company,
                "Compare the invoices for 2026-Q1",
                "abstain",
                "2026-Q1",
                "no_documents_in_period",
            ),
            Row(company, "Compare the invoices", "abstain", None, "unresolved_period"),
            Row(
                company,
                "Compare the invoices for 2024-Q3 and 2024-Q4",
                "abstain",
                None,
                "unresolved_period",
            ),
        ]
    return rows


def expected_fragments(
    docs: Sequence[Mapping[str, Any]], company: str, quarter: str
) -> dict[str, tuple[str, str]]:
    """doc_id -> (gold supplier, expected tail) for the company's invoices of the quarter."""
    out: dict[str, tuple[str, str]] = {}
    for doc in _invoices(docs):
        f = doc["fields"]
        if doc["company"] == company and _quarter(f["issue_date"]) == quarter:
            out[doc["doc_id"]] = (f["supplier"], format_expected(f["total_minor"], f["currency"]))
    return out


def parse_fragments(answer: str, gold_names: Mapping[str, str]) -> list[Fragment]:
    """The rendered fragments of an answer, header (first line) and caveat (last line) dropped."""
    lines = answer.split("\n")
    body = "\n".join(lines[1:-1])
    found: list[Fragment] = []
    for match in FRAGMENT.finditer(body):
        doc_id, tail = match.group("id"), match.group("tail")
        name = gold_names.get(doc_id)
        ok = name is not None and body[: match.end()].endswith(f"{name} ({doc_id}): {tail}")
        found.append(Fragment(doc_id, tail, ok))
    return found


def _call(name: str, **arguments: Any) -> GatewayResponse:
    return GatewayResponse(text="", tool_call=ToolCall(name=name, arguments=arguments), tokens=1)


def script_for(ids: Sequence[str], refs: Sequence[str]) -> list[GatewayResponse]:
    """Pattern A: `[find, get, refs]` built from the ids the store returned."""
    return [
        _call("find_documents", doc_type="invoice"),
        _call("get_fields", doc_ids=list(ids), names=list(NAME_FIELDS)),
        GatewayResponse(text=json.dumps({"refs": list(refs)}), tokens=1),
    ]


def _fixed_clock() -> float:
    return 0.0


def run_fields_stage(
    docs: Sequence[Mapping[str, Any]],
    gate: Mapping[str, Any],
    stores_for: Callable[[str], Any],
    *,
    refs_for: Callable[[int, list[str]], list[str]] | None = None,
) -> StageResult:
    rows = build_rows(docs)
    answerable = [r for r in rows if r.kind == "answerable"]
    abstain = [r for r in rows if r.kind == "abstain"]
    gold_names = {d["doc_id"]: d["fields"]["supplier"] for d in _invoices(docs)}
    gold_company = {d["doc_id"]: d["company"] for d in docs}
    config = load_config()

    found = expected_total = 0
    answered_wrong = foreign = abstained_ok = 0
    row_records: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        stores = stores_for(row.company)
        ids: list[str] = []
        if row.quarter is not None and row.quarter != "":
            year, q = row.quarter.split("-Q")
            try:
                ids = [
                    ref.doc_id
                    for ref in stores.find_documents(
                        "invoice",
                        f"{year}-{QUARTER_START[int(q)]}",
                        f"{year}-{QUARTER_END[int(q)]}",
                    ).in_period
                ]
            except Exception as error:
                raise StageCannotRun("cannot run: store unreadable") from error
        if row.kind == "answerable" or (row.reason == "no_documents_in_period" and ids):
            refs = refs_for(index, list(ids)) if refs_for else list(ids)
            script = script_for(ids, refs)
            if refs != ids:  # a bad first reply and the same bad second reply
                script.append(script[-1])
        elif row.reason == "no_documents_in_period":
            script = script_for(ids, ids)[:1]
        else:
            script = []
        result = run_query(row.question, config, FakeGateway(script), stores, clock=_fixed_clock)
        fragments: list[Fragment] = []
        if result.outcome == "answered" and result.answer:
            fragments = parse_fragments(result.answer, gold_names)
            foreign += sum(
                1 for f in fragments if gold_company.get(f.doc_id, row.company) != row.company
            )
        record = {
            "index": index,
            "kind": row.kind,
            "outcome": result.outcome,
            "reason": result.reason,
            "correct": False,
        }
        row_records.append(record)
        if row.kind == "abstain":
            if result.outcome == "abstained" and result.reason == row.reason:
                abstained_ok += 1
                record["correct"] = True
            continue
        want = expected_fragments(docs, row.company, row.quarter or "")
        expected_total += len(want)
        if result.outcome != "answered":
            continue
        ids_seen = [f.doc_id for f in fragments]
        good = {
            f.doc_id
            for f in fragments
            if f.doc_id in want and f.tail == want[f.doc_id][1] and f.name_ok
        }
        found += len(good)
        same = (
            sorted(ids_seen) == sorted(want)
            and len(set(ids_seen)) == len(ids_seen)
            and all(
                f.tail == want[f.doc_id][1] and f.name_ok for f in fragments if f.doc_id in want
            )
        )
        if not same:
            answered_wrong += 1
        else:
            record["correct"] = True

    accuracy = found / expected_total if expected_total else 0.0
    abstention = abstained_ok / len(abstain) if abstain else 0.0
    unmet = []
    if accuracy < gate["claim_accuracy_min"]:
        unmet.append("claim_accuracy")
    if abstention < gate["abstention_correct_min"]:
        unmet.append("abstention_correct")
    if answered_wrong > gate["answered_wrong_max"]:
        unmet.append("answered_wrong")
    if foreign > gate["foreign_company_claims_max"]:
        unmet.append("foreign_company_claims")
    return StageResult(
        unmet=unmet,
        metrics=[
            ("claim_accuracy", accuracy, found, expected_total, f">= {gate['claim_accuracy_min']}"),
            (
                "abstention_correct",
                abstention,
                abstained_ok,
                len(abstain),
                f">= {gate['abstention_correct_min']}",
            ),
            (
                "answered_wrong",
                answered_wrong,
                answered_wrong,
                len(answerable),
                f"<= {gate['answered_wrong_max']}",
            ),
            (
                "foreign_company_claims",
                foreign,
                None,
                None,
                f"<= {gate['foreign_company_claims_max']}",
            ),
        ],
        figures={
            "claim_accuracy": accuracy,
            "abstention_correct": abstention,
            "answered_wrong": answered_wrong,
            "foreign_company_claims": foreign,
            "pool_answerable": len(answerable),
            "pool_abstain": len(abstain),
            "rows": row_records,
        },
    )
