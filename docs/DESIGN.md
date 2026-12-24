# galactus: design

**Date:** 2026-12-10
**Describes:** current (commit `bddd318` plus the staged tree)
**Structure, figures and the code map:** [architecture.html](architecture.html), rendered
from [architecture.spec.json](architecture.spec.json). This file holds the purpose and the
decisions and does not repeat the figures.

## The problem

Building a prototype with a coding agent fails in four familiar ways:

1. **Code arrives before a design.** The agent writes a working service for a problem
   nobody stated, and the first review is the first time anyone asks what it was for.
2. **The expensive model does the cheap work.** Reading files, extracting facts and
   writing boilerplate run on the largest model, in one long context that every later
   turn pays for again.
3. **The rules are instructions.** "Never commit on main" or "ask before deleting" in a
   prompt holds until the turn the model does not weigh it.
4. **The reviewer is the author.** The agent that wrote the change decides whether it is
   good.

## What galactus is

A prototyping agent that lives in a repository. Opened in a Claude Code session, it takes
a system from an idea to reviewed, tested code:

- **FRAME.** An interview produces `docs/DESIGN.md`; a second produces a five-layer spec
  and a rendered architecture page.
- **BUILD.** Research, plan, refine, execute. One plan doc per work item is the only thing
  passed between phases. A person approves the plan before any code is written.
- **REVIEW.** Small read-only agents report findings per dimension; a pure function turns
  the findings into a merge decision.
- **CROSS.** Three skills that attack a plan at any point: find its guesses, find how it
  fails, ask what it does when it does not know.

Around the agent sit a project template (copier, Python and TypeScript) that ships the same
skills, hooks and specs to a new repository, and `runs/`, the systems built with it.

## What value it adds

| Value | How | Evidence |
|---|---|---|
| A design exists before the code | FRAME writes `DESIGN.md` and a page whose every unbuilt box links to a queue row | Six of nine runs have a design doc; two have a page |
| A person decides what matters, and only that | Four seats: the goal, the track when ambiguous, the `READY` gate, the commit | Plan-state hooks with tests |
| The rules hold when the model forgets them | Hooks, a renderer that exits 1, a schema check on findings, a computed verdict | `.claude/hooks/`, `review/` |
| The reviewer cannot edit what it reviews | Review agents have no write tool; the verdict is computed outside them | Agent tool lists; `review/verdict.py` |
| Bounded work runs on cheaper models | Workers on sonnet and haiku; the session holds summaries | Agent frontmatter |
| The next project starts with all of this | The template ships the canon by symlink | `make test`, `test-render.yml` |

Every row above is a mechanism. None of them is the result. The result is accepted
software, and it has five measures, none of which is taken today:

| Measure | Question |
|---|---|
| Functional correctness | Does the build pass acceptance tests its builder never saw? |
| Defect escape rate | How many seeded or later-found defects got past review? |
| Human intervention | How often did a person have to step in outside the four seats? |
| Cost per accepted build | Model spend, counting the builds that were rejected |
| Time to accepted build | From stated goal to commit |

**What it does not yet show:** that what it builds is correct, or that it costs less than
building unaided. No build has been measured against either. Rows P8 and P7 of the build
queue; P8 comes first, ahead of any further pipeline work.

## Four subsystems

| Subsystem | What it holds today | What is missing |
|---|---|---|
| Design | `/proto-scope`, `/proto-design`, the specs, the architecture page | Requirements have no ids, so nothing downstream can point at one (P10) |
| Execution | The plan state machine, `proto-worker`, the template | Workers write files the template already has (P1) |
| Assurance | Hooks, the review engine, the computed verdict, the four seats | See the next section (P9, P10, P11, P3) |
| Learning | `evals/proto-research` (plan quality, one baseline), `experiments/`, `runs/_index/` | No measure of the built software, and nothing feeds a result back into a skill or the template (P8, P7) |

Learning is the thinnest. The one baseline (2026-11-04, eight cases, judges marked
experimental) scores plan documents: 235 of 282 claims supported (83.3%) with 42 it could
not grade, 287 of 449 numbers unsourced (63.9%), and 2.0 components per case beyond the
scope. Its own note says eight cases give a direction, not significance.

## Assurance: what is checked and what is not

Three different things, and the engine does the first:

- **Evidence integrity** (checked). A finding must carry a quote, and the quote must
  appear at the lines it cites. A finding with no line number has nothing to match, so it
  is kept and counted apart as unverified in the verdict output (`anchor_state` in
  `review/validate.py`; P9, done 2026-12-10).
- **Reasoning validity** (not checked). A real quote can sit under a wrong conclusion.
- **Coverage** (not checked). Nothing says what the reporters did not read or did not see.

Two more limits:

- **Read-only is not independent.** The reporters cannot edit the change, which holds. They
  also share one model, one brief and one context shape with each other and largely with
  the author, so twelve dimensions are not twelve independent reviewers. No run has
  compared them with a single reviewer or a person (part of P8).
- **Review is not verification.** Tests, types and lint are deterministic and belong in
  their own gate before the reporters. Today `compute_verdict` takes findings, the dispatch
  log, injection hits and validation failures; a test result is not an input (P10).

Before the commit, the engineer sees a verdict and findings. They do not see a list of what
went unreviewed or which claims are verified, supported, hypothesis, unknown or blocked
(P11).

## Actors

| Actor | Role |
|---|---|
| The engineer | States the goal, approves the plan, commits. The only one who can |
| The session model | Routes the request, talks to the engineer, dispatches workers |
| Workers (`proto-worker`, `research-scout`) | One phase or one research angle per dispatch; never ask the user |
| Reporters (`review`, `wander`, `fog-advisor`) | Read-only; return findings or questions |
| Hooks and the review engine | Code that allows, blocks or decides |

