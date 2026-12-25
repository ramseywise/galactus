"""Prompt-variant comparison: which prompt gets more first-pass contract-valid drafts.

Each named variant is a transform applied to the prompt text before it reaches the provider.
`compare_variants` runs every variant over the same cases and reports, per variant, the
contract pass rate (from `compute_metrics`) with a Wilson interval and its n, and per pair of
variants the discordant counts and an exact two-sided sign test on first-pass validity.

Dry run limit, stated in the output: the scripted model reads only the `<source_facts>` block
of the prompt, so a dry run checks this comparison code, not which prompt is better. A
variant that only changes prose cannot move a dry-run number. A live comparison spends API
money and is a separate decision; this file does not run one unprompted.

Usage:
    uv run python runs/ai/marketing-comms/evals/variants.py --dry-run [--json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any

# Script entry: put the run root (for `evals.run`) and src on the path, as tests/test_evals.py does.
_RUN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_RUN_ROOT))
sys.path.insert(0, str(_RUN_ROOT / "src"))

from evals.run import (  # noqa: E402
    CaseResult,
    EvalCase,
    _scripted_llm,
    compute_metrics,
    load_cases,
    run_case,
    validate_stress_profiles,
)

from config import DEFAULT_MAX_REPAIRS, Settings  # noqa: E402
from layout.contract import load_template_cached  # noqa: E402
from observability import configure_structlog  # noqa: E402

MIN_DISCORDANT_FOR_SIGNIFICANCE = 6
"""Smallest discordant count at which the exact two-sided sign test can reach p < 0.05."""

DRY_RUN_NOTE = (
    "dry run: the scripted model reads only the facts block, so this checks the comparison "
    "code, not which prompt is better"
)


# ---------------------------------------------------------------------------
# Variants
# ---------------------------------------------------------------------------


def _baseline(prompt: str) -> str:
    return prompt


def _facts_stripped(prompt: str) -> str:
    """Drop the <source_facts> block: a deliberately degraded prompt."""
    start = prompt.find("<source_facts>")
    end = prompt.find("</source_facts>")
    if start == -1 or end == -1:
        return prompt
    return prompt[:start] + prompt[end + len("</source_facts>") :]


TERSE_BRIEF_CHARS = 20


def _terse_brief(prompt: str) -> str:
    """Truncate the body of the `# Brief` section to its first few characters."""
    marker = "# Brief\n"
    start = prompt.find(marker)
    if start == -1:
        return prompt
    body_start = start + len(marker)
    end = prompt.find("\n\n# ", body_start)
    end = len(prompt) if end == -1 else end
    return prompt[:body_start] + prompt[body_start:end][:TERSE_BRIEF_CHARS] + prompt[end:]


VARIANTS: dict[str, Callable[[str], str]] = {
    "baseline": _baseline,
    "facts_stripped": _facts_stripped,
    "terse_brief": _terse_brief,
}


class PromptVariantLLM:
    """Wrap a provider and apply a prompt transform before delegating.

    Repair prompts pass through the same transform. `calls` reads the inner provider's counter
    so `CaseResult.llm_calls` stays right.
    """

    def __init__(self, inner: Any, transform: Callable[[str], str]) -> None:
        self.inner = inner
        self.transform = transform

    @property
    def calls(self) -> int:
        return getattr(self.inner, "calls", 0)

    async def complete_structured(
        self, prompt: str, schema: dict[str, Any], *, images: Any = ()
    ) -> dict[str, Any]:
        return await self.inner.complete_structured(self.transform(prompt), schema, images=images)


# ---------------------------------------------------------------------------
# Statistics (copies: a run cannot import the template)
# ---------------------------------------------------------------------------


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Wilson score interval. A copy of the template's `evals.metrics.agreement.wilson`."""
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def sign_test_p(b: int, c: int) -> float:
    """Exact two-sided sign test p-value for discordant counts b and c."""
    d = b + c
    if d == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(d, i) for i in range(k + 1)) / 2**d
    return min(1.0, 2 * tail)


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


@dataclass
class VariantResult:
    name: str
    results: list[CaseResult]
    metrics: dict[str, Any]
    rate: float | None  # contract pass rate as a fraction; None when nothing was scored
    ci: tuple[float, float] | None
    n: int


@dataclass
class PairResult:
    a: str
    b: str
    a_only: int  # a passed first pass, b did not
    b_only: int
    dropped: int  # cases errored in either variant
    p_value: float
    underpowered: bool

    @property
    def discordant(self) -> int:
        return self.a_only + self.b_only


@dataclass
class Comparison:
    variants: dict[str, VariantResult] = field(default_factory=dict)
    pairs: list[PairResult] = field(default_factory=list)

    @property
    def all_scored(self) -> bool:
        return all(v.n > 0 for v in self.variants.values())


MakeLLM = Callable[[EvalCase], Any]


def dry_run_llm(case: EvalCase) -> Any:
    return _scripted_llm(case, load_template_cached(case.template_id))


