"""The capped, ledgered runner for the D1 eval: three arms, one cap, one ledger.

This module never imports the Anthropic SDK and never spends by itself. The model call is an
injected callable, so every path here is tested against fakes. The real `claude -p` adapter is
not built in this slice; with `--approve-spend` and no adapter the CLI exits 2.

The rule that matters most is the post-call rule (`run_arm`, "one post-call rule"): once a call
has been paid for, the runner records the cost, saves the response and writes a sidecar, in that
order, whatever else goes wrong. Nothing after a call raises out of `run_arm`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from eval_cases import Case
from eval_sidecar import (
    ARM_TOOLS,
    ARMS,
    LEDGER_NAME,
    TRANSCRIPT_SUFFIX,
    SidecarError,
    build_refused_sidecar,
    build_sidecar,
    load_sidecar,
    parse_aware,
    parse_query_lines,
    sidecar_path,
    write_sidecar,
)

__all__ = ["ARMS", "ARM_TOOLS"]


class RunnerRefused(ValueError):  # noqa: N818 - the plan's name
    """Anything unreadable, missing, malformed or over the cap, found before a call is made."""


# ---------------------------------------------------------------------------
# Prices, cap, cost
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Price:
    model: str
    as_of: str
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float | None
    cache_write_per_mtok: float | None
    context_limit_tokens: int
    max_output_tokens: int
    max_turns: int
    max_retries: int


@dataclass(frozen=True)
class ModelRequest:
    arm: str
    case_id: str
    prompt: str
    model: str
    tools: tuple[str, ...]
    max_output_tokens: int


@dataclass(frozen=True)
class ModelResponse:
    text: str
    model: str
    transcript: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    retries: int = 0


ModelCall = Callable[[ModelRequest], ModelResponse]
LogReader = Callable[[datetime, datetime], list[dict[str, Any]]]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


_PRICE_REQUIRED = (
    "model",
    "as_of",
    "input_per_mtok",
    "output_per_mtok",
    "context_limit_tokens",
    "max_output_tokens",
    "max_turns",
    "max_retries",
)
_PRICE_OPTIONAL = ("cache_read_per_mtok", "cache_write_per_mtok")


def load_prices(path: Path | None) -> Price:
    """Read the operator's price and limits file. No price is ever baked in (FA-009)."""
    if path is None:
        raise RunnerRefused("no prices file given (--prices)")

    def bad(reason: str) -> RunnerRefused:
        return RunnerRefused(f"prices file unreadable or invalid: {reason}")

    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise bad(str(exc)) from exc
    if not isinstance(raw, dict):
        raise bad("not a JSON object")
    missing = [k for k in _PRICE_REQUIRED if k not in raw]
    if missing:
        raise bad(f"missing key(s): {', '.join(missing)}")
    unknown = sorted(set(raw) - set(_PRICE_REQUIRED) - set(_PRICE_OPTIONAL))
    if unknown:
        raise bad(f"unknown key(s): {', '.join(unknown)}")
    if not isinstance(raw["model"], str) or not raw["model"].strip():
        raise bad("model must be a non-empty string")
    try:
        if not isinstance(raw["as_of"], str):
            raise ValueError
        date.fromisoformat(raw["as_of"])
    except ValueError:
        raise bad("as_of must be an ISO date (YYYY-MM-DD)") from None
    for key in ("input_per_mtok", "output_per_mtok"):
        if not _is_number(raw[key]) or raw[key] <= 0:
            raise bad(f"{key} must be a finite number > 0")
    for key in _PRICE_OPTIONAL:
        value = raw.get(key)
        if value is not None and (not _is_number(value) or value <= 0):
            raise bad(f"{key} must be a finite number > 0 when present")
    for key in ("context_limit_tokens", "max_output_tokens", "max_turns"):
        if isinstance(raw[key], bool) or not isinstance(raw[key], int) or raw[key] <= 0:
            raise bad(f"{key} must be an int > 0")
    if (
        isinstance(raw["max_retries"], bool)
        or not isinstance(raw["max_retries"], int)
        or raw["max_retries"] < 0
    ):
        raise bad("max_retries must be an int >= 0")
    return Price(
        model=raw["model"],
        as_of=raw["as_of"],
        input_per_mtok=float(raw["input_per_mtok"]),
        output_per_mtok=float(raw["output_per_mtok"]),
        cache_read_per_mtok=raw.get("cache_read_per_mtok"),
        cache_write_per_mtok=raw.get("cache_write_per_mtok"),
        context_limit_tokens=raw["context_limit_tokens"],
        max_output_tokens=raw["max_output_tokens"],
        max_turns=raw["max_turns"],
        max_retries=raw["max_retries"],
    )


