"""The per-arm table: every record, one row each, with the ledger footer (reads local files only).

    uv run python -m tools.benchmark.table [--records-dir <d>] [--state-dir <d>]

Every cell is a number or the reason constant's value, never blank or 0 for a value that could
not be computed. An invalid record is listed by id and reason, not dropped. A `run_eval`
record is not a build: it has no row, never raises n, and is counted on its own line. The
footer says what the figures are not: n = 1 per cell, tripwire-only isolation, review runs
outside the ledger, the pricing limits, and ledger totals that are "counted", not "spent".
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from tools.benchmark import reasons
from tools.benchmark.build import (
    ABORTS,
    APPROVAL,
    COST_COMPUTED_LINE,
    LEDGER,
    PRICING_LIMITS_LINE,
    REVIEW_LINE,
    LedgerDamaged,
    Refusal,
    fmt_usd,
    is_accepted,
    load_ledger,
    resolve_state_dir,
)
from tools.benchmark.record import (
    DEFAULT_OUT_DIR,
    ISOLATION,
    KIND_BUILD,
    SCHEMA_SOURCED,
    validate_record,
)

LEDGER_NOT_FOUND = "LEDGER_NOT_FOUND"
LEDGER_UNREADABLE = "LEDGER_UNREADABLE"
ABORTS_NOT_FOUND = "ABORTS_NOT_FOUND"
ABORTS_UNREADABLE = "ABORTS_UNREADABLE"
NO_APPROVAL = "NO_APPROVAL"
STATE_UNRESOLVABLE = "STATE_UNRESOLVABLE"  # footer label only, not a record reason

N1_LINE = "n = 1 per cell: direction, not a rate"
NOT_ACCEPTED = "not accepted"
UNMEASURED = "unmeasured"
NO_CAUGHT_MARK = "reviewer may have read nothing"
RECOVER_HINT = "stop and ask Ramsey, who runs `build recover` at a terminal"
REPAIR_HINT = "Ramsey runs `build repair` at a terminal; it drops only an unterminated final line"

HEADER = (
    "build id | human turns to accept | acceptance | calls | tokens (in/out/cache-write/"
    "cache-read) | cost | wall seconds | seeded defects caught | window"
)


def _cell(record: dict[str, Any], name: str) -> str:
    """A metric's number, or its reason constant; never blank."""
    metrics = record.get("metrics", {})
    if name in metrics:
        return str(metrics[name])
    return str(record.get("not_applicable", {}).get(name, "MISSING_FROM_RECORD"))


def _cost_cell(record: dict[str, Any]) -> str:
    metrics = record.get("metrics", {})
    if "cost_micro_usd" in metrics:
        return fmt_usd(metrics["cost_micro_usd"])
    na = record.get("not_applicable", {})
    if "cost_micro_usd" in na:
        models = record.get("unpriced_models") or []
        return f"{na['cost_micro_usd']}" + (f" ({', '.join(models)})" if models else "")
    return "NOT_PRICED_BY_SCHEMA"  # a /1 or /2 record has no cost field


SOURCE_NOT_RECORDED = "(source not recorded)"


def is_unmeasured(record: dict[str, Any]) -> bool:
    """True when the record's cost is a reason (zero sessions, unreadable window, unpriced model).

    Such a record never reads or counts as accepted: its window did not measure the build, so
    an acceptance stored beside it cannot be tied to what was measured.
    """
    return "cost_micro_usd" in record.get("not_applicable", {})


def _acceptance_cell(record: dict[str, Any]) -> str:
    """Counted by the one helper `is_accepted`; a reason or `not accepted`, never bare.

    A scored harness acceptance from before schema /5 carries `(source not recorded)`: nothing says
    which harness source scored it, so it must not read as provenance-checked.
    """
    if is_unmeasured(record):
        reason = record["not_applicable"]["cost_micro_usd"]
        return f"{UNMEASURED} ({reason})"
    cell = _acceptance_cell_bare(record)
    acceptance = record.get("acceptance")
    scored = isinstance(acceptance, dict) and "reason" not in acceptance
    if scored and record.get("accepted_by") == "harness" and record.get("schema") != SCHEMA_SOURCED:
        return f"{cell} {SOURCE_NOT_RECORDED}"
    return cell


