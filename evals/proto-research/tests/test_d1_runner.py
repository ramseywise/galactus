"""Runner tests for D1: prices, cap, ledger, resume classes, post-call rule and the CLI.

Everything runs against fakes (a fake model callable, a fake log reader, a scripted clock) in
`tmp_path`. No model is called, nothing is spent, no network or key is touched.
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import eval_runner as er  # noqa: E402
import eval_sidecar as es  # noqa: E402
from eval_cases import Case, load_cases  # noqa: E402

_spec = importlib.util.spec_from_file_location("d1_runner_run", HERE / "run.py")
assert _spec is not None and _spec.loader is not None
run = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = run
_spec.loader.exec_module(run)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PRICE = {
    "model": "m",
    "as_of": "2026-12-01",
    "input_per_mtok": 3,
    "output_per_mtok": 15,
    "context_limit_tokens": 100_000,
    "max_output_tokens": 4_000,
    "max_turns": 2,
    "max_retries": 0,
}


def prices_file(tmp_path: Path, **changes: object) -> Path:
    data = {**PRICE, **changes}
    data = {k: v for k, v in data.items() if v is not _MISSING}
    path = tmp_path / "prices.json"
    path.write_text(json.dumps(data))
    return path


_MISSING = object()


def cases(n: int = 3) -> list[Case]:
    return [Case(f"case-{i}", "rag", f"prompt {i}", "min", "small") for i in range(1, n + 1)]


def scripted_clock(*first: datetime):
    queue = list(first)
    state = {"n": 0}

    def now() -> datetime:
        if queue:
            return queue.pop(0)
        state["n"] += 1
        return T0 + timedelta(seconds=state["n"])

    return now


def response(*, input_tokens: int = 1_000, **changes: object) -> er.ModelResponse:
    base = {
        "text": "output text",
        "model": "m",
        "transcript": "",
        "input_tokens": input_tokens,
        "output_tokens": 100,
    }
    return er.ModelResponse(**{**base, **changes})  # type: ignore[arg-type]


class FakeCall:
    def __init__(self, make=None) -> None:
        self.requests: list[er.ModelRequest] = []
        self.make = make or (lambda req: response())

    def __call__(self, request: er.ModelRequest) -> er.ModelResponse:
        self.requests.append(request)
        return self.make(request)


def boom(_: er.ModelRequest) -> er.ModelResponse:
    raise AssertionError("a model call was made")


def good_log(start: datetime, end: datetime) -> list[dict]:
    return []


def go(
    tmp_path: Path,
    *,
    arm: str = "grounded",
    case_list: list[Case] | None = None,
    cap: object = 100,
    call=None,
    read_log=good_log,
    approve: bool = True,
    now=None,
    root: Path | None = None,
    resume: bool = False,
    prices: Path | None = None,
) -> er.RunSummary:
    return er.run_arm(
        arm,
        case_list if case_list is not None else cases(),
        root or tmp_path / "root",
        prices=prices if prices is not None else prices_file(tmp_path),
        cap_usd=cap,  # type: ignore[arg-type]
        call=call if call is not None else FakeCall(),
        read_log=read_log,
        approve_spend=approve,
        now=now or scripted_clock(),
        resume_after_stop=resume,
    )


def ledger_lines(root: Path) -> list[dict]:
    return [json.loads(x) for x in (root / "ledger.jsonl").read_text().splitlines()]


# --- prices, cap, reservation, cost ---------------------------------------


@pytest.mark.parametrize(
    "missing",
    ["as_of", "model", "context_limit_tokens", "max_output_tokens", "max_turns", "max_retries"],
)
def test_a_missing_price_key_refuses(tmp_path: Path, missing: str) -> None:
    with pytest.raises(er.RunnerRefused, match="prices file unreadable or invalid"):
        er.load_prices(prices_file(tmp_path, **{missing: _MISSING}))


@pytest.mark.parametrize(
    "changes",
    [
        {"input_per_mtok": 0},
        {"input_per_mtok": "x"},
        {"output_per_mtok": -1},
        {"input_per_mtok": float("nan")},
        {"as_of": "last tuesday"},
        {"model": ""},
        {"max_turns": 0},
        {"max_retries": -1},
        {"max_turns": True},
        {"cache_write_per_mtok": 0},
        {"unexpected_key": 1},
    ],
)
def test_bad_price_values_refuse(tmp_path: Path, changes: dict) -> None:
    with pytest.raises(er.RunnerRefused):
        er.load_prices(prices_file(tmp_path, **changes))


def test_prices_file_missing_none_and_not_json(tmp_path: Path) -> None:
    with pytest.raises(er.RunnerRefused, match=r"no prices file given \(--prices\)"):
        er.load_prices(None)
    with pytest.raises(er.RunnerRefused, match="unreadable or invalid"):
        er.load_prices(tmp_path / "absent.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    with pytest.raises(er.RunnerRefused, match="unreadable or invalid"):
        er.load_prices(bad)


@pytest.mark.parametrize("raw", [None, "abc", 0, -1, float("nan"), "inf", True])
def test_bad_caps_refuse_with_the_rule_message(raw: object) -> None:
    with pytest.raises(er.RunnerRefused, match=r"no cap given|cap must be a finite number > 0"):
        er.parse_cap(raw)  # type: ignore[arg-type]
    assert er.parse_cap("2.5") == 2.5


def test_bad_cap_refuses_even_in_a_dry_run(tmp_path: Path) -> None:
    with pytest.raises(er.RunnerRefused, match="cap must be"):
        go(tmp_path, cap="abc", approve=False, call=boom)


def price(tmp_path: Path, **changes: object) -> er.Price:
    return er.load_prices(prices_file(tmp_path, **changes))


def test_reservation_is_hand_computed(tmp_path: Path) -> None:
    assert er.reservation_usd(price(tmp_path)) == pytest.approx(0.72)
    assert er.reservation_usd(price(tmp_path, max_retries=1)) == pytest.approx(1.44)


def test_a_dearer_cache_price_raises_the_reservation(tmp_path: Path) -> None:
    assert er.reservation_usd(price(tmp_path, cache_write_per_mtok=3.75)) == pytest.approx(0.87)
    assert er.reservation_usd(price(tmp_path, cache_read_per_mtok=4.0)) == pytest.approx(
        2 * (0.4 + 0.06)
    )
    assert er.reservation_usd(
        price(tmp_path, cache_read_per_mtok=None, cache_write_per_mtok=None)
    ) == pytest.approx(0.72)


def test_cost_usd_is_computed_in_code(tmp_path: Path) -> None:
    p = price(tmp_path, input_per_mtok=3, output_per_mtok=15)
    assert er.cost_usd(p, response(input_tokens=1_000_000, output_tokens=100_000)) == pytest.approx(
        4.5
    )
    p2 = price(tmp_path, cache_read_per_mtok=0.3, cache_write_per_mtok=3.75)
    resp = response(
        input_tokens=0, output_tokens=0, cache_read_tokens=1_000_000, cache_write_tokens=2_000_000
    )
    assert er.cost_usd(p2, resp) == pytest.approx(0.3 + 7.5)


def test_cost_usd_refuses_bad_inputs(tmp_path: Path) -> None:
    p = price(tmp_path)
    with pytest.raises(er.RunnerRefused):
        er.cost_usd(p, response(cache_read_tokens=5))
    with pytest.raises(er.RunnerRefused):
        er.cost_usd(p, response(cache_write_tokens=5))
    for bad in (None, -1, 1.5, True):
        with pytest.raises(er.RunnerRefused):
            er.cost_usd(p, response(input_tokens=bad))  # type: ignore[arg-type]
    with pytest.raises(er.RunnerRefused, match="priced model"):
        er.cost_usd(p, response(model="other"))


def test_tokens_are_costed_as_reported_with_retries(tmp_path: Path) -> None:
    p = price(tmp_path)
    assert er.cost_usd(p, response(retries=2)) == er.cost_usd(p, response(retries=0))


def test_post_settle_stop_precedence() -> None:
    f = er.post_settle_stop
    assert f(1.0, 100, 1.0, 0.72, False) == "reservation_exceeded"
    assert f(200, 100, 0.5, 0.72, False) == "cap_exceeded"
    assert f(200, 100, 1.0, 0.72, False) == "reservation_exceeded"
    assert f(1.0, 100, 0.5, 0.72, False) is None
    assert f(1.0, 100, 0.5, 0.72, True) == "refused"
    assert f(1.0, 100, 1.0, 0.72, True) == "reservation_exceeded"
    assert f(200, 100, None, 0.72, True) == "refused"


@pytest.mark.parametrize(
    ("stopped", "code"),
    [(None, 0), ("cap", 0), ("cap_exceeded", 1), ("reservation_exceeded", 1), ("refused", 1)],
)
def test_exit_code_table(stopped: str | None, code: int) -> None:
    summary = er.RunSummary("a", "r", 0.0, 1.0, [], [], [], [], stopped, False)
    assert er.exit_code(summary) == code


def test_exit_code_refuses_an_unknown_stop() -> None:
    summary = er.RunSummary("a", "r", 0.0, 1.0, [], [], [], [], "weird", False)
    with pytest.raises(ValueError):
        er.exit_code(summary)


# --- dry run ----------------------------------------------------------------


def test_default_is_a_dry_run_that_calls_and_writes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "root"
    summary = go(tmp_path, approve=False, call=boom, read_log=None, root=root)
    assert summary.dry_run and summary.stopped is None
    assert summary.to_run == ["case-1", "case-2", "case-3"]
    assert summary.reservation_usd == pytest.approx(0.72)
    assert summary.planned_usd == pytest.approx(3 * 0.72)
    assert not root.exists()


def test_the_unwritten_run_clock_is_not_read_in_a_dry_run(tmp_path: Path) -> None:
    def no_clock() -> datetime:
        raise AssertionError("clock read")

    go(tmp_path, approve=False, now=no_clock)


def test_now_has_no_default(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        er.run_arm(  # type: ignore[call-arg]
            "grounded", cases(), tmp_path / "r", prices=prices_file(tmp_path), cap_usd=1,
            call=boom, read_log=good_log, approve_spend=False,
        )  # fmt: skip


def test_unknown_arm_raises(tmp_path: Path) -> None:
    with pytest.raises(er.RunnerRefused, match="unknown arm: nope"):
        go(tmp_path, arm="nope", approve=False)


def test_approve_needs_a_log_then_a_call(tmp_path: Path) -> None:
    for arm in es.ARMS:
        with pytest.raises(er.RunnerRefused, match="no retrieval log given"):
            er.run_arm(
                arm, cases(), tmp_path / arm, prices=prices_file(tmp_path), cap_usd=5,
                call=None, read_log=None, approve_spend=True, now=scripted_clock(),
            )  # fmt: skip
    with pytest.raises(er.RunnerRefused, match="no model call given"):
        er.run_arm(
            "baseline", cases(), tmp_path / "x", prices=prices_file(tmp_path), cap_usd=5,
            call=None, read_log=good_log, approve_spend=True, now=scripted_clock(),
        )  # fmt: skip
    assert not (tmp_path / "x").exists()


def test_tools_handed_to_the_adapter_follow_the_arm(tmp_path: Path) -> None:
    for arm, tools in (
        ("baseline", ()),
        ("no-grounding", ()),
        ("grounded", ("search_wiki", "read_page")),
    ):
        call = FakeCall()
        go(
            tmp_path,
            arm=arm,
            call=call,
            case_list=cases(1),
            root=tmp_path / arm,
            read_log=lambda s, e: [],
        )
        assert call.requests[0].tools == tools
        assert call.requests[0].model == "m"


def test_the_module_never_imports_anthropic() -> None:
    out = subprocess.run(
        [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import eval_runner, eval_sidecar; print('anthropic' in sys.modules)", str(HERE)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert out.stdout.strip() == "False"


# --- out-dir, cap, ledger ---------------------------------------------------


def test_out_dir_check_comes_first_even_in_a_dry_run(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "stray.txt").write_text("x")
    with pytest.raises(er.RunnerRefused, match=r"not empty and has no ledger\.jsonl"):
        go(tmp_path, root=root, cap="abc", approve=False)


def test_a_root_with_a_ledger_resumes_with_its_run_id(tmp_path: Path) -> None:
    first = go(tmp_path, case_list=cases(1))
    again = go(tmp_path, case_list=cases(1))
    assert again.run_id == first.run_id
    assert again.cases_resumed == ["case-1"] and again.cases_run == []


def test_cap_below_one_reservation_makes_zero_calls(tmp_path: Path) -> None:
    call = FakeCall()
    summary = go(tmp_path, cap=0.01, call=call)
    assert call.requests == []
    assert summary.stopped == "cap"
    assert ledger_lines(tmp_path / "root")[-1]["stop"] == "cap"


def costly(_: er.ModelRequest) -> er.ModelResponse:
    return response(input_tokens=240_000, output_tokens=0)  # exactly 0.72


def test_cap_that_fits_two_reservations_makes_two_calls(tmp_path: Path) -> None:
    call = FakeCall(costly)
    summary = go(tmp_path, cap=2.0, call=call)
    assert len(call.requests) == 2
    assert summary.stopped == "cap" and summary.cases_not_run == ["case-3"]
    assert summary.spent_usd <= 2.0
    assert exit_ok(summary)
    last = ledger_lines(tmp_path / "root")[-1]
    assert last["kind"] == "stop" and last["stop"] == "cap"


def exit_ok(summary: er.RunSummary) -> bool:
    return er.exit_code(summary) == 0


def test_one_cap_across_arms_and_a_stop_blocks_the_rerun(tmp_path: Path) -> None:
    call = FakeCall(costly)
    root = tmp_path / "root"
    first = go(tmp_path, arm="baseline", cap=2.0, call=call, root=root, case_list=cases(1))
    assert first.stopped is None and first.spent_usd == pytest.approx(0.72)
    second = go(tmp_path, arm="grounded", cap=2.0, call=call, root=root)
    assert len(call.requests) == 2  # one from baseline, one from grounded
    assert second.stopped == "cap"
    with pytest.raises(er.RunnerRefused, match="ledger ends with a stop"):
        go(tmp_path, arm="no-grounding", cap=2.0, call=boom, root=root)
    third = FakeCall(costly)
    resumed = go(tmp_path, arm="no-grounding", cap=2.0, call=third, root=root, resume=True)
    # Started from the ledger total (1.44), not from zero: one more reservation would pass the
    # cap, so the third arm makes no call at all.
    assert third.requests == [] and resumed.stopped == "cap"
    assert resumed.spent_usd == pytest.approx(1.44)
    assert resumed.spent_usd <= 2.0


def start_settings(tmp_path: Path, arm: str = "grounded") -> dict:
    """The global fingerprint a start line carries for the default prices file."""
    fingerprint = er.settings_fingerprint(er.load_prices(prices_file(tmp_path)), arm)
    fingerprint.pop("tools")
    return fingerprint


@pytest.mark.parametrize("reason", ["reservation_exceeded", "cap_exceeded", "cap"])
def test_a_ledger_ending_in_a_stop_refuses_unless_resumed(tmp_path: Path, reason: str) -> None:
    root = tmp_path / "root"
    root.mkdir()
    rows = [
        {"kind": "start", "run_id": "r1", "ts": "t", "settings": start_settings(tmp_path)},
        {"kind": "stop", "run_id": "r1", "arm": "grounded", "stop": reason, "ts": "t"},
    ]
    (root / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    with pytest.raises(er.RunnerRefused, match="--resume-after-stop"):
        go(tmp_path, root=root, approve=False)
    assert go(tmp_path, root=root, approve=False, resume=True).run_id == "r1"
    rows.append(
        {"kind": "reserve", "run_id": "r1", "arm": "a", "case_id": "c", "usd": 1, "ts": "t"}
    )
    (root / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert go(tmp_path, root=root, approve=False).run_id == "r1"


@pytest.mark.parametrize(
    "rows",
    [
        ["{not json"],
        [{"kind": "start", "run_id": "r1"}, {"kind": "weird", "run_id": "r1"}],
        [{"kind": "start", "run_id": "r1"}, {"kind": "stop", "run_id": "r1"}],
        [
            {"kind": "start", "run_id": "r1"},
            {"kind": "settle", "run_id": "r1", "arm": "a", "case_id": "c", "usd": 1},
        ],
        [
            {"kind": "start", "run_id": "r1"},
            {"kind": "reserve", "run_id": "r2", "arm": "a", "case_id": "c", "usd": 1},
        ],
        [{"kind": "reserve", "run_id": "r1", "arm": "a", "case_id": "c", "usd": 1}],
    ],
)
def test_invalid_ledgers_refuse_on_open(tmp_path: Path, rows: list) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "ledger.jsonl").write_text(
        "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n"
    )
    with pytest.raises(er.RunnerRefused, match="ledger unreadable or invalid"):
        er.Ledger.open(root)


def test_ledger_totals(tmp_path: Path) -> None:
    root = tmp_path / "root"
    ledger = er.Ledger.open(root)
    ledger.reserve("a", "c1", 0.7)
    assert ledger.total_usd() == pytest.approx(0.7)  # a reserve with no settle counts
    ledger.settle("a", "c1", 0.2)
    assert ledger.total_usd() == pytest.approx(0.2)
    ledger.stop("a", "cap")
    assert ledger.total_usd() == pytest.approx(0.2)  # a stop line adds nothing
    again = er.Ledger.open(root, resume_after_stop=True)
    assert again.run_id == ledger.run_id and again.total_usd() == pytest.approx(0.2)


def test_reserve_is_written_before_the_call_and_a_raising_call_propagates(tmp_path: Path) -> None:
    seen: list[int] = []

    def raising(request: er.ModelRequest) -> er.ModelResponse:
        seen.append(len(ledger_lines(tmp_path / "root")))
        raise RuntimeError("adapter fell over")

    with pytest.raises(RuntimeError):
        go(tmp_path, call=raising)
    assert seen == [2]  # start + reserve were on disk before the call
    lines = ledger_lines(tmp_path / "root")
    assert [x["kind"] for x in lines] == ["start", "reserve"]
    assert er.Ledger.open(tmp_path / "root").total_usd() == pytest.approx(0.72)


# --- the post-call rule -----------------------------------------------------


def test_a_response_over_its_reservation_stops_the_run(tmp_path: Path) -> None:
    call = FakeCall(lambda r: response(input_tokens=400_000, output_tokens=0))
    summary = go(tmp_path, cap=10, call=call)
    root = tmp_path / "root"
    assert len(call.requests) == 1
    assert summary.stopped == "reservation_exceeded" and er.exit_code(summary) == 1
    assert summary.cases_not_run == ["case-2", "case-3"]
    assert (root / "grounded" / "case-1.md").read_text() == "output text"
    assert (root / "grounded" / "case-1.transcript.txt").exists()
    assert es.load_sidecar(root / "grounded" / "case-1.sidecar.json").stopped is None
    kinds = [(x["kind"], x.get("usd") or x.get("stop")) for x in ledger_lines(root)]
    assert kinds[-2] == ("settle", pytest.approx(1.2))
    assert kinds[-1] == ("stop", "reservation_exceeded")


def test_both_reservation_and_a_log_failure_fire(tmp_path: Path) -> None:
    def broken(start: datetime, end: datetime) -> list[dict]:
        raise er.RunnerRefused("log gone")

    call = FakeCall(lambda r: response(input_tokens=400_000, output_tokens=0))
    summary = go(tmp_path, cap=10, call=call, read_log=broken)
    root = tmp_path / "root"
    assert summary.stopped == "reservation_exceeded"
    assert len(call.requests) == 1
    assert es.load_sidecar(root / "grounded" / "case-1.sidecar.json").stopped == "refused"
    assert (root / "grounded" / "case-1.md").exists()
    assert ledger_lines(root)[-1]["stop"] == "reservation_exceeded"


@pytest.mark.parametrize("failure", ["runner", "other"])
def test_a_log_read_failure_after_a_paid_call_is_recorded_not_lost(
    tmp_path: Path, failure: str
) -> None:
    def broken(start: datetime, end: datetime) -> list[dict]:
        if failure == "runner":
            raise er.RunnerRefused("log gone")
        raise KeyError("surprise")

    call = FakeCall()
    summary = go(tmp_path, call=call, read_log=broken)
    root = tmp_path / "root"
    assert summary.stopped == "refused" and len(call.requests) == 1
    lines = ledger_lines(root)
    settle = [x for x in lines if x["kind"] == "settle"]
    assert len(settle) == 1 and "estimated" not in settle[0]
    assert settle[0]["usd"] == pytest.approx(0.0045)
    assert all(x["kind"] != "stop" for x in lines)
    sc = es.load_sidecar(root / "grounded" / "case-1.sidecar.json")
    assert sc.stopped == "refused" and sc.reason
    total = er.Ledger.open(root).total_usd()
    # the rerun: zero calls for that case, reported refused, ledger total unchanged
    again = go(tmp_path, call=boom, read_log=good_log)
    assert again.cases_refused == ["case-1"] and again.stopped == "refused"
    assert again.cases_not_run == ["case-2", "case-3"]
    assert er.Ledger.open(root).total_usd() == total
    assert er.exit_code(again) == 1


def bad_responses():
    return [
        response(model="other"),
        response(input_tokens=None),  # type: ignore[arg-type]
        response(input_tokens=-5),
        response(input_tokens=True),  # type: ignore[arg-type]
        response(cache_read_tokens=7),
    ]


@pytest.mark.parametrize("index", range(5))
def test_a_cost_failure_is_recorded_at_the_reservation_and_never_raises(
    tmp_path: Path, index: int
) -> None:
    resp = bad_responses()[index]

    log_reads: list[datetime] = []

    def log(start: datetime, end: datetime) -> list[dict]:
        log_reads.append(start)  # the runner would swallow a raise here, so count instead
        return []

    summary = go(tmp_path, call=FakeCall(lambda r: resp), read_log=log)
    root = tmp_path / "root"
    assert summary.stopped == "refused" and log_reads == []
    settle = next(x for x in ledger_lines(root) if x["kind"] == "settle")
    assert settle["estimated"] is True and settle["usd"] == pytest.approx(0.72)
    assert (root / "grounded" / "case-1.md").read_text() == "output text"
    assert (root / "grounded" / "case-1.transcript.txt").exists()
    assert es.load_sidecar(root / "grounded" / "case-1.sidecar.json").stopped == "refused"


def test_a_response_with_no_text_writes_an_empty_file(tmp_path: Path) -> None:
    go(tmp_path, call=FakeCall(lambda r: response(text=None, model="other")), case_list=cases(1))  # type: ignore[arg-type]
    assert (tmp_path / "root" / "grounded" / "case-1.md").read_text() == ""


def test_the_three_writes_happen_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "root"
    events: list[tuple] = []

    def log(start: datetime, end: datetime) -> list[dict]:
        kinds = [x["kind"] for x in ledger_lines(root)]
        events.append(("log", kinds[-1], (root / "grounded" / "case-1.md").exists()))
        return []

    real = er.write_sidecar

    def spy(arm_dir: Path, sidecar: es.Sidecar) -> Path:
        kinds = [x["kind"] for x in ledger_lines(root)]
        events.append(("sidecar", kinds[-1], (arm_dir / "case-1.md").exists()))
        return real(arm_dir, sidecar)

    monkeypatch.setattr(er, "write_sidecar", spy)
    go(tmp_path, read_log=log, case_list=cases(1))
    assert events == [("log", "settle", True), ("sidecar", "settle", True)]


def test_a_naive_window_start_refuses_before_any_reserve(tmp_path: Path) -> None:
    call = FakeCall()
    summary = go(tmp_path, call=call, now=scripted_clock(datetime(2026, 1, 1)))
    root = tmp_path / "root"
    assert call.requests == [] and summary.stopped == "refused"
    assert "naive" in (summary.reason or "")
    assert all(x["kind"] != "reserve" for x in ledger_lines(root))
    assert not list((root / "grounded").glob("*"))
    assert summary.cases_not_run == ["case-1", "case-2", "case-3"]


def test_a_naive_window_end_after_a_paid_call_writes_a_refused_sidecar(tmp_path: Path) -> None:
    def never(start: datetime, end: datetime) -> list[dict]:
        raise AssertionError("log read")

    call = FakeCall()
    now = scripted_clock(T0, datetime(2026, 1, 1, 0, 0, 1))
    summary = go(tmp_path, call=call, now=now, read_log=never)
    root = tmp_path / "root"
    assert len(call.requests) == 1 and summary.stopped == "refused"
    sc = es.load_sidecar(root / "grounded" / "case-1.sidecar.json")
    assert sc.reason == "clock returned a naive datetime"
    assert sc.window_end == sc.window_start
    assert any(x["kind"] == "settle" for x in ledger_lines(root))


def test_a_clock_step_backwards_after_a_paid_call_writes_a_refused_sidecar(tmp_path: Path) -> None:
    def never(start: datetime, end: datetime) -> list[dict]:
        raise AssertionError("log read")

    call = FakeCall()
    now = scripted_clock(T0, T0 - timedelta(seconds=5))
    summary = go(tmp_path, call=call, now=now, read_log=never)
    root = tmp_path / "root"
    assert len(call.requests) == 1 and summary.stopped == "refused"
    sc = es.load_sidecar(root / "grounded" / "case-1.sidecar.json")
    assert sc.reason == "clock went backwards during the call"
    assert sc.window_end == sc.window_start
    assert any(x["kind"] == "settle" for x in ledger_lines(root))


# --- resume classes ---------------------------------------------------------


def seeded(tmp_path: Path) -> Path:
    """A root where case-1 ran normally, so a ledger and a run id exist."""
    go(tmp_path, case_list=cases(1))
    return tmp_path / "root"


def test_class_1_no_sidecar_is_called(tmp_path: Path) -> None:
    root = seeded(tmp_path)
    call = FakeCall()
    summary = go(tmp_path, call=call, root=root)
    assert [r.case_id for r in call.requests] == ["case-2", "case-3"]
    assert summary.cases_resumed == ["case-1"]


def test_class_2_unreadable_or_foreign_sidecar_refuses_before_any_call(tmp_path: Path) -> None:
    root = seeded(tmp_path)
    side = root / "grounded" / "case-1.sidecar.json"
    good = side.read_text()
    side.write_text("{bad json")
    with pytest.raises(er.RunnerRefused, match="sidecar unreadable for case-1"):
        go(tmp_path, call=boom, root=root)
    data = json.loads(good) | {"run_id": "someone-else"}
    side.write_text(json.dumps(data))
    with pytest.raises(er.RunnerRefused, match="sidecar unreadable for case-1"):
        go(tmp_path, call=boom, root=root, approve=False)


@pytest.mark.parametrize("mutate", ["none", "edit", "delete"])
def test_class_3_a_refused_sidecar_is_never_called_again(tmp_path: Path, mutate: str) -> None:
    def broken(start: datetime, end: datetime) -> list[dict]:
        raise er.RunnerRefused("log gone")

    go(tmp_path, read_log=broken, case_list=cases(1))
    root = tmp_path / "root"
    md = root / "grounded" / "case-1.md"
    if mutate == "edit":
        md.write_text("edited")
    elif mutate == "delete":
        md.unlink()
    for resume in (False, True):
        summary = go(tmp_path, call=boom, root=root, case_list=cases(3), resume=resume)
        assert summary.cases_refused == ["case-1"]
        assert summary.cases_not_run == ["case-2", "case-3"]
        assert summary.stopped == "refused" and er.exit_code(summary) == 1
    dry = go(tmp_path, call=boom, root=root, approve=False, case_list=cases(3))
    assert dry.stopped == "refused" and dry.to_run == [] and dry.planned_usd == 0
    assert dry.cases_refused == ["case-1"] and dry.cases_not_run == ["case-2", "case-3"]
    # the way out: delete that sidecar on purpose and the case is paid for again
    (root / "grounded" / "case-1.sidecar.json").unlink()
    call = FakeCall()
    summary = go(tmp_path, call=call, root=root, case_list=cases(1))
    assert [r.case_id for r in call.requests] == ["case-1"]
    assert summary.stopped is None


def test_class_4_a_matching_hash_is_done(tmp_path: Path) -> None:
    root = seeded(tmp_path)
    summary = go(tmp_path, call=boom, root=root, case_list=cases(1))
    assert summary.cases_resumed == ["case-1"] and summary.cases_run == []


def test_class_4_resume_after_stop_skips_finished_cases(tmp_path: Path) -> None:
    call = FakeCall(costly)
    root = tmp_path / "root"
    go(tmp_path, cap=2.0, call=call, root=root)
    again = FakeCall(costly)
    summary = go(tmp_path, cap=20, call=again, root=root, resume=True)
    assert summary.cases_resumed == ["case-1", "case-2"]
    assert [r.case_id for r in again.requests] == ["case-3"]


@pytest.mark.parametrize("edit", ["edit", "delete"])
def test_class_5_an_edited_or_missing_output_refuses_even_in_a_dry_run(
    tmp_path: Path, edit: str
) -> None:
    root = seeded(tmp_path)
    md = root / "grounded" / "case-1.md"
    md.write_text("edited") if edit == "edit" else md.unlink()
    for approve in (True, False):
        with pytest.raises(
            er.RunnerRefused, match="output edited or missing after its sidecar for case-1"
        ):
            go(tmp_path, call=boom, root=root, approve=approve)


# --- the log reader ---------------------------------------------------------

ROW = {"ts": "2026-01-01T00:00:05+00:00", "tool": "search_wiki", "query": "q"}
WINDOW = (T0, T0 + timedelta(seconds=10))


def log_file(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "retrieval.jsonl"
    path.write_text(content)
    return path


def test_reader_ignores_one_unterminated_trailing_line(tmp_path: Path) -> None:
    good = json.dumps(ROW)
    partial = log_file(tmp_path, good + "\n" + '{"ts": "2026-01-0')
    assert er.make_log_reader(partial)(*WINDOW) == [ROW]
    complete_but_unterminated = log_file(tmp_path, good + "\n" + good)
    assert er.make_log_reader(complete_but_unterminated)(*WINDOW) == [ROW]


def test_reader_fails_closed_on_other_malformed_lines(tmp_path: Path) -> None:
    good = json.dumps(ROW)
    middle = log_file(tmp_path, good + "\n{oops\n" + good + "\n")
    with pytest.raises(er.RunnerRefused):
        er.make_log_reader(middle)(*WINDOW)
    last_terminated = log_file(tmp_path, good + "\n{oops\n")
    with pytest.raises(er.RunnerRefused):
        er.make_log_reader(last_terminated)(*WINDOW)
    not_object = log_file(tmp_path, "[1]\n")
    with pytest.raises(er.RunnerRefused):
        er.make_log_reader(not_object)(*WINDOW)


def test_reader_filters_to_the_window_and_keeps_untimed_rows(tmp_path: Path) -> None:
    naive = ROW | {"ts": "2026-01-01T00:00:05"}
    no_ts = {"x": 1}
    rows = [ROW, ROW | {"ts": "2026-01-01T01:00:00+00:00"}, naive, no_ts]
    path = log_file(tmp_path, "".join(json.dumps(r) + "\n" for r in rows))
    # Untimed rows come back so gate 8 can fail the case; the out-of-window row does not.
    assert er.make_log_reader(path)(*WINDOW) == [ROW, naive, no_ts]


def test_reader_none_and_missing_path(tmp_path: Path) -> None:
    with pytest.raises(er.RunnerRefused, match="no retrieval log given"):
        er.make_log_reader(None)
    with pytest.raises(er.RunnerRefused):
        er.make_log_reader(tmp_path / "absent.jsonl")


def test_reader_sees_the_live_file_at_call_time(tmp_path: Path) -> None:
    path = log_file(tmp_path, "")
    reader = er.make_log_reader(path)
    assert reader(*WINDOW) == []
    path.write_text(json.dumps(ROW) + "\n")
    assert reader(*WINDOW) == [ROW]


# --- the CLI ----------------------------------------------------------------


def cli(tmp_path: Path, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = run.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def base(tmp_path: Path) -> list[str]:
    return ["--arm", "grounded", "--outputs", str(tmp_path / "R")]


def test_cli_missing_cap(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = cli(tmp_path, capsys, *base(tmp_path), "--prices", str(prices_file(tmp_path)))
    assert code == 2 and "no cap given (--cap-usd)" in err


def test_cli_bad_cap(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = cli(
        tmp_path,
        capsys,
        *base(tmp_path),
        "--cap-usd",
        "abc",
        "--prices",
        str(prices_file(tmp_path)),
    )
    assert code == 2 and "cap must be a finite number > 0: abc" in err


def test_cli_missing_prices(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = cli(tmp_path, capsys, *base(tmp_path), "--cap-usd", "5")
    assert code == 2 and "no prices file given (--prices)" in err


def test_cli_arm_cannot_mix_with_other_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for extra in (["--judgments", "j"], ["--dry-run"], ["--emit-prompts", "p"]):
        with pytest.raises(SystemExit) as exc:
            run.main([*base(tmp_path), *extra])
        assert exc.value.code == 2
        assert "--arm cannot be combined with" in capsys.readouterr().err


def test_cli_arm_needs_outputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        run.main(["--arm", "grounded"])
    assert exc.value.code == 2
    assert "--arm requires --outputs ROOT" in capsys.readouterr().err


def test_cli_run_flags_without_arm_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        run.main(["--outputs", str(tmp_path), "--approve-spend"])
    assert exc.value.code == 2


def test_cli_out_dir_message_comes_before_the_cap_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "R").mkdir()
    (tmp_path / "R" / "stray.txt").write_text("x")
    code, _, err = cli(tmp_path, capsys, *base(tmp_path), "--prices", str(prices_file(tmp_path)))
    assert code == 2 and "not empty and has no ledger.jsonl" in err


def test_cli_dry_run_exits_0_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = cli(
        tmp_path, capsys, *base(tmp_path), "--cap-usd", "5", "--prices", str(prices_file(tmp_path)),
        "--retrieval-log", str(tmp_path / "does-not-exist.jsonl"),
    )  # fmt: skip
    assert code == 0 and "Dry run" in out and "Reservation per case" in out
    assert not (tmp_path / "R").exists()


def test_cli_approve_without_a_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = cli(
        tmp_path,
        capsys,
        *base(tmp_path),
        "--cap-usd",
        "5",
        "--prices",
        str(prices_file(tmp_path)),
        "--approve-spend",
    )
    assert code == 2 and "no retrieval log given" in err


def test_cli_approve_with_a_log_still_has_no_adapter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "retrieval.jsonl"
    log.write_text("")
    code, _, err = cli(
        tmp_path, capsys, *base(tmp_path), "--cap-usd", "5", "--prices", str(prices_file(tmp_path)),
        "--approve-spend", "--retrieval-log", str(log),
    )  # fmt: skip
    assert code == 2 and "no model adapter is built in this slice" in err
    assert not (tmp_path / "R").exists()


def test_cli_approve_with_a_missing_log_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = cli(
        tmp_path, capsys, *base(tmp_path), "--cap-usd", "5", "--prices", str(prices_file(tmp_path)),
        "--approve-spend", "--retrieval-log", str(tmp_path / "absent.jsonl"),
    )  # fmt: skip
    assert code == 2 and "retrieval log unreadable" in err


def test_cli_dry_run_on_a_stopped_ledger(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real_cases = load_cases()
    root = tmp_path / "R"
    go(tmp_path, cap=0.01, root=root, case_list=real_cases)  # a cap stop writes the stop line
    args = [*base(tmp_path), "--cap-usd", "5", "--prices", str(prices_file(tmp_path))]
    code, _, err = cli(tmp_path, capsys, *args)
    assert code == 2 and "--resume-after-stop" in err
    code, _, _ = cli(tmp_path, capsys, *args, "--resume-after-stop")
    assert code == 0


def test_cli_dry_run_over_a_refused_sidecar_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real_cases = load_cases()
    root = tmp_path / "R"

    def broken(start: datetime, end: datetime) -> list[dict]:
        raise er.RunnerRefused("log gone")

    go(tmp_path, root=root, case_list=real_cases, read_log=broken)
    args = [*base(tmp_path), "--cap-usd", "100", "--prices", str(prices_file(tmp_path))]
    code, out, _ = cli(tmp_path, capsys, *args)
    assert code == 1 and "Refused" in out and real_cases[0].case_id in out


def test_the_dry_run_over_the_real_cases_makes_zero_calls_for_every_arm(tmp_path: Path) -> None:
    real_cases = load_cases()
    for arm in es.ARMS:
        summary = go(
            tmp_path, arm=arm, case_list=real_cases, approve=False, call=boom, root=tmp_path / "R"
        )
        assert len(summary.to_run) == len(real_cases) and not math.isnan(summary.planned_usd)
    assert not (tmp_path / "R").exists()


# --- resume lock: settings fingerprint and prompt hash ---------------------


def first_run(tmp_path: Path, root: Path, arm: str = "grounded") -> None:
    go(tmp_path, root=root, arm=arm)
    start = ledger_lines(root)[0]
    assert "settings" in start and "tools" not in start["settings"]
    assert all("prompt_sha256" in r for r in ledger_lines(root) if r["kind"] == "reserve")


def assert_refused_without_a_call(tmp_path: Path, root: Path, match: str, **kw) -> None:
    before = (root / "ledger.jsonl").read_bytes()
    for approve in (False, True):  # the dry run refuses too
        with pytest.raises(er.RunnerRefused, match=match):
            go(tmp_path, root=root, approve=approve, call=boom, **kw)
    assert (root / "ledger.jsonl").read_bytes() == before


@pytest.mark.parametrize(
    ("changes", "key"),
    [
        ({"model": "other-model"}, "model"),
        ({"input_per_mtok": 99}, "input_per_mtok"),
        ({"max_output_tokens": 123}, "max_output_tokens"),
        ({"max_turns": 7}, "max_turns"),
    ],
)
def test_a_changed_setting_refuses_a_resume(tmp_path: Path, changes: dict, key: str) -> None:
    root = tmp_path / "root"
    first_run(tmp_path, root)
    prices = prices_file(tmp_path, **changes)
    assert_refused_without_a_call(
        tmp_path, root, f"settings changed since the run started: .*{key}", prices=prices
    )


def test_a_changed_case_prompt_refuses_a_resume(tmp_path: Path) -> None:
    root = tmp_path / "root"
    first_run(tmp_path, root)
    changed = cases()
    changed[1] = Case("case-2", "rag", "a different prompt", "min", "small")
    assert_refused_without_a_call(tmp_path, root, "prompt changed for case-2", case_list=changed)


def test_a_changed_judge_prompt_source_refuses_a_resume(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    first_run(tmp_path, root)
    edited = tmp_path / "eval_prompts.py"
    edited.write_text("# a different judge prompt\n")
    monkeypatch.setattr(er, "_PROMPTS_SOURCE", edited)
    assert_refused_without_a_call(tmp_path, root, "settings changed .*prompts_sha256")


def test_a_changed_tool_description_refuses_a_resume(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    first_run(tmp_path, root)
    monkeypatch.setitem(er.TOOL_DESCRIPTIONS, "search_wiki", "now does something else")
    assert_refused_without_a_call(tmp_path, root, "settings changed since the run started: tools")


def test_a_higher_cap_resumes_and_as_of_is_ignored(tmp_path: Path) -> None:
    root = tmp_path / "root"
    first_run(tmp_path, root)
    prices = prices_file(tmp_path, as_of="2030-01-01")
    again = go(tmp_path, root=root, approve=False, cap=500, prices=prices)
    assert again.run_id == ledger_lines(root)[0]["run_id"]


def test_a_legacy_start_line_without_settings_refuses(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "ledger.jsonl").write_text(json.dumps({"kind": "start", "run_id": "r1"}) + "\n")
    with pytest.raises(er.RunnerRefused, match="ledger has no settings fingerprint"):
        go(tmp_path, root=root, approve=False, call=boom)
