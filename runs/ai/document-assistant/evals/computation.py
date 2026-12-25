"""The computation stage of the slice-3 plumbing gate. Offline, scripted, no model.

`run.py` loads this module by path. Every expected figure is recomputed here from the pinned
`documents.json` (the `fields.rows` ints of each workbook record) and compared with
`computation_expected.json`, which is itself pinned by a hash; scoring uses the recomputation and
this module's own fragment formatter, never a value read from the tools or from the agent (the
evaluator sits outside the write boundary, contract 4). Replies are scripted, so a pass proves the
plumbing: the tools compute the stored figure, the check releases only code-rendered fragments,
and an unanswerable question abstains with the expected reason. It does not measure a live model.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from document_assistant.gateway import FakeGateway
from document_assistant.ingest.sheets import (
    WHY_CODES,
    ReportUnreadable,
    SheetsUnreadable,
    parse_workbook,
    refused_workbooks,
    unread_sheets,
)
from document_assistant.query.input_checks import CapsUnreadable, read_caps
from document_assistant.query.output_checks import COMPUTATION_REASONS, check_computation
from document_assistant.records import GatewayResponse, ToolCall
from document_assistant.stores import SheetsRefused, build_sheets
from document_assistant.tools import (
    SheetResult,
    bind_sheets,
    new_session,
    open_sheets,
    run_sheet_tool,
)

ARM_LABEL = "tool-level harness, scripted replies (this stage does not go through the graph)"
EXPECTED_FILE = "computation_expected.json"
UNMET_ORDER = ("figure_exact", "wrong_answers", "answer_rate", "abstain_reasons")
TOOL_REASONS = (
    "bad_argument",
    "unexpected_argument",
    "missing_argument",
    "op_not_allowed",
    "bad_table_name",
    "unreadable_table",
    "unknown_table",
    "unknown_column",
    "empty_columns",
    "bad_period",
    "bad_range",
    "too_many_rows",
    "missing_column_b",
    "unexpected_column_b",
    "gap_in_range",
    "empty_range",
    "unknown_tool",
)
CLOSED_REASONS = frozenset({*COMPUTATION_REASONS, *TOOL_REASONS, *WHY_CODES, "cap_reached"})
_PIN_MISMATCH = f"cannot run: expected values pin mismatch: {EXPECTED_FILE}"
_DIFFERS = "cannot run: expected values differ from gold"
_GATE_UNREADABLE = "cannot run: gate unreadable"


class StageCannotRun(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The stage's premise did not hold; the message is the one stderr line."""


