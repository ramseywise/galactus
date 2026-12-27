"""The loop ledger: a repeated failure, the change a human approved for it, and what came next.

    uv run python -m tools.benchmark.loop check  [--records-dir D] [--ledger L]
    uv run python -m tools.benchmark.loop report [--records-dir D] [--ledger L]
    uv run python -m tools.benchmark.loop append <task> <arm> <failure_id> \
        [--change-ref R --change-kind skill|spec|template --approved-by NAME]

A failure is the triple (task, arm, failure_id). `loop.jsonl` is append-only: one JSON row per
`append`, never edited by code. The latest row per failure is the only row any condition reads.
Everything in a row except `change_ref`, `change_kind` and `approved_by` is computed here from
the records, by `append` when it writes and again by `check`. Nothing edits a skill, a spec or
the template, and no model is called. `build.py`'s own `ledger.jsonl` is a different file.

Exit codes: 0 every row passes and every record was read; 1 a condition is violated; 2 a
refusal (something could not be read or computed, which is never a pass).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.benchmark import reasons
from tools.benchmark.build import is_accepted
from tools.benchmark.record import DEFAULT_OUT_DIR, HEADLINE, KIND_RUN_EVAL
from tools.benchmark.table import load_records

DEFAULT_LEDGER = Path(__file__).resolve().parent / "loop.jsonl"

ROW_KEYS = (
    "task",
    "arm",
    "failure_id",
    "first_seen_record",
    "count",
    "change_ref",
    "change_kind",
    "approved_by",
    "changed_at",
    "base_record",
    "next_record",
    "delta",
    "second_record",
    "second_delta",
    "verdict",
)
CHANGE_KINDS = ("skill", "spec", "template")
VERDICTS = ("confirmed", "trending", "inconclusive", "failed")
REPEAT_LIMIT = 3
REPORT_LIMIT = 2
# Stored values that `check` recomputes and compares (changed_at has its own time checks).
_COMPUTED = (
    "first_seen_record",
    "count",
    "base_record",
    "next_record",
    "delta",
    "second_record",
    "second_delta",
    "verdict",
)

# Violated conditions (exit 1).
REPEAT_NO_CHANGE = "REPEAT_NO_CHANGE"
CHANGE_DROPPED = "CHANGE_DROPPED"
CHANGE_NO_APPROVER = "CHANGE_NO_APPROVER"
CHANGE_NO_LATER_RECORD = "CHANGE_NO_LATER_RECORD"
VALUE_MISMATCH = "VALUE_MISMATCH"
# Refusals (exit 2).
RECORDS_NOT_FOUND = "RECORDS_NOT_FOUND"
RECORDS_EMPTY = "RECORDS_EMPTY"
RECORD_UNREADABLE = "RECORD_UNREADABLE"
RECORD_MISSING = "RECORD_MISSING"
LEDGER_UNREADABLE = "LEDGER_UNREADABLE"
FAILURE_UNIDENTIFIED = "FAILURE_UNIDENTIFIED"
SEED_NOT_MEASURABLE = "SEED_NOT_MEASURABLE"
FAILURE_NOT_FOUND = "FAILURE_NOT_FOUND"
APPEND_ARGS = "APPEND_ARGS"
CHANGED_AT_INVALID = "CHANGED_AT_INVALID"

_FAILURE_ID = re.compile(r"^(?:test:[0-9a-f]{6}|seed:[0-9a-f]{6}|reason:[A-Z][A-Z0-9_]*)$")

# Row field types, from what `append` writes: (type name, may be null).
_STR, _INT = "a string", "an integer"
_ROW_TYPES: dict[str, tuple[str, bool]] = {
    "task": (_STR, False),
    "arm": (_STR, False),
    "failure_id": (_STR, False),
    "first_seen_record": (_STR, True),
    "count": (_INT, False),
    "change_ref": (_STR, True),
    "change_kind": (_STR, True),
    "approved_by": (_STR, True),
    "changed_at": (_STR, True),
    "base_record": (_STR, True),
    "next_record": (_STR, True),
    "delta": (_INT, True),
    "second_record": (_STR, True),
    "second_delta": (_INT, True),
    "verdict": (_STR, False),
}

Refusal = tuple[str, str]
Key = tuple[str, str, str]


def _now() -> datetime:
    return datetime.now(UTC)


def _ts(text: Any) -> datetime:
    """Parse an ISO timestamp to an aware UTC datetime; raise ValueError otherwise."""
    if not isinstance(text, str):
        raise ValueError("timestamp is not a string")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("timestamp has no UTC offset")
    return parsed.astimezone(UTC)


def _name(key: Key) -> str:
    return f"{key[0]}/{key[1]}/{key[2]}"


# ---- reading records --------------------------------------------------------------------------


def is_keyed(record: dict[str, Any]) -> bool:
    """A comparable build record: kind `build` (the default) with both `task` and `arm`."""
    return record.get("kind", "build") == "build" and "task" in record and "arm" in record


def failure_ids(record: dict[str, Any]) -> tuple[list[str], bool]:
    """`(ids this record holds, unidentified)`.

    `reason:<CODE>` comes from a reason-only acceptance, or `ACCEPTANCE_NOT_RUN` when no
    acceptance ran. Never from the headline: every scored non-accepted build has the same one.
    An operator-flag record gives no id of any kind, nor does an untrusted one (a score on a
    dirty harness tree is not evidence about the build).
    """
    if record.get("accepted_by") in ("operator-flag", "untrusted"):
        return [], False
    ids: list[str] = []
    missed: list[str] = []
    unidentified = False
    seeded = record.get("seeded_defects")
    if isinstance(seeded, dict) and "reason" not in seeded:
        missed = list(seeded["missed_ids"])
    acceptance = record.get("acceptance")
    if acceptance is None:
        if record.get("accepted_by") == "none":
            ids.append(f"reason:{reasons.ACCEPTANCE_NOT_RUN}")
    elif "reason" in acceptance:
        ids.append(f"reason:{acceptance['reason']}")
    else:
        ids.extend(acceptance["failed_ids"])
        if acceptance["passed"] is False and not acceptance["failed_ids"] and not missed:
            unidentified = True
    return ids + missed, unidentified


class Loaded:
    def __init__(self) -> None:
        self.builds: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.by_id: dict[str, dict[str, Any]] = {}
        self.not_keyed = 0
        self.rows: list[dict[str, Any]] = []
        self.ids: dict[str, list[str]] = {}

    def holds(self, record: dict[str, Any], failure_id: str) -> bool:
        return failure_id in self.ids[record["build_id"]]

    def latest(self) -> dict[Key, dict[str, Any]]:
        out: dict[Key, dict[str, Any]] = {}
        for row in self.rows:
            out[(row["task"], row["arm"], row["failure_id"])] = row
        return out

    def keys_with_records(self) -> dict[Key, list[dict[str, Any]]]:
        """Each failure triple the records hold, with the builds that hold it, in time order."""
        out: dict[Key, list[dict[str, Any]]] = {}
        for (task, arm), builds in sorted(self.builds.items()):
            for build in builds:
                for fid in dict.fromkeys(self.ids[build["build_id"]]):
                    out.setdefault((task, arm, fid), []).append(build)
        return out


def _fits(value: Any, want: str) -> bool:
    if want == _STR:
        return isinstance(value, str)
    return isinstance(value, int) and not isinstance(value, bool)


def _wrong_type(row: dict[str, Any]) -> str | None:
    """The first row field whose value has the wrong type, as a message; None when all fit."""
    for name, (want, nullable) in _ROW_TYPES.items():
        value = row[name]
        if (value is None and nullable) or (value is not None and _fits(value, want)):
            continue
        return f"field {name!r} must be {want}{' or null' if nullable else ''}"
    return None


def _read_ledger(path: Path) -> tuple[list[dict[str, Any]], list[Refusal]]:
    if not path.exists():
        return [], []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [], [(LEDGER_UNREADABLE, f"{path}: {exc}")]
    rows: list[dict[str, Any]] = []
    bad: list[Refusal] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            bad.append((LEDGER_UNREADABLE, f"line {number} is not valid JSON"))
            continue
        if not isinstance(row, dict) or set(row) != set(ROW_KEYS):
            missing = sorted(set(ROW_KEYS) - set(row)) if isinstance(row, dict) else ["(row)"]
            bad.append((LEDGER_UNREADABLE, f"line {number} lacks or adds row keys: {missing}"))
            continue
        wrong = _wrong_type(row)
        if wrong:
            bad.append((LEDGER_UNREADABLE, f"line {number}: {wrong}"))
            continue
        if row["change_kind"] not in (*CHANGE_KINDS, None):
            bad.append((LEDGER_UNREADABLE, f"line {number} has an unknown change_kind"))
            continue
        rows.append(row)
    if text and not text.endswith("\n") and not bad:
        bad.append((LEDGER_UNREADABLE, "the last line has no newline (a torn append)"))
    if bad:
        bad.append(
            (
                LEDGER_UNREADABLE,
                "repair: delete or fix the named line in the ledger, review the git diff, rerun",
            )
        )
        return [], bad
    return rows, []


def load_all(records_dir: Path, ledger: Path) -> tuple[Loaded, list[Refusal]]:
    """Read records and ledger. Any refusal means nothing computed from this is to be trusted."""
    data = Loaded()
    refusals: list[Refusal] = []
    good, bad, exists = load_records(records_dir)
    if not exists:
        refusals.append((RECORDS_NOT_FOUND, f"{records_dir} does not exist"))
    elif not good and not bad:
        refusals.append((RECORDS_EMPTY, f"{records_dir} holds no record file"))
    for ident, why in bad:
        refusals.append((RECORD_UNREADABLE, f"{ident}: {why}"))
    for record in good:
        if record.get("kind") == KIND_RUN_EVAL:
            continue  # a run's own eval is not a build, keyed or not
        data.by_id[record["build_id"]] = record
        if not is_keyed(record):
            data.not_keyed += 1
            continue
        try:
            _ts(record["since"]), _ts(record["until"])
        except ValueError:
            refusals.append(
                (RECORD_UNREADABLE, f"{record['build_id']}: since or until is not an ISO UTC time")
            )
            continue
        ids, unidentified = failure_ids(record)
        if unidentified:
            refusals.append(
                (FAILURE_UNIDENTIFIED, f"{record['build_id']}: passed is false with no failed id")
            )
        data.ids[record["build_id"]] = ids
        data.builds.setdefault((record["task"], record["arm"]), []).append(record)
    for builds in data.builds.values():
        builds.sort(key=lambda b: (_ts(b["until"]), b["build_id"]))
    data.rows, row_refusals = _read_ledger(ledger)
    refusals.extend(row_refusals)
    return data, refusals


# ---- computing a row --------------------------------------------------------------------------


def _conclusive(data: Loaded, build: dict[str, Any], fid: str) -> bool:
    if data.holds(build, fid):
        return True
    if not is_accepted(build):
        return False
    if fid.startswith("seed:"):
        seeded = build.get("seeded_defects")
        return isinstance(seeded, dict) and "reason" not in seeded
    return True


def _turns(build: dict[str, Any]) -> int | None:
    value = build["metrics"].get(HEADLINE)
    return value if isinstance(value, int) else None


def _delta(later: dict[str, Any] | None, base: dict[str, Any] | None) -> int | None:
    if later is None or base is None or not is_accepted(later) or not is_accepted(base):
        return None
    a, b = _turns(later), _turns(base)
    return None if a is None or b is None else a - b


def compute(data: Loaded, key: Key, changed_at: datetime | None) -> tuple[dict[str, Any], int]:
    """The computed row values for a failure, and how many builds were passed over."""
    task, arm, fid = key
    builds = data.builds.get((task, arm), [])
    holding = [b for b in builds if data.holds(b, fid)]
    base: dict[str, Any] | None = None
    later: list[dict[str, Any]] = []
    passed_over = 0
    if changed_at is not None:
        before = [b for b in builds if is_accepted(b) and _ts(b["until"]) < changed_at]
        base = before[-1] if before else None
        for build in builds:
            if _ts(build["since"]) > changed_at:
                if _conclusive(data, build, fid):
                    later.append(build)
                else:
                    passed_over += 1
            elif _ts(build["until"]) > changed_at:
                passed_over += 1  # began before the change and ended after it
    nxt = later[0] if later else None
    second = later[1] if len(later) > 1 else None
    delta = _delta(nxt, base)
    second_delta = _delta(second, base)
    if nxt is None:
        verdict = "inconclusive"
    elif data.holds(nxt, fid) or (second is not None and data.holds(second, fid)):
        verdict = "failed"
    elif second is None:  # noqa: SIM114 (V3 and V4 stay separate rows, as in the plan)
        verdict = "trending"
    elif delta is not None and second_delta is not None and delta > 0 and second_delta > 0:
        verdict = "trending"
    else:
        verdict = "confirmed"
    values = {
        "first_seen_record": holding[0]["build_id"] if holding else None,
        "count": len(holding),
        "base_record": base["build_id"] if base else None,
        "next_record": nxt["build_id"] if nxt else None,
        "delta": delta,
        "second_record": second["build_id"] if second else None,
        "second_delta": second_delta,
        "verdict": verdict,
    }
    return values, passed_over


# ---- check ------------------------------------------------------------------------------------


def _violations(data: Loaded) -> tuple[list[tuple[str, Key, str]], int]:
    found: list[tuple[str, Key, str]] = []
    passed_total = 0
    latest = data.latest()
    seen = data.keys_with_records()
    history: dict[Key, bool] = {}
    for row in data.rows:
        key = (row["task"], row["arm"], row["failure_id"])
        if row is not latest[key] and row["change_ref"]:
            history[key] = True
    for key in sorted(set(seen) | set(latest)):
        row = latest.get(key)
        count = len(seen.get(key, []))
        if count >= REPEAT_LIMIT and (row is None or not row["change_ref"]):
            found.append((REPEAT_NO_CHANGE, key, f"in {count} records and no change is named"))
        if row is None:
            continue
        if not row["change_ref"]:
            if history.get(key):
                found.append(
                    (CHANGE_DROPPED, key, "an earlier row named a change; the latest does not")
                )
            if row["changed_at"] is not None:
                found.append((VALUE_MISMATCH, key, "changed_at is set with no change_ref"))
            stored_at = None
        else:
            if not isinstance(row["approved_by"], str) or not row["approved_by"].strip():
                found.append((CHANGE_NO_APPROVER, key, "the change has no approver"))
            try:
                stored_at = _ts(row["changed_at"])
            except ValueError:
                found.append((VALUE_MISMATCH, key, "changed_at is missing or not an ISO UTC time"))
                continue
        values, passed = compute(data, key, stored_at)
        passed_total += passed
        if row["change_ref"] and values["next_record"] is None:
            found.append((CHANGE_NO_LATER_RECORD, key, "no conclusive build after the change yet"))
        wrong = [name for name in _COMPUTED if row[name] != values[name]]
        if wrong:
            found.append(
                (
                    VALUE_MISMATCH,
                    key,
                    f"stored {wrong} differ from the records; run "
                    f"`loop append {key[0]} {key[1]} {key[2]}` to refresh",
                )
            )
        if stored_at is not None:
            first = data.by_id.get(values["first_seen_record"] or "")
            if stored_at > _now() or (first is not None and stored_at <= _ts(first["until"])):
                found.append(
                    (
                        VALUE_MISMATCH,
                        key,
                        "changed_at is in the future or not after the first record",
                    )
                )
    return found, passed_total


def _missing_records(data: Loaded) -> list[Refusal]:
    out: list[Refusal] = []
    for key, row in sorted(data.latest().items()):
        for field in ("first_seen_record", "base_record", "next_record", "second_record"):
            ref = row[field]
            if ref is not None and ref not in data.by_id:
                out.append((RECORD_MISSING, f"{_name(key)}: {field} {ref!r} is not a valid record"))
    return out


def _refuse(refusals: list[Refusal]) -> int:
    for code, message in refusals:
        print(f"{code}: {message}", file=sys.stderr)
    return 2


def cmd_check(records_dir: Path, ledger: Path) -> int:
    data, refusals = load_all(records_dir, ledger)
    if not refusals:
        refusals = _missing_records(data)
    if refusals:
        return _refuse(refusals)
    found, passed = _violations(data)
    print(f"not keyed: {data.not_keyed}")
    print(f"passed over: {passed}")
    for code, key, message in found:
        print(f"{code}: {_name(key)}: {message}", file=sys.stderr)
    if found:
        return 1
    print(f"ok: {len(data.latest())} ledger rows checked")
    return 0


# ---- report -----------------------------------------------------------------------------------


def cmd_report(records_dir: Path, ledger: Path) -> int:
    """List repeated failures with no named change. Writes nothing."""
    data, refusals = load_all(records_dir, ledger)
    if refusals:
        return _refuse(refusals)
    latest = data.latest()
    passed = 0
    uncomputed: list[Key] = []
    for key, row in latest.items():
        if row["change_ref"]:
            try:
                passed += compute(data, key, _ts(row["changed_at"]))[1]
            except ValueError:
                uncomputed.append(key)
    lines: list[str] = []
    for key, builds in sorted(data.keys_with_records().items()):
        row = latest.get(key)
        if len(builds) < REPORT_LIMIT or (row is not None and row["change_ref"]):
            continue
        lines.append(f"{key[2]}  task={key[0]} arm={key[1]}  count={len(builds)}")
        lines.extend(f"    {b['build_id']}  until {b['until']}" for b in builds)
    print(f"candidates (seen in {REPORT_LIMIT}+ records, no change named):")
    for line in lines or ["    none"]:
        print(line)
    print(f"not keyed: {data.not_keyed}")
    print(f"passed over: {passed}")
    for key in uncomputed:
        print(f"passed over not computed for {_name(key)}: changed_at is not an ISO UTC time")
    return 0


# ---- append -----------------------------------------------------------------------------------


def cmd_append(
    records_dir: Path,
    ledger: Path,
    task: str,
    arm: str,
    failure_id: str,
    change: tuple[str, str, str] | None,
) -> int:
    data, refusals = load_all(records_dir, ledger)
    if not refusals:
        refusals = _missing_records(data)
    if not refusals and not _FAILURE_ID.match(failure_id):
        refusals.append(
            (APPEND_ARGS, "failure_id must be test:<6 hex>, seed:<6 hex> or reason:<CODE>")
        )
    if refusals:
        return _refuse(refusals)
    key = (task, arm, failure_id)
    if not any(data.holds(b, failure_id) for b in data.builds.get((task, arm), [])):
        return _refuse([(FAILURE_NOT_FOUND, f"no record holds {_name(key)}; nothing to compute")])
    prior = data.latest().get(key)
    fields: dict[str, Any] = {
        "change_ref": None,
        "change_kind": None,
        "approved_by": None,
        "changed_at": None,
    }
    if prior is not None:
        fields = {name: prior[name] for name in fields}
    if change is not None:
        ref, kind, approver = change
        if failure_id.startswith("seed:"):
            return _refuse(
                [
                    (
                        SEED_NOT_MEASURABLE,
                        "no build can run seeded defects yet; no change on a seed: id",
                    )
                ]
            )
        new = prior is None or prior["change_ref"] != ref
        fields["change_ref"], fields["change_kind"], fields["approved_by"] = ref, kind, approver
        if new:
            fields["changed_at"] = _now().isoformat(timespec="seconds")
    try:
        stored_at = _ts(fields["changed_at"]) if fields["changed_at"] else None
    except ValueError:
        return _refuse(
            [
                (
                    CHANGED_AT_INVALID,
                    f"{_name(key)}: the stored changed_at is not an ISO UTC time; "
                    "fix the ledger row by hand, nothing was written",
                )
            ]
        )
    values, _ = compute(data, key, stored_at)
    row = {
        "task": task,
        "arm": arm,
        "failure_id": failure_id,
        **{name: values[name] for name in _COMPUTED[:2]},
        **fields,
        **{name: values[name] for name in _COMPUTED[2:]},
    }
    ordered = {name: row[name] for name in ROW_KEYS}
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with ledger.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(ordered) + "\n")
    except OSError as exc:
        return _refuse([(LEDGER_UNREADABLE, f"cannot append to {ledger}: {exc}")])
    print(f"appended {_name(key)} count={values['count']} verdict={values['verdict']}")
    return 0


# ---- command line -----------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.benchmark.loop",
        description="The loop ledger: check it, list candidates, or append a row.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "report", "append"):
        p = sub.add_parser(name)
        p.add_argument("--records-dir", default=str(DEFAULT_OUT_DIR))
        p.add_argument("--ledger", default=str(DEFAULT_LEDGER))
        if name == "append":
            p.add_argument("task")
            p.add_argument("arm")
            p.add_argument("failure_id")
            p.add_argument("--change-ref")
            p.add_argument("--change-kind", choices=CHANGE_KINDS)
            p.add_argument("--approved-by")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    records_dir, ledger = Path(args.records_dir), Path(args.ledger)
    if args.command == "check":
        return cmd_check(records_dir, ledger)
    if args.command == "report":
        return cmd_report(records_dir, ledger)
    given = (args.change_ref, args.change_kind, args.approved_by)
    if any(given) and not all(v and v.strip() for v in given):
        return _refuse(
            [(APPEND_ARGS, "a change needs --change-ref, --change-kind and --approved-by together")]
        )
    change = (args.change_ref, args.change_kind, args.approved_by) if any(given) else None
    return cmd_append(records_dir, ledger, args.task, args.arm, args.failure_id, change)


if __name__ == "__main__":
    sys.exit(main())
