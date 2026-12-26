"""`prototyper reconcile` (#60 step 4): ledger vs trace vs the provider's export.

All inputs are hand-built files; no network, no key. One call here is 500k input and 50k
output tokens on sonnet: 1.00 + 0.50 = 1.50 USD, 1_500_000 micro-USD.
"""

import json

import pytest

from prototyper import cli as cli_mod

MODEL = "claude-sonnet-5-5"
CALL = {"input_tokens": 500_000, "output_tokens": 50_000}
CALL_USD = 1.5


def _tokens(calls=1, **over):
    row = {
        "input_tokens": CALL["input_tokens"] * calls,
        "output_tokens": CALL["output_tokens"] * calls,
        "cache_creation_tokens": 0,
        "cache_read_tokens": 0,
    }
    return {**row, **over}


def _run_dir(tmp_path, *, ledger=(CALL_USD,), traced=1, ledger_text=None):
    d = tmp_path / "run"
    d.mkdir()
    text = ledger_text if ledger_text is not None else "".join(f"{c!r};\n" for c in ledger)
    (d / "spend.ledger").write_text(text)
    events = [
        {"event": "model.call", "usage": {"model": MODEL, **_tokens(), "extra": 0}}
        for _ in range(traced)
    ]
    (d / "trace.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return d


def _provider(tmp_path, row, name="provider.json"):
    f = tmp_path / name
    f.write_text(json.dumps({MODEL: row}))
    return f


def _reconcile(run_dir, provider, capsys):
    code = cli_mod.main(
        ["reconcile", "--run-dir", str(run_dir), "--provider-usage", str(provider)], env={}
    )
    out, err = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else None), err


def test_agreeing_ledger_and_provider_pass(tmp_path, capsys):
    f = _provider(tmp_path, _tokens(cost_usd=CALL_USD))
    code, report, _ = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 0 and report["verdict"] == "agree"
    assert report["ledger_micro_usd"] == report["provider_priced_micro_usd"] == 1_500_000
    assert report["provider_cost_micro_usd"] == 1_500_000 and report["trace_micro_usd"] == 1_500_000


def test_two_cents_apart_fails_and_names_the_figures(tmp_path, capsys):
    f = _provider(tmp_path, _tokens(cost_usd=CALL_USD + 0.02))
    code, report, err = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 1 and report["verdict"] == "differ" and "differ" in err
    assert (
        report["ledger_micro_usd"] == 1_500_000 and report["provider_cost_micro_usd"] == 1_520_000
    )


def test_provider_tokens_two_cents_above_the_ledger_fail_loudly(tmp_path, capsys):
    f = _provider(tmp_path, _tokens(output_tokens=52_000, cost_usd=1.52))
    code, report, err = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 1 and report["provider_above_ledger"] is True and "ABOVE the ledger" in err


def test_a_call_killed_after_payment_is_in_the_ledger_only_and_still_passes(tmp_path, capsys):
    run = _run_dir(tmp_path, ledger=(CALL_USD, CALL_USD), traced=1)
    f = _provider(tmp_path, _tokens(calls=2, cost_usd=2 * CALL_USD))
    code, report, _ = _reconcile(run, f, capsys)
    assert code == 0 and report["trace_minus_ledger_micro_usd"] == -1_500_000


def test_tokens_agree_but_provider_usd_differs_is_a_wrong_price_table(tmp_path, capsys):
    f = _provider(tmp_path, _tokens(cost_usd=CALL_USD + 0.05))
    code, report, _ = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 1
    assert report["ledger_micro_usd"] == report["provider_priced_micro_usd"]  # tokens agree
    assert report["provider_cost_micro_usd"] != report["ledger_micro_usd"]


def test_no_cost_usd_reconciles_tokens_but_is_not_a_pass(tmp_path, capsys):
    f = _provider(tmp_path, _tokens())
    code, report, err = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 3 and report["price_table_unchecked"] is True
    assert report["verdict"] == "price_table_unchecked" and "not a pass" in err


def test_a_garbled_middle_ledger_line_is_counted_not_dropped_silently(tmp_path, capsys):
    run = _run_dir(tmp_path, ledger_text="0.75;\n0.7x;\n0.75;\n")
    f = _provider(tmp_path, _tokens(cost_usd=CALL_USD))
    code, report, _ = _reconcile(run, f, capsys)
    assert report["ledger_skipped_lines"] == 1 and report["ledger_records"] == 2 and code == 0


@pytest.mark.parametrize("content", ["", "{}", "null", "[]", "not json"])
def test_an_empty_or_unreadable_provider_file_refuses(tmp_path, capsys, content):
    f = tmp_path / "p.json"
    f.write_text(content)
    code, report, err = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 1 and report is None and "refused" in err


def test_a_missing_provider_file_and_missing_ledger_refuse(tmp_path, capsys):
    code, _, err = _reconcile(_run_dir(tmp_path), tmp_path / "nope.json", capsys)
    assert code == 1 and "refused" in err
    empty = tmp_path / "empty"
    empty.mkdir()
    f = _provider(tmp_path, _tokens(cost_usd=1.0))
    code, _, err = _reconcile(empty, f, capsys)
    assert code == 1 and "refused" in err


def test_an_empty_ledger_is_not_read_as_zero(tmp_path, capsys):
    f = _provider(tmp_path, _tokens(cost_usd=CALL_USD))
    code, _, err = _reconcile(_run_dir(tmp_path, ledger_text=""), f, capsys)
    assert code == 1 and "no complete record" in err


def test_an_unpriced_model_refuses(tmp_path, capsys):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"claude-unknown-9": _tokens(cost_usd=1.0)}))
    code, _, err = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 1 and "refused" in err


@pytest.mark.parametrize("bad", ["NaN", "Infinity", '"1.5"', "-1"])
def test_a_non_finite_or_malformed_cost_refuses(tmp_path, capsys, bad):
    f = tmp_path / "p.json"
    row = json.dumps(_tokens())[:-1] + f', "cost_usd": {bad}' + "}"
    f.write_text(f'{{"{MODEL}": {row}}}')
    code, _, err = _reconcile(_run_dir(tmp_path), f, capsys)
    assert code == 1 and "refused" in err


def test_a_missing_token_counter_refuses(tmp_path, capsys):
    row = _tokens(cost_usd=CALL_USD)
    del row["cache_read_tokens"]
    code, _, err = _reconcile(_run_dir(tmp_path), _provider(tmp_path, row), capsys)
    assert code == 1 and "lacks a token counter" in err


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        cli_mod.main(["reconcile", "--help"], env={})
    assert exc.value.code == 0
