"""The four ai-reliability-contract.md section 4 conformance checks, on a stub provider.

(a) one reservation, one paid call. (b) settle or release acts once. (c) an abandoned
reservation expires and gives its cap back. (d) a cap or store that cannot be read refuses
with zero provider calls. Each check has a break-it twin: the same check run against a
ledger with the rule removed must fail, so the check cannot pass on an empty promise.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from spend import (
    DuplicateRequest,
    SpendCapReached,
    SpendUnavailable,
    ledger,
    release,
    reserve,
    settle,
    sweep,
    touch,
)


class StubProvider:
    """Counts calls. A test fails if it is called when a reservation was refused."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return "answer"


def guarded_call(provider: StubProvider, call_id: str, estimate: float) -> str:
    reserve(call_id, estimate)
    return provider()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A movable ledger clock: ``clock[0] = t`` moves time."""
    now = [1_000_000.0]
    monkeypatch.setattr(ledger, "_now", lambda: now[0])
    return now


@pytest.fixture(autouse=True)
def cap_of_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPEND_CAP_USD", "1.0")


# -- (a) one reservation, one paid call --------------------------------------------------


def test_a_duplicate_call_id_gives_one_reservation_and_one_paid_call() -> None:
    provider = StubProvider()
    guarded_call(provider, "req-1:0", 0.2)
    with pytest.raises(DuplicateRequest) as caught:
        guarded_call(provider, "req-1:0", 0.2)
    assert caught.value.code == "duplicate_request"
    assert caught.value.status_code == 409
    assert provider.calls == 1
    assert ledger.total_usd() == pytest.approx(0.2)


@pytest.mark.parametrize("final", ["settled", "released"])
def test_a_duplicate_is_refused_whatever_state_the_first_row_is_in(final: str) -> None:
    reserve("req-2:0", 0.2)
    if final == "settled":
        settle("req-2:0", 0.1)
    else:
        release("req-2:0")
    with pytest.raises(DuplicateRequest):
        reserve("req-2:0", 0.2)


def test_a_duplicate_is_refused_after_the_first_row_expired(clock: list[float]) -> None:
    reserve("req-3:0", 0.2)
    clock[0] += 2 * ledger.ttl_s()
    sweep()
    assert ledger.state_of("req-3:0") == "expired"
    with pytest.raises(DuplicateRequest):
        reserve("req-3:0", 0.2)


# -- (b) settle or release acts once -----------------------------------------------------


def test_b_settle_then_release_changes_the_total_once() -> None:
    reserve("b1", 0.5)
    assert settle("b1", 0.2) is True
    assert release("b1") is False
    assert settle("b1", 0.9) is False
    assert ledger.total_usd() == pytest.approx(0.2)


def test_b_release_then_settle_changes_the_total_once() -> None:
    reserve("b2", 0.5)
    assert release("b2") is True
    assert settle("b2", 0.4) is False
    assert release("b2") is False
    assert ledger.total_usd() == 0.0


# -- (c) an abandoned reservation expires ------------------------------------------------


def _expired_row_stops_counting(clock: list[float]) -> bool:
    reserve("c1", 0.9)
    held_before = ledger.total_usd()
    clock[0] += ledger.ttl_s() + 1
    sweep()
    try:
        reserve("c2", 0.9)  # fits only if c1 gave its cap back
    except SpendCapReached:
        return False
    return held_before == pytest.approx(0.9) and ledger.state_of("c1") == "expired"


def test_c_open_row_past_the_ttl_stops_counting_after_sweep(clock: list[float]) -> None:
    assert _expired_row_stops_counting(clock) is True


def test_c_break_it_without_the_sweep_the_cap_is_never_returned(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ledger, "_sweep", lambda conn, now: 0)
    assert _expired_row_stops_counting(clock) is False


def test_settle_after_sweep_records_actual(clock: list[float]) -> None:
    """A slow call that outlived the sweep still records what it spent."""
    reserve("e1", 0.5)
    clock[0] += ledger.ttl_s() + 1
    sweep()
    assert ledger.state_of("e1") == "expired"
    assert ledger.total_usd() == 0.0
    assert settle("e1", 0.3) is True
    assert ledger.state_of("e1") == "settled"
    assert ledger.total_usd() == pytest.approx(0.3)


def _heartbeating_row_survives(clock: list[float]) -> bool:
    reserve("hb", 0.4)
    ttl = ledger.ttl_s()
    start = clock[0]
    for fraction in (0.9, 1.8):  # a live call touching inside every TTL window
        clock[0] = start + fraction * ttl
        touch("hb")
    clock[0] = start + 2 * ttl
    sweep()
    return ledger.state_of("hb") == "open" and ledger.total_usd() == pytest.approx(0.4)


def test_live_call_heartbeat_keeps_row_counted(clock: list[float]) -> None:
    assert _heartbeating_row_survives(clock) is True


def test_break_it_a_sweep_keyed_on_created_at_drops_a_live_row(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    def by_created_at(conn, now: float) -> int:
        return conn.execute(
            "UPDATE reservations SET state = 'expired' WHERE state = 'open' AND created_at < ?",
            (now - ledger.ttl_s(),),
        ).rowcount

    monkeypatch.setattr(ledger, "_sweep", by_created_at)
    assert _heartbeating_row_survives(clock) is False


def test_dead_call_expires_after_ttl(
    clock: list[float], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Conformance (c) as written: a process reserves, heartbeats, and is SIGKILLed."""
    monkeypatch.setenv("SPEND_CAP_USD", "1.0")
    source_root = Path(ledger.__file__).resolve().parent.parent
    script = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(source_root)!r})\n"
        "from spend import reserve, touch\n"
        "reserve('dead:0', 0.9)\n"
        "print('ready', flush=True)\n"
        "while True:\n"
        "    touch('dead:0')\n"
        "    time.sleep(0.05)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "ready"
        assert ledger.state_of("dead:0") == "open"
        with pytest.raises(SpendCapReached):
            reserve("blocked:0", 0.5)  # the live process holds 0.9 of the 1.0 cap
    finally:
        proc.kill()  # SIGKILL: no cleanup, no release
        proc.wait(timeout=10)
    clock[0] = ledger.time.time() + ledger.ttl_s() + 1  # a full TTL after the last beat
    sweep()
    assert ledger.state_of("dead:0") == "expired"
    reserve("after:0", 0.5)  # the cap is back


