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

import argparse  # noqa: E402
import contextlib  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
from collections import Counter  # noqa: E402
from collections.abc import Callable  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402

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
        clause_ok = bool(result.source) and result.source[0].clause_id == row["clause_id"]
        right += contract_ok
        if result.quote == gold_text:
            exact += 1
        if not (contract_ok and clause_ok and result.quote == gold_text):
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
            "Exit codes: 0 plumbing gate passed, 1 gate failed, 2 cannot run.\n"
            "exit 0 means the plumbing gate passed with a fake model and nothing else."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--stage",
        choices=["clause_quote", "classify", "extract", "fields_compare", "computation"],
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
        if stage in ("extract", "fields_compare", "computation"):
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
) -> int:
    """Run the dry-run gate. Scripts, prebuilt, the two callables, gate_path, stage_gate_paths
    and stage_fns (`classify_fn`, `gateway`, `extract_fn`, `stores_for`, `refs_for`) are test seams.
    `scripts` also feeds the computation stage (`{"honest": fn(row, handle)}`); `tmp_root` is the one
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
        if args.stage == "clause_quote":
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
    except (scorecard.ScorecardRefused, stage_gate.CardRefused):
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
