"""Billing guard (a key in the launch shell) and the 'computed, not paid' cost label."""

from __future__ import annotations

import pytest

from tools.benchmark import build
from tools.benchmark.tests.build_helpers import make_env
from tools.benchmark.tests.test_table import dump, make_record, run_table


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


SECRET = "sk-ant-SECRET-VALUE-0123456789"
KEY_VARS = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"]


@pytest.mark.parametrize("name", KEY_VARS)
def test_preflight_refuses_when_a_billing_key_is_set_and_never_shows_the_value(
    env, monkeypatch, name
):
    monkeypatch.setenv(name, SECRET)
    code, out = env.run("preflight", "--projects-dir", str(env.projects))
    assert code != 0
    assert "subscription login" in out and "bill per token" in out
    assert SECRET not in out


@pytest.mark.parametrize("name", KEY_VARS)
def test_start_refuses_when_a_billing_key_is_set_and_writes_nothing(env, monkeypatch, name):
    before = env.ledger_bytes()
    monkeypatch.setenv(name, SECRET)
    code, out = env.start(build_id="b1")
    assert code != 0 and "subscription login" in out
    assert SECRET not in out
    assert not env.has_marker() and env.ledger_bytes() == before


def test_an_empty_billing_variable_is_not_a_key(env, monkeypatch):
    for name in KEY_VARS:
        monkeypatch.setenv(name, "")
    assert env.run("preflight", "--projects-dir", str(env.projects))[0] == 0


def test_break_it_without_a_key_preflight_and_start_pass(env):
    assert env.run("preflight", "--projects-dir", str(env.projects))[0] == 0
    assert env.start(build_id="b1")[0] == 0


def test_break_it_the_check_is_what_refuses(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setattr(build, "billing_key_present", lambda: False)
    assert env.run("preflight", "--projects-dir", str(env.projects))[0] == 0


# ---- computed, not paid -------------------------------------------------------------------


def test_the_label_says_computed_and_not_paid():
    assert "computed from token counts" in build.COST_COMPUTED_LINE
    assert "not money paid" in build.COST_COMPUTED_LINE


def test_table_footer_carries_the_label(env, capsys):
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert build.COST_COMPUTED_LINE in out


def test_approve_prints_the_label(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert build.COST_COMPUTED_LINE in env.approve()[1]


def test_start_and_finish_print_the_label(env):
    code, out = env.start(build_id="b1")
    assert code == 0 and build.COST_COMPUTED_LINE in out
    env.spend(10, 5, 300_000)
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0 and build.COST_COMPUTED_LINE in out


def test_break_it_a_changed_label_is_what_the_output_shows(env, monkeypatch):
    monkeypatch.setattr(build, "COST_COMPUTED_LINE", "SENTINEL-LABEL")
    assert "SENTINEL-LABEL" in env.start(build_id="b1")[1]


# ---- finish: an unreadable source beside a read session ------------------------------------


def test_finish_refuses_one_session_plus_an_unreadable_file_and_keeps_the_marker(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.spend(10, 5, 300_000)
    env.spend(10, 10, 200_000).chmod(0)  # could hold a second session
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0
    before = env.ledger_bytes()
    try:
        code, out = env.finish("b1", "--not-accepted")
    finally:
        for f in env.projects.glob("*.jsonl"):
            f.chmod(0o644)
    assert code != 0
    assert "could not be read" in out and "build abort b1" in out and "re-run `finish`" in out
    assert env.has_marker() and env.ledger_bytes() == before
    assert not (env.records / "b1.json").exists()


def test_finish_with_zero_sessions_still_settles_unmeasured_at_reserve(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0, out
    assert not env.has_marker()
    settle = env.settles("b1")[-1]
    assert settle["basis"] == "unmeasured"
