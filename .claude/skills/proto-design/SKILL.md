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

When running Stages 0b to 0e (numbers, observability, application, structure): read references/stage-0b-to-0e.md first.

---

## Stage 1 — Walk the five layers

When running Stage 1 (walk the five layers): read references/stage-1-five-layers.md first.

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