def _acceptance_cell_bare(record: dict[str, Any]) -> str:
    if is_accepted(record):
        return "accepted"
    acceptance = record.get("acceptance")
    if isinstance(acceptance, dict):
        if "reason" in acceptance:
            return str(acceptance["reason"])
        if acceptance.get("canary") == "tripped":
            return f"{NOT_ACCEPTED} (canary tripped)"
    by = record.get("accepted_by")
    if by == "operator-flag":
        return f"{NOT_ACCEPTED} (operator-flag: marked, excluded from any comparison)"
    if by == "untrusted":
        return f"{NOT_ACCEPTED} (untrusted source: dirty tree)"
    if by == "none":
        return f"{NOT_ACCEPTED} (none)"
    return NOT_ACCEPTED


def _caught_cell(record: dict[str, Any]) -> str:
    seeded = record.get("seeded_defects")
    if not isinstance(seeded, dict):
        return reasons.SEEDED_DEFECTS_NOT_RUN
    if "reason" in seeded:
        return str(seeded["reason"])
    caught, n = seeded.get("caught"), seeded.get("n")
    if caught == 0:
        return f"0 ({NO_CAUGHT_MARK}) of {n}"
    return f"{caught} of {n}"


def _window_cell(record: dict[str, Any]) -> str:
    window = record.get("window", {})
    return (
        f"lines_skipped={window.get('lines_skipped')} "
        f"records_without_cwd={window.get('records_without_cwd')}"
    )


def _row(record: dict[str, Any]) -> str:
    tokens = "/".join(
        _cell(record, n)
        for n in ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")
    )
    return " | ".join(
        [
            str(record["build_id"]),
            _cell(record, "human_turns_to_accept"),
            _acceptance_cell(record),
            _cell(record, "calls"),
            tokens,
            _cost_cell(record),
            _cell(record, "wall_seconds"),
            _caught_cell(record),
            _window_cell(record),
        ]
    )


