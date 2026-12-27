# spend

A cap on what the model calls of this project may cost: reserve before the call, settle
after, release only if the request never left. It answers one question: *may this call
spend this much?* Counting is code; the model never sees a figure.

## How a call is bracketed

```python
with paid_call(model, system, messages, tools, max_tokens) as call:
    call.mark_sent()                      # the request leaves after this line
    response = client.messages.create(...)
    call.record(model, response.usage)    # settle at the priced cost
```

`apaid_call` is the async twin. Before `mark_sent()`, an exception releases the
reservation. After it, an exception or a cancel settles at the **estimate**: the request
may have been billed. If settling fails, the reservation stays and a detached heartbeat
keeps retrying it, so a cancelled request cannot hand the cap back.

The estimate is an upper bound: UTF-8 bytes of the system prompt, messages and tools (one
token per byte, plus 64 per message or tool), priced at the dearest input rate for the
model, plus `max_tokens` at the output rate. A model with no price in
`observability/pricing.py` uses `SPEND_ESTIMATE_USD`; with neither, the call is refused.

## What it refuses

| Condition | Result |
|---|---|
| `SPEND_CAP_USD` unset, empty, negative, `nan`, `inf` or not a number | 503 `spend_unavailable`, no provider call |
| The estimate does not fit under the cap | 503 `spend_cap_reached`, no provider call |
| The same call id twice | 409 `duplicate_request` |

A missing cap is never "unlimited" (contract 6: a check that cannot run never widens
access). On `/chat/stream` the refusal arrives as the generic stream `error` event,
because the response has already started.

## Limits, stated

- **One writer.** One sqlite file, one host. Two instances each keep their own file, so the
  cap is per instance, not per deployment. A shared cap needs a shared store.
- **Ephemeral disk resets the cap.** Put `SPEND_DB_PATH` on a persistent volume. On
  ephemeral disk every redeploy starts again from zero.
- **Lifetime window.** The cap covers the life of the file, not a day or a month. To get a
  period, rotate the file (or the cap) on a schedule you own.
- **Coverage is the call sites listed here.** The gateways (`agents/*/model/gateway.py`)
  and `context_budget` compaction are bracketed. `tests/unit/spend/test_spend_call_sites.py`
  fails a new unbracketed provider call unless it is listed, with a reason.
  `deep_research` and `integrations/meeting_intelligence.py` are listed, not capped.
- **An ADK agent is not capped.** Its model calls run inside the google-adk Runner, not
  through an SDK call this bracket wraps. The cap does not apply to it yet.
- **No request id on the routes.** A uuid4 is minted per call unless `request_scope` is
  used, so a client retry is a new reservation, not a duplicate.
- **Memory extraction and cascade escalation swallow a refusal.** They are best effort by
  design: the answer is returned without them rather than failing the turn.
- **A crashed process.** Its reservation holds the cap until the heartbeat has been silent
  for `SPEND_RESERVATION_TTL_S`, then it is swept.

## Configuration

See the Spend cap block in `.env.example`. `SPEND_CAP_USD` has no default and is required.