def parse_cap(raw: str | float | None) -> float:
    if raw is None:
        raise RunnerRefused("no cap given (--cap-usd)")
    try:
        if isinstance(raw, bool):
            raise ValueError
        value = float(raw)
    except (TypeError, ValueError):
        raise RunnerRefused(f"cap must be a finite number > 0: {raw}") from None
    if not math.isfinite(value) or value <= 0:
        raise RunnerRefused(f"cap must be a finite number > 0: {raw}")
    return value


def reservation_usd(price: Price) -> float:
    """The worst case one call can cost under the operator's own limits.

    Context tokens are priced at the dearest of the three input-side prices, so a dearer cache
    write cannot make the reservation too small. It is only as good as the file's limits: an
    adapter that exceeds them is caught after the fact by the post-settle stop, not prevented.
    """
    ctx = max(
        price.input_per_mtok, price.cache_write_per_mtok or 0.0, price.cache_read_per_mtok or 0.0
    )
    per_turn = price.context_limit_tokens * ctx + price.max_output_tokens * price.output_per_mtok
    return (1 + price.max_retries) * price.max_turns * per_turn / 1_000_000


def post_settle_stop(
    total_usd: float,
    cap_usd: float,
    cost_usd: float | None,
    reservation_usd: float,
    refused: bool,
) -> str | None:
    """Why the run stops after a call, or None. Precedence is fixed (R5)."""
    if cost_usd is not None and cost_usd > reservation_usd:
        return "reservation_exceeded"
    if refused:
        return "refused"
    if total_usd > cap_usd:
        return "cap_exceeded"
    return None


