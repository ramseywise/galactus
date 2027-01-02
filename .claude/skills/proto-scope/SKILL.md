---
name: proto-scope
description: "Design interview for a new AI project → DESIGN.md (problem, actors, MVP scope, decisions). `discovery` depth runs a plain-language pain-point chat → Project Profile. DSSG-aware. Triggers: '/proto-scope', 'scope this', 'scope a project', 'what should we build', 'I have an idea', 'new project idea', 'I have a pain point'."
stage: Scope
family: proto
---

# /proto-scope

The FRAME band's scoping skill. Answers **what to build**, before `/proto-design` answers
what shape the system takes and `/proto-research` starts the build band.

## Routing

Parse `$ARGUMENTS`:

- First word `discovery` → **Discovery mode**: the upstream conversation, for someone
  arriving with a pain point rather than a design. Emits a Project Profile — lighter than
  `DESIGN.md`. Use when actors, boundaries, and technical approach are all still unnamed.
- Otherwise → **Design mode**: the full system-design interview below. Emits `DESIGN.md`.

Discovery answers *what's worth building?*; design answers *what exactly is it?* A session
that starts in discovery continues into design once the profile exists — same skill, run
twice, second time without the keyword.

## Usage

```
/proto-scope [discovery] [--output path/to/DESIGN.md]
```

| Arg        | Default                                                             | Description                        |
| ---------- | ------------------------------------------------------------------- | ---------------------------------- |
| `--output` | `.claude/docs/DESIGN.md` (pre-scaffold) or `DESIGN.md` (in-project); `.claude/docs/PROJECT-PROFILE.md` in discovery mode | Where to write the artifact |

---

## Interview conventions

**"I don't know" is a first-class answer.** Any question below can be answered
_unknown_ — park it, don't force a guess:

- Record it in DESIGN.md's Open Questions with a concrete revisit trigger
  ("resolve before sprint 1", "revisit when the first external consumer appears").
- If it's a Key Decision, mark it `Deferred(<trigger>)` with the current default
  choice recorded. A Deferred with a real trigger blocks nothing — not genesis,
  not the G1 gate; a Deferred without one counts as Open (a blocker).
- Offer the research handoff: `/research` (one deep question) or
  `/parallel-research` (breadth-first) to close it, then re-run this skill.

**Re-running is cheap and expected.** This skill is idempotent over DESIGN.md — a
later run reads the existing file, ratifies what's resolved, and interviews only
the gaps. Never start a fresh DESIGN.md when one exists.

## Steps

### Step 0 — Discover what's already decided

