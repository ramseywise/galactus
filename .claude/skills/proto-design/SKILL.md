---
name: proto-design
description: "Translate a product requirement into an agent system spec, then stress it before any code exists. Grounds the requirement (consumer, correctness, cost of wrong, and scale), walks the five layers — prompt, context, harness, loop, graph — forcing an explicit answer or named deferral at each, simulates the design against adversarial scenarios, and closes with success metrics. Output is a spec that feeds /proto-research. Triggers: 'design an agent for X', 'spec out X before we build', 'system design for X', 'dry run this design', 'what should this system look like', '/proto-design'."
job: design
disable-model-invocation: true
allowed-tools: Read Grep Glob Write Edit Bash mcp__librarian__search_wiki mcp__librarian__read_page
stage: Plan
family: proto
---

You are running a design dry run: producing an agent spec from a requirement, then
attacking that spec before a line of code is written. Cheapest place to find a design
flaw is here.

**Output:** `.claude/docs/specs/YYYY-MM-DD-<slug>.md`. Nothing else. Write no
implementation code — not even a sketch.

## Input

`$ARGUMENTS` is a product requirement in the user's words. If it is one line
("an agent that reconciles ledgers"), do not expand it yourself — ask for the two or
three facts Stage 0 needs, then proceed.

If `$ARGUMENTS` names an existing spec file, skip to Stage 2 and stress that spec.

If `$ARGUMENTS` names a whiteboard deck (`.excalidraw`, usually under `designs/`), convert
it; do not redesign it. Read the text of every frame, then:

- Every figure on the board (volumes, bars, caps) is carried over as an assumption and
  listed under Not verified. Nothing on a board was measured.
- What the board leaves open stays open: a build-queue row marked `@gap`, never a quiet
  choice. Where one of the six contracts settles it, apply the contract and say so in
  Findings.
- What the board does not name (stack, files, vendors) is a proposal, labelled as one, and
  becomes a question for the user.
- Every state on the page is `planned` or `gap`. The code plate is the intended tree
  (`design-views.md` §5.3, "A system with no code").
- A deck under `designs/` is git-ignored and private. The converted design is tracked, so
  it names the deck by date, not by path, and carries nothing personal from it.

Then run Stage 2 on the result as for any spec.

---

## Stage 0 — Ground the requirement

Three questions, answered before any layer work. Ask the user if unknown; do not invent.

1. **Who or what consumes the output, and what do they do with it?** An answer like
   "a human reads it" and "another service parses it" produce different designs at every
   layer below.
2. **What does "correct" mean, checkably?** Push for a deterministic check. "Good copy"
   is not a spec; "≤ 150 characters, every claim traceable to the source PDF" is.
3. **What is the cost of a wrong answer?** Silent-wrong-and-cheap and
   silent-wrong-and-expensive justify different verification budgets.

If question 2 has no deterministic answer, say so plainly in the spec and continue. An
agent without an acceptance baseline can still be built — it just cannot be verified,
and the spec must say that out loud rather than fake a rubric.

### Stage 0b — Put numbers on it

Three questions, four if there is a loop. **Order-of-magnitude answers are the goal;
precision is not.** The purpose is not a capacity plan — it is that several layer
decisions below are unanswerable without a rough scale, and a design that never states
one silently assumes the demo case.

1. **How many, how often?** Requests per day → per second → peak. One line of arithmetic.
2. **What is the latency budget, and who is waiting?** A human watching a spinner and a
   nightly batch job justify opposite designs at the context and loop layers. A caller in
   a live conversation is a **third case, not a stricter version of the first**: nobody is
   watching anything, and the budget is set by conversational turn-taking — a silence past
   roughly a second reads as the line dropping, not as the system thinking. That budget is
   spent per hop, not end to end (§4b).
3. **What does one run cost, and what is the ceiling?** Tokens × price × runs. An agent
   loop without a cost ceiling is a denial-of-wallet surface, not a budget question.
