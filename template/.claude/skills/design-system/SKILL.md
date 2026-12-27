---
name: design-system
description: "Architect role — takes a design doc + PRD and produces two artifacts: the system design of record (tabbed HTML, diagram-led) and deep component specs (.claude/specs/). The gate before build: no execute work begins on a system whose design record does not cover it. Triggers on: 'design doc', 'system design', 'design of record', 'draw the architecture', '/design-system'."
disable-model-invocation: true
allowed-tools: Read Bash Grep Glob Write Edit AskUserQuestion Agent
---

# /design-system

Produce or update the design of record for: `$ARGUMENTS`

**The third design stage — Architect only.** Takes the design doc (from
`/design-initiative`) and the PRD (from `/design-product`) and produces two artifacts:

1. **The design of record** — `docs/<project>-system-design.html`, a tabbed HTML broadsheet
2. **Deep component specs** — `.claude/specs/platform/{agents,services,infra}/<component>.md`

There is no reference file to copy from — the spec below is the standard. A complete
plate runs figure → caption → facts table → delta links, and every plate carries an SVG
diagram. The component contract further down is normative, not illustrative.

A prior output of this skill failed by having zero diagrams, no delta anchors, and no
hash router. If an existing HTML file is present, treat it as output to be judged against
the rules below — never as a pattern to copy.

## Pipeline position

```
/design-initiative → design doc (framing, HITL — asks questions where unclear)
/design-product → PRD (deliverables, requirements, HITL — asks questions where unclear)
    ↓
/design-system (Architect) → design of record + .claude/specs/  ← YOU ARE HERE
    ↓
/design-roadmap (PM, EM, Des) → milestones, dependencies, GitHub issues
```

Every stage is interactive. Ask the user when:
- A design decision has multiple valid options and the choice affects build scope
- The working tree contradicts a source document and you're unsure which is current
- A component's responsibility boundary is ambiguous (agent vs service, shared vs owned)
- Prior art exists that might inform the design but wasn't in the inputs

## Inputs

1. **The design doc** (`.claude/docs/design/` or `.claude/specs/design-scope.md`) — the initiative framing
2. **The PRD** (`.claude/specs/design-requirements.md`) — the requirements this design must cover
3. **The working tree** — the design records what IS, not what the docs claim.
   Where a source document and the code disagree about build state, **the working
   tree is authoritative**. Grep before you claim.

   > **Greenfield case.** If the repo has no source tree yet, every component is
   > `SPECIFIED` (dashed), never `BUILT`. Do not read "no tree" as "nothing works" —
   > the project may have a running product elsewhere. Describe the *target* system
   > from the feasibility docs, and state plainly in the footer that build state could
   > not be verified against code. Re-verify on the first pass after the codebase lands.
4. **Existing specs** (`.claude/specs/`) — prior deep specs that carry requirement
   traces and decision rationale. These are input, not output to overwrite — merge
   forward, don't flatten.

### Spec coverage is a requirement, not a courtesy

**Every mechanism, rubric, threshold, taxonomy, and failure contract in `.claude/specs/`
must appear in the design record or be explicitly listed as out of scope.** The specs are
not background reading — they are the content. Before publishing, walk the spec tree
against the plates: a spec section with no plate is either a missing plate or a spec that
should be deleted.

Watch the stack refs and infra specs in particular. They are read last, or not at all, and
they hold exactly the cross-cutting content the plates most often lack — a four-rung
failure ladder sitting in a functions spec while the design record says nothing about
failure is the failure mode this rule exists to prevent. Same for idempotency rules
buried in a data-model spec, and retry/backoff policy in a gateway spec.

Report the walk: list any spec section you did not surface, and why.

## Output 1 — The design of record (HTML)

### Structure — tabbed HTML, hash-routed

| Tab | Contains |
|-----|----------|
| Overview | Why this system exists, audience cards, shared-capability inventory, TOC |
| Architecture | **C1** system context · **C2** containers · **C2.1** lifecycle & gates · **D1** data model |
| Components | **C3** one plate per named decision surface: mechanism diagram + facts table |
| Platform | The shared layer every component imports, its boundary rule, and the **semantics plate** |
| Delta | The build queue, the decision register, and the PRD coverage table |

