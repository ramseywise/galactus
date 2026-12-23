# cap-confidence-gate — Decide which results may skip a person

**Tier: T2 — Runtime-adjacent.** No runtime has this as a primitive. The gate is a pure function in code plus a threshold chosen on labelled data.

## Agnostic contract

A scored result must be routed to `act`, `ask` or `review` by code, never by the model's own statement that it is confident. The threshold is chosen on one labelled set and checked once on another. With no threshold, an unreadable one, or a score from a different model version, the answer is `review`. The gate and the model that made the score are versioned together.

| Runtime | Support | Notes |
|---|---|---|
| Claude API | ASSEMBLABLE | Gate runs between the tool result and the write |
| Google ADK | ASSEMBLABLE | Gate in a `before_tool_callback` on the write tool |
| LangGraph | ASSEMBLABLE | Conditional edge; `review` pairs with `interrupt()` (`cap-hitl.md`) |
| Vercel AI SDK | ASSEMBLABLE | Check inside the write tool's `execute` |

> **Spec note:** Read `agent-uncertainty.md` first. Abstaining is a normal result, not an error.

## Start here
The order-voice gate: a score and a frozen threshold give `auto` or `not_auto`, then a routing rule adds the business checks.
- Lesson: Librarian `course/data-science/01-classical-ml/notes/13-automate-review-or-reject.md`. Background: `04b-thresholds-pr-roc-and-calibration.md` in the same folder.
- Source: [`matching/gate.py`](../../../../runs/ai/order-voice/src/order_voice/matching/gate.py) (`decide`, `load_gate`), [`matching/calibrate.py`](../../../../runs/ai/order-voice/src/order_voice/matching/calibrate.py) (`choose_threshold`, `clopper_pearson_lb`), [`core/route.py`](../../../../runs/ai/order-voice/src/order_voice/core/route.py) (`route_line`).
- Verify: `uv run pytest runs/ai/order-voice/tests/test_ov_calibrate.py runs/ai/order-voice/tests/test_ov_route.py -q` from the repo root. 47 passed on 2026-12-17, under a second, no key.
- Covers: choosing a threshold with a lower bound, failing closed, write/ask/review routing. Does not cover: a threshold derived from prices, or auditing what was accepted automatically.
- **Go further only if** you have at least a few thousand labelled results. Below that, send everything to review and collect labels.

## What to copy
1. **Price the mistakes first.** The cost of a wrong action, the cost of a review and how often the reviewer is right give you the threshold. Use a fixed error target only when nobody can name the costs.
2. **Use a lower bound, not the observed rate.** In the lesson's test, "the largest share that looks safe" broke its target in 33.5% to 69% of draws.
3. **Keep the business checks outside the score.** A missing quantity is `ask`. No price, out of stock or two near-identical products is `review`, whatever the score says.
4. **Default to `review`,** including when the gate file is missing or belongs to another model version.
5. **Audit a random sample of the accepted results.** Nobody looks at them otherwise, and a change in the data can stay invisible.
6. **Report whole orders as well as lines.** Small line errors add up over an order.

## What we measured
One read of a fresh test split, 7,192 lines from three distributors, **generated data** ([report](../../../../runs/ai/order-voice/evals/reports/cal-f1-read.md)):

- The raw ranker score with a threshold of 0.994787 accepted 49.8% of lines at 99.97% precision. The target was 99.5%.
- Calibrating the score made it worse: 41.2% accepted. We kept the raw score.

**What we would change:** our 99.5% target was not derived from prices, and we have no audit of accepted lines. The gate was tested on clean line text, so mistakes made while reading the message are not in these numbers.
