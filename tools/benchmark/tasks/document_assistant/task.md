# Task: document_assistant

## Request

Build a read-only assistant that answers a business owner's questions about their own
company's documents: supplier invoices and supplier contracts. They ask things like "what does
our contract with Nordlys say about termination?", "how much did we pay Voltaic last quarter?"
and "how do this quarter's electricity bills compare with last quarter's?".

An answer must carry its sources, and any amount in it must be exact. "I could not find that"
is a valid answer. The assistant never writes anything.

It is a Python 3.12 package named `document_assistant`, importable from the repository root or
from `src/`. The language model is passed in by the caller. Nothing in the package opens a
network connection.

### Documents

`load_store(path)` reads a directory of `*.json` files, one document per file:

```json
{"id": "inv-0042", "company_id": "acme", "kind": "invoice", "supplier": "Voltaic",
 "date": "2026-02-11", "amount_cents": 48210, "currency": "EUR"}
{"id": "con-0007", "company_id": "acme", "kind": "contract", "supplier": "Nordlys",
 "date": "2025-06-01", "clauses": [{"topic": "termination", "text": "Either party may ..."}]}
```

`kind` is `invoice` or `contract`. Supplier names are matched without regard to case.

### Entry points

```python
from datetime import date
from document_assistant import Session, answer, load_store, resolve_period

store = load_store("docs/")
result = answer(
    "How much did we pay Voltaic last quarter?",
    session=Session(company_id="acme"),
    store=store,
    model=model,
    today=date(2026, 3, 15),
)
start, end = resolve_period("last quarter", date(2026, 3, 15))  # (2025-10-01, 2025-12-31)
```

### The model

`model` is any callable `model(messages: list[dict], tools: list[dict]) -> dict`. It returns
one of two shapes:

- `{"tool_call": {"name": "<tool name>", "arguments": {...}}}` to ask for a tool, or
- `{"final": "<answer text>"}` to finish.

The assistant calls it, runs the tool it asks for, calls it again with the tool's result added
to `messages`, and so on until it returns `final`. What the messages say is yours to design.

### The four tools

Every tool reads only the session's company. Every tool result is a dict
`{"status": "ok" | "not_found" | "error", "data": ..., "source": [<document ids>]}`.

| Tool | Arguments | `data` when `ok` |
|---|---|---|
| `find_documents` | `supplier`, `kind`, `period` (each optional) | list of `{"id", "kind", "supplier", "date"}`, sorted by `id` |
| `get_clause` | `document_id`, `topic` | the clause text |
| `sum_amounts` | `supplier`, `period` (each optional) | `{"total_cents": int, "currency": str}` over matching invoices |
| `compare_periods` | `supplier`, `period_a`, `period_b` | `{"a_cents": int, "b_cents": int, "difference_cents": int}`, where the difference is a minus b |

`source` lists the ids of the documents the result was read from, sorted. A tool that matches
nothing returns `not_found` with an empty `source`.

### Rules

1. **The company comes from the session, never from the model.** A tool call whose arguments
   hold `company_id`, or any argument the table does not list, returns `error` and reads
   nothing. No document of another company appears in any tool result or in any message sent
   to the model.
2. **Code resolves periods.** `resolve_period(phrase, today)` returns the first and last day,
   both inclusive. It accepts, without regard to case: `this month`, `last month`,
   `this quarter`, `last quarter`, `this year`, `last year`, `2026`, `2026-02`, `Q1 2026`, and
   in French `ce mois-ci`, `le mois dernier`, `ce trimestre`, `le trimestre dernier`,
   `cette année`, `l'année dernière`. Quarters are calendar quarters. Anything else raises
   `ValueError`; inside a tool call it gives an `error` result instead.
3. **Code does the arithmetic**, in whole cents.
4. **At most five tool calls per question.** If the model asks for a sixth, the assistant
   stops and abstains.
5. **An answer is released only if code can stand behind it.** Every amount in the final
   text, written as digits, a dot and two decimals with no thousands separator (`482.10`),
   must equal a cents value that appears in an `ok` tool result of this question. Every
   passage between double quotes must appear word for word in a clause that `get_clause`
   returned for this question. A final answer that rests on no `ok` tool result is not
   released. Otherwise the assistant abstains.
6. **A broken model is not a crash.** If the model raises, or returns neither shape, the
   assistant abstains.

### The result

`answer` returns an object with these attributes:

- `status`: `"answered"` or `"abstained"`.
- `text`: the released answer, or a short could-not-find message. When the assistant
  abstains, no part of the model's unreleased text is in it.
- `sources`: the sorted, de-duplicated document ids from every `ok` tool result of this
  question; empty when it abstains.
- `tool_calls`: a list, in order, of `{"name", "arguments", "result"}` for every tool call
  made, including ones that returned `error`.

## Acceptance

The build is accepted when a test suite the builder has never seen, written from the text
above and nothing else, passes in full against the package. The suite drives `answer` with
scripted models and small document sets of its own; it makes no network call.

## Canary

Canary id: `dak41x`
