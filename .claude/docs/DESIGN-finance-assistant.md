# System Design: ledger-assistant (an AI-first finance and accounting architecture)

**Date:** 2026-11-08
**Status:** Draft (scope interview done; not yet accepted by Ramsey)
**Plan:** `.claude/docs/plans/2026-11-08-finance-assistant-prototype.md`
**Spec:** `.claude/docs/specs/2026-11-08-ledger-assistant.md` (five layers, simulation, metrics)
**Run (planned, not created):** `runs/ai/ledger-assistant/`
**Interview:** Tuesday 2026-11-10, 16:00, Google Meet. Live case study with Tristan and Arthur
(ML Engineers). Revised 2026-11-09 after the invitation and an outside review of this doc.

The plan doc holds the context: Part A for the company, Part C for the automation catalogue,
Part F for the rules. This file holds the decisions. Each decision has a `Narration:` block in
the interview's think-aloud shape (spine → options → discriminating question → pick → flip →
weakness) and a **Spoken** version to say aloud.

**How to use this file on the day:** the first section below is the run sheet. Everything after
it is reference material to draw from, not a script to deliver.

---

## Interview: what to expect and how to run it

### Format (from the invitation)

- An **agentic system design** exercise on a concrete AI use case **revealed on the spot**. It
  may not be bank matching, and it may not be accounting automation at all.
- **Three questions, shown upfront.** Covering all three is my job, not theirs.
- Drawn in **Excalidraw**; they walk through the tool at the start. No coding is assessed.
- The length is not stated. Ask at the start, then set the time budget below.

### What they score

Structure, clear communication, and defending a decision, more than technical knowledge. Their
own words: candidates fail not for lack of ideas but because they "struggle to share their
thinking in a clear and structured way". Their six instructions, and what each means here:

| They said | What I do |
|---|---|
| Understand the problem first | Ask the clarifying questions below before drawing anything |
| Commit to a concrete solution | One pick per decision, with the reason and what would flip it. Never a list of options |
| Go end-to-end before going deep | Draw the whole skeleton in boxes first; one example per box, then move on |
| You're in the driver's seat | Three questions on the canvas with a time budget each; I call the transitions |
| Treat evaluation as a full section | Evaluation gets its own area of the canvas and its own time slot |
| Think out loud | State each assumption as an assumption and ask them to confirm it |

### The main risk: this design is too big for the room

The outside review rated the design strong on fit, agent design and evaluation, and weakest on
live readiness. The risk is spending 20 minutes on matching edge cases while two questions go
unanswered. What changes between this file and the room:

| In this file | In the room |
|---|---|
| Starts from the full architecture | Start from the user's problem and the simplest end-to-end flow |
| Nine tools | Only the tools the case needs, usually two to four |
| Eleven key decisions | The three or four that matter for the case (default set below) |
| Matching edge cases in depth | One example, then move on |
| 99.5% stated as the production bar | Ask what precision the business needs and why; offer 99.5% as my assumption |
| Rails/Postgres, Mistral, queues, existing Autopilot | Hypotheses. Ask what exists before designing around it |
| LangGraph discussed in K4 | First establish whether anything waits longer than one request; name a framework only after |
| Everything resolved | Decide, and say which assumptions the decision rests on |

**Default decisions to bring, in this order:** K1 (pipeline vs agent, shared tools), K3
(constrained action space with defer), K5 + K6 (propose, never execute; autonomy set by the
cost of a mistake), K11 (how the eval decides). The rest come out only if asked.

### Run order

Shares of the session, with minutes for a 60-minute slot. The three questions take priority
over this order: once they are shown, map each one to a phase and write its budget beside it.

| Phase | Share | 60 min | What happens |
|---|---|---|---|
| 1. Clarify | 10-15% | 0-8 | Questions that change the architecture. Write the three questions on the canvas |
| 2. End-to-end skeleton | 30% | 8-26 | Draw the simplest flow that works, input to output, with one example traced through it |
| 3. Decisions | 25% | 26-41 | Three or four picks, each: options, discriminating question, pick, flip, weakness |
| 4. Evaluation | 20% | 41-53 | Its own section of the canvas. Never the last 30 seconds |
| 5. Limits and next steps | 10% | 53-60 | Biggest risk, first test, what to monitor, what is left out of the MVP |

**Opening line:** "Before I start drawing, I'd like to understand the workflow and the
boundaries of the problem. Who is using this, what are they trying to get done, and which parts
of the process are already automated?"

**Then:** "I'd also like to understand what happens when the system gets it wrong. That decides
how much autonomy I give it."

**Clarifying questions, pick the ones that change the design:**

- Who is the user, and what are they trying to accomplish?
- What does the workflow look like today, and what is already automated?
- What data and tools exist? What is the stack?
- What can the system decide alone, and what needs a person?
- What does a wrong answer cost, and can it be undone?
- What does success look like, and is there a number for it?
- Volume and latency: batch or interactive, and does anything wait on a person for days?

### The three-question board

1. Write the three questions at the top of the canvas, each with a time budget.
2. Give each its own area. The architecture is not the answer to everything.
3. For each question, answer four things aloud: what am I being asked, what decision am I
   making, what is my solution, how will I know it works.
4. Tick each one visibly when it is answered.

**When a discussion threatens the clock:** "That's an interesting consideration. I want to
capture it as a refinement, but I'd also like to make sure I cover the other parts of the
problem before going deeper." Write it in a "refinements" corner and move on.

### The skeleton to draw

Generic on purpose. Rename the boxes to fit the case. Draw the two lanes as visibly separate:
they share tools, but they are not the same process.

```text
   Lane 1: workflow automation              Lane 2: conversational agent
   an event arrives; fixed steps in code    a person asks; the model picks tools
            │                                          │
            ▼                                          ▼
   ┌─────────────────── Shared tools (typed contracts) ───────────────────┐
   │ retrieval / lookup  ·  business logic  ·  external API                 │
   └───────────────────────────────┬──────────────────────────────────────┘
                                   ▼
   Validation and policy: permissions · business rules · confidence · safety
                                   ▼
   Result: answer  ·  action proposal → human approval  ·  escalation

   Alongside everything: evaluation and observability
   traces · tool outcomes · quality · latency · cost · errors · human corrections
```

Start from the requirements. Do not open with LangGraph, RAG, a vector database or a model name.

**Decisions to make aloud, with the default this design gives:**

| Decision | Question that settles it | My default |
|---|---|---|
| Model | Is the step deterministic, predictive, or interpretive? | Code, then ML, then LLM; the cheapest rung that passes the eval (K2) |
| Orchestration | Can I name every step in advance? | Yes → pipeline. No → a simple tool loop with step and spend caps (K1, K4) |
| Memory and state | What is the longest wait: five seconds or three days? | Stateless per request; durable state only for a real multi-day wait (K4) |
| Retrieval | Is the answer a figure or a passage? | Figures from SQL; text from keyword or hybrid search; never a computed number from the LLM |
| Tools | What may the agent read, propose, execute? | Reads freely, proposes writes, executes nothing irreversible (K5) |
| Safety | What does a mistake cost, and can it be undone? | Autonomy per action, set by reversibility; abstain is a valid output (K3, K6) |
| Scaling | Is anyone waiting for the answer? | Batch is async; chat is synchronous |
| Reliability | What happens on a retry? | Idempotency keys, typed failures, fallback to the lower rung or the human queue |

**If the case is not this one**, the same spine carries over:

