"""Slice pricing tests. Transcripts are synthetic and live in temp directories; nothing is real."""

from __future__ import annotations

import contextlib
import io
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from prototyper import prices
from tools.benchmark import build, price_slice, reasons
from tools.benchmark.tests.helpers import assistant, tool_result, user, write_jsonl

CWD = "/work/app"
SONNET = "claude-sonnet-5-5"
UNLISTED = "claude-fixture-unpriced-9"


def usage(output: int, input_: int = 0, cache_write: int = 0, cache_read: int = 0) -> dict:
    return {
        "input_tokens": input_,
        "output_tokens": output,
        "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read,
    }


class Slice:
    """A projects directory, a state directory, and one session per window hour."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.projects = tmp_path / "projects"
        self.state = tmp_path / "state"
        self.projects.mkdir()
        self.state.mkdir()
        self.windows: list[tuple[str, str]] = []
        self.monkeypatch = monkeypatch
        monkeypatch.setenv(build.STATE_ENV, str(self.state))

    def window(self, hour: int) -> None:
        self.windows.append((f"2026-12-10T{hour:02d}:00:00Z", f"2026-12-10T{hour:02d}:59:00Z"))

    def session(
        self,
        hour: int,
        output: int = 1000,
        model: str = SONNET,
        input_: int = 0,
        cache_write: int = 0,
    ) -> Path:
        self.window(hour)
        path = write_jsonl(
            self.projects / f"h{hour}.jsonl",
            [
                user("go", minute=5, cwd=CWD, session=f"s{hour}") | _at(hour, 5),
                assistant(
                    message_id=f"m{hour}",
                    minute=6,
                    hour=hour,
                    cwd=CWD,
                    session=f"s{hour}",
                    usage=usage(output, input_, cache_write),
                    model=model,
                ),
            ],
        )
        return path

    def run(self, *extra: str, with_state: bool = False) -> tuple[int, str]:
        argv = ["--projects-dir", str(self.projects), "--cwd", CWD]
        for since, until in self.windows:
            argv += ["--since", since, "--until", until]
        if with_state:
            argv += ["--state-dir", str(self.state)]
        argv += list(extra)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = price_slice.main(argv)
        return code, out.getvalue() + err.getvalue()

    def estimate_files(self) -> list[Path]:
        folder = self.state / "estimates"
        return sorted(folder.glob("*.json")) if folder.exists() else []


def _at(hour: int, minute: int) -> dict:
    return {"timestamp": f"2026-12-10T{hour:02d}:{minute:02d}:00Z"}


@pytest.fixture
def sl(tmp_path, monkeypatch):
    return Slice(tmp_path, monkeypatch)


def _three(sl: Slice) -> None:
    sl.session(10, output=1000, input_=100)  # 10_000 + 200 = 10_200 micro
    sl.session(11, output=2000, input_=100)  # 20_200
    sl.session(12, output=5000, input_=100)  # 50_200


def test_priced_row_arithmetic(sl):
    _three(sl)
    code, out = sl.run()
    assert code == 0, out
    assert "low 0.010200 USD" in out
    assert "nominal 0.020200 USD" in out
    assert "largest session 0.050200 USD" in out
    stored = json.loads(sl.estimate_files()[0].read_text())
    assert stored["largest_session_micro_usd"] == 50_200
    assert stored["status"] == "priced"
    assert stored["usable"] == 3
    assert stored["excluded"] == 0
    # the stored estimate is one the ledger accepts as priced
    assert build.read_estimate(sl.state, stored["id"]) is not None


def test_estimate_output_carries_the_computed_not_paid_line(sl):
    _three(sl)
    code, out = sl.run()
    assert code == 0, out
    assert build.COST_COMPUTED_LINE in out


def test_unpriced_model_prints_unpriced_never_number(sl):
    sl.session(10)
    sl.session(11, model=UNLISTED)
    sl.session(12)
    code, out = sl.run()
    assert code == 0, out
    assert "unpriced" in out
    assert UNLISTED in out
    for needed in ("low unpriced", "nominal unpriced", "largest session unpriced"):
        assert needed in out
    assert "0.000000" not in out
    stored = json.loads(sl.estimate_files()[0].read_text())
    assert stored["status"] == "unpriced"
    assert stored["largest_session_micro_usd"] is None
    assert build.read_estimate(sl.state, stored["id"]) is None


def test_missing_cache_rate_prints_unpriced(sl, monkeypatch):
    # every listed model has cache rates, so the rate-less row is a fixture
    monkeypatch.setitem(prices.PRICES, SONNET, prices.ModelPrice(2.00, 10.00))
    sl.session(10)
    sl.session(11, cache_write=500)
    sl.session(12)
    code, out = sl.run()
    assert code == 0, out
    assert "unpriced" in out
    assert SONNET in out
    assert "0.000000" not in out
    assert json.loads(sl.estimate_files()[0].read_text())["status"] == "unpriced"


def test_zero_usable_sessions_exits_nonzero_no_estimate(sl):
    for hour in (10, 11):
        sl.window(hour)  # no transcripts at all
    code, out = sl.run()
    assert code != 0
    assert "usable n = 0, excluded 2 of 2" in out
    assert reasons.NO_MATCHING_RECORDS in out
    assert sl.estimate_files() == []


def test_below_min_usable_refuses_and_names_exclusions(sl):
    sl.session(10)
    sl.session(11)
    for hour in (12, 13, 14):
        sl.window(hour)
    code, out = sl.run()
    assert code != 0
    assert "usable n = 2, excluded 3 of 5" in out
    assert "excluded session 3: NO_MATCHING_RECORDS" in out
    assert sl.estimate_files() == []
    code, out = sl.run("--min-usable", "2")
    assert code == 0, out
    assert len(sl.estimate_files()) == 1


def test_excluded_count_printed_beside_n(sl):
    _three(sl)
    sl.window(15)
    code, out = sl.run()
    assert code == 0, out
    assert "usable n = 3, excluded 1 of 4" in out
    assert "excluded session 4:" in out
    assert price_slice.EXCLUDED_LINE in out


def _write(sl: Slice, records: list[dict], raw: list[str] | None = None) -> None:
    sl.window(10)
    write_jsonl(sl.projects / "case.jsonl", records, raw)


def _case_lines_skipped(sl):
    _write(
        sl,
        [user("go", cwd=CWD) | _at(10, 5), assistant("m1", hour=10, cwd=CWD, usage=usage(5))],
        raw=["{not json"],
    )


def _case_cwd_missing(sl):
    _write(sl, [user("go", cwd=None) | _at(10, 5)])


def _case_file_unreadable(sl):
    if os.geteuid() == 0:
        pytest.skip("a root user can read a mode 000 file")
    _write(sl, [user("go", cwd=CWD) | _at(10, 5)])
    os.chmod(sl.projects / "case.jsonl", 0)


def _case_no_matching(sl):
    sl.window(10)


def _case_usage_missing(sl):
    _write(
        sl,
        [user("go", cwd=CWD) | _at(10, 5), assistant("m1", hour=10, cwd=CWD, usage=None)],
    )


def _case_no_assistant(sl):
    _write(sl, [user("go", cwd=CWD) | _at(10, 5)])


def _case_tool_unresolved(sl):
    _write(
        sl,
        [
            tool_result("toolu_missing", minute=5, cwd=CWD) | _at(10, 5),
            assistant("m1", minute=6, hour=10, cwd=CWD, usage=usage(5)),
        ],
    )


def _case_no_human_turn(sl):
    _write(sl, [assistant("m1", minute=6, hour=10, cwd=CWD, usage=usage(5))])


@pytest.mark.parametrize(
    ("builder", "reason"),
    [
        (_case_lines_skipped, reasons.LINES_SKIPPED),
        (_case_cwd_missing, reasons.CWD_MISSING),
        (_case_file_unreadable, reasons.FILE_UNREADABLE),
        (_case_no_matching, reasons.NO_MATCHING_RECORDS),
        (_case_usage_missing, reasons.USAGE_FIELDS_MISSING),
        (_case_no_assistant, reasons.NO_ASSISTANT_RECORD_IN_WINDOW),
        (_case_tool_unresolved, reasons.TOOL_USE_UNRESOLVED),
        (_case_no_human_turn, reasons.NO_HUMAN_TURN_IN_WINDOW),
    ],
)
def test_each_reader_reason_excluded_with_reason(sl, builder, reason):
    builder(sl)
    try:
        code, out = sl.run()
    finally:
        case = sl.projects / "case.jsonl"
        if case.exists():
            os.chmod(case, 0o600)
    assert code != 0
    assert f"excluded session 1: {reason}" in out
    assert "usable n = 0, excluded 1 of 1" in out
    assert sl.estimate_files() == []


def test_estimate_id_stable_and_changes_with_price(sl):
    _three(sl)
    _, first = sl.run()
    _, second = sl.run()

    def ident(text: str) -> str:
        return next(x for x in text.splitlines() if x.startswith("estimate id ")).split()[-1]

    assert ident(first) == ident(second)
    assert len(ident(first)) == 12
    dearer = prices.ModelPrice(input_per_mtok=2.0, output_per_mtok=11.0)
    sl.monkeypatch.setitem(prices.PRICES, SONNET, dearer)
    _, third = sl.run()
    assert ident(third) != ident(first)


def test_output_prints_review_line(sl):
    _three(sl)
    _, out = sl.run()
    assert build.REVIEW_LINE in out
    assert "review runs (18, two per build, informational)" in out
    assert price_slice.REVIEW_STAND_IN_LINE in out


def test_output_has_date_and_one_session_line(sl):
    _three(sl)
    sl.monkeypatch.setattr(price_slice, "_now", lambda: datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    _, out = sl.run()
    age = (date(2026, 12, 10) - date.fromisoformat(prices.SOURCE_DATE)).days
    assert f"price table date {prices.SOURCE_DATE}, age {age} days" in out
    assert "one session is not a build" in out
    assert "the nominal band is wide" in out


def test_output_prints_pricing_limits_line(sl):
    _three(sl)
    _, out = sl.run()
    assert build.PRICING_LIMITS_LINE in out
    assert "long-prompt price tier" in out
    assert "cache-write time-to-live split" in out
    assert "batch or priority pricing" in out


def test_price_slice_refuses_when_state_dir_unresolvable(sl, tmp_path):
    _three(sl)
    sl.monkeypatch.delenv(build.STATE_ENV)
    code, out = sl.run()
    assert code != 0
    assert build.STATE_ENV in out
    assert not (sl.state / "estimates").exists()
    # a state directory inside the checkout is refused too, and nothing is written there
    inside = build.checkout_root() / "tools" / "benchmark" / "tests"
    code, out = sl.run("--state-dir", str(inside))
    assert code != 0
    assert "inside the checkout" in out
    assert not (inside / "estimates").exists()
    assert str(tmp_path) not in out


def test_unequal_since_until_counts_exit_with_a_message(sl):
    argv = ["--projects-dir", str(sl.projects), "--cwd", CWD]
    argv += ["--since", "2026-12-10T10:00:00Z", "--until", "2026-12-10T11:00:00Z"]
    argv += ["--since", "2026-12-10T12:00:00Z"]
    err = io.StringIO()
    with contextlib.redirect_stderr(err), pytest.raises(SystemExit) as exc:
        price_slice.main(argv)
    assert exc.value.code == 2
    assert "each --since needs a --until, in the same order" in err.getvalue()