def _count_ok(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def cost_usd(price: Price, resp: ModelResponse) -> float:
    """Cost of one response, computed in code from the counts the adapter reports."""
    if resp.model != price.model:
        raise RunnerRefused(
            f"response model {resp.model!r} is not the priced model {price.model!r}"
        )
    counts = {
        "input_tokens": resp.input_tokens,
        "output_tokens": resp.output_tokens,
        "cache_read_tokens": resp.cache_read_tokens,
        "cache_write_tokens": resp.cache_write_tokens,
    }
    for name, value in counts.items():
        if not _count_ok(value):
            raise RunnerRefused(f"{name} must be an int >= 0, got {value!r}")
    if resp.cache_read_tokens and price.cache_read_per_mtok is None:
        raise RunnerRefused(
            "cache_read_tokens reported but the prices file has no cache_read price"
        )
    if resp.cache_write_tokens and price.cache_write_per_mtok is None:
        raise RunnerRefused(
            "cache_write_tokens reported but the prices file has no cache_write price"
        )
    total = (
        resp.input_tokens * price.input_per_mtok
        + resp.output_tokens * price.output_per_mtok
        + resp.cache_read_tokens * (price.cache_read_per_mtok or 0.0)
        + resp.cache_write_tokens * (price.cache_write_per_mtok or 0.0)
    )
    return total / 1_000_000


# ---------------------------------------------------------------------------
# The retrieval-log reader
# ---------------------------------------------------------------------------


def make_log_reader(path: Path | None) -> LogReader:
    """A reader over the Librarian's live `retrieval.jsonl`.

    Rows with a missing, naive or unparseable `ts` cannot be placed in a window, so they are
    returned with every read: gate 8 then fails the case ("foreign or untimed log row"). Dropping
    them here would let a degraded or foreign row pass the gates unseen. Exactly one trailing line with no newline (a partial write in flight) is ignored;
    any other line that is not a JSON object raises. The rotated `.1` file is not read.
    """
    if path is None:
        raise RunnerRefused("no retrieval log given")
    path = Path(path)
    if not path.is_file():
        raise RunnerRefused(f"retrieval log unreadable: {path}")

    def read(start: datetime, end: datetime) -> list[dict[str, Any]]:
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise RunnerRefused(f"retrieval log unreadable: {exc}") from exc
        pieces = data.split(b"\n")
        pieces = pieces[:-1]  # the text after the last newline: empty, or one partial line
        rows: list[dict[str, Any]] = []
        for number, piece in enumerate(pieces, start=1):
            try:
                row = json.loads(piece)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RunnerRefused(f"retrieval log line {number} is not JSON: {exc}") from exc
            if not isinstance(row, dict):
                raise RunnerRefused(f"retrieval log line {number} is not a JSON object")
            ts = parse_aware(row.get("ts"))
            if ts is None or start <= ts <= end:
                rows.append(row)
        return rows

    return read


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


# Descriptions of the tools an arm offers. None are held in this repo (the retrieval tools are
# served elsewhere), so this is empty unless an adapter registers them; a description that is
# registered is part of the settings fingerprint, so a changed one refuses a resume.
TOOL_DESCRIPTIONS: dict[str, str] = {}
_PROMPTS_SOURCE = Path(__file__).resolve().parent / "eval_prompts.py"


def _canonical_sha256(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def prompt_sha256(case: Case) -> str:
    """The hash of one case's prompt, written on every reserve line for that case."""
    return hashlib.sha256(case.prompt.encode()).hexdigest()


def settings_fingerprint(price: Price, arm: str) -> dict[str, Any]:
    """What a resume must not change: model, rates, limits, the judge/response prompt source
    and, under `tools`, the arm's tool names with their descriptions. Not the cap, not `as_of`
    (raising a cap to continue after a `cap` stop is the point of `--resume-after-stop`)."""
    try:
        prompts = hashlib.sha256(_PROMPTS_SOURCE.read_bytes()).hexdigest()
    except OSError as exc:
        raise RunnerRefused(f"prompt source unreadable: {exc}") from exc
    return {
        "model": price.model,
        "input_per_mtok": price.input_per_mtok,
        "output_per_mtok": price.output_per_mtok,
        "cache_read_per_mtok": price.cache_read_per_mtok,
        "cache_write_per_mtok": price.cache_write_per_mtok,
        "max_output_tokens": price.max_output_tokens,
        "max_turns": price.max_turns,
        "max_retries": price.max_retries,
        "context_limit_tokens": price.context_limit_tokens,
        "prompts_sha256": prompts,
        "tools": _canonical_sha256([[t, TOOL_DESCRIPTIONS.get(t, "")] for t in ARM_TOOLS[arm]]),
    }


class Ledger:
    """`<root>/ledger.jsonl`, append-only, fsynced after each line. One per run, all arms."""

    def __init__(
        self,
        root: Path,
        run_id: str,
        lines: list[dict[str, Any]],
        existed: bool,
        settings: dict[str, Any] | None = None,
    ) -> None:
        self.root = root
        self._settings = settings
        self.path = root / LEDGER_NAME
        self.run_id = run_id
        self._lines = lines
        self._existed = existed

    @classmethod
    def open(
        cls,
        root: Path,
        *,
        resume_after_stop: bool = False,
        settings: dict[str, Any] | None = None,
    ) -> Ledger:
        """`settings` is the global fingerprint: written in a new ledger's start line and, when
        given, compared with an existing one's before a resume is allowed."""
        path = root / LEDGER_NAME
        if not path.exists():
            return cls(root, uuid.uuid4().hex, [], existed=False, settings=settings)

        def invalid(reason: str) -> RunnerRefused:
            return RunnerRefused(f"ledger unreadable or invalid: {reason}")

        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError) as exc:
            raise invalid(str(exc)) from exc
        lines: list[dict[str, Any]] = []
        for number, raw in enumerate(text.splitlines(), start=1):
            try:
                row = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise invalid(f"line {number} is not JSON: {exc}") from exc
            if not isinstance(row, dict):
                raise invalid(f"line {number} is not a JSON object")
            lines.append(row)
        if (
            not lines
            or lines[0].get("kind") != "start"
            or not isinstance(lines[0].get("run_id"), str)
        ):
            raise invalid("first line is not a start line with a run_id")
        run_id = lines[0]["run_id"]
        unsettled: dict[tuple[Any, Any], int] = {}
        for number, row in enumerate(lines, start=1):
            kind = row.get("kind")
            if kind not in ("start", "reserve", "settle", "stop"):
                raise invalid(f"line {number} has unknown kind {kind!r}")
            if kind == "start" and number != 1:
                raise invalid(f"line {number} is a second start line")
            if row.get("run_id") != run_id:
                raise invalid(f"line {number} has a different run_id")
            if kind == "stop" and not isinstance(row.get("stop"), str):
                raise invalid(f"line {number} is a stop line without a string stop")
            if kind in ("reserve", "settle"):
                usd = row.get("usd")
                if not _is_number(usd) or usd < 0:
                    raise invalid(f"line {number} has a bad usd amount")
                key = (row.get("arm"), row.get("case_id"))
                if kind == "reserve":
                    unsettled[key] = unsettled.get(key, 0) + 1
                else:
                    if not unsettled.get(key):
                        raise invalid(f"line {number} is a settle with no reserve")
                    unsettled[key] -= 1
        if settings is not None:
            recorded = lines[0].get("settings")
            if not isinstance(recorded, dict):
                raise RunnerRefused("ledger has no settings fingerprint")
            changed = sorted(
                k for k in set(recorded) | set(settings) if recorded.get(k) != settings.get(k)
            )
            if changed:
                raise RunnerRefused(f"settings changed since the run started: {', '.join(changed)}")
        last = lines[-1]
        if last["kind"] == "stop" and not resume_after_stop:
            raise RunnerRefused(
                f"ledger ends with a stop ({last['stop']}); rerun with --resume-after-stop"
            )
        return cls(root, run_id, lines, existed=True, settings=settings)

    def total_usd(self) -> float:
        """Settles at their amount, plus each reserve that was never settled."""
        total = 0.0
        pending: dict[tuple[Any, Any], list[float]] = {}
        for row in self._lines:
            key = (row.get("arm"), row.get("case_id"))
            if row["kind"] == "reserve":
                pending.setdefault(key, []).append(float(row["usd"]))
            elif row["kind"] == "settle":
                total += float(row["usd"])
                pending[key].pop(0)
        return total + sum(sum(v) for v in pending.values())

    def ensure_started(self) -> None:
        if self._existed:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        self._existed = True
        row: dict[str, Any] = {"kind": "start", "run_id": self.run_id, "ts": _utc_now()}
        if self._settings is not None:
            row["settings"] = self._settings
        self._append(row)

    def check_resume(self, arm: str, tools: str, prompts: dict[str, str]) -> None:
        """Refuse when this arm's tools, or any case's prompt, differ from what a reserve line
        already in this ledger recorded. Rows without the field (older ones) are not compared."""
        for row in self._lines:
            if row.get("kind") != "reserve":
                continue
            if row.get("arm") == arm and row.get("tools") not in (None, tools):
                raise RunnerRefused("settings changed since the run started: tools")
            case_id = row.get("case_id")
            recorded = row.get("prompt_sha256")
            if recorded is not None and case_id in prompts and prompts[case_id] != recorded:
                raise RunnerRefused(f"prompt changed for {case_id}")

    def _append(self, row: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._lines.append(row)

    def reserve(
        self,
        arm: str,
        case_id: str,
        usd: float,
        *,
        prompt_sha256: str | None = None,
        tools: str | None = None,
    ) -> None:
        self.ensure_started()
        row: dict[str, Any] = {
            "kind": "reserve",
            "run_id": self.run_id,
            "arm": arm,
            "case_id": case_id,
            "usd": usd,
            "ts": _utc_now(),
        }
        if prompt_sha256 is not None:
            row["prompt_sha256"] = prompt_sha256
        if tools is not None:
            row["tools"] = tools
        self._append(row)

    def settle(
        self,
        arm: str,
        case_id: str,
        usd: float,
        resp_summary: dict[str, Any] | None = None,
        *,
        estimated: bool = False,
    ) -> None:
        row: dict[str, Any] = {
            "kind": "settle",
            "run_id": self.run_id,
            "arm": arm,
            "case_id": case_id,
            "usd": usd,
            "ts": _utc_now(),
        }
        if resp_summary:
            row["response"] = resp_summary
        if estimated:
            row["estimated"] = True
        self.ensure_started()
        self._append(row)

    def stop(self, arm: str, reason: str) -> None:
        self.ensure_started()
        self._append(
            {"kind": "stop", "run_id": self.run_id, "arm": arm, "stop": reason, "ts": _utc_now()}
        )


# ---------------------------------------------------------------------------
# Preflight and the run
# ---------------------------------------------------------------------------


@dataclass
class RunnerPreflight:
    arm: str
    root: Path
    cap_usd: float
    price: Price
    ledger: Ledger
    to_call: list[Case] = field(default_factory=list)
    resumed: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


@dataclass
class RunSummary:
    arm: str
    run_id: str
    spent_usd: float
    cap_usd: float
    cases_run: list[str]
    cases_resumed: list[str]
    cases_refused: list[str]
    cases_not_run: list[str]
    stopped: str | None
    dry_run: bool
    reservation_usd: float = 0.0
    to_run: list[str] = field(default_factory=list)
    planned_usd: float = 0.0
    reason: str | None = None


_EXIT_CODES = {
    None: 0,
    "cap": 0,
    "cap_exceeded": 1,
    "reservation_exceeded": 1,
    "refused": 1,
}


def exit_code(summary: RunSummary) -> int:
    """The only place a run's exit code is decided. An unknown stop reason is never success."""
    if summary.stopped not in _EXIT_CODES:
        raise ValueError(f"unknown stop reason: {summary.stopped!r}")
    return _EXIT_CODES[summary.stopped]


def preflight(
    arm: str,
    root: Path,
    *,
    cases: list[Case],
    prices: Path | None,
    cap_usd: str | float | None,
    resume_after_stop: bool = False,
) -> RunnerPreflight:
    """Rules 1 to 4, in order. Every refusal is raised here, before any call, dry run included."""
    root = Path(root)
    # 1. out-dir
    if root.exists():
        if not root.is_dir():
            raise RunnerRefused(f"output root {root} is not a directory")
        if any(root.iterdir()) and not (root / LEDGER_NAME).exists():
            raise RunnerRefused(f"output root {root} is not empty and has no {LEDGER_NAME}")
    # 2. arm
    if arm not in ARMS:
        raise RunnerRefused(f"unknown arm: {arm}")
    # 3. cap, then prices
    cap = parse_cap(cap_usd)
    price = load_prices(prices)
    # 4. ledger, then the resume classification
    fingerprint = settings_fingerprint(price, arm)
    tools_fp = fingerprint.pop("tools")
    ledger = Ledger.open(root, resume_after_stop=resume_after_stop, settings=fingerprint)
    ledger.check_resume(arm, tools_fp, {c.case_id: prompt_sha256(c) for c in cases})
    pre = RunnerPreflight(arm=arm, root=root, cap_usd=cap, price=price, ledger=ledger)
    arm_dir = root / arm
    for case in cases:
        side = sidecar_path(arm_dir, case.case_id)
        md = arm_dir / f"{case.case_id}.md"
        if not side.exists():  # class 1
            pre.to_call.append(case)
            continue
        try:
            sidecar = load_sidecar(side)
        except SidecarError as exc:  # class 2
            raise RunnerRefused(f"sidecar unreadable for {case.case_id}: {exc}") from exc
        if sidecar.run_id != ledger.run_id or sidecar.case_id != case.case_id or sidecar.arm != arm:
            raise RunnerRefused(
                f"sidecar unreadable for {case.case_id}: it belongs to another run, arm or case"
            )
        if sidecar.stopped == "refused":  # class 3
            pre.refused.append(case.case_id)
            continue
        try:
            actual = hashlib.sha256(md.read_bytes()).hexdigest()
        except OSError:
            actual = None
        if actual == sidecar.output_sha256:  # class 4
            pre.resumed.append(case.case_id)
        else:  # class 5
            raise RunnerRefused(f"output edited or missing after its sidecar for {case.case_id}")
    return pre


def _summary(
    pre: RunnerPreflight,
    *,
    dry_run: bool,
    cases_run: list[str],
    not_run: list[str],
    stopped: str | None,
    reason: str | None = None,
    to_run: list[str] | None = None,
    reservation: float = 0.0,
) -> RunSummary:
    to_run = to_run or []
    return RunSummary(
        arm=pre.arm,
        run_id=pre.ledger.run_id,
        spent_usd=pre.ledger.total_usd(),
        cap_usd=pre.cap_usd,
        cases_run=cases_run,
        cases_resumed=list(pre.resumed),
        cases_refused=list(pre.refused),
        cases_not_run=not_run,
        stopped=stopped,
        dry_run=dry_run,
        reservation_usd=reservation,
        to_run=to_run,
        planned_usd=reservation * len(to_run),
        reason=reason,
    )


def run_arm(
    arm: str,
    cases: list[Case],
    root: Path,
    *,
    prices: Path | None,
    cap_usd: str | float | None,
    call: ModelCall | None,
    read_log: LogReader | None,
    approve_spend: bool,
    now: Callable[[], datetime],
    resume_after_stop: bool = False,
) -> RunSummary:
    pre = preflight(
        arm,
        root,
        cases=cases,
        prices=prices,
        cap_usd=cap_usd,
        resume_after_stop=resume_after_stop,
    )
    price, ledger = pre.price, pre.ledger
    res = reservation_usd(price)
    pending_ids = [c.case_id for c in pre.to_call]

    if not approve_spend:  # 5. dry run: nothing is read, called or written
        if pre.refused:
            return _summary(
                pre,
                dry_run=True,
                cases_run=[],
                not_run=pending_ids,
                stopped="refused",
                reason="a refused sidecar blocks this arm",
                reservation=res,
            )
        return _summary(
            pre,
            dry_run=True,
            cases_run=[],
            not_run=[],
            stopped=None,
            to_run=pending_ids,
            reservation=res,
        )

    # 6. approve_spend: the log is read for every arm, so a run that cannot read it cannot pass
    if read_log is None:
        raise RunnerRefused("no retrieval log given")
    if call is None:
        raise RunnerRefused("no model call given")
    # 7. a refused sidecar blocks the arm before ANY call is made or anything is created
    if pre.refused:
        return _summary(
            pre,
            dry_run=False,
            cases_run=[],
            not_run=pending_ids,
            stopped="refused",
            reason="a refused sidecar blocks this arm",
            reservation=res,
        )
    ledger.ensure_started()
    arm_dir = Path(root) / arm
    arm_dir.mkdir(parents=True, exist_ok=True)

    cases_run: list[str] = []
    stopped: str | None = None
    reason: str | None = None
    remaining = list(pre.to_call)
    while remaining:
        case = remaining[0]
        # 8. the cap check precedes the call
        if ledger.total_usd() + res > pre.cap_usd:
            ledger.stop(arm, "cap")
            stopped = "cap"
            break
        window_start = now()
        if parse_aware(_iso(window_start)) is None:
            stopped, reason = "refused", "clock returned a naive datetime"
            break
        remaining.pop(0)
        ledger.reserve(
            arm,
            case.case_id,
            res,
            prompt_sha256=prompt_sha256(case),
            tools=_canonical_sha256([[t, TOOL_DESCRIPTIONS.get(t, "")] for t in ARM_TOOLS[arm]]),
        )
        resp = call(
            ModelRequest(
                arm=arm,
                case_id=case.case_id,
                prompt=case.prompt,
                model=price.model,
                tools=ARM_TOOLS[arm],
                max_output_tokens=price.max_output_tokens,
            )
        )
        window_end = now()
        cases_run.append(case.case_id)
        # 9. the one post-call rule: ledger line, then .md and transcript, then the sidecar
        cost: float | None
        cost_error: str | None = None
        try:
            cost = cost_usd(price, resp)
        except Exception as exc:  # noqa: BLE001 - nothing after a paid call may raise
            cost, cost_error = None, str(exc) or exc.__class__.__name__
        summary_row = {
            "model": getattr(resp, "model", None),
            "input_tokens": getattr(resp, "input_tokens", None),
            "output_tokens": getattr(resp, "output_tokens", None),
            "retries": getattr(resp, "retries", None),
        }
        ledger.settle(
            arm,
            case.case_id,
            res if cost is None else cost,
            summary_row,
            estimated=cost is None,
        )
        text = getattr(resp, "text", "")
        text = text if isinstance(text, str) else ""
        transcript = getattr(resp, "transcript", "")
        transcript = transcript if isinstance(transcript, str) else ""
        refused_reason: str | None = None
        try:
            (arm_dir / f"{case.case_id}.md").write_bytes(text.encode())
            (arm_dir / f"{case.case_id}{TRANSCRIPT_SUFFIX}").write_bytes(transcript.encode())
        except OSError as exc:  # the call is paid: record it as refused, never leave it unmarked
            refused_reason = f"output not written: {exc}"

        if parse_aware(_iso(window_end)) is None:
            refused_reason = refused_reason or "clock returned a naive datetime"
            window = (window_start, window_start)
        elif window_end < window_start:
            # A clock step backwards during a paid call. A reversed window fails sidecar
            # validation, and a case with no sidecar would be paid again on a rerun.
            refused_reason = refused_reason or "clock went backwards during the call"
            window = (window_start, window_start)
        else:
            window = (window_start, window_end)
        if refused_reason is None and cost_error is not None:
            refused_reason = cost_error
        sidecar = None
        if refused_reason is None:
            try:
                rows = read_log(window_start, window_end)
                lines, _ = parse_query_lines(text)
                sidecar = build_sidecar(
                    case.case_id,
                    arm,
                    ledger.run_id,
                    resp,
                    window,
                    rows,
                    text,
                    lines,
                    cost_usd=cost or 0.0,
                )
                write_sidecar(arm_dir, sidecar)
            except Exception as exc:  # noqa: BLE001 - nothing after a paid call may raise
                sidecar = None
                refused_reason = str(exc) or exc.__class__.__name__
        if sidecar is None:
            write_sidecar(
                arm_dir,
                build_refused_sidecar(
                    case.case_id, arm, ledger.run_id, window, text, refused_reason or "refused"
                ),
            )
        # 10. the decision
        refused = sidecar is None
        stop = post_settle_stop(ledger.total_usd(), pre.cap_usd, cost, res, refused)
        if stop is not None:
            stopped = stop
            reason = refused_reason if refused else None
            if stop in ("reservation_exceeded", "cap_exceeded"):
                ledger.stop(arm, stop)
            if refused:
                pre.refused.append(case.case_id)
            break
    not_run = [c.case_id for c in remaining]
    return _summary(
        pre, dry_run=False, cases_run=cases_run, not_run=not_run, stopped=stopped, reason=reason
    )


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None