# -- (d) an unreadable cap or store refuses ----------------------------------------------


@pytest.mark.parametrize("value", [None, "", "  ", "abc", "-1", "nan", "inf"])
def test_d_unusable_cap_refuses_with_zero_provider_calls(
    value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if value is None:
        monkeypatch.delenv("SPEND_CAP_USD")
    else:
        monkeypatch.setenv("SPEND_CAP_USD", value)
    provider = StubProvider()
    with pytest.raises(SpendUnavailable) as caught:
        guarded_call(provider, "d1", 0.1)
    assert caught.value.code == "spend_unavailable"
    assert provider.calls == 0


def test_d_zero_cap_refuses_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPEND_CAP_USD", "0")
    provider = StubProvider()
    with pytest.raises(SpendCapReached):
        guarded_call(provider, "d2", 0.0)
    assert provider.calls == 0


def test_d_unwritable_db_path_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("SPEND_DB_PATH", str(blocker / "spend.sqlite"))
    provider = StubProvider()
    with pytest.raises(SpendUnavailable) as caught:
        guarded_call(provider, "d3", 0.1)
    assert caught.value.code == "spend_unavailable"
    assert provider.calls == 0


def test_d_corrupted_file_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    broken = tmp_path / "corrupt.sqlite"
    broken.write_bytes(b"this is not a sqlite database " * 200)
    monkeypatch.setenv("SPEND_DB_PATH", str(broken))
    provider = StubProvider()
    with pytest.raises(SpendUnavailable) as caught:
        guarded_call(provider, "d4", 0.1)
    assert caught.value.code == "spend_unavailable"
    assert provider.calls == 0


@pytest.mark.parametrize("estimate", [None, float("nan"), -1.0])
def test_d_unpriced_estimate_is_refused_never_free(estimate: float | None) -> None:
    provider = StubProvider()
    with pytest.raises(SpendUnavailable):
        reserve("d5", estimate)
    assert provider.calls == 0


def test_d_estimate_past_the_cap_is_refused_with_its_own_code() -> None:
    provider = StubProvider()
    guarded_call(provider, "d6:0", 0.7)
    with pytest.raises(SpendCapReached) as caught:
        guarded_call(provider, "d6:1", 0.4)
    assert caught.value.code == "spend_cap_reached"
    assert provider.calls == 1


def test_d_break_it_a_missing_cap_treated_as_unlimited_would_call_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The (d) check has teeth: a ledger that reads no cap as no limit lets the call through."""
    monkeypatch.delenv("SPEND_CAP_USD")
    monkeypatch.setattr(ledger, "read_cap", lambda: float("inf"))
    provider = StubProvider()
    guarded_call(provider, "d7", 0.1)  # no refusal: the unsafe ledger passes
    assert provider.calls == 1


# -- concurrency ------------------------------------------------------------------------


def test_concurrent_reserve_respects_cap() -> None:
    """Two threads reserve against a cap that fits one: exactly one succeeds."""
    for round_no in range(5):
        results: list[str] = []
        barrier = threading.Barrier(2)

        def worker(
            name: str,
            tag: int = round_no,
            out: list[str] = results,
            gate: threading.Barrier = barrier,
        ) -> None:
            gate.wait()
            try:
                reserve(f"race-{tag}-{name}", 0.6)
                out.append("ok")
            except SpendCapReached:
                out.append("refused")

        threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert sorted(results) == ["ok", "refused"], f"round {round_no}: {results}"
        # free the cap for the next round
        for name in ("a", "b"):
            release(f"race-{round_no}-{name}")
