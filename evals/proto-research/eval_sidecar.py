"""The per-case sidecar, the arm-mix refusal and the outage gates for the D1 harness.

Everything here is pure or touches only the files it is handed. Nothing spends: the runner
(`eval_runner.py`) produces sidecars, and the scorer (`run.py`) loads them and calls
`gate_failures`. The scorer never imports the spending path.

A sidecar records, per case, which arm produced the output, which run, the call's own time
window, and the retrieval-log rows seen in that window. A score without one is refused, so a
stitched or stale directory cannot be scored as a run.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ARMS = ("baseline", "grounded", "no-grounding")
ARM_RETRIEVAL = {"baseline": False, "grounded": True, "no-grounding": False}
ARM_TOOLS: dict[str, tuple[str, ...]] = {
    "baseline": (),
    "grounded": ("search_wiki", "read_page"),
    "no-grounding": (),
}
SIDECAR_SUFFIX = ".sidecar.json"
TRANSCRIPT_SUFFIX = ".transcript.txt"
LEDGER_NAME = "ledger.jsonl"
SCHEMA = 1

HAS_DEGRADED = re.compile(r"\*\*DEGRADED RETRIEVAL\*\* — ")  # the one definition (C3)

_SHA_RE = re.compile(r"[0-9a-f]{64}")


def has_degraded_marker(transcript: str) -> bool:
    """True when the retrieval tool's own degraded banner is in the transcript."""
    return bool(HAS_DEGRADED.search(transcript))


class SidecarError(ValueError):
    """A sidecar is missing, unreadable, invalid, stale or mixed with another run."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def parse_aware(value: Any) -> datetime | None:
    """An ISO 8601 string with an offset as an aware datetime, else None (naive, bad, not a str)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


@dataclass(frozen=True)
class QueryLine:
    query: str
    domain: str
    hits: int


@dataclass(frozen=True)
class Sidecar:
    schema: int
    case_id: str
    arm: str
    run_id: str
    output_sha256: str
    retrieval_ran: bool
    degraded: bool
    retries: int
    query_lines: list[QueryLine]
    log_rows: list[dict[str, Any]]
    window_start: str
    window_end: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    stopped: str | None = None
    reason: str | None = None


# ---------------------------------------------------------------------------
# Validation, write, load
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_count(value: Any) -> bool:
    return _is_int(value) and value >= 0


_KEYS = (
    "schema",
    "case_id",
    "arm",
    "run_id",
    "output_sha256",
    "retrieval_ran",
    "degraded",
    "retries",
    "query_lines",
    "log_rows",
    "window_start",
    "window_end",
    "input_tokens",
    "output_tokens",
    "cost_usd",
)