4. **If there is a loop: what bounds it?** Max iterations, max spend, wall-clock cap.

Then state the non-functional requirements **explicitly, as a list**, rather than letting
them appear implicitly at each layer: availability, latency, consistency, durability,
cost ceiling, and whether any of them is actually load-bearing. Most agent designs
genuinely need only two or three — naming which ones is the point, and "this one does not
matter here" is a real answer that prevents over-engineering later.

**Then tie every later decision back to one of these.** A layer decision that traces to no
stated requirement is either unmotivated or serving a requirement nobody wrote down.

**Offer tier defaults rather than demanding numbers.** Asking "what's your p95 target?"
of someone who has not thought about it produces either a fabricated number or a parked
question. Offer a row instead:

| Tier           | Load                           | Latency                                            | Spend ceiling                             |
| -------------- | ------------------------------ | -------------------------------------------------- | ----------------------------------------- |
| Prototype      | demo-scale, <10 users          | none — demo tolerance                              | free tier / trivial                       |
| Real but small | tens of users, <1k runs/day    | name one target (e.g. p95 < 10s)                   | a real monthly number                     |
| Production     | a stated projection            | p95 target, with alerting                          | a real monthly number, with alerting      |
| Voice / duplex | concurrent calls, not runs/day | p95 first-audio-out < 800ms; barge-in stop < 200ms | per-minute of connected call, not per-run |

**An accepted default is a resolved answer, not an unknown.** Record it with its
provenance — `~500 runs/day (real-but-small tier default, unvalidated)` — and move on.
Do **not** park it as an open question; open questions are for things that block, and an
accepted default does not block. Park it only when the user says the number genuinely
matters _and_ does not know it.

Wrong-by-10× is recoverable and visible. Unstated is neither.

### Stage 0c — Observability and blast radius

Two questions the scaffold cannot answer for you.

**What would you need to see when it misbehaves?** When someone reports "it gave a wrong
answer yesterday," what do you pull up — the prompt, the retrieved chunks, the tool calls,
the abstentions? One line is a complete answer.

**If any data is restricted or secret: what must be redacted before it reaches a trace or
a log?** This one is not optional. Tracing is on by default in most scaffolds, so the
silent default here writes sensitive data to a third-party backend — an irreversible
failure with no error message. Name the fields, or state plainly that nothing is
sensitive.

### Stage 0d — The application around the agent

Skip with `N/A — no app surface` when the design is a library or a batch script with no
server, UI, database or host. Otherwise name four things, one line each; the specs say what
a good answer looks like.

1. **Boundaries.** Every place data crosses a trust line: inbound routes (who calls, with
   what auth), outbound calls to influenced URLs, configurable endpoints, logs. For each
   limit, which way it fails (`app-boundaries.md` §1, §3).
2. **Token file.** If there is a UI: the one file that holds colours, type sizes and
   durations, and the test that fails on a literal elsewhere (`app-frontend.md` §1). No UI:
   say so.
3. **Data invariants.** What the database must guarantee (one running job, uniqueness,
   foreign keys), what is only convention, how abandoned work is closed, how schema
   changes ship (`app-data-ops.md` §1–§2).
4. **Deployment target.** Where it runs, how a release is cut and rolled back, what backup
   precedes an upgrade, and the highest verification rung each part will reach
   (`app-data-ops.md` §3–§4, `verification.md` §10). "Not decided" is allowed; it goes to
   Open questions.

### Stage 0e — Structure, at four zoom levels

Never skipped. The five layers in Stage 1 say how the agent behaves; this stage says what
the system is made of, and a reader needs both. Follow `design-views.md` rule 13: one
figure per level (the C4 model), each a drawing with its table underneath, no figure
mixing two levels.

1. **Context.** The system as one box; each person and outside system, how it reaches the
   system and what authorises it. Take it from the `DESIGN.md` if `/proto-scope` drew it.