**Every tab is built from plates.** A plate is `.plate-head` (number + title + zoom tag)
→ `.plate-sub` → `<figure>` → facts table. The numbering carries the C4 altitude, so a
reader knows whether they are looking at the whole system or one function. Sections
without plate chrome read as a blog post, not a design record.

### The Overview tab stands alone

This is the only tab a non-engineer reads, and the only one read linearly. It must work
with no other tab open: the problem in one paragraph, an audience card per actor, the
shared-capability inventory, and the TOC.

Where the PRD already frames the problem, **compress rather than restate** — cite it by
`§` and never contradict it. The PRD is the narrative artifact; this tab is its abstract,
not its replacement. A thin Overview is the most common failure of this skill: it
defaults to a tab bar with an H1 under it, and the reader who needed the framing goes
back to the PRD and never returns.

### C2.1 — the lifecycle plate is required

One plate showing the end-to-end journey as **ordered, gated stages**: what advances an
entity from each stage to the next, what gate blocks it, and who or what opens the gate.
This is consistently the single most useful figure in the document — it is the one a
reader screenshots — and it is the one most often missing, because no individual
component owns it. Draw it even when every stage is BUILT.

### The semantics plate is required

The hardest review findings are never about components — they are about **execution
semantics**, the rules that hold *between* components. A design organized
component-by-component omits them structurally, because no single component owns them.
This plate is where they live. Every row is either specified or **explicitly deferred**;
deferral is a valid answer, silence is not.

| Concern | Must state |
|---|---|
| **Lifecycle state machine** | Who may transition, from → to, guards, required approval, event written, side effects. Cross-reference the C2.1 plate |
| **Idempotency** | For every consequential command (approve, sign, send, publish, transition): the key that makes a repeat a no-op. A double-clicked Approve must not produce two state transitions |
| **Concurrency** | Whether stale writes are rejected, and how — or that it is deliberately deferred, naming the mechanism if it lands |
| **Failure taxonomy** | A row per failure: invalid output, schema violation, timeout, rate limit, provider down, auth failure, **database unavailable**, **approval unavailable**, **duplicate request**, **concurrent write**. The last four are the ones endpoint-level ladders miss |
| **Async boundary** | If the stack has a realtime/pubsub channel, state whether it is UI synchronization or a domain event bus. Say which, in one sentence |
| **Structured vs. blob** | Which data is a flexible artifact (JSON blob) and which is queryable domain state (relational). A query the product needs is the test |

**The async boundary row prevents a specific, common failure.** Where a realtime channel
exists and its role is unstated, someone eventually builds `db update → realtime event →
frontend notices → frontend calls API → API mutates` — and the business workflow now
depends on a browser tab being open. The correct direction is `command → transaction →
state + event → realtime merely informs clients`. One sentence in the design record
forecloses it.

### The trust-boundary plate — required for more than one class of principal

Where a system has more than one kind of authenticated caller, enumerate the **actors**,
not only the attacks. One row per principal — anonymous, authenticated user, staff, admin,
server function, model provider, database — with four columns: what it may **submit**,
**read**, **mutate**, and **cause**.

An attack list answers "is this specific hole closed?". This answers "what is this
principal able to do at all?", which is what surfaces the holes nobody thought to list.
The test it applies: **is there any principal whose write surface exceeds its authority?**
That question found a live hole in a prior project (diskoe) — partner orgs could advance
their own lifecycle state, making the subject of a gate its own approver.

Include the model provider as a principal. It reads whatever a prompt includes, which
makes prompt assembly a tenancy-scoped read like any other.

### The schema plate is a claim about a live database, not an instruction

Required wherever the design record draws a data model against a database that already
exists. **A migration is a claim about reality that must be verified, not an instruction
that will fail loudly if wrong.** A prior project (diskoe) learned this twice:

- `create table if not exists` **silently skipped** against a hand-built live table, so a
  `text[]` declaration sat in the repo while the real columns were `jsonb` holding JSON
  strings. Writeback would have written the wrong shape into a table with existing rows.
- `create unique index if not exists` against a same-named **non-unique** index skipped
  just as silently — recorded as applied while the invariant it declared was never in force.

Rules for the plate:

1. **`IF NOT EXISTS` guards on NAME, not definition.** Where a migration must change an
   existing object, drop-then-create is the only honest form.
