# cap-matching — Match free text to a catalogue row

**Tier: T2 — Runtime-adjacent.** No runtime has this as a primitive. It is plain code and a small trained model that the agent calls as a tool.

## Agnostic contract

Text that names a thing ("2 cs the usual oil") must resolve to one row of a known catalogue, or to nothing. Candidates come from search, a rule removes the ones that cannot be right, a ranker orders the rest, and the caller gets the candidates with scores. The model may read the text, but it never writes a product code: every code returned comes from the catalogue, scoped to the tenant in the session. Training and serving call the same feature code.

| Runtime | Support | Notes |
|---|---|---|
| Claude API | ASSEMBLABLE | Expose the matcher as one tool; structured output extracts the line, the tool picks the row |
| Google ADK | ASSEMBLABLE | Function tool |
| LangGraph | ASSEMBLABLE | Call it from a node, or as a tool |
| Vercel AI SDK | ASSEMBLABLE | Tool that calls the matching service |

> **Spec note:** Deciding whether a match is good enough to act on is a separate job. Use `cap-confidence-gate.md`; do not put a threshold in the matcher.

## Start here
The order-voice matcher: search top 50, pack and unit filter, gradient-boosted ranker, sorted candidates.
- Lesson: Librarian `course/data-science/05-time-series-and-recommenders/notes/04b-matching-order-lines-to-a-catalogue.md`. Background: `04-entity-matching-and-learning-to-rank.md` in the same folder.
- Source: [`matching/match.py`](../../../../runs/ai/order-voice/src/order_voice/matching/match.py) (`match_line`, `Matcher`), [`matching/parsing.py`](../../../../runs/ai/order-voice/src/order_voice/matching/parsing.py) (packs and units), [`matching/features.py`](../../../../runs/ai/order-voice/src/order_voice/matching/features.py), [`matching/ranker.py`](../../../../runs/ai/order-voice/src/order_voice/matching/ranker.py).
- Verify: `uv run pytest runs/ai/order-voice/tests/test_ov_parsing.py runs/ai/order-voice/tests/test_ov_features.py -q` from the repo root. No key needed.
- Covers: tenant scope, near-identical products, buyer history, refusing a ranker that does not match its gate. Does not cover: one line that means several products, or a table of each buyer's private names.
- **Go further only if** search alone misses your target on your own labelled lines. Measure that first: a ranker needs training data and a frozen test set.

## What to copy
1. **Measure search on its own.** A product that search never returns cannot be ranked. Report this recall by type of line.
2. **Rules before the model.** Pack and unit conflicts are parsed and filtered in code. Keep "agrees", "clashes" and "not stated" apart. Count how often the filter removes the right answer and set a limit (ours is 0.5%).
3. **Add the buyer's history.** Use only orders dated strictly before this one, or the test result is a leak.
4. **Convert units only with the candidate product's own pack size.**
5. **Return nothing** when no candidate fits, and mark the top two as ambiguous when they are near-identical.

## What we measured
One read of a fresh test split, 6,883 lines from three distributors, **generated data** ([report](../../../../runs/ai/order-voice/evals/reports/e1-ranker-read.md)):

| Step | Right product first |
|---|---|
| Search | 0.720 |
| + pack and unit filter | 0.754 |
| + ranker, no buyer history | 0.756 |
| + ranker with buyer history | 0.834 |

Almost all of the ranker's gain came from history. Without history to use, the filter alone does as well.

**What stayed hard:** nicknames (0.152) and lines with no pack size (0.475). Plan for these to go to a person.