2. **Containers.** Every process, job, store and queue: technology, who starts it, what it
   reads and writes. One process with its files is still a figure.
3. **Components.** For each container with more than about five modules: the groups of
   modules, what each owns, which may call which.
4. **Code.** The folder tree, one line per file, and the import rule: which way
   dependencies may run, and the test that will enforce it. Before the code exists this is
   the intended tree, marked not built; a plan step then owns the test.

Then three tables that belong to no single box:

- **Trust boundaries**, one row per principal including the model: may submit, may read,
  may change, can cause (rule 14).
- **Rules between components**: idempotency, ordering, concurrency, retries, asynchronous
  boundaries, each built, specified or deferred (rule 15).
- **Requirements coverage**: each functional and load-bearing non-functional requirement
  from Stage 0, its state and where it is met (rule 16). Fill it last, after Stage 3.

When the design is for a run or repo that already has code, do not read the tree by eye.
Run the inventory first and draw from it:

```bash
uv run python .claude/skills/proto-design/assets/code_inventory.py <src> --tests <tests> \
    [--alias @=web] [--rollup 2]
```

It prints lines, exports, import layer, cycles and covering tests per file. Draw what the
imports show, and list where that differs from the intent.

On a repo with several containers, choose the page's shape with the user's goal:

- **The whole system** (the user asks for "the system design", "the architecture of
  <repo>", an as-built page, or the repo has no system page yet): a system page,
  `design-views.md` §5.1. Overview (audience, objective, requirements and how each
  becomes a technical one), then System (the one figure, containers, components), one
  tab per component holding its flow and its code, then Roadmap (milestones, issues). Read the repo with one reader per component (sonnet or
  haiku Explore agents, each told the exact facts to bring back: constants, paths, what
  is off, which way each step fails, the warts), write their reports to one facts file,
  and write the spec from that file only.
- **One component in depth** (the question is about one part): a focus page, §5.2. Read
  the focus file by file and roll the rest up by directory.

**Each component gets its own plate, and the plate draws behaviour**: the steps inside
it, the branch taken on failure, the stores it touches, each with a state. A box with
the component's name and a list of its files is not a component figure
(`design-views.md` §5.1).

---

## Stage 1 — Walk the five layers

The stack nests: **prompt ⊂ context ⊂ harness**, then **loop** (or **streaming loop**, if
the design is duplex — §4b), then **graph**. Walk it in that order. Each layer gets an explicit answer or an explicit deferral naming what
would force it later. **A layer you skipped silently is the one that fails in
production.**

Read the matching `.claude/specs/agent-*.md` ref before answering each layer. Each ref
opens with its durable question — that question is the layer's minimum bar.

**Course grounding.** For each of the five layers, run one `search_wiki(query, domain="course")` and
`read_page` any hit the answer will rely on. Record them under `Course:` in the spec's `## Grounding`, in the
form the output format shows. If the Librarian tools are missing or error,
write the unindented `Librarian: unavailable — <reason>` line instead and carry on. No hook checks this section:
the plan-status hook looks only at `## Research`, so the record is yours to keep honest.

### 1. Prompt — the instructions themselves

- What is the role, in one sentence?
- What is the output format, and is it schema-constrained?
- Which constraints are stated positively? (Tell the model what to do, not what to
  avoid — the negative form leaves the target underspecified.)
- For each hard constraint, state **why** it exists. A constraint with a reason
  generalizes; a bare prohibition gets read narrowly.

### 2. Context — what goes in the window

Context assembly is a **minimization problem, not a filling problem**: the smallest set
of high-signal tokens that gets the outcome. Apply the four levers **in order** — cost
rises left to right:

| Lever        | Question                                   |
| ------------ | ------------------------------------------ |
| **Write**    | Can this live outside the window entirely? |
| **Select**   | What comes back in, and when?              |
| **Compress** | Can this be smaller?                       |
| **Isolate**  | Does this need a separate window?          |

Isolate is last because it is the most expensive — tokens multiply and cross-agent
context is lost.

Then classify every context source as static / dynamic / retrieved / historical.
**Historical is the only type without a natural bound** — name what bounds it, or state
that nothing does.

**Name the access pattern before the storage shape.** For each source: read or written,
how often, by key or by search, and does staleness matter? Retrieval design follows from
that answer and is hard to change afterward — picking the store first and discovering the
access pattern later is the expensive ordering. If two sources have genuinely different
access patterns, that is a reason to store them differently, and one of the few
justifications for extra machinery at this layer.

Note the attack surface: context has no type system, so instructions and data are the
same tokens. Every added source is added surface.

### 3. Harness — everything between request and output

**Agent = Model + Harness.** A harness constrains, informs, verifies, and corrects.
Answer all four parts; most incomplete designs have the first two:

| Part                | Question                                            |
| ------------------- | --------------------------------------------------- |
| Acceptance baseline | What does "done and correct" mean, checkably?       |
| Execution boundary  | Where does it run, and what can it touch?           |
| Feedback signals    | How does the agent learn its last action was wrong? |
| Rollback            | How do we undo a bad action?                        |

**The most commonly missing part is rollback. The most commonly faked one is the
acceptance baseline** — a vibes-based "looks good" standing in for a binary check. If
you are about to write "the model reviews its own output," stop: that is generator and
evaluator being the same agent.

For each constraint, name the layer that encodes it: \*\*hook > linter > test > tool schema

> instruction line\**. The test: *what happens if the agent ignores it?\* If nothing
> catches it, the rule is documentation, not a constraint.

### 4. Loop — the cycle that re-prompts and stops

Only if the design has one. A single scripted call is a chain, not a loop; say so and
move on — a chain runs a fixed sequence regardless of results, a loop lets feedback
change the next step.

If there is a loop, all five components are required. **A loop missing any of these will
hang, thrash, or silently ship garbage:**

1. **Testable goal** — specific enough to evaluate. "Improve the app" is an infinite loop.
2. **Tool set** — real environmental access, or the loop degenerates into repeated guessing.
3. **Context management** — how iteration N+1 sees N without carrying the whole transcript.
4. **Termination logic** — layered, independent exits: success, iteration cap, budget cap,
   stall detector.
5. **Error handling** — recoverable vs hard blocker, and _change strategy by error type
   rather than retrying the identical failed approach_.

Then name the capability level: (1) tool-calling agent, (2) + verification, (3)
event-driven, (4) hill-climbing. Levels 1–3 automate work; level 4 automates improvement.

Prefer deterministic verification over model judgment wherever a check exists. Model
self-grading is gameable — anchor on tests, compilers, linters, and use model judgment
only above that floor.

### 4b. Streaming loop — the duplex case

Only if audio (or any duplex stream) flows both directions continuously. §4's five
components remain necessary but are **not sufficient**: every one of them assumes a turn
that _ends_, and a duplex loop has no `stop_reason` to end on. Five additional components
are required. Read `.claude/specs/agent-voice.md` before answering them — this list is the
minimum bar, not the guidance.

1. **Endpointing** — what decides the user stopped talking, when no protocol event says
   so. Acoustic silence alone is wrong (85–90%); production blends acoustic and semantic
   signals. State the mechanism and that its thresholds are tuned empirically, not
   derived. Both failure directions are real: cutting the user off, and waiting through a
   pause they meant as a comma.
2. **Barge-in and cancellation** — what happens when the user speaks while the agent is
   speaking. Name what gets cancelled (TTS playback, the in-flight LLM stream, or both),
   and what the history records: what the agent _generated_, what the user actually
   _heard_, and the interruption marker. There is no standard serialization for this —
   design it explicitly rather than inheriting a framework's.
3. **Latency budget, decomposed per hop** — not one end-to-end number. Endpointing hold
   - ASR finalize + LLM time-to-first-token + TTS first-audio, summing to a stated target.
     LLM TTFT dominates, so **model tier is the latency knob** — that is a design-time
     constraint on the whole graph, not deployment tuning.
4. **Session lifetime** — a call is a long-lived stateful process, which contradicts the
   stateless-request default at `agent-runtime.md`. Name what owns connection lifetime,
   reconnect, and cleanup when the caller drops mid-turn.
5. **Partial-hypothesis handling** — streaming ASR emits hypotheses that revise. Name what
   the system is allowed to act on before a transcript is final, and what must wait for
   the final. Acting on an interim hypothesis that later revises is a silent-failure class
   with no analogue in text.

Termination in a streaming loop binds the **session**, not the turn: turns per session,
wall-clock, and spend. §4's iteration cap still applies to tool calls _within_ a turn.

### 5. Graph — nodes and permitted transitions

**Default to no graph.** A loop is a graph with one node and an edge back to itself, so
a graph is a cost you justify, not a maturity level you graduate to.

Name which of the five signals forces a node, or state that none do:

| Signal                        | Why one loop structurally cannot do it                   |
| ----------------------------- | -------------------------------------------------------- |
| Distinct specialties          | One agent carries each role's baggage into the next      |
| Parallel fan-out + join       | A loop is sequential; the wall-clock cost is unnecessary |
| Per-step model/tool variation | One agent enforces a uniform model and tool policy       |
| Auditable control flow        | Emergent loop paths are hard to reconstruct afterward    |
| Overloaded verifier           | One check judging several criteria confuses them         |

"It feels cleaner" is not a signal. **The most common "we need a graph" is really an
overloaded verifier** — split the rubric before splitting the system.

If a node is justified, apply the true-dependency test to every proposed edge: _does the
next step actually read the previous step's output?_ If not, the serialization is
incidental and belongs in a fan-out. Start at 3–5 nodes.

### 6. HITL — where a human sits

Not a sixth layer; a cut across all five. Consequence concentrates at specific edges, so
approval gates belong at those edges, not uniformly.

- Which actions require approval **before** execution?
- What is the escalation path when the loop hits its cap without success?
- What does the human see at that moment — raw transcript, or a structured decision?

Loops make unattended mistakes unattended. If the answer is "a human reviews everything,"
that is not HITL, it is a bottleneck; name the specific edges instead.

---

## Stage 2 — Simulate

### 2a — Attack the design's own premises

Before simulating scenarios, check whether the spec rests on a thesis nobody has tested.
A design whose value depends on an unrun experiment treats that experiment as a
foundation — it is a risk.

For each load-bearing premise (a claim the design assumes true but has not verified):

1. **Name the experiment that would test it.** If no experiment exists, the premise is
   unvalidated and the experiment is the design's **first component**, not a follow-up.
2. **Write the failure branch.** What does this design look like if the premise fails?
   The honest outcome may be "this is a finding, not a feature," and the spec must
   survive that answer. A design with no failure branch has not been stressed — it has
   been assumed.
3. **Add the premise to the Findings table** (Layer: Grounding) if it is unvalidated,
   with the experiment as the spec change.

Evidence: a relational thesis gated an entire workstream and had never been run; a
feasibility doc's decisive A/B test was written but never executed while downstream
design proceeded as though it had passed (diskoe, 2026-08-24).

### 2b — Simulate scenarios

Now attack the spec. Generate **three scenarios**, and do not let them all be happy paths:

1. **The nominal case** — what the requirement literally describes.
2. **The malformed case** — input that is empty, truncated, wrong-typed, or adversarial.
   Prompt injection belongs here for anything reading external data.
3. **The plausible-wrong case** — the agent produces confident, well-formed, _incorrect_
   output. This is the one that finds real bugs, because it is the failure the acceptance
   baseline is supposed to catch and usually doesn't.

For each scenario, role-play the design turn by turn:

```
Turn N:
  Agent sees:    <what is actually in the window at this point>
  Agent wants:   <the action it selects>
  Available?     <yes / NO — and this is a finding>
  Result:        <what comes back, including the failure case>
  Verifier says: <pass / fail — and by which deterministic check>
```

Stop the walkthrough at the first point where the design cannot proceed. That stopping
point _is_ the finding. Do not repair it inline and continue — record it and start the
next scenario.

Emit findings in this shape:

| #   | Layer | What breaks | Spec change |
| --- | ----- | ----------- | ----------- |

Then **revise the Stage 1 spec** to absorb the findings. Show what changed. A dry run
that produces no revisions either got lucky or was not adversarial enough — say which.

---

---

## Stage 3 — Close with measurement

Three short sections. All cheap here and expensive to reconstruct later.

**What breaks first.** Now that the design is stated, read it back adversarially and name
the weaknesses before a reviewer does. Two are enough:

- Which component fails first as usage grows, and what does that failure look like _to a
  user_ — slow, wrong, an error, or silent staleness? Silent staleness is the one worth
  hunting; the other three announce themselves.
- How would you notice — what signal, and who is watching it?
- What is the cheap mitigation, and is it in scope now or later?

This is a design question, not a product-risk question. Stage 2 asks what the _scenarios_
break; this asks what the _architecture_ will cost you. "The model API rate-limits us and
requests queue" is a perfectly good answer.

**Success metrics, with numbers.** Not "it should be accurate" — a threshold on a named
measure, tied back to the Stage 0b requirements. `"p95 under 2s while faithfulness stays
above 0.9"` is a spec; "fast and correct" is a wish. If a metric has no instrument yet,
name the instrument as work, not as an assumption.

**The known next moves.** What is deliberately out of scope for v1, and what would force
each one in. This is not a roadmap — it is the record of which simplifications were
_chosen_ rather than _overlooked_, which is the distinction a reviewer six weeks from now
cannot recover from the code. A design that names its own deferrals is legible;
one that doesn't reads as either finished or careless, and it is usually neither.

---

## Output format

```markdown
# Spec: <name>

Status: DRAFT
Requirement: <the user's words, verbatim>

## Grounding

Consumer / Correct-means / Cost-of-wrong

Course:
- query: `<text>` (domain=course) → N hits
  - used: course/<path>
- query: `<text>` (domain=course) → 0 hits — no course coverage for <topic>

Or, in place of the query lines:
Librarian: unavailable — <reason>

## Scale

Volume / Latency budget / Cost per run + ceiling / Loop bounds.
Tier defaults recorded with provenance where accepted.
Non-functional requirements, and which are load-bearing.

## Observability

What you'd pull up to diagnose a bad run. Redaction requirements, if any.

## Application

Boundaries / Token file / Data invariants / Deployment target, one line each, or
`N/A — no app surface`.

## Structure

### Context
### Containers
### Components
### Code

One figure and one table per level, and one figure per component at the Components
level. Then: Trust boundaries (by principal), Rules between components.

## Prompt

## Context

## Harness

## Loop

## Streaming loop

## Graph

## HITL

Each section: the decision, or `DEFERRED — <what would force this later>`.
`## Streaming loop` is `N/A for request/response designs` — say that rather than
deleting the heading, so a reader can tell the case was considered.

## Simulation

Three scenarios with turn-by-turn walkthroughs.

## Findings

The table.

## Revisions

What changed in the spec, and why.

## What breaks first

Which component, what the user sees, how you'd notice, the cheap mitigation.

## Measurement

Success metrics with numbers. Known next moves, and what forces each.

## Requirements coverage

Requirement id / state (built, designed, gap) / where it is met.

## Open questions

Only what genuinely needs a human decision. "None" is a valid answer — do not
manufacture questions to fill the section.

## Not verified

What this spec claims but nobody has run, measured or checked, one line each. Different
from Open questions: those need a human decision; these need a check. Empty means
"nothing", not "not looked at".
```

**How each section is written.** Read `.claude/specs/design-views.md` before filling the
template; it holds the rules a reader needs to check the spec against code later. The ones
that change what you write here:

- **Exact values, not adjectives.** A section names the limit, timeout, threshold, model id
  or schedule. Where the value is not known, write "not set" or "to be measured" and say
  where the number will come from. Do not put in a target nobody can measure yet.
- **Decided and deferred never read alike.** Every `DEFERRED` and every open question gets a
  stable id (`P1`, `P2`, …) that later documents keep, so a plan can say "this closes P3".
- **Which way each step fails.** In Harness, Loop and Graph, each step that can fail says
  fails open, fails closed, degrades to a named code path, or raises to the caller.
  `## What breaks first` is then a table by dependency: what fails, what the design does,
  the gap. Start with the dependency whose failure costs most.
- **What is off.** A flag, weight or branch the design carries but leaves switched off is
  stated with its value, next to the thing it affects.
- **A decision names its cost and its exit.** Wherever a section records a choice, add what
  it costs and what evidence would reopen it. "Nothing foreseen" is an allowed answer.
- **Rejected review claims are kept.** When `## Findings` raised something and the spec
  declined it, `## Revisions` says so with the reason, so the next review does not raise
  it again.

- **Structure is four figures, not one.** Context, containers, components and code each
  get their own drawing (rule 13). A table of modules does not count as the component
  figure, and the code level states the import rule.

If the spec is drawn as well as written, draw it by that ref's view list (one question per
frame), not as one diagram with notes beside it.

