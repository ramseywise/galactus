# cap-voice — An agent that takes an action during a call

**Tier: T2 — Runtime-adjacent.** Speech in and out comes from a provider. The part this card covers, deciding what the caller really asked for and when to act, is your code.

## Agnostic contract

Each caller turn produces one structured proposal from the model. Code checks it against the caller's own words and the tool results, updates a draft, and speaks figures from templates. A write happens only after the caller says yes to the exact draft version that was read back. Every call has limits on turns, tools, time and money, and a hand-off to a person is always reachable.

| Runtime | Support | Notes |
|---|---|---|
| Claude API | ASSEMBLABLE | Text model between your own speech-to-text and text-to-speech |
| Google ADK | ASSEMBLABLE | Put the same checks in front of the write tool |
| LangGraph | ASSEMBLABLE | One thread per call; limits live in the checkpointed state |
| Vercel AI SDK | ASSEMBLABLE | Keep the draft and its version on the server |

> **Spec note:** Our example works turn by turn. If audio flows both ways at once, read `agent-voice.md` instead of the loop rules.

## Start here
The order-voice call agent, text only: a LangGraph graph with a draft, a read-back and one write per call.
- Lesson: Librarian `course/ai-engineering/08-multimodal-engineering/notes/04b-phone-lines-and-product-vocabulary.md`. Background: `04-speech-and-voice-agents.md` in the same folder.
- Source: [`graphs/voice_agent.py`](../../../../runs/ai/order-voice/src/order_voice/graphs/voice_agent.py) (the graph), [`core/voice_heard.py`](../../../../runs/ai/order-voice/src/order_voice/core/voice_heard.py) (was this really said?), [`tools/voice_edit.py`](../../../../runs/ai/order-voice/src/order_voice/tools/voice_edit.py) (`validate_edit`, `read_back`), [`core/voice_limits.py`](../../../../runs/ai/order-voice/src/order_voice/core/voice_limits.py) (`ToolGuard`).
- Verify: `uv run pytest runs/ai/order-voice/tests/test_ov_voice_heard.py runs/ai/order-voice/tests/test_ov_voice_tools.py -q` from the repo root. 137 passed on 2026-12-17, about 7 seconds, no key.
- Covers: edits, questions, read-back, confirmation, limits, hand-off. Does not cover: audio, interruptions, phone lines or latency.
- **Go further only if** the text version passes your scripted callers. Adding audio before that hides logic mistakes behind recognition mistakes.

## What to copy
1. **Check the product and the unit against what the caller said.** If either did not come from them, ask. This was the model's main mistake in our live runs.
2. **Read back what will be booked,** not what was heard: product, size, unit and quantity, built from the draft.
3. **Tie the yes to a draft version.** Any edit after the read-back needs a new yes.
4. **Never let the model speak a figure it wrote itself.** Fill prices, totals and dates from tool results.
5. **Do not promise what does not exist.** Ours offered a call-back before there was a queue to handle one.
6. **Write scripted callers early,** including awkward ones. A scripted caller can be wrong too: our first live run scored 0 of 6 because of the caller script.
7. **For phone audio:** give the recogniser a short list of this buyer's usual products, not the whole catalogue.

## What we measured
Three live text runs of the same six scripted calls on `claude-haiku-5-5` ([results](../../../../runs/ai/order-voice/evals/results.md)):

| Run | Calls that passed | Cost (USD) | What went wrong |
|---|---|---|---|
| 1 | 0 of 6 | 0.098 | The caller script was broken |
| 2 | 4 of 6 | 0.208 | The model guessed a product and a unit |
| 3 | 5 of 6 | 0.200 | An edit waiting for an answer was lost |

Run 3 had the two checks from point 1. The lost edit has been fixed since, but only tested without a live model. Six calls are too few to quote as a success rate, and latency was not measured.
