"""Tests for the prompt-variant comparison (evals/variants.py). Offline: scripted model only."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.run import compute_metrics, load_cases, run_all
from evals.variants import (
    VARIANTS,
    PromptVariantLLM,
    compare_variants,
    dry_run_llm,
    main,
    sign_test_p,
    sign_tests,
    wilson,
)

PROMPT = (
    "# Layout: x\n\n# Brief\n"
    + "A long brief about the launch of a new product. " * 4
    + "\n\n# Source facts\nintro\n\n<source_facts>\nfact one\nfact two\n</source_facts>\n\n# Rules\n- r"
)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def cases():
    return load_cases()


@pytest.fixture(scope="module")
def dry(cases):
    return _run(compare_variants(cases, list(VARIANTS), dry_run_llm))


def test_every_variant_changes_the_prompt() -> None:
    base = VARIANTS["baseline"](PROMPT)
    assert base == PROMPT
    for name, transform in VARIANTS.items():
        if name != "baseline":
            assert transform(PROMPT) != base, name


def test_facts_stripped_removes_block_and_terse_keeps_facts() -> None:
    assert "fact one" not in VARIANTS["facts_stripped"](PROMPT)
    assert "fact one" in VARIANTS["terse_brief"](PROMPT)
    assert "# Rules" in VARIANTS["terse_brief"](PROMPT)


def test_baseline_equals_plain_run_all(cases, dry) -> None:
    plain = compute_metrics(_run(run_all(cases)))
    assert dry["baseline"].metrics == plain
    assert dry["baseline"].metrics["contract_pass_rate"] == 58.3
    assert dry["baseline"].metrics["scored"] == 12
    assert dry["baseline"].metrics["total_llm_calls"] > 0


def test_dry_run_cannot_see_prompt_prose(dry) -> None:
    # Known dry-run limit: the scripted model reads only the facts block, so contract pass
    # is identical across variants and no pair is discordant.
    pairs = sign_tests(dry)
    assert all(p.discordant == 0 for p in pairs)
    # Deviation from the plan: it expected grounding to drop under facts_stripped. It does
    # not: with no facts block the scripted model falls back to a LOREM list whose words
    # overlap the case facts, so grounding is equal here. The limit is wider than planned.
    assert (
        dry["facts_stripped"].metrics["grounding_rate"] <= dry["baseline"].metrics["grounding_rate"]
    )


def test_sign_test_hand_values() -> None:
    assert sign_test_p(7, 0) == pytest.approx(0.015625)
    assert sign_test_p(3, 3) == 1.0
    assert sign_test_p(0, 0) == 1.0


def test_wilson_7_of_12() -> None:
    lo, hi = wilson(7, 12)  # type: ignore[misc]
    assert lo == pytest.approx(0.320, abs=2e-3)
    assert hi == pytest.approx(0.807, abs=2e-3)
    assert wilson(0, 0) is None


def test_underpowered_warning_prints_below_six_discordant(dry) -> None:
    from evals.variants import Comparison, PairResult, format_report

    def pair(a_only: int) -> PairResult:
        d = a_only
        return PairResult("a", "b", a_only, 0, 0, sign_test_p(a_only, 0), d < 6)

    low = format_report(Comparison(dry, [pair(5)]), dry_run=False)
    assert "underpowered: 5 discordant pairs, 6 needed" in low
    at_six = format_report(Comparison(dry, [pair(6)]), dry_run=False)
    assert "underpowered" not in at_six


def test_errored_case_excluded_and_counted(cases) -> None:
    class Boom:
        calls = 0

        async def complete_structured(self, prompt, schema, *, images=()):
            self.calls += 1
            raise RuntimeError("down")

    def make(case):
        return Boom() if case.case_id == cases[0].case_id else dry_run_llm(case)

    out = _run(compare_variants(cases, ["baseline"], make))
    m = out["baseline"].metrics
    assert m["errors"] == 1 and m["scored"] == len(cases) - 1
    assert out["baseline"].n == len(cases) - 1


def test_all_error_variant_has_no_rate_and_is_left_out(cases) -> None:
    def make(case):
        raise RuntimeError("no provider")

    out = _run(compare_variants(cases, ["baseline", "terse_brief"], make))
    assert out["baseline"].rate is None and out["baseline"].ci is None
    assert sign_tests(out) == []


def test_unknown_variant_raises(cases) -> None:
    with pytest.raises(KeyError):
        _run(compare_variants(cases, ["nope"], dry_run_llm))


def test_wrapper_delegates_calls(cases) -> None:
    inner = dry_run_llm(cases[0])
    w = PromptVariantLLM(inner, VARIANTS["baseline"])
    assert w.calls == 0
    _run(w.complete_structured(PROMPT, {}))
    assert w.calls == inner.calls == 1


def test_cli_json_parses(capsys: pytest.CaptureFixture) -> None:
    assert main(["--dry-run", "--json"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out[out.index("{") :])
    assert set(data["variants"]) == set(VARIANTS)
    assert "not which prompt is better" in data["note"]