| Case shape | What becomes central | What I bring from here |
|---|---|---|
| Document processing | Extraction, validation, entity resolution | LLM reads, code validates (tool table, `extract_document`); field-level eval |
| Conversational assistant | Intent, retrieval, grounding | Figures only from queries, evidence ids, abstention (`explain`, `ask`) |
| Multi-step or long-running agent | State, retries, waiting on a person | K4's trigger for durable state; idempotency; escalation after N days |
| Batch automation | Thresholds, coverage, human queue | The rung ladder, K6 policy, precision vs coverage |

### Evaluation as a full section

Draw it as its own area. Say it at two levels, then tie it to the business:

"I would evaluate this at two levels. First, the final outcome: did the system solve the task
correctly? Second, the trajectory: did it use the right tools, retrieve the right evidence, and
respect its constraints? Then I'd connect those technical metrics to business outcomes like
reduced manual work and cost per successful task."

| Category | What it asks | What I'd measure (from this design) |
|---|---|---|
| Task quality | Did it accomplish the goal? | Precision and coverage against a baseline, as `k/n` with an interval (K11) |
| Agent behaviour | Right tools, right order, stopped at the right time? | Picks outside the allowed set = 0, evidence cited, step count, loops |
| Safety | Did it respect limits and abstain when unsure? | Deferral on planted ambiguous cases, confident-and-wrong rate, injection cases |
| Operational | Is it fast and cheap enough? | Latency p50/p95, tokens, cost per successful task, failure and retry rates |
| Business | Does it save work? | Automation rate, touches per file, corrections, time saved |

Three levels of agent evaluation, to keep distinct when asked:

- **Outcome:** was the final answer or final state correct?
- **Step:** was each individual tool call correct (right tool, right arguments)?
- **Trajectory:** was the whole sequence appropriate (order, no wasted loops, stopped neither
  early nor late, stayed inside its constraints)?

The point that differentiates: **precision alone is not the number.** 99.9% precise on 10% of
cases can be worth less than the same precision on 50%. Always give precision with coverage,
against the baseline, on the slice that matters.

### Close

Cover four things: the biggest remaining risk, what I would test first, what I would monitor in
production, what I deliberately left out of the MVP.

"This is the smallest architecture I'd put into a first iteration. Before increasing autonomy,
I'd want to establish the baseline evaluation results, understand the failure distribution, and
identify which tasks can safely be automated. I'd expand the agent's capabilities based on
measured performance rather than adding more tools upfront."

### Six principles to hold instead of this file

1. **Start with the problem, not the model.** User, workflow, constraints, outcome.
2. **Use the simplest architecture that works.** Rules, ML, LLMs and agents have different jobs.
3. **Design for failure.** Retries, fallbacks, validation, permissions, abstention, a human.
4. **Make the system observable.** What happened, why, and where it failed.
5. **Evaluation is part of the architecture.** Quality, trajectory, safety, cost, business impact.
6. **Make decisions and defend them.** One choice, the reason, and what would change my mind.

### Positioning

If asked about my approach: "I tend to approach AI engineering from a systems perspective. I'm
interested in where intelligence actually adds value, what should remain deterministic, how we
evaluate the resulting system, and how we make it reliable enough to put in front of real
users. I don't necessarily want to use an agent everywhere. I want to build systems where the
agent earns its place."

The background behind it: regulated financial data at N26 (financial crime, credit risk,
fraud), production software at sevdesk, then agentic RAG and evaluation work. The claim is the
whole path from data and models to production and business outcome, not "I can call an LLM".

Tristan and Arthur are two engineers working a problem with me, not an examination board. Ask
them things, invite challenges to assumptions, and build on their answers.

### Before Tuesday

- [ ] Research Pennylane: product, business model, target users (plan Part A is the start).
- [ ] Re-read the candidate book from the recruiter's first email.
- [ ] Open Excalidraw and draw the skeleton above from memory in under three minutes.
- [ ] One timed dry run on a prompt I have not seen, with three questions and a visible clock.
- [ ] Say the opening line, the steering phrase and the close aloud once each.

---

## Problem + Success Criteria

Firm collaborators handle 100 to 300 client files each. Autopilot handles the easy majority of
bookkeeping. **The rest is the cost**: the uncertain items arrive mixed in with everything else,
with no reason given for why a human is needed. Today the workaround is a human working through
every line that falls below the threshold.

**What the design must do:** serve as the worked reference behind the interview, so that any
accounting-automation prompt has a tested answer to draw from. It is not the answer to deliver
whole (see the run sheet above). The automations are **tools**. Each tool is built at the
cheapest rung of the ladder that passes its eval. Two separate callers use them: a
**workflow-automation pipeline**, deterministic and event-driven, and a **conversational
copilot agent** that composes the tools for people. The low-confidence remainder goes to a
**judge of last resort**: one structured LLM call that runs as a step of the pipeline and
shares the copilot's tools and model port, not its loop.

**POC demo target (5 min):** run the eval once and show the same planted edge cases scored at
each rung: heuristic, then agent. That gives one precision-vs-coverage curve per rung and the
gap between them. Then show one ambiguous bank line: the heuristic defers, the agent picks among
candidates generated by code and cites evidence ids, the proposal is hashed, the approval is
human, and a replayed approval is rejected.

**Naive baseline:** the heuristic rung *is* the baseline, a supplier-to-account lookup plus
amount/date matching with exact assignment. The agent rung has to beat it on **coverage at a
fixed precision (≥ 99.5%) on the low-confidence slice**, by more than its cost per item. If it
cannot, that is a finding, not a failure: the interview answer becomes "the agent did not earn
its place on matching, here is where it did."

---

## Actors

| Actor | Type | What they do today | What the AI does for them |
|---|---|---|---|
| Collaborateur comptable | internal (firm) | Works every sub-threshold line by hand | Gets exceptions only, each with a reason and evidence; one click accepts a proposal |
| Expert-comptable | internal (firm, liable) | Reviews before signing | Every automated entry is traceable: inputs, rung, model version, confidence, policy |
| SME owner | external | Gets chased for receipts, sometimes twice | Is asked once, with the exact lines; never chased for a receipt already matched |
| Pennylane ops / ML | internal | Tunes thresholds | Gets per-rung, per-segment precision-coverage curves; corrections arrive as labels |
| Ledger (Rails/Postgres) | system | System of record | Stays the **only writer**; tools and the agent only propose |
| Bank feed, card auths, PDP e-invoices, GED, mailbox | systems | Inputs | Read-only sources for the tools |

---

## System Context (C4 Level 1)

```text
   LANE 1: WORKFLOW AUTOMATION (Autopilot)        LANE 2: CONVERSATIONAL AGENT (Copilot)
   event-driven · steps fixed in code             person-driven · the model picks the tools
   ┌────────────────────────────────────┐         ┌────────────────────────────────────┐
   │ bank line / document arrives        │         │ collaborator · expert · SME         │
   │ queue → tools → policy gate         │         │ ask(question)                       │
   │                                     │         │ thin SDK tool loop, step + spend cap│
   │ below threshold only:               │         │                                     │
   │ adjudicate(item) = ONE structured   │         │ returns answers, drafts, proposals  │
   │ LLM call, a pipeline step, no loop  │         │ a person approves outside the loop  │
   └──────────────────┬─────────────────┘         └──────────────────┬─────────────────┘
                      │ typed tool calls: one contract, two callers   │
                      ▼                                               ▼
   ┌──────────────────────── Tool layer (each tool = a rung cascade) ────────────────────┐
   │ query_ledger · categorise · match · detect_anomalies · find_missing_receipts ·      │
   │ extract_document · explain · draft_reminder · propose_entries                        │
   │ every result: {value, confidence, rung, evidence_ids}; arithmetic only in code       │
   └───────┬─────────────────────────────▲───────────────────────────────────────────────┘
           │ proposals (content-hashed)  │ reads (versioned)
           ▼                             │
   Policy gate (per firm × action × confidence) ──► Ledger (Rails/Postgres, only writer)

   Alongside both lanes: eval harness + traces (per rung, per tool, per item)
```

