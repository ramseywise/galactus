# galactus

An engineering agent and project template: it takes a system from design to implementation,
in TypeScript, Python or a mix, and builds every component the design chooses (API,
frontend, data, jobs, agent, infra), not only the agent. The agent specs cover the agent;
the app specs (below) cover the application around it.

Contract-bounded LLM generation. `runs/ai/marketing-comms/` holds the reference implementation: a FastAPI
service that generates length-constrained marketing copy grounded in uploaded PDFs.

**Thesis:** counting characters is a job for code; the model's job is content.

## Stack

Python 3.12, `uv` (never `pip` — a hook blocks it), FastAPI, Pydantic v2, Anthropic SDK,
structlog. Tests live at `runs/ai/marketing-comms/tests/`, evals at `runs/ai/marketing-comms/evals/`.

```bash
uv sync                              # install
uv run pytest runs/ai/marketing-comms/tests -q           # tests
uv run python runs/ai/marketing-comms/evals/run.py --dry-run   # evals, no API spend
uv run uvicorn api:app --app-dir runs/ai/marketing-comms/src --port 8000   # serve the demo
```

## Specs

`.claude/specs/agent-*.md` are the convention refs — read the relevant ones **before**
writing agent code, not after. Each opens with a durable question it answers. Start with
`agent-architecture.md`; it indexes the rest against the five-layer stack.

`agent-uncertainty.md` cuts across all of them: what the system does when it does not
know. Read it alongside the layer ref, not instead of one — it owns abstention,
asymmetric cost, and reversibility, which no single layer does.

`agent-voice.md` applies only to duplex/streaming designs — audio flowing both directions
at once. Where it applies, read it *instead of* the §4 Loop guidance, not alongside: a
duplex loop has no turn boundary, so the loop rules are not stricter there, they are
inapplicable. Where the design is request → response → done, ignore it entirely.

`app-boundaries.md`, `app-frontend.md` and `app-data-ops.md` sit beside the agent specs
and cover the application around an agent: trust lines (routes, schemas, limits, outbound
requests), the UI, and data and operations. Each carries TypeScript, Python and mixed-repo
notes. Read the ones the design touches before writing that component, and
`verification.md` (it holds the verification ladder) before reporting any of it done.

`langgraph.md`, `python.md`, `typescript.md` are stack bindings — read after the
`agent-*` refs, never instead of them.

`.claude/rules/` holds path-scoped rules (`python.md` on `*.py`, `tests.md` on test paths): a
ten-line core that loads when a matching file is read, with a pointer to the full spec,
which stays.

## Contracts that must not be broken

Six rules every spec, plan and run is read against. Each names where it lives; a change
that weakens one is a design change, not a refactor, and goes to the user first.

1. **Code counts, the model writes content.** Lengths, sums and balances are computed in
   code; the model never emits a figure it could have been handed (the thesis above).
2. **No destructive or external action without a stored approval** that the requester
   cannot grant (`agent-safety.md §5`).
3. **Credentials never enter the context window**, and tenant scope comes from the
   session, never from a model argument (`agent-safety.md §4`).
4. **The evaluator sits outside the agent's write boundary** (`agent-eval.md`).
5. **Abstaining is a legitimate terminal state**, not an error branch
   (`agent-uncertainty.md`, `agent-safety.md §1`).
6. **A check that cannot run never widens access or destroys state.** When a limit, an
   auth lookup or a required setting cannot be read, spend and write paths refuse, and
   missing configuration changes nothing (`app-boundaries.md §3.1`, `§5.2`, `§5.6`).

**When two docs disagree, do not pick silently.** Resolve in this order and write the
resolution next to the loser, as `Conflict — resolved (CLAUDE.md order, step N): …`:

1. A dated user decision, quoted in a decision record (`.claude/specs/decision-record-shape.md`).
2. A contract above.
3. A rule enforced by a hook, test or schema over one that is only prose.
4. For the case at hand, the narrower and stricter rule over the broader, older one.

If no step separates them, leave `Conflict — flagged, not resolved` and ask the user.
Existing "flagged, not resolved" notes stay until someone applies this order to them.
The reason: an unmarked contradiction gets resolved differently by each reader, and the
reader who sees only one side never knows there was a second.

## Routing — pick the cheapest thing that answers

Decide what a request deserves before reaching for a phase. Most requests deserve no
pipeline at all. Full band, state-machine and tool reference:
[.claude/docs/pipeline.md](.claude/docs/pipeline.md) — read it only when entering BUILD.

| Request looks like | Do | Runs as |
|---|---|---|
| Clear bug with a repro, a rename, a one-file change, a question | Just do it. No plan doc | inline |
| Unfamiliar area, several plausible approaches, answer spread over many files | `research-scout` per angle, in parallel; keep the conclusion, not the dumps | haiku ×N |
| Work spanning sessions, or touching hooks, `template/`, or the reference run | `/proto-build` — routes research → plan → refine (→ execute → review once `READY`) | sonnet workers |
| A pain point or idea with no design yet | `/proto-scope` (`discovery` if no design vocabulary) | inline — it is a conversation |
| A plan or spec resting on a guess | `/assumption-audit` | CROSS |
| A plan about to ship | `/review-defense` | CROSS |
| A design that must handle not-knowing | `fog-advisor` agent (dispatched by `proto-refine`; the global `/fog` skill, owned by guacamayo, also runs it) | CROSS |
| "Is this done?" before commit | `/proto-review` | haiku ×dims |
| An afternoon thesis, a library trial | `/spike` | inline |
| Where should new work live (run vs repo, AI vs ML) | `/new` (typed) | inline |