def load_records(
    records_dir: Path,
) -> tuple[list[dict[str, Any]], list[tuple[str, str]], bool]:
    """`(valid records, [(id, reason)] for invalid ones, directory_exists)`."""
    if not records_dir.is_dir():
        return [], [], False
    good: list[dict[str, Any]] = []
    bad: list[tuple[str, str]] = []
    for path in sorted(records_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bad.append((path.stem, "not readable as JSON"))
            continue
        ident = record.get("build_id") if isinstance(record, dict) else None
        ident = ident if isinstance(ident, str) and ident else path.stem
        try:
            validate_record(record)
        except ValueError as exc:
            bad.append((ident, str(exc)))
            continue
        good.append(record)
    return good, bad, True


def _group(record: dict[str, Any]) -> tuple[str, str]:
    return str(record.get("task", "(no task)")), str(record.get("arm", "(no arm)"))


def _is_build(record: dict[str, Any]) -> bool:
    return record.get("kind", KIND_BUILD) == KIND_BUILD


def render_records(records: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        if not _is_build(record):
            continue
        groups.setdefault(_group(record), []).append(record)
    out.append(HEADER)
    for (task, arm), rows in sorted(groups.items()):
        counted = sum(1 for r in rows if r.get("accepted_by") not in ("operator-flag", "untrusted"))
        accepted = sum(1 for r in rows if is_accepted(r) and not is_unmeasured(r))
        unmeasured = sum(1 for r in rows if is_unmeasured(r))
        out.append(
            f"-- task {task}, arm {arm}, n = {counted}, accepted = {accepted}, "
            f"{UNMEASURED} = {unmeasured}"
        )
        for record in sorted(rows, key=lambda r: str(r["build_id"])):
            suffix = (
                " [operator-flag: excluded]" if record.get("accepted_by") == "operator-flag" else ""
            )
            out.append(_row(record) + suffix)
    return out


# ---- the footer -----------------------------------------------------------------------------


def _aborts_line(state: Path) -> str:
    path = state / ABORTS
    if not path.exists():
        return f"aborts: {ABORTS_NOT_FOUND}"
    try:
        count = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                if not isinstance(json.loads(line), dict):
                    raise ValueError("not an object")
                count += 1
    except (OSError, ValueError):
        return f"aborts: {ABORTS_UNREADABLE}"
    return f"aborts: {count}"


def _ledger_lines(state: Path) -> list[str]:
    """The ledger footer lines, or one line naming the reason the figures are missing."""
    approval, ledger_file = state / APPROVAL, state / LEDGER
    if not approval.exists() and not ledger_file.exists():
        return [f"ledger: {NO_APPROVAL}"]
    if approval.exists() and not ledger_file.exists():
        return [f"ledger: {LEDGER_NOT_FOUND}"]
    try:
        ledger = load_ledger(state)
    except LedgerDamaged as exc:
        hint = f" ({REPAIR_HINT})" if exc.torn else f" ({RECOVER_HINT})"
        return [f"ledger: {LEDGER_UNREADABLE}{hint}"]
    eff = ledger.effective()
    amends = sum(1 for ln in ledger.lines if ln["type"] == "amend")
    lines = [
        f"ledger: counted {fmt_usd(ledger.spent())} of {fmt_usd(eff['ceiling_micro_usd'])}, "
        f"amended {amends} times; per-build cap {fmt_usd(ledger.approval['cap_micro_usd'])}; "
        "'counted' is a ledger figure, not a bill (not 'spent')"
    ]
    recovered = ledger.recovered()
    if recovered is not None:
        lines.append(
            f"recovered: {fmt_usd(recovered['micro_usd'])} of the counted amount was set when a "
            f"damaged ledger was recovered, not measured; {len(recovered['ids'])} builds found, "
            f"{recovered['unread_lines']} ledger lines and {len(recovered['unread_sources'])} "
            "other places unread"
        )
    unknown = [
        build_id
        for build_id in ledger.build_ids()
        if (s := ledger.latest_settle(build_id)) is not None
        and s["basis"] in ("unmeasured", "operator-stated")
    ]
    listed = ", ".join(unknown) if unknown else "0"
    lines.append(f"actual unknown for {len(unknown)} builds: {listed}")
    last = ledger.last_reserve()
    lines.append(
        "windows close at the next build start; last build "
        f"{last['id'] if last else 'none'} open-ended since its end unless remeasured"
    )
    return lines


def render_footer(records: list[dict[str, Any]], state: Path | None, state_note: str) -> list[str]:
    out = [
        N1_LINE,
        f"isolation: {ISOLATION}",
        REVIEW_LINE,
        PRICING_LIMITS_LINE,
        COST_COMPUTED_LINE,
    ]
    if state is None:
        out.append(f"aborts: {STATE_UNRESOLVABLE}")
        out.append(f"ledger: {STATE_UNRESOLVABLE} ({state_note})")
    else:
        out.append(_aborts_line(state))
        ledger_lines = _ledger_lines(state)
        out.extend(ledger_lines)
    flagged = sum(1 for r in records if r.get("accepted_by") == "operator-flag")
    out.append(f"operator-flag records: {flagged} (marked, excluded from any comparison)")
    return out


def run(records_dir: str | None, state_arg: str | None) -> int:
    folder = Path(records_dir) if records_dir else DEFAULT_OUT_DIR
    records, invalid, exists = load_records(folder)
    problems = bool(invalid)
    run_evals = sum(1 for r in records if not _is_build(r))
    if len(records) > run_evals:
        for line in render_records(records):
            print(line)
    elif not invalid:
        problems = True
        suffix = "" if exists else " (the directory does not exist)"
        print(f"0 {'build ' if run_evals else ''}records in {folder.name}{suffix}")
    if run_evals:
        print(f"run_eval records: {run_evals} (not builds, not in this table)")
    for ident, why in invalid:
        print(f"invalid record {ident}: {why}")
    state: Path | None
    note = ""
    try:
        state = resolve_state_dir(state_arg)
    except Refusal as exc:
        state, note, problems = None, str(exc), True
    footer = render_footer(records, state, note)
    for line in footer:
        print(line)
    if any(
        name in line
        for line in footer
        for name in (
            LEDGER_NOT_FOUND,
            LEDGER_UNREADABLE,
            ABORTS_NOT_FOUND,
            ABORTS_UNREADABLE,
            NO_APPROVAL,
        )
    ):
        problems = True
    return 1 if problems else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.benchmark.table", description="The per-arm benchmark table."
    )
    parser.add_argument("--records-dir", default=None)
    parser.add_argument("--state-dir", default=None, help="tests only; else GALACTUS_BENCH_STATE")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return run(args.records_dir, args.state_dir)


if __name__ == "__main__":
    sys.exit(main())