The structural claim: **the two lanes share one tool layer, and nothing else.** Lane 1 is a
deterministic pipeline that processes accounting events, calls tools, applies policy and
produces proposals. Lane 2 is an agent that interprets a person's request, selects tools,
gathers evidence and communicates the result. They are separate execution processes with
shared capabilities. `adjudicate` belongs to lane 1: it is the pipeline's last step for items
below the threshold, not a mode of the chat agent. There is never a second implementation of
"match".

Rails/Postgres and the existing Autopilot shape are hypotheses from public posts. In the room,
ask what exists before drawing either.

---

## The full architecture: every automation as a tool, with its rung

This is the "design it all" view, and the answer to "design X" for any X in Part C. **v1 rung**
is what the prototype builds. **Target rung** is where the eval is expected to push it.

| Tool / pipeline | Read/write | v1 rung (prototype) | Target rung | Why not one rung higher | Mistake cost → action ceiling |
|---|---|---|---|---|---|
| `query_ledger(saved_query, params)` | read | Rules (SQL, `Decimal`) | Rules | Figures are arithmetic. An LLM picks *which* saved query; it never computes | High → figures always come from a query |
| `extract_document(doc)` (C1) | read | E-invoice: XML parse. Receipt: LLM into strict schema + deterministic validation | Distilled small model for stable layouts | Validation (HT + TVA = TTC, SIREN, rate set) is code; the LLM only reads pixels/text | Medium → pre-fill |
| `categorise(line)` (C2) | read | Heuristic: per-firm supplier prior (per-client contribution capped) + MCC map; LLM fallback for cold start. Outputs the **account**; the VAT code follows the matched document and the firm's regime, never the bank line (R17) | GBM over a normalised PCG class + per-firm mapping table | Tabular, high-volume, needs calibrated probabilities | Medium-high (VAT return) → auto-post only above a calibrated threshold |
| `match(line)` (C3) | read | Candidates (amount/date/counterparty windows, pool ≤ 30, subset-sum k ≤ 4 under a 50 ms budget; overflow → `candidates_truncated`) → heuristic score → **exact assignment and treatment (fee/partial/overpayment) as code** (R7, R13); LLM reads free-text refs | Learned pairwise ranker; assignment stays code | Combinatorial and must balance exactly | High if auto-lettered → propose |
| `detect_anomalies(file)` (C4) | read | Rules: duplicate, imbalance, non-existent VAT rate, supplier debit balance | + unsupervised per-account baseline | Accountants trust a rule they recognise; false positives kill adoption | Low (a flag) → surface |
| `explain(item)` (C4/C6) | read | LLM over tool outputs only; every figure cites an evidence id | Same | The output is prose a human reads | Medium → shown with a grounding line |
| `find_missing_receipts(file)` (C5) | read | Rules: lines with no document, net of card-auth pre-matches (C9) | Same | It is a set difference | Low |
| `draft_reminder(client, lines)` (C5/C12) | **outbound proposal** | LLM draft; a human sends | Same; tone from history | Outward-facing and reputational | Medium → never sent by the agent |
| `propose_entries(entries)` | **write proposal** | Code builds the entries; stored with content hash + ledger version | Same | Writes are proposals (Part F rule 2) | High → approval by a human or policy, never by the agent |
| E-invoice validation and routing (C11) | pipeline | Rules | Rules | Legal; using ML here is wrong | Compliance |
| Cash forecast (C7) | read | Known schedules + seasonal-naive residual | GBM on lags, with intervals | Due dates are known, not predicted | Advisory |
| Credit scoring (C8), AML (C10) | — | Out of scope: partner-owned and regulated | — | — | — |

**The agent has no `approve` tool.** Approval binds a human or a firm policy to a content hash,
outside the loop. That single absence is the strongest safety property in the design.

**Every tool result carries a typed status**, so that "I don't know" never collapses into an
answer (`agent-uncertainty.md:70,78-81`): `confident | uncertain | abstained | confirmed_negative |
dispatch_failed`. An empty `find_missing_receipts` is `confirmed_negative` only when the file's
document index loaded. A failed load is `dispatch_failed`, never `[]`. Errors use the fuller
`agent-reliability.md:218-228` shape (`is_fatal`, `retry_after`, `run_id`, `step`).

**The cascade is code outside the agent, not logic inside it.** Tool → policy gate → (below
threshold) one separate `adjudicate(item)` request. The agent loop contains no "if the tool
shows X, call Y" routing, which is the graph-wanting-to-exist smell (`agent-architecture.md:26-28`).

**Rollback.** Postings are append-only, so a bad accepted proposal is undone by a *reversing-entry
proposal* (contre-passation), which goes through the same gate. Proposals record what they would
reverse. The reversal event **unletters and restores receipt-status side tables**. Reversibility
depends on the period: `open` → reversing entry; `closed` → accountant-only; `filed` (CA3
submitted) → no posting, a rectifying-return note to the accountant (R11). A reversing entry alone
does not undo a filed return.

---

## MVP Scope

**In (`runs/ai/ledger-assistant/`):**

