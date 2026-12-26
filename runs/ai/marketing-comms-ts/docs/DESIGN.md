Status: CONFIRMED 2026-12-26 (H1). Ramsey, via /proto-build, answering "Confirm the draft?": "Confirm as drafted (Recommended)", covering D1 (one repair attempt), D2 (abstain instead of pad) and D4 (synchronous POST /generate)
Drafted: 2026-12-26, from `runs/ai/marketing-comms/docs/DESIGN.md` (the Python reference) and plan `2026-12-26-ts-reference-project.md` (issue #61, decisions U1-U4, I1-I6)
Describes: current (nothing is built yet; this is the design the build follows)

# marketing-comms-ts - design

A small TypeScript mirror of the contract-bounded generator in `runs/ai/marketing-comms/`.
It exists for two reasons: to be a second, comparable implementation of the same contract,
and to find where the galactus pipeline (skills, hooks, CI, registries) assumes Python.
The second reason is recorded in [FRICTION.md](FRICTION.md) once the build produces it.

Marking convention: **[copied]** is text taken from the Python DESIGN.md unchanged apart from
language names; **[adapted]** is the Python text changed for this run; **[new]** has no
Python counterpart. Anything unmarked in a section is [new].

## What this run is for [new]

- **Comparability.** Same thesis, same template, same validator behaviour, so a reader can
  diff the two implementations and see what the language changed and what it did not.
- **Friction log.** Every place the Python-shaped pipeline got in the way of building and
  reviewing this run is a row in `docs/FRICTION.md`, each fixed (about one file) or filed
  as an issue (decision U4). Hypotheses that were never observed are deleted or marked
  `not observed`.
- **Not a product.** The model is never called for real. A typed Anthropic adapter exists and
  is tested against a stub `fetch`, but every test and eval drives a scripted client
  (decision U3). A live eval is a separate decision and is not covered by this design.

### What is cut from the Python run (I5) [new]

| Python run has | This run | Why |
|---|---|---|
| PDF ingest, text/table/vision extraction, fact grounding by span | **Cut.** Grounding is a fixed fact list passed in the request | Ingest is a second contract (PDF parsing) with no TS-vs-Python lesson the validator does not already give |
| SQLite store, dedup key, retention sweep | **Cut.** No state; files only | Same; also keeps the run free of external effects |
| 202 + job id + polling, background tasks | **Cut.** `POST /generate` answers in the request | No store to poll from; see "Request lifecycle" |
| Best-of-n sampling | **Cut** | Size |
| Multi-route API (uploads, jobs, companies) | **Cut.** `POST /generate`, `GET /healthz` | Size |
| structlog spans | **Cut.** Minimal JSON-line logger, see Observability | Size |
| Cloud design docs, Dockerfile | **Cut** | Out of scope (plan) |
| 407 Python tests | Not a target. Test counts are this run's own | |

Everything else below is mirrored.

## The reframe [copied]

A sales rep needs a two-column brief about a partnership between their company and a
prospect. The copy is judgement; fitting it to a fixed page layout is arithmetic.

The instinct is to hand all of it to a model - "write me a brief that fits this layout" - and
then be disappointed when the headline is eleven words in a nine-word slot. That failure is not
a prompting problem, and no amount of "remember, at most nine words" fixes it reliably. Length
compliance is a constraint-satisfaction problem, and a language model is the wrong tool for it:
it cannot count its own tokens before emitting them, and asking it to try spends capability on
a task that `countWords(text)` settles exactly. [adapted: `len(text.split())` became `countWords`]

So the split this system is built on:

> **Counting characters is a job for code. The model's job is content.**

The model proposes; deterministic code disposes. Everything downstream follows from taking that
seriously.

## The layout contract

A template is a JSON file declaring fields and their constraints
(`templates/two_column_brief.json`). **The file is a byte-for-byte copy of
`runs/ai/marketing-comms/templates/two_column_brief.json`, and a test asserts the equality.**
The nine fields and their limits are copied from it, not re-derived: [copied]

| Field | Kind | Limits |
|---|---|---|
| `headline` | text | 3-9 words, <=70 chars |
| `subheadline` | text | <=18 words, <=130 chars |
| `column_left` | text | 60-95 words, <=620 chars |
| `column_right` | text | 60-95 words, <=620 chars |
| `pull_quote` | text | <=22 words, <=150 chars |
| `cta` | text | <=12 words, <=80 chars |
| `hero_image` | image_placeholder | `{{hero_image}}` |
| `sender_logo` | image_placeholder | `{{sender_logo}}` |
| `accent_color` | color_ref | one of five named theme colors (`primary`, `secondary`, `accent`, `neutral`, `ink`) |

Word floors matter as much as ceilings: a 12-word column in a slot sized for 95 leaves a hole
in the page, which is a layout failure just as much as overflow. [copied]

Three kinds cover the shipped template, and the validator dispatches on kind
(`src/validator.ts`), so a fourth kind is a new union arm plus a check function, not a
redesign. [adapted: enum arm became a discriminated-union arm]

**Word counting [new].** `countWords = (s) => s.split(/\s+/u).filter(Boolean).length`. This is
meant to equal Python's `len(text.split())`. A table-driven test pins the equivalence on leading
and trailing space, tabs, newlines, a non-breaking space and the empty string. The equivalence
is checked on those cases only, not proven for all of Unicode.

**Template validity at load [adapted].** A template whose word floor cannot fit inside its
character ceiling is rejected when it loads (zod schema plus a refinement), so a designer typo
fails startup rather than the one request that hits it. Template ids are gated to bare
`[a-z0-9_]+` names before they reach a path.

### The limits are carried three ways, and only one is binding [adapted]

1. **In the JSON Schema** sent with the request, as documentation. Word counts have no JSON
   Schema equivalent; `maxLength` is not relied on. `additionalProperties: false` and `required`
   are the useful parts, and the zod parse of the model's reply enforces them regardless.
2. **In the prompt prose**, where the model can act on the numbers. The prompt carries limits as
   numbers and never asks the model to count (a test asserts this).
3. **In `validator.ts`**, which decides. Pure function, no I/O, no model.

Only the third is binding.

## The pipeline [adapted]

```
POST /generate
      |
      v
  guard (auth, body cap, rate limit, zod parse)   -- refuses before any model call
      |
      v
  draft (model) --> validate (pure) --+--> ok
        ^                              |
        |      violations              | invalid, budget left
        +------- repair (<=1x) <-------+
                                       | invalid, budget spent
                                       v
                                   fallback (truncate, per field)
                                       |
                                       +--> ok (used_fallback: true)
                                       +--> abstained (a floor could not be met honestly)
```

There is no ingest, extract or ground stage (I5). Facts arrive in the request.

### Request lifecycle [new]

1. **Guard**, in this order, cheapest first: auth (a closed set, see Trust lines), declared body
   length above the cap refused without reading, bytes counted as read, per-caller rate limit,
   zod parse (unknown keys rejected, every string and array bounded). A failed guard never
   reaches the model.
2. **Draft.** The prompt carries the field specs with their limits, the brief, and the facts
   under `## Sender` and `## Receiver`, plus the instruction that every factual claim must come
   from those facts. One call to `ModelClient.complete`.
3. **Validate.** `validate(draft, template)` returns `Violation[]`, each with `field`,
   `constraint`, `actual`, `limit` and a `repairHint` computed in code ("Shorten 'headline' from
   14 to at most 9 words."). Empty list means done. First-pass validity is recorded (the
   contract-pass-rate metric).
4. **Repair.** One bounded attempt. The violations and the whole draft go back, hints forwarded,
   never re-derived. (The Python run allows three; see Decisions D1.)
5. **Fallback.** Deterministic, per field: truncate at a word boundary to the word ceiling, then
   to the char ceiling. Placeholder and color fields are reset mechanically (see Decisions D3).
   **Nothing is ever padded or invented to reach a word floor.**
6. **Terminal result** is a discriminated union, `ok | abstained`. `abstained` names the fields
   that could not be made valid honestly (a floor violation repair could not fix, or a
   truncation that lands below the floor). Abstaining is a legitimate terminal state, not an
   error branch (CLAUDE.md contract 5).

The call is synchronous (HTTP 200 with the result) because there is no store to poll from. A
slow model call is bounded by the client timeout, not by a job queue.

### What the guarantee actually is [adapted]

**`POST /generate` returns one of: a contract-valid draft, an explicit `abstained` result, or an
explicit error. Never an invalid draft.**

This is weaker than the Python guarantee in one deliberate way. Python's fallback pads to the
floor with a filler token so validity is unconditional; this run abstains instead, so validity
is conditional and the third outcome exists. What is still not guaranteed is that the draft is
good: a fallback draft is truncated prose and is flagged `used_fallback: true`, with
`fallback_fields` naming what was touched.

## Trust lines [new]

Crossings, per `app-boundaries.md §1`:

| Crossing | Present? | Rule applied |
|---|---|---|
| Inbound request | Yes: `POST /generate`, `GET /healthz` | §2, §3 |
| Reply to client, including errors | Yes | §2.7: one error shape, no exception text; app-level catch-all |
| Outbound request to an influenced URL | **Absent.** The only outbound call is the Anthropic adapter to a fixed endpoint | §4 does not apply; §5.1 does: the endpoint is not configurable in this run |
| Configuration and environment | Yes | §5.2, §5.4, §5.5, §5.6 |
| Logs, traces, error text | Yes | §5.5: redact by field name at the logger |
| Model surface | Yes: one call, no tools | `agent-safety.md §2` |

- **Auth** is one value from a closed set (`none | key`) on a declared route entry. `/healthz` is
  public with a stated reason; `/generate` requires a shared key. This is a shared secret, not
  tenancy, the same limit the Python design records. No tenant or scope is ever read from the
  body (contract 3).
- **Body size** is counted in bytes as received: refuse on a declared length over the cap
  without reading, and count the bytes read in case the header is absent or wrong (§2.8).
- **Rate limit** keyed by a salted hash of the caller address (never the raw address), with its
  window justified in a comment beside the number (§3.3, §3.4). It is a **spend limit, so it
  fails closed**: if the limiter cannot decide, the request gets 503, not a pass (§3.1). It is
  per-process, so N workers is N times the limit; accepted in writing here (§3.6).
- **Configuration.** No `ANTHROPIC_API_KEY` and no explicit scripted-mode flag means the server
  refuses to start; it does not fall back to a default client (contract 6, §5.2). Negative or
  unsatisfiable settings fail startup (§5.4). Error text names the variable, never its value.
  The key is read from the environment once at construction, never placed in a prompt, a log
  line, an error or a reply.
- **Route enumeration test** [new]: a test walks the route table and fails on a route with no
  declared auth, on a stale public-list entry, and on a listed route that already guards itself
  (§2.2). Its header states what it cannot see (a guard called but ignored, a guard behind a
  branch, a guard in a helper) (§2.3).
- Rate-limit middleware: whether `hono` ships a usable one or a small in-memory limiter is
  hand-written is not yet checked (plan Not verified). Step 2.3 states which.

## The model seam [new]

`ModelClient.complete(req): Promise<ModelResult>` with a timeout through `AbortSignal`
(`typescript.md`: no fetch without a timeout). Two implementations:

- **`anthropic.ts`**, the real adapter. Typed and written, only ever called through the injected
  interface. Its test asserts the request it builds (model id, `max_tokens`, a timeout signal is
  present, no key in the body) against a stub `fetch`.
- **`scripted.ts`**, queued responses in FIFO order, records the requests it received. An empty
  queue **throws**; it never returns a default (a check that cannot answer must not pass).

The evaluator sits outside the agent's write boundary (contract 4): the dry-run harness scores
with `validator.ts` and counts, and has no write access to the generator's prompt or limits.
Both the loop and the eval use the same validator, as in the Python run; that shared checker is
the thing under test, not an independent second opinion, and this design does not claim
otherwise.

## Observability [adapted]

No structlog equivalent. A minimal injected logger writes JSON lines to stderr with the fields
`stage`, `attempt`, `violationCount`, `latencyMs` and no console calls in production paths
(`typescript.md`). Redaction is by field name at the logger, not at call sites (§5.5).
`violationCount` per repair attempt stays the field that makes the loop debuggable. Whether to
use a library here is open (Decisions D6).

## Numbers [adapted]

None to report. There is no live run, by decision U3. `npm run eval -- --dry-run` drives the
scripted client over cases derived from the Python `evals/cases.jsonl` and prints first-pass,
repaired, fallback and abstained rates. **Those numbers measure the harness, not a model**, and
the doc must not be quoted as if they did. Run without `--dry-run`, the script exits non-zero
with "live eval needs an explicit decision (U3)" and does not construct the Anthropic adapter.

## What we did not build [copied, trimmed]

- **No orchestration framework.** A fixed linear flow with one bounded loop is an `async`
  function and an `if`.
- **No vector store or RAG.** The grounding facts are a short list that fits in a prompt.
- **No MCP.** The model gets no tools; one interaction, "return JSON matching this schema".
- **No Kubernetes, no deploy files.** Out of scope for this run.
- **The model port is provider-agnostic; the pipeline is not.** One adapter behind the port.

Each omission is declined against this problem at this scale, not in general. The cuts listed
under "What this run is for" are additional to these.

## Standing assumptions [adapted]

1. **"Fits the layout" means word and character counts, not rendered typography.** A
   `max_rendered_px` kind is one union arm and one check function; the template values would
   all be wrong.
2. **Facts are supplied by the caller and not verified against a source.** The Python run
   drops facts whose span does not resolve; this run has no source document, so grounding is
   the caller's responsibility and the eval cannot measure a grounding rate. That is a real
   loss of coverage, stated here.
3. **One template.** Enough to prove the mechanism, not to prove the vocabulary generalises.

## Decisions in this draft that need a look [new]

The user decisions U1-U4 and the plan's choices I1-I6 are applied as written. These are the
places this draft goes beyond or against them. Each is overturnable.

| # | Draft says | Python run does | Where it came from |
|---|---|---|---|
| D1 | One repair attempt | Up to three | Plan Step 2.2 says "one bounded repair attempt"; I kept it and flagged the divergence |
| D2 | Fallback truncates, never pads; unrepairable floor gives `abstained` | Pads with "and", fallback cannot fail | Plan Step 2.2; this changes the headline guarantee, see above |
| D3 | Placeholder and color fields are reset mechanically in fallback (`{{name}}`, first theme colour) | Same | My addition: the plan only names truncate and abstain |
| D4 | Synchronous `POST /generate` | 202 + job + poll | Forced by I5 (no store) |
| D5 | Shared-key auth, closed set `none \| key`, route-enumeration test | `X-API-Key` gate | My choice; the plan says only "the route guard the app-boundaries spec requires" |
| D6 | Hand-rolled JSON-line logger, no logging dependency | structlog | My choice; avoids a dependency, at the cost of a small module to maintain |
| D7 | Request body is `{ brief, facts: { sender: string[], receiver: string[] }, templateId }`; caps on counts and lengths set in `config.ts` | Company ids, PDFs, prompt | My choice; exact caps are set at Step 2.3 |
| D8 | Rate limit default 10 per minute per caller, per-process, fails closed with 503 | 10/min, keyed by sender company | Number copied from Python's `DEFAULT_RATE_LIMIT_PER_MINUTE`; key and fail direction are mine |

## Not verified

- That the Python reference's behaviour on the word-count equivalence table matches what the
  TS function will return; the table is not yet written or run.
- That the Python default numbers (10 per minute, three repairs) are still current; read from
  `src/config.py` on 2026-12-26, not run.
- That the Python DESIGN.md's descriptions (fallback table, guarantee) match the code today;
  copied from the doc, not re-read against `fallback`.
- That the pipeline skills (`/proto-design`, `/proto-review`) accept this doc and this run
  without Python-only assumptions; their SKILL.md files were not read for this draft.
- That `hono/body-limit` returns 413 and counts bytes as received, and that the Hono stack works
  under zod 4 and node 22; no install has been run.
- Everything under "Numbers": there are none.
