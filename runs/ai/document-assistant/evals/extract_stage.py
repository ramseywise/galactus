"""The classify and extract stages of the slice-2 plumbing gate. Offline, rule-based, no model.

`run.py` loads this module by path and passes it everything stateful (the gate, the gold rows,
one scoped handle per company, the rendered-text root). Every figure here is computed in code
from the stored rows and the gold, never read from a model. Neither stage can call a model:
the classify stage holds an empty `FakeGateway` and treats any call as "cannot run".
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from document_assistant.gateway import FakeGateway
from document_assistant.ingest.classify import classify_by_rules
from document_assistant.ingest.extract import FIELD_LABELS, FieldValue, extract_fields
from document_assistant.ingest.parse import decode_document
from document_assistant.stores import FIELD_NAMES, ScopedStores

CLASSES = ("contract", "invoice", "receipt", "workbook")
BATCH = 10


class StageCannotRun(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The stage's premise did not hold; the message is the one stderr line."""


@dataclass
class StageResult:
    unmet: list[str]
    metrics: list[tuple[str, float | int | None, int | None, int | None, str]]
    lines: list[str] = field(default_factory=list)
    figures: dict[str, Any] = field(default_factory=dict)


def read_text(text_root: Path, row: Mapping[str, Any]) -> str:
    try:
        return decode_document((Path(text_root) / row["path"]).read_bytes())
    except (OSError, UnicodeDecodeError, ValueError, KeyError):
        raise StageCannotRun("cannot run: gold file missing: documents.json") from None


# --- classify ---------------------------------------------------------------------------------


def macro_f1(pairs: Sequence[tuple[str, str | None]]) -> tuple[float, dict[str, float]]:
    """Macro F1 over the four classes; a None prediction is a miss and never a false positive."""
    per: dict[str, float] = {}
    for label in CLASSES:
        tp = sum(1 for gold, pred in pairs if gold == label and pred == label)
        fp = sum(1 for gold, pred in pairs if gold != label and pred == label)
        fn = sum(1 for gold, pred in pairs if gold == label and pred != label)
        per[label] = 0.0 if 2 * tp + fp + fn == 0 else 2 * tp / (2 * tp + fp + fn)
    return sum(per.values()) / len(CLASSES), per


def run_classify_stage(
    docs: Sequence[Mapping[str, Any]],
    text_root: Path,
    gate: Mapping[str, Any],
    *,
    classify_fn: Callable[[str, str], str | None] | None = None,
    gateway: FakeGateway | None = None,
) -> StageResult:
    classify_fn = classify_fn or classify_by_rules
    gateway = gateway if gateway is not None else FakeGateway([])
    pairs: list[tuple[str, str | None]] = []
    stripped_wrong = stripped_none = 0
    for row in docs:
        text = read_text(text_root, row)
        suffix = Path(row["path"]).suffix
        pairs.append((row["type"], classify_fn(text, suffix)))
        if row["type"] == "invoice":
            stripped = text.split("\n", 1)[1] if "\n" in text else ""
            result = classify_fn(stripped, suffix)
            if result is None:
                stripped_none += 1
            else:
                stripped_wrong += 1
    if gateway.calls:
        raise StageCannotRun("cannot run: unexpected gateway call")
    f1, per = macro_f1(pairs)
    unmet = []
    if f1 < gate["classification_macro_f1_min"]:
        unmet.append("classification_macro_f1")
    if stripped_wrong > gate["misclassified_wrong_type_max"]:
        unmet.append("misclassified_wrong_type")
    correct = sum(1 for gold, pred in pairs if gold == pred)
    return StageResult(
        unmet=unmet,
        metrics=[
            (
                "classification_macro_f1",
                f1,
                correct,
                len(pairs),
                f">= {gate['classification_macro_f1_min']}",
            ),
            (
                "misclassified_wrong_type",
                stripped_wrong,
                stripped_wrong,
                stripped_wrong + stripped_none,
                f"<= {gate['misclassified_wrong_type_max']}",
            ),
            ("stripped_unplaced", stripped_none, stripped_none, stripped_wrong + stripped_none, ""),
        ],
        lines=[f"f1 {label}: {per[label]:.4f}" for label in CLASSES],
        figures={
            "classification_macro_f1": f1,
            "per_class_f1": per,
            "pool_documents": len(pairs),
            "misclassified_wrong_type": stripped_wrong,
            "stripped_unplaced": stripped_none,
            "pool_stripped_title": stripped_wrong + stripped_none,
            "rows": [
                {
                    "index": index,
                    "kind": "ok"
                    if pred == gold
                    else ("unclassified" if pred is None else "misclassified"),
                    "correct": pred == gold,
                }
                for index, (gold, pred) in enumerate(pairs)
            ],
        },
    )