## Scope

**In:** design interviews and the architecture page; the plan state machine; execution by
worker agents; multi-dimension review with a computed verdict; the copier template; the
runs and the shared ML toolkit they use; a LangGraph implementation of the design half
(`src/prototyper/`), dry-run only.

**Out:** a hosted service or UI; more than one user; deployment of what it builds;
committing or pushing on the engineer's behalf.

## Contracts

The six contracts in [CLAUDE.md](../CLAUDE.md) apply to galactus itself as well as to what
it builds. The page's [trust plate](architecture.html#trust) shows where each decision is
made by code, by the model or by a person.

## Decisions

| Id | Decision | Why | Cost | Reopens when |
|---|---|---|---|---|
| D1 | Skills in a Claude Code session, not a hosted service | The engineer is already there with the code open; nothing to deploy or secure | One user, one machine; hooks depend on where the session is rooted | A second person needs to run it |
| D2 | The plan doc is the only thing passed between phases | A worker starts with no context; a file is cheap to hand over and easy to audit | Plans are long, because everything a phase needs must be written down | Phases need more than a doc can carry |
| D3 | Bounded work on sonnet and haiku workers | Reading and writing are most of the tokens and do not need the largest model | A worker's mistake arrives as a confident summary | Review findings trace back to lost detail |
| D4 | The merge verdict is computed | The same findings must give the same decision | A rule the ladder does not hold has to be coded before it counts | The ladder blocks changes a person would pass |
| D5 | One canon, shipped to the template by symlink | Two copies drift | A symlink is easy to replace by accident | A project needs its own version of a shared skill |
| D6 | Prototypes live under `runs/` until they earn a repo | A run gets the toolkit, hooks and CI on day one | One test suite for everything | A run gets users, or its dependencies conflict |
| D7 | The prototyper stays dry-run until a priced live run is approved | An unmetered agent loop is a bill | Its quality is unknown | The engineer approves the estimate |

## Failure

Per dependency, with what happens today, on the page's
[failure plate](architecture.html#failure). The two that fail open: a session rooted
outside this directory fires no hooks, and a test directory missing from `testpaths`
collects nothing and reports success.

## Folder structure

```
README.md  CLAUDE.md          what it is; the rules and routing
docs/                         this design and its page
.claude/                      the agent
  skills/ agents/ hooks/      what runs
  specs/                      the conventions every design is read against
  docs/                       the pipeline's working docs: plans, decisions, reviews, research
src/prototyper/               the LangGraph agent
review/  experiments/  ml/    review engine, run records, ML toolkit
template/  copier.yaml  tools/template/   the project template and its checks
runs/ai/  runs/ml/            systems built with the agent; each has src, tests, evals, docs
runs/_index/  runs/_shared/   run records; code shared between runs
evals/  tests/                evals and tests for the agent itself
```

Two rules decide where a file goes:

- **`docs/` describes galactus; `.claude/docs/` is written by galactus.** A design of the
  repo goes in the first; a plan, decision or review for a work item goes in the second.
- **A run owns its own documentation.** `runs/<kind>/<name>/README.md` and `docs/`; the
  root README carries one line per run.

The full "where a new file goes" table is on the page's [code map](architecture.html#codemap).

**Known mess, not fixed here** (rows P4 and P5 of the build queue):

- Python packages sit in five places at the top level, and `src/` holds one of them. A
  move of `review/`, `ml/` and `experiments/` under `src/` was tried on 2026-11-10, broke
  imports and was reverted. It needs its own change with a test gate.
- `DESIGN-PROCESS.md` and `TEMPLATE.md` belong in `docs/`. Other docs link to them, and
  the first carries counts that no longer match the tree.
- `.claude/docs/` holds three `DESIGN-*.md` product designs beside the working docs.
- One run directory has a space in its name (`runs/ml/customer segmentation`).

## Open

In the order of the build queue. The order follows an external review of 2026-12-10
(prove the output, tighten assurance, then build more); the engineer confirmed it the
same day.

1. No benchmark of what gets built: hidden acceptance tests, seeded defects, an unaided
   baseline (P8). Plan: `.claude/docs/plans/2026-12-10-end-to-end-benchmark.md`. It also
   covers an eval for every run and a loop from results back into skills and the template.
2. No measurement of cost per build (P7), so the cost claim is intent. It is step 1 of the
   scaffold plan and the first slice of P8.
3. Done: unanchored findings are kept, marked unverified and counted apart (P9).
4. Done (2026-12-24): the three guard hooks (`pip_guard.sh`, `destructive_cmd_guard.sh`,
   `secrets_scan.sh`) are registered in the repo's settings, with block and allow cases in
   `.claude/hooks/tests/test_guard_hooks.sh` (P3).
5. Requirements have no ids and tests are not an input to the verdict (P10); no
   residual-risk report before the commit (P11).
6. Nothing checks that a rendered project works with this repository absent (P12).
7. Template reuse inside BUILD (P1); plan
   `.claude/docs/plans/2026-12-10-design-to-scaffold-build.md`, eight steps, open questions
   waiting. It adds no agent or phase: it moves work from workers to code.
8. The prototyper has never run live (P2).

## Not verified

- That what the pipeline builds is correct. Its tests are written inside the build they check.
- That review findings are right or complete. Only their shape and quote are checked.
- That the pipeline saves money or time. Nothing measures it.
- That a rendered project works without this repository.
- Whether `/proto-review` runs the tests before the reporters; its skill text was not read for this.
- That agents cannot commit: the deny rules are in the engineer's own settings, not in the repo.
- What each warning hook checks, beyond its name and header.
- The test suite was collected (2,417 tests), not run, for this document.
- The architecture page in light mode.
