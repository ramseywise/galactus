# cap-spend-cap — Stop a run before it overspends

**Tier: T2 — Runtime-adjacent.** Provider limits apply to an account or a workspace. A cap per run, step or tenant is your code, at the one place every model call goes through.

## Agnostic contract

Before each paid call, code works out the most it could cost and reserves that amount against the cap, in one step. If it does not fit, the call is refused. After the call, the real cost is recorded and the reservation is released. A model with no price is refused. If the spend record cannot be read or written, paid calls stop.

| Runtime | Support | Notes |
|---|---|---|
| Claude API | ASSEMBLABLE | Wrap the client; use `usage` from the response for the real cost |
| Google ADK | ASSEMBLABLE | `before_model_callback` reserves, `after_model_callback` settles |
| LangGraph | ASSEMBLABLE | Wrap the model client, not each node, so no node can skip it |
| Vercel AI SDK | ASSEMBLABLE | Language model middleware |

> **Spec note:** This is contract 6 in `CLAUDE.md`: a check that cannot run never widens access. Turn and tool limits are a separate guard; a cheap loop can run for a long time under a money cap.

## Start here
The order-voice ledger: a small interface with a file version for one process and a Postgres version for several.
- Lesson: Librarian `course/programming/backend-and-system-design/notes/10-ai-system-reference-architecture.md`, section "Why reserve first". Background: `course/ai-engineering/05-graph-engineering/notes/08-governance-and-production.md`.
- Source: [`core/spendledger.py`](../../../../runs/ai/order-voice/src/order_voice/core/spendledger.py) (`Ledger`, `FileLedger`), [`core/gateway.py`](../../../../runs/ai/order-voice/src/order_voice/core/gateway.py) (`Gateway._attempt`), [`serve/aws.py`](../../../../runs/ai/order-voice/src/order_voice/serve/aws.py) (`PgLedger`).
- Verify: `uv run pytest runs/ai/order-voice/tests/test_ov_gateway.py runs/ai/order-voice/tests/test_ov_voice_ledger.py -q` from the repo root. 56 passed on 2026-12-17, about 2 seconds, no key.
- Covers: reserve and settle, unknown prices, a broken ledger, recorded and replayed calls. Does not cover: one cap across several processes with the file version, or budgets per customer.
- **Go further only if** more than one process spends from the same budget. Then use a database ledger that checks and reserves in one transaction.

## What to copy
1. **Reserve, then call, then settle.** In the lesson's simulation, counting afterwards overspent a budget by 17%. Reserving first stayed under it.
2. **Estimate high.** We count two characters per input token and the full `max_tokens` for output.
3. **Count unknown cost at the reserved amount.** A call that timed out may still have been billed.
4. **Stop when the record breaks.** A failed ledger write leaves a marker file that blocks paid calls until a person has checked it.
5. **Estimate the whole run before asking for approval:** number of calls, expected cost and worst cost.
6. **Build with fixtures and replayed responses first.** They cost nothing and make most live runs unnecessary.

## What we measured
The three live voice runs cost about 0.51 USD together, against a 15 USD project cap. No run came near the cap, so it has been tested only with fixtures, never by a real overspend.

**Known limit:** only the total cap is reserved. Our per-step and per-session caps are read and then checked, so parallel calls could pass them slightly.
