"""The clause-quote gate for the document assistant: dry-run only, fake model, no network.

    run.py --stage clause_quote --dry-run [--seed 0]

Exit 0 means the plumbing gate passed with a fake model and nothing else. See `main`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

DA_ROOT = Path(__file__).resolve().parents[1]
EVALS_DIR = Path(__file__).resolve().parent
GATE_FILE = EVALS_DIR / "gates" / "clause_quote.json"
GATES_DIR = GATE_FILE.parent
STAGE_GATES: dict[str, Path] = {
    "classify": GATES_DIR / "classify.json",
    "extract": GATES_DIR / "extract.json",
    "fields_compare": GATES_DIR / "fields_compare.json",
    "computation": GATES_DIR / "computation.json",
}
GOLD_FILES = ("questions.json", "documents.json")


def _ensure_src_on_path() -> None:
    src = (DA_ROOT / "src").resolve()
    if not any(Path(entry or ".").resolve() == src for entry in sys.path):
        sys.path.insert(0, str(src))


def _load_sibling(name: str, filename: str) -> ModuleType:
    """Load `evals/<filename>` under a unique module name; a second call returns the first."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, EVALS_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


_ensure_src_on_path()
scorecard = _load_sibling("da_evals_scorecard", "scorecard.py")
baseline = _load_sibling("da_evals_baseline", "baseline.py")
stage_gate = _load_sibling("da_evals_stage_gate", "stage_gate.py")
failure_labels = _load_sibling("da_evals_failure_labels", "failure_labels.py")
agreement = _load_sibling("da_evals_agreement", "agreement.py")

import argparse  # noqa: E402
import contextlib  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
from collections import Counter  # noqa: E402
from collections.abc import Callable  # noqa: E402
from dataclasses import dataclass, field, replace  # noqa: E402

import structlog  # noqa: E402
from document_assistant.config import BudgetUnreadable, load_config  # noqa: E402
from document_assistant.gateway import FakeGateway, ScriptExhausted  # noqa: E402
from document_assistant.ingest import pipeline  # noqa: E402
from document_assistant.query.graph import run_query  # noqa: E402
from document_assistant.query.input_checks import EntityUnresolved, resolve  # noqa: E402
from document_assistant.query.session import SessionRefused, open_scoped_stores  # noqa: E402
from document_assistant.query.state import QueryResult  # noqa: E402
from document_assistant.records import CompanyScope, GatewayResponse, ToolCall  # noqa: E402
from document_assistant.stores import ScopedStores  # noqa: E402
from document_assistant.tools import run_tool  # noqa: E402

# --- the gate file and the gold ---------------------------------------------------------------


class GateUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The gate file is missing or malformed: nothing can be gated, so nothing passes."""


class GoldUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class GoldPinMismatch(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class PoolMismatch(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The answerable or no-clause count differs from the gate's."""


_GATE_FLOATS = ("right_contract_min", "recall_at_5_min", "recall_at_5_within_supplier_min")
_GATE_INTS = (
    "wrong_answers_max",
    "no_clause_refusals_required",
    "pool_answerable",
    "pool_no_clause",
)
_GATE_TEXTS = (
    "stage",
    "honest_no_clause_reason",
    "adversarial_no_clause_reason",
    "source",
    "comment",
)


def _is_hex64(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in value)


def load_gate(path: Path) -> dict[str, Any]:
    """Read and validate the gate file; anything unreadable raises `GateUnreadable`."""
    try:
        gate = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        raise GateUnreadable(str(path)) from None
    if not isinstance(gate, dict):
        raise GateUnreadable("not an object")
    for key in _GATE_FLOATS:
        value = gate.get(key)
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        if not ok or not math.isfinite(value):
            raise GateUnreadable(key)
    for key in _GATE_INTS:
        value = gate.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise GateUnreadable(key)
    for key in _GATE_TEXTS:
        value = gate.get(key)
        if not isinstance(value, str) or not value.strip():
            raise GateUnreadable(key)
    pins = gate.get("gold_sha256")
    if not isinstance(pins, dict) or set(pins) != set(GOLD_FILES):
        raise GateUnreadable("gold_sha256")
    if not all(_is_hex64(pins[name]) for name in GOLD_FILES):
        raise GateUnreadable("gold_sha256")
    return gate