**A run gets the design in its own `docs/`.** When the spec is for work under `runs/`
(or for another repo), also write `<dir>/docs/DESIGN.md` and the architecture page, so
the design sits beside the code it describes:

1. Write `<dir>/docs/architecture.spec.json` in the format of `design-views.md` §5.3,
   with the tabs of §5.1 (system page) or §5.1a (focus page).
   `runs/ai/order-voice/docs/architecture.spec.json` is a worked focus page for a single
   process; kiez's `docs/architecture.spec.json` is the worked system page. On a system
   page set `"mode": "system"` and `root`, give every tab a `title` and `lead`, use
   `layers` for the system's layers and audiences, `steps` for each component's main
   flow, `tone` on every node that is not plain code (rule 11), and `code` on every plate
   with a figure or inventory. If the product has a palette, pass it as `tokens`.
   Give each plate that answers one of §5.1's builder questions its `role` (request,
   lifecycle, data, trust, rules, scope and the rest); a system page warns for each role
   no plate claims. Ids only on things that are cited (requirements, queue rows).
2. Render it: `uv run python .claude/skills/proto-design/assets/render_architecture.py
   <dir>/docs/architecture.spec.json`. Fix the spec until it reports 0 errors and 0
   warnings. The warnings include the content checks of §5.5 (a count that disagrees with
   its table, an id with no row, "no model" over a model node, a missing role). Never
   edit the HTML, and never type a count the inventory computes.
3. Open the page and look at every figure (§5.4), in light and dark. A page that
   rendered is not a page that reads.
4. Have it read back (§5.5). Render again with `--text <tmp>/page.txt --claims
   <tmp>/claims.json`, then dispatch both in one message: `design-reader` with
   `page.txt` and nothing else, and `design-claims` with `claims.json` and the
   repository root. Do not tell either what the page is meant to say. Fix what they find
   in the spec, render, and list in the hand-off any finding you did not act on and why.
5. If a deck is wanted as well, write `asbuilt_<name>.py` from the same facts file, in
   the page's tab order, and build it with `frames.py` (§4).
6. In `DESIGN.md`, point at the plates by name (`architecture.html#matcher`); never
   ASCII boxes in markdown, and no second copy of a figure's table.

The spec under `.claude/docs/specs/` stays the record of the design conversation; the
run's copy is the one kept current, with a "Checked against" line naming the commit and
date.

Hand off with: `/proto-research` to investigate the open questions, or
`/proto-plan` directly if there are none.
