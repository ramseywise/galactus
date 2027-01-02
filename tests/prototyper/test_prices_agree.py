"""The prototyper's price table and the kit's have one source and cannot go stale quietly (#80.2)."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from prototyper import prices
from prototyper.prices import MAX_AGE_DAYS, load_table, staleness

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "template" / "llm" / "llm_kit.py"
sys.path.insert(0, str(ROOT / "tools" / "template"))
import gen_kit_prices  # noqa: E402


def kit_prices() -> dict[str, tuple[float, float]]:
    spec = importlib.util.spec_from_file_location("llm_kit_under_test", KIT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PRICES


def test_kit_and_prototyper_agree_on_every_model_and_rate() -> None:
    kit = kit_prices()
    # The kit calls Anthropic only, so it carries exactly the table's Anthropic rows.
    ours = {m for m, provider in prices.PROVIDER_BY_MODEL.items() if provider == "anthropic"}
    assert ours, "no Anthropic rows in prices.json"
    assert set(kit) == ours, (
        f"only in kit: {sorted(set(kit) - ours)}; only in prototyper: {sorted(ours - set(kit))}"
    )
    for model, (price_in, price_out) in kit.items():
        assert price_in == prices.PRICES[model].input_per_mtok, model
        assert price_out == prices.PRICES[model].output_per_mtok, model


def test_kit_prices_block_is_current() -> None:
    source = KIT.read_text()
    assert gen_kit_prices.replace_block(source, gen_kit_prices.render_block()) == source, (
        "llm_kit.py PRICES block is stale; run `uv run python tools/template/gen_kit_prices.py`"
    )


def test_staleness_within_limit_passes() -> None:
    today = date(2027, 1, 31)
    assert staleness(today - timedelta(days=MAX_AGE_DAYS), today) is None


def test_staleness_older_than_limit_fails() -> None:
    today = date(2027, 1, 31)
    reason = staleness(today - timedelta(days=MAX_AGE_DAYS + 1), today)
    assert reason and "days ago" in reason


def test_staleness_unset_fails() -> None:
    reason = staleness(None, date(2027, 1, 31))
    assert reason and "not checked" in reason


def test_load_table_reads_checked_date(tmp_path: Path) -> None:
    row = {"input": 1.0, "output": 2.0, "cache_read": None, "cache_write": None}
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"checked": "2027-01-02", "models": {"m": row}}))
    table, checked = load_table(path)
    assert checked == date(2027, 1, 2)
    assert table["m"].input_per_mtok == 1.0


def test_prices_json_checked_is_set_and_fresh() -> None:
    """Red until a person compares the rates to the vendor page and sets `checked` (plan step 4b).

    This fails on a calendar date with no code change; that is intended.
    """
    reason = staleness(prices.CHECKED, date.today())
    assert reason is None, reason