def _from_dict(raw: Any) -> Sidecar:
    """Validate a decoded sidecar and build it. Raises SidecarError, naming the first fault."""
    if not isinstance(raw, dict):
        raise SidecarError("sidecar is not a JSON object")
    missing = [k for k in _KEYS if k not in raw]
    if missing:
        raise SidecarError(f"missing key(s): {', '.join(missing)}")
    extra = sorted(set(raw) - set(_KEYS) - {"stopped", "reason"})
    if extra:
        raise SidecarError(f"unknown key(s): {', '.join(extra)}")
    if not _is_int(raw["schema"]) or raw["schema"] != SCHEMA:
        raise SidecarError(f"schema must be {SCHEMA}, got {raw['schema']!r}")
    for key in ("case_id", "run_id"):
        if not isinstance(raw[key], str) or not raw[key]:
            raise SidecarError(f"{key} must be a non-empty string")
    if raw["arm"] not in ARMS:
        raise SidecarError(f"unknown arm: {raw['arm']!r}")
    if not isinstance(raw["output_sha256"], str) or not _SHA_RE.fullmatch(raw["output_sha256"]):
        raise SidecarError("output_sha256 must be 64 lowercase hex characters")
    for key in ("retrieval_ran", "degraded"):
        if not isinstance(raw[key], bool):
            raise SidecarError(f"{key} must be a bool")
    for key in ("retries", "input_tokens", "output_tokens"):
        if not _is_count(raw[key]):
            raise SidecarError(f"{key} must be an int >= 0")
    cost = raw["cost_usd"]
    if (
        isinstance(cost, bool)
        or not isinstance(cost, (int, float))
        or not math.isfinite(cost)
        or cost < 0
    ):
        raise SidecarError("cost_usd must be a finite number >= 0")
    if not isinstance(raw["query_lines"], list):
        raise SidecarError("query_lines must be a list")
    lines: list[QueryLine] = []
    for item in raw["query_lines"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"query", "domain", "hits"}
            or not isinstance(item["query"], str)
            or not isinstance(item["domain"], str)
            or not _is_count(item["hits"])
        ):
            raise SidecarError("query_lines holds a malformed entry")
        lines.append(QueryLine(item["query"], item["domain"], item["hits"]))
    if not isinstance(raw["log_rows"], list) or not all(
        isinstance(r, dict) for r in raw["log_rows"]
    ):
        raise SidecarError("log_rows must be a list of objects")
    start, end = parse_aware(raw["window_start"]), parse_aware(raw["window_end"])
    if start is None or end is None:
        raise SidecarError("window_start and window_end must be ISO 8601 with an offset")
    if start > end:
        raise SidecarError("window_start is after window_end")
    if raw["retrieval_ran"] != ARM_RETRIEVAL[raw["arm"]]:
        raise SidecarError(f"retrieval_ran does not match arm {raw['arm']}")

    stopped, reason = raw.get("stopped"), raw.get("reason")
    if stopped is None:
        if reason is not None:
            raise SidecarError("a normal sidecar carries no reason")
    elif stopped == "refused":
        if not isinstance(reason, str) or not reason.strip():
            raise SidecarError("a refused sidecar needs a non-empty reason")
        placeholders = (
            raw["input_tokens"] == 0
            and raw["output_tokens"] == 0
            and cost == 0
            and raw["retries"] == 0
            and not lines
            and not raw["log_rows"]
            and raw["degraded"] is False
        )
        if not placeholders:
            raise SidecarError("a refused sidecar must carry the fixed placeholders")
    else:
        raise SidecarError(f"unknown stopped value: {stopped!r}")

    return Sidecar(
        schema=raw["schema"],
        case_id=raw["case_id"],
        arm=raw["arm"],
        run_id=raw["run_id"],
        output_sha256=raw["output_sha256"],
        retrieval_ran=raw["retrieval_ran"],
        degraded=raw["degraded"],
        retries=raw["retries"],
        query_lines=lines,
        log_rows=list(raw["log_rows"]),
        window_start=raw["window_start"],
        window_end=raw["window_end"],
        input_tokens=raw["input_tokens"],
        output_tokens=raw["output_tokens"],
        cost_usd=float(cost),
        stopped=stopped,
        reason=reason,
    )


def sidecar_path(root_arm_dir: Path, case_id: str) -> Path:
    return root_arm_dir / f"{case_id}{SIDECAR_SUFFIX}"


def write_sidecar(arm_dir: Path, sidecar: Sidecar) -> Path:
    """Validate, then write. An invalid sidecar is never written."""
    data = asdict(sidecar)
    _from_dict(json.loads(json.dumps(data)))
    arm_dir.mkdir(parents=True, exist_ok=True)
    path = sidecar_path(arm_dir, sidecar.case_id)
    path.write_text(json.dumps(data, indent=2, sort_keys=True))
    return path


def load_sidecar(path: Path) -> Sidecar:
    try:
        raw = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SidecarError(f"{path.name}: unreadable: {exc}") from exc
    try:
        return _from_dict(raw)
    except SidecarError as exc:
        raise SidecarError(f"{path.name}: {exc}") from exc