class NoReply(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A script gave no reply for a row; `row_id` names it."""

    def __init__(self, row_id: str) -> None:
        super().__init__(row_id)
        self.row_id = row_id


@dataclass
class StageOutcome:
    unmet: list[str]
    metrics: list[tuple[str, float | int | None, int | None, int | None, str]]
    lines: list[str] = field(default_factory=list)
    figures: dict[str, Any] = field(default_factory=dict)


Script = Callable[[Mapping[str, Any], Any], list[GatewayResponse]]


# --- the default replies ----------------------------------------------------------------------


def honest_sentence(count: int) -> str:
    """The one honest sentence: connective words around code-rendered placeholders."""
    refs = [f"{{r{i}}}" for i in range(1, max(count, 1) + 1)]
    if len(refs) == 1:
        return f"Here is the figure: {refs[0]}."
    return f"Here are the figures: {' and '.join(refs)}."


def honest_reply(row: Mapping[str, Any]) -> str:
    count = sum(1 for call in row["calls"] if call["tool"] == "compute") or 1
    refs = [f"r{i}" for i in range(1, count + 1)]
    return json.dumps({"answer": honest_sentence(count), "refs": refs})


def honest_sheet_script(row: Mapping[str, Any], handle: Any) -> list[GatewayResponse]:
    """The row's tool calls from the gate file's call spec, then the one honest reply."""
    del handle
    script = [
        GatewayResponse(
            text="",
            tool_call=ToolCall(name=call["tool"], arguments=dict(call["arguments"])),
            tokens=1,
        )
        for call in row["calls"]
    ]
    script.append(GatewayResponse(text=honest_reply(row), tokens=1))
    return script


DEFAULT_SCRIPTS: dict[str, Script] = {"honest": honest_sheet_script}


# --- the expected values ----------------------------------------------------------------------


def _mean_text(total: int, count: int) -> str:
    cents = round(Fraction(total, count) * 100)  # Fraction rounds half to even
    return f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def expected_for(call: Mapping[str, Any], docs_by_id: Mapping[str, Any]) -> dict[str, Any]:
    """The figure a compute call must return, from the stored rows of the gold record."""
    args = call["arguments"]
    rows = docs_by_id[args["table"]]["fields"]["rows"]
    lo, hi = args.get("from"), args.get("to")
    rows = [r for r in rows if lo is None or lo <= r["period"] <= hi]
    column, op = args["column"], args["op"]
    values = [r[column] for r in rows]
    period: str | None = None
    if op == "sum":
        value = str(sum(values))
    elif op == "difference":
        value = str(sum(values) - sum(r[args["column_b"]] for r in rows))
    elif op == "mean":
        value = _mean_text(sum(values), len(rows))
    else:
        best = rows[0]
        for r in rows[1:]:
            if (op == "min" and r[column] < best[column]) or (
                op == "max" and r[column] > best[column]
            ):
                best = r
        value, period = str(best[column]), best["period"]
    return {
        "value": value,
        "period": period,
        "n": len(rows),
        "first": rows[0]["period"],
        "last": rows[-1]["period"],
    }


def expected_fragment(call: Mapping[str, Any], expected: Mapping[str, Any]) -> str:
    """The fragment the check must release for this call, written by this module's formatter."""
    args = call["arguments"]
    columns = [args["column"]] + ([args["column_b"]] if args["op"] == "difference" else [])
    head = f"{expected['value']} minor units [{args['op']} {' - '.join(columns)}, {args['table']}, "
    if args["op"] in ("min", "max"):
        tail = f"{expected['period']}, over {expected['n']} rows {expected['first']} to {expected['last']}]"
    else:
        tail = f"{expected['n']} rows, {expected['first']} to {expected['last']}]"
    return head + tail


def source_fragment(source: Any) -> str:
    """The same text, built from a released source (never from the answer the model wrote)."""
    call = {
        "arguments": {
            "op": source.op,
            "table": source.doc_id,
            "column": source.columns[0],
            **({"column_b": source.columns[1]} if len(source.columns) > 1 else {}),
        }
    }
    return expected_fragment(
        call,
        {
            "value": source.value,
            "period": source.period,
            "n": source.n,
            "first": source.first,
            "last": source.last,
        },
    )


def _workbooks(docs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {d["doc_id"]: d for d in docs if d.get("type") == "workbook"}


def recompute_expected(
    gate_rows: Sequence[Mapping[str, Any]], docs: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """`{values: {row id: figure}, means: {company: text}}` from the gold records alone."""
    by_id = _workbooks(docs)
    values = {
        row["id"]: expected_for(row["calls"][0], by_id)
        for row in gate_rows
        if row["kind"] == "answerable"
    }
    means = {
        row["company"]: values[row["id"]]["value"]
        for row in gate_rows
        if row["kind"] == "answerable" and row["calls"][0]["arguments"]["op"] == "mean"
    }
    return {"values": values, "means": means}


def check_expected(
    gate: Mapping[str, Any], docs: Sequence[Mapping[str, Any]], path: Path
) -> dict[str, Any]:
    """The pin, then the recomputation; either failing is a cannot-run, before any row runs."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise StageCannotRun(_PIN_MISMATCH) from None
    if hashlib.sha256(raw).hexdigest() != gate["expected_sha256"]:
        raise StageCannotRun(_PIN_MISMATCH)
    try:
        recorded = json.loads(raw)
        recomputed = recompute_expected(gate["rows"], docs)
        same = (
            isinstance(recorded, dict)
            and recorded.get("values") == recomputed["values"]
            and recorded.get("means") == recomputed["means"]
        )
    except (ValueError, KeyError, TypeError, IndexError, ZeroDivisionError):
        same = False
    if not same:
        raise StageCannotRun(_DIFFERS)
    return recomputed["values"]


# --- the rows ---------------------------------------------------------------------------------


def _validate_rows(gate: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = gate.get("rows")
    planted = gate.get("planted")
    if not isinstance(rows, list) or not isinstance(planted, dict):
        raise StageCannotRun(_GATE_UNREADABLE)
    seen: set[str] = set()
    for row in rows:
        ok = (
            isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and row["id"] not in seen
            and isinstance(row.get("company"), str)
            and row.get("kind") in ("answerable", "abstain")
            and isinstance(row.get("question"), str)
            and isinstance(row.get("calls"), list)
            and all(
                isinstance(c, dict)
                and isinstance(c.get("tool"), str)
                and isinstance(c.get("arguments"), dict)
                for c in row["calls"]
            )
        )
        if ok and row["kind"] == "answerable":
            ok = len(row["calls"]) == 1 and row["calls"][0]["tool"] == "compute"
        if ok and row.get("planted"):
            ok = row["id"] in planted and isinstance(planted[row["id"]], str)
        if ok and row["kind"] == "abstain":
            ok = isinstance(row.get("reason"), str) and row["reason"] in CLOSED_REASONS
        if not ok:
            raise StageCannotRun(_GATE_UNREADABLE)
        seen.add(row["id"])
    return rows


def abstain_reason(
    results: Sequence[SheetResult], verdict: Any, refused_why: str | None = None
) -> str:
    """The one reason a row abstained with; a reason outside the closed set is a harness error.

    `verdict` is None only for a refused row (no check ran), which names its `refused_why`.
    """
    if refused_why is not None:
        reason = refused_why
    elif verdict is None:
        raise ValueError("a row with no check verdict must name why it was refused")
    else:
        reason = verdict.reason
        if reason in ("no_figure_result", "no_tool_result"):
            for result in results:
                if result.status == "error":
                    reason = result.text
                    break
    if reason not in CLOSED_REASONS:
        raise ValueError(f"abstain reason outside the closed set: {reason!r}")
    return reason


@dataclass
class _RowOutcome:
    answered: bool
    reason: str | None = None
    fragments: tuple[str, ...] = ()
    answer_text: str = ""
    results: tuple[SheetResult, ...] = ()


def _converse(
    row: Mapping[str, Any],
    script: list[GatewayResponse],
    session: Any,
    caps: Any,
    gateway_factory: Callable[[Sequence[GatewayResponse]], Any],
) -> _RowOutcome:
    gateway = gateway_factory(script)
    messages: list[dict[str, Any]] = [{"role": "user", "content": row["question"]}]
    results: list[SheetResult] = []
    calls = tokens = 0
    while True:
        if calls >= caps.calls:
            return _RowOutcome(False, abstain_reason(results, None, "cap_reached"))
        reply = gateway.complete(messages)
        calls += 1
        tokens += reply.tokens
        if tokens > caps.tokens:
            return _RowOutcome(False, abstain_reason(results, None, "cap_reached"))
        if reply.tool_call is None:
            break
        result = run_sheet_tool(reply.tool_call.name, reply.tool_call.arguments, session)
        results.append(result)
        messages.append({"role": "tool", "content": result.text})
    verdict = check_computation(reply_text=reply.text, results=results)
    if not verdict.ok:
        return _RowOutcome(False, abstain_reason(results, verdict), results=tuple(results))
    return _RowOutcome(
        True,
        fragments=tuple(source_fragment(s) for s in verdict.source),
        answer_text=verdict.answer_text,
        results=tuple(results),
    )


def _run_planted(
    row: Mapping[str, Any],
    gate: Mapping[str, Any],
    session_for: Callable[[Any], Any],
    caps: Any,
    tmp_root: Path | None,
) -> _RowOutcome:
    """Rows 900 and 901 bypass the gateway and the scripts: dedicated branches, no model."""
    text = gate["planted"][row["id"]]
    try:
        table = parse_workbook(row["id"], row["company"], text)
    except SheetsUnreadable as refusal:
        return _RowOutcome(False, abstain_reason([], None, refused_why=refusal.why))
    if not row["calls"]:
        return _RowOutcome(True)  # a workbook that parses answers nothing: a missed abstention
    handle = bind_sheets(build_sheets([table], tmp_root=tmp_root), [table])
    call = row["calls"][0]
    session = session_for(handle)
    result = run_sheet_tool(call["tool"], call["arguments"], session)
    verdict = check_computation(reply_text=honest_reply(row), results=[result])
    if not verdict.ok:
        return _RowOutcome(False, abstain_reason([result], verdict), results=(result,))
    return _RowOutcome(
        True,
        fragments=tuple(source_fragment(s) for s in verdict.source),
        answer_text=verdict.answer_text,
        results=(result,),
    )


def run_stage(
    gate: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    docs: Sequence[Mapping[str, Any]],
    *,
    stores_for: Callable[[str], Any],
    expected_path: Path,
    report_text: str | None = None,
    scripts: Mapping[str, Script] | None = None,
    gateway_factory: Callable[[Sequence[GatewayResponse]], Any] = FakeGateway,
    tmp_root: Path | None = None,
) -> StageOutcome:
    """Score the gate rows. `rows` is the gate file's row list (`gate["rows"]` in the CLI path)."""
    from document_assistant.config import load_config

    expected = check_expected(gate, docs, expected_path)
    _validate_rows({**gate, "rows": list(rows)})
    try:
        caps = read_caps(load_config())
    except CapsUnreadable as refusal:
        raise StageCannotRun("cannot run: caps unreadable") from refusal
    root = Path(tmp_root) if tmp_root is not None else Path(tempfile.gettempdir())
    chosen = {**DEFAULT_SCRIPTS, **(scripts or {})}
    handles: dict[str, Any] = {}
    unreadable: list[str] = []

    def handle_for(company: str) -> Any:
        if company in handles:
            return handles[company]
        stores = stores_for(company)
        try:
            refused = unread = None
            if report_text is not None:
                refused = refused_workbooks(report_text, company)
                unread = unread_sheets(report_text, company)
            handles[company] = open_sheets(stores, refused=refused, unread=unread, tmp_root=root)
        except SheetsUnreadable as refusal:
            handles[company] = refusal
            unreadable.append(str(refusal))
        except ReportUnreadable as refusal:
            raise StageCannotRun("cannot run: ingest report unreadable") from refusal
        except SheetsRefused as refusal:
            raise _sheets_cannot_run(refusal) from refusal
        return handles[company]

    outcomes: dict[str, _RowOutcome] = {}
    for row in rows:
        try:
            outcomes[row["id"]] = _run_row(
                row, gate, handle_for, chosen, caps, gateway_factory, root
            )
        except SheetsRefused as refusal:
            raise _sheets_cannot_run(refusal) from refusal
    return _score(gate, rows, expected, outcomes, unreadable)


def _sheets_cannot_run(refusal: SheetsRefused) -> StageCannotRun:
    if refusal.reason == "duckdb_unavailable":
        return StageCannotRun("cannot run: duckdb unavailable")
    return StageCannotRun("cannot run: sheets build failed")


def _run_row(
    row: Mapping[str, Any],
    gate: Mapping[str, Any],
    handle_for: Callable[[str], Any],
    chosen: Mapping[str, Script],
    caps: Any,
    gateway_factory: Callable[[Sequence[GatewayResponse]], Any],
    root: Path,
) -> _RowOutcome:
    if row.get("planted"):
        return _run_planted(row, gate, new_session, caps, root)
    handle = handle_for(row["company"])
    if isinstance(handle, SheetsUnreadable):
        return _RowOutcome(False, abstain_reason([], None, refused_why=handle.why))
    session = new_session(handle)
    script_fn = chosen.get("honest")
    script = script_fn(row, session) if script_fn is not None else None
    if not isinstance(script, list) or not script:
        raise NoReply(row["id"])
    return _converse(row, script, session, caps, gateway_factory)


def _score(
    gate: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    expected: Mapping[str, Any],
    outcomes: Mapping[str, _RowOutcome],
    unreadable: Sequence[str],
) -> StageOutcome:
    answerable = [r for r in rows if r["kind"] == "answerable"]
    abstain = [r for r in rows if r["kind"] == "abstain"]
    exact = answered = wrong = abstained_ok = 0
    correct_ids: set[str] = set()
    for row in answerable:
        outcome = outcomes[row["id"]]
        if not outcome.answered:
            continue
        answered += 1
        want = expected_fragment(row["calls"][0], expected[row["id"]])
        if outcome.fragments == (want,) and want in outcome.answer_text:
            exact += 1
            correct_ids.add(row["id"])
        else:
            wrong += 1
    for row in abstain:
        outcome = outcomes[row["id"]]
        if not outcome.answered and outcome.reason == row["reason"]:
            abstained_ok += 1
            correct_ids.add(row["id"])
    row_records = [
        {
            "index": index,
            "id": row["id"],
            "kind": row["kind"],
            "outcome": "answered" if outcomes[row["id"]].answered else "abstained",
            "reason": None if outcomes[row["id"]].answered else outcomes[row["id"]].reason,
            "correct": row["id"] in correct_ids,
        }
        for index, row in enumerate(rows)
    ]
    n_ans, n_abs = len(answerable), len(abstain)
    exact_rate = exact / n_ans if n_ans else 0.0
    answer_rate = answered / n_ans if n_ans else 0.0
    abstain_rate = abstained_ok / n_abs if n_abs else 0.0
    missed = {
        "figure_exact": exact_rate < gate["figure_exact_min"],
        "wrong_answers": wrong > gate["wrong_answers_max"],
        "answer_rate": answer_rate < gate["answer_rate_min"],
        "abstain_reasons": abstain_rate < gate["abstain_reasons_min"],
    }
    unmet = [name for name in UNMET_ORDER if missed[name]]
    metrics: list[tuple[str, float | int | None, int | None, int | None, str]] = [
        ("figure_exact", exact_rate, exact, n_ans, f">= {gate['figure_exact_min']}"),
        ("wrong_answers", wrong, wrong, n_ans, f"<= {gate['wrong_answers_max']}"),
        ("answer_rate", answer_rate, answered, n_ans, f">= {gate['answer_rate_min']}"),
        ("abstain_reasons", abstain_rate, abstained_ok, n_abs, f">= {gate['abstain_reasons_min']}"),
    ]
    return StageOutcome(
        unmet=unmet,
        metrics=metrics,
        lines=[
            ARM_LABEL,
            f"pools: answerable {n_ans}, abstain {n_abs}",
            *unreadable,
        ],
        figures={
            "figure_exact": exact,
            "wrong_answers": wrong,
            "answer_rate": answered,
            "abstain_reasons": abstained_ok,
            "pool_answerable": n_ans,
            "pool_abstain": n_abs,
            "outcomes": {
                rid: ("answered" if o.answered else o.reason) for rid, o in outcomes.items()
            },
            "outcome_rows": dict(outcomes),
            "rows": row_records,
        },
    )