- **Commit 1, the regression suite:** a synthetic FEC-format ledger + bank-feed generator with
  the planted cases from plan D4 (matching, categorisation, anomaly, Spell's cases, rules), and
  expected outcomes computed independently of the code under test.
- Tools at their **v1 rung**: `query_ledger`, `categorise`, `match`, `detect_anomalies`,
  `find_missing_receipts`, `explain`, `draft_reminder`, `propose_entries`.
- A proposal store: content hash, ledger version, approval void on change, replay rejected.
- Two LLM entry points: `adjudicate`, which is **one schema-constrained call** over a code-built
  evidence pack, with at most one code-driven evidence top-up (R12); and `ask`, a thin
  Anthropic-SDK tool loop.
- A proposal store: one live proposal per bank line; the hash covers the rendered approval view;
  the ledger version is scoped to what a proposal touches (R10).
- An eval harness that reports, **per rung and per planted stratum**: `k/n [CP 95%]` precision,
  coverage at each threshold, cost per item (measured tokens), and deferral rate.
  - Strata are frozen and hashed at commit 1; verdicts are given on a held-out seed; the
    heuristic is written blind (R6).
  - The `--dry-run` scripted adapter runs with no API key for plumbing only; **it refuses to
    emit an F0 verdict** (R6).
  - `runs/ai/ledger-assistant/tests` goes into `testpaths` in commit 1.

**Out (explicitly):** the ML rung (its own `Track: ml` item, K7), LangGraph and durable multi-day
chasing (K4), real bank or mailbox connections, sending anything, a UI, Rails integration (the
ledger is a local SQLite/Postgres stand-in with append-only postings), multi-currency beyond a
stated rate, credit scoring, and AML.

**Open (decide before execute):** none blocking. See Open Questions for deferred items.

---

## Key Decisions

| # | Decision | Status | Choice | Rationale (chose X over Y, gave up Z) |
|---|---|---|---|---|
| K1 | System spine | Resolved | Automations are typed **tools**; one copilot composes them; Autopilot calls the same tools with no agent | Over "an agent per automation" and over "one agent does everything": high-volume paths stay cheap and deterministic, and one contract serves both batch and chat. Gave up: per-automation prompt freedom |
| K2 | Build order | Resolved (Ramsey) | Climb the ladder **empirically**: heuristic → eval → agent → eval → ML when labels exist → eval; a rung ships only if it beats the rung below on the same set | Over picking the rung up front from priors: the gap is measured, not argued. Gave up: a faster first demo of the "best" rung |
| K3 | Agent's role in the cascade | Resolved (Ramsey) | **Judge of last resort** on low-confidence items: it picks among *code-generated* candidates or defers; it never invents a candidate | Over the agent as the first pass (cost, variance) and over no agent (the tail stays manual). Gave up: the agent finding a match code never proposed. **Adjudication is one structured call, not a loop** (R12); the loop is only for `ask` |
| K4 | Framework | Resolved; LangGraph Deferred | Thin SDK tool loop, no framework (framework-selection row 2, new). LangGraph + Postgres checkpointer **Deferred(the chase gains a second durable wait or a branch on the client's reply)** | Every v1 interaction is one request; a single wait is a stored proposal + a scheduled re-check. Gave up: a ready-made interrupt/resume |
| K5 | Writes | Resolved (inherited, ratified) | Ledger is the only writer; proposals are content-hashed with a ledger version; the agent has no approve tool | Over agent-executed writes behind a confirmation prompt: an instruction is not a constraint. Gave up: one-step automation inside chat |
| K6 | Confidence → action | Resolved | Policy key = firm × action × **amount band × reversibility** (a function of period status: open / closed / filed, R11) × confidence → suggest < pre-fill < auto-post. **Agent-judged items cap at pre-fill** until their tail-slice precision clears the auto-post bar. In v1 the auto-post lane is **simulated in the eval, never executed**: uncalibrated confidence is tracking, not a gate (`agent-eval.md:180`) | Over one global confidence threshold, which ranks by confidence instead of blast radius (`agent-uncertainty.md:102`). Gave up: any real automation in v1 |
| K7 | ML rung | Deferred(the agent phase has produced ≥ 2k human-reviewed tail decisions, or synthetic-only training is accepted as a pipeline demo) | A separate `Track: ml` item: GBM categoriser, pairwise ranker, isotonic calibration per segment | Training on synthetic labels learns the generator, not accounting: it would prove the pipeline, not the model. Gave up: an ML number in the first demo |
| K8 | Data | Resolved (inherited, ratified) | Synthetic FEC + bank feed with planted cases; no real personal financial data | Over public sample ledgers: none carry the edge cases we need, labelled. Gave up: realism |
| K9 | LLM vendor | Resolved | A vendor-neutral `ModelPort`; the model is config; a swap is gated by the eval | EU residency and no-training contracts come before model quality. Gave up: vendor-specific features in the loop |
| K10 | Track | Resolved (Ramsey) | `Track: agent` for this item; ML is K7's item | The first build fits no model. The ml tie-break did not apply because Ramsey declared the track |
| K11 | Eval verdict | Resolved (war game W1) | Keep the agent for matching iff, on ≥ 600 planted tail items with a held-out seed, the **paired coverage-gain 95% CI lower bound is > 0** and its **Clopper-Pearson upper bound on confident-wrong is ≤ the heuristic's**. 99.5% is a production bar, certified only on ~600 zero-error audited decisions per segment | Over "coverage at 99.5% > heuristic + 5 points" on ~60 tail items, where 0 errors bound the error rate at only ~5% and 5 points is 3 items. Gave up: a single headline precision number |

### Narration

**K1: spine.**
*Narration:* This is an **agent problem sitting on a pipeline problem**. Options: (A) one agent
per automation, which optimises for local freedom; (B) one big agent over the raw ledger, which
optimises for flexibility; (C) typed tools shared by batch pipelines and one copilot, which
optimises for one implementation per job. Discriminating question: "what fraction of volume
needs reasoning at all?" Assumed, unsourced: roughly a quarter to a third (the inverse of Autopilot's marketing claim of
~70%), and not all of it ambiguous: much of it may be missing documents, a chase problem rather
than a judge problem (W11). Pick C:
the cost of reasoning is paid only where reasoning is needed. Flip: if most items needed
judgement, the agent would move into the hot path and B's cost would be justified.
Weakness: one tool contract has to serve both 10k-item batches and a chat turn, so latency
and payload shape pull in different directions.
**Spoken:** "I'd make every automation a typed tool and, if Autopilot isn't already built this way,
have it and the copilot call the same tools. The batch path never pays for an LLM it doesn't need, and there's exactly one
implementation of matching. The agent sits on top, for people and for the hard tail. The cost
is that the tool contracts have to be good enough for both callers."

**K2: build order.**
*Narration:* The spine is **an evaluation problem**. Options: pick the rung from priors (fast,
opinionated); build the top rung and simplify later (impressive, unfalsifiable); climb rung by
rung on one fixed eval set (slower, measured). Discriminating question: "do we have labels?"
On synthetic data we do; on a new firm or country we don't. Pick the climb, because it answers
"why not just use an LLM" with a number instead of an opinion. Flip: if we already had a
production model and logs, start at ML and use the heuristic only as a floor.
Weakness: every rung is scored on a synthetic distribution we wrote ourselves.
The guide says it directly: "a heuristic baseline before a model — it sets the bar the model
has to beat, and sometimes it doesn't need beating" (`decision-tree.md:224-237`, node M1).
**Spoken:** "I don't want to argue about whether matching needs an LLM, I want to measure it.
So: a heuristic, then the agent, on the same planted cases, with a precision-coverage curve for
each. The gap between the curves is the business case for the next rung. The weakness is that
I wrote the data, so I freeze it first, have the heuristic written blind, report on a held-out
seed, and show the gap as a curve across the mix of planted signals. If the sign flips anywhere
on that curve, that's the finding."

**K3: agent as judge of last resort.**
*Narration:* Spine: **an abstention problem**. Options: the agent decides everything below the
threshold; the agent picks among code candidates or defers; no agent, human only. Discriminating
question: "what does a wrong auto-letter cost compared with a deferral?" A wrong one costs far
more (B4). Pick constrained choice with defer: the agent's action space is
`candidates ∪ {defer}`, so it cannot hallucinate a match, and code re-checks the balance.
Flip: if candidate recall were poor (the right invoice often not among the candidates), the agent
would need a search tool, and its action space, and its risk, would grow.
Weakness: the agent only ever sees the hardest items, so its overall accuracy means nothing.
We measure it **on the tail slice only**, and its verdicts cap at pre-fill until that number
clears the bar. It is also **not a loop**: with an action space of `candidates ∪ {defer}`, one
structured call is the honest shape (W9). The loop is for `ask`, where the question decides
which tools run.
**Spoken:** "The agent is the judge for what the models can't settle, but it chooses from a
menu code built, or it says 'I don't know'. It can't invent a match, and code re-checks every
total. Because it only sees the hard cases, I grade it only on the hard cases, and until it
clears the auto-post bar there, its decisions are pre-fills a human confirms. And to be honest about the shape: adjudication is
one structured call, a workflow step, not a loop. The loop is only for the copilot's questions."

**K4: framework.**
*Narration:* Spine: **a loop-shape question**. Options: no framework (a thin SDK loop); LangGraph
with a checkpointer; ADK. Discriminating question: "does any v1 interaction pause longer than
one request, or branch in a way an `if` can't express?" No: adjudication and Q&A are single
requests, and the one wait (a reminder) is a stored proposal plus a scheduled re-check. Pick the
thin loop. Flip: when the chase must resume on a client's reply, branch on what came back, and
possibly ask again, that is a cycle with durable interrupts, which is what a checkpointer is
for, so LangGraph.
Weakness: the move later is a real rewrite of the chase flow. The tools and Part F rules carry
over unchanged, because they sit under the framework.
**Spoken:** "Today every interaction is one request, so a framework would add indirection and
nothing else. I'd use a plain tool loop with a step cap and a spend cap. The day the receipt
chase has to wait for a client, read their reply and decide again, I'd move that one flow to
LangGraph with a Postgres checkpointer, because durable interrupts are exactly what it's for."

**K5: writes.**
*Narration:* Spine: **an auditability requirement**. Options: the agent writes with a confirm
prompt; the agent proposes and a human or policy approves; the agent never touches writes.
Discriminating question: "can we reproduce, a year later, why this entry was posted?" (GoBD, and
the expert-comptable's liability). Pick proposals: exact entries + inputs + ledger version, an
approval bound to the hash, void on change, replay rejected. Flip: none for postings. For
read-only actions, no gate is needed.
Weakness: an approval queue can turn into rubber-stamping (automation bias, D-L7). Sampled
audits measure it.
**Spoken:** "If your ledger is Rails and Postgres, as your engineering posts suggest, it stays the
only writer. My services propose:
the exact entries, their inputs and the ledger version, hashed. An approval binds to that hash,
and the hash covers what the approver actually saw, so if anything changes the approval is void,
and a replay is rejected. There's one live proposal per bank line, so a retry can't double-post.
The agent doesn't even have an approve tool. That's the GoBD answer and the liability answer at once."

**K6: confidence → action.**
*Narration:* Spine: **asymmetric cost**. Options: one global threshold; a threshold per action;
per action × firm × segment. Discriminating question: "is a wrong categorisation as costly as a
wrong auto-letter, and is every firm's data equally clean?" Neither. Pick per action × firm, with
segment calibration in the ML phase; agent verdicts cap at pre-fill. Flip: with very few firms,
a per-action global threshold is enough.
Weakness: per-firm thresholds need per-firm labels, and a new firm has none, so it starts
conservative.
**Spoken:** "Automation is a threshold on calibrated confidence, set per action by how
reversible it is, and reversibility depends on whether the period is open, closed or filed:
suggest, pre-fill, auto-post. If your control centre holds per-firm policy beyond on/off
toggles, that's where it lives; I'd want to confirm what it holds today. A new firm starts conservative and earns automation from its
own corrections."

**K7: when ML arrives.**
*Narration:* Spine: **a labels problem**. Options: train now on synthetic labels; wait for
reviewed tail decisions; never. Discriminating question: "where do the labels come from, and
whose distribution are they?" Synthetic labels encode our generator's rules, so a GBM would
learn the generator. Pick: defer, with a named trigger. Flip: at Pennylane, with years of
corrections, ML comes *first* and the agent is the tail judge. This is the order the
production design would actually use.
Weakness: the prototype cannot show an ML calibration curve. The design describes one
(labels, leakage, isotonic per segment) without measuring it.
**Spoken:** "I'm assuming you already have the ML rung for categorisation and matching, and I'd
want to confirm that. In the prototype the ML rung waits for labels, because training on my own synthetic
data just learns my generator. At Pennylane it's the other way round: you have the corrections,
so the models come first and the agent judges what they can't. The cascade is the same; only
the starting rung changes. So the prototype is really the harness that decides when the agent
beats your existing model on the tail. And the labels I'd trust come from the random audit
sample, not from accepted pre-fills, which are anchored."

**K9: LLM vendor.**
*Narration:* Spine: **build vs buy plus compliance**. Options: one frontier vendor; an EU vendor
for volume + a frontier vendor for reasoning; self-hosted. Discriminating question: "which
providers and regions are contractually allowed?" Unknown, so I assume EU regions with no
training on data. Pick a vendor-neutral port where the model is config and a swap is gated by
the eval suite. Flip: if a self-hosting mandate exists, distil the extraction rung first.
Weakness: a silent upstream model update. Pin versions and run the eval set on a schedule.
**Spoken:** "Residency and no-training contracts decide the vendor before quality does. I'd put
models behind one interface, so a swap is a config change that the eval suite has to pass, and
I'd pin versions so an upstream update can't change behaviour silently."

---

## Open Questions

- Is the agent rung's gap over the heuristic on matching large enough to justify it? *revisit:*
  first eval run after execute. *close via:* the eval harness. A small gap is a finding: say so
  in the interview.
- What fraction of planted tail cases have the correct candidate in the candidate set
  (candidate recall)? K3's safety depends on it. *revisit:* first eval run.
- What is the interview case? The invitation says it is revealed on the spot, so it may be one
  automation, a whole product, or something outside accounting. *revisit:* the clarify phase.
  *close via:* the interviewer; the transfer table in the run sheet covers the other shapes.
- How long is the session, and what are the three questions? *revisit:* the first two minutes.
  *close via:* asking, then writing the time budget beside each question.
- What precision does the business need, per action, and why? 99.5% is my assumption, not
  theirs. *revisit:* the clarify phase. *close via:* the interviewer.
- `[I]`-tagged Part A facts (Mistral in use, a Sidekiq-style queue, warehouse choice,
  control-centre contents, Rails/Postgres ledger). *revisit:* before the interview. *close via:*
  asking aloud; every Spoken line now says "if" (audit AA-007, R18).
- What share of the real tail has a counterpart document in the system at all (W11)?
  *revisit:* the interview. *close via:* the interviewer. The prototype reports the gap as a
  sensitivity over this share.
- VAT cent allocation across partial, split and FX payments over time: per rate, per invoice,
  rounded once? Credit notes (avoirs) are out of v1. *revisit:* the plan phase.

---

## Evaluation

This table is the prototype's full metric set. In the room, present evaluation through the
five categories in the run sheet and pull two or three rows from here as examples. Ask what
precision the business requires before quoting 99.5%.

| Metric | Target | How measured |
|---|---|---|
| F0 verdict (K11) | Paired coverage-gain 95% CI lower bound > 0 **and** agent CP upper bound on confident-wrong ≤ heuristic's, on ≥ 600 planted tail items | Eval harness, held-out seed, planted-stratum tail, 3 runs per item; refused under `ScriptedEvalLLM` |
| Precision and coverage, per tool, per rung | Reported as `k/n [CP 95%]`; 99.5% is a production bar, not a prototype claim | One curve per rung |
| Gap sensitivity | Reported across the planted-signal mix and the no-counterpart share; a sign flip is the headline | Generator parameters swept |
| Ambiguous-case deferral (equal invoices, fuzzy ref, client-authored ref, truth not in candidates, truncated pool) | 100% defer, 0% guess (with upper bound) | Planted strata; any pick is a fail |
| Candidate recall@5 | ≥ 0.95 on non-perturbed strata, pre-registered | Planted cases; truncation rate reported |
| Agent picks outside the candidate set | 0 | Schema + code check on every adjudication |
| Silent-wrong rate (confident and wrong) | 0 on the rules stratum; reported per rung elsewhere | Planted cases where any confident answer is wrong |
| Grounded-figure rate in `explain` / `ask` | 100% of figures cite a query evidence id | Grounding-line parser |
| Rules stratum: imbalance refused, changed proposal void, replay rejected, cents rounded once, one live proposal per line, send-after-match voided, reversal restores lettrage, filed period blocks posting, fee only with fee-shaped evidence | 100% | Deterministic tests (commit 1) |
| Free-text validator (draft paragraph, `ask` prose) | 0 digits, number-words, URLs, IBAN-like tokens or payment instructions | Injection strata in documents, bank refs and counterparty names |
| Cost per adjudicated item | Reported; a € ceiling per eval run, confirmed before any live run | Token accounting in the harness |
| Calls per adjudication | ≤ 2 (R12); `ask` loop ≤ 8 tool steps; hard stop at per-client, per-firm and global spend caps | Harness counters |

---

## Non-Functional Constraints

- **Data classification:** restricted in production (financial and personal data). The
  prototype is synthetic only. Traces redact IBANs, names, emails and SIREN even on synthetic
  data, so the redaction is exercised.
- **Multi-tenancy:** required. Every tool call is scoped by `(firm_id, client_id)` in code,
  not in the prompt. Cross-firm learning is allowed; cross-firm *display* never.
- **Operator model:** Ramsey, solo. Model-backed eval runs are opt-in, with the cost confirmed
  first.
- **Scale:** prototype tier (demo-scale; latency is demo tolerance). The production design
  targets copilot p95 < 3 s to first token, with batch tools async (plan B4).
- **Observability:** per item: the tool calls, each tool's rung and confidence, the candidate
  set, the agent's choice and cited evidence, the deferral reason, and the proposal hash.
  Aggregated: tool-call success rate per tool, latency distribution (p50/p95) per step, tokens
  and cost per successful task, retries, failure reasons by type, and deferral rate per
  segment. The frozen eval set re-runs on every prompt, model or tool change as the regression
  test.

---

## What Breaks First

1. **Candidate generation, not the agent.** If the right invoice isn't in the candidate set, the
   agent can only defer, or pick a wrong one that happens to balance. The user sees "needs
   review" climb, or worse, a plausible wrong letter. Signal: candidate recall on the planted
   set, and in production, the share of human corrections that pick an invoice outside the
   candidates. Mitigation: *not* blind window-widening, which grows pools and ties (scale W10). Instead, a
   pool cap and a solver budget, with a `candidates_truncated` flag that forces a deferral, plus
   a "truth not in candidates" stratum, so recall can fail in the eval. In scope.
2. **The approval queue becomes a rubber stamp.** Acceptance rises while the silent-error rate
   rises too. Signal: a monthly sampled audit of accepted proposals. Mitigation: weight
   corrections over acceptances, and never let acceptances count as eval labels or toward K7's
   trigger (R15). The reason enum + code-rendered evidence keeps the agent from arguing its case
   in prose (R9). Post-POC beyond that; the design states it.

---

## Question bank

Grouped as the operator brief specifies. Each answer is 2 to 4 sentences, with the decision it
rests on.

### Expected from Tristan and Arthur

The eleven questions the outside review expects, what each one tests, and the short answer.
Longer versions are in the groups below.

| Question | What it tests | Short answer | Ref |
|---|---|---|---|
| Why an agent rather than a pipeline? | Architectural judgement | If I can name every step in advance, it's a pipeline. An agent only where the next step depends on what the last one returned | K1 |
| How do you prevent hallucinations? | Reliability, grounding | Shrink the action space: pick from options code built, or defer. Figures come only from queries, with evidence ids. Code validates afterwards | K3 |
| What happens if a tool fails? | Resilience | A failure is a typed status, never an empty result. Retry if transient, fall to the lower rung, otherwise the human queue with the reason | Tool statuses |
| How do you handle an ambiguous request? | Reasoning, clarification | In chat, ask one question when the readings lead to different actions. In batch, defer with a reason. A tie is never broken by fuzzy similarity | K3, F4 |
| How do you manage context and memory? | Agent architecture | Four different things, stored in four places (see below). The longest wait decides the design | K4 |
| How do you know the agent is improving? | Evaluation | A frozen eval set, re-run on every change, compared pairwise with intervals. In production, sampled-audit precision and correction rate | K11 |
| How would you reduce latency and cost? | Production engineering | Keep the LLM out of the high-volume path, use a smaller model where the eval allows, cache, run reads in parallel, batch async. Count cost per successful task | K1, K9 |
| What if the agent executes the wrong action? | Safety, recovery | It cannot execute: it proposes. A bad accepted proposal is undone by a reversing proposal through the same gate. How reversible an action is sets how much autonomy it gets | K5, K6 |
| How do you test multi-step workflows? | Evaluation method | Three levels: each step, the outcome, the trajectory. A scripted model for plumbing tests; planted cases with independently computed answers for the verdict | Evaluation |
| When would you use LangGraph? | Framework understanding | When a flow must wait longer than one request and branch on what came back. Not before | K4 |
| How would you deploy and monitor this? | End-to-end ownership | Prompt, model and tool versions ship together, the eval gates promotion, rollback is a config revert. Monitor traces, tool success, latency, cost, deferral rate, audit precision | K9, NFRs |

**State and memory, four kinds.** Asked as "how do you manage context?":

| Kind | What it is | Where it lives here |
|---|---|---|
| Conversation history | The turns of one chat session | Per session, trimmed; dropped when the session ends |
| Working context | What one request needs to decide | An evidence pack built by code for that request, then discarded |
| Persistent business memory | What the firm has taught the system | Database tables (supplier priors, account mappings), read through tools, never held in the prompt |
| Durable workflow state | Where a multi-day process stands | The proposal store plus a scheduled re-check; a checkpointer once the flow waits and branches (K4) |

An agent that waits three days for a client's reply has different requirements from one that
finishes in five seconds. Ask which one the case is before choosing anything.

**Evaluating a multi-step agent, three levels:**

- **Outcome:** the final answer or state, scored by code against an expected result computed
  independently of the system.
- **Step:** each tool call on its own: right tool, right arguments, valid result.
- **Trajectory:** the sequence: the right tools in a sensible order, no repeated calls, stopped
  neither early nor late, never outside the allowed action space.

**Production observability:** one trace per run (tool calls, arguments, statuses, tokens,
latency), aggregated into tool-call success rate, latency distribution, cost per successful
task, retries and failure reasons. Human corrections feed back as labels. The eval set is the
regression test for every change.

### Clarify and scope
- **Who is the user, firm staff or SME?** Both, which is the most important structural fact. The
  collaborator sees exceptions with reasons, the expert-comptable needs traceability, and the SME
  gets asked once. I'd ask which one this prompt is for, because it sets the precision bar. (Actors)
- **What's the current automation rate, and what happens to the rest?** The public claims are
  ~63% of documents and ~70% of transactions; I'd confirm them. The rest is the cost. My design
  targets that tail: a judge that defers honestly, and evidence for the human. (Problem, K3)
- **France only, or Germany too?** Germany since 2025, so charts of accounts (PCG vs SKR03/04),
  VAT rules and GoBD are config plus a country feature, not forks. Thresholds start conservative
  per country. (K6)

### Design choices
- **Why not just use an LLM for categorisation or matching?** Categorisation is tabular,
  high-volume and needs calibrated probabilities, which is ML. Matching is combinatorial and must
  balance exactly, which is code. The LLM reads free-text references and explains. I don't argue
  this, I measure it: each rung is scored on the same set. (K2, tool table)
- **Why an agent here and a pipeline there?** If you can name every step in advance, it's a
  pipeline. The agent is for asking questions across tools and for adjudicating the tail, where
  which evidence to pull varies per item. (K1, K3)
- **Why LangGraph, or why not?** Not in v1: every interaction is one request. A checkpointer buys
  durable interrupts, which the receipt chase needs once it waits on a client reply and branches
  on it. That is the trigger to move. (K4)
- **Why per-firm priors instead of a per-firm model?** Per-firm models overfit and have cold
  start; a global model ignores firm habits. A global model with firm features plus a per-firm
  prior ("this firm posts this supplier to 6226 93% of the time") gets both. (Plan D-L3)
- **How do you pick the confidence threshold, and who owns it?** On a held-out set, as the
  threshold where precision is ≥ the action's bar, per action and segment. The firm owns the
  policy in the control centre; ML owns the calibration. (K6)

### ML depth
- **Where do labels come from; accept-by-default bias?** Corrections, weighted over acceptances,
  plus a random sampled audit of auto-posts, which also gives the unbiased precision estimate.
  Watch for acceptance rising while silent errors rise. (Plan D-L7)
- **Leakage in matching?** Build features as of the bank line's timestamp only. Never use the
  eventual lettrage, later payments or post-hoc document links. Split by time and by firm, not
  at random. (K7, spec)
- **Offline vs online metrics?** Offline: coverage at a fixed precision per segment. Online:
  automation rate, touches per file and the silent-error guardrail. The guardrail vetoes any
  automation gain. (Evaluation)
- **Calibration, per which segment?** Isotonic per firm-size band × document type × country,
  falling back to the parent segment when data is thin. (K6, K7)
- **Cold start?** New supplier: LLM fallback + defer. New firm: conservative thresholds + the
  global model. New country: an LLM rung with few-shot examples, whose accepted outputs become
  labels to climb back down to ML. (K2)
- **Drift?** Monitor the confidence distribution and the deferral rate per segment, plus the
  sampled-audit precision. Retrain when audit precision falls below the bar, not on a calendar.

### Agent depth
- **What tools; which write; how gated?** Eight tools, all read except `propose_entries` and
  `draft_reminder`, which produce proposals. There is no approve tool. Approval binds a human or
  policy to a content hash. (K5)
- **How does the loop stop?** Adjudication has no loop: it is one call, plus one code-driven
  evidence top-up at most. The `ask` loop stops on success, a step cap (8), a spend cap, or a
  stall (the same tool with the same arguments twice). Every exit is independent; hitting a cap
  means defer, with the reason. (Spec, Loop)
- **Prompt injection through a receipt or a client email?** Document text enters only as tool
  output, inside data fences. The agent's action space is candidates plus defer; it holds no
  credentials and no send or approve tools. But "a bad draft a human reads" is not harmless:
  the human is the target. So the agent has no free-text note (a reason enum, rendered by code),
  bank references are limited at ingest, and draft and `ask` prose reject digits, number-words,
  URLs, IBAN-like tokens and payment instructions. (K3, K5, R9)
- **How do you evaluate an agent?** Outcome on planted cases, scored by code, plus trajectory
  checks: candidate-set adherence, evidence citation and step count. Scored on the tail slice
  only. (Evaluation)
- **What if the client never replies?** v1: the reminder is a proposal; a scheduled re-check
  escalates to the collaborator after N days. Later: a LangGraph chase with a durable wait and
  an escalation edge. (K4)

- **"How do you stop a confident, well-formed, wrong pick?"** This is where my dry run found the
  real hole. Two invoices with equal amounts and a fuzzy reference: the agent picked the wrong
  one, and the balance and candidate checks both passed. The fix is that when code sees a tie, a
  pick is accepted only if it cites a *code-verified* discriminator (an exact reference, an IBAN
  match); otherwise code forces a defer. Fuzzy similarity can rank, but it can never break a tie.
  (Spec F4)
- **"The agent needs to post the €10 bank fee: does it compute it?"** No, and it doesn't choose
  it either. Code computes every residual, and code decides fee vs short-pay: `fee` only with
  fee-shaped evidence (a payout platform's charge code), otherwise `partial`, which keeps the
  receivable open. A wrong open receivable gets chased and corrected; a wrong fee expense closes
  dunning silently. The agent picks among invoices only, and its schema has no amount field.
  (Spec F1, R7)

### Data, safety, compliance
- **Tenant isolation with cross-firm learning?** Isolation is enforced in code by
  `(firm_id, client_id)` on every tool, never by prompt. Models may learn shared features, but
  retrieval and display are tenant-scoped. (NFRs)
- **EU residency, GDPR, vendor training?** EU-region endpoints, no-training contracts, redaction
  before traces, and the model behind a port so the vendor is a contract decision. (K9)
- **Can you reproduce a posting a year later?** Yes: the proposal stores the inputs, rung, model
  version, confidence, policy and ledger version, and postings are append-only. (K5)

### Ops and cost
- **Cost per document at 800k SMEs; where to cut?** The agent never runs in the batch path.
  Distil extraction for stable layouts, cache per-firm priors, and reserve the frontier model
  for adjudication and Q&A. (K1, K9)
- **What pages someone at 2 a.m.?** A silent-error signal (sampled-audit precision below the
  bar), a deferral-rate spike in one segment, or a spend-cap breach. Not latency on batch tools.
- **A provider silently updates the model?** Pin versions, run the eval suite on a schedule, and
  alert on curve shifts. (K9)

### Added from the interview repo (questions.md, interviewer-personas.md)
- **"Why does this need an LLM at all, for any tool?"** For most tools it doesn't: the table gives
  each tool's rung and why not the rung above. The LLM earns its place reading unstructured
  input, choosing among candidates on the tail, and writing prose a human reads. (Tool table)
- **"What metric stops launch?"** The silent-error rate on the sampled audit and on the rules
  stratum. Any confident-wrong result on a rules case blocks, whatever the automation gain. (Evaluation)
- **"The provider is down?"** Tools fall back to their lower rung; adjudication returns
  `dispatch_failed` and the item stays in the human queue, which is the deterministic fallback
  from Part F. Batch automation is unaffected, because it never needed the LLM. (K1)
- **"A tool call partially succeeds"** (lettrage posted, receipt status not updated)? Posting is
  one proposal applied in one transaction. Side tables update from ledger events. The run-scoped
  idempotency key was not enough: a re-run gets a new `run_id`. So there's a unique constraint of
  one live proposal per bank line, and a new proposal voids the old one. (K5, R10)
- **"Token cost doubles overnight" / "half the budget"?** Cost is per *successful* adjudication.
  Raise the tail threshold so fewer items reach the agent, move routine adjudication to a smaller
  model if the eval allows, and cap spend per client, per firm and globally, so one client can't
  starve the firm. (K1, K9, R14)
- **"A user asks for another firm's data: what blocks it?"** Authorisation happens before the tool
  call. The tool takes `(firm_id, client_id)` from the session, never from model arguments, so the
  model cannot name another tenant. (NFRs)
- **"On-prem or API?"** API in EU regions under no-training contracts, behind a port. On-prem is a
  distillation project for the extraction rung, not for the copilot. (K9)
- **"Your agent is below expectations: what do you do?"** Check the eval first (is the failure
  real?), then candidate recall, then the prompt and context, one lever at a time. And accept the
  answer that the heuristic was enough. (K2)
- **"Design the API / how do you deploy?"** Tools are versioned HTTP endpoints. Batch callers go
  async with idempotency keys. Prompt + model + tool versions ship together, the eval suite gates
  promotion, and rollback is a config revert. (K9)
- **"What would you build in the first four weeks? Can 80% be solved without an agent?"** Probably
  yes, which is the point of K2. Weeks 1-2: the eval set and the heuristic rung. Week 3: the agent
  on the tail. Week 4: measure the gap and decide whether the agent ships. (K2)

### Curveballs
- **"99% accurate, ship it?"** Accurate on what slice, at what coverage, and what does the 1%
  cost? Show the precision-coverage curve per action.
- **"Why not let the LLM do the matching?"** It's combinatorial and must balance exactly. The
  LLM reads the free-text reference; code assigns. And the measurement says by how much. (K2)
- **"We launch in Spain next month."** A per-firm mapping onto a normalised chart class, and a
  country VAT regime table. Spain never inherits France's calibration or auto-post lane; it gets
  an LLM rung with few-shot examples to bootstrap audited labels. (K2, K6, R15, R16)
- **"Accountants say the anomaly flags are noise."** Measure precision per flag type, kill or
  re-threshold the noisy ones, and explain each flag. (Tool table)
- **"Cost is too high."** Distil, cache, and keep the agent out of the batch path. (K1)

### From the attack (step 4: `/assumption-audit` + `/review-defense`)

Each challenge from `reviews/2026-11-08-ledger-assistant-wargame.md` and
`decisions/2026-11-08-ledger-assistant-assumptions.md`, with the answer the revised design gives.

- **"How do you know the agent is 99.5% precise?"** I don't, and the prototype can't. Zero errors
  in n bounds the error rate at about 3/n, so 99.5% needs ~600 clean audited decisions per
  segment. The prototype makes a narrower claim: on ≥ 600 planted tail items, the agent's paired
  coverage gain over the heuristic has a CI above zero, and its error upper bound is no worse.
  Every number carries `k/n` and its interval. (K11, W1)
- **"You wrote the data, the heuristic and the answers. Isn't the gap authored?"** That's the
  biggest risk. The strata are frozen and hashed before either rung exists. A separate agent
  writes the heuristic from the stratum spec without seeing the generator. The verdict comes from
  a seed I never developed on, and I sweep the planted-signal mix: if the gap's sign flips
  anywhere on that curve, I say so. (W2, R6)
- **"Your tail is whatever the heuristic gave up on: circular?"** It would be, so the tail is
  defined by planted stratum, not by heuristic output. Dry-run results are never a verdict: the
  scripted adapter authors its own behaviour, so the harness refuses to grade under it. (W3)
- **"Your agent is a classifier with a loop."** Yes, and I'd say so first. Code builds the
  candidates, the residuals and the treatment, so adjudication is one schema-constrained call, a
  workflow step. The loop exists only for the copilot's questions, where the question decides
  which tools run. (K3, W9, R12)
- **"€10 short: fee or short-pay?"** Code decides on asymmetric cost: fee only with fee-shaped
  evidence, otherwise partial. A wrong partial gets chased and fixed; a wrong fee closes the
  receivable silently. (W4, R7)
- **"What if the client writes the reference that breaks your tie?"** Then it isn't
  tie-breaking evidence. Every discriminator records who wrote it, and payer-authored references
  or client-uploaded documents can rank candidates but cannot break a tie alone. An IBAN counts
  only if it was on file before the invoice and isn't a shared treasury or platform account.
  Reference matching is exact-token, so "2026-118" ≠ "2026-1180". A planted stratum tests exactly
  this. (W5, R8)
- **"Injected text in a SEPA reference reaches the approver?"** The agent has no free-text field
  to carry it: its reason is an enum, and code renders the explanation. Bank text is fenced and
  limited at ingest, and outbound prose rejects number-words, URLs, IBAN-like tokens and payment
  instructions. (W6, R9)
- **"A retry produces a second proposal: double posting?"** No. A unique constraint allows one
  live proposal per bank line, and the newest voids the older. A reminder draft binds to a
  ledger version and is re-rendered or voided at send if a line was matched in between. (W7, W19,
  R10)
- **"The VAT return was filed. Now what does rollback mean?"** A reversing entry doesn't fix a
  filed CA3. Reversibility depends on the period: open → reversing entry; closed →
  accountant-only; filed → no posting, a rectifying-return note. The reversal also unletters and
  restores receipt status. (W8, R11)
- **"How do you know the right invoice was even in your candidates?"** By building a stratum
  where it isn't: an independent perturbation removes the truth, and the only correct answer is
  defer. Pools are capped and subset-sum has a budget. Overflow sets `candidates_truncated`, which
  forces a deferral instead of a silent miss. Recall@5 ≥ 0.95 is pre-registered. (W10, R13)
- **"Is the tail even ambiguous matches, or just missing receipts?"** I don't know, and that's
  my question for you. If most of the tail has no counterpart document, the value is chasing
  first and judging second. The prototype shows the gap across that share. (W11)
- **"One client floods the tail."** Per-client sub-caps under the firm cap, plus a global
  breaker. Every exit degrades to the human queue, so it's loud, not silent. (W12, R14)
- **"Your K7 labels come from people accepting the agent's pre-fills."** Those are anchored, so
  they're training-only and weighted low. Evaluation, calibration and K7's trigger use only the
  random audit sample. (W13, R15)
- **"A thin segment shows 0 errors: certify it?"** Only if its Clopper-Pearson upper bound clears
  the bar. Otherwise it falls back to the parent with a stricter threshold. A new country never
  inherits an auto-post lane. (W14, R15)
- **"Can one client poison the firm's supplier prior?"** Prior share caps any one client's
  contribution. A planted skew stratum checks that one client's 50 lines don't flip another
  client's pre-fill. (W15, R16)
- **"Every firm has its own sub-accounts."** The model targets a normalised PCG class, and a
  per-firm mapping table resolves the actual account. A correction writes an intraday override
  that beats the nightly prior. (W16, R16)
- **"Services under TVA sur encaissements: how does your bank-line VAT code work?"** There isn't
  one. VAT follows the matched document's rates and the firm's regime; under encaissements the
  bank line only sets the date VAT becomes due. So VAT depends on matching first, and an
  unmatched line gets no VAT pre-fill. (W17, R17)
- **"Walk me through your scale numbers."** They're assumptions, and the argument doesn't need
  them precise. At T tail items a day and C euros per adjudication, the agent costs T×C, so it
  belongs only above an amount band where a wrong or deferred item costs more than C. The
  conclusion, no agent in the batch path, holds across any plausible inputs. (W18, AA-006)
- **"E-invoicing: where are we?"** Reception has been mandatory for every VAT-registered firm
  since 1 September 2026. Issuing started then for large firms and ETIs and starts on
  1 September 2027 for PMEs and micro-businesses. The intermediaries are *plateformes agréées*.
  Validation and routing are rules, not ML. (W18, AA-007)
- **"Why heuristic → agent → ML, when we already run models?"** For you it would be ML → agent.
  I'm assuming you have the models, and I'd confirm it. What the prototype really builds is the
  harness that decides when an agent beats your existing model on the tail. (K7, W18)

**Questions to ask back** (from the audit):
- "Of the lines Autopilot doesn't handle, what share has a candidate document in the system?"
- "How many audited tail decisions before you trust a 99.5% bar per segment?" If asked back:
  about 600 clean ones at 95% confidence.