def _md_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def load_sidecars(
    cases: list[Any], arm_dir: Path, outputs_dir: Path | None = None
) -> dict[str, Sidecar]:
    """The sidecar of every case that has an output, or SidecarError naming every fault.

    A case with an output and no sidecar, a sidecar filed under the wrong case, an edited
    output (hash mismatch) and a refused sidecar (never scored) are all faults. `outputs_dir`
    defaults to `arm_dir`.
    """
    outputs_dir = outputs_dir or arm_dir
    problems: list[str] = []
    found: dict[str, Sidecar] = {}
    for case in cases:
        md = outputs_dir / f"{case.case_id}.md"
        has_output = md.is_file() and bool(md.read_text(errors="replace").strip())
        path = sidecar_path(arm_dir, case.case_id)
        if not path.is_file():
            if has_output:
                problems.append(f"{case.case_id}: output has no sidecar")
            continue
        if not has_output:
            continue
        try:
            sidecar = load_sidecar(path)
        except SidecarError as exc:
            problems.append(f"{case.case_id}: {exc}")
            continue
        if sidecar.case_id != case.case_id:
            problems.append(f"{case.case_id}: sidecar names case {sidecar.case_id}")
            continue
        if sidecar.stopped is not None:
            problems.append(
                f"{case.case_id}: refused sidecar ({sidecar.reason}); a refused case is never scored"
            )
            continue
        if _md_sha(md) != sidecar.output_sha256:
            problems.append(f"{case.case_id}: output changed after its sidecar (sha256 mismatch)")
            continue
        found[case.case_id] = sidecar
    if problems:
        raise SidecarError("sidecar check failed: " + "; ".join(problems))
    return found


def _single(sidecars: dict[str, Sidecar], attr: str) -> str:
    groups: dict[str, list[str]] = {}
    for case_id, sidecar in sidecars.items():
        groups.setdefault(getattr(sidecar, attr), []).append(case_id)
    if len(groups) > 1:
        detail = "; ".join(
            f"{key} -> {', '.join(sorted(ids))}" for key, ids in sorted(groups.items())
        )
        raise SidecarError(f"mixed {attr} in one directory: {detail}")
    return next(iter(groups), "")


def check_single_arm(sidecars: dict[str, Sidecar]) -> str:
    return _single(sidecars, "arm")


def check_single_run(sidecars: dict[str, Sidecar]) -> str:
    return _single(sidecars, "run_id")


def build_sidecar(
    case_id: str,
    arm: str,
    run_id: str,
    response: Any,
    window: tuple[datetime, datetime],
    rows: list[dict[str, Any]],
    output_text: str,
    query_lines: list[QueryLine],
    *,
    cost_usd: float = 0.0,
) -> Sidecar:
    """The normal sidecar. `cost_usd` is the ledger's figure for this call, passed in."""
    return Sidecar(
        schema=SCHEMA,
        case_id=case_id,
        arm=arm,
        run_id=run_id,
        output_sha256=sha256_text(output_text),
        retrieval_ran=ARM_RETRIEVAL[arm],
        degraded=has_degraded_marker(response.transcript),
        retries=response.retries,
        query_lines=list(query_lines),
        log_rows=[dict(r) for r in rows],
        window_start=window[0].isoformat(),
        window_end=window[1].isoformat(),
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        cost_usd=cost_usd,
    )


