"""Tests for the seeded scripted model and the by-n report (evals/search_eval.py).

Offline: scripted model only. The by-n numbers come from stipulated breach rates,
so assertions here are about the harness, not about search.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.run import load_cases
from evals.search_eval import (
    CAVEAT,
    HEADER,
    REPAIR_MARKER,
    NRow,
    SeededScriptedLLM,
    format_search_report,
    grounding_fell,
    main,
    seeded_llm_for,
    sweep,
)
from search import BestOfNLLM

from generate import build_prompt, build_repair_prompt, schema_for
from guardrails.validator import validate
from layout.contract import load_template_cached
from models import PipelineState

SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def cases():
    return load_cases()


@pytest.fixture(scope="module")
def template(cases):
    return load_template_cached(cases[0].template_id)


@pytest.fixture(scope="module")
def prompt(cases, template) -> str:
    c = cases[0]
    state = PipelineState(
        job_id="x", prompt=c.prompt, sender_facts=c.sender_facts, receiver_facts=c.receiver_facts
    )
    return build_prompt(state, template)


def _seeded(template, seed=0, p=0.5, case_id="c", **kw) -> SeededScriptedLLM:
    return SeededScriptedLLM(template, seed=seed, case_id=case_id, p_breach=p, **kw)


def _draws(llm, prompt, k) -> list[dict[str, Any]]:
    async def go():
        return [await llm.complete_structured(prompt, SCHEMA) for _ in range(k)]

    return _run(go())


# ---------------------------------------------------------------------------
# SeededScriptedLLM
# ---------------------------------------------------------------------------


def test_seeded_same_seed_gives_identical_drafts(template, prompt):
    a = _draws(_seeded(template, seed=3), prompt, 10)
    b = _draws(_seeded(template, seed=3), prompt, 10)
    assert a == b


def test_seeded_different_seeds_give_distinct_first_drafts(template, prompt):
    firsts = {json.dumps(_draws(_seeded(template, seed=s), prompt, 1)[0]) for s in range(20)}
    assert len(firsts) >= 2


def test_two_consecutive_first_pass_calls_can_differ(template, prompt):
    drafts = _draws(_seeded(template, seed=1), prompt, 20)
    assert len({json.dumps(d) for d in drafts}) >= 2


def test_seeded_breach_rate_tracks_p_breach(template, prompt):
    llm = _seeded(template, seed=0, p=0.3)
    _draws(llm, prompt, 400)
    assert llm.first_pass_draws == 400
    assert abs(llm.first_pass_breaches / 400 - 0.3) <= 0.05


def test_breaching_draw_violates_and_fitting_draw_passes(template, prompt):
    llm = _seeded(template, seed=2, p=0.5)
    for draft in _draws(llm, prompt, 30):
        assert isinstance(validate(draft, template), list)
    always = _draws(_seeded(template, p=1.0), prompt, 3)
    never = _draws(_seeded(template, p=0.0), prompt, 3)
    assert all(validate(d, template) for d in always)
    assert not any(validate(d, template) for d in never)


def test_breaching_samples_differ_in_overshoot(template, prompt):
    drafts = _draws(_seeded(template, p=1.0), prompt, 20)
    assert len({len(d["headline"].split()) for d in drafts}) >= 2


def test_repair_prompt_tightens_on_a_non_stubborn_case(template, prompt):
    llm = _seeded(template, p=1.0)
    first = _draws(llm, prompt, 1)[0]
    violations = validate(first, template)
    assert violations
    repair = build_repair_prompt(first, violations, template)
    assert REPAIR_MARKER in repair
    fixed = _run(llm.complete_structured(repair, schema_for(template)))
    assert not validate(fixed, template)


def test_stubborn_case_never_tightens(cases):
    case = next(c for c in cases if c.case_id == "no-facts-at-all")
    template = load_template_cached(case.template_id)
    llm = seeded_llm_for(case, template, seed=0, p_breach=0.0)
    state = PipelineState(job_id="x", prompt=case.prompt)
    first_prompt = build_prompt(state, template)
    first = _draws(llm, first_prompt, 1)[0]
    assert validate(first, template)
    repair = build_repair_prompt(first, validate(first, template), template)
    again = _run(llm.complete_structured(repair, schema_for(template)))
    assert validate(again, template)


def test_unknown_breach_vocabulary_is_rejected(template):
    with pytest.raises(ValueError):
        _seeded(template, breach_vocabulary="nope")


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def rows(cases) -> list[NRow]:
    return _run(sweep(cases))


def test_sweep_has_the_four_rows(rows):
    assert [r.n for r in rows] == [1, 2, 4, 8]
    assert all(r.scored > 0 for r in rows)
    assert len({r.scored for r in rows}) == 1


def test_first_pass_valid_at_n8_is_at_least_n1(rows):
    # A property of the harness under stipulated rates, not a finding: the n draws
    # are nested prefixes of one seeded stream and the rank prefers a passing draft.
    assert rows[-1].first_pass_valid >= rows[0].first_pass_valid
    assert [r.first_pass_valid for r in rows] == sorted(r.first_pass_valid for r in rows)


def test_rows_differ_for_a_non_zero_breach_rate(rows):
    assert len({r.first_pass_valid for r in rows}) > 1


def test_mean_calls_at_n1_is_one_plus_mean_repairs(rows):
    assert rows[0].mean_calls == pytest.approx(1 + rows[0].mean_repairs, abs=0.01)


def test_calls_grow_with_n(rows):
    calls = [r.mean_calls for r in rows]
    assert calls == sorted(calls) and calls[-1] > calls[0]


def test_zero_breach_rate_gives_a_flat_curve(cases):
    flat = _run(sweep(cases, p_breach=0.0, seeds=range(2)))
    # Only the stubborn case breaches, at every n alike.
    assert len({r.first_pass_valid for r in flat}) == 1
    assert len({r.grounding for r in flat}) == 1


def test_grounding_cannot_move_on_the_shipped_facts_model(rows):
    assert len({r.grounding for r in rows}) == 1
    assert not grounding_fell(rows)


def test_second_case_also_gets_n_samples(cases, template):
    async def go():
        out = []
        for case in cases[:2]:
            t = load_template_cached(case.template_id)
            inner = seeded_llm_for(case, t, seed=0, p_breach=1.0)
            wrapper = BestOfNLLM(inner, t, 4)
            from evals.run import run_case

            result = await run_case(case, wrapper)
            out.append((result.llm_calls, result.repair_attempts))
        return out

    (c1, r1), (c2, r2) = _run(go())
    # Per-case, not a running total: each case made 4 samples plus its own repairs.
    assert c1 == 4 + r1
    assert c2 == 4 + r2


def test_grounding_warning_fires_on_off_fact_breaches(cases):
    off = _run(
        sweep(cases, breach_vocabulary="off_facts", p_off_facts=1.0, p_breach=0.5, seeds=range(3))
    )
    assert grounding_fell(off)
    assert "WARNING: grounding rate fell" in format_search_report(off)


def test_report_has_header_caveat_and_no_dollars(rows):
    text = format_search_report(rows)
    assert HEADER in text
    assert CAVEAT in text
    assert "chars/4" in text
    assert "$" not in text
    assert "WARNING" not in text


def test_warning_fires_on_a_hand_built_fall():
    def row(n, g):
        return NRow(n, 0.3, 10, 10, 0, 0, 50.0, g, 1.0, 0.0, 1.0)

    assert grounding_fell([row(1, 90.0), row(2, 80.0)])
    assert not grounding_fell([row(1, 80.0), row(2, 90.0)])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_main_dry_run_json_is_parseable(capsys):
    assert main(["--dry-run", "--json", "--seeds", "2"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [r["n"] for r in data["rows"]] == [1, 2, 4, 8]
    assert data["caveat"]


def test_main_without_dry_run_exits_2(capsys):
    assert main([]) == 2
    assert "no live path" in capsys.readouterr().err
