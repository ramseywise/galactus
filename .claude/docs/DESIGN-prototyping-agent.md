# System Design — prototyping agent

**Date:** 2026-11-10
**Status:** Confirmed (scope interview with Ramsey, 2026-11-10)

---

## Problem + Success Criteria

Starting a prototype in galactus today means typing the `/proto-*` phases by hand in Claude
Code and reading each output before starting the next. The knowledge of how to turn a
product requirement into a design lives in skills, specs and hooks that only work inside a
Claude Code session rooted in this repo, and a run leaves no replayable trace.

The prototyping agent is a LangGraph graph that takes a PRD file and produces three
artifacts: technical requirements, a reviewed five-layer design spec, and a rendered copier
scaffold. It pauses twice for a human decision and checkpoints every step.

**POC demo target:** one command on a PRD file. The agent drafts technical requirements and
pauses for approval; drafts and reviews a design and pauses again; then renders a scaffold
whose tests collect. Killing the process mid-run and resuming continues from the last
checkpoint.

**Naive baseline:** the existing `/proto-*` skill pipeline run by hand on the same PRDs. The
agent must match its design quality (same eval harness, same graders) while needing two
human approvals instead of one typed command per phase, and it must leave a replayable
trace, which the skill pipeline does not.

---

## Actors

| Actor | Type | What they do today | What the agent does for them |
|---|---|---|---|
| Ramsey | internal, sole user | Types `/proto-scope`, `/proto-design`, `/proto-build` phases and reads each output | Runs them as one checkpointed graph; asks for a decision at two gates |
| Anthropic API | system | Called by Claude Code | Called by the graph's model nodes |
| `.claude/specs/` | system (files) | Read by skills on instruction | Selected by a deterministic router and loaded into node context |
| `review/` | system (Python) | Called by `/proto-review` | Called as the deterministic gate after the design node |
| copier + `template/` | system | Run by hand or by `/new-agent` | Called as the scaffolding tool after the second gate |
| Librarian MCP | system, optional | Course search for `/proto-research` | Optional grounding tool behind a seam |
| Interview audience | external, read-only | — | Sees the demo and the eval results |

---

## System Context (C4 Level 1)

```mermaid
flowchart LR
    R[Ramsey, CLI] -->|PRD file, approvals| A[Prototyping agent<br/>LangGraph, src/]
    A -->|model calls| M[Anthropic API]
    A -->|reads| S[.claude/specs, skills]
    A -->|findings, verdict| V[review/]
    A -->|render| C[copier + template/]
    A -.->|optional search| L[Librarian MCP]
    A -->|checkpoints| D[(SQLite)]
    A -->|requirements, design, scaffold| O[output directory]
```

The agent reads the specs, the skills and the template. It never writes to them.

---

## MVP Scope

**In:**

- A LangGraph graph under `src/` with nodes for intake, track routing, requirements,
  design, deterministic review and scaffold.
- Two interrupts: after requirements, and after the reviewed design before any scaffold
  file is written.
- Both tracks: agent-shaped PRDs (RAG, tool-using agents, guardrails, evals) and classical
  ML PRDs (routed to the `ml/` toolkit and the ML side of the template).
- A SQLite checkpointer, with kill-and-resume proven by test.
- Spec grounding through a deterministic router. Librarian is an optional tool; a run
  records `course_grounding: not_run` when Librarian does not connect.
- A gap report: when a design needs something the template cannot render, the output names
  the gap.
- A gold set of PRDs and an eval that scores the agent and the skill-pipeline baseline with
  the same graders.
- Dry-run mode with recorded or fake model responses for every test and eval.

**Out (explicitly):**

- Replacing the `/proto-*` skills. They stay the daily path in Claude Code.
- Any web UI, hosting, auth or deployment.
- Writing or running the prototype's implementation code.
- Editing `template/`, `.claude/specs/` or `.claude/skills/`.
- Updating the template from the `learn-ai-engineering` practice labs. That is a separate
  work item.
