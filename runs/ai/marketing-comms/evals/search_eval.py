"""Best-of-n by n: validity, grounding and cost on a seeded scripted model.

**These numbers are a property of the harness, not a measurement of search.**
The scripted model breaches the layout contract on first-pass draws with
stipulated probabilities (easy 0.2, medium 0.3, hard 0.7). Those fractions are
chosen, not observed. Because the rank is the validator and the candidates for n
are nested (the first n draws of one seeded stream), first-pass validity cannot
fall as n grows; that is built in. What a real model gains, if anything, is
unmeasured: there is no live path in this module.

Two further limits are printed with every report:

  - the rank looks at layout fit only, never grounding. On the shipped seeded
    model (`breach_vocabulary="facts"`) the grounding column cannot move at all.
    With `off_facts` some fitting drafts are made ungrounded, so the failure the
    course note describes (a larger n picks drafts that fit and read worse) can
    be seen to fire;
  - the cost column is a chars/4 estimate over synthetic text, linear in n by
    construction. It is not provider token usage, and there is no dollar figure.

Usage:
    uv run python evals/search_eval.py --dry-run
    uv run python evals/search_eval.py --dry-run --json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT))

from evals.run import (  # noqa: E402
    STRESS_PROFILES,
    EvalCase,
    ScriptedEvalLLM,
    load_cases,
    run_case,
    summarize_table,
    validate_stress_profiles,
)
from search import BestOfNLLM  # noqa: E402

from layout.contract import load_template_cached  # noqa: E402
from models import LayoutTemplate  # noqa: E402
from observability import configure_structlog  # noqa: E402

REPAIR_MARKER = "The draft below breaks the layout contract"
"""Present in every repair prompt (`generate.build_repair_prompt`), absent from the
first-pass prompt. Detected by text because the parent's "second call onward"
test would treat sample 2 of a search as a repair."""

BREACH_PROBABILITY: dict[str, float] = {"easy": 0.2, "medium": 0.3, "hard": 0.7}
"""Stipulated, not measured. See the module docstring."""

OFF_FACT_WORDS: tuple[str, ...] = (
    "zorb",
    "quill",
    "flarn",
    "vex",
    "mop",
    "dilo",
    "grib",
    "hobb",
    "tarn",
    "wicks",
    "blip",
    "snor",
)
"""Invented short words that no source fact contains: fluent-looking, ungrounded."""

NS = (1, 2, 4, 8)

HEADER = "validity by n under stipulated breach rates: a property of the harness, not a measurement of search"
CAVEAT = (
    "Caveat: offline numbers come from stipulated breach rates "
    "(easy 0.2, medium 0.3, hard 0.7) and show the harness works, not how much a real "
    "model gains. The rank ignores grounding; on the shipped seeded model "
    "(breach_vocabulary=facts) the grounding column cannot move. "
    "est_tokens is chars/4 of synthetic text, linear in n by construction, not provider usage."
)
GROUNDING_WARNING = (
    "WARNING: grounding rate fell as n rose. The rank sees layout fit only, so a larger n "
    "picked drafts that fit and read worse (the best-of-N failure with an imperfect reward)."
)


# ---------------------------------------------------------------------------
# The seeded scripted model
# ---------------------------------------------------------------------------


class SeededScriptedLLM(ScriptedEvalLLM):
    """A scripted model whose first-pass draws differ from one another.

    For a first-pass prompt it advances a per-instance random stream (created
    once in `__init__`, so two consecutive calls can differ) to decide whether
    this sample breaches the contract. A breaching sample overshoots with a
    per-draw word-count jitter, so breaching samples differ in how far they miss.
    A repair prompt behaves as the parent's repair branch: it tightens, unless the
    case is `stubborn`, which never tightens and breaches on every call.

    `breach_vocabulary`:
      - `"facts"` (default): every draft uses the supplied facts, so grounding is
        the same for fitting and breaching drafts.
      - `"off_facts"`: a fitting first-pass draft uses words outside the facts with
        probability `p_off_facts`. Repair rewrites from the facts. This makes
        fitting correlate with ungrounded, which is what a layout-only rank rewards.
        (The gate amendment words this as "a breaching draft uses off-fact words";
        that version cannot make grounding fall, because selection avoids breaching
        drafts. See the plan's deviation note.)

    The stipulated probabilities are not measured; see the module docstring.
    The length jitter re-implements the count logic of the parent's `_value_for`.
    """

    def __init__(
        self,
        template: LayoutTemplate,
        *,
        seed: int,
        case_id: str,
        p_breach: float,
        overshoot: bool = True,
        stubborn: bool = False,
        stress_fields: frozenset[str] | None = None,
        bad_color: bool = False,
        breach_vocabulary: str = "facts",
        p_off_facts: float = 0.5,
    ) -> None:
        if breach_vocabulary not in ("facts", "off_facts"):
            raise ValueError(f"unknown breach_vocabulary {breach_vocabulary!r}")
        super().__init__(
            template,
            overshoot=overshoot,
            stubborn=stubborn,
            stress_fields=stress_fields,
            bad_color=bad_color,
        )
        self.seed = seed
        self.case_id = case_id
        self.p_breach = p_breach
        self.breach_vocabulary = breach_vocabulary
        self.p_off_facts = p_off_facts
        self._rng = random.Random(f"{seed}:{case_id}")
        self._jitter = 0
        self._off_facts = False
        self.first_pass_draws = 0
        self.first_pass_breaches = 0

    async def complete_structured(
        self, prompt: str, schema: dict[str, Any], *, images: Any = ()
    ) -> dict[str, Any]:
        self.calls += 1
        if self._vocabulary is None:
            self._vocabulary = self._fact_vocabulary(prompt)

        if REPAIR_MARKER in prompt:
            breaching, self._off_facts, self._jitter = self.stubborn, False, 0
        else:
            # Always three draws, so the stream (and the nesting of n) never
            # depends on a mode or a probability.
            u_breach, u_off, jitter = (
                self._rng.random(),
                self._rng.random(),
                self._rng.randint(0, 8),
            )
            breaching = self.stubborn or u_breach < self.p_breach
            self._jitter = jitter
            self._off_facts = (
                self.breach_vocabulary == "off_facts"
                and not breaching
                and u_off < self.p_off_facts
                and bool(self._vocabulary)
            )
            self.first_pass_draws += 1
            self.first_pass_breaches += int(breaching)

        return {
            field.name: self._value_for(field, breaching=breaching)
            for field in self.template.fields
        }

    def _value_for(self, field: Any, *, breaching: bool) -> str:
        if field.kind == "image_placeholder":
            return f"{{{{{field.name}}}}}"
        if field.kind == "color_ref":
            return "#ff2d55" if breaching and self.bad_color else "accent"

        over = breaching and (self.stress_fields is None or field.name in self.stress_fields)
        if self._off_facts:
            vocabulary: Sequence[str] = OFF_FACT_WORDS
        elif self._vocabulary:
            vocabulary = sorted(self._vocabulary, key=lambda t: (len(t), t))[:12]
        else:
            vocabulary = self.LOREM

        ceiling = field.max_words or 20
        floor = field.min_words or 1
        count = ceiling + 1 + self._jitter if over else max(floor, ceiling - 1)

        words = [vocabulary[i % len(vocabulary)] for i in range(count)]
        text = " ".join(words).capitalize()
        if not over and field.max_chars is not None:
            while len(text) > field.max_chars and " " in text:
                text = text.rsplit(" ", 1)[0]
        return text


def seeded_llm_for(
    case: EvalCase,
    template: LayoutTemplate,
    *,
    seed: int,
    p_breach: float | None = None,
    breach_vocabulary: str = "facts",
    p_off_facts: float = 0.5,
) -> SeededScriptedLLM:
    """A seeded provider for `case`, with stipulated breach probability by difficulty.

    `p_breach` overrides the difficulty table for every case (0.0 gives a flat
    curve). Stubborn cases ignore it and never tighten.
    """
    profile = STRESS_PROFILES.get(case.case_id, {})
    return SeededScriptedLLM(
        template,
        seed=seed,
        case_id=case.case_id,
        p_breach=BREACH_PROBABILITY.get(case.difficulty, 0.3) if p_breach is None else p_breach,
        stubborn=profile.get("stubborn", False),
        stress_fields=profile.get("stress_fields"),
        bad_color=profile.get("bad_color", False),
        breach_vocabulary=breach_vocabulary,
        p_off_facts=p_off_facts,
    )


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


@dataclass
class NRow:
    """One row of the by-n table: every rate over the scored requests only."""

    n: int
    p_breach: float
    requests: int
    scored: int
    errors: int
    dropped_samples: int
    first_pass_valid: float
    grounding: float
    mean_calls: float
    mean_repairs: float
    est_tokens: float


def _pct(count: int, total: int) -> float:
    return round(100.0 * count / total, 1) if total else 0.0


async def sweep(
    cases: list[EvalCase],
    ns: Sequence[int] = NS,
    seeds: Iterable[int] = range(5),
    *,
    p_breach: float | None = None,
    breach_vocabulary: str = "facts",
    p_off_facts: float = 0.5,
) -> list[NRow]:
    """Run every case under every seed at each n; return one `NRow` per n.

    A fresh `BestOfNLLM` and `SeededScriptedLLM` are built per case and seed, so
    every case searches. Raises if the scored count differs across n, because a
    rate over a different population is not comparable.
    """
    seeds = list(seeds)
    rows: list[NRow] = []
    for n in ns:
        scored = errors = dropped = 0
        valid = grounded = calls = repairs = 0
        chars = 0
        p_sum = 0.0
        for seed in seeds:
            for case in cases:
                template = load_template_cached(case.template_id)
                inner = seeded_llm_for(
                    case,
                    template,
                    seed=seed,
                    p_breach=p_breach,
                    breach_vocabulary=breach_vocabulary,
                    p_off_facts=p_off_facts,
                )
                wrapper = BestOfNLLM(inner, template, n)
                result = await run_case(case, wrapper)
                dropped += wrapper.dropped
                if result.error:
                    errors += 1
                    continue
                scored += 1
                valid += result.first_pass_valid
                grounded += result.grounded
                calls += result.llm_calls
                repairs += result.repair_attempts
                chars += wrapper.prompt_chars + wrapper.completion_chars
                p_sum += 1.0 if inner.stubborn else inner.p_breach
        rows.append(
            NRow(
                n=n,
                p_breach=round(p_sum / scored, 3) if scored else 0.0,
                requests=scored + errors,
                scored=scored,
                errors=errors,
                dropped_samples=dropped,
                first_pass_valid=_pct(valid, scored),
                grounding=_pct(grounded, scored),
                mean_calls=round(calls / scored, 2) if scored else 0.0,
                mean_repairs=round(repairs / scored, 2) if scored else 0.0,
                est_tokens=round(chars / 4 / scored, 1) if scored else 0.0,
            )
        )

    populations = {r.scored for r in rows}
    if len(populations) > 1:
        raise ValueError(f"scored differs across n: {[(r.n, r.scored) for r in rows]}")
    return rows


def grounding_fell(rows: list[NRow]) -> bool:
    """True when the grounding rate is lower at some n than at the previous one."""
    return any(b.grounding < a.grounding for a, b in pairwise(rows))


def format_search_report(rows: list[NRow]) -> str:
    """The by-n table, its header, the caveat, and a warning when grounding falls."""
    table = summarize_table(
        [
            {
                "n": r.n,
                "p_breach(stipulated)": r.p_breach,
                "scored": r.scored,
                "errors": r.errors,
                "first_pass_valid%": r.first_pass_valid,
                "grounding%": r.grounding,
                "calls/req": r.mean_calls,
                "repairs/req": r.mean_repairs,
                "est_tokens (synthetic text, chars/4)": r.est_tokens,
            }
            for r in rows
        ]
    )
    lines = [HEADER, "", table, ""]
    if grounding_fell(rows):
        lines += [GROUNDING_WARNING, ""]
    lines.append(CAVEAT)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Best-of-n by n on a seeded scripted model.")
    parser.add_argument("--dry-run", action="store_true", help="Run offline. The only mode.")
    parser.add_argument("--json", action="store_true", help="Emit rows as JSON.")
    parser.add_argument("--seeds", type=int, default=5, help="Number of seeds (default 5).")
    parser.add_argument(
        "--breach-vocabulary", choices=("facts", "off_facts"), default="facts", help=""
    )
    parser.add_argument("--cases", type=Path, default=_ROOT / "evals" / "cases.jsonl")
    args = parser.parse_args(argv)

    if not args.dry_run:
        print(
            "search_eval has no live path in this slice: pass --dry-run. "
            "A live comparison is a separate, spend-bearing decision.",
            file=sys.stderr,
        )
        return 2

    cases = load_cases(args.cases)
    validate_stress_profiles(cases)
    configure_structlog("WARNING")

    rows = asyncio.run(
        sweep(
            cases,
            seeds=range(args.seeds),
            breach_vocabulary=args.breach_vocabulary,
        )
    )
    if args.json:
        print(
            json.dumps(
                {
                    "header": HEADER,
                    "caveat": CAVEAT,
                    "grounding_fell": grounding_fell(rows),
                    "rows": [asdict(r) for r in rows],
                },
                indent=2,
            )
        )
    else:
        print(format_search_report(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
