"""Retrieval comparison for the document assistant (slice A1). No model call, no network.

    retrieval.py --corpus <dir> --db <store> [--seed 0] [--record <file>]

Reads `gold/questions_hard.json` and `gold/questions.json` from the corpus directory and ranks
every question five ways against the seeded store: `current` (the store's own `search_chunks`),
`lexical`, `dense`, `rrf` and `blend`. The last two fuse the lexical and dense rankings with the
template's own fusion functions, loaded from `template/_scaffold/`, so there is no copy to drift.
The arms are built from names `stores.py` exports; `stores.py` is not changed.

Decision rule, fixed before the run and not changed after it. Three outcomes, on the 95%
interval of the paired nDCG@10 difference (rrf minus blend) on the pooled hard set:
(i) rrf if the interval's low end is strictly above 0; (ii) blend (measured) if its high end is
strictly below 0; (iii) otherwise blend (default, not measured). In (iii) the reason says whether
the arms differed on fewer than 10% of rows ("arms did not separate") or differed without a
clear winner. If the interval cannot be computed, the outcome is (iii) with the reason
"no interval". Outcome (iii) is never described as evidence.

`--record <file>` writes {"outcome", "decision_line", "seed"} and nothing else. Without the flag
no file is written.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

DA_ROOT = Path(__file__).resolve().parents[1]
REPO = DA_ROOT.parents[2]
SCAFFOLD = REPO / "template" / "_scaffold" / "{{ py_project_root }}"
METRICS_FILE = SCAFFOLD / "{{ eval_root }}" / "metrics" / "retrieval.py"
for _path in (DA_ROOT / "src", SCAFFOLD):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from core.retrieval.fusion import reciprocal_rank_fusion, weighted_blend  # noqa: E402
from document_assistant.records import CompanyScope  # noqa: E402
from document_assistant.stores import (  # noqa: E402
    MAX_K,
    Stores,
    chunk_embedding_text,
    cosine,
    embed,
    lexical_score,
    tokenise,
)

_spec = importlib.util.spec_from_file_location("a1_template_retrieval_metrics", METRICS_FILE)
assert _spec is not None and _spec.loader is not None
metrics = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = metrics
_spec.loader.exec_module(metrics)

ARMS = ("current", "lexical", "dense", "rrf", "blend")
HARD_VARIANTS = ("synonym", "cross_language", "no_name", "two_topics")
GROUPS = ("easy", *HARD_VARIANTS, "hard")
FIGURES = ("recall@1", "recall@5", "mrr", "ndcg@10")
CURRENT_K = min(10, MAX_K)
TOP = 10
DIFFER_THRESHOLD = 0.10
NO_TOPICAL_SIGNAL = ("synonym", "cross_language")

BANNER = "DATA: SYNTHETIC"
CAVEATS = (
    'weak dense signal: the "dense" arm is hashed token counts including stopwords, not semantic '
    "similarity, so nothing here transfers to a real embedder",
    "synonym and cross_language rows carry only the counterparty name as lexical signal with this "
    "store; they measure a ranker with no topical signal",
    'current filters to lexical matches while the other arms rank every chunk, so "beats current" '
    "is indicative only",
)
LATENCY_BANNER = (
    "latency: this machine, one run, no warm-up control; this is the comparison script's "
    "in-memory arms, not the template's hybrid path (DuckDB connect and FTS load per request are "
    "not timed here); the node's own retrieve_ms is the production signal"
)


class Decision(NamedTuple):
    code: str  # "i" | "ii" | "iii"
    label: str
    reason: str

    @property
    def line(self) -> str:
        return f"decision: {self.label} ({self.reason})"


def decide(diffs: list[float], differ_share: float | None = None) -> Decision:
    """The fixed rule, over paired nDCG@10 differences (rrf minus blend)."""
    interval = metrics.paired_bootstrap_ci(diffs)
    if interval is None:
        return Decision("iii", "blend (default, not measured)", "no interval")
    low, high = interval
    if low > 0:
        return Decision("i", "rrf", f"95% interval of rrf minus blend [{low:.4f}, {high:.4f}]")
    if high < 0:
        return Decision(
            "ii", "blend (measured)", f"95% interval of rrf minus blend [{low:.4f}, {high:.4f}]"
        )
    if differ_share is None:
        differ_share = sum(1 for d in diffs if d != 0) / len(diffs)
    if differ_share < DIFFER_THRESHOLD:
        why = "arms did not separate"
    else:
        why = "arms differed without a clear winner"
    return Decision("iii", "blend (default, not measured)", why)


class Row(NamedTuple):
    company: str
    question: str
    group: str
    relevant: frozenset[str]


def _load_rows(corpus: Path) -> tuple[list[Row], int]:
    gold = corpus / "gold"
    rows: list[Row] = []
    no_clause = 0
    for raw in json.loads((gold / "questions.json").read_text("utf-8")):
        if raw["clause_id"] is None:
            no_clause += 1
            continue
        rows.append(Row(raw["company"], raw["question"], "easy", frozenset([raw["clause_id"]])))
    hard = json.loads((gold / "questions_hard.json").read_text("utf-8"))["rows"]
    for raw in hard:
        rows.append(
            Row(
                raw["company"],
                raw["question"],
                raw["variant"],
                frozenset(raw["relevant_clause_ids"]),
            )
        )
    return rows, no_clause


class Company:
    """Every chunk of one company, with its token set and vector computed once."""

    def __init__(self, handle: Any) -> None:
        self.handle = handle
        self.chunks = [
            chunk
            for contract in handle.list_contracts()
            for chunk in handle.get_contract_chunks(contract)
        ]
        texts = [chunk_embedding_text(c.counterparty, c.title, c.text) for c in self.chunks]
        self.tokens = [set(tokenise(t)) for t in texts]
        self.vectors = [embed(t) for t in texts]


def _rank_all(scores: list[float], ids: list[str]) -> list[tuple[str, float]]:
    return sorted(zip(ids, scores, strict=True), key=lambda pair: (-pair[1], pair[0]))


def rank_arms(company: Company, question: str) -> tuple[dict[str, list[str]], dict[str, float]]:
    """Ranked clause ids per arm, and the milliseconds each arm took."""
    ids = [c.clause_id for c in company.chunks]
    ranked: dict[str, list[str]] = {}
    millis: dict[str, float] = {}

    start = time.perf_counter()
    ranked["current"] = [c.clause_id for c in company.handle.search_chunks(question, CURRENT_K)]
    millis["current"] = (time.perf_counter() - start) * 1000

    start = time.perf_counter()
    query_tokens = tokenise(question)
    lex = _rank_all([float(lexical_score(query_tokens, t)) for t in company.tokens], ids)
    ranked["lexical"] = [i for i, _ in lex]
    millis["lexical"] = (time.perf_counter() - start) * 1000

    start = time.perf_counter()
    query_vector = embed(question)
    dense = _rank_all([round(cosine(query_vector, v), 9) for v in company.vectors], ids)
    ranked["dense"] = [i for i, _ in dense]
    millis["dense"] = (time.perf_counter() - start) * 1000

    start = time.perf_counter()
    ranked["rrf"] = [i for i, _ in reciprocal_rank_fusion([lex, dense])]
    millis["rrf"] = millis["lexical"] + millis["dense"] + (time.perf_counter() - start) * 1000

    start = time.perf_counter()
    ranked["blend"] = [i for i, _ in weighted_blend([lex, dense], [0.5, 0.5])]
    millis["blend"] = millis["lexical"] + millis["dense"] + (time.perf_counter() - start) * 1000
    return ranked, millis


def _row_figures(relevant: frozenset[str], ranked: list[str]) -> dict[str, float]:
    top = ranked[:TOP]
    reciprocal = 0.0
    for position, item in enumerate(top, start=1):
        if item in relevant:
            reciprocal = 1.0 / position
            break
    return {
        "recall@1": metrics.recall_at_k(relevant, ranked, 1),
        "recall@5": metrics.recall_at_k(relevant, ranked, 5),
        "mrr": reciprocal,
        "ndcg@10": metrics.ndcg_at_k(relevant, ranked, TOP),
    }


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def run(corpus: Path, db: Path) -> dict[str, Any]:
    rows, no_clause = _load_rows(corpus)
    stores = Stores(db)
    companies = {
        cid: Company(stores._for_scope(CompanyScope(company=cid)))
        for cid in sorted({row.company for row in rows})
    }
    per_group: dict[str, dict[str, dict[str, list[float]]]] = {
        g: {a: {f: [] for f in FIGURES} for a in ARMS} for g in GROUPS
    }
    ndcg_diffs: dict[str, list[float]] = {g: [] for g in GROUPS}
    differ: dict[str, list[int]] = {g: [] for g in GROUPS}
    millis_all: dict[str, list[float]] = {a: [] for a in ARMS}
    empty_current = 0
    for row in rows:
        ranked, millis = rank_arms(companies[row.company], row.question)
        if not ranked["current"]:
            empty_current += 1
        for arm in ARMS:
            figures = _row_figures(row.relevant, ranked[arm])
            groups = [row.group] + (["hard"] if row.group != "easy" else [])
            for group in groups:
                for name, value in figures.items():
                    per_group[group][arm][name].append(value)
            if row.group != "easy":
                millis_all[arm].append(millis[arm])
        differs = int(ranked["rrf"][:TOP] != ranked["blend"][:TOP])
        diff = metrics.ndcg_at_k(row.relevant, ranked["rrf"], TOP) - metrics.ndcg_at_k(
            row.relevant, ranked["blend"], TOP
        )
        for group in [row.group] + (["hard"] if row.group != "easy" else []):
            ndcg_diffs[group].append(diff)
            differ[group].append(differs)

    results = {
        group: {
            arm: {
                **{f: statistics.fmean(v) for f, v in per_group[group][arm].items()},
                "n": len(per_group[group][arm]["ndcg@10"]),
            }
            for arm in ARMS
        }
        for group in GROUPS
    }
    for variant in NO_TOPICAL_SIGNAL:
        results[variant]["lexical"]["note"] = "tie order, not signal"

    share = {g: (sum(v) / len(v) if v else 0.0) for g, v in differ.items()}
    decision = decide(ndcg_diffs["hard"], share["hard"])
    per_variant_decision = {
        v: decide(ndcg_diffs[v], share[v]).line for v in HARD_VARIANTS if ndcg_diffs[v]
    }
    selected = selected_arm(decision.code)
    return {
        "results": results,
        "no_clause_excluded": no_clause,
        "empty_current": empty_current,
        "questions_ranked": len(rows),
        "differ_share": share,
        "decision": decision,
        "per_variant_decision": per_variant_decision,
        "selected": selected,
        "latency": {
            arm: {"median_ms": statistics.median(v), "p95_ms": _p95(v)}
            for arm, v in millis_all.items()
        },
    }


# Outcome of the rule -> the fused arm compared with `current` in the last printed line.
SELECTED_ARM = {"i": "rrf", "ii": "blend", "iii": "blend"}


def selected_arm(code: str) -> str:
    """The arm an outcome selects. An outcome the rule does not define raises ``KeyError``."""
    return SELECTED_ARM[code]


def render(out: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    lines = [BANNER, *CAVEATS, ""]
    lines.append(f"{'group':<15}{'arm':<9}{'n':>5} " + "".join(f"{f:>10}" for f in FIGURES))
    for group in GROUPS:
        for arm in ARMS:
            cell = out["results"][group][arm]
            note = f"  [{cell['note']}]" if "note" in cell else ""
            lines.append(
                f"{group:<15}{arm:<9}{cell['n']:>5} "
                + "".join(f"{cell[f]:>10.3f}" for f in FIGURES)
                + note
            )
    lines += [
        "",
        f"no_clause rows excluded from ranking metrics: {out['no_clause_excluded']}",
        f"questions ranked: {out['questions_ranked']}",
        f"questions with an empty list from current: {out['empty_current']}",
        "rrf and blend top-10 lists differ on "
        + ", ".join(f"{g} {out['differ_share'][g]:.1%}" for g in ("hard", *HARD_VARIANTS))
        + " of rows",
        "per-variant decision (information only; the pooled hard set decides):",
        *[f"  {v}: {line}" for v, line in out["per_variant_decision"].items()],
        "",
        LATENCY_BANNER,
        *[
            f"  {arm:<9}median_ms {v['median_ms']:.3f}  p95_ms {v['p95_ms']:.3f}"
            for arm, v in out["latency"].items()
        ],
        "",
        out["decision"].line,
    ]
    hard = out["results"]["hard"]
    chosen = hard[out["selected"]]["ndcg@10"]
    base = hard["current"]["ndcg@10"]
    verdict = "beats" if chosen > base else "does not beat"
    lines.append(
        f"selected arm ({out['selected']}) {verdict} current on hard-set nDCG@10: "
        f"{chosen:.3f} vs {base:.3f} (indicative only; not acted on)"
    )
    payload = {
        "data": "SYNTHETIC",
        "results": out["results"],
        "no_clause_excluded": out["no_clause_excluded"],
        "empty_current": out["empty_current"],
        "differ_share": out["differ_share"],
        "latency": out["latency"],
        "decision": {
            "outcome": out["decision"].code,
            "label": out["decision"].label,
            "reason": out["decision"].reason,
        },
    }
    lines.append("RESULTS_JSON " + json.dumps(payload, sort_keys=True))
    return "\n".join(lines), payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare retrieval arms on the hard question set.")
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--record", default=None)
    args = parser.parse_args(argv)

    out = run(Path(args.corpus), Path(args.db))
    text, _ = render(out)
    print(text)
    if args.record:
        record = {
            "outcome": out["decision"].code,
            "decision_line": out["decision"].line,
            "seed": args.seed,
        }
        Path(args.record).write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