2. **A migration is not done until it is pushed AND probed.** The file existing is not
   evidence that it ran. Put a drift check in the gate, and **fail on duplicate migration
   versions rather than dedupe them** — a prior project's checker keyed its map by version,
   so a second file with the same version silently evicted the first and was neither reported
   applied nor reported missing. *An instrument that disagrees with the directory and says
   nothing invalidates every row it certifies.*
3. **Every column names its reader before it is added.** A status column no query filters
   on is a trap, not documentation: it is plausible enough that the next author reaches
   for it and gets an empty set.
4. **One lifecycle column per entity**, and the plate says which one is the gate.
5. **Verify a constraint in a way that cannot be intercepted** — an undeclared trigger
   once made a passing probe meaningless. Never probe production destructively.
6. **Index the predicate the application actually filters on.**
7. **A row-level security policy is part of the plate, not an ops detail.** Enabling RLS
   with no `select` policy for the anonymous principal returns zero rows, and **reads as
   "no data" rather than "no permission"** — which is why it can survive unnoticed while
   the public surface renders empty. State the policy per table per principal, and verify
   by loading the same query as both principals.

**Mark each row `WRITTEN` or `APPLIED`, never both by implication.**

### The provenance contract — required for any system with AI-generated content

If a model generates content a human reads or approves, the design record must state
provenance as a **data-model rule, not a UI feature**. A provenance badge with no column
behind it cannot answer "where did this sentence come from?" six months later.

Distinguish four sources, and carry the distinction in the schema:

1. **Verified fact** — sourced directly from system or user data
2. **Deterministic inference** — computed by stated rules
3. **AI interpretation** — generated by a named agent
4. **Human decision** — approved, edited, or rejected by a person

Name the columns (`source_type`, `generated_by`, `model`, `model_version`,
`prompt_version`, `run_id`, `approved_by`, `approved_at`) and make the run ledger
traversable end to end:

```
agent_run → proposal → human edit → approval → state transition → external effect
```

That chain is the audit trail. Where it breaks, the system cannot explain itself.

### Design system

When building the HTML (design system, component contract, diagram rules, SVG skeleton, build-state vocabulary, Delta tab): read references/html-components.md first.

### Honesty rules

- Verify every build-state claim against the working tree at publication. **If there is
  no working tree, no component may be marked `BUILT`** — the honest state is `SPECIFIED`,
  and the footer says build state was unverifiable.
- The footer names sources and states the re-verify rule.
- A confident design for an unbuilt thing is SPECIFIED, drawn dashed.

### Altitude split — what belongs in the HTML vs the specs

When deciding what belongs in the HTML versus the specs: read references/altitude-split.md first.

## Output 2 — Deep component specs (`.claude/specs/`)

### Spec home — `.claude/specs/`

Specs live in `.claude/specs/` — tracked in git, read by agents before building,
organized by architectural lane:

```
.claude/specs/
  # Root — scope + cross-cutting
  design-scope.md
  design-requirements.md
  roadmap.md

  # Stack refs (how to write code in this repo)
  stack/

  # Lane specs
  platform/
    agents/      — one per agent
    services/    — one per service
    infra/       — eval harness, model gateway, observability, orchestration
```

### Spec format — deep enough to build from, not just contract-check

When writing the deep component specs (spec format, spec depth rules): read references/spec-format.md first.

## HITL Gates

This skill has two mandatory pause points. Do not proceed past either without
explicit user approval.

### Gate 1 — Spec review

After writing or updating `.claude/specs/platform/{agents,services,infra}/*.md`:

1. Present a summary: which specs were created/updated, key decisions made vs deferred,
   divergences found between code and prior specs
2. List every open question from the specs (the `## Open questions` sections)
3. **Stop and ask:** "Component specs are ready for review. Check the specs in
   `.claude/specs/` and let me know what to revise — or approve to proceed to HTML."
4. Do NOT render HTML until the user approves

### Gate 2 — HTML review

After rendering Architecture + Components + Platform tabs to the HTML:

1. Run the publication checklist (diagram count, delta anchors, etc.)
2. Present the checklist results and any gaps
3. **Stop and ask:** "HTML tabs rendered. Open the file and review — or approve to
   continue to `/design-roadmap`."