- Any paid model call. The first live run is a separate decision with a priced estimate.

**Open (decide before sprint 1):**

- None blocking.

---

## Key Decisions

| Decision | Status | Choice | Rationale (chose X over Y, gave up Z) |
|---|---|---|---|
| Relation to the 2026-08-14 graph deferral | Resolved | A separate system. The deferral stands for the skill pipeline | Alternative: override the deferral and replace the skills. Rejected because the August criterion (5 real runs, loop-back rate) is still unmeasured. Cost: two entry points that share content |
| Agent framework | Resolved | LangGraph | Alternative: a plain SDK tool loop. Chose LangGraph because the two human gates and kill-and-resume are what its interrupts and checkpointer are for, and `specs/langgraph.md` already makes it the choice for auditable, stateful agents. Cost: a new dependency and about 3× tokens per cycle (August §3d estimate, unmeasured here) |
| Reach | Resolved | Design plus scaffold | Alternative: write and run the prototype code. Rejected for the first version because it needs a sandbox, a coding loop and spend limits. Cost: a human or Claude Code still writes the implementation |
| Runtime and state store | Resolved | Local CLI, SQLite checkpointer | Alternative: deployed service with Postgres. Rejected because there is one user. Cost: not shareable without a rebuild of the entry point |
| Human gates | Resolved | Two interrupts: requirements, then design before scaffold | Alternative: one gate, or none. Chose two because a wrong requirement carried through the run is the expensive failure. Cost: a slower demo |
| Grounding | Resolved | Spec files via deterministic router; Librarian optional | Alternative: require Librarian. Rejected because its MCP server has failed to connect in three sessions. Cost: course grounding is absent from some runs, and the run must say so |
| MVP retrieval (RAG) | Resolved | None | The specs are about 20 files; a router that picks files by track and capability is enough. No alternative seriously considered |
| Tracks | Resolved | Agent and ML | Alternative: agent-track only. Ramsey chose both. Cost: roughly double the node prompts and gold cases |
| Baseline | Resolved | The `/proto-*` skill pipeline | Alternative: one large prompt. Chose the skills because they are the thing the agent must be at least as good as. Cost: baseline runs are slow and manual |
| Gold set | Resolved | Real PRDs with built runs as reference, plus the eight `evals/prototyping` cases expanded into PRDs | Alternative: only one of the two. Chose both for coverage. Cost: more of Ramsey's labelling time |
| Spend | Resolved | Dry-run until a priced first live run is approved | Same rule as the knowledge-graph run. Cost: no live quality number until that approval |
| Node prompts | Resolved | Nodes load skill and spec files at run time | Alternative: copy prompt text into `src/`. Rejected because two copies drift. Cost: a skill edit changes agent behaviour, so the eval must pin file hashes |
| Track when the rule-based detector abstains | Resolved (Ramsey, 2026-11-10) | A model node decides | Alternatives: ask at gate 1, or require a `Track:` line in the PRD. Cost: a confident wrong decision passes every code check, and ML treated as agent loses the leakage check. The spec bounds this with a verbatim-evidence check, a downgrade to "unknown" when any ML signal is present, and the decision shown first at gate 1 |
| Parallel PRDs | Deferred(after the first live eval) | One PRD per run | Ramsey did not rule parallel runs out. Default recorded; revisit when a live eval shows run time matters |
| Agent writes to template or specs | Deferred(after the template-lag audit) | Read-only, with a gap report | Ramsey did not rule editing out. Default is read-only because an agent that edits the canon changes every later run. Revisit once the audit shows how often gaps occur |
| Package name and layout under `src/` | Deferred(plan phase) | `src/prototyper/` | Decided in the plan, with `pyproject.toml` packages and `testpaths` updated in the same step |
| Whether `review/`, `ml/`, `experiments/` move under `src/` | Deferred(plan phase) | Stay at the root for now | A half-finished move on 2026-11-10 broke imports and was reverted. Moving them is a separate, mechanical step with its own test gate |

