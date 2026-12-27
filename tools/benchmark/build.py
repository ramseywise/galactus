"""Build markers, the approval and spend ledger, and the recovery commands (no spend).

    uv run python -m tools.benchmark.build <command> ...

Commands: preflight, approve, start, end, finish, abort, remeasure, acknowledge, amend,
repair, recover. Nothing here calls a model or the network. The state directory lives outside
the checkout and is named only by the environment variable `GALACTUS_BENCH_STATE`.

The gate is admission only. `start` admits a build when the per-build cap fits inside the
effective ceiling minus what is counted; the reserve written for every build is that cap. A
build that overruns its cap in flight is not stopped: it is settled at the measured actual and
reported as `OVER_ESTIMATE`. A build whose window cost is not one whole measured figure is
settled at no less than its reserve, labelled `unmeasured`, and blocks the next `start`.
A check that cannot run refuses; it never widens spend and never destroys ledger state.
`recover` replaces a ledger that cannot be read with one that counts at least the whole ceiling
as spent, so recovery never creates room to spend: only `amend` does.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# `src` is on the path under pytest (pyproject `pythonpath`) but not for `python -m` from the
# repo root, so put it there before importing the price table: the table is not copied.
_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from prototyper import prices  # noqa: E402
from tools.benchmark import harness, reasons  # noqa: E402
from tools.benchmark.record import (  # noqa: E402
    ARMS,
    BUILD_SCHEMAS,
    COST,
    DEFAULT_OUT_DIR,
    SCHEMA_PRICED,  # noqa: F401  (re-exported: tests read build.SCHEMA_PRICED)
    build_record,
    checkout_source,
    combine_sources,
    scan_free_text,
    validate_build_id,
    validate_record,
    validate_task,
)
from tools.benchmark.transcripts import WindowResult, parse_ts, read_window  # noqa: E402

STATE_ENV = "GALACTUS_BENCH_STATE"
MARKER = "marker.json"
LEDGER = "ledger.jsonl"
APPROVAL = "approval.json"
ABORTS = "aborts.jsonl"
LOCK = "lock"
ESTIMATES = "estimates"

# Not a record reason (a settle is not a record): the projects directory could not be read.
PROJECTS_DIR_UNREADABLE = "PROJECTS_DIR_UNREADABLE"
DIRS_DIFFER = "DIRS_DIFFER"
NO_MARKER = "NO_MARKER"
LEAK_RESPONSE = "canary tripped; build not accepted"

BASES = frozenset({"actual", "reserved", "unmeasured", "remeasured", "operator-stated"})

REVIEW_LINE = (
    "review runs: not gated by the ledger; a build's re-read may include review-run spend "
    "from the same working directory"
)
PRICING_LIMITS_LINE = (
    "pricing limits: every figure is a lower bound on these axes, none of which is modeled: a "
    "long-prompt price tier above the 100K base rate, the cache-write time-to-live split (one "
    "write rate is used), batch or priority pricing, and per-use tool fees"
)

COST_COMPUTED_LINE = (
    "every cost in this output is computed from token counts at the price table's rates; it is "
    "not money paid"
)
BILLING_TEXT = (
    "ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN is set in this shell: the approved billing for "
    "build sessions is a subscription login, and a key in the launch shell would bill per "
    "token. Unset it and launch again (only its presence was checked)"
)

UNREADABLE_WINDOW_TEXT = (
    "build {id}: the window holds {found} session(s) and {unread} source(s) could not be read, "
    "and an unreadable file can hide a second session, so the one-session check cannot pass: "
    "nothing written, marker kept; fix the file's readability and re-run `finish`, otherwise "
    "`build abort {id} --reason <text>`"
)

KEPT_LEDGER = "ledger.damaged-"
KEPT_MARKER = "open-build.damaged-"

DAMAGED_TEXT = (
    "ledger damaged: stop, do not start a build, ask Ramsey. Ramsey runs `build recover` at a "
    "terminal: it keeps the damaged file and counts at least the whole ceiling as spent"
)
APPROVAL_DAMAGED_TEXT = (
    "the approval is missing or cannot be read: stop, do not start a build, ask Ramsey (no "
    "command repairs it)"
)
RECOVERED_FINISH_TEXT = (
    "build {id} was recovered, so it has no reserve line and cannot be finished: run `build "
    "abort {id} --reason <text>`, which counts its spend and keeps any record already written"
)
RECOVERED_OPEN_TEXT = (
    "build {id} was open when the ledger was recovered: run `build abort {id} --reason <text>`"
)
RECOVERED_COUNTED_TEXT = (
    "build {id} was recovered and has no open marker: it is already counted in the recovered amount"
)
TORN_TEXT = (
    "ledger ends in an unterminated line (a crash mid-append): stop; Ramsey runs "
    "`build repair` at a terminal, which drops only that line"
)
LIVE_MARKER_TEXT = (
    "build {id} is still open: run `build end {id}` then `build finish {id}`, "
    "or `build abort {id} --reason <text>`"
)
MARKER_UNREADABLE_TEXT = (
    "the build marker cannot be read: run `build abort <id> --reason <text>` with the id of "
    "the last build started; it settles at no less than the reserve"
)
PROJECTS_DIR_TEXT = (
    "the projects directory cannot be read: restore it and re-run, or pass a readable "
    "`--projects-dir` to `build start`; an open build can be closed with `build abort <id> "
    "--reason <text>`"
)
PRICE_DATE_TEXT = (
    "price table date changed since approval: Ramsey runs `build amend --restamp-price-date` "
    "at a terminal after checking the prices; every ledger line is kept"
)
ESTIMATE_TEXT = (
    "estimate {id} is missing or unpriced: run `price_slice` to write a new estimate, then "
    "Ramsey runs `build amend --estimate-id <new id>`; every ledger line is kept"
)
HIDDEN_TEXT = (
    "the hidden test directory cannot be read: set `GALACTUS_BENCH_HIDDEN` to a readable "
    "directory outside the checkout, then re-run"
)
NO_APPROVAL_TEXT = "no approval on record: Ramsey runs `build approve` at a terminal"
UNMEASURED_TEXT = (
    "build {ids} is unmeasured (its cost is a floor, not a measurement) and no further build "
    "is admitted: run `build remeasure <id> --until <iso> --projects-dir <p> --cwd <repo>` to "
    "re-read it, or Ramsey runs `build acknowledge <id> --usd <N>` at a terminal"
)
REREAD_TEXT = (
    "the previous build {id} cannot be priced from its window, so no build is admitted: fix "
    "the projects directory or `--cwd` and re-run `start`; or run `build remeasure {id} --until "
    "<iso> --projects-dir <p> --cwd <repo>`; or Ramsey runs `build acknowledge {id} --usd <N>` "
    "at a terminal"
)
SESSIONS_TEXT = (
    "build {id}: the window holds {found} session(s) and `--sessions` says {want}, so the record "
    "would mix in turns, tokens and cost that are not this build's: look at which sessions ran "
    "in the build directory; if all {found} belong to the build, re-run `finish` with "
    "`--sessions {found}`, otherwise `build abort {id} --reason <text>`"
)
CEILING_TEXT = (
    "ceiling exhausted: counted {spent} of {ceiling} (effective ceiling), remaining {remaining}, "
    "per-build cap {cap}: no build is admitted. Ramsey runs `build amend --ceiling-usd <N>` at "
    "a terminal to raise the ceiling (every ledger line is kept and spend is not reset; the "
    "ceiling can only go up)"
)
STOP_SESSION_LINE = (
    "stop the build session first: spend after this instant is not seen until the next start "
    "re-reads it"
)
REPAIR_MEANING = (
    "what the dropped line could have been: a `reserve` (no marker existed yet, so no build "
    "ran: nothing lost); a `settle` from `finish` (the record exists, so re-running `finish` "
    "resumes and appends it again) or from `abort` or `remeasure` (the reserve or earlier "
    "settle still counts, and the next `start` re-read of the last build covers its window; "
    "for an older build, spend that only that settle would have shown is not counted); an "
    "`acknowledge`, `amend` or `repair` line (retype it)"
)

_ID_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_R_SUFFIX = re.compile(r"-r\d+$")
_USD = re.compile(r"^\d+(\.\d{1,6})?$")


class Refusal(Exception):  # noqa: N818
    """A command that refuses. The message is the whole output; the exit is non-zero."""


class LedgerDamaged(Refusal):
    def __init__(self, message: str = DAMAGED_TEXT, torn: bool = False) -> None:
        super().__init__(message)
        self.torn = torn


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


# ---- money ----------------------------------------------------------------------------------


def usd_to_micro(text: str) -> int:
    """Integer micro-USD from a typed decimal: digits or digits.1-6 digits, above zero."""
    if not isinstance(text, str) or not _USD.match(text):
        raise ValueError("a figure is digits, optionally with 1 to 6 decimals; nothing else")
    try:
        micro = int(Decimal(text) * 1_000_000)
    except InvalidOperation:
        raise ValueError("not a decimal figure") from None
    if micro <= 0:
        raise ValueError("a figure must be above zero")
    return micro


def fmt_usd(micro: int) -> str:
    return f"{Decimal(micro) / Decimal(1_000_000):.6f} USD"


# ---- state directory ------------------------------------------------------------------------


def checkout_root() -> Path:
    """The git top level of this repository (resolved)."""
    here = Path(__file__).resolve().parent
    try:
        done = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if done.returncode == 0 and done.stdout.strip():
            return Path(done.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(__file__).resolve().parents[2]


def resolve_state_dir(arg: str | os.PathLike[str] | None = None) -> Path:
    """The one way a command finds the state directory; refuses (naming the variable only)."""
    value = os.fspath(arg) if arg else os.environ.get(STATE_ENV)
    if not value:
        raise Refusal(f"the state directory is not set: set {STATE_ENV} to a directory")
    try:
        state = Path(value).resolve()
        ok = state.is_dir()
    except (OSError, RuntimeError):
        ok = False
    if not ok:
        raise Refusal(f"the state directory named by {STATE_ENV} is missing or not a directory")
    root = checkout_root()
    if state == root or root in state.parents:
        raise Refusal(f"the state directory named by {STATE_ENV} is inside the checkout")
    return state


# ---- lock and append ------------------------------------------------------------------------

_LOCAL = threading.local()


@contextmanager
def locked(state: Path) -> Iterator[None]:
    """The exclusive flock on `lock`; re-entrant inside the process through a held flag."""
    key = str(state)
    held: set[str] = _LOCAL.__dict__.setdefault("held", set())
    if key in held:
        yield
        return
    fd = os.open(state / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _append(state: Path, name: str, obj: dict[str, Any]) -> None:
    data = (json.dumps(obj, sort_keys=True) + "\n").encode("utf-8")
    with locked(state):
        fd = os.open(state / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)


def append_line(state: Path, obj: dict[str, Any]) -> None:
    """The only writer of `ledger.jsonl` after `approve`: locked, written, fsynced, unlocked."""
    _append(state, LEDGER, obj)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# ---- the ledger -----------------------------------------------------------------------------

_REQUIRED = {
    "header": {"approved_at", "ceiling_micro_usd", "cap_micro_usd"},
    "reserve": {"id", "micro_usd", "cwd", "projects_dir"},
    "settle": {"id", "micro_usd", "measured_micro_usd", "basis", "since"},
    "amend": {"at", "ceiling_micro_usd", "price_table_date", "estimate_id"},
    "repair": {"at", "dropped_bytes"},
    "recovered": {
        "at",
        "micro_usd",
        "evidence_micro_usd",
        "ids",
        "unread_lines",
        "unread_sources",
        "kept",
    },
}
_INTS = {
    "header": ("ceiling_micro_usd", "cap_micro_usd"),
    "reserve": ("micro_usd",),
    "settle": ("micro_usd",),
    "amend": ("ceiling_micro_usd",),
    "repair": ("dropped_bytes",),
    "recovered": ("micro_usd", "evidence_micro_usd", "unread_lines"),
}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_line(line: Any) -> dict[str, Any]:
    if not isinstance(line, dict) or line.get("type") not in _REQUIRED:
        raise LedgerDamaged()
    kind = line["type"]
    if not _REQUIRED[kind] <= set(line):
        raise LedgerDamaged()
    for name in _INTS[kind]:
        if not _is_int(line[name]) or line[name] < 0:
            raise LedgerDamaged()
    if kind in ("reserve", "settle") and not isinstance(line["id"], str):
        raise LedgerDamaged()
    if kind == "settle":
        measured = line["measured_micro_usd"]
        if measured is not None and (not _is_int(measured) or measured < 0):
            raise LedgerDamaged()
        if line["basis"] not in BASES:
            raise LedgerDamaged()
        if line["since"] is not None and not isinstance(line["since"], str):
            raise LedgerDamaged()
        if line["basis"] == "operator-stated" and not isinstance(line.get("closed_at"), str):
            raise LedgerDamaged()
    if kind == "recovered":
        if not isinstance(line["at"], str) or parse_ts(line["at"]) is None:
            raise LedgerDamaged()
        for name in ("ids", "unread_sources", "kept"):
            if not isinstance(line[name], list) or not all(isinstance(x, str) for x in line[name]):
                raise LedgerDamaged()
        # Stored case-folded and once each, so a later settle is matched and added exactly once.
        if len({i.casefold() for i in line["ids"]}) != len(line["ids"]) or any(
            i != i.casefold() for i in line["ids"]
        ):
            raise LedgerDamaged()
    return line


def parse_ledger_bytes(data: bytes, approval: dict[str, Any]) -> list[dict[str, Any]]:
    """Every line of a complete ledger, validated; LedgerDamaged otherwise."""
    if not data:
        raise LedgerDamaged()
    if not data.endswith(b"\n"):
        raise LedgerDamaged(TORN_TEXT, torn=True)
    lines: list[dict[str, Any]] = []
    for raw in data.split(b"\n")[:-1]:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise LedgerDamaged() from None
        lines.append(_check_line(parsed))
    head = lines[0]
    if head["type"] != "header" or any(ln["type"] == "header" for ln in lines[1:]):
        raise LedgerDamaged()
    for name in ("ceiling_micro_usd", "cap_micro_usd", "approved_at"):
        if head[name] != approval.get(name):
            raise LedgerDamaged()
    if any(ln["type"] == "recovered" for ln in lines[2:]):
        raise LedgerDamaged()
    recovered: set[str] = set()
    if len(lines) > 1 and lines[1]["type"] == "recovered":
        recovered = set(lines[1]["ids"])
    seen: set[str] = set()
    for ln in lines:
        if ln["type"] == "reserve":
            if ln["id"] in seen or ln["id"].casefold() in recovered:
                raise LedgerDamaged()
            seen.add(ln["id"])
        elif ln["type"] == "settle" and ln["id"] not in seen and ln["id"] not in recovered:
            raise LedgerDamaged()
    return lines


def read_approval(state: Path) -> dict[str, Any]:
    try:
        approval = json.loads((state / APPROVAL).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise LedgerDamaged(APPROVAL_DAMAGED_TEXT) from None
    if not isinstance(approval, dict):
        raise LedgerDamaged(APPROVAL_DAMAGED_TEXT)
    for name in ("ceiling_micro_usd", "cap_micro_usd"):
        if not _is_int(approval.get(name)):
            raise LedgerDamaged(APPROVAL_DAMAGED_TEXT)
    if not isinstance(approval.get("approved_at"), str):
        raise LedgerDamaged(APPROVAL_DAMAGED_TEXT)
    return approval


@dataclass
class Ledger:
    lines: list[dict[str, Any]]
    approval: dict[str, Any]

    def reserves(self) -> list[dict[str, Any]]:
        return [ln for ln in self.lines if ln["type"] == "reserve"]

    def reserve(self, build_id: str) -> dict[str, Any] | None:
        return next((ln for ln in self.reserves() if ln["id"] == build_id), None)

    def last_reserve(self) -> dict[str, Any] | None:
        found = self.reserves()
        return found[-1] if found else None

    def recovered(self) -> dict[str, Any] | None:
        """The one line `build recover` writes, directly after the header; else None."""
        return next((ln for ln in self.lines if ln["type"] == "recovered"), None)

    def recovered_ids(self) -> list[str]:
        line = self.recovered()
        return list(line["ids"]) if line else []

    def is_recovered(self, build_id: str) -> bool:
        return build_id.casefold() in self.recovered_ids()

    def base_micro(self, build_id: str) -> int | None:
        """The reserve, or the cap standing in for it on a recovered id; None for neither."""
        reserve = self.reserve(build_id)
        if reserve is not None:
            return reserve["micro_usd"]
        return self.approval["cap_micro_usd"] if self.is_recovered(build_id) else None

    def settles(self, build_id: str) -> list[dict[str, Any]]:
        return [ln for ln in self.lines if ln["type"] == "settle" and ln["id"] == build_id]

    def latest_settle(self, build_id: str) -> dict[str, Any] | None:
        found = self.settles(build_id)
        return found[-1] if found else None

    def largest(self, build_id: str) -> int:
        reserve = self.reserve(build_id)
        amounts = [s["micro_usd"] for s in self.settles(build_id)]
        return max(amounts) if amounts else (reserve["micro_usd"] if reserve else 0)

    def spent(self) -> int:
        """Every build at its largest figure. A settle written after a recovery for a recovered
        id is added to the recovered amount: what that amount covered is not known."""
        line = self.recovered()
        total = line["micro_usd"] if line else 0
        return total + sum(self.largest(build_id) for build_id in self.build_ids())

    def build_ids(self) -> list[str]:
        return self.recovered_ids() + [r["id"] for r in self.reserves()]

    def unmeasured_ids(self) -> list[str]:
        ids = []
        for build_id in self.build_ids():
            latest = self.latest_settle(build_id)
            if latest is not None and latest["basis"] == "unmeasured":
                ids.append(build_id)
        return ids

    def effective(self) -> dict[str, Any]:
        out = {
            "ceiling_micro_usd": self.approval["ceiling_micro_usd"],
            "price_table_date": self.approval.get("price_table_date"),
            "estimate_id": self.approval.get("estimate_id"),
        }
        for ln in self.lines:
            if ln["type"] == "amend":
                out["ceiling_micro_usd"] = ln["ceiling_micro_usd"]
                out["price_table_date"] = ln["price_table_date"]
                out["estimate_id"] = ln["estimate_id"]
        return out


def load_ledger(state: Path) -> Ledger:
    """The only reader of the ledger. Raises one `LedgerDamaged` for any damage."""
    approval = read_approval(state)
    try:
        data = (state / LEDGER).read_bytes()
    except OSError:
        raise LedgerDamaged() from None
    return Ledger(parse_ledger_bytes(data, approval), approval)


# ---- estimates ------------------------------------------------------------------------------


def read_estimate(state: Path, estimate_id: Any) -> dict[str, Any] | None:
    """The estimate file when it exists and is priced, else None."""
    if not isinstance(estimate_id, str) or not _ID_OK.match(estimate_id) or ".." in estimate_id:
        return None
    try:
        est = json.loads((state / ESTIMATES / f"{estimate_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(est, dict) or est.get("status") != "priced":
        return None
    if not _is_int(est.get("largest_session_micro_usd")):
        return None
    return est


# ---- ids, cwd, git --------------------------------------------------------------------------


def check_build_id(build_id: str, new_build: bool = True) -> None:
    try:
        validate_build_id(build_id)
    except ValueError as exc:
        raise Refusal(str(exc)) from None
    if build_id != build_id.lower():
        raise Refusal("a build id is lower case")
    if new_build and _R_SUFFIX.search(build_id):
        raise Refusal("an id ending -r<digits> is reserved for re-measure records")


def _git(cwd: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def check_cwd(cwd: str) -> str:
    """The resolved git top level of an existing checkout, else a refusal."""
    path = Path(cwd)
    if not cwd or not path.is_dir():
        raise Refusal("--cwd must be an existing directory")
    top = _git(path, "rev-parse", "--show-toplevel")
    if top is None:
        raise Refusal("--cwd is not a git checkout")
    if Path(top).resolve() != path.resolve():
        raise Refusal("--cwd must be the git top level of the checkout, not a subdirectory")
    return str(path.resolve())


def is_accepted(record: dict[str, Any]) -> bool:
    """True only for `accepted: true` with `accepted_by: harness`. The one helper."""
    return record.get("accepted") is True and record.get("accepted_by") == "harness"


# ---- marker ---------------------------------------------------------------------------------


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_marker(state: Path) -> dict[str, Any] | None:
    path = state / MARKER
    if not path.exists():
        return None
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refusal(MARKER_UNREADABLE_TEXT) from None
    keys = ("id", "task", "arm", "started_at", "cwd", "projects_dir")
    if not isinstance(marker, dict) or not all(isinstance(marker.get(k), str) for k in keys):
        raise Refusal(MARKER_UNREADABLE_TEXT)
    return marker


def _remove_marker(state: Path) -> None:
    (state / MARKER).unlink(missing_ok=True)


# ---- measuring ------------------------------------------------------------------------------


@dataclass
class Measure:
    measured: int | None  # the whole-window cost, or a priced-models lower bound, or None
    whole: bool
    reason: str | None
    models: list[str]


def measure_result(res: WindowResult) -> Measure:
    by_model = res.tokens_by_model
    if isinstance(by_model, str):
        return Measure(None, False, by_model, [])
    if not by_model:
        return Measure(None, False, reasons.NO_ASSISTANT_RECORD_IN_WINDOW, [])
    try:
        return Measure(prices.cost_of_window(by_model), True, None, [])
    except prices.UnpricedModel:
        pass
    except ValueError:
        return Measure(None, False, reasons.USAGE_FIELDS_MISSING, [])
    bound, failed, priced_any, only_cache = 0, [], False, True
    for model, tokens in by_model.items():
        try:
            bound += prices.cost_micro_usd(model, tokens)
            priced_any = True
        except prices.CacheRateMissing as exc:
            failed.append(exc.model or model)
        except prices.UnpricedModel as exc:
            failed.append(exc.model or model)
            only_cache = False
        except ValueError:
            return Measure(None, False, reasons.USAGE_FIELDS_MISSING, [])
    reason = reasons.CACHE_RATE_MISSING if only_cache else reasons.UNPRICED_MODEL
    return Measure(bound if priced_any else None, False, reason, sorted(failed))


def measure(projects_dir: str | Path, since: datetime, until: datetime, cwd: str) -> Measure:
    try:
        res = read_window(projects_dir, since, until, cwd)
    except ValueError:
        return Measure(None, False, PROJECTS_DIR_UNREADABLE, [])
    return measure_result(res)


def settle_amount(reserve: int, measured: int | None, whole: bool | None = None) -> tuple[int, str]:
    """`(amount, basis)`. Never below the reserve, never a stand-in 0."""
    if whole is None:
        whole = measured is not None
    amount = max(reserve, measured or 0)
    if not whole or measured is None:
        return amount, "unmeasured"
    return amount, ("actual" if measured > reserve else "reserved")


def make_settle(build_id: str, reserve: int, m: Measure, since: str | None) -> dict[str, Any]:
    amount, basis = settle_amount(reserve, m.measured, m.whole)
    line: dict[str, Any] = {
        "type": "settle",
        "id": build_id,
        "micro_usd": amount,
        "measured_micro_usd": m.measured,
        "basis": basis,
        "since": since,
    }
    if m.reason:
        line["reason"] = m.reason
    return line


def _say_settle(line: dict[str, Any], reserve: int) -> None:
    if line["basis"] == "unmeasured":
        print("actual unknown for this build: the ledger holds a floor, not a cost")
    elif line["basis"] == "actual":
        print(
            f"OVER_ESTIMATE: build {line['id']} measured {fmt_usd(line['micro_usd'])} against "
            f"a cap of {fmt_usd(reserve)}: reported, not prevented"
        )
    print(f"settled {line['id']} at {fmt_usd(line['micro_usd'])} ({line['basis']})")


# ---- preconditions --------------------------------------------------------------------------


def check_preconditions(
    state: Path, projects_dir: str | os.PathLike[str] | None
) -> tuple[list[str], Ledger | None]:
    """The one list of admission checks that do not depend on spend: the unmet ones."""
    problems: list[str] = []
    ledger: Ledger | None = None
    if not (state / APPROVAL).exists():
        problems.append(NO_APPROVAL_TEXT)
    else:
        try:
            ledger = load_ledger(state)
        except LedgerDamaged as exc:
            problems.append(str(exc))
    if ledger is not None:
        eff = ledger.effective()
        if read_estimate(state, eff["estimate_id"]) is None:
            problems.append(ESTIMATE_TEXT.format(id=eff["estimate_id"]))
        if eff["price_table_date"] != prices.SOURCE_DATE:
            problems.append(PRICE_DATE_TEXT)
    if harness.read_hidden() is None:
        problems.append(HIDDEN_TEXT)
    if billing_key_present():
        problems.append(BILLING_TEXT)
    if not projects_dir or not _readable_dir(Path(projects_dir)):
        problems.append(PROJECTS_DIR_TEXT)
    return problems, ledger


def billing_key_present() -> bool:
    """Presence only: the value is never read into a message, a record or a log."""
    return any(os.environ.get(name) for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"))


def _readable_dir(path: Path) -> bool:
    try:
        return path.is_dir() and os.access(path, os.R_OK | os.X_OK)
    except OSError:
        return False


def cmd_preflight(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    problems, _ = check_preconditions(state, args.projects_dir)
    if problems:
        for text in problems:
            print(f"unmet: {text}")
        return 1
    print("preflight ok: every admission precondition is met")
    return 0


# ---- approve --------------------------------------------------------------------------------


def _require_tty(stdin: Any, what: str) -> None:
    isatty = getattr(stdin, "isatty", None)
    if not callable(isatty) or not isatty():
        raise Refusal(f"{what} needs a terminal: Ramsey runs it by hand")


def _ask(stdin: Any, prompt: str) -> str:
    print(prompt)
    line = stdin.readline()
    return line.strip() if isinstance(line, str) else ""


def _figure(text: str, name: str) -> int:
    try:
        return usd_to_micro(text)
    except ValueError as exc:
        raise Refusal(f"{name}: {exc}") from None


def _typed_back(stdin: Any, name: str, micro: int) -> None:
    typed = _ask(stdin, f"type the {name} in USD again to confirm:")
    try:
        ok = usd_to_micro(typed) == micro
    except ValueError:
        ok = False
    if not ok:
        raise Refusal(f"the typed {name} does not match: nothing written")


def _header_only(state: Path) -> bool:
    try:
        data = (state / LEDGER).read_bytes()
    except OSError:
        return False
    if not data.endswith(b"\n") or data.count(b"\n") != 1:
        return False
    try:
        head = json.loads(data)
    except ValueError:
        return False
    return isinstance(head, dict) and head.get("type") == "header"


def cmd_approve(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    _require_tty(stdin, "approve")
    ceiling = _figure(args.ceiling_usd, "ceiling")
    cap = _figure(args.cap_usd, "cap")
    if cap > ceiling:
        raise Refusal("the cap is above the ceiling")
    with locked(state):
        est = read_estimate(state, args.estimate_id)
        if est is None:
            raise Refusal(
                f"estimate {args.estimate_id} is missing or unpriced: run `price_slice` first"
            )
        if (state / APPROVAL).exists():
            load_ledger(state)  # damaged or torn says so; otherwise fall through
            raise Refusal("an approval already exists: stop, ask Ramsey (this is not re-run)")
        ledger_path, aborts_path = state / LEDGER, state / ABORTS
        if ledger_path.exists() and not _header_only(state):
            raise Refusal("a ledger already holds lines: stop, ask Ramsey")
        if aborts_path.exists() and aborts_path.stat().st_size > 0:
            raise Refusal("an aborts file already holds lines: stop, ask Ramsey")
        if any(p.name == MARKER or ".damaged-" in p.name for p in state.iterdir()):
            raise Refusal(
                "the state directory holds an open build or a kept damaged file, so spend was "
                "approved here before: stop, ask Ramsey"
            )
        records, unread = _priced_records(Path(args.records_dir))
        if records or unread:
            raise Refusal(
                "the records directory holds a priced (/3) record or a file that cannot be read, "
                "so builds may have run under an earlier approval: stop, ask Ramsey"
            )
        largest = est["largest_session_micro_usd"]
        print(
            f"estimate {args.estimate_id}: largest session {fmt_usd(largest)} (an input, not a bound)"
        )
        print(
            f"ceiling {fmt_usd(ceiling)}; per-build cap {fmt_usd(cap)} (the reserve of every build)"
        )
        if cap < largest:
            print("note: the cap is below the estimate's largest session; not refused")
        print(REVIEW_LINE)
        print(COST_COMPUTED_LINE)
        _typed_back(stdin, "ceiling", ceiling)
        _typed_back(stdin, "cap", cap)
        approved_at = _iso(_now())
        approval = {
            "approved_at": approved_at,
            "ceiling_micro_usd": ceiling,
            "cap_micro_usd": cap,
            "price_table_date": prices.SOURCE_DATE,
            "estimate_id": args.estimate_id,
        }
        header = {
            "type": "header",
            "approved_at": approved_at,
            "ceiling_micro_usd": ceiling,
            "cap_micro_usd": cap,
        }
        tmp = state / f".approve-tmp-{os.getpid()}"
        try:
            tmp.mkdir()
            contents = {
                APPROVAL: json.dumps(approval, indent=2, sort_keys=True) + "\n",
                LEDGER: json.dumps(header, sort_keys=True) + "\n",
                ABORTS: "",
            }
            for name, text in contents.items():
                with open(tmp / name, "w", encoding="utf-8") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
            for name in (ABORTS, LEDGER, APPROVAL):
                os.replace(tmp / name, state / name)
            _fsync_dir(state)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"approved: ceiling {fmt_usd(ceiling)}, cap {fmt_usd(cap)}")
    return 0


# ---- start ----------------------------------------------------------------------------------


def _resolved(path: str | os.PathLike[str]) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return os.fspath(path)


def _before_recovery(ledger: Ledger, record: dict[str, Any]) -> bool:
    """True when the record's window began before the recovery, so the lost ledger held it."""
    line, since = ledger.recovered(), record.get("since")
    began = parse_ts(since) if isinstance(since, str) else None
    at = parse_ts(line["at"]) if line else None
    return began is not None and at is not None and began < at