**Human seats are never routed around**, by `/proto-build` or anything else: the goal
question before a plan, the `Track:` question when ambiguous, the go to execute once a plan
is `READY`, and the commit. Ramsey can give the go up front (`/proto-build <slug> --to done`);
it never covers spend, irreversible or external actions, a scope change, or an open fatal
finding. A plan that is not `READY` is revised and re-checked by `/proto-refine`, not handed
back. Everything else between phases is bookkeeping and belongs in a subagent.

A small plan doc may use the light header (`Status:`, a one-paragraph `Done target:`,
steps) and go `RESEARCH → PLANNED` without a research phase. A new plan doc carries no
`From:`; the hook rejects it.

**Every plan header also carries `Describes:`**, one of `current` (the plan matches the code
as it stands), `partly (<what differs>)` or `historical` (code has moved on; read for the
reasoning, not the steps). Set it when the plan is written and revisit it at `EXECUTED`.
The reason: a `COMPLETE` plan reads as true forever, and the next reader builds on steps
the code no longer follows. Plans and specs also end with a `Not verified` list (what the
doc claims but nobody has run or checked, one line each); an empty list says "nothing", not
"not looked at".

## Implementing an issue

"Implement #N" means `/proto-build #N --to done` (owned by guacamayo, available in every repo). It checks
the issue is ready, moves it to In Progress, builds, reviews, checks each of the issue's done
items against the diff, stages the changes and moves the issue to In Review, without asking
in between. It stops only for a blocker finding, an issue that does not say what to build, or
something that cannot be undone.
The human seats in the routing table above still hold; `--to done` is the go.

- **Status moves** set the label and the project board together, in one command. Never edit
  a workflow label by hand:
  `uv run --project ~/workspace/guacamayo telemetry --issue-status galactus#<N> <backlog|refinement|blocked|ready|in-progress|in-review>`
- **The commit message ends with `Closes #N`** when every done item is met, or `Part of #N`
  when something is left (the rest is commented on the issue, which stays open). `make ship`
  copies that line into the pull request, and the `pr-issue-link` check fails a pull request
  with neither. Never `gh issue close`: the merge closes the issue and the board moves it to Done.

## Rules

- **`uv add`, never `pip install`.** Enforced by `pip_guard.sh`.
- **Never commit on `main`.** Work happens on `{PREFIX}-{NUM}-{slug}`, `bug/{slug}`, or
  `spike/{slug}`.
- **Runs under `runs/` are working code, not frozen exhibits.** Refactor, fix, and bring
  them to convention like anything else here. `runs/ai/marketing-comms/` is the reference
  implementation, so changes to it should be deliberate and keep its 407 tests green —
  but "it is the case study" is not a reason to leave drift in place.
- **A new test directory under `runs/` must be added to `testpaths` in `pyproject.toml`.**
  Omitting it does not fail; it collects zero tests, which reads exactly like passing.
- **A rule you rely on belongs in a hook, not here.** This file is a table of contents.
  If an agent can ignore a line here with no consequence, that line is documentation —
  encode it at the strongest available layer instead (hook > linter > test > tool schema
  > instruction).

## Canon lives here

`.claude/skills/`, `.claude/specs/` and `.claude/hooks/` in this repo are the canonical
copies. `~/.claude/` holds none of them and is not upstream of anything here. Links point
the other way: `~/.claude/skills/new` is a symlink into this repo, so `/new` works from any
directory, and the convention refs in `~/.claude/refs/` are symlinks into `.claude/specs/`, so a
bare `Refs: python.md` in any repo's CLAUDE.md reads the copy here. Edit specs here.

**The template ships from the same files.** Every shared skill or hook under
`template/.claude/` is a symlink into the root `.claude/` (copier follows symlinks, so a
rendered project gets real files). Edit the root copy; never replace a symlink with a
file. A `.jinja` hook exists only where the generated project needs a rendered path, and
it must stay line-for-line with its root twin apart from that path.

**The ML toolkit lives only in the template.** `ml/`, `experiments/` and their tests
(`tests/unit/ml/`, `tests/unit/experiments/`) are real files under
`template/_scaffold/{{ py_project_root }}/`, beside the AI code the template generates.
There is no copy and no link at the repo root. `pyproject.toml` puts that directory on
pytest's `pythonpath` and lists the two test directories in `testpaths`; a run script
under `runs/ml/` adds the same directory to `sys.path` itself. A test file there needs a
basename no other test in this repo uses (`test_ml_api.py`, not `test_api.py`), because
both are collected in one pytest session.

**Hooks only run when the session is rooted here.** `settings.json` registers them as
`$CLAUDE_PROJECT_DIR/.claude/hooks/<name>`. In this workspace `~/workspace/.claude` is a
symlink to `~/.claude`, so a session rooted at `~/workspace` resolves that path to
`~/.claude/hooks/`, which does not exist: none of these hooks fire there. Open the session
in `galactus/` when the guards matter.

## Session handover

`.claude/notes/handover.md` is the one live handover file: where the last session stopped,
what is mid-flight, what to pick up first. Overwrite it at the end of a session (never
append — one file, current state); read it before anything else at the start of one. It is
git-ignored. Plan docs under `.claude/docs/plans/` hold the durable per-work-item state;
the handover holds only the pointer and the "where I was".