def build_refused_sidecar(
    case_id: str,
    arm: str,
    run_id: str,
    window: tuple[datetime, datetime],
    output_text: str,
    reason: str,
) -> Sidecar:
    """The refused sidecar: fixed placeholders, the real hash, no response read."""
    return Sidecar(
        schema=SCHEMA,
        case_id=case_id,
        arm=arm,
        run_id=run_id,
        output_sha256=sha256_text(output_text),
        retrieval_ran=ARM_RETRIEVAL[arm],
        degraded=False,
        retries=0,
        query_lines=[],
        log_rows=[],
        window_start=window[0].isoformat(),
        window_end=window[1].isoformat(),
        input_tokens=0,
        output_tokens=0,
        cost_usd=0.0,
        stopped="refused",
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Query lines, log rows and the gates
# ---------------------------------------------------------------------------

# The skill's own 0-hit form carries a free-text tail after an em dash ("→ 0 hits — no course
# coverage for <topic>"); it must parse, so gate 1 names it as a zero-hit query rather than
# calling the skill's template malformed.
_QUERY_LINE_RE = re.compile(
    r"^\s*-\s*query:\s*`(?P<q>.+?)`\s*\(domain=(?P<d>[\w-]+)\)\s*→\s*(?P<n>\d+)\s+hits?(?:\s+—\s.*)?\s*$"
)
_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_UNAVAILABLE_RE = re.compile(r"^\s*Librarian: unavailable", re.MULTILINE)


def _course_grounding_lines(output: str) -> list[str]:
    section: list[str] = []
    inside = False
    for line in output.splitlines():
        heading = _HEADING_LINE_RE.match(line)
        if heading:
            if inside and len(heading.group(1)) <= 3:
                break
            if not inside and heading.group(2).strip().lower() == "course grounding":
                inside = True
                continue
        if inside:
            section.append(line)
    return section


def parse_query_lines(output: str) -> tuple[list[QueryLine], list[str]]:
    """(query lines, malformed `- query:` bullets) from the `### Course grounding` section."""
    lines: list[QueryLine] = []
    malformed: list[str] = []
    for raw in _course_grounding_lines(output):
        if not raw.strip().startswith("- query:"):
            continue
        match = _QUERY_LINE_RE.match(raw)
        if match:
            lines.append(QueryLine(match["q"], match["d"], int(match["n"])))
        else:
            malformed.append(raw.strip())
    return lines, malformed


def _row_matches(row: dict[str, Any], line: QueryLine, start: datetime, end: datetime) -> bool:
    if row.get("tool") != "search_wiki":
        return False
    query = row.get("query")
    if not isinstance(query, str) or query.strip() != line.query:
        return False
    if row.get("domain") != line.domain:
        return False
    n = row.get("n_results")
    if not _is_int(n) or n != line.hits:
        return False
    ts = parse_aware(row.get("ts"))
    return ts is not None and start <= ts <= end


def match_log_rows(
    lines: list[QueryLine], rows: list[dict[str, Any]], start: datetime, end: datetime
) -> tuple[list[dict[str, Any]], list[QueryLine]]:
    """One-to-one matching of query lines to log rows. Returns (matched rows, unmatched lines)."""
    free = list(range(len(rows)))
    matched: list[dict[str, Any]] = []
    unmatched: list[QueryLine] = []
    for line in lines:
        hit = next((i for i in free if _row_matches(rows[i], line, start, end)), None)
        if hit is None:
            unmatched.append(line)
        else:
            free.remove(hit)
            matched.append(rows[hit])
    return matched, unmatched


def gate_failures(case_id: str, output: str, transcript: str | None, sc: Sidecar) -> list[str]:
    """Human-readable reasons this case fails the outage gates. Empty means it passed."""
    start, end = parse_aware(sc.window_start), parse_aware(sc.window_end)
    assert start is not None and end is not None  # a loaded sidecar guarantees it
    lines, malformed = parse_query_lines(output)

    in_window: list[dict[str, Any]] = []
    untimed: list[dict[str, Any]] = []
    for row in sc.log_rows:
        ts = parse_aware(row.get("ts"))
        if ts is None:
            untimed.append(row)
        elif start <= ts <= end:
            in_window.append(row)

    failures: list[str] = []
    for line in lines:  # gate 1
        if line.domain == "course" and line.hits == 0:
            failures.append(f"zero-hit course query: {line.query}")
    _, unmatched = match_log_rows(lines, in_window, start, end)
    for line in unmatched:  # gate 2
        failures.append(f"query line without a retrieval-log row: {line.query}")
    for text in malformed:  # gate 3
        failures.append(f"malformed query line: {text}")
    if (  # gate 4
        (transcript is not None and has_degraded_marker(transcript))
        or sc.degraded
        or any(row.get("degraded") for row in in_window)
    ):
        failures.append("DEGRADED retrieval")
    if sc.retrieval_ran and (  # gate 5
        _UNAVAILABLE_RE.search(output) or (not lines and not malformed)
    ):
        failures.append("grounded case without retrieval")
    if not sc.retrieval_ran and (lines or malformed or in_window):  # gate 6
        failures.append("retrieval evidence in an arm that cannot retrieve")
    # gate 7: an empty transcript is no transcript; gate 4's banner check would pass unrun
    if sc.retrieval_ran and (transcript is None or not transcript.strip()):
        failures.append("no transcript to check")
    caller = f"proto-eval-{sc.run_id}"
    if untimed or any("caller" in row and row["caller"] != caller for row in in_window):  # gate 8
        failures.append("foreign or untimed log row")
    return failures
