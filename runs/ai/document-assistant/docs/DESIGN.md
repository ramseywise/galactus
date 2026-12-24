# document-assistant: design

Status: designed, not built
Date: 2026-12-09
Source: a whiteboard deck drawn 2026-11-19 (private, not in this repo), converted frame by frame
Structure: [architecture.html](architecture.html), rendered from [architecture.spec.json](architecture.spec.json)
Plan: `.claude/docs/plans/2026-12-09-document-assistant.md`

Every volume, latency, cost and pass bar below is an assumption from the whiteboard. Nothing
has been measured and nothing is built.

## Problem

A business owner using an accounting product has uploaded invoices, receipts, contracts and
spreadsheets. They want to ask about them in chat: what a supplier's contract says, how this
quarter's electricity bills compare, what the profit and loss looks like in a results workbook.

The answer must carry a source, and any number in it must be exact. "I could not find that" is
a valid answer.

## Scope

In: read-only answers over one company's own documents, in French and English, of three
shapes: a clause quoted from a contract, fields compared across documents, a computation over
one spreadsheet.

Out: writing to the ledger, messaging suppliers, legal or tax advice, product how-to questions,
conversation memory across turns (not designed), the accountant working across client files
(deferred, `q8`).

## Grounding

Librarian: unavailable — MCP connection closed. No design choice here was checked against the
course. The design was read against this repo's six contracts instead; see Findings.

## Scale

Assumed: 1M companies with 300 documents each (300M documents, about 3B chunks); 1M uploads a
day (12 a second, 60 at month end); 150k questions a day (2 a second, 10 at peak). A question
costs about 3 cents (8k tokens in, 500 out, at most five tool calls); a document about 0.5
cent to ingest, which makes ingestion the larger bill. Plate: `architecture.html#context`.

The run itself is far smaller: three synthetic companies on a laptop. The run tests the method
and the gates, not the scale.

## Structure

Two lanes that meet only at the stores. Ingestion is the only writer of document data; the
query path reads and writes nothing but traces. Plates: `architecture.html#containers`,
`#ingestion`, `#querypath`, `#datamodel`.

## Application

The host product owns identity and the chat surface. This system receives a session token and
returns a streamed answer. There is no UI in the run; a command line stands in.

## Prompt, context and loop

One understanding call returns intent, entities and what is missing; code resolves the supplier
and the date phrase. A bounded tool loop follows: four read tools, at most five calls, 20k
tokens, 10 seconds. Context holds the question, the resolved entities and tool results in the
shape `{status, data, source}`; it never holds a credential or a tenant id the model can set.
Plates: `#checks`, `#tools`, `#questions`.

Streaming loop: not applicable. The design is request, response, done.

Graph: a LangGraph `StateGraph` (D3; Ramsey, 2026-12-10: "Python with LangGraph", replacing the
plain SDK loop). Nodes: `check_input`, `understand_question`, `resolve_entities`, `call_model`,
`run_tools`, `check_output`, `release_answer`, `abstain`. The cycle between `call_model` and
`run_tools` is bounded by the caps above and by the graph's recursion limit. Cost: a framework
dependency. Reopened if the graph adds no node the plain loop lacked.

## Harness

Code decides the client file, the meaning of a date phrase, all arithmetic, and whether an
answer is released. The output check compares every number with the tool results and matches
every quote to a stored clause. Plate: `#trust`.

## HITL

No action needs approval because there is no action: the system is read-only (D10). People
appear in two seats: the labeller who builds gold sets, and the auditor who checks 50 answers
a week and recalibrates the judge.

## Observability

Every span records the model, prompt, extractor, index and tool-schema version. Online signals
and the release path are on `#evaluation` and `#operations`.

## Measurement

Each stage has its own gold set and gate: `#evaluation`. Numbers are graded by code at 100%;
text answers by an LLM judge only after it agrees with people on 90% of 200 labelled answers.
The evaluator lives under `evals/`, outside what `src/` can write.

## What breaks first

Extraction. A wrong field yields a wrong number with a real source beside it, and the output
check passes it because the check compares the answer with the stored value. That is why the
first row of the queue tests classification and extraction alone (`#extraction`, `q0`).

After that: month-end upload bursts degrade freshness before chat; a document with wrong
metadata is invisible to selection (D2). Plate: `#failure`.

## Findings

Made while converting the board, against this repo's contracts.

1. The board leaves "budget unreadable" open. Contract 6 settles it: refuse. Written into the
   principles and the gateway row.
2. The board leaves "Postgres unavailable" undesigned. Contract 6 requires a refusal there too,
   since limits and tenant scope cannot be read. Still a gap (`q12`); only the direction is fixed.
3. P0 asks for 1,000 real documents. The run has none, and D9 says the gold set starts
   synthetic. Conflict — flagged, not resolved: it is the goal question in the plan.
4. The board names no stack and no files. The intended tree, the layers and the local stand-ins
   (SQLite, DuckDB, an in-process index) are proposals made in conversion.
5. The output check cannot catch a wrong extraction. The board implies this; the page states it.

## Revisions

None yet. This is the first conversion.

## Decisions

D1 to D10, with cost and reopening condition: `architecture.html#decisions`.

## Requirements coverage

`architecture.html#coverage`. Eleven requirements designed, none with evidence; four with no
design.

## Open questions

1. P0 on real documents, or on a synthetic labelled set first? (Finding 3.)
2. Are SQLite, DuckDB and an in-process index acceptable stand-ins for the run?
3. Who writes `suppliers`, and does a user's correction overwrite a field or sit beside it?
4. Which signal, at what level, rolls a release back?
5. Retention, deletion, and personal data in traces.
6. What happens when a store, or both providers, are down.

## Not verified

- Every volume, latency, cost and pass bar: assumptions from the whiteboard.
- That extraction reaches its bars: the riskiest assumption, untested.
- That row-level security plus a read-only role is enough for tenancy: no schema or probe exists.
- That an injected instruction in a document cannot cause harm: argued, not probed.
- That the SQL sandbox holds: no engine chosen or tested.
- The intended code tree and layers: a proposal; the board names no files.
- The conversion: made from the text of the deck's frames; arrows and layout were not re-read against the page.
- Course grounding: the Librarian server was unavailable.
- The rendered page was viewed in dark mode only.
