"""Compare what a run's ledger says it spent with what the provider says it billed (#60).

Three integer micro-USD totals, side by side:

* ledger   `spend.ledger`, written per charge in `Meter.charge` (float dollars, rounded here).
* trace    the `model.call` events in `trace.jsonl`, priced by `prices.cost_of_window`.
* provider an export `{model: {input_tokens, output_tokens, cache_creation_tokens,
           cache_read_tokens, cost_usd}}`, tokens priced by the same table.

Pass means the ledger agrees with the provider to the cent two ways: against the provider's
tokens priced by our table, and against the provider's own USD figure. The second is the
only check on the price table itself. Without `cost_usd` the tokens still reconcile but the
result is `price_table_unchecked`, which is not a pass.

No network and no key: the provider export is a file Ramsey saves from the Console. A file
that is missing, empty, non-finite or unpriced refuses; nothing is ever read as 0.
"""

from __future__ import annotations

import json
import math
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from prototyper.prices import cost_of_window
from prototyper.runfs import SPEND_LEDGER
from prototyper.trace import TRACE_FILE, read_events

EXIT_PASS, EXIT_FAIL, EXIT_PRICE_UNCHECKED = 0, 1, 3
TOLERANCE_MICRO_USD = 10_000  # one cent
_TOKENS = ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")


class ReconcileRefused(ValueError):
    """An input is missing, empty, non-finite or unpriced. Nothing was compared."""


def _ledger_micro(path: Path) -> tuple[int, int, int]:
    """(micro-USD, records, skipped lines). Re-read here so a bad line is counted, not lost."""
    if not path.is_file():
        raise ReconcileRefused(f"no ledger at {path}")
    total, records, skipped = 0.0, 0, 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            cost = float(line[:-1]) if line.endswith(";") else math.nan
        except ValueError:
            cost = math.nan
        if not math.isfinite(cost) or cost < 0:
            skipped += 1
            continue
        total += cost
        records += 1
    if records == 0:
        raise ReconcileRefused(f"ledger {path} holds no complete record")
    return round(total * 1_000_000), records, skipped


def _trace_micro(path: Path) -> int | None:
    if not path.is_file():
        raise ReconcileRefused(f"no trace at {path}")
    by_model: dict[str, dict[str, int]] = {}
    for event in read_events(path):
        if event.get("event") != "model.call":
            continue
        usage = event.get("usage") or {}
        bucket = by_model.setdefault(str(usage.get("model")), dict.fromkeys(_TOKENS, 0))
        for key in _TOKENS:
            bucket[key] += int(usage.get(key) or 0)
    return cost_of_window(by_model) if by_model else None


def _usd_to_micro(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ReconcileRefused(f"{where}: cost_usd must be a finite number, got {value!r}")
    if value < 0:
        raise ReconcileRefused(f"{where}: cost_usd is negative")
    return int((Decimal(str(value)) * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))


def _provider(path: Path) -> tuple[int, int | None]:
    """(tokens priced by our table, the provider's own USD total or None if not given)."""
    if not path.is_file():
        raise ReconcileRefused(f"no provider usage file at {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "null", parse_constant=_no_const)
    except ValueError as err:
        raise ReconcileRefused(f"provider usage file is not valid JSON: {err}") from None
    if not isinstance(data, dict) or not data:
        raise ReconcileRefused("provider usage file holds no models; nothing was measured")
    tokens: dict[str, dict[str, int]] = {}
    costs: list[int] = []
    for model, row in data.items():
        if not isinstance(row, dict):
            raise ReconcileRefused(f"provider usage for {model!r} is not an object")
        tokens[model] = {key: row.get(key, _MISSING) for key in _TOKENS}
        if _MISSING in tokens[model].values():
            raise ReconcileRefused(f"provider usage for {model!r} lacks a token counter")
        if "cost_usd" in row:
            costs.append(_usd_to_micro(row["cost_usd"], model))
    if costs and len(costs) != len(data):
        raise ReconcileRefused("cost_usd is given for some models and not others")
    try:
        priced = cost_of_window(tokens)
    except (ValueError, KeyError) as err:
        raise ReconcileRefused(f"provider usage cannot be priced: {err}") from None
    return priced, (sum(costs) if costs else None)


_MISSING = object()


def _no_const(name: str) -> Any:
    raise ValueError(f"non-finite constant {name}")


def reconcile(run_dir: Path, provider_usage: Path) -> tuple[dict[str, Any], int]:
    """The three totals as a report, and the exit code (0 pass, 1 differ, 3 price unchecked).
    Raises ReconcileRefused when an input cannot be read as a measurement."""
    ledger, records, skipped = _ledger_micro(run_dir / SPEND_LEDGER)
    trace = _trace_micro(run_dir / TRACE_FILE)
    priced, billed = _provider(provider_usage)
    tokens_agree = abs(ledger - priced) < TOLERANCE_MICRO_USD
    usd_agrees = billed is not None and abs(ledger - billed) < TOLERANCE_MICRO_USD
    report: dict[str, Any] = {
        "ledger_micro_usd": ledger,
        "ledger_records": records,
        "ledger_skipped_lines": skipped,
        "trace_micro_usd": trace,
        "provider_priced_micro_usd": priced,
        "provider_cost_micro_usd": billed,
        "trace_minus_ledger_micro_usd": None if trace is None else trace - ledger,
        "provider_above_ledger": max(priced, billed or 0) - ledger >= TOLERANCE_MICRO_USD,
        "price_table_unchecked": billed is None,
        "tolerance_micro_usd": TOLERANCE_MICRO_USD,
    }
    if not tokens_agree or (billed is not None and not usd_agrees):
        report["verdict"] = "differ"
        return report, EXIT_FAIL
    if billed is None:
        report["verdict"] = "price_table_unchecked"
        return report, EXIT_PRICE_UNCHECKED
    report["verdict"] = "agree"
    return report, EXIT_PASS