**Scan for planning docs before asking anything** — not just DESIGN.md. Check the
workspace for `roadmap.md`, `.claude/docs/milestones/*.md`, `.claude/docs/plans/*.md`,
and any sequencing/exec-summary docs. Milestone files frequently contain the literal
scaffold parameters (a real dry-run found `vector_backend=postgres` and
`primary_chat_agent=lg_agent` written verbatim in a milestone's "done when"). Treat
these as pre-answered sources with the same authority as an existing DESIGN.md.

**Ratify inherited decisions — don't silently adopt them.** For every decision a doc
pre-answers, surface it as a one-line checkpoint: _"your roadmap resolved X on
\<date\> — confirm, or reopen?"_ Skipping the re-interview is right; skipping the
user's consent is not. A user who never said "yes, LangGraph" out loud will not feel
ownership of the scaffold that assumes it — this exact failure was observed in a live
session.

### Step 0.5 — DSSG detection

Before starting the interview, check if the project is a known DSSG platform project.
Signals: the user mentions "DSSG", "nonprofit-success-ai", "project-mgmt-ai", "dssg/",
"customer portal", "hackathon coordination", or the engagement lifecycle stages.

If DSSG platform is detected:

- Skip generic auth/data questions — Supabase Postgres is already the declared stack
- Load the shared context block below (§DSSG context) before starting the interview
- Ask only what's specific to THIS project's slice (stage ownership, actor, AI scope, MVP)
- Acknowledge what's already decided rather than re-deciding it

### Step 0.6 — Consume Project Profile (from discovery mode)

When running Step 0.6 (consume a Project Profile): read reference/step-0-6-project-profile.md first.

### Step 1 — Tier 1: Problem and actors

**If the project is agent-shaped, open with the three-axes disambiguation** — users
reliably collapse these into one anxiety ("should this be a Vercel agent, LangGraph,
or Supabase/Firebase?" — verbatim from a live session). State it plainly before any
technical question, and never bundle a governance gate (budget/approval pending) with
a technical choice in the same question:

| Axis                | The question                    | Typical answers                                               |
| ------------------- | ------------------------------- | ------------------------------------------------------------- |
| Agent framework     | How the AI code is written      | LangGraph / ADK (Python), Vercel AI SDK (TS)                  |
| Database / identity | Where data lives, who users are | Supabase / Postgres / Firebase                                |
| Deployment          | Where it runs                   | Vercel (TS frontends), Railway/cloud (Python services), local |

These are independent decisions — say so explicitly.

Have a real conversation (not a rigid checklist read aloud). Cover:

1. **What problem are you solving?**
   - What does someone do today without this system?
   - What does success look like — what would a demo show someone in 5 minutes?

2. **Who are the actors?**
   - Who uses this directly (humans)?
   - What other systems does it interact with?
   - Is there a distinction between internal users (staff/volunteers) and external users (clients)?

3. **What does the AI specifically do?**
   - Is this retrieval (find and surface relevant info), generation (draft/summarize), automation
     (take actions on behalf of a user), or orchestration (coordinate multiple steps)?
   - What does the actor do TODAY for this task, that the AI would do instead or augment?

Skip a question if the answer is obvious from context already given. This is a conversation,
not a form. If they've already said "it's a client portal for nonprofits to track their
engagement status," you know the actor without asking.

### Step 2 — Tier 2: System boundaries

4. **What existing systems does this connect to?**
   - Auth (existing identity provider, or building new?)
   - Data sources (existing DB, documents, APIs)
   - Destinations (where does AI output go — DB write, email, Slack, another system?)
   - If the Actors table (Step 1) has an **external, non-DSSG-staff** row and this project needs its own
     backend (not just retrieval) — name FOIA-Fluent's split-service shape (Next.js on Vercel + FastAPI on
     Railway, Supabase JWT shared identity) as the candidate topology in the summary, the same way the
     DSSG-context block below pre-fills known answers for `nonprofit-success-ai`/`project-mgmt-ai`. This
     is a system-boundary decision — record it in DESIGN.md and carry it to `/proto-design` (see §7).

5. **Is this a fresh project or layering onto something?**
   - If layering: what already exists and what's off-limits to touch?

6. **Does it need to expose tools to other agents or services?** (→ MCP server)
   - Does it call tools on a server you do not run? If yes: who can change those tools' definitions,
     and whose permissions does the server act with? A yes records the server as an untrusted source
     in the design, and say that the template does not ship that path: it is written by hand against
     `agent-safety.md` §4.

### Step 3 — Tier 3: AI design

7. **What data does the AI reason over?**
   - Structured records (DB rows)? Unstructured documents (PDFs, transcripts, notes)?
   - Live API data (calendar, email, web)?

7b. **Does the MVP itself need retrieval (RAG)?**

- Retrieval belongs in THIS project only if the MVP's demo requires finding and
  surfacing stored content. Extraction pipelines, automation, and services that
  read via another system's API usually don't — don't let the scaffold's defaults
  answer this for the user. Record the answer in Key Decisions; it drives whether
  rag_agent and its heavy embedding dependencies belong in the render at all.

8. **How will you evaluate "good"?**
   - Is there a golden set of expected outputs to grade against?
   - Or is quality judged manually / by user feedback?
   - Does quality measurement need to be automated for CI?
   - Capture the answers as concrete metric targets in DESIGN.md's Evaluation table
     (metric, target, how measured) — they become `evals/targets.yaml` in the
     generated project, not just prose.

8b. **What's the naive baseline?**

- What happens if you build nothing — or solve it with a lookup table, keyword
  search, or a human checklist?
- What must the AI beat, and by how much, to justify itself? Most AI projects
  fail at planning, not modeling — a project that can't name its baseline
  can't demonstrate value over it.

### Step 4 — Tier 4: Constraints

9. **Data classification:** public / internal / restricted / secret?
   - Any PII or sensitive client data flowing through?

10. **Multi-tenancy:**
    - Must multiple clients/orgs be isolated from each other's data?
    - Is this enforced at the DB layer (RLS) or application layer?

11. **Operator model:**
    - Who runs this after the POC — rotating volunteers, a dedicated team, or the org itself?
    - Budget constraints (free tier only, or paid services acceptable)?

11b. **Load, latency, and spend — the trade-off axes:** - Roughly how many users/requests per day at POC, and at the realistic 6-month state? - Is there a response time anyone would actually notice — "under 5 seconds" is a
real answer, so is "it's a batch job, minutes are fine"? - Is there a monthly ceiling on API/model spend that must not be crossed?

    **These have tier defaults — offer them rather than forcing a number.** Read the
    complexity tier from PROJECT-PROFILE.md's `Timeline` field if present, else ask:

    | Tier | Load | Latency | Spend ceiling |
    |------|------|---------|---------------|
    | Weekend sprint | demo-scale, <10 users | none — demo tolerance | free tier only |
    | Multi-sprint | tens of users, <1k req/day | name one target (e.g. p95 < 10s) | a real monthly number |
    | Semester | name a real projection | p95 target, stated | a real monthly number, with alerting |

    A volunteer accepting the tier default is a **resolved** answer, not an unknown —
    record it as `<value> (weekend-sprint tier default, unvalidated)` in DESIGN.md's
    Non-Functional Constraints. Do NOT park these as Open Questions; an accepted
    default is a decision, and Open Questions block G1 (§Interview conventions).
    Only park as Open when the user says the number matters *and* they don't know it.

11c. **Observability — what would you need to see when it misbehaves?**
The scaffold ships tracing; this asks what it's _for_. - When someone reports "it gave a wrong answer yesterday," what do you need to
pull up to diagnose it — the prompt? the retrieved chunks? the tool calls? - **If data classification (Q9) is `restricted` or `secret`:** what must be
redacted before it reaches a trace or a log? This one is not optional —
DESIGN.md already warns that restricted fields must never be traced raw, and
a trace backend is scaffolded by default. Same discipline as `human_approval`:
a silent default here has an irreversible failure mode.

    One or two lines into DESIGN.md's Non-Functional Constraints `Observability:`
    bullet. "Langfuse traces, redact client names and emails" is a complete answer.

### Step 5 — Tier 5: MVP scope

12. **What's the thinnest slice that demonstrates value?**
    - What must be working for someone to say "yes, this is useful"?
    - **If the design is realtime/duplex** (audio both directions, see
      `agent-voice.md`), the thinnest slice is _one complete turn with barge-in_ —
      the user speaks, the agent answers, and the user interrupts mid-answer and is
      heard. Not one request/response exchange. A voice PoC that cannot be
      interrupted has skipped the part that is actually hard, and the latency and
      cancellation work it defers is most of the build.

13. **What are the top 2–3 risks this POC should validate?**
    (These become the eval suite's primary grading targets.)

13b. **What breaks first?**
Now that the design is stated, read it back adversarially — name the weaknesses
before a reviewer does. Two are enough: - Which component fails first as usage grows, and what does the failure look
like to a user (slow? wrong answer? error? silent staleness)? - How would you _notice_ it — what signal, and who is watching it? - What's the cheap mitigation you'd reach for, and is it in POC scope or after?

    This is a design question, not a product-risk question — Q13 asks what the POC
    should *prove*, this asks what the architecture will *cost you*. Answers go to
    DESIGN.md's "What Breaks First" section, not the Evaluation table. "The LLM API
    rate-limits us and requests queue" is a perfectly good POC-tier answer.

14. **What's explicitly OUT of scope for the POC?**
    (Name it explicitly — prevents scope creep during build.)

### Step 5b — Verify build state against the working tree

**Brownfield only** (layering onto an existing codebase, per Q5). Skip entirely in
discovery mode and in greenfield projects where no code exists yet.

For every capability a source doc claims exists, find the file. A capability with no
file path is **ABSENT**, whatever the doc says. Apply these markers:

| Marker | Meaning |
|---|---|
| `BUILT` | Module exists **and** is tested. Never "deliverable is accepted." |
| `ABSENT` | No file found. Not partial, not yellow — absent. |
| `UNVERIFIED` | Could not verify (e.g. code exists but no tests, or path ambiguous). Never an optimistic partial. |

"Shipped" claims decay silently; a path is the only claim the next reader can check.
A wrong done-marker removes work from the plan — that work then never gets planned.
Evidence: a PRD inherited green markers from feasibility docs written before anyone
read the code; six of eight were wrong (diskoe, 2026-08-24).
See `~/.claude/refs/verification.md` §2.

**Greenfield corollary.** When there is no working tree, **nothing** may be marked
`BUILT` — the honest state is `SPECIFIED`, and the artifact states that build state was
unverifiable. Do not read "no tree" as "nothing works" — the system may be running and
simply not in this checkout.

**Discovery mode.** This step is inapplicable — discovery runs before any code context
exists, and the profile it emits carries no build-state claims. Say `N/A — discovery
mode` and move on.

### Step 6 — Confirm and write DESIGN.md

Summarize what you've learned back to the user in the DESIGN.md structure below. Get explicit
confirmation before writing. If anything feels like a guess rather than something they actually
said, ask directly.

Unknowns never block the write: park each one per §Interview conventions (Open
Questions entry with trigger, or `Deferred(<trigger>)` Key Decision) and write the
DESIGN.md anyway — a design with named gaps beats no design.

Write the DESIGN.md to `--output` (default: `.claude/docs/DESIGN.md` if pre-scaffold,
`DESIGN.md` in the project root if already inside a generated project).

### Step 7 — Hand off to /proto-design

After writing DESIGN.md, surface what the design has already settled for the five-layer
spec, so `/proto-design` starts from answers rather than re-asking:

| DESIGN.md answer | Feeds |
|---|---|
| AI approach + system shape | whether the system is agent-shaped, and the graph layer |
| Actors | the consumer — who reads the output and what they decide with it |
| Agent behavior (tools / memory / approval) | the harness and loop layers |
| External systems to integrate | tool surface and its failure modes |
| Data classification | context layer boundaries; what must never enter a prompt |
| Deployment / operator model | scale and cost-of-wrong |
| Vector / retrieval needs | context layer retrieval strategy |
| Evaluation table (metrics + targets) | the success metrics `/proto-design` closes on |

Anything the design left as `Deferred(<trigger>)` stays deferred — carry the trigger
across rather than forcing an answer at spec time.

Scaffolding is not a step here. Galactus's POCs are subdirectories under `runs/ai/` and
`runs/ml/`; if this design targets a new standalone repo, that is
`ai-project-template`'s copier stage, outside this pipeline.

---

## DESIGN.md structure

When running Step 6 (writing DESIGN.md: its structure): read reference/design-md-structure.md first.

---

## DSSG platform context (loaded when DSSG detected in Step 0)

When running DSSG (the DSSG platform context): read reference/dssg-platform-context.md first.

---

## Discovery mode

When running Discovery mode (first word discovery): read reference/discovery-mode.md first.

---

## Notes

- Design and infrastructure are different conversations at different times. Many
  `/proto-scope` sessions happen before any code exists.
- If the design reveals a need that cannot be scaffolded, name it explicitly rather than
  silently dropping it — same discipline as `/new-agent`.
- DESIGN.md is a living doc. Update it when decisions resolve or scope changes. It's not a
  one-time artifact — it's the authoritative record of what this project is for.