async def _run_variant(
    name: str, cases: list[EvalCase], make_llm: MakeLLM, max_repairs: int, model: str
) -> VariantResult:
    transform = VARIANTS[name]
    results: list[CaseResult] = []
    for case in cases:
        try:
            llm = PromptVariantLLM(make_llm(case), transform)
        except Exception as exc:  # noqa: BLE001 - one dead case must not end the run
            results.append(
                CaseResult(
                    case_id=case.case_id,
                    difficulty=case.difficulty,
                    first_pass_valid=False,
                    repair_attempts=0,
                    used_fallback=False,
                    grounded=False,
                    contract_valid=False,
                    llm_calls=0,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            continue
        results.append(await run_case(case, llm, model=model, max_repairs=max_repairs))
    metrics = compute_metrics(results)
    scored = [r for r in results if not r.error]
    n = len(scored)
    passed = sum(r.first_pass_valid for r in scored)
    return VariantResult(
        name=name,
        results=results,
        metrics=metrics,
        rate=(passed / n) if n else None,
        ci=wilson(passed, n),
        n=n,
    )


def _pair(a: VariantResult, b: VariantResult) -> PairResult:
    by_b = {r.case_id: r for r in b.results}
    a_only = b_only = dropped = 0
    for ra in a.results:
        rb = by_b[ra.case_id]
        if ra.error or rb.error:
            dropped += 1
        elif ra.first_pass_valid and not rb.first_pass_valid:
            a_only += 1
        elif rb.first_pass_valid and not ra.first_pass_valid:
            b_only += 1
    d = a_only + b_only
    return PairResult(
        a=a.name,
        b=b.name,
        a_only=a_only,
        b_only=b_only,
        dropped=dropped,
        p_value=sign_test_p(a_only, b_only),
        underpowered=d < MIN_DISCORDANT_FOR_SIGNIFICANCE,
    )


async def compare_variants(
    cases: list[EvalCase],
    names: list[str],
    make_llm: MakeLLM,
    *,
    max_repairs: int = DEFAULT_MAX_REPAIRS,
    model: str = "dry-run",
) -> dict[str, VariantResult]:
    """Run each named variant over every case.

    `make_llm(case)` must return a fresh provider per call. A variant with no scored case
    reports rate None. Raises KeyError on an unknown variant name.
    """
    unknown = [n for n in names if n not in VARIANTS]
    if unknown:
        raise KeyError(f"unknown variant(s) {unknown}; known: {sorted(VARIANTS)}")
    out: dict[str, VariantResult] = {}
    for name in names:
        out[name] = await _run_variant(name, cases, make_llm, max_repairs, model)
    return out


def sign_tests(variants: dict[str, VariantResult]) -> list[PairResult]:
    """Pairwise sign tests; a variant with nothing scored is left out."""
    usable = [v for v in variants.values() if v.n > 0]
    return [_pair(a, b) for a, b in combinations(usable, 2)]


# ---------------------------------------------------------------------------
# Reporting and CLI
# ---------------------------------------------------------------------------


def to_json(comparison: Comparison, *, dry_run: bool) -> dict[str, Any]:
    return {
        "note": DRY_RUN_NOTE if dry_run else "",
        "variants": {
            name: {
                "n": v.n,
                "contract_pass_rate": None if v.rate is None else round(100 * v.rate, 1),
                "wilson_95": None if v.ci is None else [round(x, 3) for x in v.ci],
                "metrics": v.metrics,
            }
            for name, v in comparison.variants.items()
        },
        "pairs": [
            {
                "a": p.a,
                "b": p.b,
                "a_only": p.a_only,
                "b_only": p.b_only,
                "dropped": p.dropped,
                "p_value": round(p.p_value, 4),
                "underpowered": p.underpowered,
            }
            for p in comparison.pairs
        ],
    }


def format_report(comparison: Comparison, *, dry_run: bool) -> str:
    lines = []
    if dry_run:
        lines += [DRY_RUN_NOTE, ""]
    for name, v in comparison.variants.items():
        if v.rate is None:
            lines.append(f"{name:<16} contract_pass_rate=n/a (n=0: nothing scored)")
            continue
        lo, hi = v.ci  # type: ignore[misc]
        lines.append(
            f"{name:<16} contract_pass_rate={100 * v.rate:.1f}% "
            f"wilson95=[{100 * lo:.1f}, {100 * hi:.1f}] n={v.n} errors={v.metrics['errors']}"
        )
    lines.append("")
    for p in comparison.pairs:
        line = (
            f"{p.a} vs {p.b}: {p.a}_only={p.a_only} {p.b}_only={p.b_only} "
            f"dropped={p.dropped} sign_test_p={p.p_value:.4f}"
        )
        if p.underpowered:
            line += (
                f"  underpowered: {p.discordant} discordant pairs, "
                f"{MIN_DISCORDANT_FOR_SIGNIFICANCE} needed"
            )
        lines.append(line)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare prompt variants on the eval cases.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Scripted model; no network, no spend."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    parser.add_argument("--variants", nargs="+", default=list(VARIANTS))
    args = parser.parse_args(argv)

    cases = load_cases()
    validate_stress_profiles(cases)
    settings = Settings.load()
    if not args.dry_run:
        # A live comparison spends API money; it is a separate decision and is not wired here.
        settings.require_api_key()
        print("live comparison is not wired in this file; use --dry-run", file=sys.stderr)
        return 2

    configure_structlog(settings.log_level)
    variants = asyncio.run(
        compare_variants(
            cases, args.variants, dry_run_llm, max_repairs=settings.max_repairs, model="dry-run"
        )
    )
    comparison = Comparison(variants=variants, pairs=sign_tests(variants))
    if args.json:
        print(json.dumps(to_json(comparison, dry_run=True), indent=2))
    else:
        print(format_report(comparison, dry_run=True))
    return 0 if comparison.all_scored else 1


if __name__ == "__main__":
    raise SystemExit(main())
