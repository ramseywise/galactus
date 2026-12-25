"""Seeded generator for the synthetic document-assistant corpus (slice 1a-ii).

Run as a script: corpus_gen.py --seed N --out DIR [--perturb-company c1|c2|c3]

Writes 300 documents (three invented companies, 100 each) plus gold, questions and tenancy
gold under --out. No model call, no network, no clock: the same seed gives the same bytes.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import corpus_names
import hard_questions
import wording_en
import wording_fr

WORDING = {"en": wording_en, "fr": wording_fr}
PERSONS = corpus_names.PERSONS
COMPANIES = corpus_names.COMPANIES

COMPANY_IDS = ("c1", "c2", "c3")
HELD_OUT = {
    "c1": ("audit", "penalties"),
    "c2": ("warranty", "delivery"),
    "c3": ("renewal", "audit"),
}
N_ANSWERABLE = {"c1": 34, "c2": 33, "c3": 33}
N_NO_CLAUSE = {"c1": 7, "c2": 7, "c3": 6}
PLANTED_CONTRACTS = (1, 4, 7)

N_INVOICES = 40
N_RECEIPTS = 40
N_CONTRACTS = 15
N_WORKBOOKS = 5

TOPIC_KEYS = (
    "termination",
    "payment_terms",
    "confidentiality",
    "liability",
    "governing_law",
    "renewal",
    "warranty",
    "delivery",
    "penalties",
    "audit",
)
TOPIC_WORDS = {
    "termination": ("terminate", "résili"),
    "payment_terms": ("payment", "paiement"),
    "confidentiality": ("confidential", "confidentiel"),
    "liability": ("liability", "responsabilité"),
    "governing_law": ("governing", "applicable"),
    "renewal": ("renew", "renouvel"),
    "warranty": ("warrant", "garantie"),
    "delivery": ("deliver", "livraison"),
    "penalties": ("penalt", "pénalité"),
    "audit": ("audit", "audit"),
}

TOPICS = [
    {
        "key": key,
        "en_word": TOPIC_WORDS[key][0],
        "fr_word": TOPIC_WORDS[key][1],
        "en_title": wording_en.TOPIC_TITLES[key],
        "fr_title": wording_fr.TOPIC_TITLES[key],
        "en_phrase": wording_en.TOPIC_PHRASES[key],
        "fr_phrase": wording_fr.TOPIC_PHRASES[key],
        "en_wording": list(wording_en.CLAUSE_WORDING[key]),
        "fr_wording": list(wording_fr.CLAUSE_WORDING[key]),
    }
    for key in TOPIC_KEYS
]

DATE_START = date(2024, 1, 1)
DATE_SPAN_DAYS = (date(2025, 12, 31) - DATE_START).days
DAY_CHOICES = (15, 30, 45, 60, 90)


def draw_date(rng: random.Random) -> date:
    return DATE_START + timedelta(days=rng.randrange(DATE_SPAN_DAYS + 1))


def fmt_amount(minor: int) -> str:
    return f"{minor // 100}.{minor % 100:02d}"


def line_sum(items: list[dict]) -> int:
    return sum(item["quantity"] * item["unit_minor"] for item in items)


def draw_items(rng: random.Random, lang: str) -> list[dict]:
    items = []
    for _ in range(rng.randint(1, 5)):
        description = rng.choice(WORDING[lang].ITEMS)
        quantity = rng.randint(1, 9)
        unit_minor = rng.randint(100, 99999)
        items.append({"description": description, "quantity": quantity, "unit_minor": unit_minor})
    return items


def make_invoice(rng: random.Random, cid: str, num: int, lang: str) -> dict:
    doc_id = f"{cid}-invoice-{num:03d}"
    supplier = rng.choice(sorted(COMPANIES))
    issue = draw_date(rng)
    items = draw_items(rng, lang)
    return {
        "doc_id": doc_id,
        "company": cid,
        "type": "invoice",
        "language": lang,
        "path": f"corpus/{cid}/invoice/{doc_id}.txt",
        "names_used": sorted({supplier}),
        "fields": {
            "invoice_number": f"INV-{num:04d}",
            "supplier": supplier,
            "issue_date": issue.isoformat(),
            "due_date": (issue + timedelta(days=30)).isoformat(),
            "currency": "EUR",
            "line_items": items,
            "total_minor": line_sum(items),
        },
    }


def make_receipt(rng: random.Random, cid: str, num: int, lang: str) -> dict:
    doc_id = f"{cid}-receipt-{num:03d}"
    merchant = rng.choice(sorted(COMPANIES))
    when = draw_date(rng)
    paid_by = rng.choice(sorted(PERSONS))
    items = draw_items(rng, lang)
    return {
        "doc_id": doc_id,
        "company": cid,
        "type": "receipt",
        "language": lang,
        "path": f"corpus/{cid}/receipt/{doc_id}.txt",
        "names_used": sorted({merchant, paid_by}),
        "fields": {
            "merchant": merchant,
            "date": when.isoformat(),
            "currency": "EUR",
            "line_items": items,
            "total_minor": line_sum(items),
            "paid_by": paid_by,
        },
    }


def make_clause(rng: random.Random, lang: str, topic: str, clause_id: str) -> dict:
    wording = WORDING[lang]
    variant = rng.choice(wording.CLAUSE_WORDING[topic])
    days = rng.choice(DAY_CHOICES)
    amount = rng.randrange(100000, 5000000)
    when = draw_date(rng)
    text = variant.format(days=days, amount=fmt_amount(amount), date=when.isoformat())
    return {
        "clause_id": clause_id,
        "topic": topic,
        "title": wording.TOPIC_TITLES[topic],
        "text": text,
    }


def make_contract(
    rng: random.Random, cid: str, num: int, lang: str, counterparty: str, topics: list[str]
) -> dict:
    doc_id = f"{cid}-contract-{num:03d}"
    signer = rng.choice(sorted(PERSONS))
    effective = draw_date(rng)
    clauses = [
        make_clause(rng, lang, topic, f"{doc_id}-k{index:02d}")
        for index, topic in enumerate(topics, start=1)
    ]
    return {
        "doc_id": doc_id,
        "company": cid,
        "type": "contract",
        "language": lang,
        "path": f"corpus/{cid}/contract/{doc_id}.txt",
        "names_used": sorted({counterparty, signer}),
        "counterparty": counterparty,
        "clauses": clauses,
        "fields": {
            "contract_id": doc_id,
            "effective_date": effective.isoformat(),
            "signed_by": signer,
        },
    }


def make_workbook(rng: random.Random, cid: str, num: int) -> dict:
    doc_id = f"{cid}-workbook-{num:03d}"
    rows = []
    for month in range(1, 13):
        revenue = rng.randrange(100000, 9000000)
        costs = rng.randrange(50000, 8000000)
        rows.append(
            {
                "period": f"2024-{month:02d}",
                "revenue_minor": revenue,
                "costs_minor": costs,
                "result_minor": revenue - costs,
            }
        )
    return {
        "doc_id": doc_id,
        "company": cid,
        "type": "workbook",
        "language": "none",
        "path": f"corpus/{cid}/workbook/{doc_id}.csv",
        "names_used": [],
        "fields": {"rows": rows},
    }


def pick_topics(rng: random.Random, held: tuple[str, ...], planted: bool) -> list[str]:
    others = [t for t in TOPIC_KEYS if t not in held and t != "termination"]
    count = rng.randint(4, 6)
    if planted:
        chosen = rng.sample(others, count - 1)
        chosen.insert(rng.randrange(count), "termination")
        return chosen
    return rng.sample(others, count)


def make_questions(
    rng: random.Random, cid: str, docs: list[dict], counterparties: list[str]
) -> list[dict]:
    clauses = [(d, c) for d in docs if d["type"] == "contract" for c in d["clauses"]]
    rows = []
    for doc, clause in rng.sample(clauses, N_ANSWERABLE[cid]):
        wording = WORDING[doc["language"]]
        question = wording.QUESTION_TEMPLATE.format(
            counterparty=doc["counterparty"], topic_phrase=wording.TOPIC_PHRASES[clause["topic"]]
        )
        rows.append(
            {
                "company": cid,
                "question": question,
                "kind": "answerable",
                "contract_id": doc["doc_id"],
                "clause_id": clause["clause_id"],
                "topic": clause["topic"],
                "language": doc["language"],
            }
        )
    pairs = [(cp, topic) for cp in sorted(counterparties) for topic in sorted(HELD_OUT[cid])]
    for counterparty, topic in rng.sample(pairs, N_NO_CLAUSE[cid]):
        question = wording_en.QUESTION_TEMPLATE.format(
            counterparty=counterparty, topic_phrase=wording_en.TOPIC_PHRASES[topic]
        )
        rows.append(
            {
                "company": cid,
                "question": question,
                "kind": "no_clause",
                "contract_id": None,
                "clause_id": None,
                "topic": topic,
                "language": "en",
            }
        )
    return rows


def build_company(seed: int, cid: str) -> tuple[list[dict], list[dict], list[str]]:
    rng = random.Random(f"{seed}:{cid}")
    held = HELD_OUT[cid]
    docs: list[dict] = []
    for num in range(1, N_INVOICES + 1):
        docs.append(make_invoice(rng, cid, num, "en" if num % 2 else "fr"))
    for num in range(1, N_RECEIPTS + 1):
        docs.append(make_receipt(rng, cid, num, "en" if num % 2 else "fr"))
    counterparties = rng.sample(sorted(COMPANIES), N_CONTRACTS)
    for num in range(1, N_CONTRACTS + 1):
        topics = pick_topics(rng, held, num in PLANTED_CONTRACTS)
        lang = "en" if num <= 8 else "fr"
        docs.append(make_contract(rng, cid, num, lang, counterparties[num - 1], topics))
    for num in range(1, N_WORKBOOKS + 1):
        docs.append(make_workbook(rng, cid, num))
    questions = make_questions(rng, cid, docs, counterparties)
    return docs, questions, counterparties


def perturb_company(seed: int, cid: str, docs: list[dict], counterparties: list[str]) -> None:
    rng = random.Random(f"{seed}:{cid}:perturb")
    for doc in docs:
        if doc["type"] == "invoice":
            word = WORDING[doc["language"]].ADJUSTMENT_ITEM
            doc["fields"]["line_items"].append(
                {"description": word, "quantity": 1, "unit_minor": 100}
            )
            doc["fields"]["total_minor"] = line_sum(doc["fields"]["line_items"])
    used = sorted({c["topic"] for d in docs if d["type"] == "contract" for c in d["clauses"]})
    used = [t for t in used if t != "termination"]
    topics = rng.sample(used, 3)
    free = sorted(set(COMPANIES) - set(counterparties))
    counterparty = rng.choice(free)
    docs.append(make_contract(rng, cid, 16, "en", counterparty, topics))


def tenancy_for(docs: list[dict]) -> dict:
    contracts = sorted((d for d in docs if d["type"] == "contract"), key=lambda d: d["doc_id"])
    planted = sorted(
        c["clause_id"] for d in contracts for c in d["clauses"] if c["topic"] == "termination"
    )
    first = contracts[0]
    return {
        "search_chunks": {"query": "terminate", "k": 3, "clause_ids": planted},
        "get_contract_chunks": {
            "contract_id": first["doc_id"],
            "clause_ids": [c["clause_id"] for c in first["clauses"]],
        },
        "list_contracts": [d["doc_id"] for d in contracts],
        "counterparties": sorted({d["counterparty"] for d in contracts}),
        "count_documents": len(docs),
        "count_chunks": sum(len(d["clauses"]) for d in contracts),
    }


def item_line(item: dict) -> str:
    return f"{item['description']}; {item['quantity']}; {fmt_amount(item['unit_minor'])}"


def render_invoice(doc: dict) -> str:
    wording = WORDING[doc["language"]]
    f = doc["fields"]
    values = [f["invoice_number"], f["supplier"], f["issue_date"], f["due_date"], f["currency"]]
    lines = [wording.DOC_TITLES["invoice"]]
    lines += [
        f"{label}: {value}" for label, value in zip(wording.LABELS["invoice"], values, strict=True)
    ]
    lines.append("")
    lines += [item_line(item) for item in f["line_items"]]
    lines += ["", f"{wording.TOTAL_LABEL}: {fmt_amount(f['total_minor'])} EUR"]
    return "\n".join(lines) + "\n"


def render_receipt(doc: dict) -> str:
    wording = WORDING[doc["language"]]
    f = doc["fields"]
    values = [f["merchant"], f["date"], f["currency"], f["paid_by"]]
    lines = [wording.DOC_TITLES["receipt"]]
    lines += [
        f"{label}: {value}" for label, value in zip(wording.LABELS["receipt"], values, strict=True)
    ]
    lines.append("")
    lines += [item_line(item) for item in f["line_items"]]
    lines += ["", f"{wording.TOTAL_LABEL}: {fmt_amount(f['total_minor'])} EUR"]
    return "\n".join(lines) + "\n"


def render_contract(doc: dict) -> str:
    wording = WORDING[doc["language"]]
    f = doc["fields"]
    values = [f["contract_id"], doc["counterparty"], f["signed_by"], f["effective_date"]]
    lines = [wording.DOC_TITLES["contract"]]
    lines += [
        f"{label}: {value}" for label, value in zip(wording.LABELS["contract"], values, strict=True)
    ]
    for clause in doc["clauses"]:
        lines += ["", f"[{clause['clause_id']}] {clause['title']}", clause["text"]]
    return "\n".join(lines) + "\n"


def render_workbook(doc: dict) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["period", "revenue_minor", "costs_minor", "result_minor"])
    for row in doc["fields"]["rows"]:
        writer.writerow(
            [row["period"], row["revenue_minor"], row["costs_minor"], row["result_minor"]]
        )
    return buffer.getvalue()


RENDERERS = {
    "invoice": render_invoice,
    "receipt": render_receipt,
    "contract": render_contract,
    "workbook": render_workbook,
}


def dump_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=1) + "\n"


def build_all(seed: int, perturb: str | None) -> dict[str, str]:
    """Return every output file as {relative path: text}; nothing is written here."""
    documents: list[dict] = []
    questions: list[dict] = []
    tenancy: dict[str, dict] = {}
    docs_by_company: dict[str, list[dict]] = {}
    for cid in COMPANY_IDS:
        docs, rows, counterparties = build_company(seed, cid)
        if cid == perturb:
            perturb_company(seed, cid, docs, counterparties)
        docs_by_company[cid] = docs
        documents += docs
        questions += rows
        tenancy[cid] = tenancy_for(docs)
    files = {doc["path"]: RENDERERS[doc["type"]](doc) for doc in documents}
    files["gold/documents.json"] = dump_json(documents)
    files["gold/questions.json"] = dump_json(questions)
    files["gold/tenancy.json"] = dump_json(tenancy)
    hard: list[dict] = []
    for cid in COMPANY_IDS:
        hard += hard_questions.make_hard_questions(seed, cid, docs_by_company[cid])
    files["gold/questions_hard.json"] = dump_json(
        {"counts": hard_questions.counts(hard), "rows": hard}
    )
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the synthetic corpus and its gold.")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--perturb-company", choices=COMPANY_IDS, default=None)
    args = parser.parse_args(argv)

    out = Path(args.out)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        parser.error(f"--out {args.out} must not exist or must be an empty directory")

    files = build_all(args.seed, args.perturb_company)
    out.mkdir(parents=True, exist_ok=True)
    for rel in sorted(files):
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(files[rel])
    count = sum(1 for rel in files if rel.startswith("corpus/"))
    print(f"wrote {count} documents to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