def _check_ids(ledger: Ledger, build_id: str, records_dir: Path) -> None:
    folded = build_id.casefold()
    if ledger.is_recovered(build_id):
        raise Refusal(f"build id {build_id} is already in the ledger (recovered)")
    if any(r["id"].casefold() == folded for r in ledger.reserves()):
        raise Refusal(f"build id {build_id} is already in the ledger")
    reserved = {r["id"].casefold() for r in ledger.reserves()}
    if not records_dir.is_dir():
        return
    for path in sorted(records_dir.glob("*.json")):
        if path.stem.casefold() == folded:
            raise Refusal(f"build id {build_id} is already used by a record")
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Refusal("a record file in the records directory cannot be read") from None
        if isinstance(record, dict) and record.get("schema") in BUILD_SCHEMAS:
            # A `kind`-less or `kind: build` /4 is not written by this writer: left out.
            base = _R_SUFFIX.sub("", path.stem).casefold()
            if base in reserved or ledger.is_recovered(base):
                continue
            if not _before_recovery(ledger, record):
                raise Refusal("a /3 record exists whose build id has no reserve line: stop")


def cmd_start(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    if args.arm not in ARMS:
        raise Refusal(f"arm must be one of {list(ARMS)}")
    try:
        validate_task(args.task)
    except ValueError as exc:
        raise Refusal(str(exc)) from None
    build_id = args.build_id or f"{args.task}-{args.arm}"
    check_build_id(build_id)
    cwd = check_cwd(args.cwd)
    with locked(state):
        problems, ledger = check_preconditions(state, args.projects_dir)
        if problems or ledger is None:
            raise Refusal("\n".join(problems or [DAMAGED_TEXT]))
        _check_ids(ledger, build_id, Path(args.records_dir))
        marker = read_marker(state)
        if marker is not None:
            live = RECOVERED_OPEN_TEXT if ledger.is_recovered(marker["id"]) else LIVE_MARKER_TEXT
            raise Refusal(live.format(id=marker["id"]))
        last = ledger.last_reserve()
        if last is not None and ledger.latest_settle(last["id"]) is None:
            raise Refusal(
                f"build {last['id']} has a reserve, no settle and no marker (a crash between "
                f"writes): run `build abort {last['id']} --reason <text>`"
            )
        until = _now()
        if last is not None:
            # The previous build is re-read in the working directory it ran in, not this
            # build's: each build may have a directory of its own. The projects directory is
            # still this command's, so one that differs from the last build's refuses.
            reread_window(
                state,
                last["id"],
                until,
                args.projects_dir,
                last.get("cwd", cwd),
                only_if_changes=True,
            )
            ledger = load_ledger(state)
        unmeasured = ledger.unmeasured_ids()
        if unmeasured:
            raise Refusal(UNMEASURED_TEXT.format(ids=", ".join(unmeasured)))
        cap = ledger.approval["cap_micro_usd"]
        ceiling = ledger.effective()["ceiling_micro_usd"]
        spent = ledger.spent()
        remaining = max(ceiling - spent, 0)
        if cap > ceiling - spent:
            raise Refusal(
                CEILING_TEXT.format(
                    spent=fmt_usd(spent),
                    ceiling=fmt_usd(ceiling),
                    remaining=fmt_usd(remaining),
                    cap=fmt_usd(cap),
                )
            )
        source = checkout_source()
        if source["dirty"]:
            # The scoped check, not the broad `dirty` field below: a build paid for on a tree
            # whose score could not be accepted is refused before the reserve line.
            raise Refusal(
                "the harness source is modified or unreadable, so this build's score could "
                f"not be accepted: {', '.join(source['dirty_paths'])}. Commit or revert it first."
            )
        started = _now()
        sha = _git(Path(cwd), "rev-parse", "HEAD")
        dirty_text = _git(Path(cwd), "status", "--porcelain")
        marker_obj = {
            "id": build_id,
            "task": args.task,
            "arm": args.arm,
            "started_at": _iso(started),
            "git_sha": sha,
            "dirty": None if dirty_text is None else bool(dirty_text),
            "cwd": cwd,
            "projects_dir": _resolved(args.projects_dir),
        }
        append_line(
            state,
            {
                "type": "reserve",
                "id": build_id,
                "micro_usd": cap,
                "cwd": cwd,
                "projects_dir": marker_obj["projects_dir"],
            },
        )
        _write_json_atomic(state / MARKER, marker_obj)
    print(f"started {build_id}: reserved {fmt_usd(cap)} (the per-build cap)")
    print(REVIEW_LINE)
    print(COST_COMPUTED_LINE)
    return 0


# ---- end ------------------------------------------------------------------------------------


def cmd_end(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    check_build_id(args.id, new_build=False)
    with locked(state):
        marker = read_marker(state)
        if marker is None or marker["id"] != args.id:
            raise Refusal(f"no open build {args.id}")
        if marker.get("ended_at"):
            raise Refusal(f"build {args.id} has already ended")
        marker["ended_at"] = _iso(_now())
        _write_json_atomic(state / MARKER, marker)
    print(f"ended {args.id}")
    print(STOP_SESSION_LINE)
    return 0


# ---- finish ---------------------------------------------------------------------------------


def _settle_from_record(record: dict[str, Any], reserve: int, build_id: str) -> dict[str, Any]:
    cost = record.get("metrics", {}).get(COST)
    if _is_int(cost):
        m = Measure(cost, True, None, [])
    else:
        m = Measure(None, False, record.get("not_applicable", {}).get(COST, "UNKNOWN"), [])
    return make_settle(build_id, reserve, m, record.get("since"))


def cmd_finish(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    check_build_id(args.id, new_build=False)
    if args.build_dir and args.not_accepted:
        raise Refusal("--build-dir and --not-accepted cannot be combined")
    if bool(args.build_dir) != bool(args.telemetry_dir):
        raise Refusal("--build-dir and --telemetry-dir go together")
    records_dir = Path(args.records_dir)
    record_path = records_dir / f"{args.id}.json"
    with locked(state):
        ledger = load_ledger(state)
        if ledger.is_recovered(args.id):
            raise Refusal(RECOVERED_FINISH_TEXT.format(id=args.id))
        marker = read_marker(state)
        reserve = ledger.reserve(args.id)
        if marker is None or marker["id"] != args.id:
            if record_path.exists():
                raise Refusal(f"a record for {args.id} exists and no marker: nothing to finish")
            raise Refusal(f"no open build {args.id}")
        if reserve is None:
            raise Refusal(f"build {args.id} has no reserve line: stop, ask Ramsey")
        settled = ledger.latest_settle(args.id) is not None
        if record_path.exists():
            # Resume after a crash: the record is untouched; settle if missing, then the marker.
            if not settled:
                try:
                    record = json.loads(record_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raise Refusal("the existing record cannot be read: stop, ask Ramsey") from None
                line = _settle_from_record(record, reserve["micro_usd"], args.id)
                append_line(state, line)
                _say_settle(line, reserve["micro_usd"])
            _remove_marker(state)
            print(f"resumed {args.id}: record kept as written")
            print(PRICING_LIMITS_LINE)
            print(COST_COMPUTED_LINE)
            return 0
        if settled:
            raise Refusal(
                f"build {args.id} has a settle and no record (a crashed abort): "
                f"run `build abort {args.id} --reason <text>`"
            )
        if not marker.get("ended_at"):
            raise Refusal(f"build {args.id} has not ended: run `build end {args.id}` first")
        projects_dir = Path(marker["projects_dir"])
        if not projects_dir.is_dir():
            raise Refusal(PROJECTS_DIR_TEXT)
        since = parse_ts(marker["started_at"])
        until = parse_ts(marker["ended_at"])
        if since is None or until is None:
            raise Refusal(MARKER_UNREADABLE_TEXT)
        try:
            res = read_window(projects_dir, since, until, marker["cwd"])
        except ValueError:
            raise Refusal(PROJECTS_DIR_TEXT) from None
        if (
            res.sessions == 0
            and res.first_timestamp is not None
            and not isinstance(res.tokens_by_model, str)
        ):
            # Matched records that carry no `sessionId` cannot be counted, so the one-session
            # refusal below cannot run: the window is unmeasured, the same path as zero sessions.
            res = replace(
                res,
                human_turns=reasons.NO_MATCHING_RECORDS,
                calls=reasons.NO_MATCHING_RECORDS,
                input_tokens=reasons.NO_MATCHING_RECORDS,
                output_tokens=reasons.NO_MATCHING_RECORDS,
                cache_creation_tokens=reasons.NO_MATCHING_RECORDS,
                cache_read_tokens=reasons.NO_MATCHING_RECORDS,
                tokens_by_model=reasons.NO_MATCHING_RECORDS,
            )
        if res.sessions and res.files_unreadable:
            raise Refusal(
                UNREADABLE_WINDOW_TEXT.format(
                    id=args.id, found=res.sessions, unread=res.files_unreadable
                )
            )
        if res.sessions and res.sessions != args.sessions:
            # A window is matched by time and directory, so a second session in the build's
            # directory would add its turns, tokens and cost to this build's record.
            raise Refusal(SESSIONS_TEXT.format(id=args.id, found=res.sessions, want=args.sessions))
        acceptance: dict[str, Any] | None = None
        accepted = False
        accepted_by: str | None = "none"
        failure: str | None = None
        source_before = checkout_source()
        if args.not_accepted:
            accepted_by = "operator-flag"
        elif args.build_dir:
            run = scorer if scorer is not None else harness.score_build
            try:
                # The task names its own suite: without it the harness would run every task's
                # tests against this build and find no canary at the top of the hidden directory.
                result = run(
                    args.build_dir,
                    since,
                    until,
                    marker["cwd"],
                    projects_dir,
                    args.telemetry_dir,
                    suite=marker["task"],
                )
                acceptance = result.as_record()
                accepted_by = "harness"
                if acceptance.get("canary") == "tripped":
                    acceptance["leak_response"] = LEAK_RESPONSE
                accepted = (
                    result.reason is None
                    and bool(result.passed)
                    and acceptance.get("canary") == "clean"
                )
            except Exception as exc:  # noqa: BLE001 - the scorer's failure is shown, never hidden
                failure = type(exc).__name__
                acceptance, accepted, accepted_by = None, False, "none"
        wall = int((until - since).total_seconds())
        harness_source = combine_sources(source_before, checkout_source())
        try:
            record = build_record(
                args.id,
                res,
                since,
                until,
                accepted,
                acceptance,
                {"reason": reasons.SEEDED_DEFECTS_NOT_RUN},
                task=marker["task"],
                arm=marker["arm"],
                accepted_by=accepted_by,
                wall_seconds=wall,
                harness_source=harness_source,
            )
            scan_free_text(args.id, (acceptance or {}).get("leak_response"), marker["task"])
            scan_free_text(*record["unpriced_models"])
            validate_record(record)
        except ValueError as exc:
            raise Refusal(
                f"the record did not validate; nothing written, marker kept: {exc}"
            ) from None
        records_dir.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(record_path, record)
        m = measure_result(res)
        line = make_settle(args.id, reserve["micro_usd"], m, marker["started_at"])
        append_line(state, line)
        _remove_marker(state)
    cost = fmt_usd(m.measured) if m.whole and m.measured is not None else "unmeasured"
    print(f"wrote record {args.id}.json; cost {cost}")
    _say_settle(line, reserve["micro_usd"])
    print(PRICING_LIMITS_LINE)
    print(COST_COMPUTED_LINE)
    if failure is not None:
        print(f"the scorer raised {failure}: the record says acceptance was not run")
        return 1
    return 0


# ---- abort ----------------------------------------------------------------------------------


def _aborted(state: Path, build_id: str) -> bool:
    try:
        text = (state / ABORTS).read_text(encoding="utf-8")
    except OSError:
        return False
    for raw in text.splitlines():
        try:
            if json.loads(raw).get("id") == build_id:
                return True
        except (ValueError, AttributeError):
            continue
    return False


def cmd_abort(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    check_build_id(args.id, new_build=False)
    try:
        scan_free_text(args.reason)
    except ValueError as exc:
        raise Refusal(str(exc)) from None
    records_dir = Path(args.records_dir)
    with locked(state):
        ledger = load_ledger(state)
        base = ledger.base_micro(args.id)
        recovered = ledger.is_recovered(args.id)
        if base is None:
            raise Refusal(f"build {args.id} has no reserve line")
        settled = ledger.latest_settle(args.id) is not None
        marker_path = state / MARKER
        marker: dict[str, Any] | None = None
        unreadable = False
        if marker_path.exists():
            try:
                marker = read_marker(state)
            except Refusal:
                unreadable = True
        if unreadable:
            last = ledger.last_reserve()
            # With no build reserved since a recovery, the marker is from before it.
            if last["id"] != args.id if last is not None else not recovered:
                raise Refusal(MARKER_UNREADABLE_TEXT)
            line = None
            if not settled:
                line = make_settle(args.id, base, Measure(None, False, NO_MARKER, []), None)
        elif marker is not None:
            if marker["id"] != args.id:
                raise Refusal(f"the open build is {marker['id']}, not {args.id}")
            record_path = records_dir / f"{args.id}.json"
            if record_path.exists() and not recovered:
                raise Refusal(
                    f"a record for {args.id} exists (a crashed finish): "
                    f"run `build finish {args.id}`"
                )
            line = None
            if not settled and record_path.exists():
                record = _read_json_object(record_path)
                if record is None:
                    raise Refusal("the existing record cannot be read: stop, ask Ramsey")
                line = _settle_from_record(record, base, args.id)
            elif not settled:
                since = parse_ts(marker["started_at"])
                m = (
                    measure(marker["projects_dir"], since, _now(), marker["cwd"])
                    if since is not None
                    else Measure(None, False, PROJECTS_DIR_UNREADABLE, [])
                )
                line = make_settle(args.id, base, m, marker["started_at"])
        else:
            if recovered:
                raise Refusal(RECOVERED_COUNTED_TEXT.format(id=args.id))
            if settled:
                raise Refusal(f"build {args.id} is already settled and has no marker")
            last = ledger.last_reserve()
            if last is None or last["id"] != args.id:
                raise Refusal(f"build {args.id} is not the last reserve and has no marker")
            line = make_settle(args.id, base, Measure(None, False, NO_MARKER, []), None)
        if line is not None:
            append_line(state, line)
        if not _aborted(state, args.id):
            _append(state, ABORTS, {"id": args.id, "reason": args.reason})
        if marker_path.exists():
            _remove_marker(state)
    print(f"aborted {args.id}")
    print(STOP_SESSION_LINE)
    if line is not None:
        _say_settle(line, base)
    return 0


# ---- re-read, remeasure, acknowledge --------------------------------------------------------


@dataclass
class Reread:
    skipped: bool
    measure: Measure | None
    latest: dict[str, Any]


def plan_reread(
    ledger: Ledger,
    build_id: str,
    until: datetime,
    projects_dir: str | os.PathLike[str],
    cwd: str,
    *,
    check_dirs: bool = True,
) -> Reread:
    reserve, latest = ledger.reserve(build_id), ledger.latest_settle(build_id)
    if reserve is None or latest is None:
        raise Refusal(f"build {build_id} has no settle to re-read")
    if latest["since"] is None:
        return Reread(True, None, latest)
    if check_dirs and (
        _resolved(projects_dir) != reserve["projects_dir"] or _resolved(cwd) != reserve["cwd"]
    ):
        return Reread(False, Measure(None, False, DIRS_DIFFER, []), latest)
    start = latest["closed_at"] if latest["basis"] == "operator-stated" else latest["since"]
    since = parse_ts(start)
    if since is None:
        return Reread(False, Measure(None, False, PROJECTS_DIR_UNREADABLE, []), latest)
    return Reread(False, measure(projects_dir, since, until, cwd), latest)


def quiet_after_acknowledge(plan: Reread) -> bool:
    """True when an acknowledged build's directory was read and held no record after `closed_at`.

    Ramsey's decision of 2026-12-17: that counts as zero new spend. Only for a window a person
    has already closed with a figure: on any other basis an empty window means the build itself
    was not found, and still refuses. An unreadable source, a skipped line or a record with no
    cwd has its own reason, so it never reads as quiet."""
    return (
        plan.latest["basis"] == "operator-stated"
        and plan.measure is not None
        and plan.measure.reason == reasons.NO_MATCHING_RECORDS
    )


def reread_window(
    state: Path,
    build_id: str,
    until: datetime,
    projects_dir: str | os.PathLike[str],
    cwd: str,
    *,
    only_if_changes: bool = False,
) -> bool:
    """Re-read one build's window. Appends a settle when it prices the whole window; refuses
    when it cannot (whatever the build's basis); skips a `NO_MARKER` build. Never lowers.
    A quiet window after an acknowledgement (`quiet_after_acknowledge`) is zero new spend: it
    admits and appends nothing, so `closed_at` stays and the next re-read covers it again.
    `only_if_changes` (used by `start`) appends nothing when the settle would equal what is
    already counted and would not clear an `unmeasured` state, so a `start` that is refused
    afterwards leaves the ledger as it was."""
    with locked(state):
        ledger = load_ledger(state)
        plan = plan_reread(ledger, build_id, until, projects_dir, cwd)
        if plan.skipped:
            return False
        if quiet_after_acknowledge(plan):
            return False
        m = plan.measure
        if m is None or not m.whole or m.measured is None:
            raise Refusal(REREAD_TEXT.format(id=build_id))
        latest, largest = plan.latest, ledger.largest(build_id)
        if only_if_changes:
            if latest["basis"] == "operator-stated":
                if m.measured == 0:
                    return False
            elif m.measured <= largest and latest["basis"] != "unmeasured":
                return False
        if latest["basis"] == "operator-stated":
            line = {
                "type": "settle",
                "id": build_id,
                "micro_usd": largest + m.measured,
                "measured_micro_usd": latest["measured_micro_usd"],
                "basis": "operator-stated",
                "since": latest["since"],
                "closed_at": _iso(until),
            }
        else:
            line = {
                "type": "settle",
                "id": build_id,
                "micro_usd": max(largest, m.measured),
                "measured_micro_usd": m.measured,
                "basis": "remeasured",
                "since": latest["since"],
            }
        if "reason" in latest and line["basis"] == "operator-stated":
            line["reason"] = latest["reason"]
        append_line(state, line)
    return True


def cmd_remeasure(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    check_build_id(args.id, new_build=False)
    until = parse_ts(args.until)
    if until is None:
        raise Refusal("--until must be an ISO timestamp with a UTC offset")
    cwd = _resolved(args.cwd)
    with locked(state):
        ledger = load_ledger(state)
        if ledger.is_recovered(args.id):
            raise Refusal(
                f"build {args.id} was recovered, so its window cannot be re-read: if it is "
                f"unmeasured, Ramsey runs `build acknowledge {args.id} --usd <N>` at a terminal"
            )
        last = ledger.last_reserve()
        if ledger.latest_settle(args.id) is None:
            raise Refusal(f"build {args.id} has no settle to re-read")
        if last is None or last["id"] != args.id:
            raise Refusal(
                f"build {args.id} is not the last reserved build, so its window would overlap a "
                f"later one: Ramsey runs `build acknowledge {args.id} --usd <N>` at a terminal"
            )
        changed = reread_window(state, args.id, until, args.projects_dir, cwd)
        if changed:
            print(f"re-measured {args.id}: settle {fmt_usd(load_ledger(state).largest(args.id))}")
        elif ledger.latest_settle(args.id)["since"] is None:
            print(f"{args.id} has no window to re-read (NO_MARKER)")
        else:
            print(f"{args.id}: no new spend since it was acknowledged; nothing appended")
    return 0


def cmd_acknowledge(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    check_build_id(args.id, new_build=False)
    _require_tty(stdin, "acknowledge")
    figure = _figure(args.usd, "figure")
    with locked(state):
        ledger = load_ledger(state)
        reserve, latest = ledger.reserve(args.id), ledger.latest_settle(args.id)
        base = ledger.base_micro(args.id)
        if base is None or latest is None:
            raise Refusal(f"build {args.id} has no settle to acknowledge")
        if latest["basis"] != "unmeasured":
            last = ledger.last_reserve()
            if reserve is None or last is None or last["id"] != args.id:
                raise Refusal(f"build {args.id} is neither unmeasured nor the last build")
            plan = plan_reread(
                ledger, args.id, _now(), reserve["projects_dir"], reserve["cwd"], check_dirs=False
            )
            if plan.skipped or (plan.measure is not None and plan.measure.whole):
                raise Refusal(
                    f"build {args.id} can be priced from its window: run `build remeasure "
                    f"{args.id} --until <iso> --projects-dir <p> --cwd <repo>`"
                )
        bound = latest["measured_micro_usd"]
        if bound is not None and figure < bound:
            raise Refusal(f"the figure is below the stored lower bound of {fmt_usd(bound)}")
        _typed_back(stdin, "figure", figure)
        now = _now()
        line: dict[str, Any] = {
            "type": "settle",
            "id": args.id,
            "micro_usd": max(base, figure, ledger.largest(args.id)),
            "measured_micro_usd": bound,
            "basis": "operator-stated",
            "since": latest["since"],
            "closed_at": _iso(now),
        }
        if "reason" in latest:
            line["reason"] = latest["reason"]
        append_line(state, line)
    print(
        f"operator-stated: {fmt_usd(figure)} (typed, trusted, not checked); counted {fmt_usd(line['micro_usd'])}"
    )
    return 0


# ---- amend and repair -----------------------------------------------------------------------


def _say_recovered(ledger: Ledger, new_ceiling: int | None) -> None:
    """What a raise after a recovery gives, and what the recovery could not read."""
    line = ledger.recovered()
    if line is None:
        return
    spent = ledger.spent()
    print(
        f"this ledger was recovered: counted {fmt_usd(spent)}, of which {fmt_usd(line['micro_usd'])} "
        f"at the recovery; {line['unread_lines']} ledger lines and {len(line['unread_sources'])} "
        "other places could not be read, so lost spend above the counted amount is not known"
    )
    if new_ceiling is not None:
        room, cap = max(new_ceiling - spent, 0), ledger.approval["cap_micro_usd"]
        tail = "" if room >= cap else f": below the cap of {fmt_usd(cap)}, so no build starts"
        print(f"the new ceiling gives {fmt_usd(room)} of room to spend{tail}")


def cmd_amend(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    _require_tty(stdin, "amend")
    if args.ceiling_usd is None and not args.restamp_price_date and args.estimate_id is None:
        raise Refusal(
            "amend needs at least one of --ceiling-usd, --restamp-price-date, --estimate-id"
        )
    with locked(state):
        ledger = load_ledger(state)
        eff = ledger.effective()
        ceiling, date_, est_id = (
            eff["ceiling_micro_usd"],
            eff["price_table_date"],
            eff["estimate_id"],
        )
        new_ceiling = None
        if args.ceiling_usd is not None:
            new_ceiling = _figure(args.ceiling_usd, "ceiling")
            if new_ceiling <= ceiling:
                raise Refusal(
                    f"the ceiling can only go up: it is {fmt_usd(ceiling)}; equal or lower refuses"
                )
        if args.restamp_price_date and date_ == prices.SOURCE_DATE:
            raise Refusal("the price table date already equals the table's: nothing to restamp")
        if args.estimate_id is not None and read_estimate(state, args.estimate_id) is None:
            raise Refusal(f"estimate {args.estimate_id} is missing or unpriced")
        _say_recovered(ledger, new_ceiling)
        if new_ceiling is not None:
            print(f"ceiling {fmt_usd(ceiling)} -> {fmt_usd(new_ceiling)}")
            _typed_back(stdin, "ceiling", new_ceiling)
            ceiling = new_ceiling
        if args.restamp_price_date:
            print(f"price table date {date_} -> {prices.SOURCE_DATE}")
            print("check the vendor prices before restamping: the table is not re-verified here")
            typed = _ask(stdin, "type the new price table date again to confirm:")
            if typed != prices.SOURCE_DATE:
                raise Refusal("the typed date does not match: nothing written")
            date_ = prices.SOURCE_DATE
        if args.estimate_id is not None:
            est_id = args.estimate_id
        append_line(
            state,
            {
                "type": "amend",
                "at": _iso(_now()),
                "ceiling_micro_usd": ceiling,
                "price_table_date": date_,
                "estimate_id": est_id,
            },
        )
    print("amended: every earlier line is kept; spend is not reset; the cap is unchanged")
    return 0


def cmd_repair(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    _require_tty(stdin, "repair")
    with locked(state):
        approval = read_approval(state)
        try:
            data = (state / LEDGER).read_bytes()
        except OSError:
            raise LedgerDamaged() from None
        if not data or data.endswith(b"\n"):
            raise LedgerDamaged()
        cut = data.rfind(b"\n") + 1
        prefix = data[:cut]
        parse_ledger_bytes(prefix, approval)  # any other damage refuses: ask Ramsey
        dropped = len(data) - cut
        print(f"this drops {dropped} bytes: one unterminated final line; every earlier line stays")
        print(REPAIR_MEANING)
        typed = _ask(stdin, "type the number of bytes again to confirm:")
        if typed != str(dropped):
            raise Refusal("the typed byte count does not match: nothing written")
        fd = os.open(state / LEDGER, os.O_WRONLY)
        try:
            os.ftruncate(fd, cut)
            os.fsync(fd)
        finally:
            os.close(fd)
        append_line(state, {"type": "repair", "at": _iso(_now()), "dropped_bytes": dropped})
    print(f"repaired: dropped {dropped} bytes")
    return 0


# ---- recover --------------------------------------------------------------------------------


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _priced_records(records_dir: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The /3 records by file name, and the names of what is there but cannot be read."""
    records: dict[str, dict[str, Any]] = {}
    unread: list[str] = []
    try:
        paths = sorted(p for p in records_dir.iterdir() if p.suffix == ".json")
    except FileNotFoundError:
        return records, unread
    except OSError:
        return records, ["records directory"]
    for path in paths:
        record = _read_json_object(path)
        if record is None:
            unread.append(f"record {path.name}")
        elif record.get("schema") in BUILD_SCHEMAS:
            records[path.name] = record
    return records, unread


class _Evidence:
    """What is left of a lost ledger. Every rule here may only raise the counted amount."""

    def __init__(self, approval: dict[str, Any]) -> None:
        self.cap: int = approval["cap_micro_usd"]
        self.floors: list[int] = [approval["ceiling_micro_usd"]]
        self.amounts: dict[str, int] = {}
        self.unread_lines = 0
        self.read: list[str] = []
        self.unread: list[str] = []
        self._seen: list[bytes] = []

    def add(self, build_id: str, micro: int = 0) -> None:
        key = build_id.casefold()
        self.amounts[key] = max(self.cap, micro, self.amounts.get(key, 0))

    def ledger_file(self, name: str, data: bytes) -> None:
        if data in self._seen:
            return  # a copy kept by a recovery that crashed before it replaced the ledger
        self._seen.append(data)
        self.read.append(name if data else f"{name} (empty)")
        raws = data.split(b"\n")
        if raws[-1] == b"":
            raws.pop()
        lines, unread = [], 0
        for raw in raws:
            try:
                lines.append(_check_line(json.loads(raw.decode("utf-8"))))
            except (ValueError, RecursionError, LedgerDamaged):
                unread += 1
        self.unread_lines += unread
        own: dict[str, int] = {}
        earlier: set[str] = set()
        recovered: list[int] = []
        for ln in lines:
            if ln["type"] in ("header", "amend"):
                self.floors.append(ln["ceiling_micro_usd"])
            elif ln["type"] == "recovered":
                recovered.append(ln["micro_usd"])
                earlier.update(ln["ids"])
                for build_id in ln["ids"]:
                    self.add(build_id)
            elif ln["type"] in ("reserve", "settle"):
                self.add(ln["id"], ln["micro_usd"])
                key = ln["id"].casefold()
                own[key] = max(own.get(key, 0), ln["micro_usd"])
        if recovered:
            # What this file itself counted: later builds and settles came on top.
            later = sum(v if k in earlier else max(v, self.cap) for k, v in own.items())
            self.floors.append(max(recovered) + later + unread * self.cap)

    def total(self) -> int:
        return sum(self.amounts.values()) + self.unread_lines * self.cap

    def counted(self) -> int:
        return max(*self.floors, self.total())


def _gather(
    state: Path, approval: dict[str, Any], ledger_data: bytes | None, records_dir: Path
) -> _Evidence:
    ev = _Evidence(approval)
    if ledger_data:
        ev.ledger_file(LEDGER, ledger_data)
    else:
        ev.unread.append(f"{LEDGER} ({'missing' if ledger_data is None else 'empty'})")
    for path in sorted(state.iterdir()):
        if path.name.startswith(KEPT_LEDGER):
            try:
                ev.ledger_file(path.name, path.read_bytes())
            except OSError:
                ev.unread.append(path.name)
        elif path.name == MARKER or path.name.startswith(KEPT_MARKER):
            marker = _read_json_object(path)
            if marker is not None and isinstance(marker.get("id"), str):
                ev.add(marker["id"])
                ev.read.append(path.name)
            else:
                ev.unread.append(path.name)
        elif path.name == ABORTS:
            _gather_aborts(ev, path)
    records, unread = _priced_records(records_dir)
    if not records_dir.exists():
        ev.unread.append("records directory (missing)")
    elif "records directory" not in unread:
        ev.read.append(f"records directory ({len(records)} priced records)")
    ev.unread.extend(unread)
    for name, record in records.items():
        metrics = record.get("metrics")
        cost = metrics.get(COST) if isinstance(metrics, dict) else None
        ev.add(_R_SUFFIX.sub("", Path(name).stem), cost if _is_int(cost) else 0)
    return ev


def _gather_aborts(ev: _Evidence, path: Path) -> None:
    try:
        raws = [raw for raw in path.read_bytes().split(b"\n") if raw.strip()]
    except OSError:
        ev.unread.append(path.name)
        return
    unread = 0
    for raw in raws:
        try:
            build_id = json.loads(raw.decode("utf-8")).get("id")
        except (ValueError, RecursionError, AttributeError):
            build_id = None
        if isinstance(build_id, str):
            ev.add(build_id)
        else:
            unread += 1
    ev.read.append(path.name)
    if unread:
        ev.unread.append(f"{path.name} ({unread} lines)")


def _say_evidence(ev: _Evidence, counted: int, approval: dict[str, Any]) -> None:
    print(f"read: {', '.join(ev.read) or 'nothing'}")
    print(f"there but not readable: {', '.join(ev.unread) or 'nothing'}")
    print(f"builds found: {len(ev.amounts)}")
    for build_id, micro in sorted(ev.amounts.items()):
        print(f"  {ascii(build_id)[1:-1]}: {fmt_usd(micro)} (at least the cap)")
    print(
        f"ledger lines that cannot be read: {ev.unread_lines}, counted at one cap each; any of "
        "them may have been a raise of the ceiling or a build that cost more than the cap"
    )
    print(
        f"sum of the evidence {fmt_usd(ev.total())}; counted as spent {fmt_usd(counted)}, which is "
        "never less than the whole ceiling"
    )
    print(
        f"the approval's ceiling {fmt_usd(approval['ceiling_micro_usd'])} and price table date "
        f"{approval.get('price_table_date')} apply again; earlier amendments do not"
    )
    print(
        "no build can start until Ramsey runs `build amend --ceiling-usd <N>` with a ceiling "
        "above the counted amount by at least one cap"
    )


def _replace_ledger(state: Path, data: bytes, stamp: str) -> None:
    tmp = state / f".recover-tmp-{stamp}-{os.getpid()}"
    failed = "the new ledger could not be written; the damaged one is as it was: run this again"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        raise Refusal(failed) from None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, state / LEDGER)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise Refusal(failed) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(state)


def _damaged_bytes(state: Path, approval: dict[str, Any]) -> bytes | None:
    """The damaged ledger's bytes (None when missing); refuses when recovery is not the fix."""
    try:
        data = (state / LEDGER).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise Refusal(
            "the ledger is there but cannot be opened, so it may be whole: fix access to it "
            "first; nothing written"
        ) from None
    healthy = repairable = False
    try:
        parse_ledger_bytes(data, approval)
        healthy = True
    except LedgerDamaged as exc:
        if exc.torn:
            try:
                parse_ledger_bytes(data[: data.rfind(b"\n") + 1], approval)
                repairable = True
            except LedgerDamaged:
                pass
    if healthy:
        raise Refusal("the ledger is readable: there is nothing to recover")
    if repairable:
        raise Refusal(TORN_TEXT)
    return data


def cmd_recover(args: argparse.Namespace, state: Path, stdin: Any, scorer: Any) -> int:
    _require_tty(stdin, "recover")
    typed_count = None if args.counted_usd is None else _figure(args.counted_usd, "counted amount")
    with locked(state):
        approval = read_approval(state)
        data = _damaged_bytes(state, approval)
        ev = _gather(state, approval, data, Path(args.records_dir))
        counted = ev.counted()
        if typed_count is not None:
            if typed_count < counted:
                raise Refusal(
                    f"the counted amount can only be higher than what was found: {fmt_usd(counted)}"
                )
            counted = typed_count
        now = _now()
        stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        marker, marker_bad = None, False
        try:
            marker = read_marker(state)
        except Refusal:
            marker_bad = True
        kept_marker = state / f"{KEPT_MARKER}{stamp}.json"
        kept_ledger = state / f"{KEPT_LEDGER}{stamp}.jsonl"
        keep = [
            p for p, want in ((kept_marker, marker_bad), (kept_ledger, data is not None)) if want
        ]
        if any(os.path.lexists(p) for p in keep):
            raise Refusal("a kept file with this timestamp exists: run it again; nothing written")
        header = {
            "type": "header",
            "approved_at": approval["approved_at"],
            "ceiling_micro_usd": approval["ceiling_micro_usd"],
            "cap_micro_usd": approval["cap_micro_usd"],
        }
        line = {
            "type": "recovered",
            "at": _iso(now),
            "micro_usd": counted,
            "evidence_micro_usd": ev.total(),
            "ids": sorted(ev.amounts),
            "unread_lines": ev.unread_lines,
            "unread_sources": ev.unread,
            "kept": [p.name for p in keep],
        }
        new = "".join(json.dumps(ln, sort_keys=True) + "\n" for ln in (header, line)).encode()
        parse_ledger_bytes(new, approval)  # never replace a damaged ledger with another one
        _say_evidence(ev, counted, approval)
        print(
            "close every build session now: what one spends after this is never measured and "
            "never counted"
        )
        if _ask(stdin, "type stopped when every build session is closed:") != "stopped":
            raise Refusal("not confirmed as stopped: nothing written")
        _typed_back(stdin, "counted amount", counted)
        if marker_bad:
            os.rename(state / MARKER, kept_marker)
            print(f"the unreadable build marker is kept as {kept_marker.name}")
            print(STOP_SESSION_LINE)
        if data is not None:
            try:
                os.link(state / LEDGER, kept_ledger)
            except OSError:
                raise Refusal(
                    "the damaged ledger could not be kept under a second name, so it was not "
                    "replaced: stop, ask Ramsey"
                ) from None
        _fsync_dir(state)  # the kept names are on disk before the old one is replaced
        _replace_ledger(state, new, stamp)
    print(f"recovered: counted {fmt_usd(counted)}; no build can start until the ceiling is raised")
    if marker is not None:
        print(RECOVERED_OPEN_TEXT.format(id=marker["id"]))
    return 0


# ---- command line ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state-dir", default=None, help=f"tests only; else {STATE_ENV}")
    parser = argparse.ArgumentParser(
        prog="python -m tools.benchmark.build", description="Build markers and the spend ledger."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func: Callable[..., int]) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common])
        p.set_defaults(func=func)
        return p

    p = add("preflight", cmd_preflight)
    p.add_argument("--projects-dir", default=None)
    p = add("approve", cmd_approve)
    p.add_argument("--ceiling-usd", required=True)
    p.add_argument("--cap-usd", required=True)
    p.add_argument("--estimate-id", required=True)
    p.add_argument("--records-dir", default=str(DEFAULT_OUT_DIR))
    p = add("start", cmd_start)
    p.add_argument("task")
    p.add_argument("arm")
    p.add_argument("--projects-dir", required=True)
    p.add_argument("--cwd", required=True)
    p.add_argument("--build-id", default=None)
    p.add_argument("--records-dir", default=str(DEFAULT_OUT_DIR))
    p = add("end", cmd_end)
    p.add_argument("id")
    p = add("finish", cmd_finish)
    p.add_argument("id")
    p.add_argument("--not-accepted", action="store_true")
    p.add_argument("--build-dir", default=None)
    p.add_argument("--telemetry-dir", default=None)
    p.add_argument("--records-dir", default=str(DEFAULT_OUT_DIR))
    p.add_argument(
        "--sessions",
        type=int,
        default=1,
        help="how many sessions the build ran as; finish refuses when the window holds another count",
    )
    p = add("abort", cmd_abort)
    p.add_argument("id")
    p.add_argument("--reason", required=True)
    p.add_argument("--records-dir", default=str(DEFAULT_OUT_DIR))
    p = add("remeasure", cmd_remeasure)
    p.add_argument("id")
    p.add_argument("--until", required=True)
    p.add_argument("--projects-dir", required=True)
    p.add_argument("--cwd", required=True)
    p = add("acknowledge", cmd_acknowledge)
    p.add_argument("id")
    p.add_argument("--usd", required=True)
    p = add("amend", cmd_amend)
    p.add_argument("--ceiling-usd", default=None)
    p.add_argument("--restamp-price-date", action="store_true")
    p.add_argument("--estimate-id", default=None)
    add("repair", cmd_repair)
    p = add("recover", cmd_recover)
    p.add_argument("--counted-usd", default=None)
    p.add_argument("--records-dir", default=str(DEFAULT_OUT_DIR))
    return parser


def main(
    argv: list[str] | None = None, *, stdin: Any = None, scorer: Callable[..., Any] | None = None
) -> int:
    args = _parser().parse_args(argv)
    try:
        state = resolve_state_dir(args.state_dir)
        return args.func(args, state, stdin if stdin is not None else sys.stdin, scorer)
    except Refusal as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