---

## Open Questions

- Does the `/proto-*` baseline need live runs, or can the 2026-11-04 baseline outputs be
  reused? — _revisit:_ when the eval is planned — _close via:_ the plan's research step.
- What does an ML-track design spec look like, given that the five-layer spec is written for
  agents? — _revisit:_ plan phase — _close via:_ reading `ml/CLAUDE.md` and
  `DESIGN-ml-frame-sourcing.md`.
- Why does the Librarian MCP server fail to connect? — _revisit:_ before the first live
  run — _close via:_ Ramsey, or a `bug/` branch in `librarian`.

---

## Evaluation

Targets were revised on 2026-11-10 after research found three rows named graders that did not exist as described. The five-layer spec is `.claude/docs/specs/2026-11-10-prototyping-agent.md`; its Measurement section separates what a dry run proves from what needs a live run.

| Metric | Target | How measured |
|---|---|---|
| Track routing accuracy | Zero wrong tracks on gold PRDs; an abstention that reaches gate 1 as a question counts as correct. Reported by decision source (rule, model, human) | Rule-decided cases in dry run; model-decided cases on live runs only |
| Scope fit (does not over-build) | Component count inside the band for the case's gold `minimum_size` on ≥ 80% of cases | New deterministic component-count grader; the existing LLM `scope_fit` judge on live runs only (Ramsey, 2026-11-10) |
| Citation resolution | ≥ 95% of cited spec and file references resolve | Existing citation resolver in `evals/prototyping/run.py` |
| Unsourced numbers | Rate no worse than baseline (Ramsey, 2026-11-10). The 2026-11-04 baseline was 63.9%, so 0 would fail the baseline itself | Existing `unsourced_numbers` check |
| Design quality against baseline | Blocking findings ≤ baseline. Baselines now: the knowledge-graph spec and the ledger-assistant spec; more when the first live run is approved (Ramsey, 2026-11-10) | `review/` verdict on both outputs, same dimensions; live runs only |
| Reference agreement (real PRDs) | ≥ 70% of the built run's key decisions reproduced | Blind comparison against each run's `DESIGN.md`, Ramsey adjudicates |
| Abstention on incomplete PRDs | 100% of seeded incomplete PRDs raise a question at gate 1 | Seeded cases with a required fact removed |
| Scaffold validity | 100% render with exit 0 and tests collect | `copier` render plus `pytest --collect-only` on the output |
| Resume correctness | Same final state after kill and resume | Unit test on the checkpointer |
| Human inputs per run | 2 approvals | Counted from the trace; baseline is one typed command per phase |

---

## What Breaks First

- **Context size and cost.** Each node loads skill and spec text. With both tracks the
  router can select too much, and the graph already costs more tokens than the skill
  pipeline. A user sees slow runs and a high priced estimate. Signal: tokens per node in the
  trace. Mitigation, in scope: the router caps files per node and the dry run prices each
  build.
- **Scaffold does not match the design.** The template is driven by copier answers, and a
  design can ask for something no answer produces. A user sees a clean scaffold that
  silently lacks a component. Signal: the gap report is empty when it should not be.
  Mitigation, in scope: map every design component to a copier answer or to a named gap.

---

## Non-Functional Constraints

- **Data classification:** internal. PRDs may describe real companies; nothing leaves the
  machine except model calls.
- **Multi-tenancy:** not required. One user.
- **Operator model:** Ramsey, on a laptop. No paid services beyond the model API.
- **Scale:** one PRD per run, a handful of runs per week (weekend-sprint tier default,
  unvalidated).
- **Latency:** none beyond demo tolerance; a run may take minutes.
- **Spend:** zero until the first live run is approved; per-run and total caps enforced in
  code after that.
- **Observability:** per-node trace with the prompt, the files the router loaded, the
  tokens, and the review findings. Enough to answer "why did it design that" for any past
  run from its checkpoint.