The Overview tab should already exist from `/design-product`. Do not overwrite it —
only update if the PRD has changed since it was rendered.

## Process

1. **Read inputs:** design doc, PRD, existing `.claude/specs/`, and the working tree
   (migrations, src layout, api surface, CI). Grep before you claim. Also read any
   feasibility or requirements docs the project has — they carry the requirement IDs
   this design must trace to. If there is no working tree, say so and design from the docs.
2. **Ask questions** where the design has ambiguous decisions, multiple valid options,
   or contradictions between source documents. Do not guess — surface the decision
   to the user.
3. **Write deep specs** for each plate + platform module, reading the code for each.
4. **HITL Gate 1** — present specs for review. Stop until approved.
5. **Render HTML** — Architecture + Components + Platform tabs only. Do not touch the
   Overview tab (owned by `/design-product`) or the Roadmap tab (owned by
   `/design-roadmap`). If those tabs do not exist yet, leave placeholder panels.
6. **HITL Gate 2** — run publication checklist, present results, stop until approved.
7. **Verify** against the full publication checklist below before finishing.

## Publication checklist — run this, don't assume it

Each of these is grep-checkable, and each has silently failed in a real run. Check them
against the file you just wrote, not against your intent:

```bash
F="docs/<project>-system-design.html"
grep -c '<svg viewBox'  "$F"   # >= one per plate — 0 means the document has no diagrams
grep -c '<figcaption'   "$F"   # must equal the <svg viewBox> count
grep -c 'id="d'         "$F"   # >= one per delta row
grep -c 'href="#d'      "$F"   # >= one per non-BUILT marker
grep -c 'class="pill'   "$F"   # 0 means build state was rendered as ad-hoc tags
grep -c 'hashchange'    "$F"   # 1 — the router is present
grep -c 'class="toc'    "$F"   # 1 — Overview closes with a TOC
grep -c 'plate-num'     "$F"   # >= one per plate
```

Then verify by reading, not counting:

- Every build-state claim matches the working tree. Grep the file you cite; a `BUILT`
  claim with no file behind it is the one failure that discredits the whole document.
  With no tree present, confirm nothing is marked `BUILT`.
- No State column contains prose. Four states only.
- Every `<svg>` has a unique `marker` id, `role="img"`, and a full-sentence `aria-label`.
- Every figcaption states a claim, not a description of the picture.
- Every PRD `§` appears in the coverage table, including the uncovered ones.
- The footer names its sources and the re-verify rule.
- **The semantics plate has a row for every concern**, each specified or explicitly
  deferred — lifecycle, idempotency, concurrency, failure taxonomy, async boundary,
  structured-vs-blob. A missing row reads as "handled" when it means "never considered".
- **Every spec section is surfaced or listed as out of scope.** Walk `.claude/specs/`
  against the plates — stack refs and infra specs included.
- **Provenance is a data-model rule**, not a UI note, wherever a model generates content a
  human reads.
- **Every delta number in the document exists in `.claude/specs/roadmap.md`** with the same
  meaning. No number was invented, reused, or renumbered.

**If the diagram count is zero, the document is not publishable.** Go back to step 3 —
that is the deliverable, and no amount of correct tables substitutes for it.

## The gate

**No execute work begins on a system whose design record does not cover it.** A new
workstream first lands as SPECIFIED plates + D rows here; then `/design-roadmap`
cuts milestones and files issues referencing `.claude/specs/` as the build contract.

---

**Tab ownership model** — the HTML is built incrementally:

| Skill | Owns these tabs | Must not touch |
|---|---|---|
| `/design-product` | Overview | Architecture, Components, Platform, Roadmap |
| `/design-system` (this) | Architecture, Components, Platform | Overview, Roadmap |
| `/design-roadmap` | Roadmap (milestones, delta, issues) | Overview, Architecture, Components, Platform |

**Upstream:** `/design-initiative` (design doc) + `/design-product` (PRD + Overview tab).

**Next step:** `/design-roadmap` — the trio (PM, EM, Designer) takes the design record's
plates, D table, and the component specs, and plans the roadmap: milestones, dependencies,
and GitHub issues. Each issue references its `.claude/specs/platform/.../<component>.md`
as the build contract.
