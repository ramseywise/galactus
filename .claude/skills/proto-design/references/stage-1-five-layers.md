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