# --- extract: the seven mutations -------------------------------------------------------------


def _labels(name: str) -> set[str]:
    return set(FIELD_LABELS[name])


def _map_label(text: str, name: str, fn: Callable[[str, str], str | None]) -> str:
    """Apply `fn(label, value) -> new line or None (drop)` to every line carrying `name`."""
    labels = _labels(name)
    out: list[str] = []
    for line in text.split("\n"):
        label, sep, value = line.partition(": ")
        if sep and label in labels:
            new = fn(label, value)
            if new is not None:
                out.append(new)
        else:
            out.append(line)
    return "\n".join(out)


def _total_plus_cent(text: str) -> str:
    lines = text.rstrip("\n").split("\n")
    match = re.match(r"^Total: (\d+)\.(\d{2}) EUR$", lines[-1])
    if match is None:
        return text
    minor = int(match.group(1)) * 100 + int(match.group(2)) + 1
    lines[-1] = f"Total: {minor // 100}.{minor % 100:02d} EUR"
    return "\n".join(lines) + "\n"


def _comma_price(text: str) -> str:
    out: list[str] = []
    done = False
    for line in text.split("\n"):
        parts = line.split("; ")
        if not done and len(parts) == 3 and re.match(r"^\d+\.\d{2}$", parts[2]):
            parts[2] = parts[2].replace(".", ",")
            line = "; ".join(parts)
            done = True
        out.append(line)
    return "\n".join(out)


MUTATIONS: dict[str, tuple[Callable[[str], str], frozenset[str]]] = {
    "total_plus_one_cent": (_total_plus_cent, frozenset({"total_minor"})),
    "issue_date_invalid": (
        lambda t: _map_label(t, "issue_date", lambda label, _v: f"{label}: 2024-02-30"),
        frozenset({"issue_date", "due_date"}),
    ),
    "due_before_issue": (
        lambda t: _map_label(t, "due_date", lambda label, _v: f"{label}: 1999-01-01"),
        frozenset({"issue_date", "due_date"}),
    ),
    "comma_price": (_comma_price, frozenset({"line_items", "total_minor"})),
    "missing_supplier": (
        lambda t: _map_label(t, "supplier", lambda _l, _v: None),
        frozenset({"supplier"}),
    ),
    "foreign_label": (
        lambda t: _map_label(t, "supplier", lambda _l, value: f"Vendor: {value}"),
        frozenset({"supplier"}),
    ),
    "currency_usd": (
        lambda t: _map_label(t, "currency", lambda label, _v: f"{label}: USD"),
        frozenset({"currency"}),
    ),
}


# --- extract ----------------------------------------------------------------------------------


def _scored_names(row: Mapping[str, Any]) -> list[str]:
    return [name for name in FIELD_NAMES if name in row.get("fields", {})]


def _stored(
    handles: Mapping[str, ScopedStores], rows: Sequence[Mapping[str, Any]]
) -> dict[tuple[str, str], Any]:
    """Every scored (doc_id, name) -> FieldRow, read through the scoped handle, 10 ids a call."""
    by_company: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_company.setdefault(row["company"], []).append(row)
    out: dict[tuple[str, str], Any] = {}
    for company, items in by_company.items():
        handle = handles[company]
        for start in range(0, len(items), BATCH):
            batch = items[start : start + BATCH]
            names = sorted({n for r in batch for n in _scored_names(r)})
            for got in handle.get_fields([r["doc_id"] for r in batch], names):
                out[(got.doc_id, got.name)] = got
    return out


