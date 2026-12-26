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
