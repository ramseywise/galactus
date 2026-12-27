"""Price the slice from local sessions Ramsey names (no model call, no network).

    uv run python -m tools.benchmark.price_slice --projects-dir <p> --cwd <repo> \
        --since <iso> --until <iso> [--since <iso> --until <iso> ...] \
        [--state-dir <d>] [--min-usable 3]

Each `--since`/`--until` pair is one session window, read with `read_window`. A session is
usable only when its token map is a map and its human turns are an integer above 0; every
other case is excluded and listed with its reason, never counted as zero. The figures are
the minimum, median and maximum of the measured sessions. They inform the per-build cap
Ramsey types at `build approve`; they bound nothing ("one session is not a build").
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from prototyper import prices
from tools.benchmark import build, reasons
from tools.benchmark.build import (
    COST_COMPUTED_LINE,
    ESTIMATES,
    PRICING_LIMITS_LINE,
    PROJECTS_DIR_UNREADABLE,
    REVIEW_LINE,
    Refusal,
    fmt_usd,
    resolve_state_dir,
)
from tools.benchmark.record import _utc_arg
from tools.benchmark.transcripts import read_window

BUILDS_IN_SLICE = 9
REVIEWS_PER_BUILD = 2
DEFAULT_MIN_USABLE = 3
UNPRICED = "unpriced"

ONE_SESSION_LINE = (
    "one session is not a build: the largest figure is an input to Ramsey's cap, not a bound; "
    "the cap is yours"
)
WIDE_BAND_LINE = "the nominal band is wide: a median of few sessions says little about the next"
EXCLUDED_LINE = "excluded sessions are not priced: the largest figure may be low"
REVIEW_STAND_IN_LINE = (
    "assumption: each review run is priced as one session's band (a stand-in, for information "
    "only; review runs are not gated by the ledger)"
)


def _now() -> datetime:
    return build._now()


@dataclass
class Session:
    number: int
    reason: str | None  # why it is excluded, or None when usable
    human_turns: int | None = None
    tokens: dict[str, dict[str, int]] | None = None
    cost_micro: int | None = None  # set when the session is fully priced
    blockers: list[str] = field(default_factory=list)


@dataclass
class Estimate:
    sessions: list[Session]
    min_usable: int
    status: str  # "priced" | "unpriced" | "refused"
    blockers: list[str]
    low: int | None
    nominal: int | None
    largest: int | None
    table_lines: list[str]

    @property
    def usable(self) -> list[Session]:
        return [s for s in self.sessions if s.reason is None]

    @property
    def excluded(self) -> list[Session]:
        return [s for s in self.sessions if s.reason is not None]


def classify(number: int, projects_dir: str, since: datetime, until: datetime, cwd: str) -> Session:
    """Read one window; a usable session, or the reason it is excluded."""
    root = Path(projects_dir)
    if not root.is_dir():
        return Session(number, PROJECTS_DIR_UNREADABLE)
    res = read_window(root, since, until, cwd)
    by_model, turns = res.tokens_by_model, res.human_turns
    if isinstance(by_model, str):
        return Session(number, by_model)
    if isinstance(turns, str):
        return Session(number, turns)
    if isinstance(turns, bool) or not isinstance(turns, int) or turns <= 0:
        return Session(number, reasons.NO_HUMAN_TURN_IN_WINDOW)
    if not isinstance(by_model, dict) or not by_model:
        return Session(number, reasons.NO_ASSISTANT_RECORD_IN_WINDOW)
    return Session(number, None, human_turns=turns, tokens=by_model)


def price_session(session: Session) -> None:
    """Fill `cost_micro` or `blockers` for a usable session. Never a partial sum."""
    assert session.tokens is not None
    total, blockers = 0, set()
    for model, tokens in session.tokens.items():
        try:
            total += prices.cost_micro_usd(model, tokens)
        except prices.UnpricedModel as exc:  # CacheRateMissing is a subclass
            blockers.add(exc.model or model)
    session.blockers = sorted(blockers)
    session.cost_micro = None if blockers else total


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid] + 1) // 2  # rounds up: never under-counts


def _usd_or_unpriced(micro: int | None) -> str:
    return UNPRICED if micro is None else fmt_usd(micro)


def build_estimate(sessions: list[Session], min_usable: int) -> Estimate:
    for s in sessions:
        if s.reason is None:
            price_session(s)
    usable = [s for s in sessions if s.reason is None]
    blockers = sorted({m for s in usable for m in s.blockers})
    if len(usable) < min_usable or not usable:
        return Estimate(sessions, min_usable, "refused", [], None, None, None, [])
    low = nominal = largest = None
    status = "unpriced" if blockers else "priced"
    if not blockers:
        costs = [s.cost_micro for s in usable if s.cost_micro is not None]
        low, nominal, largest = min(costs), _median(costs), max(costs)
    lines = ["session  human_turns  cost"]
    for s in usable:
        cost = _usd_or_unpriced(s.cost_micro) if not blockers else UNPRICED
        lines.append(f"{s.number:>7}  {s.human_turns:>11}  {cost}")
    lines.append(f"low {_usd_or_unpriced(low)}")
    lines.append(f"nominal {_usd_or_unpriced(nominal)}")
    lines.append(f"largest session {_usd_or_unpriced(largest)}")
    lines.append(
        f"slice at {BUILDS_IN_SLICE} builds, one session each (a stand-in): low "
        f"{_usd_or_unpriced(None if low is None else low * BUILDS_IN_SLICE)}, nominal "
        f"{_usd_or_unpriced(None if nominal is None else nominal * BUILDS_IN_SLICE)}, largest "
        f"{_usd_or_unpriced(None if largest is None else largest * BUILDS_IN_SLICE)}"
    )
    reviews = BUILDS_IN_SLICE * REVIEWS_PER_BUILD
    lines.append(
        f"review runs ({reviews}, two per build, informational): low "
        f"{_usd_or_unpriced(None if low is None else low * reviews)}, nominal "
        f"{_usd_or_unpriced(None if nominal is None else nominal * reviews)}, largest "
        f"{_usd_or_unpriced(None if largest is None else largest * reviews)}"
    )
    lines.append(f"price table date {prices.SOURCE_DATE}")
    return Estimate(sessions, min_usable, status, blockers, low, nominal, largest, lines)


def estimate_id(table_lines: list[str]) -> str:
    return hashlib.sha256("\n".join(table_lines).encode("utf-8")).hexdigest()[:12]


def price_age_days() -> int | None:
    try:
        stamp = date.fromisoformat(prices.SOURCE_DATE)
    except ValueError:
        return None
    return (_now().astimezone(UTC).date() - stamp).days


def render(est: Estimate) -> tuple[list[str], str | None]:
    """The printed lines and the estimate id (None when refused)."""
    total = len(est.sessions)
    out = [f"usable n = {len(est.usable)}, excluded {len(est.excluded)} of {total}"]
    for s in est.excluded:
        out.append(f"excluded session {s.number}: {s.reason}")
    if est.status == "refused":
        out.append(
            f"refused: {len(est.usable)} usable sessions, fewer than the minimum of "
            f"{est.min_usable}; no estimate is written"
        )
        return out, None
    ident = estimate_id(est.table_lines)
    out.extend(est.table_lines)
    out.append(f"estimate id {ident}")
    age = price_age_days()
    out.append(
        f"price table date {prices.SOURCE_DATE}, age {'unknown' if age is None else f'{age} days'}"
    )
    out.append(ONE_SESSION_LINE)
    out.append(WIDE_BAND_LINE)
    out.append(REVIEW_STAND_IN_LINE)
    out.append(REVIEW_LINE)
    out.append(PRICING_LIMITS_LINE)
    out.append(COST_COMPUTED_LINE)
    if est.excluded:
        out.append(EXCLUDED_LINE)
    if est.status == "unpriced":
        out.append(
            f"{UNPRICED}: blocked by model(s) with no price or no cache rate: "
            f"{', '.join(est.blockers)}"
        )
    return out, ident


def store(state: Path, est: Estimate, ident: str) -> Path:
    folder = state / ESTIMATES
    folder.mkdir(exist_ok=True)
    body: dict[str, Any] = {
        "id": ident,
        "price_table_date": prices.SOURCE_DATE,
        "status": est.status,
        "usable": len(est.usable),
        "excluded": len(est.excluded),
        "largest_session_micro_usd": est.largest,
    }
    if est.status == "unpriced":
        body["blockers"] = est.blockers
    path = folder / f"{ident}.json"
    build._write_json_atomic(path, body)
    return path


def run(
    projects_dir: str,
    cwd: str,
    windows: list[tuple[datetime, datetime]],
    state_arg: str | None,
    min_usable: int,
) -> int:
    state = resolve_state_dir(state_arg)  # first: nothing is read or written without it
    sessions = [
        classify(i, projects_dir, since, until, cwd) for i, (since, until) in enumerate(windows, 1)
    ]
    est = build_estimate(sessions, min_usable)
    lines, ident = render(est)
    for line in lines:
        print(line)
    if ident is None:
        return 1
    store(state, est, ident)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.benchmark.price_slice",
        description="Price the slice from local sessions (no model call).",
    )
    parser.add_argument("--projects-dir", required=True)
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--since", required=True, action="append", type=_utc_arg)
    parser.add_argument("--until", required=True, action="append", type=_utc_arg)
    parser.add_argument("--state-dir", default=None, help=f"tests only; else {build.STATE_ENV}")
    parser.add_argument("--min-usable", type=int, default=DEFAULT_MIN_USABLE)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if len(args.since) != len(args.until):
        parser.error("each --since needs a --until, in the same order")
    if args.min_usable < 1:
        parser.error("--min-usable must be at least 1")
    try:
        return run(
            args.projects_dir,
            args.cwd,
            list(zip(args.since, args.until, strict=True)),
            args.state_dir,
            args.min_usable,
        )
    except Refusal as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"refused: invalid window or --cwd: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