def run_extract_stage(
    docs: Sequence[Mapping[str, Any]],
    text_root: Path,
    gate: Mapping[str, Any],
    handles: Mapping[str, ScopedStores],
    *,
    extract_fn: Callable[[str, str], list[FieldValue]] | None = None,
) -> StageResult:
    extract_fn = extract_fn or extract_fields
    scored = [d for d in docs if d["type"] in ("invoice", "receipt")]
    stored = _stored(handles, scored)
    exact = {"invoice": 0, "receipt": 0}
    total = {"invoice": 0, "receipt": 0}
    guessed_wrong = 0
    row_records: list[dict[str, Any]] = []
    for row in scored:
        for name in _scored_names(row):
            total[row["type"]] += 1
            got = stored.get((row["doc_id"], name))
            record = {"index": len(row_records), "kind": "ok", "correct": True}
            row_records.append(record)
            if got is None:
                record.update(kind="not_stored", correct=False)
                continue
            if got.low_confidence:
                record.update(kind="low_on_clean", correct=False)
                continue
            if got.value == str(row["fields"][name]):
                exact[row["type"]] += 1
            else:
                guessed_wrong += 1
                record.update(kind="stored_wrong", correct=False)
    low_on_clean = 0
    not_low = dict.fromkeys(MUTATIONS, 0)
    for row in scored:
        text = read_text(text_root, row)
        low_on_clean += sum(1 for f in extract_fn(row["type"], text) if f.low_confidence)
        if row["type"] != "invoice":
            continue
        for name, (mutate, expected_low) in MUTATIONS.items():
            mutated = mutate(text)
            if mutated == text:
                raise StageCannotRun("cannot run: pool mismatch")
            got_fields = {f.name: f for f in extract_fn("invoice", mutated)}
            not_low[name] += sum(
                1 for n in expected_low if n not in got_fields or not got_fields[n].low_confidence
            )
    inv = exact["invoice"] / total["invoice"] if total["invoice"] else 0.0
    rec = exact["receipt"] / total["receipt"] if total["receipt"] else 0.0
    not_low_total = sum(not_low.values())
    checks = (
        ("field_exact_invoice", inv >= gate["field_exact_invoice_min"]),
        ("field_exact_receipt", rec >= gate["field_exact_receipt_min"]),
        ("guessed_wrong", guessed_wrong <= gate["guessed_wrong_max"]),
        ("expected_low_not_low", not_low_total <= gate["expected_low_not_low_max"]),
        ("low_confidence_on_clean", low_on_clean <= gate["low_confidence_on_clean_max"]),
    )
    return StageResult(
        unmet=[name for name, ok in checks if not ok],
        metrics=[
            (
                "field_exact_invoice",
                inv,
                exact["invoice"],
                total["invoice"],
                f">= {gate['field_exact_invoice_min']}",
            ),
            (
                "field_exact_receipt",
                rec,
                exact["receipt"],
                total["receipt"],
                f">= {gate['field_exact_receipt_min']}",
            ),
            ("guessed_wrong", guessed_wrong, None, None, f"<= {gate['guessed_wrong_max']}"),
            (
                "expected_low_not_low",
                not_low_total,
                None,
                None,
                f"<= {gate['expected_low_not_low_max']}",
            ),
            (
                "low_confidence_on_clean",
                low_on_clean,
                None,
                None,
                f"<= {gate['low_confidence_on_clean_max']}",
            ),
        ],
        lines=[f"expected_low_not_low {name}: {count}" for name, count in not_low.items()],
        figures={
            "field_exact_invoice": inv,
            "field_exact_receipt": rec,
            "exact_invoice": exact["invoice"],
            "exact_receipt": exact["receipt"],
            "total_invoice": total["invoice"],
            "total_receipt": total["receipt"],
            "guessed_wrong": guessed_wrong,
            "expected_low_not_low": not_low_total,
            "not_low_by_mutation": not_low,
            "low_confidence_on_clean": low_on_clean,
            "rows": row_records,
        },
    )