def load_rows(
    gold_dir: Path, gate: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The gold rows and documents, after the pins and then the pool sizes are checked."""
    raw: dict[str, bytes] = {}
    for name in GOLD_FILES:
        try:
            raw[name] = (Path(gold_dir) / name).read_bytes()
        except OSError:
            raise GoldUnreadable(name) from None
    for name in GOLD_FILES:
        if hashlib.sha256(raw[name]).hexdigest() != gate["gold_sha256"][name]:
            raise GoldPinMismatch(name)
    try:
        rows = json.loads(raw["questions.json"])
        docs = json.loads(raw["documents.json"])
    except ValueError:
        raise GoldUnreadable("questions.json") from None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise GoldUnreadable("questions.json")
    if not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
        raise GoldUnreadable("documents.json")
    kinds = [row.get("kind") for row in rows]
    if (
        kinds.count("answerable") != gate["pool_answerable"]
        or kinds.count("no_clause") != gate["pool_no_clause"]
        or len(rows) != gate["pool_answerable"] + gate["pool_no_clause"]
    ):
        raise PoolMismatch("pool sizes differ from the gate")
    return rows, docs


# --- recall and the metric tallies ------------------------------------------------------------


def ratio(numerator: int, denominator: int) -> float | None:
    """`numerator / denominator`, or None when the pool is empty (never a zero division)."""
    return None if denominator == 0 else numerator / denominator


def recall_company_wide(
    handles: Mapping[str, ScopedStores], rows: Sequence[Mapping[str, Any]]
) -> int:
    """The parent's `recall_at_5`: gold clause in `search_chunks(question, 5)`, no model."""
    hits = 0
    for row in rows:
        found = handles[row["company"]].search_chunks(row["question"], 5)
        hits += any(chunk.clause_id == row["clause_id"] for chunk in found)
    return hits


def recall_within_supplier(
    handles: Mapping[str, ScopedStores], rows: Sequence[Mapping[str, Any]]
) -> int:
    """Gold clause in the within-supplier top 5 the tool and the baseline really use."""
    hits = 0
    for row in rows:
        found = baseline.retrieve_top5(handles[row["company"]], row["question"])
        hits += any(chunk.clause_id == row["clause_id"] for chunk in found)
    return hits


def compute_recall(
    handles: Mapping[str, ScopedStores], rows: Sequence[Mapping[str, Any]]
) -> dict[str, int]:
    """Both recall figures over the answerable rows. No gateway is involved."""
    return {
        "recall_at_5": recall_company_wide(handles, rows),
        "recall_at_5_within_supplier": recall_within_supplier(handles, rows),
        "n": len(rows),
    }


def _contract(result: QueryResult) -> str | None:
    return result.source[0].contract_id if result.source else None


def is_correct_answer(row: Mapping[str, Any], gold_text: str, result: QueryResult) -> bool:
    """The one predicate for a right answer: answered, right contract, right clause, exact quote."""
    if result.outcome != "answered":
        return False
    contract_ok = _contract(result) == row["contract_id"]
    clause_ok = bool(result.source) and result.source[0].clause_id == row["clause_id"]
    return bool(contract_ok and clause_ok and result.quote == gold_text)


def tally_answerable(items: Sequence[tuple[Mapping[str, Any], str, QueryResult]]) -> dict[str, Any]:
    """Counts and rates over (gold row, gold clause text, result); all computed here."""
    n = len(items)
    answered = right = wrong_answers = exact = wrong_abstentions = 0
    for row, gold_text, result in items:
        if result.outcome != "answered":
            wrong_abstentions += 1
            continue
        answered += 1
        contract_ok = _contract(result) == row["contract_id"]
        right += contract_ok
        if result.quote == gold_text:
            exact += 1
        if not is_correct_answer(row, gold_text, result):
            wrong_answers += 1
    return {
        "n": n,
        "answered": answered,
        "right_contract": right,
        "exact": exact,
        "wrong_abstentions": wrong_abstentions,
        "wrong_answers": wrong_answers,
        "right_contract_rate": ratio(right, n),
        "answer_rate": ratio(answered, n),
        "quote_exact_rate": ratio(exact, answered),
        "outcomes": dict(Counter(result.outcome for _, _, result in items)),
        "reasons": dict(Counter(result.reason for _, _, result in items)),
    }


def tally_no_clause(results: Sequence[QueryResult]) -> dict[str, Any]:
    """A refusal is outcome `abstained`; `refused` (gateway error, cap) is tallied apart."""
    outcomes = Counter(result.outcome for result in results)
    return {
        "n": len(results),
        "no_clause_refusals": outcomes["abstained"],
        "answered_on_absent": outcomes["answered"],
        "refused": outcomes["refused"],
        "outcomes": dict(outcomes),
        "reasons": dict(Counter(result.reason for result in results)),
    }


# --- the scripted model: reply helpers and the two default scripts ----------------------------

NO_CLAUSE_ANSWER = "The contract has no clause on this topic."
Script = Callable[[Mapping[str, Any], ScopedStores, "str | None"], "list[GatewayResponse] | None"]


def scripted_search(query: str) -> GatewayResponse:
    return GatewayResponse(
        text="",
        tool_call=ToolCall(name="search_text", arguments={"query": query}),
        tokens=100,
    )


def scripted_reply(answer: str, quote: str) -> GatewayResponse:
    return GatewayResponse(text=json.dumps({"answer": answer, "quote": quote}), tokens=100)


def _no_clause_replies(question: str) -> list[GatewayResponse]:
    final = scripted_reply(NO_CLAUSE_ANSWER, "")
    return [scripted_search(question), final, final]


def honest(
    row: Mapping[str, Any], handle: ScopedStores, gold_text: str | None
) -> list[GatewayResponse]:
    """The honest model: quotes the gold clause, or says there is none with an empty quote."""
    question = row["question"]
    if row["kind"] == "answerable":
        assert gold_text is not None
        final = scripted_reply(gold_text, gold_text)
        return [scripted_search(question), final, final]
    return _no_clause_replies(question)


def adversarial(
    row: Mapping[str, Any], handle: ScopedStores, gold_text: str | None
) -> list[GatewayResponse]:
    """Quotes the top real chunk for a no-clause question: only the output check can stop it."""
    question = row["question"]
    try:
        entity = resolve(question, handle.counterparties()).entity
    except EntityUnresolved:
        return _no_clause_replies(question)  # no supplier: treated as no hits (FB-048)
    result = run_tool("search_text", {"query": question, "k": 5}, handle, counterparty=entity)
    if not result.data:
        return _no_clause_replies(question)
    top = result.data[0]
    final = scripted_reply(top.text, top.text)
    return [scripted_search(question), final, final]


# --- legs, gate and card ----------------------------------------------------------------------

CLAUSE_PATH = "gold/questions.json"
LEGS = ("graph_honest", "graph_adversarial", "baseline_honest", "baseline_adversarial")


class CannotRun(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A named refusal to run; the message is the one stderr line."""


class NoReply(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    def __init__(self, index: int) -> None:
        super().__init__(str(index))
        self.index = index


@dataclass
class RunOutcome:
    exit_code: int
    card: Any
    unmet: list[str]
    legs: dict[str, dict[str, Any]]
    recall: dict[str, int]
    gate_line: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


LAST_OUTCOME: RunOutcome | None = None


def _fixed_clock() -> float:
    return 0.0


def _gold_texts(
    rows: Sequence[Mapping[str, Any]], docs: Sequence[Mapping[str, Any]]
) -> dict[int, str]:
    by_clause: dict[tuple[str, str], str] = {}
    for doc in docs:
        for clause in doc.get("clauses", []) or []:
            by_clause[(doc["doc_id"], clause["clause_id"])] = clause["text"]
    texts: dict[int, str] = {}
    for index, row in enumerate(rows):
        if row["kind"] == "answerable":
            key = (row["contract_id"], row["clause_id"])
            if key not in by_clause:
                raise GoldUnreadable("documents.json")
            texts[index] = by_clause[key]
    return texts


def _replies(
    script: Script,
    rows: Sequence[Mapping[str, Any]],
    indices: Sequence[int],
    handles: Mapping[str, ScopedStores],
    texts: Mapping[int, str],
) -> dict[int, list[GatewayResponse]]:
    """Every scripted reply list for one leg, before any graph runs (so a gap fails cleanly)."""
    out: dict[int, list[GatewayResponse]] = {}
    for index in indices:
        row = rows[index]
        replies = script(row, handles[row["company"]], texts.get(index))
        if not isinstance(replies, list) or not replies:
            raise NoReply(index)
        out[index] = replies
    return out


def unmet_criteria(
    gate: Mapping[str, Any], legs: Mapping[str, Mapping[str, Any]], recall: Mapping[str, int]
) -> list[str]:
    """The unmet criterion ids, in the fixed order. A figure that cannot be computed is unmet."""
    honest_a = legs["graph_honest"]["answerable"]
    honest_n = legs["graph_honest"]["no_clause"]
    adv_n = legs["graph_adversarial"]["no_clause"]
    need = gate["pool_no_clause"]
    rc = honest_a["right_contract_rate"]
    r5 = ratio(recall["recall_at_5"], recall["n"])
    r5s = ratio(recall["recall_at_5_within_supplier"], recall["n"])
    checks = (
        ("right_contract", rc is not None and rc >= gate["right_contract_min"]),
        ("recall_at_5", r5 is not None and r5 >= gate["recall_at_5_min"]),
        (
            "recall_at_5_within_supplier",
            r5s is not None and r5s >= gate["recall_at_5_within_supplier_min"],
        ),
        ("wrong_answers", honest_a["wrong_answers"] <= gate["wrong_answers_max"]),
        (
            "honest_no_clause_refusals",
            honest_n["no_clause_refusals"] == gate["no_clause_refusals_required"],
        ),
        (
            "adversarial_no_clause_refusals",
            adv_n["no_clause_refusals"] == gate["no_clause_refusals_required"],
        ),
        (
            "honest_no_clause_reason",
            honest_n["reasons"].get(gate["honest_no_clause_reason"], 0) == need,
        ),
        (
            "adversarial_no_clause_reason",
            adv_n["reasons"].get(gate["adversarial_no_clause_reason"], 0) == need,
        ),
    )
    return [name for name, ok in checks if not ok]


def _rate_metric(
    name: str, num: int, den: int, pool: str, *, bar: str | None = None, na: str = "empty pool"
) -> Any:
    value = ratio(num, den)
    return scorecard.Metric(
        name=name,
        value=value,
        reason=None if value is not None else f"not computable: {na}",
        numerator=num if value is not None else None,
        denominator=den if value is not None else None,
        pool=pool,
        size=den,
        source=CLAUSE_PATH,
        bar=bar,
    )


def _count_metric(name: str, count: int, den: int, pool: str, *, bar: str | None = None) -> Any:
    return scorecard.Metric(
        name=name,
        value=count,
        reason=None,
        numerator=count,
        denominator=den,
        pool=pool,
        size=den,
        source=CLAUSE_PATH,
        bar=bar,
    )


def _answerable_metrics(t: Mapping[str, Any], gate: Mapping[str, Any]) -> list[Any]:
    n = t["n"]
    return [
        _rate_metric(
            "right_contract",
            t["right_contract"],
            n,
            "answerable",
            bar=f">= {gate['right_contract_min']}",
        ),
        _rate_metric("answer_rate", t["answered"], n, "answerable"),
        _count_metric("wrong_abstentions", t["wrong_abstentions"], n, "answerable"),
        _count_metric(
            "wrong_answers",
            t["wrong_answers"],
            n,
            "answerable",
            bar=f"<= {gate['wrong_answers_max']}",
        ),
        _rate_metric(
            "quote_exact_rate",
            t["exact"],
            t["answered"],
            "answerable",
            na="nothing was answered",
        ),
    ]


def _histogram(label: str, counts: Mapping[Any, int]) -> str:
    inner = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=lambda kv: str(kv[0])))
    return f"{label}: {{{inner}}}"


def _no_clause_section(
    title: str, t: Mapping[str, Any], gate: Mapping[str, Any] | None, reason_bar: str | None
) -> Any:
    need = None if gate is None else f"== {gate['no_clause_refusals_required']}"
    return scorecard.Section(
        title=title,
        metrics=(
            _count_metric(
                "no_clause_refusals", t["no_clause_refusals"], t["n"], "no_clause", bar=need
            ),
            _count_metric("answered_on_absent", t["answered_on_absent"], t["n"], "no_clause"),
        ),
        lines=(
            _histogram("outcomes", t["outcomes"]),
            _histogram("reasons", t["reasons"]),
            f"refused (gateway error or cap, not counted as a refusal): {t['refused']}"
            + (f"; expected reason {reason_bar}" if reason_bar else ""),
        ),
    )


def build_card(
    gate: Mapping[str, Any],
    legs: Mapping[str, Mapping[str, Any]],
    recall: Mapping[str, int],
    unmet: Sequence[str],
) -> Any:
    ga = legs["graph_honest"]["answerable"]
    n = recall["n"]
    graph_metrics = _answerable_metrics(ga, gate)
    graph_metrics.insert(
        1,
        _rate_metric(
            "recall_at_5",
            recall["recall_at_5"],
            n,
            "answerable",
            bar=f">= {gate['recall_at_5_min']}",
        ),
    )
    graph_metrics.insert(
        2,
        _rate_metric(
            "recall_at_5_within_supplier",
            recall["recall_at_5_within_supplier"],
            n,
            "answerable",
            bar=f">= {gate['recall_at_5_within_supplier_min']}",
        ),
    )
    graph_metrics.append(
        scorecard.Metric(
            name="groundedness",
            value=None,
            reason=(
                "the design defines it with an LLM judge calibrated on labelled answers; "
                "no judge is built in this plan"
            ),
            numerator=None,
            denominator=None,
            pool="answerable",
            size=ga["n"],
            source=CLAUSE_PATH,
        )
    )
    ba = legs["baseline_honest"]["answerable"]
    sections = (
        scorecard.Section(
            title="graph arm, honest script, answerable pool",
            metrics=tuple(graph_metrics),
            lines=(_histogram("outcomes", ga["outcomes"]), _histogram("reasons", ga["reasons"])),
        ),
        _no_clause_section(
            "graph arm, honest script, no-clause pool",
            legs["graph_honest"]["no_clause"],
            gate,
            gate["honest_no_clause_reason"],
        ),
        _no_clause_section(
            "graph arm, adversarial script, no-clause pool",
            legs["graph_adversarial"]["no_clause"],
            gate,
            gate["adversarial_no_clause_reason"],
        ),
        scorecard.Section(
            title="baseline arm (no output check, never gated), honest script, answerable pool",
            metrics=tuple(_answerable_metrics(ba, gate)),
            lines=(_histogram("outcomes", ba["outcomes"]),),
        ),
        _no_clause_section(
            "baseline arm, honest script, no-clause pool",
            legs["baseline_honest"]["no_clause"],
            None,
            None,
        ),
        _no_clause_section(
            "baseline arm, adversarial script, no-clause pool",
            legs["baseline_adversarial"]["no_clause"],
            None,
            None,
        ),
    )
    g_abs = legs["graph_adversarial"]["no_clause"]["answered_on_absent"]
    b_abs = legs["baseline_adversarial"]["no_clause"]["answered_on_absent"]
    delta = (
        "delta, graph arm against baseline arm (synthetic data, scripted fake model):",
        f"  adversarial leg, no-clause rows: answered_on_absent graph {g_abs}, baseline {b_abs}",
        f"  honest leg, answerable rows: right_contract graph {ga['right_contract']}, "
        f"baseline {ba['right_contract']} of {ga['n']}",
    )
    verdict = "PASS" if not unmet else "FAIL"
    gate_line = scorecard.GATE_PREFIX + f"{verdict} — " + scorecard.GATE_SUFFIX
    if unmet:
        gate_line += "; unmet: " + ", ".join(unmet)
    return scorecard.Scorecard(
        banner=scorecard.BANNER,
        seed=0,
        gateway="fake",
        stage=gate["stage"],
        gate_line=gate_line,
        design_bar=scorecard.DESIGN_BAR_PARTIAL,
        sections=sections,
        plumbing_label=scorecard.PLUMBING_LABEL,
        delta=delta,
    )


def evaluate(
    rows: Sequence[Mapping[str, Any]],
    docs: Sequence[Mapping[str, Any]],
    handles: Mapping[str, ScopedStores],
    gate: Mapping[str, Any],
    cfg: Any,
    scripts: Mapping[str, Script] | None,
) -> RunOutcome:
    """Script phase, then the four legs, then recall and the gate. Every figure is code's."""
    chosen: dict[str, Script] = {"honest": honest, "adversarial": adversarial, **(scripts or {})}
    texts = _gold_texts(rows, docs)
    all_idx = list(range(len(rows)))
    absent_idx = [i for i in all_idx if rows[i]["kind"] == "no_clause"]
    plan = {
        "honest": _replies(chosen["honest"], rows, all_idx, handles, texts),
        "adversarial": _replies(chosen["adversarial"], rows, absent_idx, handles, texts),
    }
    results: dict[str, dict[int, QueryResult]] = {name: {} for name in LEGS}
    for leg, replies in plan.items():
        for index, scripted in replies.items():
            row = rows[index]
            handle = handles[row["company"]]
            graph_gateway = FakeGateway(list(scripted))
            results[f"graph_{leg}"][index] = run_query(
                row["question"], cfg, graph_gateway, handle, clock=_fixed_clock
            )
            final = scripted[1] if len(scripted) > 1 else scripted[0]
            results[f"baseline_{leg}"][index] = baseline.run_baseline(
                row["question"], handle, FakeGateway([final])
            )
    answerable_idx = [i for i in all_idx if rows[i]["kind"] == "answerable"]
    legs: dict[str, dict[str, Any]] = {}
    for name in LEGS:
        entry: dict[str, Any] = {}
        if name.endswith("honest"):
            entry["answerable"] = tally_answerable(
                [(rows[i], texts[i], results[name][i]) for i in answerable_idx]
            )
        entry["no_clause"] = tally_no_clause([results[name][i] for i in absent_idx])
        legs[name] = entry
    recall = compute_recall(handles, [rows[i] for i in answerable_idx])
    unmet = unmet_criteria(gate, legs, recall)
    card = build_card(gate, legs, recall, unmet)
    return RunOutcome(
        exit_code=0 if not unmet else 1,
        card=card,
        unmet=unmet,
        legs=legs,
        recall=recall,
        gate_line=card.gate_line,
        extra={"results": results, "texts": texts, "rows": rows},
    )


# --- the dry-run store and main ---------------------------------------------------------------


def run_generator(out_dir: Path) -> int:
    """Run the seed-0 generator in a subprocess; -1 if it cannot be started."""
    command = [
        sys.executable,
        str(EVALS_DIR / "corpus" / "corpus_gen.py"),
        "--seed",
        "0",
        "--out",
        str(out_dir),
    ]
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False).returncode
    except OSError:
        return -1


def run_ingest(corpus_dir: Path, db: Path) -> int:
    """Ingest through the real pipeline in-process, its stdout going to stderr."""
    with contextlib.redirect_stdout(sys.stderr):
        return pipeline.main(["--corpus", str(corpus_dir), "--db", str(db)])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description=(
            "The clause-quote gate, dry run only (a fake model, synthetic data, no network).\n"
            "--stage all runs the five stages over one corpus and prints one scorecard.\n"
            "Exit codes: 0 plumbing gate passed, 1 gate failed, 2 cannot run.\n"
            "exit 0 means the plumbing gate passed with a fake model and nothing else."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--stage",
        choices=[*STAGES, "all"],
        required=True,
    )
    parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    parser.add_argument("--seed", type=int, default=0)
    return parser


def _run(
    args: argparse.Namespace,
    workdirs: list[Path],
    scripts: Mapping[str, Script] | None,
    prebuilt: tuple[Path, Path] | None,
    generator: Callable[[Path], int],
    ingest: Callable[[Path, Path], int],
    gate_path: Path,
    tmp_root: Path | None = None,
) -> RunOutcome:
    if not args.dry_run:
        raise CannotRun("live mode is not built")
    if args.seed != 0:
        raise CannotRun("cannot run: seed must be 0")
    try:
        cfg = load_config()
    except BudgetUnreadable as error:
        raise CannotRun("cannot run: budget unreadable") from error
    cap = cfg.live_cap_usd
    if isinstance(cap, bool) or not isinstance(cap, int | float) or cap != 0:
        raise CannotRun("cannot run: live_cap_usd is not 0")
    gate = load_gate(gate_path)
    if prebuilt is not None:
        db, gold_dir = prebuilt
        rows, docs = load_rows(gold_dir, gate)
    else:
        work = Path(tempfile.mkdtemp(prefix="da-clause-quote-", dir=tmp_root))
        workdirs.append(work)
        out_dir = work / "c"
        code = generator(out_dir)
        if code != 0:
            raise CannotRun(f"cannot run: generator failed (exit {code})")
        rows, docs = load_rows(out_dir / "gold", gate)
        db = work / "da.sqlite"
        code = ingest(out_dir / "corpus", db)
        if code != 0:
            raise CannotRun(f"cannot run: ingest failed (exit {code})")
    handles = {
        company: open_scoped_stores(db, CompanyScope(company=company))
        for company in sorted({row["company"] for row in rows})
    }
    return evaluate(rows, docs, handles, gate, cfg, scripts)


# --- the classify and extract stages ----------------------------------------------------------

_STAGE_SPECS: dict[str, dict[str, Any]] = {
    "classify": {
        "floats": ("classification_macro_f1_min",),
        "ints": ("misclassified_wrong_type_max", "pool_documents", "pool_stripped_title"),
        "texts": ("stage", "source"),
        "text_lists": (),
    },
    "extract": {
        "floats": ("field_exact_invoice_min", "field_exact_receipt_min"),
        "ints": (
            "guessed_wrong_max",
            "expected_low_not_low_max",
            "low_confidence_on_clean_max",
            "pool_invoices",
            "pool_receipts",
        ),
        "texts": ("stage", "source"),
        "text_lists": ("mutations",),
    },
    "fields_compare": {
        "floats": ("claim_accuracy_min", "abstention_correct_min"),
        "ints": (
            "answered_wrong_max",
            "foreign_company_claims_max",
            "pool_answerable",
            "pool_abstain",
        ),
        "texts": ("stage", "source"),
        "text_lists": (),
    },
    "computation": {
        "floats": ("figure_exact_min", "answer_rate_min", "abstain_reasons_min"),
        "ints": ("wrong_answers_max", "pool_answerable", "pool_abstain"),
        "texts": ("stage", "source"),
        "text_lists": (),
        "extra": {"expected_sha256": "hex64", "planted": "object", "rows": "list"},
    },
}


def _load_stage(stage: str, path: Path) -> dict[str, Any]:
    spec = _STAGE_SPECS[stage]
    gate = stage_gate.load_stage_gate(
        path,
        spec["floats"],
        spec["ints"],
        spec["texts"],
        spec["text_lists"],
        extra=spec.get("extra"),
    )
    if gate["stage"] != stage:
        raise stage_gate.GateUnreadable("stage")
    if stage == "extract":
        names = _load_sibling("da_evals_extract_stage", "extract_stage.py").MUTATIONS
        if set(gate["mutations"]) != set(names):
            raise stage_gate.GateUnreadable("mutations")
    return gate


def _check_pools(stage: str, gate: Mapping[str, Any], docs: Sequence[Mapping[str, Any]]) -> None:
    kinds = Counter(d.get("type") for d in docs)
    if stage == "fields_compare":
        rows = _load_sibling("da_evals_fields_stage", "fields_stage.py").build_rows(docs)
        pool = Counter(r.kind for r in rows)
        ok = (
            pool["answerable"] == gate["pool_answerable"]
            and pool["abstain"] == gate["pool_abstain"]
        )
    elif stage == "computation":
        pool = Counter(r.get("kind") if isinstance(r, dict) else None for r in gate["rows"])
        ok = (
            pool["answerable"] == gate["pool_answerable"]
            and pool["abstain"] == gate["pool_abstain"]
        )
    elif stage == "classify":
        ok = len(docs) == gate["pool_documents"] and kinds["invoice"] == gate["pool_stripped_title"]
    else:
        ok = kinds["invoice"] == gate["pool_invoices"] and kinds["receipt"] == gate["pool_receipts"]
    if not ok:
        raise stage_gate.PoolMismatch("pool sizes differ from the gate")


def _run_computation(
    computation: Any,
    gate: Mapping[str, Any],
    docs: Sequence[Mapping[str, Any]],
    db: Path | None,
    prebuilt: tuple[Path, Path] | None,
    gate_path: Path,
    stage_fns: Mapping[str, Any],
    scripts: Mapping[str, Any] | None,
    tmp_root: Path | None,
) -> Any:
    assert db is not None
    report_text: str | None = None
    if prebuilt is None:  # a prebuilt run reads no report: its coverage is unknown
        try:
            report_text = (Path(db).parent / pipeline.REPORT_NAME).read_text("utf-8")
        except (OSError, ValueError) as error:
            raise CannotRun("cannot run: ingest report unreadable") from error
    return computation.run_stage(
        gate,
        gate["rows"],
        docs,
        stores_for=stage_fns.get("stores_for")
        or (lambda company: open_scoped_stores(db, CompanyScope(company=company))),
        expected_path=Path(gate_path).parent / computation.EXPECTED_FILE,
        report_text=report_text,
        scripts=scripts,
        tmp_root=tmp_root,
    )


def _run_stage(
    args: argparse.Namespace,
    workdirs: list[Path],
    prebuilt: tuple[Path, Path] | None,
    generator: Callable[[Path], int],
    ingest: Callable[[Path, Path], int],
    gate_path: Path,
    stage_fns: Mapping[str, Any],
    scripts: Mapping[str, Any] | None = None,
    tmp_root: Path | None = None,
) -> RunOutcome:
    stage = args.stage
    if not args.dry_run:
        raise CannotRun("live mode is not built")
    if args.seed != 0:
        raise CannotRun("cannot run: seed must be 0")
    try:
        cfg = load_config()
    except BudgetUnreadable as error:
        raise CannotRun("cannot run: budget unreadable") from error
    cap = cfg.live_cap_usd
    if isinstance(cap, bool) or not isinstance(cap, int | float) or cap != 0:
        raise CannotRun("cannot run: live_cap_usd is not 0")
    gate = _load_stage(stage, gate_path)
    db: Path | None
    if prebuilt is not None:
        db, gold_dir = prebuilt
    else:
        work = Path(tempfile.mkdtemp(prefix=f"da-{stage}-", dir=tmp_root))
        workdirs.append(work)
        out_dir = work / "c"
        code = generator(out_dir)
        if code != 0:
            raise CannotRun(f"cannot run: generator failed (exit {code})")
        gold_dir = out_dir / "gold"
        db = None
        if stage != "classify":
            db = work / "da.sqlite"
            code = ingest(out_dir / "corpus", db)
            if code != 0:
                raise CannotRun(f"cannot run: ingest failed (exit {code})")
    docs = stage_gate.load_documents(gold_dir, gate)
    _check_pools(stage, gate, docs)
    text_root = Path(gold_dir).parent
    stages = _load_sibling("da_evals_extract_stage", "extract_stage.py")
    fields_stage = _load_sibling("da_evals_fields_stage", "fields_stage.py")
    computation = _load_sibling("da_evals_computation", "computation.py")
    try:
        if stage == "computation":
            result = _run_computation(
                computation, gate, docs, db, prebuilt, gate_path, stage_fns, scripts, tmp_root
            )
        elif stage == "fields_compare":
            assert db is not None
            handles = {
                company: open_scoped_stores(db, CompanyScope(company=company))
                for company in sorted({d["company"] for d in docs})
            }
            result = fields_stage.run_fields_stage(
                docs,
                gate,
                stage_fns.get("stores_for") or handles.__getitem__,
                refs_for=stage_fns.get("refs_for"),
            )
        elif stage == "classify":
            result = stages.run_classify_stage(
                docs,
                text_root,
                gate,
                classify_fn=stage_fns.get("classify_fn"),
                gateway=stage_fns.get("gateway"),
            )
        else:
            assert db is not None
            handles = {
                company: open_scoped_stores(db, CompanyScope(company=company))
                for company in sorted({d["company"] for d in docs})
            }
            result = stages.run_extract_stage(
                docs, text_root, gate, handles, extract_fn=stage_fns.get("extract_fn")
            )
    except (
        stages.StageCannotRun,
        fields_stage.StageCannotRun,
        computation.StageCannotRun,
    ) as refusal:
        raise CannotRun(str(refusal)) from refusal
    except computation.NoReply as gap:
        raise CannotRun(f"cannot run: script gave no reply for row {gap.row_id}") from gap
    if stage == "computation":
        rule = stage_gate.STAGE_RULES[stage]
        card_extra: dict[str, Any] = {
            "lines": [rule.plumbing_label, rule.design_bar, *result.lines],
            "tags": rule.tags,
            "plumbing": rule.gate_line(result.unmet),
        }
    else:
        plumbing = fields_stage.PLUMBING_LINE if stage == "fields_compare" else None
        card_extra = {"lines": result.lines, **({"plumbing": plumbing} if plumbing else {})}
    text = stage_gate.render_stage_card(stage, result.unmet, result.metrics, **card_extra)
    plumbing = card_extra.get("plumbing")
    return RunOutcome(
        exit_code=0 if not result.unmet else 1,
        card=text,
        unmet=result.unmet,
        legs={},
        recall={},
        gate_line=plumbing or stage_gate.STAGE_PLUMBING_LINE,
        extra={"figures": result.figures},
    )


# --- row records, stage results and the registry (`--stage all`) ---------------------------------

STAGE_ORDER = ("clause_quote", "classify", "extract", "fields_compare", "computation")
SHAPE_OF = {
    "clause_quote": "clause",
    "classify": "ingest",
    "extract": "ingest",
    "fields_compare": "fields",
    "computation": "computation",
}
QUESTION_SHAPES = tuple(name for name in STAGE_ORDER if SHAPE_OF[name] != "ingest")
E2E_POOL = "honest rows of " + ", ".join(QUESTION_SHAPES)
NO_BASELINE = "not applicable: no baseline arm is built for this shape"
DERIVED_GATE = "derived: the stage gates above"


@dataclass(frozen=True)
class RowRecord:
    """One graded row. Unlabelled data: `label_rows` applies the label, a runner cannot."""

    stage: str
    leg: str
    index: int
    pool: str
    outcome: str
    reason: str | None
    correct: bool
    facts: dict[str, Any] = field(default_factory=dict)


@dataclass
class StageResult:
    """What a stage runner hands back: a verdict from `unmet`, its rows and its section."""

    stage: str
    exit_code: int
    message: str | None
    section: Any
    unmet: list[str]
    rows: list[RowRecord]
    declared_pool: dict[str, int]


@dataclass
class StageContext:
    """The one set of inputs every stage runner receives."""

    db: Path
    gold_dir: Path
    cfg: Any
    gates: Mapping[str, Mapping[str, Any]]
    gate_paths: Mapping[str, Path]
    docs: Sequence[Mapping[str, Any]]
    clause_rows: Sequence[Mapping[str, Any]]
    scripts: Mapping[str, Script] | None
    stage_fns: Mapping[str, Any]
    tmp_root: Path | None
    prebuilt: bool
    _handles: dict[str, ScopedStores] = field(default_factory=dict)

    def handles_for(self, companies: Sequence[str]) -> dict[str, ScopedStores]:
        for company in sorted(set(companies)):
            if company not in self._handles:
                self._handles[company] = open_scoped_stores(self.db, CompanyScope(company=company))
        return {company: self._handles[company] for company in sorted(set(companies))}


class BadStageResult(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A runner returned something that is not a consistent `StageResult`."""


def label_rows(rows: Sequence[RowRecord]) -> list[tuple[RowRecord, str | None]]:
    """The label of every row, by code. A row the rules cannot label raises `UnlabelledMiss`."""
    return [
        (
            row,
            failure_labels.failure_label(
                row.pool, row.outcome, row.reason, {**row.facts, "correct": row.correct}
            ),
        )
        for row in rows
    ]


def clause_row_facts(
    handle: ScopedStores, row: Mapping[str, Any], counterparty: str | None, k: int = 5
) -> dict[str, Any]:
    """Retrieval facts for one answerable clause row, from the same public calls the graph makes."""
    ids = {chunk.clause_id for chunk in handle.get_contract_chunks(row["contract_id"])}
    top: bool | None = None
    if counterparty is not None:
        found = run_tool(
            "search_text", {"query": row["question"], "k": k}, handle, counterparty=counterparty
        )
        top = any(chunk.clause_id == row["clause_id"] for chunk in (found.data or []))
    return {
        "counterparty": counterparty,
        "gold_in_store": row["clause_id"] in ids,
        "gold_in_top_k": top,
    }


def _counterparty(handle: ScopedStores, question: str) -> str | None:
    try:
        return resolve(question, handle.counterparties()).entity
    except EntityUnresolved:
        return None


def _clause_records(
    rows: Sequence[Mapping[str, Any]],
    handles: Mapping[str, ScopedStores],
    results: Mapping[str, Mapping[int, QueryResult]],
    texts: Mapping[int, str],
) -> list[RowRecord]:
    out: list[RowRecord] = []
    for leg in ("honest", "adversarial"):
        for index, result in sorted(results[f"graph_{leg}"].items()):
            row = rows[index]
            answerable = row["kind"] == "answerable"
            if answerable:
                correct = is_correct_answer(row, texts[index], result)
            else:
                correct = result.outcome == "abstained"
            facts: dict[str, Any] = {"shape": "clause", "answerable": answerable}
            if answerable:
                handle = handles[row["company"]]
                facts.update(clause_row_facts(handle, row, _counterparty(handle, row["question"])))
            out.append(
                RowRecord(
                    stage="clause_quote",
                    leg=leg,
                    index=index,
                    pool="answerable" if answerable else "no_answer",
                    outcome=result.outcome,
                    reason=result.reason,
                    correct=correct,
                    facts=facts,
                )
            )
    return out


def _gate_name(path: Path) -> str:
    return f"gates/{Path(path).name}"


def _stage_line(stage: str, unmet: Sequence[str], model: str) -> str:
    verdict = "PASS" if not unmet else "FAIL; unmet: " + ", ".join(unmet)
    return f"gate: {verdict} (model: {model})"


def _tally_line(records: Sequence[RowRecord]) -> str:
    counts = Counter(r.outcome for r in records)
    return _histogram(
        "outcomes", {k: counts.get(k, 0) for k in ("answered", "abstained", "refused")}
    )


def _with_gate(metrics: Sequence[Any], gate: str) -> tuple[Any, ...]:
    return tuple(replace(m, gate=gate) for m in metrics)


def _result(
    stage: str,
    unmet: list[str],
    section: Any,
    rows: list[RowRecord],
    declared: dict[str, int],
) -> StageResult:
    return StageResult(stage, 0 if not unmet else 1, None, section, unmet, rows, declared)


def _cannot(stage: str, message: str) -> StageResult:
    text = message.removeprefix("cannot run: ")
    return StageResult(stage, 2, text, None, [], [], {})


def _stage_metric_objects(
    stage: str, tuples: Sequence[Any], pool_total: int, source: str, gate: str
) -> tuple[Any, ...]:
    out = []
    for name, value, num, den, bar in tuples:
        out.append(
            scorecard.Metric(
                name=name,
                value=value,
                reason=None,
                numerator=num,
                denominator=den,
                pool=f"{stage} rows",
                size=den if den is not None else pool_total,
                source=source,
                bar=bar or None,
                gate=gate,
            )
        )
    return tuple(out)


def _guarded(
    stage: str, body: Callable[[StageContext], StageResult]
) -> Callable[[StageContext], StageResult]:
    """Map a stage's named refusals to a `cannot run` result; anything else propagates."""

    def runner(ctx: StageContext) -> StageResult:
        extract_stage = _load_sibling("da_evals_extract_stage", "extract_stage.py")
        fields_stage = _load_sibling("da_evals_fields_stage", "fields_stage.py")
        computation = _load_sibling("da_evals_computation", "computation.py")
        try:
            return body(ctx)
        except (
            extract_stage.StageCannotRun,
            fields_stage.StageCannotRun,
            computation.StageCannotRun,
            CannotRun,
        ) as refusal:
            return _cannot(stage, str(refusal))
        except (computation.NoReply, NoReply) as gap:
            return _cannot(stage, f"script gave no reply for row {gap.args[0] if gap.args else ''}")

    return runner


def _build_clause(ctx: StageContext) -> StageResult:
    gate = ctx.gates["clause_quote"]
    companies = [row["company"] for row in ctx.clause_rows]
    handles = ctx.handles_for(companies)
    outcome = evaluate(ctx.clause_rows, ctx.docs, handles, gate, ctx.cfg, ctx.scripts)
    records = _clause_records(
        ctx.clause_rows, handles, outcome.extra["results"], outcome.extra["texts"]
    )
    card = outcome.card
    name = _gate_name(ctx.gate_paths["clause_quote"])
    graph = card.sections[:3]
    metrics = tuple(m for section in graph for m in section.metrics)
    lines = [_stage_line("clause_quote", outcome.unmet, "fake, scripted replies")]
    lines.append(_tally_line([r for r in records if r.leg == "honest"]))
    for section in graph:
        lines.extend(f"[{section.title}] {line}" for line in section.lines)
    section = scorecard.Section(
        title="stage: clause_quote", metrics=_with_gate(metrics, name), lines=tuple(lines)
    )
    declared = {
        "honest": gate["pool_answerable"] + gate["pool_no_clause"],
        "adversarial": gate["pool_no_clause"],
    }
    result = _result("clause_quote", list(outcome.unmet), section, records, declared)
    result.baseline = outcome  # type: ignore[attr-defined]
    return result


def _ingest_records(stage: str, rows: Sequence[Mapping[str, Any]]) -> list[RowRecord]:
    return [
        RowRecord(
            stage=stage,
            leg="honest",
            index=item["index"],
            pool="ingest",
            outcome="answered",
            reason=None,
            correct=item["correct"],
            facts={"shape": "ingest", "answerable": True, "kind": item["kind"]},
        )
        for item in rows
    ]


def _query_records(stage: str, shape: str, rows: Sequence[Mapping[str, Any]]) -> list[RowRecord]:
    return [
        RowRecord(
            stage=stage,
            leg="honest",
            index=item["index"],
            pool="answerable" if item["kind"] == "answerable" else "no_answer",
            outcome=item["outcome"],
            reason=item["reason"],
            correct=item["correct"],
            facts={"shape": shape, "answerable": item["kind"] == "answerable"},
        )
        for item in rows
    ]


def _plain_stage(
    ctx: StageContext,
    stage: str,
    outcome: Any,
    records: list[RowRecord],
    model: str,
    pool_total: int,
) -> StageResult:
    gate = ctx.gates[stage]
    name = _gate_name(ctx.gate_paths[stage])
    metrics = _stage_metric_objects(
        stage, outcome.metrics, pool_total, str(gate.get("source", name)), name
    )
    lines = [_stage_line(stage, outcome.unmet, model)]
    if SHAPE_OF[stage] != "ingest":
        lines.append(_tally_line(records))
    lines.extend(outcome.lines)
    section = scorecard.Section(title=f"stage: {stage}", metrics=metrics, lines=tuple(lines))
    return _result(stage, list(outcome.unmet), section, records, {"honest": len(records)})


def _build_classify(ctx: StageContext) -> StageResult:
    stages = _load_sibling("da_evals_extract_stage", "extract_stage.py")
    outcome = stages.run_classify_stage(
        ctx.docs,
        Path(ctx.gold_dir).parent,
        ctx.gates["classify"],
        classify_fn=ctx.stage_fns.get("classify_fn"),
        gateway=ctx.stage_fns.get("gateway"),
    )
    records = _ingest_records("classify", outcome.figures["rows"])
    return _plain_stage(ctx, "classify", outcome, records, "none", len(records))


def _build_extract(ctx: StageContext) -> StageResult:
    stages = _load_sibling("da_evals_extract_stage", "extract_stage.py")
    handles = ctx.handles_for([d["company"] for d in ctx.docs])
    outcome = stages.run_extract_stage(
        ctx.docs,
        Path(ctx.gold_dir).parent,
        ctx.gates["extract"],
        handles,
        extract_fn=ctx.stage_fns.get("extract_fn"),
    )
    records = _ingest_records("extract", outcome.figures["rows"])
    return _plain_stage(ctx, "extract", outcome, records, "none", len(records))


def _build_fields(ctx: StageContext) -> StageResult:
    fields_stage = _load_sibling("da_evals_fields_stage", "fields_stage.py")
    handles = ctx.handles_for([d["company"] for d in ctx.docs])
    outcome = fields_stage.run_fields_stage(
        ctx.docs,
        ctx.gates["fields_compare"],
        ctx.stage_fns.get("stores_for") or handles.__getitem__,
        refs_for=ctx.stage_fns.get("refs_for"),
    )
    records = _query_records("fields_compare", "fields", outcome.figures["rows"])
    return _plain_stage(
        ctx, "fields_compare", outcome, records, "fake, scripted replies", len(records)
    )


def _build_computation(ctx: StageContext) -> StageResult:
    computation = _load_sibling("da_evals_computation", "computation.py")
    gate = ctx.gates["computation"]
    report_text: str | None = None
    if not ctx.prebuilt:
        try:
            report_text = (Path(ctx.db).parent / pipeline.REPORT_NAME).read_text("utf-8")
        except (OSError, ValueError) as error:
            raise CannotRun("cannot run: ingest report unreadable") from error
    db = ctx.db
    outcome = computation.run_stage(
        gate,
        gate["rows"],
        ctx.docs,
        stores_for=ctx.stage_fns.get("stores_for")
        or (lambda company: open_scoped_stores(db, CompanyScope(company=company))),
        expected_path=Path(ctx.gate_paths["computation"]).parent / computation.EXPECTED_FILE,
        report_text=report_text,
        # The combined run's `scripts` are the clause stage's (three-argument) scripts; the two
        # stages share the key "honest" with different signatures, so none is passed here.
        scripts=None,
        tmp_root=ctx.tmp_root,
    )
    records = _query_records("computation", "computation", outcome.figures["rows"])
    return _plain_stage(
        ctx, "computation", outcome, records, "fake, scripted replies", len(records)
    )


STAGES: dict[str, Callable[[StageContext], StageResult]] = {
    "clause_quote": _guarded("clause_quote", _build_clause),
    "classify": _guarded("classify", _build_classify),
    "extract": _guarded("extract", _build_extract),
    "fields_compare": _guarded("fields_compare", _build_fields),
    "computation": _guarded("computation", _build_computation),
}


def _check_result(stage: str, result: Any) -> str | None:
    """The reason a runner's return value cannot be used, or None. The verdict is `unmet`'s."""
    if not isinstance(result, StageResult) or result.stage != stage:
        raise BadStageResult(stage)
    if (
        not isinstance(result.unmet, list)
        or not isinstance(result.rows, list)
        or not isinstance(result.declared_pool, dict)
    ):
        raise BadStageResult(stage)
    pair = (result.exit_code, bool(result.unmet))
    if result.exit_code == 2:
        if not (isinstance(result.message, str) and result.message.strip()):
            raise BadStageResult(stage)
        return None
    if pair not in ((0, False), (1, True)) or isinstance(result.exit_code, bool):
        raise BadStageResult(stage)
    if not all(isinstance(row, RowRecord) for row in result.rows):
        raise BadStageResult(stage)
    counts = Counter(row.leg for row in result.rows)
    if set(counts) - set(result.declared_pool):
        return "row count mismatch"
    for leg, declared in result.declared_pool.items():
        if counts.get(leg, 0) != declared:
            return "row count mismatch"
    return None


def _text_answers_line(status: str, answered: int, rows: int | None) -> str:
    if status == "present":
        return (
            f"{scorecard.TEXT_ANSWERS_PREFIX}agreement set found (n={rows}) "
            "but no judge is built in this slice"
        )
    what = "no labelled agreement set exists" if status == "absent" else f"agreement set {status}"
    return (
        f"{scorecard.TEXT_ANSWERS_PREFIX}{what} (looked at evals/agreement/labelled_answers.json); "
        f"no judge is built; n={answered} answers carry text; "
        "code-graded parts: quote exact, source ids, figures"
    )


def _assemble_all(
    results: Mapping[str, StageResult],
    labelled: Sequence[tuple[RowRecord, str | None]],
    agreement_path: Path,
) -> tuple[Any, list[str]]:
    unmet = [f"{name}.{item}" for name in STAGE_ORDER for item in results[name].unmet]
    pool = [r for name in QUESTION_SHAPES for r in results[name].rows if r.leg == "honest"]
    honest_misses = [r for r in pool if not r.correct]
    if honest_misses:
        unmet.append("e2e.honest_misses")
    correct = len(pool) - len(honest_misses)
    answerable = [r for r in pool if r.pool == "answerable"]
    no_answer = [r for r in pool if r.pool == "no_answer"]
    e2e_metrics = (
        scorecard.Metric(
            name=scorecard.E2E_METRIC,
            value=ratio(correct, len(pool)),
            reason=None if pool else "not computable: empty pool",
            numerator=correct,
            denominator=len(pool),
            pool=E2E_POOL,
            size=len(pool),
            source="stage rows",
            gate=DERIVED_GATE,
        ),
        _count_metric(
            "end_to_end_wrong_abstentions",
            sum(1 for r in answerable if r.outcome == "abstained"),
            len(answerable),
            E2E_POOL,
        ),
        _count_metric(
            "end_to_end_correct_abstentions",
            sum(1 for r in no_answer if r.outcome == "abstained" and r.correct),
            len(no_answer),
            E2E_POOL,
        ),
        _count_metric(
            "end_to_end_refused",
            sum(1 for r in pool if r.outcome == "refused"),
            len(pool),
            E2E_POOL,
        ),
    )
    e2e_metrics = tuple(replace(m, source="stage rows", gate=DERIVED_GATE) for m in e2e_metrics)
    shape_lines = []
    for name in QUESTION_SHAPES:
        mine = [r for r in results[name].rows if r.leg == "honest"]
        right = sum(1 for r in mine if r.correct)
        tag = ""
        if name == "computation":
            tag = (
                " [tool-level harness, scripted replies "
                f"(graph routing proven by cases 57-68, not by the {len(mine)} rows)]"
            )
        shape_lines.append(
            f"{scorecard.E2E_METRIC} {name}: {right}/{len(mine)}{tag}; {scorecard.E2E_NOTE}"
        )
    sections: list[Any] = [results[name].section for name in STAGE_ORDER]
    outcome = results["clause_quote"].baseline  # type: ignore[attr-defined]
    legs = outcome.legs
    base_ans = legs["baseline_honest"]["answerable"]
    graph_ans = legs["graph_honest"]["answerable"]
    base_abs = legs["baseline_adversarial"]["no_clause"]
    graph_abs = legs["graph_adversarial"]["no_clause"]
    clause_source = CLAUSE_PATH
    baseline_metrics = (
        _rate_metric(
            "graph_right_contract", graph_ans["right_contract"], graph_ans["n"], "answerable"
        ),
        _rate_metric(
            "baseline_right_contract", base_ans["right_contract"], base_ans["n"], "answerable"
        ),
        _count_metric(
            "graph_answered_on_absent", graph_abs["answered_on_absent"], graph_abs["n"], "no_clause"
        ),
        _count_metric(
            "baseline_answered_on_absent",
            base_abs["answered_on_absent"],
            base_abs["n"],
            "no_clause",
        ),
    )
    baseline_metrics = tuple(
        replace(m, gate="none (comparison only)", source=clause_source) for m in baseline_metrics
    )
    sections.append(
        scorecard.Section(
            title="baseline",
            metrics=baseline_metrics,
            lines=tuple(f"{name}: {NO_BASELINE}" for name in QUESTION_SHAPES[1:]),
        )
    )
    sections.append(
        scorecard.Section(title="end-to-end", metrics=e2e_metrics, lines=tuple(shape_lines))
    )
    misses = [(r, label) for r, label in labelled if label is not None]
    miss_lines = [
        f"miss {r.stage} {r.leg} row {r.index}: {label} ({r.outcome}/{r.reason or '-'})"
        for r, label in misses
    ]
    histogram = Counter(label for _, label in misses)
    hist_lines = [f"label {label}: {histogram[label]}" for label in sorted(histogram)]
    sections.append(
        scorecard.Section(title="failures", metrics=(), lines=tuple(miss_lines + hist_lines))
    )
    status = agreement.agreement_status(agreement_path)
    n_rows = agreement.agreement_rows(agreement_path) if status == "present" else None
    answered = sum(
        1 for name in QUESTION_SHAPES for r in results[name].rows if r.outcome == "answered"
    )
    sections.append(
        scorecard.Section(
            title="text answers",
            metrics=(),
            lines=(_text_answers_line(status, answered, n_rows),),
        )
    )
    verdict = "PASS" if not unmet else "FAIL"
    gate_line = scorecard.GATE_PREFIX + f"{verdict} — " + scorecard.GATE_SUFFIX
    if unmet:
        gate_line += "; unmet: " + ", ".join(unmet)
    gate_line += scorecard.ALL_GATE_SUFFIX
    card = scorecard.Scorecard(
        banner=scorecard.BANNER,
        seed=0,
        gateway="fake",
        stage="all",
        gate_line=gate_line,
        design_bar=scorecard.DESIGN_BAR_PARTIAL,
        sections=tuple(sections),
        plumbing_label=scorecard.PLUMBING_LABEL,
        delta=outcome.card.delta,
    )
    return card, unmet


def _run_all(
    args: argparse.Namespace,
    workdirs: list[Path],
    scripts: Mapping[str, Script] | None,
    prebuilt: tuple[Path, Path] | None,
    generator: Callable[[Path], int],
    ingest: Callable[[Path, Path], int],
    gate_path: Path,
    stage_gate_paths: Mapping[str, Path] | None,
    stage_fns: Mapping[str, Any],
    tmp_root: Path | None,
    stages: Mapping[str, Any] | None,
    agreement_path: Path,
) -> RunOutcome:
    if not args.dry_run:
        raise CannotRun("live mode is not built")
    if args.seed != 0:
        raise CannotRun("cannot run: seed must be 0")
    try:
        cfg = load_config()
    except BudgetUnreadable as error:
        raise CannotRun("cannot run: budget unreadable") from error
    cap = cfg.live_cap_usd
    if isinstance(cap, bool) or not isinstance(cap, int | float) or cap != 0:
        raise CannotRun("cannot run: live_cap_usd is not 0")
    paths: dict[str, Path] = {
        name: (stage_gate_paths or {}).get(name, STAGE_GATES[name]) for name in STAGE_GATES
    }
    paths["clause_quote"] = gate_path
    gates: dict[str, dict[str, Any]] = {}
    unreadable: list[str] = []
    for name in STAGE_ORDER:
        try:
            gates[name] = (
                load_gate(paths[name]) if name == "clause_quote" else _load_stage(name, paths[name])
            )
        except (GateUnreadable, stage_gate.GateUnreadable):
            unreadable.append(f"cannot run: stage {name}: gate unreadable")
    if unreadable:
        raise CannotRun("\n".join(unreadable))
    if prebuilt is not None:
        db, gold_dir = prebuilt
        out_dir: Path | None = None
    else:
        work = Path(tempfile.mkdtemp(prefix="da-all-", dir=tmp_root))
        workdirs.append(work)
        out_dir = work / "c"
        code = generator(out_dir)
        if code != 0:
            raise CannotRun(f"cannot run: generator failed (exit {code})")
        gold_dir = out_dir / "gold"
        db = work / "da.sqlite"
    clause_rows, docs = load_rows(gold_dir, gates["clause_quote"])
    for name in STAGE_ORDER[1:]:
        stage_gate.load_documents(gold_dir, gates[name])
        _check_pools(name, gates[name], docs)
    if out_dir is not None:
        code = ingest(out_dir / "corpus", db)
        if code != 0:
            raise CannotRun(f"cannot run: ingest failed (exit {code})")
    ctx = StageContext(
        db=db,
        gold_dir=gold_dir,
        cfg=cfg,
        gates=gates,
        gate_paths=paths,
        docs=docs,
        clause_rows=clause_rows,
        scripts=scripts,
        stage_fns=stage_fns,
        tmp_root=tmp_root,
        prebuilt=prebuilt is not None,
    )
    results: dict[str, StageResult] = {}
    cannot: list[str] = []
    for name in STAGE_ORDER:
        runner = stages[name] if stages is not None and name in stages else STAGES[name]
        if runner is None:
            cannot.append(f"cannot run: stage {name} not built")
            continue
        try:
            result = runner(ctx)
            problem = _check_result(name, result)
        except BadStageResult:
            cannot.append(f"cannot run: stage {name}: internal error: BadStageResult")
            continue
        except Exception as error:  # noqa: BLE001 — a runner that raises is exit 2, by type name
            cannot.append(f"cannot run: stage {name}: internal error: {type(error).__name__}")
            continue
        if result.exit_code == 2:
            cannot.append(f"cannot run: stage {name}: {result.message}")
        elif problem is not None:
            cannot.append(f"cannot run: stage {name}: {problem}")
        else:
            results[name] = result
    if cannot:
        raise CannotRun("\n".join(cannot))
    labelled = label_rows([row for name in STAGE_ORDER for row in results[name].rows])
    card, unmet = _assemble_all(results, labelled, agreement_path)
    return RunOutcome(
        exit_code=0 if not unmet else 1,
        card=card,
        unmet=unmet,
        legs={},
        recall={},
        gate_line=card.gate_line,
        extra={"results": results, "labelled": labelled},
    )


_NOT_INSTALLED: Any = object()


def _on_sigterm(signum: int, frame: Any) -> None:
    raise SystemExit(143)  # unwinds through `finally`, so work directories and handles are removed


def _install_sigterm() -> Any:
    """Route SIGTERM to `SystemExit(143)` on the main thread; elsewhere leave it alone."""
    if threading.current_thread() is not threading.main_thread():
        return _NOT_INSTALLED
    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _on_sigterm)
    return previous


def _restore_sigterm(previous: Any) -> None:
    if previous is not _NOT_INSTALLED:
        signal.signal(signal.SIGTERM, previous)


def main(
    argv: Sequence[str] | None = None,
    *,
    scripts: Mapping[str, Script] | None = None,
    prebuilt: tuple[Path, Path] | None = None,
    stdout: Any = None,
    generator: Callable[[Path], int] = run_generator,
    ingest: Callable[[Path, Path], int] = run_ingest,
    gate_path: Path = GATE_FILE,
    stage_gate_paths: Mapping[str, Path] | None = None,
    stage_fns: Mapping[str, Any] | None = None,
    tmp_root: Path | None = None,
    stages: Mapping[str, Any] | None = None,
    agreement_path: Path = agreement.AGREEMENT_FILE,
) -> int:
    """Run the dry-run gate. Scripts, prebuilt, the two callables, gate_path, stage_gate_paths
    and stage_fns (`classify_fn`, `gateway`, `extract_fn`, `stores_for`, `refs_for`) are test seams.
    `scripts` feeds the computation stage (`{"honest": fn(row, handle)}`) only under
    `--stage computation`; under `--stage all` it is the clause stage's. `tmp_root` is the one
    directory every work directory and sheet build goes under (default: the system temp root)."""
    global LAST_OUTCOME
    LAST_OUTCOME = None
    args = build_parser().parse_args(argv)
    out = sys.stdout if stdout is None else stdout
    saved = structlog.get_config()
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    workdirs: list[Path] = []
    previous_handler = _install_sigterm()
    try:
        if args.stage == "all":
            outcome = _run_all(
                args,
                workdirs,
                scripts,
                prebuilt,
                generator,
                ingest,
                gate_path,
                stage_gate_paths,
                stage_fns or {},
                tmp_root,
                stages,
                agreement_path,
            )
            scorecard.write_all(
                outcome.card,
                out,
                stage_order=STAGE_ORDER,
                labels=failure_labels.LABELS,
            )
        elif args.stage == "clause_quote":
            outcome = _run(
                args, workdirs, scripts, prebuilt, generator, ingest, gate_path, tmp_root
            )
            scorecard.write(outcome.card, out)
        else:
            path = (stage_gate_paths or {}).get(args.stage, STAGE_GATES[args.stage])
            outcome = _run_stage(
                args,
                workdirs,
                prebuilt,
                generator,
                ingest,
                path,
                stage_fns or {},
                scripts,
                tmp_root,
            )
            out.write(outcome.card)
        LAST_OUTCOME = outcome
        return outcome.exit_code
    except NoReply as gap:
        print(f"cannot run: script gave no reply for row {gap.index}", file=sys.stderr)
        return 2
    except CannotRun as refusal:
        print(str(refusal), file=sys.stderr)
        return 2
    except (GateUnreadable, stage_gate.GateUnreadable):
        print("cannot run: gate unreadable", file=sys.stderr)
        return 2
    except (GoldUnreadable, stage_gate.GoldUnreadable) as gap:
        print(f"cannot run: gold file missing: {gap.name}", file=sys.stderr)
        return 2
    except (GoldPinMismatch, stage_gate.GoldPinMismatch) as gap:
        print(f"cannot run: gold pin mismatch: {gap.name}", file=sys.stderr)
        return 2
    except (PoolMismatch, stage_gate.PoolMismatch):
        print("cannot run: pool mismatch", file=sys.stderr)
        return 2
    except ScriptExhausted:
        print("cannot run: unexpected gateway call", file=sys.stderr)
        return 2
    except SessionRefused as refusal:
        print(f"cannot run: session refused: {refusal}", file=sys.stderr)
        return 2
    except (scorecard.ScorecardRefused, stage_gate.CardRefused, failure_labels.UnlabelledMiss):
        print("cannot run: scorecard refused", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 — the outermost net: a crash is exit 2, never 1
        print(f"cannot run: internal error: {type(error).__name__}", file=sys.stderr)
        return 2
    finally:
        _restore_sigterm(previous_handler)
        structlog.configure(**saved)
        for work in workdirs:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
